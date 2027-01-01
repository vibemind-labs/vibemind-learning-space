"""The comparison of a release as the course page shows it. Nothing is written here."""

from __future__ import annotations

from typing import Any, Protocol

from spaces.learning.services.evaluation.code_tests import ERLAUBNIS_WORT, ERLAUBNISSE, REGEL_WORT
from spaces.learning.services.werkstatt.formeltext import klartext
from spaces.learning.services.werkstatt.freigabe import Berechnung
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.services.werkstatt.titel import aufgaben_titel

_ARTEN = ("neu", "geaendert", "textkorrektur", "geloescht")


class _Katalog(Protocol):
    def hat_revision(self, course_id: str, revision: int) -> bool: ...


def uebungen_bereit(store: WerkstattStore, katalog: _Katalog, course_id: str) -> bool:
    """Whether the newest release has its practice catalog; one missing for an older release does
    not count, and without a release nothing is missing."""
    letzte = store.freigabe_letzte_freigegebene(course_id)
    return letzte is None or katalog.hat_revision(course_id, letzte["learnhouse_revision"])


def freigabe_ansicht(berechnung: Berechnung, *, uebungen_fehlen: bool) -> dict[str, Any]:
    """Titles and numbers are those of the course as it was compared, whatever happened since.
    Keys of LearnHouse entries stay here."""
    vergleich = berechnung.vergleich
    reihenfolge = vergleich.get("reihenfolge")
    return {
        "letzte": berechnung.letzte,
        "freigebbar": not berechnung.blockiert and not berechnung.nichts_zu_veroeffentlichen,
        "blockiert": berechnung.blockiert,
        "nichts_geaendert": berechnung.nichts_zu_veroeffentlichen,
        "uebungen_fehlen": uebungen_fehlen,
        "titel": vergleich.get("titel"),
        "fach": (
            {"alt": vergleich["fach_vorher"], "neu": vergleich["fach"]}
            if "fach_vorher" in vergleich else None
        ),
        "reihenfolge": reihenfolge and {
            seite: [
                {"kapitel": k["kapitel"], "aufgaben": [a["titel"] for a in k["aufgaben"]]}
                for k in kapitel
            ]
            for seite, kapitel in reihenfolge.items()
        },
        "aufgaben": _aufgaben(vergleich, berechnung.kurs),
        "unveraendert": vergleich["unveraendert"],
        "lektionen_weg": [
            {"titel": e["titel"], "zusammengefuehrt": woher == "zusammengefuehrt"}
            for woher in ("offline", "zusammengefuehrt")
            for e in vergleich[woher] if e["art"] == "lesson"
        ],
        "code_regeln": _code_regeln(vergleich),
        "befunde": [
            {"text": b["text"], "blockiert": b["blockierend"], "task_id": b["task_id"]}
            for b in berechnung.befunde
        ],
    }


def _aufgaben(vergleich: dict[str, Any], kurs: dict[str, Any]) -> list[dict[str, Any]]:
    """`fassung_alt` is None exactly for "neu", `nummer` and `fassung_neu` exactly for "geloescht":
    also for an unreadable task, which is still in the course but would go offline."""
    aufgaben = {a["task_id"]: a for a in kurs["aufgaben"]}
    sichtbar = [a["task_id"] for a in kurs["aufgaben"] if not a["deleted"]]
    mathe = vergleich["fach"] == "mathe"  # then chapters are published, and named above, without LaTeX
    nummern = {task_id: nummer for nummer, task_id in enumerate(sichtbar, start=1)}
    return [
        {
            "art": art, "task_id": e["task_id"],
            "titel": aufgaben_titel(aufgaben.get(e["task_id"]) or {
                "summary": e["summary"], "chapter_title": e["kapitel"], "fassungen": [],
            }),
            "nummer": None if art == "geloescht" else nummern[e["task_id"]],
            "kapitel": klartext(e["kapitel"]) if mathe else e["kapitel"],
            "fassung_alt": e["fassung_alt"], "fassung_neu": e["fassung_neu"],
        }
        for art in _ARTEN for e in vergleich[art]
    ]


def _code_regeln(vergleich: dict[str, Any]) -> list[dict[str, str]]:
    if "code_regeln_vorher" not in vergleich:
        return []
    alt, neu = vergleich["code_regeln_vorher"], vergleich.get("code_regeln", {})
    return [
        {"text": ERLAUBNIS_WORT[e], "alt": REGEL_WORT[alt.get(e, "mit_frage")],
         "neu": REGEL_WORT[neu.get(e, "mit_frage")]}
        for e in ERLAUBNISSE if alt.get(e) != neu.get(e)
    ]
