# Eine Kursliste, Kursleitung je Kurs, Lernen je Person – Entwurf

Stand 29.12.2026. Schritt 1 von vier, gebaut und nicht ausgerollt. Abschnitt 2 beschreibt den Stand davor. Grundlage: Code gelesen an Learning
`8a829e7` und LearnHouse-Fork `76b404f1`/`3f48636d`; das laufende System wurde nicht angesehen. Zweite Fassung:
von einem zweiten Leser am Code geprüft, die Befunde sind eingearbeitet.

## 1. Anlass und Ziel

Der Betreiber hat zwei Kurslisten vor sich, „Lernen“ und „Kurse“, und sie zeigen nicht dieselben Kurse.
Er will:

1. **eine Liste** aller Kurse,
2. jeder Kurs, der hier entsteht, ist **für alle in dieser VibeMind-Umgebung sichtbar**; einzelne Kurse
   (etwa für Kunden) dürfen beschränkt bleiben,
3. in der **Verwaltung** steht je Person und Organisation, welche Kurse sie **leitet** und welche sie
   **besucht**,
4. **„Lernen“ gehört der lernenden Person**: ihre Kurse, ihr Stand und später dort die Zertifikatsprüfung.

Erfolg heißt: Eine Person findet jeden Kurs an genau einer Stelle, versteht den Unterschied zwischen
„Kurse“ (alles, was es gibt) und „Lernen“ (was ich mache), und die Verwaltung beantwortet für jede
Person „was leitet sie, was besucht sie“ ohne Nachfragen.

### Die vier Schritte des ganzen Vorhabens

| Schritt | Inhalt |
| --- | --- |
| **1 (dieser Entwurf)** | Eine Kursliste, Sichtbarkeit, Kursleitung je Kurs, besuchte Kurse, ein Menü |
| 2 | Seite zum Bearbeiten der Kurse mit dem Agenten (bestätigter Entwurf „Kurs erstellen“ vom 21.11.2026) |
| 3 | Neue Fächer in der Kurs-Werkstatt: Physik, dann Chemie, Biologie, Englisch |
| 4 | Fortschritt von der Fläche nach LearnHouse und Zertifikatsprüfung |

Schritt 3 liegt fast nur in Learning, Schritt 1 fast nur im Fork. Beide können nebeneinander laufen.

## 2. Bestand

- **Zwei Listen, zwei Regeln.** `/learning` nimmt `kurse_der_person` (veröffentlichte Kurse aller Anbieter
  der Person, dazu ihre Lerngruppen; seit Stufe A1 zusätzlich nur, was sie öffnen darf). `/courses` nimmt
  `get_courses_orgslug` (nur der geöffnete Anbieter; öffentlich, ohne Gruppe, eigene Gruppe oder Autor).
  Eigene unveröffentlichte Kurse erscheinen nur in `/courses`, Kurse anderer Anbieter nur in `/learning`.
- **Eine Lerngruppe versteckt den Kurs.** `gruppe_anlegen` hängt eine `UserGroupResource` an den Kurs. Ab da
  sehen ihn nur noch Gruppenmitglieder, Autoren und Admins. Wer nur gemeinsam üben will, nimmt den Kurs
  damit unabsichtlich allen anderen weg.
- **„Öffentlich“ ist das falsche Mittel.** `course.public = true` öffnet einen Kurs auch für nicht
  angemeldete Besucher. Ohne das gilt „alle Mitglieder des Anbieters, dem der Kurs gehört“. Eine Stufe
  „alle Angemeldeten dieser Umgebung“ gibt es nicht.
- **Kursleitung gilt für den ganzen Anbieter.** Die Rolle steht an der Mitgliedschaft (`role_id` 2 und 3).
  Daneben führt LearnHouse je Kurs Beteiligte (`ResourceAuthor`: Ersteller, Mitwirkende, Betreuende); die
  Lern-Verwaltung nutzt das nicht. Wer dort aktiv eingetragen ist, darf den Kurs bearbeiten.
- **Kursbeteiligte** hängen am Kurs, nicht an der Mitgliedschaft im Anbieter.
- **Rolle „Kursleiter“ (`role_id` 3)** darf Gruppen, Links und Personen des Anbieters verwalten, aber nur eigene Kurse
  bearbeiten.
- **Dateien** (Bilder, PDF, Ton, Video, Kursdateien) richten sich nach dem Anbieter, nicht nach dem Kurs. Personen anderer
  Anbieter bekämen den Kurs ohne seine Dateien.
- **Besuch.** LearnHouse führt je Person und Kurs einen Durchlauf (`TrailRun`). Er entsteht nur beim Lernen
  auf der Kursseite. Der Weg auf die Fläche (`/uebergabe`) legt keinen an. Das Beginnen scheitert, wenn die Person im
  Anbieter des Kurses noch keine Lernspur (`Trail`) hat, und zwei gleichzeitige Klicks können zwei anlegen.
- **Zwei Menüs.** Die linke Leiste (`SpaceRail`) wiederholt die obere; „Fortschritt“ darin hat keine
  Funktion. „Verwaltung“ gibt es nur links.
- **Kunden.** Ein Kunde ist eine Nutzergruppe, seine Kurse sind privat und daran gehängt (`kunden.py`).

## 3. Ziele, Nicht-Ziele, Anti-Ziele

**Ziele**
- Eine Funktion entscheidet für Liste, Kursseite, Übergabe und Hülle gleich.
- Sichtbarkeit ist eine bewusste Einstellung am Kurs und keine Nebenwirkung einer Gruppe.
- Die Verwaltung zeigt und ändert Kursleitung je Kurs und zeigt besuchte Kurse.
- Ein Menü.

**Nicht-Ziele**
- Bearbeiten-Seite mit KI, neue Fächer, Zertifikat, Fortschritt in Prozent (Schritte 2 bis 4).
- Zugang ohne Anmeldung und Öffnung ins Internet.
- Eigene Lernbereiche je Marke (Entwurf vom 27.12.2026, Teil M). Abschnitt 7 sagt, was sich dort ändert.

**Anti-Ziele**
- Ein heute privater Kurs wird durch das Ausrollen für andere sichtbar.
- Eine dritte Stelle, die eigene Regeln für Kurslisten hat.
- Jemand verliert durch das Ausrollen unbemerkt Rechte (die eine gewollte Ausnahme steht in 5.4).

## 4. Ansätze

| Ansatz | Was es heißt | Urteil |
| --- | --- | --- |
| **A: Eigene Sichtbarkeit je Kurs** | Eine kleine Zusatztabelle sagt je Kurs „alle“ oder „beschränkt“. Die gemeinsame Zugriffsprüfung liest sie, beide Seiten nutzen eine Liste. | **Gewählt.** Trennt Gruppe und Sichtbarkeit, lässt den Bestand unverändert, ein Rückweg ist einfach. |
| B: `public` verwenden | Kurse für alle werden auf „öffentlich“ gestellt. | Verworfen. Damit wären sie auch ohne Anmeldung lesbar. |
| C: Jeden Kurs jeder Organisation zuordnen | Kurse werden je Organisation verknüpft oder kopiert. | Verworfen. Jeder neue Kurs und jede neue Organisation brauchen Pflege, Kopien laufen auseinander. |
| D: Nur die Oberfläche zusammenlegen | Beide Abfragen werden im Browser gemischt. | Verworfen. Liste und Zugriff widersprechen sich weiter; eine Lerngruppe versteckt den Kurs weiter. |

Der Betreiber hat Ziel und Ausnahme entschieden, nicht die Technik; die Wahl von A ist die Festlegung dieses
Entwurfs.

## 5. Entwurf

### 5.1 Sichtbarkeit am Kurs

- Zwei Werte: **„Alle in VibeMind“** und **„Nur bestimmte Personen“**.
- „Alle in VibeMind“: jede angemeldete Person, die in mindestens einem Anbieter dieser Installation Mitglied
  ist, gleich in welchem. Der Kurs muss veröffentlicht sein. Ohne Anmeldung nie.
- „Nur bestimmte Personen“: genau die heutige Regel (Gruppen am Kurs, Beteiligte, Admins; ohne Gruppe alle
  Mitglieder des Anbieters).
- **Kein Eintrag bedeutet: heutige Regel.** Bestehende Kurse behalten beim Ausrollen ihre Sichtbarkeit. In
  der Verwaltung steht dann „Wie bisher“, bis jemand wählt.
- **Neue Kurse** bekommen beim Anlegen „Alle in VibeMind“, gleich ob über den Agenten, die Kursfabrik oder den
  LearnHouse-Knopf. Schon beim Anlegen lässt sich „Nur bestimmte Personen“ wählen. Sichtbar werden sie erst mit der
  Veröffentlichung; die Freigabe durch einen Menschen bleibt, wie sie ist, und die Freigabeseite zeigt dabei
  „Sichtbar für: …“.
- Eine **Kopie** eines Kurses erbt die Sichtbarkeit des Originals samt Beschränkung. **Importierte** Kurse stehen auf
  „Wie bisher“.
- „Alle in VibeMind“ schließt **Kunden mit Konto** ein. Das folgt aus dem Wunsch des Betreibers; ein Kurs, den Kunden
  nicht sehen sollen, braucht „Nur bestimmte Personen“.
- Wird ein Kurs einer **Kundengruppe** oder über die Zugriffs-Einstellung von LearnHouse irgendeiner Gruppe zugeordnet,
  wird er im selben Speicherschritt „Nur bestimmte Personen“, bevor die Gruppe hängt. Nur die Lerngruppe der
  Verwaltung beschränkt nicht. Einen Kurs mit Kundengruppe auf „Alle“ zu stellen, verlangt eine Rückfrage mit dem
  Namen der Gruppe.
- Eine **Lerngruppe** ändert die Sichtbarkeit nicht mehr, wenn der Kurs auf „Alle“ steht. Bei „Nur bestimmte
  Personen“ und „Wie bisher“ wirkt sie wie heute.
- Die Prüfung sitzt in der gemeinsamen Zugriffsprüfung (`resource_access`), nur für Kurse und nur beim
  Lesen. Kapitel und Lektionen erben sie über ihren Kurs. **Alle Dateiwege** (Kursdateien, Bild, PDF, Ton, Video) nutzen
  dieselbe Prüfung statt der bloßen Mitgliedschaft; `course.public` wird dafür nicht angefasst.
- Zwei-Faktor- und Anmelderegeln des Anbieters, dem der Kurs gehört, gelten weiter wie heute vor jeder
  Leseprüfung.
- Ändern dürfen: Root, Admins des Anbieters und die Leitung dieses Kurses. Die Rolle „Kursleiter“ allein genügt nicht,
  weil sie sonst einen Kurs öffnen könnte, den sie selbst nicht sehen darf. Jede Änderung kommt in ein eigenes
  Protokoll (`learning_kurs_protokoll`).
- **Ohne Anmeldung lesbar** ist etwas Eigenes (`course.public`). Die Verwaltung zeigt es am Kurs an. Wer ausdrücklich
  „Nur bestimmte Personen“ speichert, beendet es im selben Schritt nach einer Rückfrage; „Alle in VibeMind“ ändert es
  nicht. Neue Kurse sind nicht mehr ohne Anmeldung lesbar.

### 5.2 Eine Liste, zwei Seiten

Eine Funktion im Fork, die Erweiterung von `kurse_der_person`, liefert je Kurs: Titel, Bild, Anbieter,
Sichtbarkeit, „leitet“, „besucht“, Gruppen, „hat Übungen“. Kandidaten sind die Kurse der eigenen Anbieter und
alle mit „Alle in VibeMind“; gezeigt wird nur, was die Zugriffsprüfung erlaubt. Übersicht, Übergabe und die
Hüllen-Route hängen schon an dieser Funktion und ziehen damit nach; sie nehmen daraus nur Kurse mit Learning-Kennung.
Damit Angemeldete nie weniger sehen als Abgemeldete, ergänzen „Kurse“ und Startseite die veröffentlichten Kurse aus der
bisherigen Liste des geöffneten Anbieters, nur mit „Lesen“.

**Seite „Kurse“ (`/courses`)**: alles, was es gibt.

```
Kurse                                          [ Suchen …            ]
+---------------------------+  +---------------------------+
| Kurvendiskussion          |  | PowerShell-Grundlagen     |
| [Angefangen]              |  |                           |
| [ Lesen ]   [ Üben ]      |  | [ Lesen ]   [ Üben ]      |
+---------------------------+  +---------------------------+
```

- „Lesen“ öffnet die Kursseite, „Üben“ die Fläche. „Üben“ erscheint nur, wenn der Kurs Übungen hat.
- Kurse ohne stabile Learning-Kennung erscheinen mit „Lesen“ allein; heute fehlen sie in „Lernen“ ganz.
- „Nur bestimmte Personen“ trägt ein kleines Schloss, damit Admins den Unterschied sehen.
- Unveröffentlichte Kurse stehen nicht hier, sondern in der Verwaltung.

**Seite „Lernen“ (`/learning`)**: was ich mache. Dieselben Karten, nur Kurse, die die Person begonnen hat oder zu
denen sie über eine Lerngruppe gehört; die zuletzt genutzten zuerst, mit „Weiter üben“ und dem Knopf der
Gruppenfläche. Ist nichts begonnen, steht dort „Sie haben noch keinen Kurs begonnen“ mit einem Knopf zu „Kurse“.
Hier kommt in Schritt 4 die Zertifikatsprüfung hin. „Im Browser üben“ bleibt als Link.

Andere Stellen, die heute die alte Abfrage nutzen (Startseite, Notizen, Üben im Browser), nehmen dieselbe Liste.

### 5.3 Besuchte Kurse

- „Besucht“ heißt: Es gibt einen Durchlauf der Person in diesem Kurs. Er entsteht beim ersten „Üben“, beim
  Beginnen auf der Kursseite und beim Beitritt über einen Gruppenlink, höchstens einmal je Person und Kurs.
- Der Durchlauf gehört zum Anbieter des Kurses, nicht zum gerade geöffneten; fehlt der Person dort die Lernspur, wird
  sie angelegt. Die Kursseite liest denselben Eintrag. Einmaligkeit sichert die Datenbank, nicht nur eine Vorprüfung;
  vorhandene Doppelte werden vorher gezählt und dem Betreiber gezeigt.
- Ein misslungener Eintrag hält das Üben nicht auf.
- Bisheriges Üben auf der Fläche kennt LearnHouse nicht. Ein einmaliger **Nachtrag** legt für Personen mit
  früheren Übungen die Durchläufe an. Er setzt keinen Kurs auf abgeschlossen, löst weder Zertifikat noch
  Benachrichtigung aus, zeigt zuerst nur an, was er täte, und läuft an echten Daten erst auf das Wort des
  Betreibers.

### 5.4 Kursleitung je Kurs

- Träger ist der vorhandene Eintrag der Kursbeteiligten (`ResourceAuthor`, aktiv, Ersteller oder Betreuende).
  Es entsteht kein zweites Rollenmodell.
- **Leitung eines Kurses** darf: den Kurs bearbeiten, seine Sichtbarkeit wählen, für ihn Lerngruppen anlegen
  und schließen und die Lernenden dieses Kurses sehen. Andere Kurse und Personen des Anbieters sieht sie nicht.
- Leitung vergeben und entziehen dürfen nur Root und Admins des Anbieters, nur an Mitglieder dieses Anbieters. Das gilt
  auch auf den vorhandenen LearnHouse-Wegen für Kursbeteiligte, sonst wäre die Regel umgehbar. Mitwirkende eintragen
  darf die Leitung weiter, aber nur Mitglieder des Anbieters; Mitwirkende selbst dürfen niemanden mehr eintragen.
  Bestehende Einträge bleiben. Das ist die eine bewusste Einschränkung heutiger Rechte.
- Die heutige Rolle „Kursleiter“ am Anbieter bleibt mit ihren Rechten bestehen: Gruppen, Links und Personen des
  Anbieters, Bearbeiten nur bei eigenen Kursen. In der Verwaltung heißt sie „Kursleiter (Anbieter)“. „Bearbeiten“
  erscheint nur, wo die Person es auch darf.
- Wird eine Person aus dem Anbieter entfernt, enden alle ihre Einträge an dessen Kursen, auf beiden Wegen (Verwaltung
  und LearnHouse). Ein Wiedereintritt stellt sie nicht wieder her. Alte Einträge früher entfernter Personen kommen
  auf die Bestandsliste vor dem Ausrollen.
- Das Dienstkonto, unter dem Agent und Kursfabrik Kurse anlegen, wird nicht als Leitung angezeigt. Kurse ohne
  Leitung zeigen „Noch keine Kursleitung“.

### 5.5 Verwaltung

Drei Bereiche für den gewählten Anbieter:

```
Verwaltung                                   Anbieter: [ … v ]
[ Personen ]  [ Kurse ]  [ Gruppen und Einladungen ]

Personen
  Person A    Admin                     leitet 2   besucht 1   >
  Person B    Teilnehmend               leitet 0   besucht 3   >

  > Person B
      Leitet     –                              [ Kurs zuweisen ]
      Besucht    Kurvendiskussion   begonnen am 12.12.2026
                 PowerShell-Grundlagen   begonnen am 03.11.2026

Kurse
  Kurvendiskussion   veröffentlicht   Alle in VibeMind   Leitung: Person A   [ Bearbeiten ]
  Kurs X             Entwurf          Wie bisher          Noch keine          [ Bearbeiten ]
```

- „Bearbeiten“ öffnet in Schritt 1 den vorhandenen LearnHouse-Editor. Er richtet sich nach dem Anbieter des Kurses, nicht
  nach dem geöffneten, auch unter einer gemeinsamen Adresse. Eine Kursleitung ohne Rolle beim Anbieter kommt nur in den
  Editor ihrer Kurse und deren Aufgaben; bewerten kann sie dort noch nicht. In Schritt 2 führt derselbe Knopf auf die
  Bearbeiten-Seite mit dem Agenten.
- Bei Kursen aus der Werkstatt steht am Knopf der Hinweis, dass Handänderungen im Editor bei der nächsten
  Freigabe überschrieben werden (bekannter Bruch B7 im Entwurf vom 27.12.2026).
- „Gruppen und Einladungen“ ist der heutige Inhalt der Verwaltung, unverändert.
- „Besucht“ sehen nur Admins, die Kursleitung des Anbieters und die Leitung des jeweiligen Kurses.

### 5.6 Ein Menü

- Die linke Leiste entfällt auf allen Seiten.
- Oben: Kurse, Lernen, Notizen und für Berechtigte Verwaltung. „Lernen“ und „Notizen“ stehen heute als eigene
  Einträge in der Menü-Einstellung; „Verwaltung“ kommt aus dem Code, weil sie von der Rolle abhängt.
- Die Verwaltung muss auch im schmalen Fenster erreichbar sein.

## 6. Ausrollen und Rückweg

1. Der Fork bekommt eine neue Tabelle und die Einmaligkeit der Durchläufe (Ergänzung der Datenbank); sonst bleibt
   der Bestand unberührt.
2. Vorher ein lesender Blick auf den Bestand: welche Kurse gibt es, welche haben Gruppen, welche gehören Kunden,
   welche Einträge gehören entfernten Personen, gibt es doppelte Durchläufe. Daraus entsteht eine Liste mit Vorschlag je Kurs; der Betreiber entscheidet, welche auf „Alle in VibeMind“
   gehen.
3. Rückweg: Das alte Abbild kennt die neuen Ergänzungen nicht und startet mit ihnen nicht. Darum zuerst mit dem neuen
   Abbild die Ergänzungen zurücknehmen, dann das alte starten. Kurse gelten danach wieder nach der heutigen Regel, also höchstens so weit wie vorher. Ausnahme: Ein Kurs ohne Gruppe, der erst danach auf „Nur bestimmte
   Personen“ gestellt wurde, folgt in beiden Ständen derselben Regel; es wird also nichts zusätzlich sichtbar.
4. Jeder dieser Punkte braucht ein eigenes Ja des Betreibers: Hochladen, Ergänzung der echten Datenbank,
   Ausrollen, Nachtrag.

Grundlage im Fork ist der Stand mit den geschlossenen Admin-Umwegen (`3f48636d`), sobald er geprüft und
übernommen ist, weil beide dieselbe Datei der Verwaltung ändern.

## 7. Was sich an früheren Entscheidungen ändert

- **Entwurf „Lernbereich je Marke“ (27.12.2026), Teil M:** Dort sollte eine Person nur Kurse ihrer aktiven Marke
  sehen und fremde als 404. Neu gilt das nur für „Nur bestimmte Personen“ und „Wie bisher“; „Alle in VibeMind“
  erscheint in jeder Marke. Die Abnahme von Teil B ist entsprechend anzupassen, bevor er gebaut wird.
- **Lerngruppe sperrt die Fläche (27.12.2026):** gilt weiter für beschränkte Kurse, nicht für „Alle in VibeMind“.
- **Vor einer Öffnung ins Internet** ist zu klären, wer sich ein Konto anlegen darf: „Alle in VibeMind“ meint
  jedes Konto mit Mitgliedschaft.

## 8. Abnahme

1. „Kurse“, Kursseite, Übergabe und Hülle entscheiden für jede Rolle und jede Sichtbarkeit gleich (eine Tabelle
   aus Rolle × Sichtbarkeit × veröffentlicht als Test).
2. Zwei Anbieter, eine Person nur im zweiten: Ein Kurs des ersten mit „Alle in VibeMind“ ist sichtbar, lesbar samt Bild,
   PDF, Ton und Video, beginnbar und übbar; ein beschränkter ist überall unbekannt, auch seine Dateien. Ohne Anmeldung
   ist keiner von beiden lesbar.
3. Eine neue Lerngruppe an einem Kurs mit „Alle“ nimmt niemandem den Kurs weg. Eine Kundengruppe beschränkt ihn, ohne
   dass er dazwischen einmal für alle lesbar ist. Eine Kopie eines beschränkten Kurses ist beschränkt.
4. Der Bestand ohne Eintrag verhält sich vor und nach der Ergänzung gleich.
5. Erstes „Üben“ legt genau einen Durchlauf an, auch bei zwei gleichzeitigen Klicks; danach steht der Kurs unter
   „Lernen“ und in der Verwaltung unter „Besucht“.
6. Eine Kursleitung ändert nur ihren Kurs; fremde Kurse, Personen ohne diesen Kurs und das Weitergeben des Rechts
   werden abgelehnt, auch über die LearnHouse-Wege. Ein Kursleiter des Anbieters kann einen Kurs, den er nicht öffnen
   darf, nicht auf „Alle“ stellen. Nach dem Entfernen aus dem Anbieter sind alle Einträge weg, auch nach Wiedereintritt.
7. Es gibt nur noch ein Menü; die Verwaltung ist breit und schmal erreichbar und für Teilnehmende unsichtbar.
8. Sichtprüfung im echten Browser mit Bildschirmfotos für den Betreiber.

## 9. Dem Bau überlassen

Namen von Tabelle, Spalten und Routen; wie „hat Übungen“ erkannt wird; Seitenumbruch der Liste; das Bild einer Karte
bei Kursen anderer Anbieter (der Pfad hängt heute am geöffneten Anbieter); woher der Nachtrag die früheren Übungen
liest; Reihenfolge der Teilaufgaben.
