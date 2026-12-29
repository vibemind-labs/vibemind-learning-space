"""Befunde einer Werkstatt-Aufgabe: eine Stelle, frisch gerechnet, kurz gemerkt."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from spaces.learning.scripts import werkstatt_befunde
from spaces.learning.services.db.models import Base, LearningArtifact
from spaces.learning.services.ingestion.models import (
    LearningSource,
    LearningSourceChunk,
    LearningSourceRevision,
)
from spaces.learning.services.werkstatt import befunde as modul
from spaces.learning.services.werkstatt.befunde import (
    Quellen,
    aktuelle_befunde,
    befunde_je_aufgabe,
    blockierende,
    quellen_lesen,
)
from spaces.learning.services.werkstatt.pruefung import _TEXTE, ist_modellbefund
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.tests.unit.test_werkstatt_pruefung import SRC, gut, lektion, quiz

QUELLEN = Quellen(SRC, tuple((s.source_id, s.revision, s.content_hash) for s in SRC))
PRUEFER = {"code": "pruefer_zu_leicht", "text": "Die Aufgabe ist zu leicht."}
ABWEICHEND = {"code": "kind_abweichend", "text": "Anderer Typ als verlangt."}
VIER = [{"option_id": x, "text": f"Option {x}"} for x in "abcd"]


def _ohne_lektion(**over: Any) -> dict[str, Any]:
    return quiz(lektion=None, citation_ids=[], **over)


def _raten() -> dict[str, Any]:
    """Three of four options are right."""
    return _ohne_lektion(options=VIER, correct_option_ids=["a", "b", "c"])


def _zahl(rechnung: str = "2+3") -> dict[str, Any]:
    return {"kind": "number", "prompt": "Berechnen Sie die Summe.", "concept_ids": ["k1"],
            "value": 5.0, "rechnung": rechnung}


def _fassung(content: dict[str, Any], *, number: int = 1, art: str = "neu",
             findings: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {"id": str(uuid4()), "number": number, "art": art, "content": content,
            "findings": findings or []}


def _codes(fassung: Mapping[str, Any], fruehere: Any = (), *, fach: Any = "terminal",
           quellen: Quellen | None = QUELLEN) -> list[str]:
    return [b["code"] for b in aktuelle_befunde(fassung, fruehere, fach=fach, quellen=quellen)]


class _Pruefung:
    """Stands in for `aufgabe_pruefen`: counts the calls and returns fixed codes."""

    def __init__(self, *codes: str) -> None:
        self.codes = codes
        self.aufrufe = 0

    def __call__(self, inhalt: Any, *, sources: Any, fach: Any) -> list[dict[str, str]]:
        self.aufrufe += 1
        return [{"code": c, "text": c} for c in self.codes]


# rules


def test_regelbefund_kommt_frisch() -> None:
    veraltet = _fassung(_ohne_lektion(), findings=[{"code": "quiz_all_but_one", "text": "alt"}])
    assert _codes(veraltet) == []
    assert _codes(_fassung(_raten(), findings=[])) == ["quiz_all_but_one"]


def test_pruefer_befund_bleibt() -> None:
    f = _fassung(_raten(), findings=[{"code": "address_mixed", "text": "alt"}, PRUEFER])
    assert _codes(f) == ["quiz_all_but_one", "pruefer_zu_leicht"]
    assert PRUEFER in aktuelle_befunde(f, [], fach="terminal", quellen=QUELLEN)


def test_abweichende_art_bleibt() -> None:
    befunde = aktuelle_befunde(
        _fassung(_ohne_lektion(), findings=[ABWEICHEND]), [], fach="terminal", quellen=QUELLEN)
    assert befunde == [ABWEICHEND] and blockierende(befunde) == [ABWEICHEND]


def test_ist_modellbefund() -> None:
    assert ist_modellbefund("pruefer_x") and ist_modellbefund("kind_abweichend")
    assert not ist_modellbefund("quiz_all_but_one") and not ist_modellbefund("")


def test_zurueckgeholt_erbt_pruefer_befund() -> None:
    v1 = _fassung(_ohne_lektion(), findings=[PRUEFER])
    v2 = _fassung(_raten(), number=2)
    v3 = _fassung(_ohne_lektion(), number=3, art="zurueckgeholt")
    assert _codes(v3, [v1, v2]) == ["pruefer_zu_leicht"]


def test_zweimal_zurueckgeholt_erbt_pruefer_befund() -> None:
    v1 = _fassung(_ohne_lektion(), findings=[PRUEFER])
    v2 = _fassung(_raten(), number=2)
    v3 = _fassung(_ohne_lektion(), number=3, art="zurueckgeholt")
    v4 = _fassung(_raten(), number=4)
    # v5 already stores the finding itself: it still counts once.
    v5 = _fassung(_ohne_lektion(), number=5, art="zurueckgeholt", findings=[PRUEFER])
    assert _codes(v5, [v1, v2, v3, v4]) == ["pruefer_zu_leicht"]


def test_anderer_inhalt_erbt_nicht() -> None:
    v1 = _fassung(_ohne_lektion(), findings=[PRUEFER])
    anders = _ohne_lektion(prompt="Welcher Befehl prueft einen Ordner?")
    assert _codes(_fassung(anders, number=2, art="zurueckgeholt"), [v1]) == []
    # Only a version brought back inherits; a new one was not taken from the old one.
    assert _codes(_fassung(_ohne_lektion(), number=2), [v1]) == []


def test_ohne_quellen_sperrt_nur_terminal_mit_lektion() -> None:
    mit = gut().model_dump(mode="json")
    befunde = aktuelle_befunde(_fassung(mit), [], fach="terminal", quellen=None)
    assert [b["code"] for b in blockierende(befunde)] == ["quellen_nicht_bereit"]
    assert befunde[0]["text"] == (
        "Die Quellen des Kurses sind gerade nicht lesbar, daher ließ sich die Lektion nicht prüfen."
    )
    assert _codes(_fassung(mit), fach="consulting", quellen=None) == []
    assert _codes(_fassung(_ohne_lektion()), quellen=None) == []
    # The other rules still apply.
    assert _codes(_fassung(_raten()), quellen=None) == ["quiz_all_but_one"]


def test_befehl_ohne_quelle_gilt_nur_mit_quellen() -> None:
    fremd = gut().model_dump(mode="json")
    fremd["lektion"]["body"] = fremd["lektion"]["body"].replace("bericht.txt", "anderes.txt")
    f = _fassung(fremd)
    assert _codes(f) == ["command_not_in_source"]
    # Another source state is another result, not the remembered one.
    assert _codes(f, quellen=None) == ["quellen_nicht_bereit"]


def test_falsches_fach_aendert_befunde() -> None:
    f = _fassung(_ohne_lektion(prompt="Was gibt das aus?\n```\nprint(1)\n```"))
    assert _codes(f, fach="terminal") == ["codeblock_ohne_shell"]
    assert _codes(f, fach="mathe") == []


def test_unlesbarer_inhalt_sperrt() -> None:
    f = _fassung({"kind": "exercise", "prompt": "kein gueltiger Typ"}, findings=[PRUEFER])
    befunde = aktuelle_befunde(f, [], fach="terminal", quellen=QUELLEN)
    assert [b["code"] for b in befunde] == ["inhalt_ungueltig"] and blockierende(befunde) == befunde


def test_unlesbarer_befehl_nennt_die_leere_luecke() -> None:
    leer = {"kind": "cloze", "prompt": "Geheimer Aufgabentext", "concept_ids": ["k1"], "shell": "cmd",
            "template": "{{b1}} x", "blanks": [{"blank_id": "b1", "accepted": [" "]}]}
    (b,) = aktuelle_befunde(_fassung(leer), [], fach="terminal", quellen=QUELLEN)
    assert b["code"] == "inhalt_ungueltig" and b["text"].endswith(" Eine Lücke hat keine zulässige Antwort.")
    # Any other reason stays general: neither the task's text nor the validator's own words.
    (b,) = aktuelle_befunde(_fassung({**leer, "blanks": []}), [], fach="terminal", quellen=QUELLEN)
    assert b == {"code": "inhalt_ungueltig", "text": _TEXTE["inhalt_ungueltig"]}


def test_hinweise_sperren_nicht() -> None:
    duenn = {"code": "lesson_body_thin", "text": "d"}
    skala = {"code": "rubric_scale_inconsistent", "text": "s"}
    assert blockierende([duenn, PRUEFER, skala]) == [PRUEFER]


# remembering


def test_ergebnis_wird_gemerkt(monkeypatch: pytest.MonkeyPatch) -> None:
    pruefung = _Pruefung("quiz_all_but_one")
    monkeypatch.setattr(modul, "aufgabe_pruefen", pruefung)
    f = _fassung(_ohne_lektion(), findings=[PRUEFER])
    erste = aktuelle_befunde(f, [], fach="mathe", quellen=QUELLEN)
    erste[0]["text"] = "vom Aufrufer veraendert"
    zweite = aktuelle_befunde(f, [], fach="mathe", quellen=QUELLEN)
    assert pruefung.aufrufe == 1
    assert zweite == [{"code": "quiz_all_but_one", "text": "quiz_all_but_one"}, PRUEFER]
    _codes(f, fach="consulting")
    _codes(f, fach="mathe", quellen=None)
    _codes(_fassung(_ohne_lektion()), fach="mathe")
    assert pruefung.aufrufe == 4  # another fach, source state or version is another result


def test_nicht_moegliche_pruefung_gilt_nur_kurz(monkeypatch: pytest.MonkeyPatch) -> None:
    from spaces.learning.services.werkstatt.nachrechnen import NachrechnenFehler

    aufrufe, fehler, uhr = [0], [NachrechnenFehler("zeitlimit")] * 2, [1000.0]

    def rechnen(_rechnung: str, **_k: Any) -> float:
        aufrufe[0] += 1
        if fehler:
            raise fehler.pop()
        return 5.0

    monkeypatch.setattr("spaces.learning.services.werkstatt.pruefung.nachrechnen", rechnen)
    monkeypatch.setattr(modul, "_uhr", lambda: uhr[0])
    f = _fassung(_zahl())
    befunde = aktuelle_befunde(f, [], fach="mathe", quellen=QUELLEN)
    assert [b["code"] for b in blockierende(befunde)] == ["pruefung_nicht_moeglich"]
    uhr[0] += 29
    assert _codes(f, fach="mathe") == ["pruefung_nicht_moeglich"] and aufrufe[0] == 2
    uhr[0] += 2
    assert _codes(f, fach="mathe") == [] and aufrufe[0] == 3


@pytest.mark.parametrize("code", ["zahl_unpruefbar", "graph_ungueltig"])
def test_unpruefbar_bleibt_gemerkt(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    pruefung, uhr = _Pruefung(code), [1000.0]
    monkeypatch.setattr(modul, "aufgabe_pruefen", pruefung)
    monkeypatch.setattr(modul, "_uhr", lambda: uhr[0])
    f = _fassung(_ohne_lektion())
    _codes(f)
    uhr[0] += 100_000
    assert _codes(f) == [code] and pruefung.aufrufe == 1


def test_gemerkt_wird_hoechstens_die_grenze(monkeypatch: pytest.MonkeyPatch) -> None:
    pruefung = _Pruefung()
    monkeypatch.setattr(modul, "aufgabe_pruefen", pruefung)
    monkeypatch.setattr(modul, "_MERKEN_HOECHSTENS", 2)
    a, b, c = (_fassung(_ohne_lektion()) for _ in range(3))
    for f in (a, b, a, c):  # `a` was used last before `c` pushes one out: `b` goes
        _codes(f)
    assert pruefung.aufrufe == 3 and len(modul._GEMERKT) == 2
    _codes(a)
    assert pruefung.aufrufe == 3
    _codes(b)
    assert pruefung.aufrufe == 4


def test_gleichzeitig_rechnet_einmal(monkeypatch: pytest.MonkeyPatch) -> None:
    begonnen, weiter = threading.Event(), threading.Event()
    aufrufe: list[int] = []

    def langsam(inhalt: Any, *, sources: Any, fach: Any) -> list[dict[str, str]]:
        aufrufe.append(1)
        begonnen.set()
        assert weiter.wait(10)
        return [{"code": "zahl_falsch", "text": "z"}]

    monkeypatch.setattr(modul, "aufgabe_pruefen", langsam)
    f = _fassung(_ohne_lektion())
    ergebnisse: list[list[str]] = []
    faeden = [threading.Thread(target=lambda: ergebnisse.append(_codes(f))) for _ in range(4)]
    faeden[0].start()
    assert begonnen.wait(10)
    for faden in faeden[1:]:
        faden.start()
    faeden[1].join(0.2)
    assert ergebnisse == []  # the others wait for the running check
    weiter.set()
    for faden in faeden:
        faden.join(10)
    assert ergebnisse == [["zahl_falsch"]] * 4 and len(aufrufe) == 1


def test_fehler_wird_nicht_gemerkt(monkeypatch: pytest.MonkeyPatch) -> None:
    def kaputt(*_a: Any, **_k: Any) -> list[dict[str, str]]:
        raise RuntimeError("kein Kindprozess")

    f = _fassung(_ohne_lektion())
    monkeypatch.setattr(modul, "aufgabe_pruefen", kaputt)
    with pytest.raises(RuntimeError):
        _codes(f)
    monkeypatch.setattr(modul, "aufgabe_pruefen", _Pruefung())
    assert _codes(f) == []


def test_befunde_je_aufgabe_mit_hoechstens_vier_faeden(monkeypatch: pytest.MonkeyPatch) -> None:
    sperre, laufend, hoechstens = threading.Lock(), [0], [0]
    vier = threading.Barrier(4)

    def zaehlen(inhalt: Any, *, sources: Any, fach: Any) -> list[dict[str, str]]:
        with sperre:
            laufend[0] += 1
            hoechstens[0] = max(hoechstens[0], laufend[0])
        vier.wait(10)
        with sperre:
            laufend[0] -= 1
        return [{"code": inhalt.prompt, "text": "t"}]

    monkeypatch.setattr(modul, "aufgabe_pruefen", zaehlen)
    aufgaben = {f"t{i}": (_fassung(_ohne_lektion(prompt=f"p{i}")), []) for i in range(8)}
    ergebnis = befunde_je_aufgabe(aufgaben, fach="mathe", quellen=QUELLEN)
    assert {t: [b["code"] for b in bs] for t, bs in ergebnis.items()} == {f"t{i}": [f"p{i}"] for i in range(8)}
    assert hoechstens[0] == 4
    assert befunde_je_aufgabe({}, fach="mathe", quellen=None) == {}


def test_zahl_wird_wirklich_nachgerechnet() -> None:
    assert _codes(_fassung(_zahl()), fach="mathe") == []
    assert _codes(_fassung(_zahl("2+4")), fach="mathe") == ["zahl_falsch"]


# sources


def _datenbank(tmp_path: Path) -> tuple[str, Any]:
    url = f"sqlite:///{tmp_path / 'befunde.db'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    return url, sessionmaker(bind=engine, expire_on_commit=False)


def _quelle(factory: Any, course_id: str, *, revision: int = 1, status: str = "stored") -> str:
    quelle, artefakt, h = str(uuid4()), str(uuid4()), uuid4().hex * 2
    with factory() as session, session.begin():
        session.add(LearningArtifact(
            id=artefakt, relative_path=f"sources/{quelle}.txt", content_hash=h, media_type="text/plain",
            size_bytes=1, aggregate_type="source", aggregate_id=quelle, revision=revision,
        ))
        session.add(LearningSource(
            id=quelle, course_id=course_id, title="Quelle", current_revision=revision,
        ))
        session.flush()
        session.add(LearningSourceRevision(
            source_id=quelle, revision=revision, artifact_id=artefakt, content_hash=h,
            ingestion_spec_version="ingestion-v1", media_type="text/plain", size_bytes=1, status=status,
        ))
        session.flush()
        session.add(LearningSourceChunk(
            id=str(uuid4()), source_id=quelle, source_revision=revision, ordinal=0, content="Text",
            content_hash="b" * 64, locator={"page": 1}, locator_hash="c" * 64, metadata_json={},
        ))
    return quelle


def _kurs(factory: Any, course_id: str, quellen: list[dict[str, Any]], fach: str = "terminal") -> WerkstattStore:
    store = WerkstattStore(factory)
    store.kurs_anlegen(
        course_id, title="Vertraulicher Titel", audience="A", default_kind="quiz", outcomes=["x"],
        source_provenance=quellen, owner_ref="kursleitung-a", fach=fach,
    )
    return store


def test_quellen_lesen_nimmt_den_aktuellen_stand_und_schreibt_nichts(tmp_path: Path) -> None:
    _, factory = _datenbank(tmp_path)
    kurs_id = str(uuid4())
    quelle = _quelle(factory, kurs_id, revision=2)
    _quelle(factory, kurs_id)  # not a source of the Werkstatt course
    alt = [{"source_id": quelle, "revision": 1, "content_hash": "a" * 64}]
    store = _kurs(factory, kurs_id, alt)
    quellen = quellen_lesen(factory, store.kurs(kurs_id))
    assert quellen is not None
    assert [(q, r) for q, r, _ in quellen.kennung] == [(quelle, 2)]
    assert [s.source_id for s in quellen.snapshots] == [quelle]
    assert store.kurs(kurs_id)["source_provenance"] == alt


def test_quellen_lesen_ohne_eigene_quellen_schreibt_nichts_fest(tmp_path: Path) -> None:
    # Like the re-check on changing a task: judged against all sources of the course.
    _, factory = _datenbank(tmp_path)
    kurs_id = str(uuid4())
    erwartet = sorted([_quelle(factory, kurs_id), _quelle(factory, kurs_id)])
    store = _kurs(factory, kurs_id, [])
    quellen = quellen_lesen(factory, store.kurs(kurs_id))
    assert quellen is not None and [q for q, _, _ in quellen.kennung] == erwartet
    assert store.kurs(kurs_id)["source_provenance"] == []


def test_quellen_lesen_nicht_bereit_ist_none(tmp_path: Path) -> None:
    _, factory = _datenbank(tmp_path)
    kurs_id = str(uuid4())
    quelle = _quelle(factory, kurs_id, status="failed")
    store = _kurs(factory, kurs_id, [{"source_id": quelle, "revision": 1, "content_hash": "a" * 64}])
    assert quellen_lesen(factory, store.kurs(kurs_id)) is None


# script


def test_skript_nennt_sperrende_codes_und_schreibt_nichts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url, factory = _datenbank(tmp_path)
    gesperrt, frei = sorted(str(uuid4()) for _ in range(2))
    store = _kurs(factory, gesperrt, [])
    _kurs(factory, frei, [], fach="mathe")

    def aufgabe(kurs: str, content: dict[str, Any] | None, findings: list[dict[str, str]] | None = None) -> str:
        t = store.aufgabe_anlegen(kurs, chapter_title="Kapitel", summary="Geheime Kurzfassung")["task_id"]
        if content is not None:
            store.fassung_anlegen(t, content=content, based_on=None, author_ref="kursleitung-a",
                                  reason="r", art="neu", findings=findings or [])
        return t

    aufgabe(gesperrt, _ohne_lektion())
    zurueck = aufgabe(gesperrt, _raten(), [PRUEFER])
    store.fassung_anlegen(zurueck, content=_ohne_lektion(), based_on=1, author_ref="kursleitung-a",
                          reason="r", art="neu", findings=[])
    store.zurueckholen(zurueck, 1, author_ref="kursleitung-a", findings=[])
    aufgabe(gesperrt, None)
    aufgabe(gesperrt, quiz(lektion=lektion(claims=[]), citation_ids=[]))
    aufgabe(frei, _ohne_lektion())
    datei = tmp_path / "befunde.db"
    vorher = datei.read_bytes()

    monkeypatch.setenv("TEST_BEFUNDE_URL", url)
    assert werkstatt_befunde.main(["--database-url-env", "TEST_BEFUNDE_URL"]) == 0
    aus = capsys.readouterr()
    assert aus.out.splitlines() == [
        f"Kurs {gesperrt}",
        "  Aufgabe 2, Fassung 3, zurueckgeholt: quiz_all_but_one, pruefer_zu_leicht",
        "  Aufgabe 3, ohne Fassung: aufgabe_ohne_fassung",
        "  Aufgabe 4, Fassung 1, neu: quellen_nicht_bereit",
        f"Kurs {frei}",
        "  nichts gesperrt",
    ]
    assert datei.read_bytes() == vorher
    for geheim in ("Geheime", "Vertraulicher", "zu leicht.", str(tmp_path)):
        assert geheim not in aus.out + aus.err


def test_skript_kann_nicht_schreiben(tmp_path: Path) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    url, _ = _datenbank(tmp_path)
    engine = werkstatt_befunde.nur_lesende_engine(url)
    try:
        with pytest.raises(OperationalError), engine.begin() as db:
            db.execute(text("DELETE FROM learning_werkstatt_kurse"))
    finally:
        engine.dispose()


def test_skript_ohne_umgebungswert_bricht_ab(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_BEFUNDE_URL", raising=False)
    with pytest.raises(SystemExit, match="TEST_BEFUNDE_URL"):
        werkstatt_befunde.main(["--database-url-env", "TEST_BEFUNDE_URL"])
