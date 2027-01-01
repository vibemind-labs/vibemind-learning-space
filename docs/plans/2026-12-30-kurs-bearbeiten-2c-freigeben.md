# Kurse bearbeiten, Stufe 2c „Freigeben“ – Bauplan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Admins sehen auf der Kursseite, was sich seit der letzten Freigabe geändert hat, und geben den Kurs dort mit einem Klick frei.

**Architecture:** Learning berechnet und speichert den Vergleich und prüft beim Klick selbst, ob er noch gilt; dann schreibt es wie heute in LearnHouse. Der LearnHouse-Fork prüft das Recht, ergänzt, wer den Kurs sieht, und reicht weiter. Der Agent bekommt nur eine lesende Vorschau.

**Tech Stack:** Learning: Python 3.12, FastAPI, SQLAlchemy, MCP (stdio), pytest. Fork: FastAPI, SQLModel, pytest; Next.js, React, TanStack Query, Tailwind, `bun test`.

**Spec:** `docs/specs/2026-12-29-kurs-bearbeiten-design.md` (Stufe 2c in Abschnitt 8; Abschnitte 3, 5, 6, 7, 10)

Baum L = Learning, Zweig `cc/kurs-freigeben` ab `09ec3a47` (Aufgaben 1–4), Pfade ab `spaces/learning/`. Baum F = LearnHouse-Fork, neuer Zweig `cc/kursfreigabe` ab `74edda80` (Aufgaben 5–8), API-Pfade ab `apps/api/src/`, Web-Pfade ab `apps/web/`. Keine Datenbank-Ergänzung.

## Was am Code auffiel

- **Der Kurstitel erreicht LearnHouse heute nie.** Der Schreibweg kennt nur Kapitel und Einträge. „Titel allein veröffentlichen“ braucht deshalb ein neues Feld auf beiden Seiten.
- **Fachwechsel zählt nicht als Änderung.** Er wirkt auf Formeln und Übungen aller Aufgaben, ließe sich allein aber nie freigeben. Er wird wie Titel und Reihenfolge behandelt.
- **Eine verlorene Antwort kann eine Freigabe verschlucken.** Hat LearnHouse geschrieben, Learning das aber nicht erfahren, und holt dann jemand einen neuen Vergleich, wird die alte Freigabe verworfen: Der Kurs ist online, Learning hat keinen Eintrag und keine Übungen dazu.
- **Ein Werkzeug, das einen Vergleich speichert, würde den verwerfen, den ein Mensch gerade ansieht.** Der Agent bekommt deshalb eine Vorschau, die nichts schreibt.

## Festlegungen dieses Plans

1. **Alle Prüfungen beim Klick gelten für beide Wege**, Seite und Link am Rechner: Sie stehen in `freigabe_ausfuehren`.
2. **Zehn Minuten zählt Learning** ab dem Anlegen des Vergleichs. Eine Wiederholung, deren erster Versuch LearnHouse schon erreicht hat, darf auch später noch abschließen.
3. **Der Titel wird mit dem verglichen, der in LearnHouse steht**, nicht mit der letzten Freigabe. Wurde er dort von Hand geändert, zeigt der Vergleich das vor dem Überschreiben.
4. **Nach „überholt“ gibt es keinen neuen Knopf an derselben Stelle.** Die Seite zeigt „Neu vergleichen“; erst danach steht dort wieder „Jetzt freigeben“. Ein ungeduldiger zweiter Klick veröffentlicht nie etwas Ungesehenes.
5. **Der Vergleich nimmt den Platz der Aufgabe ein**, das Gespräch bleibt daneben. So lässt sich ein Befund gleich beheben. Er steht nicht in der Adresse und wird bei jedem Öffnen neu geholt.
6. **Neu ausliefern ohne Änderung** bleibt beim Link am Rechner.
7. **Wer freigab, steht in `approval_ref`** (Kennung der Person, ohne neue Spalte) und wird in jeder Antwort ausgeblendet. Es wird schon vor dem Schreiben gesetzt und heißt dann: Diese Freigabe wurde begonnen.
8. **Vor jedem neuen Vergleich trägt Learning eine begonnene Freigabe nach**, die LearnHouse schon hat. Das ist gefahrlos: LearnHouse beantwortet eine bekannte Freigabe mit dem gespeicherten Ergebnis, und bei weitergezählter Revision schreibt eine unbekannte nichts.

## Global Constraints

- Rechte: Admin des Anbieters und Root sehen den Vergleich und geben frei. Kursleitung dieses Kurses 403, alle anderen 404, abgemeldet 401, Zugangsschlüssel (API) 403. In der Demo nur Root. Zwei-Faktor- und Anmelderegeln wie in der Verwaltung.
- Der Agent veröffentlicht nie und legt keinen Vergleich an. In einer Runde erreichbar ist nur die neue lesende Vorschau; alles andere lehnt `runden_waechter` weiter ab.
- Kein Schlüssel und keine Personenkennung erreicht den Browser oder das Modell.
- Freigegeben wird genau das gezeigte Manifest, nie „der neueste Stand“. Was beim Klick nicht mehr stimmt, wird abgelehnt, bevor LearnHouse gefragt wird.
- Ein Aufruf derselben Freigabe nach Erfolg antwortet wieder mit Erfolg und schreibt nichts.
- Gespeicherte Freigaben von früher (ohne die neuen Felder) bleiben lesbar und freigebbar.
- Der Vergleich ändert nichts am Kurs und ruft kein Modell auf.
- Oberflächentexte deutsch mit „Sie“, echte Umlaute, Zeichen immer mit Text. Texte der PC-Werkzeuge folgen ihrer Datei (dort ohne Umlaute). Beide Repos sind öffentlich: „Betreiber“, keine Namen, Marken, Kunden, Adressen.
- Kein Push, Merge, Dienst, Docker, Modellaufruf, keine echte Datenbank, keine Geheimnisdateien, nichts installieren. Eine echte Freigabe braucht ein eigenes Ja des Betreibers. Was ohne PostgreSQL oder Browser nicht geprüft ist, als „nicht geprüft“ melden.

## Vertrag (gehört zu jeder Aufgabe)

Wege der Seite, in Learning unter `/api/v1/kursseite/{course_id}`, im Fork unter `/verwaltung/kurse/{course_uuid}/werkstatt`; Rumpf immer `{}`:

| Weg | Antwort |
| --- | --- |
| `POST /freigabe` | 201, der Vergleich (unten) |
| `POST /freigabe/{freigabe_id}/freigeben` | 200 `{nummer, uebungen_bereit}` |
| `POST /freigabe/uebungen` | 200 `{uebungen_bereit}` |

```json
{
  "freigabe_id": "…", "nummer": 7, "gueltig_s": 600, "letzte": "2026-12-20T10:00:00+00:00",
  "freigebbar": true, "blockiert": false, "nichts_geaendert": false, "uebungen_fehlen": false,
  "titel": {"alt": "…", "neu": "…"},
  "fach": {"alt": "terminal", "neu": "mathe"},
  "reihenfolge": {"vorher": [{"kapitel": "…", "aufgaben": ["…"]}], "jetzt": [{"kapitel": "…", "aufgaben": ["…"]}]},
  "aufgaben": [{"art": "geaendert", "task_id": "…", "titel": "…", "nummer": 3, "kapitel": "…", "fassung_alt": 2, "fassung_neu": 4}],
  "unveraendert": 9,
  "lektionen_weg": [{"titel": "…", "zusammengefuehrt": false}],
  "code_regeln": [{"text": "Netzzugriff", "alt": "mit Frage", "neu": "nie"}],
  "befunde": [{"text": "…", "blockiert": true, "task_id": "…"}],
  "sichtbar": {"sichtbarkeit": "bestimmte", "kundengruppen": ["…"], "ohne_anmeldung": false, "veroeffentlicht": true}
}
```

- `sichtbar` ergänzt erst der Fork; Learning kennt es nicht. `ohne_anmeldung` ist LearnHouses `public`, auch bei einem Entwurf. `kundengruppen` heißt wie in der Kursverwaltung.
- `null` möglich: `letzte`, `titel`, `fach`, `reihenfolge`, `aufgaben[].nummer` (gelöscht), `fassung_alt` (neu), `fassung_neu` (gelöscht), `befunde[].task_id`, `sichtbar.sichtbarkeit`. Alles andere steht immer da, Listen auch leer.
- `aufgaben[].art`: `neu`, `geaendert`, `textkorrektur`, `geloescht`. `reihenfolge` nennt nur Aufgaben, die es vorher und jetzt gibt.
- `uebungen_fehlen` gilt der neuesten freigegebenen Fassung des Kurses, nie einer älteren.
- `freigebbar` = nicht `blockiert` und nicht `nichts_geaendert`.
- Fehlercodes: 404 `kurs_unbekannt`, `freigabe_unbekannt`; 409 `freigabe_ueberholt`, `freigabe_abgelaufen`, `freigabe_gleichzeitig`; 503 `pruefung_nicht_moeglich` (nichts geschrieben). Alles Übrige ist im Browser 503 `werkstatt_nicht_erreichbar`. Nur beim Freigeben heißt das: Es ist offen, ob es geklappt hat. Die beiden anderen Wege geben nie etwas frei, was niemand freigegeben hat.

## Review Focus

1. Die Antwort geht verloren, LearnHouse hat aber geschrieben oder schreibt noch: Derselbe Klick noch einmal meldet Erfolg. Lädt die Person stattdessen die Seite neu, steht die Freigabe trotzdem mit Übungen in Learning (Aufgaben 2 und 3).
2. Der Agent schreibt eine Fassung, während der Vergleich offen ist: Der Klick veröffentlicht nichts und führt zu „Neu vergleichen“ (Aufgaben 2 und 7).
3. Zwei Admins vergleichen kurz nacheinander: Die erste Person bekommt „überholt“, nicht „freigegeben“ (Aufgabe 3).
4. Ein übernommener Kurs, an dem vor der ersten Freigabe nur die Reihenfolge oder das Fach anders ist, lässt sich freigeben (Aufgabe 1).
5. Der Kurs ist online, die Übungen ließen sich nicht schreiben: Die Seite sagt beides und bietet das Nachziehen an, auch nach dem Neuladen (Aufgaben 3 und 7).

## Reihenfolge und Läufe

1 → 2 → 3 → 4, dann 5 → 6 → 7 → 8. Je Repo nie zwei Bau-Agenten zugleich, nie zwei Testläufe nebeneinander, vorher freien Speicher messen. Jede Aufgabe: Tests schreiben, rot sehen, bauen, grün sehen, ein Commit.

- L: `python -m pytest spaces/learning/<Datei> -q --basetemp=<Ordner auf C:>`, nie mit `--env-file`
- F: in `apps/api` mit `TESTING=true`: `python -m pytest src/tests/learning/<Datei> -q --basetemp=<Ordner auf C:>`; in `apps/web`: `bun test <Datei>`, danach `tsc`

---

### Task 1: Der vollständige Vergleich (L)

**Files:**
- Modify: `services/werkstatt/freigabe.py`, `services/course_factory/publisher.py` und `learnhouse_gateway.py` (`LearnHouseCourseReadback.title: str | None = None`, gelesen aus `course.title`), `deployment/werkstatt_routes.py` (`_learnhouse_revision` → `_learnhouse_kurs`, das Revision und Titel liefert; `_freigabe_sicht`)
- Test: `tests/unit/test_werkstatt_freigabe.py`, `tests/unit/test_learnhouse_gateway.py`, `tests/integration/test_werkstatt_routes.py`

**Interfaces – Produces:**

```python
def freigabe_berechnen(store, course_id, *, learnhouse_titel: str | None, quellen, entwurf=None, neu_ausliefern=False) -> Berechnung
    # schreibt nichts; Berechnung: manifest, vergleich, befunde, blockiert, nichts_zu_veroeffentlichen, letzte (freigegeben_at | None)
def freigabe_speichern(store, course_id, berechnung: Berechnung, *, autor, learnhouse_revision) -> dict   # die neue Zeile
def freigabe_vorbereiten(store, course_id, *, autor, learnhouse_revision, learnhouse_titel: str | None = None, quellen, entwurf=None, neu_ausliefern=False) -> dict
    # beides nacheinander; Rückgabe wie bisher, für den Weg über den Link
def hat_aenderungen(vergleich: dict) -> bool   # die eine Stelle, auch für freigabe_ausfuehren
```

Neue Schlüssel im gespeicherten `vergleich`, je nur bei einer Änderung:

- `titel: {alt, neu}`: `alt` ist der Titel in LearnHouse, `neu` der der Werkstatt, in Mathe-Kursen durch `klartext`, beide ohne Rand-Leerzeichen. Ohne `learnhouse_titel` kein Eintrag.
- `fach_vorher`: Fach der letzten Freigabe. Nennt sie keins (ältere), kein Eintrag. Vor der ersten Freigabe eines übernommenen Kurses gilt `terminal`: So wurde er veröffentlicht. Bei einem Kurs, der noch nie online war, kein Eintrag.
- `reihenfolge: {vorher, jetzt}`, je `[{kapitel, aufgaben: [{task_id, titel}]}]`: Kapitel so zusammengefasst, wie `_kapitel_aus_manifest` sie veröffentlicht. Verglichen und gezeigt werden nur Aufgaben, die in beiden stehen; leere Kapitel fallen weg. Ein umbenanntes Kapitel ist eine Änderung. Eine nur neue oder gelöschte Aufgabe ist hier keine.
- Vor der ersten Freigabe eines übernommenen Kurses kommt `vorher` aus dem veröffentlichten Entwurf (`kapitel_zuordnen`, Aufgaben über `herkunft_key`). Der Entwurf wird höchstens einmal gelesen. Ist er nicht lesbar, fehlt der Eintrag, und die Freigabe bleibt möglich.
- `titel_stand` (immer): der Titel der Werkstatt beim Vergleich, für Aufgabe 2. Er wird wie `fach` nicht nach außen gegeben.

Dazu ein blockierender Befund `titel_ungueltig`, wenn der Titel ohne Rand-Leerzeichen leer oder länger als 500 Zeichen ist: „Der Kurs braucht einen Titel mit höchstens 500 Zeichen.“ LearnHouse nähme ihn sonst nicht an.

Und ein Befund `aufgabe_in_arbeit`, nicht blockierend, wenn für eine Aufgabe mit Fassung ein Auftrag offen ist: „Die Aufgabe „…“ wird gerade neu geschrieben. Freigegeben würde die Fassung davor.“

- [ ] **Tests** (Namen sinngemäß, je ein Fall): nur Titel anders → `nichts_zu_veroeffentlichen` ist False; Titel gleich bis auf Leerzeichen → kein Eintrag; Mathe-Titel mit Formel wird als Klartext verglichen; nur Reihenfolge; nur Kapitelname; eine gelöschte Aufgabe allein ergibt kein `reihenfolge`; nur Fach; letzte Freigabe ohne `fach` → kein `fach_vorher`; übernommen als Mathe, sonst unverändert → freigebbar; Titel nur aus Leerzeichen → blockiert; altes Manifest ohne neue Schlüssel → Ergebnis wie heute; übernommener Kurs, nur umsortiert → `reihenfolge` und freigebbar; derselbe unverändert → nichts zu veröffentlichen; Entwurf nicht lesbar → kein Fehler; offener Auftrag → Hinweis; `freigabe_berechnen` legt keine Zeile an und verwirft keine offene.
- [ ] Commit `feat(learning): Vergleich zeigt auch Titel, Fach und Reihenfolge`

---

### Task 2: Beim Klick noch einmal prüfen (L)

**Files:**
- Modify: `services/werkstatt/freigabe.py`, `services/werkstatt/store.py`, `services/course_factory/learnhouse_gateway.py` (`werkstatt_stand_schreiben(..., titel: str | None = None)`, nur gesendet, wenn gesetzt; Zeitgrenze dieses einen Aufrufs 60 statt 15 s), `deployment/werkstatt_routes.py` (`_FREIGABE_FEHLER`), `claw/werkzeuge.py` (Texte der Codes)
- Test: `tests/unit/test_werkstatt_freigabe_ausfuehren.py`, `tests/unit/test_learnhouse_gateway.py`

**Interfaces – Produces:** `GUELTIG_S = 600` in `freigabe.py`; neue `ValueError`-Codes `stand_veraltet` und `freigabe_abgelaufen` (beide 409); in `store.py` `freigabe_begonnen(freigabe_id, approval_ref) -> None`; und

```python
async def freigabe_nachtragen(store, gateway, course_id, *, learnhouse_revision: int, katalog) -> bool   # True: eine wurde nachgetragen
```

In `freigabe_ausfuehren`, nur beim ersten Schreiben (`learnhouse_revision == vorher`), vor dem Nachrechnen der Befunde:

- **Abgelaufen:** älter als `GUELTIG_S` nach `created_at` → `freigabe_abgelaufen`.
- **Veraltet:** Der heutige Kurs weicht vom Manifest ab → `stand_veraltet`. Verglichen wird die Folge aus Aufgabe, Kapitel und neuester Fassungsnummer aller nicht gelöschten Aufgaben (auch bloßer Ideen), dazu `titel_stand` und `code_regeln`. Positionen zählen nur als Reihenfolge. Fehlt `titel_stand` (ältere Freigabe), wird der Titel nicht verglichen. `fach_geaendert` bleibt.
- Zwischen Prüfung und Schreiben kann noch eine Fassung entstehen. Das ist richtig so: Hinaus geht das gezeigte Manifest, und der nächste Vergleich zeigt sie.

Weiter:

- Steht `titel` im Vergleich, geht `titel["neu"]` mit nach LearnHouse, immer aus dem gespeicherten Vergleich. Eine Wiederholung sendet damit denselben Inhalt.
- `nichts_zu_veroeffentlichen` benutzt `hat_aenderungen`.
- Nach allen Prüfungen, direkt vor dem ersten Schreiben, setzt `freigabe_begonnen` das `approval_ref`. Der Zustand bleibt `angefordert`. Ist sie es nicht mehr: `freigabe_nicht_offen`, ohne zu schreiben.
- Antwortet LearnHouse mit `revision_conflict`, geht derselbe Rumpf genau einmal noch hinaus. Hat ein gleichzeitiger erster Versuch gewonnen, kommt jetzt sein Ergebnis zurück; sonst bleibt es bei `learnhouse_stand_veraltet`.
- `freigabe_markieren_freigegeben` hält eine Freigabe auch fest, wenn sie inzwischen `verworfen` wurde: LearnHouse hat sie dann schon. Aus `freigegeben` heraus gewinnt weiterhin niemand ein zweites Mal. Die Prüfung am Anfang lehnt eine verworfene Freigabe wie bisher ab.
- `freigabe_nachtragen` schickt begonnene Freigaben (`angefordert` oder `verworfen`, mit `approval_ref`) erneut, neueste zuerst, bis LearnHouse eine kennt; die wird samt Übungen festgehalten. In Frage kommen nur solche, deren `learnhouse_revision_vorher` kleiner als `learnhouse_revision` und nicht kleiner als die letzte festgehaltene Revision ist. So gilt es auch, wenn danach noch etwas anderes die Revision weitergezählt hat, und eine unbekannte Freigabe schreibt nie. Schreiben und Festhalten teilt es sich mit `freigabe_ausfuehren`, ohne deren Prüfungen.
- Beim Nachtragen gehen nur Netzfehler und 5xx hinaus, damit nichts verworfen wird, solange es unklar ist. Jede 4xx und jeder nicht mehr lesbare Inhalt im Manifest wird protokolliert und übergangen, sonst käme für diesen Kurs nie wieder ein Vergleich zustande.
- Hält ein anderer Aufruf dieselbe Freigabe gerade zuerst fest, ist das überall ein Erfolg: beim Klick auf der Seite, über den Link und beim Nachtragen. Den Eintrag schreibt nur einer, das Ergebnis bekommen beide.
- Beide Wege, die einen Vergleich anlegen, rufen es vorher auf, mit der gerade gelesenen Revision.
- `test_neuere_fassung_mit_befund_haelt_das_manifest_nicht_auf` verlangt heute das Gegenteil und wird bewusst umgekehrt.

- [ ] **Tests:** neue Fassung nach dem Vergleich → `stand_veraltet`, Gateway nie gerufen; ebenso neue Idee, gelöschte Aufgabe, neue Reihenfolge, neuer Titel, neue Regel; zurückgeholte Fassung mit gleichem Inhalt → `stand_veraltet`; nach 599 s geht es, nach 601 s `freigabe_abgelaufen`; Wiederholung mit `vorher + 1` nach 601 s und nach neuer Fassung geht und sendet denselben Rumpf; nur Titel geändert → Rumpf enthält `titel`; Titel unverändert → Feld fehlt; Freigabe wird während des Schreibens verworfen → danach `freigegeben` mit Übungen; `revision_conflict` und beim zweiten Mal das gespeicherte Ergebnis → Erfolg; zweimal `revision_conflict` → `learnhouse_stand_veraltet`, genau zwei Aufrufe; Antwort verloren, dann neuer Vergleich → die alte Freigabe ist `freigegeben` mit Übungen, der neue zeigt nichts Geändertes; dasselbe, wenn sie schon verworfen war; begonnen, aber nie angekommen → wird verworfen, nichts nachgetragen; LearnHouse beim Nachtragen nicht erreichbar → kein neuer Vergleich, die alte bleibt offen; 404, 409 `freigabe_id_reused`, 422 und ein unlesbares Manifest beim Nachtragen → der neue Vergleich kommt trotzdem; Revision danach noch einmal weitergezählt → wird trotzdem nachgetragen; Klick und Nachtragen halten gleichzeitig fest → beide Erfolg, ein Eintrag; nie begonnene Freigaben werden nie geschickt; frühere Freigabe ohne `titel_stand` geht.
- [ ] Commit `fix(learning): Freigabe nur für den gezeigten, aktuellen Stand`

---

### Task 3: Wege für Seite und Agent (L)

**Files:**
- Create: `services/werkstatt/freigabe_ansicht.py`, `deployment/freigabe_routes.py`
- Modify: `deployment/werkstatt_routes.py` (gemeinsamer Teil von `freigabe_anfordern` und `freigeben` als Funktionen, `approval_ref` in `_PERSONENFELDER`), `deployment/runden_waechter.py`, die Stelle, die `kursseite_routes` einbindet
- Test: `tests/unit/test_freigabe_ansicht.py`, `tests/integration/test_freigabe_routes.py`, `tests/integration/test_runden_waechter.py`

**Interfaces – Consumes:** `freigabe_berechnen`, `freigabe_speichern`, `freigabe_nachtragen`, `freigabe_ausfuehren`, `GUELTIG_S`. **Produces:**

```python
def freigabe_ansicht(berechnung: Berechnung, inhalt: dict, *, uebungen_fehlen: bool) -> dict
    # inhalt = store.kursinhalt(course_id); Ergebnis: der Vertrag ohne freigabe_id, nummer, gueltig_s, sichtbar
```

- `POST /freigabe` rechnet einmal: dieselbe `Berechnung` wird gespeichert und gezeigt.
- Drei Wege nach dem Vertrag, mit `lernende_person` wie die übrige Kursseite. Die Person wird `angefordert_von` und `approval_ref`.
- `titel` einer Aufgabe kommt aus `aufgaben_titel`, `nummer` aus dem heutigen Kurs. `lektionen_weg` nimmt aus `offline` und `zusammengefuehrt` nur Lektionen; weggefallene Aufgaben stehen schon unter `geloescht`. Texte der Regeln aus `ERLAUBNIS_WORT` und `REGEL_WORT`.
- `uebungen_fehlen`: Die neueste freigegebene Revision hat keinen Übungskatalog. Fehlt er nur bei einer älteren, zählt das nicht. `POST /freigabe/uebungen` ruft `katalog_nachholen` und antwortet mit diesem Zustand danach.
- Gehört die Freigabe nicht zum Kurs im Pfad: 404 `freigabe_unbekannt`.
- Ist sie schon `freigegeben`: 200 mit demselben Ergebnis, ohne LearnHouse zu fragen. Kommt aus `freigabe_ausfuehren` ein Fehler und steht sie danach auf `freigegeben` (zweiter Klick gleichzeitig), ebenso.
- Übersetzung für die Seite: `freigabe_abgelaufen` bleibt; `pruefung_nicht_moeglich` bleibt 503; `freigabe_gleichzeitig` bleibt; jeder andere Code aus `_FREIGABE_FEHLER` wird 409 `freigabe_ueberholt`. Fehler von LearnHouse bleiben 502 oder 404 `learnhouse_kurs_unbekannt`.
- Für den Agenten `GET /api/v1/werkstatt/kurse/{course_id}/freigabe-vorschau` (Rolle Autor): `freigabe_ansicht` aus `freigabe_berechnen`, ohne Zeile und ohne Nachtragen. Sie liegt als `freigabe_vorschau` in `werkstatt_routes.py`, denn die Wege der Kursseite verlangen den Dienstschlüssel. Als einziger neuer Weg in `_ERLAUBT`.
- `approval_ref` wird ausgeblendet wie die anderen Personenfelder; `None` bleibt `None`, sonst sähe eine offene Freigabe genehmigt aus.

- [ ] **Tests:** der Vergleich trifft den Vertrag Feld für Feld, alle neuen Felder auch als `null`; Antworten enthalten weder Person noch `approval_ref` noch LearnHouse-Schlüssel eines Eintrags; Freigabe eines anderen Kurses 404; zweimal freigeben → zweimal 200, ein Schreiben; Antwort des ersten Schreibens geht verloren → zweiter Klick 200; zweiter Vergleich → der erste ist `freigabe_ueberholt`; Katalogfehler → `uebungen_bereit` false, danach Vergleich mit `uebungen_fehlen` true, `POST /freigabe/uebungen` → true; ohne Dienstschlüssel 403; mit Rundenkopf: Vorschau 200 nur für den Kurs der Runde, `freigabe_anfordern`, `freigeben` und alle drei Wege der Seite 403; Vorschau verwirft keinen offenen Vergleich; Freigabe 3 ohne Übungen, Freigabe 4 mit → `uebungen_fehlen` false; `GET …/freigaben` zeigt `approval_ref` nur noch als `mensch`, bei einer nie begonnenen als `null`.
- [ ] Commit `feat(learning): Freigabe über die Kursseite`

---

### Task 4: Agent und Seite am Rechner (L)

**Files:**
- Modify: `claw/runde/werkzeuge.py`, `claw/runde/ANWEISUNG.md`, `claw/freigabe_seite.py`, `claw/werkzeuge.py` (Beschreibung von `werkstatt_freigabe_anzeigen`)
- Test: `tests/claw/test_runde_werkzeuge.py`, die Tests der Freigabeseite unter `tests/claw/`

- Neues Werkzeug `freigabe_vorschau()` ohne Angaben: holt die Vorschau, durch dieselbe Begrenzung und Kennzeichnung wie die übrigen Werkzeuge, aber mit 120 s Zeitgrenze: Learning rechnet dabei alle Aufgaben nach. Die festgeschriebene Werkzeugliste wächst um genau diesen Namen.
- Anweisung: Vor einer Freigabe auf Wunsch `freigabe_vorschau` ansehen, blockierende Befunde nennen und anbieten, sie zu beheben. „Freigeben kann nur ein Mensch, auf dieser Seite unter „Freigabe zeigen“.“ Der alte Satz über den Link am Rechner entfällt. Der Anfang „einen Kurs, der noch nicht freigegeben ist“ stimmt nicht mehr: Auch freigegebene Kurse werden bearbeitet, und Lernende sehen Änderungen erst nach der nächsten Freigabe.
- Die Seite hinter dem Link zeigt zusätzlich Titel (bisher → neu), Fach und „Reihenfolge oder Kapitel geändert“ mit beiden Listen. Alles maskiert wie dort üblich.
- „Unverändert“ und „Seit der letzten Freigabe hat sich nichts geändert“ widersprechen den neuen Abschnitten nicht.

- [ ] **Tests:** Werkzeugliste genau; kein Werkzeugname enthält „freigeben“; Vorschau mit Anweisung im Aufgabentitel kommt als Inhalt an; Seite zeigt alle drei Abschnitte, `<script>` im Titel steht als Text da; älterer Vergleich ohne die Felder sieht aus wie heute.
- [ ] Commit `feat(learning): Kurs-Agent sieht, was eine Freigabe ändern würde`

---

### Task 5: Titel annehmen (F)

**Files:**
- Modify: `services/learning/werkstatt_stand.py`
- Test: `tests/learning/test_werkstatt_stand.py`

- `WerkstattStandWrite.titel: str | None` (1–500 Zeichen). `_body_hash` lässt das Feld weg, wenn es `None` ist: Rümpfe von früher behalten ihren Hash.
- Gesetzt und anders als `course.name`: Name und `update_date` ändern, in derselben Transaktion. Der vorhandene Haken nach dem Commit leert den Zwischenspeicher des Kurses.

- [ ] **Tests:** Titel ändert den Kursnamen; ohne Feld bleibt er; derselbe Rumpf zweimal → ein Stand; gleiche `freigabe_id` mit anderem Titel → 409 `freigabe_id_reused`; `revision_conflict` ändert den Namen nicht; Hash eines Rumpfs ohne Titel gleich einem festen Wert von heute.
- [ ] Commit `feat(learning): Freigabe schreibt auch den Kurstitel`

---

### Task 6: Wege im Fork (F)

**Files:**
- Create: `routers/learning/freigabe.py`
- Modify: `services/learning/werkstatt_client.py` (`_BEKANNT`), `services/learning/kursverwaltung.py` (`wer_sieht`), die Stelle, die `gespraech` einbindet
- Test: `tests/learning/test_freigabe.py`

**Interfaces – Produces:** `async def wer_sieht(db, course_uuid: str) -> Sichtbar` mit `sichtbarkeit`, `kundengruppen`, `ohne_anmeldung`, `veroeffentlicht`, aus denselben Quellen wie die Kursverwaltung.

- Drei Wege nach dem Vertrag, `NUR_AENDERNDE` wie im Gespräch. `freigabe_id` ist eine UUID, der Rumpf leer und streng.
- `wer_sieht` läuft, bevor `_ansehen` die Datenbankverbindung zurückgibt: Learning ruft während der Freigabe selbst diese API, und beide dürfen nicht um dieselbe Verbindung warten.
- Zeitgrenze 150 s für Vergleich und Freigabe: Learning rechnet Aufgaben nach.
- Nur benannte Felder gehen durch (Pydantic-Modelle wie in `gespraech.py`); fehlt eines, 502 `werkstatt_antwort_ungueltig`.
- `_BEKANNT` bekommt `freigabe_unbekannt` (404), `freigabe_ueberholt`, `freigabe_abgelaufen`, `freigabe_gleichzeitig` (409) und `pruefung_nicht_moeglich` (503).

- [ ] **Tests:** jede Zeile der Rechte auf jedem Weg (Root, Admin, Kursleitung, Mitglied, fremder Anbieter, abgemeldet, API-Schlüssel, Demo-Admin); Learning wird bei einer Ablehnung nie gefragt; Person im Kopf, nicht im Rumpf; zusätzliches Feld von Learning kommt nicht durch; jeder bekannte Code mit seinem Status, unbekannte als 503; `sichtbar` für alle, bestimmte mit Kunden, ohne Eintrag, `public`, Entwurf; die Sitzung ist geschlossen, wenn Learning gefragt wird.
- [ ] Commit `feat(learning): Kurs auf der Kursseite freigeben (API)`

---

### Task 7: Die Freigabefläche (F)

**Files:**
- Create: `services/learning/freigabe.ts`, `services/learning/freigabe.test.ts`, `hooks/queries/useFreigabe.ts`, `components/Learning/kursseite/Freigabe.tsx`, `components/Learning/kursseite/Freigabe.test.tsx`

**Interfaces – Produces:** `<Freigabe courseUuid stand math kopf onAufgabe={(taskId, fassung) => void} onFreigegeben={() => void} onZu={() => void} />`

- Beim Öffnen genau ein `POST /freigabe`, auch im doppelten Aufruf der Entwicklungsumgebung; solange „Vergleich wird geholt …“. Kein erneutes Holen von selbst, auch nicht beim Zurückkehren ins Fenster: Jeder Vergleich verwirft den vorigen.
- Reihenfolge: Überschrift „Freigabe“, „Sichtbar für: …“, Zahl der Änderungen, blockierende Befunde, Änderungen (neu, geändert, Textkorrektur, gelöscht, Titel, Fach, Reihenfolge, Regeln, Lektionen, die wegfallen), Hinweise, Knopf.
- „Sichtbar für“ mit `SICHT_TEXT` und `SICHT_OFFEN`, bei Kunden mit deren Namen. `ohne_anmeldung`: „Auch ohne Anmeldung lesbar.“ Nicht `veroeffentlicht`: „Mit dieser Freigabe wird der Kurs sichtbar.“ Darunter „Letzte Freigabe: …“ mit Tag und Uhrzeit, wenn es eine gibt.
- „Geändert“ trägt den Zusatz „gilt für Lernende als neue Aufgabe“, „Textkorrektur“ den Zusatz „der Lernstand bleibt“.
- Eine Aufgabe und ein Befund mit Aufgabe sind Knöpfe: `onAufgabe` mit der neuen Fassung; bei einer gelöschten ohne Knopf.
- Reihenfolge zeigt „vorher“ und „jetzt“, eingeklappt.
- „Jetzt freigeben“ nur bei `freigebbar`. Sonst steht der Grund da: „Etwas blockiert die Freigabe.“ oder „Seit der letzten Freigabe hat sich nichts geändert.“
- **Nur „Neu vergleichen“ statt „Jetzt freigeben“**, mit dem Grund darüber: nach `gueltig_s` Sekunden, nach 409 oder 404 `freigabe_unbekannt`, und sobald `stand` in Titel, Fach, Kapiteln, Aufgaben oder Fassungen von dem beim Vergleich abweicht. Zustandszeichen allein zählen nicht.
- `pruefung_nicht_moeglich`: „Eine Aufgabe ließ sich gerade nicht nachrechnen. Es wurde nichts veröffentlicht.“, derselbe Knopf bleibt. 503 oder Netzfehler beim Freigeben: „Es ist nicht sicher, ob der Kurs freigegeben wurde. Drücken Sie noch einmal, doppelt freigegeben wird nichts.“, mit derselben `freigabe_id`. Dieser Knopf hat Vorrang vor „Neu vergleichen“, auch nach Ablauf der zehn Minuten und wenn sich der Kurs inzwischen geändert hat, bis eine klare Antwort da ist.
- Fehler beim Vergleichen: „Der Vergleich ist gerade nicht möglich.“ mit „Neu vergleichen“. `freigabe_gleichzeitig`: „Gerade vergleicht noch jemand.“, derselbe Knopf. Fehler beim Nachziehen der Übungen: „Die Übungen ließen sich nicht nachziehen. Der Kurs selbst ist freigegeben.“, derselbe Knopf bleibt.
- Erfolg: „Freigegeben. Lernende sehen jetzt den neuen Stand.“ und „Zum Kurs“; danach Kursseite, Kurslisten und Verwaltung neu laden. `uebungen_bereit` false oder `uebungen_fehlen`: „Die Übungen dazu fehlen noch.“ mit „Übungen nachziehen“.
- Doppelklick sendet einmal. Meldungen in `role="status"`, nach Erfolg oder Ablehnung geht der Fokus auf die Überschrift, wenn der Knopf verschwindet.

- [ ] **Tests:** jede Zeile oben, die ein Verhalten beschreibt; dazu: Antwort ohne Pflichtfeld wird abgelehnt; `<script>` im Titel steht als Text da; nach „überholt“ ist „Jetzt freigeben“ nicht im Dokument; ein neuer Vergleich nach dem Schließen und Öffnen; eine späte Antwort nach dem Schließen ändert nichts.
- [ ] Commit `feat(learning): Freigabefläche der Kursseite`

---

### Task 8: Eingliedern, ansehen, Betriebsnotiz (F, dann L)

**Files:**
- Modify: `components/Learning/kursseite/KursSeite.tsx`, `Aufbau.tsx`, `Flaechen.tsx`, `KursSeite.test.tsx`
- Create (L): `docs/betrieb/kurs-freigabe-ausrollen.md`

- Knopf „Freigabe zeigen“ unten im Aufbau, nur mit `darf_aendern` und mindestens einer Aufgabe; beim Rollen einer langen Liste bleibt er erreichbar.
- Die Fläche ersetzt die Aufgabe an ihrem Platz; schmal heißt deren Reiter solange „Freigabe“, und das Öffnen wechselt dorthin. Die Aufgabe wird versteckt, nicht entfernt: Was jemand in der Vorschau ausprobiert hat, bleibt.
- Zu geht sie mit „Zurück zur Aufgabe“ und sobald eine Aufgabe gewählt wird, gleich ob im Aufbau, im Gespräch, in der Fläche oder mit „Zurück“ im Browser. Auch der Klick auf die schon gewählte Aufgabe schließt sie, obwohl sich die Adresse dabei nicht ändert. Der Text im Gesprächsfeld übersteht beides.
- Solange die Fläche offen ist, bezieht sich eine neue Nachricht weiter auf die gewählte Aufgabe; das steht wie bisher über dem Feld.

- [ ] **Tests:** Kursleitung sieht keinen Knopf und löst keine Anfrage aus; leerer Kurs ohne Knopf; Öffnen, Klick auf eine Änderung zeigt Aufgabe und Fassung; Klick auf die schon gewählte Aufgabe schließt die Fläche; Änderung durch den Agenten bei offener Fläche → „Neu vergleichen“; Reiterwechsel schmal; Feld behält den Text.
- [ ] **Browserblick** in echtem Chrome mit erfundenen Daten: Vergleich mit allen Abschnitten, blockiert, nichts geändert, überholt, Erfolg, Übungen fehlen; breit 1.440, mittel 1.100, schmal 390. Vorher freien Speicher messen, danach nachsehen, dass nichts weiterläuft.
- [ ] **Betriebsnotiz:** Reihenfolge Fork-API (nimmt den Titel an) → Learning → Lern-Agent am PC → Web. Umgekehrt lehnt die alte Fork-API eine Freigabe mit Titel ab. Vor dem Ausrollen nachsehen, ob gerade eine Freigabe offen ist und ob der vorgeschaltete Webserver 150 s wartet. Vor der ersten echten Freigabe eines Kurses den Vergleich lesen: Weicht der Titel in LearnHouse von dem der Werkstatt ab, steht er dort als Änderung. Keine Datenbank-Ergänzung; Rückweg in umgekehrter Reihenfolge ohne Datenverlust, bereits geschriebene Titel bleiben. Erster echter Lauf am Probekurs nur mit Ja des Betreibers; der Probekurs gehört erst nach LearnHouse, sonst hat er kein Ziel. Nach einer nachgetragenen Freigabe bleibt ihr Eintrag im Freigabe-Eingang bis zur nächsten Freigabe stehen. Offene Lücken stehen nie in dieser Datei.
- [ ] Commits `feat(learning): Kursseite mit Freigabe` (F), `docs(learning): Betriebsnotiz zur Freigabe auf der Kursseite` (L)

---

## Nach dem Bau

Schlussprüfung über beide Zweige, danach ein Bericht an den Betreiber. Je ein eigenes Ja brauchen: das Ausrollen, die erste echte Freigabe über die Seite, das Hochladen.
