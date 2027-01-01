"""Der Vergleich, wie ihn die Kursseite zeigt: der Vertrag Feld für Feld."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from spaces.learning.services.werkstatt.freigabe import Berechnung, freigabe_ausfuehren, freigabe_berechnen
from spaces.learning.services.werkstatt.freigabe_ansicht import freigabe_ansicht, uebungen_bereit
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.tests.unit.test_werkstatt_freigabe import (
    _UNLESBAR,
    COURSE,
    QUELLEN,
    _neue_fassung,
    _quiz,
    _store,
    _vorbereiten,
)
from spaces.learning.tests.unit.test_werkstatt_freigabe_ausfuehren import FakeGateway


def _aufgabe(s: WerkstattStore, summary: str, *, kapitel: str = "Grundlagen", lektion: str | None = None) -> str:
    inhalt = _quiz(f"{summary}: Welcher Befehl passt?")
    if lektion is None:
        del inhalt["lektion"]
    else:
        inhalt["lektion"]["title"] = lektion
    task_id = s.aufgabe_anlegen(COURSE, chapter_title=kapitel, summary=f"quiz: {summary}")["task_id"]
    s.fassung_anlegen(task_id, content=inhalt, based_on=None, author_ref="kursleitung-a", reason="r", art="neu",
                      findings=[])
    return task_id


async def _freigeben(s: WerkstattStore, revision: int) -> None:
    await freigabe_ausfuehren(
        s, FakeGateway(), _vorbereiten(s, revision)["freigabe_id"], approval_ref="person-a",
        learnhouse_revision=revision, quellen=QUELLEN)


def _ansicht(s: WerkstattStore, titel: str | None = "Terminal", **angaben: Any) -> dict[str, Any]:
    berechnung = freigabe_berechnen(s, COURSE, learnhouse_titel=titel, quellen=QUELLEN)
    return freigabe_ansicht(berechnung, **{"uebungen_fehlen": False, **angaben})


@pytest.mark.asyncio
async def test_unveraenderter_kurs(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _aufgabe(s, "Dateien listen")
    await _freigeben(s, 1)
    ansicht = _ansicht(s, uebungen_fehlen=True)
    assert ansicht.pop("befunde") is not None
    assert ansicht == {
        "letzte": s.freigabe_letzte_freigegebene(COURSE)["freigegeben_at"],
        "freigebbar": False, "blockiert": False, "nichts_geaendert": True, "uebungen_fehlen": True,
        "titel": None, "fach": None, "reihenfolge": None, "aufgaben": [], "unveraendert": 1,
        "lektionen_weg": [], "code_regeln": [],
    }


@pytest.mark.asyncio
async def test_alles_geaendert(tmp_path: Path) -> None:
    s = _store(tmp_path)
    a, b, c, d = (
        _aufgabe(s, "Eins"), _aufgabe(s, "Zwei"), _aufgabe(s, "Drei", lektion="Ordner"), _aufgabe(s, "Vier"))
    await _freigeben(s, 1)
    _neue_fassung(s, a, s.neueste(a)["content"] | {"correct_option_ids": ["b"]})
    _neue_fassung(s, b, s.neueste(b)["content"] | {"prompt": "Anders gefragt?"})
    s.aufgabe_loeschen(c, author_ref="kursleitung-a")
    e = _aufgabe(s, "Fünf", kapitel="Vertiefung")
    s.reihenfolge_setzen(COURSE, [d, a, b, e])
    s.kurs_aendern(COURSE, title="PowerShell", fach="consulting", code_regeln={"pakete": "nie"})

    ansicht = _ansicht(s, titel="Von Hand")

    ansicht.pop("befunde")
    grundlagen = {"kapitel": "Grundlagen"}
    assert ansicht == {
        "letzte": s.freigabe_letzte_freigegebene(COURSE)["freigegeben_at"],
        "freigebbar": True, "blockiert": False, "nichts_geaendert": False, "uebungen_fehlen": False,
        "titel": {"alt": "Von Hand", "neu": "PowerShell"},
        "fach": {"alt": "terminal", "neu": "consulting"},
        "reihenfolge": {
            "vorher": [{"kapitel": "Grundlagen", "aufgaben": ["Eins", "Zwei", "Vier"]}],
            "jetzt": [{"kapitel": "Grundlagen", "aufgaben": ["Vier", "Eins", "Zwei"]}],
        },
        "aufgaben": [
            {"art": "neu", "task_id": e, "titel": "Fünf", "nummer": 4, "kapitel": "Vertiefung",
             "fassung_alt": None, "fassung_neu": 1},
            {"art": "geaendert", "task_id": a, "titel": "Eins", "nummer": 2, **grundlagen,
             "fassung_alt": 1, "fassung_neu": 2},
            {"art": "textkorrektur", "task_id": b, "titel": "Zwei", "nummer": 3, **grundlagen,
             "fassung_alt": 1, "fassung_neu": 2},
            {"art": "geloescht", "task_id": c, "titel": "Drei", "nummer": None, **grundlagen,
             "fassung_alt": 1, "fassung_neu": None},
        ],
        "unveraendert": 1,
        # Only the lesson: the task itself is listed as deleted.
        "lektionen_weg": [{"titel": "Ordner", "zusammengefuehrt": False}],
        "code_regeln": [{"text": "Pakete laden (numpy, matplotlib)", "alt": "mit Frage", "neu": "nie"}],
    }


@pytest.mark.asyncio
async def test_unlesbare_aufgabe_faellt_weg_und_hat_keine_nummer(tmp_path: Path) -> None:
    """It is still in the course, but what is online of it would go: listed as such, without a number."""
    s = _store(tmp_path)
    a = _aufgabe(s, "Eins")
    _aufgabe(s, "Zwei")
    await _freigeben(s, 1)
    _neue_fassung(s, a, _UNLESBAR)
    ansicht = _ansicht(s)
    assert ansicht["blockiert"] is True
    assert ansicht["aufgaben"] == [{
        "art": "geloescht", "task_id": a, "titel": "Eins", "nummer": None, "kapitel": "Grundlagen",
        "fassung_alt": 1, "fassung_neu": None}]


def test_erste_freigabe_hat_keine_letzte(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _aufgabe(s, "Eins")
    ansicht = _ansicht(s)
    assert ansicht["letzte"] is None and ansicht["freigebbar"] is True
    assert [x["art"] for x in ansicht["aufgaben"]] == ["neu"]


@pytest.mark.parametrize("fach, name", [("mathe", "Satz zu x²"), ("terminal", "Satz zu $x^2$")])
def test_kapitel_heisst_ueberall_gleich(tmp_path: Path, fach: str, name: str) -> None:
    """As published: only a math course loses the dollars."""
    s = _store(tmp_path)
    _aufgabe(s, "Eins", kapitel="Satz zu $x^2$")
    s.kurs_aendern(COURSE, fach=fach)
    assert [a["kapitel"] for a in _ansicht(s)["aufgaben"]] == [name]


def _berechnung(befunde: list[dict[str, Any]] | None = None, *, blockiert: bool = False, **vergleich: Any) -> Berechnung:
    return Berechnung(
        manifest=[], vergleich={
            "neu": [], "geaendert": [], "textkorrektur": [], "geloescht": [], "unveraendert": 0, "offline": [],
            "zusammengefuehrt": [], "fach": "terminal", "titel_stand": "T", **vergleich},
        befunde=befunde or [], blockiert=blockiert, nichts_zu_veroeffentlichen=False, letzte=None,
        kurs={"aufgaben": []})


def test_befunde_ohne_ihren_code_und_blockiert() -> None:
    befunde = [
        {"code": "kurs_ohne_aufgaben", "task_id": None, "blockierend": True, "text": "Leer."},
        {"code": "bild_ki", "task_id": "t1", "blockierend": False, "text": "Bild."},
    ]
    ansicht = freigabe_ansicht(_berechnung(befunde, blockiert=True), uebungen_fehlen=False)
    assert ansicht["befunde"] == [
        {"text": "Leer.", "blockiert": True, "task_id": None}, {"text": "Bild.", "blockiert": False, "task_id": "t1"}]
    assert (ansicht["blockiert"], ansicht["freigebbar"], ansicht["nichts_geaendert"]) == (True, False, False)


def test_wegfallende_lektionen_ohne_schluessel() -> None:
    ansicht = freigabe_ansicht(_berechnung(
        offline=[{"key": "l1", "art": "lesson", "titel": "Ordner"}, {"key": "a1", "art": "task", "titel": "Frage?"}],
        zusammengefuehrt=[{"key": "l2", "art": "lesson", "titel": "Pfade"}],
    ), uebungen_fehlen=False)
    assert ansicht["lektionen_weg"] == [
        {"titel": "Ordner", "zusammengefuehrt": False}, {"titel": "Pfade", "zusammengefuehrt": True}]


def test_nur_geaenderte_regeln_in_ihrer_reihenfolge() -> None:
    ansicht = freigabe_ansicht(_berechnung(
        code_regeln={"pakete": "nie", "daten": "ohne_frage"},
        code_regeln_vorher={"diagramm": "nie", "daten": "ohne_frage"},
    ), uebungen_fehlen=False)
    assert ansicht["code_regeln"] == [
        {"text": "Pakete laden (numpy, matplotlib)", "alt": "mit Frage", "neu": "nie"},
        {"text": "ein Diagramm ausgeben", "alt": "nie", "neu": "mit Frage"},
    ]


class _Katalog:
    def __init__(self, *revisionen: int) -> None:
        self.revisionen = revisionen

    def hat_revision(self, course_id: str, revision: int) -> bool:
        assert course_id == COURSE
        return revision in self.revisionen


@pytest.mark.asyncio
async def test_uebungen_zaehlen_nur_bei_der_neuesten_freigabe(tmp_path: Path) -> None:
    s = _store(tmp_path)
    a = _aufgabe(s, "Eins")
    assert uebungen_bereit(s, _Katalog(), COURSE) is True  # nothing released, nothing missing
    await _freigeben(s, 3)
    assert uebungen_bereit(s, _Katalog(), COURSE) is False
    _neue_fassung(s, a, s.neueste(a)["content"] | {"prompt": "Anders gefragt?"})
    await _freigeben(s, 4)
    assert uebungen_bereit(s, _Katalog(5), COURSE) is True  # the older one, revision 4, has none
    assert uebungen_bereit(s, _Katalog(4), COURSE) is False
