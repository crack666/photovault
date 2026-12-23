/* Ordnernamen sind Text, kein HTML -- auf einem NAS darf ein Ordner `<` heissen. */

import assert from "node:assert/strict";
import { it } from "node:test";

import { aufbauen } from "./dom-attrappe.mjs";

aufbauen(async () => ({}));
const { choiceHtml } = await import("../../web/static/atlas/index.js");

it("ein Ordnername mit HTML bleibt Text", () => {
  const space = `<img src=x onerror="alert(1)">`;
  const html = choiceHtml({ space, path: `/p/${space}/Neu`, here: 0, shown: true }, "");
  assert.ok(!html.includes("<img"), html);
  assert.ok(!html.includes(`onerror="`), html);
});
