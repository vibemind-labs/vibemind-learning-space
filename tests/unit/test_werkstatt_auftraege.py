"""Werkstatt jobs: store claim logic and the worker that runs model jobs (fake gateway)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from spaces.learning.services.course_factory.model_gateway import (
    GatewayResult,
    GatewaySchemaError,
    GatewayUnavailable,
)
from spaces.learning.services.db.models import Base
from spaces.learning.services.werkstatt.autor import AufgabeAusgabe, PrueferAusgabe
from spaces.learning.services.werkstatt.auftraege import WerkstattArbeiter
from spaces.learning.services.werkstatt.gespraech import GespraechStore, RundenBezug
from spaces.learning.services.werkstatt.gespraech_models import GespraechAenderung
from spaces.learning.services.werkstatt.inhalt import Grobentwurf, inhalt_lesen
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.tests.unit.test_werkstatt_pruefung import REFS_2, SRC, quiz

_SRC_ID = "00000000-0000-4000-8000-0000000000a1"
_PROV = [{"source_id": _SRC_ID, "revision": 1, "content_hash": "a" * 64}]


def _store(tmp_path: Path) -> WerkstattStore:
    engine = create_engine(f"sqlite:///{tmp_path / 'werkstatt.db'}")
    Base.metadata.create_all(engine)
    return WerkstattStore(sessionmaker(bind=engine, expire_on_commit=False))


def _kurs(s: WerkstattStore) -> None:
    s.kurs_anlegen(
        "c1", title="Neu", audience="Einsteiger", default_kind="quiz",
        outcomes=["Dateien pruefen"], source_provenance=_PROV, owner_ref="kursleitung-a",
    )


@dataclass
class _Katalog:
    refs: tuple[str, ...] = REFS_2
    fehler: Exception | None = None
    gesehen: list = None

    def load(self, *, course_id, provenance):
        self.gesehen = [course_id, provenance]
        if self.fehler:
            raise self.fehler
        return type("K", (), {"snapshots": SRC, "model_refs": self.refs})()


class _Fake:
    def __init__(self, *outputs: object) -> None:
        self.queue = list(outputs)
        self.closed = False

    async def generate(self, invocation, output_model):
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        assert isinstance(item, output_model)
        return GatewayResult(output=item, evidence_ref="fake://x")

    async def aclose(self) -> None:
        self.closed = True


def _arbeiter(store, fake, katalog=None) -> WerkstattArbeiter:
    return WerkstattArbeiter(store, lambda: fake, katalog or _Katalog())


def _grob() -> Grobentwurf:
    return Grobentwurf(
        schema_version="werkstatt-grobentwurf-v1", title="Dateien", audience="Einsteiger",
        default_kind="open",
        chapters=[
            {"title": "K1", "tasks": [{"summary": "A"}, {"summary": "B"}]},
            {"title": "K2", "tasks": [{"summary": "C"}]},
        ],
    )


def _aufgabe(**over) -> AufgabeAusgabe:
    return AufgabeAusgabe(schema_version="werkstatt-aufgabe-v1", aufgabe=inhalt_lesen(quiz(**over)))


def _pruefer() -> PrueferAusgabe:
    return PrueferAusgabe(schema_version="werkstatt-pruefer-v1", issues=[])


def _ausformulieren_fake() -> _Fake:
    return _Fake(_aufgabe(), _pruefer())


@pytest.mark.asyncio
async def test_grobentwurf_auftrag_legt_aufgaben_ohne_fassung_an(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    a = s.auftrag_anlegen("c1", kind="grobentwurf", input={})["id"]
    fake = _Fake(_grob())
    katalog = _Katalog()
    assert await _arbeiter(s, fake, katalog).einen_ausfuehren() is True
    auftrag = s.auftrag(a)
    assert auftrag["state"] == "fertig"
    ids = auftrag["result"]["task_ids"]
    assert len(ids) == 3
    kurs = s.kurs("c1")
    assert kurs["title"] == "Dateien" and kurs["default_kind"] == "open"
    assert [x["summary"] for x in kurs["aufgaben"]] == ["A", "B", "C"]
    assert all(s.fassungen(t) == [] for t in ids)
    assert fake.closed
    prov = katalog.gesehen[1][0]
    assert (prov.source_id, prov.revision, prov.content_hash) == (_SRC_ID, 1, "a" * 64)
    assert await _arbeiter(s, fake).einen_ausfuehren() is False


@pytest.mark.asyncio
async def test_ausformulieren_auftrag_speichert_fassung_mit_befunden(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    t = s.aufgabe_anlegen("c1", chapter_title="K", summary="Dateien pruefen")["task_id"]
    a = s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None})["id"]
    fake = _Fake(_aufgabe(), PrueferAusgabe(
        schema_version="werkstatt-pruefer-v1", issues=[{"code": "zu_lang", "text": "Zu lang."}]))
    await _arbeiter(s, fake).einen_ausfuehren()
    auftrag = s.auftrag(a)
    assert auftrag["state"] == "fertig", auftrag
    fassung = auftrag["result"]["fassung"]
    assert fassung["number"] == 1 and fassung["based_on"] is None and fassung["art"] == "neu"
    assert [f["code"] for f in fassung["findings"]] == ["pruefer_zu_lang"]
    assert s.neueste(t)["content"]["kind"] == "quiz"


@pytest.mark.asyncio
async def test_auftrag_fehler_speichert_keine_fassung(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    t = s.aufgabe_anlegen("c1", chapter_title="K", summary="x")["task_id"]
    a = s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None})["id"]
    await _arbeiter(s, _Fake(GatewayUnavailable("weg"))).einen_ausfuehren()
    assert s.auftrag(a)["state"] == "fehler" and s.fassungen(t) == []
    assert s.auftrag(a)["error"] == "modell_nicht_erreichbar"

    b = s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None})["id"]
    await _arbeiter(s, _Fake(GatewaySchemaError("muell"))).einen_ausfuehren()
    assert s.auftrag(b)["error"] == "modell_ausgabe_ungueltig" and s.fassungen(t) == []

    c = s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None})["id"]
    await _arbeiter(s, _Fake(_aufgabe()), _Katalog(fehler=ValueError("stale"))).einen_ausfuehren()
    assert s.auftrag(c)["error"] == "quellen_nicht_bereit" and s.fassungen(t) == []

    d = s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None})["id"]
    await _arbeiter(s, _Fake(RuntimeError("boom"))).einen_ausfuehren()
    assert s.auftrag(d)["error"] == "interner_fehler" and s.fassungen(t) == []


@pytest.mark.asyncio
async def test_auftrag_nutzt_aktuelle_quellrevision(tmp_path: Path) -> None:
    from spaces.learning.services.course_factory.repository import SourceProvenance

    s = _store(tmp_path)
    _kurs(s)
    t = s.aufgabe_anlegen("c1", chapter_title="K", summary="x")["task_id"]
    a = s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None})["id"]
    katalog = _Katalog()
    aufrufe: list = []

    def aktuell(course_id, source_ids):
        aufrufe.append((course_id, source_ids))
        return (SourceProvenance(source_id=_SRC_ID, revision=2, content_hash="b" * 64),)

    arbeiter = WerkstattArbeiter(s, lambda: _Fake(_aufgabe(), _pruefer()), katalog, aktuell)
    await arbeiter.einen_ausfuehren()
    assert s.auftrag(a)["state"] == "fertig", s.auftrag(a)
    assert aufrufe == [("c1", (_SRC_ID,))]
    prov = katalog.gesehen[1][0]
    assert (prov.revision, prov.content_hash) == (2, "b" * 64)
    assert s.kurs("c1")["source_provenance"] == [
        {"source_id": _SRC_ID, "revision": 2, "content_hash": "b" * 64}
    ]


@pytest.mark.asyncio
async def test_konflikt_wird_als_fehler_mit_neuester_gemeldet(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    t = s.aufgabe_anlegen("c1", chapter_title="K", summary="x")["task_id"]
    s.fassung_anlegen(
        t, content=quiz(), based_on=None, author_ref="kursleitung-a", reason="von Hand", art="neu",
        findings=[],
    )
    a = s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None})["id"]
    await _arbeiter(s, _ausformulieren_fake()).einen_ausfuehren()
    auftrag = s.auftrag(a)
    assert auftrag["state"] == "fehler" and auftrag["error"] == "konflikt"
    assert auftrag["result"]["neueste"]["number"] == 1
    assert len(s.fassungen(t)) == 1


def test_haengende_auftraege_werden_beim_start_abgebrochen(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    a = s.auftrag_anlegen("c1", kind="grobentwurf", input={})["id"]
    b = s.auftrag_anlegen("c1", kind="grobentwurf", input={})["id"]
    assert s.naechster_auftrag()["id"] == a  # now running
    _arbeiter(s, _Fake()).haengende_abbrechen()
    assert s.auftrag(a)["state"] == "fehler" and s.auftrag(a)["error"] == "abgebrochen"
    assert s.auftrag(b)["state"] == "queued"


def test_naechster_auftrag_vergibt_jeden_auftrag_nur_einmal(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    ids = [s.auftrag_anlegen("c1", kind="grobentwurf", input={})["id"] for _ in range(2)]
    erste, zweite = s.naechster_auftrag(), s.naechster_auftrag()
    assert {erste["id"], zweite["id"]} == set(ids) and erste["state"] == "running"
    assert s.naechster_auftrag() is None



@pytest.mark.asyncio
async def test_grobentwurf_fehler_laesst_kurs_unveraendert(tmp_path: Path, monkeypatch) -> None:
    from spaces.learning.services.werkstatt import store as store_modul

    s = _store(tmp_path)
    _kurs(s)
    vorher = s.aufgabe_anlegen("c1", chapter_title="Alt", summary="alt")
    echt = store_modul.WerkstattStore._aufgabe_einfuegen
    aufrufe: list[int] = []

    def kaputt(self, session, *args, **kwargs):
        aufrufe.append(1)
        if len(aufrufe) == 2:
            raise RuntimeError("db kaputt")
        return echt(self, session, *args, **kwargs)

    monkeypatch.setattr(store_modul.WerkstattStore, "_aufgabe_einfuegen", kaputt)
    a = s.auftrag_anlegen("c1", kind="grobentwurf", input={})["id"]
    await _arbeiter(s, _Fake(_grob())).einen_ausfuehren()
    assert s.auftrag(a)["state"] == "fehler" and s.auftrag(a)["error"] == "interner_fehler"
    kurs = s.kurs("c1")
    assert kurs["title"] == "Neu" and kurs["default_kind"] == "quiz"
    assert [x["task_id"] for x in kurs["aufgaben"]] == [vorher["task_id"]]


def test_kurs_fuer_modell_traegt_fach(tmp_path: Path) -> None:
    from spaces.learning.services.werkstatt.auftraege import kurs_fuer_modell

    s = _store(tmp_path)
    _kurs(s)
    assert kurs_fuer_modell(s.kurs("c1"))["fach"] == "terminal"


class _MerkenderFake(_Fake):
    def __init__(self, *outputs: object) -> None:
        super().__init__(*outputs)
        self.rollen: list[str] = []

    async def generate(self, invocation, output_model):
        self.rollen.append(invocation.role)
        self.eingaben = [*getattr(self, "eingaben", []), invocation.input_payload]
        return await super().generate(invocation, output_model)


def _mathe_kurs(s: WerkstattStore, fach: str = "mathe") -> None:
    s.kurs_anlegen(
        "c1", title="Kurvendiskussion", audience="Oberstufe", default_kind="open",
        outcomes=["Extrempunkte berechnen"], source_provenance=_PROV, owner_ref="kursleitung-a", fach=fach,
    )


async def _gesendete_art(tmp_path: Path, summary: str, *, fach: str = "mathe", kind: str | None = None) -> str:
    tmp_path.mkdir(parents=True, exist_ok=True)
    s = _store(tmp_path)
    _mathe_kurs(s, fach)
    t = s.aufgabe_anlegen("c1", chapter_title="K", summary=summary)["task_id"]
    s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None, "kind": kind})
    fake = _MerkenderFake(_aufgabe(), _pruefer())
    await _arbeiter(s, fake).einen_ausfuehren()
    return fake.eingaben[0]["kind"]


@pytest.mark.asyncio
async def test_mathe_kurzfassung_mit_art_bestimmt_die_art(tmp_path: Path) -> None:
    # The mathe plan begins every task line with its kind ("number: ..."); without an explicit
    # kind from the chat, that prefix picks it instead of the course's default kind.
    assert await _gesendete_art(tmp_path / "a", "number: Berechnen Sie die Stelle des Hochpunkts.") == "number"
    assert await _gesendete_art(tmp_path / "b", " Sketch : Skizzieren Sie den Graphen.") == "sketch"
    assert await _gesendete_art(tmp_path / "c", "number: x", kind="quiz") == "quiz"  # explicit kind wins
    assert await _gesendete_art(tmp_path / "d", "Zahl: Berechnen Sie f(2).") == "open"  # unknown prefix
    assert await _gesendete_art(tmp_path / "e", "Berechnen Sie f(2).") == "open"


@pytest.mark.asyncio
async def test_terminal_kurzfassung_bestimmt_die_art_nicht(tmp_path: Path) -> None:
    assert await _gesendete_art(tmp_path, "number: x", fach="terminal") == "open"


@pytest.mark.asyncio
async def test_mathe_kurs_laeuft_ueber_die_mathe_rollen(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.kurs_anlegen(
        "c1", title="Kurvendiskussion", audience="Oberstufe", default_kind="number",
        outcomes=["Extrempunkte berechnen"], source_provenance=_PROV, owner_ref="kursleitung-a", fach="mathe",
    )
    s.auftrag_anlegen("c1", kind="grobentwurf", input={})
    plan = _MerkenderFake(_grob())
    await _arbeiter(s, plan).einen_ausfuehren()
    assert plan.rollen == ["werkstatt_grobentwurf_mathe"]

    t = s.aufgabe_anlegen("c1", chapter_title="K", summary="x")["task_id"]
    s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None, "kind": "quiz"})
    aufgabe = _MerkenderFake(_aufgabe(), _pruefer())
    await _arbeiter(s, aufgabe).einen_ausfuehren()
    assert aufgabe.rollen == ["werkstatt_aufgabe_mathe", "werkstatt_pruefer_mathe"]


@pytest.mark.asyncio
async def test_terminal_kurs_grobentwurf_bleibt_bei_der_terminal_rolle(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    s.auftrag_anlegen("c1", kind="grobentwurf", input={})
    plan = _MerkenderFake(_grob())
    await _arbeiter(s, plan).einen_ausfuehren()
    assert plan.rollen == ["werkstatt_grobentwurf"]


def test_consulting_plan_zeile_waehlt_art() -> None:
    from spaces.learning.services.werkstatt.auftraege import _art_aus_kurzfassung

    assert _art_aus_kurzfassung({"fach": "consulting"}, "matching: Ordnen Sie ...") == "matching"
    assert _art_aus_kurzfassung({"fach": "terminal"}, "matching: Ordnen Sie ...") is None


@pytest.mark.asyncio
async def test_unbekanntes_fach_faellt_beim_grobentwurf_auf_terminal_zurueck(tmp_path: Path, monkeypatch) -> None:
    s = _store(tmp_path)
    _kurs(s)
    echt = s.kurs
    monkeypatch.setattr(s, "kurs", lambda course_id: {**echt(course_id), "fach": "unbekannt"})
    s.auftrag_anlegen("c1", kind="grobentwurf", input={})
    plan = _MerkenderFake(_grob())
    await _arbeiter(s, plan).einen_ausfuehren()
    assert plan.rollen == ["werkstatt_grobentwurf"]


# jobs of a round

PERSON = "person-geheim-1"


def _runde(s: WerkstattStore, course_id: str = "c1") -> tuple[GespraechStore, RundenBezug]:
    gespraech = GespraechStore(s._sessions)
    gespraech.nachricht_senden(
        course_id, nachricht_id=f"n-{course_id}", person_ref=PERSON, text="Bitte", task_id=None, bilder=[]
    )
    runde = gespraech.holen()
    return gespraech, RundenBezug(runde["id"], runde["marke"])


def _auftrag_der_runde(s: WerkstattStore, runde: RundenBezug, course_id: str = "c1", **eingabe) -> tuple[str, str]:
    t = s.aufgabe_anlegen(course_id, chapter_title="K", summary="x")["task_id"]
    a = s.auftrag_anlegen(
        course_id, kind="ausformulieren", task_id=t, input={"based_on": None, **eingabe}, runde=runde,
        person_ref=PERSON,
    )
    return t, a["id"]


def _gemeldet(gespraech: GespraechStore, course_id: str = "c1") -> list[tuple]:
    return [
        (n["task_id"], n["fassung"], n["fehler"])
        for n in gespraech.verlauf(course_id)["nachrichten"] if n["art"] == "ausformuliert"
    ]


@pytest.mark.asyncio
async def test_ausformuliertes_gehoert_zur_schon_fertigen_runde(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    gespraech, runde = _runde(s)
    t, a = _auftrag_der_runde(s, runde)
    gespraech.abschliessen(runde, state="fertig", text="Wird gebaut.")

    await _arbeiter(s, _ausformulieren_fake()).einen_ausfuehren()

    assert s.auftrag(a)["state"] == "fertig", s.auftrag(a)
    assert s.neueste(t)["author_ref"] == PERSON
    assert _gemeldet(gespraech) == [(t, 1, None)]
    mensch = gespraech.verlauf("c1")["nachrichten"][0]
    assert mensch["runde"]["aenderungen"] == [{"art": "fassung", "task_id": t, "fassung": 1}]


@pytest.mark.asyncio
async def test_ausformuliertes_nach_geleertem_verlauf(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    gespraech, runde = _runde(s)
    t, a = _auftrag_der_runde(s, runde)
    gespraech.abschliessen(runde, state="fertig", text="")
    gespraech.leeren("c1")

    await _arbeiter(s, _ausformulieren_fake()).einen_ausfuehren()

    assert s.auftrag(a)["state"] == "fertig" and s.neueste(t)["author_ref"] == PERSON
    assert _gemeldet(gespraech) == [(t, 1, None)]
    with s._sessions() as session:
        assert session.scalars(select(GespraechAenderung)).all() == []


@pytest.mark.asyncio
async def test_auftrag_ohne_runde_bleibt_beim_modell_und_schreibt_keine_nachricht(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    t = s.aufgabe_anlegen("c1", chapter_title="K", summary="x")["task_id"]
    s.auftrag_anlegen("c1", kind="ausformulieren", task_id=t, input={"based_on": None})
    await _arbeiter(s, _ausformulieren_fake()).einen_ausfuehren()
    assert s.neueste(t)["author_ref"] == "werkstatt-modell"
    assert GespraechStore(s._sessions).verlauf("c1")["nachrichten"] == []


@pytest.mark.asyncio
async def test_misslungenes_ausformulieren_meldet_den_fehler(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    gespraech, runde = _runde(s)
    t, _ = _auftrag_der_runde(s, runde)
    await _arbeiter(s, _Fake(GatewayUnavailable("weg"))).einen_ausfuehren()
    assert _gemeldet(gespraech) == [(t, None, "modell_nicht_erreichbar")]


@pytest.mark.asyncio
@pytest.mark.parametrize("wann", ["vor", "waehrend"])
async def test_inzwischen_geloeschte_aufgabe_ist_kein_interner_fehler(tmp_path: Path, wann: str) -> None:
    s = _store(tmp_path)
    _kurs(s)
    gespraech, runde = _runde(s)
    t, a = _auftrag_der_runde(s, runde)

    class _Loeschend(_Fake):
        async def generate(self, invocation, output_model):
            s.aufgabe_loeschen(t, author_ref=PERSON)
            return await super().generate(invocation, output_model)

    if wann == "vor":
        s.aufgabe_loeschen(t, author_ref=PERSON)
    await _arbeiter(s, _Loeschend(_aufgabe(), _pruefer())).einen_ausfuehren()

    assert s.auftrag(a)["error"] == "aufgabe_geloescht" and s.fassungen(t) == []
    assert _gemeldet(gespraech) == [(t, None, "aufgabe_geloescht")]


def test_neustart_meldet_den_abbruch_je_kurs(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    s.kurs_anlegen(
        "c2", title="Zwei", audience="A", default_kind="quiz", outcomes=["x"], source_provenance=_PROV,
        owner_ref="kursleitung-a",
    )
    erwartet = {}
    auftraege = [s.auftrag_anlegen("c1", kind="grobentwurf", input={})["id"]]  # of no round
    for course_id in ("c1", "c2"):
        gespraech, runde = _runde(s, course_id)
        t, a = _auftrag_der_runde(s, runde, course_id)
        erwartet[course_id] = [(t, None, "abgebrochen")]
        auftraege.append(a)
    for _ in auftraege:
        s.naechster_auftrag()
    wartend = _auftrag_der_runde(s, runde, "c2")[1]

    assert _arbeiter(s, _Fake()).haengende_abbrechen() == 3

    assert {c: _gemeldet(gespraech, c) for c in erwartet} == erwartet
    assert {s.auftrag(a)["error"] for a in auftraege} == {"abgebrochen"}
    assert s.auftrag(wartend)["state"] == "queued"
    assert _arbeiter(s, _Fake()).haengende_abbrechen() == 0


def test_auftrag_und_nachricht_enden_zusammen(tmp_path: Path, monkeypatch) -> None:
    from spaces.learning.services.werkstatt import store as store_modul

    s = _store(tmp_path)
    _kurs(s)
    gespraech, runde = _runde(s)
    _, a = _auftrag_der_runde(s, runde)
    s.naechster_auftrag()

    def kaputt(*args, **kwargs) -> None:
        raise RuntimeError("db kaputt")

    monkeypatch.setattr(store_modul, "ausformuliert_schreiben", kaputt)
    for ende in (
        lambda: s.auftrag_fertig(a, {"fassung": {"number": 1}}), lambda: s.auftrag_fehler(a, "konflikt"),
    ):
        with pytest.raises(RuntimeError, match="db kaputt"):
            ende()
        assert s.auftrag(a)["state"] == "running" and _gemeldet(gespraech) == []
    assert s.haengende_auftraege_abbrechen() == 0
    assert s.auftrag(a)["state"] == "running" and _gemeldet(gespraech) == []


def test_ein_kaputter_kurs_haelt_das_aufraeumen_nicht_auf(tmp_path: Path, monkeypatch, caplog) -> None:
    from spaces.learning.services.werkstatt import store as store_modul

    s = _store(tmp_path)
    auftraege = {}
    for course_id in ("c1", "c2", "c3"):
        s.kurs_anlegen(
            course_id, title="T", audience="A", default_kind="quiz", outcomes=["x"],
            source_provenance=_PROV, owner_ref="kursleitung-a",
        )
        gespraech, runde = _runde(s, course_id)
        auftraege[course_id] = _auftrag_der_runde(s, runde, course_id)[1]
        s.naechster_auftrag()
    echt = store_modul.ausformuliert_schreiben

    def kaputt(session, *, course_id, **kwargs) -> None:
        if course_id == "c2":
            raise RuntimeError(f"db kaputt: {PERSON}")
        echt(session, course_id=course_id, **kwargs)

    monkeypatch.setattr(store_modul, "ausformuliert_schreiben", kaputt)
    assert s.haengende_auftraege_abbrechen() == 2

    assert {c: s.auftrag(a)["state"] for c, a in auftraege.items()} == {
        "c1": "fehler", "c2": "running", "c3": "fehler"
    }
    [eintrag] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert (eintrag.kurs, eintrag.fehler) == ("c2", "RuntimeError")
    assert eintrag.exc_info is None and PERSON not in caplog.text


def test_beendeter_auftrag_endet_nicht_noch_einmal(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    gespraech, runde = _runde(s)
    t, a = _auftrag_der_runde(s, runde)
    s.naechster_auftrag()
    s.haengende_auftraege_abbrechen()
    beendet = s.auftrag(a)

    s.auftrag_fertig(a, {"fassung": {"number": 1}})
    s.auftrag_fehler(a, "konflikt")

    assert s.auftrag(a) == beendet and beendet["error"] == "abgebrochen"
    assert _gemeldet(gespraech) == [(t, None, "abgebrochen")]


@pytest.mark.asyncio
async def test_person_und_runde_erreichen_weder_modell_noch_auftrag(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _kurs(s)
    _, runde = _runde(s)
    t, fertig = _auftrag_der_runde(s, runde, wunsch="kürzer")
    fake = _MerkenderFake(_aufgabe(), _pruefer(), _aufgabe(), _pruefer())
    await _arbeiter(s, fake).einen_ausfuehren()
    # The second one ends in a conflict with the version of the same person.
    konflikt = s.auftrag_anlegen(
        "c1", kind="ausformulieren", task_id=t, input={"based_on": None}, runde=runde, person_ref=PERSON,
    )["id"]
    await _arbeiter(s, fake).einen_ausfuehren()

    auftraege = [s.auftrag(a) for a in (fertig, konflikt)]
    assert [a["error"] for a in auftraege] == [None, "konflikt"]
    assert auftraege[0]["result"]["fassung"]["number"] == auftraege[1]["result"]["neueste"]["number"] == 1
    assert len(fake.eingaben) == 4
    for text in (json.dumps(fake.eingaben, default=str), json.dumps(auftraege)):
        for geheim in (PERSON, runde.runde_id, runde.marke):
            assert geheim not in text
