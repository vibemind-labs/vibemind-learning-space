import test from "node:test";
import assert from "node:assert/strict";
import { copyFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { etiketten, kaertchenPaar, kaertchenStart, kaertchenTippen } from "./aufgabe.js";
import {
  antwortzeile, antwortzeileBlock, aufgabeZeichnen, bildquelleZeile, el, fallBlock, kaertchenTeile, mitFokusErsetzen, setzeText,
} from "./karte.js";

// ---- Ersatz-Dokument: nur, was karte.js nutzt ------------------------------------------------------
class Knoten {
  constructor(tag) {
    Object.assign(this, { tag, kinder: [], attribute: {}, lauscher: {}, dataset: {}, style: {}, className: "", html: null });
  }
  append(...kinder) { this.kinder.push(...kinder); }
  replaceChildren(...kinder) { this.kinder = kinder; this.html = null; }
  setAttribute(name, wert) { this.attribute[name] = wert; }
  addEventListener(art, tut) { (this.lauscher[art] ??= []).push(tut); }
  loese(art) { for (const tut of this.lauscher[art] ?? []) tut({ target: this }); }
  focus() { document.activeElement = this; }
  contains(knoten) { return knoten === this || this.kinder.some((k) => k instanceof Knoten && k.contains(knoten)); }
  querySelectorAll(tag) { return alle(this.kinder, (k) => k.tag === tag); }
  set textContent(text) { this.kinder = [String(text)]; this.html = null; }
  get textContent() { return this.html ?? this.kinder.map((k) => (k instanceof Knoten ? k.textContent : String(k))).join(""); }
  set innerHTML(html) { this.kinder = []; this.html = html; }
}
globalThis.document = { createElement: (tag) => new Knoten(tag), activeElement: null, compatMode: "CSS1Compat" };

function alle(knoten, passt) {
  return knoten.flatMap((k) => (k instanceof Knoten ? [...(passt(k) ? [k] : []), ...alle(k.kinder, passt)] : []));
}
const mitTag = (knoten, tag) => alle(knoten, (k) => k.tag === tag);
const mitKlasse = (knoten, klasse) => alle(knoten, (k) => k.className.split(" ").includes(klasse));
const text = (knoten) => knoten.map((k) => k.textContent).join("\n");

// Das KaTeX der Seite (UMD), nicht nachgestellt.
const katexModul = { exports: {} };
new Function("module", "exports", readFileSync(new URL("./katex/katex.min.js", import.meta.url), "utf8"))(katexModul, katexModul.exports);
const katex = katexModul.exports;

const FAELLE = JSON.parse(readFileSync(new URL("../../tests/huelle/ansicht_faelle.json", import.meta.url), "utf8"));
const ZEILEN = JSON.parse(readFileSync(new URL("../../tests/huelle/antwortzeile_faelle.json", import.meta.url), "utf8"));
const UMGEBUNG = { katex, route: "/lernsequenz-medien/" };
const BOESE = '<img src=x onerror="alert(1)">';
const nichts = { tippen: () => {}, paar: () => {} };

// ---- Bausteine ----------------------------------------------------------------------------------------
test("el: Klasse, Text, Lauscher, Wahrheitswerte; leere Kinder fallen weg", () => {
  let geklickt = 0;
  const k = el("button", { class: "a b", text: "Los", onclick: () => { geklickt += 1; }, disabled: true, hidden: false, title: null }, null, "!");
  k.loese("click");
  assert.equal(geklickt, 1);
  assert.deepEqual([k.tag, k.className, k.textContent, k.attribute], ["button", "a b", "Los!", { disabled: "" }]);
});

test("setzeText: ohne Mathe reiner Text, mit Mathe KaTeX, ohne KaTeX Klartext", () => {
  assert.deepEqual(setzeText(el("p"), "5 $ und 6 $", false, katex).kinder, ["5 $ und 6 $"]);
  assert.match(setzeText(el("p"), "Es sei $x^2$.", true, katex).html, /^Es sei <span class="katex">/);
  const ohne = setzeText(el("p"), "Es sei $x^2$.", true, undefined);
  assert.deepEqual([ohne.html, ohne.textContent], [null, "Es sei x²."]);
  assert.equal(setzeText(el("p"), undefined, false).textContent, "");
});

test("setzeText: HTML im Text bleibt Text, auch neben Formeln", () => {
  assert.deepEqual(setzeText(el("p"), BOESE, false, katex).kinder, [BOESE]);
  const mitFormel = setzeText(el("p"), `${BOESE} $x$`, true, katex).html;
  assert.ok(mitFormel.startsWith("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;") && !mitFormel.includes("<img"));
});

test("fallBlock: aufklappbarer Fall, ohne Fall null", () => {
  const block = fallBlock({ presentation: { fall: `Ein Betrieb ${BOESE}` } }, UMGEBUNG);
  assert.deepEqual([block.tag, block.className, block.textContent], ["details", "fall", `FallEin Betrieb ${BOESE}`]);
  assert.match(fallBlock({ presentation: { fall: "$x$", math: true } }, UMGEBUNG).textContent, /class="katex"/);
  for (const task of [{}, { presentation: { fall: "  " } }, { presentation: { fall: 7 } }]) assert.equal(fallBlock(task, UMGEBUNG), null);
});

// Dieselben Beispiele prüfen das Brett (tests/huelle/test_tafel.py).
test("antwortzeile: Satz mit Lücke und Beschriftung wie auf dem Brett, sonst nichts", () => {
  const faelle = [
    ...Object.entries(FAELLE).map(([name, task]) => ({ name, task, zeile: ZEILEN.ansicht[name] ?? "" })),
    ...ZEILEN.weitere,
  ];
  for (const { name, task, zeile } of faelle) {
    assert.equal(antwortzeile(task), zeile, name);
    const block = antwortzeileBlock(task, { ...UMGEBUNG, katex: undefined });
    if (!zeile) assert.equal(block, null, name);
    else assert.ok(block.tag === "p" && block.textContent.includes("___") && !block.textContent.includes("{{"), name);
  }
  assert.equal(antwortzeile({ type: "fill_in" }), "");
  assert.equal(antwortzeile({ type: "numeric", presentation: { unit: 7 } }), "");
});

test("antwortzeileBlock: Lücke in der Formel als Strich, ohne KaTeX als Klartext, HTML bleibt Text", () => {
  const block = antwortzeileBlock(FAELLE.fill_in_formel, UMGEBUNG);
  assert.ok(block.html.includes("\\underline{\\qquad}") && !block.html.includes("___"));
  assert.equal(antwortzeileBlock(FAELLE.fill_in_formel, { ...UMGEBUNG, katex: undefined }).textContent, "Es gilt f'(x) = ___ + 0.");
  // Geklammert bleibt die Lücke auch als Hochzahl oder Zähler gültiges TeX, hier wie in der Ansicht.
  for (const template of ["$x^{{a}}$", "$\\frac{{a}}{2}$", "$x_{{a}}$"]) {
    const task = { type: "fill_in", presentation: { template, math: true } };
    assert.match(antwortzeileBlock(task, UMGEBUNG).html, /class="katex"/, template);
    assert.match(satz(zeichnen(task)).textContent, /class="katex"/, template);
  }
  assert.deepEqual(antwortzeileBlock({ type: "numeric", presentation: { unit: BOESE } }, UMGEBUNG).kinder, [`${BOESE} ___`]);
  assert.ok(!antwortzeileBlock({ type: "numeric", presentation: { unit: BOESE, math: true } }, UMGEBUNG).html.includes("<img"));
});

test("huelle.js: die Zeile steht in der Karte zwischen Aufgabentext und Fall", () => {
  const js = readFileSync(new URL("./huelle.js", import.meta.url), "utf8");
  assert.match(js, /task\.prompt, math\),\s+antwortzeileBlock\(task, umgebung\(\)\),\s+fallBlock\(task, umgebung\(\)\),\s+\/\/[^\n]+\s+bildquelleZeile/);
});

test("bildquelleZeile: Angabe mit Verweis in neuem Fenster, ohne Quelle null", () => {
  const zeile = bildquelleZeile(FAELLE.open_bild);
  assert.equal(zeile.textContent, "Bild: Beispielbild, Beispielperson, CC BY 4.0, Wikimedia Commons (Quelle)");
  const [verweis] = mitTag([zeile], "a");
  assert.deepEqual(verweis.attribute, {
    href: "https://commons.wikimedia.org/wiki/File:Beispielbild.png", target: "_blank", rel: "noopener noreferrer",
  });
  assert.equal(bildquelleZeile(FAELLE.code), null);
});

test("kaertchenTeile: Knöpfe in der Reihenfolge der Etiketten, Tippen meldet das Etikett", () => {
  const task = FAELLE.multiple_choice;
  const getippt = [];
  const zustand = kaertchenTippen(task, kaertchenStart(task), "B");
  const teile = kaertchenTeile(task, zustand, UMGEBUNG, { ...nichts, tippen: (e) => getippt.push(e) });
  const knoepfe = mitTag(teile, "button");
  assert.deepEqual(knoepfe.map((k) => k.textContent), ["A) Fünf", "B) Zwei", "C) Vier", "D) Drei"]);
  assert.deepEqual(knoepfe.map((k) => k.dataset.fokus), Object.keys(etiketten(task).optionen));
  assert.deepEqual(knoepfe.map((k) => k.attribute["aria-pressed"]), ["false", "true", "false", "false"]);
  knoepfe[2].loese("click");
  assert.deepEqual(getippt, ["C"]);
  assert.ok(!text(teile).includes("abgeben"));
});

test("kaertchenTeile: Reihenfolge zeigt den Platz der getippten Kärtchen", () => {
  const task = FAELLE.ordering;
  const zustand = ["C", "A"].reduce((zu, e) => kaertchenTippen(task, zu, e), kaertchenStart(task));
  const knoepfe = mitTag(kaertchenTeile(task, zustand, UMGEBUNG, nichts), "button");
  assert.deepEqual(knoepfe.map((k) => text(mitKlasse([k], "kaertchen-nr"))), ["2", "", "1", ""]);
});

test("kaertchenTeile: Zuordnung mit einer Zeile je linkem Eintrag und der Legende rechts", () => {
  const task = FAELLE.matching;
  const paare = [];
  const teile = kaertchenTeile(task, kaertchenPaar(kaertchenStart(task), "2", "C"), UMGEBUNG,
    { ...nichts, paar: (links, rechts) => paare.push([links, rechts]) });
  assert.deepEqual(mitKlasse(teile, "kaertchen-links").map((k) => k.textContent), ["1) Pferd", "2) Kuh", "3) Schaf"]);
  assert.deepEqual(mitTag(teile, "li").map((k) => k.textContent), ["A) Lamm", "B) Fohlen", "C) Kalb"]);
  const knoepfe = mitTag(teile, "button");
  assert.equal(knoepfe.length, 9);
  assert.deepEqual(knoepfe.filter((k) => k.attribute["aria-pressed"] === "true").map((k) => k.dataset.fokus), ["2-C"]);
  knoepfe[1].loese("click");
  assert.deepEqual(paare, [["1", "B"]]);
});

test("mitFokusErsetzen: der Tastaturfokus bleibt auf demselben Knopf", () => {
  const knopf = (fokus) => { const k = el("button"); k.dataset.fokus = fokus; return k; };
  const box = el("section", {}, knopf("A"), knopf("B"));
  box.kinder[1].focus();
  const neu = [knopf("A"), knopf("B")];
  mitFokusErsetzen(box, neu);
  assert.equal(document.activeElement, neu[1]);
  // Liegt der Fokus außerhalb, holt der Neubau ihn nicht her.
  const fremd = el("button");
  fremd.focus();
  mitFokusErsetzen(box, [knopf("A"), knopf("B")]);
  assert.equal(document.activeElement, fremd);
});

// ---- Die ganze Aufgabe für die Ansicht -----------------------------------------------------------------
const zeichnen = (task, umgebung = UMGEBUNG) => aufgabeZeichnen(task, umgebung);
const satz = (teile) => mitKlasse(teile, "luecke")[0];
const VORSCHAU = "Vorschau – nichts wird gespeichert.";

for (const [name, task] of Object.entries(FAELLE)) {
  test(`Ansicht ${name}: beginnt mit dem Aufgabentext, endet mit dem Vorschau-Satz, ohne Abgeben`, () => {
    const teile = zeichnen(task);
    assert.equal(teile[0].className, "aufgabe");
    assert.equal(teile[0].textContent, setzeText(el("p"), task.prompt, task.presentation.math === true, katex).textContent);
    assert.equal(teile.at(-1).textContent, VORSCHAU);
    assert.ok(!/abgeben/i.test(text(teile)));
    assert.ok(alle(teile, () => true).every((k) => !["form", "iframe", "script"].includes(k.tag) && k.attribute.type !== "submit"));
  });
}

test("Ansicht: Antippen eines Kärtchens ändert aria-pressed und hält den Fokus", () => {
  const gedrueckt = (teile) => mitTag(teile, "button").filter((k) => k.attribute["aria-pressed"] === "true").map((k) => k.dataset.fokus);
  const tippe = (teile, fokus) => {
    const knopf = mitTag(teile, "button").find((k) => k.dataset.fokus === fokus);
    knopf.focus();
    knopf.loese("click");
  };
  const folgen = { single_choice: [["A", "B"], ["B"]], multiple_choice: [["A", "C", "A"], ["C"]],
    ordering: [["B", "A"], ["A", "B"]], matching: [["1-B", "2-A", "1-B"], ["2-A"]] };
  for (const [name, [folge, am_ende]] of Object.entries(folgen)) {
    const teile = zeichnen(FAELLE[name]);
    assert.deepEqual(gedrueckt(teile), []);
    for (const fokus of folge) tippe(teile, fokus);
    assert.deepEqual(gedrueckt(teile), am_ende, name);
    assert.equal(document.activeElement.dataset.fokus, folge.at(-1));
    assert.ok(mitTag(teile, "button").includes(document.activeElement));
  }
});

test("Ansicht: Bilder der Zuordnung tragen das Etikett der Lernfläche", () => {
  const task = FAELLE.matching_graphen;
  const bilder = mitTag(zeichnen(task), "figure");
  const { links, rechts } = etiketten(task);
  const eintrag = (id) => [...task.presentation.left, ...task.presentation.right].find((e) => e.id === id);
  const soll = [...Object.entries(links), ...Object.entries(rechts)].map(([e, id]) => [`${e}) ${eintrag(id).label}`, eintrag(id).image]);
  assert.deepEqual(bilder.map((b) => [text(mitTag([b], "figcaption")), mitTag([b], "img")[0].attribute.src]), soll);
  assert.equal(soll[0][0], "1) Graph A");
  assert.equal(soll[3][0], "A) Graph 1");
});

test("Ansicht: Bilder nur von der eigenen Medienroute", () => {
  const p = { ...FAELLE.open_bild.presentation, image: "https://evil.example/x.png" };
  assert.deepEqual(mitTag(zeichnen({ ...FAELLE.open_bild, presentation: p }), "img"), []);
  assert.deepEqual(mitTag(zeichnen(FAELLE.open_bild, { katex, route: "/lernen/api/medien/" }), "img"), []);
});

test("Ansicht fill_in: gezeichnetes Fenster mit der Eingabe im Kasten, gespiegelte Kästen folgen", () => {
  const p = FAELLE.fill_in_fenster.presentation;
  const teile = zeichnen({ ...FAELLE.fill_in_fenster, presentation: { ...p, more: [{ x: 56, y: 12, w: 28, h: 24 }] } });
  const [fenster] = mitKlasse(teile, "fenster");
  assert.equal(fenster.style.aspectRatio, "560 / 96");
  assert.equal(mitTag([fenster], "img")[0].attribute.src, p.image);
  const [feld] = mitTag([fenster], "input");
  assert.equal(feld.style.left, `${(218 / 560) * 100}%`);
  const [spiegel] = mitKlasse([fenster], "fenster-spiegel");
  assert.equal(spiegel.style.left, "10%");
  feld.value = "cd";
  feld.loese("input");
  assert.equal(spiegel.textContent, "cd");
  assert.equal(satz(teile), undefined);
});

test("Ansicht fill_in ohne Bild: der Satz mit einem Feld an der Lücke", () => {
  const p = satz(zeichnen(FAELLE.fill_in_ohne_fenster));
  assert.deepEqual(p.kinder.map((k) => (k.tag === "input" ? "[Feld]" : k.textContent)), ["Eine Woche hat ", "[Feld]", " Tage."]);
  // Dieselbe Lücke ein zweites Mal: ein Feld genügt.
  const zwei = zeichnen({ ...FAELLE.fill_in_ohne_fenster, presentation: { template: "{{a}} und {{a}}" } });
  assert.deepEqual(satz(zwei).kinder.map((k) => (k.tag === "input" ? "[Feld]" : k.textContent ?? k)), ["[Feld]", " und ", "___"]);
});

test("Ansicht fill_in: steht die Lücke in einer Formel, bleibt die Formel ganz und das Feld steht darunter", () => {
  const teile = zeichnen(FAELLE.fill_in_formel);
  const p = satz(teile);
  assert.deepEqual(mitTag([p], "input"), []);
  assert.equal(p.textContent.match(/class="katex"/g).length, 1);
  assert.ok(p.textContent.includes("\\underline{\\qquad}") && !p.textContent.includes("{{"));
  const felder = mitTag(teile, "input");
  assert.equal(felder.length, 1);
  assert.ok(teile.findIndex((k) => k.contains(felder[0])) > teile.indexOf(p));
  // Ohne KaTeX lesbarer Klartext statt TeX-Resten.
  assert.equal(satz(zeichnen(FAELLE.fill_in_formel, { ...UMGEBUNG, katex: undefined })).textContent, "Es gilt f'(x) = ___ + 0.");
});

test("Ansicht fill_in ohne KaTeX: Leerzeichen neben der Lücke bleiben", () => {
  const task = { ...FAELLE.fill_in_formel, presentation: { template: "Es gilt $x^2$ = {{a}} für  alle $x$.", math: true } };
  const p = satz(zeichnen(task, { ...UMGEBUNG, katex: undefined }));
  assert.deepEqual(p.kinder.map((k) => (k.tag === "input" ? "[Feld]" : k.textContent)), ["Es gilt x² = ", "[Feld]", " für alle x."]);
  const nurLeer = zeichnen({ ...task, presentation: { template: "{{a}} {{a}}", math: true } }, { ...UMGEBUNG, katex: undefined });
  assert.equal(satz(nurLeer).textContent, " ___");
});

test("Ansicht numeric: Beschriftung und Zahlenfeld", () => {
  const [zeile] = mitKlasse(zeichnen(FAELLE.numeric), "zahl");
  assert.deepEqual(zeile.kinder.map((k) => k.tag), ["span", "input"]);
  assert.equal(zeile.textContent, "x =");
  // Die Beschriftung benennt das Feld; ein aria-label verdeckte sie.
  assert.equal(zeile.kinder[1].attribute["aria-label"], undefined);
  for (const presentation of [{}, { unit: "" }, { unit: "  " }]) {
    const [ohne] = mitKlasse(zeichnen({ ...FAELLE.numeric, presentation }), "zahl");
    assert.deepEqual(ohne.kinder.map((k) => k.tag), ["input"]);
    assert.equal(ohne.kinder[0].attribute["aria-label"], "Zahl eingeben");
  }
});

test("Ansicht open und case: Bild mit Quelle, Fall, Namen der Vorlage und der Satz zur Fläche", () => {
  const offen = zeichnen(FAELLE.open_bild);
  assert.equal(mitTag(offen, "img")[0].attribute.src, FAELLE.open_bild.presentation.image);
  assert.match(text(offen), /Beispielperson, CC BY 4\.0.*\n.*Lernende antworten auf der Fläche\./);
  const fall = zeichnen(FAELLE.case_vorlage);
  assert.equal(mitTag(fall, "details").length, 1);
  assert.deepEqual(mitTag(fall, "li").map((k) => k.textContent), FAELLE.case_vorlage.presentation.vorlage_felder);
  assert.ok(text(fall).includes("Lernende antworten auf der Fläche."));
});

test("Ansicht penecho_canvas: Lernende zeichnen auf der Fläche", () => {
  const inhalt = text(zeichnen(FAELLE.penecho_canvas));
  assert.ok(inhalt.includes("Lernende zeichnen auf der Fläche.") && !inhalt.includes("Lernende antworten"));
});

test("Ansicht code: Sprache, Startcode im Feld, erlaubte Zusätze, Ausführen erst auf der Fläche", () => {
  const teile = zeichnen(FAELLE.code);
  const [feld] = mitTag(teile, "textarea");
  assert.equal(feld.value, "zahl = int(input())\n");
  const inhalt = text(teile);
  for (const satz of ["Sprache: Python", "Erlaubte Zusätze: Pakete laden (numpy, matplotlib) und Übungsdaten lesen.",
    "Ausführen geht erst auf der Fläche."]) assert.ok(inhalt.includes(satz), satz);
  assert.deepEqual(mitTag(teile, "button"), []);
  const ohne = text(zeichnen({ ...FAELLE.code, presentation: { sprache: "javascript", startcode: "" } }));
  assert.ok(ohne.includes("Sprache: JavaScript") && !ohne.includes("Erlaubte Zusätze"));
});

test("HTML im Text bleibt Text", () => {
  const eintraege = [{ id: "a", label: BOESE }, { id: "b", label: "$x$" }];
  const faelle = (math) => [
    { type: "single_choice", prompt: BOESE, options: eintraege, presentation: { fall: BOESE, math } },
    { type: "matching", prompt: BOESE, options: [], presentation: { left: eintraege, right: [{ id: "c", label: BOESE }], math } },
    { type: "fill_in", prompt: BOESE, presentation: { template: `${BOESE} {{a}} ${BOESE}`, math } },
    { type: "numeric", prompt: BOESE, presentation: { unit: BOESE, math } },
    { type: "case", prompt: BOESE, presentation: { vorlage: "matrix", vorlage_felder: [BOESE], math } },
    { type: "code", prompt: BOESE, presentation: { sprache: "python", startcode: BOESE, math } },
  ];
  for (const math of [false, true]) {
    for (const task of faelle(math)) {
      const knoten = alle(zeichnen(task), () => true);
      // Als HTML gesetzt wird nur, was `formel` maskiert hat; alles andere steht als Text im Dokument.
      for (const k of knoten) if (k.html !== null) assert.ok(math && !k.html.includes("<img"), `${task.type}: ${k.html}`);
      assert.deepEqual(knoten.filter((k) => k.tag === "img"), []);
      assert.ok(knoten.some((k) => (math ? k.html?.includes("&lt;img") : k.kinder.includes(BOESE))), task.type);
    }
  }
});

// ---- ansicht.js, neben karte.js und aufgabe.js gelegt wie beim Ausliefern --------------------------------------
test("ansicht.js: zeichnet die Aufgabe der Seite und meldet nur Typ und Höhe an das einbettende Fenster", async () => {
  const ordner = mkdtempSync(join(tmpdir(), "ansicht-"));
  try {
    writeFileSync(join(ordner, "package.json"), '{ "type": "module" }');
    for (const datei of ["../ansicht/ansicht.js", "./karte.js", "./aufgabe.js"]) {
      copyFileSync(new URL(datei, import.meta.url), join(ordner, datei.split("/").at(-1)));
    }
    const daten = el("script", { text: JSON.stringify(FAELLE.matching_graphen) });
    const karte = el("main");
    const gemeldet = [];
    let beobachter;
    let hoehe = 400.2;
    document.getElementById = (id) => ({ aufgabe: daten, karte })[id];
    document.documentElement = { getBoundingClientRect: () => ({ height: hoehe }) };
    globalThis.window = { katex, parent: { postMessage: (...was) => gemeldet.push(was) } };
    globalThis.ResizeObserver = class {
      constructor(tut) { beobachter = { tut }; }
      observe(knoten) { beobachter.knoten = knoten; }
    };
    const seite = pathToFileURL(join(ordner, "ansicht.js")).href;
    await import(seite);
    assert.equal(mitTag([karte], "img").length, 6); // die Medienroute der Ansicht
    assert.deepEqual(gemeldet, [[{ typ: "werkstatt-ansicht-hoehe", hoehe: 401 }, "*"]]);
    assert.equal(beobachter.knoten, document.documentElement);
    hoehe = 250;
    beobachter.tut();
    assert.deepEqual(gemeldet.at(-1), [{ typ: "werkstatt-ansicht-hoehe", hoehe: 250 }, "*"]);
    // Wer prüft, soll den Fall gleich sehen: hier steht er offen, auf der Lernfläche klappt man ihn auf.
    const mitFall = { ...FAELLE.single_choice, presentation: { fall: "Ein Betrieb hat zwölf Standorte." } };
    assert.equal(fallBlock(mitFall, UMGEBUNG).open, undefined);
    daten.textContent = JSON.stringify(mitFall);
    await import(`${seite}?fall`);
    assert.deepEqual(mitKlasse([karte], "fall").map((k) => [k.open, k.textContent]), [[true, "FallEin Betrieb hat zwölf Standorte."]]);
    // Seite mit nur einem Satz (abgelaufen, nicht lesbar): nichts zu zeichnen, die Höhe kommt trotzdem.
    document.getElementById = () => null;
    hoehe = 60;
    await import(`${seite}?satz`);
    assert.deepEqual(gemeldet.at(-1), [{ typ: "werkstatt-ansicht-hoehe", hoehe: 60 }, "*"]);
  } finally {
    rmSync(ordner, { recursive: true, force: true });
  }
});
