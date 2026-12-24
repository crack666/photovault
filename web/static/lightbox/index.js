/* Die Grossansicht -- ein Foto gross, mit allem, was der Index darueber weiss.

   Sie hing bisher in app.js und war von dort aus die einzige Funktion, die
   aus fuenf Richtungen gebraucht wurde: Galerie, Serienstreifen, Suche,
   Karte und Papierkorb. Die letzten beiden bekamen sie per deps-Objekt
   hineingereicht -- ein Umweg, den es nur gab, weil sie in app.js lag und
   app.js nichts exportiert. Jetzt importiert sie jeder direkt.

   Modulzustand ist die gerade gezeigte Liste (`lbPhotos`) und die Stelle
   darin (`lbIndex`). Die Liste gehoert weiterhin dem Aufrufer: `asLbPhotos`
   laesst uebergebene Objekte als Referenz durch, damit eine hier gespeicherte
   Beschreibung auch in der Kachel des Aufrufers ankommt. Nicht kopieren. */

import { api } from "../core/api.js";
import { $, escapeHtml, isTyping } from "../core/dom.js";
import { rememberPhoto } from "../core/nav.js";
import { bindFaceStrip, mountFaceStrip } from "../faces/strip.js";

//: Die gerade gezeigte Liste und die Stelle darin. Geschrieben nur von
//: showLightbox, gelesen von openLightbox und den Tasten.
let lbPhotos = [], lbIndex = 0;

const DATE_SOURCE_LABEL = {
  exif: "aus den Bilddaten", filename: "aus dem Dateinamen",
  folder_name: "aus dem Albumnamen", folder: "aus dem Album",
  folder_json: "aus der Album-Datei", file_time: "geschätzt aus der Dateizeit",
  accepted: "von dir gesetzt", offset: "Uhr korrigiert",
};
const DATE_ESTIMATED = new Set(["filename", "folder", "folder_name", "folder_json", "file_time", "album"]);

function lbInfoOpen() {
  return localStorage.getItem("pv-lb-info") !== "0";
}

function setLbInfoOpen(on) {
  localStorage.setItem("pv-lb-info", on ? "1" : "0");
  $("lightbox").classList.toggle("info-off", !on);
  $("lb-reveal").classList.toggle("hidden", on);
}

function asLbPhotos(photos) {
  return (photos || []).map((p) => (typeof p === "string" ? { id: p } : p));
}

export function showLightbox(photos, index) {
  const list = asLbPhotos(photos);
  if (!list.length) return;
  lbPhotos = list;
  openLightbox(index);
}

function showMedia(ph, d) {
  const id = ph.id;
  const video = (d && d.kind ? d.kind : ph.kind) === "video";
  const thumb = `/api/photos/${encodeURIComponent(id)}/thumb?size=1280`;
  $("lb-img").classList.toggle("hidden", video);
  const player = $("lb-video");
  if (!player) {
    showPhoto(id, thumb, d && d.file_name);
    return;
  }
  player.classList.toggle("hidden", !video);
  if (video) {
    player.poster = thumb;
    const src = `/api/photos/${encodeURIComponent(id)}/media`;
    if (player.dataset.for !== id) {
      player.pause();
      player.src = src;
      player.dataset.for = id;
    }
  } else {
    player.pause();
    player.removeAttribute("src");
    player.dataset.for = "";
    showPhoto(id, thumb, d && d.file_name);
  }
}

/* Erst die Vorschau, dann das Original.

   Die Grossansicht zeigte nur die 1280-px-Kachel -- scharf genug zum
   Blaettern, aber nicht zum Ansehen, und wer das Bild in den Explorer zog,
   bekam diese Kachel als `thumb.jpg`. Jetzt steht die Kachel sofort da (sie
   liegt im Cache), und das Original ersetzt sie, sobald es geladen ist. Die
   Adresse endet auf den echten Dateinamen, also legt Ziehen die
   Originaldatei unter ihrem Namen ab.

   Nur Formate, die ein Browser zeichnet; ein HEIC oder RAW bleibt Kachel. */
const SHOWN_AS_IS = /\.(jpe?g|png|gif|webp|avif|bmp)$/i;

function originalUrl(id, name) {
  return `/api/photos/${encodeURIComponent(id)}/media/${encodeURIComponent(name)}`;
}

function showPhoto(id, thumb, name) {
  const img = $("lb-img");
  if (img.dataset.for !== id) {
    img.dataset.for = id;
    img.dataset.name = "";
    img.src = thumb;
  }
  if (!name || img.dataset.name === name) return;
  img.dataset.name = name;
  if (!SHOWN_AS_IS.test(name)) return;
  const url = originalUrl(id, name);
  const full = new Image();
  full.onload = () => {
    // Inzwischen weitergeblaettert? Dann gehoert das Original nicht mehr hierher.
    if (img.dataset.for === id) img.src = url;
  };
  full.src = url;
}

/* Ziehen in den Explorer: in Chrome und Edge die Originaldatei unter ihrem
   Namen -- auch solange noch die Kachel zu sehen ist, und auch bei HEIC. */
function onDragImage(e) {
  const img = e.currentTarget;
  const { for: id, name } = img.dataset;
  if (!id || !name || !e.dataTransfer) return;
  const url = new URL(originalUrl(id, name), location.origin).href;
  e.dataTransfer.setData("DownloadURL", `application/octet-stream:${name}:${url}`);
}

/** Das Foto, das gerade zu sehen ist. */
function shownId() {
  return (lbPhotos[lbIndex] || {}).id;
}

function openLightbox(i) {
  lbIndex = Math.max(0, Math.min(i, lbPhotos.length - 1));
  const ph = lbPhotos[lbIndex];
  if (!ph) return;
  showMedia(ph, ph);
  const parts = [ph.caption_display, ph.caption_de].filter(Boolean);
  $("lb-cap").innerHTML = `${parts.map(escapeHtml).join("<br>")}
    <span class="muted"> — ${lbIndex + 1} von ${lbPhotos.length}</span>`;
  setLbInfoOpen(lbInfoOpen());
  $("lightbox").classList.remove("hidden");
  // Bis die Angaben zu diesem Foto da sind, gehoeren Knoepfe und Gesichter noch
  // zum vorigen -- also wirken sie so lange nicht.
  $("lb-info").dataset.photoId = "";
  $("lb-faces").classList.add("hidden");
  rememberPhoto(ph.id);
  loadPhotoInfo(ph.id);
}

function gpsPair(gps) {
  if (!Array.isArray(gps) || gps.length < 2) return null;
  const lat = Number(gps[0]), lon = Number(gps[1]);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  return { lat, lon };
}

const FILE_WARN = {
  truncated: "Datei fehlerhaft — JPEG unvollständig (Transfer abgebrochen?)",
  unreadable: "Datei fehlerhaft — Bild nicht lesbar",
  missing: "Datei fehlt auf der Platte",
};

function fillFileWarn(code) {
  const el = $("lb-file-warn");
  if (!el) return;
  const text = FILE_WARN[code] || "";
  el.textContent = text;
  el.classList.toggle("hidden", !text);
}

function fillMap(gps) {
  const box = $("lb-map");
  if (!box) return;
  const pair = gpsPair(gps);
  const frame = $("lb-map-frame");
  if (!pair) {
    box.classList.add("hidden");
    if (frame) frame.src = "about:blank";
    return;
  }
  const { lat, lon } = pair;
  // OSM-Embed hat kein zoom=; der Ausschnitt ist die Zoomstufe.
  // ~800 m Breite ≈ Straße / Häuserblock, nicht der ganze Bezirk.
  const spanM = 400;
  const dLat = spanM / 111320;
  const dLon = spanM / (111320 * Math.cos((lat * Math.PI) / 180) || 1);
  const bbox = [lon - dLon, lat - dLat, lon + dLon, lat + dLat].join(",");
  box.classList.remove("hidden");
  if (frame) {
    frame.src = `https://www.openstreetmap.org/export/embed.html?bbox=${encodeURIComponent(bbox)}&layer=mapnik&marker=${lat},${lon}`;
  }
  const link = $("lb-map-link");
  if (link) link.href = `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=16/${lat}/${lon}`;
  $("lb-map-coord").textContent = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
}

async function loadPhotoInfo(id, opts = {}) {
  const dl = $("lb-meta");
  dl.innerHTML = "<dt class='muted'>lädt …</dt><dd></dd>";
  let d;
  try { d = await api(`/api/photos/${encodeURIComponent(id)}`); }
  catch (e) {
    if (shownId() === id) dl.innerHTML = `<dt class='muted'>Fehler</dt><dd>${escapeHtml(e.message)}</dd>`;
    return;
  }
  // Inzwischen weitergeblaettert: diese Antwort gehoert zu einem anderen Foto.
  // Ohne das zeigte die Ansicht B, und Beschreibung und Papierkorb trafen A.
  if (shownId() !== id) return;
  $("lb-info").dataset.photoId = id;
  showMedia(lbPhotos[lbIndex] || { id }, d);

  const fmtSize = (b) => b ? `${(b / 1048576).toFixed(1)} MB` : null;
  const dateLine = d.date
    ? `${d.date}${d.date_source ? ` · ${DATE_SOURCE_LABEL[d.date_source] || d.date_source}` : ""}`
      + (d.date_confidence != null && d.date_confidence < 0.9 ? ` (unsicher)` : "")
    : null;

  // Jede Zeile ist zugleich ein mögliches Suchkriterium.
  // Die Kennung zuerst: sie ist das, was sich in einem Chat benennen lässt.
  const rows = [
    ["Kennung", id],
    ["Medium", d.kind === "video" ? "Video" : "Foto"],
    ["Dauer", d.kind === "video" && d.duration_s
      ? `${Math.round(Number(d.duration_s))} s` : null],
    ["Aufnahmedatum", dateLine],
    ["Album", d.folder_name],
    ["Serie", d.event_name],
    ["Ereignis", d.caption_display],
    ["Personen", (d.person_names || []).join(", ")],
    ["Vermutlich", (d.person_suggestions || []).join(", ")],
    ["Gesichter erkannt", d.face_count],
    ["Notizen", (d.annotations || []).join(", ")],
    ["Szene", (d.scene_tags || []).join(", ")],
    ["Ort", d.location],
    ["GPS", (() => {
      const g = gpsPair(d.gps);
      return g ? `${g.lat.toFixed(5)}, ${g.lon.toFixed(5)}` : null;
    })()],
    ["Kamera", d.camera],
    ["Datei", d.file_name],
    ["Ordner", d.file_path ? d.file_path.replace(/\/[^/]+$/, "") : null],
    ["Nummer im Album", d.sequence_in_folder],
    ["Größe", fmtSize(d.file_size)],
    ["Datei geändert", d.file_mtime ? d.file_mtime.slice(0, 10) : null],
    ["Indiziert", d.ingested_at ? d.ingested_at.slice(0, 10) : null],
  ].filter(([, v]) => v !== null && v !== undefined && v !== "");

  dl.innerHTML = rows.map(([k, v]) => {
    if (k === "Kennung") {
      return `<dt>${escapeHtml(k)}</dt><dd class="lb-id"><code id="lb-photo-id">${escapeHtml(id)}</code>`
        + `<button type="button" class="mini" id="lb-copy-id" title="Kennung kopieren">Kopieren</button></dd>`;
    }
    return `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(String(v))}</dd>`;
  }).join("");

  $("lb-caption").value = d.caption_de || "";
  const overlay = [d.caption_display, d.caption_de].filter(Boolean);
  $("lb-cap").innerHTML = `${overlay.map(escapeHtml).join("<br>")}
    <span class="muted"> — ${lbIndex + 1} von ${lbPhotos.length}</span>`;
  /* "Behalten" und "Speichern" taten dasselbe: beide schickten den Feldinhalt
     mit lock: true. Der Nutzer suchte einen Unterschied, den es nicht gab.

     Jetzt hat der zweite Knopf eine eigene Aufgabe -- die Beschreibung des
     Modells uebernehmen, ohne sie anzufassen -- und ist nur da, wenn es die
     ueberhaupt zu uebernehmen gibt: eine da, noch nicht gesperrt, nichts
     getippt. */
  $("lb-caption").dataset.stored = d.caption_de || "";
  const alt = (d.caption_stale || []).join(", ");
  $("lb-cap-state").textContent = alt
    ? `nennt noch ${alt}, auf dem Bild so nicht benannt — ${d.caption_locked
      ? "von Hand geschrieben, bitte selbst anpassen" : "wird beim nächsten Lauf neu beschrieben"}`
    : d.caption_locked
    ? "von Hand — bleibt bei neuen Läufen erhalten"
    : (d.caption_de ? "vom Modell erzeugt" : "noch keine Beschreibung");
  updateKeepButton(Boolean(d.caption_locked));
  fillMap(d.gps);
  fillFileWarn(d.file_warning);
  const accept = $("lb-date-accept");
  if (accept) {
    accept.classList.remove("hidden");
    const estimated = d.date && DATE_ESTIMATED.has(d.date_source);
    $("lb-accept-date").classList.toggle("hidden", !estimated);
    $("lb-date-hint").textContent = estimated
      ? "Aufnahmedatum ist geschätzt — oft trotzdem passend, oder hier korrigieren."
      : "Wenn Ordner oder Nachbarn ein anderes Datum nahelegen — hier setzen.";
    $("lb-date-input").value = d.date || "";
    $("lb-date-state").textContent = "";
  }
  $("lb-info").dataset.dateSource = d.date_source || "";

  // Der Knopf gehoert zu *diesem* Foto -- sonst steht beim naechsten noch
  // "Zurückholen" da, und ein Klick darauf holt etwas zurück, das nie weg war.
  const trash = $("lb-trash");
  if (trash) {
    trash.dataset.back = d.trashed_at ? "1" : "";
    trash.textContent = d.trashed_at ? "Zurückholen" : "In den Papierkorb";
    trash.classList.toggle("danger", !d.trashed_at);
    $("lb-trash-state").textContent = d.trashed_at ? "liegt im Papierkorb." : "";
  }

  // Der Gesichtsstreifen laedt sich nach einer Zuordnung selbst neu und
  // ruft dann hier zurueck -- ohne `skipFaces` wuerden sich die beiden
  // gegenseitig immer wieder neu laden.
  if (!opts.skipFaces) {
    mountFaceStrip($("lb-faces"), id, {
      onChange: () => loadPhotoInfo(id, { skipFaces: true }),
    });
  }
}

function updateKeepButton(locked) {
  const feld = $("lb-caption");
  const gespeichert = feld.dataset.stored || "";
  const unveraendert = feld.value === gespeichert;
  $("lb-keep-caption").classList.toggle(
    "hidden", locked || !gespeichert.trim() || !unveraendert);
}

async function trashFromLightbox(id, back) {
  const state = $("lb-trash-state");
  const btn = $("lb-trash");
  state.textContent = back ? "hole zurück …" : "merkt vor …";
  btn.disabled = true;
  try {
    await api("/api/trash", {
      method: "POST",
      body: JSON.stringify({ photo_ids: [id], trashed: !back }),
    });
  } catch (e) {
    btn.disabled = false;
    if (shownId() === id) state.textContent = `Fehlgeschlagen: ${String(e.message || e).slice(0, 120)}`;
    return;
  }
  btn.disabled = false;
  if (shownId() !== id) return;
  btn.dataset.back = back ? "" : "1";
  btn.textContent = back ? "In den Papierkorb" : "Zurückholen";
  btn.classList.toggle("danger", back);
  state.textContent = back
    ? "wieder da."
    : "Im Papierkorb. Aus Suche, Serien und Alben sofort weg — von der Karte "
      + "erst beim nächsten Rechnen.";
}

function closeLightbox() {
  $("lightbox").classList.add("hidden");
  rememberPhoto(null);
  const player = $("lb-video");
  if (player) {
    player.pause();
    player.removeAttribute("src");
    player.dataset.for = "";
  }
  fillMap(null);
  fillFileWarn(null);
}

function stepLightbox(d) { if (!$("lightbox").classList.contains("hidden")) openLightbox(lbIndex + d); }

/* Die Listener einmal binden -- nach dem Vorbild von trash/index.js.

   Der Riegel ist hier nicht optional: initTrash wird von app.js hinter einem
   eigenen trashBound aufgerufen, diese Funktion hat keinen solchen Aufrufer.
   Ohne ihn haengt ein zweiter Aufruf jeden Handler ein zweites Mal ein, und
   ein Klick auf "Speichern" schickte zwei Anfragen.

   Zwei Bindungen gehen an document (Tasten, Hintergrundklick) statt an ein
   Element der Grossansicht -- sie pruefen selbst, ob sie gemeint sind. */
let bound = false;

export function bindLightbox() {
  if (bound) return;
  bound = true;

  bindFaceStrip($("lb-faces"));
  $("lb-img").addEventListener("dragstart", onDragImage);
  $("lb-toggle").addEventListener("click", () => setLbInfoOpen(false));
  $("lb-reveal").addEventListener("click", () => setLbInfoOpen(true));
  $("lb-info").addEventListener("click", async (e) => {
    const btn = e.target.closest("#lb-copy-id");
    if (!btn) return;
    const id = $("lb-info").dataset.photoId;
    if (!id) return;
    try {
      await navigator.clipboard.writeText(id);
      btn.textContent = "Kopiert";
      setTimeout(() => { if (btn.textContent === "Kopiert") btn.textContent = "Kopieren"; }, 1500);
    } catch {
      btn.textContent = "fehlgeschlagen";
    }
  });
  $("lb-caption").addEventListener("input", () => updateKeepButton(false));
  $("lb-save-caption").addEventListener("click", async () => {
    const id = $("lb-info").dataset.photoId;
    if (!id) return;
    $("lb-cap-state").textContent = "speichert …";
    try {
      const res = await api(`/api/photos/${encodeURIComponent(id)}/caption`, {
        method: "POST",
        body: JSON.stringify({ caption_de: $("lb-caption").value, lock: true }),
      });
      const ph = lbPhotos.find((p) => p.id === id);
      if (ph) ph.caption_de = res.caption_de;
      if (shownId() !== id) return;
      await loadPhotoInfo(id);
      $("lb-cap-state").textContent = res.locked
        ? "gespeichert — bleibt bei neuen Läufen erhalten"
        : "gespeichert";
    } catch (err) {
      $("lb-cap-state").textContent = `Fehler: ${String(err.message || err).slice(0, 120)}`;
    }
  });
  $("lb-accept-date").addEventListener("click", async () => {
    const id = $("lb-info").dataset.photoId;
    if (!id) return;
    $("lb-date-state").textContent = "schreibt …";
    try {
      const res = await api(`/api/photos/${encodeURIComponent(id)}/accept-date`, { method: "POST" });
      if (shownId() !== id) return;
      await loadPhotoInfo(id);
      $("lb-date-state").textContent = res.written
        ? "übernommen — steht jetzt in den Bilddaten"
        : "übernommen im Index" + (res.exif_reason ? ` (Datei: ${res.exif_reason})` : "");
    } catch (err) {
      $("lb-date-state").textContent = `Fehler: ${String(err.message || err).slice(0, 120)}`;
    }
  });
  $("lb-set-date").addEventListener("click", async () => {
    const id = $("lb-info").dataset.photoId;
    const day = $("lb-date-input").value;
    if (!id || !day) return;
    $("lb-date-state").textContent = "schreibt …";
    try {
      const res = await api(`/api/photos/${encodeURIComponent(id)}/date`, {
        method: "POST",
        body: JSON.stringify({ date: day }),
      });
      if (shownId() !== id) return;
      await loadPhotoInfo(id);
      $("lb-date-state").textContent = res.written
        ? "gesetzt — steht in Index und Datei"
        : "gesetzt im Index" + (res.exif_reason ? ` (Datei: ${res.exif_reason})` : "");
    } catch (err) {
      $("lb-date-state").textContent = `Fehler: ${String(err.message || err).slice(0, 120)}`;
    }
  });
  $("lb-trash").addEventListener("click", () => {
    const id = $("lb-info").dataset.photoId;
    if (!id) return;
    trashFromLightbox(id, $("lb-trash").dataset.back === "1");
  });
  $("lb-keep-caption").addEventListener("click", async () => {
    const id = $("lb-info").dataset.photoId;
    // Ausdruecklich der gespeicherte Text, nicht der im Feld: uebernommen wird,
    // was das Modell geschrieben hat.
    const text = $("lb-caption").dataset.stored || "";
    if (!id || !text.trim()) return;
    $("lb-cap-state").textContent = "übernimmt …";
    try {
      await api(`/api/photos/${encodeURIComponent(id)}/caption`, {
        method: "POST",
        body: JSON.stringify({ caption_de: text, lock: true }),
      });
      if (shownId() !== id) return;
      await loadPhotoInfo(id);
    } catch (err) {
      $("lb-cap-state").textContent = `Fehler: ${String(err.message || err).slice(0, 120)}`;
    }
  });
  document.querySelector(".lb-close").addEventListener("click", closeLightbox);
  document.querySelector(".lb-prev").addEventListener("click", () => stepLightbox(-1));
  document.querySelector(".lb-next").addEventListener("click", () => stepLightbox(1));
  $("lightbox").addEventListener("click", (e) => { if (e.target.id === "lightbox") closeLightbox(); });
  document.addEventListener("keydown", (e) => {
    if ($("lightbox").classList.contains("hidden")) return;
    // Beim Tippen kein Blättern und kein Umschalten -- geprueft wurde vorher
    // nur TEXTAREA, und das Namensfeld ist ein INPUT.
    if (isTyping(e)) return;
    if (e.key === "Escape") closeLightbox();
    if (e.key === "ArrowLeft") stepLightbox(-1);
    if (e.key === "ArrowRight") stepLightbox(1);
    if (e.key === "i") setLbInfoOpen(!lbInfoOpen());
  });
}
