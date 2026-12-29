# Eine Kursliste – Bauplan (Schritt 1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eine Funktion entscheidet überall gleich, welche Kurse eine Person sieht; Sichtbarkeit, Kursleitung und Besuche stehen am Kurs und in der Verwaltung.

**Architecture:** Eine Zusatztabelle im LearnHouse-Fork sagt je Kurs „alle“ oder „bestimmte“; die gemeinsame Zugriffsprüfung liest sie. `kurse_der_person` wird die einzige Kursliste für „Kurse“, „Lernen“, Übergabe und Hülle. Leitung nutzt `ResourceAuthor`, Besuch nutzt `TrailRun`.

**Tech Stack:** FastAPI, SQLModel, Alembic, pytest (SQLite); Next.js, React, Tailwind, `bun test`; Learning: Python, Starlette, pytest.

**Spec:** `docs/specs/2026-12-28-eine-kursliste-design.md`

Baum F = LearnHouse-Fork, Zweig `cc/eine-kursliste` ab `3f48636d` (Aufgaben 1–9). Baum L = Learning, Zweig `cc/eine-kursliste-entwurf` (Aufgabe 10). API-Pfade ab `apps/api/src/`, Web-Pfade ab `apps/web/`.

## Global Constraints

- Werte der Sichtbarkeit in Datenbank und API: `alle`, `bestimmte`; kein Eintrag = `null`. Texte: „Alle in VibeMind“, „Nur bestimmte Personen“, „Wie bisher“.
- „Alle in VibeMind“: Kurs veröffentlicht UND Person in mindestens einem Anbieter dieser Installation Mitglied. Ohne Anmeldung nie. `course.public` wird dafür nie gelesen oder gesetzt.
- Kein Eintrag verhält sich in Liste und Kursprüfung genau wie heute. Ein heute privater Kurs wird durch das Ausrollen nie sichtbar.
- Zwei-Faktor- und Anmelderegeln des Anbieters, dem der Kurs gehört, gelten vor jeder Leseprüfung weiter.
- Leitung = `ResourceAuthor` mit Status ACTIVE und Art CREATOR oder MAINTAINER. Kein zweites Rollenmodell.
- Leitung vergeben und entziehen: nur Root und Admins (`role_id` 1) des Anbieters, nur an Mitglieder des Anbieters. Sichtbarkeit ändern: dieselben und die Leitung dieses Kurses. `role_id` 2 und 3 allein genügen für beides nicht.
- Besuch höchstens einmal je Person und Kurs; ein misslungener Eintrag hält das Üben nicht auf.
- Oberflächentexte deutsch mit „Sie“, echte Umlaute. Beide Repos sind öffentlich: „Betreiber“, keine Namen, Marken, Kunden, Adressen.
- Kein Push, Merge, Dienst, Docker, Modellaufruf, keine echte Datenbank, keine Geheimnisdateien, nichts installieren. PostgreSQL-Prüfungen schreiben, nicht ausführen, als „nicht geprüft“ melden.

## Review Focus

1. Person ist aus dem Anbieter entfernt, hängt aber noch an der Nutzergruppe des Kurses: Dateien bleiben gesperrt (Aufgabe 3).
2. Zwei gleichzeitige Klicks auf „Üben“ ohne vorhandene Lernspur: ein Besuch, keine Fehlermeldung (Aufgabe 4).
3. Kurs mit „Alle“ und zusätzlicher Lerngruppe erscheint auch in den alten Abfragen des Anbieters (Aufgabe 6).
4. Person ohne Mitgliedschaft, aber angemeldet: sieht und öffnet nichts (Aufgaben 1 und 6).
5. Die Kursübersicht antwortet mit einem Fehler: Meldung statt leerer Liste „Sie haben noch keinen Kurs begonnen“ (Aufgabe 8).

---

### Task 1: Sichtbarkeit am Kurs und in der Zugriffsprüfung (F)

**Files:**
- Create: `db/learning/kurse.py`, `services/learning/sichtbarkeit.py`, `apps/api/migrations/versions/<neu>_learning_kurs_sicht.py` (Vorgänger `bbfd7dc8ca72`; vorher mit `alembic heads` oder Lesen der Dateien bestätigen, dass das der einzige Kopf ist)
- Modify: `security/rbac/resource_access.py` (`_check_public_view_read_access`), `security/rbac/rbac.py` (`check_usergroup_access`, nur falls ein Kursweg sie nutzt; Ergebnis in den Bericht)
- Test: `tests/learning/test_sichtbarkeit.py`

**Interfaces – Produces:**

```python
# db/learning/kurse.py
class LearningKursSicht(SQLModel, table=True):      # learning_kurs_sicht
    course_id: int        # PK, FK course.id ON DELETE CASCADE
    sicht: str            # CHECK sicht IN ('alle','bestimmte')
    geaendert_von: int | None   # FK user.id ON DELETE SET NULL
    geaendert_am: datetime
class LearningKursProtokoll(SQLModel, table=True):  # learning_kurs_protokoll, nur anfügen
    id: int; course_id: int; art: str               # CHECK art IN ('sicht','leitung')
    person_id: int | None; alt: str | None; neu: str | None
    akteur_id: int | None; am: datetime
# services/learning/sichtbarkeit.py
SICHT_ALLE = "alle"; SICHT_BESTIMMTE = "bestimmte"
async def sicht_von(db, course_id: int) -> str | None
async def sichten_von(db, course_ids: Collection[int]) -> dict[int, str]
async def sicht_setzen(db, course_id: int, sicht: str, akteur_id: int | None) -> None   # flush, kein commit; gleicher Wert schreibt nichts
async def ist_irgendwo_mitglied(db, user_id: int) -> bool
async def fuer_alle_lesbar(db, course_uuid: str, user_id: int) -> bool   # alle UND veröffentlicht UND Mitglied irgendwo
```

`LearningKursProtokoll` ersetzt das im Entwurf genannte „vorhandene Protokoll“: `record_audit_event` ist laut eigenem Docstring nur für Handlungen von Lernenden da.

- [ ] **Step 1: Failing tests.** Zwei Anbieter A und B, Kurs in A. Eine parametrisierte Tabelle über `check_resource_access(..., READ, raise_on_deny=False)`, je im Kontext PUBLIC_VIEW und DASHBOARD:

| Person | Sicht | veröffentlicht | erlaubt |
| --- | --- | --- | --- |
| Teilnehmend in B | alle | ja | ja |
| Teilnehmend in B | alle | nein | nein |
| Teilnehmend in B | bestimmte / null | ja | nein |
| angemeldet, ohne Mitgliedschaft | alle | ja | nein |
| anonym | alle | ja | nein |
| Teilnehmend in A, Kurs hat fremde Gruppe | alle | ja | ja |
| Teilnehmend in A, Kurs hat fremde Gruppe | bestimmte / null | ja | nein |
| Teilnehmend in A, keine Gruppe | bestimmte / null | ja | ja |

Dazu: `test_alle_gibt_kein_schreibrecht` (UPDATE für B bleibt abgelehnt), `test_kapitel_erbt_vom_kurs`, `test_zwei_faktor_regel_des_kursanbieters_gilt` (HTTPException 403), `test_sicht_setzen_protokolliert_einmal` (zweimal gleicher Wert = eine Protokollzeile), `test_schema_passt_zur_ergaenzung` (nach Muster der vorhandenen Schema-Tests für `bbfd7dc8ca72`).
- [ ] **Step 2:** `FP src/tests/learning/test_sichtbarkeit.py` → rot (Modul fehlt).
- [ ] **Step 3:** Umsetzen. Die neue Regel steht direkt nach „Rule 1“, nur für Kurse, nur bei angemeldeter Person, Import der Dienstfunktion innerhalb der Methode wie bei `is_org_member`.
- [ ] **Step 4:** Neue Datei und `src/tests/security/test_resource_access.py`, `test_resource_access_runtime.py` grün.
- [ ] **Step 5:** Commit `feat(learning): Sichtbarkeit je Kurs in der gemeinsamen Zugriffsprüfung`.

### Task 2: Wer die Sichtbarkeit setzt (F)

**Files:**
- Modify: `services/courses/courses.py` (`create_course`, Kopieren), `routers/ai/courseplanning.py`, `routers/learning/service.py` (`CreateCourseRequest`), `services/users/usergroups.py` (`add_resources_to_usergroup`), `services/admin/admin.py` (Verknüpfen), `services/learning/kunden.py`, `db/courses/courses.py` (nur falls nötig)
- Test: `tests/learning/test_sichtbarkeit_schreiber.py`, `tests/learning/test_customers.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: `create_course(..., sichtbarkeit: Literal["alle","bestimmte"] = "alle")`; `CreateCourseRequest.sichtbarkeit` mit derselben Vorgabe; `CourseRead` der Learning-Route liefert `sichtbarkeit: "alle" | "bestimmte" | null`.

- [ ] **Step 1: Failing tests:** `test_neuer_kurs_ist_alle` (LearnHouse-Knopf, KI-Planung, Learning-Route), `test_neuer_kurs_bestimmte_auf_wunsch`, `test_kopie_erbt` (alle→alle, bestimmte→bestimmte, null→null; bei `bestimmte` hängen dieselben Gruppen an der Kopie, wenn sie im selben Anbieter entsteht), `test_import_bleibt_ohne_eintrag`, `test_gruppe_ueber_learnhouse_beschraenkt` (beide Wege), `test_lerngruppe_laesst_alle_bestehen`, `test_kundenkurs_ist_vor_dem_ersten_commit_beschraenkt` (beim ersten `commit` in `create_customer` steht schon `bestimmte`), `test_andere_ressourcen_unberuehrt` (Podcast an Gruppe schreibt keinen Eintrag).
- [ ] **Step 2:** rot laufen lassen.
- [ ] **Step 3:** Umsetzen. Eintrag und Kurs bzw. Gruppenverknüpfung liegen immer in derselben Transaktion.
- [ ] **Step 4:** Neue Tests, `test_customers.py`, vorhandene Tests zu `create_course`, Kopieren und Nutzergruppen grün.
- [ ] **Step 5:** Commit `feat(learning): Neue Kurse sind für alle sichtbar, Gruppen aus LearnHouse beschränken`.

### Task 3: Dateien folgen der Kursprüfung (F)

**Files:**
- Modify: `routers/content_files.py`, `routers/local_content.py`, `services/blocks/block_types/{audioBlock/audioBlock,imageBlock/imageBlock,pdfBlock/pdfBlock,videoBlock/videoBlock}.py`
- Create: `services/courses/datei_zugriff.py`
- Test: `tests/security/test_kursdateien_sichtbarkeit.py`

**Interfaces:**
- Consumes: `fuer_alle_lesbar`.
- Produces: `async def verlange_kursdatei_zugriff(request, db_session, current_user, course: Course) -> None`: anonym wie heute (öffentlich ja, sonst 401); API-Token wie heute (nur eigener Anbieter); Person: `check_resource_access(READ, context=DASHBOARD)` UND (Mitglied im Anbieter ODER `fuer_alle_lesbar`), sonst 403.

- [ ] **Step 1: Failing tests** für beide Dateiwege und alle vier Blockarten: Person aus B liest Datei eines Kurses „alle“ → erlaubt; „bestimmte“ → 403; Mitglied in A außerhalb der Gruppe bei „bestimmte“ → 403; Gruppenmitglied → erlaubt; aus A Entfernte, die noch in der Gruppe steht → 403; Autorin an unveröffentlichtem Kurs → erlaubt; anonym an nicht öffentlichem Kurs → 401; Podcast-Dateien unverändert.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. Andere Dateiwege zu Kursen (z. B. Streaming) mit `git grep` suchen und nur anpassen, wenn sie bloß die Mitgliedschaft prüfen; Ergebnis in den Bericht.
- [ ] **Step 4:** Neue Tests, `test_media_file_access.py`, `test_content_access.py`, `test_block_idor.py` grün.
- [ ] **Step 5:** Commit `fix(security): Kursdateien prüfen den Kurs statt nur die Mitgliedschaft`.

### Task 4: Besuch, einmalig je Person und Kurs (F)

**Files:**
- Create: `services/learning/besuch.py`, `apps/api/scripts/learning_bestand.py`, `apps/api/scripts/learning_besuch_nachtrag.py`, `apps/api/migrations/versions/<neu>_trail_einmalig.py`
- Modify: `db/trails.py` (Eindeutigkeit `user_id`, `org_id`), `services/trail/trail.py` (`add_course_to_trail`, `check_trail_presence`), `routers/learning/verwaltung.py` (`post_uebergabe`, Einlösen eines Gruppenlinks)
- Test: `tests/learning/test_besuch.py`

**Interfaces – Produces:**

```python
async def besuch_beginnen(db, user_id: int, course: Course, begonnen_am: datetime | None = None) -> bool  # True = neu
async def besuche_von(db, user_id: int) -> dict[int, datetime]      # course_id -> begonnen am
async def besuche_im_anbieter(db, org_id: int) -> list[tuple[int, int, datetime]]   # user_id, course_id, begonnen am
```

- [ ] **Step 1: Failing tests:** `test_erstes_ueben_legt_spur_und_durchlauf_an` (Anbieter = der des Kurses), `test_zweiter_aufruf_aendert_nichts`, `test_verlorener_wettlauf` (Eindeutigkeitsfehler beim Einfügen wird als „schon da“ gewertet, die Sitzung bleibt benutzbar), `test_uebergabe_gelingt_trotz_fehler_im_besuch` (Funktion wirft → Antwort trägt trotzdem die Adresse), `test_uebergabe_ohne_recht_legt_nichts_an`, `test_gruppenlink_beginnt_den_kurs`, `test_kursseite_beginnt_ohne_vorhandene_spur` (heute 404), `test_nachtrag_zeigt_nur_an` (ohne `--schreiben` keine Zeile) und `test_nachtrag_ist_wiederholbar` (kein Abschluss, kein Aufruf von `track`, `record_audit_event`, `dispatch_webhooks`).
- [ ] **Step 2:** rot. **Step 3:** umsetzen. `besuch_beginnen` schreibt in einem Savepoint und löst weder Statistik noch Protokoll noch Webhooks aus. Der Besuch über die Kursseite behält seine Meldungen.
- Migration: legt fehlende Eindeutigkeit an (`uq_trail_user_org`, `uq_trailrun_trail_course_user`). Gibt es Doppelte, bricht sie mit deren Anzahl ab und ändert nichts; sie löscht nie.
- `learning_bestand.py` liest nur (`SET TRANSACTION READ ONLY` auf PostgreSQL) und gibt je Kurs aus: Kennung, Titel, Anbieter, veröffentlicht, öffentlich, Gruppen, Kundengruppe ja/nein, Sichtbarkeit, Vorschlag (`bestimmte` bei Gruppe oder Kunde, sonst `alle`); dazu Zahl der doppelten Spuren/Durchläufe und Kursbeteiligte ohne Mitgliedschaft.
- `learning_besuch_nachtrag.py <datei.jsonl> [--schreiben]` liest Zeilen `{"actor_id","course_id","begonnen_am"}` (Aufgabe 10 erzeugt sie).
- [ ] **Step 4:** Neue Tests, vorhandene Trail-Tests, `test_uebergabe.py`, `test_verwaltung_routen.py` grün.
- [ ] **Step 5:** Commit `feat(learning): Üben und Gruppenbeitritt zählen als Besuch`.

### Task 5: Kursleitung je Kurs, ohne Umwege (F)

**Files:**
- Create: `services/learning/kursleitung.py`
- Modify: `services/courses/contributors.py`, `services/learning/verwaltung.py` (`person_entfernen`), `services/orgs/users.py` (vier Entfernwege), `services/admin/admin.py` (`remove_user_from_org_admin`)
- Test: `tests/learning/test_kursleitung.py`

**Interfaces – Produces:**

```python
async def leitet(db, user_id: int, course_uuid: str) -> bool
async def geleitete_kurse(db, user_id: int) -> set[str]               # course_uuid
async def darf_kurs_einstellen(db, user_id: int, course: Course) -> bool    # Root, Admin des Anbieters, Leitung; danach enforce_org_mfa
async def darf_leitung_vergeben(db, user_id: int, org_id: int) -> bool      # Root, Admin
async def leitung_geben(db, akteur: Person, course: Course, user_id: int) -> None     # MAINTAINER/ACTIVE, Protokoll, commit
async def leitung_nehmen(db, akteur: Person, course: Course, user_id: int) -> None
async def beteiligungen_beenden(db, user_id: int, org_id: int) -> int       # flush, kein commit
async def ohne_dienstkonto(db, user_ids: Collection[int]) -> set[int]
```

`leitung_nehmen` entfernt den Eintrag; beim Ersteller wird er zu CONTRIBUTOR/INACTIVE (der Kurs behält seine Herkunft). „Dienstkonto“ ist das Konto aus `provision_local_learning_mode`; es gilt nur dann als Leitung, wenn es ausdrücklich als MAINTAINER eingetragen ist.

- [ ] **Step 1: Failing tests:** `test_admin_vergibt_an_mitglied`, `test_nicht_an_fremde` , `test_role_2_und_3_vergeben_nicht`, `test_leitung_gibt_recht_nicht_weiter` (auch über `update_course_contributor` mit MAINTAINER und mit `authorship_status` ACTIVE für eine fremde Bewerbung als MAINTAINER), `test_mitwirkende_tragen_niemanden_ein` (Hinzufügen, Ändern, Entfernen → 403), `test_leitung_traegt_nur_mitglieder_als_mitwirkende_ein`, `test_admin_kann_weiter_alles_an_beteiligten`, `test_entfernen_beendet_beteiligung` (parametrisiert über alle sechs Entfernwege), `test_wiedereintritt_stellt_nichts_her`, `test_andere_anbieter_bleiben`, `test_dienstkonto_ist_keine_leitung`, `test_vergeben_steht_im_protokoll`.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. `beteiligungen_beenden` läuft in derselben Transaktion wie das Entfernen und betrifft nur Kurse (`course_…`) dieses Anbieters.
- [ ] **Step 4:** Neue Tests, vorhandene Tests zu Mitwirkenden, `services/orgs/users` und `test_verwaltung.py` grün.
- [ ] **Step 5:** Commit `feat(learning): Kursleitung je Kurs, nur von Admins vergeben`.

### Task 6: Eine Liste (F)

**Files:**
- Modify: `services/learning/verwaltung.py` (`KursEintrag`, `_kurs_kandidaten`, `kurse_der_person`), `routers/learning/verwaltung.py` (`KursRead`, `post_uebergabe`, `_einloesung_read`), `routers/learning/service.py` (`get_person_kurse`), `services/courses/courses.py` (die drei Abfragen um Zeile 332, 443, 519), Suchdienst, falls er Kurse eigenständig filtert
- Test: `tests/learning/test_eine_kursliste.py`, `tests/learning/test_verwaltung.py`

**Interfaces:**
- Consumes: Tasks 1, 4, 5.
- Produces: `KursEintrag` und `KursRead` mit
  `course_id: str | None, course_uuid, titel, beschreibung: str, bild: str | None, org_id: int, org_uuid: str, sichtbarkeit: str | None, leitet: bool, besucht_am: datetime | None, zuletzt: datetime | None, hat_uebungen: bool, gruppen`.
  `GET /learning/verwaltung/kursuebersicht` behält `rollen` und `verwaltbare_kurse`.

- [ ] **Step 1: Failing tests:** `test_tabelle_rolle_sicht_veroeffentlicht` (Rolle × Sicht × veröffentlicht: Liste, `check_resource_access`, `POST /uebergabe` und `GET /personen/{actor}/kurse` antworten für jede Zeile gleich; Übergabe und Hülle nur bei Learning-Kennung), `test_kurs_eines_fremden_anbieters_mit_alle_erscheint`, `test_ohne_mitgliedschaft_leer`, `test_kurs_ohne_kennung_nur_in_der_liste`, `test_unveroeffentlichte_fehlen` (auch eigene und geleitete), `test_besucht_und_leitet`, `test_hat_uebungen`, `test_learnhouse_abfragen_zeigen_alle_kurse_mit_lerngruppe`, `test_bestand_ohne_eintrag_unveraendert` (Liste ohne Einträge wie vor der Änderung, nur um Kurse ohne Kennung ergänzt).
- [ ] **Step 2:** rot. **Step 3:** umsetzen. Kandidaten: veröffentlichte Kurse der eigenen Anbieter plus veröffentlichte Kurse mit `alle`, wenn die Person irgendwo Mitglied ist; danach entscheidet `_darf_kurs_oeffnen`. Lerngruppenkurse, die nicht veröffentlicht sind, fallen heraus, wie heute schon durch die Prüfung. `hat_uebungen` ist wahr, wenn der Kurs eine Learning-Kennung hat und im `LearningCourseState` ein freigegebener Werkstatt- oder Fabrikstand steht; die genaue Bedingung am Code bestimmen und im Bericht begründen, ohne Netzaufruf je Kurs. `zuletzt` = jüngste Änderung des Durchlaufs.
- [ ] **Step 4:** `FP src/tests/learning` einzeln je Datei und die Kurs-Listentests grün.
- [ ] **Step 5:** Commit `feat(learning): Eine Kursliste für Kurse, Lernen, Übergabe und Hülle`.

### Task 7: Verwaltung im Dienst (F)

**Files:**
- Create: `routers/learning/kursverwaltung.py`, `services/learning/kursverwaltung.py`
- Modify: Router-Einbindung, `services/learning/verwaltung.py` (`gruppe_anlegen`, `gruppe_schliessen`, `verwaltbare_kurse`, `aktive_links`, `personen_des_anbieters`)
- Test: `tests/learning/test_kursverwaltung.py`

**Interfaces – Produces (alle unter `/learning/verwaltung`, 403 wie bestehend):**

```
GET    /kurse?org_id=            -> [{course_uuid, course_id, titel, veroeffentlicht, sichtbarkeit, leitung:[{user_id, anzeigename}], kundengruppen:[str], aus_werkstatt: bool, darf_bearbeiten: bool, darf_einstellen: bool, darf_leitung: bool}]
PUT    /kurse/{course_uuid}/sichtbarkeit   {sichtbarkeit, bestaetigt: bool=false} -> 204; 409 {detail, gruppen:[str]} bei "alle" mit Kundengruppe ohne Bestätigung
PUT    /kurse/{course_uuid}/leitung/{user_id} -> 204
DELETE /kurse/{course_uuid}/leitung/{user_id} -> 204
GET    /personen?org_id=         -> wie bisher, dazu leitet:[{course_uuid, titel}], besucht:[{course_uuid, titel, begonnen_am}]
GET    /kursuebersicht           -> dazu darf_verwalten: bool
```

Sicht der Leitung eines Kurses ohne Anbieterrolle: `/kurse` nur ihre Kurse; `/personen` nur Personen, die einen ihrer Kurse besuchen oder in einer seiner Lerngruppen sind, mit `leitet: []` und `besucht` nur für ihre Kurse; Gruppen nur für ihre Kurse; keine Kursleiter-Links, kein Entfernen von Personen. Ihre Mitgliedschaft im Anbieter bleibt Voraussetzung.

- [ ] **Step 1: Failing tests:** je Endpunkt und Rolle (Root, Admin, `role_id` 2, 3, Leitung, Teilnehmend, fremder Admin) erlaubt/abgelehnt; `test_leitung_sieht_nur_ihren_kurs`; `test_kursleiter_oeffnet_fremden_beschraenkten_kurs_nicht` (PUT `alle` → 403); `test_kundengruppe_verlangt_bestaetigung` (409 nennt die Gruppe, mit `bestaetigt` 204); `test_null_laesst_sich_nicht_setzen` (422); `test_kurs_eines_anderen_anbieters` (403); `test_teilnehmende_haben_keine_verwaltung` (`darf_verwalten` false); `test_besuche_ohne_mitgliedschaft` (Besuchende aus anderen Anbietern sieht nur Root; Zahl der übrigen als `weitere_besuche` am Kurs).
- [ ] **Step 2:** rot. **Step 3:** umsetzen. Keine Abfrage je Zeile: Listen in festen Abfragen laden (Test zählt Abfragen bei 2 und 20 Kursen gleich).
- [ ] **Step 4:** Neue Tests und `test_verwaltung*.py` grün.
- [ ] **Step 5:** Commit `feat(learning): Verwaltung zeigt und ändert Sichtbarkeit und Kursleitung`.

### Task 8: Seiten „Kurse“ und „Lernen“, ein Menü (F, Web)

**Files:**
- Create: `components/Learning/KursListe.tsx`, `components/Learning/KursKarte.tsx`, `hooks/queries/useKursuebersicht.ts`, `app/orgs/[orgslug]/(withmenu)/verwaltung/page.tsx`
- Modify: `services/learning/verwaltung.ts`, `components/Learning/{Kursuebersicht,LearningShell,NotesShell}.tsx`, `app/orgs/[orgslug]/(withmenu)/{courses/courses,learning/page,home-client}.tsx`, `components/Objects/Menus/{OrgMenu,OrgMenuLinks}.tsx`, Kurs- und Lektionsseite samt Medienpfaden
- Delete: `components/Learning/SpaceRail.tsx`
- Test: `components/Learning/KursListe.test.tsx`, `components/Learning/Kursuebersicht.test.tsx`, `components/Objects/Menus/OrgMenuLinks.test.tsx`

**Interfaces – Consumes:** `KursRead`, `darf_verwalten` (Tasks 6, 7). **Produces:** `useKursuebersicht()`; Route `/verwaltung`; `/learning?bereich=verwaltung` leitet dorthin.

- [ ] **Step 1: Failing tests:** „Kurse“: alle Kurse, „Lesen“ immer, „Üben“ nur bei `hat_uebungen && course_id`, „Angefangen“ bei `besucht_am`, Schloss mit Text „Nur bestimmte Personen“ bei `bestimmte`, Suche über Titel und Beschreibung. „Lernen“: nur `besucht_am` oder eigene Gruppe, nach `zuletzt` absteigend, „Weiter üben“, Gruppenknopf, leer: „Sie haben noch keinen Kurs begonnen“ mit Verweis „Kurse ansehen“ auf `/courses`; bei Ladefehler die Fehlermeldung statt des leeren Textes. Menü: Kurse, Lernen, Notizen, „Verwaltung“ nur bei `darf_verwalten`; keine Doppelten, wenn der Anbieter „Lernen“ oder „Notizen“ schon als eigenen Eintrag führt; schmal erreichbar. `SpaceRail` kommt nirgends mehr vor.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. Ansichten ohne Netz als eigene Komponenten halten (wie `KursuebersichtAnsicht`). Der Knopf „Neuer Kurs“ für Berechtigte bleibt auf „Kurse“. Nicht angemeldete Besucher von `/courses` sehen weiter die öffentliche Liste. Bild und Medien eines Kurses nutzen `org_uuid` des Kurses, nicht des geöffneten Anbieters; dafür liefert die Kursantwort der API `org_uuid` mit (Test in Python). Startseite, Notizen und Üben im Browser nehmen `useKursuebersicht`.
- [ ] **Step 4:** Web-Tests in der Kopie (siehe Arbeitsregeln) grün, `tsc` ohne neue Meldung in geänderten Dateien.
- [ ] **Step 5:** Commit `feat(learning): Seiten Kurse und Lernen aus einer Liste, ein Menü`.

### Task 9: Verwaltung mit Personen, Kursen, Gruppen (F, Web)

**Files:**
- Create: `components/Learning/verwaltung/{PersonenBereich,KurseBereich,GruppenBereich}.tsx`
- Modify: `components/Learning/Verwaltung.tsx`, `services/learning/verwaltung.ts`, Dialog „Neuer Kurs“ (Wahl der Sichtbarkeit)
- Test: je Bereich eine Testdatei, `Verwaltung.test.tsx`

- [ ] **Step 1: Failing tests:** drei Reiter „Personen“, „Kurse“, „Gruppen und Einladungen“; Personenzeile „leitet 2“, „besucht 1“, aufgeklappt Kurse mit „begonnen am 12.12.2026“; „Kurs zuweisen“ nur bei `darf_leitung`; Rollentext „Kursleiter (Anbieter)“; Kurszeile mit Veröffentlicht/Entwurf, Sichtbarkeit (null = „Wie bisher“, nicht wählbar), „Noch keine Kursleitung“, „Bearbeiten“ nur bei `darf_bearbeiten`, bei `aus_werkstatt` der Hinweis „Änderungen im Editor werden bei der nächsten Freigabe aus der Werkstatt überschrieben.“; 409 zeigt Rückfrage mit Gruppennamen, danach zweiter Aufruf mit `bestaetigt: true`; Leitung ohne Anbieterrolle sieht weder „Kursleiter einladen“ noch „Entfernen“; Dialog „Neuer Kurs“ mit Vorgabe „Alle in VibeMind“.
- [ ] **Step 2:** rot. **Step 3:** umsetzen; der heutige Inhalt zu Gruppen und Links zieht unverändert in `GruppenBereich`. „Bearbeiten“ führt auf den vorhandenen Editor; prüfen, dass er eine Leitung mit `role_id` 4 einlässt, sonst dort die Kursrechte statt der Anbieterrolle fragen.
- [ ] **Step 4:** Web-Tests grün. **Step 5:** Commit `feat(learning): Verwaltung zeigt je Person geleitete und besuchte Kurse`.

### Task 10: Learning: Sichtbarkeit beim Anlegen und Freigeben, Nachtrag, Betriebsnotiz (L)

**Files:**
- Modify: `bridge/learnhouse_client.py` (COURSE_CREATE), Werkzeugschema dazu, `claw/werkzeuge.py`, `claw/freigabe_seite.py`, Kursfabrik beim Anlegen
- Create: `scripts/besuch_export.py`, `docs/betrieb/eine-kursliste-ausrollen.md`
- Test: vorhandene Testdateien der geänderten Module, `tests/unit/test_besuch_export.py`

**Interfaces – Consumes:** `sichtbarkeit` der Kursroute (Task 2).

- [ ] **Step 1: Failing tests:** Anlegen reicht `sichtbarkeit` nur weiter, wenn gesetzt (`alle`/`bestimmte`, anderes wird abgelehnt); Freigabeseite zeigt „Sichtbar für: Alle in VibeMind“ / „Nur bestimmte Personen“ / „Wie bisher“ und „Sichtbarkeit nicht abrufbar“, wenn LearnHouse nicht antwortet oder das Feld fehlt (Freigeben bleibt möglich); Export schreibt je Person und Kurs genau eine Zeile mit der frühesten Übung, ohne Gruppenkennungen, ohne Prüfungen anderer Personen, nur lesend.
- [ ] **Step 2:** rot. **Step 3:** umsetzen. **Step 4:** betroffene Dateien grün.
- Betriebsnotiz: Reihenfolge Bestandsliste → Ja des Betreibers → Ergänzungen → Ausrollen Fork vor Learning → Nachtrag (eigenes Ja) → Rückweg nach Abschnitt 6 des Entwurfs; was ohne PostgreSQL und Browser nicht geprüft ist.
- [ ] **Step 5:** Commit `feat(learning): Sichtbarkeit beim Anlegen wählen und bei der Freigabe zeigen`.

## Abschluss (Bauleitung)

- [ ] Ganze Suite F und L an sauberem Export gegen den Ausgangsstand, erst ab 6 GB frei.
- [ ] Schlussprüfung des ganzen Zweigs je Repo.
- [ ] Bilder der echten Seiten im Browser mit Probedaten, breit und schmal.
