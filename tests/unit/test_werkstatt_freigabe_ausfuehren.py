"""Freigabe ausfuehren: das freigegebene Manifest wird nach LearnHouse geschrieben."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from spaces.learning.services.course_factory.learnhouse_gateway import LearnHouseGatewayError
from spaces.learning.services.werkstatt import freigabe as freigabe_modul
from spaces.learning.services.werkstatt.freigabe import (
    GUELTIG_S,
    freigabe_ausfuehren,
    freigabe_nachtragen,
    freigabe_vorbereiten,
)
from spaces.learning.services.werkstatt.models import WerkstattAufgabe, WerkstattFassung, WerkstattFreigabe
from spaces.learning.tests.unit.test_werkstatt_freigabe import (
    COURSE,
    QUELLEN,
    _aufgabe,
    _neue_fassung,
    _quiz,
    _raten,
    _store,
    _vorbereiten,
)


class FakeGateway:
    def __init__(self, fehler: bool = False) -> None:
        self.aufrufe: list[dict[str, Any]] = []
        self.fehler = fehler

    async def werkstatt_stand_schreiben(
        self, course_id: str, *, expected_revision: int, freigabe_id: str,
        kapitel: list[dict[str, Any]], entfernen: list[str] | None = None, **extra: Any,
    ) -> dict[str, Any]:
        self.aufrufe.append({
            "course_id": course_id, "expected_revision": expected_revision,
            "freigabe_id": freigabe_id, "kapitel": kapitel, "entfernen": entfernen, **extra,
        })
        if self.fehler:
            raise LearnHouseGatewayError("LearnHouse is unavailable")
        return {"revision": expected_revision + 1, "aktualisiert": 0, "neu": 2, "unveroeffentlicht": 0}


BEWERTUNG = {"titel": "Kurs abschließen", "eintraege": [
    {"key": "kursbewertung", "art": "bewertung", "titel": "Wie fanden Sie diesen Kurs?"}]}


@pytest.mark.asyncio
async def test_freigabe_endet_mit_kursbewertung(tmp_path):
    for store, kapitel in ((_mathe_store(tmp_path), "Ableiten: $f'$"), (_store(tmp_path), "Pfad lesen")):
        _aufgabe(store, _quiz("Frage?"), kapitel=kapitel)
        gw = FakeGateway()
        await freigabe_ausfuehren(store, gw, _vorbereiten(store)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
        kap = gw.aufrufe[0]["kapitel"]
        assert kap[-1] == BEWERTUNG
        assert not any("kursbewertung" in str(k) for k in kap[:-1])


@pytest.mark.asyncio
async def test_freigabe_schreibt_manifest_nach_learnhouse(tmp_path, monkeypatch):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz(), kapitel="Kapitel 1")
    t2 = _aufgabe(s, _quiz("Wie wechselt man den Ordner?", "b"), kapitel="Kapitel 1")
    inhalt_ohne_lektion = _quiz("Dritte Frage?")
    del inhalt_ohne_lektion["lektion"]
    t3 = _aufgabe(s, inhalt_ohne_lektion, kapitel="Kapitel 2")
    v = _vorbereiten(s, revision=4)
    # A version written between check and write must not leak into it: the manifest is what was approved.
    echt = freigabe_modul.befunde_je_aufgabe

    def dazwischen(*a: Any, **k: Any) -> Any:
        _neue_fassung(s, t1, _quiz("Ganz andere Frage?"))
        return echt(*a, **k)

    monkeypatch.setattr(freigabe_modul, "befunde_je_aufgabe", dazwischen)
    gw = FakeGateway()

    r = await freigabe_ausfuehren(s, gw, v["freigabe_id"], approval_ref="klick-1", learnhouse_revision=4, quellen=QUELLEN)

    assert r == {"learnhouse_revision": 5, "aktualisiert": 0, "neu": 2, "unveroeffentlicht": 0}
    (aufruf,) = gw.aufrufe
    assert aufruf["course_id"] == COURSE and aufruf["expected_revision"] == 4
    assert aufruf["freigabe_id"] == v["freigabe_id"]
    k1, k2, abschluss = aufruf["kapitel"]
    assert abschluss == BEWERTUNG
    assert k1["titel"] == "Kapitel 1" and k2["titel"] == "Kapitel 2"
    assert [(e["key"], e["art"]) for e in k1["eintraege"]] == [
        (f"werkstatt:{t1}:lektion", "lesson"), (f"werkstatt:{t1}", "task"),
        (f"werkstatt:{t2}:lektion", "lesson"), (f"werkstatt:{t2}", "task"),
    ]
    lektion, aufgabe = k1["eintraege"][0], k1["eintraege"][1]
    assert lektion["titel"] == "Dateien" and lektion["markdown"].startswith("Mit ls")
    assert lektion["claims"] == []
    assert aufgabe["prompt"] == "Welcher Befehl listet Dateien auf?"
    assert aufgabe["titel"] == aufgabe["prompt"][:120]
    assert [(e["key"], e["art"]) for e in k2["eintraege"]] == [(f"werkstatt:{t3}", "task")]
    # A course without fach is a terminal course: no formula typesetting switch (Ruling 6).
    assert "math" not in aufruf
    fertig = s.freigabe(v["freigabe_id"])
    assert fertig["zustand"] == "freigegeben" and fertig["learnhouse_revision"] == 5
    assert fertig["approval_ref"] == "klick-1" and fertig["freigegeben_at"]
    assert [e["fassung_neu"] for e in _vorbereiten(s, revision=5)["vergleich"]["textkorrektur"]] == [2]


def _mathe_store(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from spaces.learning.services.db.models import Base
    from spaces.learning.services.werkstatt.store import WerkstattStore

    engine = create_engine(f"sqlite:///{tmp_path / 'mathe.db'}")
    Base.metadata.create_all(engine)
    s = WerkstattStore(sessionmaker(bind=engine, expire_on_commit=False))
    s.kurs_anlegen(
        COURSE, title="Kurvendiskussion", audience="Oberstufe", default_kind="quiz",
        outcomes=["Extrema bestimmen"], source_provenance=[], owner_ref="kursleitung-a", fach="mathe",
    )
    return s


@pytest.mark.asyncio
async def test_mathe_kurs_schickt_formelsatz_fuer_lektionen(tmp_path):
    s = _mathe_store(tmp_path)
    _aufgabe(s, _quiz("Welchen Wert hat $f(1)$ für $f(x)=x^2$?"))
    gw = FakeGateway()

    await freigabe_ausfuehren(s, gw, _vorbereiten(s)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)

    (aufruf,) = gw.aufrufe
    assert aufruf["math"] is True
    aufgabe = aufruf["kapitel"][0]["eintraege"][1]
    # The LearnHouse activity name shows the formula text without its dollars.
    assert aufgabe["titel"] == "Welchen Wert hat f(1) für f(x)=x²?"
    assert aufgabe["prompt"] == "Welchen Wert hat $f(1)$ für $f(x)=x^2$?"


def test_aktivitaetstitel_schneidet_nie_in_einer_formel():
    from spaces.learning.services.werkstatt.freigabe import aktivitaetstitel

    lang = "Bestimmen Sie " + "x" * 100 + " zu $\\frac{x^2-1}{x-1}$ genau."
    titel = aktivitaetstitel(lang, mathe=True, ersatz="Ersatz")
    assert titel == "Bestimmen Sie " + "x" * 100 + " zu"
    assert len(aktivitaetstitel("a" * 300, mathe=True, ersatz="Ersatz")) == 120
    assert aktivitaetstitel("Mit $$x^2$$ und \\$5", mathe=True, ersatz="Ersatz") == "Mit x² und $5"
    # Terminal courses keep the plain cut, dollars included.
    terminal = "Was zeigt $env:Path an? " + "y" * 200
    assert aktivitaetstitel(terminal, mathe=False, ersatz="Ersatz") == terminal[:120]


_LANGE_FORMEL = "$" + "+".join(f"x_{{{n}}}" for n in range(60)) + "$ vereinfachen Sie bitte."


@pytest.mark.asyncio
@pytest.mark.parametrize("summary, titel", [
    ("number: Terme zusammenfassen", "Terme zusammenfassen"),
    ("open: Was ist $x^2$?", "Was ist x²?"),
    ("number:", "Terme"),  # not the start of the formula again
    ("$ $", "Aufgabe"),
])
async def test_matheaufgabe_beginnt_mit_zu_langer_formel(tmp_path, summary, titel):
    # LearnHouse refuses an activity without a name, so such a course could never be released.
    s = _mathe_store(tmp_path)
    t = s.aufgabe_anlegen(COURSE, chapter_title="Terme", summary=summary)["task_id"]
    s.fassung_anlegen(t, content=_quiz(_LANGE_FORMEL), based_on=None, author_ref="kursleitung-a",
                      reason="r", art="neu", findings=[])
    gw = FakeGateway()
    v = _vorbereiten(s)
    assert v["blockiert"] is False, v["befunde"]
    await freigabe_ausfuehren(s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    (aufgabe,) = [e for e in gw.aufrufe[0]["kapitel"][0]["eintraege"] if e["art"] == "task"]
    assert aufgabe["titel"] == titel and aufgabe["prompt"] == _LANGE_FORMEL


@pytest.mark.asyncio
async def test_mathe_kapiteltitel_ohne_latex_terminal_unveraendert(tmp_path):
    s = _mathe_store(tmp_path)
    _aufgabe(s, _quiz("Frage?"), kapitel="Ableiten: Regeln, $f'$ und $f''$ nutzen")
    gw = FakeGateway()
    await freigabe_ausfuehren(s, gw, _vorbereiten(s)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe[0]["kapitel"][0]["titel"] == "Ableiten: Regeln, f' und f'' nutzen"

    t = _store(tmp_path)
    _aufgabe(t, _quiz("Frage?"), kapitel="Pfad $env:Path lesen")
    gw2 = FakeGateway()
    await freigabe_ausfuehren(t, gw2, _vorbereiten(t)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw2.aufrufe[0]["kapitel"][0]["titel"] == "Pfad $env:Path lesen"


@pytest.mark.asyncio
async def test_leere_freigabe_schreibt_nichts(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    gw = FakeGateway()
    await freigabe_ausfuehren(s, gw, _vorbereiten(s)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    zweite = _vorbereiten(s)
    assert zweite["nichts_zu_veroeffentlichen"] is True
    with pytest.raises(ValueError, match="nichts_zu_veroeffentlichen"):
        await freigabe_ausfuehren(s, gw, zweite["freigabe_id"], approval_ref="k2", learnhouse_revision=1, quellen=QUELLEN)
    assert len(gw.aufrufe) == 1
    assert s.freigabe(zweite["freigabe_id"])["zustand"] == "angefordert"


@pytest.mark.asyncio
async def test_veraltete_learnhouse_revision_bricht_ab(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s, revision=3)
    gw = FakeGateway()
    # Two steps ahead: someone else changed the course (one step ahead may be our own lost write).
    with pytest.raises(ValueError, match="learnhouse_stand_veraltet"):
        await freigabe_ausfuehren(s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=5, quellen=QUELLEN)
    assert gw.aufrufe == []
    assert s.freigabe(v["freigabe_id"])["zustand"] == "angefordert"


class _VerloreneAntwort:
    """LearnHouse as the fork behaves: it commits, then the answer is lost once; a repeat with
    the same freigabe_id returns the stored result, another body is refused. `danach` runs
    between commit and answer; `fehler` refuses everything."""

    def __init__(
        self, revision: int, *, verlieren: bool = True, danach: Callable[[], Any] | None = None
    ) -> None:
        self.revision = revision
        self.erledigt: dict[str, tuple[Any, dict[str, Any]]] = {}
        self.aufrufe: list[dict[str, Any]] = []
        self.verlieren = verlieren
        self.danach = danach
        self.fehler: LearnHouseGatewayError | None = None

    async def werkstatt_stand_schreiben(self, course_id, **koerper):
        self.aufrufe.append(koerper)
        if self.fehler is not None:
            raise self.fehler
        if koerper["freigabe_id"] in self.erledigt:
            gespeichert, ergebnis = self.erledigt[koerper["freigabe_id"]]
            if gespeichert != koerper:
                raise LearnHouseGatewayError("rejected with 409", status=409, code="freigabe_id_reused")
            return ergebnis
        if koerper["expected_revision"] != self.revision:
            raise LearnHouseGatewayError("rejected with 409", status=409, code="revision_conflict")
        self.revision += 1
        ergebnis = {"revision": self.revision, "aktualisiert": 1, "neu": 0, "unveroeffentlicht": 0}
        self.erledigt[koerper["freigabe_id"]] = (koerper, ergebnis)
        danach, self.danach = self.danach, None
        if danach is not None:
            await danach()
        if self.verlieren:
            self.verlieren = False
            raise LearnHouseGatewayError("LearnHouse is unavailable")
        return ergebnis


@pytest.mark.asyncio
async def test_wiederaufnahme_nach_verlorener_antwort(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s, revision=4)
    lh = _VerloreneAntwort(revision=4)
    with pytest.raises(LearnHouseGatewayError):
        await freigabe_ausfuehren(s, lh, v["freigabe_id"], approval_ref="k1", learnhouse_revision=4, quellen=QUELLEN)
    assert s.freigabe(v["freigabe_id"])["zustand"] == "angefordert" and lh.revision == 5
    # LearnHouse already stands at vorher + 1: the same write again picks up the stored result.
    r = await freigabe_ausfuehren(s, lh, v["freigabe_id"], approval_ref="k2", learnhouse_revision=5, quellen=QUELLEN)
    assert r["learnhouse_revision"] == 5 and r["aktualisiert"] == 1
    assert [a["expected_revision"] for a in lh.aufrufe] == [4, 4]
    assert {a["freigabe_id"] for a in lh.aufrufe} == {v["freigabe_id"]}
    fertig = s.freigabe(v["freigabe_id"])
    assert fertig["zustand"] == "freigegeben" and fertig["learnhouse_revision"] == 5
    assert lh.revision == 5  # nothing was written twice


@pytest.mark.asyncio
async def test_fremde_aenderung_um_eins_bleibt_stand_veraltet(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s, revision=4)
    lh = _VerloreneAntwort(revision=5)  # someone else moved the course one step
    with pytest.raises(ValueError, match="learnhouse_stand_veraltet"):
        await freigabe_ausfuehren(s, lh, v["freigabe_id"], approval_ref="k", learnhouse_revision=5, quellen=QUELLEN)
    assert s.freigabe(v["freigabe_id"])["zustand"] == "angefordert"


@pytest.mark.asyncio
async def test_freigabe_schickt_offline_schluessel_als_entfernen(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    _aufgabe(s, _quiz("Zweite Frage?"))
    gw = FakeGateway()
    await freigabe_ausfuehren(s, gw, _vorbereiten(s)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe[0]["entfernen"] == []
    s.aufgabe_loeschen(t1, author_ref="kursleitung-a")
    zweite = _vorbereiten(s, revision=2)
    await freigabe_ausfuehren(s, gw, zweite["freigabe_id"], approval_ref="k2", learnhouse_revision=2, quellen=QUELLEN)
    assert gw.aufrufe[1]["entfernen"] == [f"werkstatt:{t1}:lektion", f"werkstatt:{t1}"]


@pytest.mark.asyncio
async def test_gateway_fehler_laesst_freigabe_offen(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    with pytest.raises(LearnHouseGatewayError):
        await freigabe_ausfuehren(s, FakeGateway(fehler=True), v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    offen = s.freigabe(v["freigabe_id"])
    assert offen["zustand"] == "angefordert" and offen["learnhouse_revision"] is None


@pytest.mark.asyncio
async def test_freigegeben_ist_endgueltig(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    gw = FakeGateway()
    await freigabe_ausfuehren(s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    with pytest.raises(ValueError, match="freigabe_nicht_offen"):
        await freigabe_ausfuehren(s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=2, quellen=QUELLEN)
    assert len(gw.aufrufe) == 1


@pytest.mark.asyncio
async def test_blockierte_freigabe_wird_nicht_geschrieben(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, None)  # a task without any content blocks the release
    v = _vorbereiten(s)
    assert v["blockiert"] is True
    gw = FakeGateway()
    with pytest.raises(ValueError, match="freigabe_blockiert"):
        await freigabe_ausfuehren(s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe == []


class _KonfliktGateway:
    def __init__(self, status: int, code: str | None) -> None:
        self.status, self.code = status, code

    async def werkstatt_stand_schreiben(self, course_id, **_kw):
        raise LearnHouseGatewayError(
            f"LearnHouse request was rejected with {self.status}", status=self.status, code=self.code
        )


@pytest.mark.asyncio
async def test_learnhouse_revisionskonflikt_wird_stand_veraltet(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    with pytest.raises(ValueError, match="learnhouse_stand_veraltet"):
        await freigabe_ausfuehren(
            s, _KonfliktGateway(409, "revision_conflict"), v["freigabe_id"],
            approval_ref="k", learnhouse_revision=1, quellen=QUELLEN,
        )
    assert s.freigabe(v["freigabe_id"])["zustand"] == "angefordert"


@pytest.mark.asyncio
async def test_wiederverwendete_freigabe_id_wird_gemeldet(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    with pytest.raises(ValueError, match="freigabe_id_reused"):
        await freigabe_ausfuehren(
            s, _KonfliktGateway(409, "freigabe_id_reused"), v["freigabe_id"],
            approval_ref="k", learnhouse_revision=1, quellen=QUELLEN,
        )
    assert s.freigabe(v["freigabe_id"])["zustand"] == "angefordert"
    with pytest.raises(LearnHouseGatewayError):
        await freigabe_ausfuehren(
            s, _KonfliktGateway(500, None), v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN
        )


@pytest.mark.asyncio
async def test_fehlende_manifest_fassung_wird_gemeldet(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    with s._sessions.begin() as session:
        from spaces.learning.services.werkstatt.models import WerkstattFreigabe
        row = session.get(WerkstattFreigabe, v["freigabe_id"])
        row.manifest = [dict(row.manifest[0], fassung=99)]
    with pytest.raises(ValueError, match="manifest_fassung_fehlt"):
        await freigabe_ausfuehren(s, FakeGateway(), v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)


@pytest.mark.asyncio
async def test_neu_ausliefern_schreibt_unveraenderten_stand(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    gw = FakeGateway()
    await freigabe_ausfuehren(s, gw, _vorbereiten(s)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    neu = freigabe_vorbereiten(
        s, COURSE, autor="kursleitung-a", learnhouse_revision=2, neu_ausliefern=True, quellen=QUELLEN
    )
    r = await freigabe_ausfuehren(s, gw, neu["freigabe_id"], approval_ref="k2", learnhouse_revision=2, quellen=QUELLEN)
    assert r["learnhouse_revision"] == 3 and len(gw.aufrufe) == 2
    assert gw.aufrufe[1]["kapitel"] and gw.aufrufe[1]["expected_revision"] == 2
    assert s.freigabe(neu["freigabe_id"])["zustand"] == "freigegeben"


@pytest.mark.asyncio
async def test_neu_ausliefern_blockiert_weiter_bei_befund(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    gw = FakeGateway()
    await freigabe_ausfuehren(s, gw, _vorbereiten(s)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    neu = freigabe_vorbereiten(
        s, COURSE, autor="kursleitung-a", learnhouse_revision=2, neu_ausliefern=True, quellen=QUELLEN
    )
    with s._sessions.begin() as session:
        from sqlalchemy import update
        from spaces.learning.services.werkstatt.models import WerkstattFreigabe
        session.execute(update(WerkstattFreigabe).where(WerkstattFreigabe.id == neu["freigabe_id"]).values(
            befunde=[{"code": "x", "task_id": None, "blockierend": True, "text": "t"}]))
    with pytest.raises(ValueError, match="freigabe_blockiert"):
        await freigabe_ausfuehren(s, gw, neu["freigabe_id"], approval_ref="k2", learnhouse_revision=2, quellen=QUELLEN)
    assert len(gw.aufrufe) == 1


def test_lektionstitel_wird_im_mathe_kurs_zu_klartext() -> None:
    from types import SimpleNamespace

    from spaces.learning.services.werkstatt.freigabe import _kapitel_aus_manifest
    from spaces.learning.tests.unit.test_werkstatt_pruefung import lektion, quiz

    store = SimpleNamespace(fassungen=lambda task_id: [
        {"number": 1, "content": quiz(lektion=lektion(title="Die Ableitung $f'$"))}])
    manifest = [{"position": 0, "kapitel": "K", "task_id": "t", "fassung": 1,
                 "lektion_key": "l", "aufgaben_key": "a"}]
    mathe = _kapitel_aus_manifest(store, manifest, kurzfassungen={}, mathe=True)[0]["eintraege"][0]["titel"]
    terminal = _kapitel_aus_manifest(store, manifest, kurzfassungen={})[0]["eintraege"][0]["titel"]
    assert mathe == "Die Ableitung f'" and terminal == "Die Ableitung $f'$"


def _befundfrei_vorbereitet(s, monkeypatch) -> dict[str, Any]:
    """An open request prepared before the re-check existed: it carries no finding."""
    with monkeypatch.context() as m:
        m.setattr("spaces.learning.services.werkstatt.freigabe.blockierende", lambda befunde: [])
        v = _vorbereiten(s)
    assert v["blockiert"] is False
    return v


@pytest.mark.asyncio
async def test_alte_offene_freigabe_wird_nachgerechnet(tmp_path, monkeypatch):
    s = _store(tmp_path)
    _aufgabe(s, _raten())
    v = _befundfrei_vorbereitet(s, monkeypatch)
    gw = FakeGateway()
    with pytest.raises(ValueError, match="freigabe_blockiert"):
        await freigabe_ausfuehren(
            s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe == [] and s.freigabe(v["freigabe_id"])["zustand"] == "angefordert"


@pytest.mark.asyncio
async def test_neuere_fassung_mit_befund_ist_ein_neuer_stand(tmp_path):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    _neue_fassung(s, t1, _raten())
    gw = FakeGateway()
    with pytest.raises(ValueError, match="stand_veraltet"):
        await freigabe_ausfuehren(
            s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe == []


class _FachKatalog:
    """Notes the fach each projection got; `kaputt` makes the projection fail."""

    def __init__(self, kaputt: bool = False) -> None:
        self.faecher: list[str] = []
        self.revisionen: list[int] = []
        self.kaputt = kaputt

    def letzte_revision(self, course_id: str, *, unter: int) -> int | None:
        return None

    def hat_revision(self, course_id: str, revision: int) -> bool:
        return False

    def projizieren(self, *a: Any, fach: str = "terminal", **_k: Any) -> dict[str, Any]:
        if self.kaputt:
            raise RuntimeError("datenbank weg")
        self.faecher.append(fach)
        self.revisionen.append(a[1])
        return {"items": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("vorher, nachher", [("mathe", "terminal"), ("terminal", "mathe"), ("terminal", "consulting")])
async def test_fachwechsel_nach_dem_vorbereiten_wird_abgelehnt(tmp_path, vorher, nachher):
    s = _store(tmp_path)
    s.kurs_aendern(COURSE, fach=vorher)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    s.kurs_aendern(COURSE, fach=nachher)
    gw = FakeGateway()
    with pytest.raises(ValueError, match="fach_geaendert"):
        await freigabe_ausfuehren(
            s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe == [] and s.freigabe(v["freigabe_id"])["zustand"] == "angefordert"
    # Prepared again, or with the fach back as it was, it goes out.
    await freigabe_ausfuehren(
        s, gw, _vorbereiten(s)["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe[0].get("math", False) is (nachher == "mathe")


@pytest.mark.asyncio
async def test_festgehaltenes_fach_gilt_bis_zum_katalog(tmp_path):
    # LearnHouse took the release, the answer was lost, then the course got another fach.
    from spaces.learning.services.werkstatt.freigabe import katalog_nachholen

    s = _store(tmp_path)
    _aufgabe(s, _quiz("Was zeigt $env:Path an?"))
    v = _vorbereiten(s, revision=4)
    lh = _VerloreneAntwort(revision=4)
    with pytest.raises(LearnHouseGatewayError):
        await freigabe_ausfuehren(
            s, lh, v["freigabe_id"], approval_ref="k1", learnhouse_revision=4, quellen=QUELLEN)
    s.kurs_aendern(COURSE, fach="mathe")
    # The very same write, or LearnHouse would refuse it as another one with a used id.
    r = await freigabe_ausfuehren(
        s, lh, v["freigabe_id"], approval_ref="k2", learnhouse_revision=5, quellen=QUELLEN,
        katalog=_FachKatalog(kaputt=True))
    assert r["learnhouse_revision"] == 5 and r["katalog_fehler"] == "RuntimeError"
    katalog = _FachKatalog()
    katalog_nachholen(s, katalog, COURSE)
    assert katalog.faecher == ["terminal"]


@pytest.mark.asyncio
async def test_festgehaltenes_fach_im_mathe_kurs(tmp_path):
    s = _mathe_store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    s.kurs_aendern(COURSE, fach="terminal")
    gw, katalog = FakeGateway(), _FachKatalog()
    await freigabe_ausfuehren(
        s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=2, quellen=QUELLEN, katalog=katalog)
    assert gw.aufrufe[0]["math"] is True and katalog.faecher == ["mathe"]


@pytest.mark.asyncio
async def test_alte_freigabe_ohne_fach_nimmt_das_heutige(tmp_path):
    from spaces.learning.services.werkstatt.models import WerkstattFreigabe

    s = _mathe_store(tmp_path)
    _aufgabe(s, _quiz("Was gibt das aus?\n```\nprint(1)\n```"))
    v = _vorbereiten(s)
    assert v["blockiert"] is False
    with s._sessions.begin() as session:
        row = session.get(WerkstattFreigabe, v["freigabe_id"])
        row.vergleich = {k: w for k, w in row.vergleich.items() if k != "fach"}
    s.kurs_aendern(COURSE, fach="terminal")
    gw = FakeGateway()
    with pytest.raises(ValueError, match="freigabe_blockiert"):
        await freigabe_ausfuehren(
            s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe == []


@pytest.mark.asyncio
async def test_wiederholtes_freigeben_nach_verlorener_antwort_geht(tmp_path, monkeypatch):
    # LearnHouse already took this release; refusing it now would leave the two apart for good.
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s, revision=4)
    lh = _VerloreneAntwort(revision=4)
    with pytest.raises(LearnHouseGatewayError):
        await freigabe_ausfuehren(
            s, lh, v["freigabe_id"], approval_ref="k1", learnhouse_revision=4, quellen=QUELLEN)

    def nie(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("wird nicht nachgerechnet")

    monkeypatch.setattr("spaces.learning.services.werkstatt.freigabe.befunde_je_aufgabe", nie)
    r = await freigabe_ausfuehren(
        s, lh, v["freigabe_id"], approval_ref="k2", learnhouse_revision=5, quellen=None)
    assert r["learnhouse_revision"] == 5
    assert s.freigabe(v["freigabe_id"])["zustand"] == "freigegeben"


@pytest.mark.asyncio
async def test_nicht_moegliche_pruefung_ist_kein_befund_der_aufgabe(tmp_path, monkeypatch):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    _aufgabe(s, _quiz("Zweite Frage?"))
    v = _vorbereiten(s)
    gw = FakeGateway()
    nicht = [{"code": "pruefung_nicht_moeglich", "text": "n"}]
    andere = [{"code": "quiz_all_but_one", "text": "q"}]
    for je_aufgabe, code in (({"a": nicht, "b": []}, "pruefung_nicht_moeglich"),
                             ({"a": nicht, "b": andere}, "freigabe_blockiert")):
        with monkeypatch.context() as m:
            m.setattr("spaces.learning.services.werkstatt.freigabe.befunde_je_aufgabe",
                      lambda *_a, _b=je_aufgabe, **_k: _b)
            with pytest.raises(ValueError, match=code):
                await freigabe_ausfuehren(
                    s, gw, v["freigabe_id"], approval_ref="k", learnhouse_revision=1, quellen=QUELLEN)
    assert gw.aufrufe == [] and s.freigabe(v["freigabe_id"])["zustand"] == "angefordert"


# Only the state that was shown goes out, and only while the comparison is fresh.


def _zeile(s, freigabe_id: str, **werte: Any) -> None:
    with s._sessions.begin() as session:
        session.execute(update(WerkstattFreigabe).where(WerkstattFreigabe.id == freigabe_id).values(**werte))


def _anderes_kapitel(s, ids: list[str]) -> None:
    with s._sessions.begin() as session:
        session.execute(update(WerkstattAufgabe).where(WerkstattAufgabe.task_id == ids[0])
                        .values(chapter_title="Anders"))


def _zurueckgeholt(s, ids: list[str]) -> None:
    # The very same content, but nobody saw version 3.
    _neue_fassung(s, ids[0], _quiz("Zwischendurch?"))
    s.zurueckholen(ids[0], 1, author_ref="kursleitung-a", findings=[])


async def _klick(s, gw, freigabe_id: str, revision: int, ref: str = "k", **extra: Any) -> dict[str, Any]:
    return await freigabe_ausfuehren(
        s, gw, freigabe_id, approval_ref=ref, learnhouse_revision=revision, quellen=QUELLEN, **extra)


@pytest.mark.asyncio
@pytest.mark.parametrize("aendern", [
    lambda s, ids: _neue_fassung(s, ids[1], _quiz("Neu?")),
    _zurueckgeholt,
    lambda s, ids: s.aufgabe_anlegen(COURSE, chapter_title="Kapitel 1", summary="nur eine Idee"),
    lambda s, ids: s.aufgabe_loeschen(ids[0], author_ref="kursleitung-a"),
    lambda s, ids: s.reihenfolge_setzen(COURSE, ids[::-1]),
    _anderes_kapitel,
    lambda s, ids: s.kurs_aendern(COURSE, title="Anders"),
    lambda s, ids: s.kurs_aendern(COURSE, code_regeln={"pakete": "nie"}),
], ids=["fassung", "zurueckgeholt", "idee", "geloescht", "reihenfolge", "kapitel", "titel", "regel"])
async def test_geaenderter_kurs_wird_nicht_veroeffentlicht(tmp_path, aendern):
    s = _store(tmp_path)
    ids = [_aufgabe(s, _quiz()), _aufgabe(s, _quiz("Zweite Frage?"))]
    v = _vorbereiten(s)
    aendern(s, ids)
    gw = FakeGateway()
    with pytest.raises(ValueError, match="^stand_veraltet$"):
        await _klick(s, gw, v["freigabe_id"], 1)
    offen = s.freigabe(v["freigabe_id"])
    assert gw.aufrufe == [] and offen["zustand"] == "angefordert" and offen["approval_ref"] is None


@pytest.mark.asyncio
async def test_verschobene_positionen_ohne_andere_folge_gehen(tmp_path):
    s = _store(tmp_path)
    weg = _aufgabe(s, _quiz("Weg?"))
    _aufgabe(s, _quiz())
    _aufgabe(s, _quiz("Zweite Frage?"))
    s.aufgabe_loeschen(weg, author_ref="kursleitung-a")
    v = _vorbereiten(s)
    with s._sessions.begin() as session:
        session.execute(update(WerkstattAufgabe).values(position=WerkstattAufgabe.position + 5))
    await _klick(s, FakeGateway(), v["freigabe_id"], 1)


@pytest.mark.asyncio
async def test_fruehere_freigabe_ohne_titel_stand_geht(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    vergleich = s.freigabe(v["freigabe_id"])["vergleich"]
    _zeile(s, v["freigabe_id"], vergleich={k: w for k, w in vergleich.items() if k != "titel_stand"})
    s.kurs_aendern(COURSE, title="Anders")
    gw = FakeGateway()
    await _klick(s, gw, v["freigabe_id"], 1)
    assert len(gw.aufrufe) == 1 and "titel" not in gw.aufrufe[0]


def _uhr_nach(monkeypatch, s, freigabe_id: str, sekunden: float) -> None:
    angelegt = datetime.fromisoformat(s.freigabe(freigabe_id)["created_at"])
    monkeypatch.setattr(freigabe_modul, "utc_now", lambda: angelegt + timedelta(seconds=sekunden))


@pytest.mark.asyncio
async def test_vergleich_gilt_zehn_minuten(tmp_path, monkeypatch):
    assert GUELTIG_S == 600
    for sekunden, geht in ((599, True), (601, False)):
        (tmp_path / str(sekunden)).mkdir()
        s = _store(tmp_path / str(sekunden))
        _aufgabe(s, _quiz())
        v = _vorbereiten(s)
        _uhr_nach(monkeypatch, s, v["freigabe_id"], sekunden)
        gw = FakeGateway()
        if geht:
            await _klick(s, gw, v["freigabe_id"], 1)
        else:
            with pytest.raises(ValueError, match="freigabe_abgelaufen"):
                await _klick(s, gw, v["freigabe_id"], 1)
            assert s.freigabe(v["freigabe_id"])["approval_ref"] is None
        assert len(gw.aufrufe) == int(geht)


@pytest.mark.asyncio
async def test_wiederholung_geht_spaeter_und_sendet_dasselbe(tmp_path, monkeypatch):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    v = freigabe_vorbereiten(s, COURSE, autor="kursleitung-a", learnhouse_revision=4,
                             learnhouse_titel="Bisher", quellen=QUELLEN)
    lh = _VerloreneAntwort(revision=4)
    with pytest.raises(LearnHouseGatewayError):
        await _klick(s, lh, v["freigabe_id"], 4, learnhouse_titel="Bisher")
    _uhr_nach(monkeypatch, s, v["freigabe_id"], 601)
    _neue_fassung(s, t1, _quiz("Neu?"))
    s.kurs_aendern(COURSE, title="Noch anders")
    # LearnHouse has the new title by now; that does not make the repeat an outdated one.
    r = await _klick(s, lh, v["freigabe_id"], 5, learnhouse_titel="Terminal")
    assert r["learnhouse_revision"] == 5 and lh.revision == 5
    assert lh.aufrufe[0] == lh.aufrufe[1] and lh.aufrufe[0]["titel"] == "Terminal"


@pytest.mark.asyncio
@pytest.mark.parametrize("heute, geht", [("Bisher", True), (" Bisher ", True), ("Von Hand", False), (None, False)])
async def test_in_learnhouse_umbenannter_kurs_wird_nicht_ueberschrieben(tmp_path, heute, geht):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = freigabe_vorbereiten(s, COURSE, autor="kursleitung-a", learnhouse_revision=1,
                             learnhouse_titel="Bisher", quellen=QUELLEN)
    gw = FakeGateway()
    if geht:
        await _klick(s, gw, v["freigabe_id"], 1, learnhouse_titel=heute)
    else:
        with pytest.raises(ValueError, match="^stand_veraltet$"):
            await _klick(s, gw, v["freigabe_id"], 1, learnhouse_titel=heute)
        assert s.freigabe(v["freigabe_id"])["approval_ref"] is None
    assert len(gw.aufrufe) == int(geht)


@pytest.mark.asyncio
async def test_titel_geht_nur_mit_wenn_er_sich_aendert(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    gw = FakeGateway()
    await _klick(s, gw, _vorbereiten(s)["freigabe_id"], 1)
    assert "titel" not in gw.aufrufe[0]
    s.kurs_aendern(COURSE, title=" PowerShell ")
    v = freigabe_vorbereiten(s, COURSE, autor="kursleitung-a", learnhouse_revision=2,
                             learnhouse_titel="Terminal", quellen=QUELLEN)
    await _klick(s, gw, v["freigabe_id"], 2, learnhouse_titel="Terminal")
    assert gw.aufrufe[1]["titel"] == "PowerShell" and gw.aufrufe[1]["kapitel"] == gw.aufrufe[0]["kapitel"]


# A begun release: noted before the write, and recorded even if it was discarded meanwhile.


@pytest.mark.asyncio
async def test_begonnen_wird_vor_dem_schreiben_festgehalten(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    with pytest.raises(LearnHouseGatewayError):
        await _klick(s, FakeGateway(fehler=True), v["freigabe_id"], 1, ref="person-a")
    offen = s.freigabe(v["freigabe_id"])
    assert (offen["zustand"], offen["approval_ref"]) == ("angefordert", "person-a")


@pytest.mark.asyncio
async def test_vor_dem_schreiben_verworfen_schreibt_nichts(tmp_path, monkeypatch):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)

    def verwerfen(*_a: Any, **_k: Any) -> dict[str, Any]:
        s.freigabe_verwerfen(v["freigabe_id"])
        return {}

    monkeypatch.setattr(freigabe_modul, "befunde_je_aufgabe", verwerfen)
    gw = FakeGateway()
    with pytest.raises(ValueError, match="freigabe_nicht_offen"):
        await _klick(s, gw, v["freigabe_id"], 1)
    assert gw.aufrufe == [] and s.freigabe(v["freigabe_id"])["approval_ref"] is None


@pytest.mark.asyncio
async def test_waehrend_des_schreibens_verworfen_wird_festgehalten(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)

    async def neuer_vergleich() -> None:
        _vorbereiten(s)
        assert s.freigabe(v["freigabe_id"])["zustand"] == "verworfen"

    lh, katalog = _VerloreneAntwort(1, verlieren=False, danach=neuer_vergleich), _FachKatalog()
    await _klick(s, lh, v["freigabe_id"], 1, katalog=katalog)
    fertig = s.freigabe(v["freigabe_id"])
    assert (fertig["zustand"], fertig["learnhouse_revision"]) == ("freigegeben", 2)
    assert katalog.revisionen == [2]
    # Discarded from the start, it is refused as before.
    zweite = _vorbereiten(s, revision=2)
    s.freigabe_verwerfen(zweite["freigabe_id"])
    with pytest.raises(ValueError, match="freigabe_nicht_offen"):
        await _klick(s, lh, zweite["freigabe_id"], 2)


class _Folge:
    """Answers one after the other."""

    def __init__(self, *antworten: Any) -> None:
        self.antworten = list(antworten)
        self.aufrufe: list[dict[str, Any]] = []

    async def werkstatt_stand_schreiben(self, course_id, **koerper):
        self.aufrufe.append(koerper)
        antwort = self.antworten.pop(0)
        if isinstance(antwort, Exception):
            raise antwort
        return antwort


def _konflikt() -> LearnHouseGatewayError:
    return LearnHouseGatewayError("rejected with 409", status=409, code="revision_conflict")


@pytest.mark.asyncio
async def test_nach_einem_konflikt_geht_dasselbe_genau_einmal_noch(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s)
    gw = _Folge(_konflikt(), _konflikt())
    with pytest.raises(ValueError, match="learnhouse_stand_veraltet"):
        await _klick(s, gw, v["freigabe_id"], 1)
    assert len(gw.aufrufe) == 2 and s.freigabe(v["freigabe_id"])["zustand"] == "angefordert"
    # A first try at the same time won: its stored result comes back.
    gw = _Folge(_konflikt(), {"revision": 2, "aktualisiert": 3, "neu": 0, "unveroeffentlicht": 0})
    r = await _klick(s, gw, v["freigabe_id"], 1)
    assert (r["learnhouse_revision"], r["aktualisiert"]) == (2, 3)
    assert len(gw.aufrufe) == 2 and gw.aufrufe[0] == gw.aufrufe[1]
    assert s.freigabe(v["freigabe_id"])["zustand"] == "freigegeben"


# Before a new comparison: a release LearnHouse took although its answer never arrived.


async def _verloren(s, lh: _VerloreneAntwort) -> str:
    """A begun release whose answer did not arrive."""
    v = _vorbereiten(s, revision=lh.revision)
    with pytest.raises(LearnHouseGatewayError):
        await _klick(s, lh, v["freigabe_id"], lh.revision, ref="person-a")
    return v["freigabe_id"]


async def _nachtragen(s, lh, katalog: Any = None, revision: int | None = None) -> bool:
    return await freigabe_nachtragen(
        s, lh, COURSE, learnhouse_revision=lh.revision if revision is None else revision, katalog=katalog)


@pytest.mark.asyncio
@pytest.mark.parametrize("verworfen", [False, True])
@pytest.mark.parametrize("weitergezaehlt", [0, 3])
async def test_verlorene_antwort_wird_nachgetragen(tmp_path, verworfen, weitergezaehlt):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    lh, katalog = _VerloreneAntwort(4), _FachKatalog()
    alte = await _verloren(s, lh)
    _neue_fassung(s, t1, _quiz("Danach geschrieben?"))
    if verworfen:
        _vorbereiten(s, revision=4)
    lh.revision += weitergezaehlt  # something else moved the course afterwards
    stand = lh.revision
    assert await _nachtragen(s, lh, katalog) is True
    fertig = s.freigabe(alte)
    assert (fertig["zustand"], fertig["learnhouse_revision"]) == ("freigegeben", 5)
    assert fertig["approval_ref"] == "person-a" and katalog.revisionen == [5]
    assert lh.revision == stand and lh.aufrufe[0] == lh.aufrufe[-1] and len(lh.aufrufe) == 2
    # The next comparison goes against it, and nothing is left to do.
    v = _vorbereiten(s, revision=lh.revision)["vergleich"]
    assert v["neu"] == [] and [e["fassung_alt"] for e in v["textkorrektur"]] == [1]
    assert await _nachtragen(s, lh, katalog) is False and len(lh.aufrufe) == 2


@pytest.mark.asyncio
async def test_nie_angekommen_wird_nicht_nachgetragen(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    lh = _VerloreneAntwort(4)
    lh.fehler = LearnHouseGatewayError("LearnHouse is unavailable")
    alte = await _verloren(s, lh)
    lh.fehler, lh.aufrufe = None, []
    # Same revision: it cannot have arrived, and sending it now would release it.
    assert await _nachtragen(s, lh) is False and lh.aufrufe == []
    lh.revision = 5  # someone else: LearnHouse does not know it and refuses
    assert await _nachtragen(s, lh) is False
    assert lh.revision == 5 and lh.erledigt == {}
    _vorbereiten(s, revision=5)
    assert s.freigabe(alte)["zustand"] == "verworfen"


@pytest.mark.asyncio
async def test_nie_begonnene_freigaben_werden_nie_geschickt(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    _vorbereiten(s, revision=3)
    _vorbereiten(s, revision=4)
    ohne = freigabe_vorbereiten(s, COURSE, autor="kursleitung-a", learnhouse_revision=None, quellen=QUELLEN)
    _zeile(s, ohne["freigabe_id"], approval_ref="person-a")  # began without a known revision
    gw = FakeGateway()
    assert await _nachtragen(s, gw, revision=9) is False and gw.aufrufe == []


@pytest.mark.asyncio
async def test_nachtragen_fragt_die_neuesten_zuerst_und_nur_nach_der_letzten(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    ids = [_vorbereiten(s, revision=r)["freigabe_id"] for r in (2, 3, 4, 5, 6)]
    for i in ids:
        _zeile(s, i, approval_ref="person-a")
    _zeile(s, ids[1], zustand="freigegeben", learnhouse_revision=4)
    ergebnis = {"revision": 5, "aktualisiert": 0, "neu": 0, "unveroeffentlicht": 0}
    gw = _Folge(_konflikt(), _konflikt(), ergebnis)
    assert await _nachtragen(s, gw, revision=6) is True
    # 6 is not behind yet; 5 is unknown, 4 is known; 2 is older than the last one recorded.
    assert [a["freigabe_id"] for a in gw.aufrufe] == [ids[3], ids[3], ids[2]]
    # Without 4 being known, 2 is still never asked for.
    _zeile(s, ids[2], zustand="verworfen", learnhouse_revision=None)
    gw = _Folge(*[_konflikt() for _ in range(4)])
    assert await _nachtragen(s, gw, revision=6) is False and len(gw.aufrufe) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, 500, 503])
async def test_nachtragen_ohne_klare_antwort_bricht_ab(tmp_path, status):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    lh = _VerloreneAntwort(4)
    alte = await _verloren(s, lh)
    lh.fehler = LearnHouseGatewayError("x", status=status)
    with pytest.raises(LearnHouseGatewayError):
        await _nachtragen(s, lh)
    assert s.freigabe(alte)["zustand"] == "angefordert"


@pytest.mark.asyncio
@pytest.mark.parametrize("status, code", [
    (404, None), (409, "freigabe_id_reused"), (409, None), (422, None), (403, None)])
async def test_nachtragen_uebergeht_was_nie_gelingt(tmp_path, caplog, status, code):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    lh = _VerloreneAntwort(4)
    alte = await _verloren(s, lh)
    lh.fehler = LearnHouseGatewayError("x", status=status, code=code)
    assert await _nachtragen(s, lh) is False
    assert "werkstatt_freigabe_nicht_nachgetragen" in caplog.messages
    assert s.freigabe(alte)["zustand"] == "angefordert"


@pytest.mark.asyncio
@pytest.mark.parametrize("kaputt", ["inhalt", "fassung", "eintrag"])
async def test_nachtragen_uebergeht_ein_unlesbares_manifest(tmp_path, caplog, kaputt):
    s = _store(tmp_path)
    t1 = _aufgabe(s, _quiz())
    lh = _VerloreneAntwort(4)
    alte = await _verloren(s, lh)
    (m,) = s.freigabe(alte)["manifest"]
    if kaputt == "inhalt":
        with s._sessions.begin() as session:
            session.execute(update(WerkstattFassung).where(WerkstattFassung.task_id == t1)
                            .values(content={"kind": "gibt_es_nicht"}))
    elif kaputt == "fassung":
        _zeile(s, alte, manifest=[{**m, "fassung": 99}])
    else:
        _zeile(s, alte, manifest=[{"task_id": t1}])
    assert await _nachtragen(s, lh) is False and len(lh.aufrufe) == 1
    assert "werkstatt_freigabe_nicht_nachgetragen" in caplog.messages


@pytest.mark.asyncio
async def test_klick_und_nachtragen_halten_gleichzeitig_fest(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    v = _vorbereiten(s, revision=4)
    katalog, nachgetragen = _FachKatalog(), []

    async def anderer_aufruf() -> None:
        nachgetragen.append(await _nachtragen(s, lh, katalog))

    lh = _VerloreneAntwort(4, verlieren=False, danach=anderer_aufruf)
    r = await _klick(s, lh, v["freigabe_id"], 4, ref="person-a", katalog=katalog)
    assert nachgetragen == [True] and r["learnhouse_revision"] == 5 and "katalog_fehler" not in r
    (eintrag,) = s.freigaben(COURSE)
    assert (eintrag["zustand"], eintrag["learnhouse_revision"]) == ("freigegeben", 5)


@pytest.mark.asyncio
async def test_nachtragen_ist_auch_als_zweiter_ein_erfolg(tmp_path):
    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    lh = _VerloreneAntwort(4)
    alte = await _verloren(s, lh)

    class Dazwischen:
        async def werkstatt_stand_schreiben(self, course_id, **koerper):
            antwort = await lh.werkstatt_stand_schreiben(course_id, **koerper)
            await _klick(s, lh, alte, 5, ref="person-b")
            return antwort

    assert await _nachtragen(s, Dazwischen(), revision=5) is True
    assert s.freigabe(alte)["approval_ref"] == "person-b"  # one entry, of whoever came first


@pytest.mark.asyncio
async def test_gleichzeitig_geschriebener_katalog_ist_kein_fehler(tmp_path):
    class Gleichzeitig(_FachKatalog):
        def projizieren(self, *a: Any, **k: Any) -> dict[str, Any]:
            self.versuche = getattr(self, "versuche", 0) + 1
            if self.versuche == 1:
                raise IntegrityError("insert", {}, Exception("unique"))
            return super().projizieren(*a, **k)

    s = _store(tmp_path)
    _aufgabe(s, _quiz())
    katalog = Gleichzeitig()
    r = await _klick(s, FakeGateway(), _vorbereiten(s)["freigabe_id"], 1, katalog=katalog)
    assert r["katalog"] == {"items": 1} and "katalog_fehler" not in r and katalog.versuche == 2
