/* Hinweis, wenn die Datenbank nicht zur Fassung von PhotoVault passt (#117).

   Der Qdrant-Client schreibt das nur ins Protokoll des Servers; wer die
   Oberfläche benutzt, liest dort nie. Gesperrt wird nichts. */

import { feature } from "./capabilities.js";

export async function watchDatabase() {
  const db = await feature("database");
  if (db.ok) return;
  const banner = document.createElement("div");
  banner.className = "pv-media-banner";
  banner.setAttribute("role", "status");
  const text = document.createElement("span");
  text.className = "pv-media-banner-text";
  text.textContent = `${db.why} ${db.lost}`;
  const hide = document.createElement("button");
  hide.type = "button";
  hide.className = "mini ghost";
  hide.textContent = "ausblenden";
  hide.addEventListener("click", () => banner.remove());
  banner.append(text, hide);
  const host = document.querySelector("header.top");
  if (host) host.after(banner);
  else document.body.prepend(banner);
}
