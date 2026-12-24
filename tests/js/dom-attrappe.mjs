/* Gerade so viel DOM, dass die Ansichten in Node laufen: Elemente merken sich
   Klassen, Text und Lauscher, `querySelector` gibt je Auswahl dasselbe Element.
   Kein Test -- die Endung `.test.mjs` fehlt absichtlich. */

export class El {
  constructor(name = "") {
    this.name = name;
    this.dataset = {};
    this.style = {};
    this.value = "";
    this.textContent = "";
    this.innerHTML = "";
    this.isConnected = true;
    this.lauscher = {};
    this.kinder = new Map();
    this.klassen = new Set();
    this.classList = {
      add: (...k) => k.forEach((x) => this.klassen.add(x)),
      remove: (...k) => k.forEach((x) => this.klassen.delete(x)),
      contains: (k) => this.klassen.has(k),
      toggle: (k, an) => {
        const soll = an === undefined ? !this.klassen.has(k) : an;
        if (soll) this.klassen.add(k); else this.klassen.delete(k);
        return soll;
      },
    };
  }
  addEventListener(art, fn) { (this.lauscher[art] ||= []).push(fn); }
  removeEventListener(art, fn) {
    this.lauscher[art] = (this.lauscher[art] || []).filter((f) => f !== fn);
  }
  async loest(art, e = {}) {
    const ereignis = { target: this, currentTarget: this, key: "", preventDefault() {},
                       stopPropagation() {}, ...e };
    for (const fn of [...(this.lauscher[art] || [])]) await fn(ereignis);
  }
  querySelector(sel) {
    if (!this.kinder.has(sel)) this.kinder.set(sel, new El(sel));
    return this.kinder.get(sel);
  }
  querySelectorAll() { return []; }
  closest() { return null; }
  contains() { return true; }
  appendChild(k) { this.kinder.set(`kind${this.kinder.size}`, k); return k; }
  focus() {} select() {} pause() {} removeAttribute() {} remove() {}
}

/** Globale Attrappen setzen; `antwort(pfad, opts)` beantwortet jeden Abruf. */
export function aufbauen(antwort) {
  const ids = new Map();
  const doc = new El("document");
  doc.getElementById = (id) => {
    if (!ids.has(id)) ids.set(id, new El(id));
    return ids.get(id);
  };
  doc.body = new El("body");
  doc.angelegt = [];
  doc.createElement = (t) => { const e = new El(t); doc.angelegt.push(e); return e; };
  globalThis.document = doc;
  globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.location = { search: "", pathname: "/", href: "http://x/", origin: "http://x" };
  globalThis.window = globalThis;
  globalThis.fenster = new El("window");   // Lauscher am Fenster, etwa `popstate`
  globalThis.addEventListener = (art, fn) => globalThis.fenster.addEventListener(art, fn);
  globalThis.history = { replaceState() {}, pushState() {} };
  globalThis.Image = class {};
  globalThis.fetch = async (pfad, opts) => {
    const daten = await antwort(pfad, opts);
    return { ok: true, json: async () => daten, text: async () => "" };
  };
  return doc;
}

export const warte = () => new Promise((r) => setTimeout(r, 5));
