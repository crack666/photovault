/* Die Kopfzeile — einmal beschrieben, auf beiden Seiten dieselbe.

   Vorher stand sie zweimal im HTML, und auf der Jobs-Seite war sie auf zwei
   Einträge zusammengeschrumpft: von dort kam man nur zu „Wer ist das?"
   zurück. Wer auf der Jobs-Seite steht, will aber genauso zu den Serien.

   Die Tabs von `index.html` schalten innerhalb der Seite um; von einer
   anderen Seite aus wird daraus ein Sprung mit `?tab=`. Deshalb kennt diese
   Datei beide Fälle und `index.html` liest den Parameter beim Laden. */

/* `main` steht am Handy in der Leiste unten, der Rest hinter „Mehr“. Bis
   24.12.2026 lagen dort alle acht nebeneinander: 807 px auf einem 390 px
   breiten Bildschirm, und alles ab „Personen“ war nicht zu sehen (#99). */
export const TABS = [
  { id: "photos", label: "Fotos", main: true },
  { id: "search", label: "Suche", main: true },
  { id: "people", label: "Personen", main: true },
  { id: "label", label: "Wer ist das?" },
  { id: "unknown", label: "Unbekannte" },
  { id: "events", label: "Serien" },
  { id: "atlas", label: "Atlas" },
  { id: "trash", label: "Papierkorb" },
];

export const JOBS_PAGE = "/jobs.html";

/** Adresse eines Tabs von einer anderen Seite aus.
 *
 * Ausgelagert, weil sie sonst abgeschrieben wird: die Jobs-Seite verlinkte
 * Schritt 4 auf `/index.html?tab=label` und lief damit in ein 404 — die
 * Anwendung liegt unter `/`, eine `index.html` gibt es als Route nicht.
 * Wer von aussen auf einen Tab zeigt, nimmt das hier.
 */
export function tabUrl(id) {
  return `/?tab=${encodeURIComponent(id)}`;
}

/**
 * @param {Element} host   das <nav>
 * @param {object} o
 * @param {string} [o.active]   aktive Tab-Kennung, oder "jobs"
 * @param {boolean} [o.inPlace] true auf index.html: Tabs schalten hier um
 */
export function renderNav(host, { active = TABS[0].id, inPlace = false } = {}) {
  host.innerHTML = TABS.map((t) => {
    const cls = `tab${t.main ? "" : " more"}${inPlace && t.id === active ? " on" : ""}`;
    return inPlace
      ? `<button class="${cls}" data-tab="${t.id}">${t.label}</button>`
      : `<a class="${cls}" href="${tabUrl(t.id)}">${t.label}</a>`;
  }).join("") + (active === "jobs"
    ? `<span class="tab more on">Jobs</span>`
    : `<a class="tab more" href="${JOBS_PAGE}">Jobs</a>`)
    + `<button type="button" class="tab nav-more" aria-expanded="false">Mehr</button>`;
  const more = host.querySelector(".nav-more");
  const open = (on) => {
    host.classList.toggle("open", on);
    more.setAttribute("aria-expanded", String(on));
  };
  // Jede Wahl schließt die Liste wieder, und ein Tipp daneben auch.
  host.addEventListener("click", (e) => open(Boolean(e.target.closest(".nav-more")) && !host.classList.contains("open")));
  document.addEventListener("click", (e) => { if (!host.contains(e.target)) open(false); });
  markNav(host);
}

/** Steht der aktive Reiter hinter „Mehr“, trägt „Mehr“ die Markierung und seinen Namen. */
export function markNav(host) {
  const more = host.querySelector(".nav-more");
  const hidden = host.querySelector(".tab.more.on");
  more.classList.toggle("on", Boolean(hidden));
  more.textContent = hidden ? hidden.textContent : "Mehr";
}

/** Welcher Tab ist gemeint? `?tab=` gewinnt, sonst der erste. */
export function tabFromUrl() {
  const want = new URLSearchParams(location.search).get("tab");
  return TABS.some((t) => t.id === want) ? want : TABS[0].id;
}

/** Foto-Kennung aus der Adresse — damit ein Beispiel sich benennen lässt. */
export function photoFromUrl() {
  return (new URLSearchParams(location.search).get("photo") || "").trim();
}

/* Die Adresse mitführen, damit ein Tab teilbar und der Zurück-Knopf sinnvoll ist.
   `push` legt einen Schritt an, zu dem die Zurück-Geste am Handy zurückkehrt;
   ohne ihn verließ sie PhotoVault. */
export function rememberTab(id, { push = false } = {}) {
  const url = new URL(location.href);
  if (id === TABS[0].id) url.searchParams.delete("tab");
  else url.searchParams.set("tab", id);
  // Die geöffnete Person gehört zum Personen-Tab, nicht zu den anderen.
  if (id !== "people") url.searchParams.delete("person");
  if (id !== "photos") url.searchParams.delete("album");
  if (push && url.href !== location.href) history.pushState(null, "", url);
  else history.replaceState(history.state, "", url);
}

/** Welche Person ist geöffnet? Ihre Kennung, nicht ihr Name: der ändert sich beim Umbenennen. */
export function personFromUrl() {
  return (new URLSearchParams(location.search).get("person") || "").trim();
}

export function rememberPerson(id, { push = false } = {}) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("person", id);
  else url.searchParams.delete("person");
  if (push && url.href !== location.href) history.pushState(null, "", url);
  else history.replaceState(history.state, "", url);
}

/** Dieselbe Adresse trägt die Foto-Kennung, solange die Grossansicht offen ist. */
export function rememberPhoto(id) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("photo", id);
  else url.searchParams.delete("photo");
  // Der Zustand bleibt: daran erkennt die Großansicht ihren eigenen Schritt.
  history.replaceState(history.state, "", url);
}
