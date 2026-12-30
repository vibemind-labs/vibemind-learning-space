"""Conversation storage: messages per course, rounds of the agent and what they changed."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from spaces.learning.services.db.models import Base
from spaces.learning.services.werkstatt.gespraech import (
    GespraechStore,
    RundeBeendet,
    RundenBezug,
    aenderung_merken,
    ausformuliert_schreiben,
    runde_sperren,
)
from spaces.learning.services.werkstatt.gespraech_models import (
    GespraechAenderung,
    GespraechNachricht,
    GespraechRunde,
)
from spaces.learning.services.werkstatt.store import WerkstattStore

PERSON = "person-geheim-1"
TREFFER = [
    {
        "nummer": nummer, "datei": f"File:Geheim {nummer}.png", "titel": f"Skizze {nummer}",
        "urheber": "U", "lizenz": "CC0", "seite": "https://commons.wikimedia.org/wiki/x",
        "vorschau_url": "https://upload.wikimedia.org/x.png",
    }
    for nummer in (1, 2)
]


class Uhr:
    def __init__(self) -> None:
        self.jetzt = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.jetzt

    def vor(self, **spanne: float) -> None:
        self.jetzt += timedelta(**spanne)


class Umgebung:
    def __init__(self, tmp_path: Path) -> None:
        self.engine = create_engine(f"sqlite:///{tmp_path / 'gespraech.db'}")
        Base.metadata.create_all(self.engine)
        self.fabrik = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.uhr = Uhr()
        self.store = GespraechStore(self.fabrik, uhr=self.uhr)
        werkstatt = WerkstattStore(self.fabrik)
        for course_id in ("c1", "c2"):
            werkstatt.kurs_anlegen(
                course_id, title="Terminal", audience="Einsteiger", default_kind="exercise",
                outcomes=["x"], source_provenance=[], owner_ref="kursleitung-a",
            )

    def senden(self, text: str = "Bitte", course_id: str = "c1", **angaben) -> dict:
        werte = {
            "nachricht_id": str(uuid4()), "person_ref": PERSON, "text": text,
            "task_id": None, "bilder": [], **angaben,
        }
        return self.store.nachricht_senden(course_id, **werte)

    def holen(self) -> tuple[dict, RundenBezug]:
        runde = self.store.holen()
        assert runde is not None
        return runde, RundenBezug(runde["id"], runde["marke"])

    def zeilen(self, modell, *bedingungen) -> int:
        with self.fabrik() as session:
            return session.scalar(select(func.count()).select_from(modell).where(*bedingungen))

    def runde(self, runde_id: str) -> GespraechRunde:
        with self.fabrik() as session:
            runde = session.get(GespraechRunde, runde_id)
            assert runde is not None
            return runde

    def nachrichten(self, art: str, course_id: str = "c1") -> list[dict]:
        return [n for n in self.store.verlauf(course_id)["nachrichten"] if n["art"] == art]

    def auswahl(self) -> str:
        """A finished round that offered TREFFER; the id of its choice."""
        self.senden("Such ein Bild")
        _, bezug = self.holen()
        self.store.auswahl_setzen(bezug, task_id="t1", treffer=TREFFER)
        self.store.abschliessen(bezug, state="fertig", text="Bitte wählen.")
        return self.nachrichten("bildauswahl")[-1]["id"]


@pytest.fixture()
def u(tmp_path: Path):
    umgebung = Umgebung(tmp_path)
    yield umgebung
    umgebung.engine.dispose()


# sending and fetching


def test_je_kurs_laeuft_nur_eine_runde(u: Umgebung) -> None:
    erste = u.senden("eins")
    zweite = u.senden("zwei")

    runde, bezug = u.holen()

    assert runde["id"] == erste["id"]
    assert u.store.holen() is None
    u.store.abschliessen(bezug, state="fertig", text="ok")
    assert u.holen()[0]["id"] == zweite["id"]


def test_anderer_kurs_wird_trotzdem_geholt(u: Umgebung) -> None:
    u.senden("eins")
    u.senden("zwei")
    u.uhr.vor(seconds=1)
    anderer = u.senden("drei", "c2")

    u.holen()

    runde, _ = u.holen()
    assert (runde["id"], runde["course_id"]) == (anderer["id"], "c2")


def test_holen_liefert_die_runde_mit_neuer_marke(u: Umgebung) -> None:
    gesendet = u.senden(nachricht_id="n1", task_id="t1")
    runde, _ = u.holen()
    marke = runde.pop("marke")
    assert len(marke) == 64
    assert runde == {
        "id": gesendet["id"], "art": "gespraech", "course_id": "c1", "nachricht_id": "n1",
        "auftrag": {"task_id": "t1"},
    }


def test_holen_nur_ohne_modell_laesst_nachrichten_liegen(u: Umgebung) -> None:
    auswahl_id = u.auswahl()
    u.senden("wartet")
    wahl = u.store.bild_waehlen(
        "c1", nachricht_id="w1", auswahl_id=auswahl_id, nummer=2, person_ref=PERSON
    )
    runde = u.store.holen(nur_ohne_modell=True)
    assert runde is not None and runde["id"] == wahl["id"] and runde["art"] == "bild_setzen"
    assert runde["auftrag"].items() >= {"task_id": "t1", "datei": "File:Geheim 2.png"}.items()


def test_verlorenes_rennen_um_den_kurs_nimmt_die_naechste(u: Umgebung) -> None:
    erste = u.senden("eins")
    u.senden("zwei")
    u.uhr.vor(seconds=1)
    anderer = u.senden("drei", "c2")
    gestohlen: list[str] = []

    @event.listens_for(u.engine, "before_cursor_execute")
    def stehlen(conn, cursor, statement, parameters, context, executemany) -> None:
        # Right before the first claim, another worker starts the second round of the same course.
        if statement.startswith("UPDATE learning_gespraech_runden") and not gestohlen:
            gestohlen.append(statement)
            with u.fabrik.begin() as session:
                zweite = session.scalars(
                    select(GespraechRunde).where(
                        GespraechRunde.course_id == "c1", GespraechRunde.id != erste["id"]
                    )
                ).one()
                zweite.state, zweite.marke, zweite.gemeldet_at = "laeuft", "x", u.uhr()

    runde, _ = u.holen()

    assert gestohlen and runde["id"] == anderer["id"]
    assert u.zeilen(GespraechRunde, GespraechRunde.course_id == "c1", GespraechRunde.state == "laeuft") == 1


@pytest.mark.parametrize(
    ("nachrichten", "zustaende"),
    [(("n1", "n2"), ("laeuft", "laeuft")), (("n1", "n1"), ("wartet", "laeuft"))],
)
def test_datenbank_verbietet_die_zweite_offene_runde(u: Umgebung, nachrichten, zustaende) -> None:
    with pytest.raises(IntegrityError):
        with u.fabrik.begin() as session:
            for nachricht_id, state in zip(nachrichten, zustaende):
                session.add(GespraechRunde(
                    id=str(uuid4()), course_id="c1", nachricht_id=nachricht_id, art="gespraech",
                    auftrag={}, person_ref=PERSON, state=state,
                ))


def test_doppelt_gesendet_ist_eine_runde(u: Umgebung) -> None:
    erste = u.senden(nachricht_id="n1")
    assert u.senden(nachricht_id="n1")["id"] == erste["id"]
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fertig", text="")
    assert u.senden(nachricht_id="n1")["id"] == erste["id"]
    assert u.zeilen(GespraechRunde) == 1
    assert u.zeilen(GespraechNachricht) == 1


def test_bekannte_nachricht_eines_anderen_kurses(u: Umgebung) -> None:
    u.senden(nachricht_id="n1")
    with pytest.raises(LookupError):
        u.senden(course_id="c2", nachricht_id="n1")


def test_unbekannter_kurs(u: Umgebung) -> None:
    for aufruf in (
        lambda: u.senden(course_id="nix"), lambda: u.store.lauf("nix"),
        lambda: u.store.verlauf("nix"), lambda: u.store.leeren("nix"),
    ):
        with pytest.raises(LookupError, match="kurs_unbekannt"):
            aufruf()


def test_sechste_wartende_abgelehnt(u: Umgebung) -> None:
    for _ in range(5):
        u.senden()
    with pytest.raises(ValueError, match="zu_viele_wartend"):
        u.senden()
    assert u.zeilen(GespraechNachricht) == 5
    u.uhr.vor(seconds=1)
    u.senden(course_id="c2")
    u.holen()
    u.senden()  # the running one no longer waits


# once more


def test_nochmal_doppelt_ist_eine_runde(u: Umgebung) -> None:
    gesendet = u.senden()
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fehler", text="", fehler="modell_fehler")

    neu = u.store.nochmal("c1", gesendet["id"], person_ref="person-2")

    assert neu["id"] != gesendet["id"]
    assert u.store.nochmal("c1", gesendet["id"], person_ref="person-2")["id"] == neu["id"]
    assert u.zeilen(GespraechRunde) == 2
    assert u.zeilen(GespraechNachricht) == 1
    assert u.runde(neu["id"]).person_ref == "person-2"
    assert u.nachrichten("mensch")[0]["runde"]["id"] == neu["id"]


def test_nochmal_nach_fertig_abgelehnt(u: Umgebung) -> None:
    gesendet = u.senden()
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fertig", text="ok")
    with pytest.raises(ValueError, match="runde_nicht_wiederholbar"):
        u.store.nochmal("c1", gesendet["id"], person_ref=PERSON)


def test_nochmal_ueber_eine_alte_runde_nach_gelungener_wiederholung(u: Umgebung) -> None:
    gesendet = u.senden()
    u.store.stoppen("c1", gesendet["id"])
    u.store.nochmal("c1", gesendet["id"], person_ref=PERSON)
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fertig", text="ok")
    with pytest.raises(ValueError, match="runde_nicht_wiederholbar"):
        u.store.nochmal("c1", gesendet["id"], person_ref=PERSON)


def test_runde_eines_anderen_kurses_ist_unbekannt(u: Umgebung) -> None:
    gesendet = u.senden()
    with pytest.raises(LookupError, match="runde_unbekannt"):
        u.store.nochmal("c2", gesendet["id"], person_ref=PERSON)
    with pytest.raises(LookupError, match="runde_unbekannt"):
        u.store.stoppen("c2", gesendet["id"])
    assert u.runde(gesendet["id"]).state == "wartet"


def test_aenderungen_aller_runden_einer_nachricht_bleiben_sichtbar(u: Umgebung) -> None:
    gesendet = u.senden(nachricht_id="n1")
    _, bezug = u.holen()
    with u.fabrik.begin() as session:
        aenderung_merken(session, bezug, course_id="c1", art="fassung", task_id="t1", fassung=2)
    u.uhr.vor(seconds=121)
    assert u.nachrichten("mensch")[0]["runde"]["state"] == "abgebrochen"
    neu = u.store.nochmal("c1", gesendet["id"], person_ref=PERSON)
    _, bezug = u.holen()
    with u.fabrik.begin() as session:
        aenderung_merken(session, bezug, course_id="c1", art="titel")
    u.senden("ohne Änderung")

    erste, zweite = u.nachrichten("mensch")

    assert erste["runde"]["id"] == neu["id"]
    assert erste["runde"]["aenderungen"] == [
        {"art": "fassung", "task_id": "t1", "fassung": 2},
        {"art": "titel", "task_id": None, "fassung": None},
    ]
    assert zweite["runde"]["aenderungen"] == []


# silence and age


def test_nach_120_s_stumm_abgebrochen_und_text_bleibt(u: Umgebung) -> None:
    gesendet = u.senden()
    _, bezug = u.holen()
    u.store.stand_melden(bezug, text="Ich sehe mir", schritt="Liest den Kurs")
    u.store.stand_melden(bezug, text="", schritt=None)  # nothing new: the last text stays
    u.uhr.vor(seconds=120)

    assert u.store.lauf("c1")["runde"] is None

    runde = u.runde(gesendet["id"])
    assert (runde.state, runde.fehler, runde.marke) == ("abgebrochen", None, None)
    assert [n["text"] for n in u.nachrichten("agent")] == ["Ich sehe mir"]


def test_119_s_stumm_laeuft_noch(u: Umgebung) -> None:
    u.senden()
    u.uhr.vor(hours=1)
    _, bezug = u.holen()
    u.uhr.vor(seconds=60)
    assert u.store.stand_melden(bezug, text="x", schritt=None) is False
    u.uhr.vor(seconds=119)
    assert u.store.lauf("c1")["runde"]["state"] == "laeuft"
    assert u.store.holen() is None


def test_nie_gemeldete_runde_laeuft_nach_holen_120_s(u: Umgebung) -> None:
    gesendet = u.senden()
    u.uhr.vor(hours=1)
    u.holen()
    u.uhr.vor(seconds=119)
    u.store.verlauf("c1")
    assert u.runde(gesendet["id"]).state == "laeuft"
    u.uhr.vor(seconds=1)
    u.store.verlauf("c1")
    assert u.runde(gesendet["id"]).state == "abgebrochen"
    assert u.nachrichten("agent") == []


def test_holen_raeumt_eine_verwaiste_runde_weg(u: Umgebung) -> None:
    alt = u.senden("eins")
    neu = u.senden("zwei")
    u.holen()
    u.uhr.vor(seconds=121)
    assert u.holen()[0]["id"] == neu["id"]
    assert u.runde(alt["id"]).state == "abgebrochen"


def test_alte_marke_darf_nichts_mehr(u: Umgebung) -> None:
    u.senden()
    _, bezug = u.holen()
    u.uhr.vor(seconds=121)
    u.store.lauf("c1")
    for alt in (bezug, RundenBezug(bezug.runde_id, None), RundenBezug("nix", bezug.marke)):
        with pytest.raises(RundeBeendet):
            u.store.stand_melden(alt, text="x", schritt=None)
        with pytest.raises(RundeBeendet):
            u.store.abschliessen(alt, state="fertig", text="x")
        with pytest.raises(RundeBeendet):
            u.store.auswahl_setzen(alt, task_id="t1", treffer=TREFFER)
        with pytest.raises(RundeBeendet), u.fabrik.begin() as session:
            runde_sperren(session, alt)
    assert [n["art"] for n in u.store.verlauf("c1")["nachrichten"]] == ["mensch"]


def test_zwoelf_stunden_wartend_ist_zu_alt(u: Umgebung) -> None:
    gesendet = u.senden()
    u.uhr.vor(hours=11, minutes=59)
    assert u.store.lauf("c1")["runde"]["state"] == "wartet"
    u.uhr.vor(minutes=1)
    assert u.store.holen() is None
    runde = u.nachrichten("mensch")[0]["runde"]
    assert (runde["state"], runde["fehler"]) == ("fehler", "zu_alt")
    u.store.nochmal("c1", gesendet["id"], person_ref=PERSON)
    assert u.store.holen() is not None


def test_lesen_schreibt_nur_wenn_etwas_aufzuraeumen_ist(u: Umgebung) -> None:
    u.senden()
    u.holen()
    befehle: list[str] = []
    event.listen(
        u.engine, "before_cursor_execute", lambda c, cur, stmt, *rest: befehle.append(stmt)
    )
    u.store.lauf("c1")
    u.store.verlauf("c1")
    assert {b.split()[0] for b in befehle} == {"SELECT"}


# stopping and finishing


def test_stoppen_wartend_sofort_laufend_beim_naechsten_schreiben(u: Umgebung) -> None:
    laufend = u.senden("eins")
    wartend = u.senden("zwei")
    _, bezug = u.holen()
    with u.fabrik.begin() as session:
        stand = runde_sperren(session, bezug)
    assert (stand.course_id, stand.person_ref) == ("c1", PERSON)

    u.store.stoppen("c1", wartend["id"])
    u.store.stoppen("c1", laufend["id"])

    assert u.runde(wartend["id"]).state == "gestoppt"
    oben = u.store.lauf("c1")["runde"]
    assert (oben["id"], oben["state"], oben["stopp"]) == (laufend["id"], "laeuft", True)
    with pytest.raises(RundeBeendet), u.fabrik.begin() as session:
        runde_sperren(session, bezug)
    with pytest.raises(RundeBeendet):
        u.store.auswahl_setzen(bezug, task_id="t1", treffer=TREFFER)
    assert u.store.stand_melden(bezug, text="x", schritt=None) is True


def test_sperren_liest_eine_schon_geladene_runde_neu(u: Umgebung) -> None:
    gesendet = u.senden()
    _, bezug = u.holen()
    with u.fabrik.begin() as session:
        geladen = session.get(GespraechRunde, bezug.runde_id)
        assert geladen is not None and geladen.stopp is False
        u.store.stoppen("c1", gesendet["id"])
        with pytest.raises(RundeBeendet):
            runde_sperren(session, bezug)


@pytest.mark.parametrize("state", ["wartet", "laeuft", "erledigt"])
def test_abschliessen_nimmt_nur_endzustaende(u: Umgebung, state: str) -> None:
    gesendet = u.senden()
    _, bezug = u.holen()
    with pytest.raises(ValueError, match="state_ungueltig"):
        u.store.abschliessen(bezug, state=state, text="x")
    runde = u.runde(gesendet["id"])
    assert (runde.state, runde.finished_at) == ("laeuft", None)
    assert u.nachrichten("agent") == []


def test_stoppen_nach_dem_ende_aendert_nichts(u: Umgebung) -> None:
    gesendet = u.senden()
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fertig", text="ok")
    u.store.stoppen("c1", gesendet["id"])
    runde = u.runde(gesendet["id"])
    assert (runde.state, runde.stopp) == ("fertig", False)


def test_gestoppte_runde_darf_ihr_ende_melden(u: Umgebung) -> None:
    gesendet = u.senden()
    _, bezug = u.holen()
    u.store.stoppen("c1", gesendet["id"])
    u.store.abschliessen(
        bezug, state="fehler", text="Bis hier", fehler="modell_fehler", weiter_ab=u.uhr()
    )
    runde = u.nachrichten("mensch")[0]["runde"]
    assert (runde["state"], runde["fehler"], runde["weiter_ab"]) == ("gestoppt", None, None)
    assert [n["text"] for n in u.nachrichten("agent")] == ["Bis hier"]


def test_doppelte_fertigmeldung_schreibt_eine_nachricht(u: Umgebung) -> None:
    gesendet = u.senden()
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fertig", text="Erledigt.")
    u.store.abschliessen(bezug, state="fehler", text="Noch etwas", fehler="modell_fehler")
    assert [n["text"] for n in u.nachrichten("agent")] == ["Erledigt."]
    assert u.runde(gesendet["id"]).state == "fertig"
    with pytest.raises(RundeBeendet):
        u.store.abschliessen(RundenBezug(gesendet["id"], "falsch"), state="fertig", text="x")
    with pytest.raises(RundeBeendet):
        u.store.stand_melden(bezug, text="x", schritt=None)


def test_ende_ohne_text_nimmt_den_zwischentext(u: Umgebung) -> None:
    u.senden()
    _, bezug = u.holen()
    u.store.stand_melden(bezug, text="Ich lese", schritt=None)
    u.store.abschliessen(bezug, state="fehler", text=" ", fehler="zeit_ueberschritten")
    assert [n["text"] for n in u.nachrichten("agent")] == ["Ich lese"]


# choosing a picture


def test_bildwahl_wird_nachricht_und_runde(u: Umgebung) -> None:
    auswahl_id = u.auswahl()
    wahl = u.store.bild_waehlen(
        "c1", nachricht_id="w1", auswahl_id=auswahl_id, nummer=2, person_ref=PERSON
    )
    nachricht = u.nachrichten("mensch")[-1]
    assert (nachricht["id"], nachricht["text"], nachricht["task_id"], nachricht["bilder"]) == (
        "w1", "Bild 2: Skizze 2", "t1", []
    )
    assert nachricht["runde"]["id"] == wahl["id"]
    assert u.nachrichten("bildauswahl")[0]["gewaehlt"] == 2


def test_zweite_bildwahl_abgelehnt(u: Umgebung) -> None:
    auswahl_id = u.auswahl()

    def waehlen(nachricht_id: str, nummer: int = 1, course_id: str = "c1", auswahl: str = auswahl_id):
        return u.store.bild_waehlen(
            course_id, nachricht_id=nachricht_id, auswahl_id=auswahl, nummer=nummer, person_ref=PERSON
        )

    for falsch in ({"nummer": 9}, {"course_id": "c2"}, {"auswahl": "nix"}):
        with pytest.raises(LookupError, match="auswahl_unbekannt"):
            waehlen("w0", **falsch)
    erste = waehlen("w1")
    assert waehlen("w1")["id"] == erste["id"]
    with pytest.raises(ValueError, match="schon_gewaehlt"):
        waehlen("w2", 2)
    assert u.nachrichten("bildauswahl")[0]["gewaehlt"] == 1


def _waehlen(u: Umgebung, auswahl_id: str, nummer: int = 1) -> dict:
    return u.store.bild_waehlen(
        "c1", nachricht_id=str(uuid4()), auswahl_id=auswahl_id, nummer=nummer, person_ref=PERSON
    )


def _gewaehlt(u: Umgebung) -> int | None:
    return u.nachrichten("bildauswahl")[0]["gewaehlt"]


def _wartend_gestoppt(u: Umgebung, runde_id: str) -> None:
    u.store.stoppen("c1", runde_id)


def _laufend_gestoppt(u: Umgebung, runde_id: str) -> None:
    _, bezug = u.holen()
    u.store.stoppen("c1", runde_id)
    u.store.abschliessen(bezug, state="fertig", text="")


def _gescheitert(u: Umgebung, runde_id: str) -> None:
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fehler", fehler="bild_nicht_gesetzt", text="Das Bild ist zu groß")


def _verstummt(u: Umgebung, runde_id: str) -> None:
    u.holen()
    u.uhr.vor(seconds=120)


def _zu_alt(u: Umgebung, runde_id: str) -> None:
    u.uhr.vor(hours=12)


@pytest.mark.parametrize("scheitern", [_wartend_gestoppt, _laufend_gestoppt, _gescheitert, _verstummt, _zu_alt])
def test_wahl_ohne_bild_gibt_die_auswahl_wieder_frei(u: Umgebung, scheitern) -> None:
    auswahl_id = u.auswahl()
    alte = _waehlen(u, auswahl_id)
    vorher = u.store.lauf("c1")["version"]
    scheitern(u, alte["id"])
    assert u.store.lauf("c1")["version"] != vorher
    assert _gewaehlt(u) is None

    # Repeating takes the choice again, and gives it back when it fails once more.
    neue = u.store.nochmal("c1", alte["id"], person_ref=PERSON)
    assert _gewaehlt(u) == 1
    with pytest.raises(ValueError, match="schon_gewaehlt"):
        _waehlen(u, auswahl_id, 2)
    scheitern(u, neue["id"])
    assert _gewaehlt(u) is None

    # Another picture may be chosen now; the first one can no longer be repeated next to it.
    _waehlen(u, auswahl_id, 2)
    with pytest.raises(ValueError, match="schon_gewaehlt"):
        u.store.nochmal("c1", alte["id"], person_ref=PERSON)
    assert _gewaehlt(u) == 2


@pytest.mark.parametrize("ende", [_laufend_gestoppt, _gescheitert, _verstummt])
def test_gesetztes_bild_behaelt_die_wahl_auch_wenn_die_runde_scheitert(
    u: Umgebung, monkeypatch: pytest.MonkeyPatch, ende
) -> None:
    alte = _waehlen(u, u.auswahl())
    holen = u.holen

    def holen_und_setzen() -> tuple[dict, RundenBezug]:
        runde, bezug = holen()
        with u.fabrik.begin() as session:
            runde_sperren(session, bezug)
            aenderung_merken(session, bezug, course_id="c1", art="fassung", task_id="t1", fassung=2)
        return runde, bezug

    monkeypatch.setattr(u, "holen", holen_und_setzen)
    ende(u, alte["id"])
    assert u.nachrichten("mensch")[-1]["runde"]["state"] != "fertig"
    assert _gewaehlt(u) == 1
    with pytest.raises(ValueError, match="schon_gewaehlt"):
        u.store.nochmal("c1", alte["id"], person_ref=PERSON)


def test_fertige_wahl_bleibt(u: Umgebung) -> None:
    _waehlen(u, u.auswahl())
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fertig", text="Gesetzt.")
    assert _gewaehlt(u) == 1


def test_wahl_bleibt_frei_wenn_kein_platz_zum_wiederholen_ist(u: Umgebung) -> None:
    alte = _waehlen(u, u.auswahl())
    u.store.stoppen("c1", alte["id"])
    for _ in range(5):
        u.senden()
    with pytest.raises(ValueError, match="zu_viele_wartend"):
        u.store.nochmal("c1", alte["id"], person_ref=PERSON)
    assert _gewaehlt(u) is None


def test_runde_ohne_kennung_der_auswahl_bleibt_wie_sie_war(u: Umgebung) -> None:
    alte = _waehlen(u, u.auswahl())
    with u.fabrik.begin() as session:
        session.get_one(GespraechRunde, alte["id"]).auftrag = {"task_id": "t1", "datei": "File:Geheim 1.png"}
    u.store.stoppen("c1", alte["id"])
    assert _gewaehlt(u) == 1
    neue = u.store.nochmal("c1", alte["id"], person_ref=PERSON)
    assert neue["id"] != alte["id"] and _gewaehlt(u) == 1


# emptying


def test_leeren_nur_ohne_offene_runde_und_nur_dieser_kurs(u: Umgebung) -> None:
    u.senden("bleibt", "c2")
    u.holen()
    u.senden()
    with pytest.raises(ValueError, match="runde_offen"):
        u.store.leeren("c1")
    _, bezug = u.holen()
    with u.fabrik.begin() as session:
        aenderung_merken(session, bezug, course_id="c1", art="titel")
    with pytest.raises(ValueError, match="runde_offen"):
        u.store.leeren("c1")
    u.store.abschliessen(bezug, state="fertig", text="ok")

    u.store.leeren("c1")

    assert u.store.verlauf("c1")["nachrichten"] == []
    assert [n["text"] for n in u.nachrichten("mensch", "c2")] == ["bleibt"]
    for modell in (GespraechNachricht, GespraechRunde, GespraechAenderung):
        assert u.zeilen(modell, modell.course_id == "c1") == 0


def test_nach_dem_leeren_merkt_hintergrundarbeit_nichts_schreibt_aber_ihre_nachricht(u: Umgebung) -> None:
    u.senden()
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fertig", text="")
    hintergrund = RundenBezug(bezug.runde_id, None)
    with u.fabrik.begin() as session:
        aenderung_merken(session, hintergrund, course_id="c1", art="fassung", task_id="t1", fassung=1)
    assert u.zeilen(GespraechAenderung) == 1
    u.store.leeren("c1")

    with u.fabrik.begin() as session:
        aenderung_merken(session, hintergrund, course_id="c1", art="fassung", task_id="t1", fassung=2)
        ausformuliert_schreiben(session, course_id="c1", task_id="t1", fassung=2, fehler=None)

    assert u.zeilen(GespraechAenderung) == 0
    assert [n["fassung"] for n in u.nachrichten("ausformuliert")] == [2]


def test_merken_ohne_marke_sperrt_erst_den_kurs(u: Umgebung) -> None:
    u.senden()
    _, bezug = u.holen()
    befehle: list[str] = []
    event.listen(
        u.engine, "before_cursor_execute", lambda c, cur, stmt, *rest: befehle.append(stmt)
    )

    def tabellen(marke: str | None) -> list[str]:
        befehle.clear()
        with u.fabrik.begin() as session:
            aenderung_merken(session, RundenBezug(bezug.runde_id, marke), course_id="c1", art="titel")
        return [b.split("FROM ")[1].split()[0] for b in befehle if b.startswith("SELECT")]

    assert tabellen(None) == ["learning_werkstatt_kurse", "learning_gespraech_runden"]
    assert tabellen(bezug.marke) == ["learning_gespraech_runden"]


# what the page reads


def test_lauf_version_aendert_sich_nicht_beim_zwischenstand(u: Umgebung) -> None:
    gesehen: list[str] = []

    def neu() -> bool:
        version = u.store.lauf("c1")["version"]
        assert version == u.store.verlauf("c1")["version"]
        gesehen.append(version)
        return version not in gesehen[:-1]

    assert neu()
    gesendet = u.senden()
    assert neu()
    _, bezug = u.holen()
    assert neu()
    u.store.stand_melden(bezug, text="Ich", schritt="Liest")
    u.store.arbeiter_melden("bereit", None)
    u.senden("nur im anderen Kurs", "c2")
    assert not neu()
    with u.fabrik.begin() as session:
        aenderung_merken(session, bezug, course_id="c1", art="reihenfolge")
    assert neu()
    u.store.auswahl_setzen(bezug, task_id="t1", treffer=TREFFER)
    assert neu()
    u.store.abschliessen(bezug, state="fehler", text="", fehler="modell_fehler")
    assert neu()
    wieder = u.store.nochmal("c1", gesendet["id"], person_ref=PERSON)
    assert neu()
    u.store.stoppen("c1", wieder["id"])
    assert neu()
    u.store.leeren("c1")
    u.senden()
    assert neu()


def test_pc_aus_nach_45_s(u: Umgebung) -> None:
    aus = {"zustand": "pc_aus", "weiter_ab": None}
    assert u.store.lauf("c1")["agent"] == aus
    u.store.arbeiter_melden("bereit", None)
    u.senden()
    _, bezug = u.holen()
    u.uhr.vor(seconds=44)
    assert u.store.lauf("c1")["agent"] == {"zustand": "bereit", "weiter_ab": None}
    u.store.stand_melden(bezug, text="", schritt=None)
    u.uhr.vor(seconds=44)
    assert u.store.lauf("c1")["agent"]["zustand"] == "bereit"
    u.uhr.vor(seconds=1)
    assert u.store.verlauf("c1")["agent"] == aus


def test_weiter_ab_behaelt_den_zeitpunkt(u: Umgebung) -> None:
    mitternacht = datetime(2026, 12, 30, 0, 0, tzinfo=timezone(timedelta(hours=1)))
    u.store.arbeiter_melden("bereit", None)
    u.store.arbeiter_melden("tagesmenge", mitternacht)
    u.senden()
    _, bezug = u.holen()
    u.store.abschliessen(bezug, state="fehler", text="", fehler="tagesmenge", weiter_ab=mitternacht)
    agent = u.store.lauf("c1")["agent"]
    assert agent == {"zustand": "tagesmenge", "weiter_ab": "2026-12-29T23:00:00+00:00"}
    assert u.nachrichten("mensch")[0]["runde"]["weiter_ab"] == "2026-12-29T23:00:00+00:00"


def test_lauf_nennt_die_laufende_sonst_die_aelteste_wartende(u: Umgebung) -> None:
    assert u.store.lauf("c1")["runde"] is None
    erste = u.senden("eins")
    zweite = u.senden("zwei")
    assert u.store.lauf("c1")["runde"] == {
        "id": erste["id"], "state": "wartet", "text": "", "schritt": None, "stopp": False,
        "wartende": 2,
    }
    u.store.stoppen("c1", erste["id"])
    _, bezug = u.holen()
    u.senden("drei")
    u.store.stand_melden(bezug, text="Ich sehe", schritt="Liest den Kurs")
    lauf = u.store.lauf("c1")
    assert set(lauf) == {"agent", "runde", "version"}
    assert lauf["runde"] == {
        "id": zweite["id"], "state": "laeuft", "text": "Ich sehe", "schritt": "Liest den Kurs",
        "stopp": False, "wartende": 1,
    }


def test_verlauf_hat_die_form_des_vertrags(u: Umgebung) -> None:
    bild = {"image": "/lernsequenz-medien/bild-1.png", "width": 10, "height": 20, "titel": "Skizze"}
    gesendet = u.senden("Hallo", nachricht_id="n1", task_id="t1", bilder=[bild])
    _, bezug = u.holen()
    with u.fabrik.begin() as session:
        aenderung_merken(session, bezug, course_id="c1", art="fassung", task_id="t1", fassung=4)
        aenderung_merken(session, bezug, course_id="c1", art="titel")
    u.store.auswahl_setzen(bezug, task_id="t1", treffer=TREFFER[:1])
    u.store.abschliessen(bezug, state="fertig", text="Fertig.")
    with u.fabrik.begin() as session:
        ausformuliert_schreiben(session, course_id="c1", task_id="t2", fassung=None, fehler="konflikt")

    verlauf = u.store.verlauf("c1")

    assert set(verlauf) == {"agent", "runde", "version", "aeltere", "nachrichten"}
    assert verlauf["aeltere"] is False
    for nachricht in verlauf["nachrichten"]:
        assert datetime.fromisoformat(nachricht.pop("created_at")).tzinfo is not None
        if nachricht["art"] != "mensch":
            assert len(nachricht.pop("id")) == 36
    assert verlauf["nachrichten"] == [
        {
            "id": "n1", "art": "mensch", "text": "Hallo", "task_id": "t1",
            "bilder": [{"image": bild["image"], "titel": "Skizze"}],
            "runde": {
                "id": gesendet["id"], "state": "fertig", "fehler": None, "weiter_ab": None,
                "aenderungen": [
                    {"art": "fassung", "task_id": "t1", "fassung": 4},
                    {"art": "titel", "task_id": None, "fassung": None},
                ],
            },
        },
        {
            "art": "bildauswahl", "task_id": "t1", "gewaehlt": None,
            "treffer": [{k: v for k, v in TREFFER[0].items() if k != "datei"}],
        },
        {"art": "agent", "text": "Fertig."},
        {"art": "ausformuliert", "task_id": "t2", "fassung": None, "fehler": "konflikt"},
    ]


def test_verlauf_zeigt_die_neuesten_aelteste_zuerst(u: Umgebung) -> None:
    for nummer in range(4):
        u.store.stoppen("c1", u.senden(f"n{nummer}")["id"])
    verlauf = u.store.verlauf("c1", anzahl=3)
    assert [n["text"] for n in verlauf["nachrichten"]] == ["n1", "n2", "n3"]
    assert verlauf["aeltere"] is True
    assert u.store.verlauf("c1", anzahl=4)["aeltere"] is False


def test_hoechstens_vier_abfragen(u: Umgebung) -> None:
    for nummer in range(50):
        u.senden(f"n{nummer}")
        _, bezug = u.holen()
        with u.fabrik.begin() as session:
            aenderung_merken(session, bezug, course_id="c1", art="titel")
        u.store.abschliessen(bezug, state="fertig", text="ok")
    befehle: list[str] = []
    event.listen(
        u.engine, "before_cursor_execute", lambda c, cur, stmt, *rest: befehle.append(stmt)
    )
    u.store.lauf("c1")
    assert len(befehle) <= 4
    befehle.clear()
    assert len(u.store.verlauf("c1")["nachrichten"]) == 100
    assert len(befehle) <= 4


def test_verlauf_ohne_personen_und_marken(u: Umgebung) -> None:
    auswahl_id = u.auswahl()
    u.store.bild_waehlen("c1", nachricht_id="w1", auswahl_id=auswahl_id, nummer=1, person_ref=PERSON)
    _, bezug = u.holen()
    u.store.stand_melden(bezug, text="Ich setze", schritt="Bild")
    text = json.dumps([u.store.verlauf("c1"), u.store.lauf("c1")])
    assert bezug.marke
    for geheim in (PERSON, bezug.marke, "person_ref", "author_ref", "marke", "datei", "File:"):
        assert geheim not in text
