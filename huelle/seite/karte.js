// Zeichenbausteine einer Aufgabe: die Karte der Lernfläche (huelle.js) und die eingebettete Ansicht der Werkstatt
// (../ansicht/ansicht.js) zeichnen damit gleich. `umgebung`: { katex, route }, das KaTeX und die Medienroute der Seite.
import {
  bildAus, bildquelleAus, CODE_SPRACHEN, codeObergrenze, codeVorgabe, DOLLAR, etiketten, fensterAus, fokusZiel, formel,
  KAERTCHEN_TYPEN, kaertchenPaar, kaertchenStart, kaertchenTippen, klartext, ohneLeere, prozent, zusaetzeHinweis,
} from "./aufgabe.js";

const TEXT = {
  fall: "Fall",
  kaertchenHinweis: "Antippen statt schreiben – oder weiter mit dem Stift auf der Fläche.",
  antworten: "Lernende antworten auf der Fläche.",
  zeichnen: "Lernende zeichnen auf der Fläche.",
  ausfuehren: "Ausführen geht erst auf der Fläche.",
  vorlage: "Auf der Fläche steht eine Vorlage mit diesen Feldern:",
  vorschau: "Vorschau – nichts wird gespeichert.",
};
const SHELLS = { powershell: "Windows PowerShell", cmd: "Windows CMD", unix: "macOS / Linux" };

const istMathe = (task) => task.presentation?.math === true;

export function el(tag, eigenschaften = {}, ...kinder) {
  const knoten = document.createElement(tag);
  for (const [k, v] of Object.entries(eigenschaften)) {
    if (k === "class") knoten.className = v;
    else if (k === "text") knoten.textContent = v;
    else if (k.startsWith("on")) knoten.addEventListener(k.slice(2), v);
    else if (v === true) knoten.setAttribute(k, "");
    else if (v !== false && v != null) knoten.setAttribute(k, String(v));
  }
  for (const kind of kinder) if (kind != null) knoten.append(kind);
  return knoten;
}

export function setzeText(knoten, text, mathe, katex) {
  if (!mathe) {
    knoten.textContent = String(text ?? "");
    return knoten;
  }
  const r = formel(text, katex);
  if (r.html !== undefined) knoten.innerHTML = r.html; // KaTeX-Ausgabe, Rest maskiert
  else knoten.textContent = r.text;
  return knoten;
}

/** Der vollständige Fall (das Brett zeigt ihn nur gekürzt) als aufklappbarer Block unter dem Aufgabentext. */
export function fallBlock(task, umgebung) {
  const fall = task.presentation?.fall;
  if (typeof fall !== "string" || !fall.trim()) return null;
  return el("details", { class: "fall" }, el("summary", { text: TEXT.fall }),
    setzeText(el("p"), fall, istMathe(task), umgebung.katex));
}

// Eine Lücke der Vorlage; zum Vergleich mit dem Aufgabentext jede Schreibweise einer Lücke, dann Wörter und Zeichen
// ohne Leerraum, „$“ und Klammern der Formeln.
const LUECKE = /\{\{[^{}]+\}\}/g;
const LUECKE_JEDE = /\{\{[^{}]+\}\}|(?:\\?_\s*){2,}|\\underline\s*\{\s*(?:\\q?quad\s*|\\hspace\*?\s*\{[^{}]*\}\s*)+\}|…|\.{3,}/g;
const WORT = /[\p{L}\p{N}]+|_+|[^\s${}]/gu;
// Direkt vor der Beschriftung einer Zahl heißt es: sie ist dort Teil eines Terms („3\cdot x =“, „2 x =“).
const FAKTOR_DAVOR = /(?:^| )(?:\p{Nd}+|[-+*/^·×÷−±∓⋅]|\\ (?:cdot|times|div|pm|mp|ast))$/u;
const vergleichbar = (text) => ` ${(text.replace(LUECKE_JEDE, " ___ ").match(WORT) ?? []).join(" ")} `;
function stehtInDerAufgabe(zeile, prompt, zahl) {
  const [gesucht, text] = [vergleichbar(zeile), vergleichbar(prompt)];
  let stelle = text.indexOf(gesucht);
  while (stelle >= 0 && zahl && FAKTOR_DAVOR.test(text.slice(0, stelle))) stelle = text.indexOf(gesucht, stelle + 1);
  return stelle >= 0;
}
// Lücken in Formeln als „{___}“: geklammert bleibt „x^{{a}}“ gültiges TeX.
const formelLuecken = (vorlage) => vorlage.replace(DOLLAR, (f) => f.replace(LUECKE, "{___}"));

/**
 * Der Satz eines Lückentexts ohne gezeichnetes Fenster oder die Beschriftung einer Zahl, jede Lücke als „___“; leer,
 * wenn es keine gibt oder die Zeile schon in der Aufgabe steht. Dieselbe Zeile wie auf dem Brett (tafel.py
 * `antwortzeile`); gemeinsame Fälle: tests/huelle/antwortzeile_faelle.json.
 */
export function antwortzeile(task) {
  const { template, unit, image } = task.presentation ?? {};
  let zeile = "";
  if (task.type === "fill_in" && !image && typeof template === "string") {
    const mitStrich = (istMathe(task) ? formelLuecken(template) : template).replace(LUECKE, "___");
    if (mitStrich !== template) zeile = mitStrich.trim();
  } else if (task.type === "numeric" && typeof unit === "string" && unit.trim()) {
    zeile = `${unit.trim()} ___`;
  }
  return stehtInDerAufgabe(zeile, String(task.prompt ?? ""), task.type === "numeric") ? "" : zeile;
}

/** Die `antwortzeile` als Absatz unter dem Aufgabentext der Karte; ohne Zeile null. */
export function antwortzeileBlock(task, { katex }) {
  const zeile = antwortzeile(task);
  return zeile ? setzeSatz(el("p", { class: "aufgabe antwortzeile" }), zeile, istMathe(task), katex) : null;
}

/** Urheber und Lizenz zum Bild der Aufgabe, mit Verweis auf die Dateiseite. */
export function bildquelleZeile(task) {
  const quelle = bildquelleAus(task);
  if (!quelle) return null;
  return el("p", { class: "hinweistext bildquelle" }, quelle.text,
    quelle.href ? " " : null,
    quelle.href ? el("a", { href: quelle.href, target: "_blank", rel: "noopener noreferrer", text: "(Quelle)" }) : null);
}

/**
 * Der Inhalt der Kärtchen zum Zustand (`kaertchenStart`), ohne Knopf zum Abgeben. `tippen(etikett)` und
 * `paar(links, rechts)` melden die Auswahl. Wirft wie `etiketten` bei mehr als 26 Einträgen.
 */
export function kaertchenTeile(task, zustand, umgebung, { tippen, paar }) {
  const et = etiketten(task);
  const text = (knoten, inhalt) => setzeText(knoten, inhalt, istMathe(task), umgebung.katex);
  const eintraege = (liste) => (Array.isArray(liste) ? liste : []);
  const labelZu = (liste, id) => eintraege(liste).find((e) => e?.id === id)?.label ?? "";
  const knopf = (fokus, gedrueckt, onclick) => {
    const k = el("button", { type: "button", class: "kaertchen-knopf", "aria-pressed": gedrueckt ? "true" : "false", onclick });
    k.dataset.fokus = fokus;
    return k;
  };
  const teile = [el("p", { class: "hinweistext", text: TEXT.kaertchenHinweis })];
  if (task.type === "matching") {
    const { left, right } = task.presentation ?? {};
    for (const [nr, id] of Object.entries(et.links)) {
      const reihe = el("div", { class: "kaertchen-reihe" });
      for (const b of Object.keys(et.rechts)) {
        const k = knopf(`${nr}-${b}`, zustand.paare[nr] === b, () => paar(nr, b));
        k.append(b);
        reihe.append(k);
      }
      teile.push(el("div", { class: "kaertchen-zeile" },
        text(el("p", { class: "kaertchen-links" }), `${nr}) ${labelZu(left, id)}`), reihe));
    }
    const legende = el("ul", { class: "kaertchen-legende" });
    for (const [b, id] of Object.entries(et.rechts)) legende.append(text(el("li"), `${b}) ${labelZu(right, id)}`));
    teile.push(legende);
    return teile;
  }
  const reihe = el("div", { class: "kaertchen-reihe" });
  for (const [b, id] of Object.entries(et.optionen)) {
    const k = knopf(b, zustand.wahl.includes(b), () => tippen(b));
    const nr = task.type === "ordering" ? zustand.wahl.indexOf(b) + 1 : 0;
    if (nr) k.append(el("span", { class: "kaertchen-nr", text: String(nr) }));
    k.append(text(el("span"), `${b}) ${labelZu(task.options, id)}`));
    reihe.append(k);
  }
  teile.push(reihe);
  return teile;
}

/** Jeder Tipp baut die Knöpfe neu: den fokussierten Knopf merken und danach wieder fokussieren. */
export function mitFokusErsetzen(box, teile) {
  const fokus = box.contains(document.activeElement) ? document.activeElement?.dataset?.fokus : null;
  box.replaceChildren(...teile);
  fokusZiel(box.querySelectorAll("button"), fokus)?.focus();
}

// ---- Die ganze Aufgabe für die Ansicht der Werkstatt -----------------------------------------------------

/** Die Aufgabe, wie Lernende sie sehen, bedienbar, aber ohne Abgeben; der Zustand lebt nur in den Knoten. */
export function aufgabeZeichnen(task, umgebung) {
  const fenster = task.type === "fill_in" ? fensterAus(task.presentation, umgebung.route) : null;
  return ohneLeere(
    setzeText(el("p", { class: "aufgabe" }), task.prompt, istMathe(task), umgebung.katex),
    fallBlock(task, umgebung),
    ...(fenster ? [] : bilder(task, umgebung)),
    bildquelleZeile(task),
    ...antwortTeile(task, fenster, umgebung),
    el("p", { class: "hinweistext vorschau", text: TEXT.vorschau }));
}

function antwortTeile(task, fenster, umgebung) {
  if (KAERTCHEN_TYPEN.has(task.type)) return [kaertchenFeld(task, umgebung)];
  switch (task.type) {
    case "fill_in":
      return fenster ? [fensterFeld(fenster, task.presentation.shell)] : satzMitLuecke(task, umgebung);
    case "numeric":
      return [zahlFeld(task, umgebung)];
    case "code":
      return codeTeile(task);
    default: // open, case, penecho_canvas
      return [...vorlageTeile(task, umgebung),
        el("p", { class: "hinweistext", text: task.type === "penecho_canvas" ? TEXT.zeichnen : TEXT.antworten })];
  }
}

// Reihenfolge und Beschriftung wie auf der Fläche (bruecke.py `_aufgabenbilder`): Hauptbild, linke, rechte Einträge.
function bilder(task, { katex, route }) {
  const p = task.presentation ?? {};
  const bild = (wert, alt) => {
    const b = bildAus(wert, route);
    return b && el("img", { class: "bild", src: b.src, width: b.width, height: b.height, alt });
  };
  const teile = [bild(p, "Bild zur Aufgabe")];
  if (task.type === "matching") {
    const { links, rechts } = etiketten(task);
    for (const [tabelle, eintraege] of [[links, p.left], [rechts, p.right]]) {
      for (const [etikett, id] of Object.entries(tabelle)) {
        const eintrag = eintraege.find((e) => e?.id === id);
        const schild = `${etikett}) ${eintrag?.label ?? ""}`;
        const knoten = bild(eintrag, schild);
        if (knoten) {
          teile.push(el("figure", { class: "schildbild" },
            setzeText(el("figcaption"), schild, istMathe(task), katex), knoten));
        }
      }
    }
  }
  return ohneLeere(...teile);
}

function kaertchenFeld(task, umgebung) {
  const box = el("section", { class: "kaertchen", "aria-label": "Kärtchen" });
  let zustand = kaertchenStart(task);
  const zeigen = (neu) => {
    zustand = neu;
    mitFokusErsetzen(box, kaertchenTeile(task, zustand, umgebung, {
      tippen: (etikett) => zeigen(kaertchenTippen(task, zustand, etikett)),
      paar: (links, rechts) => zeigen(kaertchenPaar(zustand, links, rechts)),
    }));
  };
  zeigen(zustand);
  return box;
}

const textFeld = (name, eigenschaften = {}) => el("input", {
  type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false", "aria-label": name, ...eigenschaften,
});

function fensterFeld(fenster, shell) {
  const name = SHELLS[shell] ?? "Terminal";
  const spiegel = fenster.more.map((r) => {
    const knoten = el("span", { class: "fenster-spiegel", "aria-hidden": "true" });
    Object.assign(knoten.style, prozent(r, fenster));
    return knoten;
  });
  const feld = textFeld(`Lücke im Fenster von ${name}`, {
    class: "fenster-luecke", oninput: () => { for (const s of spiegel) s.textContent = feld.value; },
  });
  Object.assign(feld.style, prozent(fenster.rect, fenster));
  const rahmen = el("div", { class: "fenster" }, el("img", { src: fenster.src, alt: `Fenster von ${name}` }), feld, ...spiegel);
  rahmen.style.aspectRatio = `${fenster.width} / ${fenster.height}`;
  return rahmen;
}

// Der Satz mit dem Feld an der Lücke. Eine Formel lässt sich nur ganz setzen: steht die Lücke darin, kommt dort ein
// Strich hin und das Feld unter den Satz.
function satzMitLuecke(task, { katex }) {
  const math = istMathe(task);
  const vorlage = String(task.presentation?.template ?? "");
  const stuecke = (math ? formelLuecken(vorlage) : vorlage).split(LUECKE);
  const feld = textFeld("Lücke");
  const satz = el("p", { class: task.presentation?.shell ? "luecke befehl" : "luecke" });
  stuecke.forEach((stueck, i) => {
    if (i === 1) satz.append(feld);
    if (i > 1) satz.append("___"); // dieselbe Lücke noch einmal
    if (stueck) satz.append(setzeSatz(el("span"), stueck, math, katex));
  });
  return stuecke.length > 1 ? [satz] : [satz, el("p", {}, feld)];
}

// Wie auf dem Brett (tafel.py): „___“ ist in einer Formel kein TeX, dort steht ein Strich.
function setzeSatz(knoten, text, mathe, katex) {
  if (!mathe) return setzeText(knoten, text, false, katex);
  const r = formel(text.replace(DOLLAR, (f) => f.replace(/_{2,}/g, () => "\\underline{\\qquad}")), katex);
  if (r.html !== undefined) knoten.innerHTML = r.html; // KaTeX-Ausgabe, Rest maskiert
  // Leerraum am Rand trennt das Stück vom Feld daneben; `klartext` nähme ihn weg.
  else knoten.textContent = text.replace(/\S(?:[\s\S]*\S)?/, (mitte) => klartext(mitte));
  return knoten;
}

function zahlFeld(task, { katex }) {
  const { unit } = task.presentation ?? {};
  const beschriftet = typeof unit === "string" && unit.trim() !== "";
  return el("label", { class: "zahl" },
    beschriftet ? setzeText(el("span"), unit, istMathe(task), katex) : null,
    textFeld(beschriftet ? null : "Zahl eingeben"));
}

function vorlageTeile(task, { katex }) {
  const felder = task.presentation?.vorlage_felder;
  if (!Array.isArray(felder) || felder.length === 0) return [];
  return [el("p", { class: "hinweistext", text: TEXT.vorlage }),
    el("ul", { class: "vorlage" }, ...felder.map((f) => setzeText(el("li"), f, istMathe(task), katex)))];
}

function codeTeile(task) {
  const { sprache, startcode } = codeVorgabe(task);
  const name = CODE_SPRACHEN.find((s) => s.wert === sprache)?.text;
  const zusaetze = zusaetzeHinweis(codeObergrenze(task));
  const feld = el("textarea", { class: "code", rows: 10, spellcheck: "false", autocapitalize: "off", "aria-label": "Code" });
  feld.value = startcode;
  return ohneLeere(
    name ? el("p", { class: "hinweistext", text: `Sprache: ${name}` }) : null,
    feld,
    zusaetze ? el("p", { class: "hinweistext", text: zusaetze }) : null,
    el("p", { class: "hinweistext", text: TEXT.ausfuehren }));
}
