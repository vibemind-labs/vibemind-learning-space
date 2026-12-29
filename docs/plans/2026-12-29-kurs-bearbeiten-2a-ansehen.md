# Kurse bearbeiten, Stufe 2a „Ansehen“ – Bauplan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eine Seite je Kurs zeigt Aufbau, Aufgaben in der Form der Lernfläche, Befunde und Fassungen; Admins holen Fassungen zurück und übernehmen ältere Kurse.

**Architecture:** Learning rechnet Befunde an einer Stelle für Seite und Freigabe, liefert den Kursstand über eigene Dienst-Wege und die Aufgabe als eingebettete Ansicht aus denselben Bausteinen wie die Lernfläche. Der LearnHouse-Fork entscheidet über Rechte und reicht weiter. Die Seite liegt in der Verwaltung.

**Tech Stack:** Learning: Python 3.12, FastAPI, SQLAlchemy, pytest, Vanilla-JS mit `node --test`. Fork: FastAPI, SQLModel, pytest; Next.js, React, Tailwind, `bun test`.

**Spec:** `docs/specs/2026-12-29-kurs-bearbeiten-design.md` (Stufe 2a in Abschnitt 8)

Baum L = Learning, Zweig `cc/kurs-bearbeiten` (Aufgaben 1–7), Pfade ab `spaces/learning/`. Baum F = LearnHouse-Fork, neuer Zweig (Aufgaben 8–11), API-Pfade ab `apps/api/src/`, Web-Pfade ab `apps/web/`. **F baut auf dem Fork-Stand d4260d52 auf.**

## Global Constraints

- Rechte: Admin des Anbieters (`role_id` 1) und Root sehen und ändern; Kursleitung dieses Kurses (`kursleitung.leitet`, Mitglied des Anbieters) sieht nur an; alle anderen angemeldeten Personen bekommen 404, auch `role_id` 2 und 3 ohne Leitung; abgemeldet 401, Zugangsschlüssel (API) 403 wie in der Verwaltung. „Ändern“ heißt in 2a: zurückholen, übernehmen, Fach wählen.
- Zwei-Faktor- und Anmelderegeln des Anbieters gelten wie in der Verwaltung.
- Learning bekommt vom Fork Dienstschlüssel, geprüfte Person und Kurs, nie eine Rolle. Kein Schlüssel und keine Personenkennung erreicht den Browser.
- Jeder Weg mit `task_id` prüft in Learning, dass die Aufgabe zum genannten Kurs gehört, sonst 404 `aufgabe_unbekannt`.
- Lösungen, Tests und Dateiinhalte stehen nie in der eingebetteten Ansicht, nur in der Antwort für Berechtigte.
- Lesen schreibt nichts, auch keine Quellenstände. Übernehmen, Zurückholen und Fachwechsel ändern nichts am veröffentlichten Kurs.
- Keine Änderung am Datenbankschema. Gespeicherte Fassungen werden nie verändert.
- Zustände einer Aufgabe: `geprueft`, `hinweis`, `blockiert`, `in_arbeit`, `idee`. Texte: „Geprüft“, „Hinweis“, „Blockiert die Freigabe“, „Wird gebaut“, „Noch Idee“; immer Zeichen und Text, nie nur Farbe.
- Arten: quiz „Auswahl“, open „Offen“, case „Fall“, cloze „Lückentext“, ordering „Reihenfolge“, matching „Zuordnung“, number „Zahl“, sketch „Skizze“, code „Code“. Fächer: terminal „Terminal“, mathe „Mathe“, consulting „Consulting“.
- Oberflächentexte deutsch mit „Sie“, echte Umlaute. Beide Repos sind öffentlich: „Betreiber“, keine Namen, Marken, Kunden, Adressen.
- Kein Push, Merge, Dienst, Docker, Modellaufruf, keine echte Datenbank, keine Geheimnisdateien, nichts installieren. Was ohne PostgreSQL oder Browser nicht geprüft ist, als „nicht geprüft“ melden.

## Review Focus

1. Eine Fassung wurde zweimal hintereinander zurückgeholt, die ursprüngliche hatte einen Befund des Prüfers: Der Befund bleibt sichtbar und sperrt (Aufgabe 1).
2. Jemand ändert die Aufgabe, während die Seite offen ist, und man drückt „Zu dieser Fassung zurück“: Meldung und neuester Stand, nichts wird überschrieben (Aufgaben 6 und 11).
3. Aufgabentext enthält `</script>` oder HTML: steht als Text da, nichts wird ausgeführt (Aufgabe 5).
4. Learning ist aus oder noch auf altem Stand: Die Kursliste der Verwaltung erscheint wie bisher, die Seite sagt es und lädt nicht endlos (Aufgaben 8 bis 10).
5. Der Rechner ist unter Last und das Nachrechnen läuft in die Zeitgrenze: Die Rechnung wird einmal allein wiederholt; klappt auch das nicht, gilt `pruefung_nicht_moeglich` nur 30 Sekunden, danach wird neu gerechnet (Aufgabe 1).

## Reihenfolge und Läufe

1 → 2 → 3 → 4 → 5 → 6 → 7, dann 8 → 9 → 10 → 11. Je Repo nie zwei Bau-Agenten zugleich, nie zwei Testläufe nebeneinander, vorher freien Speicher messen.

- L: `python -m pytest spaces/learning/<Datei> -q --basetemp=<Ordner auf C:>`, nie mit `--env-file`. Seite: `node --test spaces/learning/huelle/seite/<Datei>.test.mjs`
- F: in `apps/api` mit `TESTING=true`: `python -m pytest src/tests/learning/<Datei> -q --basetemp=<Ordner auf C:>`; in `apps/web`: `bun test <Datei>`

---

### Task 1: Eine Stelle für Befunde; Zurückholen und Freigabe rechnen neu (L)

**Files:**
- Create: `services/werkstatt/befunde.py`, `scripts/werkstatt_befunde.py`
- Modify: `services/werkstatt/pruefung.py` (`_TEXTE`, `pruefer_befunde_behalten`), `services/werkstatt/store.py` (`zurueckholen`), `services/werkstatt/freigabe.py` (`freigabe_vorbereiten`, `freigabe_ausfuehren`), `deployment/werkstatt_routes.py` (`aufgabe_aendern`, `zurueckholen`, `freigabe_anfordern`, `freigeben`), `claw/werkzeuge.py` (Zeitgrenze beim Vorbereiten der Freigabe)
- Test: `tests/unit/test_werkstatt_befunde.py`, dazu `test_werkstatt_store.py`, `test_werkstatt_freigabe.py`, `test_werkstatt_freigabe_ausfuehren.py`, `test_werkstatt_herkunft.py`, `test_werkstatt_katalog.py`, `test_code_regeln.py`, `tests/integration/test_werkstatt_routes.py`

**Interfaces – Produces** (`befunde.py`):

```python
NICHT_BLOCKIEREND = frozenset({"rubric_scale_inconsistent", "lesson_body_thin"})  # zieht aus freigabe.py hierher

@dataclass(frozen=True)
class Quellen:
    snapshots: tuple[SourceSnapshot, ...]
    kennung: tuple[tuple[str, int, str], ...]  # (source_id, revision, content_hash), sortiert

def quellen_lesen(session_factory, kurs: Mapping[str, Any]) -> Quellen | None  # None: nicht bereit; schreibt nichts
def aktuelle_befunde(fassung: Mapping[str, Any], fruehere: Sequence[Mapping[str, Any]], *,
                     fach: Fach, quellen: Quellen | None) -> list[Befund]
def befunde_je_aufgabe(aufgaben: Mapping[str, tuple[Mapping[str, Any], Sequence[Mapping[str, Any]]]], *,
                       fach: Fach, quellen: Quellen | None) -> dict[str, list[Befund]]  # task_id -> (Fassung, frühere); höchstens vier Fäden
def blockierende(befunde: Sequence[Befund]) -> list[Befund]
```

`WerkstattStore.zurueckholen(task_id, number: int | None, *, author_ref: str, findings: list[Befund], based_on: int | None = EGAL)`; `EGAL` ist ein Kennobjekt und lässt den Vergleich aus (heutiger Weg des Agenten). `freigabe_vorbereiten(..., quellen: Quellen | None)` und `freigabe_ausfuehren(..., quellen: Quellen | None)` als Pflichtangabe. In `pruefung.py`: `ist_modellbefund(code: str) -> bool`, wahr für `pruefer_*` und `kind_abweichend`; das sind die Befunde, die sich ohne Modell nicht nachrechnen lassen.

Regeln von `aktuelle_befunde`:
- Alle Regelbefunde kommen frisch aus `aufgabe_pruefen(...)`; gespeicherte Regelbefunde zählen nicht mehr. Von den gespeicherten bleiben nur Modellbefunde.
- Bei `art == "zurueckgeholt"` zählen zusätzlich die Modellbefunde aller früheren Fassungen mit gleichem Inhalt (`inhalt_hash`), ohne Doppelte.
- `quellen is None`: Quellen braucht nur `fach == "terminal"` mit Lektion. Dort kommt der blockierende Befund `quellen_nicht_bereit` („Die Quellen des Kurses sind gerade nicht lesbar, daher ließ sich die Lektion nicht prüfen.“) statt der Quellenregel; sonst wird normal geprüft.
- Unlesbarer Inhalt: ein blockierender Befund `inhalt_ungueltig`.
- Ergebnisse je (Fassungs-`id`, `fach`, Quellen-Kennung) im Prozess merken (höchstens 2000), damit ein Mathe-Kurs nicht bei jedem Öffnen neu rechnet (0,4 bis 0,8 s je Zahl-Aufgabe). Flüchtige Gründe (Zeitgrenze, Speichermangel, abgebrochene Rechnung) sagen nichts über die Aufgabe: Die Rechnung wird einmal allein wiederholt, danach kommt der eigene, sperrende Code `pruefung_nicht_moeglich`, und das Ergebnis gilt nur 30 Sekunden. Inhaltliche Gründe (`zahl_unpruefbar`, `graph_ungueltig`) gelten dauerhaft. Gleichzeitige Aufrufe für denselben Schlüssel rechnen einmal.

- [ ] **Step 1: Failing tests** in `test_werkstatt_befunde.py`:
  - `test_regelbefund_kommt_frisch`: gespeicherter `quiz_all_but_one` an einem stimmigen Quiz verschwindet; ein Quiz mit drei von vier richtigen Optionen hat ihn, auch wenn `findings` leer gespeichert ist.
  - `test_pruefer_befund_bleibt`; `test_zurueckgeholt_erbt_pruefer_befund`; `test_zweimal_zurueckgeholt_erbt_pruefer_befund`; `test_anderer_inhalt_erbt_nicht`.
  - `test_ohne_quellen_sperrt_nur_terminal_mit_lektion`; `test_falsches_fach_aendert_befunde` (Codeblock ohne Shell: terminal ja, mathe nein).
  - `test_abweichende_art_bleibt` (`kind_abweichend` gespeichert → bleibt und sperrt).
  - `test_ergebnis_wird_gemerkt` (zweiter Aufruf ruft `aufgabe_pruefen` nicht); `test_unpruefbar_gilt_nur_kurz` (mit gestellter Uhr: `pruefung_nicht_moeglich` nach 31 Sekunden neu, `zahl_unpruefbar` nicht); `test_gleichzeitig_rechnet_einmal`.
- [ ] **Step 2: Failing tests** in den vorhandenen Dateien: `test_zurueckholen_prueft_neu` (Route: v1 mit Befund, v2 ohne, zurück auf v1 → `findings` der neuen Fassung enthält ihn); `test_zurueckholen_mit_veralteter_basis` (Store mit `based_on` → `WerkstattKonflikt`, keine neue Fassung); `test_geloeschte_idee_kommt_zurueck` (`number=None` ohne Fassung → `deleted` False, keine Fassung; mit vorhandener Fassung `ValueError("nummer_fehlt")`); `test_freigabe_sperrt_zurueckgeholte_mit_altem_befund` für quiz, number und cloze mit leer gespeicherten `findings`; `test_freigabe_mit_geprueftem_kurs_bleibt_frei`; `test_alte_offene_freigabe_wird_nachgerechnet` (vorher ohne Befund vorbereitet, Inhalt hat einen: `freigeben` → 422 `freigabe_blockiert`, kein Aufruf an LearnHouse); `test_fachwechsel_nach_dem_vorbereiten_sperrt` (das beim Vorbereiten gezeigte Fach steht in der Freigabe; weicht es ab, 409 `fach_geaendert`, nichts wird geschrieben); `test_wiederholtes_freigeben_nach_verlorener_antwort_geht` (LearnHouse schon eine Revision weiter: ohne Nachrechnen, wie heute); `test_testlauf_behaelt_geerbten_pruefer_befund` (nur `testlauf` an einer zurückgeholten Fassung mit leer gespeicherten `findings` geändert).
- [ ] **Step 3:** Laufen lassen: rot.
- [ ] **Step 4:** Umsetzen. Die Freigabe nutzt `blockierende(aktuelle_befunde(...))` statt `neueste["findings"]`; der Sonderfall für Code entfällt, die Kursregel zu Erlaubnissen (`code_erlaubnis_verboten`) bleibt. `freigabe_ausfuehren` rechnet vor dem ersten Schreiben die im Manifest genannten Fassungen nach, außer LearnHouse steht schon auf `vorher + 1`. `aufgabe_aendern` gibt `pruefer_befunde_behalten` die aktuellen statt der gespeicherten Befunde. Das Werkzeug zum Vorbereiten der Freigabe wartet bis zu 120 Sekunden statt 30. Tests, die einen Regelbefund nur gespeichert vorgeben, bekommen einen Inhalt, der ihn wirklich hat, oder einen `pruefer_*`-Befund. Der Helfer `_code()` in `test_werkstatt_freigabe.py` bekommt ein Zitat, sonst sperrt dort `code_ohne_quelle`.
- [ ] **Step 5:** `scripts/werkstatt_befunde.py --database-url-env NAME`: nur lesend, gibt je Kurs Aufgabennummer, Fassung, `art` und Codes aus, die eine Freigabe jetzt sperren würden, keine Texte. Test mit SQLite: Ausgabe und unveränderte Datenbank.
- [ ] **Step 6:** Alle genannten Dateien grün.
- [ ] **Step 7:** Commit `fix(werkstatt): Zurückholen und Freigabe prüfen jede Aufgabe neu`.

### Task 2: Kursstand mit einem Blick, Fach änderbar (L)

**Files:**
- Create: `services/werkstatt/kursstand.py`
- Modify: `services/werkstatt/store.py`
- Test: `tests/unit/test_werkstatt_kursstand.py`

**Interfaces – Consumes:** Task 1. **Produces:**

```python
# store.py
def kursinhalt(self, course_id) -> dict   # Kurs, alle Aufgaben samt gelöschten, je Aufgabe alle Fassungen, offene und letzte Aufträge; feste Zahl Abfragen; LookupError("kurs_unbekannt")
def kurs_aendern(..., fach: Fach | None = None)
def vorhandene_kurse(self, course_ids: Sequence[str]) -> set[str]
# kursstand.py
def kursstand(inhalt: dict, *, quellen: Quellen | None) -> dict
```

```
{course_id, titel, fach, quellen_bereit: bool, grobentwurf: "queued"|"running"|"fehler"|null,
 kapitel: [{titel, aufgaben: [{task_id, nummer, titel, art: Kind|null, zustand, fassung: int|null}]}],
 geloescht: [{task_id, titel, fassung: int|null}]}
```

`nummer` zählt 1..n über den ganzen Kurs in Kursreihenfolge. Aufeinanderfolgende Aufgaben mit gleichem `chapter_title` bilden ein Kapitel. Zustand in dieser Reihenfolge: offener Auftrag `ausformulieren` → `in_arbeit`; keine Fassung → `idee`; blockierender Befund → `blockiert`; anderer Befund → `hinweis`; sonst `geprueft`. `grobentwurf` ist `fehler` nur, wenn der letzte Grobentwurf scheiterte und der Kurs keine Aufgabe hat.

- [ ] **Step 1: Failing tests:** je Zustand einer; `test_nummern_zaehlen_ohne_geloeschte`; `test_zurueckgeholte_mit_altem_befund_ist_blockiert`; `test_anderes_fach_prueft_alle_neu`; `test_abfragen_haengen_nicht_an_der_aufgabenzahl` (2 und 20 Aufgaben gleich viele); `test_lesen_schreibt_nichts` (`updated_at` und `source_provenance` unverändert).
- [ ] **Step 2:** rot. **Step 3:** umsetzen, Befunde über `befunde_je_aufgabe`. **Step 4:** grün.
- [ ] **Step 5:** Commit `feat(werkstatt): Kursstand mit Zustand je Aufgabe`.

### Task 3: Übernehmen mit Vorschau und Fach (L)

**Files:**
- Modify: `services/werkstatt/uebernahme.py`, `services/werkstatt/store.py` (`uebernahme_anwenden(..., fach)`)
- Test: `tests/unit/test_werkstatt_uebernahme.py`

**Interfaces – Produces:**

```python
def uebernahme_vorschau(store, artifact_store, session_factory, course_id) -> dict
def kurs_uebernehmen(..., fach: Fach = "terminal")   # Ergebnis wie bisher
def uebernehmbare_kurse(session_factory, course_ids: Sequence[str]) -> set[str]   # veröffentlichter Entwurf der Kursfabrik vorhanden
```

`uebernahme_vorschau`: `{titel, mit: [{activity_id, kapitel, art, text}], ohne: [{activity_id, kapitel, art, text, grund}], lektionen_ohne: [{lesson_id, titel}]}`. `text` sind die ersten 120 Zeichen der Aufgabe; `grund` ist `typ_nicht_uebernehmbar`, `inhalt_ungueltig` (ohne die Einzelheit, die das Ergebnis der Übernahme dahinter schreibt), `aktivitaet_fehlt` (dann `art` und `text` null) oder `ohne_kapitel` (die Aufgabe gehört zu keinem Kapitel, `kapitel` null). Dieselben Fehler wie das Übernehmen.

- [ ] **Step 1: Failing tests:** `test_vorschau_nennt_genau_was_uebernommen_wird` (gemischter Entwurf: dieselben `activity_id` in `mit` wie danach angelegt und in `ohne` wie in `uebersprungen_details`); `test_vorschau_schreibt_nichts`; `test_fach_wird_gespeichert_und_geprueft` (mathe: `kurs["fach"]` und Befunde nach Mathe-Regeln); `test_ohne_fach_wie_bisher`; `test_schon_uebernommen_und_nicht_veroeffentlicht` für die Vorschau.
- [ ] **Step 2:** rot. **Step 3:** umsetzen: das Aussortieren in eine Funktion ziehen, die Vorschau und Übernahme gemeinsam nutzen. **Step 4:** grün.
- [ ] **Step 5:** Commit `feat(werkstatt): Vor dem Übernehmen zeigen, was mitkommt, und das Fach wählen`.

### Task 4: Aufgabe aus einer Fassung im Format der Lernenden (L)

**Files:**
- Create: `services/werkstatt/lernansicht.py`, `tests/huelle/ansicht_faelle.json`
- Modify: `services/werkstatt/katalog.py` (Zusammenbau von `scoring_config` samt `fall`, `vorlage`, `math` aus der Schleife in `aufgabe_als_item(...)` ziehen), `services/adaptive_engine/session_service.py` (Modulfunktion `oeffentliche_aufgabe(item, salz) -> PublicTask`; `_public_task` ruft sie)
- Modify: `services/werkstatt/vorschau.py` (`loesung_text`)
- Test: `tests/unit/test_werkstatt_lernansicht.py`, `tests/unit/test_werkstatt_vorschau.py`; `test_werkstatt_katalog.py`, `test_adaptive_presentation.py` und `test_auslieferung_gemischt.py` bleiben grün (`_public_task` behält seinen Aufruf)

**Interfaces – Produces:**

```python
class AnsichtBildFehlt(RuntimeError): ...
def lernansicht(fassung: Mapping[str, Any], *, fach: Fach, code_regeln: Mapping[str, str]) -> dict   # PublicTask als JSON; legt nichts in der Datenbank an
# vorschau.py
def loesung_text(content: dict[str, Any]) -> str   # zeichnet nichts
```

`loesung_text` nennt nie Buchstaben, Nummern oder „Graph A“, weil Ansicht und Autorentext verschieden mischen: Auswahl „Richtig: <Text>; <Text>“, Zuordnung „<links> -> <rechts>“, Graphen mit ihrem Term. Alle anderen Arten wie heute `vorschau()["loesung"]`; `vorschau()` selbst bleibt unverändert.

Ohne `vorlage_felder` trägt `lernansicht` bei `vorlage` die Standardnamen ein (`STANDARD_FELDER` aus `services/adaptive_engine/darstellung.py`). Ergebnisse je (Fassungs-`id`, `fach`, Regeln) merken (höchstens 128): stabile Mischung, Graphen nur einmal zeichnen. `GraphBildFehlt` wird zu `AnsichtBildFehlt` und nicht gemerkt.

- [ ] **Step 1: Failing tests:** `test_neun_arten_wie_freigegeben`: je Art gleicht `lernansicht` dem `PublicTask`, den dieselbe Aufgabe nach `WerkstattKatalog`-Freigabe hat, bis auf `id`, Quellenangaben, zufällige Kennungen, Reihenfolge und eingetragene Standardnamen der Vorlage; `test_keine_loesung`: je Art kommen weder Lösungsfelder noch Tests oder Dateiinhalte im JSON vor (Code: Musterlösung und Testnamen als Text gesucht); `test_mischung_bleibt_gleich`; `test_bild_fehlt`; `test_loesung_ohne_etiketten` (Auswahl, Zuordnung mit Text, Zuordnung mit Graphen); `test_faelle_datei_ist_aktuell`: `ansicht_faelle.json` (je Item-Typ ein Beispiel, feste Kennungen) entspricht dem, was der Test erzeugt.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. **Step 4:** grün.
- [ ] **Step 5:** Commit `feat(werkstatt): Fassung im Format der Lernenden`.

### Task 5: Gemeinsame Zeichenbausteine und eingebettete Ansicht (L)

Die Lernfläche hat heute keine fertige Darstellung einer Aufgabe: Text und Bilder stehen auf dem Board, Kärtchen und Code in `huelle.js`. Darum zieht der Zeichencode der Seite in ein Modul um, das Lernfläche und Ansicht laden.

**Files:**
- Create: `huelle/seite/karte.js`, `huelle/seite/karte.test.mjs`, `huelle/ansicht/ansicht.js`, `huelle/ansicht/ansicht.css`, `services/werkstatt/ansicht_link.py`, `deployment/ansicht_routes.py`
- Modify: `huelle/seite/huelle.js` (nutzt `karte.js`, Verhalten unverändert), `huelle/seite/aufgabe.js` (`bildAus(wert, route = "/lernen/api/medien/")`, `fensterAus(presentation, route)`), `huelle/seite_app.py` (`DATEIEN` um `karte.js`), `deployment/runtime_api.py`
- Test: `karte.test.mjs`, `aufgabe.test.mjs`, `tests/huelle/test_seite.py`, `tests/integration/test_ansicht_routes.py`

**Interfaces – Consumes:** `lernansicht` (Task 4). **Produces:**

```js
// karte.js; umgebung = { katex, route }; alle nutzen das globale document
export function el(tag, eigenschaften, ...kinder)
export function setzeText(knoten, text, mathe, katex)
export function fallBlock(task, umgebung)            // null ohne Fall
export function bildquelleZeile(task)                // null ohne Quelle
export function kaertchenTeile(task, zustand, umgebung, { tippen, paar })   // ohne Abgeben-Knopf, den hängt huelle.js an
export function aufgabeZeichnen(task, umgebung)      // Node[]: die ganze Aufgabe für die Ansicht
```

```python
# ansicht_link.py, gebaut wie services/zeichnen/link.py, Schlüssel-Vorsatz b"werkstatt-ansicht:"
def ansicht_url(task_id: str, fassung: int) -> str      # LEARNING_PUBLIC_API_URL + /lernsequenz-ansicht/<token>
def ansicht_lesen(token: str) -> tuple[str, int]        # LookupError bei falsch oder abgelaufen
```

Der Ablauf liegt auf der übernächsten vollen Stunde. So bleibt die Adresse bei jedem Nachfragen gleich, und der Rahmen lädt nicht neu.

Die Wege beginnen mit `/lernsequenz`, weil der öffentliche Zugang zu learning-api nur `/lernsequenz…` und `/zeichnen…` durchlässt (`deployment/compose.vm.yml`).

`GET /lernsequenz-ansicht/{token}` liefert die Seite, die Aufgabe steckt als `<script type="application/json" id="aufgabe">` darin, jedes `<` als `\u003c`. `GET /lernsequenz-ansicht-dateien/{name:path}` liefert nur eine feste Liste: `ansicht.js`, `ansicht.css`, `karte.js` und `aufgabe.js` nebeneinander, dazu `katex/…` samt Schriften, gleich in welchem Ordner sie liegen; `ansicht.js` lädt `./karte.js`. CSP: `default-src 'none'`, `script-src`, `font-src`, `img-src` nur `'self'`, `style-src 'self' 'unsafe-inline'`, `form-action 'none'`, `base-uri 'none'`, `frame-ancestors 'self'` plus `LEARNING_EMBED_ANCESTORS`; `Cache-Control: no-store` für die Seite, `no-cache` für die Dateien.

| Item-Typ | `aufgabeZeichnen` zeigt |
| --- | --- |
| single_choice, multiple_choice, ordering, matching | Text, Fall, Bilder mit dem Etikett der Lernfläche („1) Graph A“), bedienbare Kärtchen |
| fill_in | gezeichnetes Fenster mit Eingabe im Kasten; ohne Bild der Satz mit Eingabefeld an der Lücke; steht die Lücke in einer Formel, dort `\underline{\qquad}` und das Feld unter dem Satz |
| numeric | Text, Beschriftung (`unit`) und Zahlenfeld |
| open, case | Text, Fall, Bild mit Quelle, Namen der Vorlage, „Lernende antworten auf der Fläche.“ |
| penecho_canvas | wie open, „Lernende zeichnen auf der Fläche.“ |
| code | Text, Sprache, Startcode im Feld, erlaubte Zusätze, „Ausführen geht erst auf der Fläche.“ |

Kein Abgeben-Knopf; am Ende steht „Vorschau – nichts wird gespeichert.“ Die Ansicht meldet ihre Höhe per `postMessage({ typ: "werkstatt-ansicht-hoehe", hoehe })` an das einbettende Fenster, beim Laden und bei jeder Größenänderung.

- [ ] **Step 1: Failing tests (JS)** mit einem kleinen Ersatz-Dokument in der Testdatei und den Beispielen aus `tests/huelle/ansicht_faelle.json`: je Zeile der Tabelle einer; Etiketten gleich `etiketten(task)`; `test("HTML im Text bleibt Text")` mit `<img onerror>` in Aufgabe, Option und Fall; Kärtchen antippen ändert `aria-pressed`; mathe setzt Formeln, ohne KaTeX Klartext; Lücke in `$…$` lässt die Formel ganz.
- [ ] **Step 2: Failing tests (Python):** gültiger Link 200 mit CSP und `frame-ancestors`; falsch, abgelaufen, Link einer anderen Art (`/zeichnen/`-Token) → 404; zwei Aufrufe in derselben Stunde ergeben dieselbe Adresse; Text der 404-Seite: „Diese Vorschau ist abgelaufen. Bitte laden Sie die Seite neu.“; `</script>` im Aufgabentext beendet den Datenblock nicht; Datei außerhalb der Liste und `../` → 404; `AnsichtBildFehlt` → Seite mit „Ein Bild dieser Aufgabe ließ sich nicht zeichnen.“; unlesbarer Inhalt → „Der Inhalt dieser Aufgabe ist nicht lesbar.“; Musterlösung steht nicht in der Seite. `test_seite.py`: `karte.js` wird ausgeliefert und von `huelle.js` geladen.
- [ ] **Step 3:** rot. **Step 4:** erst `karte.js` herauslösen und alle vorhandenen Tests der Lernfläche grün halten, dann Ansicht und Wege bauen. Bildweg der Ansicht ist `/lernsequenz-medien/`. **Step 5:** grün.
- [ ] **Step 6:** Commits `refactor(huelle): Zeichenbausteine der Karte als eigenes Modul` und `feat(werkstatt): Aufgabe als eingebettete Vorschau`.

### Task 6: Wege für die Kursseite (L)

**Files:**
- Create: `deployment/kursseite_routes.py`
- Modify: `deployment/runtime_api.py`
- Test: `tests/integration/test_kursseite_routes.py`

**Interfaces – Consumes:** Tasks 1 bis 5, `lernende_person` aus `deployment/lernende_auth.py` (Dienstschlüssel und Person; die Person wird `author_ref`). **Produces:** Vorsatz `/api/v1/kursseite`

```
POST /bestand                {course_ids: [str] (höchstens 500)} -> {werkstatt: [str], uebernehmbar: [str]}
GET  /{course_id}            -> Kursstand (Task 2)
GET  /{course_id}/aufgaben/{task_id}?fassung=
     -> {task_id, titel, nummer: int|null, geloescht: bool, neueste: int|null, fassung: int|null, art, ansicht_url: str|null,
         loesung: str|null, lektion: str|null, befunde: [{text, blockiert: bool}],
         fassungen: [{number, art, reason, created_at}] (neueste zuerst)}
POST /{course_id}/aufgaben/{task_id}/zurueckholen  {number: int|null, based_on: int|null} -> {fassung: int|null}
PUT  /{course_id}/fach       {fach} -> Kursstand
GET  /{course_id}/uebernahme -> Vorschau (Task 3)
POST /{course_id}/uebernahme {fach} -> 201 Ergebnis der Übernahme
```

Fehler als `{code, message}`: 404 `kurs_unbekannt`, `aufgabe_unbekannt`, `fassung_unbekannt`, `nicht_veroeffentlicht`; 409 `konflikt` (mit `neueste: int|null`, null bei einer Aufgabe ohne Fassung), `schon_uebernommen`, `wird_gebaut`; 502 `entwurf_nicht_lesbar`. `uebernehmbar` enthält nur Kurse, die nicht in der Werkstatt liegen. `befunde` gehören zur angezeigten Fassung, `loesung` kommt aus `loesung_text`. Eine gelöschte Aufgabe hat `ansicht_url` null. Unlesbarer Inhalt: 200 mit `ansicht_url`, `loesung`, `lektion` null und dem Befund `inhalt_ungueltig`. Zurückholen bei laufendem Ausformulieren der Aufgabe → `wird_gebaut`, sonst endet der Auftrag im Konflikt.

- [ ] **Step 1: Failing tests:** ohne oder mit falschem Schlüssel 403, ohne Person 400, Werkstatt-Köpfe des Agenten allein 403; jeder Weg einmal gut; `test_aufgabe_eines_anderen_kurses_ist_404` (lesen und zurückholen); `test_zurueckholen_mit_alter_basis_ist_409`; `test_geloeschte_idee_zurueckholen`; `test_person_steht_an_der_fassung`; `test_fach_wechsel_prueft_neu`; `test_uebernahme_aendert_learnhouse_nicht` (kein Aufruf am Gateway-Ersatz); `test_antwort_nennt_keine_person` (`author_ref` in keiner Antwort); `test_lesen_mit_nicht_bereiten_quellen` (200, `quellen_bereit` false); `test_unlesbare_fassung_bleibt_ansehbar`.
- [ ] **Step 2:** rot. **Step 3:** umsetzen; `_runtime` und `_artifact_store` aus `werkstatt_routes` mitnutzen. **Step 4:** grün.
- [ ] **Step 5:** Commit `feat(learning): Wege für die Kursseite`.

### Task 7: Lückensatz und Beschriftung auf der Lernfläche (L)

Beim Planen gefunden: Ein Lückentext ohne gezeichnetes Fenster (Mathe, Consulting) mit einer Lücke steht auf der Lernfläche nur als „Ergänze die Lücke.“, der Satz mit der Lücke fehlt; bei Zahl-Aufgaben fehlt die Beschriftung („x =“). Die Vorschau zeigt beides, also muss es die Lernfläche auch. Das geht über den Entwurf hinaus und ändert, was Lernende sehen; gebaut wird es nur, wenn der Betreiber es mit dem Bauplan freigibt. Sonst zeigt die Vorschau den Satz und die Betriebsnotiz nennt den Unterschied.

**Files:**
- Modify: `huelle/tafel.py` (`aufgabentext`), `huelle/seite/karte.js`, `huelle/seite/huelle.js` (`karteAufgabe`)
- Test: `tests/huelle/test_tafel.py`, `karte.test.mjs`

- [ ] **Step 1: Failing tests:** fill_in ohne `presentation.image`: nach dem Aufgabentext eine Zeile mit dem Satz, `{{a}}` als `___`, Formeln wie sonst; mit Bild keine Zeile; steht der Satz schon in der Aufgabe, nicht doppelt; numeric mit `unit` „x =“: Zeile `x = ___`; andere Typen unverändert; dieselbe Zeile in der Karte.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. **Step 4:** `tests/huelle` grün.
- [ ] **Step 5:** Commit `fix(huelle): Lückensatz und Beschriftung stehen auf der Fläche`.

### Task 8: Rechte und Weiterleitung (F)

**Files:**
- Create: `services/learning/kursseite.py`, `services/learning/werkstatt_client.py`, `routers/learning/kursseite.py`
- Modify: `routers/learning/__init__.py`
- Test: `tests/learning/test_kursseite.py`

**Interfaces – Consumes:** Wege aus Task 6; `verwaltung.rolle_von`, `kursleitung.leitet`, `enforce_org_mfa`, `kurs_kennung.kennung_oder_nichts`, `personen.actor_von`. **Produces:**

```python
class KursFehlt(Exception): ...
@dataclass(frozen=True)
class Kurszugang: course_uuid: str; course_id: str; titel: str; darf_aendern: bool
async def kurszugang(db, person, course_uuid) -> Kurszugang          # KursFehlt, wo die Rechtetabelle 404 sagt oder der Kurs keine Learning-Kennung hat
class WerkstattFehler(Exception): status: int; code: str; daten: dict
async def werkstatt(method, pfad, *, actor, json=None, params=None, timeout=60.0) -> Any
@dataclass(frozen=True)
class Bestand: werkstatt: frozenset[str]; uebernehmbar: frozenset[str]
async def bestand(course_ids, *, actor) -> Bestand | None             # None nach 3 s oder bei jedem Fehler; je Aufruf höchstens 500 Kurse, mehr in Blöcken
async def person_fuer_learning(db, person) -> str                      # KennungVergeben, wenn die Kennung einem anderen Konto gehört
```

Wege unter `/learning/verwaltung/kurse/{course_uuid}/werkstatt`, nur im Lernmodus, Person wie in `verwaltung._person`:

```
GET  ""                                  -> {kurs: {course_uuid, titel, darf_aendern}, stand: Kursstand | null}   # null: nicht in der Werkstatt
GET  /aufgaben/{task_id}?fassung=        POST /aufgaben/{task_id}/zurueckholen
PUT  /fach                               GET, POST /uebernahme
```

`task_id` ist eine UUID, Körper sind streng (`_Strict`). Schreibende Wege und `GET /uebernahme` ohne `darf_aendern` → 403 „Nicht erlaubt.“ Durchgereicht werden nur 404, 409 und 502 mit den in Task 6 genannten Codes als `{detail: {code, neueste?}}`; alles andere, auch ein 404 ohne bekannten Code (Learning auf altem Stand), wird 503 `{detail: {code: "werkstatt_nicht_erreichbar"}}`. `person_fuer_learning` nimmt die gespeicherte Kennung, sonst `actor_von`; Root ohne Mitgliedschaft und ohne gespeicherte Kennung bekommt `learner_id(user, None)`, ohne Eintrag. `KennungVergeben` beantworten die Wege wie `practice.py`.

- [ ] **Step 1: Failing tests** mit Ersatz für Learning (`httpx.MockTransport`), kein Netz: Tabelle Root, Admin, fremder Admin, `role_id` 2, 3, Leitung mit `role_id` 4, Leitung ohne Mitgliedschaft, Teilnehmend, abgemeldet, API-Schlüssel × lesen und zurückholen; `test_zwei_faktor_regel_gilt`; `test_kurs_kommt_aus_dem_pfad_nicht_aus_dem_koerper`; `test_browser_koepfe_werden_nicht_weitergereicht`; `test_antworten_enthalten_keinen_schluessel_und_keine_kennung`; `test_alter_stand_von_learning_ist_503`; `test_konflikt_nennt_neueste`; `test_kurs_ohne_kennung_ist_404`.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. **Step 4:** grün, `test_kursverwaltung.py` und `test_verwaltung_routen.py` bleiben grün.
- [ ] **Step 5:** Commit `feat(learning): Wege der Kursseite mit Rechten je Kurs`.

### Task 9: „Bearbeiten“ führt für Werkstatt-Kurse auf die Kursseite (F)

**Files:**
- Modify: `services/learning/kursverwaltung.py` (`KursZeile`, `kurse_der_verwaltung`), `routers/learning/kursverwaltung.py`, Web `services/learning/verwaltung.ts`, `components/Learning/verwaltung/KurseBereich.tsx`, `tests/verwaltungsdienst.ts`
- Test: `tests/learning/test_kursverwaltung.py`, `components/Learning/verwaltung/KurseBereich.test.tsx`

**Interfaces – Consumes:** `bestand` (Task 8). **Produces:** je Kurszeile `werkstatt: "aendern" | "ansehen" | null` und `uebernehmbar: bool`. `aendern` für Admin und Root, `ansehen` für die Leitung dieses Kurses, sonst null. Antwortet Learning nicht, zählt `aus_werkstatt` als „liegt in der Werkstatt“ und `uebernehmbar` ist false. `uebernehmbar` nur für Admin und Root. Die Person für `bestand` kommt aus `person_fuer_learning`; bei `KennungVergeben` gilt Learning als nicht erreichbar.

| Zeile | Knöpfe |
| --- | --- |
| `aendern` | „Bearbeiten“ → Kursseite |
| `ansehen` | „Aufgaben ansehen“ → Kursseite |
| `uebernehmbar` | „Bearbeiten“ → Text-Editor, dazu „In die Werkstatt übernehmen“ → Kursseite |
| sonst mit `darf_bearbeiten` | wie heute, samt Hinweis bei `aus_werkstatt` |

Adresse der Kursseite: `getUriWithOrg(orgslug, "/verwaltung/kurse/" + course_uuid ohne "course_")`.

- [ ] **Step 1: Failing tests:** API je Rolle; vor der ersten Freigabe schon `aendern`; Ausfall von Learning liefert die Liste mit dem alten Wissen; genau ein Aufruf an Learning je Liste, bei leerer Liste keiner. Web: jede Zeile der Tabelle mit Ziel und Beschriftung.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. **Step 4:** grün.
- [ ] **Step 5:** Commit `feat(learning): Bearbeiten führt für Werkstatt-Kurse auf die Kursseite`.

### Task 10: Die Kursseite: Aufbau und Aufgabe (F, Web)

**Files:**
- Create: `app/orgs/[orgslug]/(withmenu)/verwaltung/kurse/[courseuuid]/page.tsx`, `components/Learning/kursseite/{KursSeite,Aufbau,AufgabeAnsicht,Vorschau}.tsx`, `services/learning/werkstatt.ts`, `hooks/queries/useKursseite.ts`
- Modify: `services/learning/verwaltung.ts` (`anfrage` und Prüfhelfer exportieren), `lib/query/keys.ts`
- Test: `components/Learning/kursseite/KursSeite.test.tsx`, `services/learning/werkstatt.test.ts`

**Interfaces – Consumes:** Wege aus Task 8. **Produces:** `kursseiteLaden`, `aufgabeLaden`, `zurueckholen`, `fachSetzen`, `uebernahmeLaden`, `uebernehmen` (alle mit `accessToken`), Typen `Kursstand`, `AufgabeDetail`, `Uebernahme`, `werkstattText(fehler): string`; `useKursseite(courseUuid)`, `useAufgabe(courseUuid, taskId, fassung)`.

Aufbau links, Aufgabe daneben; unter 1024 px zwei Reiter „Aufbau“ und „Aufgabe“, Auswahl einer Aufgabe wechselt zum zweiten. Der Platz für das Gespräch kommt erst in 2b, kein leerer Kasten. Auswahl in der Adresse (`?aufgabe=<task_id>&fassung=<n>`), damit Neuladen und Zurück funktionieren; ohne Angabe die erste Aufgabe. Unter der Vorschau eingeklappt „Lösung und Prüfung“ mit Anzahl der Hinweise. Solange etwas `in_arbeit` ist oder ein Grobentwurf wartet, alle zehn Sekunden den Kursstand neu fragen, sonst nicht. Ändert sich dabei `fassung` oder `zustand` der offenen Aufgabe, lädt auch sie neu.

`Vorschau` bettet `ansicht_url` ein: `title="Vorschau der Aufgabe"`, `sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"` (ohne `allow-same-origin`; der Quellenverweis öffnet ein neues Fenster), `referrerPolicy="no-referrer"`, `key` aus Aufgabe, Fassung und Fach. Höhe nur aus Nachrichten, deren `event.source` das Fenster des Rahmens ist (`origin` ist dort immer "null"), begrenzt auf 240 bis 4000 px; die Mindesthöhe gilt auch, wenn keine Meldung kommt. Eine gelöschte Aufgabe hat `ansicht_url` null, dort steht kein Rahmen.

Texte: nicht erreichbar „Die Werkstatt ist gerade nicht erreichbar. Bitte versuchen Sie es gleich noch einmal.“ mit „Erneut versuchen“; 404 „Diesen Kurs gibt es hier nicht.“ mit „Zur Verwaltung“; Idee „Diese Aufgabe ist noch eine Idee und hat keinen Inhalt.“; Grobentwurf wartet „Der Aufbau wird gerade geplant.“; gescheitert „Der Aufbau ließ sich nicht planen.“; Quellen nicht bereit „Die Quellen dieses Kurses sind gerade nicht lesbar. Einige Prüfungen fehlen deshalb.“

- [ ] **Step 1: Failing tests** auf der vorhandenen Bühne (`tests/kontobuehne.tsx`, `tests/verwaltungsdienst.ts`): Kapitel und Nummern; jeder Zustand mit Text; Auswahl ändert Adresse und Rahmen; Nachricht aus einem fremden Fenster ändert die Höhe nicht; ohne Meldung gilt die Mindesthöhe; Lösung und Befunde eingeklappt, Anzahl im Titel; alle Texte oben; während des Neuladens bleibt der alte Stand stehen; Personenwechsel zeigt nichts von der vorigen Person; Abfragetakt nur bei laufender Arbeit; fertig gebaute offene Aufgabe erscheint von selbst; Fachwechsel lädt die Vorschau neu; Tastatur: Aufgabenliste und Reiter bedienbar, gewählte Aufgabe mit `aria-current`.
- [ ] **Step 2:** rot. **Step 3:** umsetzen; Ansichten ohne Netz als eigene Komponenten, Bausteine und Farben aus `verwaltung/bausteine.tsx` und `KursZustaende.tsx`. **Step 4:** grün, `tsc` ohne neue Meldung in geänderten Dateien.
- [ ] **Step 5:** Commit `feat(learning): Kursseite mit Aufbau und Vorschau der Aufgabe`.

### Task 11: Fassungen, Gelöschtes, Fach, Übernehmen (F, Web)

**Files:**
- Create: `components/Learning/kursseite/{Fassungen,Geloeschte,FachWahl,Uebernahme}.tsx`
- Modify: `KursSeite.tsx`, `Aufbau.tsx`, `AufgabeAnsicht.tsx`
- Test: `KursSeite.test.tsx`, `Uebernahme.test.tsx`

- **Fassungen**, eingeklappt: „Fassung 4 · 12.12.2026 · Grund“. Klick zeigt sie in der Vorschau, darüber „Sie sehen Fassung 2. Aktuell ist Fassung 4.“ mit „Zu dieser Fassung zurück“ und „Aktuelle zeigen“. Zurückholen fragt vorher: „Fassung 2 wird als neue Fassung 5 gespeichert. Am veröffentlichten Kurs ändert sich nichts.“
- **Konflikt:** „Die Aufgabe wurde inzwischen geändert. Sie sehen jetzt den neuesten Stand.“, neu laden, nichts wiederholen; `neueste` kann null sein. **Wird gebaut:** „Diese Aufgabe wird gerade gebaut. Bitte warten Sie, bis sie fertig ist.“
- **Gelöschte Aufgaben**, unten im Aufbau eingeklappt, mit „Zurückholen“, auch für eine bloße Idee.
- **Fach** im Kopf; Wechsel fragt vorher: „Alle Aufgaben werden nach den Regeln für Mathe neu geprüft.“ Nach einem Fehler beim Wechsel lädt die Seite den Kursstand neu.
- **Übernehmen** (`stand` null und `darf_aendern`): „Kommt mit (12)“, „Kommt nicht mit (3)“ mit Grund, Fachwahl ohne Vorgabe, Knopf aus bis zur Wahl, Satz „Am veröffentlichten Kurs ändert das Übernehmen nichts.“ Gründe: „Diese Aufgabenart lässt sich nicht übernehmen.“, „Der Inhalt ist nicht lesbar.“, „Die Aufgabe fehlt im gespeicherten Entwurf.“, „Gehört zu keinem Kapitel“ (`ohne_kapitel`). Bei `nicht_veroeffentlicht`: „Dieser Kurs lässt sich nicht übernehmen. Sie können ihn im Text-Editor bearbeiten.“ mit Verweis. Ohne `darf_aendern`: „Dieser Kurs liegt noch nicht in der Werkstatt.“
- Ohne `darf_aendern` fehlen alle ändernden Knöpfe; Fassungen ansehen geht.

- [ ] **Step 1: Failing tests:** je Punkt oben gut und schlecht; doppelter Klick sendet einmal; `based_on` ist die Fassung, die beim Öffnen die neueste war; nach dem Zurückholen steht die neue Fassung in Vorschau und Aufbau, die Tastatur bleibt an sinnvoller Stelle; nach der Übernahme erscheint der Aufbau ohne Neuladen; `schon_uebernommen` lädt den Kurs statt eines Fehlers.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. **Step 4:** grün.
- [ ] **Step 5:** Commit `feat(learning): Fassungen zurückholen und ältere Kurse übernehmen`.

## Abschluss (Bauleitung)

- [ ] Ganze Suite L und F an sauberem Export gegen den jeweiligen Ausgangsstand, erst ab 6 GB frei. Schlussprüfung des ganzen Zweigs je Repo.
- [ ] Alle neun Arten im Browser mit Probedaten ansehen, Kursseite breit und schmal, daneben dieselbe Aufgabe auf der Lernfläche.
- [ ] Betriebsnotiz `docs/betrieb/kurs-bearbeiten-ausrollen.md`: vorher `scripts/werkstatt_befunde.py` nur lesend gegen den Bestand und die Liste dem Betreiber zeigen, weil die Freigabe danach strenger ist; Learning vor dem Fork ausrollen; Lern-Hülle neu starten (Aufgaben 5 und 7); vor dem Fork über die öffentliche Adresse prüfen, dass `/lernsequenz-ansicht/…` ankommt (die echte Regel des Zugangs ist beim Planen nicht geprüft); offene, vorher vorbereitete Freigaben werden beim Freigeben nachgerechnet; Rückweg über die vorigen Abbilder, keine Datenbankänderung.
- [ ] Hochladen und Ausrollen je nur auf ein eigenes Ja des Betreibers.

## Bewusst später

- Konfliktprüfung beim Löschen und Ordnen: 2b, weil erst dort die Seite beides anstößt. Der heutige Agentenweg für Zurückholen bleibt bis dahin ohne Basisangabe.
- Gespräch, Bilder anhängen, laufende Aufträge im Verlauf: 2b. Vergleich und Freigabe, auch nur für Titel, Reihenfolge oder Fach: 2c. Neuer Kurs, Dokumente, „Auf der Fläche ansehen“: 2d.
