"""Eine Werkstatt-Fassung im Format der Lernenden: dieselbe Aufgabe wie nach der Freigabe, ohne Loesung."""

from __future__ import annotations

import hashlib
import json
import os
import random
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from spaces.learning.contracts.lernsequenz import Rect
from spaces.learning.services import zufall
from spaces.learning.services.adaptive_engine.darstellung import STANDARD_FELDER
from spaces.learning.services.adaptive_engine.models import AdaptiveItem
from spaces.learning.services.adaptive_engine.session_service import AdaptiveSessionService, PublicTask
from spaces.learning.services.lernsequenz.bilder import RenderedWindow
from spaces.learning.services.lernsequenz.medien import save_media
from spaces.learning.services.werkstatt import katalog as katalog_modul
from spaces.learning.services.werkstatt import lernansicht as modul
from spaces.learning.services.werkstatt.graph import GezeichneterGraph, GraphFehler
from spaces.learning.services.werkstatt.katalog import WerkstattKatalog
from spaces.learning.services.werkstatt.lernansicht import AnsichtBildFehlt, lernansicht
from spaces.learning.tests.unit.test_werkstatt_katalog import COURSE, _eintrag, _factory

FAELLE_DATEI = Path(__file__).parent.parent / "huelle" / "ansicht_faelle.json"
REGELN = {"pakete": "ohne_frage", "diagramm": "nie"}


def _kriterien(*texte: str) -> list[dict[str, Any]]:
    return [{"criterion_id": f"r{n}", "description": t, "points": 1} for n, t in enumerate(texte, start=1)]


# name -> (fach, content, texts that would give the solution away)
FAELLE: dict[str, tuple[str, dict[str, Any], tuple[str, ...]]] = {
    "single_choice": ("terminal", {
        "kind": "quiz", "prompt": "Welches Tier legt Eier?", "concept_ids": ["k1"],
        "options": [{"option_id": "a", "text": "Hund"}, {"option_id": "b", "text": "Huhn"},
                    {"option_id": "c", "text": "Katze"}],
        "correct_option_ids": ["b"],
    }, ()),
    "multiple_choice": ("terminal", {
        "kind": "quiz", "prompt": "Welche Zahlen sind gerade?", "concept_ids": ["k1"],
        "options": [{"option_id": "a", "text": "Zwei"}, {"option_id": "b", "text": "Drei"},
                    {"option_id": "c", "text": "Vier"}, {"option_id": "d", "text": "Fünf"}],
        "correct_option_ids": ["a", "c"],
    }, ()),
    "ordering": ("terminal", {
        "kind": "ordering", "prompt": "Bringen Sie die Schritte beim Teekochen in die richtige Reihenfolge.",
        "concept_ids": ["k2"],
        "items": ["Wasser kochen", "Tee aufgießen", "Fünf Minuten warten", "Beutel herausnehmen"],
    }, ()),
    "matching": ("terminal", {
        "kind": "matching", "prompt": "Ordnen Sie jedem Tier sein Junges zu.", "concept_ids": ["k2"],
        "pairs": [{"left": "Pferd", "right": "Fohlen"}, {"left": "Kuh", "right": "Kalb"},
                  {"left": "Schaf", "right": "Lamm"}],
    }, ()),
    "matching_graphen": ("mathe", {
        "kind": "matching", "prompt": "Ordnen Sie jedem Graphen den Graphen seiner Ableitung zu.",
        "concept_ids": ["k3"], "beziehung": "ableitung_von",
        "pairs": [
            {"left": "Notiz eins", "right": "Notiz zwei",
             "left_graph": {"term": "x**3"}, "right_graph": {"term": "3*x**2"}},
            {"left": "Notiz drei", "right": "Notiz vier",
             "left_graph": {"term": "sin(x)"}, "right_graph": {"term": "cos(x)"}},
            {"left": "Notiz fünf", "right": "Notiz sechs",
             "left_graph": {"term": "x**2"}, "right_graph": {"term": "2*x"}},
        ],
    }, ("x**3", "3*x**2", "sin(x)", "cos(x)", "2*x", "Notiz", "ableitung_von")),
    "fill_in_fenster": ("terminal", {
        "kind": "cloze", "prompt": "Ergänzen Sie den Befehl, der den Ordner wechselt.", "concept_ids": ["k3"],
        "template": "{{befehl}} Dokumente", "shell": "powershell",
        "blanks": [{"blank_id": "befehl", "accepted": ["cd", "Set-Location"]}],
    }, ('"cd"', "Set-Location")),
    "fill_in_ohne_fenster": ("terminal", {
        "kind": "cloze", "prompt": "Ergänzen Sie den Satz.", "concept_ids": ["k3"],
        "template": "Eine Woche hat {{anzahl}} Tage.", "shell": None,
        "blanks": [{"blank_id": "anzahl", "accepted": ["sieben", "7"]}],
    }, ("sieben",)),
    "fill_in_formel": ("mathe", {
        "kind": "cloze", "prompt": "Leiten Sie $f(x) = x^2$ ab.", "concept_ids": ["k3"],
        "template": "Es gilt $f'(x) = {{ableitung}} + 0$.", "shell": None,
        "blanks": [{"blank_id": "ableitung", "accepted": ["2x", "2*x"]}],
    }, ("2x", "2*x")),
    "zwei_luecken": ("terminal", {
        "kind": "cloze", "prompt": "Ergänzen Sie die Angaben zum Kalender.", "concept_ids": ["k3"],
        "template": "Ein Jahr hat {{monate}} Monate, der erste heißt {{name}}.", "shell": None,
        "blanks": [{"blank_id": "monate", "accepted": ["zwölf", "12"]},
                   {"blank_id": "name", "accepted": ["Januar", "Jänner"]}],
    }, ("zwölf", "12", "Januar", "Jänner")),
    "numeric": ("mathe", {
        "kind": "number", "prompt": "Bestimmen Sie die Nullstelle von $f(x) = 2x - 5$.", "concept_ids": ["k4"],
        "value": 2.5, "tolerance": 0.0125, "label": "x =", "rechnung": "solve(2*x-5, x)[0]",
    }, ("2.5", "0.0125", "solve")),
    "open_bild": ("terminal", {
        "kind": "open", "prompt": "Beschreiben Sie, was auf dem Bild zu sehen ist.", "concept_ids": ["k4"],
        "citation_ids": ["z1"], "expected_answer": "Ein Fahrrad vor einer Mauer.",
        "rubric": _kriterien("Nennt das Fahrrad", "Nennt die Mauer"),
        "bild": {
            "image": "/lernsequenz-medien/bild-0123456789abcdef.png", "width": 1000, "height": 750,
            "titel": "Beispielbild", "herkunft": "commons", "urheber": "Beispielperson", "lizenz": "CC BY 4.0",
            "lizenz_url": "https://creativecommons.org/licenses/by/4.0",
            "quelle_url": "https://commons.wikimedia.org/wiki/File:Beispielbild.png",
        },
    }, ("Fahrrad", "Mauer", "r1")),
    "case_vorlage": ("consulting", {
        "kind": "case", "prompt": "Ordnen Sie die Vorhaben in die Matrix ein.", "concept_ids": ["k4"],
        "fall": "Eine Bäckerei mit zwölf Beschäftigten will Bestellungen online annehmen.", "vorlage": "matrix",
        "expected_answer": "Zuerst das Bestellformular.", "rubric": _kriterien("Begründet die Einordnung"),
    }, ("Bestellformular", "Begründet")),
    "penecho_canvas": ("mathe", {
        "kind": "sketch", "prompt": "Skizzieren Sie $f(x) = x^2$.", "concept_ids": ["k5"],
        "expected_answer": "Nach oben offene Parabel.",
        "rubric": _kriterien("Parabel nach oben offen", "Scheitel im Ursprung", "Achsen beschriftet"),
    }, ("Parabel", "Scheitel", "Achsen")),
    "code": ("terminal", {
        "kind": "code", "prompt": "Lesen Sie eine Zahl ein und geben Sie das Doppelte aus.", "concept_ids": ["k5"],
        "sprache": "python", "startcode": "zahl = int(input())\n", "musterloesung": "print(int(input()) * 2)",
        "tests": [{"name": "Kleine Zahl", "eingabe": "21", "erwartet": "42"},
                  {"name": "Negative Zahl", "eingabe": "-17", "erwartet": "-34"}],
        "expected_answer": "Verdoppelt die Eingabe.", "rubric": _kriterien("Lesbar benannt"),
        "erlaubnisse": ["pakete", "diagramm", "daten"],
        "dateien": [{"name": "werte.csv", "inhalt": "messwert;918273"}],
    }, ("print(", "Kleine Zahl", "Negative Zahl", "42", "-17", "Verdoppelt", "Lesbar", "messwert", "918273")),
}
ARTEN = {"quiz", "open", "case", "cloze", "ordering", "matching", "number", "sketch", "code"}
LOESUNGSFELDER = {
    "accepted", "absolute_tolerance", "answers", "beziehung", "blanks", "choice_id", "choice_ids",
    "correct_option_ids", "diagramm", "hints", "inhalt", "musterloesung", "normalize", "order", "pairs",
    "rechnung", "rubric", "testlauf", "tests", "text", "value",
}


def _fassung(name: str, kennung: str | None = None) -> dict[str, Any]:
    return {"id": kennung or f"fassung-{name}", "content": FAELLE[name][1]}


def _ansicht(name: str, kennung: str | None = None) -> dict[str, Any]:
    return lernansicht(_fassung(name, kennung), fach=FAELLE[name][0], code_regeln=REGELN)


@pytest.fixture(autouse=True)
def _nichts_gemerkt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("LEARNING_ARTIFACT_ROOT", str(tmp_path / "artefakte"))
    modul._GEMERKT.clear()
    yield
    modul._GEMERKT.clear()


@pytest.fixture
def gezeichnet(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Stands in for the drawing: pictures named by the term, one entry per call."""
    aufrufe: list[int] = []

    def zeichnen(angaben: Any) -> list[GezeichneterGraph]:
        aufrufe.append(len(angaben))
        return [GezeichneterGraph(a.term.encode(), 480, 360) for a in angaben]

    monkeypatch.setattr(katalog_modul, "graphen_zeichnen", zeichnen)
    return aufrufe


def _vergleichbar(task: dict[str, Any]) -> dict[str, Any]:
    """Without what may differ: id, sources, random ids, the shuffled order and the numbers that follow it."""
    task = {**task, "id": "", "source_refs": []}
    if task["type"] == "ordering":
        task["options"] = [{**o, "id": ""} for o in task["options"]]
    task["options"] = sorted(task["options"], key=lambda o: o["label"])
    darstellung = dict(task["presentation"])
    if "right" in darstellung:
        darstellung["right"] = sorted(
            ({**e, "id": "", "label": "Graph" if "image" in e else e["label"]} for e in darstellung["right"]),
            key=lambda e: (e["label"], e.get("image", "")),
        )
    return {**task, "presentation": darstellung}


def _freigegeben(tmp_path: Path) -> dict[str, dict[str, Any]]:
    """Every case as a learner gets it after a release (one course per fach, as in the Werkstatt)."""
    factory = _factory(tmp_path)
    for revision, fach in enumerate(("terminal", "mathe", "consulting"), start=1):
        eintraege = [_eintrag(name, inhalt) for name, (f, inhalt, _l) in FAELLE.items() if f == fach]
        WerkstattKatalog(factory).projizieren(COURSE, revision, eintraege, None, fach=fach, code_regeln=REGELN)
    with factory() as s:
        return {
            i.activity_id: AdaptiveSessionService._public_task(i, "sitzung-1").model_dump(mode="json")
            for i in s.scalars(select(AdaptiveItem))
        }


def test_neun_arten_wie_freigegeben(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    beleg = json.dumps({"locator": {"heading": "Fahrräder"}, "content": "Ein Fahrrad vor einer Mauer."})
    monkeypatch.setattr(WerkstattKatalog, "_quellen", staticmethod(lambda *_a: {"z1": beleg}))
    freigegeben = _freigegeben(tmp_path)

    assert {inhalt["kind"] for _f, inhalt, _l in FAELLE.values()} == ARTEN
    assert freigegeben["open_bild"]["source_refs"] == [beleg]
    for name in FAELLE:
        ansicht, erwartet = _ansicht(name), _vergleichbar(freigegeben[name])
        if name == "case_vorlage":
            assert "vorlage_felder" not in erwartet["presentation"]
            erwartet["presentation"]["vorlage_felder"] = list(STANDARD_FELDER["matrix"])
        assert _vergleichbar(ansicht) == erwartet, name
        assert ansicht["id"] == f"fassung-{name}" and ansicht["source_refs"] == []
        PublicTask.model_validate(ansicht)
    # Drawn for real: the pictures of the view are the ones of the release.
    assert freigegeben["fill_in_fenster"]["presentation"]["image"].startswith("/lernsequenz-medien/term-")
    assert sorted(e["label"] for e in _ansicht("matching_graphen")["presentation"]["right"]) == [
        "Graph 1", "Graph 2", "Graph 3",
    ]


def test_eigene_feldnamen_der_vorlage_bleiben() -> None:
    felder = ["Lage", "Vorschlag", "Nächster Schritt"]
    inhalt = {**FAELLE["case_vorlage"][1], "vorlage": "onepager", "vorlage_felder": felder}
    ansicht = lernansicht({"id": "f", "content": inhalt}, fach="consulting", code_regeln={})
    assert ansicht["presentation"]["vorlage_felder"] == felder


def _schluessel(wert: Any) -> set[str]:
    if isinstance(wert, dict):
        return set(wert) | {s for w in wert.values() for s in _schluessel(w)}
    if isinstance(wert, list):
        return {s for w in wert for s in _schluessel(w)}
    return set()


def test_keine_loesung(gezeichnet: list[int]) -> None:
    for name, (_fach, _inhalt, verraeterisch) in FAELLE.items():
        ansicht = _ansicht(name)
        assert ansicht["expected_answer"] is None, name
        assert not _schluessel(ansicht) & LOESUNGSFELDER, name
        roh = json.dumps(ansicht, ensure_ascii=False)
        assert [t for t in verraeterisch if t in roh] == [], name
    # The exercise files by name only.
    assert _ansicht("code")["presentation"]["dateien"] == ["werte.csv"]


def test_reihenfolge_und_kennungen_verraten_nichts(gezeichnet: list[int]) -> None:
    schritte = FAELLE["ordering"][1]["items"]
    paare = FAELLE["matching"][1]["pairs"]
    nach_kennung = set()
    for n in range(40):
        optionen = _ansicht("ordering", f"o{n}")["options"]
        assert [o["label"] for o in optionen] != schritte
        nach_kennung.add(tuple(o["label"] for o in sorted(optionen, key=lambda o: o["id"])))
        rechts = _ansicht("matching", f"m{n}")["presentation"]["right"]
        assert [e["label"] for e in rechts] != [p["right"] for p in paare]
    assert len(nach_kennung) > 1  # sorting by id gives no fixed order either


def test_gemischte_graphen_verraten_die_paare_nicht(gezeichnet: list[int]) -> None:
    # The stand-in draws the term itself, so the picture's address tells which pair a graph is from.
    paarfolge = [save_media(p["right_graph"]["term"].encode()) for p in FAELLE["matching_graphen"][1]["pairs"]]
    nach_kennung = set()
    for n in range(40):
        rechts = _ansicht("matching_graphen", f"g{n}")["presentation"]["right"]
        assert sorted(e["image"] for e in rechts) == sorted(paarfolge)
        assert [e["image"] for e in rechts] != paarfolge
        nummer = {e["image"]: e["label"] for e in rechts}
        assert [nummer[bild] for bild in paarfolge] != ["Graph 1", "Graph 2", "Graph 3"]
        nach_kennung.add(tuple(e["image"] for e in sorted(rechts, key=lambda e: e["id"])))
    assert len(nach_kennung) > 1


def test_mischung_bleibt_gleich(gezeichnet: list[int]) -> None:
    for name in ("single_choice", "ordering", "matching", "matching_graphen"):
        erste = _ansicht(name)
        zweite = _ansicht(name)
        assert zweite == erste
        # A caller that changes its copy changes nobody else's.
        zweite["presentation"]["fremd"] = True
        assert _ansicht(name) == erste
    assert gezeichnet == [6]


def test_gleichzeitige_aufrufe_bekommen_dieselbe_mischung() -> None:
    with ThreadPoolExecutor(8) as faeden:
        ergebnisse = list(faeden.map(lambda _n: json.dumps(_ansicht("ordering")), range(32)))
    assert len(set(ergebnisse)) == 1


def test_fach_und_regeln_zaehlen_mit() -> None:
    fassung = _fassung("code")
    ohne = lernansicht(fassung, fach="terminal", code_regeln={})
    mit = lernansicht(fassung, fach="terminal", code_regeln=REGELN)
    mathe = lernansicht(fassung, fach="mathe", code_regeln={})
    assert ohne["presentation"]["erlaubnisse"] == ["pakete", "diagramm", "daten"]
    assert mit["presentation"]["erlaubnisse"] == ["pakete", "daten"] and mit["presentation"]["ohne_frage"] == ["pakete"]
    assert "math" not in ohne["presentation"] and mathe["presentation"]["math"] is True


def test_hoechstens_128_gemerkt() -> None:
    erste = _ansicht("ordering", "f0")
    for n in range(1, 128):
        _ansicht("single_choice", f"f{n}")
    assert _ansicht("ordering", "f0") == erste  # used again: stays, the oldest goes
    _ansicht("single_choice", "f128")
    assert len(modul._GEMERKT) == 128
    assert {k[0] for k in modul._GEMERKT} == {"f0", *(f"f{n}" for n in range(2, 129))}


def test_bild_fehlt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def kaputt(_angaben: Any) -> None:
        raise GraphFehler("zeitlimit")

    def heil(angaben: Any) -> list[GezeichneterGraph]:
        return [GezeichneterGraph(a.term.encode(), 480, 360) for a in angaben]

    monkeypatch.setattr(katalog_modul, "graphen_zeichnen", kaputt)
    with pytest.raises(AnsichtBildFehlt):
        _ansicht("matching_graphen")
    # Not remembered: the next look draws again.
    monkeypatch.setattr(katalog_modul, "graphen_zeichnen", heil)
    monkeypatch.delenv("LEARNING_ARTIFACT_ROOT")
    with pytest.raises(AnsichtBildFehlt):
        _ansicht("matching_graphen")
    monkeypatch.setenv("LEARNING_ARTIFACT_ROOT", str(tmp_path / "artefakte"))
    assert all("image" in e for e in _ansicht("matching_graphen")["presentation"]["left"])


def test_fehlendes_fenster_wird_nicht_gemerkt(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without its window the blank is shown as text, as after a release; the next look tries again.
    with monkeypatch.context() as m:
        m.setattr(katalog_modul, "save_media", lambda _png: (_ for _ in ()).throw(OSError("voll")))
        assert "image" not in _ansicht("fill_in_fenster")["presentation"]
    assert "image" in _ansicht("fill_in_fenster")["presentation"]


def _feste_faelle(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """All cases with fixed ids, order and picture names (nothing here depends on the drawing)."""
    fenster = RenderedWindow(
        png=b"fenster", width=560, height=96, char_width=10.0,
        rects={"befehl": Rect(x=218.0, y=54, w=20.0, h=22)},
    )
    monkeypatch.setattr(katalog_modul, "render_terminal", lambda *_a, **_k: fenster)
    monkeypatch.setattr(zufall, "SCHLUESSEL", b"\x01" * 32)
    ergebnis = {}
    for name in FAELLE:
        rng = random.Random(int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big"))
        monkeypatch.setattr(katalog_modul, "_ZUFALL", rng)
        monkeypatch.setattr(zufall, "ZUFALL", rng)
        monkeypatch.setattr(
            katalog_modul, "_random_ids",
            lambda vorsatz, anzahl, rng=rng: [f"{vorsatz}{rng.getrandbits(24):06x}" for _ in range(anzahl)],
        )
        ergebnis[name] = _ansicht(name)
    return ergebnis


def test_faelle_datei_ist_aktuell(gezeichnet: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    """The examples the page tests draw. After a wanted change: run once with ANSICHT_FAELLE_SCHREIBEN=1."""
    faelle = _feste_faelle(monkeypatch)
    if os.environ.get("ANSICHT_FAELLE_SCHREIBEN") == "1":
        FAELLE_DATEI.write_text(json.dumps(faelle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    assert json.loads(FAELLE_DATEI.read_text(encoding="utf-8")) == faelle
    assert {f["type"] for f in faelle.values()} == {
        "single_choice", "multiple_choice", "matching", "ordering", "numeric", "fill_in", "open", "case",
        "code", "penecho_canvas",
    }
