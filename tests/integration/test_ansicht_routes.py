"""Eingebettete Vorschau einer Aufgabe: Link, Seite, Dateien, Koepfe."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from spaces.learning.deployment import ansicht_routes, runtime_api, werkstatt_routes
from spaces.learning.deployment.vibemind_auth import SERVICE_KEY_ENV
from spaces.learning.services.werkstatt.ansicht_link import ansicht_lesen, ansicht_url
from spaces.learning.services.werkstatt.lernansicht import AnsichtBildFehlt
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.services.zeichnen.link import DrawingGrant, drawing_token
from spaces.learning.tests.integration.course_factory_api_support import SERVICE_KEY, ApiHarness
from spaces.learning.tests.integration.test_werkstatt_routes import quiz

BASIS = "https://lernen.example.test"
EINBETTER = "https://akademie.example.test"
ABGELAUFEN = "Diese Vorschau ist abgelaufen. Bitte laden Sie die Seite neu."
VOLLE_STUNDE = 1_800_000_000 // 3600 * 3600


class Env:
    def __init__(self, store: WerkstattStore, client: TestClient, course_id: str) -> None:
        self.store = store
        self.client = client
        self.course_id = course_id

    def aufgabe(self, *inhalte: dict[str, Any]) -> str:
        task_id = self.store.aufgabe_anlegen(self.course_id, chapter_title="Kapitel 1", summary="Eine")["task_id"]
        for n, inhalt in enumerate(inhalte):
            self.store.fassung_anlegen(
                task_id, content=inhalt, based_on=n or None, author_ref="kursleitung-a", reason="Test",
                art="neu", findings=[],
            )
        return task_id

    def hole(self, url: str):
        return self.client.get(url.removeprefix(BASIS))


@pytest.fixture()
def env(tmp_path: Path, monkeypatch) -> Iterator[Env]:
    harness = ApiHarness(tmp_path)
    monkeypatch.setenv("LEARNING_DATABASE_URL", f"sqlite:///{tmp_path / 'api.db'}")
    monkeypatch.setenv(SERVICE_KEY_ENV, SERVICE_KEY)
    monkeypatch.setenv("LEARNING_PUBLIC_API_URL", BASIS + "/")
    monkeypatch.setenv("LEARNING_EMBED_ANCESTORS", EINBETTER)
    monkeypatch.setenv("LEARNING_ARTIFACT_ROOT", str(tmp_path / "ablage"))
    werkstatt_routes._runtime.cache_clear()
    store = werkstatt_routes._runtime().store
    store.kurs_anlegen(
        harness.course_id, title="Kurs", audience="Einsteiger", default_kind="quiz", outcomes=["x"],
        source_provenance=[], owner_ref="kursleitung-a",
    )
    yield Env(store, TestClient(runtime_api.app, raise_server_exceptions=False), harness.course_id)
    werkstatt_routes._runtime.cache_clear()
    runtime_api.app.dependency_overrides.clear()


def _aufgabe_der_seite(html: str) -> dict[str, Any]:
    block = re.search(r'<script type="application/json" id="aufgabe">(.*?)</script>', html, re.S)
    assert block is not None
    return json.loads(block.group(1))


def _richtlinie(antwort: Any) -> dict[str, list[str]]:
    teile = [t.split() for t in antwort.headers["content-security-policy"].split(";")]
    return {name: werte for name, *werte in teile}


# link


def test_adresse_bleibt_in_derselben_stunde_gleich(env: Env) -> None:
    task_id = str(uuid4())
    erste = ansicht_url(task_id, 3, now=VOLLE_STUNDE)
    assert erste == ansicht_url(task_id, 3, now=VOLLE_STUNDE + 3599)
    assert erste != ansicht_url(task_id, 3, now=VOLLE_STUNDE + 3600)
    assert erste != ansicht_url(task_id, 4, now=VOLLE_STUNDE)
    assert erste.startswith(BASIS + "/lernsequenz-ansicht/")


def test_link_gilt_bis_zur_uebernaechsten_vollen_stunde(env: Env) -> None:
    task_id = str(uuid4())
    token = ansicht_url(task_id, 3, now=VOLLE_STUNDE + 3599).rsplit("/", 1)[1]
    ablauf = VOLLE_STUNDE + 2 * 3600
    assert ansicht_lesen(token, now=ablauf - 1) == (task_id, 3)
    with pytest.raises(LookupError):
        ansicht_lesen(token, now=ablauf + 1)


@pytest.mark.parametrize("token", ["", ".", "x.y", "ä.ö", "e30." + "0" * 48])
def test_kaputter_link_ist_lookup_error(env: Env, token: str) -> None:
    with pytest.raises(LookupError):
        ansicht_lesen(token)


def test_link_ohne_schluessel_oder_adresse(env: Env, monkeypatch) -> None:
    monkeypatch.delenv("LEARNING_PUBLIC_API_URL")
    with pytest.raises(RuntimeError, match="URL"):
        ansicht_url(str(uuid4()), 1)
    monkeypatch.setenv("LEARNING_PUBLIC_API_URL", BASIS)
    monkeypatch.setenv(SERVICE_KEY_ENV, "zu-kurz")
    with pytest.raises(RuntimeError, match="key"):
        ansicht_url(str(uuid4()), 1)


# page


def test_seite_zeigt_genau_die_fassung_des_links(env: Env) -> None:
    task_id = env.aufgabe(quiz(prompt="Erste Frage?"), quiz(prompt="Zweite Frage?"))
    antwort = env.hole(ansicht_url(task_id, 1))
    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "text/html; charset=utf-8"
    aufgabe = _aufgabe_der_seite(antwort.text)
    assert (aufgabe["prompt"], aufgabe["type"], len(aufgabe["options"])) == ("Erste Frage?", "single_choice", 3)
    assert "Zweite Frage?" not in antwort.text


def test_seite_nutzt_fach_und_regeln_des_kurses(env: Env) -> None:
    env.store.kurs_aendern(env.course_id, fach="mathe", code_regeln={"pakete": "nie"})
    task_id = env.aufgabe({
        "kind": "code", "prompt": "Verdoppeln Sie.", "concept_ids": ["k1"], "sprache": "python", "startcode": "",
        "musterloesung": "print(int(input()) * 2)", "tests": [{"name": "Fall", "eingabe": "4", "erwartet": "8"}],
        "expected_answer": "Verdoppelt.", "rubric": [{"criterion_id": "r1", "description": "Lesbar", "points": 1}],
        "erlaubnisse": ["pakete", "daten"],
    })
    darstellung = _aufgabe_der_seite(env.hole(ansicht_url(task_id, 1)).text)["presentation"]
    assert darstellung["math"] is True and darstellung["erlaubnisse"] == ["daten"]


def test_koepfe_der_seite(env: Env) -> None:
    antwort = env.hole(ansicht_url(env.aufgabe(quiz()), 1))
    assert _richtlinie(antwort) == {
        "default-src": ["'none'"], "script-src": ["'self'"], "font-src": ["'self'"], "img-src": ["'self'"],
        "style-src": ["'self'", "'unsafe-inline'"], "form-action": ["'none'"], "base-uri": ["'none'"],
        "frame-ancestors": ["'self'", EINBETTER],
    }
    assert antwort.headers["cache-control"] == "no-store"
    assert antwort.headers["x-content-type-options"] == "nosniff"
    assert antwort.headers["referrer-policy"] == "no-referrer"
    assert "access-control-allow-origin" not in antwort.headers


def _abgelaufen(antwort: Any) -> None:
    assert antwort.status_code == 404
    assert ABGELAUFEN in antwort.text and 'id="aufgabe"' not in antwort.text
    assert "frame-ancestors 'self' " + EINBETTER in antwort.headers["content-security-policy"]
    assert antwort.headers["cache-control"] == "no-store"
    _meldet_hoehe(antwort)


def _meldet_hoehe(antwort: Any) -> None:
    assert '<script type="module" src="/lernsequenz-ansicht-dateien/ansicht.js"></script>' in antwort.text


def test_falscher_oder_abgelaufener_link_ist_404(env: Env) -> None:
    url = ansicht_url(env.aufgabe(quiz()), 1)
    _abgelaufen(env.hole(url[:-1] + ("0" if url[-1] != "0" else "1")))
    _abgelaufen(env.hole("/lernsequenz-ansicht/unsinn"))
    _abgelaufen(env.hole(ansicht_url(env.aufgabe(quiz()), 1, now=VOLLE_STUNDE - 10 * 365 * 86400)))


def test_link_zum_zeichnen_oeffnet_keine_vorschau(env: Env) -> None:
    fremd = drawing_token(DrawingGrant(str(uuid4()), str(uuid4()), "ref", "lh-1-test"))
    _abgelaufen(env.hole("/lernsequenz-ansicht/" + fremd))
    # Umgekehrt ebenso: jede Art hat ihren eigenen Schluessel.
    eigen = ansicht_url(env.aufgabe(quiz()), 1).rsplit("/", 1)[1]
    assert env.hole("/zeichnen/" + eigen).status_code == 404


def test_geloeschte_aufgabe_und_fehlende_fassung_sind_dieselbe_404_seite(env: Env) -> None:
    task_id = env.aufgabe(quiz())
    _abgelaufen(env.hole(ansicht_url(task_id, 2)))
    _abgelaufen(env.hole(ansicht_url(str(uuid4()), 1)))
    url = ansicht_url(task_id, 1)
    assert env.hole(url).status_code == 200
    env.store.aufgabe_loeschen(task_id, author_ref="kursleitung-a")
    _abgelaufen(env.hole(url))


def test_ohne_schluessel_oeffnet_kein_link_und_das_protokoll_nennt_den_grund(env: Env, monkeypatch, caplog) -> None:
    url = ansicht_url(env.aufgabe(quiz()), 1)
    _abgelaufen(env.hole("/lernsequenz-ansicht/unsinn"))
    eigene = [r for r in caplog.records if r.name == ansicht_routes.__name__]
    assert eigene == []  # an expired link is no fault of the service
    monkeypatch.setenv(SERVICE_KEY_ENV, "")
    _abgelaufen(env.hole(url))
    (eintrag,) = [r for r in caplog.records if r.name == ansicht_routes.__name__]
    assert eintrag.levelname == "ERROR" and "dienstschluessel" in eintrag.getMessage()
    token = url.rsplit("/", 1)[1]
    assert token not in str(vars(eintrag)) and token.partition(".")[0] not in str(vars(eintrag))


def test_script_ende_im_aufgabentext_beendet_den_datenblock_nicht(env: Env) -> None:
    boese = "Was tut </script><script>alert(1)</script><!-- hier?"
    html = env.hole(ansicht_url(env.aufgabe(quiz(prompt=boese)), 1)).text
    assert _aufgabe_der_seite(html)["prompt"] == boese
    assert "<script>alert" not in html and "<!--" not in html
    assert "\\u003c/script>" in html


def test_loesung_steht_nicht_in_der_seite(env: Env) -> None:
    offen = {
        "kind": "open", "prompt": "Erklären Sie den Befehl.", "concept_ids": ["k1"],
        "expected_answer": "Geheime Musterloesung", "citation_ids": ["z1"],
        "rubric": [{"criterion_id": "r1", "description": "Geheimes Kriterium", "points": 1}],
    }
    html = env.hole(ansicht_url(env.aufgabe(offen), 1)).text
    assert _aufgabe_der_seite(html)["expected_answer"] is None
    for geheim in ("Geheime Musterloesung", "Geheimes Kriterium", "kursleitung-a", SERVICE_KEY):
        assert geheim not in html
    assert "correct_option_ids" not in env.hole(ansicht_url(env.aufgabe(quiz()), 1)).text


def test_unlesbarer_inhalt_und_fehlendes_bild_haben_eigene_saetze(env: Env, monkeypatch) -> None:
    kaputt = env.hole(ansicht_url(env.aufgabe({"kind": "quiz", "prompt": "Geheimer Rest"}), 1))
    assert kaputt.status_code == 200
    assert "Der Inhalt dieser Aufgabe ist nicht lesbar." in kaputt.text and "Geheimer Rest" not in kaputt.text
    _meldet_hoehe(kaputt)

    def ohne_bild(*_args: Any, **_kw: Any) -> dict[str, Any]:
        raise AnsichtBildFehlt("Pfad /intern")

    monkeypatch.setattr(ansicht_routes, "lernansicht", ohne_bild)
    ohne = env.hole(ansicht_url(env.aufgabe(quiz()), 1))
    assert ohne.status_code == 200
    assert "Ein Bild dieser Aufgabe ließ sich nicht zeichnen." in ohne.text and "/intern" not in ohne.text
    _meldet_hoehe(ohne)


def test_befehl_ohne_zulaessige_antwort_ist_nicht_lesbar(env: Env) -> None:
    leer = {
        "kind": "cloze", "prompt": "Ergänzen Sie den Befehl.", "concept_ids": ["k1"], "shell": "powershell",
        "template": "{{b1}} Dokumente", "blanks": [{"blank_id": "b1", "accepted": [" "]}],
    }
    antwort = env.hole(ansicht_url(env.aufgabe(leer), 1))
    assert antwort.status_code == 200
    assert "Der Inhalt dieser Aufgabe ist nicht lesbar." in antwort.text


# files


def test_seite_laedt_nur_dateien_der_liste(env: Env) -> None:
    html = env.hole(ansicht_url(env.aufgabe(quiz()), 1)).text
    geladen = re.findall(r'(?:src|href)="([^"]+)"', html)
    assert len(geladen) == 4 and all(g.startswith("/lernsequenz-ansicht-dateien/") for g in geladen)
    for pfad in geladen:
        assert env.client.get(pfad).status_code == 200, pfad
    # Der Modulbaum liegt nebeneinander.
    for name in ("ansicht.js", "karte.js"):
        quelle = env.client.get(f"/lernsequenz-ansicht-dateien/{name}").text
        for modul in re.findall(r'from "\./([^"]+)"', quelle):
            assert env.client.get(f"/lernsequenz-ansicht-dateien/{modul}").status_code == 200, modul
    assert 'from "./karte.js"' in env.client.get("/lernsequenz-ansicht-dateien/ansicht.js").text


@pytest.mark.parametrize(("name", "art"), [
    ("ansicht.js", "text/javascript; charset=utf-8"), ("ansicht.css", "text/css; charset=utf-8"),
    ("karte.js", "text/javascript; charset=utf-8"), ("aufgabe.js", "text/javascript; charset=utf-8"),
    ("katex/katex.min.js", "text/javascript; charset=utf-8"), ("katex/katex.min.css", "text/css; charset=utf-8"),
    ("katex/fonts/KaTeX_Main-Regular.woff2", "font/woff2"),
])
def test_dateien_sind_fuer_den_abgeschotteten_rahmen_ladbar(env: Env, name: str, art: str) -> None:
    antwort = env.client.get(f"/lernsequenz-ansicht-dateien/{name}")
    assert antwort.status_code == 200 and antwort.headers["content-type"] == art
    # Der Rahmen hat einen undurchsichtigen Ursprung: Module und Schriften brauchen die Freigabe.
    assert antwort.headers["access-control-allow-origin"] == "*"
    assert antwort.headers["cache-control"] == "no-cache"
    assert antwort.headers["x-content-type-options"] == "nosniff"


def test_unveraenderte_datei_ist_304(env: Env) -> None:
    pfad = "/lernsequenz-ansicht-dateien/karte.js"
    marke = env.client.get(pfad).headers["etag"]
    for passend in (marke, f"W/{marke}", f'"anders", {marke}', "*"):
        antwort = env.client.get(pfad, headers={"If-None-Match": passend})
        assert (antwort.status_code, antwort.content) == (304, b""), passend
        assert antwort.headers["etag"] == marke
        assert antwort.headers["access-control-allow-origin"] == "*"
        assert antwort.headers["cache-control"] == "no-cache"
    andere = env.client.get(pfad, headers={"If-None-Match": '"anders"'})
    assert andere.status_code == 200 and andere.content
    unbekannt = env.client.get("/lernsequenz-ansicht-dateien/huelle.js", headers={"If-None-Match": "*"})
    assert unbekannt.status_code == 404


@pytest.mark.parametrize("name", [
    "", "huelle.js", "index.html", "katex/LICENSE", "karte.test.mjs", "../ansicht.js", "%2e%2e/seite/huelle.js",
    "katex/%2e%2e/huelle.js", "katex/..%2fhuelle.js", "%2e%2e%2f%2e%2e%2fbruecke.py", "C:/Windows/win.ini",
])
def test_andere_dateien_sind_404(env: Env, name: str) -> None:
    assert env.client.get(f"/lernsequenz-ansicht-dateien/{name}").status_code == 404
