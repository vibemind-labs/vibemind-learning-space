# „Eine Kursliste“ ausrollen

Stand 29.12.2026: **Schritt 1 bis 5 sind ausgerollt** (Fork `22baae90`, Learning `3982d9c`, Fall B), siehe  `docs/specs/2026-12-28-eine-kursliste-design.md`, hier vor allem
Abschnitt 6.

Zwei Teile: der LearnHouse-Fork (Sichtbarkeit, Besuche, Kursleitung, Verwaltung) und Learning (Sichtbarkeit beim
Anlegen und auf der Freigabeseite, Export für den Nachtrag). Der Fork bringt Ergänzungen der Datenbank mit, Learning
nicht. Learning baut aber auf Stufe A1 auf (`2026-12-27-stufe-a1-ausrollen.md`, „A1-Notiz“). Darum zwei Fälle, Schritt 1
zeigt, welcher gilt:

- **Fall A:** A1 ist schon ausgerollt, `learning_alembic_version` steht auf `0023_sitzung_herkunft`.
- **Fall B:** A1 kommt im selben Zug, die Datenbank steht noch auf `0022_werkstatt_code_regeln`.

## Braucht je ein eigenes Ja des Betreibers

1. Hochladen und Zusammenführen.
2. Der lesende Blick auf den Bestand.
3. Die Ergänzung der echten Datenbank, mit frischer Sicherung davor. Im Fall B gilt das auch für 0023.
4. Das Ausrollen, Fork und Learning.
5. Welche bestehenden Kurse auf „Alle in VibeMind“ gehen.
6. Der Nachtrag der Besuche.
7. Ein Rückweg, der Ergänzungen zurücknimmt.

## Drei Warnungen

- **Die Sicherung nie im Ganzen zurückspielen.** LearnHouse und Learning teilen sich eine Datenbank. Mit der ganzen
  Sicherung ginge alles verloren, was seither geübt, geschrieben und angelegt wurde. Sie ist zum Nachsehen und zum
  Retten einzelner Tabellen da, in einer eigenen Datenbank daneben. Der Rückweg unten kommt ohne sie aus.
- **Dienste nur mit `hoch` starten** (unten festgelegt, mit `--no-deps` und `--no-build`). Ein `up` ohne `--no-deps`
  zieht abhängige Dienste mit und kann eine Ergänzung einspielen, bevor sie dran ist.

- **API und Web des Forks nur zusammen.** Die neue Oberfläche lehnt Antworten der alten API ab, auch
  der Kurseditor zeigt dann nur eine Fehlermeldung. Zwischen Schritt 3 und Schritt 4 also keine Pause.

## Was sich für den Betrieb ändert

- **Zugangsschlüssel** folgen den Rechten der Person, die sie angelegt hat. Ein Import verlangt, dass diese Person Mitglied
  ist und die Zwei-Faktor-Regel erfüllt. Export braucht Schreibrecht am Kurs, Lösungen in Aufgaben das Änderungsrecht.
- **Einladungen** gelten für entfernte oder herabgestufte Personen nur, wenn sie danach neu ausgestellt sind.
- **`provision_user`** antwortet bei vorhandenen Konten mit 409.
- **Hülle.** Sie zeigt nach einer Änderung bis zu 60 Sekunden die alte Kursliste.

## Aufruf

Alle Befehle ab Schritt 1 laufen in einer Bash auf dem Rechner mit dem Stapel, im Ordner mit `learning.env` und
`deployment/`. Nach jedem neuen Anmelden zuerst:

```bash
unset LEARNHOUSE_API_IMAGE LEARNHOUSE_WEB_IMAGE   # sonst schlagen sie die Werte aus learning.env
dc() { docker compose -p vibemind-learning-claw --env-file learning.env \
         -f deployment/compose.yml -f deployment/compose.vm.yml "$@"; }
versionen() { dc exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
         -c "SELECT version_num AS learnhouse FROM alembic_version" \
         -c "SELECT version_num AS learning FROM learning_alembic_version"' </dev/null; }
sichern() { ( umask 077; f="vor-kursliste-$(date +%Y%m%d-%H%M%S).dump"
         dc exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" "$POSTGRES_DB"' </dev/null > "$f" &&
         dc exec -T postgres pg_restore --list < "$f" | grep -c "TABLE DATA" && ls -l "$f" ); }
hoch() { dc up -d --wait --wait-timeout 300 --no-build --no-deps "$@"; }
```

`sichern` ist gelungen, wenn es eine Zahl von Tabellen über null und die Datei mit ihrer Größe zeigt. Sonst anhalten.

`hoch <dienst>` startet genau diesen Dienst und kommt erst zurück, wenn er gesund ist. Endet es mit einem Fehler: nicht
weitermachen, `dc ps <dienst>` und `dc logs --tail 50 <dienst>` ansehen. Steht dort `Restarting`, beendet
`dc stop <dienst>` die Neustart-Schleife; dann der Rückweg des Schritts.

## Schritt 0: PostgreSQL-Lauf auf einer Wegwerf-Datenbank

**Gelaufen am 29.12.2026, alles grün:** Punkte 1 bis 7 an einer leeren Datenbank und am Aufbau der echten (nur
Struktur, keine Inhalte), die PostgreSQL-Tests des Forks ohne „skipped“, die von Learning und 0022 → 0023 → 0022 → 0023.
Auch Export und Nachtrag der Besuche (Schritt 6) liefen dort mit Probedaten. Ausgelassen sind nur die zwei Tests, die zusätzlich ein Qdrant brauchen. Ändert sich danach noch Code an Datenbank,
Sichtbarkeit oder Kursleitung, wiederholen. **Nicht auf dem Rechner mit dem Stapel**, sondern im
Quellbaum gegen einen eigenen PostgreSQL 16 mit `pgvector`. Der Name jeder Datenbank enthält `_test`.

**Learning**, aus dem Ordner, der `spaces/` enthält, gegen eine leere Datenbank:

```bash
TEST_LEARNING_DATABASE_URL='postgresql+psycopg://…/kursliste_learning_test' \
  python -m pytest -rs spaces/learning/tests/unit/test_besuch_export.py
```

„Skipped“ gilt nicht als bestanden. Im Fall B dazu „Vorher prüfen“, Teil 1, der A1-Notiz. Teil 2 dort
liest am echten Bestand und gehört zu Schritt 1.

**Fork**, in `apps/api`, gegen eine zweite leere Datenbank. In ihr zuerst `CREATE EXTENSION IF NOT EXISTS vector;` (im
Stapel macht das `deployment/postgres-init/01-vector.sql`). `LEARNHOUSE_SQL_CONNECTION_STRING` zeigt auf sie
(`postgresql+asyncpg://…/kursliste_fork_test`), dazu `LEARNHOUSE_LOCAL_LEARNING_MODE=true`
und irgendein zufälliger `LEARNHOUSE_AUTH_JWT_SECRET_KEY`, ohne den kein Skript startet:

1. Mit dem **alten** Code (dem Stand, der heute läuft) `python -m scripts.runtime_schema`. Das muss zuerst kommen: Auf
   einer leeren Datenbank legt der neue Code die Tabellen direkt an und überspringt die Ergänzungen. Danach steht
   `alembic_version` auf `bbfd7dc8ca72`.
2. Ein paar Probedaten: Anbieter, Personen, Kurse, dazu eine Person mit zwei Lernspuren im selben Anbieter.
3. Mit dem **neuen** Code `python -m scripts.learning_bestand`. Es muss ohne die neue Tabelle durchlaufen, die doppelte
   Lernspur zählen und nichts ändern.
4. `python -m scripts.runtime_schema`: muss mit der Anzahl abbrechen, und `alembic_version` steht weiter auf
   `bbfd7dc8ca72`.
5. Die doppelte Lernspur entfernen, noch einmal: muss durchlaufen.
6. Zwei gleichzeitige erste Klicks auf „Üben“: genau ein Durchlauf.
   Dazu, gegen eine **dritte** leere Datenbank mit derselben Erweiterung, alle PostgreSQL-Tests des Forks:
   `python -m pytest -rs -k postgres src/tests`, mit `LEARNHOUSE_TEST_POSTGRES_URL` auf diese Datenbank. Nicht die aus
   Punkt 1 nehmen, dort liegen schon gleichnamige Tabellen. Keiner darf „skipped“ melden. Sie
   prüfen das Warten bei gleichzeitigem Entfernen, Einlösen, Vergeben, Kopieren und Anhängen einer Kundengruppe.
7. Den Python-Teil aus „Rückweg Fork“ laufen lassen, dann `scripts.runtime_schema` mit dem alten Code (muss gelingen),
   dann wieder mit dem neuen (muss gelingen).

*Rückweg: keiner nötig, die Wegwerf-Datenbanken löschen.*

## Schritt 1: Notieren und Bestandsliste (nur lesend)

`learning.env` bleibt in diesem Schritt, wie sie ist.

1. Den jetzigen Stand notieren und außerhalb dieser Bash aufheben:

   ```bash
   docker inspect --format '{{.Config.Image}}' "$(dc ps -q learnhouse-api)" "$(dc ps -q learnhouse-web)"
   grep -E '^LEARNHOUSE_(API|WEB)_IMAGE=' learning.env   # nur diese zwei Zeilen; die Datei enthält Geheimnisse
   dc images learning-api learning-worker learning-mcp
   versionen
   ```

   - Die zwei Abbilder heißen unten **ALT_API** und **ALT_WEB**. Fehlt eine Zeile in `learning.env`, galt die Vorgabe
     aus `compose.vm.yml`; auch dann den Namen aus `docker inspect` notieren.
   - `learnhouse` muss genau `bbfd7dc8ca72` zeigen. Steht dort etwas anderes, anhalten: Dann stimmt das Ziel im Rückweg
     nicht.
   - `learning` entscheidet zwischen Fall A und Fall B. Steht dort etwas Drittes, anhalten.
   - Die drei Learning-Abbilder müssen `vibemind-learning-claw-<dienst>` mit der Marke `latest` heißen. Sonst anhalten:
     Schritt 5 und der Rückweg bauen auf diesen Namen.
   - Am PC den Commit notieren, auf dem der Lern-Agent (`claw/`) läuft, im Fall B auch den der Hülle.

2. Zuerst die laufenden Abbilder unter einer eigenen Marke festhalten:

   ```bash
   for d in learnhouse-api learnhouse-web; do
     docker image tag "$(docker inspect --format '{{.Image}}' "$(dc ps -q $d)")" "$d:vor-kursliste"
   done
   docker image ls --filter 'reference=learnhouse-*:vor-kursliste'
   ```

   Es müssen zwei Zeilen erscheinen. Trägt nach dem Laden ein altes Abbild keinen Namen mehr, ist diese Marke ALT_API und
   ALT_WEB.

   Dann die neuen Fork-Abbilder für API und Web laden (`docker load`). Sie heißen unten **NEU_API** und **NEU_WEB** und
   brauchen eigene Namen: Tragen sie denselben wie ALT_API oder ALT_WEB, nehmen sie ihn den alten weg. Die
   Learning-Abbilder noch **nicht** laden.

3. Die Liste, mit dem neuen Abbild nur für diesen einen Lauf:

   ```bash
   LEARNHOUSE_API_IMAGE='NEU_API' dc run --rm --no-deps -T --entrypoint /app/.venv/bin/python learnhouse-api -m scripts.learning_bestand </dev/null
   ```

   Die Variable steht nur vor diesem Befehl, nie mit `export`. Der laufende Dienst bleibt unberührt. `--entrypoint` ist
   wichtig: Der gewöhnliche Start des Abbilds spielt die Ergänzungen ein. Bricht die Liste ab, nicht weitermachen.

4. Nur Fall B: „Vorher prüfen“, Teil 2, der A1-Notiz.

Die Liste nennt je Kurs einen Vorschlag, dazu doppelte Lernspuren und Durchläufe und Kursbeteiligte, die nicht mehr
Mitglied des Anbieters sind. Die Liste liest auch `learning_course_state`; fehlt diese Tabelle, anhalten.

- **Kurse mit Übungen:** Bei jedem Kurs, der heute einen Knopf „Üben“ hat (auch den Mathe-Kursen), muss „hat Übungen“ auf
  ja stehen. Sonst verschwindet der Knopf; dann nicht ausrollen.
- **Ohne Anmeldung lesbar** (`oeffentlich`): dem Betreiber zeigen, er entscheidet je Kurs.
- **Doppelte Kursbeteiligte** (dieselbe Person zweimal am selben Kurs): vor dem neuen Code bereinigen, mit eigenem Ja.
- **Doppelte vorhanden:** nicht ausrollen. Die Ergänzung würde mit deren Anzahl abbrechen; sie löscht nichts. Das
  Bereinigen braucht ein eigenes Ja.
- **Durchläufe in fremder Spur** (`durchlaeufe_in_fremder_spur`) müssen 0 sein. Sonst anhalten: Der Lernstand dieser
  Personen stünde nicht in ihrer eigenen Übersicht. Das Umhängen braucht ein eigenes Ja.
- **Beteiligte ohne Mitgliedschaft:** dem Betreiber zeigen. Das Ausrollen ändert diese Einträge nicht.

*Rückweg: keiner nötig, es wurde nichts geändert.*

## Schritt 2: Ja des Betreibers

Der Betreiber geht die Liste durch und entscheidet je Kurs. „Alle in VibeMind“ schließt Kunden mit Konto ein. „Nur
bestimmte Personen“ heißt ohne Gruppe am Kurs: alle Mitglieder des Anbieters. Ein Kurs ohne Entscheidung bleibt „Wie
bisher“; durch das Ausrollen selbst wird kein bestehender Kurs für mehr Personen sichtbar.

*Rückweg: keiner nötig.*

## Schritt 3: Ergänzungen und `learnhouse-api`

LearnHouse ist ab hier kurz weg, laufende Sitzungen auf der Fläche pausieren. Nicht während des Lernens.

1. Anhalten: `dc stop learnhouse-api`. Von jetzt an kommen keine neuen Doppelten dazu.
2. **Die Bestandsliste noch einmal**, mit demselben Befehl wie in Schritt 1. Seit dem ersten Mal können Doppelte oder
   Kurse dazugekommen sein. Bei Doppelten: `dc start learnhouse-api`, zurück zu Schritt 1.
3. `sichern`
4. Erst jetzt in `learning.env` eintragen: `LEARNHOUSE_API_IMAGE=NEU_API` und `LEARNHOUSE_WEB_IMAGE=NEU_WEB`.
5. Starten, das spielt die Ergänzungen ein (Sichtbarkeit je Kurs mit Protokoll, Einmaligkeit von Lernspur und
   Durchlauf):

   ```bash
   hoch learnhouse-api
   ```

6. `versionen` zeigt für `learnhouse` jetzt einen anderen Wert als `bbfd7dc8ca72`.

**Neustart-Schleife.** Scheitert eine Ergänzung, startet der Dienst wegen `restart: unless-stopped` endlos neu.
`dc logs --tail 50 learnhouse-api` zeigt den Grund, `dc stop learnhouse-api` beendet die Schleife. Weiter mit „Rückweg
Fork“.

*Rückweg bis Punkt 3: `dc start learnhouse-api`. Nach Punkt 4: in `learning.env` wieder ALT_API und ALT_WEB eintragen,
dann `dc start learnhouse-api`. Ab Punkt 5: „Rückweg Fork“. Ein `dc start` reicht dann nicht mehr, denn der alte
Container ist ersetzt.*

## Schritt 4: `learnhouse-web` und die Entscheidungen

1. `learnhouse-web-loopback` benutzt das Netz von `learnhouse-web`. Wird nur `learnhouse-web` erneuert, hängt es am
   alten Netz, und niemand kann sich anmelden. Darum immer beide, nacheinander:

   ```bash
   hoch learnhouse-web && hoch --force-recreate learnhouse-web-loopback
   ```

2. **Einmal anmelden.**
3. Die entschiedenen Kurse in der Verwaltung auf „Alle in VibeMind“ oder „Nur bestimmte Personen“ stellen.

*Rückweg für einen einzelnen Kurs: in der Verwaltung „Nur bestimmte Personen“ wählen, das ist dieselbe Regel wie „Wie
bisher“. Für das Ganze: „Rückweg Fork“.*

## Schritt 5: Learning, erst nach dem Fork

Ein altes Learning kommt mit dem neuen Fork zurecht. Ein neues Learning mit altem Fork läuft auch, aber die
Freigabeseite zeigt dann „Sichtbarkeit nicht abrufbar“, und eine beim Anlegen gewählte Sichtbarkeit geht verloren, weil
der alte Fork das Feld übergeht. Der Kurs steht dann auf „Wie bisher“.

1. **Die alten Abbilder sichern, solange die Dienste laufen und bevor das neue geladen ist.** `learning-api`,
   `learning-worker` und `learning-mcp` haben in den Compose-Dateien keinen eigenen Abbildnamen; das neue Abbild nimmt
   dem alten den Namen weg.

   ```bash
   for d in learning-api learning-worker learning-mcp; do
     n="vibemind-learning-claw-$d"
     if docker image inspect "$n:vor-kursliste" >/dev/null 2>&1; then echo "$n:vor-kursliste gibt es schon, bleibt"; continue; fi
     docker image tag "$(docker inspect --format '{{.Image}}' "$(dc ps -q $d)")" "$n:vor-kursliste"
   done
   docker image ls --filter 'reference=vibemind-learning-claw-learning-*:vor-kursliste'
   ```

   Die letzte Zeile muss drei Abbilder zeigen, sonst anhalten. Meldet die Schleife „gibt es schon“, stammt die Marke aus
   einem früheren Versuch: nur weitermachen, wenn Learning seither nicht anders ausgerollt wurde. Eine Marke `:vor-a1`
   gehört zur A1-Notiz und bleibt, wo sie ist.
2. **Nur Fall B:** zuerst die Hülle am PC, wie in der A1-Notiz. Sie muss vor Learning neu sein. Die A1-Notiz sichert die
   alten Abbilder unter `:vor-a1`; in diesem Zug steht dafür `:vor-kursliste` aus Punkt 1.
3. Die neuen Learning-Abbilder laden (`docker load`). Es muss genau die drei Namen
   `vibemind-learning-claw-<dienst>:latest` melden; heißen sie anders, startet unten wieder das alte.
4. Anhalten und sichern:

   ```bash
   dc stop learning-mcp learning-worker learning-api
   sichern
   ```

5. Nacheinander starten, nie zugleich: `learning-api` und `learning-worker` spielen beide Ergänzungen ein. Im Fall B
   spielt `learning-api` dabei 0023 ein.

   ```bash
   hoch learning-api && hoch learning-worker && hoch learning-mcp
   ```

6. `penecho` benutzt das Netz von `learning-mcp`. Nur wenn `dc ps -a penecho` einen Container zeigt:
   `hoch --force-recreate penecho`
7. `versionen` zeigt für `learning` in beiden Fällen `0023_sitzung_herkunft`.
8. Zuletzt der Lern-Agent (`claw/`) am PC. Im Fall A ändert sich an der Hülle nichts.

*Rückweg nach Punkt 1: keiner nötig. Nach Punkt 2: Die neue Hülle läuft auch mit dem alten Learning. Ab Punkt 3:
„Rückweg Learning“, auch wenn noch nichts gestartet wurde, denn der Name zeigt schon auf das neue Abbild.*

## Schritt 6: Nachtrag der Besuche (eigenes Ja)

Einmalig, für Personen, die vor dem Ausrollen geübt haben. Braucht den neuen Fork und das neue Learning.

Vorher nachsehen, ob Erinnerungen an sind: `dc exec -T learnhouse-api printenv LEARNHOUSE_NUDGES_ENABLED </dev/null`. Die
Compose-Datei reicht den Wert nicht weiter; ohne Ausgabe sind sie aus. Sind sie an, zuerst mit dem Betreiber klären: Erinnerungen an „angefangene Kurse“ könnten sonst an Personen gehen, die nur nachgetragen
wurden.

```bash
( umask 077; dc exec -T learning-api python -m spaces.learning.scripts.besuch_export </dev/null > besuche.jsonl )
dc exec -T learnhouse-api sh -c 'umask 077; cat > /tmp/besuche.jsonl' < besuche.jsonl
dc exec -T learnhouse-api /app/.venv/bin/python -m scripts.learning_besuch_nachtrag /tmp/besuche.jsonl </dev/null
```

Der letzte Befehl zeigt nur an, was er täte. Erst nach dem Ja des Betreibers zu dieser Anzeige noch einmal mit
`--schreiben`. Danach beide Dateien löschen, sie enthalten Kennungen von Personen:

```bash
dc exec -T learnhouse-api rm /tmp/besuche.jsonl </dev/null; rm besuche.jsonl
```

Was der Export liefert:

- je Person und Kurs eine Zeile mit dem Beginn der ersten Sitzung, auch wenn darin nichts beantwortet wurde. So zählt
  LearnHouse künftig auch: ab dem ersten „Üben“;
- Übung und eigene Prüfung, auf der Fläche, im Browser und im Player;
- keine Gruppen-Durchläufe. Wer nur in einer Gruppe geübt hat, fehlt also;
- auch Kennungen ohne Konto in LearnHouse, etwa die des Lern-Agenten. Der Export kennt die Konten nicht; der Nachtrag
  überspringt sie und nennt sie. Ebenso Personen „ohne Zugang“, die den Kurs heute nicht öffnen dürfen. In der Anzeige
  nachsehen.

*Rückweg: Vor `--schreiben` keiner nötig. Danach gibt es keinen Befehl dafür; die Einträge bleiben auch beim Rückweg des
Forks stehen. Darum zuerst die Anzeige prüfen.*

## Danach prüfen

1. **Anmelden geht**, einmal abmelden und neu anmelden. Scheitert es, zuerst
   `hoch --force-recreate learnhouse-web-loopback` wiederholen.
2. Mit einer Testperson, die nur in einem zweiten Anbieter Mitglied ist: Ein Kurs auf „Alle in VibeMind“ ist zu sehen,
   zu lesen und zu üben. Ein Kurs auf „Nur bestimmte Personen“ oder „Wie bisher“ ist unbekannt, auch seine Dateien.
3. Ohne Anmeldung ist keiner der beiden lesbar.
4. Eine Freigabe anzeigen, **ohne freizugeben**: Über dem Knopf steht „Sichtbar für: …“ und stimmt mit der Verwaltung
   überein.
5. Einmal „Üben“ drücken: Der Kurs steht unter „Lernen“ und in der Verwaltung unter „Besucht“, genau einmal.

Die alten Abbilder (ALT_API, ALT_WEB, `:vor-kursliste`) und die Sicherungen erst löschen, wenn der Betreiber sagt, dass
der Rückweg nicht mehr gebraucht wird. Bis dahin auch kein `docker image prune -a`.

## Rückweg

Learning und Fork gehen einzeln zurück. Soll beides zurück, zuerst Learning.

### Rückweg Learning

**Fall A** (A1 war schon ausgerollt). An der Datenbank ist nichts zurückzunehmen, **0023 bleibt**: Das vorige Abbild
kennt sie.

1. Den Lern-Agenten am PC auf den notierten Commit, falls er schon neu ist.
2. Anhalten, den alten Abbildern ihren Namen zurückgeben, nacheinander starten:

   ```bash
   dc stop learning-mcp learning-worker learning-api
   for d in learning-api learning-worker learning-mcp; do
     docker image tag "vibemind-learning-claw-$d:vor-kursliste" "vibemind-learning-claw-$d:latest"
   done
   hoch learning-api && hoch learning-worker && hoch learning-mcp
   ```

3. `penecho` wie in Schritt 5, Punkt 6, auch im Fall B.

**Fall B** (A1 kam im selben Zug). Das vorige Abbild kennt 0023 nicht und bräche beim Start ab. Darum:

- Zeigt `versionen` für `learning` noch `0022_werkstatt_code_regeln`, wurde 0023 nicht eingespielt: vorgehen wie im Fall
  A.
- Zeigt es `0023_sitzung_herkunft`: der Abschnitt „Rückweg“ der A1-Notiz, Punkte 1 bis 5, mit zwei Änderungen. Überall
  `:vor-kursliste` statt `:vor-a1`, und die dort verlangte Sicherung macht `sichern`. Die Reihenfolge dort ist wichtig:
  erst mit dem neuen Abbild auf 0022 zurück, dann den Namen zurückgeben. Zum Starten auch dort `hoch`. Für Punkt 6 der
  A1-Notiz gilt „Rückweg Fork“ hier. Danach `penecho` wie in Schritt 5, Punkt 6.

### Rückweg Fork

**Das alte Abbild allein reicht nicht:** Es kennt die neuen Ergänzungen nicht, und `scripts.runtime_schema` bricht beim
Start ab, bevor der Dienst läuft.

1. Anhalten und sichern:

   ```bash
   dc stop learnhouse-web-loopback learnhouse-web learnhouse-api
   sichern
   ```

2. Mit dem **neuen** Abbild die Ergänzungen zurücknehmen, auf den Stand davor. `learning.env` nennt dafür noch NEU_API:

   ```bash
   dc run --rm --no-deps -T --entrypoint /app/.venv/bin/python learnhouse-api -c "import os; from alembic import command; from scripts.runtime_schema import _alembic_config, _sync_url; command.downgrade(_alembic_config(_sync_url(os.environ['LEARNHOUSE_SQL_CONNECTION_STRING'])), 'bbfd7dc8ca72')" </dev/null
   versionen
   ```

   `learnhouse` muss jetzt `bbfd7dc8ca72` zeigen, sonst anhalten. Stand es schon vorher dort, weil die Ergänzung
   abgebrochen ist, ändert der Befehl nichts.
3. Erst jetzt in `learning.env` wieder ALT_API und ALT_WEB eintragen.
4. Starten:

   ```bash
   hoch learnhouse-api && hoch learnhouse-web && hoch --force-recreate learnhouse-web-loopback
   ```

5. Einmal anmelden.

Kurse gelten dann wieder nach der heutigen Regel, also höchstens so weit wie vorher. Die gewählten Sichtbarkeiten und
ihr Protokoll gehen verloren; sie stehen nur noch in der Sicherung. Beim nächsten Ausrollen stehen alle Kurse wieder auf
„Wie bisher“. Kein Kurs wird dadurch für mehr Personen sichtbar: Auch „Nur bestimmte Personen“ folgt der heutigen Regel.
Eingetragene Besuche und Kursleitungen bleiben, denn sie liegen in Tabellen, die es schon vorher gab. Kurse, die über „Nur
bestimmte Personen“ nicht mehr ohne Anmeldung lesbar sind, bleiben es auch.

Die neue Tabelle nicht stehen lassen und nur die Versionsnummer zurücksetzen, und sie auch nicht aus der Sicherung
holen: Der alte Fork beschränkt einen Kurs nicht mehr, wenn er an eine Kundengruppe gehängt wird. Stünde er noch auf
„Alle in VibeMind“, wäre er nach dem nächsten Ausrollen für alle lesbar.

## Verlauf 29.12.2026

Die Befehle der Schritte 1 bis 5 liefen wie beschrieben. LearnHouse war rund 40 Sekunden weg, Learning rund 35. Danach
stehen die Versionen auf `d7b3a95c2e18` und `0023_sitzung_herkunft`, keine Sitzung hat eine leere `herkunft`, und kein
Kurs hat eine Entscheidung („Wie bisher“). Alter und neuer Code wurden je Person und Kurs lesend verglichen: Der Zugriff ist
gleich. Die Kursliste zeigt jetzt nur noch Kurse, die die Person auch öffnen darf.

Beim Bauen gelernt:

- **Quellen mit Unix-Zeilenenden packen:** `git -c core.autocrlf=false -c core.eol=lf archive …`. Ein unter Windows
  gepacktes Startskript bricht sonst mit `exec ./docker-entrypoint.sh: no such file or directory` ab.
- **Learning mit den laufenden Bibliotheken bauen:** `requirements-runtime.txt` lässt neuere zu. `pip freeze` des laufenden
  Dienstes als `-c` mitgeben und danach vergleichen.
- **`next build` braucht mehr Speicher, als neben dem Stapel frei ist.** Er lief auf einem zweiten Rechner in derselben
  Bau-Umgebung (Abbild der Stufe `builder`), mit 2,8 GB Deckel in gut einer Minute. Nur das Ergebnis kam zurück.
- **Jedes neue Abbild vor dem Umstellen einmal starten**, ohne Verbindung zum Stapel, das alte zum Vergleich daneben.

## Noch nicht geprüft

- **Browser, angemeldet:** Kurse, Lernen, Verwaltung und die Freigabeseite, breit und schmal. Ohne Anmeldung ist die
  Anmeldeseite geprüft.
- **„Üben“** mit einer Person: Der Kurs steht danach unter „Lernen“ und in der Verwaltung unter „Besucht“, genau einmal.
- **Rückwege:** Auf einer Wegwerf-Datenbank gelaufen, am echten Stapel nicht.
