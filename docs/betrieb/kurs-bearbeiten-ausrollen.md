# Kursseite „Ansehen“ ausrollen

Stand 29.12.2026: **ausgerollt** (Learning und Fork, siehe „Verlauf“ am Ende). Reihenfolge: erst
Learning, dann der Fork. Learning darf allein gehen: Die neuen Wege sind rein zusätzlich, der heutige Fork ruft sie nicht
auf. Bauplan: `docs/plans/2026-12-29-kurs-bearbeiten-2a-ansehen.md`.

`dc`, `hoch` und `sichern` wie in `eine-kursliste-ausrollen.md`, Abschnitt „Aufruf“.

## Braucht je ein eigenes Ja des Betreibers

1. Hochladen und Zusammenführen.
2. Der lesende Blick auf den Bestand (Schritt 1).
3. Das Ausrollen von Learning, später das des Forks.

## Was sich ändert, auch ohne die neue Seite

- **Die Freigabe ist strenger.** Vor jeder Freigabe wird jede Aufgabe neu geprüft, nicht mehr nur der gespeicherte Befund
  gelesen. Aufgaben, die bisher durchgingen, können deshalb sperren, ebenso Aufgaben, deren Quellen gerade nicht lesbar
  sind. Was schon online ist, bleibt online.
- **Vorher vorbereitete Freigaben** werden beim Freigeben nachgerechnet. Wechselt danach das Fach, muss neu vorbereitet
  werden.
- **„Ließ sich gerade nicht nachrechnen“** ist kein Fehler der Aufgabe: Der Rechner war ausgelastet. Noch einmal
  versuchen. Bleibt es dabei, die Rechnung vereinfachen.
- **Auf der Lernfläche** steht bei Lückentexten ohne gezeichnetes Fenster der Satz mit der Lücke, bei Zahl-Aufgaben die
  Beschriftung („x =“). Schon beschriebene Flächen behalten ihren alten Text.
- **Beim Übernehmen** kommen auch veröffentlichte Aufgaben und Lektionen mit, die in der Kapitelliste fehlten.

Keine Ergänzung der Datenbank, keine neuen Umgebungswerte.

## Vorher prüfen

1. **PostgreSQL: gelaufen am 29.12.2026, grün**, an einer leeren Wegwerf-Datenbank (Version 16): Aufbau, Kursstand, vier
   gleichzeitige Klicks auf „Zurückholen“ (eine neue Fassung, dreimal Konflikt), Fachwechsel und
   `scripts/werkstatt_befunde.py`; ein Schreibversuch mit dessen Verbindung wurde abgelehnt. Ändert sich danach noch Code an
   Speicher oder Skript, wiederholen, nie an einer Datenbank, die jemand benutzt.
2. **Öffentlicher Zugang.** Er lässt bisher nur `/lernsequenz…` und `/zeichnen…` durch. Ob seine Regel auch
   `/lernsequenz-ansicht/…` und `/lernsequenz-ansicht-dateien/…` einschließt, ist nicht nachgesehen. Nach Schritt 2 von
   außen aufrufen: `/lernsequenz-ansicht/x` zeigt „Diese Vorschau ist abgelaufen …“, `/api/v1/kursseite/bestand` darf
   **nicht** ankommen. Ändern muss die Regel der Betreiber.
3. **Arbeitsspeicher** am Rechner mit dem Stapel. Bis zu vier Rechenprozesse laufen zugleich in `learning-api`, dazu eigene
   in `learning-worker`, jeder mit höchstens 1 GB.

## Schritt 1: Bestand ansehen (nur lesend, eigenes Ja)

Neue Abbilder erst unter **eigenem Namen** laden, damit der laufende Stand seinen behält (NEU_LEARNING_API). Dann:

```bash
docker run --rm --network "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$(dc ps -q learning-api)")" \
  --env-file <(dc exec -T learning-api printenv LEARNING_DATABASE_URL </dev/null | sed 's/^/LEARNING_DATABASE_URL=/') \
  NEU_LEARNING_API python -m spaces.learning.scripts.werkstatt_befunde \
  --database-url-env LEARNING_DATABASE_URL
```

Die Adresse der Datenbank erscheint dabei nicht. Das Skript liest nur, das erzwingt die Datenbank, und nennt weder Titel
noch Texte. Bei vielen Rechenaufgaben dauert es Minuten.

Die Liste zeigt je Kurs die Aufgaben, die eine nächste Freigabe sperren würden. **Dem Betreiber zeigen, bevor es
weitergeht.** Nicht darin: Kursregeln, die erst beim Vorbereiten einer Freigabe geprüft werden.

*Rückweg: keiner nötig, es wurde nichts geändert.*

## Schritt 2: Learning

Nicht während des Lernens. Alles in einem Zug, denn Learning, Hülle und Lern-Agent gehören zusammen.

1. Alte Abbilder von `learning-api`, `learning-worker` und `learning-mcp` als `:vor-kursseite` festhalten, wie dort in
   Schritt 5, Punkt 1. `:vor-kursliste` bleibt.
2. Neue Abbilder auf ihre drei Namen setzen, dann nacheinander:

   ```bash
   hoch learning-api && hoch learning-worker && hoch learning-mcp
   ```

3. Nur wenn `dc ps -a penecho` einen Container zeigt: `hoch --force-recreate penecho`
4. **Hülle am PC:** Dateien tauschen und sofort neu starten. Dazwischen lädt die neue `huelle.js` ein `karte.js`, das der
   alte Prozess nicht kennt, und die Seite bleibt leer.
5. **Lern-Agent (`claw/`) am PC** im selben Zug. Der alte wartet beim Zurückholen nur 30 Sekunden.

*Rückweg (ist der Fork schon ausgerollt, zuerst ihn zurücknehmen, sonst führt „Bearbeiten“ auf eine Seite, die nur „nicht
erreichbar“ sagt): `:vor-kursseite` wieder auf die drei Namen setzen und nacheinander starten, Hülle und Lern-Agent auf den
vorigen Commit. An der Datenbank ist nichts zurückzunehmen.*

## Danach prüfen

1. „Üben“ in einem Kurs: Aufgabe, Kärtchen und Formeln erscheinen, ein Lückentext zeigt seinen Satz.
2. Eine Freigabe vorbereiten, **ohne freizugeben**: Die Befunde passen zur Liste aus Schritt 1.
3. Der öffentliche Zugang wie unter „Vorher prüfen“, Punkt 2.
4. Ein Lückentext ohne gezeichnetes Fenster mit mehreren `$` (`$summe = $a+$b; {{c}}`): Stehen auf der Fläche alle `$` da?
   Am echten Brett ist das nicht geprüft.

## Schritt 3: Fork

Der Fork-Teil baut auf `d4260d52` auf. Keine Ergänzung der Datenbank, keine neuen Umgebungswerte. Erst nach Schritt 2, und erst, wenn der
öffentliche Zugang die Vorschau durchlässt.

1. **Rahmen erlaubt?** Die Vorschau erscheint nur, wenn Learning die Adresse von LearnHouse als einbettende Seite kennt:

   ```bash
   dc exec -T learning-api printenv LEARNING_EMBED_ANCESTORS LEARNING_PUBLIC_API_URL </dev/null
   ```

   In der ersten Zeile muss jede Adresse stehen, unter der LearnHouse geöffnet wird, auch die in der VibeMind-App. Die
   zweite ist die Adresse, von der der Browser die Vorschau lädt; er muss sie erreichen. Passt die erste nicht, bleibt nur
   die Vorschau leer. Ist die zweite leer, öffnet sich **keine Aufgabe**: „nicht erreichbar“, auch ohne Lösung und Fassungen.
2. Alte Abbilder von `learnhouse-api` und `learnhouse-web` als `:vor-kursseite` festhalten. Ältere Rückweg-Abbilder bleiben.
3. Neue Abbilder bauen und in `learning.env` eintragen: `LEARNHOUSE_API_IMAGE` und `LEARNHOUSE_WEB_IMAGE`, sonst nichts.
4. `hoch learnhouse-api`, **danach** `hoch learnhouse-web`. Die neue Oberfläche verlangt Angaben in der Kursliste, die
   erst die neue API liefert; umgekehrt stört es nicht.

*Rückweg: die zwei alten Werte wieder eintragen, erst `learnhouse-web`, dann `learnhouse-api`. An der Datenbank ist nichts
zurückzunehmen; übernommene Kurse und zurückgeholte Fassungen liegen in Learning und bleiben.*

### Was sich für die Leute ändert

- „Bearbeiten“ führt in der Verwaltung bei Kursen aus der Werkstatt auf die neue Seite, bei anderen wie bisher in den
  Text-Editor. Der Editor bleibt über die Kursverwaltung von LearnHouse erreichbar.
- Wer einen Kurs nur leitet, sieht dort „Aufgaben ansehen“: lesen, nichts ändern. Kurse der Demo lassen sich nur ansehen.
- Antwortet Learning nicht, steht auf der Seite „nicht erreichbar“, und „Bearbeiten“ führt für freigegebene Kurse dorthin
  statt in den Editor. Hängt Learning, brauchen die Kursliste und jede Änderung darin bis zu drei Sekunden länger.

### Danach prüfen, mit Anmeldung

1. Einen Kurs aus der Werkstatt öffnen: Aufbau links, rechts die Aufgabe **mit Inhalt im Kasten**. Einmal im Browser,
   einmal in der VibeMind-App, einmal von außen.
2. Eine ältere Fassung öffnen und wieder „Aktuelle zeigen“. Nichts zurückholen, solange es nicht gewollt ist.
3. Als Kursleitung ohne höhere Rolle: keine Knöpfe zum Ändern.

### Geprüft und nicht geprüft

Mit erfundenen Daten in Chrome und Edge (Version 159), breit und schmal: alle Aufgabenarten, Zurück-Taste, Zurückholen
mit Konflikt zwischen zwei Fenstern, Fachwechsel, Übernehmen, die Rechte von drei Personen. **Nicht geprüft:** die VibeMind-App selbst, Firefox, Safari, eine echte
Vorlesehilfe, der öffentliche Zugang. Manche eingebauten Browser führen abgeschottete Rahmen nicht aus; dort bleibt die
Vorschau leer.

### Merken für neue Fächer

Einen Kurs mit einem Fach, das der Fork nicht kennt, zeigt die Seite als „nicht erreichbar“. Bei neuen Fächern geht deshalb
**erst der Fork**, dann Learning.

## Verlauf 29.12.2026

Bestand angesehen, dann Learning, Hülle und Lern-Agent, die API und zuletzt die Oberfläche umgestellt. Learning war 45
Sekunden im Umbau, die API 14, die Oberfläche 18. Die Versionen der Datenbank und die Zahl der Einträge sind gleich
geblieben. Rückweg: Abbilder `:vor-kursseite`, `learning.env.vor-kursseite-*` und `vor-kursseite-*.dump`.

Geprüft am Betrieb, nur lesend: Alle Aufgaben mit Inhalt zeigen ihre Vorschau, in Chrome in einem abgeschotteten Rahmen
auf der Seite von LearnHouse. Die Seite mit Anmeldung hat der Betreiber angesehen und abgenommen. **Nicht geprüft:** eine
vorbereitete Freigabe, „Üben“.

- **`next build` geht auf dem Rechner mit dem Stapel nicht**, auch nicht mit 1,7 GB Deckel: Der Auslagerungsspeicher ist
  dort voll. Auf dem zweiten Rechner lief er mit demselben Deckel in 100 Sekunden.
- **Learning braucht zum Nachsehen kein neues Abbild:** Sind die Bibliotheken gleich, genügt das laufende Abbild mit dem
  neuen Quellbaum, nur lesend eingehängt.
- Zum Probestart der Oberfläche ohne Netz `/api/health` abfragen. `/login` wartet auf die API.
