"""Wege fuer die Kursseite: ansehen, zurueckholen, Fach wechseln, uebernehmen."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from spaces.learning.deployment import kursseite_routes, runtime_api, werkstatt_routes
from spaces.learning.deployment.vibemind_auth import SERVICE_KEY_ENV
from spaces.learning.services.course_factory.models import CourseFactoryPublication
from spaces.learning.services.ingestion.models import LearningSourceChunk, LearningSourceRevision
from spaces.learning.services.werkstatt import pruefung
from spaces.learning.services.werkstatt import store as store_modul
from spaces.learning.services.werkstatt.ansicht_link import ansicht_lesen
from spaces.learning.services.werkstatt.models import WerkstattAuftrag
from spaces.learning.services.werkstatt.nachrechnen import NachrechnenFehler
from spaces.learning.services.werkstatt.pruefung import _TEXTE
from spaces.learning.tests.integration.course_factory_api_support import SERVICE_KEY, ApiHarness, headers, sha256
from spaces.learning.tests.integration.test_werkstatt_routes import BEFEHL, TEXT, _FakeArtifacts, quiz

PFAD = "/api/v1/kursseite"
DIENST = "X-LearnHouse-Learning-Service-Key"
SCHLUESSEL = "erfundener-dienstschluessel-0123456789"
PERSON = "person-an-der-seite"
AUTOR = "person-der-werkstatt"
KOEPFE = {DIENST: SCHLUESSEL, "X-Learning-Actor": PERSON}
BASIS = "https://lernen.example.test"
ALLE_BIS_AUF_EINE = {"correct_option_ids": ["a", "b"]}  # a finding that blocks the release
LEKTION = {
    "title": "Dateien pruefen", "body": f"{TEXT}\n\n```powershell\n{BEFEHL}\n```\n", "concept_ids": ["k1"],
    "claims": [],
}


class Env:
    def __init__(self, harness: ApiHarness, client: TestClient) -> None:
        self.harness = harness
        self.client = client
        self.store = werkstatt_routes._runtime().store
        self.course_id = harness.course_id

    def kurs(self, course_id: str | None = None, *, fach: str = "terminal") -> str:
        course_id = course_id or self.course_id
        self.store.kurs_anlegen(
            course_id, title="Beispielkurs", audience="Einsteiger", default_kind="quiz", outcomes=["x"],
            source_provenance=[], owner_ref=AUTOR, fach=fach,
        )
        return course_id

    def aufgabe(self, *inhalte: dict[str, Any], summary: str = "quiz: Dateien prüfen",
                course_id: str | None = None) -> str:
        task_id = self.store.aufgabe_anlegen(
            course_id or self.course_id, chapter_title="Kapitel 1", summary=summary
        )["task_id"]
        for n, inhalt in enumerate(inhalte):
            self.store.fassung_anlegen(
                task_id, content=inhalt, based_on=n or None, author_ref=AUTOR, reason=f"Grund {n + 1}",
                art="neu", findings=[],
            )
        return task_id

    def loeschen(self, task_id: str) -> None:
        self.store.aufgabe_loeschen(task_id, author_ref=AUTOR)

    def veroeffentlicht(self, course_id: str) -> None:
        with self.harness.session_factory() as session, session.begin():
            session.add(CourseFactoryPublication(
                id=str(uuid4()), job_id=str(uuid4()), attempt_id=str(uuid4()), attempt_number=1,
                course_id=course_id, draft_hash="a" * 64, learnhouse_revision=1,
                confirmation_ref="c", readback_evidence_ref="r",
            ))

    def ruf(self, method: str, pfad: str, **kwargs: Any) -> Any:
        return self.client.request(method, PFAD + pfad, headers=kwargs.pop("headers", KOEPFE), **kwargs)

    def stand(self) -> dict[str, Any]:
        antwort = self.ruf("GET", f"/{self.course_id}")
        assert antwort.status_code == 200, antwort.text
        return antwort.json()

    def ansehen(self, task_id: str, **params: Any) -> dict[str, Any]:
        antwort = self.ruf("GET", f"/{self.course_id}/aufgaben/{task_id}", params=params)
        assert antwort.status_code == 200, antwort.text
        return antwort.json()

    def zurueck(self, task_id: str, number: Any, based_on: Any, **angaben: Any) -> Any:
        return self.ruf("POST", f"/{self.course_id}/aufgaben/{task_id}/zurueckholen",
                        json={"number": number, "based_on": based_on, **angaben})

    def nummern(self, task_id: str) -> list[int]:
        return [f["number"] for f in self.store.fassungen(task_id)]


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    harness = ApiHarness(tmp_path)
    monkeypatch.setenv("LEARNING_DATABASE_URL", f"sqlite:///{tmp_path / 'api.db'}")
    monkeypatch.setenv("LEARNHOUSE_LEARNING_SERVICE_KEY", SCHLUESSEL)
    monkeypatch.setenv(SERVICE_KEY_ENV, SERVICE_KEY)
    monkeypatch.setenv("LEARNING_PUBLIC_API_URL", BASIS)
    monkeypatch.setattr(kursseite_routes, "_artifact_store", lambda _factory: _FakeArtifacts())
    text = f"Mit {BEFEHL} pruefen Sie, ob eine Datei existiert."
    with harness.session_factory() as session, session.begin():
        session.add(LearningSourceChunk(
            id=str(uuid4()), source_id=harness.ready_source, source_revision=1, ordinal=0,
            content=text, content_hash=sha256(text.encode()), locator={"page": 1},
            locator_hash=sha256(b"page1"), metadata_json={},
        ))
    werkstatt_routes._runtime.cache_clear()
    yield Env(harness, TestClient(runtime_api.app, raise_server_exceptions=False))
    werkstatt_routes._runtime.cache_clear()
    runtime_api.app.dependency_overrides.clear()


def _wege(course_id: str, task_id: str) -> list[tuple[str, str, dict[str, Any] | None]]:
    return [
        ("POST", "/bestand", {"course_ids": [course_id]}),
        ("GET", f"/{course_id}", None),
        ("GET", f"/{course_id}/aufgaben/{task_id}", None),
        ("POST", f"/{course_id}/aufgaben/{task_id}/zurueckholen", {"number": 1, "based_on": 1}),
        ("PUT", f"/{course_id}/fach", {"fach": "mathe"}),
        ("GET", f"/{course_id}/uebernahme", None),
        ("POST", f"/{course_id}/uebernahme", {"fach": "mathe"}),
    ]


def _fehler(antwort: Any) -> tuple[int, str]:
    assert antwort.json()["message"]
    return antwort.status_code, antwort.json()["code"]


# who may call


def test_ohne_schluessel_oder_person_geht_kein_weg(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz())
    for method, pfad, body in _wege(env.course_id, task_id):
        for koepfe, erwartet in (
            ({"X-Learning-Actor": PERSON}, 403),
            ({**KOEPFE, DIENST: "x" * 40}, 403),
            ({**headers(), "X-Werkstatt-Author": AUTOR}, 403),
            ({DIENST: SCHLUESSEL}, 400),
        ):
            antwort = env.ruf(method, pfad, headers=koepfe, **({"json": body} if body else {}))
            assert antwort.status_code == erwartet, (method, pfad, koepfe)
    assert env.nummern(task_id) == [1]
    assert env.store.kurs(env.course_id)["fach"] == "terminal"


def test_antwort_nennt_keine_person(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz(), quiz(prompt="Welcher Befehl zeigt die Hilfe?"))
    anderer = str(uuid4())
    env.veroeffentlicht(anderer)
    wege = [*_wege(env.course_id, task_id)[:3], *_wege(anderer, task_id)[5:]]
    wege += [
        ("POST", f"/{env.course_id}/aufgaben/{task_id}/zurueckholen", {"number": 1, "based_on": based_on})
        for based_on in (2, 1)  # done, then a conflict
    ]
    wege.append(("PUT", f"/{env.course_id}/fach", {"fach": "mathe"}))
    stati = []
    for method, pfad, body in wege:
        antwort = env.ruf(method, pfad, **({"json": body} if body else {}))
        stati.append(antwort.status_code)
        for verboten in (PERSON, AUTOR, "author_ref", "owner_ref", SCHLUESSEL):
            assert verboten not in antwort.text, (method, pfad)
    assert stati == [200, 200, 200, 200, 201, 200, 409, 200]


@pytest.mark.parametrize(("pfad", "body"), [
    ("/bestand", {"course_ids": ["k"] * 501}),
    ("/bestand", {"course_ids": "k"}),
    ("/bestand", {"course_ids": [1]}),
    ("/bestand", {"course_ids": [], "rolle": "admin"}),
    ("/{kurs}/aufgaben/{aufgabe}/zurueckholen", {"number": 1}),
    ("/{kurs}/aufgaben/{aufgabe}/zurueckholen", {"number": "1", "based_on": 1}),
    ("/{kurs}/aufgaben/{aufgabe}/zurueckholen", {"number": True, "based_on": 1}),
    ("/{kurs}/aufgaben/{aufgabe}/zurueckholen", {"number": 0, "based_on": 1}),
    ("/{kurs}/aufgaben/{aufgabe}/zurueckholen", {"number": 1, "based_on": 1, "author_ref": "x"}),
    ("/{kurs}/fach", {"fach": "kochen"}),
    ("/{kurs}/fach", {}),
    ("/{kurs}/uebernahme", {}),
    ("/{kurs}/uebernahme", {"fach": "mathe", "course_id": "x"}),
])
def test_ungueltiger_koerper_wird_abgelehnt(env: Env, pfad: str, body: dict[str, Any]) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz())
    antwort = env.ruf("PUT" if pfad.endswith("/fach") else "POST",
                      pfad.format(kurs=env.course_id, aufgabe=task_id), json=body)
    assert _fehler(antwort) == (400, "invalid_request")  # as the whole API answers invalid input
    assert env.nummern(task_id) == [1]


# courses


def test_bestand_trennt_werkstatt_und_uebernehmbar(env: Env) -> None:
    env.kurs()
    env.veroeffentlicht(env.course_id)  # taken over already: not offered again
    alt, fremd = str(uuid4()), str(uuid4())
    env.veroeffentlicht(alt)
    antwort = env.ruf("POST", "/bestand", json={"course_ids": [alt, env.course_id, fremd]})
    assert antwort.status_code == 200
    assert antwort.json() == {"werkstatt": [env.course_id], "uebernehmbar": [alt]}
    assert env.ruf("POST", "/bestand", json={"course_ids": []}).json() == {"werkstatt": [], "uebernehmbar": []}
    assert env.ruf("POST", "/bestand", json={"course_ids": ["k"] * 500}).status_code == 200


def test_kursstand(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz())
    assert env.stand() == {
        "course_id": env.course_id, "titel": "Beispielkurs", "fach": "terminal", "quellen_bereit": True,
        "grobentwurf": None,
        "kapitel": [{"titel": "Kapitel 1", "aufgaben": [{
            "task_id": task_id, "nummer": 1, "titel": "Dateien prüfen", "art": "quiz",
            "zustand": "geprueft", "fassung": 1,
        }]}],
        "geloescht": [],
    }


def test_lesen_mit_nicht_bereiten_quellen(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz(lektion=LEKTION))
    with env.harness.session_factory() as session, session.begin():
        session.get(LearningSourceRevision, (env.harness.ready_source, 1)).status = "failed"
    vorher = env.store.kurs(env.course_id)
    assert env.stand()["quellen_bereit"] is False
    assert env.ansehen(task_id)["befunde"] == [{"text": _TEXTE["quellen_nicht_bereit"], "blockiert": True}]
    assert env.store.kurs(env.course_id) == vorher  # reading pins nothing


def test_unbekannter_kurs_ist_404(env: Env) -> None:
    for method, pfad, body in _wege(str(uuid4()), str(uuid4()))[1:5]:
        antwort = env.ruf(method, pfad, **({"json": body} if body else {}))
        assert _fehler(antwort) == (404, "kurs_unbekannt"), (method, pfad)


def test_fach_wechsel_prueft_neu(env: Env) -> None:
    env.kurs()
    # A code block without a shell is only wrong in a terminal course.
    env.aufgabe(quiz(prompt="Was gibt das aus?\n\n```text\n1 + 1\n```"))
    assert env.stand()["kapitel"][0]["aufgaben"][0]["zustand"] == "blockiert"
    antwort = env.ruf("PUT", f"/{env.course_id}/fach", json={"fach": "mathe"})
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["fach"] == "mathe"
    assert antwort.json()["kapitel"][0]["aufgaben"][0]["zustand"] == "geprueft"
    assert antwort.json() == env.stand()


# one task


def test_aufgabe_ansehen(env: Env) -> None:
    env.kurs()
    env.loeschen(env.aufgabe(quiz(), summary="Weg"))
    env.aufgabe(quiz(), summary="Davor")
    task_id = env.aufgabe(quiz(lektion=LEKTION), quiz(correct_option_ids=["b"]))
    neueste = env.ansehen(task_id)
    url = neueste.pop("ansicht_url")
    assert url.startswith(BASIS + "/lernsequenz-ansicht/")
    assert ansicht_lesen(url.rsplit("/", 1)[1]) == (task_id, 2)
    gespeichert = env.store.fassungen(task_id)
    assert neueste == {
        "task_id": task_id, "titel": "Dateien prüfen", "nummer": 2, "geloescht": False, "neueste": 2,
        "fassung": 2, "art": "quiz", "loesung": "Richtig: Get-Date", "lektion": None, "befunde": [],
        "fassungen": [
            {"number": n, "art": "neu", "reason": f"Grund {n}", "created_at": gespeichert[n - 1]["created_at"]}
            for n in (2, 1)
        ],
    }
    erste = env.ansehen(task_id, fassung=1)
    assert (erste["fassung"], erste["neueste"], erste["loesung"]) == (1, 2, "Richtig: Test-Path")
    assert erste["lektion"] == f"{LEKTION['title']}\n\n{LEKTION['body']}"
    assert ansicht_lesen(erste["ansicht_url"].rsplit("/", 1)[1]) == (task_id, 1)
    fehlt = env.ruf("GET", f"/{env.course_id}/aufgaben/{task_id}", params={"fassung": 9})
    assert _fehler(fehlt) == (404, "fassung_unbekannt")


def test_befunde_gehoeren_zur_angezeigten_fassung(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz(**ALLE_BIS_AUF_EINE), quiz())
    assert env.ansehen(task_id)["befunde"] == []
    assert env.ansehen(task_id, fassung=1)["befunde"] == [{"text": _TEXTE["quiz_all_but_one"], "blockiert": True}]


def test_idee_ohne_fassung(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe()
    assert env.ansehen(task_id) == {
        "task_id": task_id, "titel": "Dateien prüfen", "nummer": 1, "geloescht": False, "neueste": None,
        "fassung": None, "art": None, "ansicht_url": None, "loesung": None, "lektion": None, "befunde": [],
        "fassungen": [],
    }
    fehlt = env.ruf("GET", f"/{env.course_id}/aufgaben/{task_id}", params={"fassung": 1})
    assert _fehler(fehlt) == (404, "fassung_unbekannt")


def test_geloeschte_aufgabe_ansehen(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz())
    env.loeschen(task_id)
    aufgabe = env.ansehen(task_id)
    assert (aufgabe["geloescht"], aufgabe["nummer"], aufgabe["fassung"]) == (True, None, 1)
    assert aufgabe["loesung"] == "Richtig: Test-Path"
    # The embedded view refuses deleted tasks, so there is no link that would only show that.
    assert aufgabe["ansicht_url"] is None


def test_unlesbare_fassung_bleibt_ansehbar(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe({"kind": "quiz", "prompt": "Ohne Optionen"}, quiz())
    alt = env.ansehen(task_id, fassung=1)
    assert (alt["fassung"], alt["ansicht_url"], alt["loesung"], alt["lektion"]) == (1, None, None, None)
    assert alt["befunde"] == [{"text": _TEXTE["inhalt_ungueltig"], "blockiert": True}]
    assert env.ansehen(task_id)["befunde"] == []


def test_befehl_ohne_antwort_ist_unlesbar_und_kein_fehler(env: Env) -> None:
    env.kurs()
    leer = {
        "kind": "cloze", "prompt": "Ergänzen Sie den Befehl.", "concept_ids": ["k1"], "shell": "powershell",
        "template": "{{b1}} Dokumente", "blanks": [{"blank_id": "b1", "accepted": [" "]}],
    }
    task_id = env.aufgabe(leer)
    aufgabe = env.ansehen(task_id)
    assert (aufgabe["fassung"], aufgabe["ansicht_url"], aufgabe["loesung"]) == (1, None, None)
    assert aufgabe["befunde"] == [
        {"text": f"{_TEXTE['inhalt_ungueltig']} {_TEXTE['cloze_blank_empty']}", "blockiert": True}]
    assert env.stand()["kapitel"][0]["aufgaben"][0]["zustand"] == "blockiert"
    env.loeschen(task_id)
    assert env.zurueck(task_id, 1, 1).status_code == 200


@pytest.mark.parametrize("name, wert, grund", [
    ("LEARNING_PUBLIC_API_URL", "", "public API URL"), (SERVICE_KEY_ENV, "zu-kurz-erfunden", "service key"),
])
def test_ohne_adresse_oder_schluessel_ist_503_und_steht_im_protokoll(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str, wert: str, grund: str,
) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz())
    env.ansehen(task_id)
    assert [r for r in caplog.records if r.name == kursseite_routes.__name__] == []
    monkeypatch.setenv(name, wert)
    antwort = env.ruf("GET", f"/{env.course_id}/aufgaben/{task_id}")
    assert _fehler(antwort) == (503, "dependency_unavailable")
    (eintrag,) = [r for r in caplog.records if r.name == kursseite_routes.__name__]
    assert eintrag.levelname == "WARNING" and grund in eintrag.getMessage()
    assert "zu-kurz-erfunden" not in str(vars(eintrag)) and BASIS not in str(vars(eintrag))


def test_aufgabe_eines_anderen_kurses_ist_404(env: Env) -> None:
    env.kurs()
    fremd = env.aufgabe(quiz(), course_id=env.kurs(str(uuid4())))
    for task_id in (fremd, str(uuid4())):
        assert _fehler(env.ruf("GET", f"/{env.course_id}/aufgaben/{task_id}")) == (404, "aufgabe_unbekannt")
        assert _fehler(env.zurueck(task_id, 1, 1)) == (404, "aufgabe_unbekannt")
    assert env.nummern(fremd) == [1]


# bringing back


def test_person_steht_an_der_fassung(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz(**ALLE_BIS_AUF_EINE), quiz())
    antwort = env.zurueck(task_id, 1, 2)
    assert (antwort.status_code, antwort.json()) == (200, {"fassung": 3})
    neu = env.store.neueste(task_id)
    assert (neu["author_ref"], neu["art"], neu["based_on"]) == (PERSON, "zurueckgeholt", 2)
    assert neu["content"] == quiz(**ALLE_BIS_AUF_EINE)
    assert [b["code"] for b in neu["findings"]] == ["quiz_all_but_one"]  # checked anew


def test_zurueckholen_mit_alter_basis_ist_409(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz(), quiz(prompt="Welcher Befehl zeigt die Hilfe?"))
    assert env.zurueck(task_id, 1, 2).status_code == 200
    for based_on in (2, 1, None):  # the second click, an older page, a page that saw an idea
        antwort = env.zurueck(task_id, 1, based_on)
        assert _fehler(antwort) == (409, "konflikt")
        assert antwort.json()["neueste"] == 3
    assert _fehler(env.zurueck(task_id, None, None)) == (409, "konflikt")
    assert env.nummern(task_id) == [1, 2, 3]


@pytest.mark.parametrize("lesung", [1, 2])
def test_gleichzeitiger_zweiter_klick_ist_ein_konflikt(
    env: Env, monkeypatch: pytest.MonkeyPatch, lesung: int,
) -> None:
    """Another request stores its version after this one has read the newest number: `lesung` 1 is
    noticed by the check before the write, 2 only by the unique key."""
    env.kurs()
    task_id = env.aufgabe(quiz(), quiz(prompt="Welcher Befehl zeigt die Hilfe?"))
    echt, aufrufe = store_modul._newest, []

    def newest(session: Any, gesucht: str) -> Any:
        ergebnis = echt(session, gesucht)
        aufrufe.append(gesucht)
        if len(aufrufe) == lesung:
            env.store.fassung_anlegen(task_id, content=quiz(), based_on=2, author_ref=AUTOR, reason="r",
                                      art="zurueckgeholt", findings=[])
        return ergebnis

    monkeypatch.setattr(store_modul, "_newest", newest)
    antwort = env.zurueck(task_id, 1, 2)
    assert _fehler(antwort) == (409, "konflikt")
    assert antwort.json()["neueste"] == 3
    assert env.nummern(task_id) == [1, 2, 3]


def test_geloeschte_idee_zurueckholen(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe()
    env.loeschen(task_id)
    assert env.stand()["geloescht"] == [{"task_id": task_id, "titel": "Dateien prüfen", "fassung": None}]
    assert _fehler(env.zurueck(task_id, 1, None)) == (404, "fassung_unbekannt")
    antwort = env.zurueck(task_id, None, None)
    assert (antwort.status_code, antwort.json()) == (200, {"fassung": None})
    assert env.stand()["geloescht"] == []
    assert env.nummern(task_id) == []


def test_geloeschte_aufgabe_zurueckholen(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz())
    env.loeschen(task_id)
    assert env.zurueck(task_id, 1, 1).json() == {"fassung": 2}
    assert env.stand()["kapitel"][0]["aufgaben"][0]["fassung"] == 2
    assert _fehler(env.zurueck(task_id, 1, 1)) == (409, "konflikt")


def test_inzwischen_geloeschte_aufgabe_bleibt_geloescht(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz(), quiz())
    env.loeschen(task_id)
    antwort = env.zurueck(task_id, 1, 2, geloescht=False)  # the page still showed it
    assert _fehler(antwort) == (409, "konflikt")
    assert antwort.json()["neueste"] == 2
    assert env.nummern(task_id) == [1, 2] and env.ansehen(task_id)["geloescht"] is True
    assert env.zurueck(task_id, 1, 2, geloescht=True).json() == {"fassung": 3}
    assert _fehler(env.zurueck(task_id, 1, 3, geloescht=True)) == (409, "konflikt")
    for ohne in ({}, {"geloescht": None}):  # a page that does not say what it saw
        env.loeschen(task_id)
        assert env.zurueck(task_id, 1, env.nummern(task_id)[-1], **ohne).status_code == 200
        assert env.ansehen(task_id)["geloescht"] is False


def test_unbekannte_fassung_zurueckholen(env: Env) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz())
    for number in (9, None):  # a task with content only comes back as one of its versions
        assert _fehler(env.zurueck(task_id, number, 1)) == (404, "fassung_unbekannt")
    assert env.nummern(task_id) == [1]


@pytest.mark.parametrize("state", ["queued", "running"])
def test_zurueckholen_waehrend_gebaut_wird(env: Env, state: str) -> None:
    env.kurs()
    task_id, andere = env.aufgabe(quiz(), quiz()), env.aufgabe(quiz(), quiz())
    auftrag = env.store.auftrag_anlegen(env.course_id, kind="ausformulieren", input={}, task_id=task_id)
    with env.harness.session_factory() as session, session.begin():
        session.execute(update(WerkstattAuftrag).values(state=state))
    assert _fehler(env.zurueck(task_id, 1, 2)) == (409, "wird_gebaut")
    assert env.nummern(task_id) == [1, 2]
    assert env.zurueck(andere, 1, 2).status_code == 200
    env.store.auftrag_fehler(auftrag["id"], "abgebrochen")
    assert env.zurueck(task_id, 1, 2).status_code == 200


def test_auftrag_waehrend_der_pruefung_haelt_das_zurueckholen_auf(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.kurs()
    task_id = env.aufgabe(quiz(), quiz())
    echt = kursseite_routes.aktuelle_befunde

    def waehrenddessen(*args: Any, **kwargs: Any) -> Any:
        env.store.auftrag_anlegen(env.course_id, kind="ausformulieren", input={}, task_id=task_id)
        return echt(*args, **kwargs)

    monkeypatch.setattr(kursseite_routes, "aktuelle_befunde", waehrenddessen)
    assert _fehler(env.zurueck(task_id, 1, 2)) == (409, "wird_gebaut")
    assert env.nummern(task_id) == [1, 2]


def test_zurueckholen_ohne_moegliche_pruefung(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def zeitlimit(_rechnung: str, **_k: Any) -> float:
        raise NachrechnenFehler("zeitlimit")

    monkeypatch.setattr(pruefung, "nachrechnen", zeitlimit)
    env.kurs(fach="mathe")
    zahl = {"kind": "number", "prompt": "Berechnen Sie die Summe von 2 und 3.", "concept_ids": ["k1"],
            "value": 5.0, "rechnung": "2+3"}
    task_id = env.aufgabe(zahl, quiz())
    assert env.zurueck(task_id, 1, 2).json() == {"fassung": 3}
    assert env.ansehen(task_id)["befunde"] == [{"text": _TEXTE["pruefung_nicht_moeglich"], "blockiert": True}]


# taking over


def test_uebernahme_vorschau_und_uebernehmen(env: Env) -> None:
    env.veroeffentlicht(env.course_id)
    vorschau = env.ruf("GET", f"/{env.course_id}/uebernahme")
    assert vorschau.status_code == 200, vorschau.text
    assert vorschau.json() == {
        "titel": "Veroeffentlicht", "ohne": [], "lektionen_ohne": [],
        "mit": [{"activity_id": "a1", "kapitel": "Kapitel", "art": "quiz",
                 "text": "Welcher Befehl prueft eine Datei?"}],
    }
    assert env.ruf("GET", f"/{env.course_id}").status_code == 404  # looking takes nothing over
    antwort = env.ruf("POST", f"/{env.course_id}/uebernahme", json={"fach": "consulting"})
    assert antwort.status_code == 201, antwort.text
    assert antwort.json() == {
        "aufgaben": 1, "kapitel": 1, "uebersprungen": 0, "uebersprungen_details": [],
        "lektionen_verloren": [], "pruefung_uebersprungen": True,  # the draft's source does not exist here
    }
    stand = env.stand()
    assert (stand["fach"], stand["titel"]) == ("consulting", "Veroeffentlicht")
    [aufgabe] = stand["kapitel"][0]["aufgaben"]
    assert env.store.neueste(aufgabe["task_id"])["author_ref"] == PERSON
    for nochmal in (env.ruf("GET", f"/{env.course_id}/uebernahme"),
                    env.ruf("POST", f"/{env.course_id}/uebernahme", json={"fach": "mathe"})):
        assert _fehler(nochmal) == (409, "schon_uebernommen")
    assert env.stand()["fach"] == "consulting"


def test_gleichzeitige_uebernahme_ist_schon_uebernommen(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def anderer_war_schneller(*_a: Any, **_k: Any) -> int:
        # The other request commits after this one has looked for the course.
        env.kurs()
        raise IntegrityError("INSERT", {}, Exception("unique"))

    env.veroeffentlicht(env.course_id)
    monkeypatch.setattr(type(env.store), "uebernahme_anwenden", anderer_war_schneller)
    antwort = env.ruf("POST", f"/{env.course_id}/uebernahme", json={"fach": "mathe"})
    assert _fehler(antwort) == (409, "schon_uebernommen")


def test_uebernahme_aendert_learnhouse_nicht(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    gerufen: list[str] = []
    monkeypatch.setattr(werkstatt_routes, "build_learnhouse_http_gateway", lambda: gerufen.append("gateway"))
    monkeypatch.setattr(werkstatt_routes, "_learnhouse", lambda: gerufen.append("learnhouse"))
    env.veroeffentlicht(env.course_id)
    assert env.ruf("GET", f"/{env.course_id}/uebernahme").status_code == 200
    assert env.ruf("POST", f"/{env.course_id}/uebernahme", json={"fach": "mathe"}).status_code == 201
    assert env.ruf("PUT", f"/{env.course_id}/fach", json={"fach": "terminal"}).status_code == 200
    [aufgabe] = env.stand()["kapitel"][0]["aufgaben"]
    assert env.zurueck(aufgabe["task_id"], 1, 1).status_code == 200
    assert gerufen == [] and env.harness.learnhouse.calls == []
    assert env.store.freigaben(env.course_id) == []


def test_uebernahme_ohne_veroeffentlichung_oder_lesbaren_entwurf(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    class Kaputt:
        def read_stage_output(self, *_a: Any, **_k: Any) -> dict[str, Any]:
            raise ValueError("hash")

    def beide() -> list[tuple[int, str]]:
        return [_fehler(env.ruf("GET", f"/{env.course_id}/uebernahme")),
                _fehler(env.ruf("POST", f"/{env.course_id}/uebernahme", json={"fach": "mathe"}))]

    assert beide() == [(404, "nicht_veroeffentlicht")] * 2
    env.veroeffentlicht(env.course_id)
    monkeypatch.setattr(kursseite_routes, "_artifact_store", lambda _factory: Kaputt())
    assert beide() == [(502, "entwurf_nicht_lesbar")] * 2
    assert env.ruf("GET", f"/{env.course_id}").status_code == 404
