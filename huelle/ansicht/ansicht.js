// Eingebettete Vorschau einer Aufgabe (deployment/ansicht_routes.py). karte.js und aufgabe.js werden daneben ausgeliefert.
import { aufgabeZeichnen } from "./karte.js";

// Eine Seite mit nur einem Satz (abgelaufen, nicht lesbar) hat keine Aufgabe; ihre Höhe meldet sie trotzdem.
const daten = document.getElementById("aufgabe");
if (daten) {
  const karte = document.getElementById("karte");
  karte.replaceChildren(
    ...aufgabeZeichnen(JSON.parse(daten.textContent), { katex: window.katex, route: "/lernsequenz-medien/" }));
  // Wer die Aufgabe prüft, soll den Fall gleich sehen; auf der Lernfläche bleibt er zugeklappt.
  for (const fall of karte.querySelectorAll("details")) fall.open = true;
}

// Wer einbettet, ist hier nicht bekannt; darum "*" und nur die Höhe.
function hoeheMelden() {
  const hoehe = Math.ceil(document.documentElement.getBoundingClientRect().height);
  window.parent.postMessage({ typ: "werkstatt-ansicht-hoehe", hoehe }, "*");
}
hoeheMelden(); // der Beobachter meldet sich nicht, solange der Rahmen außerhalb des Bildschirms liegt
new ResizeObserver(hoeheMelden).observe(document.documentElement);
