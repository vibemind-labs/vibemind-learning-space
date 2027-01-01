# Freigabe auf der Kursseite ausrollen

Stand 30.12.2026: **Schritte 1 bis 4 ausgerollt**, noch keine echte Freigabe über die Seite. Bauplan: `docs/plans/2026-12-30-kurs-bearbeiten-2c-freigeben.md`.

Reihenfolge: `learnhouse-api` → Learning → Lern-Agent am PC → `learnhouse-web`, **alles am selben Tag**. Die neue
`learnhouse-api` nimmt den Titel an; die alte lehnt eine Freigabe mit Titel ab, deshalb geht sie zuerst.

`dc`, `hoch` und `versionen` wie in `eine-kursliste-ausrollen.md`, Abschnitt „Aufruf“.

## Braucht je ein eigenes Ja des Betreibers

1. Hochladen und Zusammenführen.
2. Schritte 1 bis 4.
3. Die **erste echte Freigabe** über die Seite, an einem Probekurs.

## Was sich ändert

- **Kursseite:** Admins des Anbieters und Root sehen „Freigabe zeigen“: was sich seit der letzten Freigabe geändert hat, wer
  den Kurs sieht, und ein Klick gibt genau das frei. Die Kursleitung sieht den Knopf nicht.
- **Kurstitel:** Eine Freigabe schreibt ihn jetzt nach LearnHouse.
- **Seite am Rechner** (Link des Lern-Agenten): zeigt Titel, Fach und Reihenfolge, wenn sie sich ändern. Auch dort gelten beim
  Klick die neuen Prüfungen: Der Vergleich ist zehn Minuten gültig und muss noch zum Stand des Kurses passen.
- **Der Agent** im Gespräch kann nachsehen, was eine Freigabe ändern würde. Freigeben kann er nicht. Er verweist auf
  „Freigabe zeigen“, deshalb kommt `learnhouse-web` am selben Tag.

Keine Ergänzung der Datenbank, keine neuen Umgebungswerte, kein neuer Schlüssel.

**Learning und Lern-Agent gehören zusammen:** Ein neues Learning nie neben der alten Seite am Rechner stehen lassen, sie zeigt
Titel und Reihenfolge nicht. Schritte 1 bis 3 gehen deshalb in einem Zug.

## Vorher prüfen

1. **Offene Freigabe:** Sieht sich gerade jemand einen Vergleich an, auf der Seite am Rechner? Dann erst danach.
2. **Vorgeschalteter Webserver:** Er muss auf eine Antwort mindestens 150 s warten.

## Schritt 1: `learnhouse-api`

1. Alte Abbilder von `learnhouse-api` und `learnhouse-web` als `:vor-freigabe` festhalten. Ältere Rückweg-Abbilder bleiben.
2. Beide neu bauen, aus demselben Stand des Forks. Das von `learnhouse-api` einmal ohne Verbindung zum Stapel starten.
   `next build` geht auf dem Rechner mit dem Stapel nicht. Der Bau lädt zwei Schriften von Google und scheitert, wenn das
   Netz kurz hakt. `NEXT_FONT_GOOGLE_MOCKED_RESPONSES` nimmt sie aus einer Datei.
3. In `learning.env` nur `LEARNHOUSE_API_IMAGE` eintragen, dann `hoch learnhouse-api`.

## Schritt 2: Learning

Nicht während des Lernens.

1. Alte Abbilder von `learning-api`, `learning-worker` und `learning-mcp` als `:vor-freigabe` festhalten, wie in
   `eine-kursliste-ausrollen.md`, Schritt 5, Punkt 1. Den Commit des Lern-Agenten am PC notieren.
2. Neue Abbilder auf ihre drei Namen setzen, dann nacheinander:

   ```bash
   hoch learning-api && hoch learning-worker && hoch learning-mcp
   ```

3. Nur wenn `dc ps -a penecho` einen Container zeigt: `hoch --force-recreate penecho`
4. `versionen` zeigt dasselbe wie vorher.

## Schritt 3: Lern-Agent am PC

`claw/` auf denselben Stand, Dienst neu starten. `LEARNING_GESPRAECH` bleibt, wie es ist. Ohne vorab gesetztes
`LEARNING_CLAW_MCP_TOKEN` müssen beide Dienste zusammen neu starten.

## Schritt 4: `learnhouse-web`

1. In `learning.env` `LEARNHOUSE_WEB_IMAGE` eintragen. Die neue Oberfläche braucht die neue `learnhouse-api` (sie erwartet
   darin `weitere_gruppen`).
2. `hoch learnhouse-web && hoch --force-recreate learnhouse-web-loopback`. Ohne das Zweite kann sich niemand anmelden.
3. Kursseite öffnen: Als Admin steht „Freigabe zeigen“ unten im Aufbau, als Kursleitung ohne höhere Rolle fehlt es.
   **Nicht** „Jetzt freigeben“ klicken. Jedes Öffnen holt einen neuen Vergleich und verwirft den vorigen, auch den, den
   gerade jemand anderes ansieht.

## Die erste echte Freigabe (eigenes Ja)

1. **Probekurs:** Er muss zuerst nach LearnHouse, sonst hat die Freigabe kein Ziel. Dort muss ihn Learning anlegen: Ein von
   Hand in LearnHouse angelegter Kurs hat noch keinen Stand, für ihn meldet die Seite „Der Vergleich ist gerade nicht möglich.“
2. **Vor der ersten Freigabe jedes Kurses den Vergleich lesen.** Weicht der Titel in LearnHouse von dem der Werkstatt ab,
   steht er dort als Änderung, und die Freigabe überschreibt ihn.

## Im Betrieb

- **Keine Antwort:** Die Kursseite wartet 150 s, danach ist offen, ob es geklappt hat. Derselbe Klick darf wiederholt werden.
  Hat LearnHouse schon geschrieben, meldet er Erfolg und schreibt nichts doppelt. Wurde die Seite neu geladen, trägt der
  nächste Vergleich die Freigabe samt Übungen nach.
- **Freigabe-Eingang:** Nach einer nachgetragenen Freigabe bleibt ihr Eintrag dort bis zur nächsten Freigabe stehen.
- **LearnHouse lehnt ab:** Die Seite sagt das und dass nichts veröffentlicht wurde. Noch einmal drücken hilft dann nicht, die
  Ursache steht im Protokoll von `learnhouse-api`.
- **Übungen fehlen:** Der Kurs ist freigegeben, die Seite bietet an, die Übungen nachzuziehen.

## Rückweg

In umgekehrter Reihenfolge, ohne Datenverlust. Bereits geschriebene Titel bleiben in LearnHouse.

1. `learnhouse-web`: den alten Wert eintragen, `hoch learnhouse-web && hoch --force-recreate learnhouse-web-loopback`.
2. Lern-Agent auf den notierten Commit, Dienst neu starten, und im selben Zug `:vor-freigabe` wieder auf die drei Namen von
   Learning setzen und nacheinander starten wie in Schritt 2. Dazwischen nichts freigeben.
3. Erst danach `learnhouse-api`: den alten Wert eintragen, `hoch learnhouse-api`.

## Geprüft und nicht geprüft

Die Tests von Learning, API und Oberfläche laufen gegen nachgestellte Gegenseiten.

Am 30.12.2026 zusätzlich mit erfundenen Daten und SQLite in Chrome geprüft, Learning und LearnHouse echt verbunden: blockierter
Vergleich, erste und zweite Freigabe, nichts geändert, überholter Vergleich, verlorene Antwort mit zweitem Klick, Ansicht der
Kursleitung, drei Fensterbreiten. Der letzte Blick galt dem fertigen Stand, nur die Meldung für eine von LearnHouse abgelehnte
Freigabe kam danach und ist allein durch Tests belegt.

Nach dem Ausrollen im Betrieb: Der Vergleich ist für alle vier Kurse gerechnet, die in LearnHouse liegen, ohne ihn zu speichern
(PostgreSQL im Lesemodus, höchstens 2,4 s). Kein Titel wich ab.

**Nicht geprüft:** eine geschriebene Freigabe im Betrieb, die Kursseite mit Anmeldung, zwei wirklich gleichzeitige Klicks zweier
Personen, das Modell mit der neuen Anweisung.
