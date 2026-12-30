"""Conversation storage under real row locks: only PostgreSQL can show these races."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import sessionmaker

from spaces.learning.deployment.migrate import RUECKWEG_REVISION, VERSION_TABLE, migrate, zurueck
from spaces.learning.services.db.models import utc_now
from spaces.learning.services.werkstatt.gespraech import GespraechStore, RundeBeendet, RundenBezug
from spaces.learning.services.werkstatt.gespraech_models import (
    GespraechAenderung,
    GespraechNachricht,
    GespraechRunde,
)
from spaces.learning.services.werkstatt.store import WerkstattKonflikt, WerkstattStore

DURCHGAENGE = 20
# A probe that gets stuck must end by itself and let go of its rows, or the next one waits for it.
GRENZEN = "-c lock_timeout=8s -c statement_timeout=10s -c idle_in_transaction_session_timeout=15s"


@pytest.fixture()
def fabrik():
    database_url = os.environ.get("TEST_LEARNING_DATABASE_URL", "").strip()
    if not database_url:
        pytest.skip("TEST_LEARNING_DATABASE_URL is required for PostgreSQL evidence")
    if not database_url.startswith("postgresql+psycopg://") or "_test" not in database_url:
        raise RuntimeError("PostgreSQL integration requires a dedicated _test database")
    migrate(database_url)
    engine = create_engine(database_url, pool_pre_ping=True, connect_args={"options": GRENZEN})
    try:
        with engine.begin() as conn:
            # `holen` looks at all courses: leftovers of an earlier run would be fetched first.
            conn.execute(text(
                "TRUNCATE learning_gespraech_nachrichten, learning_gespraech_runden, "
                "learning_gespraech_aenderungen, learning_gespraech_arbeiter"
            ))
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _kurs(fabrik) -> str:
    course_id = str(uuid4())
    WerkstattStore(fabrik).kurs_anlegen(
        course_id, title="Terminal", audience="Einsteiger", default_kind="exercise",
        outcomes=["x"], source_provenance=[], owner_ref="kursleitung-a",
    )
    return course_id


def _senden(store: GespraechStore, course_id: str, nachricht_id: str | None = None) -> dict[str, Any]:
    return store.nachricht_senden(
        course_id, nachricht_id=nachricht_id or str(uuid4()), person_ref="p", text="Bitte", task_id=None, bilder=[]
    )


def _holen(store: GespraechStore) -> RundenBezug:
    runde = store.holen()
    assert runde is not None
    return RundenBezug(runde["id"], runde["marke"])


def _zugleich(*aufrufe: Callable[[], Any]) -> list[Any]:
    """Run all calls at the same moment; an exception counts as the result of its call."""
    ergebnisse: list[Any] = [None] * len(aufrufe)
    start = threading.Barrier(len(aufrufe))

    def lauf(index: int, aufruf: Callable[[], Any]) -> None:
        try:
            start.wait(timeout=10)
            ergebnisse[index] = aufruf()
        except Exception as fehler:
            ergebnisse[index] = fehler

    faeden = [
        threading.Thread(target=lauf, args=eintrag, daemon=True) for eintrag in enumerate(aufrufe)
    ]
    for faden in faeden:
        faden.start()
    ende = time.monotonic() + 20
    for faden in faeden:
        faden.join(timeout=max(0, ende - time.monotonic()))
    assert not any(faden.is_alive() for faden in faeden), "verklemmt"
    return ergebnisse


def test_zwei_gleichzeitige_holen_ergeben_eine_laufende_runde(fabrik) -> None:
    store = GespraechStore(fabrik)
    for _ in range(DURCHGAENGE):
        course_id = _kurs(fabrik)
        _senden(store, course_id)
        _senden(store, course_id)

        geholt = [r for r in _zugleich(store.holen, store.holen) if r is not None]

        assert len(geholt) == 1 and geholt[0]["course_id"] == course_id, geholt
        with fabrik() as session:
            zustaende = session.scalars(
                select(GespraechRunde.state).where(GespraechRunde.course_id == course_id)
            ).all()
        assert sorted(zustaende) == ["laeuft", "wartet"]
        with fabrik.begin() as session:  # nothing of this course may be fetched next time
            for runde in session.scalars(
                select(GespraechRunde).where(GespraechRunde.course_id == course_id)
            ):
                runde.state = "gestoppt"


def test_zwei_verschiedene_runden_eines_kurses_verletzen_den_index(fabrik) -> None:
    store = GespraechStore(fabrik)
    course_id = _kurs(fabrik)
    _senden(store, course_id)
    bezug = _holen(store)
    store.auswahl_setzen(
        bezug, task_id="t1", treffer=[{"nummer": 1, "titel": "Skizze", "datei": "File:Skizze.png"}]
    )
    store.abschliessen(bezug, state="fertig", text="")
    auswahl = store.verlauf(course_id)["nachrichten"][-1]
    gespraech = _senden(store, course_id)
    bild = store.bild_waehlen(
        course_id, nachricht_id=str(uuid4()), auswahl_id=auswahl["id"], nummer=1, person_ref="p"
    )

    # Both have picked their own round before either claims it.
    treffpunkt = threading.Barrier(2)
    verletzt: list[str] = []
    engine = fabrik.kw["bind"]

    @event.listens_for(engine, "before_cursor_execute")
    def warten(conn, cursor, statement, parameters, context, executemany) -> None:
        if statement.startswith("UPDATE learning_gespraech_runden"):
            treffpunkt.wait(timeout=10)

    @event.listens_for(engine, "handle_error")
    def zaehlen(context) -> None:
        verletzt.append(str(context.original_exception))

    ergebnisse = _zugleich(store.holen, lambda: store.holen(nur_ohne_modell=True))

    geholt = [r for r in ergebnisse if r is not None]
    assert len(geholt) == 1 and geholt[0]["id"] in (gespraech["id"], bild["id"]), ergebnisse
    assert len(verletzt) == 1 and "uq_learning_gespraech_runden_laeuft" in verletzt[0], verletzt


def test_doppelt_gesendet_im_selben_augenblick_ist_eine_runde(fabrik) -> None:
    store = GespraechStore(fabrik)
    for _ in range(DURCHGAENGE):
        course_id, nachricht_id = _kurs(fabrik), str(uuid4())
        ergebnisse = _zugleich(*[lambda: _senden(store, course_id, nachricht_id)] * 2)
        assert all(isinstance(e, dict) for e in ergebnisse), ergebnisse
        assert ergebnisse[0]["id"] == ergebnisse[1]["id"]
        with fabrik() as session:
            for modell in (GespraechNachricht, GespraechRunde):
                assert len(session.scalars(select(modell).where(modell.course_id == course_id)).all()) == 1


def test_zwei_gleichzeitige_nachrichten_haben_eigene_nummern(fabrik) -> None:
    store = GespraechStore(fabrik)
    for _ in range(DURCHGAENGE):
        course_id = _kurs(fabrik)
        ergebnisse = _zugleich(*[lambda: _senden(store, course_id)] * 2)
        assert all(isinstance(e, dict) for e in ergebnisse), ergebnisse
        with fabrik() as session:
            nummern = session.scalars(
                select(GespraechNachricht.lfd).where(GespraechNachricht.course_id == course_id)
            ).all()
        assert sorted(nummern) == [1, 2]


def test_leeren_gegen_abschliessen_verklemmt_sich_nicht(fabrik) -> None:
    store = GespraechStore(fabrik)
    for _ in range(DURCHGAENGE):
        course_id = _kurs(fabrik)
        _senden(store, course_id)
        bezug = _holen(store)

        geleert, beendet = _zugleich(
            lambda: store.leeren(course_id),
            lambda: store.abschliessen(bezug, state="fertig", text="ok"),
        )

        assert beendet is None, beendet
        assert geleert is None or str(geleert) == "runde_offen", geleert
        arten = [n["art"] for n in store.verlauf(course_id)["nachrichten"]]
        assert arten == ([] if geleert is None else ["mensch", "agent"])


def test_aufraeumen_gegen_abschliessen_beendet_genau_einmal(fabrik) -> None:
    store = GespraechStore(fabrik)
    spaeter = GespraechStore(fabrik, uhr=lambda: utc_now() + timedelta(seconds=121))
    for _ in range(DURCHGAENGE):
        course_id = _kurs(fabrik)
        _senden(store, course_id)
        bezug = _holen(store)
        store.stand_melden(bezug, text="Bis hier", schritt=None)

        gelesen, beendet = _zugleich(
            lambda: spaeter.lauf(course_id),
            lambda: store.abschliessen(bezug, state="fertig", text="Fertig."),
        )

        assert isinstance(gelesen, dict) and gelesen["runde"] is None, gelesen
        mensch, *antworten = store.verlauf(course_id)["nachrichten"]
        ende = (mensch["runde"]["state"], [n["text"] for n in antworten])
        if beendet is None:
            assert ende == ("fertig", ["Fertig."])
        else:
            assert isinstance(beendet, RundeBeendet), beendet
            assert ende == ("abgebrochen", ["Bis hier"])


def _wartende_bildwahl(fabrik, store: GespraechStore) -> tuple[str, dict[str, Any], str]:
    """A course whose agent offered pictures and whose person chose one: (course, round, choice)."""
    course_id = _kurs(fabrik)
    _senden(store, course_id)
    bezug = _holen(store)
    store.auswahl_setzen(
        bezug, task_id="t1", treffer=[{"nummer": 1, "titel": "Skizze", "datei": "File:Skizze.png"}]
    )
    store.abschliessen(bezug, state="fertig", text="")
    auswahl = store.verlauf(course_id)["nachrichten"][-1]
    runde = store.bild_waehlen(
        course_id, nachricht_id=str(uuid4()), auswahl_id=auswahl["id"], nummer=1, person_ref="p"
    )
    return course_id, runde, auswahl["id"]


def _nicht_mehr_holen(fabrik, course_id: str) -> None:
    with fabrik.begin() as session:
        for runde in session.scalars(select(GespraechRunde).where(GespraechRunde.course_id == course_id)):
            runde.state = "gestoppt"


def test_stoppen_einer_wartenden_bildwahl_gegen_leeren(fabrik) -> None:
    store = GespraechStore(fabrik)
    for _ in range(DURCHGAENGE):
        course_id, runde, auswahl_id = _wartende_bildwahl(fabrik, store)

        gestoppt, geleert = _zugleich(
            lambda: store.stoppen(course_id, runde["id"]), lambda: store.leeren(course_id)
        )

        assert gestoppt is None, gestoppt
        assert geleert is None or str(geleert) == "runde_offen", geleert
        nachrichten = store.verlauf(course_id)["nachrichten"]
        if geleert is None:
            assert nachrichten == []
        else:
            assert [n["gewaehlt"] for n in nachrichten if n["id"] == auswahl_id] == [None]


def test_stoppen_einer_wartenden_bildwahl_gegen_nochmal(fabrik) -> None:
    store = GespraechStore(fabrik)
    for _ in range(DURCHGAENGE):
        course_id, runde, auswahl_id = _wartende_bildwahl(fabrik, store)

        gestoppt, wieder = _zugleich(
            lambda: store.stoppen(course_id, runde["id"]),
            lambda: store.nochmal(course_id, runde["id"], person_ref="p"),
        )

        assert gestoppt is None, gestoppt
        assert isinstance(wieder, dict), wieder
        with fabrik() as session:
            offen = session.scalars(
                select(GespraechRunde.id)
                .where(GespraechRunde.course_id == course_id, GespraechRunde.state == "wartet")
            ).all()
            gewaehlt = session.get_one(GespraechNachricht, auswahl_id).daten["gewaehlt"]
        # Either the repeat came first and met the round still open, or it made a new one.
        assert offen == ([] if wieder["id"] == runde["id"] else [wieder["id"]])
        assert gewaehlt == (1 if offen else None)
        _nicht_mehr_holen(fabrik, course_id)


def test_rueckweg_behaelt_kurse_und_fassungen(fabrik) -> None:
    gespraech, werkstatt = GespraechStore(fabrik), WerkstattStore(fabrik)
    course_id = _kurs(fabrik)
    task_id = _aufgabe(werkstatt, course_id)
    _senden(gespraech, course_id)
    _fassung(werkstatt, task_id, None, runde=_holen(gespraech))
    engine = fabrik.kw["bind"]
    url = os.environ["TEST_LEARNING_DATABASE_URL"].strip()

    def stand() -> tuple[str, set[str], dict[str, int]]:
        tabellen = {t for t in inspect(engine).get_table_names() if t.startswith("learning_")}
        neue = {t for t in tabellen if t.startswith("learning_gespraech_")}
        with engine.connect() as conn:
            version = conn.scalar(text(f"SELECT version_num FROM {VERSION_TABLE}"))
            zeilen = {
                t: conn.scalar(text(f"SELECT count(*) FROM {t}")) for t in tabellen - neue - {VERSION_TABLE}
            }
        return version, neue, zeilen

    vorher = stand()
    try:
        zurueck(url)
        alt = stand()
    finally:
        migrate(url)
    nachher = stand()

    assert len(vorher[1]) == 4 and vorher[2]["learning_werkstatt_fassungen"] >= 1, vorher
    assert alt == (RUECKWEG_REVISION, set(), vorher[2])
    assert nachher == vorher
    assert gespraech.verlauf(course_id)["nachrichten"] == []
    assert len(werkstatt.fassungen(task_id)) == 1
    _senden(gespraech, course_id)
    _fassung(werkstatt, task_id, 1, runde=_holen(gespraech))
    assert _aenderungen(fabrik, course_id) == [("fassung", 2)]


# writes to tasks


def _aufgabe(store: WerkstattStore, course_id: str, position: int | None = None) -> str:
    return store.aufgabe_anlegen(course_id, chapter_title="K", summary="x", position=position)["task_id"]


def _fassung(store: WerkstattStore, task_id: str, based_on: int | None, **angaben: Any) -> dict[str, Any]:
    return store.fassung_anlegen(
        task_id, content={"kind": "exercise"}, based_on=based_on, author_ref="p", reason="r", art="neu",
        findings=[], **angaben,
    )


def _aenderungen(fabrik, course_id: str) -> list[tuple[str, int | None]]:
    with fabrik() as session:
        return [
            (a.art, a.fassung) for a in session.scalars(
                select(GespraechAenderung)
                .where(GespraechAenderung.course_id == course_id).order_by(GespraechAenderung.id)
            )
        ]


def test_zwei_fassungen_auf_derselben_basis_ergeben_einen_konflikt(fabrik) -> None:
    store = WerkstattStore(fabrik)
    course_id = _kurs(fabrik)
    for _ in range(DURCHGAENGE):
        task_id = _aufgabe(store, course_id)
        for basis in (None, 1):
            ergebnisse = _zugleich(*[lambda: _fassung(store, task_id, basis)] * 2)
            [konflikt] = [e for e in ergebnisse if not isinstance(e, dict)]
            assert isinstance(konflikt, WerkstattKonflikt), konflikt
            assert konflikt.neueste["number"] == (basis or 0) + 1
        assert [f["number"] for f in store.fassungen(task_id)] == [1, 2]


def test_stoppen_gegen_schreiben(fabrik) -> None:
    store, gespraech = WerkstattStore(fabrik), GespraechStore(fabrik)
    for _ in range(DURCHGAENGE):
        course_id = _kurs(fabrik)
        task_id = _aufgabe(store, course_id)
        runde_id = _senden(gespraech, course_id)["id"]
        bezug = _holen(gespraech)

        gestoppt, geschrieben = _zugleich(
            lambda: gespraech.stoppen(course_id, runde_id),
            lambda: _fassung(store, task_id, None, runde=bezug),
        )

        assert gestoppt is None, gestoppt
        if isinstance(geschrieben, dict):
            erwartet = [("fassung", 1)]
        else:
            assert isinstance(geschrieben, RundeBeendet), geschrieben
            erwartet = []
        assert _aenderungen(fabrik, course_id) == erwartet
        assert len(store.fassungen(task_id)) == len(erwartet)
        with pytest.raises(RundeBeendet):
            _fassung(store, task_id, len(erwartet) or None, runde=bezug)


def test_hintergrundarbeit_gegen_schreiber_die_aufgaben_verschieben(fabrik) -> None:
    store, gespraech = WerkstattStore(fabrik), GespraechStore(fabrik)

    # The background work holds its task and not yet the course: time for the other to lock.
    @event.listens_for(fabrik.kw["bind"], "before_cursor_execute")
    def warten(conn, cursor, statement, parameters, context, executemany) -> None:
        if statement.startswith("INSERT INTO learning_werkstatt_fassungen"):
            time.sleep(0.3)

    for _ in range(3):
        course_id = _kurs(fabrik)
        eins, zwei = _aufgabe(store, course_id), _aufgabe(store, course_id)
        _senden(gespraech, course_id)
        bezug = _holen(gespraech)
        gespraech.abschliessen(bezug, state="fertig", text="")
        hintergrund = RundenBezug(bezug.runde_id, None)
        for nummer, verschieben in enumerate((
            lambda: store.reihenfolge_setzen(course_id, [zwei, eins], erwartet=[eins, zwei]),
            lambda: _aufgabe(store, course_id, 0),
        ), start=1):
            fassung, verschoben = _zugleich(
                lambda: _fassung(store, zwei, nummer - 1 or None, runde=hintergrund), verschieben
            )
            assert isinstance(fassung, dict), fassung
            assert not isinstance(verschoben, Exception), verschoben
        assert _aenderungen(fabrik, course_id) == [("fassung", 1), ("fassung", 2)]
        assert [a["task_id"] for a in store.aufgaben_alle(course_id)][1:] == [zwei, eins]


def test_gleichzeitig_angelegte_aufgaben_verklemmen_sich_nicht(fabrik) -> None:
    store = WerkstattStore(fabrik)
    course_id = _kurs(fabrik)
    for durchgang in range(1, DURCHGAENGE + 1):
        ergebnisse = _zugleich(*[lambda: _aufgabe(store, course_id, 0)] * 4)
        assert all(isinstance(e, str) for e in ergebnisse), ergebnisse
        positionen = [a["position"] for a in store.aufgaben_alle(course_id)]
        assert positionen == list(range(4 * durchgang))


def test_herkunft_setzen_gegen_anlegen_verklemmt_sich_nicht(fabrik) -> None:
    store = WerkstattStore(fabrik)

    # Between two tasks: time for the other write to lock some of them.
    @event.listens_for(fabrik.kw["bind"], "before_cursor_execute")
    def warten(conn, cursor, statement, parameters, context, executemany) -> None:
        if statement.startswith("UPDATE learning_werkstatt_aufgaben SET herkunft_key"):
            time.sleep(0.03)

    for _ in range(5):
        course_id = _kurs(fabrik)
        aufgaben = [_aufgabe(store, course_id) for _ in range(6)]
        zuordnung = {t: (f"h-{t}", None) for t in sorted(aufgaben, reverse=True)}

        geaendert, angelegt = _zugleich(
            lambda: store.herkunft_setzen(zuordnung), lambda: _aufgabe(store, course_id, 0)
        )

        assert geaendert == 6, geaendert
        assert isinstance(angelegt, str), angelegt
        alle = store.aufgaben_alle(course_id)
        assert [a["task_id"] for a in alle] == [angelegt, *aufgaben]
        assert all(a["herkunft_key"] == f"h-{a['task_id']}" for a in alle[1:])
