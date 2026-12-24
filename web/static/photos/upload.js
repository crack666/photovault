/* Fotos vom Handy hereinholen: auswählen, hochladen, einlesen.

   Eine Datei je Anfrage und eine nach der anderen. Bricht das WLAN ab, fehlt
   eine Datei und nicht der ganze Stapel, und ein zweiter Versuch mit denselben
   Fotos legt nichts doppelt ab. */

import { api } from "../core/api.js";
import { $, escapeHtml, num } from "../core/dom.js";

let running = false;
let done = () => {};

function say(html) {
  $("up-box").classList.remove("hidden");
  $("up-text").innerHTML = html;
}

async function send(file) {
  const p = new URLSearchParams({ name: file.name });
  if (file.lastModified) p.set("modified", String(file.lastModified / 1000));
  return api(`/api/upload?${p}`, {
    method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" },
  });
}

/** Der Grund aus einer Antwort wie `409 {"detail":"…"}`. */
export function reason(err) {
  const text = String(err.message || err);
  const m = text.match(/"detail"\s*:\s*("(?:[^"\\]|\\.)*")/);
  return m ? JSON.parse(m[1]) : text.slice(0, 160);
}

export async function uploadFiles(files) {
  if (running || !files.length) return;
  running = true;
  $("up-go").classList.add("hidden");
  let saved = 0, known = 0, trashed = 0, waiting = 0;
  const failed = [];
  for (const [i, file] of files.entries()) {
    say(`Lädt ${num(i + 1)} von ${num(files.length)} … Bitte die Seite offen lassen.`);
    try {
      const r = await send(file);
      if (r.saved) saved++;
      else if (r.already === "papierkorb") trashed++;
      else if (r.already === "wartet") waiting++;
      else known++;
    } catch (e) {
      failed.push([file.name, reason(e)]);
    }
  }
  running = false;
  const lines = [];
  if (saved) lines.push(`<b>${num(saved)} angekommen.</b> Zu sehen sind sie nach dem Einlesen.`);
  if (waiting) lines.push(`Schon abgelegt, aber noch nicht eingelesen: ${num(waiting)}.`);
  if (known) lines.push(known === 1 ? "1 war schon da." : `${num(known)} waren schon da.`);
  if (trashed) lines.push(`Im Papierkorb und deshalb nicht noch einmal abgelegt: ${num(trashed)}.`);
  if (failed.length) {
    lines.push(`<b>${num(failed.length)} nicht angekommen:</b> ${escapeHtml(failed[0][0])}: ${escapeHtml(failed[0][1])}`
      + (failed.length > 1 ? ` (und ${num(failed.length - 1)} weitere)` : ""));
  }
  say(lines.join("<br>"));
  $("up-go").classList.toggle("hidden", !saved && !waiting);
}

/** Neue Dateien einlesen und warten, bis der Lauf fertig ist. */
async function readIn() {
  $("up-go").classList.add("hidden");
  try {
    await api("/api/jobs/run", { method: "POST", body: JSON.stringify({ job: "ingest" }) });
  } catch (e) {
    say(`Einlesen geht gerade nicht: ${escapeHtml(reason(e))}<br>Die Fotos sind sicher abgelegt und kommen beim nächsten Einlesen dazu.`);
    $("up-go").classList.remove("hidden");
    return;
  }
  const since = Date.now() / 1000 - 5;
  say("Wird eingelesen … Das dauert ein paar Minuten. Du kannst PhotoVault weiter benutzen.");
  for (let n = 0; n < 360; n++) {
    await new Promise((r) => setTimeout(r, 5000));
    let job;
    try {
      job = (await api("/api/jobs?kind=ingest&limit=1")).jobs[0];
    } catch { continue; }   // Aussetzer: beim nächsten Mal wieder fragen
    if (!job || (job.started_at || 0) < since || job.status === "running") continue;
    say(job.status === "done" ? "<b>Fertig.</b> Die neuen Fotos sind da."
      : "Das Einlesen ist nicht sauber durchgelaufen. Der Grund steht unter „Jobs“.");
    done();
    return;
  }
  say("Das Einlesen läuft noch. Den Stand zeigt „Jobs“.");
}

export function bindUpload(onDone) {
  done = onDone;
  $("up-pick").addEventListener("click", async () => {
    if (running) return;
    let state;
    try { state = await api("/api/upload"); } catch (e) { state = { ready: false, why: reason(e) }; }
    if (!state.ready) { say(`Hochladen geht gerade nicht: ${escapeHtml(state.why)}`); return; }
    $("up-file").click();
  });
  $("up-file").addEventListener("change", () => {
    const files = [...$("up-file").files];
    // Sonst meldet dieselbe Auswahl beim zweiten Mal keine Änderung.
    $("up-file").value = "";
    uploadFiles(files);
  });
  $("up-go").addEventListener("click", readIn);
  $("up-close").addEventListener("click", () => { if (!running) $("up-box").classList.add("hidden"); });
  window.addEventListener("beforeunload", (e) => { if (running) e.preventDefault(); });
}
