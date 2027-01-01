"""Freigabe vorbereiten: Manifest, Vergleich mit der letzten Freigabe, kursweite Regeln."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

from spaces.learning.services.course_factory.schemas import CourseDraft
from spaces.learning.services.db.models import Base
from spaces.learning.services.werkstatt.befunde import Quellen, aktuelle_befunde
from spaces.learning.services.werkstatt.freigabe import (
    freigabe_ausfuehren,
    freigabe_berechnen,
    freigabe_speichern,
    freigabe_vorbereiten,
    hat_aenderungen,
    loesung_hash,
)
from spaces.learning.services.werkstatt.models import WerkstattAufgabe, WerkstattFreigabe
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.tests.unit.test_werkstatt_uebernahme import COURSE as FABRIKKURS
from spaces.learning.tests.unit.test_werkstatt_uebernahme import _draft, _setup, _uebernehmen

COURSE = "c1"
QUELLEN = Quellen((), ())  # readable, without chunk texts: no command is judged


def _store(tmp_path: Path) -> WerkstattStore:
    engine = create_engine(f"sqlite:///{tmp_path / 'freigabe.db'}")
    Base.metadata.create_all(engine)
    s = WerkstattStore(sessionmaker(bind=engine, expire_on_commit=False))
    s.kurs_anlegen(
        COURSE, title="Terminal", audience="Einsteiger", default_kind="quiz",
        outcomes=["Befehle eingeben"], source_provenance=[], owner_ref="kursleitung-a",
    )
    return s


def _quiz(frage: str = "Welcher Befehl listet Dateien auf?", richtig: str = "a") -> dict[str, Any]:
    return {
        "kind": "quiz", "prompt": frage, "concept_ids": ["k1"],
        "options": [{"option_id": "a", "text": "ls"}, {"option_id": "b", "text": "cd"}],
        "correct_option_ids": [richtig],
        "lektion": {
            "title": "Dateien", "concept_ids": ["k1"],
            "body": "Mit ls zeigen Sie die Dateien eines Ordners an.",
        },
    }


ZITAT = {
    "citation_id": "1" * 36, "source_id": "2" * 36, "source_revision": 1, "chunk_id": "3" * 36,
    "content_hash": "a" * 64, "locator": {"page": 1},
}


def _raten() -> dict[str, Any]:
    """Two of three options are right."""
    return _quiz() | {"options": [{"option_id": x, "text": f"Option {x}"} for x in "abc"],
                      "correct_option_ids": ["a", "b"]}


def _aufgabe(s: WerkstattStore, content: dict[str, Any] | None, *, kapitel: str = "Kapitel 1",
             findings: list[dict[str, str]] | None = None, summary: str | None = None) -> str:
    t = s.aufgabe_anlegen(COURSE, chapter_title=kapitel, summary=summary or f"Aufgabe {kapitel}")
    if content is not None:
        s.fassung_anlegen(
            t["task_id"], content=content, based_on=None, author_ref="kursleitung-a",
            reason="neu", art="neu", findings=findings or [],
        )
    return t["task_id"]


def _neue_fassung(s: WerkstattStore, task_id: str, content: dict[str, Any], art: str = "neu") -> None:
    s.fassung_anlegen(
        task_id, content=content, based_on=s.neueste(task_id)["number"],
        author_ref="kursleitung-a", reason="r", art=art, findings=[],
    )


def _vorbereiten(s: WerkstattStore, revision: int = 1) -> dict[str, Any]:
    return freigabe_vorbereiten(
        s, COURSE, autor="kursleitung-a", learnhouse_revision=revision, quellen=QUELLEN
    )


def _freigeben(s: WerkstattStore, freigabe_id: str) -> None:
    # Task 5 adds the real "mark freigegeben"; here the row is flipped directly.
    with s._sessions.begin() as session:
        session.execute(
            update(WerkstattFreigabe).where(WerkstattFreigabe.id == freigabe_id)
            .values(zustand="freigegeben")
        )


def test_erste_freigabe_ist_alles_neu(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    t2 = _aufgabe(s, _quiz("Wie wechselt man den Ordner?", "b"))
    r = _vorbereiten(s)
    assert r["nummer"] == 1
    assert [e["task_id"] for e in r["vergleich"]["neu"]] == [t1, t2]
    assert r["vergleich"]["geaendert"] == [] and r["vergleich"]["unveraendert"] == 0
    assert r["blockiert"] is False and r["nichts_zu_veroeffentlichen"] is False
    eintrag = r["vergleich"]["neu"][0]
    assert eintrag["kapitel"] == "Kapitel 1" and eintrag["summary"] == "Aufgabe Kapitel 1"
    assert eintrag["fassung_neu"] == 1 and eintrag["fassung_alt"] is None
    offen = s.freigabe_offene(COURSE)
    assert offen["id"] == r["freigabe_id"] and offen["zustand"] == "angefordert"
    assert offen["learnhouse_revision_vorher"] == 1
    m = offen["manifest"][0]
    assert m["task_id"] == t1 and m["fassung"] == 1 and m["aufgaben_key"] == f"werkstatt:{t1}"
    assert m["lektion_key"] == f"werkstatt:{t1}:lektion" and m["position"] == 0
    assert len(m["loesung_hash"]) == 64


def test_fach_wird_festgehalten_aber_nicht_gezeigt(tmp_path):
    s = _store(tmp_path)
    s.kurs_aendern(COURSE, fach="consulting")
    _aufgabe(s, _quiz())
    r = _vorbereiten(s)
    assert "fach" not in r["vergleich"]
    assert "titel_stand" not in r["vergleich"]
    assert s.freigabe(r["freigabe_id"])["vergleich"] == {
        **r["vergleich"], "fach": "consulting", "titel_stand": "Terminal"}


# A command with an empty blank: valid when it was stored, unreadable today.
_UNLESBAR = {
    "kind": "cloze", "prompt": "Ergänzen Sie den Befehl.", "concept_ids": ["k1"], "shell": "powershell",
    "template": "{{b1}} Dokumente", "blanks": [{"blank_id": "b1", "accepted": [" "]}],
    "lektion": {"title": "Ordner wechseln", "concept_ids": ["k1"], "body": "Mit cd wechseln Sie den Ordner."},
}


def _berichtigt() -> dict[str, Any]:
    return {**_UNLESBAR, "blanks": [{"blank_id": "b1", "accepted": ["cd"]}], "lektion": None}


def _unlesbar_freigegeben(s: WerkstattStore) -> str:
    """A task whose released version no longer fits the schema."""
    t1 = _aufgabe(s, _UNLESBAR)
    angelegt = s.freigabe_anlegen(
        COURSE, vergleich={}, befunde=[], learnhouse_revision_vorher=1, autor="kursleitung-a",
        manifest=[{"task_id": t1, "fassung": 1, "loesung_hash": "0" * 64, "inhalt_hash": "1" * 64,
                   "kapitel": "Kapitel 1", "position": 0, "aufgaben_key": f"werkstatt:{t1}",
                   "lektion_key": f"werkstatt:{t1}:lektion"}],
    )
    _freigeben(s, angelegt["id"])
    return t1


def _unlesbar_uebernommen(s: WerkstattStore) -> str:
    t1 = s.aufgabe_anlegen(COURSE, chapter_title="Kapitel 1", summary="Aufgabe Kapitel 1")["task_id"]
    s.fassung_anlegen(t1, content=_UNLESBAR, based_on=None, author_ref="kursleitung-a", reason="r",
                      art="uebernommen", findings=[])
    s.herkunft_setzen({t1: ("fabrik-a", "fabrik-l")})
    return t1


@pytest.mark.parametrize("anlegen, lektion", [
    (_unlesbar_freigegeben, "werkstatt:{}:lektion"), (_unlesbar_uebernommen, "fabrik-l"),
], ids=["freigegeben", "uebernommen"])
def test_unlesbare_fruehere_fassung_haelt_den_kurs_nicht_auf(tmp_path, anlegen, lektion):
    s = _store(tmp_path)
    t1 = anlegen(s)
    _aufgabe(s, _quiz("Zweite Frage?"))
    # Still the newest version: named and blocking, not an error.
    r = _vorbereiten(s)
    (b,) = _befund(r, "aufgabe_mit_befunden")
    assert b["task_id"] == t1 and r["blockiert"] is True
    assert b["text"].endswith("nicht veröffentlicht werden. Eine Lücke hat keine zulässige Antwort.")
    # Corrected, it counts as changed, and what the old one put online is still known.
    _neue_fassung(s, t1, _berichtigt())
    r = _vorbereiten(s)
    assert r["blockiert"] is False, r["befunde"]
    assert [(e["task_id"], e["fassung_alt"], e["fassung_neu"]) for e in r["vergleich"]["geaendert"]] == [(t1, 1, 2)]
    assert r["vergleich"]["offline"] == [
        {"key": lektion.format(t1), "art": "lesson", "titel": "Ordner wechseln"}]
    # Deleting it instead works as well.
    s.aufgabe_loeschen(t1, author_ref="kursleitung-a")
    assert _vorbereiten(s)["blockiert"] is False


def test_textkorrektur_und_neu_werden_getrennt(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    t2 = _aufgabe(s, _quiz("Zweite Frage?"))
    t3 = _aufgabe(s, _quiz("Dritte Frage?"))
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    _neue_fassung(s, t1, _quiz("Welcher Befehl zeigt Dateien an?"), "textkorrektur")
    _neue_fassung(s, t2, _quiz("Zweite Frage?", richtig="b"))
    r = _vorbereiten(s)
    assert r["nummer"] == 2
    assert [(e["task_id"], e["fassung_alt"], e["fassung_neu"]) for e in r["vergleich"]["textkorrektur"]] == [(t1, 1, 2)]
    assert [(e["task_id"], e["fassung_alt"], e["fassung_neu"]) for e in r["vergleich"]["geaendert"]] == [(t2, 1, 2)]
    assert r["vergleich"]["unveraendert"] == 1 and r["vergleich"]["neu"] == []
    assert t3 not in [e["task_id"] for k in ("neu", "geaendert", "textkorrektur") for e in r["vergleich"][k]]
    assert r["nichts_zu_veroeffentlichen"] is False


def test_geloeschte_aufgabe_erscheint_im_vergleich(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    _aufgabe(s, _quiz("Zweite Frage?"))
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    s.aufgabe_loeschen(t1, author_ref="kursleitung-a")
    r = _vorbereiten(s)
    assert [e["task_id"] for e in r["vergleich"]["geloescht"]] == [t1]
    g = r["vergleich"]["geloescht"][0]
    assert g["kapitel"] == "Kapitel 1" and g["summary"] == "Aufgabe Kapitel 1" and g["fassung_alt"] == 1
    assert g["fassung_neu"] is None
    assert r["nichts_zu_veroeffentlichen"] is False
    assert t1 not in [m["task_id"] for m in s.freigabe_offene(COURSE)["manifest"]]


def test_unveraenderter_stand_ist_nichts_zu_veroeffentlichen(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    _aufgabe(s, _quiz("Zweite Frage?"))
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    r = _vorbereiten(s)
    assert r["vergleich"]["unveraendert"] == 2
    assert all(r["vergleich"][k] == [] for k in ("neu", "geaendert", "textkorrektur", "geloescht"))
    assert r["nichts_zu_veroeffentlichen"] is True and r["blockiert"] is False


def test_aufgabe_mit_befund_blockiert(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz(), findings=[{"code": "pruefer_raten", "text": "Raten moeglich."}])
    r = _vorbereiten(s)
    assert r["blockiert"] is True
    b = [x for x in r["befunde"] if x["code"] == "aufgabe_mit_befunden"]
    assert len(b) == 1 and b[0]["task_id"] == t1 and "Raten moeglich." in b[0]["text"]


def test_befund_ohne_blockade_blockiert_nicht(tmp_path):
    s = _store(tmp_path)
    duenn = _quiz()
    duenn["lektion"]["claims"] = [{"claim_id": "c1", "citation_ids": [ZITAT["citation_id"]],
                                   "text": "Versteckte Eintraege erscheinen erst mit einem Schalter."}]
    duenn["zitate"] = [ZITAT]
    t = _aufgabe(s, duenn)
    befunde = aktuelle_befunde(s.neueste(t), [], fach="terminal", quellen=QUELLEN)
    assert [b["code"] for b in befunde] == ["lesson_body_thin"]
    assert _vorbereiten(s)["blockiert"] is False


def test_aufgabe_ohne_fassung_blockiert(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    leer = _aufgabe(s, None)
    r = _vorbereiten(s)
    assert r["blockiert"] is True
    b = [x for x in r["befunde"] if x["code"] == "aufgabe_ohne_fassung"]
    assert [x["task_id"] for x in b] == [leer]
    assert leer not in [m["task_id"] for m in s.freigabe_offene(COURSE)["manifest"]]


def test_kurs_ohne_aufgaben_blockiert(tmp_path):
    s = _store(tmp_path)
    r = _vorbereiten(s)
    assert r["blockiert"] is True and [x["code"] for x in r["befunde"]] == ["kurs_ohne_aufgaben"]


def test_kursweite_regeln_laufen_mit(tmp_path):
    s = _store(tmp_path)
    b = _quiz("Zweite Frage?")
    b["lektion"]["body"] = "Dazu sagen wir, dass du cd verwenden kannst."
    _aufgabe(s, _quiz())
    _aufgabe(s, b)
    r = _vorbereiten(s)
    assert "address_mixed" in [x["code"] for x in r["befunde"]]
    assert r["blockiert"] is True


def test_neue_anforderung_verwirft_die_alte(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    erste = _vorbereiten(s)
    zweite = _vorbereiten(s)
    assert (erste["nummer"], zweite["nummer"]) == (1, 2)
    assert s.freigabe(erste["freigabe_id"])["zustand"] == "verworfen"
    assert s.freigabe_offene(COURSE)["id"] == zweite["freigabe_id"]
    # discarded ones still count for the number
    assert _vorbereiten(s)["nummer"] == 3


def test_vergleich_geht_gegen_letzte_freigegebene_nicht_gegen_verworfene(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    _vorbereiten(s)  # verworfen by the next one, never freigegeben
    r = _vorbereiten(s)
    assert [e["task_id"] for e in r["vergleich"]["neu"]] == [t1]


def test_loesung_hash_gleich_bei_textkorrektur():
    assert loesung_hash(_quiz()) == loesung_hash(_quiz("Welcher Befehl zeigt Dateien an?"))
    assert loesung_hash(_quiz()) != loesung_hash(_quiz(richtig="b"))
    anders = _quiz()
    anders["options"] = list(reversed(anders["options"]))
    assert loesung_hash(anders) == loesung_hash(_quiz())


def _befund(r: dict[str, Any], code: str) -> list[dict[str, Any]]:
    return [b for b in r["befunde"] if b["code"] == code]


def test_konzept_ohne_lektion_ist_hinweis_nicht_sperre(tmp_path):
    s = _store(tmp_path)
    ohne_lektion = _quiz()
    ohne_lektion.pop("lektion")
    ohne_lektion["concept_ids"] = ["k-ohne"]
    _aufgabe(s, _quiz())
    _aufgabe(s, ohne_lektion)
    r = _vorbereiten(s)
    b = _befund(r, "concept_missing_lesson")
    assert len(b) == 1 and "k-ohne" in b[0]["text"] and b[0]["blockierend"] is False
    assert r["blockiert"] is False


def test_typverteilung_ist_hinweis(tmp_path):
    s = _store(tmp_path)
    for i in range(4):
        _aufgabe(s, _quiz(f"Frage {i}?"))
    r = _vorbereiten(s)
    b = _befund(r, "task_type_distribution")
    assert len(b) == 1 and b[0]["blockierend"] is False
    assert "quiz" in b[0]["text"] and "100" in b[0]["text"]
    assert r["blockiert"] is False


def test_du_anrede_sperrt_die_freigabe(tmp_path):
    s = _store(tmp_path)
    b = _quiz("Zweite Frage?")
    b["lektion"]["body"] = "Dazu sagen wir, dass du cd verwenden kannst."
    _aufgabe(s, _quiz())
    _aufgabe(s, b)
    r = _vorbereiten(s)
    assert _befund(r, "address_mixed")[0]["blockierend"] is True
    assert r["blockiert"] is True


def test_aufgabenbefund_ist_blockierend_markiert(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _raten())
    assert _befund(_vorbereiten(s), "aufgabe_mit_befunden")[0]["blockierend"] is True


def test_zurueckgeholt_auf_freigegebenen_stand_ist_unveraendert(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    _neue_fassung(s, t1, _quiz(richtig="b"))
    s.zurueckholen(t1, 1, author_ref="kursleitung-a", findings=[])
    r = _vorbereiten(s)
    assert s.neueste(t1)["number"] == 3
    assert r["vergleich"]["unveraendert"] == 1
    assert all(r["vergleich"][k] == [] for k in ("neu", "geaendert", "textkorrektur", "geloescht"))
    assert r["nichts_zu_veroeffentlichen"] is True


def test_zurueckgeholt_nach_loeschen_mit_freigegebenem_inhalt_ist_unveraendert(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    s.aufgabe_loeschen(t1, author_ref="kursleitung-a")
    s.zurueckholen(t1, 1, author_ref="kursleitung-a", findings=[])
    r = _vorbereiten(s)
    assert r["vergleich"]["unveraendert"] == 1 and r["nichts_zu_veroeffentlichen"] is True


def test_textkorrektur_bleibt_textkorrektur_mit_inhalts_hash(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    _neue_fassung(s, t1, _quiz("Anderer Wortlaut?"), "textkorrektur")
    r = _vorbereiten(s)
    assert [e["task_id"] for e in r["vergleich"]["textkorrektur"]] == [t1]
    assert len(s.freigabe_offene(COURSE)["manifest"][0]["inhalt_hash"]) == 64


def test_ungueltiger_inhalt_blockiert_und_fehlt_im_manifest(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    kaputt = _aufgabe(s, {"kind": "exercise", "prompt": "kein gueltiger Typ"})
    r = _vorbereiten(s)
    b = _befund(r, "aufgabe_mit_befunden")
    assert [x["task_id"] for x in b] == [kaputt] and "ungültig" in b[0]["text"]
    assert b[0]["blockierend"] is True and r["blockiert"] is True
    assert kaputt not in [m["task_id"] for m in s.freigabe_offene(COURSE)["manifest"]]


def test_nummernkollision_wird_einmal_wiederholt(tmp_path, monkeypatch):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    _vorbereiten(s)
    echte = s._naechste_nummer
    aufrufe: list[int] = []

    def veraltet(session, course_id):
        aufrufe.append(1)
        return 1 if len(aufrufe) == 1 else echte(session, course_id)

    monkeypatch.setattr(s, "_naechste_nummer", veraltet)
    assert _vorbereiten(s)["nummer"] == 2 and len(aufrufe) == 2


def test_du_anrede_nennt_die_aufgabe(tmp_path):
    s = _store(tmp_path)
    b = _quiz("Zweite Frage?")
    b["lektion"]["body"] = "Dazu sagen wir, dass du cd verwenden kannst."
    _aufgabe(s, _quiz(), kapitel="Kapitel 1")
    t_du = _aufgabe(s, b, kapitel="Kapitel 2")
    (befund,) = _befund(_vorbereiten(s), "address_mixed")
    assert befund["task_id"] == t_du and befund["blockierend"] is True
    assert "Aufgabe Kapitel 2" in befund["text"]


def test_geloeschte_lektionstraegerin_erscheint_in_offline(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    _aufgabe(s, _quiz("Zweite Frage?"))
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    s.aufgabe_loeschen(t1, author_ref="kursleitung-a")
    r = _vorbereiten(s)
    assert r["vergleich"]["offline"] == [
        {"key": f"werkstatt:{t1}:lektion", "art": "lesson", "titel": "Dateien"},
        {"key": f"werkstatt:{t1}", "art": "task", "titel": "Welcher Befehl listet Dateien auf?"},
    ]
    assert r["blockiert"] is False


def test_entfernte_lektion_geht_offline_die_aufgabe_nicht(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    ohne = _quiz()
    ohne.pop("lektion")
    _neue_fassung(s, t1, ohne, "textkorrektur")
    r = _vorbereiten(s)
    assert r["vergleich"]["offline"] == [
        {"key": f"werkstatt:{t1}:lektion", "art": "lesson", "titel": "Dateien"},
    ]


def test_ohne_entfernte_schluessel_ist_offline_leer(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    assert _vorbereiten(s)["vergleich"]["offline"] == []
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    _neue_fassung(s, t1, _quiz(richtig="b"))
    assert _vorbereiten(s)["vergleich"]["offline"] == []


def test_dauerhafte_nummernkollision_meldet_freigabe_gleichzeitig(tmp_path, monkeypatch):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    _vorbereiten(s)
    monkeypatch.setattr(s, "_naechste_nummer", lambda session, course_id: 1)
    with pytest.raises(ValueError, match="freigabe_gleichzeitig"):
        _vorbereiten(s)
    assert s.freigabe_offene(COURSE)["nummer"] == 1  # nothing was discarded by the failed try


def test_neu_ausliefern_macht_unveraenderten_kurs_freigebbar(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    ohne = _vorbereiten(s)
    assert ohne["nichts_zu_veroeffentlichen"] is True and "neu_ausliefern" not in ohne["vergleich"]
    r = freigabe_vorbereiten(
        s, COURSE, autor="kursleitung-a", learnhouse_revision=1, neu_ausliefern=True, quellen=QUELLEN
    )
    assert r["nichts_zu_veroeffentlichen"] is False and r["blockiert"] is False
    assert r["vergleich"]["neu_ausliefern"] is True
    assert s.freigabe(r["freigabe_id"])["vergleich"]["neu_ausliefern"] is True


def test_neu_ausliefern_ist_wirkungslos_wenn_sich_etwas_aendert(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    r = freigabe_vorbereiten(
        s, COURSE, autor="kursleitung-a", learnhouse_revision=1, neu_ausliefern=True, quellen=QUELLEN
    )
    assert r["nichts_zu_veroeffentlichen"] is False and "neu_ausliefern" not in r["vergleich"]


def _code(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "code", "prompt": "Geben Sie die Summe der Zahlen aus der Eingabe aus.", "concept_ids": ["k1"],
        "sprache": "python", "musterloesung": "import sys\nprint(sum(map(int, sys.stdin.read().split())))",
        "tests": [{"name": "drei Zahlen", "eingabe": "3 4 5", "erwartet": "12"}],
        "expected_answer": "Liest die Zahlen und gibt ihre Summe aus.",
        "rubric": [{"criterion_id": "r1", "description": "Summe stimmt", "points": 2}],
        "lektion": {"title": "Summen", "concept_ids": ["k1"], "body": "Eine Summe addiert alle Zahlen einer Liste."},
        "citation_ids": [ZITAT["citation_id"]], "zitate": [ZITAT],
    }
    base.update(over)
    return base


def _code_lauf(**over: Any) -> dict[str, Any]:
    from spaces.learning.services.evaluation.code_tests import Testfall, fingerabdruck

    c = _code()
    return {"fingerabdruck": fingerabdruck(c["sprache"], c["musterloesung"], [Testfall(**t) for t in c["tests"]]),
            "bestanden": True, "fehlgeschlagen": [], **over}


def test_ungepruefte_programmieraufgabe_sperrt_auch_ohne_gespeicherten_befund(tmp_path):
    # Eine zurueckgeholte Fassung traegt keine Befunde: die Freigabe rechnet die Sperre aus dem Inhalt neu.
    s = _store(tmp_path)
    t1 = _aufgabe(s, _code(), findings=[])
    r = _vorbereiten(s)
    assert r["blockiert"] is True
    b = _befund(r, "aufgabe_mit_befunden")
    assert len(b) == 1 and b[0]["task_id"] == t1 and "Testlauf" in b[0]["text"]


def test_gepruefte_programmieraufgabe_ist_freigebbar_gescheiterte_nicht(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _code(testlauf=_code_lauf()), findings=[])
    assert _vorbereiten(s)["blockiert"] is False

    (tmp_path / "b").mkdir()
    s2 = _store(tmp_path / "b")
    _aufgabe(s2, _code(testlauf=_code_lauf(bestanden=False, fehlgeschlagen=["drei Zahlen"])), findings=[])
    r = _vorbereiten(s2)
    assert r["blockiert"] is True and "Musterlösung besteht nicht" in _befund(r, "aufgabe_mit_befunden")[0]["text"]


_ZAHL_FALSCH = {"kind": "number", "prompt": "Berechnen Sie die Summe von 2 und 3.", "concept_ids": ["k1"],
                "value": 6.0, "rechnung": "2+3"}
_RECHNEN = "spaces.learning.services.werkstatt.pruefung.nachrechnen"  # a child process: not needed here
_LUECKE_LEER = {"kind": "cloze", "prompt": "Ergänzen Sie den Befehl.", "concept_ids": ["k1"],
                "template": "{{b1}} listet Dateien auf.", "blanks": [{"blank_id": "b1", "accepted": [" "]}]}


@pytest.mark.parametrize("inhalt, text", [
    (_raten(), "Alle Optionen bis auf eine"), (_ZAHL_FALSCH, "Ergebnis der Rechnung"),
    (_LUECKE_LEER, "keine zulässige Antwort"),
], ids=["quiz", "number", "cloze"])
def test_freigabe_sperrt_zurueckgeholte_mit_altem_befund(tmp_path, monkeypatch, inhalt, text):
    monkeypatch.setattr(_RECHNEN, lambda rechnung: 5.0)
    s = _store(tmp_path)
    t1 = _aufgabe(s, inhalt)
    _neue_fassung(s, t1, _quiz())
    assert _vorbereiten(s)["blockiert"] is False
    # As versions brought back before the re-check were stored: without any finding.
    s.zurueckholen(t1, 1, author_ref="kursleitung-a", findings=[])
    r = _vorbereiten(s)
    assert r["blockiert"] is True
    (b,) = _befund(r, "aufgabe_mit_befunden")
    assert b["task_id"] == t1 and b["blockierend"] is True and text in b["text"]


def test_zurueckgeholte_mit_befund_des_pruefers_sperrt(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz(), findings=[{"code": "pruefer_x", "text": "Fachlich falsch."}])
    _neue_fassung(s, t1, _quiz("Andere Frage?"))
    s.zurueckholen(t1, 1, author_ref="kursleitung-a", findings=[])
    (b,) = _befund(_vorbereiten(s), "aufgabe_mit_befunden")
    assert "Fachlich falsch." in b["text"]


def test_freigabe_mit_geprueftem_kurs_bleibt_frei(tmp_path, monkeypatch):
    monkeypatch.setattr(_RECHNEN, lambda rechnung: 5.0)
    s = _store(tmp_path)
    # A finding stored by an older rule no longer counts once the content passes.
    _aufgabe(s, _quiz(), findings=[{"code": "quiz_all_but_one", "text": "veraltet"}])
    _aufgabe(s, {**_ZAHL_FALSCH, "value": 5.0})
    _aufgabe(s, _code(testlauf=_code_lauf()))
    r = _vorbereiten(s)
    assert r["blockiert"] is False and _befund(r, "aufgabe_mit_befunden") == []


def test_ohne_lesbare_quellen_sperrt_die_lektion_im_terminal_kurs(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    ohne = _quiz("Zweite Frage?")
    ohne.pop("lektion")
    _aufgabe(s, ohne)
    r = freigabe_vorbereiten(s, COURSE, autor="kursleitung-a", learnhouse_revision=1, quellen=None)
    (b,) = _befund(r, "aufgabe_mit_befunden")
    assert b["task_id"] == t1 and "Quellen des Kurses" in b["text"] and r["blockiert"] is True


# Title, fach and order are part of the comparison; computing it writes nothing.


def _berechnen(s: WerkstattStore, kurs: str = COURSE, titel: str | None = "Terminal", **extra: Any):
    return freigabe_berechnen(s, kurs, learnhouse_titel=titel, quellen=QUELLEN, **extra)


def _online(tmp_path: Path, *kapitel: str) -> tuple[WerkstattStore, list[str]]:
    """A released course with one task per named chapter."""
    s = _store(tmp_path)
    ids = [_aufgabe(s, _quiz(f"Frage {i}?"), kapitel=k) for i, k in enumerate(kapitel or ("Kapitel 1",))]
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    return s, ids


def _folge(kapitel: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
    return [(k["kapitel"], [a["task_id"] for a in k["aufgaben"]]) for k in kapitel]


def test_nur_der_titel_ist_etwas_zu_veroeffentlichen(tmp_path):
    s, _ = _online(tmp_path)
    s.kurs_aendern(COURSE, title=" PowerShell ")
    b = _berechnen(s, titel="Terminal ")
    assert b.vergleich["titel"] == {"alt": "Terminal", "neu": "PowerShell"}
    assert b.vergleich["titel_stand"] == " PowerShell "
    assert b.nichts_zu_veroeffentlichen is False and b.blockiert is False


def test_gleicher_oder_unbekannter_titel_ist_kein_eintrag(tmp_path):
    s, _ = _online(tmp_path)
    s.kurs_aendern(COURSE, title="  Terminal ")
    for titel in ("Terminal", "Terminal  ", None):
        b = _berechnen(s, titel=titel)
        assert "titel" not in b.vergleich and b.nichts_zu_veroeffentlichen is True


def test_mathe_titel_wird_als_klartext_verglichen(tmp_path):
    s = _store(tmp_path)
    s.kurs_aendern(COURSE, title="Die Funktion $x^2$", fach="mathe")
    _aufgabe(s, _quiz())
    assert "titel" not in _berechnen(s, titel="Die Funktion x²").vergleich
    assert _berechnen(s, titel="Funktionen").vergleich["titel"] == {"alt": "Funktionen", "neu": "Die Funktion x²"}
    s.kurs_aendern(COURSE, fach="terminal")
    assert _berechnen(s, titel="Funktionen").vergleich["titel"]["neu"] == "Die Funktion $x^2$"


@pytest.mark.parametrize("titel, fach, gesperrt", [
    ("   ", "terminal", True), ("$ $", "mathe", True), ("x" * 501, "terminal", True),
    (" " + "x" * 500 + " ", "terminal", False),
], ids=["leer", "leere_formel", "zu_lang", "gerade_noch"])
def test_ungueltiger_titel_sperrt(tmp_path, titel, fach, gesperrt):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    s.kurs_aendern(COURSE, title=titel, fach=fach)
    r = _vorbereiten(s)
    assert r["blockiert"] is gesperrt
    assert _befund(r, "titel_ungueltig") == ([{
        "code": "titel_ungueltig", "task_id": None, "blockierend": True,
        "text": "Der Kurs braucht einen Titel mit höchstens 500 Zeichen.",
    }] if gesperrt else [])


def test_nur_die_reihenfolge_ist_etwas_zu_veroeffentlichen(tmp_path):
    s, (a, b, c) = _online(tmp_path, "Eins", "Eins", "Zwei")
    s.reihenfolge_setzen(COURSE, [c, b, a])
    r = _berechnen(s)
    assert _folge(r.vergleich["reihenfolge"]["vorher"]) == [("Eins", [a, b]), ("Zwei", [c])]
    assert _folge(r.vergleich["reihenfolge"]["jetzt"]) == [("Zwei", [c]), ("Eins", [b, a])]
    assert r.vergleich["reihenfolge"]["jetzt"][0]["aufgaben"] == [{"task_id": c, "titel": "Aufgabe Zwei"}]
    assert r.vergleich["unveraendert"] == 3 and r.nichts_zu_veroeffentlichen is False


def test_reihenfolge_vergleicht_kapitel_wie_veroeffentlicht(tmp_path):
    # Both orders publish the same: one chapter "Eins" with a and c, then "Zwei".
    s, (a, b, c) = _online(tmp_path, "Eins", "Zwei", "Eins")
    assert [x["task_id"] for x in s.kurs(COURSE)["aufgaben"]] == [a, c, b]
    s.reihenfolge_setzen(COURSE, [a, b, c])
    r = _berechnen(s)
    assert "reihenfolge" not in r.vergleich and r.nichts_zu_veroeffentlichen is True


def test_nur_ein_kapitelname_ist_etwas_zu_veroeffentlichen(tmp_path):
    s, (a, b) = _online(tmp_path, "Eins", "Zwei")
    with s._sessions.begin() as session:
        session.execute(update(WerkstattAufgabe).where(WerkstattAufgabe.task_id == b).values(chapter_title="Drei"))
    r = _berechnen(s)
    assert _folge(r.vergleich["reihenfolge"]["vorher"]) == [("Eins", [a]), ("Zwei", [b])]
    assert _folge(r.vergleich["reihenfolge"]["jetzt"]) == [("Eins", [a]), ("Drei", [b])]
    assert r.nichts_zu_veroeffentlichen is False


def test_geloeschte_oder_neue_aufgabe_allein_ist_keine_reihenfolge(tmp_path):
    s, (a, b, _c) = _online(tmp_path, "Eins", "Zwei", "Zwei")
    s.aufgabe_loeschen(a, author_ref="kursleitung-a")
    s.aufgabe_anlegen(COURSE, chapter_title="Null", summary="nur eine Idee", position=0)
    neu = s.aufgabe_anlegen(COURSE, chapter_title="Null", summary="Neue", position=0)["task_id"]
    s.fassung_anlegen(neu, content=_quiz("Neue Frage?"), based_on=None, author_ref="kursleitung-a",
                      reason="neu", art="neu", findings=[])
    v = _berechnen(s).vergleich
    assert "reihenfolge" not in v
    assert [e["task_id"] for e in v["geloescht"]] == [a] and [e["task_id"] for e in v["neu"]] == [neu]
    # What stays in both is still compared, without the others.
    s.reihenfolge_setzen(COURSE, [x["task_id"] for x in reversed(s.kurs(COURSE)["aufgaben"])])
    folge = _berechnen(s).vergleich["reihenfolge"]
    assert _folge(folge["vorher"]) == [("Zwei", [b, _c])] and _folge(folge["jetzt"]) == [("Zwei", [_c, b])]


def test_verschraenkte_kapitel_tauschen_wenn_die_erste_aufgabe_geht(tmp_path):
    # A chapter stands where its first task stands: without it, "Zwei" really comes first online.
    s = _store(tmp_path)
    a, b, c = [_aufgabe(s, _quiz(f"Frage {k}?"), kapitel=k) for k in ("Eins", "Zwei", "Eins")]
    s.reihenfolge_setzen(COURSE, [a, b, c])
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    s.aufgabe_loeschen(a, author_ref="kursleitung-a")
    folge = _berechnen(s).vergleich["reihenfolge"]
    assert _folge(folge["vorher"]) == [("Eins", [c]), ("Zwei", [b])]
    assert _folge(folge["jetzt"]) == [("Zwei", [b]), ("Eins", [c])]


@pytest.mark.parametrize("fach", ["terminal", "mathe"])
def test_kapitelname_mit_formel_allein_ist_keine_aenderung(tmp_path, fach):
    s = _store(tmp_path)
    s.kurs_aendern(COURSE, fach=fach)
    _aufgabe(s, _quiz(), kapitel="Die Funktion $x^2$")
    _freigeben(s, _vorbereiten(s)["freigabe_id"])
    b = _berechnen(s)
    assert "reihenfolge" not in b.vergleich and b.nichts_zu_veroeffentlichen is True


def test_kapitelname_mit_formel_wechselt_mit_dem_fach(tmp_path):
    # Each side as it is published: a terminal course shows the dollars, a math course does not.
    s, (a,) = _online(tmp_path, "Die Funktion $x^2$")
    s.kurs_aendern(COURSE, fach="mathe")
    v = _berechnen(s).vergleich
    assert v["fach_vorher"] == "terminal"
    assert _folge(v["reihenfolge"]["vorher"]) == [("Die Funktion $x^2$", [a])]
    assert _folge(v["reihenfolge"]["jetzt"]) == [("Die Funktion x²", [a])]


def test_nur_das_fach_ist_etwas_zu_veroeffentlichen(tmp_path):
    s, _ = _online(tmp_path)
    s.kurs_aendern(COURSE, fach="mathe")
    r = _vorbereiten(s)
    assert (r["vergleich"]["fach_vorher"], r["vergleich"]["fach"]) == ("terminal", "mathe")
    assert "titel_stand" not in r["vergleich"]
    assert r["nichts_zu_veroeffentlichen"] is False and "reihenfolge" not in r["vergleich"]


def test_nie_veroeffentlichter_kurs_hat_weder_fach_noch_reihenfolge_vorher(tmp_path):
    s = _store(tmp_path)
    s.kurs_aendern(COURSE, fach="mathe")
    _aufgabe(s, _quiz())
    assert not {"fach_vorher", "reihenfolge"} & set(_berechnen(s).vergleich)


def test_fruehere_freigabe_ohne_die_neuen_felder_wie_bisher(tmp_path):
    s, _ = _online(tmp_path)
    with s._sessions.begin() as session:
        session.execute(update(WerkstattFreigabe).values(vergleich={}))
    s.kurs_aendern(COURSE, fach="mathe")  # that release names no fach: nothing to compare with
    r = _vorbereiten(s)
    assert r["vergleich"] == {"neu": [], "geaendert": [], "textkorrektur": [], "geloescht": [],
                              "unveraendert": 1, "offline": [], "zusammengefuehrt": []}
    assert r["nichts_zu_veroeffentlichen"] is True


@pytest.mark.asyncio
async def test_nur_umsortiert_laesst_sich_freigeben(tmp_path):
    from spaces.learning.tests.unit.test_werkstatt_freigabe_ausfuehren import FakeGateway

    s, (a, b) = _online(tmp_path, "Eins", "Eins")
    s.reihenfolge_setzen(COURSE, [b, a])
    gw = FakeGateway()
    await freigabe_ausfuehren(s, gw, _vorbereiten(s)["freigabe_id"], approval_ref="k", learnhouse_revision=1,
                              quellen=QUELLEN)
    schluessel = [e["key"] for e in gw.aufrufe[0]["kapitel"][0]["eintraege"] if e["art"] == "task"]
    assert schluessel == [f"werkstatt:{b}", f"werkstatt:{a}"]


def test_offener_auftrag_ist_ein_hinweis(tmp_path):
    s = _store(tmp_path)
    t = _aufgabe(s, _quiz())
    idee = _aufgabe(s, None, kapitel="Idee")
    auftraege = [s.auftrag_anlegen(COURSE, kind="ausformulieren", input={}, task_id=x) for x in (t, idee)]
    r = _vorbereiten(s)
    assert _befund(r, "aufgabe_in_arbeit") == [{
        "code": "aufgabe_in_arbeit", "task_id": t, "blockierend": False,
        "text": "Die Aufgabe „Aufgabe Kapitel 1“ wird gerade neu geschrieben. Freigegeben würde die Fassung davor.",
    }]
    for auftrag in auftraege:
        s.auftrag_fehler(auftrag["id"], "abgebrochen")
    assert _befund(_vorbereiten(s), "aufgabe_in_arbeit") == []


def test_befunde_nennen_die_aufgabe_ohne_artvorsatz(tmp_path):
    s = _store(tmp_path)
    vorsatz = "number: Nullstelle berechnen"
    ohne_fassung = _aufgabe(s, None, summary=vorsatz)
    in_arbeit = _aufgabe(s, _quiz("Frage 1?"), summary=vorsatz)
    s.auftrag_anlegen(COURSE, kind="ausformulieren", input={}, task_id=in_arbeit)
    offen = _aufgabe(s, _quiz("Frage 2?"), summary=vorsatz,
                     findings=[{"code": "pruefer_raten", "text": "Raten möglich."}])
    ungueltig = _aufgabe(s, _UNLESBAR, summary=vorsatz)
    du = _aufgabe(s, _quiz("Weißt du, welcher Befehl Dateien auflistet?"), summary=vorsatz)
    ohne_herkunft, geloescht = (
        s.aufgabe_anlegen(COURSE, chapter_title="Kapitel 1", summary=vorsatz)["task_id"] for _ in range(2)
    )
    for i, t in enumerate((ohne_herkunft, geloescht)):
        s.fassung_anlegen(t, content=_quiz(f"Übernommen {i}?"), based_on=None, author_ref="kursleitung-a",
                          reason="r", art="uebernommen", findings=[])
    s.aufgabe_loeschen(geloescht, author_ref="kursleitung-a")
    befunde = _berechnen(s).befunde
    for code, task_id in (
        ("aufgabe_ohne_fassung", ohne_fassung), ("aufgabe_in_arbeit", in_arbeit),
        ("aufgabe_mit_befunden", offen), ("aufgabe_mit_befunden", ungueltig), ("address_mixed", du),
        ("herkunft_fehlt", ohne_herkunft), ("herkunft_fehlt", geloescht),
    ):
        (text,) = [b["text"] for b in befunde if (b["code"], b["task_id"]) == (code, task_id)]
        assert "ufgabe „Nullstelle berechnen“" in text, (code, text)
    assert not [b["text"] for b in befunde if "number:" in b["text"]]


def test_berechnen_legt_nichts_an_und_verwirft_nichts(tmp_path):
    s, _ = _online(tmp_path)
    offen = _vorbereiten(s)["freigabe_id"]
    b = _berechnen(s, titel="Anders")
    assert [f["zustand"] for f in s.freigaben(COURSE)] == ["angefordert", "freigegeben"]
    assert s.freigabe_offene(COURSE)["id"] == offen
    # Saved is exactly what was computed.
    zeile = freigabe_speichern(s, COURSE, b, autor="kursleitung-a", learnhouse_revision=7)
    assert (zeile["manifest"], zeile["vergleich"], zeile["befunde"]) == (b.manifest, b.vergleich, b.befunde)
    assert zeile["learnhouse_revision_vorher"] == 7 and zeile["angefordert_von"] == "kursleitung-a"
    assert s.freigabe(offen)["zustand"] == "verworfen"


def test_berechnung_nennt_die_letzte_freigabe(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    assert _berechnen(s).letzte is None
    v = _vorbereiten(s)
    fertig = s.freigabe_markieren_freigegeben(v["freigabe_id"], learnhouse_revision=2, approval_ref="k")
    assert fertig["freigegeben_at"] and _berechnen(s).letzte == fertig["freigegeben_at"]


@pytest.mark.parametrize("vergleich, erwartet", [
    ({}, False), ({"neu": [], "unveraendert": 3, "fach": "mathe", "titel_stand": "T", "code_regeln": {"daten": "nie"}}, False),
    ({"neu_ausliefern": True}, False), ({"geloescht": [{}]}, True), ({"titel": {"alt": "A", "neu": "B"}}, True),
    ({"fach_vorher": "terminal"}, True), ({"reihenfolge": {"vorher": [], "jetzt": []}}, True),
    ({"code_regeln_vorher": {}}, True), ({"reihenfolge_unbekannt": True}, True),
])
def test_hat_aenderungen(vergleich, erwartet):
    assert hat_aenderungen(vergleich) is erwartet


# Before the first release of a taken-over course, its published draft is what learners see.


def _uebernommen(tmp_path: Path, fach: str = "terminal", draft: dict[str, Any] | None = None):
    store, fake, factory = _setup(tmp_path, draft)
    _uebernehmen(store, fake, factory, katalog=None, fach=fach)
    gelesen: list[int] = []

    def entwurf() -> CourseDraft:
        gelesen.append(1)
        return CourseDraft.model_validate(fake.draft)

    return store, [a["task_id"] for a in store.kurs(FABRIKKURS)["aufgaben"]], entwurf, gelesen


def test_uebernommen_und_nur_umsortiert_ist_freigebbar(tmp_path):
    s, (t1, t2, t3), entwurf, gelesen = _uebernommen(tmp_path)
    s.reihenfolge_setzen(FABRIKKURS, [t2, t1, t3])
    b = _berechnen(s, FABRIKKURS, "Beispielkurs", entwurf=entwurf)
    folge = b.vergleich["reihenfolge"]
    assert _folge(folge["vorher"]) == [("Kapitel Eins", [t1, t2]), ("Kapitel Zwei", [t3])]
    assert _folge(folge["jetzt"]) == [("Kapitel Eins", [t2, t1]), ("Kapitel Zwei", [t3])]
    assert b.nichts_zu_veroeffentlichen is False and b.blockiert is False
    assert gelesen == [1] and b.vergleich["zusammengefuehrt"]  # both from one reading


def test_uebernommen_und_unveraendert_hat_nichts_zu_veroeffentlichen(tmp_path):
    # Two chapters of one name become one in the Werkstatt; nobody changed anything.
    draft = _draft()
    draft["chapters"].append({"chapter_id": "ch3", "title": "Kapitel Eins", "lesson_ids": ["l4"], "activity_ids": ["a4"]})
    draft["activities"].append({**draft["activities"][0], "activity_id": "a4", "chapter_id": "ch3", "prompt": "Frage a4?"})
    draft["lessons"].append({**draft["lessons"][2], "lesson_id": "l4", "chapter_id": "ch3"})
    s, ids, entwurf, _ = _uebernommen(tmp_path, draft=draft)
    b = _berechnen(s, FABRIKKURS, "Beispielkurs", entwurf=entwurf)
    assert len(ids) == 4 and b.vergleich["unveraendert"] == 4
    assert not {"titel", "fach_vorher", "reihenfolge"} & set(b.vergleich)
    assert b.nichts_zu_veroeffentlichen is True


def test_uebernommen_als_mathe_ist_freigebbar(tmp_path):
    s, _, entwurf, _ = _uebernommen(tmp_path, fach="mathe")
    b = _berechnen(s, FABRIKKURS, "Beispielkurs", entwurf=entwurf)
    assert b.vergleich["fach_vorher"] == "terminal" and "reihenfolge" not in b.vergleich
    assert b.nichts_zu_veroeffentlichen is False and b.blockiert is False


@pytest.mark.parametrize("fach", ["terminal", "mathe"])
def test_unlesbarer_entwurf_haelt_die_freigabe_nicht_auf(tmp_path, fach):
    # Whether the order changed cannot be told, so it counts as something to release.
    s, (t1, t2, t3), _, _ = _uebernommen(tmp_path, fach=fach)
    s.reihenfolge_setzen(FABRIKKURS, [t2, t1, t3])
    gelesen: list[int] = []

    def kaputt() -> CourseDraft:
        gelesen.append(1)
        raise ValueError("entwurf_nicht_lesbar")

    b = _berechnen(s, FABRIKKURS, "Beispielkurs", entwurf=kaputt)
    assert "reihenfolge" not in b.vergleich and gelesen == [1]
    assert b.vergleich["reihenfolge_unbekannt"] is True
    assert b.blockiert is False and b.nichts_zu_veroeffentlichen is False
    assert _befund({"befunde": b.befunde}, "reihenfolge_unbekannt") == [{
        "code": "reihenfolge_unbekannt", "task_id": None, "blockierend": False,
        "text": "Ob sich die Reihenfolge geändert hat, lässt sich nicht prüfen. Der veröffentlichte "
                "Entwurf ist nicht lesbar.",
    }]


def test_reihenfolge_ist_nur_vor_der_ersten_freigabe_unbekannt(tmp_path):
    s, _, entwurf, _ = _uebernommen(tmp_path)
    assert "reihenfolge_unbekannt" not in _berechnen(s, FABRIKKURS, "Beispielkurs", entwurf=entwurf).vergleich
    v = freigabe_vorbereiten(s, FABRIKKURS, autor="kursleitung-a", learnhouse_revision=1, quellen=QUELLEN)
    assert v["vergleich"]["reihenfolge_unbekannt"] is True
    _freigeben(s, v["freigabe_id"])
    b = _berechnen(s, FABRIKKURS, "Beispielkurs")
    assert "reihenfolge_unbekannt" not in b.vergleich and b.nichts_zu_veroeffentlichen is True


def test_nie_veroeffentlichter_kurs_hat_keine_unbekannte_reihenfolge(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    assert "reihenfolge_unbekannt" not in _berechnen(s).vergleich
