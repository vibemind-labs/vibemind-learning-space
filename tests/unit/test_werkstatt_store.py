"""Werkstatt storage: every change to a task is a new numbered version (Fassung)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, sessionmaker

from spaces.learning.services.db.models import Base
from spaces.learning.services.werkstatt import store as store_modul
from spaces.learning.services.werkstatt.gespraech import GespraechStore, RundeBeendet, RundenBezug
from spaces.learning.services.werkstatt.gespraech_models import GespraechAenderung
from spaces.learning.services.werkstatt.store import (
    ReihenfolgeKonflikt,
    WerkstattKonflikt,
    WerkstattStore,
)


def _store(tmp_path: Path) -> WerkstattStore:
    engine = create_engine(f"sqlite:///{tmp_path / 'werkstatt.db'}")
    Base.metadata.create_all(engine)
    return WerkstattStore(sessionmaker(bind=engine, expire_on_commit=False))


def _kurs(s: WerkstattStore, course_id: str = "c1") -> dict:
    return s.kurs_anlegen(
        course_id, title="Terminal", audience="Einsteiger", default_kind="exercise",
        outcomes=["Befehle eingeben"], source_provenance=[{"url": "https://example.org"}],
        owner_ref="kursleitung-a",
    )


def _inhalt(text: str = "Tippe ls") -> dict:
    return {"kind": "exercise", "prompt": text}


def _fassung(s: WerkstattStore, tid: str, based_on, text: str = "x", art: str = "neu") -> dict:
    return s.fassung_anlegen(
        tid, content=_inhalt(text), based_on=based_on, author_ref="kursleitung-a",
        reason="r", art=art, findings=[],
    )


def _aufgabe(s: WerkstattStore, kapitel: str = "Installieren", summary: str = "s") -> dict:
    return s.aufgabe_anlegen("c1", chapter_title=kapitel, summary=summary)


def test_erste_fassung_hat_nummer_1_und_keine_basis(tmp_path):
    s = _store(tmp_path); _kurs(s)
    t = _aufgabe(s, summary="Befehl zur Eingabezeile")
    f = _fassung(s, t["task_id"], None)
    assert f["number"] == 1 and f["based_on"] is None


def test_basis_none_bei_vorhandener_fassung_ist_konflikt(tmp_path):
    s = _store(tmp_path); _kurs(s)
    t = _aufgabe(s)
    _fassung(s, t["task_id"], None)
    with pytest.raises(WerkstattKonflikt) as err:
        _fassung(s, t["task_id"], None)
    assert err.value.neueste["number"] == 1


def test_zweite_fassung_auf_alter_basis_ist_konflikt(tmp_path):
    s = _store(tmp_path); _kurs(s)
    t = _aufgabe(s)
    _fassung(s, t["task_id"], None)
    f2 = _fassung(s, t["task_id"], 1, "zwei")
    assert f2["number"] == 2 and f2["based_on"] == 1
    with pytest.raises(WerkstattKonflikt) as err:
        _fassung(s, t["task_id"], 1, "drei")
    assert err.value.neueste["number"] == 2
    assert len(s.fassungen(t["task_id"])) == 2


def test_task_id_bleibt_ueber_fassungen_gleich(tmp_path):
    s = _store(tmp_path); _kurs(s)
    t = _aufgabe(s)
    _fassung(s, t["task_id"], None)
    _fassung(s, t["task_id"], 1)
    fs = s.fassungen(t["task_id"])
    assert [f["number"] for f in fs] == [1, 2]
    assert {f["task_id"] for f in fs} == {t["task_id"]}
    assert s.neueste(t["task_id"])["number"] == 2


def test_neueste_ohne_fassung_ist_none_und_unbekannte_aufgabe_fehlt(tmp_path):
    s = _store(tmp_path); _kurs(s)
    t = _aufgabe(s)
    assert s.neueste(t["task_id"]) is None
    with pytest.raises(LookupError, match="aufgabe_unbekannt"):
        _fassung(s, "gibt-es-nicht", None)


def test_zurueckholen_legt_neue_fassung_mit_altem_inhalt_an(tmp_path):
    s = _store(tmp_path); _kurs(s)
    t = _aufgabe(s)
    f1 = _fassung(s, t["task_id"], None, "eins")
    _fassung(s, t["task_id"], 1, "zwei")
    befund = {"code": "address_mixed", "text": "a"}
    neu = s.zurueckholen(t["task_id"], 1, author_ref="kursleitung-a", findings=[befund])
    assert neu["number"] == 3 and neu["content"] == f1["content"] and neu["art"] == "zurueckgeholt"
    assert neu["based_on"] == 2 and neu["findings"] == [befund]


def test_zurueckholen_mit_veralteter_basis(tmp_path):
    s = _store(tmp_path); _kurs(s)
    tid = _aufgabe(s)["task_id"]
    _fassung(s, tid, None, "eins")
    _fassung(s, tid, 1, "zwei")
    s.aufgabe_loeschen(tid, author_ref="kursleitung-a")
    for basis in (1, None):
        with pytest.raises(WerkstattKonflikt) as err:
            s.zurueckholen(tid, 1, author_ref="kursleitung-a", findings=[], based_on=basis)
        assert err.value.neueste["number"] == 2
    # A refused call changes nothing: no version, and the task stays deleted.
    assert [f["number"] for f in s.fassungen(tid)] == [1, 2]
    assert s.aufgaben_alle("c1")[0]["deleted"] is True
    neu = s.zurueckholen(tid, 1, author_ref="kursleitung-a", findings=[], based_on=2)
    assert (neu["number"], neu["based_on"]) == (3, 2)


def test_geloeschte_idee_kommt_zurueck(tmp_path):
    s = _store(tmp_path); _kurs(s)
    tid = _aufgabe(s)["task_id"]
    s.aufgabe_loeschen(tid, author_ref="kursleitung-a")
    with pytest.raises(LookupError, match="fassung_unbekannt"):
        s.zurueckholen(tid, 1, author_ref="kursleitung-a", findings=[])
    assert s.zurueckholen(tid, None, author_ref="kursleitung-a", findings=[], based_on=None) is None
    assert s.aufgaben_alle("c1")[0]["deleted"] is False and s.fassungen(tid) == []


def test_zurueckholen_ohne_nummer_braucht_eine_idee(tmp_path):
    s = _store(tmp_path); _kurs(s)
    tid = _aufgabe(s)["task_id"]
    _fassung(s, tid, None)
    s.aufgabe_loeschen(tid, author_ref="kursleitung-a")
    with pytest.raises(ValueError, match="nummer_fehlt"):
        s.zurueckholen(tid, None, author_ref="kursleitung-a", findings=[])
    assert s.aufgaben_alle("c1")[0]["deleted"] is True and len(s.fassungen(tid)) == 1
    with pytest.raises(LookupError, match="aufgabe_unbekannt"):
        s.zurueckholen("gibt-es-nicht", None, author_ref="kursleitung-a", findings=[])


def test_zurueckholen_waehrend_ausformuliert_wird(tmp_path):
    s = _store(tmp_path); _kurs(s)
    tid, idee, andere = (_aufgabe(s)["task_id"] for _ in range(3))
    for t in (tid, andere):
        _fassung(s, t, None)
        _fassung(s, t, 1, "zwei")
    s.aufgabe_loeschen(idee, author_ref="kursleitung-a")
    auftraege = [s.auftrag_anlegen("c1", kind="ausformulieren", input={}, task_id=t) for t in (tid, idee)]
    s.auftrag_anlegen("c1", kind="grobentwurf", input={})
    assert s.naechster_auftrag()["id"] == auftraege[0]["id"]  # one running, one waiting
    for t, nummer in ((tid, 1), (idee, None)):
        with pytest.raises(ValueError, match="wird_gebaut"):
            s.zurueckholen(t, nummer, author_ref="kursleitung-a", findings=[])
    assert len(s.fassungen(tid)) == 2
    assert next(a for a in s.aufgaben_alle("c1") if a["task_id"] == idee)["deleted"] is True
    assert s.zurueckholen(andere, 1, author_ref="kursleitung-a", findings=[])["number"] == 3
    s.auftrag_fertig(auftraege[0]["id"], {})
    assert s.zurueckholen(tid, 1, author_ref="kursleitung-a", findings=[])["number"] == 3


def test_uebernahme_nennt_ihren_grund(tmp_path):
    s = _store(tmp_path)
    s.uebernahme_anwenden(
        "c2", title="T", audience="A", default_kind="quiz", outcomes=["x"], source_provenance=[],
        owner_ref="kursleitung-a", author_ref="kursleitung-a",
        aufgaben=[{"chapter_title": "K", "summary": "s", "content": _inhalt()}],
    )
    (aufgabe,) = s.aufgaben_alle("c2")
    assert s.neueste(aufgabe["task_id"])["reason"] == "Aus veröffentlichtem Kurs übernommen"


def test_geloeschte_aufgabe_ist_schreibgeschuetzt(tmp_path):
    s = _store(tmp_path); _kurs(s)
    t = _aufgabe(s)
    tid = t["task_id"]
    _fassung(s, tid, None)
    s.aufgabe_loeschen(tid, author_ref="kursleitung-a")
    assert tid not in [a["task_id"] for a in s.kurs("c1")["aufgaben"]]
    with pytest.raises(ValueError, match="aufgabe_geloescht"):
        _fassung(s, tid, 1)
    s.zurueckholen(tid, 1, author_ref="kursleitung-a", findings=[])
    assert tid in [a["task_id"] for a in s.kurs("c1")["aufgaben"]]


def test_kurs_listet_aufgaben_in_reihenfolge_ohne_geloeschte(tmp_path):
    s = _store(tmp_path); _kurs(s)
    a = _aufgabe(s, "K1", "a"); b = _aufgabe(s, "K1", "b"); c = _aufgabe(s, "K1", "c")
    _fassung(s, b["task_id"], None); _fassung(s, b["task_id"], 1)
    s.aufgabe_loeschen(a["task_id"], author_ref="kursleitung-a")
    aufgaben = s.kurs("c1")["aufgaben"]
    assert [x["task_id"] for x in aufgaben] == [b["task_id"], c["task_id"]]
    assert aufgaben[0]["neueste_fassung"] == 2 and aufgaben[1]["neueste_fassung"] is None


def test_aufgabe_mit_position_schiebt_nachfolger(tmp_path):
    s = _store(tmp_path); _kurs(s)
    a = _aufgabe(s, "K1", "a"); b = _aufgabe(s, "K1", "b")
    c = s.aufgabe_anlegen("c1", chapter_title="K1", summary="c", position=0)
    assert [x["task_id"] for x in s.kurs("c1")["aufgaben"]] == [c["task_id"], a["task_id"], b["task_id"]]


def test_reihenfolge_muss_alle_aufgaben_enthalten(tmp_path):
    s = _store(tmp_path); _kurs(s)
    a = _aufgabe(s, "K1", "a"); b = _aufgabe(s, "K1", "b")
    with pytest.raises(ValueError, match="reihenfolge_unvollstaendig"):
        s.reihenfolge_setzen("c1", [a["task_id"]])
    s.reihenfolge_setzen("c1", [b["task_id"], a["task_id"]])
    assert [x["task_id"] for x in s.kurs("c1")["aufgaben"]] == [b["task_id"], a["task_id"]]


def test_kurs_aendern_und_unbekannter_kurs(tmp_path):
    s = _store(tmp_path); _kurs(s)
    k = s.kurs_aendern("c1", title="Neu")
    assert k["title"] == "Neu" and k["default_kind"] == "exercise"
    with pytest.raises(LookupError):
        s.kurs("nope")


def test_kurs_quellen_setzen_ersetzt_die_provenienz(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    neu = [{"source_id": "s1", "revision": 2, "content_hash": "b" * 64}]
    s.kurs_quellen_setzen("c1", neu)
    assert s.kurs("c1")["source_provenance"] == neu
    with pytest.raises(LookupError):
        s.kurs_quellen_setzen("gibt-es-nicht", neu)


def test_kurstitel_mit_500_zeichen_passt_ins_modell(tmp_path):
    # A rough draft and a published CourseDraft both allow 500 characters of title.
    from spaces.learning.services.werkstatt.inhalt import Grobentwurf
    from spaces.learning.services.course_factory.schemas import CourseDraft
    from spaces.learning.services.werkstatt.models import WerkstattKurs

    erlaubt = max(
        Grobentwurf.model_fields["title"].metadata[-1].max_length,
        CourseDraft.model_fields["title"].metadata[-1].max_length,
    )
    assert WerkstattKurs.__table__.c.title.type.length >= erlaubt
    s = _store(tmp_path); _kurs(s)
    lang = "T" * 500
    s.grobentwurf_anwenden("c1", title=lang, default_kind="quiz", kapitel=[])
    assert s.kurs("c1")["title"] == lang


def test_migration_0014_kurstitel_fasst_500_zeichen():
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect

    pfad = Path(__file__).resolve().parents[2] / "services/db/migrations/versions/0014_werkstatt.py"
    spec = importlib.util.spec_from_file_location("migration_0014_werkstatt", pfad)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    engine = create_engine("sqlite://")
    with engine.begin() as verbindung:
        with Operations.context(MigrationContext.configure(verbindung)):
            modul.upgrade()
        spalten = {c["name"]: c["type"] for c in inspect(verbindung).get_columns("learning_werkstatt_kurse")}
    assert spalten["title"].length >= 500


def test_kurs_ohne_fach_ist_terminal(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    assert s.kurs("c1")["fach"] == "terminal"


def test_kurs_mit_fach_mathe(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.kurs_anlegen(
        "m1", title="Algebra", audience="Schueler", default_kind="quiz",
        outcomes=["Gleichungen loesen"], source_provenance=[], owner_ref="kursleitung-a",
        fach="mathe",
    )
    assert s.kurs("m1")["fach"] == "mathe"


# writing in the name of a round

PERSON = "person-geheim-1"


class Umgebung:
    """Course c1 with one task that has a version, one idea and one deleted idea; a round runs."""

    def __init__(self, tmp_path: Path) -> None:
        self.s = _store(tmp_path)
        _kurs(self.s)
        self.fabrik = self.s._sessions
        self.mit, self.idee, self.weg = (_aufgabe(self.s, "K1", n)["task_id"] for n in "abc")
        _fassung(self.s, self.mit, None, "eins")
        self.s.aufgabe_loeschen(self.weg, author_ref="kursleitung-a")
        self.gespraech = GespraechStore(self.fabrik)
        self.gespraech.nachricht_senden(
            "c1", nachricht_id="n1", person_ref=PERSON, text="Bitte", task_id=None, bilder=[]
        )
        runde = self.gespraech.holen()
        self.runde = RundenBezug(runde["id"], runde["marke"])

    def merkzeilen(self) -> list[tuple]:
        with self.fabrik() as session:
            return [
                (a.runde_id, a.course_id, a.art, a.task_id, a.fassung)
                for a in session.scalars(select(GespraechAenderung).order_by(GespraechAenderung.id))
            ]

    def sichtbar(self) -> list[str]:
        return [a["task_id"] for a in self.s.kurs("c1")["aufgaben"]]

    def zurueck(self, task_id: str, number: int | None, **angaben):
        return self.s.zurueckholen(task_id, number, author_ref=PERSON, findings=[], **angaben)

    def fassung(self, based_on: int | None, **angaben) -> dict:
        return self.s.fassung_anlegen(
            self.mit, content=_inhalt("neu"), based_on=based_on, author_ref=PERSON, reason="r",
            art="neu", findings=[], **angaben,
        )


@pytest.fixture()
def u(tmp_path: Path) -> Umgebung:
    return Umgebung(tmp_path)


# art of the change -> the write that makes it
SCHREIBARTEN = {
    "titel": lambda u, runde: u.s.kurs_aendern("c1", title="Neu", runde=runde),
    "angelegt": lambda u, runde: u.s.aufgabe_anlegen(
        "c1", chapter_title="K1", summary="d", position=0, runde=runde),
    "fassung": lambda u, runde: u.fassung(1, runde=runde),
    "geloescht": lambda u, runde: u.s.aufgabe_loeschen(
        u.mit, author_ref=PERSON, based_on=1, runde=runde),
    "zurueckgeholt": lambda u, runde: u.zurueck(u.weg, None, based_on=None, runde=runde),
    "reihenfolge": lambda u, runde: u.s.reihenfolge_setzen(
        "c1", [u.idee, u.mit], erwartet=[u.mit, u.idee], runde=runde),
}
alle_schreibarten = pytest.mark.parametrize("art", SCHREIBARTEN)


@alle_schreibarten
def test_jede_schreibart_hinterlaesst_genau_eine_merkzeile(u: Umgebung, art: str) -> None:
    vorher = u.s.kursinhalt("c1")
    ergebnis = SCHREIBARTEN[art](u, u.runde)
    task_id = {
        "fassung": u.mit, "geloescht": u.mit, "zurueckgeholt": u.weg,
        "angelegt": ergebnis["task_id"] if art == "angelegt" else None,
    }.get(art)
    fassung = 2 if art == "fassung" else None
    assert u.merkzeilen() == [(u.runde.runde_id, "c1", art, task_id, fassung)]
    assert u.s.kursinhalt("c1") != vorher


def test_zurueckgeholte_fassung_steht_als_fassung_da(u: Umgebung) -> None:
    u.fassung(1)
    assert u.zurueck(u.mit, 1, based_on=2, runde=u.runde)["number"] == 3
    assert u.merkzeilen() == [(u.runde.runde_id, "c1", "fassung", u.mit, 3)]


def test_was_nichts_aendert_steht_nicht_als_aenderung_da(u: Umgebung) -> None:
    u.s.kurs_aendern("c1", title="Terminal", runde=u.runde)
    u.s.aufgabe_loeschen(u.weg, author_ref=PERSON, based_on=None, runde=u.runde)
    u.zurueck(u.idee, None, based_on=None, runde=u.runde)
    u.s.reihenfolge_setzen("c1", [u.mit, u.idee], erwartet=[u.mit, u.idee], runde=u.runde)
    assert u.merkzeilen() == []


@alle_schreibarten
def test_nach_stoppen_schreibt_keine_mehr(u: Umgebung, art: str) -> None:
    u.gespraech.stoppen("c1", u.runde.runde_id)
    vorher = u.s.kursinhalt("c1")
    with pytest.raises(RundeBeendet):
        SCHREIBARTEN[art](u, u.runde)
    assert u.s.kursinhalt("c1") == vorher and u.merkzeilen() == []


def test_nach_stoppen_entsteht_kein_auftrag(u: Umgebung) -> None:
    u.gespraech.stoppen("c1", u.runde.runde_id)
    with pytest.raises(RundeBeendet):
        u.s.auftrag_anlegen("c1", kind="ausformulieren", task_id=u.mit, input={}, runde=u.runde)
    assert u.s.kursinhalt("c1")["auftraege"] == []


@alle_schreibarten
def test_aenderung_und_merkzeile_gibt_es_nur_zusammen(
    u: Umgebung, monkeypatch: pytest.MonkeyPatch, art: str,
) -> None:
    def kaputt(*args, **kwargs) -> None:
        raise RuntimeError("db kaputt")

    monkeypatch.setattr(store_modul, "aenderung_merken", kaputt)
    vorher = u.s.kursinhalt("c1")
    with pytest.raises(RuntimeError, match="db kaputt"):
        SCHREIBARTEN[art](u, u.runde)
    assert u.s.kursinhalt("c1") == vorher


def test_misslungenes_schreiben_hinterlaesst_keine_merkzeile(u: Umgebung) -> None:
    u.fassung(1)
    vorher = u.s.kursinhalt("c1")
    for versuch in (
        lambda: u.fassung(1, runde=u.runde),
        lambda: u.s.aufgabe_loeschen(u.mit, author_ref=PERSON, based_on=1, runde=u.runde),
        lambda: u.zurueck(u.mit, 1, based_on=1, runde=u.runde),
        lambda: u.zurueck(u.weg, None, based_on=None, erwartet_geloescht=False, runde=u.runde),
        lambda: u.s.reihenfolge_setzen(
            "c1", [u.idee, u.mit], erwartet=[u.idee, u.mit], runde=u.runde),
        lambda: u.s.reihenfolge_setzen("c1", [u.mit], runde=u.runde),
        lambda: u.s.kurs_aendern("gibt-es-nicht", title="Neu", runde=u.runde),
        lambda: u.s.aufgabe_anlegen("gibt-es-nicht", chapter_title="K", summary="x", runde=u.runde),
    ):
        with pytest.raises((WerkstattKonflikt, ReihenfolgeKonflikt, ValueError, LookupError)):
            versuch()
    assert u.s.kursinhalt("c1") == vorher and u.merkzeilen() == []


# (the locks each write takes, in order)
RUNDE, AUFGABE, KURS, AUFTRAG = (
    "learning_gespraech_runden", "learning_werkstatt_aufgaben", "learning_werkstatt_kurse",
    "learning_werkstatt_auftraege",
)
# All tasks of a course at once: only a fixed order keeps two such writes from a deadlock.
AUFGABEN = f"{AUFGABE} ORDER BY {AUFGABE}.task_id"


def _sperrt(zustand) -> str | None:
    """What a query locks: its table and, if it has one, the order of the rows."""
    if not zustand.is_select:
        return None
    befehl = " ".join(str(zustand.statement.compile(dialect=postgresql.dialect())).split())
    treffer = re.search(r"( ORDER BY .*)? FOR UPDATE$", befehl)
    return treffer and zustand.statement.get_final_froms()[0].name + (treffer[1] or "")


@pytest.fixture()
def sperren() -> Iterator[list[str]]:
    """The locks taken, in order. SQLite ignores them but runs the queries."""
    gesehen: list[str] = []

    def merken(zustand) -> None:
        if gesperrt := _sperrt(zustand):
            gesehen.append(gesperrt)

    event.listen(Session, "do_orm_execute", merken)
    yield gesehen
    event.remove(Session, "do_orm_execute", merken)


@pytest.mark.parametrize(("art", "folge"), [
    ("titel", [RUNDE, KURS]),
    ("angelegt", [RUNDE, AUFGABEN, KURS]),
    ("fassung", [RUNDE, AUFGABE]),
    ("geloescht", [RUNDE, AUFGABE]),
    ("zurueckgeholt", [RUNDE, AUFGABE]),
    ("reihenfolge", [RUNDE, AUFGABEN, KURS]),
])
def test_sperren_in_der_folge_runde_aufgabe_kurs(
    u: Umgebung, sperren: list[str], art: str, folge: list[str],
) -> None:
    SCHREIBARTEN[art](u, u.runde)
    assert sperren == folge


def test_hintergrundarbeit_und_grobentwurf_sperren_den_kurs_zuletzt(
    u: Umgebung, sperren: list[str],
) -> None:
    u.fassung(1, runde=RundenBezug(u.runde.runde_id, None))
    assert sperren == [AUFGABE, KURS]
    sperren.clear()
    u.s.grobentwurf_anwenden(
        "c1", title="T", default_kind="quiz", kapitel=[{"title": "K1", "tasks": [{"summary": "x"}]}]
    )
    assert sperren == [AUFGABEN, KURS]


def test_herkunft_sperrt_die_aufgaben_nach_ihrer_kennung(u: Umgebung, sperren: list[str]) -> None:
    """Like every other write that locks several tasks, whatever the order of the caller."""
    kennungen: list[str] = []

    def merken(zustand) -> None:
        if _sperrt(zustand):
            kennungen.extend(zustand.parameters.values())

    event.listen(Session, "do_orm_execute", merken)
    try:
        absteigend = sorted([u.mit, u.idee, u.weg], reverse=True)
        assert u.s.herkunft_setzen({t: (f"h-{t}", None) for t in absteigend}) == 3
    finally:
        event.remove(Session, "do_orm_execute", merken)
    assert sperren == [AUFGABE] * 3 and kennungen == absteigend[::-1]
    assert all(a["herkunft_key"] == f"h-{a['task_id']}" for a in u.s.aufgaben_alle("c1"))


def test_ende_eines_auftrags_sperrt_den_kurs_zuletzt(u: Umgebung, sperren: list[str]) -> None:
    auftraege = [
        u.s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={}, runde=u.runde)["id"]
        for t in (u.mit, u.idee)
    ]
    sperren.clear()
    u.s.auftrag_fehler(auftraege[0], "konflikt")
    assert sperren == [AUFTRAG, KURS]
    u.s.naechster_auftrag()
    sperren.clear()
    assert u.s.haengende_auftraege_abbrechen() == 1
    assert sperren == [f"{AUFTRAG} ORDER BY {AUFTRAG}.created_at, {AUFTRAG}.id", KURS]


def test_aufgabe_die_waehrend_des_sperrens_dazukommt(u: Umgebung, sperren: list[str]) -> None:
    """A task added between the two locks is not locked yet: both are taken anew."""
    neue: list[str] = []

    def dazwischen(zustand) -> None:
        if sperren == [RUNDE, AUFGABEN, KURS]:
            neue.append(_aufgabe(u.s, "K1", "dazwischen")["task_id"])

    event.listen(Session, "do_orm_execute", dazwischen)
    try:
        erste = u.s.aufgabe_anlegen("c1", chapter_title="K0", summary="e", position=0, runde=u.runde)
    finally:
        event.remove(Session, "do_orm_execute", dazwischen)
    # The second pair belongs to the other write.
    assert sperren == [RUNDE, *[AUFGABEN, KURS] * 2, RUNDE, AUFGABEN, KURS]
    alle = u.s.aufgaben_alle("c1")
    assert [a["position"] for a in alle] == list(range(5))
    assert alle[0]["task_id"] == erste["task_id"] and neue[0] in [a["task_id"] for a in alle]


# conflicts


def test_loeschen_mit_veralteter_basis_ist_konflikt(u: Umgebung) -> None:
    u.fassung(1)
    for basis in (1, None):
        with pytest.raises(WerkstattKonflikt) as err:
            u.s.aufgabe_loeschen(u.mit, author_ref=PERSON, based_on=basis)
        assert err.value.neueste["number"] == 2
    assert u.mit in u.sichtbar()
    u.s.aufgabe_loeschen(u.mit, author_ref=PERSON, based_on=2)
    assert u.mit not in u.sichtbar()


def test_idee_loeschen_und_zurueckholen(u: Umgebung) -> None:
    with pytest.raises(WerkstattKonflikt) as err:
        u.s.aufgabe_loeschen(u.idee, author_ref=PERSON, based_on=1)
    assert err.value.neueste == {}
    u.s.aufgabe_loeschen(u.idee, author_ref=PERSON, based_on=None)
    assert u.sichtbar() == [u.mit]
    u.zurueck(u.idee, None, based_on=None, erwartet_geloescht=True)
    assert u.sichtbar() == [u.mit, u.idee]


def test_reihenfolge_mit_veralteter_erwartung_ist_konflikt(u: Umgebung) -> None:
    gesehen = u.sichtbar()
    neu = _aufgabe(u.s, "K1", "neu")["task_id"]
    with pytest.raises(ReihenfolgeKonflikt) as err:  # also names what the caller could not know
        u.s.reihenfolge_setzen("c1", [u.idee, u.mit], erwartet=gesehen)
    assert err.value.aktuelle == [u.mit, u.idee, neu] == u.sichtbar()
    u.s.reihenfolge_setzen("c1", [neu, u.idee, u.mit], erwartet=err.value.aktuelle)
    assert u.sichtbar() == [neu, u.idee, u.mit]


def test_zurueckholen_mit_anderem_loeschstand_ist_konflikt(u: Umgebung) -> None:
    with pytest.raises(WerkstattKonflikt) as err:
        u.zurueck(u.mit, 1, based_on=1, erwartet_geloescht=True)
    assert err.value.neueste["number"] == 1
    u.s.aufgabe_loeschen(u.mit, author_ref=PERSON)
    with pytest.raises(WerkstattKonflikt) as err:
        u.zurueck(u.mit, 1, based_on=1, erwartet_geloescht=False)
    assert err.value.neueste["number"] == 1
    assert u.mit not in u.sichtbar() and len(u.s.fassungen(u.mit)) == 1
    with pytest.raises(WerkstattKonflikt) as err:
        u.zurueck(u.weg, None, erwartet_geloescht=False)
    assert err.value.neueste == {} and u.weg not in u.sichtbar()
    assert u.zurueck(u.mit, 1, based_on=1, erwartet_geloescht=True)["number"] == 2


def test_runde_wartet_auf_den_offenen_auftrag(u: Umgebung) -> None:
    offen = u.s.auftrag_anlegen(
        "c1", kind="ausformulieren", task_id=u.mit, input={}, runde=u.runde)["id"]
    with pytest.raises(ValueError, match="wird_gebaut"):
        u.fassung(1, runde=u.runde)
    with pytest.raises(ValueError, match="wird_gebaut"):
        u.s.auftrag_anlegen("c1", kind="ausformulieren", task_id=u.mit, input={}, runde=u.runde)
    # Another task is free, and without `marke` the rule does not hold: so the job itself writes.
    andere = u.s.auftrag_anlegen(
        "c1", kind="ausformulieren", task_id=u.idee, input={}, runde=u.runde)["id"]
    assert u.fassung(1, runde=RundenBezug(u.runde.runde_id, None))["number"] == 2
    assert u.fassung(2)["number"] == 3
    for auftrag_id in (offen, andere):
        u.s.auftrag_fehler(auftrag_id, "abgebrochen")
    assert u.fassung(3, runde=u.runde)["number"] == 4


def test_auftrag_nennt_runde_und_person_nur_dem_arbeiter(u: Umgebung) -> None:
    angelegt = u.s.auftrag_anlegen(
        "c1", kind="ausformulieren", task_id=u.mit, input={"based_on": 1}, runde=u.runde,
        person_ref=PERSON,
    )
    geholt = u.s.naechster_auftrag()
    assert (geholt["runde_id"], geholt["person_ref"]) == (u.runde.runde_id, PERSON)
    for auftrag in (angelegt, u.s.auftrag(angelegt["id"])):
        assert auftrag["input"] == {"based_on": 1}
        assert "runde_id" not in auftrag and "person_ref" not in auftrag
