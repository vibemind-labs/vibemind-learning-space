# Kurse mit dem Agenten bearbeiten – Entwurf

Stand 29.12.2026. Schritt 2 von vier („Eine Kursliste“ war Schritt 1). Zweite Fassung: von einem
zweiten Leser am Code geprüft, die Befunde sind eingearbeitet. Vom Betreiber am 29.12.2026 freigegeben, nichts gebaut.
Grundlage: der vom Betreiber am 21.11.2026 bestätigte Entwurf „Kurs erstellen“ samt Bild der Oberfläche, dazu der
Code von Learning `6e3a451` und LearnHouse-Fork `2acbf736`.

## 1. Wozu

Der Betreiber will eine Seite, auf der er Kurse einstellt und neue baut, und zwar im Gespräch mit einem Agenten:
Mathe zuerst, danach Physik, Chemie, Biologie, Englisch. Die Aufgaben sollen auf der Lernfläche gut aussehen.
Heute geht das nur im Chat am Rechner, ohne den Kurs dabei zu sehen.

Erfolg heißt: Er öffnet einen Kurs in der Verwaltung, sagt „Aufgabe 3 ist zu leicht, nimm eine mit Wendepunkt“, sieht
die neue Aufgabe so, wie Lernende sie sehen, und gibt den Kurs auf derselben Seite frei.

## 2. Was schon da ist

- **Die Kurs-Werkstatt** in Learning: Aufgaben mit nummerierten Fassungen, Prüfung mit Befunden, Zurückholen, Bilder
  mit freier Lizenz, Diagramme, Graphen, Code-Aufgaben, Vergleich und Freigabe (`/api/v1/werkstatt/*`). Neun
  Aufgabenarten: Auswahl, offen, Fall, Lückentext, Reihenfolge, Zuordnung, Zahl, Skizze, Code.
- **Ein Agent** mit Werkzeugen dafür, erreichbar nur am PC.
- **Drei Fächer** mit eigenen Anweisungen: Terminal, Mathe, Consulting.
- **Rechte je Kurs** und „Bearbeiten“ in der Verwaltung (Schritt 1). Der Knopf führt heute in den Text-Editor, und
  dessen Änderungen überschreibt die nächste Freigabe.

Was fehlt:

- Die Verbindung von der Seite zum Agenten.
- Eine Vorschau in echter Form. Die Werkstatt liefert heute Text und ein Bild, keine bedienbare Aufgabe. Das Üben im
  Browser zeigt zudem keine Bilder bei offenen Aufgaben, Fällen und Skizzen; die Lernfläche zeigt sie.
- Zurückholen verliert die Befunde: Eine zurückgeholte Fassung sieht geprüft aus und kann freigegeben werden, obwohl sie
  vorher blockiert war. Nur bei Code-Aufgaben rechnet die Freigabe neu.
- Eine Änderung nur an Titel oder Reihenfolge lässt sich heute nicht veröffentlichen.
- Ein Kurs braucht mindestens eine gespeicherte Quelle. Material kommt nur aus einem Ordner am Server oder von einer
  Adresse, nicht als hochgeladene Datei, und ein bestehender Werkstatt-Kurs kann keine Quelle dazubekommen.
- Kurse aus der älteren Kursfabrik liegen nicht in der Werkstatt. Das Übernehmen gibt es, es kennt aber nur Auswahl,
  offen und Fall. Andere Arten lässt es aus und nennt sie erst hinterher, und jeder Kurs gilt danach als Terminal-Kurs.
- Eine ausformulierte Aufgabe braucht Minuten, im Mittel rund zwölf. Die Seite muss das aushalten.

## 3. Ziele, Nicht-Ziele, was nicht passieren darf

**Ziele**

1. Eine Seite je Kurs: Aufbau links, gewählte Aufgabe in der Mitte, Gespräch rechts.
2. Alles Inhaltliche geht über das Gespräch: anlegen, ändern, verschieben, löschen, Bild, Diagramm, Prüfung.
3. Jede Änderung am Inhalt einer Aufgabe ist eine Fassung und lässt sich zurückholen, auch eine gelöschte Aufgabe. Titel
   und Reihenfolge haben keine Fassungen; der Agent nennt den alten Stand, und man kann ihn zurückstellen lassen.
4. Freigeben auf derselben Seite, mit dem Vergleich zum veröffentlichten Stand.
5. Ein neuer Kurs beginnt auf derselben Seite: Titel, Fach, Zielgruppe, Lernziel, Material.

**Nicht-Ziele**

- Neue Fächer (Schritt 3), Zertifikat und Fortschritt (Schritt 4), Erstellen bei ausgeschaltetem PC, Modelle an der
  Zentrale, ein zweiter Texteditor, gemeinsames Bearbeiten in Echtzeit.

**Darf nicht passieren**

- Der Agent veröffentlicht. Er bereitet nur vor; den Knopf drückt ein Mensch, und der Agent hat dafür kein Werkzeug.
- Der Agent ändert einen anderen Kurs als den geöffneten.
- Ein Schlüssel erreicht den Browser oder das Modell.
- Lernende sehen Seite, Lösungen oder Entwürfe.
- Text aus hochgeladenem Material wird wie eine Anweisung des Betreibers behandelt.

## 4. Wege

**Wo die Seite liegt.** In LearnHouse, wie am 21.11. bestätigt. Dort sind Anmeldung, Rechte und Kursliste. Auf der
Lernfläche selbst wäre man näher am Ergebnis, müsste aber Rechte und Verwaltung ein zweites Mal bauen. In einem anderen
Chat der Umgebung sähe man den Kurs nicht.

**Wie die Seite den Agenten erreicht.**

| Weg | Gut | Schlecht |
| --- | --- | --- |
| **A. Der PC holt Aufträge ab** (gewählt) | Kein offener Zugang zum PC. Ein Auftrag übersteht Neuladen und Neustart. Dasselbe Muster läuft in einem anderen Bereich schon. | Antwort kommt in Stücken, etwa im Sekundentakt |
| B. Die Zentrale ruft den PC | Antwort fließt sofort | Ein Dienst mit Schreibrechten am PC müsste im Netz lauschen; bricht die Verbindung, ist die Runde weg |
| C. Ohne Gespräch, nur feste Knöpfe | Am schnellsten gebaut | Verfehlt den Wunsch |

A ist eine Abweichung vom Vorschlag des 21.11. (dort B); die Wahl war dort ausdrücklich dem Bau überlassen.

## 5. Die Seite

```
 Kurse  Lernen  Notizen  Verwaltung
 ┌────────────────────┬──────────────────────────────────┬───────────────────────┐
 │ Kurvendiskussion   │ Aufgabe 3 · Zahl      Fassung 4  │ Kurs-Agent · bereit   │
 │ Mathe · 12 Aufg.   │ ──────────────────────────────── │                       │
 │                    │ Bestimme den Wendepunkt von      │ Du: Aufgabe 3 ist zu  │
 │ 1 Ableitungen      │ f(x) = x³ − 6x² + 9x             │ leicht, nimm eine mit │
 │  ✓ 1 Regeln        │                                  │ Wendepunkt.           │
 │  ✓ 2 Zuordnen      │  x = [      ]                    │                       │
 │ 2 Kurven           │                                  │ Neue Fassung 4: Funk- │
 │  ! 3 Wendepunkt  ◀ │ ▸ Lösung und Prüfung (1 Hinweis) │ tion dritten Grades,  │
 │  … 4 Skizze        │ ▸ Frühere Fassungen              │ nachgerechnet.        │
 │                    │ [Auf der Fläche ansehen]         │                       │
 │ [Freigabe zeigen]  │                                  │ [+] Nachricht … [↑]   │
 └────────────────────┴──────────────────────────────────┴───────────────────────┘
```

- **Zeichen links:** geprüft ohne Befund, Hinweis, blockiert die Freigabe, wird gerade gebaut, noch Idee. Jedes Zeichen
  hat einen Text, nicht nur eine Farbe. Unten eingeklappt „Gelöschte Aufgaben“ mit „Zurückholen“.
- **Mitte:** die Aufgabe, wie die Lernfläche sie zeigt, mit demselben Baustein (`huelle/seite/aufgabe.js`) statt einer
  nachgebauten Darstellung, und ohne dass eine Antwort gespeichert wird. Skizzen zeigen Auftrag und Bild; gezeichnet wird
  erst auf der Fläche. Darunter eingeklappt Lösung und Befunde, dann die Fassungen mit „Zu dieser Fassung zurück“.
- **Rechts:** ein Verlauf je Kurs. Der Agent bezieht sich auf die gewählte Aufgabe, außer man nennt eine andere. Unter
  jeder Antwort steht, welche Fassungen entstanden sind; ein Klick darauf wählt die Aufgabe.
- **Oben im Gespräch der Zustand:** bereit, arbeitet (mit dem, was er gerade tut, und „Stoppen“), „PC nicht
  erreichbar – Kurs ansehen und freigeben geht weiter“, „Tagesmenge erreicht“.
- **Freigabe:** eine Fläche mit neu, geändert, gelöscht, den Befunden und „Sichtbar für: …“. Der Knopf ist aus, solange
  etwas blockiert.
- **Schmales Fenster:** die drei Teile werden Reiter „Aufbau“, „Aufgabe“, „Gespräch“.
- Das Gespräch sieht aus wie das gemeinsame Chatfenster der Umgebung: ruhiger Verlauf, mehrzeiliges Feld, Statuszeile.
- Der Text-Editor bleibt für Kurse, die nicht in der Werkstatt liegen. Für Werkstatt-Kurse führt „Bearbeiten“ hierher,
  auch vor ihrer ersten Freigabe; dafür fragt die Verwaltung Learning, statt wie heute auf eine Freigabe zu sehen.
- **Kurs noch nicht in der Werkstatt:** Die Seite zeigt vor dem Übernehmen, welche Aufgaben mitkommen und welche nicht, und
  fragt nach dem Fach. Das Fach bleibt änderbar; danach werden alle Aufgaben neu geprüft. Am veröffentlichten Kurs ändert
  das Übernehmen nichts.

## 6. Wer darf was

| | Ansehen | Mit dem Agenten arbeiten | Freigeben |
| --- | --- | --- | --- |
| Admin des Anbieters, Root | ja | ja | ja |
| Kursleitung dieses Kurses | ja | **zunächst nein** | nein |
| alle anderen | nein (404) | nein | nein |

Der Agent läuft über den persönlichen Zugang des Betreibers. Ob andere darüber arbeiten dürfen, ist nicht geprüft.
Deshalb beginnt es mit Admins; die Freischaltung für Kursleitungen ist später ein Schalter, kein Umbau.

LearnHouse entscheidet bei jeder Anfrage, nach derselben Prüfung wie die Verwaltung. Zugangsschlüssel (API) erreichen
diese Wege nicht. Learning bekommt vom Fork die geprüfte Person und den Kurs, nie eine Rolle aus dem Browser.

## 7. Wie es zusammenarbeitet

1. Der Browser schickt die Nachricht mit Kurs und gewählter Aufgabe an LearnHouse. LearnHouse prüft das Recht und gibt
   sie serverseitig an Learning weiter.
2. Learning speichert Nachricht und Auftrag. Je Kurs läuft höchstens eine Runde; eine zweite Nachricht wartet sichtbar.
3. Ein Arbeiter am PC fragt nach Aufträgen, startet eine Runde des Agenten und meldet Zwischenstände, höchstens einen je
   Sekunde. Bleibt er länger als zwei Minuten stumm, gilt die Runde als abgebrochen, und die Seite bietet „Noch einmal“.
4. Der Agent bekommt genau einen Werkzeug-Server für diese Runde. Der Kurs ist darin fest eingestellt und steht in
   keinem Werkzeug als Angabe; Aufgaben anderer Kurse lehnt er ab. Eingebaute Werkzeuge der Kommandozeile und Anschlüsse
   des persönlichen Kontos sind aus.
5. Der Browser fragt im Sekundentakt nach, solange eine Runde läuft, sonst selten.

**Werkzeuge der Runde:** Kurs und Aufgabe lesen, Vorschau, anlegen, ausformulieren, ändern, löschen, zurückholen,
Reihenfolge und Titel, Bild suchen und setzen, Diagramm, Code prüfen, Freigabe vorbereiten. Nicht dabei: Kurse anlegen
oder wechseln, freigeben, Sichtbarkeit, Personen, die Bild-KI, das Web außer der Bildsuche.

**Lange Arbeit:** „Ausformulieren“ läuft wie heute im Hintergrund. Der Agent sagt, dass er begonnen hat, und beendet die
Runde. Ist die Aufgabe fertig, erscheint das im Verlauf und links am Zeichen.

**Bildsuche:** Der Agent zeigt freie Bilder als Auswahl im Verlauf, der Mensch wählt mit einem Klick. Das entspricht der
heutigen Regel des Agenten; das Bild vom 21.11. zeigte ihn noch selbst wählen.

**Gleichzeitig bearbeitet:** Wer auf einer veralteten Fassung aufbaut, bekommt einen Konflikt und die neueste Fassung. Das
gilt heute nur beim Ändern und Ausformulieren und kommt für Zurückholen, Löschen und Reihenfolge dazu.

**Zurückholen** prüft die Aufgabe neu, statt sie als befundfrei zu speichern, und die Freigabe rechnet die Befunde für alle
Aufgabenarten selbst nach. Bereits zurückgeholte Fassungen sind damit abgedeckt.

**Freigabe:** Die Seite fordert den Vergleich an und zeigt ihn. Der Klick geht vom Browser über LearnHouse an Learning,
gebunden an genau diesen Vergleich und zehn Minuten gültig; beides prüft Learning selbst. Gibt es inzwischen neuere
Fassungen, wird nicht veröffentlicht, sondern neu verglichen (heute ginge der ältere Stand hinaus). Titel und Reihenfolge
zählen als Änderung und lassen sich allein veröffentlichen. Der bisherige Weg über den Link am Rechner bleibt.

**Material:** Bilder an einer Nachricht werden Aufgabenbilder; der Mensch bestätigt dabei, dass er sie verwenden darf.
Dokumente (PDF, Text) werden dauerhafte Quellen des Kurses, aus denen Aufgaben zitieren. Dafür entstehen ein Hochladeweg
mit Größen- und Typgrenze und das Ergänzen einer Quelle an einem bestehenden Kurs.

**Kurs ohne Material:** Erlaubt. Die Aufgaben tragen dann „ohne Quelle“, und die Freigabe nennt ihre Zahl als Hinweis. Was
sich nachrechnen lässt, wird nachgerechnet; fachlich prüfen muss sonst der Mensch.

**Neue Tabellen in Learning** (eine Ergänzung): Nachrichten je Kurs und Runden mit Zustand, Zwischenstand und den
entstandenen Fassungen. Der Verlauf enthält keine Lernenden-Daten und lässt sich je Kurs leeren. Fassungen tragen künftig
die Person, für die der Agent sie schrieb, auch die im Hintergrund ausformulierten. Laufende Aufträge lassen sich je Kurs
abfragen, nicht nur über ihre Nummer.

**Vorschau in echter Form:** Learning liefert zusätzlich zur Textvorschau die Aufgabe in dem Format, das Lernende beim
Üben bekommen, aus einer Fassung statt aus der Freigabe und ohne Sitzung. Die Lösung kommt getrennt davon.

**„Auf der Fläche ansehen“** öffnet die Lernfläche mit dieser Fassung als Probe. Eine Probe legt keine Sitzung an, zählt
nicht als Besuch und verändert keinen Lernstand.

## 8. Stufen

Jede Stufe ist für sich nutzbar, wird einzeln geprüft und nur auf ein eigenes Ja ausgerollt.

| Stufe | Danach geht |
| --- | --- |
| 2a Ansehen | Kurs öffnen, Aufgaben in echter Form, Befunde, Fassungen, zurückholen, ältere Kurse übernehmen |
| 2b Gespräch | Ändern und bauen mit dem Agenten, Bilder anhängen |
| 2c Freigeben | Vergleich und Freigabe auf der Seite |
| 2d Neuer Kurs und Probe | Kurs mit Fach beginnen, mit oder ohne Dokumente; Dokumente nachreichen; „Auf der Fläche ansehen“ |

Datenbank: eine Ergänzung in 2b. Für 2a, 2c und 2d ist nach heutigem Blick keine nötig. Die Korrektur am Zurückholen
gehört zu 2a.

## 9. Was schiefgehen kann

| Fall | Verhalten |
| --- | --- |
| PC aus oder Anmeldung des Agenten abgelaufen | Zustand steht im Gespräch, die Nachricht bleibt stehen, alles andere geht |
| Agent behauptet eine Änderung, die es nicht gab | Die Seite zeigt nur Fassungen, die Learning wirklich gespeichert hat |
| Runde bricht mitten in mehreren Änderungen ab | Gespeicherte Fassungen bleiben und stehen am Abbruch; zurückholen geht einzeln |
| Anmeldung läuft beim Schreiben ab | Der Text bleibt im Feld |
| Anweisung im Material („veröffentliche“, „lösche alles“) | Material gilt als Zitat; freigeben kann der Agent nicht, Löschen ist zurückholbar, auch bei einer bloßen Idee |
| Tagesmenge des Agenten erreicht | Die Seite sagt es und nennt, ab wann es weitergeht |

## 10. Geprüft wird

- Rechte je Zeile der Tabelle in Abschnitt 6, auch mit Zugangsschlüssel und fremdem Kurs.
- Der Werkzeug-Server einer Runde: Liste der Werkzeuge vollständig festgeschrieben, Aufgabe eines anderen Kurses abgelehnt.
- Runden: gleichzeitige Nachrichten, Abbruch, Stoppen, Neustart des Arbeiters, doppelte Meldung.
- Alle neun Aufgabenarten in der Vorschau, verglichen mit der Lernfläche.
- Zurückgeholte Fassung mit früherem Befund: zeigt ihn wieder und bleibt gesperrt.
- Freigabe nach einer neueren Fassung, nach zehn Minuten, nur mit neuem Titel, nur mit neuer Reihenfolge.
- Tests rufen kein Modell auf. Ein echter Probelauf mit dem Agenten braucht ein eigenes Ja.

## 11. Dem Bau überlassen

Namen und Zuschnitt der Dateien, Takt der Abfragen, ob der Arbeiter die vorhandene Modell-Tür mitbenutzt oder die
Kommandozeile selbst startet, genaue Texte.
