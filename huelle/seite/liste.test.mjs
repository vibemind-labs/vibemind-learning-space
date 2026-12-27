import test from "node:test";
import assert from "node:assert/strict";
import {
  entwurfSperrt, entwurfText, kursAbgabeText, kursAbgebenSichtbar, LISTEN_MELDUNGEN, mussAbfragen, naechsteOffene,
  nummerAusDokument, statusText, warteText,
} from "./liste.js";

const b = { status: "bestaetigt" };
const o = { status: "offen" };
const x = { status: "anderswo_erledigt" };

test("naechsteOffene: erste nicht bestätigte nach ab, am Ende von vorn", () => {
  assert.equal(naechsteOffene([b, o, b, o], 2), 4);
  assert.equal(naechsteOffene([b, o, b, b], 3), 2);
  assert.equal(naechsteOffene([b, b], 1), null);
});

test("naechsteOffene: nimmt die Nummern der Einträge, jeder andere Status zählt als offen", () => {
  const liste = [
    { nummer: 1, status: "bestaetigt" }, { nummer: 2, status: "in_bewertung" },
    { nummer: 3, status: "bestaetigt" }, { nummer: 4, status: "fehler" },
  ];
  assert.equal(naechsteOffene(liste, 2), 4);
  // Aufgaben in Bewertung nur als letzte Wahl (Abnahme A2, Befund 3).
  assert.equal(naechsteOffene(liste, 4), 4);
  assert.equal(naechsteOffene([b, { nummer: 2, status: "in_bewertung" }, b], 1), 2);
  assert.equal(naechsteOffene([b, { status: "in_bewertung" }, b, o], 1), 4);
  assert.equal(naechsteOffene([], 1), null);
  assert.equal(naechsteOffene(null, 1), null);
});

test("naechsteOffene: anderswo erledigt zählt wie bestätigt", () => {
  assert.equal(naechsteOffene([b, x, o], 1), 3);
  assert.equal(naechsteOffene([o, x, { status: "in_bewertung" }], 1), 1);
  assert.equal(naechsteOffene([{ status: "in_bewertung" }, x, b], 1), 1);
  assert.equal(naechsteOffene([b, x], 1), null);
});

test("warteText", () => {
  assert.equal(warteText(0), "");
  assert.equal(warteText(1), "1 Abgabe wird bewertet");
  assert.equal(warteText(3), "3 Abgaben werden bewertet");
  assert.equal(warteText(undefined), "");
});

test("statusText je Status, fehler mit der Meldung", () => {
  assert.equal(statusText("rueckmeldung"), "Rückmeldung da");
  assert.equal(statusText("offen"), "offen");
  assert.equal(statusText("in_bewertung"), "wird bewertet …");
  assert.equal(statusText("bestaetigt"), "erledigt");
  assert.equal(statusText("anderswo_erledigt"), "anderswo erledigt");
  const meldung = "Die Bewertung ist gerade nicht erreichbar. Bitte geben Sie gleich noch einmal ab.";
  assert.equal(statusText("fehler", meldung), meldung);
  assert.equal(statusText("fehler"), "");
  assert.equal(statusText("unbekannt"), "");
});

test("mussAbfragen nur, solange eine Aufgabe bewertet wird", () => {
  assert.equal(mussAbfragen([o, { status: "in_bewertung" }]), true);
  assert.equal(mussAbfragen([o, b, { status: "rueckmeldung" }, { status: "fehler" }]), false);
  assert.equal(mussAbfragen(undefined), false);
});

test("mussAbfragen: auch solange noch eine Abgabe wartet, deren Aufgabe schon anderswo erledigt ist", () => {
  assert.equal(mussAbfragen([x, o], 1), true); // sonst bliebe „1 Abgabe wird bewertet“ stehen
  assert.equal(mussAbfragen([x, o], 0), false);
  assert.equal(mussAbfragen([x, o], undefined), false);
  assert.equal(mussAbfragen(undefined, 1), false);
});

test("die beiden neuen Meldungen der Brücke sind bekannt", () => {
  assert.ok(LISTEN_MELDUNGEN.has("Diese Aufgabe wird gerade bewertet."));
  assert.ok(LISTEN_MELDUNGEN.has("Diese Aufgabe ist schon bestätigt."));
  assert.ok(LISTEN_MELDUNGEN.has("Diese Aufgabe ist anderswo erledigt."));
});


import { eintragSetzen, standAnnehmen } from "./liste.js";

const STAND = {
  ablauf: "liste", aktuell: 1, wartend: 0,
  aufgaben: [
    { nummer: 1, status: "offen", meldung: null }, { nummer: 2, status: "offen", meldung: null },
    { nummer: 3, status: "bestaetigt", meldung: null },
  ],
};

test("standAnnehmen: eine Antwort, deren Anfrage vor der letzten Abgabe begann, gilt nicht", () => {
  assert.equal(standAnnehmen(STAND, { anfrage: 4, gueltigAb: 5, sendend: new Set() }), null);
  const neu = standAnnehmen(STAND, { anfrage: 6, gueltigAb: 5, sendend: new Set() });
  assert.deepEqual(neu, { aktuell: 1, wartend: 0, aufgaben: STAND.aufgaben });
  // Die eigene Antwort einer Abgabe (anfrage Infinity) gilt immer.
  assert.ok(standAnnehmen(STAND, { anfrage: Infinity, gueltigAb: 9, sendend: new Set() }));
});

test("standAnnehmen: Nummern, deren Abgabe noch unterwegs ist, bleiben „in_bewertung“ (nicht bestätigte)", () => {
  const neu = standAnnehmen(STAND, { anfrage: 6, gueltigAb: 5, sendend: new Set([2, 3]) });
  assert.deepEqual(neu.aufgaben.map((a) => a.status), ["offen", "in_bewertung", "bestaetigt"]);
  assert.equal(STAND.aufgaben[1].status, "offen"); // die Eingabe bleibt unverändert
});

test("standAnnehmen: anderswo erledigt wird nicht mit „in_bewertung“ überschrieben", () => {
  const stand = { ...STAND, aufgaben: [{ nummer: 1, status: "anderswo_erledigt", meldung: null }, STAND.aufgaben[1]] };
  const neu = standAnnehmen(stand, { anfrage: 6, gueltigAb: 5, sendend: new Set([1, 2]) });
  assert.deepEqual(neu.aufgaben.map((a) => a.status), ["anderswo_erledigt", "in_bewertung"]);
});

test("standAnnehmen: kein Listenstand -> null", () => {
  for (const kaputt of [null, {}, { ablauf: "liste", aufgaben: [] }, { ablauf: "anpassend", aufgaben: STAND.aufgaben }]) {
    assert.equal(standAnnehmen(kaputt, { anfrage: 1, gueltigAb: 0, sendend: new Set() }), null);
  }
});

test("eintragSetzen: ändert den Eintrag mit dieser Nummer in einer neuen Liste", () => {
  const liste = { aktuell: 1, wartend: 0, aufgaben: STAND.aufgaben };
  const neu = eintragSetzen(liste, 2, { status: "in_bewertung", meldung: null });
  assert.deepEqual(neu.aufgaben.map((a) => a.status), ["offen", "in_bewertung", "bestaetigt"]);
  assert.equal(liste.aufgaben[1].status, "offen");
  assert.equal(eintragSetzen(liste, 9, { status: "offen" }), liste); // unbekannte Nummer: unverändert
  assert.equal(eintragSetzen(null, 1, { status: "offen" }), null);
});
import { listenErgebnisAus, zusammenfassungSessionId } from "./liste.js";

test("listenErgebnisAus: eine Karte, die nicht auf der Fläche steht, kommt als karte mit", () => {
  const a = { nummer: 2, status: "rueckmeldung", urteil: "Richtig.", vorbewertung_id: "v-2", karte: "Gelesen: 2 – Richtig." };
  assert.deepEqual(listenErgebnisAus(a, new Set()), {
    vorbewertung_id: "v-2", urteil: "Richtig.", lesbar: true, karte: "Gelesen: 2 – Richtig.",
  });
  const ohne = listenErgebnisAus({ ...a, karte: undefined }, new Set());
  assert.ok(ohne && !("karte" in ohne));
  assert.equal(listenErgebnisAus({ ...a, status: "offen" }, new Set()), null);
  assert.equal(listenErgebnisAus(a, new Set(["v-2"])), null);
  assert.equal(listenErgebnisAus({ ...a, urteil: "Nicht lesbar." }, new Set()).lesbar, false);
});

test("zusammenfassungSessionId: auch ein beendeter Listenkurs hat den Link, ein anpassender nicht", () => {
  const turn = { session_id: "abc" };
  assert.equal(zusammenfassungSessionId({ aufgaben: [] }, false, turn), "abc");
  assert.equal(zusammenfassungSessionId(null, true, turn), "abc");
  assert.equal(zusammenfassungSessionId(null, false, turn), null);
  assert.equal(zusammenfassungSessionId(null, true, { session_id: "" }), null);
  assert.equal(zusammenfassungSessionId(null, true, null), null);
});

test("mussAbfragen auch, solange eine Karte noch auf die Fläche kommt (karte_ausstehend)", () => {
  assert.equal(mussAbfragen([o, { status: "rueckmeldung", karte_ausstehend: true }]), true);
  assert.equal(mussAbfragen([o, { status: "rueckmeldung", karte: "Gelesen: 2" }]), false);
  assert.equal(mussAbfragen([o, { status: "rueckmeldung", karte_ausstehend: false }]), false);
});

test("nummerAusDokument: bekannte Dokumente, sonst null", () => {
  assert.equal(nummerAusDokument({ "doc-1": 2 }, "doc-1"), 2);
  assert.equal(nummerAusDokument({ "doc-1": 2 }, "doc-9"), null);
  assert.equal(nummerAusDokument({ "doc-1": 2 }, "constructor"), null);
  assert.equal(nummerAusDokument(undefined, "doc-1"), null);
  assert.equal(nummerAusDokument({ "doc-1": 2 }, undefined), null);
});

test("kursAbgabeText: Fortschritt, fertig, Fehlercode, fertiger Text, null", () => {
  assert.equal(kursAbgabeText({ zustand: "laeuft", aktuell: 3, gesamt: 8 }), "Aufgabe 3 von 8 wird bewertet …");
  assert.equal(kursAbgabeText({ zustand: "fertig", aktuell: 8, gesamt: 8 }), "Kurs abgegeben.");
  assert.equal(kursAbgabeText({ zustand: "fehler", meldung: "FLAECHE_BESCHAEFTIGT" }), "Bitte kurz warten und erneut abgeben.");
  const text = "Aufgabe 2 und 4 konnten nicht gelesen werden. Bitte prüfen Sie die Fläche.";
  assert.equal(kursAbgabeText({ zustand: "fehler", meldung: text }), text);
  assert.equal(kursAbgabeText(null), "");
});

test("kursAbgebenSichtbar: nur im Modell, nicht am Ende, nicht während des Laufs", () => {
  assert.equal(kursAbgebenSichtbar({ jeAufgabe: true, phase: "aufgabe", kursabgabe: null }), true);
  assert.equal(kursAbgebenSichtbar({ jeAufgabe: false, phase: "aufgabe", kursabgabe: null }), false);
  assert.equal(kursAbgebenSichtbar({ jeAufgabe: true, phase: "ende", kursabgabe: null }), false);
  assert.equal(kursAbgebenSichtbar({ jeAufgabe: true, phase: "aufgabe", kursabgabe: { zustand: "laeuft" } }), false);
  assert.equal(kursAbgebenSichtbar({ jeAufgabe: true, phase: "aufgabe", kursabgabe: { zustand: "fehler" } }), true);
});

test("entwurfSperrt: nur ungesendeter Code-Entwurf einer unbestätigten Aufgabe", () => {
  assert.equal(entwurfSperrt({ typ: "code", status: "offen", entwurf: "x = 1" }), true);
  assert.equal(entwurfSperrt({ typ: "code", status: "offen", entwurf: "  \n " }), false);
  assert.equal(entwurfSperrt({ typ: "code", status: "offen", entwurf: null }), false);
  assert.equal(entwurfSperrt({ typ: "code", status: "bestaetigt", entwurf: "x" }), false);
  assert.equal(entwurfSperrt({ typ: "code", status: "anderswo_erledigt", entwurf: "x" }), false);
  assert.equal(entwurfSperrt({ typ: "flaeche", status: "offen", entwurf: "x" }), false);
  assert.equal(entwurfText(3), "Bitte senden Sie zuerst Ihre Antwort zu Aufgabe 3 ab, bevor Sie den Kurs abgeben.");
});

import { FLAECHE_OHNE_AUFGABE, nummerZurNachricht } from "./liste.js";

test("nummerZurNachricht: altes Modell wie bisher, unbekannt -> Bereich + 1", () => {
  assert.equal(nummerZurNachricht({ jeAufgabe: false, dokumente: {}, dokument: "doc-9", bereich: 2 }), 3);
  assert.equal(nummerZurNachricht({ jeAufgabe: false, dokumente: {}, bereich: 0 }), 1);
  assert.equal(nummerZurNachricht({ jeAufgabe: false, dokumente: { "doc-1": 4 }, dokument: "doc-1", bereich: 0 }), 4);
});

test("nummerZurNachricht: ein Canvas je Aufgabe nie über den Bereich (dort immer 0 = Aufgabe 1)", () => {
  assert.equal(nummerZurNachricht({ jeAufgabe: true, dokumente: { "doc-2": 2 }, dokument: "doc-2", bereich: 0 }), 2);
  assert.equal(nummerZurNachricht({ jeAufgabe: true, dokumente: { "doc-2": 2 }, dokument: "doc-3", bereich: 0 }), null);
  assert.equal(nummerZurNachricht({ jeAufgabe: true, dokumente: { "doc-2": 2 }, bereich: 0 }), null);
  assert.equal(nummerZurNachricht({ jeAufgabe: true, dokumente: {}, dokument: "doc-2", bereich: 0 }), null);
});

test("FLAECHE_OHNE_AUFGABE: fester Text", () => {
  assert.equal(FLAECHE_OHNE_AUFGABE,
    "Diese Fläche gehört zu keiner Aufgabe dieses Kurses. Bitte wählen Sie die Aufgabe in der Liste.");
});

import { hinweisFuerAktiv } from "./liste.js";

test("hinweisFuerAktiv: bekanntes Dokument vorn löscht nur den Hinweis „gehört zu keiner Aufgabe“", () => {
  // Abnahme 13.11. (F1): die Fläche legt beim Laden ein leeres Dokument an; danach kommt das Canvas der schon
  // gewählten Aufgabe nach vorn, der Hinweis blieb trotzdem stehen.
  assert.equal(hinweisFuerAktiv(FLAECHE_OHNE_AUFGABE, 1), null);
  assert.equal(hinweisFuerAktiv(FLAECHE_OHNE_AUFGABE, null), FLAECHE_OHNE_AUFGABE);
  assert.equal(hinweisFuerAktiv("Anderer Hinweis", 2), "Anderer Hinweis");
  assert.equal(hinweisFuerAktiv(null, 2), null);
});

test("huelle.js: dokumentAktiv räumt den Hinweis vor dem frühen Ausstieg (Quelltext)", async () => {
  const { readFileSync } = await import("node:fs");
  const js = readFileSync(new URL("./huelle.js", import.meta.url), "utf8");
  const aktiv = js.split("async function dokumentAktiv(")[1].split("\n}\n")[0];
  const raeumen = aktiv.indexOf("hinweisFuerAktiv(z.hinweis, nummer)");
  assert.ok(raeumen > 0, "dokumentAktiv ruft hinweisFuerAktiv");
  assert.ok(raeumen < aktiv.indexOf("z.gewaehlt === nummer) return;"), "vor dem Ausstieg bei gleicher Aufgabe");
});

test("huelle.js: unbekanntes Dokument im Modell je Aufgabe lädt die Zuordnung neu, nie Bereich + 1 (Quelltext)", async () => {
  const { readFileSync } = await import("node:fs");
  const js = readFileSync(new URL("./huelle.js", import.meta.url), "utf8");
  assert.doesNotMatch(js, /bereich \+ 1/); // die Entscheidung steht nur in liste.js
  assert.match(js, /nummerZurNachricht\(/);
  // Nachladen über `/stand`, höchstens eine Anfrage gleichzeitig.
  const nachladen = js.split("function dokumenteNachladen(")[1].split("\n}\n")[0];
  assert.match(nachladen, /\/stand`/);
  assert.match(nachladen, /if \(z\.nachladen\) return z\.nachladen;/);
  // Abgabe aus der Fläche: noch unbekannt -> Hinweis statt Abgabe; KI-Schritt: still verworfen.
  const abgabe = js.split("async function flaecheAbgebenAus(")[1].split("\n}\n")[0];
  assert.match(abgabe, /FLAECHE_OHNE_AUFGABE/);
  const ki = js.split("async function kiSchrittMelden(")[1].split("\n}\n")[0];
  assert.doesNotMatch(ki, /FLAECHE_OHNE_AUFGABE/);
  assert.match(ki, /if \(nummer === null\) return;/);
  const aktiv = js.split("async function dokumentAktiv(")[1].split("\n}\n")[0];
  assert.match(aktiv, /FLAECHE_OHNE_AUFGABE/);
  // Antworten, die ein Canvas anlegen oder wechseln können, bringen `dokumente` mit: die Seite übernimmt sie.
  const waehlen = js.split("async function aufgabeWaehlen(")[1].split("\n}\n")[0];
  assert.match(waehlen, /dokumenteUebernehmen\(r\.daten\)/);
  for (const name of ["listenAbgeben", "listenKorrektur", "listenWeiter"]) {
    const rumpf = js.split(`async function ${name}(`)[1].split("\n}\n")[0];
    assert.match(rumpf, /dokumenteUebernehmen\(r\.daten\)/, name);
  }
  const gebucht = js.split("function gebuchtUebernehmen(")[1].split("\n}\n")[0];
  assert.match(gebucht, /dokumenteUebernehmen\(daten\)/);
});

import { kursEndeLaden } from "./liste.js";

test("kursEndeLaden: nur wenn „Kurs abgeben“ eben fertig wurde und die Seite noch nicht am Ende ist", () => {
  assert.equal(kursEndeLaden({ vorher: "laeuft", nachher: "fertig", phase: "aufgabe" }), true);
  assert.equal(kursEndeLaden({ vorher: "laeuft", nachher: "fertig", phase: "rueckmeldung" }), true);
  assert.equal(kursEndeLaden({ vorher: undefined, nachher: "fertig", phase: "aufgabe" }), true);
  assert.equal(kursEndeLaden({ vorher: "fertig", nachher: "fertig", phase: "aufgabe" }), false);
  assert.equal(kursEndeLaden({ vorher: "laeuft", nachher: "fertig", phase: "ende" }), false);
  assert.equal(kursEndeLaden({ vorher: "laeuft", nachher: "laeuft", phase: "aufgabe" }), false);
  assert.equal(kursEndeLaden({ vorher: "laeuft", nachher: "fehler", phase: "aufgabe" }), false);
  assert.equal(kursEndeLaden({ vorher: "laeuft", nachher: undefined, phase: "aufgabe" }), false);
});

test("huelle.js: fertig abgegebener Kurs lädt die Endansicht über „weiter“, der Knopf verschwindet (Quelltext)", async () => {
  const { readFileSync } = await import("node:fs");
  const js = readFileSync(new URL("./huelle.js", import.meta.url), "utf8");
  const abfrage = js.split("function abfragePlanen(")[1].split("\n}\n")[0];
  const vorher = abfrage.indexOf("const vorher = z.kursabgabe?.zustand;");
  assert.ok(vorher >= 0 && vorher < abfrage.indexOf("standAnwenden(r.daten, nr)"));
  assert.match(abfrage, /kursEndeLaden\(\{ vorher, nachher: z\.kursabgabe\?\.zustand, phase: z\.phase \}\)\) void listenWeiter\(true\)/);
  // Der Knopf richtet sich nach `kursAbgebenSichtbar` (am Ende: versteckt), auch wenn der Listenkopf zu ist.
  const kopf = js.split("function listenkopfZeigen(")[1].split("\n}\n")[0];
  assert.ok(kopf.indexOf('$("kurs-abgeben").hidden') < kopf.indexOf("if (!an) return;"));
});

// Abnahme 14.11.: Der erste Besuch einer Aufgabe legt ihr Canvas an (live 11-27 s), und nichts zeigte das an.
import { FLAECHE_LAEDT, mitLadeHinweis, ohneLadeHinweis } from "./liste.js";

const warten = (ms) => new Promise((r) => setTimeout(r, ms));

test("mitLadeHinweis: schnelle Arbeit zeigt keinen Hinweis", async () => {
  const rufe = [];
  const r = await mitLadeHinweis(async () => "fertig", { an: () => rufe.push("an"), aus: () => rufe.push("aus"), verzugMs: 30 });
  await warten(50);
  assert.equal(r, "fertig");
  assert.deepEqual(rufe, []);
});

test("mitLadeHinweis: langsame Arbeit zeigt den Hinweis nach dem Verzug und nimmt ihn am Ende zurück", async () => {
  const rufe = [];
  const r = await mitLadeHinweis(async () => { await warten(60); rufe.push("arbeit"); return 7; },
    { an: () => rufe.push("an"), aus: () => rufe.push("aus"), verzugMs: 10 });
  assert.equal(r, 7);
  assert.deepEqual(rufe, ["an", "arbeit", "aus"]);
});

test("mitLadeHinweis: auch bei einem Fehler geht der Hinweis wieder weg", async () => {
  const rufe = [];
  await assert.rejects(mitLadeHinweis(async () => { await warten(40); throw new Error("weg"); },
    { an: () => rufe.push("an"), aus: () => rufe.push("aus"), verzugMs: 5 }), /weg/);
  assert.deepEqual(rufe, ["an", "aus"]);
});

test("ohneLadeHinweis: nimmt nur den Ladehinweis zurück", () => {
  assert.equal(ohneLadeHinweis(FLAECHE_LAEDT), null);
  assert.equal(ohneLadeHinweis("Anderer Hinweis"), "Anderer Hinweis");
  assert.equal(ohneLadeHinweis(null), null);
});

test("huelle.js: Aufgabenwahl und Weiter zeigen über `flaecheZeigen` mit Ladehinweis (Quelltext)", async () => {
  const { readFileSync } = await import("node:fs");
  const js = readFileSync(new URL("./huelle.js", import.meta.url), "utf8");
  const zeigen = js.split("function flaecheZeigen(")[1].split("\n}\n")[0];
  assert.match(zeigen, /mitLadeHinweis\(/);
  assert.match(zeigen, /z\.gewaehlt === nummer && z\.hinweis === null/); // nie einen anderen Hinweis ueberschreiben
  assert.match(zeigen, /ohneLadeHinweis\(z\.hinweis\)/);
  const direkt = js.split("\n").filter((zeile) => zeile.includes("/zeigen`") && !zeile.includes("//"));
  assert.equal(direkt.length, 1, "nur flaecheZeigen ruft /zeigen");
});

test("listeFertig: nichts mehr offen, der Turn gilt noch als aktiv, kein Lauf von „Kurs abgeben“", async () => {
  const { listeFertig } = await import("./liste.js");
  const f = { aufgaben: [b, x], turnState: "active", phase: "aufgabe", kursabgabe: null };
  assert.equal(listeFertig(f), true);
  assert.equal(listeFertig({ ...f, kursabgabe: { zustand: "fehler" } }), true);
  assert.equal(listeFertig({ ...f, kursabgabe: { zustand: "laeuft" } }), false);
  for (const status of ["offen", "in_bewertung", "rueckmeldung", "fehler"]) {
    assert.equal(listeFertig({ ...f, aufgaben: [x, { status }] }), false, status);
  }
  assert.equal(listeFertig({ ...f, turnState: "completed" }), false);
  assert.equal(listeFertig({ ...f, phase: "rueckmeldung" }), false); // die Rückmeldung hat „Weiter“
  assert.equal(listeFertig({ ...f, phase: "ende" }), false);
  assert.equal(listeFertig({ ...f, aufgaben: [] }), false);
  assert.equal(listeFertig({ ...f, aufgaben: undefined }), false);
});

// ---- Die echte huelle.js mit einer kleinen Attrappe von DOM und Brücke ------------------------------------------
class Knoten {
  constructor() { Object.assign(this, { kinder: [], dataset: {}, style: {}, attribute: {}, hoerer: {}, hidden: false, value: "", text: "" }); }
  classList = { toggle() {}, contains: () => false, add() {}, remove() {} };
  get textContent() { return this.text + this.kinder.map((k) => (typeof k === "string" ? k : k.textContent)).join(" "); }
  set textContent(t) { this.text = String(t ?? ""); this.kinder = []; }
  get children() { return this.kinder; }
  append(...k) { this.kinder.push(...k); }
  replaceChildren(...k) { this.text = ""; this.kinder = k.filter((n) => n != null); }
  setAttribute(k, v) { this.attribute[k] = v; }
  addEventListener(art, f) { this.hoerer[art] = f; }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  focus() {}
}

/** Lädt huelle.js frisch; `bruecke(methode, pfad)` liefert [status, daten]. Die Abfrage läuft alle paar ms statt 2 s. */
async function seiteLaden(t, bruecke, { suche = "", sichern = null } = {}) {
  const knoten = {};
  const rufe = [];
  if (sichern) { // eine Fläche, die auf „huelle-speichern“ mit `sichern()` antwortet (null: gar nicht)
    const kind = { postMessage: ({ typ, id }) => {
      if (typ !== "huelle-speichern") return;
      rufe.push("SICHERN");
      const antwort = sichern();
      if (antwort) for (const f of [...hoerer]) f({ source: kind, origin: "http://flaeche.test", data: { typ: "huelle-gespeichert", id, ...antwort } });
    } };
    knoten.rahmen = Object.assign(new Knoten(), { src: "http://flaeche.test/", contentWindow: kind });
  }
  const hoerer = new Set();
  let zu = false; // nach dem Test antwortet nichts mehr: die Abfrage dieser Seite läuft nicht in den nächsten hinein
  const echt = globalThis.setTimeout;
  const speicher = { getItem: () => null, setItem() {}, removeItem() {} };
  const setzen = {
    document: {
      getElementById: (id) => (knoten[id] ??= new Knoten()), createElement: () => new Knoten(), body: new Knoten(),
      querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, visibilityState: "visible",
    },
    window: {
      localStorage: speicher, sessionStorage: speicher, confirm: () => true,
      addEventListener: (art, f) => { if (art === "message") hoerer.add(f); }, removeEventListener: (art, f) => hoerer.delete(f),
    },
    location: { search: suche, origin: "http://localhost", href: `http://localhost/lernen/${suche}` },
    sessionStorage: speicher,
    setInterval: () => 0,
    setTimeout: (f, ms) => echt(f, Math.min(ms, 5)),
    fetch: async (url, { method }) => {
      if (zu) return new Promise(() => {});
      const pfad = url.replace("/lernen/api", "");
      rufe.push(`${method} ${pfad}`);
      const [status, daten] = bruecke(method, pfad);
      return { status, ok: status < 400, headers: { get: () => null }, json: async () => daten };
    },
  };
  const vorher = Object.fromEntries(Object.keys(setzen).map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  for (const [k, wert] of Object.entries(setzen)) Object.defineProperty(globalThis, k, { value: wert, configurable: true, writable: true });
  t.after(async () => {
    zu = true;
    await new Promise((r) => echt(r, 30)); // letzte Zeitgeber der Seite auslaufen lassen
    for (const [k, d] of Object.entries(vorher)) { if (d) Object.defineProperty(globalThis, k, d); else delete globalThis[k]; }
  });
  await import(`./huelle.js?lauf=${encodeURIComponent(t.name)}`);
  return { knoten, weiter: () => rufe.filter((r) => r.endsWith("/weiter")).length, rufe, ruhe: (ms = 80) => new Promise((r) => echt(r, ms)) };
}

const AUFGABEN = [1, 2].map((nummer) => ({ nummer, task: { id: `a${nummer}`, type: "numeric", prompt: `Frage ${nummer}?`, presentation: {} } }));
const listenStand = (status, mehr = {}) => ({
  ablauf: "liste", aktuell: 1, wartend: 0, je_aufgabe: false, dokumente: {}, kursabgabe: null,
  aufgaben: status.map((s, i) => ({ nummer: i + 1, status: s, urteil: null, vorbewertung_id: null, meldung: null })), ...mehr,
});
const listenTurn = (mehr = {}) => ({
  session_id: "s1", session_revision: 1, state: "active", ablauf: "liste", task: AUFGABEN[0].task,
  progress: { completed: 0, total: 2 }, summary: null, ...mehr,
});
const ENDE = listenTurn({ state: "completed", task: null, progress: { completed: 2, total: 2 },
  summary: { attempted: 1, correct: 1, results: [{ ordinal: 1, score: 1, state: "correct" }] } });
const FERTIG = ["bestaetigt", "anderswo_erledigt"];

/** Brücke eines Listenkurses: `stand()` beantwortet /stand, `weiter()` beantwortet /weiter. */
const listenBruecke = ({ stand, weiter, offen = listenStand(["in_bewertung", "offen"], { wartend: 1 }) }) => (methode, pfad) => {
  if (pfad === "/kurse") return [200, [{ course_id: "k1", titel: "Kurs" }]];
  if (pfad.endsWith("/oeffnen")) {
    return [200, { kurs: { course_id: "k1", titel: "Kurs" }, begriffe: [], turn: listenTurn(), nummer: 1, flaeche: true,
      abgeschlossen: false, stand: offen, aufgaben: AUFGABEN }];
  }
  if (pfad.includes("/stand")) return [200, stand()];
  if (pfad.endsWith("/weiter")) return weiter();
  return [200, {}];
};

for (const [art, suche, jeAufgabe] of [["ohne je_aufgabe", "", false], ["je_aufgabe", "", true], ["Gruppe", "?gruppe=7", false]]) {
  test(`offene Seite geht selbst zum Kursende, wenn nichts mehr offen ist (${art})`, async (t) => {
    const s = await seiteLaden(t, listenBruecke({
      stand: () => listenStand(FERTIG, { je_aufgabe: jeAufgabe }),
      weiter: () => [200, { turn: ENDE, ...listenStand(FERTIG, { je_aufgabe: jeAufgabe }), nummer: 2, flaeche: true }],
    }), { suche });
    await s.ruhe();
    assert.equal(s.weiter(), 1);
    const karte = s.knoten.karte.textContent;
    assert.match(karte, /Kurs abgeschlossen/);
    assert.match(karte, /1 von 2 Aufgaben bearbeitet, 1 davon richtig, 1 anderswo erledigt\./);
    assert.match(karte, /Alle Aufgaben dieses Durchlaufs sind bearbeitet oder anderswo erledigt\./);
    assert.doesNotMatch(karte, /Sie haben alle Aufgaben/);
  });
}

test("offene Seite: eine Ablehnung führt zu keiner Schleife, erst die Aufgabenwahl versucht es erneut", async (t) => {
  // wartend 1: die Seite fragt weiter ab, jeder Stand sagt „nichts mehr offen“.
  const stand = () => listenStand(FERTIG, { wartend: 1 });
  const s = await seiteLaden(t, listenBruecke({
    stand, weiter: () => [409, { code: "session_state_conflict", meldung: "Diese Aufgabe ist schon bestätigt.", stand: stand() }],
  }));
  await s.ruhe(150);
  assert.ok(s.rufe.filter((r) => r.endsWith("/stand")).length > 3, "die Abfrage läuft weiter");
  assert.equal(s.weiter(), 1);
  s.knoten["aufgabe-vor"].hoerer.click();
  await s.ruhe(150);
  assert.equal(s.weiter(), 2);
});

test("offene Seite: auch ein Turn, der aktiv bleibt, wird nicht im Kreis geholt", async (t) => {
  const s = await seiteLaden(t, listenBruecke({
    stand: () => listenStand(FERTIG, { wartend: 1 }),
    weiter: () => [200, { turn: listenTurn(), ...listenStand(FERTIG, { wartend: 1 }), nummer: 2, flaeche: true }],
  }));
  await s.ruhe(150);
  assert.equal(s.weiter(), 1);
});

test("offene Seite: während „Kurs abgeben“ läuft nichts, danach einmal zum Kursende", async (t) => {
  let abfragen = 0;
  const lauf = (zustand) => ({ zustand, aktuell: 2, gesamt: 2, meldung: null });
  const s = await seiteLaden(t, listenBruecke({
    stand: () => { abfragen += 1; return listenStand(FERTIG, { je_aufgabe: true, kursabgabe: lauf(abfragen < 4 ? "laeuft" : "fertig") }); },
    weiter: () => [200, { turn: ENDE, ...listenStand(FERTIG, { je_aufgabe: true, kursabgabe: lauf("fertig") }), nummer: 2, flaeche: true }],
  }));
  await s.ruhe(150);
  assert.ok(abfragen >= 4);
  assert.equal(s.weiter(), 1);
  assert.equal(s.rufe.indexOf("POST /sitzungen/s1/weiter") > s.rufe.lastIndexOf("GET /sitzungen/s1/stand"), true);
});

test("offene Seite: solange noch eine Aufgabe offen ist, bleibt sie in der Aufgabe", async (t) => {
  const s = await seiteLaden(t, listenBruecke({
    stand: () => listenStand(["anderswo_erledigt", "offen"]), weiter: () => [500, {}],
  }));
  await s.ruhe();
  assert.equal(s.weiter(), 0);
});

for (const [art, sichern] of [
  ["gelungen", () => ({ ok: true })], ["abgelehnt", () => ({ ok: false, code: "fehler", grund: "x" })], ["ohne Antwort", () => null],
]) {
  test(`offene Seite: vor dem Wechsel zum Kursende wird die Fläche gesichert (${art})`, async (t) => {
    const s = await seiteLaden(t, listenBruecke({
      stand: () => listenStand(FERTIG),
      weiter: () => [200, { turn: ENDE, ...listenStand(FERTIG), nummer: 2, flaeche: true }],
    }), { sichern });
    await s.ruhe(150);
    assert.equal(s.weiter(), 1);
    const vorWeiter = s.rufe.slice(0, s.rufe.findIndex((r) => r.endsWith("/weiter")));
    assert.equal(vorWeiter.filter((r) => r === "SICHERN").length, 1);
    assert.ok(vorWeiter.indexOf("SICHERN") > vorWeiter.findIndex((r) => r.endsWith("/stand")), "erst, als nichts mehr offen war");
    assert.match(s.knoten.karte.textContent, /Kurs abgeschlossen/);
  });
}

for (const [art, ausfall] of [["502", () => [502, { meldung: "x" }]], ["ohne Antwort", () => { throw new TypeError("weg"); }]]) {
  test(`offene Seite: nach einem Ausfall (${art}) holt ein späterer Stand das Kursende`, async (t) => {
    let versuche = 0;
    const s = await seiteLaden(t, listenBruecke({
      stand: () => listenStand(FERTIG, { wartend: 1 }),
      weiter: () => { versuche += 1; return versuche < 3 ? ausfall() : [200, { turn: ENDE, ...listenStand(FERTIG), nummer: 2, flaeche: true }]; },
    }));
    await s.ruhe(200);
    assert.equal(s.weiter(), 3);
    assert.match(s.knoten.karte.textContent, /Kurs abgeschlossen/);
  });
}

test("offene Seite: bei dauerndem Ausfall höchstens ein Versuch je Stand, ohne neuen Stand keiner mehr", async (t) => {
  let abfragen = 0;
  // Auch ein Stand in der Fehlerantwort selbst löst nichts aus. Nach fünf Abfragen wartet nichts mehr: die Abfrage endet.
  const s = await seiteLaden(t, listenBruecke({
    stand: () => { abfragen += 1; return listenStand(FERTIG, { wartend: abfragen < 5 ? 1 : 0 }); },
    weiter: () => [503, { meldung: "x", stand: listenStand(FERTIG) }],
  }));
  await s.ruhe(250);
  const bisher = s.weiter();
  assert.ok(bisher >= 2 && bisher <= abfragen, `${bisher} Versuche bei ${abfragen} Abfragen`);
  await s.ruhe(100);
  assert.equal(s.weiter(), bisher);
});

test("offene Seite: wird während des Sicherns der Kurs gewechselt, geht nichts mehr zum Kursende", async (t) => {
  let geoeffnet = 0;
  const kurs = listenBruecke({ stand: () => listenStand(FERTIG), weiter: () => [200, { turn: ENDE, ...listenStand(FERTIG) }] });
  const s = await seiteLaden(t, (methode, pfad) => {
    const [status, daten] = kurs(methode, pfad);
    if (!pfad.endsWith("/oeffnen")) return [status, daten];
    geoeffnet += 1;
    return [status, geoeffnet === 1 ? daten : { ...daten, stand: listenStand(["offen", "offen"]) }];
  }, { sichern: () => { if (geoeffnet === 1) s.knoten.kurs.hoerer.change(); return null; } });
  await s.ruhe(150);
  assert.equal(geoeffnet, 2);
  assert.equal(s.weiter(), 0);
});

for (const [status, meldung, zeigt] of [
  [404, "Ihr Zugang zu diesem Kurs besteht nicht mehr. Öffnen Sie die Kursübersicht.", true],
  [403, "Ihr Zugang zu diesem Kurs besteht nicht mehr. Öffnen Sie die Kursübersicht.", true],
  [503, "Die Kursübersicht ist gerade nicht erreichbar. Bitte versuchen Sie es gleich noch einmal.", false],
]) {
  test(`offene Seite: ${status} auf den Stand ${zeigt ? "zeigt die Meldung und beendet die Abfrage" : "fragt still weiter"}`, async (t) => {
    const kurs = listenBruecke({ weiter: () => [500, {}] });
    const s = await seiteLaden(t, (methode, pfad) => (pfad.includes("/stand") ? [status, { meldung }] : kurs(methode, pfad)));
    const abfragen = () => s.rufe.filter((r) => r.endsWith("/stand")).length;
    await s.ruhe(150);
    assert.equal(s.knoten.banner.textContent, zeigt ? meldung : "");
    if (zeigt) assert.equal(abfragen(), 1);
    else assert.ok(abfragen() > 3, `${abfragen()} Abfragen`);
  });
}
