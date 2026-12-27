# Stufe A1 „eine Lernlogik“ ausrollen

Stand 27.12.2026. Diese Notiz ersetzt die Betriebsnotiz des Bauplans. Beim Bau hat sich gezeigt, dass deren
Rückweg nicht funktioniert (siehe „Rückweg“). Ausgerollt ist noch nichts.

Zweige `cc/learning-a1`: Learning (ab 275b119, mit der Hülle und dem Lern-Agenten) und LearnHouse-Fork (ab cda5df34).

## Braucht das Wort des Betreibers

- Ergänzung `0023_sitzung_herkunft` an der echten Datenbank, mit frischer Sicherung davor.
- Jeder Push, jeder Merge, jedes Ausrollen, jeder Neustart.
- Der lesende Blick auf den Bestand (nächster Abschnitt).

## Vorher prüfen

### 1. Auf einer leeren Wegwerf-Postgres (noch nie gelaufen)

Beim Bau lief kein Docker. Auf PostgreSQL ungeprüft sind deshalb die Ergänzung 0023, die Sperre gegen gleichzeitige
Antworten und die Abfrage für „anderswo erledigt“. Ohne diesen Lauf nicht ausrollen.

- `TEST_LEARNING_DATABASE_URL` auf eine leere Datenbank setzen: Adresse beginnt mit `postgresql+psycopg://`, der Name
  enthält `_test`. Nie eine echte Datenbank.
- `tests/e2e/test_adaptive_session.py` laufen lassen, danach alle Tests, die ohne diese Adresse übersprungen werden.
  „Skipped“ gilt nicht als bestanden.
- Die Ergänzung hin und zurück: 0022 → 0023 → 0022 → 0023, mit ein paar Sitzungen im Bestand.

### 2. Lesend am Bestand

LearnHouse:

```sql
-- Lerngruppen an unveröffentlichten Kursen: ihre Mitglieder verlieren Fläche und Übersicht.
SELECT g.id AS gruppe, c.id AS kurs, c.public
  FROM learning_gruppe g JOIN course c ON c.id = g.course_id
 WHERE NOT c.published;

-- Wer eine Gruppe angelegt hat, ohne selbst Mitglied zu sein. Ist der Kurs nicht öffentlich oder nicht
-- veröffentlicht, sieht die Person ihn nur noch als Admin oder Autor. Öffentliche Kurse bleiben sichtbar.
SELECT g.id AS gruppe, g.course_id AS kurs, g.erstellt_von, c.published, c.public
  FROM learning_gruppe g JOIN course c ON c.id = g.course_id
 WHERE NOT EXISTS (SELECT 1 FROM usergroupuser m
                    WHERE m.usergroup_id = g.usergroup_id AND m.user_id = g.erstellt_von);

-- Anbieter mit eigener Anmelderegel. Erwartet: beide Spalten leer oder Vorgabe (true, alle Verfahren).
SELECT org_id,
       config::jsonb #> '{admin_toggles,security,allow_central_session_sharing}' AS sitzung_teilen,
       config::jsonb #> '{admin_toggles,security,allowed_auth_methods}' AS verfahren
  FROM organizationconfig;
```

Schränkt ein Anbieter die Anmeldung ein, fehlen seine Kurse auf der Hülle: Sie fragt über den Dienstweg, und der hat
keine Anmeldung der Person. Dann vor dem Ausrollen klären.

Learning:

```sql
SELECT version_num FROM learning_alembic_version;                    -- erwartet: 0022_werkstatt_code_regeln
SELECT ablauf, mode, state, count(*) FROM learning_adaptive_sessions GROUP BY 1, 2, 3;
```

Die Zahl der Sitzungen bestimmt die Dauer der Ergänzung: Sie schreibt jede Zeile einzeln und hält so lange die
Tabelle fest. Bei einigen Tausend Zeilen ist das kurz, bei sehr vielen vorher an einer Kopie messen.

Die SQL-Abfragen sind aus den Datenmodellen geschrieben und noch nicht gelaufen.

## Reihenfolge

1. **Fork** (`learnhouse-api`, `learnhouse-web`). Hängt an keinem anderen Schritt, keine Ergänzung der Datenbank.
   Danach die Dauer der Kursabfrage für eine Person mit vielen Kursen messen. Die Hülle wartet höchstens 5 Sekunden.
2. **Hülle** am PC. Sie muss „anderswo erledigt“ kennen, bevor Learning es sendet. Mit dem alten Learning läuft sie.
3. **Sicherung** der Learning-Datenbank **und der drei alten Abbilder**. `learning-api`, `learning-worker` und
   `learning-mcp` haben in den Compose-Dateien keinen eigenen Abbildnamen. Das neue Abbild bekommt denselben Namen wie
   das alte und nimmt ihn ihm weg. Darum vor dem Laden des neuen:

   ```bash
   for d in learning-api learning-worker learning-mcp; do
     docker image tag "$(docker inspect --format '{{.Image}}' "$(dc ps -q $d)")" "vibemind-learning-claw-$d:vor-a1"
   done
   ```

   `dc` steht hier und im Rückweg für den vollständigen Aufruf aus `deployment/compose.vm.yml`:

   ```bash
   dc() { docker compose -p vibemind-learning-claw --env-file learning.env \
            -f deployment/compose.yml -f deployment/compose.vm.yml "$@"; }
   ```

4. **Learning**: `learning-mcp`, `learning-worker` und `learning-api` anhalten. Mit dem neuen Abbild zuerst nur
   `learning-api` starten und **warten, bis er gesund ist**, dann `learning-worker`, dann `learning-mcp`.
   `learning-worker` wartet nicht von selbst auf `learning-api`: Starten beide zugleich, spielen beide die Ergänzung
   ein, und einer bricht ab.
   - Die Ergänzung 0023 spielt sich dabei **von selbst** ein: `learning-api` und `learning-worker` führen beim Start
     `migrate()` aus. Wer das neue Abbild startet, hat die Datenbank geändert.
   - Nie ein altes und ein neues Learning nebeneinander laufen lassen. Ein altes zählt weiter doppelt, ein alter Player
     kann mit einem neuen aneinander hängen bleiben, und ein altes `learning-mcp` lehnt Zeichnungs-Antworten eines
     neuen `learning-worker` ab, obwohl sie schon gebucht sind.
5. **Lern-Agent** (`claw/`, auch `AGENTS.md` und `skills/`). Zuletzt, denn er schickt keine Kursfassung mehr, und ein
   altes Learning lehnt seinen Start dann ab.

## Rückweg

Der Bauplan sagte: voriges Abbild, kein `downgrade`. **Das geht nicht.** Ein altes Abbild kennt 0023 nicht und bricht
beim Start ab (`Can't locate revision identified by '0023_sitzung_herkunft'`); wegen `restart: unless-stopped` startet
es dann immer wieder neu. Nachgestellt mit SQLite: alt läuft, neu spielt 0023 ein, alt bricht ab, neu geht auf 0022
zurück, alt läuft wieder.

1. **Lern-Agent** auf den vorigen Stand.
2. `learning-mcp`, `learning-worker` und `learning-api` anhalten.
3. Mit dem **neuen** Abbild auf 0022 zurück (Sicherung davor):

   ```bash
   dc run --rm --no-deps learning-api python -c "import os; from alembic import command; from spaces.learning.deployment.migrate import _config; command.downgrade(_config(os.environ['LEARNING_DATABASE_URL']), '0022_werkstatt_code_regeln')"
   ```

4. Den alten Abbildern ihren Namen zurückgeben, dann starten, wieder zuerst `learning-api` allein:

   ```bash
   for d in learning-api learning-worker learning-mcp; do
     docker image tag "vibemind-learning-claw-$d:vor-a1" "vibemind-learning-claw-$d:latest"
   done
   dc up -d --no-build --no-deps learning-api   # warten, bis gesund, dann learning-worker, dann learning-mcp
   ```

5. **Hülle** erst jetzt zurück: Eine alte Hülle lehnt Listen mit dem neuen Zustand ab.
6. **Fork** jederzeit.

Der Python-Teil ist mit SQLite nachgestellt, die Docker-Befehle sind nur geschrieben und noch nie gelaufen. Vorher
prüfen, ob die Abbilder auf dem Rechner wirklich `vibemind-learning-claw-<dienst>` heißen (`dc images`).

Was dabei verloren geht: die gespeicherte Herkunft. Beim nächsten Einspielen wird sie neu abgeleitet, Sitzungen des
Lern-Agenten gelten dann als `browser`. Antworten mit dem Vermerk „schon gezählt“ bleiben, wie sie sind. Listen, die
nur durch „anderswo erledigt“ zu Ende waren, sind wieder offen.

## Spürbar nach dem Ausrollen

- Alte anpassende Durchläufe, die auf der Fläche begonnen wurden, gelten als `browser`. Auf der Fläche beginnt dafür
  eine neue Liste.
- Wer eine Aufgabe woanders gelöst hat, sieht sie in einer offenen Liste als „anderswo erledigt“ und kann sie dort nicht
  mehr abgeben. „Gelöst“ heißt ab 65 Prozent, also auch teilweise richtig.
- Wird die letzte offene Aufgabe anderswo gelöst, während die Fläche zu ist, beginnt beim nächsten Öffnen ein neuer
  Durchlauf. Der Bericht des alten erscheint nicht.
- Eine Wiederholung vor der Fälligkeit wird gespeichert und angezeigt, ändert den Lernstand aber nicht. Das gilt auch
  zwischen Prüfung und Übung. Die Punkte einer Prüfung bleiben unberührt.
- Wer eine Aufgabe erst falsch und am selben Tag richtig löst, sieht keinen steigenden Lernstand: Die zweite Antwort
  liegt vor der Fälligkeit.
- Ein fremder Kurs antwortet auf der Hülle mit 404 statt 403.
- Fällt LearnHouse länger als 60 Sekunden aus, auch bei einem Neustart, pausieren laufende Sitzungen mit einer Meldung
  und gehen danach weiter. LearnHouse deshalb nicht neu starten, während gelernt wird.
- Mitglieder von Lerngruppen an unveröffentlichten Kursen und Kursleiter außerhalb der Gruppe verlieren Fläche und
  Übersicht. Eine Gruppe anlegen können Kursleiter weiterhin.

## Danach prüfen

1. `learning_alembic_version` steht auf `0023_sitzung_herkunft`, und keine Sitzung hat eine leere `herkunft`.
2. Ein eigener Testlauf mit einer Testperson: eine Aufgabe im Player lösen, dann die offene Liste auf der Fläche ansehen.
   Die Aufgabe steht auf „anderswo erledigt“, der Lernstand hat sich einmal geändert.
3. Im Browser ansehen, was beim Bau nur in Tests lief: Liste mit „anderswo erledigt“, automatischer Wechsel zum
   Kursende, Endansicht, Auswahl „Gruppe anlegen“.

## Bekannte Lücken, nicht Teil von A1

- Die KI-Sperre findet eine offene Prüfung jetzt auch, wenn die Hülle die Sitzung nicht kennt, etwa nach einem
  Neustart: Learning nennt offene Prüfungen im Überblick (`offene_pruefungen`). Learning und Hülle müssen dafür beide
  neu sein; mit einem älteren Learning bleibt es beim alten Verhalten.
- Geprüft wird nur, wenn jemand auf der Fläche etwas tut (öffnen, weiter, abgeben, bestätigen), und nur für diese
  Person und die schon bekannten Sitzungen. Beginnt eine Prüfung im Browser, während die KI frei ist, bleibt sie frei
  bis zur nächsten solchen Aktion dieser Person. Aktionen anderer Personen finden die Prüfung vorher nicht.
- Fällt LearnHouse aus, sperrt beim Inhaber-Zugang die nächste Aktion nach Ablauf des Puffers (60 s). Frei wird die KI
  erst mit einer weiteren Aktion, wenn die Kursliste wieder vollständig ist.
- Eine im Browser abgebrochene Prüfung endet nie von selbst und lässt sich dort nicht fortsetzen. Für die KI-Sperre gilt
  sie 24 Stunden nach dem Start oder der letzten Antwort nicht mehr als offen (Festlegung des Betreibers); die Prüfung
  selbst bleibt unverändert gespeichert. Bis dahin ist die KI für alle zu, sobald ihre Person auf der Fläche übt. Frei
  wird sie nach Ablauf der Frist mit der nächsten Aktion aus dem Punkt oben, wenn sonst nichts sperrt.
- Als Aktivität zählen nur der Start und jede Antwort, nicht das Ansehen und nicht eine zwischengespeicherte Zeichnung.
  Wer eine Prüfung nach mehr als 24 Stunden fortsetzt, sperrt die KI deshalb erst mit der nächsten Antwort wieder
  dauerhaft.
- Die Verwaltung im Fork prüft die Anmelderegel eines Anbieters (zum Beispiel zwei Faktoren) bei keiner Aktion. Auch das
  war vorher so. Vor einer Öffnung ins Internet beheben.
- Der Flächen-Port der Hülle und die Medien des Players prüfen die Person, aber kein Kursrecht.
- Kurse aus der Kursfabrik übernehmen den Lernstand nicht in eine neue Fassung. Dort zählt dieselbe Aufgabe danach wieder.
