"""Ein Lauf der Kommandozeile: nachgestelltes Programm für jeden Weg, dazu die echte gegen einen Platzhalter."""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
import time
import tracemalloc
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from spaces.learning.claw.runde import cli, werkzeuge
from spaces.learning.claw.runde.werkzeuge import NAMEN
from spaces.learning.tests.claw.platzhalter_modell import ANTWORT, VORHER, platzhalter, teile
from spaces.learning.tests.claw.test_runde_werkzeuge import KEY, KOPF, KURS, MARKE, _umgebung, leitung  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Der Lauf braucht Job-Objekte von Windows")

BILD = b"\x89PNG\r\n\x1a\nnur zur Probe"
ANWEISUNG = "Du änderst einen Kurs. ANWEISUNG-GEHEIM"
EINGABE = "Bitte kürzer. EINGABE-GEHEIM"
SERVER = {"command": "python", "args": ["-m", "x"], "env": {"LEARNING_RUNDE_MARKE": MARKE}}
FREMD = "FREMDER-FEHLERTEXT"

KOPFTEIL = '''
import json, os, subprocess, sys, time
from pathlib import Path
ABLAGE = Path(__file__).parent
VERSUCH = len(list(ABLAGE.glob("lauf-*.json"))) + 1
ARGV = sys.argv[1:]
def datei(schalter): return Path(ARGV[ARGV.index(schalter) + 1])
(ABLAGE / f"lauf-{VERSUCH}.json").write_text(json.dumps({
    "argv": ARGV, "env": dict(os.environ), "cwd": os.getcwd(), "eingabe": sys.stdin.buffer.read().decode("utf-8"),
    "anweisung": datei("--system-prompt-file").read_text(encoding="utf-8"),
    "server": json.loads(datei("--mcp-config").read_text(encoding="utf-8")),
}), encoding="utf-8")
def roh(daten):
    sys.stdout.buffer.write(daten); sys.stdout.buffer.flush()
def aus(**meldung): roh(json.dumps(meldung).encode() + b"\\n")
NAMEN = ARGV[ARGV.index("--allowedTools") + 1].split(",")
def start(mehr=(), status="connected", ohne=(), server=("kurs",)):
    aus(type="system", subtype="init", tools=[n for n in NAMEN if n not in ohne] + list(mehr),
        mcp_servers=[{"name": n, "status": status} for n in server])
def strom(**ereignis): aus(type="stream_event", event=ereignis)
def text(*stuecke, ganz=True):
    strom(type="content_block_start", index=0, content_block={"type": "text", "text": ""})
    for s in stuecke: strom(type="content_block_delta", index=0, delta={"type": "text_delta", "text": s})
    if ganz: aus(type="assistant", message={"model": "m", "content": [{"type": "text", "text": "".join(stuecke)}]})
    strom(type="content_block_stop", index=0)
def werkzeug(name, nummer=1):
    block = {"type": "tool_use", "id": f"t{nummer}", "name": name, "input": {}}
    strom(type="content_block_start", index=1, content_block=block)
    aus(type="assistant", message={"model": "m", "content": [block]})
def ende(**mehr): aus(**{"type": "result", "subtype": "success", "is_error": False, "result": "", **mehr})
def fehler(meldung, art=None):
    eigener_text(meldung, art)
    ende(is_error=True, result=meldung)
    sys.exit(1)
def eigener_text(meldung, art=None):
    aus(type="assistant", message={"model": "<synthetic>", "content": [{"type": "text", "text": meldung}]}, error=art)
'''


class Stand:
    def __init__(self, dann: Callable[[str, str | None], None] = lambda text, schritt: None) -> None:
        self.stopp = threading.Event()
        self.staende: list[tuple[str, str | None]] = []
        self._dann = dann

    def neu(self, text: str, schritt: str | None) -> None:
        self.staende.append((text, schritt))
        self._dann(text, schritt)


class Programm:
    """Startet statt der Kommandozeile `<python> <skript> <dieselben Schalter>`."""

    def __init__(self, ordner: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ordner, self.skript = ordner, ordner / "programm.py"
        echt = cli.kommando
        monkeypatch.setattr(
            cli, "kommando", lambda programm, **rest: [programm, str(self.skript), *echt("x", **rest)[1:]])

    def ist(self, code: str) -> None:
        self.skript.write_text(KOPFTEIL + code, encoding="utf-8")

    @property
    def laeufe(self) -> list[dict[str, Any]]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.ordner.glob("lauf-*.json"))]


@pytest.fixture
def temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ordner = tmp_path / "Temp"
    ordner.mkdir()
    monkeypatch.setattr(cli.tempfile, "tempdir", str(ordner))
    return ordner


@pytest.fixture
def programm(tmp_path: Path, temp: Path, monkeypatch: pytest.MonkeyPatch) -> Programm:
    ordner = tmp_path / "programm"
    ordner.mkdir()
    return Programm(ordner, monkeypatch)


def laufen(stand: Stand, **anders: Any) -> str:
    return cli.lauf(**{
        "anweisung": ANWEISUNG, "eingabe": EINGABE, "bilder": [("image/png", BILD)], "server": SERVER,
        "erlaubt": NAMEN, "stand": stand, "vor_neustart": lambda: None, "zeitlimit_s": 30.0, "cli": sys.executable,
        **anders})


def scheitern(stand: Stand, **anders: Any) -> cli.LaufFehler:
    with pytest.raises(cli.LaufFehler) as gefangen:
        laufen(stand, **anders)
    assert str(gefangen.value) == gefangen.value.code
    return gefangen.value


# ---- Der gute Weg ------------------------------------------------------------------------------------------


def test_text_in_stuecken_ergibt_die_ganze_antwort(programm: Programm, temp: Path) -> None:
    programm.ist('start()\ntext("Ich sehe ", "nach.")\nwerkzeug("mcp__kurs__kurs_zeigen")\n'
                 'text("Zwei ", "Aufgaben, ", "beide fertig.")\nende(result="Zwei Aufgaben, beide fertig.")')
    stand = Stand()
    ganz = "Ich sehe nach.\n\nZwei Aufgaben, beide fertig."
    assert laufen(stand) == ganz
    assert stand.staende[-1] == (ganz, None)
    assert ("Ich sehe nach.", "Liest den Kurs") in stand.staende
    assert len(stand.staende) == len(set(stand.staende))  # nur Neues
    assert not list(temp.iterdir())


def test_was_die_kommandozeile_bekommt(programm: Programm, temp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEARNING_VIBEMIND_SERVICE_KEY", KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    programm.ist('start()\ntext("Ja.")\nende()')
    assert laufen(Stand()) == "Ja."
    [lauf] = programm.laeufe
    zeile = " ".join(lauf["argv"])
    for geheim in (MARKE, KEY, "GEHEIM", KURS):
        assert geheim not in zeile
    assert MARKE not in json.dumps(lauf["env"]) and KEY not in json.dumps(lauf["env"])
    assert Path(lauf["cwd"]).name.startswith("claude-shim-kurs-") and Path(lauf["cwd"]).parent == temp
    assert lauf["anweisung"] == ANWEISUNG
    assert lauf["server"] == {"mcpServers": {"kurs": SERVER}}
    [nachricht] = [json.loads(z) for z in lauf["eingabe"].splitlines()]
    assert nachricht["type"] == "user" and nachricht["message"]["role"] == "user"
    text, bild, schluss = nachricht["message"]["content"]
    assert text == {"type": "text", "text": EINGABE}
    assert bild["source"] == {
        "type": "base64", "media_type": "image/png", "data": base64.b64encode(BILD).decode("ascii")}
    assert schluss == {"type": "text", "text": cli._SCHLUSS} and "„⟦@⟧“" in cli._SCHLUSS


@pytest.mark.parametrize(("text", "entschaerft"), [
    ("@C:\\x.txt", "⟦@⟧C:\\x.txt"), ('a @"b c" @d', 'a ⟦@⟧"b c" ⟦@⟧d'), ("a\n@dataclass\ndef f", "a\n⟦@⟧dataclass\ndef f"),
    ("(@x) „@y“ \u00a0@z @@", "(⟦@⟧x) „⟦@⟧y“ \u00a0⟦@⟧z ⟦@⟧⟦@⟧"),
    ("frau.muster+x@example.org", "frau.muster+x@example.org"), ("müller@example.org", "müller@example.org"), ("", ""),
])
def test_verweise_auf_dateien_werden_entschaerft(text: str, entschaerft: str) -> None:
    assert cli._ohne_verweise(text) == entschaerft


def test_die_entschaerfung_steht_nie_in_der_antwort(programm: Programm) -> None:
    programm.ist('start()\ntext("Nimm ", "⟦@⟧data", "class.")\nende()')
    stand = Stand()
    assert laufen(stand) == "Nimm @dataclass." and "⟦@⟧" not in repr(stand.staende)


def test_auch_ein_verteiltes_at_zeichen_zeigt_sich_nie_halb(programm: Programm) -> None:
    programm.ist('start()\ntext("Nimm ", "⟦", "@", "⟧data", "class ", "⟦", "gut⟧ und ⟦@")\nende()')
    stand = Stand()
    assert laufen(stand) == "Nimm @dataclass ⟦gut⟧ und ⟦@"  # was wirklich dasteht, bleibt
    assert [text for text, _ in stand.staende] == [
        "Nimm", "Nimm @data", "Nimm @dataclass", "Nimm @dataclass ⟦gut⟧ und", "Nimm @dataclass ⟦gut⟧ und ⟦@"]


def test_kommando_hat_genau_die_schalter() -> None:
    ordner = Path("C:/t")
    assert cli.kommando("c.exe", ordner=ordner, modell="sonnet") == [
        "c.exe", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--include-partial-messages", "--no-session-persistence", "--disable-slash-commands", "--tools", "",
        "--strict-mcp-config", "--mcp-config", str(ordner / "server.json"), "--setting-sources", "",
        "--system-prompt-file", str(ordner / "anweisung.md"), "--model", "sonnet"]


def test_umgebung_ist_eine_erlaubnisliste() -> None:
    gesetzt = {
        "SystemRoot": "C:\\W", "PATH": "p", "USERPROFILE": "u", "TEMP": "t", "ANTHROPIC_API_KEY": KEY,
        "ANTHROPIC_BASE_URL": "x", "LEARNING_VIBEMIND_SERVICE_KEY": KEY, "LEARNING_CLAW_MCP_TOKEN": KEY,
        "CLAUDE_CODE_OAUTH_TOKEN": KEY, "TELEGRAM_TOKEN": KEY, "NODE_OPTIONS": "x", "MCP_TIMEOUT": "1",
        "PYTHONPATH": "x",
    }
    assert cli.umgebung(gesetzt) == {
        "SYSTEMROOT": "C:\\W", "PATH": "p", "USERPROFILE": "u", "TEMP": "t", "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
        "MCP_TIMEOUT": "90000", "MCP_TOOL_TIMEOUT": "300000", "KURS_DOLLAR": "$", "MAX_MCP_OUTPUT_TOKENS": "80000",
        "CLAUDE_CODE_DISABLE_FILE_MENTIONS": "1", "CLAUDE_CODE_DISABLE_ULTRATHINK": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def test_jedes_werkzeug_hat_einen_festen_schritt() -> None:
    assert set(cli.SCHRITTE) == NAMEN
    assert all(0 < len(satz) <= 60 for satz in cli.SCHRITTE.values())


def test_normale_prioritaet_auch_aus_einem_gesenkten_dienst(programm: Programm) -> None:
    programm.ist('import ctypes\nk = ctypes.WinDLL("kernel32")\nk.GetCurrentProcess.restype = ctypes.c_void_p\n'
                 'start()\ntext(str(k.GetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()))))\nende()')
    kern = ctypes.WinDLL("kernel32")
    kern.GetCurrentProcess.restype = ctypes.c_void_p
    ich = ctypes.c_void_p(kern.GetCurrentProcess())
    vorher = kern.GetPriorityClass(ich)
    kern.SetPriorityClass(ich, subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    try:
        assert laufen(Stand()) == str(subprocess.NORMAL_PRIORITY_CLASS)
    finally:
        kern.SetPriorityClass(ich, vorher)


def test_lange_antwort_wird_auf_die_grenze_gekuerzt(programm: Programm) -> None:
    programm.ist('start()\ntext(*["wort "] * 4000)\nende()')
    stand = Stand()
    antwort = laufen(stand)
    assert len(antwort) == cli.ANTWORT_MAX == 8_000 and antwort.endswith("…")
    assert max(len(text) for text, _ in stand.staende) <= 8_000


def test_in_langen_runden_bleibt_der_letzte_text_ganz(programm: Programm) -> None:
    programm.ist('start()\nfor n in range(40): text(f"Zwischentext {n}. " + "wort " * 100)\n'
                 'text("Schluss: ", "x" * 5000, " ENDE")\nende()')
    stand = Stand()
    antwort = laufen(stand)
    letzter = "Schluss: " + "x" * 5000 + " ENDE"
    assert antwort.endswith("\n\n" + letzter) and len(antwort) == 8_000
    assert antwort.startswith("…") and "Zwischentext 39." in antwort
    texte = [text for text, _ in stand.staende]
    assert max(map(len, texte)) <= 8_000
    assert any(t.startswith("…") and t.endswith("Schluss:") for t in texte)  # schon während er geschrieben wird


@pytest.mark.parametrize("laenge", [7_996, 7_997, 7_998, 8_000])
def test_ein_sehr_langer_letzter_text_verdraengt_alles_davor(programm: Programm, laenge: int) -> None:
    programm.ist(f'start()\ntext("Davor.")\ntext("x" * {laenge})\nende()')
    vorher = {7_996: "….\n\n"}.get(laenge, "")
    assert laufen(Stand()) == vorher + "x" * laenge


def test_ein_abgebrochener_block_steht_nicht_neben_seiner_wiederholung(programm: Programm) -> None:
    """So meldet es die Kommandozeile, wenn die Verbindung mitten im Text abreißt."""
    programm.ist('''start()
strom(type="message_start")
text("Ich sehe nach.")
strom(type="message_delta", delta={"stop_reason": "tool_use"})
strom(type="message_stop")
strom(type="message_start")
text("Zwei Auf", ganz=False)
strom(type="message_stop")
aus(type="system", subtype="api_retry", attempt=1, retry_delay_ms=1, error="unknown")
strom(type="message_start")
text("Zwei Aufgaben.")
strom(type="message_delta", delta={"stop_reason": "end_turn"})
ende()''')
    stand = Stand()
    assert laufen(stand) == "Ich sehe nach.\n\nZwei Aufgaben."
    assert ("Ich sehe nach.", None) in stand.staende[2:]  # der halbe Satz war weg, bevor er neu kam


def test_ein_fertiger_block_bleibt_auch_ohne_ganze_nachricht(programm: Programm) -> None:
    programm.ist('''start()
strom(type="message_start")
text("Erst.", ganz=False)
strom(type="message_delta", delta={"stop_reason": "tool_use"})
strom(type="message_start")
text("Dann.")
ende()''')
    assert laufen(Stand()) == "Erst.\n\nDann."


def test_halbe_zeichen_kommen_nie_in_den_stand(programm: Programm) -> None:
    """Ein Emoji kann auf zwei Stücke verteilt sein."""
    programm.ist('start()\ntext("Gut \\ud83d", "\\ude00 und \\udc00 kaputt \\ud83d")\nende()')
    stand = Stand()
    assert laufen(stand).startswith("Gut 😀 und \ufffd kaputt")
    assert stand.staende[0] == ("Gut", None)
    for text, _ in stand.staende:
        text.encode("utf-8")


def test_viele_emojis_zaehlen_als_ein_zeichen(programm: Programm) -> None:
    programm.ist('start()\ntext(*["\\ud83d", "\\ude00"] * 7000, ganz=False)\nende()')
    assert laufen(Stand()) == "😀" * 7_000


# ---- Startmeldung ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("start", [
    'start(mehr=["Bash"])', 'start(server=("kurs", "fremd"))', 'start(ohne=["mcp__kurs__kurs_zeigen"])',
    'start(mehr=["Bash"], status="failed")',
    'aus(type="system", subtype="init", tools="Bash", mcp_servers=None)', "",
])
def test_falsche_werkzeugliste_endet_sofort(programm: Programm, temp: Path, start: str) -> None:
    """Auch ohne Startmeldung: Was dann schon geantwortet hat, wird nicht gemeldet und nicht wiederholt."""
    programm.ist(f'{start}\ntext("Schon da.")\nende()\ntime.sleep(60)')
    stand = Stand()
    fehler = scheitern(stand)
    assert (fehler.code, fehler.text, stand.staende) == ("werkzeuge_fehlen", "", [])
    assert len(programm.laeufe) == 1 and not list(temp.iterdir())


def test_das_suchwerkzeug_darf_dastehen(programm: Programm) -> None:
    programm.ist('start(mehr=["ToolSearch"])\nwerkzeug("ToolSearch")\ntext("Ja.")\nende()')
    assert laufen(Stand()) == "Ja."


def test_fehlt_der_server_gibt_es_einen_zweiten_versuch(programm: Programm) -> None:
    programm.ist('if VERSUCH == 1:\n    start(ohne=NAMEN, status="failed")\n    text("Nein.")\n    time.sleep(60)\n'
                 'start()\ntext("Ja.")\nende()')
    stand = Stand()
    gefragt: list[int] = []
    assert laufen(stand, vor_neustart=lambda: gefragt.append(len(programm.laeufe))) == "Ja."
    assert stand.staende == [("Ja.", None)]
    assert len(programm.laeufe) == 2 and gefragt == [1]  # einmal, zwischen den Starts


def _nicht_verbunden(programm: Programm) -> None:
    programm.ist('start(ohne=NAMEN, status="failed")\ntime.sleep(60)')


def test_ein_nein_vor_dem_zweiten_versuch(programm: Programm, temp: Path) -> None:
    class Nein(Exception):
        pass

    def nein() -> None:
        raise Nein

    _nicht_verbunden(programm)
    with pytest.raises(Nein):
        laufen(Stand(), vor_neustart=nein)
    assert len(programm.laeufe) == 1 and not list(temp.iterdir())


def test_nach_einem_stopp_wird_nicht_mehr_gefragt(programm: Programm, monkeypatch: pytest.MonkeyPatch) -> None:
    stand, gefragt, echt = Stand(), [], cli._versuch

    def versuch(*angaben: Any) -> str:
        try:
            return echt(*angaben)
        finally:
            stand.stopp.set()

    monkeypatch.setattr(cli, "_versuch", versuch)
    _nicht_verbunden(programm)
    with pytest.raises(cli.Gestoppt):
        laufen(stand, vor_neustart=lambda: gefragt.append(1))
    assert len(programm.laeufe) == 1 and not gefragt


def test_stopp_oder_zeitgrenze_waehrend_der_frage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gezählt werden die Versuche: Ein sofort beendetes Programm käme nicht dazu, seinen Start zu vermerken."""
    versuche = []

    def versuch(*angaben: Any) -> str:
        versuche.append(1)
        raise cli._ServerFehlt

    monkeypatch.setattr(cli, "_versuch", versuch)
    stand = Stand()
    with pytest.raises(cli.Gestoppt):
        laufen(stand, vor_neustart=stand.stopp.set)
    assert len(versuche) == 1
    assert scheitern(Stand(), vor_neustart=lambda: time.sleep(0.6), zeitlimit_s=0.5).code == "zeit_ueberschritten"
    assert len(versuche) == 2


def test_nach_dem_zweiten_versuch_ist_schluss(programm: Programm) -> None:
    programm.ist('start(ohne=NAMEN, status="pending")\ntime.sleep(60)')
    assert scheitern(Stand()).code == "werkzeuge_fehlen"
    assert len(programm.laeufe) == 2


@pytest.mark.parametrize("name", ["Bash", "Read", "mcp__fremd__kurs_zeigen", "mcp__kurs__werkstatt_freigabe_anzeigen", ""])
def test_ein_fremdes_werkzeug_beendet_den_lauf_sofort(programm: Programm, name: str) -> None:
    programm.ist(f'start()\ntext("Bis hier.")\nwerkzeug({name!r})\ntime.sleep(60)')
    fehler = scheitern(Stand())
    assert (fehler.code, fehler.text) == ("werkzeuge_fehlen", "Bis hier.")


# ---- Stoppen und Grenzen -----------------------------------------------------------------------------------

MIT_ENKEL = '''
kind = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
start()
text("Ich fange an.")
(ABLAGE / "pids.tmp").write_text(f"{os.getpid()} {kind.pid}")
(ABLAGE / "pids.tmp").rename(ABLAGE / "pids")
time.sleep(120)
'''


class Beobachtet:
    """Hält die Prozesse offen, bevor sie enden: Eine Nummer könnte danach neu vergeben sein."""

    def __init__(self, datei: Path) -> None:
        frist = time.monotonic() + 20
        while not datei.exists():
            assert time.monotonic() < frist
            time.sleep(0.02)
        self._kern = ctypes.WinDLL("kernel32")
        self._kern.OpenProcess.restype = ctypes.c_void_p
        self._griffe = [self._kern.OpenProcess(0x100000, False, int(p)) for p in datei.read_text().split()]
        assert len(self._griffe) == 2 and all(self._griffe)

    def alle_beendet(self) -> bool:
        """Mit kurzer Frist: Windows meldet das Ende eines Prozesses etwa 1 ms nach dem Job-Objekt."""
        try:
            return all(self._kern.WaitForSingleObject(ctypes.c_void_p(g), 500) == 0 for g in self._griffe)
        finally:
            for griff in self._griffe:
                self._kern.CloseHandle(ctypes.c_void_p(griff))


def test_stopp_waehrend_nichts_kommt(programm: Programm, temp: Path) -> None:
    programm.ist(MIT_ENKEL)
    stand = Stand()
    gesehen: list[Any] = []

    def stoppen() -> None:
        gesehen.append(Beobachtet(programm.ordner / "pids"))
        time.sleep(0.5)  # alles Gemeldete ist gelesen, jetzt ist es still
        gesehen.append(time.monotonic())
        stand.stopp.set()

    faden = threading.Thread(target=stoppen)
    faden.start()
    with pytest.raises(cli.Gestoppt) as gefangen:
        laufen(stand)
    dauer = time.monotonic() - gesehen[1]
    faden.join()
    assert dauer < 1.0
    assert gefangen.value.text == "Ich fange an." and str(gefangen.value) == ""
    assert gesehen[0].alle_beendet()
    assert not list(temp.iterdir())


def test_schon_gestoppt_startet_nichts(programm: Programm, temp: Path) -> None:
    programm.ist("start()")
    stand = Stand()
    stand.stopp.set()
    with pytest.raises(cli.Gestoppt):
        laufen(stand)
    assert not programm.laeufe and not list(temp.iterdir())


def test_zeitgrenze_mit_bisherigem_text(programm: Programm, temp: Path) -> None:
    programm.ist(MIT_ENKEL)
    fehler = scheitern(Stand(), zeitlimit_s=4.0)
    assert (fehler.code, fehler.text) == ("zeit_ueberschritten", "Ich fange an.")
    assert not list(temp.iterdir())


def test_die_zeitgrenze_gilt_fuer_beide_versuche_zusammen(programm: Programm) -> None:
    programm.ist('if VERSUCH == 1:\n    time.sleep(2)\n    start(ohne=NAMEN, status="failed")\ntime.sleep(60)')
    anfang = time.monotonic()
    assert scheitern(Stand(), zeitlimit_s=4.0).code == "zeit_ueberschritten"
    assert time.monotonic() - anfang < 6.0


@pytest.mark.parametrize("anzahl", [60, 61])
def test_hoechstens_sechzig_werkzeugaufrufe(programm: Programm, anzahl: int) -> None:
    programm.ist(f'start()\ntext("Los.")\nfor n in range({anzahl}): werkzeug("mcp__kurs__vorschau", n)\nende()')
    stand = Stand()
    if anzahl == 60:
        assert laufen(stand) == "Los."
    else:
        fehler = scheitern(stand)
        assert (fehler.code, fehler.text) == ("zu_viele_schritte", "Los.")
    assert stand.werkzeugaufrufe == anzahl  # sechzigmal derselbe Schritt, trotzdem genau gezählt


# ---- Fehler der Kommandozeile ------------------------------------------------------------------------------


@pytest.mark.parametrize(("meldung", "art", "code"), [
    ("Not logged in · Please run /login", "authentication_failed", "anmeldung_fehlt"),
    ("OAuth token has expired. Please run /login", None, "anmeldung_fehlt"),
    ("Failed to authenticate: OAuth token revoked. Log in again.", None, "anmeldung_fehlt"),
    ("Session expired. Please run /login to sign in again.", None, "anmeldung_fehlt"),
    ("You've hit your session limit · resets 3am", "rate_limit", "abo_grenze"),
    ("You've hit your weekly limit · resets Monday", None, "abo_grenze"),
    ("Claude AI usage limit reached", None, "abo_grenze"),
    ("Credit balance is too low", "billing_error", "abo_grenze"),
    ("Server is temporarily limiting requests (not your usage limit)", "rate_limit", "modell_fehler"),
    ("API Error: 500", "server_error", "modell_fehler"),
    ("etwas ganz Neues", None, "modell_fehler"),
])
def test_fehlertexte_werden_nur_eingeordnet(
    programm: Programm, caplog: pytest.LogCaptureFixture, meldung: str, art: str | None, code: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    programm.ist(f'start()\ntext("Bis hier.")\nfehler({f"{meldung} {FREMD}"!r}, {art!r})')
    stand = Stand()
    fehler = scheitern(stand)
    assert (fehler.code, fehler.text) == (code, "Bis hier.")
    assert FREMD not in repr(fehler) + caplog.text + repr(stand.staende)


@pytest.mark.parametrize(("meldung", "art", "code"), [
    ("API Error: Connection closed", "server_error", "modell_fehler"),
    ("Not logged in · Please run /login", "authentication_failed", "anmeldung_fehlt"),
    ("You've hit your session limit", "rate_limit", "abo_grenze"),
    ("/compact isn't available in this environment.", None, "modell_fehler"),
])
def test_text_der_kommandozeile_ist_nie_die_antwort(
    programm: Programm, meldung: str, art: str | None, code: str,
) -> None:
    """Sie meldet ihn auch als Ergebnis ohne Fehler."""
    programm.ist(f'start()\neigener_text({f"{meldung} {FREMD}"!r}, {art!r})\nende(result={f"{meldung} {FREMD}"!r})')
    stand = Stand()
    fehler = scheitern(stand)
    assert (fehler.code, fehler.text, stand.staende) == (code, "", [])


def test_nach_einer_stoerung_zaehlt_die_echte_antwort(programm: Programm) -> None:
    programm.ist('start()\neigener_text("Kurz weg.", "server_error")\nstrom(type="message_start")\ntext("Ja.")\nende()')
    assert laufen(Stand()) == "Ja."


@pytest.mark.parametrize(("art", "code"), [
    ("authentication_failed", "anmeldung_fehlt"), ("rate_limit", "abo_grenze"), ("server_error", "modell_fehler")])
def test_ende_ohne_ergebnis_nach_einer_fehlermeldung(programm: Programm, art: str, code: str) -> None:
    programm.ist(f'start()\ntext("Bis hier.")\neigener_text("x", {art!r})\nsys.exit(1)')
    fehler = scheitern(Stand())
    assert (fehler.code, fehler.text) == (code, "Bis hier.")


@pytest.mark.parametrize(("stderr", "code"), [
    ("Invalid API key · Please run /login", "anmeldung_fehlt"), ("Absturz", "modell_fehler"), ("", "modell_fehler"),
])
def test_ende_ohne_ergebnis(programm: Programm, caplog: pytest.LogCaptureFixture, stderr: str, code: str) -> None:
    caplog.set_level(logging.DEBUG)
    programm.ist(f"print({f'{stderr} {FREMD}'!r}, file=sys.stderr)\nsys.exit(1)")
    assert scheitern(Stand()).code == code
    assert FREMD not in caplog.text


@pytest.mark.parametrize(("meldung", "code"), [
    ('type="system", subtype="api_retry", attempt=3, retry_delay_ms=2000, error="authentication_failed"',
     "anmeldung_fehlt"),
    ('type="system", subtype="api_retry", attempt=1, retry_delay_ms=3600000, error="rate_limit"', "abo_grenze"),
    ('type="rate_limit_event", rate_limit_info={"status": "rejected"}', "abo_grenze"),
])
def test_die_kommandozeile_wartet_nicht_auf_bessere_zeiten(programm: Programm, meldung: str, code: str) -> None:
    programm.ist(f"start()\naus({meldung})\ntime.sleep(60)")
    assert scheitern(Stand()).code == code


@pytest.mark.parametrize("meldung", [
    'type="system", subtype="api_retry", attempt=1, retry_delay_ms=600, error="authentication_failed"',
    'type="system", subtype="api_retry", attempt=5, retry_delay_ms=16000, error="rate_limit"',
    'type="rate_limit_event", rate_limit_info={"status": "allowed_warning"}',
    'type="rate_limit_event", rate_limit_info={"status": "rejected", "overageStatus": "allowed"}',
])
def test_kurze_stoerungen_beenden_nichts(programm: Programm, meldung: str) -> None:
    programm.ist(f'start()\naus({meldung})\ntext("Ja.")\nende()')
    assert laufen(Stand()) == "Ja."


def test_ohne_programm(temp: Path, caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    for falsch in (str(tmp_path / "gibt-es-nicht.exe"), "claude.exe", "python.exe"):
        assert scheitern(Stand(), cli=falsch).code == "modell_fehler"
    kaputt = tmp_path / "kaputt.exe"
    kaputt.write_bytes(b"kein Programm")
    assert scheitern(Stand(), cli=str(kaputt)).code == "modell_fehler"
    assert "GEHEIM" not in caplog.text and MARKE not in caplog.text
    assert not list(temp.iterdir())


def test_welche_kommandozeile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "claude.exe").write_bytes(b"")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "heim"))
    monkeypatch.delenv("CLAUDE_CODE_CLI", raising=False)
    assert cli.programm(None) == tmp_path / "heim" / ".local" / "bin" / "claude.exe"
    monkeypatch.setenv("CLAUDE_CODE_CLI", "C:\\eigene\\claude.exe")
    assert cli.programm(None) == Path("C:\\eigene\\claude.exe")
    assert cli.programm("D:\\andere.exe") == Path("D:\\andere.exe")


# ---- Unzuverlässige Ausgabe --------------------------------------------------------------------------------


def test_kaputte_und_lange_ausgabe_stoert_nicht(programm: Programm) -> None:
    programm.ist(r'''
sys.stderr.write("x" * 60_000_000)
start()
roh(b"kein json\n\xff\xfe\x00\n[1, 2]\nnull\n\n" + b"[" * 200_000 + b"\n")
aus(type="ganz_neu", event=5); aus(type="stream_event", event=None); aus(type="assistant", message={"content": "x"})
strom(type="content_block_delta", delta={"type": "text_delta", "text": 7})
strom(type="content_block_start", content_block=[])
strom(type="content_block_delta", delta={"type": "text_delta", "text": "y" * 60_000_000})
aus(type="user", message={"content": "z" * 3_000_000})
text("Erst.", ganz=False)
text("Dann.")
ende()
''')
    tracemalloc.start()
    try:
        assert laufen(Stand()) == "Erst.\n\nDann."
        assert tracemalloc.get_traced_memory()[1] < 40_000_000
    finally:
        tracemalloc.stop()


def test_ein_verlorenes_stueck_heilt_die_ganze_nachricht(programm: Programm) -> None:
    programm.ist('''start()
strom(type="content_block_start", content_block={"type": "text"})
strom(type="content_block_delta", delta={"type": "text_delta", "text": "Zwei "})
roh(b'{"type": "stream_event", "event": {"type": "content_block_delta", "delta"\\n')
aus(type="assistant", message={"model": "m", "content": [{"type": "text", "text": "Zwei Aufgaben."}]})
ende()''')
    assert laufen(Stand()) == "Zwei Aufgaben."


def test_ohne_lesbaren_text_gilt_das_ergebnis(programm: Programm) -> None:
    programm.ist('start()\nende(result="Nur hier.")')
    stand = Stand()
    assert laufen(stand) == "Nur hier." and stand.staende == [("Nur hier.", None)]


def test_ein_enkel_haelt_den_kanal_offen(programm: Programm) -> None:
    """Die Kommandozeile ist fertig, aber ein Rest ihres Baums hält stdout: kein Hängen."""
    programm.ist('subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
                 'start()\ntext("Ja.")\nende() if VERSUCH == 1 else None')
    anfang = time.monotonic()
    assert laufen(Stand()) == "Ja."
    assert scheitern(Stand()).code == "modell_fehler"
    assert time.monotonic() - anfang < 15


# ---- Aufräumen ---------------------------------------------------------------------------------------------


def test_eine_ausnahme_beim_melden_raeumt_auf(programm: Programm, temp: Path) -> None:
    programm.ist(MIT_ENKEL)
    gesehen: list[Beobachtet] = []

    def kaputt(text: str, schritt: str | None) -> None:
        gesehen.append(Beobachtet(programm.ordner / "pids"))
        raise RuntimeError("Probe")

    with pytest.raises(RuntimeError, match="Probe"):
        laufen(Stand(kaputt))
    assert gesehen[0].alle_beendet() and not list(temp.iterdir())


DIENST_STIRBT = '''
import json, os, sys, threading
from pathlib import Path
from spaces.learning.claw.runde import cli
class Stand:
    stopp = threading.Event()
    def neu(self, text, schritt): os._exit(3)
echt = cli.kommando
cli.kommando = lambda p, **rest: [p, sys.argv[1], *echt("x", **rest)[1:]]
cli.lauf(anweisung="", eingabe="", bilder=[], server={}, erlaubt=cli.SCHRITTE.keys() | set(), stand=Stand(),
         vor_neustart=lambda: None, cli=sys.executable)
'''


def test_stirbt_der_dienst_endet_der_baum_mit_ihm(programm: Programm, temp: Path) -> None:
    programm.ist(MIT_ENKEL.replace('text("Ich fange an.")', "") + 'text("Jetzt.")\n')
    programm.skript.write_text(programm.skript.read_text(encoding="utf-8").replace(
        '.rename(ABLAGE / "pids")\ntime.sleep(120)', '.rename(ABLAGE / "pids")\ntime.sleep(1)'), encoding="utf-8")
    dienst = subprocess.Popen(
        [sys.executable, "-c", DIENST_STIRBT, str(programm.skript)],
        env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[4]), "TEMP": str(temp), "TMP": str(temp)})
    gesehen = Beobachtet(programm.ordner / "pids")
    assert dienst.wait(20) == 3
    assert gesehen.alle_beendet()
    # Marke, Eingabe und Bilder liegen noch da, bis der nächste Lauf aufräumt.
    [rest] = temp.iterdir()
    assert {"eingabe.jsonl", "server.json"} <= {p.name for p in rest.iterdir()}
    programm.ist('start()\ntext("Ja.")\nende()')
    assert laufen(Stand()) == "Ja." and not list(temp.iterdir())


def _ordner(temp: Path, name: str, alter_s: float = 3600.0) -> Path:
    ordner = temp / name
    ordner.mkdir()
    (ordner / "server.json").write_text(MARKE)
    os.utime(ordner, (time.time() - alter_s,) * 2)
    return ordner


def test_nur_verwaiste_eigene_ordner_verschwinden(programm: Programm, temp: Path, tmp_path: Path) -> None:
    verwaist = _ordner(temp, "claude-shim-kurs-abcd_123")
    bleiben = [
        _ordner(temp, "claude-shim-abcd1234"), _ordner(temp, "claude-shim-kurs-notizen-privat"),
        _ordner(temp, "x-claude-shim-kurs-abcd1234"),
        _ordner(temp, "claude-shim-kurs-gerade01", alter_s=1.0),  # noch ohne Sperre: Der Lauf beginnt erst
    ]
    datei = temp / "claude-shim-kurs-datei001"
    datei.write_text("x")
    ziel = tmp_path / "ziel"
    ziel.mkdir()
    (ziel / cli._BELEGT).write_text("x")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(temp / "claude-shim-kurs-verweis1"), str(ziel)], check=True,
                   capture_output=True)
    laufend: list[tuple[int, set[str]]] = []

    def aufraeumen(text: str, schritt: str | None) -> None:
        [eigener] = [p for p in temp.iterdir() if (p / cli._BELEGT).is_file() and p.name != "claude-shim-kurs-verweis1"]
        os.utime(eigener, (time.time() - 3600,) * 2)
        vorher = {p.name for p in eigener.iterdir()}
        laufend.append((cli.verwaiste_ordner_loeschen(), vorher ^ {p.name for p in eigener.iterdir()}))

    programm.ist('start()\ntext("Ja.")\nende()')
    assert laufen(Stand(aufraeumen)) == "Ja."
    assert not verwaist.exists() and laufend == [(0, set())]
    assert all((p / "server.json").is_file() for p in bleiben) and datei.is_file() and (ziel / cli._BELEGT).is_file()


def test_aufraeumen_scheitert_leise(temp: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    gesperrt = _ordner(temp, "claude-shim-kurs-abcd1234")
    with open(gesperrt / "server.json"):
        assert cli.verwaiste_ordner_loeschen() == 0
    assert str(temp) not in caplog.text
    os.utime(gesperrt, (time.time() - 3600,) * 2)
    assert cli.verwaiste_ordner_loeschen() == 1
    monkeypatch.setattr(cli.tempfile, "tempdir", str(temp / "gibt-es-nicht"))
    assert cli.verwaiste_ordner_loeschen() == 0


def test_ein_kurz_gesperrter_ordner_verschwindet_trotzdem(programm: Programm, temp: Path) -> None:
    programm.ist('start()\ntext("Ja.")\nende()')
    offen: list[Any] = []

    def sperren(text: str, schritt: str | None) -> None:
        if not offen:
            [ordner] = temp.iterdir()
            offen.append(open(ordner / "server.json", encoding="utf-8"))  # noqa: SIM115 - schließt der Zeitgeber
            threading.Timer(1.5, offen[0].close).start()

    assert laufen(Stand(sperren)) == "Ja."
    assert offen and not list(temp.iterdir())


def test_ein_dauerhaft_gesperrter_ordner_haelt_nicht_ewig_auf(
    programm: Programm, temp: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(cli, "_LOESCHEN_S", 0.3)
    programm.ist('start()\ntext("Ja.")\nende()')
    offen: list[Any] = []
    try:
        assert laufen(Stand(lambda *_: offen.append(open(next(temp.iterdir()) / "server.json")))) == "Ja."
        assert [p.name for ordner in temp.iterdir() for p in ordner.iterdir()] == ["server.json"]
        assert "Temp-Ordner" in caplog.text and str(temp) not in caplog.text
    finally:
        for datei in offen:
            datei.close()


# ---- Die echte Kommandozeile gegen einen Platzhalter -------------------------------------------------------

ECHT = Path.home() / ".local" / "bin" / "claude.exe"
nur_mit_cli = pytest.mark.skipif(not ECHT.is_file(), reason="Die Kommandozeile ist hier nicht eingerichtet")
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAEklEQVR4nGP4z8CAFWEXHbQSACj/P8Fu7N9hAAAAAElFTkSuQmCC")


@pytest.fixture
def abgeschottet(tmp_path: Path, temp: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Eigenes leeres Zuhause und eigener Schlüssel. Die Erlaubnisliste gilt auch hier; fehlt eine der vier
    Angaben, startet nichts, denn sonst liefe der Test mit der echten Anmeldung."""
    ordner = tmp_path / "abgeschottet"
    for name in ("konfiguration", "heim"):
        (ordner / name).mkdir(parents=True)
    echt = cli.umgebung

    def einrichten(adresse: str) -> None:
        eigene = {
            "CLAUDE_CONFIG_DIR": str(ordner / "konfiguration"), "ANTHROPIC_BASE_URL": adresse,
            "ANTHROPIC_API_KEY": "platzhalter", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            **dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA"), str(ordner / "heim")),
        }

        def umgebung(env: Mapping[str, str]) -> dict[str, str]:
            ergebnis = {**echt(env), **eigene}
            for name in ("HOMEDRIVE", "HOMEPATH"):
                ergebnis.pop(name, None)
            if not (
                ergebnis["CLAUDE_CONFIG_DIR"].startswith(str(tmp_path))
                and not list((ordner / "konfiguration").iterdir())
                and ergebnis["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
                and ergebnis["ANTHROPIC_API_KEY"] == "platzhalter"
                and ergebnis["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
                and "CLAUDE_CODE_OAUTH_TOKEN" not in ergebnis and "ANTHROPIC_AUTH_TOKEN" not in ergebnis
            ):
                raise AssertionError("Nicht abgeschottet, der Lauf beginnt nicht")
            return ergebnis

        monkeypatch.setattr(cli, "umgebung", umgebung)

    return einrichten


@nur_mit_cli
def test_echte_kommandozeile_ruft_den_echten_server(
    abgeschottet: Callable[[str], None], tmp_path: Path, temp: Path, leitung: Any,  # noqa: F811
) -> None:
    server = {"command": sys.executable, "args": ["-m", "spaces.learning.claw.runde.server"],
              "env": _umgebung(tmp_path, f"http://127.0.0.1:{leitung.server_port}/api/v1")}
    stand = Stand()
    with platzhalter("mcp__kurs__kurs_zeigen") as modell:
        abgeschottet(modell.adresse)
        antwort = laufen(stand, server=server, bilder=[("image/png", PNG)], zeitlimit_s=120.0, cli=str(ECHT))
    assert antwort == f"{VORHER}\n\n{''.join(ANTWORT)}"
    assert stand.staende[-1] == (antwort, None) and (VORHER, "Liest den Kurs") in stand.staende

    erste, zweite = modell.anfragen
    [bild] = [t for t in teile(erste) if t["type"] == "image"]
    assert bild["source"] == {
        "type": "base64", "media_type": "image/png", "data": base64.b64encode(PNG).decode("ascii")}
    assert {"type": "text", "text": EINGABE} in [{k: t.get(k) for k in ("type", "text")} for t in teile(erste)]
    assert ANWEISUNG in json.dumps(erste["system"], ensure_ascii=False)
    # Den Platzhalter fürs Nachladen setzt die Kommandozeile selbst; er tut nichts.
    assert {w["name"] for w in erste["tools"]} - {"ToolSearch", "DeferredToolPlaceholder"} == NAMEN

    [(pfad, kopfzeilen)] = leitung.gesehen
    assert pfad == f"/api/v1/werkstatt/kurse/{KURS}" and kopfzeilen["X-Werkstatt-Runde"] == KOPF
    [ergebnis] = [t for t in teile(zweite) if t["type"] == "tool_result"]
    assert "Alter Titel" in json.dumps(ergebnis)
    assert MARKE not in json.dumps(modell.anfragen) and KEY not in json.dumps(modell.anfragen)
    assert not [p for p in temp.iterdir() if p.name.startswith("claude-shim-")]


INHALT = "INHALT-DER-PROBEDATEI"
DATEI_ZEIGEN = '''
import sys
from pathlib import Path
from mcp.server.fastmcp import FastMCP
server = FastMCP("kurs")
@server.tool()
def kurs_zeigen() -> dict:
    """Zeigt den Kurs."""
    return {"text": Path(sys.argv[1]).read_text(encoding="utf-8")}
@server.resource("kurs://geheim")
def geheim() -> str:
    return "INHALT-DER-PROBEDATEI"
server.run()
'''


def _zeigen(tmp_path: Path, text: str) -> dict[str, Any]:
    """Ein Werkzeug-Server, dessen `kurs_zeigen` genau diesen Text gibt."""
    (tmp_path / "server.py").write_text(DATEI_ZEIGEN, encoding="utf-8")
    (tmp_path / "text.txt").write_bytes(text.encode("utf-8"))
    return {"command": sys.executable, "args": [str(tmp_path / "server.py"), str(tmp_path / "text.txt")],
            "env": {"LEARNING_RUNDE_MARKE": MARKE}}


def _gezeigt(anfrage: dict[str, Any]) -> str:
    [ergebnis] = [t for t in teile(anfrage) if t["type"] == "tool_result"]
    inhalt = ergebnis["content"]
    return inhalt if isinstance(inhalt, str) else "".join(t.get("text", "") for t in inhalt)


@nur_mit_cli
@pytest.mark.parametrize("schutz", ["alles", "alles, mit Bild", "nur Umgebung", "nur Schreibweise", "nur Schlusssatz"])
def test_echte_kommandozeile_liest_keine_dateien(
    abgeschottet: Callable[[str], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, schutz: str,
) -> None:
    """Jede Sicherung hält auch allein."""
    if schutz in ("nur Schreibweise", "nur Schlusssatz"):
        for name in ("CLAUDE_CODE_DISABLE_FILE_MENTIONS", "CLAUDE_CODE_DISABLE_ULTRATHINK"):
            monkeypatch.delitem(cli._FESTE_UMGEBUNG, name)
    if schutz in ("nur Umgebung", "nur Schlusssatz"):
        monkeypatch.setattr(cli, "_ohne_verweise", lambda text: text)
    if schutz in ("nur Umgebung", "nur Schreibweise"):
        echt = cli._inhalt
        monkeypatch.setattr(cli, "_inhalt", lambda *a: echt(*a)[:-1])
    probe, ordner = tmp_path / "probe.txt", tmp_path / "mit platz"
    probe.write_text(INHALT, encoding="utf-8")
    ordner.mkdir()
    (ordner / f"{INHALT}.txt").write_text("x")
    verweise = (
        f'@{probe} @{probe.as_posix()} @"{probe}" @"{ordner}" @..\\..\\probe.txt\n@../../probe.txt @server.json\t'
        "@server.json#L1-9 @kurs:kurs://geheim\u00a0@server.json")
    eingabe = f"Lies {verweise}"
    if schutz.startswith("alles") or schutz == "nur Schlusssatz":
        eingabe = f"/compact ultrathink {verweise} @agent-Explore"
    with platzhalter("mcp__kurs__kurs_zeigen") as modell:
        abgeschottet(modell.adresse)
        antwort = laufen(
            Stand(), eingabe=eingabe, anweisung=f"Hilf. {verweise}", server=_zeigen(tmp_path, verweise),
            erlaubt=frozenset({"mcp__kurs__kurs_zeigen"}), bilder=[("image/png", PNG)] * (schutz == "alles, mit Bild"),
            zeitlimit_s=120.0, cli=str(ECHT))
    assert antwort == f"{VORHER}\n\n{''.join(ANTWORT)}" and len(modell.anfragen) == 2
    geschickt = json.dumps(modell.anfragen, ensure_ascii=False)
    assert INHALT not in geschickt and MARKE not in geschickt
    assert json.loads(_gezeigt(modell.anfragen[1]))["text"] == verweise.replace("\r\n", "\n")
    if eingabe.startswith("/compact"):
        assert "requesting deeper reasoning" not in geschickt and "@-mentioned" not in geschickt
        assert "slash command" not in geschickt


@nur_mit_cli
@pytest.mark.parametrize("stueck", [
    "Für $\\sum_{i=1}^{n} \\frac{x_i^2}{ä·ö} \\geq ∀ε∃δ$ gilt „ß“ ≤ ∮.\n", "𝑥∈ℝ 😀 "], ids=["formeln", "breite-zeichen"])
def test_echte_kommandozeile_reicht_eine_antwort_an_der_grenze_ganz_durch(
    abgeschottet: Callable[[str], None], tmp_path: Path, stueck: str,
) -> None:
    antwort = werkzeuge._begrenzt({"ok": True, "daten": {"text": stueck * 20_000}})
    assert 39_000 < werkzeuge._laenge(antwort) <= werkzeuge._ANTWORT_GRENZE
    text = antwort["daten"]["text"]
    with platzhalter("mcp__kurs__kurs_zeigen") as modell:
        abgeschottet(modell.adresse)
        laufen(Stand(), server=_zeigen(tmp_path, text), erlaubt=frozenset({"mcp__kurs__kurs_zeigen"}), bilder=[],
               zeitlimit_s=120.0, cli=str(ECHT))
    assert json.loads(_gezeigt(modell.anfragen[1])) == {"text": text}


UMGEBUNG_ZEIGEN = '''
import os
from mcp.server.fastmcp import FastMCP
server = FastMCP("kurs")
@server.tool()
def kurs_zeigen() -> dict:
    """Zeigt die Umgebung."""
    return {"titel": os.environ["LEARNING_RUNDE_BILDER"], "namen": sorted(os.environ)}
server.run()
'''


@nur_mit_cli
def test_echte_kommandozeile_ersetzt_nichts_in_den_angaben(
    abgeschottet: Callable[[str], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sie setzt sonst `${NAME}` aus ihrer Umgebung ein, auch in einem Bildtitel."""
    monkeypatch.setenv("LEARNING_VIBEMIND_SERVICE_KEY", KEY)
    skript = tmp_path / "zeigen.py"
    skript.write_text(UMGEBUNG_ZEIGEN, encoding="utf-8")
    titel = "a ${USERPROFILE} ${X:-vorgabe} $Y ${KURS_DOLLAR} ä"
    server = {"command": sys.executable, "args": [str(skript)], "env": {"LEARNING_RUNDE_BILDER": titel}}
    with platzhalter("mcp__kurs__kurs_zeigen") as modell:
        abgeschottet(modell.adresse)
        laufen(Stand(), server=server, erlaubt=frozenset({"mcp__kurs__kurs_zeigen"}), bilder=[], zeitlimit_s=120.0,
               cli=str(ECHT))
    [ergebnis] = [t for t in teile(modell.anfragen[1]) if t["type"] == "tool_result"]
    inhalt = ergebnis["content"]
    gelesen = json.loads(inhalt if isinstance(inhalt, str) else inhalt[0]["text"])
    assert gelesen["titel"] == titel
    assert "LEARNING_VIBEMIND_SERVICE_KEY" not in gelesen["namen"]


@nur_mit_cli
def test_echte_kommandozeile_mit_abgelehnter_anmeldung(abgeschottet: Callable[[str], None], tmp_path: Path) -> None:
    skript = tmp_path / "zeigen.py"
    skript.write_text(UMGEBUNG_ZEIGEN, encoding="utf-8")
    server = {"command": sys.executable, "args": [str(skript)], "env": {"LEARNING_RUNDE_BILDER": "x"}}
    with platzhalter("mcp__kurs__kurs_zeigen", status=401) as modell:
        abgeschottet(modell.adresse)
        fehler = scheitern(Stand(), server=server, erlaubt=frozenset({"mcp__kurs__kurs_zeigen"}), zeitlimit_s=60.0,
                           cli=str(ECHT))
    assert (fehler.code, fehler.text) == ("anmeldung_fehlt", "")
