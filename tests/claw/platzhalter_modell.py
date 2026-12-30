"""Ein Platzhalter für den Modell-Dienst auf 127.0.0.1: eine Werkzeugrunde, dann Text. Kein Modell.

Er merkt sich jede Anfrage, damit Tests sehen, was die Kommandozeile wirklich schickt.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

VORHER = "Ich sehe mir den Kurs an."
ANTWORT = ("Der Kurs hat ", "zwei Aufgaben.")


class Platzhalter(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, werkzeug: str, status: int = 200, angaben: dict[str, Any] | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Antwort)
        self.werkzeug, self.status, self.angaben = werkzeug, status, angaben or {}
        self.anfragen: list[dict[str, Any]] = []

    @property
    def adresse(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class _Antwort(BaseHTTPRequestHandler):
    server: Platzhalter

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_HEAD(self) -> None:
        self._senden(200, "application/json", b"")

    def do_GET(self) -> None:
        self._senden(404, "application/json", b"{}")

    def do_POST(self) -> None:
        rumpf = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path.split("?")[0] != "/v1/messages":
            self._senden(404, "application/json", b"{}")
            return
        self.server.anfragen.append(rumpf)
        if self.server.status != 200:
            art = {401: "authentication_error", 429: "rate_limit_error"}.get(self.server.status, "api_error")
            fehler = {"type": "error", "error": {"type": art, "message": "GEHEIMER-FEHLERTEXT"}}
            self._senden(self.server.status, "application/json", json.dumps(fehler).encode())
            return
        self._senden(200, "text/event-stream", b"".join(
            f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in self._ereignisse(rumpf)))

    def _ereignisse(self, rumpf: dict[str, Any]) -> Iterator[dict[str, Any]]:
        fertig = any(teil.get("type") == "tool_result" for teil in teile(rumpf))
        yield {"type": "message_start", "message": {
            "id": f"msg_{len(self.server.anfragen)}", "type": "message", "role": "assistant",
            "model": rumpf["model"], "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}}}
        yield from _block(0, {"type": "text", "text": ""}, "text_delta", "text", ANTWORT if fertig else (VORHER,))
        if not fertig:
            yield from _block(1, {"type": "tool_use", "id": "toolu_1", "name": self.server.werkzeug, "input": {}},
                              "input_json_delta", "partial_json", (json.dumps(self.server.angaben),))
        yield {"type": "message_delta", "usage": {"output_tokens": 2},
               "delta": {"stop_reason": "end_turn" if fertig else "tool_use", "stop_sequence": None}}
        yield {"type": "message_stop"}

    def _senden(self, status: int, art: str, daten: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", art)
        self.send_header("Content-Length", str(len(daten)))
        self.end_headers()
        self.wfile.write(daten)


def _block(
    index: int, anfang: dict[str, Any], art: str, feld: str, stuecke: tuple[str, ...]
) -> Iterator[dict[str, Any]]:
    yield {"type": "content_block_start", "index": index, "content_block": anfang}
    for stueck in stuecke:
        yield {"type": "content_block_delta", "index": index, "delta": {"type": art, feld: stueck}}
    yield {"type": "content_block_stop", "index": index}


def teile(anfrage: dict[str, Any]) -> list[dict[str, Any]]:
    """Alle Teile aller Nachrichten einer Anfrage."""
    return [teil for nachricht in anfrage["messages"] if isinstance(nachricht["content"], list)
            for teil in nachricht["content"]]


@contextmanager
def platzhalter(
    werkzeug: str, status: int = 200, angaben: dict[str, Any] | None = None
) -> Iterator[Platzhalter]:
    server = Platzhalter(werkzeug, status, angaben)
    faden = threading.Thread(target=server.serve_forever, daemon=True)
    faden.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        faden.join(5)
