"""KI-Sperre der Huelle gegen das echte Learning: eine offene Pruefung haelt sie auch nach einem Neustart."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from spaces.learning.huelle.bruecke import Bruecke
from spaces.learning.huelle.einstellung import einstellung_lesen
from spaces.learning.huelle.sperre import Sperre
from spaces.learning.services.adaptive_engine.session_service import (
    AdaptiveSessionService, AnswerCommand, SessionStartCommand,
)
from spaces.learning.tests.e2e.test_eine_lernlogik import P, Uhr, _store
from spaces.learning.tests.huelle.test_bruecke import FakePenEcho, als


class EchtesLearning:
    """Die Aufrufe der Bruecke, beantwortet vom Sitzungsdienst selbst (ohne Netz)."""

    def __init__(self, service: AdaptiveSessionService) -> None:
        self._service = service

    def rufe(self, tool: str, event_type: str, *, actor_id: str, **kw: Any) -> dict[str, Any]:
        del event_type
        payload = kw.get("payload") or {}
        if tool == "learning_course_overview":
            return self._service.ueberblick(course_id=kw["course_id"], actor_id=actor_id, **payload)
        if tool == "learning_session_start":
            turn = self._service.start(SessionStartCommand(course_id=kw["course_id"], actor_id=actor_id, **payload))
        elif tool == "learning_task_next":
            turn = self._service.current(kw["session_id"], actor_id=actor_id)
        elif tool == "learning_task_list":
            liste = self._service.aufgabenliste(kw["session_id"], actor_id=actor_id)
            return {"aufgaben": [e.model_dump(mode="json") for e in liste],
                    "session": self._service.current(kw["session_id"], actor_id=actor_id).model_dump(mode="json")}
        else:
            raise AssertionError(tool)
        return {"session": turn.model_dump(mode="json")}


def _huelle(service: AdaptiveSessionService, kurs: str) -> tuple[TestClient, Sperre]:
    einstellung = einstellung_lesen({
        "LEARNING_HUELLE_BASIS": "https://lernen.example.test",
        "LEARNING_HUELLE_FLAECHE_BASIS": "https://lernen.example.test:8443",
        "LEARNING_HUELLE_PENECHO_STATE": "/tmp/state",
        "LEARNING_HUELLE_API_URL": "http://learning-api.test",
        "LEARNHOUSE_LEARNING_SERVICE_KEY": "k" * 40,
        "LEARNING_HUELLE_ACTOR": P,
        "LEARNING_HUELLE_KURSE": json.dumps([{"course_id": kurs, "titel": "Testkurs"}]),
    })
    sperre = Sperre()
    http = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500)))
    bruecke = Bruecke(einstellung, EchtesLearning(service), FakePenEcho(), sperre, http)  # type: ignore[arg-type]
    return als(TestClient(bruecke), P), sperre


@pytest.mark.parametrize("herkunft", ["browser", "agent"])
def test_offene_pruefung_haelt_die_sperre_nach_neustart(tmp_path: Path, herkunft: str) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory)
    pruefung = service.start(SessionStartCommand(
        course_id=kurs, actor_id=P, mode="exam", blueprint={"item_count": 1}, herkunft=herkunft))
    client, sperre = _huelle(service, kurs)  # eben gestartet: keine Sitzung gemerkt
    try:
        assert client.post(f"/lernen/api/kurse/{kurs}/oeffnen").status_code == 200
        assert sperre.gesperrt() is True
        # Pruefung zu Ende: die KI hilft beim Ueben wieder.
        service.answer(AnswerCommand(
            session_id=pruefung.session_id, actor_id=P, expected_session_revision=pruefung.session_revision,
            answer={"choice_id": "y"}))
        assert client.post(f"/lernen/api/kurse/{kurs}/oeffnen").status_code == 200
        assert sperre.gesperrt() is False
    finally:
        client.app.beenden()
        engine.dispose()


def test_abgebrochene_pruefung_gibt_die_ki_nach_24_stunden_frei(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    uhr = Uhr()
    service = AdaptiveSessionService(factory, clock=uhr)
    pruefung = service.start(SessionStartCommand(
        course_id=kurs, actor_id=P, mode="exam", blueprint={"item_count": 2}, herkunft="browser"))
    client, sperre = _huelle(service, kurs)
    try:
        r = client.post(f"/lernen/api/kurse/{kurs}/oeffnen")
        assert r.status_code == 200 and sperre.gesperrt() is True
        weiter = f"/lernen/api/sitzungen/{r.json()['turn']['session_id']}/weiter"
        uhr.t += timedelta(hours=23)
        assert client.post(weiter).status_code == 200
        assert sperre.gesperrt() is True
        # Die laufende Huelle hat die Pruefung noch gemerkt.
        uhr.t += timedelta(hours=1)
        assert client.post(weiter).status_code == 200
        assert sperre.gesperrt() is False
        # Wird sie doch fortgesetzt, sperrt sie wieder.
        service.answer(AnswerCommand(
            session_id=pruefung.session_id, actor_id=P, expected_session_revision=pruefung.session_revision,
            answer={"choice_id": "y"}))
        assert client.post(weiter).status_code == 200
        assert sperre.gesperrt() is True
    finally:
        client.app.beenden()
        engine.dispose()
