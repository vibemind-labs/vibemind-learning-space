"""Ein Canvas je Aufgabe: neue Solo-Listensitzungen (Merkmal in `je-aufgabe.json`) bekommen je Aufgabe ein eigenes
PenEcho-Dokument unter dem Schluessel `<sid>#<nummer>`; Sitzungen ohne Merkmal laufen wie bisher auf einem Board."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from spaces.learning.huelle import bruecke as bruecke_modul
from spaces.learning.huelle.anordnung import EINZEL_RECHTECK, ZuVieleAufgaben, anordnung
from spaces.learning.huelle.bruecke import _Sitzung
from spaces.learning.huelle.einstellung import Kurs
from spaces.learning.huelle.lern_mcp import LearningAbgelehnt
from spaces.learning.huelle.penecho_mcp import PenEchoBeschaeftigt, PenEchoNichtErreichbar, aufgaben_titel
from spaces.learning.huelle.zusammenfassung import Kursrueckmeldung

from .test_bruecke import (
    ACTOR, GID, KA, KOPF, KURS, PA, PNG, SID, SID_GA, FakePenEcho, Laeufe, ListenLern, TabMcp, _aufrufe, _bis,
    _anderswo, _gruppen_bruecke, _karten,
    _ruhig, _stand, _status, _tab_penecho, _ueberblick, _vid, _vor, bauen, gruppen_lern_kennung,
)


class JePenEcho(FakePenEcho):
    """Wie FakePenEcho, aber jede Aufgaben-Sitzung (`<sid>#<n>`) hat ihr eigenes Board `board-<n>`; nach
    `vergessen` ein neues (`board-<n>-v1`, ...). `fehler_nach_vergessen`: das naechste `sitzung` danach scheitert."""

    def __init__(self) -> None:
        super().__init__()
        self.vergessen_je: dict[str, int] = {}
        self.fehler_nach_vergessen: Exception | None = None
        self._gerade_vergessen = False

    def vergessen(self, schluessel: str) -> None:
        super().vergessen(schluessel)
        self.vergessen_je[schluessel] = self.vergessen_je.get(schluessel, 0) + 1
        self._gerade_vergessen = True

    def sitzung(self, schluessel: str, titel: str, canvas_id: str | None = None, gruppe: str | None = None) -> str:
        board = super().sitzung(schluessel, titel, canvas_id, gruppe)
        if self._gerade_vergessen:
            self._gerade_vergessen = False
            if self.fehler_nach_vergessen is not None:
                fehler, self.fehler_nach_vergessen = self.fehler_nach_vergessen, None
                raise fehler
        if "#" not in schluessel:
            return board
        stand = self.vergessen_je.get(schluessel, 0)
        return f"board-{schluessel.split('#', 1)[1]}" + (f"-v{stand}" if stand else "")


def _neu_lern(n: int = 3, *, typ: str = "numeric") -> ListenLern:
    """Listenkurs ohne laufende Sitzung: das erste Oeffnen startet einen neuen Durchlauf (Zweig mit Merkmal)."""
    ll = ListenLern(n, typ=typ)
    ll.lern.antworten["learning_course_overview"] = [lambda kw: _ueberblick(None), lambda kw: _ueberblick(ll.turn())]
    ll.lern.antworten["learning_session_start"] = lambda kw: {"session": ll.turn()}
    return ll


def _oeffnen(ll: ListenLern, tmp_path: Path, penecho: FakePenEcho | None = None
             ) -> tuple[TestClient, FakePenEcho, dict[str, Any]]:
    client, _, penecho = bauen(ll.lern, penecho or JePenEcho(), kursende=tmp_path / "kursende.json")
    r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen")
    assert r.status_code == 200, r.text
    _bis(lambda: client.app._flaechenspur.wartend(f"{SID}:setzen:") == 0, 2)
    return client, penecho, r.json()


def _flaechenaufrufe(penecho: FakePenEcho, ab: int = 0) -> list[tuple[Any, ...]]:
    """Aufrufe ab `ab` ohne `dokument_von` (liest nur `dokumente.json`, fuer die Modellangaben der Antworten)."""
    return [a for a in penecho.aufrufe[ab:] if a[0] != "dokument_von"]


def _schluessel(penecho: FakePenEcho) -> list[str]:
    return [a[1] for a in penecho.aufrufe if a[0] in ("sitzung", "vergessen")]


def test_neue_sitzung_bekommt_merkmal(tmp_path: Path) -> None:
    client, _, offen = _oeffnen(_neu_lern(), tmp_path)
    try:
        assert json.loads((tmp_path / "je-aufgabe.json").read_text(encoding="utf-8")) == [SID]
        assert client.app._sitzungen[SID].je_aufgabe is True
        assert _stand(client)["je_aufgabe"] is True
        assert offen["je_aufgabe"] is True and offen["stand"]["je_aufgabe"] is True
    finally:
        client.app.beenden()


def test_oeffnen_setzt_nur_erste_aufgabe_eigenes_board(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, penecho, offen = _oeffnen(ll, tmp_path)
    try:
        assert offen["nummer"] == 1 and offen["flaeche"] is True
        sitzungen = [a for a in penecho.aufrufe if a[0] == "sitzung"]
        assert sitzungen and all(a[1:3] == (f"{SID}#1", "Aufgabe 1: Frage 1") for a in sitzungen)
        assert aufgaben_titel(1, "Frage 1") == "Aufgabe 1: Frage 1"
        assert SID not in _schluessel(penecho)  # nie das gemeinsame Board
        assert ("bereiche_melden", "board-1", [EINZEL_RECHTECK]) in penecho.aufrufe
        task_1 = ll.eintraege[0]["task"]["id"]
        assert [a for a in penecho.aufrufe if a[0] == "aufgabe_setzen"] == [
            ("aufgabe_setzen", "board-1", task_1, "Frage 1", 1)]
        assert penecho.rechtecke == [(1, EINZEL_RECHTECK)] and penecho.zeigen == [(1, True)]
        namen = penecho.namen()
        assert namen.index("bereiche_melden") < namen.index("aufgabe_setzen") < namen.index("dokument_merken")
        assert ("dokument_merken", "board-1") in penecho.aufrufe
        # Keine Hintergrund-Arbeit fuer die uebrigen Aufgaben.
        assert client.app._flaechenspur.zustand(f"{SID}:setzen:2") is None
        assert client.app._sitzungen[SID].aufgaben_boards == {1: "board-1"}
        assert [a["nummer"] for a in offen["aufgaben"]] == [1, 2, 3]
    finally:
        client.app.beenden()


def test_oeffnen_ohne_anordnung_auch_bei_vielen_aufgaben(tmp_path: Path) -> None:
    # Im alten Modell 409 `zu_viele_aufgaben`; je Aufgabe ein Canvas braucht keine gemeinsame Anordnung.
    with pytest.raises(ZuVieleAufgaben):
        anordnung([False] * 45)
    client, penecho, offen = _oeffnen(_neu_lern(45), tmp_path)
    try:
        assert offen["flaeche"] is True and len(offen["aufgaben"]) == 45
        assert penecho.namen().count("aufgabe_setzen") == 1
    finally:
        client.app.beenden()


def test_neues_canvas_wird_ins_bild_geholt(tmp_path: Path) -> None:
    # Mit Rechteck macht `aufgabe_setzen` das Board nur sichtbar; einpassen muss die Huelle selbst (`bereich_zeigen`),
    # sonst steht ein frisch angelegtes Canvas in der Ansicht des vorigen (Abnahme 13.11., Befund F2).
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        namen = [a[0] for a in _flaechenaufrufe(penecho)]
        assert ("bereich_zeigen", "board-1", EINZEL_RECHTECK) in penecho.aufrufe
        assert namen.index("aufgabe_setzen") < namen.index("bereich_zeigen")
        vorher = len(penecho.aufrufe)
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        neu = [a[0] for a in _flaechenaufrufe(penecho, vorher)]
        assert ("bereich_zeigen", "board-2", EINZEL_RECHTECK) in penecho.aufrufe[vorher:]
        assert neu.index("aufgabe_setzen") < neu.index("bereich_zeigen")
        # Scheitert nur das Einpassen, bleibt die Aufgabe gesetzt (Zierde wie der Rahmen).
        def scheitert(session_id: str, rechteck: dict[str, int]) -> None:
            raise PenEchoNichtErreichbar("weg")

        penecho.bereich_zeigen = scheitert  # type: ignore[method-assign]
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 3})
        assert r.status_code == 200 and r.json()["flaeche"] is True
    finally:
        client.app.beenden()


def test_zeigen_legt_canvas_bei_bedarf_an(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    penecho = JePenEcho()
    penecho.dokumente_je_schluessel[f"{SID}#3"] = "doc-3"  # Aufgabe 3 hat schon ein Dokument (vor einem Neustart)
    client, _, _ = _oeffnen(ll, tmp_path, penecho)
    try:
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert r.status_code == 200, r.text
        assert _ohne_modell(r.json()) == {"nummer": 2, "flaeche": True}
        neu = penecho.aufrufe[vorher:]
        assert ("sitzung", f"{SID}#2", "Aufgabe 2: Frage 2") in neu
        assert ("aufgabe_setzen", "board-2", ll.eintraege[1]["task"]["id"], "Frage 2", 2) in neu
        assert ("bereiche_melden", "board-2", [EINZEL_RECHTECK]) in neu
        assert penecho.rechtecke[-1] == (2, EINZEL_RECHTECK) and penecho.zeigen[-1] == (2, True)
        assert client.app._sitzungen[SID].aufgaben_boards == {2: "board-2"}  # die Sitzung von Aufgabe 1 endete

        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert r.status_code == 200 and _ohne_modell(r.json()) == {"nummer": 2, "flaeche": True}
        neu = penecho.aufrufe[vorher:]
        assert "aufgabe_setzen" not in [a[0] for a in neu]
        assert ("bereich_zeigen", "board-2", EINZEL_RECHTECK) in neu

        # Gemerktes Dokument ohne Board in diesem Prozess: nur zeigen (PenEcho holt das Dokument zurueck).
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 3})
        assert r.status_code == 200 and _ohne_modell(r.json()) == {"nummer": 3, "flaeche": True}
        neu = penecho.aufrufe[vorher:]
        assert "aufgabe_setzen" not in [a[0] for a in neu]
        assert ("bereich_zeigen", "board-3", EINZEL_RECHTECK) in neu
        assert SID not in _schluessel(penecho)
    finally:
        client.app.beenden()


def test_aufgaben_canvas_beruehrt_gemeinsames_board_nie(tmp_path: Path) -> None:
    # `sitzung.board` bleibt das gemeinsame Board des alten Modells; Aufgaben-Canvas stehen nur in `aufgaben_boards`.
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        sitzung = client.app._sitzungen[SID]
        assert sitzung.board is None
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 1}).status_code == 200
        assert sitzung.board is None
        assert sitzung.aufgaben_boards == {1: "board-1"}  # nur das Canvas vorn behaelt seine Sitzung
        assert [a for a in penecho.aufrufe if a[0] == "dokument_merken"] == [
            ("dokument_merken", "board-1"), ("dokument_merken", "board-2")]
    finally:
        client.app.beenden()


def test_unbekannte_aufgaben_sitzung_verwirft_altes_board(tmp_path: Path) -> None:
    penecho = JePenEcho()
    client, _, _ = _oeffnen(_neu_lern(3), tmp_path, penecho)
    try:
        sitzung = client.app._sitzungen[SID]
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert sitzung.aufgaben_boards[2] == "board-2"
        # PenEcho kennt die Sitzung nicht mehr: vergessen, neu anlegen, wiederholen.
        penecho.unbekannt_einmal = True
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert _ohne_modell(r.json()) == {"nummer": 2, "flaeche": True}
        assert ("vergessen", f"{SID}#2") in penecho.aufrufe
        assert _flaechenaufrufe(penecho)[-1] == ("bereich_zeigen", "board-2-v1", EINZEL_RECHTECK)
        assert sitzung.aufgaben_boards[2] == "board-2-v1" and sitzung.board is None
        # Scheitert auch das Neuanlegen, bleibt kein veraltetes Board stehen.
        penecho.unbekannt_einmal = True
        penecho.fehler_nach_vergessen = PenEchoNichtErreichbar("weg")
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert _ohne_modell(r.json()) == {"nummer": 2, "flaeche": False}
        assert 2 not in sitzung.aufgaben_boards and sitzung.board is None
    finally:
        client.app.beenden()


def test_alte_sitzung_bleibt_ein_board(tmp_path: Path) -> None:
    # Laufende Sitzung ohne Merkmal (eine andere Sitzung steht in der Datei): ein Board, Bereiche aus `anordnung`.
    (tmp_path / "je-aufgabe.json").write_text(json.dumps(["andere-sitzung"]), encoding="utf-8")
    client, penecho, offen = _oeffnen(ListenLern(3), tmp_path, FakePenEcho())
    try:
        bereiche = anordnung([False] * 3)
        assert set(_schluessel(penecho)) == {SID}
        assert ("bereiche_melden", "pe-1", bereiche) in penecho.aufrufe
        assert ("bereich_zeigen", "pe-1", bereiche[0]) in penecho.aufrufe
        assert sorted(n for n, _ in penecho.rechtecke) == [1, 2, 3]  # die uebrigen im Hintergrund wie bisher
        assert "dokument_von" not in penecho.namen()
        assert client.app._sitzungen[SID].je_aufgabe is False
        assert offen["je_aufgabe"] is False and offen["dokumente"] == {}
        stand = _stand(client)
        assert stand["je_aufgabe"] is False and stand["dokumente"] == {}
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert r.status_code == 200
        assert penecho.aufrufe[-1] == ("bereich_zeigen", "pe-1", bereiche[1])
        assert json.loads((tmp_path / "je-aufgabe.json").read_text(encoding="utf-8")) == ["andere-sitzung"]
    finally:
        client.app.beenden()


def test_neustart_bleibt_je_aufgabe(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, _, _ = _oeffnen(ll, tmp_path)
    client.app.beenden()
    # Zweite Bruecke auf denselben Dateien; Learning nennt jetzt die laufende Sitzung.
    penecho = JePenEcho()
    penecho.dokumente_je_schluessel[f"{SID}#1"] = "doc-1"
    client, penecho, offen = _oeffnen(ll, tmp_path, penecho)
    try:
        assert offen["je_aufgabe"] is True and offen["dokumente"] == {"doc-1": 1}
        assert ("sitzung", f"{SID}#1", "Aufgabe 1: Frage 1") in penecho.aufrufe
        assert SID not in _schluessel(penecho)
    finally:
        client.app.beenden()
    # Dritte Bruecke: zuerst eine Sitzungsroute (Wiederaufbau ueber `_sitzung`), kein Oeffnen.
    client, _, _ = bauen(ll.lern, JePenEcho(), kursende=tmp_path / "kursende.json")
    try:
        assert _stand(client)["je_aufgabe"] is True
        assert client.app._sitzungen[SID].je_aufgabe is True
    finally:
        client.app.beenden()


def test_merkmal_beim_wiederaufbau_in_frei(tmp_path: Path) -> None:
    (tmp_path / "je-aufgabe.json").write_text(json.dumps([SID]), encoding="utf-8")
    client, _, _ = bauen(ListenLern(3).lern, JePenEcho(), kursende=tmp_path / "kursende.json")
    bruecke = client.app
    try:
        andere = _Sitzung(Kurs(course_id="11111111-1111-4111-8111-111111111112", titel="Anderer"),
                          "88888888-8888-4888-8888-888888888888", "lh-1-test")
        bruecke._frei(andere)  # fragt den Ueberblick des Kurses und merkt dessen laufende Sitzung
        assert bruecke._sitzungen[SID].je_aufgabe is True
    finally:
        bruecke.beenden()


def test_gruppe_nie_je_aufgabe(tmp_path: Path) -> None:
    laeufe = Laeufe({gruppen_lern_kennung(PA, GID): SID_GA})
    client, penecho, _, _ = _gruppen_bruecke(laeufe, kursende=tmp_path / "kursende.json")
    try:
        assert client.post(f"/lernen/api/gruppen/{GID}/oeffnen").status_code == 200
        datei = tmp_path / "je-aufgabe.json"
        assert not datei.exists() or SID_GA not in json.loads(datei.read_text(encoding="utf-8"))
        assert client.app._sitzungen[SID_GA].je_aufgabe is False
        assert all("#" not in k for k in _schluessel(penecho))
    finally:
        client.app.beenden()


def test_eigene_dokumente_enthaelt_aufgaben(tmp_path: Path) -> None:
    penecho = _tab_penecho(tmp_path, TabMcp())
    client, _, _ = bauen(ListenLern(3).lern, penecho, kursende=tmp_path / "kursende.json")  # type: ignore[arg-type]
    bruecke = client.app
    try:
        bruecke._sitzungen[SID] = _Sitzung(Kurs(course_id=KURS, titel="Testkurs"), SID, PA, je_aufgabe=True)
        penecho._merken({f"{SID}#1": "doc-1", f"{SID}#2": "doc-2", "fremd#1": "doc-x"}, penecho._dokumentdatei)
        assert bruecke.eigene_dokumente(PA) == frozenset({"doc-1", "doc-2"})
    finally:
        bruecke.beenden()


def test_stand_dokumentkarte(tmp_path: Path) -> None:
    penecho = JePenEcho()
    penecho.dokumente_je_schluessel[f"{SID}#1"] = "doc-1"
    client, _, offen = _oeffnen(_neu_lern(3), tmp_path, penecho)
    try:
        assert _stand(client)["dokumente"] == {"doc-1": 1}
        assert offen["dokumente"] == {"doc-1": 1} and offen["stand"]["dokumente"] == {"doc-1": 1}
    finally:
        client.app.beenden()


# ---- Task 7: Abgabe, Rueckmeldung, Korrektur, Passt, Antwort und Weiter auf dem Canvas der Aufgabe ----

def _aufnahme(tmp_path: Path, nummer: int) -> Path:
    return tmp_path / "aufnahmen" / SID / f"{nummer}.png"


def test_abgabe_nimmt_board_der_aufgabe(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    bruecke = client.app
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 2})
        assert r.status_code == 202, r.text
        neu = penecho.aufrufe[vorher:]
        # Deterministischer Typ (numeric): nur das Ergebnisfeld, auf dem eigenen Canvas, Rechteck EINZEL_RECHTECK.
        assert ("aufgabe_aufnehmen", "board-2", EINZEL_RECHTECK, True) in neu
        assert not {"ergebnis_schnappschuss", "schnappschuss", "aufgabe_setzen"} & {a[0] for a in neu}
        assert _aufnahme(tmp_path, 2).read_bytes() == PNG
        assert bruecke._aufnahme_lesen(SID, 2) == PNG
        _bis(lambda: _ruhig(bruecke), 2)
        (karte,) = [k for k in _karten(penecho) if k[3] == 2]
        assert karte[1] == "board-2" and karte[4:6] == ("2", "Richtig.")
        assert penecho.karten_rechtecke[-1] == (2, EINZEL_RECHTECK)
        assert penecho.aufrufe[-1] == ("dokument_merken", "board-2")
        assert _status(_stand(client), 2) == "rueckmeldung"
        sitzung = bruecke._sitzungen[SID]
        assert sitzung.board is None and SID not in _schluessel(penecho)
        (kw,) = ll.vorschauen()
        assert set(kw["payload"]) == {"handschrift_png_base64", "attempt_id"}
    finally:
        bruecke.beenden()


def test_abgabe_rubrik_nimmt_ganzes_rechteck(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(2, typ="open"), tmp_path)
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 1}).status_code == 202
        assert ("aufgabe_aufnehmen", "board-1", EINZEL_RECHTECK, False) in penecho.aufrufe
        _bis(lambda: _ruhig(client.app), 2)
    finally:
        client.app.beenden()


def test_abgabe_beschaeftigt_409(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    bruecke = client.app
    try:
        penecho.aufnahme_fehler = lambda rechteck: PenEchoBeschaeftigt("CANVAS_BUSY")
        r = client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 1})
        assert r.status_code == 409
        assert r.json() == {"fehler": "FLAECHE_BESCHAEFTIGT"}
        assert (SID, 1) not in bruecke._abgaben
        stand = _stand(client)
        assert _status(stand, 1) == "offen" and stand["wartend"] == 0
        assert ll.vorschauen() == [] and not _aufnahme(tmp_path, 1).exists()
        # Erneut abgeben geht, sobald die Flaeche frei ist.
        penecho.aufnahme_fehler = None
        assert client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 1}).status_code == 202
        _bis(lambda: _ruhig(bruecke), 2)
        assert _status(_stand(client), 1) == "rueckmeldung"
    finally:
        bruecke.beenden()


def test_abgabe_ohne_canvas_legt_es_an(tmp_path: Path) -> None:
    # Aufgabe 3 war nie im Bild (kein Board, kein gemerktes Dokument): erst ihr Canvas setzen, dann aufnehmen.
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        vorher = len(penecho.aufrufe)
        assert client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 3}).status_code == 202
        namen = [a[0] for a in penecho.aufrufe[vorher:]]
        assert ("aufgabe_setzen", "board-3", ll.eintraege[2]["task"]["id"], "Frage 3", 3) in penecho.aufrufe
        assert namen.index("aufgabe_setzen") < namen.index("aufgabe_aufnehmen")
        _bis(lambda: _ruhig(client.app), 2)
    finally:
        client.app.beenden()


def test_abgabe_nach_neustart_nimmt_gemerktes_dokument(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, _, _ = _oeffnen(ll, tmp_path)
    client.app.beenden()
    penecho = JePenEcho()
    penecho.dokumente_je_schluessel[f"{SID}#2"] = "doc-2"
    client, _, _ = bauen(ll.lern, penecho, kursende=tmp_path / "kursende.json")
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 2}).status_code == 202
        assert "aufgabe_setzen" not in penecho.namen()
        assert ("sitzung", f"{SID}#2", "Aufgabe 2: Frage 2") in penecho.aufrufe
        assert ("aufgabe_aufnehmen", "board-2", EINZEL_RECHTECK, True) in penecho.aufrufe
        _bis(lambda: _ruhig(client.app), 2)
        assert [k[1] for k in _karten(penecho)] == ["board-2"]
        assert SID not in _schluessel(penecho)
    finally:
        client.app.beenden()


def test_aufnahme_merken_ueberschreibt(tmp_path: Path) -> None:
    client, _, _ = bauen(ListenLern(1).lern, JePenEcho(), kursende=tmp_path / "kursende.json")
    bruecke = client.app
    try:
        assert bruecke._aufnahme_lesen(SID, 4) is None
        bruecke._aufnahme_merken(SID, 4, b"eins")
        bruecke._aufnahme_merken(SID, 4, b"zwei")
        assert bruecke._aufnahme_lesen(SID, 4) == b"zwei" and _aufnahme(tmp_path, 4).read_bytes() == b"zwei"
        assert [p.name for p in _aufnahme(tmp_path, 4).parent.iterdir()] == ["4.png"]  # keine Temp-Reste
    finally:
        bruecke.beenden()


def test_alte_sitzung_merkt_keine_aufnahme(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(ListenLern(2), tmp_path, FakePenEcho())
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 1}).status_code == 202
        assert ("ergebnis_schnappschuss", "pe-1", 1) in penecho.aufrufe
        assert "aufgabe_aufnehmen" not in penecho.namen()
        _bis(lambda: _ruhig(client.app), 2)
        assert not (tmp_path / "aufnahmen").exists()
    finally:
        client.app.beenden()


def test_korrektur_auf_canvas_der_aufgabe(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    ll.eintraege[1]["vorbewertung"] = _vor(vid=_vid(2), gelesen="2")
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/korrektur",
                        json={"nummer": 2, "vorbewertung_id": _vid(2), "answer": {"value": 2}})
        assert r.status_code == 200, r.text
        assert r.json()["flaeche"] is True
        neu = penecho.aufrufe[vorher:]
        assert [a[1] for a in neu if a[0] == "rueckmeldung_zeigen"] == ["board-2"]
        assert penecho.karten_rechtecke[-1] == (2, EINZEL_RECHTECK)
        # Die Person ist auf dieser Aufgabe: die Ansicht rahmt die neue Karte mit (Abnahme 14.11.).
        namen = [a[0] for a in neu]
        assert ("karte_zeigen", "board-2", EINZEL_RECHTECK) in neu
        assert namen.index("karte_zeigen") > namen.index("rueckmeldung_zeigen")
        assert ("dokument_merken", "board-2") in neu
        assert SID not in _schluessel(penecho)
    finally:
        client.app.beenden()


def test_passt_zeigt_naechste_aufgabe_auf_ihrem_canvas(tmp_path: Path) -> None:
    ll = _neu_lern(45)  # im alten Modell zu viele Aufgaben fuer eine Flaeche
    ll.eintraege[0]["vorbewertung"] = _vor(vid=_vid(1), gelesen="1")
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/passt", json={"nummer": 1, "vorbewertung_id": _vid(1)})
        assert r.status_code == 200, r.text
        assert r.json()["weiter_zu"] == 2
        neu = penecho.aufrufe[vorher:]
        # Aufgabe 2 hatte noch kein Canvas: anlegen und zeigen.
        assert ("aufgabe_setzen", "board-2", ll.eintraege[1]["task"]["id"], "Frage 2", 2) in neu
        assert penecho.zeigen[-1] == (2, True)
        # Hat die naechste Aufgabe ihr Canvas schon, nur zeigen.
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 3}).status_code == 200
        ll.eintraege[1]["vorbewertung"] = _vor(vid=_vid(2), gelesen="2")
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/passt", json={"nummer": 2, "vorbewertung_id": _vid(2)})
        assert r.status_code == 200 and r.json()["weiter_zu"] == 3
        neu = _flaechenaufrufe(penecho, vorher)
        assert "aufgabe_setzen" not in [a[0] for a in neu]
        assert ("bereich_zeigen", "board-3", EINZEL_RECHTECK) in neu
        assert neu[-1] == ("dokument_merken", "board-3")
        assert SID not in _schluessel(penecho) and client.app._sitzungen[SID].board is None
    finally:
        client.app.beenden()


def test_antwort_rueckmeldung_auf_canvas_der_aufgabe(tmp_path: Path) -> None:
    ll = _neu_lern(3, typ="code")
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/antwort", json={"nummer": 1, "answer": {"code": "x"}})
        assert r.status_code == 200, r.text
        assert r.json()["flaeche"] is True and r.json()["weiter_zu"] == 2
        neu = penecho.aufrufe[vorher:]
        (setzen,) = [a for a in neu if a[0] == "rueckmeldung_setzen"]
        assert setzen[1] == "board-1" and setzen[4] == "Rückmeldung zu Aufgabe 1"
        assert penecho.rueckmeldung_rechtecke[-1] == (1, EINZEL_RECHTECK)
        assert neu.index(setzen) < neu.index(("dokument_merken", "board-1"))
        assert not {"aufgabe_setzen", "bereich_zeigen"} & {a[0] for a in neu}  # die Rueckmeldung bleibt im Bild
        assert SID not in _schluessel(penecho)
    finally:
        client.app.beenden()


def test_weiter_zeigt_aktuelle_aufgabe_auf_ihrem_canvas(tmp_path: Path) -> None:
    ll = _neu_lern(45)
    ll.eintraege[0]["status"] = "bestaetigt"
    client, penecho, offen = _oeffnen(ll, tmp_path)
    try:
        assert offen["nummer"] == 2
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/weiter")
        assert r.status_code == 200, r.text
        assert r.json()["nummer"] == 2 and r.json()["flaeche"] is True
        assert _flaechenaufrufe(penecho, vorher) == [("sitzung", f"{SID}#2", "Aufgabe 2: Frage 2"),
                                            ("bereich_zeigen", "board-2", EINZEL_RECHTECK),
                                            ("dokument_merken", "board-2")]
    finally:
        client.app.beenden()


class MerkPenEcho(JePenEcho):
    """Wie JePenEcho, aber `dokument_merken` merkt wie PenEchoMcp das Dokument (`doc-<n>`) zum Schluessel `<sid>#<n>`
    des Boards: so taucht ein spaeter angelegtes Canvas in `dokument_von` (und damit in `dokumente`) auf."""

    def __init__(self) -> None:
        super().__init__()
        self._schluessel_von: dict[str, str] = {}

    def sitzung(self, schluessel: str, titel: str, canvas_id: str | None = None, gruppe: str | None = None) -> str:
        board = super().sitzung(schluessel, titel, canvas_id, gruppe)
        self._schluessel_von[board] = schluessel
        return board

    def dokument_merken(self, session_id: str) -> bool:
        ergebnis = super().dokument_merken(session_id)
        schluessel = self._schluessel_von.get(session_id)
        if schluessel is not None and "#" in schluessel:
            self.dokumente_je_schluessel[schluessel] = "doc-" + schluessel.split("#", 1)[1]
        return ergebnis


def _ohne_modell(antwort: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in antwort.items() if k not in ("je_aufgabe", "dokumente")}


def test_zeigen_neue_aufgabe_bringt_ihr_dokument(tmp_path: Path) -> None:
    # Die Seite ordnet PenEcho-Nachrichten ueber `dokumente` zu: ein erst jetzt angelegtes Canvas muss darin stehen.
    client, _, offen = _oeffnen(_neu_lern(3), tmp_path, MerkPenEcho())
    try:
        assert offen["dokumente"] == {"doc-1": 1}
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert r.status_code == 200, r.text
        assert r.json() == {"nummer": 2, "flaeche": True, "je_aufgabe": True, "dokumente": {"doc-1": 1, "doc-2": 2}}
    finally:
        client.app.beenden()


def test_passt_mit_weiter_zu_bringt_dessen_dokument(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    ll.eintraege[0]["vorbewertung"] = _vor(vid=_vid(1), gelesen="1")
    client, _, _ = _oeffnen(ll, tmp_path, MerkPenEcho())
    try:
        r = client.post(f"/lernen/api/sitzungen/{SID}/passt", json={"nummer": 1, "vorbewertung_id": _vid(1)})
        assert r.status_code == 200, r.text
        assert r.json()["weiter_zu"] == 2
        assert r.json()["je_aufgabe"] is True and r.json()["dokumente"] == {"doc-1": 1, "doc-2": 2}
    finally:
        client.app.beenden()


def test_weiter_antwort_abgeben_korrektur_bringen_dokumente(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    ll.eintraege[0]["status"] = "bestaetigt"
    ll.eintraege[2]["vorbewertung"] = _vor(vid=_vid(3), gelesen="3")
    client, _, _ = _oeffnen(ll, tmp_path, MerkPenEcho())
    try:
        r = client.post(f"/lernen/api/sitzungen/{SID}/weiter")
        assert r.status_code == 200, r.text
        assert r.json()["je_aufgabe"] is True and r.json()["dokumente"] == {"doc-2": 2}
        r = client.post(f"/lernen/api/sitzungen/{SID}/korrektur",
                        json={"nummer": 3, "vorbewertung_id": _vid(3), "answer": {"value": 3}})
        assert r.status_code == 200, r.text
        assert r.json()["je_aufgabe"] is True and r.json()["dokumente"] == {"doc-2": 2, "doc-3": 3}
        r = client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 2})
        assert r.status_code == 202, r.text
        assert r.json()["je_aufgabe"] is True and r.json()["dokumente"] == {"doc-2": 2, "doc-3": 3}
        _bis(lambda: _ruhig(client.app), 2)
    finally:
        client.app.beenden()


def test_antwort_bringt_dokumente(tmp_path: Path) -> None:
    client, _, _ = _oeffnen(_neu_lern(3, typ="code"), tmp_path, MerkPenEcho())
    try:
        r = client.post(f"/lernen/api/sitzungen/{SID}/antwort", json={"nummer": 1, "answer": {"code": "x"}})
        assert r.status_code == 200, r.text
        assert r.json()["je_aufgabe"] is True and r.json()["dokumente"] == {"doc-1": 1}
    finally:
        client.app.beenden()


def test_alte_sitzung_antworten_ohne_modellangaben(tmp_path: Path) -> None:
    # Ohne Merkmal bleiben die Antworten von zeigen, weiter, passt und abgeben wie bisher (kein je_aufgabe/dokumente).
    (tmp_path / "je-aufgabe.json").write_text(json.dumps(["andere-sitzung"]), encoding="utf-8")
    ll = ListenLern(3)
    ll.eintraege[0]["vorbewertung"] = _vor(vid=_vid(1), gelesen="1")
    client, _, _ = _oeffnen(ll, tmp_path, FakePenEcho())
    try:
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert r.status_code == 200 and r.json() == {"nummer": 2, "flaeche": True}
        for r in (client.post(f"/lernen/api/sitzungen/{SID}/weiter"),
                  client.post(f"/lernen/api/sitzungen/{SID}/passt", json={"nummer": 1, "vorbewertung_id": _vid(1)}),
                  client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 2})):
            assert r.status_code in (200, 202), r.text
            assert "je_aufgabe" not in r.json() and "dokumente" not in r.json()
        _bis(lambda: _ruhig(client.app), 2)
    finally:
        client.app.beenden()


def test_karte_kommt_mit_dem_canvas(tmp_path: Path) -> None:
    # Wie im alten Modell (Setzen samt Karte): bekommt eine offene Aufgabe mit Vorbewertung ein neues Canvas,
    # kommt ihre Karte mit; beim Oeffnen ebenso fuer die erste offene Aufgabe.
    ll = _neu_lern(3)
    ll.eintraege[0]["vorbewertung"] = _vor(vid=_vid(1), gelesen="1")
    ll.eintraege[1]["vorbewertung"] = _vor(vid=_vid(2), gelesen="2")
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        assert [(k[1], k[3]) for k in _karten(penecho)] == [("board-1", 1)]
        # Abnahme 14.11.: die Karte liegt rechts neben dem 2000 breiten Bereich; nach dem Setzen rahmt die Ansicht
        # Bereich und Karte (`karte_zeigen`), sonst war sie rechts abgeschnitten.
        namen = [a[:3] for a in penecho.aufrufe]
        assert namen.index(("karte_zeigen", "board-1", EINZEL_RECHTECK)) > \
            [a[0] for a in penecho.aufrufe].index("rueckmeldung_zeigen")
        vorher = len(penecho.aufrufe)
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert [(k[1], k[3]) for k in _karten(penecho)] == [("board-1", 1), ("board-2", 2)]
        assert penecho.karten_rechtecke == [(1, EINZEL_RECHTECK), (2, EINZEL_RECHTECK)]
        # Danach endet nur noch die Sitzung des verlassenen Canvas.
        assert [a[0] for a in _flaechenaufrufe(penecho, vorher) if a[0] != "sitzung"][-3:] == \
            ["rueckmeldung_zeigen", "karte_zeigen", "sitzung_schliessen"]
        # Auch ein vorhandenes Canvas bekommt die Karte wieder (sie ersetzt die vorige, steht also nie doppelt);
        # die Ansicht rahmt dann gleich Bereich und Karte.
        vorher = len(penecho.aufrufe)
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        neu = [a[0] for a in _flaechenaufrufe(penecho, vorher) if a[0] != "sitzung"]
        assert neu == ["karte_zeigen", "rueckmeldung_zeigen"]
        assert [(k[1], k[3]) for k in _karten(penecho)][-1] == ("board-2", 2)
        assert SID not in _schluessel(penecho)
    finally:
        client.app.beenden()


def test_verlorene_karte_kommt_auf_vorhandenes_canvas_zurueck(tmp_path: Path) -> None:
    # Die Karte fiel unterwegs weg (Kurswechsel, Neustart waehrend der Bewertung), Learning kennt die Vorbewertung:
    # Zeigen und Weiter auf ein vorhandenes Canvas setzen sie wieder; eine bestaetigte Aufgabe bekommt keine.
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert _karten(penecho) == []
        ll.eintraege[1]["vorbewertung"] = _vor(vid=_vid(2), gelesen="2")
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert [(k[1], k[3]) for k in _karten(penecho)] == [("board-2", 2)]
        assert penecho.karten_rechtecke[-1] == (2, EINZEL_RECHTECK)
        ll.eintraege[0]["vorbewertung"] = _vor(vid=_vid(1), gelesen="1")
        r = client.post(f"/lernen/api/sitzungen/{SID}/weiter")
        assert r.status_code == 200 and r.json()["nummer"] == 1
        assert [(k[1], k[3]) for k in _karten(penecho)][-1] == ("board-1", 1)
        ll.eintraege[2]["status"] = "bestaetigt"
        ll.eintraege[2]["vorbewertung"] = _vor(vid=_vid(3), gelesen="3")
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 3}).status_code == 200
        assert all(k[3] != 3 for k in _karten(penecho))
    finally:
        client.app.beenden()


def test_gescheiterte_abgabe_nimmt_ihre_aufnahme_zurueck(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    bruecke = client.app
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 1}).status_code == 202
        _bis(lambda: _ruhig(bruecke), 2)
        assert _aufnahme(tmp_path, 1).read_bytes() == PNG
        # Die naechste Abgabe scheitert nach dem Merken (Einreihen abgelehnt): die bewertete Aufnahme bleibt.
        penecho.bild = PNG[:8] + b"neu" * 8
        bruecke._modellspur.einreihen = lambda *a, **kw: False
        r = client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 1})
        assert r.status_code == 409 and r.json()["code"] == "laeuft_schon"
        assert _aufnahme(tmp_path, 1).read_bytes() == PNG
        # Ohne vorige Aufnahme faellt die neue Datei weg.
        r = client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": 2})
        assert r.status_code == 409
        assert not _aufnahme(tmp_path, 2).exists()
        assert sorted(p.name for p in _aufnahme(tmp_path, 1).parent.iterdir()) == ["1.png"]
    finally:
        bruecke.beenden()


@pytest.mark.parametrize(("route", "body"), [
    ("abgeben", {"revision": 1}),
    ("korrektur", {"revision": 1, "vorbewertung_id": "55555555-5555-4555-8555-555555555601", "answer": {}}),
    ("passt", {"revision": 1, "vorbewertung_id": "55555555-5555-4555-8555-555555555601"}),
    ("antwort", {"revision": 1, "answer": {}}),
])
def test_alter_weg_ohne_nummer_nie_auf_gemeinsames_board(tmp_path: Path, route: str, body: dict[str, Any]) -> None:
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        r = client.post(f"/lernen/api/sitzungen/{SID}/{route}", json=body)
        assert r.status_code == 409 and r.json()["code"] == "nicht_im_listenmodus"
        assert SID not in _schluessel(penecho)
        assert not {"learning_task_preview", "learning_task_confirm", "learning_task_answer"} & set(ll.lern.tools())
    finally:
        client.app.beenden()


# ---- Task 8: Kursrueckmeldung, Kursbericht, PDF und Aufraeumen am Kursende ------------------------------------

KI_ANTWORT = {"grader": "ki_flaeche", "staerken": "Sie rechnen sicher.", "luecken": "Einheiten fehlen.",
              "naechste_schritte": "Üben Sie Einheiten."}


class KursBewerter:
    """Bewerter mit Kursrueckmeldung (wie KiBewerter); `antwort` ist die Antwort der Flaechen-KI oder None.

    `halt`: die Anfrage wartet darauf (wie ein langsames Modell); `faeden` haelt fest, in welchem Faden sie lief.
    """

    aktiv = True

    def __init__(self, antwort: dict[str, Any] | None) -> None:
        self.antwort = antwort
        self.daten: list[dict[str, Any]] = []
        self.faeden: list[str] = []
        self.halt: threading.Event | None = None

    def bewerten(self, bild_png: bytes, daten: dict[str, Any]) -> None:
        return None

    def kursrueckmeldung(self, daten: dict[str, Any]) -> dict[str, Any] | None:
        self.faeden.append(threading.current_thread().name)
        if self.halt is not None:
            assert self.halt.wait(5), "Kursrueckmeldung nie freigegeben"
        self.daten.append(daten)
        return self.antwort

    gelernt_antwort: dict[str, Any] | None = None

    def gelernt(self, daten: dict[str, Any]) -> dict[str, Any] | None:
        self.__dict__.setdefault("gelernt_daten", []).append(daten)
        return self.gelernt_antwort

def _kurs_oeffnen(ll: ListenLern, tmp_path: Path, bewerter: Any = None, penecho: FakePenEcho | None = None
                  ) -> tuple[TestClient, FakePenEcho]:
    ll.lern.antworten["learning_task_bewertungsdaten"] = lambda kw: {}
    client, _, penecho = bauen(ll.lern, penecho or JePenEcho(), kursende=tmp_path / "kursende.json",
                               bewerter=bewerter)
    r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen", headers={KOPF: KA})
    assert r.status_code == 200, r.text
    return client, penecho


def _abgeben_passt(client: TestClient, nummer: int) -> dict[str, Any]:
    r = client.post(f"/lernen/api/sitzungen/{SID}/abgeben", json={"nummer": nummer}, headers={KOPF: KA})
    assert r.status_code == 202, r.text
    _bis(lambda: _ruhig(client.app), 2)
    r = client.post(f"/lernen/api/sitzungen/{SID}/passt", json={"nummer": nummer, "vorbewertung_id": _vid(nummer)},
                    headers={KOPF: KA})
    assert r.status_code == 200, r.text
    return r.json()


def _rueckmeldungen(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "kursrueckmeldungen.json").read_text(encoding="utf-8"))


FOLGT = "Die ausführliche Rückmeldung wird erstellt …"


def _kurs_ruhig(bruecke: Any) -> bool:
    """Keine Kursrueckmeldung mehr in der Modellspur und keine Kurskarte mehr in der Flaechenspur."""
    return bruecke._modellspur.wartend(f"{SID}:kurs") == 0 and bruecke._flaechenspur.wartend(f"{SID}:kurs") == 0


def _berichtstexte(penecho: FakePenEcho) -> list[str]:
    return [a[3] for a in penecho.aufrufe if a[0] == "bericht_zeigen"]


def test_kursbericht_ki_und_schliessen(tmp_path: Path) -> None:
    ll = _neu_lern(2)
    bewerter = KursBewerter(KI_ANTWORT)
    bewerter.halt = threading.Event()
    client, penecho = _kurs_oeffnen(ll, tmp_path, bewerter)
    bruecke = client.app
    try:
        _abgeben_passt(client, 1)
        vorher = len(penecho.aufrufe)
        _abgeben_passt(client, 2)  # Kursende: kehrt zurueck, waehrend die Flaechen-KI noch rechnet
        _bis(lambda: "dokumente_schliessen" in penecho.namen(), 2)  # das Schliessen laeuft in der Flaechenspur
        neu = penecho.aufrufe[vorher:]
        assert ("sitzung", f"{SID}#kurs", "Kursrückmeldung", KA) in neu
        (bericht,) = [a for a in neu if a[0] == "bericht_zeigen"]
        assert bericht[1:3] == ("board-kurs", SID) and bericht[4] == (1, 2)
        assert penecho.bericht_bilder[-1] == {1: PNG, 2: PNG} and penecho.bericht_rechtecke[-1] is None
        text = bericht[3]
        # Sofort: die Zahlen und der feste Hinweis, die Flaechen-KI wurde unter `_ablauf` nicht gefragt.
        assert text.startswith("# Bericht: ") and "## Kursrückmeldung" in text
        assert "**Stärken:** 1 von 2 Aufgaben richtig." in text and text.rstrip().endswith(FOLGT)
        assert bewerter.daten == [] and not (tmp_path / "kursrueckmeldungen.json").exists()
        assert ("bereich_zeigen", "board-kurs", EINZEL_RECHTECK) in neu
        assert ("dokument_merken", "board-kurs") in neu
        assert [a[1:] for a in neu if a[0] == "dokumente_schliessen"] == [((f"{SID}#1", f"{SID}#2"), KA)]
        # Nach dem Bericht holt nichts mehr ein Aufgaben-Canvas nach vorn.
        i = max(k for k, a in enumerate(neu) if a[0] == "bericht_zeigen")
        assert not [a for a in neu[i:] if a[0] in ("bereich_zeigen", "aufgabe_setzen")]
        assert bruecke._sitzungen[SID].bericht_gezeigt is True
        # Im Hintergrund: Antwort der Flaechen-KI, gespeichert, dieselbe Karte neu (ohne Hinweis, ohne Zeigen).
        vorher = len(penecho.aufrufe)
        bewerter.halt.set()
        _bis(lambda: _kurs_ruhig(bruecke), 2)
        assert bewerter.faeden == ["spur-modell"]
        neu = penecho.aufrufe[vorher:]
        (bericht,) = [a for a in neu if a[0] == "bericht_zeigen"]
        assert bericht[1:3] == ("board-kurs", SID)
        assert "**Stärken:** Sie rechnen sicher." in bericht[3]
        assert "**Nächste Schritte:** Üben Sie Einheiten." in bericht[3]
        assert FOLGT not in bericht[3] and "bereich_zeigen" not in [a[0] for a in neu]
        assert _rueckmeldungen(tmp_path)[SID] == {
            "staerken": "Sie rechnen sicher.", "luecken": "Einheiten fehlen.",
            "naechste_schritte": "Üben Sie Einheiten.", "quelle": "ki_flaeche"}
        (daten,) = bewerter.daten
        assert set(daten) == {"kurs", "aufgaben", "begriffe"}
        assert [a["nummer"] for a in daten["aufgaben"]] == [1, 2] and "musterloesung" not in repr(daten)
        assert "schnappschuss" not in penecho.namen() and "ergebnis_schnappschuss" not in penecho.namen()
        assert SID not in _schluessel(penecho) and bruecke._sitzungen[SID].board is None
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False)
        assert z.rueckmeldung is not None and z.rueckmeldung.quelle == "ki_flaeche"
    finally:
        bruecke.beenden()


class HalteSchliessen(JePenEcho):
    """Das Schliessen wartet auf `frei`; es haelt seinen Faden fest und ob `_ablauf` nach der Freigabe belegt war
    (die Route ist dann laengst fertig: laeuft das Schliessen unter `_ablauf`, ist er belegt)."""

    def __init__(self) -> None:
        super().__init__()
        self.frei = threading.Event()
        self.bruecke: Any = None
        self.faeden: list[str] = []
        self.ablauf_belegt: list[bool] = []

    def dokumente_schliessen(self, schluessel: Any, canvas_id: str) -> dict[str, bool]:
        self.faeden.append(threading.current_thread().name)
        assert self.frei.wait(5), "Schliessen nie freigegeben"
        self.ablauf_belegt.append(self.bruecke._ablauf.locked())
        return super().dokumente_schliessen(schluessel, canvas_id)


def test_kursende_schliesst_aufgaben_in_der_flaechenspur(tmp_path: Path) -> None:
    # 100 Aufgaben unter `_ablauf` hielten jede Person sekundenlang auf: das Schliessen ist eine Arbeit der
    # Flaechenspur, mit einem Aufruf fuer alle Aufgaben (penecho_mcp listet die Canvas einmal).
    ll = _neu_lern(3)
    penecho = HalteSchliessen()
    client, _ = _kurs_oeffnen(ll, tmp_path, None, penecho)
    bruecke = client.app
    penecho.bruecke = bruecke
    try:
        for nummer in (1, 2):
            _abgeben_passt(client, nummer)
        _abgeben_passt(client, 3)  # Kursende: die Antwort kommt, waehrend das Schliessen noch wartet
        assert bruecke._sitzungen[SID].bericht_gezeigt is True
        _bis(lambda: penecho.faeden != [], 2)
        assert penecho.faeden == ["spur-flaeche"]
        penecho.frei.set()
        _bis(lambda: _kurs_ruhig(bruecke), 2)
        assert penecho.ablauf_belegt == [False]
        assert [a[1:] for a in penecho.aufrufe if a[0] == "dokumente_schliessen"] == [
            ((f"{SID}#1", f"{SID}#2", f"{SID}#3"), KA)]
        assert "dokument_schliessen" not in penecho.namen()
    finally:
        penecho.frei.set()
        bruecke.beenden()


def test_kursende_schliessen_entfaellt_nach_kurswechsel(tmp_path: Path) -> None:
    ll = _neu_lern(2)
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    try:
        sitzung = bruecke._sitzungen[SID]
        bruecke._zuletzt[sitzung.lern_actor] = "andere-sitzung"
        bruecke._im_hintergrund_schliessen(sitzung, (1, 2))
        assert "dokumente_schliessen" not in penecho.namen()
    finally:
        bruecke.beenden()


class KaputterBewerter(KursBewerter):
    def kursrueckmeldung(self, daten: dict[str, Any]) -> dict[str, Any] | None:
        super().kursrueckmeldung(daten)
        raise RuntimeError("weg")


@pytest.mark.parametrize("bewerter", [KursBewerter(None), KaputterBewerter(None), None],
                         ids=["endpunkt-none", "endpunkt-fehler", "ohne-bewerter"])
def test_kursbericht_ohne_endpunkt_und_ohne_schliessen(tmp_path: Path, bewerter: Any) -> None:
    ll = _neu_lern(2)
    penecho = JePenEcho()
    penecho.schliessen_ergebnis = False
    client, _ = _kurs_oeffnen(ll, tmp_path, bewerter, penecho)
    bruecke = client.app
    try:
        _abgeben_passt(client, 1)
        _abgeben_passt(client, 2)
        _bis(lambda: _kurs_ruhig(bruecke), 2)
        # Der Zahlen-Rueckfall wird nie gespeichert (ein spaeteres Oeffnen fragt die Flaechen-KI erneut).
        assert not (tmp_path / "kursrueckmeldungen.json").exists()
        assert SID in json.loads((tmp_path / "kursende.json").read_text(encoding="utf-8")).values()
        assert [a[1] for a in penecho.aufrufe if a[0] == "dokumente_schliessen"] == [(f"{SID}#1", f"{SID}#2")]
        texte = _berichtstexte(penecho)
        # BERICHT (Learning): Aufgabe 1 mit 1.0 richtig, Aufgabe 2 mit 0.7 nur teilweise.
        assert "**Stärken:** 1 von 2 Aufgaben richtig." in texte[-1] and "**Lücken:** Offen: Aufgabe 2." in texte[-1]
        assert FOLGT not in texte[-1]  # die Karte bleibt ohne Hinweis
        assert len(texte) == (1 if bewerter is None else 2)
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False)
        assert z.rueckmeldung is not None and z.rueckmeldung.quelle == "zahlen"  # das PDF nimmt die Zahlen
    finally:
        bruecke.beenden()

def test_zusammenfassung_je_aufgabe_aus_aufnahmen_auch_ueber_zwanzig(tmp_path: Path) -> None:
    ll = _neu_lern(45)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    bruecke = client.app
    try:
        bruecke._aufnahme_merken(SID, 1, PNG)
        bruecke._aufnahme_merken(SID, 30, PNG)
        bruecke._kursrueckmeldung_merken(SID, Kursrueckmeldung("S", "L", "N", "ki_flaeche"))
        assert _rueckmeldungen(tmp_path)[SID]["staerken"] == "S"
        vorher = len(penecho.aufrufe)
        r = client.get(f"/lernen/api/sitzungen/{SID}/zusammenfassung.pdf")
        assert r.status_code == 200 and r.content.startswith(b"%PDF")
        # Nur das Canvas vorn wird frisch aufgenommen (es ist sichtbar); kein anderes Board, keine Anordnung.
        assert penecho.aufrufe[vorher:] == [("ganze_flaeche", "board-1")]
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=True)
        assert [a.bild for a in z.aufgaben][:2] == [PNG, None] and z.aufgaben[29].bild == PNG
        assert z.rueckmeldung is not None and (z.rueckmeldung.staerken, z.rueckmeldung.quelle) == ("S", "ki_flaeche")
        assert bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False).aufgaben[0].bild is None
    finally:
        bruecke.beenden()


def _beendet(n: int, tmp_path: Path) -> ListenLern:
    """Abgeschlossener Listenkurs mit Merkmal und gemerktem Kursende (wie nach einem Neustart der Huelle)."""
    ll = ListenLern(n)
    for i, e in enumerate(ll.eintraege, start=1):
        e["status"], e["vorbewertung"] = "bestaetigt", _vor(vid=_vid(i), gelesen=str(i))
    ll.lern.antworten["learning_course_overview"] = lambda kw: _ueberblick(None)
    (tmp_path / "kursende.json").write_text(json.dumps({f"{ACTOR}|{KURS}": SID}), encoding="utf-8")
    (tmp_path / "je-aufgabe.json").write_text(json.dumps([SID]), encoding="utf-8")
    return ll


def test_oeffnen_nach_kursende_zeigt_kursrueckmeldung(tmp_path: Path) -> None:
    ll = _beendet(45, tmp_path)
    bewerter = KursBewerter(KI_ANTWORT)
    client, penecho = _kurs_oeffnen(ll, tmp_path, bewerter)
    bruecke = client.app
    try:
        assert bruecke._sitzungen[SID].je_aufgabe is True
        assert ("sitzung", f"{SID}#kurs", "Kursrückmeldung", KA) in penecho.aufrufe
        _bis(lambda: _kurs_ruhig(bruecke), 2)
        assert [a[1] for a in penecho.aufrufe if a[0] == "bericht_zeigen"] == ["board-kurs", "board-kurs"]
        assert SID not in _schluessel(penecho) and len(bewerter.daten) == 1
        assert _rueckmeldungen(tmp_path)[SID]["quelle"] == "ki_flaeche"
        # Erneutes Oeffnen nach der KI-Antwort: das Kurs-Canvas nach vorn, kein zweiter Bericht, nichts eingereiht.
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen", headers={KOPF: KA})
        assert r.status_code == 200 and r.json()["abgeschlossen"] is True
        assert bruecke._modellspur.wartend(f"{SID}:kurs") == 0
        neu = penecho.aufrufe[vorher:]
        assert ("bereich_zeigen", "board-kurs", EINZEL_RECHTECK) in neu and "bericht_zeigen" not in [a[0] for a in neu]
        _bis(lambda: _kurs_ruhig(bruecke), 2)
        assert len(bewerter.daten) == 1
    finally:
        bruecke.beenden()
    # Nach einem Neustart: die gespeicherte Rueckmeldung gilt, die Flaechen-KI wird nicht erneut gefragt. Keine
    # gemeinsame Anordnung (45 Aufgaben, `_bereiche` wuerde `zu_viele_aufgaben` melden).
    bewerter2 = KursBewerter(KI_ANTWORT)
    client, _, penecho = bauen(ll.lern, JePenEcho(), kursende=tmp_path / "kursende.json", bewerter=bewerter2)

    def ohne_anordnung(*_: Any) -> None:
        raise AssertionError("_bereiche im Modell je Aufgabe")

    client.app._bereiche = ohne_anordnung
    try:
        r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen", headers={KOPF: KA})
        assert r.status_code == 200 and r.json()["abgeschlossen"] is True
        assert client.app._modellspur.wartend(f"{SID}:kurs") == 0
        (bericht,) = [a for a in penecho.aufrufe if a[0] == "bericht_zeigen"]
        assert bericht[1] == "board-kurs" and "Sie rechnen sicher." in bericht[3] and FOLGT not in bericht[3]
        assert bewerter2.daten == [] and SID not in _schluessel(penecho)
    finally:
        client.app.beenden()


def test_oeffnen_nach_kursende_meldet_flaeche_ehrlich(tmp_path: Path) -> None:
    # Abnahme 13.11. (F3): die Seite oeffnet beim Laden, bevor die Flaeche verbunden ist. Kam das Kurs-Canvas nicht nach
    # vorn, muss `flaeche` false sein, sonst verbindet die Seite nie neu und die Flaeche bleibt leer.
    ll = _beendet(2, tmp_path)
    penecho = JePenEcho()
    penecho.fehler = PenEchoNichtErreichbar("weg")
    ll.lern.antworten["learning_task_bewertungsdaten"] = lambda kw: {}
    client, _, _ = bauen(ll.lern, penecho, kursende=tmp_path / "kursende.json")
    try:
        r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen", headers={KOPF: KA})
        assert r.status_code == 200 and r.json()["abgeschlossen"] is True
        assert r.json()["flaeche"] is False
        penecho.fehler = None
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen", headers={KOPF: KA})
        assert r.status_code == 200 and r.json()["flaeche"] is True
        assert ("bereich_zeigen", "board-kurs", EINZEL_RECHTECK) in penecho.aufrufe[vorher:]
        # Schon gezeigt: erneutes Oeffnen holt nur das Kurs-Canvas nach vorn; scheitert das, wieder false.
        penecho.fehler = PenEchoNichtErreichbar("weg")
        r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen", headers={KOPF: KA})
        assert r.status_code == 200 and r.json()["flaeche"] is False
    finally:
        client.app.beenden()


def test_oeffnen_nach_kursende_alte_sitzung_bleibt_flaeche_true(tmp_path: Path) -> None:
    # Ohne Merkmal (ein Board) bleibt die Antwort am Kursende wie bisher.
    ll = _beendet(2, tmp_path)
    (tmp_path / "je-aufgabe.json").write_text(json.dumps(["andere-sitzung"]), encoding="utf-8")
    penecho = FakePenEcho()
    penecho.fehler = PenEchoNichtErreichbar("weg")
    ll.lern.antworten["learning_task_bewertungsdaten"] = lambda kw: {}
    client, _, _ = bauen(ll.lern, penecho, kursende=tmp_path / "kursende.json")
    try:
        r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen", headers={KOPF: KA})
        assert r.status_code == 200 and r.json()["flaeche"] is True
    finally:
        client.app.beenden()


def test_oeffnen_nach_gescheiterter_ki_fragt_erneut(tmp_path: Path) -> None:
    # Ohne gespeicherte KI-Rueckmeldung fragt ein spaeteres Oeffnen die Flaechen-KI erneut (im Hintergrund).
    ll = _beendet(2, tmp_path)
    bewerter = KursBewerter(None)
    client, penecho = _kurs_oeffnen(ll, tmp_path, bewerter)
    bruecke = client.app
    try:
        _bis(lambda: _kurs_ruhig(bruecke), 2)
        assert len(bewerter.daten) == 1 and FOLGT not in _berichtstexte(penecho)[-1]
        bewerter.antwort = KI_ANTWORT
        r = client.post(f"/lernen/api/kurse/{KURS}/oeffnen", headers={KOPF: KA})
        assert r.status_code == 200
        _bis(lambda: _kurs_ruhig(bruecke), 2)
        assert len(bewerter.daten) == 2 and _rueckmeldungen(tmp_path)[SID]["quelle"] == "ki_flaeche"
        assert "Sie rechnen sicher." in _berichtstexte(penecho)[-1]
    finally:
        bruecke.beenden()

def test_weiter_am_kursende_laesst_kursrueckmeldung_vorn(tmp_path: Path) -> None:
    ll = _neu_lern(2)
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    try:
        for i, e in enumerate(ll.eintraege, start=1):  # anderswo abgegeben: Learning meldet den Kurs als beendet
            e["status"], e["vorbewertung"] = "bestaetigt", _vor(vid=_vid(i), gelesen=str(i))
        vorher = len(penecho.aufrufe)
        r = client.post(f"/lernen/api/sitzungen/{SID}/weiter", headers={KOPF: KA})
        assert r.status_code == 200, r.text
        neu = penecho.aufrufe[vorher:]
        assert [a[1] for a in neu if a[0] == "bericht_zeigen"] == ["board-kurs"]
        assert [a[1] for a in neu if a[0] == "bereich_zeigen"] == ["board-kurs"]
        assert "aufgabe_setzen" not in [a[0] for a in neu] and SID not in _schluessel(penecho)
        assert r.json()["flaeche"] is True
    finally:
        client.app.beenden()


# ---- Task 9: „Kurs abgeben“ sammelt und bewertet alle Aufgaben-Canvas ------------------------------------------
# Die Tests laufen in `with client:`: eine Ereignisschleife fuer alle Anfragen, wie im Betrieb (uvicorn). Das Ende
# jedes Schritts laeuft auf ihr unter `_ablauf`.

def _kurs_abgeben(client: TestClient, kopf: bool = True) -> Any:
    return client.post(f"/lernen/api/sitzungen/{SID}/kurs-abgeben", headers={KOPF: KA} if kopf else {})


def _kursabgabe(client: TestClient) -> Any:
    return _stand(client)["kursabgabe"]


def _kursabgabe_vorbei(client: TestClient) -> Any:
    """Wartet, bis der Lauf nicht mehr laeuft und keine Arbeit mehr in der Modellspur steht; dann sein Stand."""
    _bis(lambda: _kursabgabe(client)["zustand"] != "laeuft"
         and client.app._modellspur.wartend(f"{SID}:kursabgabe") == 0, 3)
    return _kursabgabe(client)


def _buchungen(ll: ListenLern, tool: str) -> list[dict[str, Any]]:
    return [kw["payload"] for kw in _aufrufe(ll.lern, tool)]


def _aid(ll: ListenLern, n: int) -> str:
    return ll.eintraege[n - 1]["attempt_id"]


def _zeigen(client: TestClient, nummer: int) -> None:
    r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": nummer}, headers={KOPF: KA})
    assert r.status_code == 200, r.text


def test_kurs_abgeben_bucht_alle_faelle(tmp_path: Path) -> None:
    # 1 bestaetigt, 2 mit Canvas (beim Oeffnen gezeigt, darauf gezeichnet), 3 nie geoeffnet.
    ll = _neu_lern(3)
    ll.eintraege[0]["status"], ll.eintraege[0]["vorbewertung"] = "bestaetigt", _vor(vid=_vid(1), gelesen="1")
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    with client:
        try:
            assert bruecke._sitzungen[SID].aufgaben_boards == {2: "board-2"}
            vorher = len(penecho.aufrufe)
            r = _kurs_abgeben(client)
            assert r.status_code == 202, r.text
            assert r.json()["kursabgabe"] == {"zustand": "laeuft", "aktuell": 1, "gesamt": 3, "meldung": None}
            assert _kursabgabe_vorbei(client) == {"zustand": "fertig", "aktuell": 3, "gesamt": 3, "meldung": None}
            neu = penecho.aufrufe[vorher:]
            # Nur Aufgabe 2 wird aufgenommen und vorbewertet; 3 bekommt kein Canvas und wird leer gebucht.
            assert [a[1:] for a in neu if a[0] == "aufgabe_aufnehmen"] == [("board-2", EINZEL_RECHTECK, True)]
            assert "aufgabe_setzen" not in [a[0] for a in neu]
            assert _aufnahme(tmp_path, 2).read_bytes() == PNG
            (vorschau,) = _buchungen(ll, "learning_task_preview")
            assert vorschau["attempt_id"] == _aid(ll, 2) and "handschrift_png_base64" in vorschau
            assert _buchungen(ll, "learning_task_confirm") == [{"vorbewertung_id": _vid(2), "attempt_id": _aid(ll, 2)}]
            assert _buchungen(ll, "learning_task_answer") == [{"answer": {}, "attempt_id": _aid(ll, 3)}]
            assert all(e["status"] == "bestaetigt" for e in ll.eintraege)
            # Kursende: gemerkt, Kursbericht auf dem Kurs-Canvas.
            assert SID in json.loads((tmp_path / "kursende.json").read_text(encoding="utf-8")).values()
            assert [a[1] for a in neu if a[0] == "bericht_zeigen"] == ["board-kurs"]
            assert bruecke._sitzungen[SID].bericht_gezeigt is True
            assert SID not in _schluessel(penecho)
        finally:
            bruecke.beenden()


def _ergebnisse_nur(ll: ListenLern, *nummern: int) -> None:
    """Learnings Zusammenfassung am Kursende nennt nur die in dieser Liste beantworteten Aufgaben (alle richtig)."""
    echt = ll.turn

    def turn() -> dict[str, Any]:
        t = echt()
        if t["state"] == "completed":
            t["summary"] = {"attempted": len(nummern), "correct": len(nummern), "score": 1.0,
                            "results": [{"ordinal": n, "item_id": str(n), "score": 1.0} for n in nummern]}
        return t

    ll.turn = turn  # type: ignore[method-assign]


def test_kurs_abgeben_ueberspringt_anderswo_erledigte(tmp_path: Path) -> None:
    # 1 bestaetigt, 2 mit Canvas, 3 anderswo erledigt (nie geoeffnet): 3 wird nicht leer mit 0 Punkten gebucht.
    ll = _neu_lern(3)
    ll.eintraege[0]["status"], ll.eintraege[0]["vorbewertung"] = "bestaetigt", _vor(vid=_vid(1), gelesen="1")
    _anderswo(ll, 3)
    _ergebnisse_nur(ll, 1, 2)
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    with client:
        try:
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {"zustand": "fertig", "aktuell": 3, "gesamt": 3, "meldung": None}
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_confirm")] == [_aid(ll, 2)]
            assert _buchungen(ll, "learning_task_answer") == []
            assert SID in json.loads((tmp_path / "kursende.json").read_text(encoding="utf-8")).values()
            (karte,) = _berichtstexte(penecho)
            assert "2 von 2 richtig" in karte and "2 von 2 Aufgaben richtig." in karte
            assert "Offen: Aufgabe" not in karte and "Aufgabe 3" not in karte
            z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False)
            assert [(a.ergebnis, a.richtig) for a in z.aufgaben][2] == ("anderswo erledigt", False)
        finally:
            bruecke.beenden()


def test_kurs_abgeben_wenn_alles_andere_anderswo_erledigt_ist(tmp_path: Path) -> None:
    # Die offenen Aufgaben werden nach dem Oeffnen anderswo geloest: nichts zu buchen, Kursende und Bericht trotzdem.
    ll = _neu_lern(2)
    _ergebnisse_nur(ll)
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    with client:
        try:
            _anderswo(ll, 1, 2)
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {"zustand": "fertig", "aktuell": 2, "gesamt": 2, "meldung": None}
            for tool in ("learning_task_preview", "learning_task_confirm", "learning_task_answer"):
                assert _buchungen(ll, tool) == []
            assert SID in json.loads((tmp_path / "kursende.json").read_text(encoding="utf-8")).values()
            (karte,) = _berichtstexte(penecho)
            assert "Alle Aufgaben sind anderswo erledigt." in karte and "0 von 0" not in karte
        finally:
            bruecke.beenden()


def test_kursrueckmeldung_der_ki_ohne_anderswo_erledigte(tmp_path: Path) -> None:
    ll = _neu_lern(2)
    _anderswo(ll, 2)
    _ergebnisse_nur(ll, 1)
    bewerter = KursBewerter(KI_ANTWORT)
    client, penecho = _kurs_oeffnen(ll, tmp_path, bewerter)
    try:
        _abgeben_passt(client, 1)
        _bis(lambda: _kurs_ruhig(client.app), 2)
        (daten,) = bewerter.daten
        assert [a["nummer"] for a in daten["aufgaben"]] == [1]
        assert "**Stärken:** Sie rechnen sicher." in _berichtstexte(penecho)[-1]
    finally:
        client.app.beenden()


def test_alles_anderswo_erledigt_fragt_die_ki_nicht(tmp_path: Path) -> None:
    ll = _neu_lern(2)
    _ergebnisse_nur(ll)
    bewerter = KursBewerter(KI_ANTWORT)
    client, penecho = _kurs_oeffnen(ll, tmp_path, bewerter)
    try:
        _anderswo(ll, 1, 2)
        for _ in range(2):  # das zweite „weiter“ holt nur noch das Kurs-Canvas nach vorn
            r = client.post(f"/lernen/api/sitzungen/{SID}/weiter", headers={KOPF: KA})
            assert r.status_code == 200 and r.json()["turn"]["state"] == "completed" and r.json()["flaeche"] is True
            _bis(lambda: _kurs_ruhig(client.app), 2)
        assert bewerter.daten == [] and not (tmp_path / "kursrueckmeldungen.json").exists()
        (karte,) = _berichtstexte(penecho)
        assert "Alle Aufgaben sind anderswo erledigt." in karte and FOLGT not in karte
    finally:
        client.app.beenden()


@pytest.mark.parametrize("code", ["session_state_conflict", "session_revision_conflict", "canvas_revision_conflict"])
def test_kurs_abgeben_ueberspringt_abgelehnte_vorbewertung(tmp_path: Path, code: str) -> None:
    # Aufgabe 1 wird zwischen dem Lesen der Liste und ihrer Vorbewertung anderswo geloest: der Lauf geht weiter.
    ll = _neu_lern(2)
    _ergebnisse_nur(ll, 2)
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    echt = ll.lern.antworten["learning_task_preview"]

    def vorbewerten(kw: dict[str, Any]) -> dict[str, Any]:
        if ll._nummer(kw) == 1:
            _anderswo(ll, 1)
            raise LearningAbgelehnt("adaptive task was already done in another session", code)
        return echt(kw)

    ll.lern.antworten["learning_task_preview"] = vorbewerten
    with client:
        try:
            _zeigen(client, 2)
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {"zustand": "fertig", "aktuell": 2, "gesamt": 2, "meldung": None}
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_confirm")] == [_aid(ll, 2)]
            assert _buchungen(ll, "learning_task_answer") == [] and len(_berichtstexte(penecho)) == 1
        finally:
            bruecke.beenden()


@pytest.mark.parametrize("code", ["session_state_conflict", "invalid_session_request"])
def test_kurs_abgeben_nie_fertig_mit_offener_aufgabe(tmp_path: Path, code: str) -> None:
    # Lehnt Learning ab, obwohl die Aufgabe offen bleibt, endet der Lauf mit einer Meldung, nie mit „fertig“.
    ll = _neu_lern(2)
    ll.fehler[1] = LearningAbgelehnt("abgelehnt", code)
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    with client:
        try:
            _zeigen(client, 2)
            assert _kurs_abgeben(client).status_code == 202
            stand = _kursabgabe_vorbei(client)
            assert stand["zustand"] == "fehler" and stand["meldung"]
            weiter = code == "session_state_conflict"  # jeder andere Code beendet den Lauf sofort
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_confirm")] == ([_aid(ll, 2)] if weiter else [])
            assert _berichtstexte(penecho) == []
        finally:
            bruecke.beenden()


class HalteAufnahme(JePenEcho):
    """Haelt jede Aufnahme an, bis `frei` gesetzt ist (wie eine belegte Flaeche, nur ohne Fehler)."""

    def __init__(self) -> None:
        super().__init__()
        self.frei = threading.Event()

    def aufgabe_aufnehmen(self, session_id: str, rechteck: dict[str, int], *, ergebnis: bool,
                          warten_s: float = 10.0) -> bytes:
        assert self.frei.wait(5), "Aufnahme nie freigegeben"
        return super().aufgabe_aufnehmen(session_id, rechteck, ergebnis=ergebnis, warten_s=warten_s)


def test_kurs_abgeben_doppelt_ein_lauf(tmp_path: Path) -> None:
    ll = _neu_lern(2)
    penecho = HalteAufnahme()
    client, _ = _kurs_oeffnen(ll, tmp_path, penecho=penecho)
    bruecke = client.app
    with client:
        try:
            _zeigen(client, 2)
            assert _kurs_abgeben(client).status_code == 202
            _bis(lambda: bruecke._modellspur.zustand(f"{SID}:kursabgabe:1:1") == "laeuft", 2)
            r = _kurs_abgeben(client)
            assert r.status_code == 202, r.text
            assert r.json()["kursabgabe"]["zustand"] == "laeuft"
            assert bruecke._modellspur.wartend(f"{SID}:kursabgabe") == 1  # nichts zusaetzlich eingereiht
            penecho.frei.set()
            assert _kursabgabe_vorbei(client)["zustand"] == "fertig"
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_confirm")] == [_aid(ll, 1), _aid(ll, 2)]
            assert len(_buchungen(ll, "learning_task_preview")) == 2
        finally:
            penecho.frei.set()
            bruecke.beenden()


def test_kurs_abgeben_ohne_flaeche_409(tmp_path: Path) -> None:
    ll = _neu_lern(2)
    client, _, _ = _oeffnen(ll, tmp_path)  # ohne Kopf X-Lernflaeche: keine eigene Flaeche
    try:
        r = _kurs_abgeben(client, kopf=False)
        assert r.status_code == 409 and r.json() == {"fehler": "KEINE_FLAECHE"}
        assert client.app._modellspur.wartend(f"{SID}:kursabgabe") == 0
        assert _kursabgabe(client) is None
        assert not {"learning_task_preview", "learning_task_confirm", "learning_task_answer"} & set(ll.lern.tools())
    finally:
        client.app.beenden()


def test_kurs_abgeben_alte_sitzung_409(tmp_path: Path) -> None:
    (tmp_path / "je-aufgabe.json").write_text(json.dumps(["andere-sitzung"]), encoding="utf-8")
    ll = ListenLern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path, FakePenEcho())
    try:
        r = _kurs_abgeben(client)
        assert r.status_code == 409 and r.json() == {"fehler": "KURS_ABGEBEN_ALT"}
        assert client.app._modellspur.wartend(f"{SID}:kursabgabe") == 0
        assert _kursabgabe(client) is None
        assert "aufgabe_aufnehmen" not in penecho.namen() and "schnappschuss" not in penecho.namen()
        assert not {"learning_task_preview", "learning_task_confirm", "learning_task_answer"} & set(ll.lern.tools())
    finally:
        client.app.beenden()


def test_kurs_abgeben_fehler_und_fortsetzen(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    with client:
        try:
            _zeigen(client, 2)
            # Die Flaeche bleibt bei Aufgabe 2 belegt (auch nach dem Warten in `aufgabe_aufnehmen`).
            penecho.aufnahme_fehler = lambda rechteck: (
                PenEchoBeschaeftigt("CANVAS_BUSY") if penecho.aufrufe[-1][1] == "board-2" else None)
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {
                "zustand": "fehler", "aktuell": 2, "gesamt": 3, "meldung": "FLAECHE_BESCHAEFTIGT"}
            assert [e["status"] for e in ll.eintraege] == ["bestaetigt", "offen", "offen"]  # Gebuchtes bleibt
            assert _buchungen(ll, "learning_task_answer") == []
            assert not (tmp_path / "kursende.json").exists()
            # Erneut abgeben: macht weiter, Aufgabe 1 wird nicht noch einmal gebucht.
            penecho.aufnahme_fehler = None
            r = _kurs_abgeben(client)
            assert r.status_code == 202 and r.json()["kursabgabe"]["zustand"] == "laeuft"
            assert _kursabgabe_vorbei(client) == {"zustand": "fertig", "aktuell": 3, "gesamt": 3, "meldung": None}
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_confirm")] == [_aid(ll, 1), _aid(ll, 2)]
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_preview")] == [_aid(ll, 1), _aid(ll, 2)]
            assert _buchungen(ll, "learning_task_answer") == [{"answer": {}, "attempt_id": _aid(ll, 3)}]
            assert SID in json.loads((tmp_path / "kursende.json").read_text(encoding="utf-8")).values()
        finally:
            bruecke.beenden()


# ---- Task 9, Fix 1 ---------------------------------------------------------------------------------------------

def test_kurs_abgeben_schritt_ende_unter_ablauf(tmp_path: Path) -> None:
    # Was nach der Buchung geteilten Zustand anfasst (Sperre, Kursende, Bericht), laeuft unter `_ablauf`, nie im
    # Faden der Modellspur ohne ihn.
    ll = _neu_lern(3)
    client, _ = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    protokoll: list[tuple[str, bool, str]] = []

    def mitschreiben(name: str) -> None:
        echt = getattr(bruecke, name)

        def aufruf(*a: Any, **kw: Any) -> Any:
            protokoll.append((name, bruecke._ablauf.locked(), threading.current_thread().name))
            return echt(*a, **kw)

        setattr(bruecke, name, aufruf)

    for name in ("_nach_buchung", "_frei", "_ende_setzen", "_bericht", "_kursbericht"):
        mitschreiben(name)
    with client:
        try:
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client)["zustand"] == "fertig"
            namen = {p[0] for p in protokoll}
            assert {"_nach_buchung", "_frei", "_ende_setzen", "_kursbericht"} <= namen
            assert [p[0] for p in protokoll].count("_nach_buchung") == 3
            assert all(gesperrt for _, gesperrt, _ in protokoll), protokoll
            assert all(faden != "spur-modell" for _, _, faden in protokoll), protokoll
        finally:
            bruecke.beenden()


def test_kurs_abgeben_wartet_auf_ablauf(tmp_path: Path) -> None:
    # Haelt eine Route `_ablauf`, wartet das Ende des Schritts (die Buchung selbst ist schon geschehen).
    ll = _neu_lern(1)
    client, _ = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    halt, drin = threading.Event(), threading.Event()
    echt = bruecke._weiter

    def langsam(*a: Any, **kw: Any) -> Any:
        drin.set()
        assert halt.wait(5)
        return echt(*a, **kw)

    bruecke._weiter = langsam
    with client:
        try:
            faden = threading.Thread(target=lambda: client.post(f"/lernen/api/sitzungen/{SID}/weiter",
                                                                  headers={KOPF: KA}))
            faden.start()
            assert drin.wait(2)
            assert _kurs_abgeben(client).status_code == 202
            _bis(lambda: _buchungen(ll, "learning_task_confirm") != [], 2)
            assert not (tmp_path / "kursende.json").exists()  # das Ende wartet auf `_ablauf`
            assert _kursabgabe(client)["zustand"] == "laeuft"
            halt.set()
            faden.join(5)
            assert _kursabgabe_vorbei(client)["zustand"] == "fertig"
            assert SID in json.loads((tmp_path / "kursende.json").read_text(encoding="utf-8")).values()
        finally:
            halt.set()
            bruecke.beenden()


def _unlesbar_bei(ll: ListenLern, nummern: set[int]) -> None:
    """Die Vorbewertung dieser Aufgaben ist nicht lesbar (etwa ein leeres, selbst angelegtes Canvas)."""
    def vorbewerten(kw: dict[str, Any]) -> dict[str, Any]:
        n = ll._nummer(kw)
        if n not in nummern:
            return ll._vorbewerten(kw)
        vor = _vor(lesbar=False, vid=_vid(n), gelesen=None)
        ll.eintraege[n - 1]["vorbewertung"] = vor
        return {"session": ll.turn(), "vorbewertung": vor}

    ll.lern.antworten["learning_task_preview"] = vorbewerten


UNLESBAR_2 = ("Aufgabe 2 konnte nicht gelesen werden. Bitte schreiben Sie deutlicher oder tippen Sie Ihre Antwort über "
              "„Falsch gelesen“ ein. Wenn Sie sie nicht bearbeiten möchten, drücken Sie noch einmal „Kurs abgeben“ – "
              "dann zählt sie als nicht bearbeitet.")


def test_kurs_abgeben_unlesbar_gleiche_aufnahme_zaehlt_nicht_bearbeitet(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    _unlesbar_bei(ll, {2})
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    with client:
        try:
            _unlesbar_lauf_in(ll, client, penecho, tmp_path)
            # Zweiter Lauf, dieselbe Aufnahme: nicht bearbeitet, ohne neue Vorbewertung.
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {"zustand": "fertig", "aktuell": 3, "gesamt": 3, "meldung": None}
            assert len(_buchungen(ll, "learning_task_preview")) == 3
            assert _buchungen(ll, "learning_task_answer") == [{"answer": {}, "attempt_id": _aid(ll, 2)}]
            assert SID in json.loads((tmp_path / "kursende.json").read_text(encoding="utf-8")).values()
        finally:
            bruecke.beenden()


def test_kurs_abgeben_unlesbar_geaenderte_aufnahme_wird_bewertet(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    _unlesbar_bei(ll, {2})
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    with client:
        try:
            _unlesbar_lauf_in(ll, client, penecho, tmp_path)
            penecho.bild = PNG + b"deutlicher"
            _unlesbar_bei(ll, set())
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client)["zustand"] == "fertig"
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_preview")][-1] == _aid(ll, 2)
            assert _buchungen(ll, "learning_task_confirm")[-1] == {"vorbewertung_id": _vid(2),
                                                                   "attempt_id": _aid(ll, 2)}
            assert _buchungen(ll, "learning_task_answer") == []
            assert _aufnahme(tmp_path, 2).read_bytes() == PNG + b"deutlicher"
        finally:
            bruecke.beenden()


def test_kurs_abgeben_unlesbar_dann_anderswo_erledigt(tmp_path: Path) -> None:
    # Aufgaben 1 und 2 unlesbar, 1 wird waehrend des Laufs anderswo geloest: der Text nennt nur noch 2.
    ll = _neu_lern(3)
    _unlesbar_bei(ll, {1, 2})
    client, _ = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    echt = ll.lern.antworten["learning_task_preview"]

    def vorbewerten(kw: dict[str, Any]) -> dict[str, Any]:
        if ll._nummer(kw) == 2:
            _anderswo(ll, 1)
        return echt(kw)

    ll.lern.antworten["learning_task_preview"] = vorbewerten
    with client:
        try:
            _zeigen(client, 2)
            _zeigen(client, 3)
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {"zustand": "fehler", "aktuell": 3, "gesamt": 3, "meldung": UNLESBAR_2}
            assert [_status(_stand(client), n) for n in (1, 2, 3)] == ["anderswo_erledigt", "rueckmeldung", "bestaetigt"]
        finally:
            bruecke.beenden()


def _unlesbar_lauf_in(ll: ListenLern, client: TestClient, penecho: FakePenEcho, tmp_path: Path) -> None:
    """Erster Lauf: 3 Aufgaben mit Canvas, Aufgabe 2 nicht lesbar; er endet mit `fehler` und dem festen Text."""
    _zeigen(client, 2)
    _zeigen(client, 3)
    assert _kurs_abgeben(client).status_code == 202
    assert _kursabgabe_vorbei(client) == {"zustand": "fehler", "aktuell": 3, "gesamt": 3, "meldung": UNLESBAR_2}
    _bis(lambda: _ruhig(client.app), 2)
    assert [e["status"] for e in ll.eintraege] == ["bestaetigt", "offen", "bestaetigt"]
    assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_confirm")] == [_aid(ll, 1), _aid(ll, 3)]
    assert _buchungen(ll, "learning_task_answer") == []
    # Die Karte der Vorbewertung kommt auf das Canvas der Aufgabe (wie bei „Abgeben“).
    (karte,) = [k for k in _karten(penecho) if k[3] == 2]
    assert karte[1] == "board-2" and karte[5] == "Nicht lesbar."
    assert not (tmp_path / "kursende.json").exists()


def test_kurs_abgeben_getippte_korrektur_wird_bestaetigt(tmp_path: Path) -> None:
    # Aufgabe 1: getippte, lesbare Vorbewertung -> so bestaetigt, ohne Aufnahme. Aufgabe 2: Vorbewertung aus
    # Handschrift -> neu aufgenommen und bewertet.
    ll = _neu_lern(2)
    ll.eintraege[0]["vorbewertung"] = _vor(vid=_vid(11), gelesen="1", quelle="getippt")
    ll.eintraege[1]["vorbewertung"] = _vor(vid=_vid(12), gelesen="2")
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    revision = ll.turn()["session_revision"]
    with client:
        try:
            _zeigen(client, 2)
            vorher = len(penecho.aufrufe)
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client)["zustand"] == "fertig"
            assert [a[1] for a in penecho.aufrufe[vorher:] if a[0] == "aufgabe_aufnehmen"] == ["board-2"]
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_preview")] == [_aid(ll, 2)]
            assert _buchungen(ll, "learning_task_confirm") == [
                {"vorbewertung_id": _vid(11), "attempt_id": _aid(ll, 1)},
                {"vorbewertung_id": _vid(2), "attempt_id": _aid(ll, 2)}]
            (kw,) = [kw for kw in _aufrufe(ll.lern, "learning_task_confirm")
                     if kw["payload"]["attempt_id"] == _aid(ll, 1)]
            assert kw["expected_revision"] == revision
        finally:
            bruecke.beenden()


def test_kurs_abgeben_schon_gebucht_zaehlt_fertig(tmp_path: Path) -> None:
    # Learning meldet bei der eigenen Buchung „schon abgegeben“ (anderswo gebucht): zaehlt als fertig, weiter.
    ll = _neu_lern(3)
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    echt_bestaetigen, echt_beantworten = ll._bestaetigen, ll._beantworten

    def bestaetigen(kw: dict[str, Any]) -> dict[str, Any]:
        if ll._nummer(kw) == 1:
            ll.eintraege[0]["status"] = "bestaetigt"
            raise LearningAbgelehnt("vorbewertung not current", "session_state_conflict")
        return echt_bestaetigen(kw)

    def beantworten(kw: dict[str, Any]) -> dict[str, Any]:
        if ll._nummer(kw) == 3:
            ll.eintraege[2]["status"] = "bestaetigt"
            raise LearningAbgelehnt("adaptive task was already answered", "session_state_conflict")
        return echt_beantworten(kw)

    ll.lern.antworten["learning_task_confirm"] = bestaetigen
    ll.lern.antworten["learning_task_answer"] = beantworten
    with client:
        try:
            _zeigen(client, 2)
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {"zustand": "fertig", "aktuell": 3, "gesamt": 3, "meldung": None}
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_confirm")] == [_aid(ll, 1), _aid(ll, 2)]
            assert [p["attempt_id"] for p in _buchungen(ll, "learning_task_answer")] == [_aid(ll, 3)]
            assert SID in json.loads((tmp_path / "kursende.json").read_text(encoding="utf-8")).values()
            assert [a[1] for a in penecho.aufrufe if a[0] == "bericht_zeigen"] == ["board-kurs"]
        finally:
            bruecke.beenden()


def test_kurs_abgeben_unlesbar_erst_nach_mitteilung_nicht_bearbeitet(tmp_path: Path) -> None:
    # Aufgabe 2 unlesbar, danach scheitert Aufgabe 3 (Flaeche belegt): der Lauf endet ohne den Unlesbar-Text. Der
    # naechste Druck bewertet 2 erneut (kein `{}`); erst nach einem Lauf, der den Text zeigte, zaehlt dieselbe
    # Aufnahme als nicht bearbeitet.
    ll = _neu_lern(3)
    _unlesbar_bei(ll, {2})
    client, penecho = _kurs_oeffnen(ll, tmp_path)
    bruecke = client.app
    with client:
        try:
            _zeigen(client, 2)
            _zeigen(client, 3)
            penecho.aufnahme_fehler = lambda rechteck: (
                PenEchoBeschaeftigt("CANVAS_BUSY") if penecho.aufrufe[-1][1] == "board-3" else None)
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {
                "zustand": "fehler", "aktuell": 3, "gesamt": 3, "meldung": "FLAECHE_BESCHAEFTIGT"}
            vorschauen_2 = lambda: [p for p in _buchungen(ll, "learning_task_preview")  # noqa: E731
                                    if p["attempt_id"] == _aid(ll, 2)]
            assert len(vorschauen_2()) == 1
            # Zweiter Druck, dieselbe Aufnahme: 2 wird erneut bewertet (der Text wurde nie gezeigt).
            penecho.aufnahme_fehler = None
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client) == {"zustand": "fehler", "aktuell": 3, "gesamt": 3, "meldung": UNLESBAR_2}
            assert len(vorschauen_2()) == 2 and _buchungen(ll, "learning_task_answer") == []
            assert [e["status"] for e in ll.eintraege] == ["bestaetigt", "offen", "bestaetigt"]
            # Dritter Druck nach dem gezeigten Text: dieselbe Aufnahme zaehlt als nicht bearbeitet.
            _bis(lambda: _ruhig(bruecke), 2)
            assert _kurs_abgeben(client).status_code == 202
            assert _kursabgabe_vorbei(client)["zustand"] == "fertig"
            assert len(vorschauen_2()) == 2
            assert _buchungen(ll, "learning_task_answer") == [{"answer": {}, "attempt_id": _aid(ll, 2)}]
        finally:
            bruecke.beenden()


# ---- Nur das Canvas vorn behaelt seine PenEcho-Sitzung ------------------------------------------------------
# Befund 20.11.: die Lernflaeche zeigte "5 KI", weil je geoeffneter Aufgabe eine Sitzung offen blieb.

def _geschlossen(penecho: FakePenEcho) -> list[tuple[Any, ...]]:
    return [a[1:] for a in penecho.aufrufe if a[0] == "sitzung_schliessen"]


def test_wechsel_schliesst_die_sitzung_des_verlassenen_canvas(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        sitzung = client.app._sitzungen[SID]
        assert sitzung.aufgaben_boards == {1: "board-1"} and sitzung.vorn == 1 and _geschlossen(penecho) == []
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert _geschlossen(penecho) == [(f"{SID}#1", "board-1")]
        assert sitzung.aufgaben_boards == {2: "board-2"} and sitzung.vorn == 2
        # Erst steht das neue Canvas vorn, dann endet die alte Sitzung.
        namen = penecho.namen()
        letztes_zeigen = max(i for i, a in enumerate(penecho.aufrufe) if a[:2] == ("bereich_zeigen", "board-2"))
        assert letztes_zeigen < namen.index("sitzung_schliessen")
        # Zurueck zur ersten Aufgabe: sie hatte schon ein Canvas, also nur zeigen; jetzt endet die Sitzung der zweiten.
        vorher = len(penecho.aufrufe)
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 1}).status_code == 200
        assert "aufgabe_setzen" not in [a[0] for a in penecho.aufrufe[vorher:]]
        assert _geschlossen(penecho)[-1] == (f"{SID}#2", "board-2")
        assert sitzung.aufgaben_boards == {1: "board-1"} and sitzung.vorn == 1
    finally:
        client.app.beenden()


def test_dieselbe_aufgabe_erneut_zeigen_schliesst_nichts(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 1}).status_code == 200
        assert _geschlossen(penecho) == [] and client.app._sitzungen[SID].aufgaben_boards == {1: "board-1"}
    finally:
        client.app.beenden()


def test_scheitert_das_schliessen_gelingt_der_wechsel_trotzdem(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        def weg(schluessel: str, session_id: str) -> None:
            penecho.aufrufe.append(("sitzung_schliessen", schluessel, session_id))
            raise PenEchoNichtErreichbar("weg")

        penecho.sitzung_schliessen = weg  # type: ignore[method-assign]
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert r.status_code == 200 and r.json()["flaeche"] is True
        # Die Bruecke haelt die alte Sitzung nicht weiter fest: der naechste Aufruf dort bindet neu.
        assert client.app._sitzungen[SID].aufgaben_boards == {2: "board-2"}
    finally:
        client.app.beenden()


def test_karte_auf_verlassenem_canvas_schliesst_ihre_sitzung_gleich_wieder(tmp_path: Path) -> None:
    # Eine Bewertung laeuft weiter, waehrend die Person schon die naechste Aufgabe offen hat: ihre Karte braucht
    # eine Sitzung auf dem alten Canvas. Die endet sofort nach dem Schreiben (Befund 20.11. abends: "3 KI", eine
    # Hintergrund-Sitzung schrieb noch, waehrend ein anderes Canvas vorn stand).
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        sitzung = client.app._sitzungen[SID]
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        gesehen: list[str] = []
        assert client.app._auf_nummer_still(sitzung, ll.eintraege[0]["task"], 1, gesehen.append) is True
        assert gesehen == ["board-1"]
        assert sitzung.aufgaben_boards == {2: "board-2"} and sitzung.vorn == 2
        assert _geschlossen(penecho) == [(f"{SID}#1", "board-1"), (f"{SID}#1", "board-1")]  # Wechsel, dann Karte
        assert 1 in sitzung.canvas_bekannt  # die Aufgabe gilt weiter als geoeffnet
    finally:
        client.app.beenden()


def test_schreiben_auf_das_canvas_vorn_schliesst_nichts(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        sitzung = client.app._sitzungen[SID]
        assert client.app._auf_nummer_still(sitzung, ll.eintraege[0]["task"], 1, lambda s: None) is True
        assert _geschlossen(penecho) == [] and sitzung.aufgaben_boards == {1: "board-1"}
    finally:
        client.app.beenden()


def test_ohne_bekanntes_canvas_vorn_schliesst_das_schreiben_nichts(tmp_path: Path) -> None:
    # Nach einem Neustart weiss die Bruecke nicht, welches Canvas die Person vor sich hat: dann lieber eine
    # Sitzung zu viel als die der Aufgabe, an der sie gerade arbeitet.
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    try:
        sitzung = client.app._sitzungen[SID]
        sitzung.vorn = None
        assert client.app._auf_nummer_still(sitzung, ll.eintraege[1]["task"], 2, lambda s: None) is True
        assert _geschlossen(penecho) == [] and sitzung.aufgaben_boards == {1: "board-1", 2: "board-2"}
    finally:
        client.app.beenden()


def test_wechsel_schliesst_auch_die_nur_gemerkten_sitzungen_der_anderen_aufgaben(tmp_path: Path) -> None:
    # Altbestand: Sitzungen von vor einem Neustart der Huelle stehen nur noch in der Merkdatei.
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        penecho.gemerkte_sitzungen.update({
            f"{SID}#3": "alt-3", f"{SID}#2": "alt-2", f"{SID}#kurs": "alt-kurs", "andere-sid#3": "fremd"})
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        # Die eigene (#2) nicht, die des Kurs-Canvas nicht, fremde Lernsitzungen nicht.
        assert sorted(_geschlossen(penecho)) == [(f"{SID}#1", "board-1"), (f"{SID}#3", "alt-3")]
        assert client.app._sitzungen[SID].aufgaben_boards == {2: "board-2"}
    finally:
        client.app.beenden()


def test_gemerkte_sitzungen_nicht_lesbar_bricht_den_wechsel_nicht(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        def kaputt(wurzel: str) -> dict[str, str]:
            raise OSError("weg")

        penecho.sitzungen_von = kaputt  # type: ignore[method-assign]
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert r.status_code == 200 and r.json()["flaeche"] is True
        assert _geschlossen(penecho) == [(f"{SID}#1", "board-1")]
    finally:
        client.app.beenden()


def test_oeffnen_und_schliessen_stehen_im_sitzungsprotokoll(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger="spaces.learning.huelle.sitzungen"):
        client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
        try:
            assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        finally:
            client.app.beenden()
    zeilen = [r.getMessage() for r in caplog.records if r.name == "spaces.learning.huelle.sitzungen"]
    assert zeilen == ["Aufgabe 1: Sitzung gebunden", "Aufgabe 2: Sitzung gebunden",
                      "Aufgabe 1: Sitzung beendet (Wechsel zu 2)"]
    assert SID not in caplog.text and "board-" not in caplog.text  # keine Kennungen im Protokoll


def test_verlassene_aufgabe_gilt_weiter_als_geoeffnet(tmp_path: Path) -> None:
    # Ohne gemerktes Dokument (Merken scheiterte) wuerde eine verlassene Aufgabe sonst als nie geoeffnet gelten:
    # ein erneutes Zeigen setzte sie noch einmal, und "Kurs abgeben" buchte sie leer.
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        vorher = len(penecho.aufrufe)
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 1}).status_code == 200
        neu = penecho.aufrufe[vorher:]
        assert "aufgabe_setzen" not in [a[0] for a in neu]
        assert ("bereich_zeigen", "board-1", EINZEL_RECHTECK) in neu
    finally:
        client.app.beenden()

# ---- Zusammenfassung mit dem ganzen Inhalt -------------------------------------------------------------------
# 21.11.: das PDF zeigte je Aufgabe nur die Aufnahme der Abgabe (bei Ergebnisfeld nur dieses Feld). Erklaerungen
# der KI, Skizzen, Bilder und alles zu nicht abgegebenen Aufgaben fehlten, ebenso Notizen und „Erklaer mir das“.

def _png_farbe(farbe: str) -> bytes:
    import io

    from PIL import Image

    puffer = io.BytesIO()
    Image.new("RGB", (6, 4), farbe).save(puffer, format="PNG")
    return puffer.getvalue()


def _groesse(png: bytes | None) -> tuple[int, int] | None:
    import io

    from PIL import Image

    return None if png is None else Image.open(io.BytesIO(png)).size


def _ganzbild(tmp_path: Path, nummer: int) -> Path:
    return tmp_path / "aufnahmen" / SID / f"{nummer}-ganz.png"


def test_verlassen_nimmt_das_ganze_canvas_auf(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        penecho.ganzbild = _png_farbe("red")
        assert not _ganzbild(tmp_path, 1).exists()
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert _groesse(_ganzbild(tmp_path, 1).read_bytes()) == (6, 4)
        assert not _ganzbild(tmp_path, 2).exists()  # die neue Aufgabe ist noch nicht verlassen
        namen = [a[:2] for a in penecho.aufrufe]
        # Aufgenommen wird, solange das alte Canvas noch vorn steht: vor dem Zeigen des neuen und vor dem Schliessen.
        assert namen.index(("ganze_flaeche", "board-1")) < namen.index(("bereich_zeigen", "board-2"))
        assert namen.index(("ganze_flaeche", "board-1")) < [a[0] for a in penecho.aufrufe].index("sitzung_schliessen")
        assert penecho.ganz_timeouts == [bruecke_modul.GANZBILD_ZEITLIMIT_S]
    finally:
        client.app.beenden()


def test_dieselbe_aufgabe_erneut_zeigen_nimmt_nichts_auf(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 1}).status_code == 200
        assert "ganze_flaeche" not in [a[0] for a in penecho.aufrufe]
    finally:
        client.app.beenden()


def test_scheitert_die_aufnahme_gelingt_der_wechsel_trotzdem(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    try:
        penecho.ganz_fehler = PenEchoNichtErreichbar("werkzeug")
        r = client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2})
        assert r.status_code == 200 and r.json()["flaeche"] is True
        assert not _ganzbild(tmp_path, 1).exists()
        assert client.app._sitzungen[SID].aufgaben_boards == {2: "board-2"}
    finally:
        client.app.beenden()


def test_zusammenfassung_zeigt_das_ganze_canvas_statt_des_ausschnitts(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    client, penecho, _ = _oeffnen(ll, tmp_path)
    bruecke = client.app
    try:
        penecho.ganzbild = _png_farbe("blue")
        bruecke._aufnahme_merken(SID, 1, PNG)  # die Aufnahme einer Abgabe
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        vorher = len(penecho.aufrufe)
        assert client.get(f"/lernen/api/sitzungen/{SID}/zusammenfassung.pdf").status_code == 200
        # Beim Abruf wird das Canvas vorn noch einmal aufgenommen: es ist sichtbar und sein Stand der neueste.
        assert [a for a in penecho.aufrufe[vorher:] if a[0] == "ganze_flaeche"] == [("ganze_flaeche", "board-2")]
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=True)
        assert _groesse(z.aufgaben[0].bild) == (6, 4)  # das ganze Canvas, nicht die Abgabe-Aufnahme
        assert _groesse(z.aufgaben[1].bild) == (6, 4)
        assert z.aufgaben[2].bild is None  # nie geoeffnet
        assert bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False).aufgaben[0].bild is None
    finally:
        bruecke.beenden()


def test_ohne_ganzbild_bleibt_die_aufnahme_der_abgabe(tmp_path: Path) -> None:
    client, _, _ = _oeffnen(_neu_lern(3), tmp_path)
    bruecke = client.app
    try:
        bruecke._aufnahme_merken(SID, 3, PNG)
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=True)
        assert z.aufgaben[2].bild == PNG
    finally:
        bruecke.beenden()


def test_begonnene_aufgabe_ohne_abgabe_ist_in_arbeit(tmp_path: Path) -> None:
    client, _, _ = _oeffnen(_neu_lern(3), tmp_path)
    bruecke = client.app
    try:
        bruecke._ki_schritt_merken(SID, 2, "solve")
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False)
        assert [a.begonnen for a in z.aufgaben] == [False, True, False]
    finally:
        bruecke.beenden()


def test_erklaer_mir_das_wird_je_aufgabe_aufbewahrt(tmp_path: Path) -> None:
    ll = _neu_lern(3)
    ll.lern.antworten["learning_tutor_ask"] = {"tutor": {"answer": "Weil der Nutzen hoch ist (S2).", "next_step": "x",
                                                         "source_refs": [], "evidence_ref": "e"}}
    client, _, _ = _oeffnen(ll, tmp_path)
    bruecke = client.app
    try:
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        r = client.post(f"/lernen/api/sitzungen/{SID}/erklaeren", json={"frage": "Warum ist das ein Quick Win?"})
        assert r.status_code == 200 and r.json() == {"answer": "Weil der Nutzen hoch ist."}
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False)
        assert z.aufgaben[1].erklaerungen == (("Warum ist das ein Quick Win?", "Weil der Nutzen hoch ist."),)
        assert z.aufgaben[0].erklaerungen == () and z.aufgaben[1].begonnen is True
        # Auf Platte, damit es einen Neustart der Huelle uebersteht.
        gespeichert = json.loads((tmp_path / "erklaerungen.json").read_text(encoding="utf-8"))
        assert gespeichert == {SID: {"2": [["Warum ist das ein Quick Win?", "Weil der Nutzen hoch ist."]]}}
        assert bruecke._erklaerungen_lesen_datei() == gespeichert
    finally:
        bruecke.beenden()


def test_zusammenfassung_traegt_die_notizen_des_kurses(tmp_path: Path) -> None:
    def api(request: Any) -> Any:
        import httpx

        return httpx.Response(200, json={"notes": [
            {"id": "n1", "course_id": KURS, "selection": "Quick Win", "explanation": "Hoher Nutzen, wenig Aufwand."},
            {"id": "n2", "course_id": "22222222-2222-4222-8222-222222222222", "selection": "fremd", "explanation": "x"},
            {"id": "n3", "course_id": KURS, "title": "Nur Titel", "explanation": ""},
        ]})

    ll = _neu_lern(2)
    client, _, _ = bauen(ll.lern, JePenEcho(), kursende=tmp_path / "kursende.json", api=api)
    bruecke = client.app
    try:
        assert client.post(f"/lernen/api/kurse/{KURS}/oeffnen").status_code == 200
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False)
        assert z.notizen == (("Quick Win", "Hoher Nutzen, wenig Aufwand."), ("Nur Titel", ""))
    finally:
        bruecke.beenden()


def test_zusammenfassung_ohne_erreichbare_notizen_entsteht_trotzdem(tmp_path: Path) -> None:
    def api(request: Any) -> Any:
        import httpx

        raise httpx.ConnectError("weg")

    client, _, _ = bauen(_neu_lern(2).lern, JePenEcho(), kursende=tmp_path / "kursende.json", api=api)
    bruecke = client.app
    try:
        assert client.post(f"/lernen/api/kurse/{KURS}/oeffnen").status_code == 200
        assert bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=False).notizen == ()
        assert client.get(f"/lernen/api/sitzungen/{SID}/zusammenfassung.pdf").status_code == 200
    finally:
        bruecke.beenden()

# ---- „Das haben Sie gelernt“ in der Zusammenfassung -------------------------------------------------------------
GELERNT_ANTWORT = {"grader": "ki_flaeche", "kernpunkte": ["Ein Quick Win hat hohen Nutzen bei geringem Aufwand."],
                   "sitzt": [], "wiederholen": ["Die Begründung der Risikoklasse."], "offen": ["Onepager"]}


def _pdf_text(antwort: Any) -> str:
    import io

    import pypdf

    assert antwort.status_code == 200, antwort.text
    return " ".join(" ".join((s.extract_text() or "").split()) for s in pypdf.PdfReader(io.BytesIO(antwort.content)).pages)


def test_zusammenfassung_fragt_die_flaechen_ki_was_gelernt_wurde(tmp_path: Path) -> None:
    bewerter = KursBewerter(None)
    bewerter.gelernt_antwort = GELERNT_ANTWORT
    client, _ = _kurs_oeffnen(_neu_lern(3), tmp_path, bewerter)
    bruecke = client.app
    adresse = f"/lernen/api/sitzungen/{SID}/zusammenfassung.pdf"
    try:
        bruecke._ki_schritt_merken(SID, 2, "solve")  # Aufgabe 2 ist begonnen: es gibt etwas Gelerntes
        text = _pdf_text(client.get(adresse, headers={KOPF: KA}))
        assert "Das haben Sie gelernt" in text and "Ein Quick Win hat hohen Nutzen bei geringem Aufwand." in text
        (daten,) = bewerter.gelernt_daten
        assert set(daten) == {"kurs", "aufgaben", "begriffe", "notizen"}
        assert [a["stand"] for a in daten["aufgaben"]] == ["offen", "in Arbeit", "offen"]
        # Derselbe Stand: die Antwort kommt aus dem Speicher (auch nach einem Neustart: sie liegt auf Platte).
        assert "Das haben Sie gelernt" in _pdf_text(client.get(adresse, headers={KOPF: KA}))
        assert len(bewerter.gelernt_daten) == 1
        gespeichert = json.loads((tmp_path / "gelernt.json").read_text(encoding="utf-8"))
        assert gespeichert[SID]["kernpunkte"] == GELERNT_ANTWORT["kernpunkte"] and len(gespeichert[SID]["stand"]) == 64
        assert bruecke._gelernt_lesen_datei() == gespeichert
        # Neuer Stand (eine weitere Aufgabe begonnen): die Flaechen-KI wird neu gefragt.
        bruecke._ki_schritt_merken(SID, 3, "solve")
        _pdf_text(client.get(adresse, headers={KOPF: KA}))
        assert len(bewerter.gelernt_daten) == 2
    finally:
        bruecke.beenden()


def test_zusammenfassung_ohne_antwort_der_flaechen_ki_entsteht_ohne_die_seite(tmp_path: Path) -> None:
    class Kaputt(KursBewerter):
        def gelernt(self, daten: dict[str, Any]) -> dict[str, Any] | None:
            raise RuntimeError("weg")

    for bewerter in (KursBewerter(None), Kaputt(None), None):
        ordner = tmp_path / str(id(bewerter))
        client, _ = _kurs_oeffnen(_neu_lern(2), ordner, bewerter)
        try:
            client.app._ki_schritt_merken(SID, 1, "solve")
            text = _pdf_text(client.get(f"/lernen/api/sitzungen/{SID}/zusammenfassung.pdf", headers={KOPF: KA}))
            assert "Alle Aufgaben" in text and "Das haben Sie gelernt" not in text
            assert not (ordner / "gelernt.json").exists()  # nichts gespeichert: der naechste Abruf fragt erneut
        finally:
            client.app.beenden()


def test_zusammenfassung_fragt_nicht_ohne_bearbeitete_aufgabe(tmp_path: Path) -> None:
    bewerter = KursBewerter(None)
    bewerter.gelernt_antwort = GELERNT_ANTWORT
    client, _ = _kurs_oeffnen(_neu_lern(2), tmp_path, bewerter)
    try:
        text = _pdf_text(client.get(f"/lernen/api/sitzungen/{SID}/zusammenfassung.pdf", headers={KOPF: KA}))
        assert "Das haben Sie gelernt" not in text and not hasattr(bewerter, "gelernt_daten")
    finally:
        client.app.beenden()


# ---- Das ganze Canvas scharf ------------------------------------------------------------------------------------
def _scharf(tmp_path: Path, nummer: int) -> Path:
    return tmp_path / "aufnahmen" / SID / f"{nummer}-scharf.png"


def test_verlassen_legt_das_scharfe_bild_ab_und_die_zusammenfassung_zeigt_es(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    bruecke = client.app
    try:
        penecho.ganzbild, penecho.scharf = _png_farbe("red"), _png_farbe("green")
        ordner = tmp_path / "aufnahmen" / SID
        ordner.mkdir(parents=True, exist_ok=True)
        (ordner / "1-teil-1.png").write_bytes(PNG)  # Altbestand der einzelnen Ausschnitte (21.11.)
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert _scharf(tmp_path, 1).read_bytes() == _png_farbe("green") and _ganzbild(tmp_path, 1).exists()
        assert not (ordner / "1-teil-1.png").exists()
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=True)
        assert z.aufgaben[0].bild == _png_farbe("green")  # das scharfe geht vor dem Gesamtbild
        assert penecho.ganz_timeouts == [bruecke_modul.GANZBILD_ZEITLIMIT_S]
        # Eine spaetere Aufnahme ohne scharfes Bild (Fehler, alte Lernflaeche) raeumt das alte weg: es zeigte sonst
        # einen ueberholten Stand. Dann gilt das Gesamtbild.
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 1}).status_code == 200
        penecho.scharf = None
        assert client.post(f"/lernen/api/sitzungen/{SID}/zeigen", json={"nummer": 2}).status_code == 200
        assert not _scharf(tmp_path, 1).exists() and _scharf(tmp_path, 2).exists()
        z = bruecke._zusammenfassung_bauen(bruecke._sitzungen[SID], bilder=True)
        assert z.aufgaben[0].bild == _png_farbe("red") and z.aufgaben[1].bild == _png_farbe("green")
    finally:
        bruecke.beenden()

# ---- Die Zusammenfassung als Seite im Browser -------------------------------------------------------------------
def _png_weiss(breite: int, hoehe: int) -> bytes:
    import io

    from PIL import Image

    puffer = io.BytesIO()
    Image.new("RGB", (breite, hoehe), "white").save(puffer, format="PNG")
    return puffer.getvalue()


def test_zusammenfassung_als_seite_mit_dem_canvas_zum_verschieben(tmp_path: Path) -> None:
    client, penecho, _ = _oeffnen(_neu_lern(3), tmp_path)
    bruecke = client.app
    basis = f"/lernen/api/sitzungen/{SID}"
    try:
        penecho.scharf = _png_weiss(3000, 1200)
        bruecke._ki_schritt_merken(SID, 1, "solve")  # Aufgabe 1 ist begonnen: sie bekommt eine Karte
        bruecke._ki_schritt_merken(SID, 2, "solve")
        assert client.post(f"{basis}/zeigen", json={"nummer": 2}).status_code == 200  # nimmt Aufgabe 1 auf
        penecho.scharf = None  # Aufgabe 2 (vorn) bekommt beim Abruf nur das Gesamtbild
        penecho.ganzbild = _png_weiss(1024, 400)
        r = client.get(f"{basis}/zusammenfassung")
        assert r.status_code == 200 and r.headers["content-type"] == "text/html; charset=utf-8"
        richtlinie = r.headers["content-security-policy"]
        assert "default-src 'none'" in richtlinie and "img-src 'self'" in richtlinie and "script-src" not in richtlinie
        assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
        seite = r.text
        assert "Ihre bearbeiteten Aufgaben" in seite and 'href="zusammenfassung.pdf"' in seite
        # Das scharfe Bild steht etwa in der Groesse des Canvas da (drei Viertel seiner Bildpunkte), das Gesamtbild
        # in seiner eigenen; die Adressen fuehren auf die Bildroute derselben Sitzung.
        assert '<img src="flaeche/1" width="2250"' in seite and '<img src="flaeche/2" width="1024"' in seite
        bild = client.get(f"{basis}/flaeche/1")
        assert bild.status_code == 200 and bild.headers["content-type"] == "image/png"
        assert bild.content == _png_weiss(3000, 1200) and bild.headers["cache-control"] == "no-store"
        assert client.get(f"{basis}/flaeche/2").content == _png_weiss(1024, 400)
        assert client.get(f"{basis}/flaeche/3").status_code == 404  # nie geoeffnet: kein Bild
        assert client.get(f"{basis}/flaeche/abc").status_code == 404
        assert client.get("/lernen/api/sitzungen/nicht-uuid/zusammenfassung").status_code == 404
        assert client.get("/lernen/api/sitzungen/nicht-uuid/flaeche/1").status_code == 404
    finally:
        bruecke.beenden()
