/* Alle Fotos, neueste zuerst — die Ansicht, mit der PhotoVault aufgeht.

   Bis 24.12.2026 gab es sie nicht (#99): Wer die Bilder vom letzten Urlaub
   sehen wollte, musste eine Suche formulieren, und die Startseite fragte
   zuerst nach Gesichtern. Oben die Alben, das neueste vorn, darunter der
   Bestand nach Monaten; nachgeladen wird beim Scrollen. */

import { api, thumbUrl } from "../core/api.js";
import { $, escapeHtml, num } from "../core/dom.js";
import { evDate, monthLabel, videoBadge } from "../core/format.js";
import { askConfirm, notify } from "../core/modal.js";
import { showLightbox } from "../lightbox/index.js";
import { bindUpload } from "./upload.js";

const PAGE = 120;
const MAX_ZIP = 200;   // api/routes/library.py: MAX_IDS
const VIEW_KEY = "pv-photos-view";

let view = { media: "all", own: false, album: "" };
let items = [];
let start = 0;          // Stelle im Bestand, an der `items` beginnt
let total = 0;
let years = [];
let albumList = [];
let request = 0;        // nur die Antwort auf die juengste Frage gilt
let loading = false;
let picking = false;
const picked = new Set();

function query(offset) {
  const p = new URLSearchParams({ limit: PAGE, offset, media: view.media, own: view.own });
  if (view.album) p.set("album", view.album);
  return `/api/library/timeline?${p}`;
}

/** Von vorn laden, oder ab der Stelle, an der ein Jahr beginnt. */
async function load(from = 0, { fresh = false } = {}) {
  const mine = ++request;
  loading = true;
  $("ph-grid").innerHTML = "<p class='muted'>Lade Fotos …</p>";
  let data;
  try {
    data = await api(query(from) + (fresh ? "&fresh=true" : ""));
  } catch (e) {
    if (mine !== request) return;
    loading = false;
    $("ph-grid").innerHTML = `<p class="muted">Fotos nicht abrufbar: ${escapeHtml(String(e.message || e).slice(0, 160))}</p>`;
    return;
  }
  if (mine !== request) return;
  ({ total, years } = data);
  items = data.items;
  start = from;
  loading = false;
  paint();
}

async function more() {
  if (loading || !items.length || start + items.length >= total) return;
  const mine = request;
  loading = true;
  let data;
  try {
    data = await api(query(start + items.length));
  } catch (e) {
    loading = false;
    $("ph-more").textContent = `Nachladen fehlgeschlagen (${String(e.message || e).slice(0, 80)}). Nochmal versuchen`;
    return;
  }
  if (mine !== request) return;
  loading = false;
  const known = new Set(items.map((p) => p.id));
  const fresh = data.items.filter((p) => !known.has(p.id));
  // Kommt nichts Neues, hat sich der Bestand verschoben. Weiterfragen liefe im Kreis.
  if (!fresh.length) { total = start + items.length; paintMore(); return; }
  const at = items.length;
  items.push(...fresh);
  $("ph-grid").insertAdjacentHTML("beforeend", tiles(at));
  paintMore();
}

/** Kacheln ab `from`, mit einer Ueberschrift, sobald der Monat wechselt. */
function tiles(from) {
  let month = from ? monthOf(items[from - 1]) : null;
  return items.slice(from).map((p, k) => {
    const m = monthOf(p);
    const head = m === month ? "" : `<h2 class="ph-month">${escapeHtml(m ? monthLabel(m) : "Datum unbekannt")}</h2>`;
    month = m;
    const what = [p.kind === "video" ? "Video" : "Foto", monthOf(p) ? `vom ${evDate(p.date)}` : "",
                  (p.person_names || []).join(", ")].filter(Boolean).join(", ");
    return `${head}<button type="button" class="ph-tile${picked.has(p.id) ? " on" : ""}" data-i="${from + k}" aria-label="${escapeHtml(what)}">
      <img src="${thumbUrl(p.id, 320)}" alt="" loading="${from + k < 24 ? "eager" : "lazy"}">${videoBadge(p)}</button>`;
  }).join("");
}

/** Leer auch dann, wenn nur die Dateizeit bekannt ist: die nennt den Tag des Kopierens (#106). */
function monthOf(p) {
  return p.date_known && /^\d{4}-\d{2}/.test(p.date || "") ? p.date.slice(0, 7) : "";
}

function paint() {
  $("ph-title").textContent = view.album || "Fotos";
  $("ph-meta").textContent = `${num(total)} ${view.media === "video" ? "Videos" : "Aufnahmen"}`
    + (view.own ? ", nur selbst aufgenommen" : "");
  $("ph-back").classList.toggle("hidden", !view.album);
  $("ph-albums").classList.toggle("hidden", Boolean(view.album) || !albumList.length);
  $("ph-zip").classList.toggle("hidden", !view.album || !total);
  $("ph-zip").href = `/api/library/download?album=${encodeURIComponent(view.album)}`;
  $("ph-year").innerHTML = years.map((y) =>
    `<option value="${y.offset}">${y.year || "Datum unbekannt"} (${num(y.count)})</option>`).join("");
  const here = [...years].reverse().find((y) => y.offset <= start);
  if (here) $("ph-year").value = String(here.offset);
  $("ph-year").classList.toggle("hidden", years.length < 2);
  document.querySelectorAll("[data-ph-media]").forEach((b) =>
    b.classList.toggle("on", b.dataset.phMedia === view.media));
  $("ph-own").classList.toggle("on", view.own);
  $("ph-grid").innerHTML = items.length ? tiles(0) : emptyText();
  paintMore();
  paintPick();
}

function emptyText() {
  return view.own || view.media !== "all"
    ? "<p class='muted'>Mit dieser Auswahl ist nichts dabei. Oben auf „Alles“ tippen zeigt wieder den ganzen Bestand.</p>"
    : "<p class='muted'>Noch keine Fotos eingelesen. Oben über „Vom Handy“ welche hereinholen oder unter „Jobs“ einen Ordner angeben.</p>";
}

function paintMore() {
  const rest = total - start - items.length;
  $("ph-more").classList.toggle("hidden", rest <= 0);
  $("ph-more").textContent = `Noch ${num(rest)} laden`;
}

/* ---- Auswählen: herunterladen oder wegwerfen ---- */

function setPicking(on) {
  picking = on;
  picked.clear();
  document.querySelectorAll(".ph-tile.on").forEach((t) => t.classList.remove("on"));
  paintPick();
}

function paintPick() {
  $("ph-pick").textContent = picking ? "Fertig" : "Auswählen";
  $("ph-grid").classList.toggle("picking", picking);
  $("ph-bar").classList.toggle("hidden", !picking);
  const n = picked.size;
  $("ph-count").textContent = n ? `${num(n)} gewählt` : "Fotos antippen";
  $("ph-trash").disabled = !n;
  const zip = $("ph-load");
  const ok = n > 0 && n <= MAX_ZIP;
  zip.classList.toggle("off", !ok);
  zip.textContent = n > MAX_ZIP ? `Höchstens ${MAX_ZIP} laden` : "Herunterladen";
  if (ok) zip.href = `/api/library/download?ids=${[...picked].join(",")}`;
  else zip.removeAttribute("href");
}

async function trashPicked() {
  const ids = [...picked];
  if (!ids.length) return;
  if (!await askConfirm({
    title: `${num(ids.length)} ${ids.length === 1 ? "Aufnahme" : "Aufnahmen"} in den Papierkorb`,
    lead: "Die Dateien bleiben liegen, bis der Papierkorb geleert wird. Bis dahin lassen sie sich zurückholen.",
    ok: "In den Papierkorb",
  })) return;
  try {
    await api("/api/trash", { method: "POST", body: JSON.stringify({ photo_ids: ids, trashed: true }) });
  } catch (e) {
    notify(`Hat nicht geklappt: ${String(e.message || e).slice(0, 120)}`, { kind: "error" });
    return;
  }
  setPicking(false);
  drop(ids);
  notify(`${num(ids.length)} im Papierkorb.`, { undo: async () => {
    await api("/api/trash", { method: "POST", body: JSON.stringify({ photo_ids: ids, trashed: false }) });
    await load(start);
  } });
}

/** Weggeworfenes sofort aus dem Raster nehmen, ohne die Stelle zu verlieren. */
function drop(ids) {
  const gone = new Set(ids);
  const before = items.length;
  items = items.filter((p) => !gone.has(p.id));
  if (items.length === before) return;
  total -= before - items.length;
  $("ph-grid").innerHTML = items.length ? tiles(0) : emptyText();
  paintMore();
}

/* ---- Alben und Filter ---- */

async function loadAlbums() {
  try {
    albumList = (await api("/api/library/albums")).albums || [];
  } catch { albumList = []; }   // Beiwerk: das Raster darunter meldet Fehler selbst
  $("ph-albums").innerHTML = albumList.map((a) => `
    <button type="button" class="ph-album" data-album="${escapeHtml(a.name)}">
      <img src="${thumbUrl(a.cover, 320)}" alt="" loading="lazy">
      <strong>${escapeHtml(a.name)}</strong>
      <span class="muted">${escapeHtml(a.to ? monthLabel(a.to.slice(0, 7)) : "Datum unbekannt")} · ${num(a.count)}</span>
    </button>`).join("");
  $("ph-albums").classList.toggle("hidden", Boolean(view.album) || !albumList.length);
}

/** Album setzen; steht in der Adresse, damit Zurück und ein geteilter Link gehen. */
function setAlbum(name) {
  const url = new URL(location.href);
  if (name) url.searchParams.set("album", name);
  else url.searchParams.delete("album");
  history.pushState(null, "", url);
  openPhotos();
  window.scrollTo(0, 0);
}

function changeView(patch) {
  view = { ...view, ...patch };
  try {
    localStorage.setItem(VIEW_KEY, JSON.stringify({ media: view.media, own: view.own }));
  } catch { /* privater Modus */ }
  load();
}

let bound = false;
let shown = null;

function bind() {
  if (bound) return;
  bound = true;
  try {
    const saved = JSON.parse(localStorage.getItem(VIEW_KEY) || "{}");
    if (["all", "photo", "video"].includes(saved.media)) view.media = saved.media;
    view.own = saved.own === true;
  } catch { /* privater Modus */ }

  $("ph-grid").addEventListener("click", (e) => {
    const tile = e.target.closest(".ph-tile");
    if (!tile) return;
    const i = Number(tile.dataset.i);
    if (!picking) { showLightbox(items, i); return; }
    const { id } = items[i];
    if (!picked.delete(id)) picked.add(id);
    tile.classList.toggle("on", picked.has(id));
    paintPick();
  });
  $("ph-albums").addEventListener("click", (e) => {
    const card = e.target.closest("[data-album]");
    if (card) setAlbum(card.dataset.album);
  });
  document.querySelectorAll("[data-ph-media]").forEach((b) =>
    b.addEventListener("click", () => changeView({ media: b.dataset.phMedia })));
  $("ph-own").addEventListener("click", () => changeView({ own: !view.own }));
  $("ph-back").addEventListener("click", () => setAlbum(""));
  $("ph-year").addEventListener("change", (e) => load(Number(e.target.value)));
  $("ph-pick").addEventListener("click", () => setPicking(!picking));
  $("ph-trash").addEventListener("click", trashPicked);
  $("ph-more").addEventListener("click", more);
  // In der Großansicht Weggeworfenes gehört auch hier nicht mehr hin.
  document.addEventListener("pv:trashed", (e) => { if (e.detail.trashed) drop(e.detail.ids); else shown = null; });
  if ("IntersectionObserver" in window) {
    new IntersectionObserver((seen) => { if (seen.some((x) => x.isIntersecting)) more(); },
                             { rootMargin: "900px" }).observe($("ph-more"));
  }
  // Nacheinander: die Alben lesen dann schon den neuen Stand.
  bindUpload(async () => { await load(0, { fresh: true }); await loadAlbums(); });
}

/** Der Reiter geht auf, oder die Adresse nennt ein anderes Album. */
export async function openPhotos() {
  bind();
  const album = (new URLSearchParams(location.search).get("album") || "").trim();
  if (shown === album && items.length) return;   // zurück aus einem anderen Reiter: Stelle behalten
  shown = album;
  view.album = album;
  setPicking(false);
  await Promise.all([albumList.length ? null : loadAlbums(), load()]);
}
