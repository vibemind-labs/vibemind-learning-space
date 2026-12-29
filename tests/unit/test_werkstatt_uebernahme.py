"""Takeover of a published course as Fassung 1 (fake artifact store, no real course data)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from spaces.learning.services.course_factory.models import CourseFactoryPublication
from spaces.learning.services.course_factory.schemas import CourseDraft
from spaces.learning.services.db.models import Base
from spaces.learning.services.werkstatt.models import WerkstattAufgabe, WerkstattFassung
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.services.werkstatt.uebernahme import (
    EntwurfNichtLesbar,
    NichtVeroeffentlicht,
    SchonUebernommen,
    kurs_uebernehmen,
    uebernahme_vorschau,
    uebernehmbare_kurse,
)

COURSE = "11111111-1111-4111-8111-111111111111"
JOB = "22222222-2222-4222-8222-222222222222"
SRC = "33333333-3333-4333-8333-333333333333"
HASH = "a" * 64


def _citation(n: int) -> dict[str, Any]:
    return {
        "citation_id": f"{n:036d}", "source_id": SRC, "source_revision": 1,
        "chunk_id": f"{n + 100:036d}", "content_hash": HASH, "locator": {"page": n},
    }


def _activity(aid: str, chapter: str, typ: str, cites: list[str]) -> dict[str, Any]:
    quiz = typ == "quiz"
    return {
        "activity_id": aid, "chapter_id": chapter, "type": typ, "concept_ids": ["k1"],
        "prompt": f"Frage {aid}: " + "x" * 200, "expected_answer": "" if quiz else "Antwort",
        "citation_ids": cites,
        "rubric": [] if quiz else [{"criterion_id": "r1", "description": "d", "points": 2}],
        "options": [{"option_id": "a", "text": "A"}, {"option_id": "b", "text": "B"}] if quiz else [],
        "correct_option_ids": ["a"] if quiz else [],
    }


def _draft(*, code: bool = False) -> dict[str, Any]:
    kap1 = [_activity("a1", "ch1", "quiz", [f"{1:036d}"]), _activity("a2", "ch1", "open", [])]
    kap2 = [_activity("a3", "ch2", "code" if code else "case", [f"{2:036d}"])]
    if code:
        kap2.append(_activity("a4", "ch2", "quiz", []))
    return {
        "schema_version": "course-draft-v1", "job_id": JOB, "attempt_number": 1,
        "title": "Beispielkurs", "outcomes": ["Ziel 1"],
        "source_provenance": [{"source_id": SRC, "revision": 1, "content_hash": HASH}],
        "citations": [_citation(1), _citation(2)],
        "concepts": [{"concept_id": "k1", "title": "K"}],
        "chapters": [
            {"chapter_id": "ch1", "title": "Kapitel Eins", "lesson_ids": ["l1", "l2"],
             "activity_ids": ["a1", "a2"]},
            {"chapter_id": "ch2", "title": "Kapitel Zwei", "lesson_ids": ["l3"],
             "activity_ids": [a["activity_id"] for a in kap2]},
        ],
        "lessons": [
            {"lesson_id": "l1", "chapter_id": "ch1", "title": "Lektion A", "body": "Text A",
             "concept_ids": ["k1"],
             "claims": [{"claim_id": "c1", "text": "Aussage", "citation_ids": [f"{1:036d}"]}]},
            {"lesson_id": "l2", "chapter_id": "ch1", "title": "Lektion B", "body": "Text B",
             "concept_ids": ["k1"], "claims": []},
            {"lesson_id": "l3", "chapter_id": "ch2", "title": "Lektion C", "body": "Text C",
             "concept_ids": ["k1"], "claims": []},
        ],
        "activities": kap1 + kap2,
    }


class _FakeArtifacts:
    def __init__(self, draft: dict[str, Any]) -> None:
        self.draft = draft
        self.calls: list[tuple[str, int, str]] = []

    def read_stage_output(self, job_id: str, *, attempt_number: int, stage: Any) -> dict[str, Any]:
        self.calls.append((job_id, attempt_number, stage.value))
        return {"source_verifier": {"schema_version": "x", "draft": self.draft,
                                    "unsupported_claim_ids": []}}


def _setup(tmp_path: Path, draft: dict[str, Any] | None = None, publiziert: bool = True):
    engine = create_engine(f"sqlite:///{tmp_path / 'u.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    if publiziert:
        with factory.begin() as session:
            session.add(CourseFactoryPublication(
                id=str(uuid4()), job_id=JOB, attempt_id=str(uuid4()), attempt_number=1,
                course_id=COURSE, draft_hash=HASH, learnhouse_revision=1,
                confirmation_ref="c", readback_evidence_ref="r",
            ))
    fake = _FakeArtifacts(draft or _draft())
    return WerkstattStore(factory), fake, factory


def _uebernehmen(store, fake, factory, katalog=lambda _cid, _ids: (), **over):
    return kurs_uebernehmen(
        store, fake, factory, COURSE, author_ref="kursleitung-a", quellen_laden=katalog, **over
    )


def test_uebernahme_legt_je_aktivitaet_eine_aufgabe_mit_fassung_1_an(tmp_path):
    store, fake, factory = _setup(tmp_path)
    ergebnis = _uebernehmen(store, fake, factory)
    assert ergebnis == {
        "aufgaben": 3, "kapitel": 2, "uebersprungen": 0, "uebersprungen_details": [],
        "lektionen_verloren": [],
    }
    assert fake.calls == [(JOB, 1, "verifying")]
    kurs = store.kurs(COURSE)
    assert kurs["title"] == "Beispielkurs" and kurs["outcomes"] == ["Ziel 1"]
    assert kurs["owner_ref"] == "kursleitung-a" and kurs["default_kind"] == "quiz" and kurs["audience"] == ""
    assert kurs["source_provenance"] == [{"source_id": SRC, "revision": 1, "content_hash": HASH}]
    assert [a["chapter_title"] for a in kurs["aufgaben"]] == ["Kapitel Eins"] * 2 + ["Kapitel Zwei"]
    assert all(len(a["summary"]) == 120 for a in kurs["aufgaben"])
    for a in kurs["aufgaben"]:
        fassungen = store.fassungen(a["task_id"])
        assert [(f["number"], f["based_on"], f["art"], f["author_ref"]) for f in fassungen] == [
            (1, None, "uebernommen", "kursleitung-a")
        ]
    erste = store.neueste(kurs["aufgaben"][0]["task_id"])["content"]
    assert erste["kind"] == "quiz" and erste["correct_option_ids"] == ["a"]
    assert [z["citation_id"] for z in erste["zitate"]] == [f"{1:036d}"]
    zweite = store.neueste(kurs["aufgaben"][1]["task_id"])["content"]
    assert zweite["kind"] == "open" and zweite["zitate"] == [] and zweite["expected_answer"] == "Antwort"


def test_lektion_haengt_an_erster_aufgabe_des_kapitels(tmp_path):
    store, fake, factory = _setup(tmp_path)
    _uebernehmen(store, fake, factory)
    a1, a2, a3 = (store.neueste(a["task_id"])["content"] for a in store.kurs(COURSE)["aufgaben"])
    assert a1["lektion"]["title"] == "Lektion A / Lektion B"
    assert "## Lektion A\n\nText A" in a1["lektion"]["body"] and "Text B" in a1["lektion"]["body"]
    assert [c["claim_id"] for c in a1["lektion"]["claims"]] == ["c1"]
    assert a1["lektion"]["concept_ids"] == ["k1"]
    assert a2["lektion"] is None
    assert a3["lektion"]["title"] == "Lektion C" and a3["lektion"]["body"] == "Text C"


def test_uebernahme_ist_einmalig(tmp_path):
    store, fake, factory = _setup(tmp_path)
    _uebernehmen(store, fake, factory)
    with pytest.raises(ValueError, match="schon_uebernommen"):
        _uebernehmen(store, fake, factory)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(WerkstattAufgabe)) == 3
        assert session.scalar(select(func.count()).select_from(WerkstattFassung)) == 3


def test_unveroeffentlichter_kurs_wird_abgelehnt(tmp_path):
    store, fake, factory = _setup(tmp_path, publiziert=False)
    with pytest.raises(LookupError, match="nicht_veroeffentlicht"):
        _uebernehmen(store, fake, factory)
    with pytest.raises(LookupError, match="kurs_unbekannt"):
        store.kurs(COURSE)


def test_codeaufgaben_werden_uebersprungen_und_gezaehlt(tmp_path):
    store, fake, factory = _setup(tmp_path, _draft(code=True))
    assert _uebernehmen(store, fake, factory) == {
        "aufgaben": 3, "kapitel": 2, "uebersprungen": 1,
        "uebersprungen_details": [{"activity_id": "a3", "grund": "typ_nicht_uebernehmbar"}],
        "lektionen_verloren": [],
    }
    letzte = store.neueste(store.kurs(COURSE)["aufgaben"][2]["task_id"])["content"]
    # the lesson of chapter 2 moves to its first TAKEN task, since the code task is skipped
    assert letzte["kind"] == "quiz" and letzte["lektion"]["title"] == "Lektion C"


def test_fehler_mitten_drin_hinterlaesst_nichts(tmp_path, monkeypatch):
    store, fake, factory = _setup(tmp_path)
    original = store._schreiben
    zaehler = {"n": 0}

    def kaputt(*args, **kwargs):
        zaehler["n"] += 1
        if zaehler["n"] == 3:
            raise RuntimeError("boom")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "_schreiben", kaputt)
    with pytest.raises(RuntimeError):
        _uebernehmen(store, fake, factory)
    with factory() as session:
        for modell in (WerkstattAufgabe, WerkstattFassung):
            assert session.scalar(select(func.count()).select_from(modell)) == 0
    with pytest.raises(LookupError):
        store.kurs(COURSE)


def test_entwurf_ist_gueltiger_coursedraft():
    CourseDraft.model_validate(_draft())


def test_ungueltige_aktivitaet_wird_mit_grund_gemeldet(tmp_path):
    entwurf = _draft()
    entwurf["activities"][0]["options"] = [{"option_id": "a", "text": "A"}]  # quiz needs >= 2
    entwurf["chapters"][0]["activity_ids"].append("gibt-es-nicht")
    store, fake, factory = _setup(tmp_path, entwurf)
    ergebnis = _uebernehmen(store, fake, factory)
    assert ergebnis["aufgaben"] == 2 and ergebnis["uebersprungen"] == 2
    details = {d["activity_id"]: d["grund"] for d in ergebnis["uebersprungen_details"]}
    assert details["gibt-es-nicht"] == "aktivitaet_fehlt"
    assert details["a1"].startswith("inhalt_ungueltig: ") and len(details["a1"]) < 300
    # the lesson of chapter 1 still lands on its first taken task (a2)
    assert ergebnis["lektionen_verloren"] == []


def test_lektion_ohne_aufgabe_wird_gemeldet(tmp_path):
    entwurf = _draft()
    entwurf["activities"][2]["type"] = "penecho_canvas"  # chapter 2 has only this activity
    store, fake, factory = _setup(tmp_path, entwurf)
    ergebnis = _uebernehmen(store, fake, factory)
    assert ergebnis["kapitel"] == 1 and ergebnis["uebersprungen"] == 1
    assert ergebnis["lektionen_verloren"] == [{"lesson_id": "l3", "grund": "lektion_ohne_aufgabe"}]


def test_fehlerklassen_sind_getrennt(tmp_path):
    store, fake, factory = _setup(tmp_path, publiziert=False)
    with pytest.raises(NichtVeroeffentlicht):
        _uebernehmen(store, fake, factory)
    store, fake, factory = _setup(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path)
    _uebernehmen(store, fake, factory)
    with pytest.raises(SchonUebernommen):
        _uebernehmen(store, fake, factory)

    class Kaputt:
        def read_stage_output(self, *a: Any, **k: Any) -> dict[str, Any]:
            raise ValueError("factory stage output failed integrity verification")

    s2, _, f2 = _setup(tmp_path / "c" if (tmp_path / "c").mkdir() is None else tmp_path)
    with pytest.raises(EntwurfNichtLesbar):
        kurs_uebernehmen(s2, Kaputt(), f2, COURSE, author_ref="kursleitung-a")
    with pytest.raises(LookupError):
        s2.kurs(COURSE)


def test_lektions_zitate_werden_mit_uebernommen(tmp_path):
    entwurf = _draft()
    entwurf["citations"].append(_citation(3))
    # the chapter-1 lesson claim cites citation 3, its first activity cites citation 1
    entwurf["lessons"][0]["claims"][0]["citation_ids"] = [f"{3:036d}"]
    store, fake, factory = _setup(tmp_path, entwurf)
    _uebernehmen(store, fake, factory)
    a1 = store.neueste(store.kurs(COURSE)["aufgaben"][0]["task_id"])["content"]
    assert a1["citation_ids"] == [f"{1:036d}"]
    assert a1["lektion"]["claims"][0]["citation_ids"] == [f"{3:036d}"]
    assert sorted(z["citation_id"] for z in a1["zitate"]) == [f"{1:036d}", f"{3:036d}"]


def test_viele_lektionszitate_sprengen_die_uebernahme_nicht(tmp_path):
    # Several lessons of one chapter may cite far more chunks than one activity does.
    entwurf = _draft()
    extra = [_citation(n) for n in range(10, 130)]
    entwurf["citations"].extend(extra)
    entwurf["lessons"][0]["claims"] = [
        {"claim_id": f"c{n}", "text": f"Aussage {n}", "citation_ids": [z["citation_id"]]}
        for n, z in enumerate(extra)
    ]
    store, fake, factory = _setup(tmp_path, entwurf)
    ergebnis = _uebernehmen(store, fake, factory)
    assert ergebnis["uebersprungen"] == 0, ergebnis["uebersprungen_details"]
    a1 = store.neueste(store.kurs(COURSE)["aufgaben"][0]["task_id"])["content"]
    assert len(a1["zitate"]) == 121


def test_uebernahme_speichert_befunde_in_fassung_1(tmp_path):
    draft = _draft()
    draft["activities"][1]["prompt"] = "Erklaeren Sie, was du dabei tust."
    draft["activities"][1]["prompt"] += " " + "x" * 200
    store, fake, factory = _setup(tmp_path, draft)
    ergebnis = _uebernehmen(store, fake, factory)
    assert "pruefung_uebersprungen" not in ergebnis
    a1, a2, a3 = store.kurs(COURSE)["aufgaben"]
    assert [f["code"] for f in store.neueste(a2["task_id"])["findings"]] == ["address_mixed"]
    assert store.neueste(a3["task_id"])["findings"] == []


def test_uebernahme_ohne_katalog_uebernimmt_und_meldet_uebersprungen(tmp_path):
    store, fake, factory = _setup(tmp_path)

    def kaputt(_cid, _ids):
        raise ValueError("course factory source provenance is stale")

    ergebnis = _uebernehmen(store, fake, factory, kaputt)
    assert ergebnis["aufgaben"] == 3 and ergebnis["pruefung_uebersprungen"] is True
    assert all(store.neueste(a["task_id"])["findings"] == [] for a in store.kurs(COURSE)["aufgaben"])


def test_uebernahme_merkt_herkunft_der_aktivitaet(tmp_path):
    store, fake, factory = _setup(tmp_path)
    _uebernehmen(store, fake, factory)
    aufgaben = store.kurs(COURSE)["aufgaben"]
    assert [a["herkunft_key"] for a in aufgaben] == ["a1", "a2", "a3"]


def test_lektion_herkunft_an_der_tragenden_aufgabe(tmp_path):
    store, fake, factory = _setup(tmp_path)
    _uebernehmen(store, fake, factory)
    aufgaben = store.kurs(COURSE)["aufgaben"]
    # chapter 1 joins l1 + l2: the FIRST lesson id is remembered, only on the carrying task
    assert [a["lektion_herkunft_key"] for a in aufgaben] == ["l1", None, "l3"]


# preview and subject


def _gemischt() -> dict[str, Any]:
    """Chapter 1 loses one task and names a missing one; chapter 2 comes along not at all."""
    entwurf = _draft(code=True)
    entwurf["activities"][0]["options"] = [{"option_id": "a", "text": "A"}]  # quiz needs >= 2
    entwurf["chapters"][0]["activity_ids"].append("gibt-es-nicht")
    entwurf["activities"][3]["type"] = "penecho_canvas"
    return entwurf


def test_vorschau_nennt_genau_was_uebernommen_wird(tmp_path):
    store, fake, factory = _setup(tmp_path, _gemischt())
    vorschau = uebernahme_vorschau(store, fake, factory, COURSE)

    def text(aid: str) -> str:
        return (f"Frage {aid}: " + "x" * 200)[:120]

    assert vorschau == {
        "titel": "Beispielkurs",
        "mit": [{"activity_id": "a2", "kapitel": "Kapitel Eins", "art": "open", "text": text("a2")}],
        "ohne": [
            {"activity_id": "a1", "kapitel": "Kapitel Eins", "art": "quiz", "text": text("a1"),
             "grund": "inhalt_ungueltig"},
            {"activity_id": "gibt-es-nicht", "kapitel": "Kapitel Eins", "art": None, "text": None,
             "grund": "aktivitaet_fehlt"},
            {"activity_id": "a3", "kapitel": "Kapitel Zwei", "art": "code", "text": text("a3"),
             "grund": "typ_nicht_uebernehmbar"},
            {"activity_id": "a4", "kapitel": "Kapitel Zwei", "art": "sketch", "text": text("a4"),
             "grund": "typ_nicht_uebernehmbar"},
        ],
        "lektionen_ohne": [{"lesson_id": "l3", "titel": "Lektion C"}],
    }
    ergebnis = _uebernehmen(store, fake, factory)
    aufgaben = store.kurs(COURSE)["aufgaben"]
    assert [m["activity_id"] for m in vorschau["mit"]] == [a["herkunft_key"] for a in aufgaben]
    assert [m["text"] for m in vorschau["mit"]] == [a["summary"] for a in aufgaben]
    assert [(o["activity_id"], o["grund"]) for o in vorschau["ohne"]] == [
        (d["activity_id"], d["grund"].partition(":")[0]) for d in ergebnis["uebersprungen_details"]]
    assert [e["lesson_id"] for e in vorschau["lektionen_ohne"]] == [
        e["lesson_id"] for e in ergebnis["lektionen_verloren"]]


def _ungelistet() -> dict[str, Any]:
    """Chapter 1 names neither a2 nor l2; both belong to it only by their `chapter_id`."""
    entwurf = _draft()
    entwurf["chapters"][0]["activity_ids"] = ["a1"]
    entwurf["chapters"][0]["lesson_ids"] = ["l1"]
    return entwurf


def test_nicht_gelistetes_kommt_am_ende_seines_kapitels_mit(tmp_path):
    entwurf = _ungelistet()
    entwurf["activities"].insert(0, _activity("a0", "ch1", "case", []))
    store, fake, factory = _setup(tmp_path, entwurf)
    vorschau = uebernahme_vorschau(store, fake, factory, COURSE)
    # listed ones first, then the others in the order of the draft
    assert [(m["activity_id"], m["kapitel"]) for m in vorschau["mit"]] == [
        ("a1", "Kapitel Eins"), ("a0", "Kapitel Eins"), ("a2", "Kapitel Eins"), ("a3", "Kapitel Zwei")]
    assert vorschau["ohne"] == [] and vorschau["lektionen_ohne"] == []
    ergebnis = _uebernehmen(store, fake, factory)
    assert (ergebnis["aufgaben"], ergebnis["kapitel"], ergebnis["uebersprungen"]) == (4, 2, 0)
    aufgaben = store.kurs(COURSE)["aufgaben"]
    assert [a["herkunft_key"] for a in aufgaben] == ["a1", "a0", "a2", "a3"]
    assert [a["lektion_herkunft_key"] for a in aufgaben] == ["l1", None, None, "l3"]
    lektion = store.neueste(aufgaben[0]["task_id"])["content"]["lektion"]
    assert lektion["title"] == "Lektion A / Lektion B" and lektion["body"].endswith("## Lektion B\n\nText B")


def test_unbekanntes_kapitel_wird_gemeldet(tmp_path):
    entwurf = _ungelistet()
    entwurf["activities"][1]["chapter_id"] = entwurf["lessons"][1]["chapter_id"] = "weg"
    store, fake, factory = _setup(tmp_path, entwurf)
    vorschau = uebernahme_vorschau(store, fake, factory, COURSE)
    assert vorschau["ohne"] == [{
        "activity_id": "a2", "kapitel": None, "art": "open", "text": ("Frage a2: " + "x" * 200)[:120],
        "grund": "ohne_kapitel"}]
    assert vorschau["lektionen_ohne"] == [{"lesson_id": "l2", "titel": "Lektion B"}]
    ergebnis = _uebernehmen(store, fake, factory)
    assert ergebnis["uebersprungen_details"] == [{"activity_id": "a2", "grund": "ohne_kapitel"}]
    assert ergebnis["lektionen_verloren"] == [{"lesson_id": "l2", "grund": "ohne_kapitel"}]
    assert ergebnis["aufgaben"] == 2


def test_jede_aktivitaet_steht_genau_einmal(tmp_path):
    entwurf = _gemischt()
    entwurf["activities"].append(_activity("a5", "ch2", "open", []))  # not listed
    entwurf["activities"].append(_activity("a6", "weg", "code", []))  # no such chapter
    entwurf["chapters"][1]["activity_ids"] += ["a2", "a3"]  # a second time, once in another chapter
    entwurf["chapters"][1]["lesson_ids"].append("l1")
    store, fake, factory = _setup(tmp_path, entwurf)
    vorschau = uebernahme_vorschau(store, fake, factory, COURSE)
    genannt = [z["activity_id"] for z in vorschau["mit"] + vorschau["ohne"]]
    assert sorted(genannt) == ["a1", "a2", "a3", "a4", "a5", "a6", "gibt-es-nicht"]
    assert [(m["activity_id"], m["kapitel"]) for m in vorschau["mit"]] == [
        ("a2", "Kapitel Eins"), ("a5", "Kapitel Zwei")]
    ergebnis = _uebernehmen(store, fake, factory)
    aufgaben = store.kurs(COURSE)["aufgaben"]
    assert [a["herkunft_key"] for a in aufgaben] == ["a2", "a5"]
    assert [a["lektion_herkunft_key"] for a in aufgaben] == ["l1", "l3"]
    assert store.neueste(aufgaben[1]["task_id"])["content"]["lektion"]["body"] == "Text C"
    assert [(o["activity_id"], o["grund"]) for o in vorschau["ohne"]] == [
        (d["activity_id"], d["grund"].partition(":")[0]) for d in ergebnis["uebersprungen_details"]]


def test_vorschau_schreibt_nichts(tmp_path):
    store, fake, factory = _setup(tmp_path)
    vorher = (tmp_path / "u.db").read_bytes()
    uebernahme_vorschau(store, fake, factory, COURSE)
    assert (tmp_path / "u.db").read_bytes() == vorher
    with pytest.raises(LookupError, match="kurs_unbekannt"):
        store.kurs(COURSE)


def test_schon_uebernommen_und_nicht_veroeffentlicht(tmp_path):
    store, fake, factory = _setup(tmp_path, publiziert=False)
    with pytest.raises(NichtVeroeffentlicht):
        uebernahme_vorschau(store, fake, factory, COURSE)
    (tmp_path / "b").mkdir()
    store, fake, factory = _setup(tmp_path / "b")

    class Kaputt:
        def read_stage_output(self, *a: Any, **k: Any) -> dict[str, Any]:
            raise ValueError("factory stage output failed integrity verification")

    with pytest.raises(EntwurfNichtLesbar):
        uebernahme_vorschau(store, Kaputt(), factory, COURSE)
    _uebernehmen(store, fake, factory)
    with pytest.raises(SchonUebernommen):
        uebernahme_vorschau(store, fake, factory, COURSE)


def _fachfrage() -> dict[str, Any]:
    """A fenced block without a shell is a finding in a terminal course only, a broken formula
    in a mathe course only."""
    entwurf = _draft()
    entwurf["activities"][0]["prompt"] = "Was gibt das aus?\n```\nprint(1)\n```"
    entwurf["activities"][1]["prompt"] = "Berechnen Sie $x^2."
    return entwurf


def _codes(store: WerkstattStore) -> list[list[str]]:
    return [[f["code"] for f in store.neueste(a["task_id"])["findings"]]
            for a in store.kurs(COURSE)["aufgaben"]]


def test_fach_wird_gespeichert_und_geprueft(tmp_path):
    store, fake, factory = _setup(tmp_path, _fachfrage())
    ergebnis = _uebernehmen(store, fake, factory, fach="mathe")
    assert ergebnis["aufgaben"] == 3 and "pruefung_uebersprungen" not in ergebnis
    assert store.kurs(COURSE)["fach"] == "mathe"
    assert _codes(store) == [[], ["formel_ungueltig"], []]


def test_ohne_fach_wie_bisher(tmp_path):
    store, fake, factory = _setup(tmp_path, _fachfrage())
    _uebernehmen(store, fake, factory)
    assert store.kurs(COURSE)["fach"] == "terminal"
    assert _codes(store) == [["codeblock_ohne_shell"], [], []]


def test_uebernehmbare_kurse(tmp_path):
    _, _, factory = _setup(tmp_path)
    andere = "44444444-4444-4444-8444-444444444444"
    assert uebernehmbare_kurse(factory, [COURSE, andere]) == {COURSE}
    assert uebernehmbare_kurse(factory, [andere]) == uebernehmbare_kurse(factory, []) == set()
