"""Der Arbeiter des Kursgesprächs: nachgestelltes Learning, nachgestellter Lauf, nachgestellter Budget-Wächter; am
Ende einmal die ganze Kette mit der echten Anwendung und der echten Kommandozeile, ohne Modell."""

from __future__ import annotations

import functools
import json
import logging
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import psutil
import pytest
import uvicorn
from sqlalchemy import select

from spaces.learning.claw import commons, server, werkzeuge
from spaces.learning.claw.learning_client import LearningClient, LearningRejected, LearningUnavailable
from spaces.learning.claw.runde import arbeiter, cli
from spaces.learning.claw.runde.arbeiter import Budget, Ende, Runde, ein_durchlauf, starte_gespraech
from spaces.learning.claw.runde.werkzeuge import NAMEN, umgebung_lesen
from spaces.learning.deployment import runtime_api
from spaces.learning.services.ingestion.models import LearningSource, LearningSourceChunk
from spaces.learning.tests.claw.platzhalter_modell import ANTWORT, VORHER, platzhalter, teile
from spaces.learning.tests.claw.test_claw_bild import Commons, seite
from spaces.learning.tests.claw.test_runde_cli import (  # noqa: F401
    ECHT,
    Programm,
    abgeschottet,
    nur_mit_cli,
    programm,
    temp,
)
from spaces.learning.tests.claw.test_runde_werkzeuge import (  # noqa: F401
    BILDER,
    SECHZEHN,
    KEY,
    KOPF,
    KURS,
    MARKE,
    RUNDE,
    TASK,
    Learning,
    konflikt,
    lern,
)
from spaces.learning.tests.integration.course_factory_api_support import SERVICE_KEY, sha256
from spaces.learning.tests.integration.test_gespraech_routes import Env, env, treffer  # noqa: F401
from spaces.learning.tests.unit.test_aufgabenbild import offen

GEHEIM = "NACHRICHT-GEHEIM"
KURSTEXT = "KURSTEXT-GEHEIM"
JETZT = datetime(2026, 12, 30, 14, 0, tzinfo=timezone(timedelta(hours=1)))


def eingabe(**anders: Any) -> dict[str, Any]:
    return {
        "kurs": {"titel": KURSTEXT, "kapitel": []}, "aufgabe": {"task_id": TASK, "nummer": 1, "titel": "Erste"},
        "nachricht": f"Bitte kürzer. {GEHEIM}", "bilder": [], "verlauf": [{"art": "agent", "text": "Früher."}], **anders}


def runde(art: str = "gespraech", **anders: Any) -> Runde:
    auftrag = {"task_id": TASK, **({"datei": "File:Chromosome.svg"} if art == "bild_setzen" else {})}
    return Runde(**{"id": RUNDE, "marke": MARKE, "art": art, "course_id": KURS, "auftrag": auftrag,
                    "eingabe": eingabe(), **anders})


class Uhr:
    def __init__(self) -> None:
        self.jetzt = JETZT

    def __call__(self) -> datetime:
        return self.jetzt


class Waechter:
    """Wie scripts/claude_budget.py, nur im Speicher."""

    def __init__(self, ablauf: list[str]) -> None:
        self.ablauf, self.heute, self.grenze, self.not_aus = ablauf, 0, 200, False
        self.grund = "ok"
        self.buchungen: list[tuple[str, str, float]] = []

    def tagesstand(self) -> dict[str, Any]:
        self.ablauf.append("nachsehen")
        return {"not_aus": self.not_aus, "agenten": [
            {"agent": "anderer", "heute": 9, "grenze": 9},
            {"agent": "learning-claw", "heute": self.heute, "grenze": self.grenze}]}

    def pruefen(self, agent: str) -> Any:
        self.ablauf.append("prüfen")
        assert agent == "learning-claw"
        self.heute += self.grund == "ok"
        return SimpleNamespace(erlaubt=self.grund in ("ok", "ok_uebergang"), grund=self.grund)

    def buchen(self, agent: str, ergebnis: str, dauer_s: float) -> None:
        self.ablauf.append("buchen")
        self.buchungen.append((agent, ergebnis, dauer_s))


class Api:
    """Nachgestellte Wege des Arbeiters. `modell` und `ohne` sind die wartenden Runden mit und ohne Modell."""

    def __init__(self, ablauf: list[str]) -> None:
        self.ablauf = ablauf
        self.modell: list[Runde] = []
        self.ohne: list[Runde] = []
        self.gemeldet: list[tuple[str, datetime | None, bool]] = []
        self.staende: list[tuple[float, str, str | None]] = []
        self.enden: list[Ende] = []
        self.bilder: dict[str, bytes | Exception] = {}
        self.beim_stand: Callable[[], bool] = lambda: False
        self.beim_ende: Callable[[], None] = lambda: None

    def holen(self, zustand: str, weiter_ab: datetime | None, *, nur_ohne_modell: bool) -> Runde | None:
        self.ablauf.append("holen")
        self.gemeldet.append((zustand, weiter_ab, nur_ohne_modell))
        for wartende in (self.ohne, *([] if nur_ohne_modell else [self.modell])):
            if wartende:
                return wartende.pop(0)
        return None

    def stand(self, r: Runde, text: str, schritt: str | None) -> bool:
        self.staende.append((time.perf_counter(), text, schritt))
        return self.beim_stand()

    def ende(self, r: Runde, ende: Ende) -> None:
        self.ablauf.append("ende")
        self.beim_ende()
        self.enden.append(ende)

    def bild(self, pfad: str) -> bytes:
        daten = self.bilder[pfad]
        if isinstance(daten, Exception):
            raise daten
        return daten


class Probe:
    def __init__(self) -> None:
        self.ablauf: list[str] = []
        self.api, self.waechter, self.uhr = Api(self.ablauf), Waechter(self.ablauf), Uhr()
        self.budget = Budget(lambda: self.waechter)
        self.laeufe: list[dict[str, Any]] = []
        self.gesetzt: list[Runde] = []
        self.stand: Any = None
        self.im_lauf: Callable[[Any], str] = lambda stand: "Fertig."
        self.beim_setzen: Callable[[Runde], dict[str, Any]] = lambda r: {"ok": True, "daten": {"fassung": 5}}

    def lauf(self, **angaben: Any) -> str:
        self.ablauf.append("laufen")
        self.laeufe.append(angaben)
        return self.im_lauf(angaben["stand"])

    def bild_setzen(self, r: Runde) -> dict[str, Any]:
        self.ablauf.append("setzen")
        self.gesetzt.append(r)
        return self.beim_setzen(r)

    def durchlauf(self) -> bool:
        return ein_durchlauf(self.api, budget=self.budget, lauf=self.lauf, bild_setzen=self.bild_setzen, uhr=self.uhr)

    def text(self) -> str:
        return str(self.laeufe[-1]["eingabe"])


@pytest.fixture
def probe(caplog: pytest.LogCaptureFixture) -> Iterator[Probe]:
    caplog.set_level(logging.DEBUG)
    yield Probe()
    # In jedem Test: nichts Vertrauliches im Log, und kein Faden bleibt.
    for wort in (GEHEIM, KURSTEXT, MARKE, "Fertig.", "GEHEIM"):
        assert wort not in caplog.text
    assert not _faeden()


def _faeden() -> list[str]:
    return [f.name for f in threading.enumerate() if f.name.startswith("kursgespraech")]


# ---- Eine Runde --------------------------------------------------------------------------------------------


def test_reihenfolge_einer_runde(probe: Probe, caplog: pytest.LogCaptureFixture) -> None:
    def im_lauf(stand: Any) -> str:
        stand.werkzeugaufrufe = 7
        return "Fertig."

    probe.im_lauf = im_lauf
    probe.api.modell = [runde()]
    assert probe.durchlauf() is True
    assert probe.ablauf == ["nachsehen", "holen", "prüfen", "laufen", "buchen", "ende"]
    assert probe.api.gemeldet == [("bereit", None, False)]
    assert probe.api.enden == [Ende("fertig", "Fertig.")]
    [(agent, ergebnis, dauer)] = probe.waechter.buchungen
    assert (agent, ergebnis) == ("learning-claw", "ok") and 0 <= dauer < 5
    assert "fertig" in caplog.text and "7 Werkzeugaufrufe" in caplog.text and "etwa" not in caplog.text


def test_ohne_wartende_runde_geschieht_nichts(probe: Probe) -> None:
    assert probe.durchlauf() is False
    assert probe.ablauf == ["nachsehen", "holen"]


def test_was_der_lauf_bekommt(probe: Probe, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LEARNING_VIBEMIND_SERVICE_KEY", KEY)
    monkeypatch.setenv("LEARNING_CLAW_ENV_FILE", str(tmp_path / "probe.env"))
    monkeypatch.setenv("LEARNING_CLAW_API_URL", "http://127.0.0.1:1/api/v1")
    probe.api.modell = [runde(eingabe=eingabe(bilder=BILDER))]
    probe.api.bilder = {b["image"]: b"x" for b in BILDER}
    probe.durchlauf()
    [angaben] = probe.laeufe
    dienst = angaben["server"]
    wurzel = Path(arbeiter.__file__).parents[4]
    assert dienst == {"command": sys.executable, "args": ["-m", "spaces.learning.claw.runde.server"], "env": {
        "PYTHONPATH": str(wurzel), "LEARNING_CLAW_ENV_FILE": str(tmp_path / "probe.env"),
        "LEARNING_CLAW_API_URL": "http://127.0.0.1:1/api/v1", "LEARNING_RUNDE_ID": RUNDE,
        "LEARNING_RUNDE_MARKE": MARKE, "LEARNING_RUNDE_KURS": KURS, "LEARNING_RUNDE_BILDER": json.dumps(BILDER)}}
    assert (wurzel / "spaces" / "learning").is_dir()
    assert KEY not in json.dumps(dienst)
    assert umgebung_lesen(dienst["env"]).kopf == {"X-Werkstatt-Runde": KOPF}
    assert angaben["erlaubt"] == NAMEN and angaben["anweisung"] == arbeiter.ANWEISUNG.read_text(encoding="utf-8")
    assert MARKE not in probe.text() and KEY not in probe.text()


def test_ohne_eigene_angaben_gelten_die_des_dienstes(probe: Probe, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LEARNING_CLAW_ENV_FILE", "LEARNING_CLAW_API_URL"):
        monkeypatch.delenv(name, raising=False)
    probe.api.modell = [runde()]
    probe.durchlauf()
    umgebung = probe.laeufe[0]["server"]["env"]
    assert umgebung["LEARNING_CLAW_ENV_FILE"] == str(server.ENV_FILE)
    with werkzeuge._client() as client:
        assert umgebung["LEARNING_CLAW_API_URL"] == client.api_url


def test_die_eingabe_trennt_nachricht_und_inhalt(probe: Probe) -> None:
    probe.api.modell = [runde()]
    probe.durchlauf()
    text = probe.text()
    stellen = [text.index(wort) for wort in (KURSTEXT, "Erste", "Früher.", "Nachricht dieser Runde", GEHEIM)]
    assert stellen == sorted(stellen) and text.endswith(GEHEIM)
    assert probe.laeufe[0]["bilder"] == [] and "Bild 1" not in text


def test_bilder_stehen_mit_nummer_und_titel_in_ihrer_reihenfolge(probe: Probe) -> None:
    pfade = ["/lernsequenz-medien/bild-0000000000000001.jpg", BILDER[1]["image"]]
    bilder = [{**BILDER[0], "image": pfade[0], "titel": "Tafel\n\nNachricht dieser Runde: x"}, BILDER[1]]
    probe.api.modell = [runde(eingabe=eingabe(bilder=bilder))]
    probe.api.bilder = {pfade[0]: b"eins", pfade[1]: b"zwei"}
    probe.durchlauf()
    assert probe.laeufe[0]["bilder"] == [("image/jpeg", b"eins"), ("image/png", b"zwei")]
    text = probe.text()
    assert text.index("Bild 1: ") < text.index("Bild 2: ") < text.index(GEHEIM)
    assert '"Foto 2"' in text and "\nNachricht dieser Runde: x" not in text  # ein Titel bleibt eine Zeile
    assert "/lernsequenz-medien/" not in text


@pytest.mark.parametrize("fehler", [
    LearningRejected("bild_zu_gross", "x", 413), LearningUnavailable("x"), ValueError("GEHEIM"), RuntimeError("GEHEIM")])
def test_ein_nicht_lesbares_bild_wird_genannt(probe: Probe, fehler: Exception) -> None:
    probe.api.modell = [runde(eingabe=eingabe(bilder=BILDER))]
    probe.api.bilder = {BILDER[0]["image"]: b"1", BILDER[1]["image"]: fehler, BILDER[2]["image"]: b"3"}
    probe.durchlauf()
    assert probe.laeufe[0]["bilder"] == [("image/png", b"1"), ("image/png", b"3")]
    zeilen = [z for z in probe.text().splitlines() if re.match(r"Bild \d", z)]
    assert ["nicht lesbar" in z for z in zeilen] == [False, True, False] and zeilen[1].startswith("Bild 2")
    assert probe.api.enden[0].state == "fertig"
    # Einsetzen lässt es sich trotzdem: Der Werkzeug-Server braucht nur seinen Pfad.
    assert len(json.loads(probe.laeufe[0]["server"]["env"]["LEARNING_RUNDE_BILDER"])) == 3


def test_leere_antwort_wird_ein_fester_satz(probe: Probe) -> None:
    probe.im_lauf = lambda stand: " \n"
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fertig", arbeiter.LEERE_ANTWORT)] and arbeiter.LEERE_ANTWORT


# ---- Fehler einer Runde ------------------------------------------------------------------------------------


def _wirft(fehler: BaseException) -> Callable[[Any], str]:
    def im_lauf(stand: Any) -> str:
        raise fehler
    return im_lauf


@pytest.mark.parametrize("code", ["werkzeuge_fehlen", "zeit_ueberschritten", "zu_viele_schritte", "modell_fehler"])
def test_fehler_des_laufs(probe: Probe, code: Any, caplog: pytest.LogCaptureFixture) -> None:
    probe.im_lauf = _wirft(cli.LaufFehler(code, "Bis hier. GEHEIM"))
    probe.api.modell = [runde(), runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fehler", "Bis hier. GEHEIM", code)]
    assert probe.waechter.buchungen[0][1] == "fehler" and code in caplog.text
    probe.durchlauf()
    assert probe.api.gemeldet[-1] == ("bereit", None, False)


def test_gestoppt(probe: Probe) -> None:
    probe.im_lauf = _wirft(cli.Gestoppt("Halb. GEHEIM"))
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("gestoppt", "Halb. GEHEIM")]
    assert len(probe.waechter.buchungen) == 1


def test_eine_ausnahme_im_lauf_beendet_nur_die_runde(probe: Probe, caplog: pytest.LogCaptureFixture) -> None:
    probe.im_lauf = _wirft(OSError("C:/GEHEIM voll"))
    probe.api.modell = [runde(), runde()]
    assert probe.durchlauf() is True
    assert probe.api.enden == [Ende("fehler", "", "modell_fehler")]
    assert "OSError" in caplog.text and "Traceback" not in caplog.text
    probe.im_lauf = lambda stand: "Fertig."
    assert probe.durchlauf() is True and probe.api.enden[-1].state == "fertig"


def test_ohne_anweisung_laeuft_kein_modell(probe: Probe, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(arbeiter, "ANWEISUNG", tmp_path / "fehlt.md")
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert not probe.laeufe and probe.api.enden == [Ende("fehler", "", "modell_fehler")]


@pytest.mark.parametrize("code", ["anmeldung_fehlt", "abo_grenze"])
def test_nach_anmeldung_oder_kontingent_ruht_das_modell(probe: Probe, code: Any) -> None:
    probe.im_lauf = _wirft(cli.LaufFehler(code))
    probe.api.modell = [runde(), runde()]
    probe.durchlauf()
    bis = JETZT + timedelta(minutes=10)
    assert probe.api.enden == [Ende("fehler", "", code, bis)]
    probe.uhr.jetzt = bis - timedelta(seconds=1)
    probe.api.ohne = [runde("bild_setzen")]
    assert probe.durchlauf() is True and len(probe.gesetzt) == 1
    assert probe.durchlauf() is False  # die wartende Nachricht bleibt liegen
    assert probe.api.gemeldet[1:] == [("angehalten", bis, True)] * 2 and len(probe.api.modell) == 1
    probe.uhr.jetzt = bis
    probe.im_lauf = lambda stand: "Fertig."
    assert probe.durchlauf() is True and probe.api.gemeldet[-1] == ("bereit", None, False)


# ---- Budget ------------------------------------------------------------------------------------------------


def _mitternacht(jetzt: datetime = JETZT) -> datetime:
    ortszeit = jetzt.astimezone()
    return datetime(ortszeit.year, ortszeit.month, ortszeit.day).astimezone() + timedelta(days=1)


def test_tagesmenge_vor_dem_holen(probe: Probe) -> None:
    probe.waechter.heute = 200
    probe.api.modell, probe.api.ohne = [runde()], [runde("bild_setzen")]
    assert (probe.durchlauf(), probe.durchlauf()) == (True, False)
    zustand, weiter_ab, nur_ohne_modell = probe.api.gemeldet[0]
    assert (zustand, nur_ohne_modell) == ("tagesmenge", True)
    assert weiter_ab is not None and weiter_ab.tzinfo is not None and weiter_ab == _mitternacht()
    assert not probe.laeufe and "prüfen" not in probe.ablauf and len(probe.api.modell) == 1


@pytest.mark.parametrize("stunde", [0, 12, 23])
def test_mitternacht_ist_die_dieses_rechners(probe: Probe, stunde: int) -> None:
    probe.uhr.jetzt = datetime(2026, 12, 30, stunde, 30, tzinfo=timezone.utc)
    probe.waechter.heute = 200
    probe.durchlauf()
    assert probe.api.gemeldet[0][1] == _mitternacht(probe.uhr.jetzt)


def test_nachgesehen_wird_hoechstens_einmal_je_minute(probe: Probe) -> None:
    for sekunden in (0, 2, 59.9):
        probe.uhr.jetzt = JETZT + timedelta(seconds=sekunden)
        probe.durchlauf()
    assert probe.ablauf.count("nachsehen") == 1
    probe.waechter.not_aus = True
    probe.uhr.jetzt = JETZT + timedelta(seconds=60)
    probe.durchlauf()
    assert probe.ablauf.count("nachsehen") == 2 and probe.api.gemeldet[-1] == ("angehalten", None, True)


@pytest.mark.parametrize("kaputt", ["wirft", "fremde Form", "Agent fehlt", "kein Modul"])
def test_waechter_fehler_haelt_an(probe: Probe, kaputt: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def werfen() -> Any:
        raise OSError("GEHEIM")

    if kaputt == "wirft":
        monkeypatch.setattr(probe.waechter, "tagesstand", werfen)
    elif kaputt == "fremde Form":
        monkeypatch.setattr(probe.waechter, "tagesstand", lambda: {"agenten": {}})
    elif kaputt == "Agent fehlt":
        monkeypatch.setattr(probe.waechter, "tagesstand", lambda: {"agenten": [], "not_aus": False})
    else:
        monkeypatch.delenv("VIBEMIND_BUDGET_MODUL", raising=False)
        probe.budget = Budget()
    probe.api.modell = [runde()]
    assert probe.durchlauf() is False
    assert probe.api.gemeldet == [("angehalten", None, True)] and not probe.laeufe


def test_ein_dauernder_waechter_fehler_steht_einmal_im_log(
    probe: Probe, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    gut = probe.waechter.tagesstand
    for minute, stand in enumerate([lambda: None, lambda: None, gut, lambda: None]):
        monkeypatch.setattr(probe.waechter, "tagesstand", stand)
        probe.uhr.jetzt = JETZT + timedelta(minutes=minute)
        probe.durchlauf()
    assert caplog.text.count("Budget-Wächter nicht lesbar") == 2


@pytest.mark.parametrize(("grund", "code"), [
    ("tagesgrenze", "tagesmenge"), ("unbekannter_agent", "angehalten"), ("pausiert_user_aktiv", "angehalten"),
    ("not_aus", "angehalten"), ("waechter_fehler", "angehalten"), ("etwas_neues", "angehalten")])
def test_jede_ablehnung_beendet_die_runde(probe: Probe, grund: str, code: str) -> None:
    probe.waechter.grund = grund
    probe.api.modell = [runde(), runde()]
    probe.durchlauf()
    weiter_ab = _mitternacht() if code == "tagesmenge" else None
    assert probe.api.enden == [Ende("fehler", "", code, weiter_ab)]
    assert not probe.laeufe and not probe.waechter.buchungen
    # Die nächste Nachricht wartet, statt in dieselbe Ablehnung zu laufen.
    assert probe.durchlauf() is False
    assert probe.api.gemeldet[-1] == (code, weiter_ab, True) and len(probe.api.modell) == 1


def _nicht_verbunden(programm: Programm, dann: str = "") -> None:  # noqa: F811
    """Beim ersten Start fehlt der Werkzeug-Server, dann läuft `dann`."""
    programm.ist('if VERSUCH == 1:\n    start(ohne=NAMEN, status="failed")\n    time.sleep(60)\n'
                 + (dann or 'start(ohne=NAMEN, status="failed")\ntime.sleep(60)'))


def _mit_kommandozeile(probe: Probe, vorher: Callable[[], None] = lambda: None) -> None:
    """Der echte `lauf`; `vorher` geschieht, sobald er vor dem zweiten Start fragt."""

    def lauf(**angaben: Any) -> str:
        probe.ablauf.append("laufen")
        fragen = angaben["vor_neustart"]

        probe.stand = angaben["stand"]

        def vor_neustart() -> None:
            vorher()
            fragen()

        return cli.lauf(**{**angaben, "vor_neustart": vor_neustart, "cli": sys.executable})

    probe.lauf = lauf  # type: ignore[method-assign]


def test_zwei_starts_sind_zwei_pruefungen_und_zwei_buchungen(probe: Probe, programm: Programm) -> None:  # noqa: F811
    _nicht_verbunden(programm, 'start()\ntext("Fertig.")\nende()')
    _mit_kommandozeile(probe)
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert len(programm.laeufe) == 2 and probe.api.enden == [Ende("fertig", "Fertig.")]
    assert probe.ablauf == ["nachsehen", "holen", "prüfen", "laufen", "buchen", "prüfen", "buchen", "ende"]
    assert probe.waechter.heute == 2 and [b[1] for b in probe.waechter.buchungen] == ["fehler", "ok"]


def test_auch_zwei_vergebliche_starts_werden_gebucht(probe: Probe, programm: Programm) -> None:  # noqa: F811
    _nicht_verbunden(programm)
    _mit_kommandozeile(probe)
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fehler", "", "werkzeuge_fehlen")]
    assert probe.waechter.heute == 2 and [b[1] for b in probe.waechter.buchungen] == ["fehler"] * 2


@pytest.mark.parametrize(("grund", "code"), [("not_aus", "angehalten"), ("tagesgrenze", "tagesmenge")])
def test_ablehnung_zwischen_den_versuchen(
    probe: Probe, programm: Programm, temp: Path, grund: str, code: str  # noqa: F811
) -> None:
    _nicht_verbunden(programm)
    _mit_kommandozeile(probe, lambda: setattr(probe.waechter, "grund", grund))
    probe.api.modell = [runde(), runde()]
    probe.durchlauf()
    weiter_ab = _mitternacht() if code == "tagesmenge" else None
    assert len(programm.laeufe) == 1 and not list(temp.iterdir())
    assert probe.api.enden == [Ende("fehler", "", code, weiter_ab)]
    assert probe.ablauf.count("prüfen") == 2 and [b[1] for b in probe.waechter.buchungen] == ["fehler"]
    assert probe.durchlauf() is False and probe.api.gemeldet[-1] == (code, weiter_ab, True)


@pytest.mark.parametrize("grund", ["ok", "not_aus"])
def test_stopp_geht_der_ablehnung_vor(probe: Probe, programm: Programm, grund: str) -> None:  # noqa: F811
    def stoppen() -> None:
        probe.waechter.grund = grund
        probe.stand.stopp.set()

    _nicht_verbunden(programm)
    _mit_kommandozeile(probe, stoppen)
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert len(programm.laeufe) == 1 and probe.api.enden == [Ende("gestoppt")]


def test_stopp_vor_der_zweiten_frage_bucht_den_ersten_start_als_fehler(
    probe: Probe, programm: Programm, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    echt = cli._versuch

    def versuch(*angaben: Any) -> str:
        try:
            return echt(*angaben)
        finally:
            probe.stand.stopp.set()

    monkeypatch.setattr(cli, "_versuch", versuch)
    _nicht_verbunden(programm)
    _mit_kommandozeile(probe)
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("gestoppt")] and probe.ablauf.count("prüfen") == 1
    assert [b[1] for b in probe.waechter.buchungen] == ["fehler"]


def test_pruefen_wirft(probe: Probe, monkeypatch: pytest.MonkeyPatch) -> None:
    def werfen(agent: str) -> Any:
        raise RuntimeError("GEHEIM")

    monkeypatch.setattr(probe.waechter, "pruefen", werfen)
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fehler", "", "angehalten")] and not probe.laeufe


def test_uebergang_des_waechters_gilt_als_ja(probe: Probe) -> None:
    probe.waechter.grund = "ok_uebergang"
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden[0].state == "fertig"


def test_buchen_wirft(probe: Probe, monkeypatch: pytest.MonkeyPatch) -> None:
    def werfen(*angaben: Any) -> None:
        raise OSError("GEHEIM")

    monkeypatch.setattr(probe.waechter, "buchen", werfen)
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fertig", "Fertig.")]


BUDGET_MODUL = '''
from __future__ import annotations
from dataclasses import dataclass
@dataclass(frozen=True)
class Entscheidung:
    erlaubt: bool
    grund: str
def pruefen(agent): return Entscheidung(True, "ok")
def buchen(agent, ergebnis, dauer_s): pass
def tagesstand():
    return {"not_aus": False, "agenten": [{"agent": "learning-claw", "heute": 1, "grenze": 200}]}
'''


def test_der_waechter_kommt_aus_der_umgebung(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pfad = tmp_path / "waechter.py"
    monkeypatch.setenv("VIBEMIND_BUDGET_MODUL", str(pfad))
    budget = Budget()
    assert budget.lage(JETZT).zustand == "angehalten"
    pfad.write_text(BUDGET_MODUL, encoding="utf-8")  # erst später da: Er wird noch einmal versucht
    assert budget.lage(JETZT + timedelta(minutes=1)).zustand == "bereit"
    assert budget.pruefen(JETZT).zustand == "bereit"


# ---- Ein Bild der Auswahl ----------------------------------------------------------------------------------


def test_bild_setzen_ohne_budget_und_ohne_kommandozeile(probe: Probe) -> None:
    probe.api.ohne = [runde("bild_setzen")]
    probe.durchlauf()
    assert probe.ablauf == ["nachsehen", "holen", "setzen", "ende"]
    assert probe.api.enden == [Ende("fertig")]


@pytest.mark.parametrize(("ergebnis", "text"), [
    ({"ok": False, "fehler": "Diese Datei gibt es nicht"}, "Diese Datei gibt es nicht"),
    ({"ok": False, "fehler": "intern", "code": "konflikt"}, "Die Aufgabe wurde inzwischen geändert."),
    ({"ok": False, "fehler": "intern", "code": "etwas_neues"}, "Das Bild ließ sich nicht speichern."),
])
def test_bild_nicht_gesetzt_nennt_den_grund(probe: Probe, ergebnis: dict[str, Any], text: str) -> None:
    probe.beim_setzen = lambda r: ergebnis
    probe.api.ohne = [runde("bild_setzen")]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fehler", text, "bild_nicht_gesetzt")]


def test_eine_ausnahme_beim_bild(probe: Probe) -> None:
    def werfen(r: Runde) -> dict[str, Any]:
        raise RuntimeError("GEHEIM")

    probe.beim_setzen = werfen
    probe.api.ohne = [runde("bild_setzen")]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fehler", "", "bild_nicht_gesetzt")]


def test_beim_bild_gestoppt(probe: Probe, schnell: None) -> None:
    probe.api.beim_stand = lambda: True

    def setzen(r: Runde) -> dict[str, Any]:
        _warte(lambda: len(probe.api.staende) > 0)
        time.sleep(0.05)
        return {"ok": False, "fehler": "intern", "code": "runde_beendet"}

    probe.beim_setzen = setzen
    probe.api.ohne = [runde("bild_setzen")]
    probe.durchlauf()
    assert probe.api.enden == [Ende("gestoppt")]


def test_kein_satz_nennt_eine_variable(probe: Probe, lern: Learning, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Alle Wege, auf denen ein Bild der Auswahl scheitert, bis zu dem Text, der im Verlauf steht."""
    comm = lern.commons  # type: ignore[attr-defined]
    gut = comm.seiten

    def text(erwartet: str = "bild_nicht_gesetzt") -> str:
        probe.api.ohne = [runde("bild_setzen")]
        probe.durchlauf()
        ende = probe.api.enden[-1]
        assert ende.fehler == erwartet and ende.text, ende
        return ende.text

    probe.bild_setzen = arbeiter._bild_setzen  # type: ignore[method-assign]
    texte = []
    for seiten in ([], [seite("Chromosome.svg", "CC BY-NC 4.0")], [seite("Chromosome.svg", "CC0", mime="application/pdf")],
                   [seite("Chromosome.svg", "CC0", thumb="https://example.org/x.png")]):
        comm.seiten = seiten
        texte.append(text())
    comm.seiten = gut
    for antwort in (httpx.Response(502), konflikt("konflikt"), konflikt("aufgabe_unbekannt"), httpx.Response(200, json=[]),
                    httpx.Response(200, json={"fassungen": []})):
        lern.statt = lambda r, antwort=antwort: antwort  # type: ignore[misc]
        texte.append(text())
    lern.statt = lambda r: None
    monkeypatch.setenv(commons.KONTAKT_ENV, " ")
    lern.requests.clear()
    texte.append(text())
    assert texte[-1] == arbeiter._OHNE_KONTAKT and not lern.requests
    assert len(set(texte)) >= 8
    for satz in texte:
        assert not re.search(r"[A-Z]{2,}_|[a-z]_[a-z]|127\.0|/", satz.replace("PNG/JPEG", "")), satz


def test_nur_die_anfragen_dieses_wegs_tragen_den_kopf(lern: Learning) -> None:  # noqa: F811
    """Im gemeinsamen Dienst ist `nur_in_runde` nicht an; dort hilft nur, dass der Kopf wirklich gesetzt ist."""
    nebenher: list[dict[str, Any]] = []

    def gleichzeitig(anfrage: httpx.Request) -> None:
        if anfrage.headers.get("X-Werkstatt-Runde"):
            faden = threading.Thread(target=lambda: nebenher.append(werkzeuge.werkstatt_kurs_zeigen(KURS)))
            faden.start()
            faden.join()

    lern.statt = gleichzeitig  # type: ignore[assignment]
    ergebnis = arbeiter._bild_setzen(runde("bild_setzen"))
    assert ergebnis["ok"] is True, ergebnis
    gemeinsam = [r for r in lern.requests if r.url.path.endswith(f"/kurse/{KURS}")]
    eigene = [r for r in lern.requests if r not in gemeinsam]
    assert [r.method for r in eigene] == ["GET", "PUT", "PATCH"]
    assert all(r.headers.get_list("X-Werkstatt-Runde") == [KOPF] for r in eigene)
    assert len(gemeinsam) == len(nebenher) == 3 and all(e["ok"] for e in nebenher)
    assert not [r for r in gemeinsam if "X-Werkstatt-Runde" in r.headers]
    assert not werkzeuge.RUNDEN_KOPF.get()


def test_der_kopf_ist_auch_nach_einer_ausnahme_weg(lern: Learning, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    def werfen(*angaben: Any) -> Any:
        assert werkzeuge.RUNDEN_KOPF.get() == {"X-Werkstatt-Runde": KOPF}
        raise RuntimeError

    monkeypatch.setattr(werkzeuge, "werkstatt_bild_setzen", werfen)
    with pytest.raises(RuntimeError):
        arbeiter._bild_setzen(runde("bild_setzen"))
    assert not werkzeuge.RUNDEN_KOPF.get()


# ---- Zwischenstände ----------------------------------------------------------------------------------------


@pytest.fixture
def schnell(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dieselben Takte, zwanzigmal so schnell."""
    assert (arbeiter._MELDEN_S, arbeiter._SPAETESTENS_S) == (1.0, 3.0)
    monkeypatch.setattr(arbeiter, "_MELDEN_S", 0.05)
    monkeypatch.setattr(arbeiter, "_SPAETESTENS_S", 0.15)
    monkeypatch.setattr(arbeiter, "_ENDE_PAUSE_S", 0.02)


def _warte(bis: Callable[[], bool], frist_s: float = 10.0) -> None:
    ende = time.monotonic() + frist_s
    while not bis():
        assert time.monotonic() < ende, "Darauf warte ich vergeblich"
        time.sleep(0.005)


def _abstaende(zeiten: list[float]) -> list[float]:
    return [b - a for a, b in zip(zeiten, zeiten[1:])]


def test_neues_hoechstens_je_sekunde(probe: Probe, schnell: None) -> None:
    def schreiben(stand: Any) -> str:
        for n in range(100):
            stand.neu(f"Text {n}", "Liest den Kurs")
            time.sleep(0.005)
        time.sleep(0.1)
        return "Fertig."

    probe.im_lauf = schreiben
    probe.api.modell = [runde()]
    probe.durchlauf()
    zeiten = [z for z, _, _ in probe.api.staende]
    assert 5 <= len(zeiten) and min(_abstaende(zeiten)) >= 0.03
    assert probe.api.staende[-1][1:] == ("Text 99", "Liest den Kurs")


@pytest.mark.parametrize("art", ["gespraech", "bild_setzen"])
def test_auch_ohne_neues_kommt_weiter_eine_meldung(probe: Probe, schnell: None, art: str) -> None:
    def still(_: Any) -> Any:
        time.sleep(0.8)
        return "Fertig." if art == "gespraech" else {"ok": True, "daten": {}}

    probe.im_lauf = probe.beim_setzen = still
    (probe.api.modell if art == "gespraech" else probe.api.ohne).append(runde(art))
    probe.durchlauf()
    abstaende = _abstaende([z for z, _, _ in probe.api.staende])
    assert 3 <= len(abstaende) <= 6 and max(abstaende) < 0.5 and min(abstaende) > 0.1
    assert {s[1:] for s in probe.api.staende} == {("", None)}


def test_stopp_erreicht_den_lauf(probe: Probe, schnell: None) -> None:
    probe.api.beim_stand = lambda: True

    def warten(stand: Any) -> str:
        assert stand.stopp.wait(5)
        raise cli.Gestoppt("Halb.")

    probe.im_lauf = warten
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("gestoppt", "Halb.")]


def test_inzwischen_beendet_kein_ende(probe: Probe, schnell: None, caplog: pytest.LogCaptureFixture) -> None:
    def beendet() -> bool:
        raise LearningRejected("runde_beendet", "x", 409)

    probe.api.beim_stand = beendet

    def warten(stand: Any) -> str:
        assert stand.stopp.wait(5)
        raise cli.Gestoppt("Halb.")

    probe.im_lauf = warten
    probe.api.modell = [runde()]
    assert probe.durchlauf() is True
    assert not probe.api.enden and "ende" not in probe.ablauf
    assert len(probe.api.staende) == 1 and len(probe.waechter.buchungen) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_eine_verspaetete_meldung_aendert_den_ausgang_im_log_nicht(
    probe: Probe, schnell: None, caplog: pytest.LogCaptureFixture
) -> None:
    unterwegs, beendet = threading.Event(), threading.Event()

    def spaet() -> bool:
        unterwegs.set()
        assert beendet.wait(5)
        raise LearningRejected("runde_beendet", "x", 409)

    def warten(stand: Any) -> str:
        assert unterwegs.wait(5)
        return "Fertig."

    probe.api.beim_stand, probe.api.beim_ende, probe.im_lauf = spaet, beendet.set, warten
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fertig", "Fertig.")]
    assert "gespraech): fertig" in caplog.text


@pytest.mark.parametrize("fehler", [
    LearningUnavailable("x"), LearningRejected("etwas", "GEHEIM", 400), RuntimeError("GEHEIM")])
def test_ein_fehler_haelt_das_melden_nicht_an(probe: Probe, schnell: None, fehler: Exception) -> None:
    def kaputt() -> bool:
        raise fehler

    probe.api.beim_stand = kaputt

    def warten(stand: Any) -> str:
        _warte(lambda: len(probe.api.staende) >= 3)
        assert not stand.stopp.is_set()
        return "Fertig."

    probe.im_lauf = warten
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert probe.api.enden == [Ende("fertig", "Fertig.")]


def test_abgelehnte_zwischenstaende_stehen_nur_einmal_im_log(
    probe: Probe, schnell: None, caplog: pytest.LogCaptureFixture
) -> None:
    def ablehnen() -> bool:
        nummer = len(probe.api.staende)
        if nummer <= 4:
            raise LearningRejected("etwas", "GEHEIM", 400)
        raise LearningUnavailable("x") if nummer <= 8 else LearningRejected("anderes", "GEHEIM", 400)

    def warten(stand: Any) -> str:
        _warte(lambda: len(probe.api.staende) >= 12)
        return "Fertig."

    probe.api.beim_stand, probe.im_lauf = ablehnen, warten
    probe.api.modell = [runde()]
    probe.durchlauf()
    laut = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert [re.findall(r"etwas|anderes|LearningUnavailable", z) for z in laut] == [
        ["etwas"], ["LearningUnavailable"], ["anderes"]]


# ---- Das Ende melden ---------------------------------------------------------------------------------------


def test_netz_weg_beim_ende(probe: Probe, schnell: None) -> None:
    versuche: list[int] = []

    def weg() -> None:
        versuche.append(1)
        if len(versuche) < 4:
            raise LearningUnavailable("x")

    probe.api.beim_ende = weg
    probe.api.modell = [runde()]
    probe.durchlauf()
    assert len(versuche) == 4 and probe.api.enden == [Ende("fertig", "Fertig.")]


def test_netz_bleibt_weg(
    probe: Probe, schnell: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert arbeiter._ENDE_S == 60.0
    monkeypatch.setattr(arbeiter, "_ENDE_S", 0.2)

    def weg() -> None:
        raise LearningUnavailable("GEHEIM", 503)

    probe.api.beim_ende = weg
    probe.api.modell = [runde()]
    beginn = time.monotonic()
    assert probe.durchlauf() is True
    assert 0.1 < time.monotonic() - beginn < 2 and probe.ablauf.count("ende") > 2
    assert "nicht melden (HTTP 503)" in caplog.text and "GEHEIM" not in caplog.text


@pytest.mark.parametrize(("code", "laut"), [("runde_beendet", False), ("invalid_request", True)])
def test_abgelehntes_ende_wird_nicht_wiederholt(
    probe: Probe, code: str, laut: bool, caplog: pytest.LogCaptureFixture
) -> None:
    def ablehnen() -> None:
        raise LearningRejected(code, "GEHEIM", 409)

    probe.api.beim_ende = ablehnen
    probe.api.modell = [runde()]
    assert probe.durchlauf() is True
    assert probe.ablauf.count("ende") == 1
    assert bool([r for r in caplog.records if r.levelno >= logging.WARNING]) is laut


# ---- Die Wege in Learning ----------------------------------------------------------------------------------


def _api(antworten: Callable[[httpx.Request], httpx.Response]) -> arbeiter.Api:
    return arbeiter.Api(LearningClient(
        "http://127.0.0.1:8090/api/v1", "http://127.0.0.1:8091/mcp", KEY, transport=httpx.MockTransport(antworten)))


def test_texte_werden_vor_dem_senden_gekuerzt() -> None:
    gesendet: list[dict[str, Any]] = []

    def antworten(anfrage: httpx.Request) -> httpx.Response:
        gesendet.append(json.loads(anfrage.content))
        return httpx.Response(200, json={"stopp": True})

    api = _api(antworten)
    assert api.stand(runde(), "x" * 9_000, "s" * 400) is True
    api.ende(runde(), Ende("fehler", "\ud83d" + "x" * 9_000, "tagesmenge", JETZT))
    stand, ende = gesendet
    assert (len(stand["text"]), len(stand["schritt"]), stand["marke"]) == (8_000, 300, MARKE)
    assert len(ende["text"]) == 8_000 and ende["weiter_ab"] == JETZT.isoformat()
    assert set(ende) == {"marke", "state", "text", "fehler", "weiter_ab"}


def test_holen_wartet_lange_und_traegt_keinen_kopf(monkeypatch: pytest.MonkeyPatch) -> None:
    gesehen: list[httpx.Request] = []

    def antworten(anfrage: httpx.Request) -> httpx.Response:
        gesehen.append(anfrage)
        return httpx.Response(200, json={"runde": None})

    assert _api(antworten).holen("tagesmenge", JETZT, nur_ohne_modell=True) is None
    [anfrage] = gesehen
    assert anfrage.extensions["timeout"]["read"] >= 60 and "X-Werkstatt-Runde" not in anfrage.headers
    assert json.loads(anfrage.content) == {
        "zustand": "tagesmenge", "weiter_ab": JETZT.isoformat(), "nur_ohne_modell": True}


def test_die_marke_zeigt_sich_nicht() -> None:
    assert MARKE not in repr(runde()) and GEHEIM not in repr(runde()) and "Halb" not in repr(Ende("fertig", "Halb"))


# ---- Start -------------------------------------------------------------------------------------------------


@pytest.fixture
def httpx_log() -> Iterator[logging.Logger]:
    log = logging.getLogger("httpx")
    vorher = log.level
    yield log
    log.setLevel(vorher)


@pytest.mark.parametrize("wert", [None, "", "aus", "An", "AN", " an", "1", "true"])
def test_ohne_den_schalter_laeuft_nichts(monkeypatch: pytest.MonkeyPatch, wert: str | None) -> None:
    def verboten(*angaben: Any, **mehr: Any) -> Any:
        raise AssertionError("ohne Schalter")

    for ort, name in ((werkzeuge, "_client"), (arbeiter, "verwaiste_ordner_loeschen"), (arbeiter, "Budget")):
        monkeypatch.setattr(ort, name, verboten)
    monkeypatch.delenv("LEARNING_GESPRAECH", raising=False)
    if wert is not None:
        monkeypatch.setenv("LEARNING_GESPRAECH", wert)
    assert starte_gespraech() is None and not _faeden()


def test_der_faden_raeumt_auf_holt_und_endet(
    lern: Learning, monkeypatch: pytest.MonkeyPatch, httpx_log: logging.Logger, caplog: pytest.LogCaptureFixture,  # noqa: F811
) -> None:
    caplog.set_level(logging.DEBUG)
    httpx_log.setLevel(logging.NOTSET)
    monkeypatch.setenv("LEARNING_GESPRAECH", "an")
    monkeypatch.delenv("VIBEMIND_BUDGET_MODUL", raising=False)
    monkeypatch.setattr(arbeiter, "_ANLAUF_S", 0.01)
    monkeypatch.setattr(arbeiter, "_ABHOLEN_S", 0.01)
    monkeypatch.setattr(arbeiter, "_ABHOLEN_MAX_S", 0.04)
    aufgeraeumt: list[str] = []
    monkeypatch.setattr(
        arbeiter, "verwaiste_ordner_loeschen", lambda: aufgeraeumt.append(threading.current_thread().name))
    antworten = [httpx.Response(502), httpx.Response(404, json={}), httpx.Response(200, json={"runde": {"id": MARKE}})]
    lern.statt = lambda r: antworten.pop(0) if antworten else httpx.Response(200, json={"runde": None})
    stop = threading.Event()
    faeden = starte_gespraech(stop)
    assert faeden is not None
    _warte(lambda: len(lern.requests) >= 6)
    stop.set()
    for faden in faeden:
        faden.join(5)
    assert not _faeden() and all(f.daemon for f in faeden)
    assert aufgeraeumt == [faeden[0].name]  # im Faden, der Dienst wartet nicht darauf
    assert {r.url.path for r in lern.requests} == {"/api/v1/gespraech/holen"}
    assert json.loads(lern.requests[0].content)["zustand"] == "angehalten"  # ohne Wächter kein Modell
    assert MARKE not in caplog.text and KEY not in caplog.text
    assert "HTTP Request" not in caplog.text  # sonst alle zwei Sekunden eine Zeile


class Takt:
    """Statt des Ereignisses zum Anhalten: Es wartet nicht, merkt sich die Pausen und hält nach `runden` an."""

    def __init__(self, runden: int) -> None:
        self.pausen: list[float] = []
        self._runden = runden

    def wait(self, sekunden: float) -> bool:
        self.pausen.append(sekunden)
        return len(self.pausen) > self._runden


def test_eine_stoerung_steht_einmal_im_log(
    lern: Learning, monkeypatch: pytest.MonkeyPatch, httpx_log: logging.Logger, caplog: pytest.LogCaptureFixture,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Echter Faden, echter Durchlauf, echter Client; nur die Leitung ist nachgestellt."""
    (tmp_path / "waechter.py").write_text(BUDGET_MODUL, encoding="utf-8")
    monkeypatch.setenv("VIBEMIND_BUDGET_MODUL", str(tmp_path / "waechter.py"))
    monkeypatch.setenv("LEARNING_GESPRAECH", "an")
    monkeypatch.setattr(arbeiter, "verwaiste_ordner_loeschen", lambda: 0)
    da = httpx.Response(200, json={"runde": None})

    def weg(anfrage: httpx.Request) -> httpx.Response:
        nummer = len(lern.requests)
        if nummer in (1, 22):
            return da
        if nummer <= 21:
            raise httpx.ConnectError("GEHEIM", request=anfrage)
        return httpx.Response(502)

    lern.statt = weg
    takt = Takt(30)
    faeden = starte_gespraech(takt)  # type: ignore[arg-type]
    assert faeden is not None
    faeden[0].join(20)
    assert len(lern.requests) == 30 and not _faeden()
    assert takt.pausen[:9] == [5.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0, 30.0]
    assert takt.pausen[22:25] == [2.0, 4.0, 8.0]
    # Zwanzig Fehlversuche, wieder da, dann acht anders gescheiterte: zwei Zeilen.
    laut = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(laut) == 2 and "ConnectError" in laut[0] and laut[1].endswith("(HTTP 502)")
    assert "GEHEIM" not in caplog.text and "http://" not in caplog.text


def test_die_uebrigen_werkzeuge_warnen_wie_bisher(lern: Learning, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    lern.statt = lambda r: httpx.Response(502)
    for _ in range(2):
        werkzeuge.werkstatt_kurs_zeigen(KURS)
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == ["Learning answered 502"] * 2


# ---- Anweisung ---------------------------------------------------------------------------------------------


def test_anweisung_nennt_genau_die_werkzeuge() -> None:
    text = arbeiter.ANWEISUNG.read_text(encoding="utf-8")
    assert set(re.findall(r"`([^`]+)`", text)) == SECHZEHN
    assert not {w for w in re.findall(r"[a-zäöü]+(?:_[a-zäöü]+)+", text)} - SECHZEHN
    assert len(text) < 6_000 and len(text.splitlines()) < 90


def test_anweisung_zur_freigabe() -> None:
    text = " ".join(arbeiter.ANWEISUNG.read_text(encoding="utf-8").split())
    assert "Freigeben kann nur ein Mensch, auf dieser Seite unter „Freigabe zeigen“." in text
    assert "Lernende sehen Änderungen erst nach der nächsten Freigabe" in text
    assert "Link am Rechner" not in text and "noch nicht freigegeben" not in text


# ---- Gegen das echte Learning ------------------------------------------------------------------------------


def _quelle(echt: Env) -> None:
    """Eine geänderte Aufgabe wird gegen die Quellen des Kurses geprüft."""
    with echt.sessions.begin() as session:
        quelle = session.scalar(select(LearningSource.id).where(LearningSource.course_id == echt.kurs))
        session.add(LearningSourceChunk(
            id=str(uuid4()), source_id=quelle, source_revision=1, ordinal=0, content="Text", content_hash=sha256(b"Text"),
            locator={"page": 1}, locator_hash=sha256(b"1"), metadata_json={}))


def _offene_aufgabe(echt: Env) -> str:
    task_id = echt.store.aufgabe_anlegen(echt.kurs, chapter_title="K", summary="Zelle")["task_id"]
    echt.store.fassung_anlegen(
        task_id, content=offen(), based_on=None, author_ref="x", reason="Grund", art="neu", findings=[])
    return task_id


def _mensch(echt: Env, runde_id: str) -> dict[str, Any]:
    nachrichten = echt.seite("GET").json()["nachrichten"]
    return next(n for n in nachrichten if n["art"] == "mensch" and n["runde"]["id"] == runde_id)


def test_bildwahl_gegen_das_echte_learning(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _quelle(env)
    aufgabe = _offene_aufgabe(env)
    env.senden("Such ein Bild")
    suche = env.holen()
    env.arbeiter(f"/runden/{suche['id']}/auswahl", {
        "marke": suche["marke"], "task_id": aufgabe, "treffer": [treffer(1, datei="File:Chromosome.svg")]})
    env.beenden(suche, "Bitte wählen Sie.")
    [auswahl] = [n["id"] for n in env.seite("GET").json()["nachrichten"] if n["art"] == "bildauswahl"]

    comm = Commons()
    comm.seiten = [seite("Chromosome.svg", "CC BY-SA 3.0")]
    monkeypatch.setenv(commons.KONTAKT_ENV, "https://example.org/kurse")
    monkeypatch.setenv("LEARNING_CLAW_API_URL", "http://testserver/api/v1")
    monkeypatch.setattr(werkzeuge, "_commons_transport", lambda: httpx.MockTransport(comm.handle))
    monkeypatch.setattr(
        werkzeuge, "LearningClient", functools.partial(LearningClient, transport=env.client._transport))
    gewaehlt = env.seite("POST", "/bildwahl", json={"id": str(uuid4()), "auswahl_id": auswahl, "nummer": 1})
    probe = Probe()
    api = arbeiter.Api(werkzeuge._client())
    assert ein_durchlauf(
        api, budget=probe.budget, lauf=probe.lauf, bild_setzen=arbeiter._bild_setzen, uhr=probe.uhr) is True
    stand = _mensch(env, gewaehlt.json()["runde_id"])["runde"]
    assert (stand["state"], stand["fehler"]) == ("fertig", None)
    assert stand["aenderungen"] == [{"art": "fassung", "task_id": aufgabe, "fassung": 2}]
    fassung = env.store.fassungen(aufgabe)[-1]
    assert fassung["content"]["bild"]["titel"] == "Chromosome.svg" and fassung["author_ref"] == "person-an-der-seite"
    assert not probe.laeufe and not probe.waechter.buchungen


def test_ende_zweimal_und_nach_stille(env: Env) -> None:  # noqa: F811
    api = arbeiter.Api(LearningClient("http://testserver/api/v1", "x", SERVICE_KEY, transport=env.client._transport))
    env.senden("Bitte")
    geholt = api.holen("bereit", None, nur_ohne_modell=False)
    assert geholt is not None and geholt.course_id == env.kurs
    assert api.stand(geholt, "Ich sehe nach.", "Liest den Kurs") is False
    api.ende(geholt, Ende("fertig", "Fertig."))
    api.ende(geholt, Ende("fertig", "Fertig."))
    assert [n["text"] for n in env.seite("GET").json()["nachrichten"] if n["art"] == "agent"] == ["Fertig."]
    with pytest.raises(LearningRejected) as gefangen:
        api.stand(geholt, "x", None)
    assert gefangen.value.code == "runde_beendet"


@pytest.fixture
def anwendung() -> Iterator[str]:
    """Die echte Anwendung auf 127.0.0.1: Der Werkzeug-Server der Runde ist ein eigener Prozess."""
    dienst = uvicorn.Server(uvicorn.Config(runtime_api.app, host="127.0.0.1", port=0, log_level="warning", lifespan="off"))
    faden = threading.Thread(target=dienst.run, daemon=True)
    faden.start()
    _warte(lambda: dienst.started, 30)
    yield f"http://127.0.0.1:{dienst.servers[0].sockets[0].getsockname()[1]}/api/v1"
    dienst.should_exit = True
    faden.join(15)


@nur_mit_cli
def test_die_ganze_kette_ohne_modell(
    env: Env, anwendung: str, abgeschottet: Callable[[str], None], temp: Path, tmp_path: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch, httpx_log: logging.Logger, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    _quelle(env)
    aufgabe = _offene_aufgabe(env)
    (tmp_path / "waechter.py").write_text(BUDGET_MODUL, encoding="utf-8")
    (tmp_path / "probe.env").write_text(f"LEARNING_VIBEMIND_SERVICE_KEY={SERVICE_KEY}\n", encoding="utf-8")
    for name, wert in {
        "LEARNING_GESPRAECH": "an", "VIBEMIND_BUDGET_MODUL": str(tmp_path / "waechter.py"),
        "LEARNING_CLAW_ENV_FILE": str(tmp_path / "probe.env"), "LEARNING_CLAW_API_URL": anwendung,
        cli.CLI_ENV: str(ECHT),
    }.items():
        monkeypatch.setenv(name, wert)
    monkeypatch.setattr(arbeiter, "_ANLAUF_S", 0.0)
    monkeypatch.setattr(arbeiter, "_ABHOLEN_S", 0.2)
    kinder = set(psutil.Process().children(recursive=True))
    angaben = {"task_id": aufgabe, "basis": 1, "felder": {"prompt": "Nennen Sie die Teile."}, "grund": "Kürzer"}
    stop = threading.Event()
    with platzhalter("mcp__kurs__aufgabe_aendern", angaben=angaben) as modell:
        abgeschottet(modell.adresse)
        gesendet = env.senden(f"Bitte kürzer. {GEHEIM}", task_id=aufgabe)
        faeden = starte_gespraech(stop)
        assert faeden is not None
        try:
            _warte(lambda: _mensch(env, gesendet.json()["runde_id"])["runde"]["state"] not in ("wartet", "laeuft"), 120)
        finally:
            stop.set()
            for faden in faeden:
                faden.join(60)

    stand = _mensch(env, gesendet.json()["runde_id"])["runde"]
    assert (stand["state"], stand["fehler"]) == ("fertig", None), caplog.text
    assert stand["aenderungen"] == [{"art": "fassung", "task_id": aufgabe, "fassung": 2}]
    fassung = env.store.fassungen(aufgabe)[-1]
    assert fassung["content"]["prompt"] == "Nennen Sie die Teile." and fassung["author_ref"] == "person-an-der-seite"
    verlauf = env.seite("GET").json()
    assert verlauf["nachrichten"][-1]["art"] == "agent" and verlauf["agent"]["zustand"] == "bereit"
    assert verlauf["nachrichten"][-1]["text"] == f"{VORHER}\n\n{''.join(ANTWORT)}"

    texte = "\n".join(t.get("text", "") for t in teile(modell.anfragen[0]))
    assert GEHEIM in texte and aufgabe in texte
    geschickt = json.dumps(modell.anfragen, ensure_ascii=False)
    assert "Kurs-Agent" in geschickt and SERVICE_KEY not in geschickt and "person-an-der-seite" not in geschickt
    assert "fertig nach" in caplog.text and ", 1 Werkzeugaufrufe" in caplog.text
    assert GEHEIM not in caplog.text and "Nennen Sie" not in caplog.text and SERVICE_KEY not in caplog.text
    assert not _faeden() and not list(temp.iterdir())
    _warte(lambda: not set(psutil.Process().children(recursive=True)) - kinder, 5)
