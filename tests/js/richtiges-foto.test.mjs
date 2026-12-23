/* Was man sieht, ist das, was man aendert.

   Beim schnellen Blaettern kam die Antwort zum vorigen Foto nach der zum
   jetzigen. Zu sehen war B, aber Beschreibung, Datum und Papierkorb gingen
   an A -- und der Papierkorb wird irgendwann geleert. */

import assert from "node:assert/strict";
import { it } from "node:test";

import { aufbauen, warte } from "./dom-attrappe.mjs";

const offen = new Map();
let gesendet = [];
let personen = [];
const doc = aufbauen((pfad, opts) => {
  if (opts && opts.method) {
    gesendet.push([pfad, JSON.parse(opts.body)]);
    return { aliases: [], person: "zelda", name: "Zelda", caption_de: "neu" };
  }
  if (pfad === "/api/persons") return personen;
  if (pfad.startsWith("/api/events/named")) return { events: [] };
  return new Promise((r) => offen.set(pfad, r));
});
const $ = (id) => doc.getElementById(id);
const foto = (id) => ({ id, kind: "photo", file_name: `${id}.jpg`, caption_de: `Satz ${id}`,
                        person_names: [] });

const { showLightbox, bindLightbox } = await import("../../web/static/lightbox/index.js");
bindLightbox();

it("eine verspaetete Antwort gehoert nicht zum jetzigen Foto", async () => {
  showLightbox(["a", "b"], 0);
  showLightbox(["a", "b"], 1);
  offen.get("/api/photos/b")(foto("b"));
  await warte();
  offen.get("/api/photos/a")(foto("a"));
  await warte();
  assert.equal($("lb-info").dataset.photoId, "b");
  assert.equal($("lb-caption").value, "Satz b");
});

it("vor der Antwort zum neuen Foto trifft der Papierkorb nicht das alte", async () => {
  offen.clear();
  showLightbox(["a", "b"], 0);
  offen.get("/api/photos/a")(foto("a"));
  await warte();
  showLightbox(["a", "b"], 1);
  gesendet = [];
  await $("lb-trash").loest("click");
  await warte();
  assert.deepEqual(gesendet, []);
});

it("der Gesichtsstreifen zeigt die Gesichter des jetzigen Fotos", async () => {
  offen.clear();
  const { mountFaceStrip } = await import("../../web/static/faces/strip.js");
  const host = $("streifen");
  const gesicht = (id) => ({ faces: [{ face_id: id, state: "open", suggestions: [], size_px: 9 }],
                             named: 0, note: "" });
  mountFaceStrip(host, "a");
  mountFaceStrip(host, "b");
  offen.get("/api/faces?photo=b")(gesicht("gesicht-b"));
  await warte();
  offen.get("/api/faces?photo=a")(gesicht("gesicht-a"));
  await warte();
  assert.match(host.innerHTML, /gesicht-b/);
});

it("Abbrechen beim Bearbeiten der Spitznamen loescht sie nicht", async () => {
  personen = [{ id: "zelda", name: "Zelda", face_count: 3, cover_face_id: "f",
                aliases: ["Zelli"] }];
  const { loadPeople } = await import("../../web/static/people/index.js");
  await loadPeople();
  gesendet = [];
  const karte = doc.angelegt.find((e) => e.innerHTML.includes("Spitznamen"));
  const klick = karte.querySelector(".alias").loest("click");
  await warte();
  await doc.loest("keydown", { key: "Escape" });
  await klick;
  await warte();
  assert.deepEqual(gesendet, []);
});

it("leer speichern entfernt sie weiterhin", async () => {
  gesendet = [];
  const karte = doc.angelegt.find((e) => e.innerHTML.includes("Spitznamen"));
  const klick = karte.querySelector(".alias").loest("click");
  await warte();
  const host = doc.angelegt.find((e) => e.className?.startsWith("pv-modal-host"));
  host.querySelector(".pv-modal").querySelector("#pv-text").value = "";
  host.onclick({ target: { closest: () => ({ dataset: { modal: "ok" } }) } });
  await klick;
  await warte();
  assert.deepEqual(gesendet, [["/api/persons/zelda/aliases", { aliases: [] }]]);
});
