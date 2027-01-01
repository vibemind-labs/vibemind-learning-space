"""What a round of the course agent may do: only its own course, only while it runs, never as someone else."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from spaces.learning.deployment import lernsequenz_routes, runden_waechter, runtime_api, werkstatt_routes
from spaces.learning.deployment.runden_waechter import RUNDE_HEADER
from spaces.learning.deployment.vibemind_auth import SERVICE_KEY_ENV
from spaces.learning.services.ingestion.models import LearningSource, LearningSourceChunk
from spaces.learning.services.werkstatt.gespraech import GespraechStore, RundenBezug
from spaces.learning.services.werkstatt.gespraech_models import GespraechAenderung, GespraechRunde
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.tests.integration.course_factory_api_support import SERVICE_KEY, ApiHarness, headers, sha256
from spaces.learning.tests.integration.test_werkstatt_routes import _FakeLearnHouse, quiz
from spaces.learning.tests.unit.test_aufgabenbild import BILD as COMMONS_BILD
from spaces.learning.tests.unit.test_aufgabenbild import HOCHGELADEN, offen

PERSON = "person-der-runde"
FREMD = "person-von-nebenan"
WERKSTATT = "/api/v1/werkstatt"
BILD = "bild-0123456789abcdef.png"
MEDIEN = "/api/v1/lernsequenz-medien/"
PNG = b"\x89PNG\r\n\x1a\n" + b"Bildpunkte"
JPG = b"\xff\xd8\xff" + b"Bildpunkte"
_W = "spaces.learning.deployment.werkstatt_routes"
_G = "spaces.learning.deployment.gespraech_routes"
ERLAUBT = {
    *((_W, name) for name in (
        "kurs_lesen", "kurs_aendern", "aufgabe_anlegen", "ausformulieren", "aufgabe_aendern", "aufgabe_loeschen",
        "fassungen", "vorschau", "zurueckholen", "freigabe_vorschau",
    )),
    (_G, "stand"), (_G, "ende"), (_G, "auswahl"),
    ("spaces.learning.deployment.lernsequenz_routes", "upload_media"),
}


class Env:
    def __init__(self, harness: ApiHarness, client: TestClient, medien: Path) -> None:
        self.client = client
        self.medien = medien
        self.sessions = harness.session_factory
        self.store = WerkstattStore(self.sessions)
        self.gespraech = GespraechStore(self.sessions)
        self.kurs, self.anderer = harness.course_id, str(uuid4())
        for course_id in (self.kurs, self.anderer):
            self.store.kurs_anlegen(
                course_id, title="Beispielkurs", audience="Einsteiger", default_kind="quiz", outcomes=["x"],
                source_provenance=[], owner_ref=FREMD,
            )
        self.task = self.aufgabe(self.kurs, quiz())
        self.idee = self.aufgabe(self.kurs)
        self.fremde = self.aufgabe(self.anderer, quiz())
        self.bezug = self.runde(self.kurs)

    def aufgabe(self, course_id: str, *inhalte: dict[str, Any]) -> str:
        task_id = self.store.aufgabe_anlegen(course_id, chapter_title="K", summary="Dateien prüfen")["task_id"]
        for n, inhalt in enumerate(inhalte):
            self.store.fassung_anlegen(
                task_id, content=inhalt, based_on=n or None, author_ref=FREMD, reason="Grund", art="neu", findings=[],
            )
        return task_id

    def runde(self, course_id: str) -> RundenBezug:
        """A running round of the course."""
        self.gespraech.nachricht_senden(
            course_id, nachricht_id=str(uuid4()), person_ref=PERSON, text="Bitte", task_id=None, bilder=[],
        )
        geholt = self.gespraech.holen()
        assert geholt is not None and geholt["course_id"] == course_id
        return RundenBezug(geholt["id"], geholt["marke"])

    def ruf(self, method: str, pfad: str, *, kopf: str | None = "", extra: dict[str, str] | None = None,
            **angaben: Any) -> Any:
        """`kopf`: "" the running round, None no header at all, else as it is."""
        if kopf == "":
            kopf = f"{self.bezug.runde_id}:{self.bezug.marke}"
        koepfe = {**headers(), "X-Werkstatt-Author": "claw", **(extra or {})}
        if kopf is not None:
            koepfe[RUNDE_HEADER] = kopf
        return self.client.request(method, pfad, headers=koepfe, **angaben)

    def nummern(self, task_id: str) -> list[int]:
        return [f["number"] for f in self.store.fassungen(task_id)]

    def aenderungen(self) -> list[tuple[str, str | None, int | None]]:
        with self.sessions() as session:
            return [(a.art, a.task_id, a.fassung)
                    for a in session.scalars(select(GespraechAenderung).order_by(GespraechAenderung.id))]

    def abbild(self) -> list[Any]:
        """Everything a round could change."""
        kurse = [self.store.kursinhalt(c) for c in (self.kurs, self.anderer)]
        return [
            (k["title"], k["default_kind"], len(k["auftraege"]), [
                (a["task_id"], a["deleted"], a["neueste_fassung"]) for a in k["aufgaben"]
            ]) for k in kurse
        ]


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    harness = ApiHarness(tmp_path)
    monkeypatch.setenv("LEARNING_DATABASE_URL", f"sqlite:///{tmp_path / 'api.db'}")
    monkeypatch.setenv("LEARNING_ARTIFACT_ROOT", str(harness.artifact_root))
    monkeypatch.setenv(SERVICE_KEY_ENV, SERVICE_KEY)
    werkstatt_routes._runtime.cache_clear()
    yield Env(harness, TestClient(runtime_api.app, raise_server_exceptions=False),
              harness.artifact_root / "lernsequenzen" / "medien")
    werkstatt_routes._runtime.cache_clear()


def _code(antwort: Any) -> tuple[int, str]:
    return antwort.status_code, antwort.json().get("code")


def _pfad(route: APIRoute, env: Env) -> str:
    werte = {"course_id": env.kurs, "task_id": env.task, "runde_id": env.bezug.runde_id,
             "name": BILD if "medien" in route.path else "x"}
    return route.path_format.format(**{p: werte.get(p, "x") for p in route.param_convertors})


# which routes


def test_genau_die_erlaubten_wege_kommen_durch(env: Env) -> None:
    durch = set()
    for route in runtime_api.app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods:
            antwort = env.ruf(method, _pfad(route, env))
            if antwort.status_code == 403:
                assert antwort.json()["code"] == "in_runde_nicht_erlaubt", route.path
            else:
                durch.add((route.endpoint.__module__, route.endpoint.__name__))
    assert durch == ERLAUBT


def test_eine_runde_sieht_die_freigabe_nur_in_der_vorschau(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    learnhouse = _FakeLearnHouse()
    monkeypatch.setattr(werkstatt_routes, "_learnhouse", lambda: learnhouse)
    env.store.aufgabe_loeschen(env.idee, author_ref=FREMD)
    offen_ = env.ruf("POST", f"{WERKSTATT}/kurse/{env.kurs}/freigabe", kopf=None, json={}).json()["freigabe_id"]
    vorschau = env.ruf("GET", f"{WERKSTATT}/kurse/{env.kurs}/freigabe-vorschau")
    assert vorschau.status_code == 200, vorschau.text
    assert [a["task_id"] for a in vorschau.json()["aufgaben"]] == [env.task]
    assert "freigabe_id" not in vorschau.json()
    assert _code(env.ruf("GET", f"{WERKSTATT}/kurse/{env.anderer}/freigabe-vorschau")) == (404, "kurs_unbekannt")
    seite = f"/api/v1/kursseite/{env.kurs}/freigabe"
    for pfad, body in (
        (f"{WERKSTATT}/kurse/{env.kurs}/freigabe", {}),
        (f"{WERKSTATT}/freigaben/{offen_}/freigeben", {"approval_ref": "x"}),
        (seite, {}), (f"{seite}/{offen_}/freigeben", {}), (f"{seite}/uebungen", {}),
    ):
        assert _code(env.ruf("POST", pfad, json=body)) == (403, "in_runde_nicht_erlaubt"), pfad
    (zeile,) = env.store.freigaben(env.kurs)
    assert (zeile["id"], zeile["zustand"], zeile["approval_ref"]) == (offen_, "angefordert", None)
    assert learnhouse.geschrieben == []


def test_ein_neuer_weg_ist_in_einer_runde_gesperrt(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    probe = APIRouter()

    @probe.get("/probe/{course_id}")
    def kurs_lesen(course_id: str) -> dict[str, str]:  # the name alone does not open it
        return {"kurs": course_id}

    monkeypatch.setattr(runtime_api.app.router, "routes", list(runtime_api.app.router.routes))
    runtime_api.app.include_router(probe)
    assert _code(env.ruf("GET", f"/probe/{env.kurs}")) == (403, "in_runde_nicht_erlaubt")
    assert env.ruf("GET", f"/probe/{env.kurs}", kopf=None).json() == {"kurs": env.kurs}


def test_an_der_pruefung_vorbei_geht_nur_die_selbstauskunft() -> None:
    """Mounted apps, static files and plain routes do not run the dependencies of the application."""
    ohne = {getattr(r, "path", "?") for r in runtime_api.app.routes if not isinstance(r, APIRoute)}
    assert ohne == {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
    for route in runtime_api.app.routes:
        if isinstance(route, APIRoute):
            assert route.dependant.dependencies[0].call is runden_waechter.runden_pruefung, route.path


def test_head_und_options_liefern_nichts(env: Env) -> None:
    for pfad in (f"{WERKSTATT}/kurse/{env.anderer}", f"{WERKSTATT}/kurse/{env.kurs}", f"/api/v1/kursseite/{env.kurs}"):
        for method in ("HEAD", "OPTIONS"):
            antwort = env.ruf(method, pfad)
            assert antwort.status_code in (403, 405) and env.kurs not in antwort.text


def test_ohne_kopf_wird_die_datenbank_nicht_gefragt(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def verboten(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("asked the database")

    monkeypatch.setattr(GespraechStore, "laufende_runde", verboten)
    assert env.ruf("GET", f"{WERKSTATT}/kurse/{env.kurs}", kopf=None).status_code == 200


# the header


def test_ein_unlesbarer_kopf_ist_nie_wie_kein_kopf(env: Env) -> None:
    runde, marke = env.bezug.runde_id, env.bezug.marke
    gut = f"{runde}:{marke}"
    kaputte = [
        " ", ":", runde, f"{runde}:", f":{marke}", f"{runde}:{'0' * 64}", f"{uuid4()}:{marke}", f"{gut}:x", f"{gut}x",
        f"{gut},{gut}", f"{marke}:{runde}", gut.upper(), f"{runde}%3A{marke}", "None:None", "null",
    ]
    for kopf in kaputte:
        antwort = env.ruf("PATCH", f"{WERKSTATT}/kurse/{env.kurs}", kopf=kopf, json={"title": "Neu"})
        assert _code(antwort) == (409, "runde_beendet"), kopf
        assert _code(env.ruf("GET", f"/api/v1/kursseite/{env.kurs}", kopf=kopf)) == (403, "in_runde_nicht_erlaubt")
    assert env.store.kurs(env.kurs)["title"] == "Beispielkurs"


def test_leerer_und_doppelter_kopf(env: Env) -> None:
    gut = f"{env.bezug.runde_id}:{env.bezug.marke}"
    for koepfe in ([""], [gut, gut], [gut, ""], ["", gut]):
        antwort = env.client.get(
            f"{WERKSTATT}/kurse/{env.kurs}", headers=[*headers().items(), *((RUNDE_HEADER, k) for k in koepfe)],
        )
        assert _code(antwort) == (409, "runde_beendet"), koepfe


def test_schreibweise_des_kopfnamens_ist_gleich(env: Env) -> None:
    gut = f"{env.bezug.runde_id}:{env.bezug.marke}"
    for name in (RUNDE_HEADER.lower(), RUNDE_HEADER.upper()):
        antwort = env.ruf("GET", f"/api/v1/kursseite/{env.kurs}", kopf=None, extra={name: gut})
        assert _code(antwort) == (403, "in_runde_nicht_erlaubt")


def test_ohne_die_pruefung_schreibt_niemand_mit_kopf(env: Env) -> None:
    """The router in an application that lacks the guard: the header still never counts as none."""
    app = FastAPI()
    app.include_router(werkstatt_routes.router)
    app.add_exception_handler(werkstatt_routes.ApiError, runtime_api.api_error)
    antwort = TestClient(app).patch(
        f"{WERKSTATT}/kurse/{env.kurs}", json={"title": "Neu"},
        headers={**headers(), "X-Werkstatt-Author": "claw", RUNDE_HEADER: "x"},
    )
    assert _code(antwort) == (403, "in_runde_nicht_erlaubt")
    assert env.store.kurs(env.kurs)["title"] == "Beispielkurs"


# which course


def test_aufgabe_eines_anderen_kurses_gibt_es_nicht(env: Env) -> None:
    vorher = env.abbild()
    unbekannt = env.ruf("GET", f"{WERKSTATT}/aufgaben/{uuid4()}/fassungen").json()
    for method, rest, angaben in (
        ("GET", "/fassungen", {}), ("GET", "/vorschau", {}),
        ("PATCH", "", {"json": {"based_on": 1, "felder": {"prompt": "Neu?"}, "reason": "x"}}),
        ("DELETE", "?based_on=1", {}),
        ("POST", "/zurueckholen", {"json": {"number": 1, "based_on": 1}}),
        ("POST", "/ausformulieren", {"json": {"based_on": 1}}),
    ):
        antwort = env.ruf(method, f"{WERKSTATT}/aufgaben/{env.fremde}{rest}", **angaben)
        assert _code(antwort) == (404, "aufgabe_unbekannt"), (method, rest)
        # Not to be told apart from a task that does not exist.
        assert antwort.json()["message"] == unbekannt["message"]
    assert env.abbild() == vorher


def test_anderer_kurs_ist_unbekannt(env: Env) -> None:
    vorher = env.abbild()
    for kurs in (env.anderer, str(uuid4()), env.kurs.upper(), f"{env.kurs}%20", f"%20{env.kurs}", f"{env.kurs}%00"):
        for method, rest, body in (
            ("GET", "", None), ("PATCH", "", {"title": "Neu"}),
            ("POST", "/aufgaben", {"chapter_title": "K", "summary": "S"}),
        ):
            antwort = env.ruf(method, f"{WERKSTATT}/kurse/{kurs}{rest}", **({"json": body} if body else {}))
            assert _code(antwort) == (404, "kurs_unbekannt"), (method, kurs)
    assert env.abbild() == vorher


def test_kodierte_schraegstriche_fuehren_nicht_hinaus(env: Env) -> None:
    for pfad in (
        f"{WERKSTATT}/kurse/{env.kurs}%2F..%2F{env.anderer}", f"{WERKSTATT}/kurse/{env.kurs}%2Ffreigaben",
        f"{WERKSTATT}/aufgaben/{env.task}%2F..%2F{env.fremde}/fassungen",
    ):
        assert env.ruf("GET", pfad).status_code in (403, 404), pfad


def test_eigener_kurs_im_rumpf_oeffnet_nichts(env: Env) -> None:
    antwort = env.ruf("PATCH", f"{WERKSTATT}/kurse/{env.anderer}", json={"title": "Neu", "course_id": env.kurs})
    assert _code(antwort) == (404, "kurs_unbekannt")
    antwort = env.ruf("PATCH", f"{WERKSTATT}/kurse/{env.anderer}?course_id={env.kurs}", json={"title": "Neu"})
    assert _code(antwort) == (404, "kurs_unbekannt")
    assert env.store.kurs(env.anderer)["title"] == "Beispielkurs"


def test_wege_des_arbeiters_nur_fuer_die_eigene_runde(env: Env) -> None:
    andere = env.runde(env.anderer)
    for weg in ("stand", "ende", "auswahl"):
        antwort = env.ruf("POST", f"/api/v1/gespraech/runden/{andere.runde_id}/{weg}", json={
            "marke": andere.marke, "text": "x", "schritt": None,
        })
        assert _code(antwort) == (403, "in_runde_nicht_erlaubt"), weg
    assert _code(env.ruf("POST", "/api/v1/gespraech/holen", json={})) == (403, "in_runde_nicht_erlaubt")


def test_hochladen_nur_unter_dem_namen_eines_aufgabenbildes(env: Env) -> None:
    for name in ("video.mp4", "bild-0123456789ABCDEF.png", "bild-0123.png", "bild-0123456789abcdef.webp",
                 "bild-0123456789abcdef.png%0A", "xbild-0123456789abcdef.png", "bild-0123456789abcdef.png.jpg"):
        assert _code(env.ruf("PUT", MEDIEN + name, content=PNG)) == (403, "in_runde_nicht_erlaubt"), name
    assert not env.medien.exists()
    for daten, art in ((PNG, "png"), (JPG, "jpg")):
        name = _bildname(daten, art)
        for _ in range(2):  # the same picture again is no error
            antwort = env.ruf("PUT", MEDIEN + name, content=daten)
            assert (antwort.status_code, antwort.json()) == (
                200, {"name": name, "bytes": len(daten), "url": f"/lernsequenz-medien/{name}"})
        assert (env.medien / name).read_bytes() == daten
    assert len(list(env.medien.iterdir())) == 2


def _bildname(daten: bytes, art: str = "png") -> str:
    return f"bild-{hashlib.sha256(daten).hexdigest()[:16]}.{art}"


def test_hochladen_nur_ein_bild_unter_seinem_eigenen_namen(env: Env) -> None:
    html = b"<html><script>alert(1)</script></html>"
    for name, daten in (
        (BILD, PNG),  # not the hash of these bytes
        (_bildname(PNG), JPG), (_bildname(html), html), (_bildname(b""), b""), (_bildname(b" " + PNG), b" " + PNG),
        (_bildname(PNG, "jpg"), PNG), (_bildname(JPG, "png"), JPG),
    ):
        assert _code(env.ruf("PUT", MEDIEN + name, content=daten)) == (422, "kein_bild"), name
    assert not env.medien.exists() or list(env.medien.iterdir()) == []


def test_hochladen_ersetzt_nie_ein_vorhandenes_bild(env: Env) -> None:
    name = _bildname(PNG)
    for vorhanden in (b"anderes Bild", PNG[:-1] + b"X"):  # other length, same length
        assert env.ruf("PUT", MEDIEN + name, content=vorhanden, kopf=None).status_code == 200
        assert _code(env.ruf("PUT", MEDIEN + name, content=PNG)) == (422, "kein_bild")
        assert (env.medien / name).read_bytes() == vorhanden
    assert [p.name for p in env.medien.iterdir()] == [name]


def test_gleiches_bild_wird_nicht_noch_einmal_geschrieben(env: Env) -> None:
    name = _bildname(PNG)
    env.ruf("PUT", MEDIEN + name, content=PNG)
    os.utime(env.medien / name, (1, 1))
    assert env.ruf("PUT", MEDIEN + name, content=PNG).status_code == 200
    assert (env.medien / name).stat().st_mtime == 1


@pytest.mark.parametrize(("schneller", "erwartet"), [(PNG, 200), (b"anderes Bild", 422)])
def test_ein_anderer_laedt_denselben_namen_zugleich_hoch(
    env: Env, monkeypatch: pytest.MonkeyPatch, schneller: bytes, erwartet: int
) -> None:
    original = os.link

    def spaet(quelle: Any, ziel: Any) -> None:
        Path(ziel).write_bytes(schneller)
        original(quelle, ziel)

    monkeypatch.setattr(lernsequenz_routes.os, "link", spaet)
    name = _bildname(PNG)
    assert env.ruf("PUT", MEDIEN + name, content=PNG).status_code == erwartet
    assert (env.medien / name).read_bytes() == schneller
    assert [p.name for p in env.medien.iterdir()] == [name]


def test_hochladen_in_einer_runde_hoechstens_fuenf_megabyte(env: Env) -> None:
    genau = PNG + b"x" * (5_000_000 - len(PNG))
    zuviel = genau + b"x"
    assert env.ruf("PUT", MEDIEN + _bildname(genau), content=genau).status_code == 200
    # In pieces there is no Content-Length; it is counted while reading.
    for inhalt in (zuviel, (zuviel[n:n + 65_536] for n in range(0, len(zuviel), 65_536))):
        antwort = env.ruf("PUT", MEDIEN + _bildname(zuviel), content=inhalt)
        assert _code(antwort) == (413, "bild_zu_gross")
    assert [p.name for p in env.medien.iterdir()] == [_bildname(genau)]


def test_ohne_kopf_bleibt_das_hochladen_wie_es_war(env: Env) -> None:
    for name, daten in (("video.mp4", b"x"), (BILD, b"x"), (BILD, b"y")):
        assert env.ruf("PUT", MEDIEN + name, content=daten, kopf=None).status_code == 200
        assert (env.medien / name).read_bytes() == daten
    assert _code(env.ruf("PUT", MEDIEN + BILD, content=b"", kopf=None)) == (400, "invalid_request")


# how long


def _schreiben(env: Env) -> dict[str, tuple[str, str, dict[str, Any], str]]:
    """Every way a round writes: method, path, further arguments and the store method behind it."""
    aufgabe = f"{WERKSTATT}/aufgaben/{env.task}"
    alle = [env.task, env.idee]
    return {
        "titel": ("PATCH", f"{WERKSTATT}/kurse/{env.kurs}", {"json": {"title": "Neu"}}, "kurs_aendern"),
        "reihenfolge": ("PATCH", f"{WERKSTATT}/kurse/{env.kurs}", {"json": {
            "reihenfolge": alle[::-1], "reihenfolge_erwartet": alle}}, "reihenfolge_setzen"),
        "anlegen": ("POST", f"{WERKSTATT}/kurse/{env.kurs}/aufgaben", {"json": {
            "chapter_title": "K", "summary": "Neu"}}, "aufgabe_anlegen"),
        "ausformulieren": ("POST", f"{aufgabe}/ausformulieren", {"json": {"based_on": 1}}, "auftrag_anlegen"),
        "aendern": ("PATCH", aufgabe, {"json": {
            "based_on": 1, "felder": {"prompt": "Welcher Befehl prueft einen Pfad?"}, "reason": "x",
        }}, "fassung_anlegen"),
        "loeschen": ("DELETE", f"{aufgabe}?based_on=1", {}, "aufgabe_loeschen"),
        "zurueckholen": ("POST", f"{aufgabe}/zurueckholen", {"json": {"number": 1, "based_on": 1}}, "zurueckholen"),
    }


SCHREIBWEGE = ("titel", "reihenfolge", "anlegen", "ausformulieren", "aendern", "loeschen", "zurueckholen")


@pytest.fixture()
def mit_quelle(env: Env) -> Env:
    """A changed task is checked against sources, so its course needs one."""
    with env.sessions.begin() as session:
        quelle = session.scalar(select(LearningSource.id).where(LearningSource.course_id == env.kurs))
        session.add(LearningSourceChunk(
            id=str(uuid4()), source_id=quelle, source_revision=1, ordinal=0, content="Text",
            content_hash=sha256(b"Text"), locator={"page": 1}, locator_hash=sha256(b"1"), metadata_json={},
        ))
    return env


@pytest.mark.parametrize("weg", SCHREIBWEGE)
def test_jeder_schreibweg_geht_und_wird_gemerkt(mit_quelle: Env, weg: str) -> None:
    env = mit_quelle
    method, pfad, angaben, _ = _schreiben(env)[weg]
    antwort = env.ruf(method, pfad, **angaben)
    assert antwort.status_code in (200, 201, 202), antwort.text
    erwartet = {
        "titel": [("titel", None, None)], "reihenfolge": [("reihenfolge", None, None)],
        "ausformulieren": [], "aendern": [("fassung", env.task, 2)], "loeschen": [("geloescht", env.task, None)],
        "zurueckholen": [("fassung", env.task, 2)],
    }
    if weg == "anlegen":
        assert env.aenderungen() == [("angelegt", antwort.json()["task_id"], None)]
    else:
        assert env.aenderungen() == erwartet[weg]
    if weg == "ausformulieren":
        auftrag = env.store.naechster_auftrag()
        assert auftrag is not None
        assert (auftrag["runde_id"], auftrag["person_ref"]) == (env.bezug.runde_id, PERSON)


# an uploaded picture on a task


def _anhaengen(env: Env, course_id: str, **over: Any) -> str:
    """A message with the picture of HOCHGELADEN; it waits for its round, whose id comes back."""
    bild = {**{k: HOCHGELADEN[k] for k in ("image", "width", "height")}, "titel": "Foto", **over}
    return env.gespraech.nachricht_senden(
        course_id, nachricht_id=str(uuid4()), person_ref=PERSON, text="", task_id=None, bilder=[bild])["id"]


def _bild_setzen(env: Env, task_id: str, bild: dict[str, Any] | None = HOCHGELADEN, *, basis: int = 1,
                 kopf: str | None = "", **felder: Any) -> Any:
    return env.ruf("PATCH", f"{WERKSTATT}/aufgaben/{task_id}", kopf=kopf, json={
        "based_on": basis, "felder": {"bild": bild, **felder}, "reason": "Bild"})


def test_runde_setzt_nur_ein_hier_angehaengtes_bild(mit_quelle: Env) -> None:
    env = mit_quelle
    task_id = env.aufgabe(env.kurs, offen())
    _anhaengen(env, env.anderer)
    _anhaengen(env, env.kurs, image="/lernsequenz-medien/bild-fedcba9876543210.jpg")
    _anhaengen(env, env.kurs, width=1567)
    _anhaengen(env, env.kurs, height=1175)
    assert _code(_bild_setzen(env, task_id)) == (422, "bild_unbekannt")
    assert env.nummern(task_id) == [1] and env.aenderungen() == []
    _anhaengen(env, env.kurs)
    antwort = _bild_setzen(env, task_id)  # its title may be another one than in the message
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["content"]["bild"]["titel"] == "Tafelbild"


def test_hochgeladenes_bild_nach_dem_leeren_des_verlaufs(mit_quelle: Env) -> None:
    env = mit_quelle
    mit_bild, ohne = env.aufgabe(env.kurs, offen(bild=HOCHGELADEN)), env.aufgabe(env.kurs, offen())
    wartend = _anhaengen(env, env.kurs)
    env.gespraech.abschliessen(env.bezug, state="fertig", text="Fertig.")
    env.gespraech.stoppen(env.kurs, wartend)
    env.gespraech.leeren(env.kurs)
    env.bezug = env.runde(env.kurs)
    assert _code(_bild_setzen(env, ohne)) == (422, "bild_unbekannt")
    # What the newest version carries already may stay, as it is.
    neu = {"prompt": "Benennen Sie drei Teile des Chromosoms."}
    assert _bild_setzen(env, mit_bild, **neu).status_code == 200
    ohne_bild = env.ruf("PATCH", f"{WERKSTATT}/aufgaben/{mit_bild}", json={
        "based_on": 2, "felder": {"prompt": "Benennen Sie zwei Teile."}, "reason": "x"})
    assert ohne_bild.status_code == 200 and ohne_bild.json()["content"]["bild"]["titel"] == "Tafelbild"
    for anders in ({"titel": "Anders"}, {"width": 1}):
        assert _code(_bild_setzen(env, mit_bild, {**HOCHGELADEN, **anders}, basis=3)) == (422, "bild_unbekannt")
    assert _bild_setzen(env, mit_bild, None, basis=3).status_code == 200
    # An older version of the task is not enough.
    assert _code(_bild_setzen(env, mit_bild, basis=4)) == (422, "bild_unbekannt")


def test_ohne_runde_und_andere_herkunft_bleiben_wie_bisher(mit_quelle: Env) -> None:
    env = mit_quelle
    task_id = env.aufgabe(env.kurs, offen())
    assert _bild_setzen(env, task_id, kopf=None).status_code == 200
    assert _bild_setzen(env, task_id, COMMONS_BILD, basis=2).status_code == 200


def _beendet(env: Env) -> None:
    env.gespraech.abschliessen(env.bezug, state="fertig", text="Fertig.")


def _gestoppt(env: Env) -> None:
    env.gespraech.stoppen(env.kurs, env.bezug.runde_id)


@pytest.mark.parametrize("danach", [_beendet, _gestoppt])
def test_beendete_und_gestoppte_runde_schreibt_nicht_mehr(mit_quelle: Env, danach: Callable[[Env], None]) -> None:
    env = mit_quelle
    danach(env)
    vorher = env.abbild()
    for weg, (method, pfad, angaben, _) in _schreiben(env).items():
        assert _code(env.ruf(method, pfad, **angaben)) == (409, "runde_beendet"), weg
    assert _code(env.ruf("GET", f"{WERKSTATT}/kurse/{env.kurs}")) == (409, "runde_beendet")
    assert _code(env.ruf("PUT", MEDIEN + _bildname(PNG), content=PNG)) == (409, "runde_beendet")
    assert env.abbild() == vorher and env.aenderungen() == [] and not env.medien.exists()


def test_gestoppte_runde_meldet_und_endet_noch(env: Env) -> None:
    _gestoppt(env)
    pfad = f"/api/v1/gespraech/runden/{env.bezug.runde_id}"
    marke = {"marke": env.bezug.marke}
    assert env.ruf("POST", f"{pfad}/stand", json={**marke, "text": "x", "schritt": None}).json() == {"stopp": True}
    treffer = [{
        "nummer": 1, "datei": "File:X.png", "titel": "X", "urheber": "", "lizenz": "CC0",
        "seite": "https://commons.wikimedia.org/wiki/File:X.png", "vorschau_url": "https://upload.wikimedia.org/x.png",
    }]
    antwort = env.ruf("POST", f"{pfad}/auswahl", json={**marke, "task_id": env.task, "treffer": treffer})
    assert _code(antwort) == (409, "runde_beendet")
    antwort = env.ruf("POST", f"{pfad}/ende", json={
        **marke, "state": "gestoppt", "text": "", "fehler": None, "weiter_ab": None})
    assert (antwort.status_code, antwort.json()) == (200, {})


@pytest.mark.parametrize("kopf", ["", None])
def test_dasselbe_ende_noch_einmal_ist_kein_fehler(env: Env, kopf: str | None) -> None:
    runde, marke = env.bezug.runde_id, env.bezug.marke
    pfad = f"/api/v1/gespraech/runden/{runde}"
    body = {"marke": marke, "state": "fertig", "text": "Fertig.", "fehler": None, "weiter_ab": None}
    assert env.ruf("POST", f"{pfad}/ende", kopf=kopf, json=body).status_code == 200
    vorher = env.gespraech.verlauf(env.kurs)
    antwort = env.ruf("POST", f"{pfad}/ende", kopf=kopf, json=body)
    assert (antwort.status_code, antwort.json()) == (200, {})
    assert env.gespraech.verlauf(env.kurs)["nachrichten"] == vorher["nachrichten"]
    # Only that: nothing else goes on, and not with another secret.
    assert _code(env.ruf("POST", f"{pfad}/stand", kopf=kopf, json={"marke": marke, "text": "x", "schritt": None})) == (
        409, "runde_beendet")
    falsch = "0" * 64
    assert _code(env.ruf("POST", f"{pfad}/ende", kopf=kopf, json={**body, "marke": falsch})) == (409, "runde_beendet")
    assert _code(env.ruf("POST", f"{pfad}/ende", kopf=f"{runde}:{falsch}", json=body)) == (409, "runde_beendet")


@pytest.mark.parametrize("danach", [_beendet, _gestoppt])
@pytest.mark.parametrize("weg", SCHREIBWEGE)
def test_runde_endet_zwischen_pruefung_und_schreiben(
    mit_quelle: Env, monkeypatch: pytest.MonkeyPatch, weg: str, danach: Callable[[Env], None]
) -> None:
    env = mit_quelle
    vorher = env.abbild()
    method, pfad, angaben, name = _schreiben(env)[weg]
    original = getattr(WerkstattStore, name)

    def spaet(self: WerkstattStore, *args: Any, **kwargs: Any) -> Any:
        danach(env)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(WerkstattStore, name, spaet)
    assert _code(env.ruf(method, pfad, **angaben)) == (409, "runde_beendet")
    assert env.abbild() == vorher and env.aenderungen() == []


# in whose name


def test_in_einer_runde_zaehlt_nur_ihre_person(mit_quelle: Env) -> None:
    env = mit_quelle
    method, pfad, angaben, _ = _schreiben(env)["aendern"]
    for name in ("person-die-es-nicht-war", "- kaputt"):
        based_on = env.nummern(env.task)[-1]
        body = {**angaben["json"], "based_on": based_on}
        antwort = env.ruf(method, pfad, json=body, extra={"X-Werkstatt-Author": name})
        assert antwort.status_code == 200, antwort.text
        assert antwort.json()["author_ref"] == "mensch"
        assert env.store.fassungen(env.task)[-1]["author_ref"] == PERSON


def test_ohne_kopf_bleibt_der_autor_pflicht(env: Env) -> None:
    antwort = env.client.patch(f"{WERKSTATT}/kurse/{env.kurs}", headers=headers(), json={"title": "Neu"})
    assert _code(antwort) == (400, "autor_fehlt")


def test_auch_in_einer_runde_braucht_es_schluessel_und_rolle(env: Env) -> None:
    pfad = f"{WERKSTATT}/kurse/{env.kurs}"
    assert env.ruf("GET", pfad, extra={"Authorization": "Bearer " + "x" * 40}).status_code == 401
    assert env.ruf("GET", pfad, extra={"X-VibeMind-Roles": "learning.reviewer"}).status_code == 403


def test_keine_antwort_nennt_eine_person(mit_quelle: Env) -> None:
    env = mit_quelle
    alt = env.store.auftrag_anlegen(env.kurs, kind="ausformulieren", input={}, task_id=env.idee)["id"]
    fassung = env.store.neueste(env.task)
    env.store.auftrag_fertig(alt, {"fassung": fassung, "neueste": fassung, "liste": [{"tief": fassung}]})
    env.store.aufgabe_loeschen(env.idee, author_ref=FREMD)
    env.store.zurueckholen(env.idee, None, author_ref=FREMD, findings=[])
    aufgabe = f"{WERKSTATT}/aufgaben/{env.task}"
    veraltet = {"based_on": 9, "felder": {}, "reason": "x"}
    for kopf in (None, ""):
        antworten = [
            env.ruf("GET", f"{aufgabe}/fassungen", kopf=kopf),
            env.ruf("PATCH", aufgabe, kopf=kopf, json=veraltet),
            env.ruf("POST", f"{aufgabe}/ausformulieren", kopf=kopf, json={"based_on": 9}),
            env.ruf("DELETE", f"{aufgabe}?based_on=9", kopf=kopf),
            env.ruf("POST", f"{aufgabe}/zurueckholen", kopf=kopf, json={"number": 1, "based_on": 9}),
            env.ruf("GET", f"{WERKSTATT}/kurse/{env.kurs}", kopf=kopf),
        ]
        if kopf is None:
            antworten.append(env.ruf("GET", f"{WERKSTATT}/auftraege/{alt}", kopf=None))
        assert [a.status_code for a in antworten[:6]] == [200, 409, 409, 409, 409, 200]
        for antwort in antworten:
            assert FREMD not in antwort.text and PERSON not in antwort.text
        assert antworten[0].json()["fassungen"][0]["author_ref"] == "mensch"
        for konflikt in antworten[1:5]:
            assert konflikt.json()["neueste"]["author_ref"] == "mensch"
    ergebnis = env.ruf("GET", f"{WERKSTATT}/auftraege/{alt}", kopf=None).json()["result"]
    assert ergebnis["liste"][0]["tief"]["author_ref"] == ergebnis["neueste"]["author_ref"] == "mensch"


def test_auch_eine_liste_im_personenfeld_wird_ausgeblendet(env: Env) -> None:
    alt = env.store.auftrag_anlegen(env.kurs, kind="ausformulieren", input={}, task_id=env.idee)["id"]
    env.store.auftrag_fertig(alt, {
        "author_ref": [FREMD], "owner_ref": {"name": FREMD}, "liste": [{"angefordert_von": [{"x": FREMD}]}]})
    antwort = env.ruf("GET", f"{WERKSTATT}/auftraege/{alt}", kopf=None)
    assert antwort.status_code == 200
    assert antwort.json()["result"] == {
        "author_ref": "mensch", "owner_ref": "mensch", "liste": [{"angefordert_von": "mensch"}]}


def test_maschinen_werden_genannt(env: Env) -> None:
    for n, name in enumerate(("claw", "werkstatt-modell"), start=1):
        env.store.fassung_anlegen(
            env.task, content=quiz(), based_on=n, author_ref=name, reason="x", art="neu", findings=[])
    antwort = env.ruf("GET", f"{WERKSTATT}/aufgaben/{env.task}/fassungen")
    assert [f["author_ref"] for f in antwort.json()["fassungen"]] == ["mensch", "claw", "werkstatt-modell"]


def test_kurs_in_einer_runde_ohne_besitzer_und_quellen(env: Env) -> None:
    pfad = f"{WERKSTATT}/kurse/{env.kurs}"
    draussen = env.ruf("GET", pfad, kopf=None).json()
    assert {"owner_ref", "source_provenance"} <= set(draussen)
    for antwort in (env.ruf("GET", pfad), env.ruf("PATCH", pfad, json={"title": "Neu"})):
        assert set(antwort.json()) == set(draussen) - {"owner_ref", "source_provenance"}


# only on what was seen


def test_in_einer_runde_nur_titel_und_reihenfolge(env: Env) -> None:
    pfad = f"{WERKSTATT}/kurse/{env.kurs}"
    alle = [env.task, env.idee]
    for body in (
        {"default_kind": "open"}, {"code_regeln": {}}, {"title": "Neu", "code_regeln": {"pakete": "nie"}},
        {"reihenfolge": alle[::-1], "reihenfolge_erwartet": alle, "default_kind": "open"},
    ):
        assert _code(env.ruf("PATCH", pfad, json=body)) == (403, "in_runde_nicht_erlaubt"), body
    kurs = env.store.kurs(env.kurs)
    assert (kurs["title"], kurs["default_kind"]) == ("Beispielkurs", "quiz")
    assert [a["task_id"] for a in kurs["aufgaben"]] == alle and env.aenderungen() == []


def test_in_einer_runde_titel_oder_reihenfolge(env: Env) -> None:
    pfad = f"{WERKSTATT}/kurse/{env.kurs}"
    alle = [env.task, env.idee]
    beides = {"title": "Neu", "reihenfolge": alle[::-1], "reihenfolge_erwartet": alle}
    assert _code(env.ruf("PATCH", pfad, json=beides)) == (422, "invalid_request")
    kurs = env.store.kurs(env.kurs)
    assert (kurs["title"], [a["task_id"] for a in kurs["aufgaben"]]) == ("Beispielkurs", alle)
    assert env.aenderungen() == []
    assert env.ruf("PATCH", pfad, json=beides, kopf=None).status_code == 200


@pytest.mark.parametrize("danach", [_beendet, None])
def test_quellenstand_nur_mit_der_neuen_fassung(
    mit_quelle: Env, monkeypatch: pytest.MonkeyPatch, danach: Callable[[Env], None] | None
) -> None:
    """A change that does not get through leaves the sources of the course as they were."""
    env = mit_quelle
    original = WerkstattStore.fassung_anlegen

    def spaet(self: WerkstattStore, *args: Any, **kwargs: Any) -> Any:
        if danach is not None:
            danach(env)
        else:  # somebody else was faster
            original(self, env.task, content=quiz(), based_on=1, author_ref=FREMD, reason="x", art="neu", findings=[])
        return original(self, *args, **kwargs)

    method, pfad, angaben, _ = _schreiben(env)["aendern"]
    with monkeypatch.context() as m:
        m.setattr(WerkstattStore, "fassung_anlegen", spaet)
        assert env.ruf(method, pfad, **angaben).status_code == 409
    assert env.store.kurs(env.kurs)["source_provenance"] == []


def test_mit_der_neuen_fassung_folgt_der_quellenstand(mit_quelle: Env) -> None:
    env = mit_quelle
    method, pfad, angaben, _ = _schreiben(env)["aendern"]
    assert env.ruf(method, pfad, **angaben).status_code == 200
    assert len(env.store.kurs(env.kurs)["source_provenance"]) == 1


@pytest.mark.parametrize("kopf", ["", None])
def test_nullzeichen_werden_abgelehnt(mit_quelle: Env, kopf: str | None) -> None:
    """PostgreSQL stores none, neither in text nor in JSON."""
    env = mit_quelle
    vorher = env.abbild()
    kurs, aufgabe = f"{WERKSTATT}/kurse/{env.kurs}", f"{WERKSTATT}/aufgaben/{env.task}"
    aendern = {"based_on": 1, "felder": {}, "reason": "x"}
    for method, pfad, body in (
        ("PATCH", kurs, {"title": "Neu\x00"}),
        ("PATCH", kurs, {"reihenfolge": ["\x00"], "reihenfolge_erwartet": []}),
        ("POST", f"{kurs}/aufgaben", {"chapter_title": "K\x00", "summary": "S"}),
        ("POST", f"{kurs}/aufgaben", {"chapter_title": "K", "summary": "\x00S"}),
        ("POST", f"{aufgabe}/ausformulieren", {"based_on": 1, "wunsch": "a\x00b"}),
        ("PATCH", aufgabe, {**aendern, "reason": "x\x00"}),
        ("PATCH", aufgabe, {**aendern, "felder": {"prompt": "Neu\x00?"}}),
        ("PATCH", aufgabe, {**aendern, "felder": {"options": [{"text": ["tief\x00"]}]}}),
        ("PATCH", aufgabe, {**aendern, "felder": {"prompt\x00": "Neu?"}}),
    ):
        assert _code(env.ruf(method, pfad, kopf=kopf, json=body)) == (400, "invalid_request"), body
    assert env.abbild() == vorher and env.aenderungen() == []


def test_fehlende_basis_ist_422(env: Env) -> None:
    vorher = env.abbild()
    aufgabe = f"{WERKSTATT}/aufgaben/{env.task}"
    for method, pfad, angaben in (
        ("PATCH", f"{WERKSTATT}/kurse/{env.kurs}", {"json": {"reihenfolge": [env.idee, env.task]}}),
        ("DELETE", aufgabe, {}),
        ("POST", f"{aufgabe}/zurueckholen", {"json": {"number": 1}}),
        ("POST", f"{WERKSTATT}/aufgaben/{env.idee}/zurueckholen", {"json": {"number": None}}),
    ):
        assert _code(env.ruf(method, pfad, **angaben)) == (422, "basis_fehlt"), (method, pfad)
    assert env.abbild() == vorher and env.aenderungen() == []


def test_idee_loeschen_und_zurueckholen(env: Env) -> None:
    aufgabe = f"{WERKSTATT}/aufgaben/{env.idee}"
    assert _code(env.ruf("DELETE", f"{aufgabe}?based_on=1")) == (409, "konflikt")
    assert env.ruf("DELETE", f"{aufgabe}?based_on=0").json() == {"task_id": env.idee, "deleted": True}
    antwort = env.ruf("POST", f"{aufgabe}/zurueckholen", json={"number": None, "based_on": None})
    assert (antwort.status_code, antwort.json()) == (200, {"task_id": env.idee, "number": None, "deleted": False})
    assert env.aenderungen() == [("geloescht", env.idee, None), ("zurueckgeholt", env.idee, None)]
    fehlt = env.ruf("POST", f"{WERKSTATT}/aufgaben/{env.task}/zurueckholen", json={"number": None, "based_on": 1})
    assert _code(fehlt) == (404, "fassung_unbekannt")


def test_idee_bekommt_waehrend_des_zurueckholens_eine_fassung(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    original = WerkstattStore.zurueckholen

    def spaet(self: WerkstattStore, task_id: str, number: int | None, **kwargs: Any) -> Any:
        self.fassung_anlegen(
            task_id, content=quiz(), based_on=None, author_ref=FREMD, reason="x", art="neu", findings=[])
        return original(self, task_id, number, **kwargs)

    monkeypatch.setattr(WerkstattStore, "zurueckholen", spaet)
    antwort = env.ruf("POST", f"{WERKSTATT}/aufgaben/{env.idee}/zurueckholen",
                      json={"number": None, "based_on": None})
    assert _code(antwort) == (409, "konflikt")
    assert antwort.json()["neueste"]["number"] == 1


def test_veraltete_reihenfolge_nennt_die_aktuelle(env: Env) -> None:
    pfad = f"{WERKSTATT}/kurse/{env.kurs}"
    reihenfolge = {"reihenfolge": [env.task, env.idee], "reihenfolge_erwartet": [env.idee, env.task]}
    for kopf, body in (("", reihenfolge), (None, {"title": "Neu", **reihenfolge})):
        antwort = env.ruf("PATCH", pfad, kopf=kopf, json=body)
        assert _code(antwort) == (409, "reihenfolge_konflikt")
        assert antwort.json()["aktuelle"] == [env.task, env.idee]
    assert env.store.kurs(env.kurs)["title"] == "Beispielkurs"


def test_nur_reihenfolge_aendert_den_kurs_sonst_nicht(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def verboten(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("kurs_aendern without a value")

    monkeypatch.setattr(WerkstattStore, "kurs_aendern", verboten)
    method, pfad, angaben, _ = _schreiben(env)["reihenfolge"]
    antwort = env.ruf(method, pfad, **angaben)
    assert [a["task_id"] for a in antwort.json()["aufgaben"]] == [env.idee, env.task]
    assert env.aenderungen() == [("reihenfolge", None, None)]


def test_waehrend_eine_aufgabe_gebaut_wird(mit_quelle: Env) -> None:
    env = mit_quelle
    env.store.auftrag_anlegen(env.kurs, kind="ausformulieren", input={}, task_id=env.task)
    wege = _schreiben(env)
    for weg in ("aendern", "ausformulieren", "zurueckholen"):
        method, pfad, angaben, _ = wege[weg]
        assert _code(env.ruf(method, pfad, **angaben)) == (409, "wird_gebaut"), weg
    assert env.nummern(env.task) == [1]


def test_runde_ist_in_keinem_protokoll(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    env.ruf("GET", f"{WERKSTATT}/kurse/{env.anderer}")
    env.ruf("GET", f"{WERKSTATT}/kurse/{env.kurs}", kopf=f"{env.bezug.runde_id}:{'0' * 64}")
    assert env.bezug.marke is not None
    assert env.bezug.marke not in caplog.text and PERSON not in caplog.text
    with env.sessions() as session:
        assert session.scalar(select(func.count()).select_from(GespraechRunde)) == 1
