/* Personen: die Liste, die Fotos einer Person, ihre Gesichter.

   Drei Ansichten hintereinander -- Uebersicht, Fotostrom, Gesichtspruefung --
   die sich einen Umschalter teilen (showPane). Dazu die Fotoauswahl, mit der
   man mehrere Bilder auf einmal notiert oder beschriftet.

   Die Fotoauswahl haengt an der Galerie nur ueber deren onPick-Rueckweg: sie
   sagt "der Klick ist verbraucht", und die Galerie laesst die Grossansicht
   dann zu. Die Galerie kennt die Auswahl nicht. */

import { api, cropUrl } from "../core/api.js";
import { $, escapeHtml, num } from "../core/dom.js";
import { askConfirm, askText, notify } from "../core/modal.js";
import { personFromUrl, rememberPerson, tabUrl } from "../core/nav.js";
import { forgetPeopleList, peopleList, setPeopleList } from "../core/people.js";
import { fillGallery } from "../gallery/index.js";

function personCard(p, { onOpen, extraActions } = {}) {
  const el = document.createElement("div");
  el.className = "person" + (p.pin === "favorite" ? " fav" : p.pin === "muted" ? " muted-card" : "");
  const star = p.pin === "favorite" ? "★" : "☆";
  el.innerHTML = `
    <button type="button" class="pin${p.pin === "favorite" ? " on" : ""}" title="Favorit">${star}</button>
    <img class="avatar" src="${cropUrl(p.cover_face_id)}?size=160" alt="" />
    <div class="who">${escapeHtml(p.name)}</div>
    <div class="muted">${p.face_count} Gesicht${p.face_count === 1 ? "" : "er"}</div>
    ${(p.aliases || []).length ? `<div class="muted aliases">„${p.aliases.map(escapeHtml).join("“, „")}“</div>` : ""}
    <details class="person-more"${window.innerWidth > 760 ? " open" : ""}><summary>Ändern</summary><div class="person-actions">
      <button type="button" class="mini rename">Umbenennen</button>
      <button type="button" class="mini alias">Spitznamen</button>
      <button type="button" class="mini mute">${p.pin === "muted" ? "Wieder zeigen" : "Ausblenden"}</button>
      <button type="button" class="mini undo">Zuordnung lösen</button>
      ${extraActions || ""}
    </div></details>`;
  el.querySelector(".avatar").addEventListener("click", () => (onOpen || openPersonPhotos)(p));
  el.querySelector(".who").addEventListener("click", () => (onOpen || openPersonPhotos)(p));
  el.querySelector(".who").style.cursor = "pointer";
  el.querySelector(".pin").addEventListener("click", (e) => { e.stopPropagation(); togglePin(p, "favorite"); });
  el.querySelector(".rename").addEventListener("click", (e) => { e.stopPropagation(); renamePerson(p); });
  el.querySelector(".alias").addEventListener("click", (e) => { e.stopPropagation(); editAliases(p); });
  el.querySelector(".mute").addEventListener("click", (e) => { e.stopPropagation(); togglePin(p, "muted"); });
  el.querySelector(".undo").addEventListener("click", (e) => { e.stopPropagation(); unassignPerson(p); });
  return el;
}

async function togglePin(p, kind) {
  const next = p.pin === kind ? null : kind;
  await api(`/api/persons/${encodeURIComponent(p.id)}/pin`, {
    method: "POST",
    body: JSON.stringify({ pin: next }),
  });
  forgetPeopleList();
  loadPeople();
}

function appendSection(box, title, people) {
  if (!people.length) return;
  const h = document.createElement("h2");
  h.className = "people-section";
  h.textContent = title;
  box.appendChild(h);
  people.forEach((p) => box.appendChild(personCard(p)));
}

export async function loadPeople() {
  // Zurueck aus einem anderen Tab: steht die Person noch offen, gehoert sie
  // wieder in die Adresse (der Tab-Wechsel hat sie dort entfernt).
  if (openPersonId && $("people-overview").classList.contains("hidden")) rememberPerson(openPersonId);
  setPeopleList(await api("/api/persons"));
  paintPeople();
}

/** Ab so vielen Personen lohnt das Suchfeld; darunter ist alles auf einen Blick da. */
const FIND_FROM = 8;

function paintPeople() {
  const all = peopleList();
  $("people-find").classList.toggle("hidden", all.length < FIND_FROM);
  const needle = $("people-find").value.trim().toLowerCase();
  const people = !needle ? all : all.filter((p) =>
    [p.name, ...(p.aliases || [])].some((n) => String(n).toLowerCase().includes(needle)));
  const box = $("people-list");
  box.innerHTML = "";
  if (all.length && !people.length) {
    box.innerHTML = `<p class="muted">Niemand mit „${escapeHtml(needle)}“.</p>`;
    return;
  }
  if (!people.length) {
    paintNobody(box);
    return;
  }
  const fav = people.filter((p) => p.pin === "favorite");
  const rest = people.filter((p) => p.pin !== "favorite" && p.pin !== "muted");
  const muted = people.filter((p) => p.pin === "muted");
  if (!fav.length && !muted.length) {
    rest.forEach((p) => box.appendChild(personCard(p)));
    return;
  }
  appendSection(box, "Favoriten", fav);
  appendSection(box, "Weitere Personen", rest);
  appendSection(box, "Ausgeblendet", muted);
}

/** Niemand hat einen Namen: sagen, wo es weitergeht (#108). Gruppen unter zehn
    Bildern kommen in „Wer ist das?“ nicht vor, die stehen nur bei „Unbekannte“. */
async function paintNobody(box) {
  const none = "Noch hat niemand einen Namen.";
  box.innerHTML = `<p class="muted">${none}</p>`;
  let found;
  try { found = await api("/api/persons/unlabeled?limit=1"); } catch { return; }
  if (peopleList().length) return;   // inzwischen ist jemand benannt
  const { faces_total: total = 0, faces_unlabeled: open = 0 } = found.stats || {};
  const way = (tab, text) => `<p class="muted">${none} ${num(open)} ${open === 1 ? "Gesicht wartet" : "Gesichter warten"} darauf.</p>
    <p><a class="mini btn" href="${tabUrl(tab)}">${text}</a></p>`;
  if (!total) box.innerHTML = `<p class="muted">In den eingelesenen Fotos wurden keine Gesichter gefunden.</p>`;
  else if (!open) box.innerHTML = `<p class="muted">${none} Alle gefundenen Gesichter sind übersprungen oder ignoriert.</p>`;
  else if ((found.clusters || []).length) box.innerHTML = way("label", "Wer ist das? Gesichter benennen");
  else box.innerHTML = way("unknown", "Unbekannte ansehen und benennen");
}

/* ---- Fotos einer Person, chronologisch ---- */

async function openPersonPhotos(p, { push = true } = {}) {
  showPane("person-photos");
  openPersonId = p.id;
  // Ein Schritt im Verlauf: Zurück führt zur Übersicht, nicht aus der App.
  rememberPerson(p.id, { push });
  $("pp-name").textContent = p.name;
  $("pp-face").src = `${cropUrl(p.cover_face_id)}?size=160`;
  $("pp-meta").textContent = "Lade Fotos …";
  $("pp-stream").innerHTML = "";
  $("pp-timeline").innerHTML = "";
  $("btn-check-faces").onclick = () => openPersonFaces(p);

  const data = await api(`/api/persons/${encodeURIComponent(p.id)}/photos`);
  fillGallery($("pp-timeline"), $("pp-stream"), data, {
    meta: $("pp-meta"),
    // Solange die Auswahl laeuft, verbraucht der Klick sich hier und die
    // Grossansicht bleibt zu. `true` heisst genau das.
    onPick: (ph, im) => {
      if (!selectMode) return false;
      photoSel.has(ph.id) ? photoSel.delete(ph.id) : photoSel.add(ph.id);
      im.classList.toggle("picked", photoSel.has(ph.id));
      updatePhotoSel();
      return true;
    },
  });
}

/* ---- Mehrere Fotos auf einmal beschriften ----
   Wissen, das kein Modell aus Pixeln holt: „das war im Stripclub“. Auf 50
   Fotos eines Abends angewandt macht es diesen Abschnitt auffindbar. */

let selectMode = false;
const photoSel = new Set();


function clearPhotoSel() {
  photoSel.clear();
  $("pp-stream").querySelectorAll(".picked").forEach((e) => e.classList.remove("picked"));
}

function updatePhotoSel() {
  $("pp-sel").textContent = photoSel.size
    ? `${photoSel.size} Foto${photoSel.size === 1 ? "" : "s"} gewählt`
    : "Fotos anklicken zum Auswählen";
}


/* Die drei Handlungen der Fotoauswahl.

   Sie liefen ueber `prompt()` und `alert()`. Wo `prompt()` gesperrt ist --
   eingebettete Browser, oder Chrome nach mehreren Aufrufen -- bricht die
   Zusage ab und *nichts* passiert: drei Knoepfe, die aussehen wie kaputt,
   ohne eine Zeile Erklaerung. Genau so ist es gemeldet worden.

   Jetzt derselbe Dialog wie im Atlas, und das Ergebnis steht in der Leiste
   statt in einem Systemfenster -- samt Fehlern, die vorher gar nicht
   ankamen. */
function selNote(text) {
  const el = $("pp-sel-note");
  if (el) el.textContent = text;
}

async function runOnSelection(path, body, done) {
  // Die Notiz allein waere sofort da; das Neurechnen der Textvektoren dauert
  // rund 130 ms je Foto. Bei fuenfzig Fotos sind das sieben Sekunden, in
  // denen sonst nur "läuft" stünde und man das Schlimmste annimmt.
  const n = (body.photo_ids || []).length;
  selNote(`läuft … ${n === 1 ? "ein Foto" : `${n} Fotos`}, Textvektoren `
        + "werden mitgerechnet");
  try {
    const res = await api(path, { method: "POST", body: JSON.stringify(body) });
    selNote(done(res));
  } catch (e) {
    selNote(`Fehlgeschlagen: ${String(e.message || e).slice(0, 160)}`);
    return;
  }
  clearPhotoSel();
  updatePhotoSel();
}

async function annotateSelection(mode) {
  const n = photoSel.size;
  if (!n) { selNote("Erst Fotos anhaken."); return; }
  const ids = [...photoSel];
  const weg = mode === "remove";
  const text = await askText({
    title: `Notiz ${weg ? "entfernen von" : "für"} ${n} Foto${n === 1 ? "" : "s"}`,
    lead: weg
      ? "Wird von diesen Fotos gelöst. Mehrere mit Komma trennen."
      : "Wird als Schlagwort gespeichert und ist danach exakt filterbar. "
        + "Mehrere mit Komma trennen.",
    placeholder: "z. B. Omas Garten, Umzug",
    ok: weg ? "Entfernen" : "Anhängen",
  });
  if (!text) return;
  await runOnSelection("/api/photos/annotate", {
    photo_ids: ids,
    annotations: text.split(",").map((s) => s.trim()).filter(Boolean),
    mode,
    reembed: true,
  }, (r) => `${r.changed} ${r.changed === 1 ? "Foto" : "Fotos"} geändert`
        + (r.reembedded ? `, ${r.reembedded} neu eingebettet` : "") + ".");
}



function showPane(id) {
  ["people-overview", "person-photos", "person-detail"].forEach((p) => {
    $(p).classList.toggle("hidden", p !== id);
  });
  if (id === "people-overview") { openPersonId = ""; rememberPerson(""); }
}

let openPersonId = "";

/* `?tab=people&person=<id>`: nach dem Neuladen oder aus einem Link wieder
   bei derselben Person statt in der Übersicht. */
export async function openPersonFromUrl() {
  const id = personFromUrl();
  if (!id) return;
  const people = await api("/api/persons");
  const p = people.find((x) => x.id === id);
  if (p) openPersonPhotos(p, { push: false });
  else rememberPerson("");
}

/** Nach Zurück oder Vor: zeigen, was die Adresse nennt. */
export function syncPeople() {
  const id = personFromUrl();
  if (id === openPersonId) return;
  if (id) openPersonFromUrl();
  else { showPane("people-overview"); loadPeople(); }
}


/* Einzelne Gesichter korrigieren: Clustering irrt sich, und dann steckt
   ein fremdes Gesicht in einer sonst richtigen Gruppe. */
const selectedFaces = new Set();
//: Unter dieser Ähnlichkeit zum Durchschnitt der Person ist ein Gesicht
//: verdächtig. Dieselbe Schwelle, ab der das Gruppieren zwei Gesichter trennt.
const ODD_ONE = 0.4;

async function openPersonFaces(p) {
  selectedFaces.clear();
  showPane("person-detail");
  openPersonId = p.id;
  rememberPerson(p.id);
  $("detail-name").textContent = p.name;
  $("detail-faces").innerHTML = "<p class='muted'>Lade Gesichter …</p>";
  const data = await api(`/api/persons/${encodeURIComponent(p.id)}/faces`);
  $("detail-name").textContent = `${data.name} — ${data.total} Gesichter`;
  $("person-detail").dataset.personId = p.id;
  const box = $("detail-faces");
  box.innerHTML = "";
  data.faces.forEach((f) => {
    const el = document.createElement("button");
    el.type = "button";
    el.className = "face";
    // Eine Prozentzahl half nicht: sie sagte, wie sicher es *ein* Gesicht ist.
    const odd = f.fit != null && f.fit < ODD_ONE;
    el.innerHTML = `<img loading="lazy" src="${cropUrl(f.face_id)}?size=160" alt="" />${odd ? "<span class='odd'>unähnlich</span>" : ""}`;
    el.addEventListener("click", () => {
      selectedFaces.has(f.face_id) ? selectedFaces.delete(f.face_id) : selectedFaces.add(f.face_id);
      el.classList.toggle("on", selectedFaces.has(f.face_id));
      updateFaceSelection();
    });
    box.appendChild(el);
  });
  updateFaceSelection();
}

function updateFaceSelection() {
  const n = selectedFaces.size;
  $("detail-actions").classList.toggle("hidden", n === 0);
  $("sel-count").textContent = n === 1 ? "1 Gesicht gewählt" : `${n} Gesichter gewählt`;
}



async function reopenCurrentPerson() {
  const id = $("person-detail").dataset.personId;
  const people = await api("/api/persons");
  const p = people.find((x) => x.id === id);
  if (p) openPersonFaces(p);
  else { showPane("people-overview"); loadPeople(); }
}

async function renamePerson(p) {
  const name = await askText({
    title: `„${p.name}“ umbenennen`,
    lead: "Gilt für alle Gesichter und Fotos dieser Person.",
    placeholder: "Neuer Name",
    ok: "Umbenennen",
    value: p.name,
  });
  if (!name || name === p.name) return;
  try {
    const res = await api(`/api/persons/${encodeURIComponent(p.id)}/rename`, {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    notify(`Umbenannt: ${res.faces} Gesichter, ${res.photos} Fotos aktualisiert.`);
  } catch (e) {
    notify(`Konnte nicht umbenennen: ${e.message || e}`, { kind: "error" });
    return;
  }
  loadPeople();
}

/* Spitznamen sind zusätzliche Sucheinstiege -- der echte Name bleibt der eine,
   saubere Eintrag, „Karo“ findet trotzdem „Annika Wolf“. */
async function editAliases(p) {
  const current = (p.aliases || []).join(", ");
  // Leer bedeutet hier „alle entfernen" und ist damit eine gueltige Antwort;
  // `null` heisst abgebrochen. Bis 23.12.2026 war beides dasselbe, und Escape
  // loeschte alle Spitznamen.
  const input = await askText({
    title: `Spitznamen für „${p.name}“`,
    lead: "Mit Komma trennen. Damit findet die Suche die Person auch unter diesen Namen. "
        + "Leer lassen und übernehmen entfernt alle.",
    placeholder: "Karo, Kari",
    ok: "Speichern",
    value: current,
    allowEmpty: true,
  });
  if (input === null || input === current) return;
  try {
    const res = await api(`/api/persons/${encodeURIComponent(p.id)}/aliases`, {
      method: "POST",
      body: JSON.stringify({ aliases: input.split(",").map((s) => s.trim()).filter(Boolean) }),
    });
    forgetPeopleList();  // Picker im Suchtab neu laden
    notify(res.aliases.length
      ? `Gespeichert: „${res.aliases.join("“, „")}“`
      : "Spitznamen entfernt.");
  } catch (e) {
    notify(`Konnte Spitznamen nicht speichern: ${e.message || e}`, { kind: "error" });
    return;
  }
  loadPeople();
}

async function unassignPerson(p) {
  if (!await askConfirm({
    title: `Zuordnung von „${p.name}“ auflösen`,
    lead: `${p.face_count} Gesichter wandern zurück in „Wer ist das?“. `
        + "Die Fotos bleiben, nur der Name wird entfernt.",
    ok: "Auflösen", danger: true,
  })) return;
  try {
    const res = await api(`/api/persons/${encodeURIComponent(p.id)}`, { method: "DELETE" });
    notify(`Gelöst: ${res.faces_freed} Gesichter zurück in die Queue, ${res.photos} Fotos bereinigt.`);
  } catch (e) {
    notify(`Konnte nicht auflösen: ${e.message || e}`, { kind: "error" });
    return;
  }
  loadPeople();
}

/* Die Bindungen des Reiters, einmal. */
let bound = false;

export function bindPeople() {
  if (bound) return;
  bound = true;

  $("people-find").addEventListener("input", paintPeople);
  $("btn-select-mode").addEventListener("click", () => {
    selectMode = !selectMode;
    $("btn-select-mode").classList.toggle("on", selectMode);
    $("btn-select-mode").textContent = selectMode ? "Auswahl beenden" : "Fotos auswählen";
    $("pp-stream").classList.toggle("selecting", selectMode);
    $("pp-actions").classList.toggle("hidden", !selectMode);
    if (!selectMode) clearPhotoSel();
    updatePhotoSel();
  });
  $("pp-clear").addEventListener("click", () => { clearPhotoSel(); updatePhotoSel(); });
  $("pp-tag").addEventListener("click", () => annotateSelection("add"));
  $("pp-untag").addEventListener("click", () => annotateSelection("remove"));
  $("pp-cap").addEventListener("click", async () => {
    const n = photoSel.size;
    if (!n) { selNote("Erst Fotos anhaken."); return; }
    const ids = [...photoSel];
    const text = await askText({
      title: `Beschreibung für ${n} Foto${n === 1 ? "" : "s"}`,
      lead: "Überschreibt vorhandene und wird gegen neue Vision-Läufe gesperrt.",
      placeholder: "Ein Satz, der beschreibt was zu sehen ist",
      ok: "Setzen",
      rows: 3,
    });
    if (!text) return;
    await runOnSelection("/api/photos/caption/bulk",
      { photo_ids: ids, caption_de: text, lock: true },
      (r) => `${r.updated} ${r.updated === 1 ? "Foto" : "Fotos"} beschriftet`
           + (r.reembedded ? `, ${r.reembedded} neu eingebettet` : "") + ".");
  });
  document.querySelectorAll(".back-people").forEach((b) => {
    b.addEventListener("click", () => { showPane("people-overview"); loadPeople(); });
  });
  $("btn-unassign").addEventListener("click", async () => {
    const n = selectedFaces.size;
    if (!n) return;
    if (!await askConfirm({
      title: `${n} Gesicht${n === 1 ? "" : "er"} aus dieser Person entfernen`,
      lead: "Sie wandern zurück in „Wer ist das?“ und können dort neu zugeordnet werden.",
      ok: "Entfernen",
    })) return;
    try {
      const res = await api("/api/persons/faces/unassign", {
        method: "POST",
        body: JSON.stringify({ face_ids: [...selectedFaces] }),
      });
      notify(`${res.freed} entfernt, ${res.photos_updated} Fotos aktualisiert.`);
    } catch (e) {
      notify(`Konnte nicht entfernen: ${e.message || e}`, { kind: "error" });
      return;
    }
    reopenCurrentPerson();
  });
  $("btn-move").addEventListener("click", async () => {
    const n = selectedFaces.size;
    if (!n) return;
    const name = await askText({
      title: `${n} Gesicht${n === 1 ? "" : "er"} zuordnen`,
      lead: "Bestehender oder neuer Name.",
      placeholder: "Name",
      ok: "Zuordnen",
      choices: peopleList().filter((p) => p.id !== $("person-detail").dataset.personId)
        .slice(0, 12).map((p) => p.name),
    });
    if (!name) return;
    try {
      const res = await api("/api/persons/faces/move", {
        method: "POST",
        body: JSON.stringify({ face_ids: [...selectedFaces], name }),
      });
      notify(`${res.moved} verschoben zu „${res.to.name}“, ${res.photos_updated} Fotos aktualisiert.`);
    } catch (e) {
      notify(`Konnte nicht verschieben: ${e.message || e}`, { kind: "error" });
      return;
    }
    reopenCurrentPerson();
  });
}
