"""Freigeben auf der Kursseite: vergleichen, genau das Gezeigte freigeben, Übungen nachziehen."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from spaces.learning.deployment import freigabe_routes, werkstatt_routes
from spaces.learning.services.course_factory.learnhouse_gateway import LearnHouseGatewayError
from spaces.learning.services.werkstatt import freigabe as freigabe_modul
from spaces.learning.services.werkstatt.katalog import WerkstattKatalog
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.tests.integration.course_factory_api_support import headers
from spaces.learning.tests.integration.test_kursseite_routes import (  # noqa: F401
    AUTOR,
    DIENST,
    KOEPFE,
    PERSON,
    SCHLUESSEL,
    Env,
    _fehler,
    env,
)
from spaces.learning.tests.integration.test_werkstatt_routes import _FakeLearnHouse, quiz

ZWEITE = "zweite-person"
VORSCHAU = "/api/v1/werkstatt/kurse/{}/freigabe-vorschau"


class LearnHouse(_FakeLearnHouse):
    """Can also refuse, and let something else happen while a call is under way."""

    def __init__(self) -> None:
        super().__init__()
        self.titel = "Beispielkurs"
        self.beim_lesen: Callable[[], Any] | None = None
        self.nach_dem_schreiben: Callable[[], Any] | None = None
        self.ablehnung: LearnHouseGatewayError | None = None
        self.ablehnung_beim_schreiben: LearnHouseGatewayError | None = None

    async def read_course(self, **angaben: Any) -> Any:
        if self.ablehnung is not None:
            raise self.ablehnung
        dazwischen, self.beim_lesen = self.beim_lesen, None
        if dazwischen is not None:
            dazwischen()
        return await super().read_course(**angaben)

    async def werkstatt_stand_schreiben(self, course_id: str, **koerper: Any) -> dict[str, Any]:
        if self.ablehnung_beim_schreiben is not None:
            raise self.ablehnung_beim_schreiben
        try:
            return await super().werkstatt_stand_schreiben(course_id, **koerper)
        finally:
            danach, self.nach_dem_schreiben = self.nach_dem_schreiben, None
            if danach is not None:
                danach()


@pytest.fixture()
def lh(env: Env, monkeypatch: pytest.MonkeyPatch) -> LearnHouse:  # noqa: F811
    fake = LearnHouse()
    monkeypatch.setattr(werkstatt_routes, "_learnhouse", lambda: fake)
    return fake


class Seite:
    def __init__(self, env: Env) -> None:  # noqa: F811
        self.env = env
        env.kurs()
        self.task_id = env.aufgabe(quiz())

    def ruf(self, rest: str = "", *, person: str = PERSON, kurs: str | None = None, **angaben: Any) -> Any:
        return self.env.ruf("POST", f"/{kurs or self.env.course_id}/freigabe{rest}", **{
            "json": {}, "headers": {**KOEPFE, "X-Learning-Actor": person}, **angaben})

    def vergleich(self, **angaben: Any) -> dict[str, Any]:
        antwort = self.ruf(**angaben)
        assert antwort.status_code == 201, antwort.text
        return antwort.json()

    def klick(self, freigabe_id: str, **angaben: Any) -> Any:
        return self.ruf(f"/{freigabe_id}/freigeben", **angaben)

    def aendern(self, prompt: str) -> None:
        neueste = self.env.store.neueste(self.task_id)
        self.env.store.fassung_anlegen(
            self.task_id, content=quiz(prompt=prompt), based_on=neueste["number"], author_ref=AUTOR, reason="x",
            art="textkorrektur", findings=[])

    def zeile(self, freigabe_id: str) -> dict[str, Any]:
        return self.env.store.freigabe(freigabe_id)


@pytest.fixture()
def seite(env: Env, lh: LearnHouse) -> Seite:  # noqa: F811
    return Seite(env)


def _ohne_katalog(monkeypatch: pytest.MonkeyPatch) -> None:
    def kaputt(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("kein Katalog")

    monkeypatch.setattr(WerkstattKatalog, "projizieren", kaputt)


# the comparison


def test_vergleich_nach_dem_vertrag(seite: Seite) -> None:
    erster = seite.vergleich()
    befunde = erster.pop("befunde")
    assert all(set(b) == {"text", "blockiert", "task_id"} and b["blockiert"] is False for b in befunde)
    zeile = seite.zeile(erster["freigabe_id"])
    assert erster == {
        "freigabe_id": zeile["id"], "nummer": 1, "gueltig_s": 600, "letzte": None, "freigebbar": True,
        "blockiert": False, "nichts_geaendert": False, "uebungen_fehlen": False, "titel": None, "fach": None,
        "reihenfolge": None, "unveraendert": 0, "lektionen_weg": [], "code_regeln": [],
        "aufgaben": [{
            "art": "neu", "task_id": seite.task_id, "titel": "Dateien prüfen", "nummer": 1,
            "kapitel": "Kapitel 1", "fassung_alt": None, "fassung_neu": 1,
        }],
    }
    assert (zeile["angefordert_von"], zeile["approval_ref"], zeile["learnhouse_revision_vorher"]) == (PERSON, None, 4)


def test_vergleich_rechnet_einmal_und_speichert_das_gezeigte(
    seite: Seite, lh: LearnHouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    gerechnet: list[Any] = []
    echt = freigabe_modul.freigabe_berechnen

    def zaehlen(*a: Any, **k: Any) -> Any:
        gerechnet.append(echt(*a, **k))
        return gerechnet[-1]

    gelesen: list[str] = []
    kursinhalt = WerkstattStore.kursinhalt

    def lesen(store: WerkstattStore, course_id: str) -> dict[str, Any]:
        gelesen.append(course_id)
        return kursinhalt(store, course_id)

    for modul in (freigabe_modul, freigabe_routes, werkstatt_routes):  # wherever it is called from
        monkeypatch.setattr(modul, "freigabe_berechnen", zaehlen)
    monkeypatch.setattr(WerkstattStore, "kursinhalt", lesen)
    lh.titel = "Von Hand"
    vergleich = seite.vergleich()
    (berechnung,) = gerechnet
    assert gelesen == [seite.env.course_id]
    zeile = seite.zeile(vergleich["freigabe_id"])
    assert (zeile["vergleich"], zeile["manifest"]) == (berechnung.vergleich, berechnung.manifest)
    assert vergleich["titel"] == {"alt": "Von Hand", "neu": "Beispielkurs"}


def test_waehrend_des_vergleichs_geloeschte_aufgabe(seite: Seite, monkeypatch: pytest.MonkeyPatch) -> None:
    """The answer shows the course as it was compared, also if it has changed since."""
    assert seite.klick(seite.vergleich()["freigabe_id"]).status_code == 200
    seite.aendern("Womit prüfen Sie eine Datei?")
    echt = freigabe_modul.freigabe_berechnen

    def danach_geloescht(*a: Any, **k: Any) -> Any:
        berechnung = echt(*a, **k)
        seite.env.store.aufgabe_loeschen(seite.task_id, author_ref=AUTOR)
        return berechnung

    monkeypatch.setattr(freigabe_routes, "freigabe_berechnen", danach_geloescht)
    vergleich = seite.vergleich()
    assert vergleich["aufgaben"] == [{
        "art": "textkorrektur", "task_id": seite.task_id, "titel": "Dateien prüfen", "nummer": 1,
        "kapitel": "Kapitel 1", "fassung_alt": 1, "fassung_neu": 2,
    }]
    assert _fehler(seite.klick(vergleich["freigabe_id"])) == (409, "freigabe_ueberholt")


def test_blockierter_kurs(seite: Seite, lh: LearnHouse) -> None:
    idee = seite.env.aufgabe()
    vergleich = seite.vergleich()
    assert (vergleich["blockiert"], vergleich["freigebbar"], vergleich["nichts_geaendert"]) == (True, False, False)
    assert [b["task_id"] for b in vergleich["befunde"] if b["blockiert"]] == [idee]
    assert _fehler(seite.klick(vergleich["freigabe_id"])) == (409, "freigabe_ueberholt")
    assert lh.geschrieben == []


def test_gleichzeitiger_vergleich_ist_409(seite: Seite, monkeypatch: pytest.MonkeyPatch) -> None:
    def gleichzeitig(*_a: Any, **_k: Any) -> Any:
        raise ValueError("freigabe_gleichzeitig")

    monkeypatch.setattr(freigabe_routes, "freigabe_speichern", gleichzeitig)
    assert _fehler(seite.ruf()) == (409, "freigabe_gleichzeitig")


# releasing


def test_zweimal_freigeben_schreibt_einmal(seite: Seite, lh: LearnHouse) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    for person in (PERSON, ZWEITE):
        antwort = seite.klick(freigabe_id, person=person)
        assert (antwort.status_code, antwort.json()) == (200, {"nummer": 1, "uebungen_bereit": True})
        lh.ablehnung = LearnHouseGatewayError("not asked a second time")
    assert len(lh.geschrieben) == 1
    zeile = seite.zeile(freigabe_id)
    assert (zeile["zustand"], zeile["approval_ref"], zeile["learnhouse_revision"]) == ("freigegeben", PERSON, 5)
    lh.ablehnung = None
    danach = seite.vergleich()
    assert danach["nichts_geaendert"] is True and danach["freigebbar"] is False and danach["uebungen_fehlen"] is False
    assert danach["letzte"] == zeile["freigegeben_at"] and danach["unveraendert"] == 1
    assert _fehler(seite.klick(danach["freigabe_id"])) == (409, "freigabe_ueberholt")


def test_verlorene_antwort_dann_derselbe_klick(seite: Seite, lh: LearnHouse) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    lh.fehler_danach = True
    assert _fehler(seite.klick(freigabe_id)) == (502, "learnhouse_fehler")
    antwort = seite.klick(freigabe_id)
    assert (antwort.status_code, antwort.json()) == (200, {"nummer": 1, "uebungen_bereit": True})
    assert lh.revision == 5 and list(lh.erledigt) == [freigabe_id]


def test_verlorene_antwort_dann_neuer_vergleich(seite: Seite, lh: LearnHouse) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    lh.fehler_danach = True
    assert seite.klick(freigabe_id).status_code == 502
    lh.nicht_erreichbar = True
    assert _fehler(seite.ruf()) == (502, "learnhouse_fehler")  # unclear: nothing is discarded
    assert [f["id"] for f in seite.env.store.freigaben(seite.env.course_id)] == [freigabe_id]
    lh.nicht_erreichbar = False
    neu = seite.vergleich(person=ZWEITE)
    assert neu["nichts_geaendert"] is True and neu["uebungen_fehlen"] is False and neu["nummer"] == 2
    zeile = seite.zeile(freigabe_id)
    assert (zeile["zustand"], zeile["approval_ref"]) == ("freigegeben", PERSON)


def test_zweiter_klick_waehrend_des_ersten(seite: Seite, lh: LearnHouse) -> None:
    """The other click records the release after this one has looked at it: no longer open, yet a success."""
    freigabe_id = seite.vergleich()["freigabe_id"]
    andere: list[Any] = []
    lh.beim_lesen = lambda: andere.append(seite.klick(freigabe_id, person=ZWEITE))
    antwort = seite.klick(freigabe_id)
    assert antwort.status_code == andere[0].status_code == 200
    assert antwort.json() == andere[0].json() == {"nummer": 1, "uebungen_bereit": True}
    assert len(lh.geschrieben) == 1 and seite.zeile(freigabe_id)["approval_ref"] == ZWEITE


def test_vergleich_traegt_die_freigabe_waehrend_des_klicks_nach(seite: Seite, lh: LearnHouse) -> None:
    """The answer is lost, but before the click ends a comparison has recorded the release."""
    freigabe_id = seite.vergleich()["freigabe_id"]
    lh.fehler_danach = True
    neue: list[dict[str, Any]] = []
    lh.nach_dem_schreiben = lambda: neue.append(seite.vergleich(person=ZWEITE))
    antwort = seite.klick(freigabe_id)
    assert (antwort.status_code, antwort.json()) == (200, {"nummer": 1, "uebungen_bereit": True})
    assert neue[0]["nichts_geaendert"] is True
    zeile = seite.zeile(freigabe_id)
    assert (zeile["zustand"], zeile["approval_ref"], lh.revision) == ("freigegeben", PERSON, 5)


def test_unerwarteter_fehler_nach_dem_festhalten(seite: Seite, monkeypatch: pytest.MonkeyPatch) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    echt = freigabe_routes.freigabe_schreiben

    def danach_kaputt(*a: Any, **k: Any) -> Any:
        echt(*a, **k)
        raise RuntimeError("Verbindung weg")

    monkeypatch.setattr(freigabe_routes, "freigabe_schreiben", danach_kaputt)
    assert seite.klick(freigabe_id).status_code == 200


def test_zweiter_vergleich_macht_den_ersten_ueberholt(seite: Seite, lh: LearnHouse) -> None:
    erster = seite.vergleich()
    zweiter = seite.vergleich(person=ZWEITE)
    assert _fehler(seite.klick(erster["freigabe_id"])) == (409, "freigabe_ueberholt")
    assert lh.geschrieben == []
    assert seite.klick(zweiter["freigabe_id"], person=ZWEITE).status_code == 200


def test_neue_fassung_oder_neuer_titel_macht_ihn_ueberholt(seite: Seite, lh: LearnHouse) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    seite.aendern("Womit prüfen Sie eine Datei?")
    assert _fehler(seite.klick(freigabe_id)) == (409, "freigabe_ueberholt")
    lh.titel = "Bisher"
    freigabe_id = seite.vergleich()["freigabe_id"]
    lh.titel = "Von Hand"
    assert _fehler(seite.klick(freigabe_id)) == (409, "freigabe_ueberholt")
    assert lh.geschrieben == []


def _beim_nachrechnen(monkeypatch: pytest.MonkeyPatch, dazwischen: Callable[[], Any]) -> None:
    """Something else happens once, while the click checks the tasks anew."""
    echt, offen = freigabe_modul.befunde_je_aufgabe, [dazwischen]

    def pruefen(*a: Any, **k: Any) -> Any:
        if offen:
            offen.pop()()
        return echt(*a, **k)

    monkeypatch.setattr(freigabe_modul, "befunde_je_aufgabe", pruefen)


def test_umbenannt_waehrend_des_nachrechnens(
    seite: Seite, lh: LearnHouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    lh.titel = "Bisher"
    freigabe_id = seite.vergleich()["freigabe_id"]
    _beim_nachrechnen(monkeypatch, lambda: setattr(lh, "titel", "Von Hand"))
    assert _fehler(seite.klick(freigabe_id)) == (409, "freigabe_ueberholt")
    assert lh.geschrieben == [] and seite.zeile(freigabe_id)["approval_ref"] is None


def test_learnhouse_faellt_waehrend_des_nachrechnens_aus(
    seite: Seite, lh: LearnHouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    lh.titel = "Bisher"
    freigabe_id = seite.vergleich()["freigabe_id"]
    _beim_nachrechnen(monkeypatch, lambda: setattr(lh, "ablehnung", LearnHouseGatewayError("x")))
    assert _fehler(seite.klick(freigabe_id)) == (502, "learnhouse_fehler")
    assert lh.geschrieben == [] and seite.zeile(freigabe_id)["approval_ref"] is None


def test_neuer_titel_vom_anderen_klick_ist_keine_umbenennung(
    seite: Seite, lh: LearnHouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same release went out while this click was checking: LearnHouse has its title and, one
    revision further, answers with the stored result, also if that click has not recorded it."""
    lh.titel = "Bisher"
    freigabe_id = seite.vergleich()["freigabe_id"]

    def anderer_klick() -> None:
        lh.erledigt[freigabe_id] = {"revision": 5, "aktualisiert": 0, "neu": 1, "unveroeffentlicht": 0}
        lh.revision, lh.titel = 5, "Beispielkurs"

    _beim_nachrechnen(monkeypatch, anderer_klick)
    assert seite.klick(freigabe_id).status_code == 200
    assert lh.revision == 5 and seite.zeile(freigabe_id)["zustand"] == "freigegeben"


def test_wiederholung_sieht_nicht_auf_den_titel(seite: Seite, lh: LearnHouse) -> None:
    lh.titel = "Bisher"
    freigabe_id = seite.vergleich()["freigabe_id"]
    lh.fehler_danach = True
    assert _fehler(seite.klick(freigabe_id)) == (502, "learnhouse_fehler")
    lh.titel = "Von Hand"
    assert seite.klick(freigabe_id).status_code == 200
    assert lh.geschrieben[0] == lh.geschrieben[1] and lh.revision == 5


def test_nach_zehn_minuten_abgelaufen(seite: Seite, lh: LearnHouse, monkeypatch: pytest.MonkeyPatch) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    echt = freigabe_modul.utc_now
    monkeypatch.setattr(freigabe_modul, "utc_now", lambda: echt() + timedelta(seconds=601))
    assert _fehler(seite.klick(freigabe_id)) == (409, "freigabe_abgelaufen")
    assert lh.geschrieben == []


@pytest.mark.parametrize("code", sorted(werkstatt_routes._FREIGABE_FEHLER))
def test_codes_fuer_die_seite(seite: Seite, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]

    async def ablehnen(*_a: Any, **_k: Any) -> Any:
        raise ValueError(code)

    monkeypatch.setattr(werkstatt_routes, "freigabe_ausfuehren", ablehnen)
    erwartet = {
        "freigabe_abgelaufen": (409, "freigabe_abgelaufen"),
        "pruefung_nicht_moeglich": (503, "pruefung_nicht_moeglich"),
        "learnhouse_abgelehnt": (422, "learnhouse_abgelehnt"),
    }
    assert _fehler(seite.klick(freigabe_id)) == erwartet.get(code, (409, "freigabe_ueberholt"))


def test_unbekannter_fehler_bleibt_einer(seite: Seite, monkeypatch: pytest.MonkeyPatch) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]

    async def kaputt(*_a: Any, **_k: Any) -> Any:
        raise ValueError("etwas anderes")

    monkeypatch.setattr(werkstatt_routes, "freigabe_ausfuehren", kaputt)
    assert seite.klick(freigabe_id).status_code == 500


@pytest.mark.parametrize("status, erwartet", [
    (404, (404, "learnhouse_kurs_unbekannt")), (500, (502, "learnhouse_fehler")), (None, (502, "learnhouse_fehler"))])
def test_fehler_von_learnhouse(seite: Seite, lh: LearnHouse, status: int | None, erwartet: tuple[int, str]) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    lh.ablehnung = LearnHouseGatewayError("x", status=status)
    assert _fehler(seite.ruf()) == erwartet
    assert _fehler(seite.klick(freigabe_id)) == erwartet
    assert seite.zeile(freigabe_id)["zustand"] == "angefordert"


@pytest.mark.parametrize("status, erwartet", [
    *((status, (422, "learnhouse_abgelehnt")) for status in (400, 413, 422)),
    (404, (404, "learnhouse_kurs_unbekannt")),
    *((status, (502, "learnhouse_fehler")) for status in (401, 403, 408, 409, 429, 500, None)),
])
def test_ablehnung_beim_schreiben(
    seite: Seite, lh: LearnHouse, status: int | None, erwartet: tuple[int, str]
) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    lh.ablehnung_beim_schreiben = LearnHouseGatewayError("x", status=status)
    antwort = seite.klick(freigabe_id)
    assert _fehler(antwort) == erwartet
    if erwartet[0] == 422:
        assert antwort.json()["message"] == "LearnHouse hat die Freigabe abgelehnt, es wurde nichts veröffentlicht"
    # Nothing is lost: once LearnHouse takes it, the same click succeeds.
    assert seite.zeile(freigabe_id)["zustand"] == "angefordert"
    lh.ablehnung_beim_schreiben = None
    assert seite.klick(freigabe_id).status_code == 200


def test_ablehnung_beim_lesen_ist_keine_der_freigabe(seite: Seite, lh: LearnHouse) -> None:
    lh.titel = "Anders"  # a release that replaces the title reads it again right before the write
    freigabe_id = seite.vergleich()["freigabe_id"]
    lh.beim_lesen = lambda: setattr(lh, "ablehnung", LearnHouseGatewayError("x", status=422))
    assert _fehler(seite.klick(freigabe_id)) == (502, "learnhouse_fehler")
    assert _fehler(seite.klick(freigabe_id)) == (502, "learnhouse_fehler")
    assert _fehler(seite.ruf()) == (502, "learnhouse_fehler")
    assert lh.geschrieben == []


def test_freigabe_eines_anderen_kurses_gibt_es_nicht(seite: Seite, lh: LearnHouse) -> None:
    anderer = seite.env.kurs(str(uuid4()))
    freigabe_id = seite.vergleich()["freigabe_id"]
    unbekannt = seite.klick(str(uuid4()))
    for antwort in (seite.klick(freigabe_id, kurs=anderer), seite.klick(freigabe_id, kurs=str(uuid4())), unbekannt):
        assert _fehler(antwort) == (404, "freigabe_unbekannt")
        assert antwort.json()["message"] == unbekannt.json()["message"]
    assert lh.geschrieben == []
    assert seite.klick(freigabe_id).status_code == 200
    assert _fehler(seite.klick(freigabe_id, kurs=anderer)) == (404, "freigabe_unbekannt")


# the practice catalog


def test_uebungen_fehlen_und_werden_nachgezogen(seite: Seite) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    with pytest.MonkeyPatch.context() as m:
        _ohne_katalog(m)
        for _ in range(2):  # the same answer again
            antwort = seite.klick(freigabe_id)
            assert (antwort.status_code, antwort.json()) == (200, {"nummer": 1, "uebungen_bereit": False})
        assert seite.vergleich()["uebungen_fehlen"] is True
        antwort = seite.ruf("/uebungen")
        assert (antwort.status_code, antwort.json()) == (200, {"uebungen_bereit": False})
    for _ in range(2):
        antwort = seite.ruf("/uebungen")
        assert (antwort.status_code, antwort.json()) == (200, {"uebungen_bereit": True})
    assert seite.vergleich()["uebungen_fehlen"] is False
    assert seite.klick(freigabe_id).json() == {"nummer": 1, "uebungen_bereit": True}


def test_aeltere_freigabe_ohne_uebungen_zaehlt_nicht(seite: Seite) -> None:
    with pytest.MonkeyPatch.context() as m:
        _ohne_katalog(m)
        assert seite.klick(seite.vergleich()["freigabe_id"]).json()["uebungen_bereit"] is False
    seite.aendern("Womit prüfen Sie eine Datei?")
    assert seite.klick(seite.vergleich()["freigabe_id"]).json() == {"nummer": 2, "uebungen_bereit": True}
    assert seite.vergleich()["uebungen_fehlen"] is False
    with pytest.MonkeyPatch.context() as m:
        _ohne_katalog(m)  # the older one still cannot be written; nobody misses it
        assert seite.ruf("/uebungen").json() == {"uebungen_bereit": True}


# who, and what stays here


def test_ohne_dienstschluessel_oder_person_geht_nichts(seite: Seite, lh: LearnHouse) -> None:
    freigabe_id = seite.vergleich()["freigabe_id"]
    for rest in ("", f"/{freigabe_id}/freigeben", "/uebungen"):
        for koepfe, erwartet in (
            ({"X-Learning-Actor": PERSON}, 403), ({**KOEPFE, DIENST: "x" * 40}, 403),
            ({**headers(), "X-Werkstatt-Author": AUTOR}, 403), ({DIENST: SCHLUESSEL}, 400),
        ):
            assert seite.ruf(rest, headers=koepfe).status_code == erwartet, (rest, koepfe)
        for angaben in ({"json": {"neu_ausliefern": True}}, {"json": None}):
            assert _fehler(seite.ruf(rest, **angaben)) == (400, "invalid_request"), rest
    assert lh.geschrieben == [] and len(seite.env.store.freigaben(seite.env.course_id)) == 1


def test_unbekannter_kurs_ist_404(seite: Seite) -> None:
    for rest in ("", "/uebungen"):
        assert _fehler(seite.ruf(rest, kurs=str(uuid4()))) == (404, "kurs_unbekannt")


def test_antworten_nennen_weder_person_noch_schluessel(seite: Seite) -> None:
    lektion = {"title": "Dateien", "body": "Mit Test-Path prüfen Sie eine Datei.", "concept_ids": ["k1"], "claims": []}
    weg = seite.env.aufgabe(quiz(prompt="Fällt weg?", lektion=lektion))
    antworten = [seite.ruf()]
    antworten.append(seite.klick(antworten[0].json()["freigabe_id"]))
    assert antworten[1].status_code == 200
    seite.env.loeschen(weg)
    antworten += [seite.ruf(), seite.ruf("/uebungen"), seite.klick(antworten[0].json()["freigabe_id"], person=ZWEITE)]
    antworten.append(seite.env.client.get(VORSCHAU.format(seite.env.course_id), headers=headers()))
    assert antworten[2].json()["lektionen_weg"] == [{"titel": "Dateien", "zusammengefuehrt": False}]
    for antwort in antworten:
        assert antwort.is_success, antwort.text
        for verboten in (PERSON, ZWEITE, AUTOR, SCHLUESSEL, "approval_ref", "angefordert_von", "werkstatt:"):
            assert verboten not in antwort.text


# the preview for the agent


def test_vorschau_zeigt_dasselbe_und_schreibt_nichts(seite: Seite, lh: LearnHouse) -> None:
    pfad = VORSCHAU.format(seite.env.course_id)
    vergleich = seite.vergleich()
    antwort = seite.env.client.get(pfad, headers=headers())
    assert antwort.status_code == 200, antwort.text
    assert antwort.json() == {
        k: v for k, v in vergleich.items() if k not in ("freigabe_id", "nummer", "gueltig_s")}
    # A release whose answer was lost is left for the next comparison.
    lh.fehler_danach = True
    assert seite.klick(vergleich["freigabe_id"]).status_code == 502
    assert seite.env.client.get(pfad, headers=headers()).status_code == 200
    assert len(lh.geschrieben) == 1
    (zeile,) = seite.env.store.freigaben(seite.env.course_id)
    assert zeile["zustand"] == "angefordert"
    assert seite.klick(vergleich["freigabe_id"]).status_code == 200


def test_vorschau_braucht_die_autorenrolle(seite: Seite) -> None:
    pfad = VORSCHAU.format(seite.env.course_id)
    assert seite.env.client.get(pfad, headers=headers("learning.reviewer")).status_code == 403
    assert seite.env.client.get(pfad, headers=KOEPFE).status_code == 401
    unbekannt = seite.env.client.get(VORSCHAU.format(uuid4()), headers=headers())
    assert _fehler(unbekannt) == (404, "kurs_unbekannt")
