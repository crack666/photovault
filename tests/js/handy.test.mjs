/* Am Handy (#99): Zurück schließt das Foto und nicht PhotoVault, der
   Sammelknopf für Doppelte lässt Zweifelsfälle liegen, und nichts gefunden
   heißt nicht Sackgasse. */

import assert from "node:assert/strict";
import { beforeEach, it } from "node:test";

import { aufbauen, warte } from "./dom-attrappe.mjs";

let verlauf = [];
let antworten = {};
const doc = aufbauen((pfad) => {
  const treffer = Object.keys(antworten).find((k) => pfad.startsWith(k));
  return treffer ? antworten[treffer] : { faces: [], features: {}, ok: true };
});
const $ = (id) => doc.getElementById(id);
globalThis.history = {
  state: null,
  pushState(s) { this.state = s; verlauf.push("vor"); },
  replaceState(s) { this.state = s; },
  back() { verlauf.push("zurueck"); this.state = null; },
};

const { bindLightbox, showLightbox } = await import("../../web/static/lightbox/index.js");
const { safeCopies } = await import("../../web/static/trash/duplicates.js");
const { videoBadge } = await import("../../web/static/core/format.js");
const { reason } = await import("../../web/static/photos/upload.js");
bindLightbox();
$("lightbox").classList.add("hidden");

beforeEach(() => { verlauf = []; });

it("Zurück schließt die Großansicht, auch nach dem Blättern", async () => {
  showLightbox(["a", "b"], 0);
  showLightbox(["a", "b"], 1);
  assert.deepEqual(verlauf, ["vor"], "Blättern legt keine weiteren Schritte an");
  history.state = null;
  await globalThis.fenster.loest("popstate");
  assert.ok($("lightbox").classList.contains("hidden"));
  assert.deepEqual(verlauf, ["vor"], "der Schritt ist schon weg, kein zweites Zurück");
});

it("Schließen mit dem Kreuz nimmt den eigenen Schritt zurück", async () => {
  showLightbox(["a"], 0);
  await doc.querySelector(".lb-close").loest("click");
  assert.ok($("lightbox").classList.contains("hidden"));
  assert.deepEqual(verlauf, ["vor", "zurueck"]);
});

it("Wischen blättert, ein Tippen oder Scrollen nicht", async () => {
  showLightbox(["a", "b", "c"], 0);
  const wische = async (dx, dy) => {
    const f = $("lb-figure");
    await f.loest("touchstart", { touches: [{ clientX: 200, clientY: 200 }] });
    await f.loest("touchend", { changedTouches: [{ clientX: 200 + dx, clientY: 200 + dy }] });
  };
  const stelle = () => $("lb-cap").innerHTML.match(/(\d) von 3/)[1];
  await wische(-120, 10);
  assert.equal(stelle(), "2");
  await wische(-10, 0);
  await wische(-80, 200);
  assert.equal(stelle(), "2");
  await wische(120, 0);
  assert.equal(stelle(), "1");
});

it("der Sammelknopf lässt Kopien liegen, an denen etwas hängt", () => {
  assert.deepEqual(safeCopies([
    { copies: [{ id: "weg", extra: "" }, { id: "bleibt", extra: "gehört auch zum Album" }] },
    { copies: [{ id: "auch", extra: "" }] },
  ]), ["weg", "auch"]);
});

it("Videos sind auf der Kachel zu erkennen, Fotos bleiben ohne Zeichen", () => {
  assert.match(videoBadge({ kind: "video", duration_s: 65.4 }), /▶ 1:05/);
  assert.match(videoBadge({ kind: "video" }), /▶</);
  assert.equal(videoBadge({ kind: "photo" }), "");
});

it("beim Hochladen steht der Grund da, nicht die rohe Antwort", () => {
  assert.equal(reason(new Error('409 {"detail":"Ordner „Handys“ ist nur lesend"}')), "Ordner „Handys“ ist nur lesend");
  assert.equal(reason(new Error("Failed to fetch")), "Failed to fetch");
});

it("die leere Personenseite sagt, wo es weitergeht", async () => {
  const { loadPeople } = await import("../../web/static/people/index.js");
  const seite = async (stats, clusters = []) => {
    antworten = { "/api/persons/unlabeled": { clusters, stats }, "/api/persons": [] };
    await loadPeople();
    await warte();
    return $("people-list").innerHTML;
  };
  assert.match(await seite({ faces_total: 0, faces_unlabeled: 0 }), /keine Gesichter gefunden/);
  assert.match(await seite({ faces_total: 40, faces_unlabeled: 40 }, [{}]), /\?tab=label/);
  // Nur Kleingruppen: „Wer ist das?“ wäre leer, der Weg führt zu „Unbekannte“.
  assert.match(await seite({ faces_total: 3, faces_unlabeled: 3 }), /\?tab=unknown/);
});

it("das Jahresbeispiel ist das jüngste Jahr mit Bildern und fehlt sonst", async () => {
  const { loadPersonPicker } = await import("../../web/static/search/index.js");
  const beispiele = async (years) => {
    antworten = { "/api/library/timeline": { years }, "/api/persons": [] };
    await loadPersonPicker();
    await warte();
    return $("search-examples").innerHTML;
  };
  assert.match(await beispiele([{ year: "2019" }, { year: "2012" }]), /Jahr 2019/);
  const ohne = await beispiele([{ year: "" }]);
  assert.match(ohne, /Strand/);
  assert.doesNotMatch(ohne, /Jahr/);
});

it("ohne Treffer gibt es Wege weiter", async () => {
  antworten = {
    "/api/search/query": { total: 0, results: [], conditions: 0, words: [{ word: "Strand", count: 3 }] },
    "/api/library/albums": { albums: [{ name: "Harz 2024" }] },
  };
  const { bindSearch } = await import("../../web/static/search/index.js");
  bindSearch();
  $("q-text").value = "Strand Marskanal";
  $("q-text").blur = () => {};
  $("search-top").scrollIntoView = () => {};
  await $("search-form").loest("submit");
  await warte();
  const html = $("search-results").innerHTML;
  assert.match(html, /Nur „Strand“ \(3\)/);
  assert.match(html, /\?album=Harz%202024/);
});
