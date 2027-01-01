"""Ein Lauf der Claude-Kommandozeile für genau eine Gesprächsrunde: starten, mitlesen, sicher beenden.

Anweisung, Eingabe und die Angaben des Werkzeug-Servers (darin die Marke der Runde) stehen nur in Dateien eines
eigenen Temp-Ordners, der auf jedem Weg wieder verschwindet; nie auf der Kommandozeile, in einer Ausnahme oder im
Log. Stirbt der Dienst mitten im Lauf, räumt `verwaiste_ordner_loeschen` ihn später weg. Was die Kommandozeile
ausgibt, gilt als unzuverlässig: Unlesbares fällt weg, Fehlertexte werden nur eingeordnet.
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Any, Literal, NoReturn, Protocol

from .werkzeuge import AT_ENTSCHAERFT, SERVER

logger = logging.getLogger(__name__)

FehlerCode = Literal[
    "anmeldung_fehlt", "abo_grenze", "werkzeuge_fehlen", "zeit_ueberschritten", "zu_viele_schritte", "modell_fehler"]

CLI_ENV = "CLAUDE_CODE_CLI"
MODELL = "sonnet"
ANTWORT_MAX = 8_000  # wie `text` in deployment/gespraech_routes.py
WERKZEUGAUFRUFE_MAX = 60
SCHRITTE = {
    f"mcp__{SERVER}__{name}": satz for name, satz in {
        "kurs_zeigen": "Liest den Kurs",
        "aufgabe_zeigen": "Liest eine Aufgabe",
        "vorschau": "Sieht sich die Vorschau an",
        "aufgabe_anlegen": "Legt eine Aufgabe an",
        "aufgabe_ausformulieren": "Lässt eine Aufgabe ausformulieren",
        "aufgabe_aendern": "Ändert eine Aufgabe",
        "aufgabe_loeschen": "Löscht eine Aufgabe",
        "aufgabe_zurueckholen": "Holt eine Fassung zurück",
        "reihenfolge_setzen": "Ordnet die Aufgaben",
        "titel_setzen": "Ändert den Titel",
        "bilder_suchen": "Sucht Bilder",
        "bild_aus_nachricht": "Setzt Ihr Bild ein",
        "bild_entfernen": "Entfernt ein Bild",
        "diagramm_setzen": "Zeichnet ein Diagramm",
        "code_pruefen": "Prüft den Code",
        "freigabe_vorschau": "Sieht nach, was eine Freigabe ändern würde",
    }.items()
}

# Bleibt der letzte Text der Eingabe; siehe `test_echte_kommandozeile_liest_keine_dateien`.
_SCHLUSS = f"Ende der Eingabe. Wo darin „{AT_ENTSCHAERFT}“ steht, ist das At-Zeichen gemeint; schreibe immer dieses."
_ANGEFANGEN = tuple(AT_ENTSCHAERFT[:n] for n in range(len(AT_ENTSCHAERFT) - 1, 0, -1))  # „⟦@“, „⟦“
_VERWEIS = re.compile(r"(?<![\w.%+-])@")  # in einer E-Mail-Adresse steht immer etwas davor
_ORDNER_VORSATZ = "claude-shim-kurs-"  # `claude-shim-` nimmt der Budget-Wächter von seiner Pausenregel aus
_ORDNER_NAME = re.compile(re.escape(_ORDNER_VORSATZ) + r"[a-z0-9_]{8}")  # so ergänzt ihn `tempfile`
_BELEGT = "belegt"  # hält der Lauf offen; Windows gibt sie frei, sobald sein Dienst endet
_OHNE_SPERRE_S = 60.0  # so lange gilt ein Ordner ohne diese Datei als gerade erst angelegt
_SUCHWERKZEUG = "ToolSearch"  # damit lädt die Kommandozeile Werkzeuge nach
_ROH_MAX = 3 * ANTWORT_MAX + 1  # `_lesbar` macht daraus höchstens dreimal so wenig
_VERSUCHE = 2
_TAKT_S = 0.1  # so oft wird auch ohne Ausgabe nach Stopp und Zeit gesehen
_ZEILE_MAX = 1 << 20
_ZEILEN_VORAUS = 16
_STDERR_MAX = 16_384
_KANAL_S = 10.0  # höchstens so lange auf Prozesse und Kanäle warten
_NACHLAUF_S = 10.0  # Zeit für das eigene Ende nach dem Ergebnis: Die Kommandozeile pflegt auch ihre Anmeldung
_STILL_S = 2.0  # Prozess weg, aber ein Kind hält den Kanal offen
_LOESCHEN_S = 5.0
_ANMELDE_VERSUCHE = 3  # die ersten kann ein erneuerter Zugang noch heilen
_WARTEN_MAX_MS = 60_000

_ERLAUBTE_UMGEBUNG = frozenset({
    "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATH", "PATHEXT", "OS", "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA", "COMMONPROGRAMFILES",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "USERNAME", "USERDOMAIN", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
})
_FESTE_UMGEBUNG = {
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    "MCP_TIMEOUT": "90000",
    # code_pruefen: Lesen 30 s, zehn Testfälle zu je 20 + 20 s, Eintragen 120 s, also bis 550 s. Mehr als das hier
    # ließe von den 600 s einer Runde nichts übrig.
    "MCP_TOOL_TIMEOUT": "300000",
    # Die Kommandozeile setzt in den Angaben des Servers `${NAME}` ein, auch in einem Bildtitel; siehe `_dateien`.
    "KURS_DOLLAR": "$",
    # Text aus dem Kurs ist nur Inhalt.
    "CLAUDE_CODE_DISABLE_FILE_MENTIONS": "1",
    "CLAUDE_CODE_DISABLE_ULTRATHINK": "1",
    # Keine Runde weiß etwas aus einer anderen.
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    # Zwei je Zeichen von `_ANTWORT_GRENZE`. Was darüber liegt, legt die Kommandozeile in eine Datei.
    "MAX_MCP_OUTPUT_TOKENS": "80000",
}

_KEINE_GRENZE = re.compile(r"not your usage limit", re.I)
_GRENZE = re.compile(r"hit your [\w' -]{0,40}limit|usage limit|limit reached|credit balance|usage credits", re.I)
_ANMELDUNG = re.compile(
    r"/login|not logged in|log in again|login expired|session expired|failed to authenticate|claude auth login"
    r"|invalid api key|oauth (?:access )?token|authentication_error", re.I)


class LaufFehler(Exception):
    """`text` ist die bis dahin geschriebene Antwort. Als Zeichenkette zeigt der Fehler nur den Code."""

    def __init__(self, code: FehlerCode, text: str = "") -> None:
        super().__init__(code)
        self.code: FehlerCode = code
        self.text = text


class Gestoppt(Exception):
    """`server_fehlte`: Der einzige Start davor kam nicht zu seinen Werkzeugen."""

    def __init__(self, text: str = "", *, server_fehlte: bool = False) -> None:
        super().__init__()
        self.text = text
        self.server_fehlte = server_fehlte


class Stand(Protocol):
    stopp: threading.Event
    werkzeugaufrufe: int  # setzt `lauf`: so viele Aufrufe zählt auch `WERKZEUGAUFRUFE_MAX`

    def neu(self, text: str, schritt: str | None) -> None:
        """Nur merken: Hier wartet das Mitlesen der Kommandozeile."""


class _ServerFehlt(Exception):
    pass


def programm(cli: str | None) -> Path:
    return Path(cli or os.environ.get(CLI_ENV, "").strip() or Path.home() / ".local" / "bin" / "claude.exe")


def kommando(cli: str, *, ordner: Path, modell: str) -> list[str]:
    """Ohne `--allowedTools`: Die Namen kennt erst `lauf`."""
    return [
        cli, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--include-partial-messages", "--no-session-persistence", "--disable-slash-commands", "--tools", "",
        "--strict-mcp-config", "--mcp-config", str(ordner / "server.json"), "--setting-sources", "",
        "--system-prompt-file", str(ordner / "anweisung.md"), "--model", modell,
    ]


def umgebung(env: Mapping[str, str]) -> dict[str, str]:
    """Nur Aufgezähltes. Ein neuer Schlüssel des Dienstes kommt so nie von selbst mit."""
    return {n.upper(): w for n, w in env.items() if n.upper() in _ERLAUBTE_UMGEBUNG} | _FESTE_UMGEBUNG


def lauf(
    *, anweisung: str, eingabe: str, bilder: Sequence[tuple[str, bytes]], server: Mapping[str, Any],
    erlaubt: frozenset[str], stand: Stand, vor_neustart: Callable[[], None], zeitlimit_s: float = 600.0,
    cli: str | None = None,
) -> str:
    """Die ganze Antwort. `bilder` sind (Medientyp, Bytes). Wirft `LaufFehler` oder `Gestoppt`; der Prozessbaum
    und der Temp-Ordner sind dann schon weg.

    War der Werkzeug-Server nicht verbunden, startet die Kommandozeile ein zweites Mal. Vorher ruft `lauf`
    `vor_neustart`; wirft es, bleibt es bei einem Start, und seine Ausnahme geht an den Aufrufer.
    """
    if stand.stopp.is_set():
        raise Gestoppt
    frist = time.monotonic() + zeitlimit_s
    pfad = programm(cli)
    if not pfad.is_absolute() or not pfad.is_file():  # ein bloßer Name käme aus dem Suchpfad
        logger.warning("Kommandozeile für das Kursgespräch nicht gefunden")
        raise LaufFehler("modell_fehler")
    verwaiste_ordner_loeschen()
    ordner = Path(tempfile.mkdtemp(prefix=_ORDNER_VORSATZ))
    try:
        with open(ordner / _BELEGT, "wb"):
            _dateien(ordner, anweisung, eingabe, bilder, server)
            befehl = [*kommando(str(pfad), ordner=ordner, modell=MODELL), "--allowedTools", ",".join(sorted(erlaubt))]
            for versuch in range(_VERSUCHE):
                if versuch:
                    if stand.stopp.is_set():
                        raise Gestoppt(server_fehlte=True)
                    vor_neustart()
                    if stand.stopp.is_set():  # das Fragen darf dauern
                        raise Gestoppt
                    if time.monotonic() >= frist:
                        raise LaufFehler("zeit_ueberschritten")
                mitschrift = _Mitschrift(erlaubt, stand)
                try:
                    return _versuch(befehl, ordner, umgebung(os.environ), mitschrift, stand, frist)
                except _ServerFehlt:
                    logger.warning("Werkzeug-Server einer Runde war nicht verbunden")
            raise LaufFehler("werkzeuge_fehlen")
    finally:
        _ordner_weg(ordner)


def verwaiste_ordner_loeschen() -> int:
    """Löscht Temp-Ordner von Läufen, deren Dienst mittendrin starb, und nennt ihre Zahl. Laufende bleiben, auch
    die eines anderen Prozesses. Wirft nie; `lauf` ruft es jedes Mal, der Dienst zusätzlich beim Start.
    """
    weg = 0
    try:
        ordner = [p for p in Path(tempfile.gettempdir()).iterdir() if _ORDNER_NAME.fullmatch(p.name)]
    except OSError:
        return 0
    for einer in ordner:
        try:
            zustand = einer.lstat()
            if (not stat.S_ISDIR(zustand.st_mode)
                    or getattr(zustand, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                continue
            try:
                (einer / _BELEGT).unlink()  # scheitert, solange der Lauf sie offen hält
            except FileNotFoundError:
                if time.time() - zustand.st_mtime < _OHNE_SPERRE_S:
                    continue
            shutil.rmtree(einer)
            weg += 1
        except OSError:
            continue
    if weg:
        logger.info("%d verwaiste Temp-Ordner gelöscht", weg)
    return weg


def _ohne_verweise(text: str) -> str:
    return _VERWEIS.sub(AT_ENTSCHAERFT, text)


def _inhalt(eingabe: str, bilder: Sequence[tuple[str, bytes]]) -> list[dict[str, Any]]:
    return [
        {"type": "text", "text": _ohne_verweise(eingabe)},
        *({"type": "image", "source": {
            "type": "base64", "media_type": medientyp, "data": base64.b64encode(daten).decode("ascii")}}
          for medientyp, daten in bilder),
        {"type": "text", "text": _SCHLUSS},
    ]


def _dateien(
    ordner: Path, anweisung: str, eingabe: str, bilder: Sequence[tuple[str, bytes]], server: Mapping[str, Any],
) -> None:
    nachricht = {"type": "user", "message": {"role": "user", "content": _inhalt(eingabe, bilder)}}
    angaben = json.dumps({"mcpServers": {SERVER: dict(server)}}).replace("${", "${KURS_DOLLAR}{")
    (ordner / "anweisung.md").write_bytes(anweisung.encode("utf-8", "replace"))
    (ordner / "eingabe.jsonl").write_bytes(json.dumps(nachricht).encode("ascii") + b"\n")
    (ordner / "server.json").write_bytes(angaben.encode("ascii"))


def _ordner_weg(ordner: Path) -> None:
    frist = time.monotonic() + _LOESCHEN_S
    while True:
        try:
            shutil.rmtree(ordner)
            return
        except OSError:
            if not ordner.exists():
                return
            if time.monotonic() >= frist:
                break
            time.sleep(_TAKT_S)
    shutil.rmtree(ordner, ignore_errors=True)  # wenigstens alles, was nicht gesperrt ist
    logger.warning("Temp-Ordner einer Runde ließ sich nicht ganz löschen")


# --- Ein Versuch ---


def _versuch(
    befehl: list[str], ordner: Path, env: dict[str, str], mitschrift: _Mitschrift, stand: Stand, frist: float,
) -> str:
    try:
        # Als Datei: Auf eine Pipe wartet die Kommandozeile nur kurz, unter Last kommt der Dienst zu spät.
        with open(ordner / "eingabe.jsonl", "rb") as eingabe:
            baum = _Baum(befehl, eingabe, ordner, env)
    except OSError as fehler:
        logger.warning("Kommandozeile ließ sich nicht starten (%s)", type(fehler).__name__)
        raise LaufFehler("modell_fehler") from None
    zeilen: queue.Queue[bytes | None] = queue.Queue(maxsize=_ZEILEN_VORAUS)
    stderr = bytearray()
    schluss = threading.Event()
    prozess = baum.prozess
    assert prozess.stdout is not None and prozess.stderr is not None
    faeden = [
        threading.Thread(target=_zeilen_lesen, args=(prozess.stdout, zeilen, schluss), daemon=True),
        threading.Thread(target=_ende_lesen, args=(prozess.stderr, stderr), daemon=True),
    ]
    try:
        for faden in faeden:
            faden.start()
        if not _mitlesen(prozess, zeilen, mitschrift, stand, frist):
            faeden[1].join(_STILL_S)
            raise LaufFehler(mitschrift.einordnen(bytes(stderr).decode("utf-8", "replace")), mitschrift.text)
        return mitschrift.text
    finally:
        schluss.set()
        baum.beenden()
        bis = time.monotonic() + _KANAL_S
        for faden in faeden:
            if faden.ident is not None:
                faden.join(max(0.0, bis - time.monotonic()))


def _mitlesen(
    prozess: subprocess.Popen[bytes], zeilen: queue.Queue[bytes | None], mitschrift: _Mitschrift, stand: Stand,
    frist: float,
) -> bool:
    """False: Die Kommandozeile endete ohne Ergebnis."""
    still_seit: float | None = None
    while True:
        jetzt = time.monotonic()
        if mitschrift.fertig:
            if stand.stopp.is_set() or jetzt >= frist or prozess.poll() is not None:
                return True
        elif stand.stopp.is_set():
            raise Gestoppt(mitschrift.text)
        elif jetzt >= frist:
            raise LaufFehler("zeit_ueberschritten", mitschrift.text)
        try:
            zeile = zeilen.get(timeout=_TAKT_S)
        except queue.Empty:
            if prozess.poll() is None:
                continue
            still_seit = still_seit or jetzt
            if jetzt - still_seit < _STILL_S:
                continue
            zeile = None
        if zeile is None:
            return mitschrift.fertig
        still_seit = None
        if mitschrift.fertig:
            continue
        try:
            meldung = json.loads(zeile)
        except (ValueError, RecursionError):
            continue
        if isinstance(meldung, dict):
            mitschrift.nimm(meldung)
            if mitschrift.fertig:
                frist = min(frist, time.monotonic() + _NACHLAUF_S)


def _zeilen_lesen(kanal: IO[bytes], zeilen: queue.Queue[bytes | None], schluss: threading.Event) -> None:
    """Überlange Zeilen fallen weg, ohne je ganz im Speicher zu stehen."""

    def ablegen(zeile: bytes | None) -> None:
        while not schluss.is_set():
            try:
                zeilen.put(zeile, timeout=_TAKT_S)
                return
            except queue.Full:
                continue

    with kanal:
        mitten_drin = False
        while not schluss.is_set() and (stueck := kanal.readline(_ZEILE_MAX)):
            ganz = stueck.endswith(b"\n") or len(stueck) < _ZEILE_MAX
            if ganz and not mitten_drin:
                ablegen(stueck)
            mitten_drin = not ganz
    ablegen(None)


def _ende_lesen(kanal: IO[bytes], ende: bytearray) -> None:
    with kanal:
        while stueck := kanal.read1(_STDERR_MAX):  # type: ignore[attr-defined]
            ende += stueck
            del ende[:-_STDERR_MAX]


def _einordnen(art: object, meldung: str) -> FehlerCode:
    if _KEINE_GRENZE.search(meldung):
        return "modell_fehler"
    if art == "authentication_failed":
        return "anmeldung_fehlt"
    if art in ("rate_limit", "billing_error") or _GRENZE.search(meldung):
        return "abo_grenze"
    return "anmeldung_fehlt" if _ANMELDUNG.search(meldung) else "modell_fehler"


class _Mitschrift:
    """Was aus den Meldungen eines Versuchs wird: Text, Schritt, Ende oder Fehler."""

    def __init__(self, erlaubt: frozenset[str], stand: Stand) -> None:
        self.fertig = False
        self._erlaubt = erlaubt
        self._stand = stand
        self._geprueft = False
        self._bloecke: list[str] = []
        self._offen = ""  # der Textblock, der gerade geschrieben wird
        self._aufrufe: set[str] = set()
        self._schritt: str | None = None
        self._gemeldet: tuple[str, str | None] = ("", None)
        self._eigenes: tuple[object, str] | None = None  # Fehlerart und Text der Kommandozeile selbst

    @property
    def text(self) -> str:
        """Höchstens `ANTWORT_MAX` Zeichen. Der letzte Block bleibt ganz, gekürzt wird davor."""
        offen = self._offen[:-1] if "\ud800" <= self._offen[-1:] <= "\udbff" else self._offen
        # Der Rest der Entschärfung kommt erst mit dem nächsten Stück.
        offen = next((offen.removesuffix(a) for a in _ANGEFANGEN if offen.endswith(a)), offen)
        bloecke = [b for b in (*self._bloecke, _lesbar(offen).strip()) if b]
        if not bloecke:
            return ""
        *vorher, letzter = bloecke
        letzter = _gekappt(letzter)
        davor = "\n\n".join(vorher)
        platz = ANTWORT_MAX - len(letzter) - 2
        if len(davor) > platz:
            davor = "…" + davor[1 - platz:] if platz > 1 else ""
        return f"{davor}\n\n{letzter}" if davor else letzter

    def einordnen(self, meldung: str) -> FehlerCode:
        art, eigenes = self._eigenes or (None, "")
        return _einordnen(art, f"{eigenes} {meldung}")

    def nimm(self, meldung: dict[str, Any]) -> None:
        art, unterart = meldung.get("type"), meldung.get("subtype")
        if art == "system" and unterart == "init":
            self._startmeldung(meldung)
        elif art == "system" and unterart == "api_retry":
            self._wiederholung(meldung)
        elif art == "rate_limit_event":
            stand = _feld(meldung, "rate_limit_info")
            if stand.get("status") == "rejected" and stand.get("overageStatus") not in ("allowed", "allowed_warning"):
                self._scheitern("abo_grenze")
        elif art == "result":
            self._ergebnis(meldung)
        elif art == "assistant" and (meldung.get("error") or _feld(meldung, "message").get("model") == "<synthetic>"):
            texte = [str(t.get("text")) for t in _liste(_feld(meldung, "message").get("content"))]
            self._eigenes = (meldung.get("error"), " ".join(texte)[:_STDERR_MAX])
        elif art in ("assistant", "stream_event"):
            if not self._geprueft:
                self._scheitern("werkzeuge_fehlen")
            if art == "assistant":
                self._nachricht(_feld(meldung, "message"))
            else:
                self._stueck(_feld(meldung, "event"))
            self._melden()

    def _scheitern(self, code: FehlerCode) -> NoReturn:
        raise LaufFehler(code, self.text)

    def _startmeldung(self, meldung: dict[str, Any]) -> None:
        namen, server = meldung.get("tools"), meldung.get("mcp_servers")
        if not isinstance(namen, list) or not isinstance(server, list):
            self._scheitern("werkzeuge_fehlen")
        werkzeuge = {str(name) for name in namen} - {_SUCHWERKZEUG}
        dienste = [(s.get("name"), s.get("status")) if isinstance(s, dict) else (None, None) for s in server]
        if werkzeuge - self._erlaubt or any(name != SERVER for name, _ in dienste):
            self._scheitern("werkzeuge_fehlen")
        if dienste != [(SERVER, "connected")] and not self._geprueft:
            raise _ServerFehlt
        if werkzeuge != self._erlaubt:
            self._scheitern("werkzeuge_fehlen")
        self._geprueft = True

    def _wiederholung(self, meldung: dict[str, Any]) -> None:
        """Bei erschöpftem Kontingent wartete die Kommandozeile sonst Stunden, bei abgelaufener Anmeldung Minuten."""
        art, versuch, pause = meldung.get("error"), meldung.get("attempt"), meldung.get("retry_delay_ms")
        if art == "authentication_failed" and isinstance(versuch, int) and versuch >= _ANMELDE_VERSUCHE:
            self._scheitern("anmeldung_fehlt")
        if art in ("rate_limit", "billing_error") and isinstance(pause, (int, float)) and pause > _WARTEN_MAX_MS:
            self._scheitern("abo_grenze")

    def _ergebnis(self, meldung: dict[str, Any]) -> None:
        text = meldung.get("result")
        if meldung.get("is_error") is not False or meldung.get("subtype") != "success":
            self._scheitern(self.einordnen(f"{text} {meldung.get('errors')}"))
        if self._eigenes and (self._eigenes[0] or not self.text):  # dann ist auch `result` ihr eigener Text
            self._scheitern(self.einordnen(""))
        if not self._geprueft:
            self._scheitern("werkzeuge_fehlen")
        if not self.text and isinstance(text, str):
            self._block(text)
        self._schritt = None
        self._melden()
        self.fertig = True

    def _nachricht(self, nachricht: dict[str, Any]) -> None:
        """Ein fertiger Block. Er ersetzt seine Stücke, falls davon etwas verloren ging."""
        self._eigenes = None
        for teil in _liste(nachricht.get("content")):
            if teil.get("type") == "text" and isinstance(teil.get("text"), str):
                self._offen = ""
                self._block(teil["text"])
            elif str(teil.get("type")).endswith("tool_use"):
                self._aufruf(teil)

    def _stueck(self, ereignis: dict[str, Any]) -> None:
        if ereignis.get("type") == "message_start":  # ein noch offener Block war abgerissen und kommt noch einmal
            self._offen = ""
            self._eigenes = None
        elif ereignis.get("type") == "message_delta" and _feld(ereignis, "delta").get("stop_reason"):
            self._block(self._offen)
            self._offen = ""
        elif ereignis.get("type") == "content_block_start":
            self._block(self._offen)
            self._offen = ""
            block = _feld(ereignis, "content_block")
            if str(block.get("type")).endswith("tool_use"):
                self._aufruf(block)
        elif ereignis.get("type") == "content_block_delta":
            text = _feld(ereignis, "delta").get("text")
            if isinstance(text, str) and text:
                self._offen = (self._offen + text)[:_ROH_MAX]
                self._schritt = None

    def _block(self, text: str) -> None:
        if glatt := _lesbar(text[:_ROH_MAX]).strip():
            self._bloecke.append(_gekappt(glatt))
        while sum(map(len, self._bloecke[1:])) > ANTWORT_MAX:  # was `text` nie mehr zeigt
            del self._bloecke[0]

    def _aufruf(self, teil: dict[str, Any]) -> None:
        if str(teil.get("name")) not in self._erlaubt | {_SUCHWERKZEUG}:
            self._scheitern("werkzeuge_fehlen")
        self._aufrufe.add(str(teil.get("id")))
        self._stand.werkzeugaufrufe = len(self._aufrufe)
        if len(self._aufrufe) > WERKZEUGAUFRUFE_MAX:
            self._scheitern("zu_viele_schritte")
        self._schritt = SCHRITTE.get(str(teil.get("name")), self._schritt)

    def _melden(self) -> None:
        jetzt = (self.text, self._schritt)
        if jetzt != self._gemeldet:
            self._gemeldet = jetzt
            self._stand.neu(*jetzt)


def _lesbar(text: str) -> str:
    """Setzt Zeichen zusammen, die auf zwei Stücke verteilt waren; eine übrige Hälfte ließe sich nicht senden."""
    ganz = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return ganz.replace(AT_ENTSCHAERFT, "@")


def _gekappt(text: str) -> str:
    return text if len(text) <= ANTWORT_MAX else text[: ANTWORT_MAX - 1] + "…"


def _feld(meldung: dict[str, Any], name: str) -> dict[str, Any]:
    wert = meldung.get(name)
    return wert if isinstance(wert, dict) else {}


def _liste(wert: object) -> list[dict[str, Any]]:
    return [teil for teil in wert if isinstance(teil, dict)] if isinstance(wert, list) else []


# --- Der Prozessbaum ---


class _Grenzen(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION, die Teile vor und nach `flags` unbenannt."""

    _fields_ = [
        ("zeiten", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32), ("speicher", ctypes.c_size_t * 2),
        ("anzahl", ctypes.c_uint32), ("kerne", ctypes.c_size_t), ("klassen", ctypes.c_uint32 * 2),
        ("io", ctypes.c_uint64 * 6), ("mehr", ctypes.c_size_t * 4),
    ]


class _Zaehlung(ctypes.Structure):
    """JOBOBJECT_BASIC_ACCOUNTING_INFORMATION"""

    _fields_ = [("zeiten", ctypes.c_int64 * 4), ("seitenfehler", ctypes.c_uint32), ("alle", ctypes.c_uint32),
                ("lebend", ctypes.c_uint32), ("beendet", ctypes.c_uint32)]


class _Baum:
    """Ein Prozess samt allen Nachkommen in einem eigenen Job-Objekt. Er startet angehalten und läuft erst los,
    wenn er darin steckt; so entkommt kein Kind. Endet dieser Dienst, beendet Windows den Baum mit ihm.
    """

    def __init__(self, befehl: list[str], eingabe: IO[bytes], ordner: Path, env: dict[str, str]) -> None:
        if sys.platform != "win32":
            raise OSError("nur unter Windows")
        self._kern = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kern.CreateJobObjectW.restype = ctypes.c_void_p
        job = self._kern.CreateJobObjectW(None, None)
        if not job:
            raise OSError("CreateJobObjectW")
        self._job = ctypes.c_void_p(job)
        try:
            grenzen = _Grenzen(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not self._kern.SetInformationJobObject(self._job, 9, ctypes.byref(grenzen), ctypes.sizeof(grenzen)):
                raise OSError("SetInformationJobObject")
            self.prozess = subprocess.Popen(  # noqa: S603 - festes Programm, feste Schalter
                befehl, stdin=eingabe, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ordner, env=env,
                creationflags=subprocess.NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW | 0x4)  # CREATE_SUSPENDED
            griff = ctypes.c_void_p(int(self.prozess._handle))  # type: ignore[attr-defined]
            if (not self._kern.AssignProcessToJobObject(self._job, griff)
                    or ctypes.WinDLL("ntdll").NtResumeProcess(griff) != 0):
                self.prozess.kill()
                raise OSError("AssignProcessToJobObject")
        except BaseException:
            self._kern.CloseHandle(self._job)
            raise

    def beenden(self) -> None:
        """Kehrt zurück, wenn kein Prozess des Baums mehr läuft, spätestens nach `_KANAL_S`."""
        frist = time.monotonic() + _KANAL_S
        self._kern.TerminateJobObject(self._job, 1)
        while self._lebende() and time.monotonic() < frist:
            time.sleep(0.02)
        self._kern.CloseHandle(self._job)
        try:
            self.prozess.wait(max(0.0, frist - time.monotonic()))
        except subprocess.TimeoutExpired:
            logger.warning("Kommandozeile einer Runde endete nicht rechtzeitig")

    def _lebende(self) -> int:
        zaehlung = _Zaehlung()
        if not self._kern.QueryInformationJobObject(
                self._job, 1, ctypes.byref(zaehlung), ctypes.sizeof(zaehlung), None):
            return 0
        return int(zaehlung.lebend)
