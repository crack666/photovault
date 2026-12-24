/* Doppelte Dateien finden und die Kopien in den Papierkorb legen.

   Gelöscht wird hier nichts: Es bleibt bei der ersten Stufe, und die nimmt
   „Rückgängig“ sofort zurück. Kopien, an denen etwas hängt, das der anderen
   fehlt, lässt der Sammelknopf aus; dafür gibt es einen eigenen je Gruppe. */

import { api, thumbUrl } from "../core/api.js";
import { $, escapeHtml, num } from "../core/dom.js";
import { notify } from "../core/modal.js";

let groups = [];
let info = null;
let changed = () => {};

const mb = (bytes) => `${(bytes / 1048576).toLocaleString("de-DE", { maximumFractionDigits: 1 })} MB`;
const lastDir = (path) => String(path || "").split("/").filter(Boolean).slice(-2).join(" / ");

/** Kopien, die ohne Verlust wegkönnen. */
export function safeCopies(list) {
  return list.flatMap((g) => g.copies.filter((c) => !c.extra).map((c) => c.id));
}

function paint() {
  const safe = safeCopies(groups);
  const rest = info.total_groups - groups.length;
  $("dup-list").innerHTML = !groups.length
    ? "<p class='muted'>Keine doppelten Dateien gefunden. Verkleinerte Kopien, etwa aus WhatsApp, zählen nicht dazu: Sie sind eigene Dateien.</p>"
    : `<p><b>${num(info.copies)} überzählige ${info.copies === 1 ? "Kopie" : "Kopien"}</b> von ${num(info.total_groups)} Aufnahmen, zusammen ${mb(info.bytes)}.
        ${rest > 0 ? `Gezeigt sind die ersten ${num(groups.length)} Aufnahmen; der Rest kommt danach.` : ""}</p>
      ${safe.length ? `<button type="button" class="primary" id="dup-all">${num(safe.length)} ${safe.length === 1 ? "Kopie" : "Kopien"} in den Papierkorb</button>` : ""}
      <div class="dup-groups">${groups.map((g, i) => `
        <div class="dup">
          <img src="${thumbUrl(g.keep.id, 320)}" alt="" loading="lazy">
          <div>
            <p><b>Bleibt:</b> ${escapeHtml(lastDir(g.keep.folder))}</p>
            ${g.copies.map((c) => `<p class="muted">Kopie: ${escapeHtml(lastDir(c.folder))}${c.extra
              ? `<br><span class="dup-extra">Bitte selbst entscheiden: ${escapeHtml(c.extra)}.</span>` : ""}</p>`).join("")}
            <button type="button" class="mini" data-dup="${i}">Nur diese aufräumen</button>
          </div>
        </div>`).join("")}</div>`;
  const all = $("dup-all");
  if (safe.length && all) all.onclick = () => discard(safe);
}

async function find() {
  $("dup-list").innerHTML = "<p class='muted'>Vergleicht die Dateien …</p>";
  $("dup-find").disabled = true;
  try {
    info = await api("/api/library/duplicates");
    ({ groups } = info);
    paint();
  } catch (e) {
    $("dup-list").innerHTML = `<p class="muted">Hat nicht geklappt: ${escapeHtml(String(e.message || e).slice(0, 160))}</p>`;
  } finally {
    $("dup-find").disabled = false;
  }
}

async function mark(ids, trashed) {
  // `copies_only`: Die Liste kann alt sein. Der Server legt nur weg, was jetzt noch Kopie ist.
  const r = await api("/api/trash", {
    method: "POST", body: JSON.stringify({ photo_ids: ids, trashed, copies_only: trashed }),
  });
  document.dispatchEvent(new CustomEvent("pv:trashed", { detail: { ids, trashed } }));
  await Promise.all([find(), changed()]);
  return r;
}

async function discard(ids) {
  let done;
  try {
    done = await mark(ids, true);
  } catch (e) {
    notify(`Hat nicht geklappt: ${String(e.message || e).slice(0, 120)}`, { kind: "error" });
    return;
  }
  const n = done.trashed;
  const left = done.skipped
    ? ` ${num(done.skipped)} blieben liegen: Seit dem Suchen hat sich dort etwas geändert.` : "";
  if (!n) { notify(left.trim()); return; }
  notify(`${num(n)} ${n === 1 ? "Kopie" : "Kopien"} im Papierkorb. Je eine Datei bleibt.${left}`,
         { undo: () => mark(ids, false) });
}

export function bindDuplicates(onChange) {
  changed = onChange;
  $("dup-find").addEventListener("click", find);
  $("dup-list").addEventListener("click", (e) => {
    const b = e.target.closest("[data-dup]");
    if (b) discard(groups[Number(b.dataset.dup)].copies.map((c) => c.id));
  });
}
