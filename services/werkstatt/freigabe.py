"""Freigabe der Werkstatt: Schluessel, Manifest, Vergleich mit der letzten Freigabe, Kursregeln.

Nothing here calls a model. `freigabe_berechnen` only reads the Werkstatt, `freigabe_speichern`
writes one `angefordert` row; publishing is a separate, deliberate step.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from spaces.learning.services.course_factory.learnhouse_gateway import LearnHouseGatewayError
from spaces.learning.services.course_factory.publisher import LearnHouseCourseReadback
from spaces.learning.services.course_factory.quality_gate import (
    AktivitaetsSicht,
    LektionsSicht,
    kurs_regeln,
    uses_informal_address,
)
from spaces.learning.services.course_factory.schemas import CourseDraft
from spaces.learning.services.db.models import utc_now
from spaces.learning.services.evaluation.code_tests import ERLAUBNIS_WORT, regeln_lesen
from spaces.learning.services.werkstatt.befunde import Quellen, befunde_je_aufgabe, blockierende
from spaces.learning.services.werkstatt.formeltext import klartext
from spaces.learning.services.werkstatt.inhalt import (
    Code,
    Fach,
    Fall,
    Offen,
    Quiz,
    _loesung,
    fach_aus,
    inhalt_hash,
    inhalt_lesen,
)
from spaces.learning.services.werkstatt.kursstand import aufgaben_in_arbeit
from spaces.learning.services.werkstatt.pruefung import _TEXTE, _als_aktivitaet, _als_lektion, mit_grund
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.services.werkstatt.titel import aufgaben_titel
from spaces.learning.services.werkstatt.uebernahme import kapitel_zuordnen, lektionsabschnitt

logger = logging.getLogger(__name__)

GUELTIG_S = 600  # how long after its comparison a release can be started
_ABGELEHNT = frozenset({400, 413, 422})  # LearnHouse read the release and refuses its content

# In the Werkstatt only a mixed form of address holds a release back; the other course-wide
# rules are hints (the factory's own gate is unchanged).
_KURS_SPERREN = frozenset({"address_mixed"})

# The comparison keys that mean a task changed.
_AENDERUNGEN = ("neu", "geaendert", "textkorrektur", "geloescht")
# Those that are only there if something else about the course changed.
_KURS_AENDERUNGEN = (
    "titel", "fach_vorher", "reihenfolge", "reihenfolge_unbekannt", "code_regeln_vorher",
)

_KURSTITEL_LAENGE = 500  # LearnHouse takes no longer one


@dataclass(frozen=True)
class Berechnung:
    """What a release would change. `vergleich` as it is stored; an answer shows `vergleich_sicht`."""

    manifest: list[dict[str, Any]]
    vergleich: dict[str, Any]
    befunde: list[dict[str, Any]]
    blockiert: bool
    nichts_zu_veroeffentlichen: bool
    letzte: str | None  # when the last release went out
    kurs: dict[str, Any]  # `store.kursinhalt` this was computed from


def hat_aenderungen(vergleich: dict[str, Any]) -> bool:
    """Whether there is anything new to release; `neu_ausliefern` is not a change."""
    return (
        any(vergleich.get(k) for k in _AENDERUNGEN) or any(k in vergleich for k in _KURS_AENDERUNGEN)
    )


def vergleich_sicht(vergleich: dict[str, Any]) -> dict[str, Any]:
    """The comparison for an answer: the course's fach is only named next to the one before."""
    ohne = {"titel_stand"} if "fach_vorher" in vergleich else {"titel_stand", "fach"}
    return {k: v for k, v in vergleich.items() if k not in ohne}


def _kurs_text(code: str, subject: str, sichten: list[AktivitaetsSicht]) -> str:
    if code == "concept_missing_lesson":
        return f"Zum Konzept „{subject}“ gibt es im Kurs keine Lektion, die es vermittelt."
    if code == "concept_missing_activity":
        return f"Zum Konzept „{subject}“ gibt es im Kurs keine Aufgabe, die es übt."
    if code == "task_type_distribution":
        zaehler = Counter(a.typ for a in sichten)
        typ, anzahl = zaehler.most_common(1)[0]
        anteil = round(100 * anzahl / len(sichten))
        return (
            f"Die Aufgabentypen sind zu einseitig verteilt: {anzahl} von {len(sichten)} Aufgaben "
            f"({anteil} %) sind vom Typ „{typ}“. Mehr Abwechslung hilft den Lernenden."
        )
    if code == "address_mixed":
        return _TEXTE["address_mixed"]
    if code == "rubric_scale_inconsistent":
        return "Die Bewertungskriterien nutzen unterschiedliche Punkteskalen."
    return "Die Kursprüfung hat ein Problem gefunden."


def _anrede_befunde(
    texte_je_aufgabe: dict[str, list[str]], aufgaben: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Mixed address blocks the release; one finding per task that uses "du", naming it."""
    betroffen = [t for t, texte in texte_je_aufgabe.items() if uses_informal_address(texte)]
    if not betroffen:  # cannot happen while the rule fires, but never drop the block
        return [{"code": "address_mixed", "task_id": None, "blockierend": True,
                 "text": _TEXTE["address_mixed"]}]
    return [
        {"code": "address_mixed", "task_id": t, "blockierend": True,
         "text": f"{_TEXTE['address_mixed']} Betroffen ist die Aufgabe „{aufgaben_titel(aufgaben[t])}“."}
        for t in betroffen
    ]


def werkstatt_schluessel(aufgabe: dict[str, Any]) -> tuple[str, str]:
    """`(aufgaben_key, lektion_key)`: die Herkunft aus der Fabrik, sonst ein Werkstatt-Schluessel."""
    task_id = aufgabe["task_id"]
    return (
        aufgabe.get("herkunft_key") or f"werkstatt:{task_id}",
        aufgabe.get("lektion_herkunft_key") or f"werkstatt:{task_id}:lektion",
    )


def loesung_hash(content: dict[str, Any]) -> str:
    """sha256 over what `fassungs_art` calls 'neu': kind, concepts and the solution (order-free)."""
    inhalt = inhalt_lesen(content)
    roh = json.dumps(
        [inhalt.kind, sorted(inhalt.concept_ids), _loesung(inhalt)],
        sort_keys=True, ensure_ascii=False, default=list,
    )
    return hashlib.sha256(roh.encode("utf-8")).hexdigest()


def _loesung_hash_frueher(content: dict[str, Any]) -> str:
    """Of a version from before: empty, so equal to none, if today's schema no longer reads it."""
    try:
        return loesung_hash(content)
    except ValidationError:
        return ""


def _eintrag(aufgabe: dict[str, Any], fassung_alt: int | None, fassung_neu: int | None) -> dict[str, Any]:
    return {
        "task_id": aufgabe["task_id"], "kapitel": aufgabe["chapter_title"],
        "summary": aufgabe["summary"], "fassung_alt": fassung_alt, "fassung_neu": fassung_neu,
    }


def _schluessel(
    content: dict[str, Any], aufgaben_key: str | None, lektion_key: str | None
) -> list[dict[str, str]]:
    """The LearnHouse entries a released task content stands for: its lesson (if it carries
    one), then the task, as `{key, art, titel}`. A missing key contributes nothing.

    Read without the schema: what went online stays there even if the schema is stricter now."""
    lektion = content.get("lektion")
    eintraege = []
    if lektion is not None and lektion_key:
        titel = lektion.get("title") if isinstance(lektion, dict) else None
        eintraege.append({"key": lektion_key, "art": "lesson", "titel": str(titel or "")})
    if aufgaben_key:
        eintraege.append({"key": aufgaben_key, "art": "task", "titel": str(content.get("prompt") or "")[:120]})
    return eintraege


def _vorher_freigegeben(store: WerkstattStore, manifest: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The last released manifest, each entry with the LearnHouse entries it put online."""
    return [
        {**m, "schluessel": _schluessel(
            _fassungs_inhalt(store, m["task_id"], m["fassung"]), m["aufgaben_key"], m["lektion_key"]
        )}
        for m in manifest
    ]


def _vorher_uebernommen(
    aufgaben: dict[str, dict[str, Any]], ersten: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Before the first release of a taken-over course: its Fassungen 1, keyed by their
    origin in the published course (what LearnHouse shows right now)."""
    vorher = []
    for task_id, f in ersten.items():
        a = aufgaben[task_id]
        vorher.append({
            "task_id": task_id, "fassung": f["number"], "loesung_hash": _loesung_hash_frueher(f["content"]),
            "inhalt_hash": inhalt_hash(f["content"]), "kapitel": a["chapter_title"],
            "schluessel": _schluessel(f["content"], a["herkunft_key"], a["lektion_herkunft_key"]),
        })
    return vorher


def _offline(vorher: list[dict[str, Any]], jetzt: set[str]) -> list[dict[str, str]]:
    """Entries online before and missing now (deleted task, lesson removed or moved away)."""
    offline: list[dict[str, str]] = []
    for v in vorher:
        for s in v["schluessel"]:
            if s["key"] not in jetzt and all(o["key"] != s["key"] for o in offline):
                offline.append(s)
    return offline


def _entwurf_lesen(entwurf: Callable[[], CourseDraft] | None) -> CourseDraft | None:
    try:
        if entwurf is None:
            raise LookupError("kein_entwurf")
        return entwurf()
    except Exception as error:  # missing/unreadable draft or artifact store: never blocks
        logger.warning(
            "werkstatt_freigabe_entwurf_nicht_lesbar", extra={"fehlerart": type(error).__name__}
        )
        return None


def _zusammengefuehrt(
    draft: CourseDraft | None, aufgaben: dict[str, dict[str, Any]],
    ersten: dict[str, dict[str, Any]], ausser: set[str], befunde: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Lessons 2..n of the chapters whose lessons were joined into one section at takeover.

    They are still published as factory activities until the first release removes them; an
    unreadable draft only adds a hint (they then stay online). A lesson its chapter does not list
    goes only if its text is in Fassung 1: earlier takeovers left it out."""
    if draft is None:
        befunde.append({
            "code": "zusammengefuehrte_lektionen_unbekannt", "task_id": None, "blockierend": False,
            "text": "Der veröffentlichte Entwurf des Kurses ließ sich nicht lesen. Lektionen, die "
                    "beim Übernehmen mit der ersten Lektion ihres Kapitels zusammengeführt wurden, "
                    "bleiben deshalb zusätzlich online.",
        })
        return []
    lektionen = {e.lesson_id: e for e in draft.lessons}
    gelistet = {i for c in draft.chapters for i in c.lesson_ids}
    zuordnung = kapitel_zuordnen(draft)
    raus: list[dict[str, str]] = []
    for task_id, a in aufgaben.items():
        traeger = a.get("lektion_herkunft_key")
        kapitel = next((c for c in zuordnung if traeger and traeger in c.lesson_ids), None)
        uebernommen = (ersten.get(task_id, {}).get("content", {}).get("lektion") or {}).get("body", "")
        for lesson_id in kapitel.lesson_ids if kapitel else []:
            lektion = lektionen.get(lesson_id)
            if (lektion is not None and lesson_id != traeger and lesson_id not in ausser
                    and (lesson_id in gelistet or lektionsabschnitt(lektion) in uebernommen)
                    and all(r["key"] != lesson_id for r in raus)):
                raus.append({"key": lesson_id, "art": "lesson", "titel": lektion.title})
    return raus


def _herkunft_fehlt(a: dict[str, Any], erste: dict[str, Any] | None) -> dict[str, Any] | None:
    """A taken-over task without its LearnHouse origin would be written as a second activity."""
    if erste is None:
        return None
    fehlt = []
    if not a["herkunft_key"]:
        fehlt.append("ihrer Aufgabe")
    if (erste["content"].get("lektion") is not None) and not a["lektion_herkunft_key"]:
        fehlt.append("ihrer Lektion")
    if not fehlt:
        return None
    name = aufgaben_titel(a)
    if a.get("deleted"):
        text = (f"Bei der gelöschten übernommenen Aufgabe „{name}“ fehlt der Bezug zu "
                f"{' und '.join(fehlt)} im veröffentlichten Kurs. Ohne ihn bliebe sie dort "
                "online, obwohl sie gelöscht ist. Bitte zuerst die Herkunft nachtragen.")
    else:
        text = (f"Bei der übernommenen Aufgabe „{name}“ fehlt der Bezug zu "
                f"{' und '.join(fehlt)} im veröffentlichten Kurs. Eine Freigabe würde sie dort "
                "doppelt anlegen. Bitte zuerst die Herkunft nachtragen.")
    return {"code": "herkunft_fehlt", "task_id": a["task_id"], "blockierend": True, "text": text}


def _vergleichen(
    manifest: list[dict[str, Any]], alt: list[dict[str, Any]], aufgaben: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    vorher = {m["task_id"]: m for m in alt}
    jetzt = {m["task_id"] for m in manifest}
    vergleich: dict[str, Any] = {
        "neu": [], "geaendert": [], "textkorrektur": [], "geloescht": [], "unveraendert": 0,
    }
    for m in manifest:
        a = aufgaben[m["task_id"]]
        v = vorher.get(m["task_id"])
        if v is None:
            vergleich["neu"].append(_eintrag(a, None, m["fassung"]))
        elif v["fassung"] == m["fassung"] or v.get("inhalt_hash") == m["inhalt_hash"]:
            # Also a task brought back to the released content (new number, same content).
            vergleich["unveraendert"] += 1
        elif v["loesung_hash"] == m["loesung_hash"]:
            vergleich["textkorrektur"].append(_eintrag(a, v["fassung"], m["fassung"]))
        else:
            vergleich["geaendert"].append(_eintrag(a, v["fassung"], m["fassung"]))
    for v in alt:
        if v["task_id"] not in jetzt:
            a = aufgaben.get(v["task_id"]) or {
                "task_id": v["task_id"], "chapter_title": v["kapitel"], "summary": "",
            }
            vergleich["geloescht"].append(_eintrag(a, v["fassung"], None))
    return vergleich


def _nach_kapiteln(
    manifest: list[dict[str, Any]], *, mathe: bool
) -> list[tuple[str, list[dict[str, Any]]]]:
    """The entries by chapter as published: one chapter per name, in the order of its first task."""
    kapitel: dict[str, list[dict[str, Any]]] = {}
    for m in sorted(manifest, key=lambda e: e["position"]):
        kapitel.setdefault(m["kapitel"], []).append(m)
    return [(klartext(name) if mathe else name, eintraege) for name, eintraege in kapitel.items()]


def _folge_im_entwurf(
    draft: CourseDraft, aufgaben: dict[str, dict[str, Any]], ersten: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """The taken-over tasks in the order and chapters of the published draft."""
    von = {aufgaben[t]["herkunft_key"]: t for t in ersten}
    folge = [
        (von[i], kapitel.title)
        for kapitel in kapitel_zuordnen(draft) for i in kapitel.activity_ids if i in von
    ]
    return [
        {"task_id": t, "kapitel": titel, "position": n} for n, (t, titel) in enumerate(folge)
    ]


def _reihenfolge(
    vorher: list[tuple[str, list[dict[str, Any]]]], jetzt: list[tuple[str, list[dict[str, Any]]]],
    aufgaben: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Chapters and order before and now, None if they are the same. Only of tasks in both: what
    is new or gone is listed as such."""
    beide = (
        {m["task_id"] for _, eintraege in vorher for m in eintraege}
        & {m["task_id"] for _, eintraege in jetzt for m in eintraege}
    )

    def sicht(kapitel: list[tuple[str, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
        return [
            {"kapitel": name, "aufgaben": [
                {"task_id": t, "titel": aufgaben_titel(aufgaben[t])} for t in ids
            ]}
            for name, eintraege in kapitel
            if (ids := [m["task_id"] for m in eintraege if m["task_id"] in beide])
        ]

    alt, neu = sicht(vorher), sicht(jetzt)
    return {"vorher": alt, "jetzt": neu} if alt != neu else None


def freigabe_berechnen(
    store: WerkstattStore, course_id: str, *, learnhouse_titel: str | None,
    quellen: Quellen | None, entwurf: Callable[[], CourseDraft] | None = None,
    neu_ausliefern: bool = False,
) -> Berechnung:
    """Compare with the last release, or, before the first one, with the taken-over Fassungen.

    `vergleich.offline` lists the LearnHouse entries that go offline (not blocking);
    `vergleich.zusammengefuehrt`, on the first release of a taken-over course, the lessons
    joined into one section at takeover, read from the published draft via `entwurf`.
    `titel` (against `learnhouse_titel`, the title in LearnHouse), `fach_vorher` and `reihenfolge`
    are only there if they changed; before the first release of a taken-over course, the published
    draft tells the order. If it cannot be read, `reihenfolge_unbekannt` counts as a change instead.
    The tasks are checked anew against `quellen`; their stored findings do not decide.
    With `neu_ausliefern`, a course with nothing changed is still releasable: the comparison
    carries `neu_ausliefern`, so the unchanged state is written again (new presentation only).
    It has no effect when anything changed, and findings still block. Nothing is written."""
    kurs = store.kursinhalt(course_id)
    fach = fach_aus(kurs)
    mathe = fach == "mathe"
    regeln = regeln_lesen(kurs.get("code_regeln"))
    aufgaben = {a["task_id"]: a for a in kurs["aufgaben"]}
    vorhandene = [a for a in kurs["aufgaben"] if not a["deleted"]]
    in_arbeit = aufgaben_in_arbeit(kurs)
    fassungen = {task_id: a["fassungen"] for task_id, a in aufgaben.items()}
    ersten = {
        task_id: f
        for task_id, alle in fassungen.items()
        if (f := next((f for f in alle if f["art"] == "uebernommen"), None))
    }
    aktuell = befunde_je_aufgabe(
        {
            a["task_id"]: (alle[-1], alle[:-1])
            for a in vorhandene if (alle := fassungen[a["task_id"]])
        },
        fach=fach, quellen=quellen,
    )
    befunde: list[dict[str, Any]] = []
    titel = klartext(kurs["title"]) if mathe else kurs["title"].strip()
    if not 1 <= len(titel) <= _KURSTITEL_LAENGE:
        befunde.append({
            "code": "titel_ungueltig", "task_id": None, "blockierend": True,
            "text": f"Der Kurs braucht einen Titel mit höchstens {_KURSTITEL_LAENGE} Zeichen.",
        })
    manifest: list[dict[str, Any]] = []
    jetzt: set[str] = set()
    sichten: list[AktivitaetsSicht] = []
    lektionen: list[LektionsSicht] = []
    texte_je_aufgabe: dict[str, list[str]] = {}
    for a in vorhandene:
        name = aufgaben_titel(a)
        neueste = fassungen[a["task_id"]][-1] if fassungen[a["task_id"]] else None
        if neueste is None:
            befunde.append({
                "code": "aufgabe_ohne_fassung", "task_id": a["task_id"], "blockierend": True,
                "text": f"Die Aufgabe „{name}“ hat noch keinen Inhalt und kann nicht veröffentlicht werden.",
            })
            continue
        if a["task_id"] in in_arbeit:
            befunde.append({
                "code": "aufgabe_in_arbeit", "task_id": a["task_id"], "blockierend": False,
                "text": f"Die Aufgabe „{name}“ wird gerade neu geschrieben. Freigegeben würde "
                        "die Fassung davor.",
            })
        try:
            inhalt = inhalt_lesen(neueste["content"])
            hash_ = loesung_hash(neueste["content"])
        except ValidationError as error:
            befunde.append({
                "code": "aufgabe_mit_befunden", "task_id": a["task_id"], "blockierend": True,
                "text": mit_grund(
                    f"Der Inhalt der Aufgabe „{name}“ ist ungültig und kann nicht veröffentlicht werden.",
                    error,
                ),
            })
            continue
        aufgaben_key, lektion_key = werkstatt_schluessel(a)
        manifest.append({
            "task_id": a["task_id"], "fassung": neueste["number"], "loesung_hash": hash_,
            "inhalt_hash": inhalt_hash(neueste["content"]),
            "kapitel": a["chapter_title"], "position": a["position"],
            "aufgaben_key": aufgaben_key, "lektion_key": lektion_key,
        })
        jetzt.add(aufgaben_key)
        if inhalt.lektion is not None:
            jetzt.add(lektion_key)
        fehlt = _herkunft_fehlt(a, ersten.get(a["task_id"]))
        if fehlt is not None:
            befunde.append(fehlt)
        bild = getattr(inhalt, "bild", None)
        if bild is not None and bild.herkunft == "ki":
            # Nobody but the owner can tell whether the picture shows what the task says.
            befunde.append({
                "code": "bild_ki", "task_id": a["task_id"], "blockierend": False,
                "text": f"Die Aufgabe „{name}“ trägt ein KI-erzeugtes Bild; bitte in der Vorschau "
                        "ansehen, ob es zeigt, was die Aufgabe beschreibt.",
            })
        elif bild is not None and bild.herkunft == "hochgeladen":
            befunde.append({
                "code": "bild_hochgeladen", "task_id": a["task_id"], "blockierend": False,
                "text": f"Die Aufgabe „{name}“ trägt ein hochgeladenes Bild; Rechte und Inhalt hat "
                        "bestätigt, wer es angehängt hat.",
            })
        blockierend = blockierende(aktuell[a["task_id"]])
        if isinstance(inhalt, Code):
            verboten = [e for e in inhalt.erlaubnisse if regeln.get(e) == "nie"]
            if verboten:
                # The reference solution ran with these; without them the task may be unsolvable.
                blockierend.append({
                    "code": "code_erlaubnis_verboten",
                    "text": "Die Aufgabe sieht vor, was die Regeln dieses Kurses nie erlauben ("
                            + ", ".join(ERLAUBNIS_WORT[e] for e in verboten)
                            + "); bitte die Aufgabe oder die Kursregel ändern.",
                })
        if blockierend:
            texte = " ".join(f["text"] or f["code"] for f in blockierend)
            befunde.append({
                "code": "aufgabe_mit_befunden", "task_id": a["task_id"], "blockierend": True,
                "text": f"Die Aufgabe „{name}“ hat offene Befunde: {texte}",
            })
        punkte = None
        if isinstance(inhalt, (Quiz, Offen, Fall, Code)):
            rubrik = _als_aktivitaet(inhalt).rubric
            punkte = sum(c.points for c in rubrik) if rubrik else None
        sichten.append(
            AktivitaetsSicht(a["task_id"], inhalt.kind, tuple(inhalt.concept_ids), inhalt.prompt, punkte)
        )
        texte_je_aufgabe[a["task_id"]] = [inhalt.prompt]
        if inhalt.lektion is not None:
            lek = _als_lektion(inhalt, inhalt.lektion)
            lektionen.append(LektionsSicht(a["task_id"], tuple(lek.concept_ids), lek.body))
            texte_je_aufgabe[a["task_id"]].append(lek.body)
    for a in aufgaben.values():
        if a["deleted"]:
            fehlt = _herkunft_fehlt(a, ersten.get(a["task_id"]))
            if fehlt is not None:
                befunde.append(fehlt)
    if not vorhandene:
        befunde.append({
            "code": "kurs_ohne_aufgaben", "task_id": None, "blockierend": True,
            "text": "Der Kurs hat noch keine Aufgaben, es gibt nichts zu veröffentlichen.",
        })
    for issue in kurs_regeln(sichten, lektionen, kurs_id=course_id):
        if issue.code == "address_mixed":
            befunde.extend(_anrede_befunde(texte_je_aufgabe, aufgaben))
            continue
        befunde.append({
            "code": issue.code, "task_id": None, "blockierend": issue.code in _KURS_SPERREN,
            "text": _kurs_text(issue.code, issue.subject_id, sichten),
        })
    letzte = store.freigabe_letzte_freigegebene(course_id)
    draft: CourseDraft | None = None
    fach_vorher: Fach | None = None
    kapitel_vorher: list[tuple[str, list[dict[str, Any]]]] = []
    if letzte is not None:
        vorher = _vorher_freigegeben(store, letzte["manifest"])
        if "fach" in letzte["vergleich"]:  # older releases do not name one
            fach_vorher = fach_aus(letzte["vergleich"])
        kapitel_vorher = _nach_kapiteln(letzte["manifest"], mathe=(fach_vorher or fach) == "mathe")
    else:
        vorher = _vorher_uebernommen(aufgaben, ersten)
        if ersten:
            draft = _entwurf_lesen(entwurf)
            fach_vorher = "terminal"  # what the factory published it as
        if draft is not None:
            kapitel_vorher = _nach_kapiteln(_folge_im_entwurf(draft, aufgaben, ersten), mathe=False)
    vergleich = _vergleichen(manifest, vorher, aufgaben)
    if letzte is None and ersten and draft is None:
        vergleich["reihenfolge_unbekannt"] = True
        befunde.append({
            "code": "reihenfolge_unbekannt", "task_id": None, "blockierend": False,
            "text": "Ob sich die Reihenfolge geändert hat, lässt sich nicht prüfen. Der "
                    "veröffentlichte Entwurf ist nicht lesbar.",
        })
    vergleich["offline"] = _offline(vorher, jetzt)
    vergleich["zusammengefuehrt"] = []
    if letzte is None and any(a["lektion_herkunft_key"] for a in aufgaben.values()):
        # Only before the first release: afterwards those lessons are already offline.
        vergleich["zusammengefuehrt"] = _zusammengefuehrt(
            draft, aufgaben, ersten, jetzt | {o["key"] for o in vergleich["offline"]}, befunde
        )
    # The rule list for programming tasks travels with the release: what is shown here is what
    # gets delivered, and a changed list alone is something to release.
    regeln_vorher = regeln_lesen((letzte or {}).get("vergleich", {}).get("code_regeln"))
    if regeln:
        vergleich["code_regeln"] = regeln
    if regeln != regeln_vorher:
        vergleich["code_regeln_vorher"] = regeln_vorher
    if learnhouse_titel is not None and learnhouse_titel.strip() != titel:
        vergleich["titel"] = {"alt": learnhouse_titel.strip(), "neu": titel}
    if fach_vorher is not None and fach_vorher != fach:
        vergleich["fach_vorher"] = fach_vorher
    reihenfolge = _reihenfolge(kapitel_vorher, _nach_kapiteln(manifest, mathe=mathe), aufgaben)
    if reihenfolge is not None:
        vergleich["reihenfolge"] = reihenfolge
    nichts = not hat_aenderungen(vergleich)
    if nichts and neu_ausliefern:
        vergleich["neu_ausliefern"] = True
        nichts = False
    return Berechnung(
        manifest=manifest, vergleich={**vergleich, "fach": fach, "titel_stand": kurs["title"]},
        befunde=befunde, blockiert=any(b["blockierend"] for b in befunde),
        nichts_zu_veroeffentlichen=nichts, letzte=letzte["freigegeben_at"] if letzte else None,
        kurs=kurs,
    )


def freigabe_speichern(
    store: WerkstattStore, course_id: str, berechnung: Berechnung, *, autor: str,
    learnhouse_revision: int,
) -> dict[str, Any]:
    """The new `angefordert` row; an older open one of the course is discarded."""
    return store.freigabe_anlegen(
        course_id, manifest=berechnung.manifest, vergleich=berechnung.vergleich,
        befunde=berechnung.befunde, learnhouse_revision_vorher=learnhouse_revision, autor=autor,
    )


def freigabe_vorbereiten(
    store: WerkstattStore, course_id: str, *, autor: str, learnhouse_revision: int,
    learnhouse_titel: str | None = None, quellen: Quellen | None,
    entwurf: Callable[[], CourseDraft] | None = None, neu_ausliefern: bool = False,
) -> dict[str, Any]:
    """Compute and store a release; the answer carries the comparison as `vergleich_sicht`."""
    berechnung = freigabe_berechnen(
        store, course_id, learnhouse_titel=learnhouse_titel, quellen=quellen, entwurf=entwurf,
        neu_ausliefern=neu_ausliefern,
    )
    angelegt = freigabe_speichern(
        store, course_id, berechnung, autor=autor, learnhouse_revision=learnhouse_revision
    )
    return {
        "freigabe_id": angelegt["id"], "nummer": angelegt["nummer"],
        "vergleich": vergleich_sicht(berechnung.vergleich), "befunde": berechnung.befunde,
        "blockiert": berechnung.blockiert,
        "nichts_zu_veroeffentlichen": berechnung.nichts_zu_veroeffentlichen,
        "letzte": berechnung.letzte,
    }


class _StandSchreiber(Protocol):
    async def werkstatt_stand_schreiben(
        self, course_id: str, *, expected_revision: int, freigabe_id: str,
        kapitel: list[dict[str, Any]], entfernen: list[str] | None = None, math: bool = False,
        titel: str | None = None,
    ) -> dict[str, Any]: ...


class _Katalog(Protocol):
    def letzte_revision(self, course_id: str, *, unter: int) -> int | None: ...

    def hat_revision(self, course_id: str, revision: int) -> bool: ...

    def projizieren(
        self, course_id: str, course_revision: int, eintraege: list[dict[str, Any]],
        vorher_revision: int | None, vorher_eintraege: list[dict[str, Any]] | None = None,
        *, fach: str = "terminal", code_regeln: dict[str, str] | None = None,
    ) -> dict[str, Any]: ...


def _fach_der_freigabe(store: WerkstattStore, freigabe: dict[str, Any]) -> Fach:
    """The fach the release was prepared with; older requests do not name one: the course's."""
    if "fach" in freigabe["vergleich"]:
        return fach_aus(freigabe["vergleich"])
    return fach_aus(store.kurs(freigabe["course_id"]))


def _fassung_mit_frueheren(
    store: WerkstattStore, task_id: str, number: int
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    bis = [f for f in store.fassungen(task_id) if f["number"] <= number]
    if not bis or bis[-1]["number"] != number:
        raise ValueError("manifest_fassung_fehlt")
    return bis[-1], bis[:-1]


def _fassungs_inhalt(store: WerkstattStore, task_id: str, number: int) -> dict[str, Any]:
    return _fassung_mit_frueheren(store, task_id, number)[0]["content"]


_TITEL_LAENGE = 120
_TITEL_FORMEL = re.compile(r"\$\$(.+?)\$\$|(?<!\\)\$([^$]+?)(?<!\\)\$", re.S)


def aktivitaetstitel(prompt: str, *, mathe: bool, ersatz: str) -> str:
    """The LearnHouse activity name of a task: its prompt, cut to 120 characters.

    In a math course the formulas lose their dollars (a name is plain text) and the cut never
    falls inside a formula: a formula that does not fit is left out whole. Terminal courses keep
    the plain cut, `$env:...` included. LearnHouse refuses an empty name, which is what a prompt
    starting with such a formula leaves: then it is `ersatz`."""
    titel = _prompt_titel(prompt, mathe=mathe)
    if titel.strip():
        return titel
    return (klartext(ersatz)[:_TITEL_LAENGE] if mathe else ersatz) or "Aufgabe"


def _prompt_titel(prompt: str, *, mathe: bool) -> str:
    if not mathe:
        return prompt[:_TITEL_LAENGE]
    titel, position = "", 0
    for treffer in _TITEL_FORMEL.finditer(prompt):
        text = prompt[position:treffer.start()].replace("\\$", "$")
        formel = klartext("$" + (treffer.group(1) or treffer.group(2)) + "$")
        if len(titel) + len(text) + len(formel) > _TITEL_LAENGE:
            return (titel + text)[:_TITEL_LAENGE].rstrip()
        titel += text + formel
        position = treffer.end()
    return (titel + prompt[position:].replace("\\$", "$"))[:_TITEL_LAENGE]


def _kapitel_aus_manifest(
    store: WerkstattStore, manifest: list[dict[str, Any]], *, kurzfassungen: dict[str, str],
    mathe: bool = False,
) -> list[dict[str, Any]]:
    """Chapters in manifest order; each task's lesson first. Reads the approved version, not the newest.
    `kurzfassungen`: the summary of each task; it never changes, so a repeat sends the same names."""
    kapitel: list[dict[str, Any]] = []
    for name, aufgaben in _nach_kapiteln(manifest, mathe=mathe):
        eintraege: list[dict[str, Any]] = []
        for m in aufgaben:
            inhalt = inhalt_lesen(_fassungs_inhalt(store, m["task_id"], m["fassung"]))
            if inhalt.lektion is not None:
                eintraege.append({
                    "key": m["lektion_key"], "art": "lesson", "titel": klartext(inhalt.lektion.title) if mathe else inhalt.lektion.title,
                    "markdown": inhalt.lektion.body,
                    "claims": [c.text for c in inhalt.lektion.claims],
                })
            # Without its Fassungen: their prompt is what leaves no name.
            ersatz = aufgaben_titel({
                "summary": kurzfassungen.get(m["task_id"], ""), "chapter_title": m["kapitel"], "fassungen": [],
            })
            eintraege.append({
                "key": m["aufgaben_key"], "art": "task",
                "titel": aktivitaetstitel(inhalt.prompt, mathe=mathe, ersatz=ersatz), "prompt": inhalt.prompt,
            })
        kapitel.append({"titel": name, "eintraege": eintraege})
    # The last page of every course: the rating. Fixed text, so it never goes through klartext.
    abschluss = {"titel": "Kurs abschließen", "eintraege": [
        {"key": "kursbewertung", "art": "bewertung", "titel": "Wie fanden Sie diesen Kurs?"}]}
    return [*kapitel, abschluss]


def _mit_inhalt(store: WerkstattStore, manifest: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**m, "content": _fassungs_inhalt(store, m["task_id"], m["fassung"])} for m in manifest]


def _uebernommen(store: WerkstattStore, course_id: str) -> list[dict[str, Any]]:
    """Before the first release: the taken-over Fassungen, i.e. what the factory catalog held."""
    eintraege = []
    for a in store.aufgaben_alle(course_id):
        f = next((f for f in store.fassungen(a["task_id"]) if f["art"] == "uebernommen"), None)
        if f is not None:
            eintraege.append({
                "task_id": a["task_id"], "fassung": f["number"],
                "loesung_hash": _loesung_hash_frueher(f["content"]), "content": f["content"],
            })
    return eintraege


def _katalog_projizieren(
    store: WerkstattStore, katalog: _Katalog, freigabe: dict[str, Any], revision: int
) -> dict[str, Any]:
    """Catalog of the new LearnHouse revision; learner state from the newest catalog below it.

    That catalog belongs to the earlier release with its revision (a release whose projection
    failed has none and is skipped); with no such release it is the taken-over course's
    catalog, compared with the taken-over Fassungen."""
    course_id = freigabe["course_id"]
    vorher_revision = katalog.letzte_revision(course_id, unter=revision)
    vorher: list[dict[str, Any]] = []
    if vorher_revision is not None:
        passend = next(
            (f for f in store.freigaben_freigegeben(course_id)
             if f["nummer"] < freigabe["nummer"] and f["learnhouse_revision"] == vorher_revision),
            None,
        )
        vorher = _mit_inhalt(store, passend["manifest"]) if passend else _uebernommen(store, course_id)
    # Fach and rules as shown at this release, not the course's current ones.
    fach = "mathe" if _fach_der_freigabe(store, freigabe) == "mathe" else "terminal"
    regeln = regeln_lesen(freigabe["vergleich"].get("code_regeln"))
    eintraege = _mit_inhalt(store, freigabe["manifest"])
    for versuch in (1, 2):
        try:
            return katalog.projizieren(
                course_id, revision, eintraege, vorher_revision,
                vorher_eintraege=vorher, fach=fach, **({"code_regeln": regeln} if regeln else {}),
            )
        except IntegrityError:
            # Another call wrote the same catalog at the same time; the second time finds it.
            if versuch == 2:
                raise
    raise AssertionError("unreachable")


def katalog_nachholen(store: WerkstattStore, katalog: _Katalog, course_id: str) -> dict[str, Any]:
    """Project the newest released revision that has no catalog (its projection failed).

    Same carry-over as at release time; `{"nachgeholt": False}` when nothing is missing."""
    fehlend = next(
        (f for f in store.freigaben_freigegeben(course_id)
         if f["learnhouse_revision"] is not None
         and not katalog.hat_revision(course_id, f["learnhouse_revision"])),
        None,
    )
    if fehlend is None:
        return {"nachgeholt": False}
    revision = fehlend["learnhouse_revision"]
    try:
        ergebnis = _katalog_projizieren(store, katalog, fehlend, revision)
    except Exception:
        logger.exception(
            "werkstatt_katalog_nachholen_fehlgeschlagen",
            extra={"freigabe_id": fehlend["id"], "course_revision": revision},
        )
        raise
    logger.info(
        "werkstatt_katalog_nachgeholt",
        extra={"freigabe_id": fehlend["id"], "course_revision": revision, **ergebnis},
    )
    return {"freigabe_id": fehlend["id"], "learnhouse_revision": revision, "katalog": ergebnis}


def _stand_veraltet(kurs: dict[str, Any], freigabe: dict[str, Any]) -> bool:
    """Whether the course (as `store.kurs` gives it) is no longer what the comparison showed.

    Version numbers, not contents: also a version brought back was not looked at. Mere ideas
    count, positions only as an order. Older releases do not name a title."""
    vergleich = freigabe["vergleich"]
    gezeigt = [(m["task_id"], m["kapitel"], m["fassung"]) for m in freigabe["manifest"]]
    heute = [(a["task_id"], a["chapter_title"], a["neueste_fassung"]) for a in kurs["aufgaben"]]
    return (
        gezeigt != heute
        or vergleich.get("titel_stand", kurs["title"]) != kurs["title"]
        or regeln_lesen(vergleich.get("code_regeln")) != kurs["code_regeln"]
    )


def _umbenannt(vergleich: dict[str, Any], learnhouse_titel: str | None) -> bool:
    """Whether the title this release replaces is no longer the one that was shown."""
    titel = vergleich.get("titel")
    return titel is not None and (learnhouse_titel or "").strip() != titel["alt"]


def _rumpf(store: WerkstattStore, freigabe: dict[str, Any]) -> dict[str, Any]:
    """What goes to LearnHouse, only from what was stored with the release: a repeat must send
    the very same, or LearnHouse would refuse it as another one with a used id."""
    vergleich = freigabe["vergleich"]
    mathe = _fach_der_freigabe(store, freigabe) == "mathe"
    rumpf: dict[str, Any] = {
        "expected_revision": freigabe["learnhouse_revision_vorher"], "freigabe_id": freigabe["id"],
        "kapitel": _kapitel_aus_manifest(
            store, freigabe["manifest"], mathe=mathe,
            kurzfassungen={a["task_id"]: a["summary"] for a in store.aufgaben_alle(freigabe["course_id"])},
        ),
        "entfernen": list(dict.fromkeys(
            e["key"] for k in ("offline", "zusammengefuehrt") for e in vergleich.get(k) or []
        )),
    }
    if mathe:
        # Formula typesetting in the lesson pages is opt-in (Ruling 6): terminal lessons carry
        # `$env:...` and `$HOME`, so only math courses send the switch.
        rumpf["math"] = True
    if "titel" in vergleich:
        rumpf["titel"] = vergleich["titel"]["neu"]
    return rumpf


async def _senden(
    gateway: _StandSchreiber, course_id: str, rumpf: dict[str, Any]
) -> dict[str, Any]:
    """The write. After a `revision_conflict` the same goes out exactly once more: if another
    call of this release won, LearnHouse now answers with its stored result."""
    for versuch in (1, 2):
        try:
            return await gateway.werkstatt_stand_schreiben(course_id, **rumpf)
        except LearnHouseGatewayError as fehler:
            if fehler.status == 409 and fehler.code == "revision_conflict":
                if versuch == 1:
                    continue
                raise ValueError("learnhouse_stand_veraltet") from fehler
            if fehler.status == 409 and fehler.code == "freigabe_id_reused":
                raise ValueError("freigabe_id_reused") from fehler
            raise
    raise AssertionError("unreachable")


def _festhalten(
    store: WerkstattStore, freigabe: dict[str, Any], antwort: dict[str, Any], *,
    approval_ref: str, katalog: _Katalog | None,
) -> dict[str, Any]:
    """Record what LearnHouse answered, then project the practice catalog of the new revision.

    If another call recorded the same release first, its entry stays and this one succeeds too.
    A catalog failure is logged and reported as `katalog_fehler`, it never undoes the release."""
    revision = int(antwort["revision"])
    try:
        store.freigabe_markieren_freigegeben(
            freigabe["id"], learnhouse_revision=revision, approval_ref=approval_ref
        )
    except ValueError as fehler:
        if str(fehler) != "freigabe_nicht_offen":
            raise
        logger.info("werkstatt_freigabe_schon_festgehalten", extra={"freigabe_id": freigabe["id"]})
    ergebnis: dict[str, Any] = {
        "learnhouse_revision": revision, "aktualisiert": antwort["aktualisiert"],
        "neu": antwort["neu"], "unveroeffentlicht": antwort["unveroeffentlicht"],
    }
    if katalog is not None:
        # After the release is recorded: a catalog failure never hides it. The projection is
        # idempotent and can be repeated for this revision.
        try:
            ergebnis["katalog"] = _katalog_projizieren(store, katalog, freigabe, revision)
        except Exception as fehler:
            logger.exception(
                "werkstatt_katalog_projektion_fehlgeschlagen",
                extra={"freigabe_id": freigabe["id"], "course_revision": revision},
            )
            ergebnis["katalog_fehler"] = type(fehler).__name__
    return ergebnis


async def freigabe_ausfuehren(
    store: WerkstattStore, gateway: _StandSchreiber, freigabe_id: str, *,
    approval_ref: str, learnhouse_revision: int, learnhouse_titel: str | None = None,
    nachlesen: Callable[[], Awaitable[LearnHouseCourseReadback]] | None = None,
    quellen: Quellen | None, katalog: _Katalog | None = None,
) -> dict[str, Any]:
    """Write the approved manifest into LearnHouse. All checks run before the first write.

    What goes out is what was shown: the release is refused if its comparison is older than
    `GUELTIG_S` or the course is no longer as compared (`stand_veraltet`, `fach_geaendert`).
    That goes for its title in LearnHouse (`learnhouse_titel`) too, if the release replaces it;
    checking takes long, so `nachlesen` reads it again right before the first write.
    The manifest's versions are checked anew: a rule or the course's sources (`quellen`) may
    have changed. A version written after these checks does not go out; the next comparison
    shows it.

    Right before the write the release is noted as begun (`approval_ref`); on a gateway error
    it stays `angefordert`. If LearnHouse already stands one revision further (the answer to
    our own write may have been lost), the very same write is sent again with the old expected
    revision: LearnHouse answers a known `freigabe_id` with the stored result, and refuses with
    `revision_conflict` if someone else moved the course. That repeat is not checked anew, or
    LearnHouse could keep a state never recorded here. No model is called."""
    freigabe = store.freigabe(freigabe_id)
    if freigabe["zustand"] != "angefordert":
        raise ValueError("freigabe_nicht_offen")
    vorher = freigabe["learnhouse_revision_vorher"]
    if vorher is None or learnhouse_revision not in (vorher, vorher + 1):
        raise ValueError("learnhouse_stand_veraltet")
    if any(b.get("blockierend") for b in freigabe["befunde"]):
        raise ValueError("freigabe_blockiert")
    vergleich = freigabe["vergleich"]
    if not vergleich.get("neu_ausliefern") and not hat_aenderungen(vergleich):
        raise ValueError("nichts_zu_veroeffentlichen")
    erster_versuch = learnhouse_revision == vorher
    if erster_versuch:
        alter = utc_now() - datetime.fromisoformat(freigabe["created_at"])
        if alter > timedelta(seconds=GUELTIG_S):
            raise ValueError("freigabe_abgelaufen")
        kurs = store.kurs(freigabe["course_id"])
        fach = _fach_der_freigabe(store, freigabe)
        if fach != fach_aus(kurs):
            raise ValueError("fach_geaendert")
        fassungen = {
            m["task_id"]: _fassung_mit_frueheren(store, m["task_id"], m["fassung"])
            for m in freigabe["manifest"]
        }
        if _umbenannt(vergleich, learnhouse_titel) or _stand_veraltet(kurs, freigabe):
            raise ValueError("stand_veraltet")
        befunde = await asyncio.to_thread(befunde_je_aufgabe, fassungen, fach=fach, quellen=quellen)
        sperren = {b["code"] for je_aufgabe in befunde.values() for b in blockierende(je_aufgabe)}
        if sperren == {"pruefung_nicht_moeglich"}:
            raise ValueError("pruefung_nicht_moeglich")  # nothing wrong found: worth another try
        if sperren:
            raise ValueError("freigabe_blockiert")
    rumpf = _rumpf(store, freigabe)
    if erster_versuch:
        if nachlesen is not None and "titel" in vergleich:
            online = await nachlesen()
            # One revision further it may be this release's own title, sent by another call;
            # LearnHouse sorts that out by the revision.
            if online.revision == vorher and _umbenannt(vergleich, online.title):
                raise ValueError("stand_veraltet")
        store.freigabe_begonnen(freigabe_id, approval_ref)
    try:
        antwort = await _senden(gateway, freigabe["course_id"], rumpf)
    except LearnHouseGatewayError as fehler:
        if fehler.status in _ABGELEHNT:
            raise ValueError("learnhouse_abgelehnt") from fehler
        raise
    return _festhalten(store, freigabe, antwort, approval_ref=approval_ref, katalog=katalog)


async def freigabe_nachtragen(
    store: WerkstattStore, gateway: _StandSchreiber, course_id: str, *,
    learnhouse_revision: int, katalog: _Katalog | None,
) -> bool:
    """Record a release LearnHouse took although its answer never arrived; True if there was one.

    To be called before a new comparison, with the revision just read. Begun releases are sent
    again, newest first, until LearnHouse knows one. This never writes: only those are asked for
    whose expected revision LearnHouse has already left behind, so it answers a known one with
    the stored result and refuses any other. While that is unclear (network, 5xx) the error goes
    out, so that nothing is discarded; whatever can never succeed is logged and skipped."""
    freigaben = store.freigaben(course_id)
    zuletzt = max(
        (f["learnhouse_revision"] or 0 for f in freigaben if f["zustand"] == "freigegeben"), default=0
    )
    for freigabe in freigaben:
        vorher = freigabe["learnhouse_revision_vorher"]
        if (freigabe["zustand"] == "freigegeben" or freigabe["approval_ref"] is None
                or vorher is None or not zuletzt <= vorher < learnhouse_revision):
            continue
        try:
            rumpf = _rumpf(store, freigabe)
        except (LookupError, TypeError, ValueError) as fehler:  # unreadable by now
            _uebergangen(freigabe, type(fehler).__name__)
            continue
        try:
            antwort = await _senden(gateway, course_id, rumpf)
        except ValueError as fehler:  # not known there, or known with another content
            _uebergangen(freigabe, str(fehler))
            continue
        except LearnHouseGatewayError as fehler:
            if fehler.status is None or not 400 <= fehler.status < 500:
                raise
            _uebergangen(freigabe, f"{fehler.status} {fehler.code or ''}".strip())
            continue
        _festhalten(
            store, freigabe, antwort, approval_ref=freigabe["approval_ref"], katalog=katalog
        )
        logger.info(
            "werkstatt_freigabe_nachgetragen",
            extra={"freigabe_id": freigabe["id"], "course_id": course_id},
        )
        return True
    return False


def _uebergangen(freigabe: dict[str, Any], grund: str) -> None:
    logger.warning(
        "werkstatt_freigabe_nicht_nachgetragen",
        extra={"freigabe_id": freigabe["id"], "grund": grund},
    )
