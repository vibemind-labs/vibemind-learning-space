"""MCP-Server einer Gesprächsrunde über stdio: `python -m spaces.learning.claw.runde.server`.

Die Kommandozeile startet ihn für genau eine Runde. Kurs, Runde und Marke kommen aus der Umgebung, der
Dienstschlüssel aus der Datei in `LEARNING_CLAW_ENV_FILE`. stdout gehört dem Protokoll.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from ..learning_client import nur_in_runde
from ..server import _load_env_fallback, require_service_key
from .werkzeuge import SERVER, WERKZEUGE, bilder_lesen, umgebung_lesen


def _mcp_server() -> Any:
    try:  # wie in claw/server.py: neuere Fassungen des mcp-Pakets heißen anders
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        from mcp.server.fastmcp import FastMCP

        return FastMCP(SERVER)
    return MCPServer(SERVER)


class _OhneInhalt(logging.Filter):
    """stderr landet in einer Datei der Kommandozeile. Die Bibliothek schreibt bei einer unlesbaren Anfrage Teile
    davon hin; übrig bleibt, woher die Meldung kam."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "root" or record.name.split(".")[0] == "mcp":
            record.msg, record.args = f"{record.levelname} aus {record.module}:{record.lineno}", ()
            record.exc_info = record.exc_text = record.stack_info = None
        return True


def main() -> None:
    nur_in_runde()
    _load_env_fallback()
    require_service_key()
    try:
        umgebung_lesen(os.environ)
        bilder_lesen(os.environ)
    except ValueError as fehler:
        raise SystemExit(str(fehler)) from None
    server = _mcp_server()
    for werkzeug in WERKZEUGE:
        server.tool()(werkzeug)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # nennt sonst jede Adresse
    for ausgabe in logging.getLogger().handlers:
        ausgabe.addFilter(_OhneInhalt())
    server.run()


if __name__ == "__main__":
    main()
