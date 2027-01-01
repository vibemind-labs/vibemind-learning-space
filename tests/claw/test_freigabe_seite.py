"""The local approval page: only a person in a browser on this machine can publish."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import httpx
import pytest

from spaces.learning.claw import server as server_module, werkzeuge
from spaces.learning.claw.freigabe import FreigabeAbgelehnt, FreigabeStore
from spaces.learning.claw.freigabe_seite import FreigabeSeite
from spaces.learning.claw.learning_client import LearningClient
from spaces.learning.claw.server import BearerAuth, FreigabeWeiche

PORT = 8139
ORIGIN = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[FreigabeStore]:
    s = FreigabeStore()
    monkeypatch.setattr(werkzeuge, "_freigaben", s)
    yield s


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def fake_freigeben(geheimnis: str) -> dict[str, object]:
        try:
            anzeige = werkzeuge._freigaben.einloesen(geheimnis)
        except FreigabeAbgelehnt as error:
            return {"ok": False, "fehler": error.grund}
        calls.append(anzeige.job_id)
        return {"ok": True, "daten": {"job_id": anzeige.job_id, "zustand": "published"}}

    monkeypatch.setattr(werkzeuge, "freigeben", fake_freigeben)
    return calls


async def _mcp(scope, receive, send) -> None:  # stands in for the MCP app
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"mcp"})


def _call(method: str, path: str, *, client: str = "127.0.0.1", headers=None) -> httpx.Response:
    app = FreigabeWeiche(BearerAuth(_mcp, "t" * 40), FreigabeSeite(PORT))
    transport = httpx.ASGITransport(app=app, client=(client, 50000))

    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as http:
            return await http.request(method, path, headers=headers or {})

    return asyncio.run(go())


def _pending(store: FreigabeStore, titel: str = "Akku sicher") -> str:
    return store.merken(
        "job-1",
        8,
        3,
        {
            "job_id": "job-1",
            "titel": titel,
            "kapitel": [{"titel": "Vor der Arbeit", "lektionen": ["Check"], "aufgaben": 3}],
            "unbelegte_aussagen": [],
            "revision": 8,
            "kurs_revision": 3,
        },
    ).geheimnis


def test_page_shows_the_outline_and_a_button(store) -> None:
    secret = _pending(store)
    page = _call("GET", f"/freigabe/{secret}")
    assert page.status_code == 200
    assert "Akku sicher" in page.text and "Vor der Arbeit" in page.text
    assert '<form method="post">' in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    # Live (24.10.): with "no-referrer" Chrome sent "Origin: null" on the button's
    # form post and the real click was refused. "same-origin" still keeps the
    # secret link from other sites and lets the browser send this page's Origin.
    assert page.headers["referrer-policy"] == "same-origin"


def test_titles_are_escaped(store) -> None:
    secret = _pending(store, titel="<script>alert(1)</script>")
    page = _call("GET", f"/freigabe/{secret}")
    assert "<script>alert(1)</script>" not in page.text and "&lt;script&gt;" in page.text


def test_button_with_own_origin_publishes_once(store, published) -> None:
    secret = _pending(store)
    first = _call("POST", f"/freigabe/{secret}", headers={"Origin": ORIGIN})
    again = _call("POST", f"/freigabe/{secret}", headers={"Origin": ORIGIN})
    assert first.status_code == 200 and "Veroeffentlicht" in first.text
    assert again.status_code != 200
    assert published == ["job-1"]


@pytest.mark.parametrize("origin", [None, "http://evil.example", "null"])
def test_cross_site_or_missing_origin_cannot_publish(store, published, origin) -> None:
    secret = _pending(store)
    headers = {"Origin": origin} if origin else {}
    response = _call("POST", f"/freigabe/{secret}", headers=headers)
    assert response.status_code == 403
    assert published == []


def test_non_loopback_client_or_foreign_host_is_refused(store, published) -> None:
    secret = _pending(store)
    remote = _call("GET", f"/freigabe/{secret}", client="192.168.1.20")
    rebound = _call("GET", f"/freigabe/{secret}", headers={"Host": f"evil.example:{PORT}"})
    assert remote.status_code == 403 and rebound.status_code == 403


def test_unknown_or_malformed_secret(store) -> None:
    assert _call("GET", "/freigabe/" + "a" * 32).status_code == 410
    assert _call("GET", "/freigabe/short").status_code == 404
    # A traversal is normalized away before routing and lands behind the bearer check.
    assert _call("GET", "/freigabe/../etc").status_code == 401


def test_mcp_path_still_requires_the_bearer_token(store) -> None:
    assert _call("POST", "/mcp").status_code == 401
    ok = _call("POST", "/mcp", headers={"Authorization": "Bearer " + "t" * 40})
    assert ok.status_code == 200 and ok.text == "mcp"


def test_page_lists_the_non_blocking_ai_notes_escaped(store) -> None:
    secret = store.merken(
        "job-2", 8, 3,
        {"job_id": "job-2", "titel": "Akku", "kapitel": [], "unbelegte_aussagen": [],
         "ki_hinweise": ["Kapiteltitel <lang>"], "revision": 8, "kurs_revision": 3},
    ).geheimnis
    page = _call("GET", f"/freigabe/{secret}")
    assert "Hinweise der KI-Pruefung" in page.text
    assert "Kapiteltitel &lt;lang&gt;" in page.text


# Werkstatt release: comparison and findings, button only when nothing blocks; also from the
# phone through `tailscale serve` (client stays loopback, Host/Origin are the configured base).

BASIS = "https://pc.example.ts.net"
HANDY_HOST = "pc.example.ts.net"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _ohne_handy_basis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEARNING_CLAW_FREIGABE_BASIS", raising=False)


@pytest.fixture
def uhr(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(werkzeuge, "_freigaben", FreigabeStore(clock=clock))
    return clock


@pytest.fixture
def werkstatt_freigegeben(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def fake(geheimnis: str) -> dict[str, object]:
        try:
            anzeige = werkzeuge._freigaben.einloesen(geheimnis, art="werkstatt")
        except FreigabeAbgelehnt as error:
            return {"ok": False, "fehler": error.grund}
        calls.append(anzeige.job_id)
        return {"ok": True, "daten": {
            "learnhouse_revision": 8,
            "katalog": {"items": 4, "konzepte": 2, "lernstand_uebernommen": 1},
        }}

    monkeypatch.setattr(werkzeuge, "werkstatt_freigeben", fake)
    return calls


def _werkstatt(blockiert: bool = False, titel: str = "PowerShell Grundlagen") -> str:
    eintrag = {"task_id": "t1", "kapitel": "K1", "summary": "Dateien <pruefen>",
               "fassung_alt": 2, "fassung_neu": 4}
    return werkzeuge._freigaben.merken(
        "f-1", 3, 7,
        {
            "art": "werkstatt", "course_id": "kurs-1", "titel": titel, "nummer": 3,
            "learnhouse_revision": 7, "blockiert": blockiert, "nichts_zu_veroeffentlichen": False,
            "vergleich": {
                "neu": [], "geaendert": [eintrag],
                "textkorrektur": [{**eintrag, "summary": "Ordner wechseln"}],
                "geloescht": [{**eintrag, "summary": "Alte Aufgabe", "fassung_neu": None}],
                "unveraendert": 5,
            },
            "befunde": [{"code": "address_mixed", "task_id": None, "blockierend": blockiert,
                         "text": "Der Kurs mischt Du und Sie."}],
        },
        art="werkstatt",
    ).geheimnis


def test_werkstatt_seite_zeigt_vergleich_und_befunde(uhr) -> None:
    secret = _werkstatt()
    page = _call("GET", f"/freigabe/{secret}")
    assert page.status_code == 200
    for text in ("PowerShell Grundlagen", "Geändert", "Textkorrektur", "Gelöscht",
                 "Dateien &lt;pruefen&gt;", "Fassung 2 → 4", "Ordner wechseln", "Alte Aufgabe",
                 "Der Kurs mischt Du und Sie.", "Unverändert: 5"):
        assert text in page.text, text
    assert '<button type="submit"' in page.text
    assert 'name="viewport"' in page.text


_LERNSTAND_NEU = (
    "Kommt zu einem Thema eine Aufgabe neu dazu oder wird eine geändert oder gelöscht, fängt der "
    "Lernstand zu diesem Thema neu an."
)


def _seite_mit(vergleich: dict[str, object], **angaben: object) -> str:
    secret = werkzeuge._freigaben.merken(
        "f-9", 3, 7,
        {"art": "werkstatt", "course_id": "kurs-1", "titel": "Kurs", "nummer": 3, "learnhouse_revision": 7,
         "blockiert": False, "nichts_zu_veroeffentlichen": False, "vergleich": vergleich, "befunde": [], **angaben},
        art="werkstatt",
    ).geheimnis
    return _call("GET", f"/freigabe/{secret}").text


@pytest.mark.parametrize("art", ["neu", "geaendert", "geloescht", "textkorrektur"])
def test_werkstatt_seite_sagt_wann_der_lernstand_neu_anfaengt(uhr, art: str) -> None:
    eintrag = {"task_id": "t1", "kapitel": "K1", "summary": "Dateien", "fassung_alt": 1, "fassung_neu": 2}
    text = _seite_mit({art: [eintrag]}, letzte="2026-12-01T10:00:00+00:00")
    assert (_LERNSTAND_NEU in text) is (art != "textkorrektur")
    assert ("Textkorrektur (Lösung unverändert): 1" in text) is (art == "textkorrektur")
    assert "Lernstand bleibt" not in text
    # Before the first release there is nothing to lose; an older Learning does not say.
    assert _LERNSTAND_NEU not in _seite_mit({art: [eintrag]}, letzte=None)
    assert _LERNSTAND_NEU not in _seite_mit({art: [eintrag]})


def test_werkstatt_seite_nennt_aufgaben_ohne_artvorsatz(uhr) -> None:
    eintrag = {"task_id": "t1", "kapitel": "K1", "fassung_alt": None, "fassung_neu": 1}
    text = _seite_mit({"neu": [{**eintrag, "summary": "number: Nullstelle berechnen"}, {**eintrag, "summary": ""}]})
    assert "<strong>Nullstelle berechnen</strong>" in text and "number:" not in text
    assert "<strong>Ohne Kurzfassung</strong>" in text


def test_blockierte_werkstatt_seite_hat_keinen_aktiven_knopf(uhr, werkstatt_freigegeben) -> None:
    secret = _werkstatt(blockiert=True)
    page = _call("GET", f"/freigabe/{secret}")
    assert page.status_code == 200
    assert "blockiert" in page.text and "disabled" in page.text
    assert 'type="submit"' not in page.text
    post = _call("POST", f"/freigabe/{secret}", headers={"Origin": ORIGIN})
    assert post.status_code == 409
    assert werkstatt_freigegeben == []


def test_freigabe_seite_gilt_einmal(uhr, werkstatt_freigegeben, published) -> None:
    secret = _werkstatt()
    first = _call("POST", f"/freigabe/{secret}", headers={"Origin": ORIGIN})
    again = _call("POST", f"/freigabe/{secret}", headers={"Origin": ORIGIN})
    assert first.status_code == 200, first.text
    assert "Freigegeben" in first.text and "LearnHouse-Revision 8" in first.text
    assert "4 Aufgaben" in first.text
    assert again.status_code != 200
    assert werkstatt_freigegeben == ["f-1"] and published == []
    # After 10 minutes a fresh page is refused as well.
    spaet = _werkstatt()
    uhr.now += 601
    assert _call("GET", f"/freigabe/{spaet}").status_code == 410
    assert _call("POST", f"/freigabe/{spaet}", headers={"Origin": ORIGIN}).status_code != 200
    assert werkstatt_freigegeben == ["f-1"]


def test_werkstatt_seite_zeigt_katalogfehler(uhr, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = _werkstatt()

    def fake(geheimnis: str) -> dict[str, object]:
        werkzeuge._freigaben.einloesen(geheimnis, art="werkstatt")
        return {"ok": True, "daten": {"learnhouse_revision": 8, "katalog_fehler": "OperationalError"}}

    monkeypatch.setattr(werkzeuge, "werkstatt_freigeben", fake)
    page = _call("POST", f"/freigabe/{secret}", headers={"Origin": ORIGIN})
    assert page.status_code == 200
    assert "LearnHouse-Revision 8" in page.text and "OperationalError" in page.text


def test_freigabe_seite_akzeptiert_konfigurierten_handy_host(
    uhr, werkstatt_freigegeben, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEARNING_CLAW_FREIGABE_BASIS", BASIS)
    secret = _werkstatt()
    page = _call("GET", f"/freigabe/{secret}", headers={"Host": HANDY_HOST})
    assert page.status_code == 200
    post = _call("POST", f"/freigabe/{secret}", headers={"Host": HANDY_HOST, "Origin": BASIS})
    assert post.status_code == 200, post.text
    assert werkstatt_freigegeben == ["f-1"]


def test_fremder_host_bleibt_403(uhr, werkstatt_freigegeben, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = _werkstatt()
    # Without the setting the phone host is just another foreign host.
    assert _call("GET", f"/freigabe/{secret}", headers={"Host": HANDY_HOST}).status_code == 403
    monkeypatch.setenv("LEARNING_CLAW_FREIGABE_BASIS", BASIS)
    for host in ("evil.example", "other.example.ts.net", f"{HANDY_HOST}:8443", f"x{HANDY_HOST}"):
        assert _call("GET", f"/freigabe/{secret}", headers={"Host": host}).status_code == 403, host
    fremd = _call("POST", f"/freigabe/{secret}",
                  headers={"Host": HANDY_HOST, "Origin": "https://evil.example"})
    assert fremd.status_code == 403
    unsicher = _call("POST", f"/freigabe/{secret}",
                     headers={"Host": HANDY_HOST, "Origin": f"http://{HANDY_HOST}"})
    assert unsicher.status_code == 403
    entfernt = _call("GET", f"/freigabe/{secret}", client="100.64.0.9", headers={"Host": HANDY_HOST})
    assert entfernt.status_code == 403
    assert werkstatt_freigegeben == []


def test_werkstatt_seite_zeigt_was_offline_geht(uhr) -> None:
    secret = werkzeuge._freigaben.merken(
        "f-2", 4, 7,
        {
            "art": "werkstatt", "course_id": "kurs-1", "titel": "Kurs", "nummer": 4,
            "learnhouse_revision": 7, "blockiert": False, "nichts_zu_veroeffentlichen": False,
            "vergleich": {
                "neu": [], "geaendert": [], "textkorrektur": [], "unveraendert": 1,
                "geloescht": [{"task_id": "t1", "kapitel": "K1", "summary": "Alt",
                               "fassung_alt": 1, "fassung_neu": None}],
                "offline": [
                    {"key": "l1", "art": "lesson", "titel": "Lektion <alt>"},
                    {"key": "a1", "art": "task", "titel": "Frage alt"},
                ],
                "zusammengefuehrt": [{"key": "l2", "art": "lesson", "titel": "Lektion B"}],
            },
            "befunde": [],
        },
        art="werkstatt",
    ).geheimnis
    page = _call("GET", f"/freigabe/{secret}")
    assert page.status_code == 200
    assert "Geht offline: 3" in page.text
    assert "Lektion &lt;alt&gt;" in page.text and "<alt>" not in page.text
    assert "Frage alt" in page.text and "Lektion B" in page.text
    assert "zusammengeführt" in page.text
    assert '<button type="submit"' in page.text  # not blocking


def test_werkstatt_seite_ohne_offline_hat_keinen_abschnitt(uhr) -> None:
    page = _call("GET", f"/freigabe/{_werkstatt()}")
    assert "Geht offline" not in page.text


@pytest.mark.parametrize(
    ("basis", "host", "origin"),
    [
        ("https://PC.Example.ts.net", "pc.example.ts.net", "https://pc.example.ts.net"),
        ("https://pc.example.ts.net:443", "pc.example.ts.net", "https://pc.example.ts.net"),
        ("https://pc.example.ts.net", "PC.EXAMPLE.TS.NET", "https://PC.example.ts.net"),
        ("https://pc.example.ts.net:8443", "pc.example.ts.net:8443", "https://pc.example.ts.net:8443"),
    ],
)
def test_handy_host_ohne_gross_klein_und_ohne_443(
    uhr, werkstatt_freigegeben, monkeypatch: pytest.MonkeyPatch, basis: str, host: str, origin: str
) -> None:
    monkeypatch.setenv("LEARNING_CLAW_FREIGABE_BASIS", basis)
    secret = _werkstatt()
    assert _call("GET", f"/freigabe/{secret}", headers={"Host": host}).status_code == 200
    post = _call("POST", f"/freigabe/{secret}", headers={"Host": host, "Origin": origin})
    assert post.status_code == 200, post.text
    assert werkstatt_freigegeben == ["f-1"]


def test_handy_basis_mit_anderem_port_behaelt_den_port(uhr, monkeypatch: pytest.MonkeyPatch) -> None:
    from spaces.learning.claw.freigabe import handy_basis

    monkeypatch.setenv("LEARNING_CLAW_FREIGABE_BASIS", "https://PC.example.ts.net:8443/")
    assert handy_basis() == ("https://pc.example.ts.net:8443", "pc.example.ts.net:8443")
    monkeypatch.setenv("LEARNING_CLAW_FREIGABE_BASIS", "https://PC.example.ts.net:443")
    assert handy_basis() == ("https://pc.example.ts.net", "pc.example.ts.net")
    secret = _werkstatt()
    monkeypatch.setenv("LEARNING_CLAW_FREIGABE_BASIS", "https://pc.example.ts.net:8443")
    assert _call("GET", f"/freigabe/{secret}", headers={"Host": HANDY_HOST}).status_code == 403


def test_produktiver_uvicorn_umschreibt_den_client_nicht_per_forwarded_for(
    uhr, werkstatt_freigegeben, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Behind `tailscale serve` the peer is 127.0.0.1 and X-Forwarded-For names the phone."""
    import uvicorn
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    monkeypatch.setenv("LEARNING_CLAW_FREIGABE_BASIS", BASIS)
    secret = _werkstatt()
    app = FreigabeWeiche(BearerAuth(_mcp, "t" * 40), FreigabeSeite(PORT))
    config = uvicorn.Config(app, **server_module.uvicorn_settings("127.0.0.1", PORT))
    config.load()
    loaded = config.loaded_app
    assert not isinstance(loaded, ProxyHeadersMiddleware)

    transport = httpx.ASGITransport(app=loaded, client=("127.0.0.1", 50000))

    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as http:
            return await http.get(
                f"/freigabe/{secret}",
                headers={"Host": HANDY_HOST, "x-forwarded-for": "100.84.127.84",
                         "x-forwarded-proto": "https", "x-forwarded-host": HANDY_HOST},
            )

    assert asyncio.run(go()).status_code == 200


_KATEX = "https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/"


def _katex_pruefen(page) -> None:
    for datei in ("katex.min.css", "katex.min.js", "contrib/auto-render.min.js"):
        tag = next(t for t in page.text.split("<") if f"{_KATEX}{datei}" in t)
        assert 'integrity="sha384-' in tag and 'crossorigin="anonymous"' in tag
    assert "throwOnError:false" in page.text
    assert "left:'$$'" in page.text and "left:'$'" in page.text
    csp = page.headers["content-security-policy"]
    # Only the pinned KaTeX path, not all of jsDelivr.
    katex = "https://cdn.jsdelivr.net/npm/katex@0.16.11/"
    assert f"script-src {katex} 'sha256-" in csp
    assert f"style-src 'unsafe-inline' {katex};" in csp and f"font-src {katex};" in csp
    assert "https://cdn.jsdelivr.net " not in csp and "https://cdn.jsdelivr.net;" not in csp
    assert "'unsafe-inline'" not in csp.split("style-src")[0]


def test_page_loads_katex_with_sri_and_keeps_formula_text_escaped(store) -> None:
    secret = _pending(store, titel="Wert $x^2$ <b>fett</b>")
    page = _call("GET", f"/freigabe/{secret}")
    assert page.status_code == 200
    _katex_pruefen(page)
    assert "$x^2$ &lt;b&gt;fett&lt;/b&gt;" in page.text and "<b>fett</b>" not in page.text



def test_werkstatt_seite_neu_ausliefern_zeigt_satz_und_knopf(uhr) -> None:
    secret = werkzeuge._freigaben.merken(
        "f-3", 5, 7,
        {
            "art": "werkstatt", "course_id": "kurs-1", "titel": "Kurs", "nummer": 5,
            "learnhouse_revision": 7, "blockiert": False, "nichts_zu_veroeffentlichen": False,
            "vergleich": {"neu": [], "geaendert": [], "textkorrektur": [], "geloescht": [],
                          "unveraendert": 3, "neu_ausliefern": True},
            "befunde": [],
        },
        art="werkstatt",
    ).geheimnis
    page = _call("GET", f"/freigabe/{secret}")
    assert page.status_code == 200
    assert "Am Inhalt hat sich nichts geändert" in page.text
    assert "neu ausgeliefert" in page.text
    assert '<button type="submit"' in page.text


def test_werkstatt_seite_zeigt_geaenderte_regeln_fuer_programmieraufgaben(uhr) -> None:
    secret = werkzeuge._freigaben.merken(
        "f-4", 6, 7,
        {
            "art": "werkstatt", "course_id": "kurs-1", "titel": "Kurs", "nummer": 6,
            "learnhouse_revision": 7, "blockiert": False, "nichts_zu_veroeffentlichen": False,
            "vergleich": {"neu": [], "geaendert": [], "textkorrektur": [], "geloescht": [], "unveraendert": 3,
                          "code_regeln": {"pakete": "ohne_frage", "daten": "nie"},
                          "code_regeln_vorher": {"daten": "ohne_frage"}},
            "befunde": [],
        },
        art="werkstatt",
    ).geheimnis
    page = _call("GET", f"/freigabe/{secret}")
    assert page.status_code == 200
    assert "Regeln für Programmieraufgaben" in page.text
    assert "Pakete laden (numpy, matplotlib): ohne Frage (bisher: mit Frage)" in page.text
    assert "Übungsdaten lesen: nie (bisher: ohne Frage)" in page.text
    # Was gleich bleibt, steht nicht in der Liste.
    assert "ein Diagramm ausgeben" not in page.text
    assert '<button type="submit"' in page.text


def test_werkstatt_seite_ohne_regelaenderung_nennt_keine_regeln(uhr) -> None:
    secret = werkzeuge._freigaben.merken(
        "f-5", 7, 7,
        {
            "art": "werkstatt", "course_id": "kurs-1", "titel": "Kurs", "nummer": 7,
            "learnhouse_revision": 7, "blockiert": False, "nichts_zu_veroeffentlichen": False,
            "vergleich": {"neu": [], "geaendert": [], "textkorrektur": [], "geloescht": [], "unveraendert": 3,
                          "neu_ausliefern": True, "code_regeln": {"pakete": "ohne_frage"}},
            "befunde": [],
        },
        art="werkstatt",
    ).geheimnis
    assert "Regeln für Programmieraufgaben" not in _call("GET", f"/freigabe/{secret}").text


# Title, subject and order: only there if they changed.


def _kursaenderung(**vergleich: object) -> str:
    return werkzeuge._freigaben.merken(
        "f-6", 8, 7,
        {
            "art": "werkstatt", "course_id": "kurs-1", "titel": "Kurs", "nummer": 8,
            "learnhouse_revision": 7, "blockiert": False, "nichts_zu_veroeffentlichen": not vergleich,
            "vergleich": {"neu": [], "geaendert": [], "textkorrektur": [], "geloescht": [], "unveraendert": 2,
                          **vergleich},
            "befunde": [],
        },
        art="werkstatt",
    ).geheimnis


def _kapitel(name: str, *titel: str) -> dict[str, object]:
    return {"kapitel": name, "aufgaben": [{"task_id": f"t-{t}", "titel": t} for t in titel]}


def test_werkstatt_seite_zeigt_titel_fach_und_reihenfolge(uhr) -> None:
    page = _call("GET", "/freigabe/" + _kursaenderung(
        titel={"alt": "Alter <i>Titel</i>", "neu": "<script>alert(1)</script>"},
        fach_vorher="terminal", fach="mathe",
        reihenfolge={"vorher": [_kapitel("K <1>", "Erste <a>", "Zweite")],
                     "jetzt": [_kapitel("K <1>", "Zweite"), _kapitel("K2", "Erste <a>")]},
    ))
    assert page.status_code == 200
    assert "Titel (bisher → neu)" in page.text
    assert "Alter &lt;i&gt;Titel&lt;/i&gt; → &lt;script&gt;alert(1)&lt;/script&gt;" in page.text
    assert "Fach (bisher → neu)" in page.text and "Terminal → Mathe" in page.text
    _, _, folge = page.text.partition("Reihenfolge oder Kapitel geändert")
    bisher, _, jetzt = folge.partition("Neu:")
    assert "Bisher:" in bisher and bisher.index("Erste &lt;a&gt;") < bisher.index("Zweite") and "K2" not in bisher
    assert jetzt.index("Zweite") < jetzt.index("K2") < jetzt.index("Erste &lt;a&gt;") and "K &lt;1&gt;" in jetzt
    for roh in ("<script>alert", "<i>", "<a>", "<1>", "t-Zweite"):
        assert roh not in page.text, roh
    # Neither sentence denies what stands above.
    assert "hat sich nichts geändert" not in page.text and "Unverändert:" not in page.text
    assert "Aufgaben mit unverändertem Inhalt: 2" in page.text
    assert '<button type="submit"' in page.text


@pytest.mark.parametrize(("vergleich", "da"), [
    ({"titel": {"alt": "", "neu": "Neu"}}, "Titel (bisher"),
    ({"fach_vorher": "consulting", "fach": "<b>x</b>"}, "Fach (bisher"),
    ({"reihenfolge": {"vorher": [_kapitel("A", "x")], "jetzt": [_kapitel("B", "x")]}}, "Reihenfolge oder Kapitel"),
])
def test_werkstatt_seite_zeigt_nur_was_sich_geaendert_hat(uhr, vergleich, da) -> None:
    page = _call("GET", f"/freigabe/{_kursaenderung(**vergleich)}")
    abschnitte = ("Titel (bisher", "Fach (bisher", "Reihenfolge oder Kapitel")
    assert page.status_code == 200 and [a for a in abschnitte if a in page.text] == [da]
    assert "hat sich nichts geändert" not in page.text and "<b>x</b>" not in page.text


def test_aelterer_vergleich_sieht_aus_wie_bisher(uhr) -> None:
    page = _call("GET", f"/freigabe/{_kursaenderung()}")
    assert page.status_code == 200
    assert (
        "<p>Freigabe Nr. 8 gegenüber der letzten Freigabe:</p><p>Unverändert: 2</p>"
        "<p>Seit der letzten Freigabe hat sich nichts geändert.</p>"
    ) in page.text


# "Sichtbar für": read from LearnHouse when the page is opened; never holds a release up.

KURS = "11111111-1111-4111-8111-111111111111"


def _learning(monkeypatch: pytest.MonkeyPatch, antwort) -> list[httpx.Request]:
    anfragen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        anfragen.append(request)
        return antwort()

    monkeypatch.setattr(
        werkzeuge, "_client",
        lambda: LearningClient(
            "http://127.0.0.1:8090/api/v1", "http://127.0.0.1:8091/mcp", "k" * 40,
            transport=httpx.MockTransport(handle),
        ),
    )
    return anfragen


def _nicht_erreichbar() -> httpx.Response:
    raise httpx.ConnectError("down")


def _projektion(**felder: object) -> httpx.Response:
    return httpx.Response(200, json={
        "course_id": KURS, "revision": 3, "course": {"course": {"title": "Akku", **felder}},
    })


def _offen(art: str) -> str:
    return werkzeuge._freigaben.merken(
        "job-1", 8, 3,
        {"titel": "Akku", "kapitel": [], "vergleich": {}, "nummer": 1, "course_id": KURS},
        art=art,
    ).geheimnis


@pytest.mark.parametrize("art", ["kurs", "werkstatt"])
@pytest.mark.parametrize(
    ("wert", "text"),
    [
        ("alle", "Sichtbar für: Alle in VibeMind"),
        ("bestimmte", "Sichtbar für: Nur bestimmte Personen"),
        (None, "Sichtbar für: Wie bisher"),
    ],
)
def test_seite_zeigt_fuer_wen_der_kurs_sichtbar_ist(store, monkeypatch, art, wert, text) -> None:
    anfragen = _learning(monkeypatch, lambda: _projektion(sichtbarkeit=wert))
    page = _call("GET", f"/freigabe/{_offen(art)}")
    assert page.status_code == 200 and text in page.text
    assert "Sichtbarkeit nicht abrufbar" not in page.text
    (anfrage,) = anfragen
    assert anfrage.method == "GET" and anfrage.url.path == f"/api/v1/courses/{KURS}"


@pytest.mark.parametrize("art", ["kurs", "werkstatt"])
@pytest.mark.parametrize(
    "antwort",
    [
        _nicht_erreichbar,
        lambda: httpx.Response(503),
        lambda: httpx.Response(404, json={"code": "not_found", "message": "x"}),
        _projektion,  # older LearnHouse without the field
        lambda: _projektion(sichtbarkeit="<b>neu</b>"),
        lambda: _projektion(sichtbarkeit=["alle"]),
        lambda: httpx.Response(200, json={"course": None}),
    ],
    ids=["down", "503", "404", "field missing", "unknown", "list", "no course"],
)
def test_ohne_auskunft_bleibt_das_freigeben_moeglich(
    store, published, werkstatt_freigegeben, monkeypatch, art, antwort
) -> None:
    _learning(monkeypatch, antwort)
    secret = _offen(art)
    page = _call("GET", f"/freigabe/{secret}")
    assert page.status_code == 200
    assert "Sichtbarkeit nicht abrufbar" in page.text and "Sichtbar für" not in page.text
    assert '<button type="submit"' in page.text and "<b>neu</b>" not in page.text
    post = _call("POST", f"/freigabe/{secret}", headers={"Origin": ORIGIN})
    assert post.status_code == 200
    assert published + werkstatt_freigegeben == ["job-1"]


def test_anzeige_ohne_kurskennung_fragt_nicht_nach(store, monkeypatch) -> None:
    anfragen = _learning(monkeypatch, lambda: _projektion(sichtbarkeit="alle"))
    page = _call("GET", f"/freigabe/{_pending(store)}")
    assert "Sichtbarkeit nicht abrufbar" in page.text and anfragen == []
