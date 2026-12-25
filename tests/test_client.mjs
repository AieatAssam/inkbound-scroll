// Run with: node tests/test_client.mjs
import assert from "node:assert/strict";
import { tidyScroll } from "../public/js/archive.js";
import { rememberRoom, recallRoom, forgetRoom, retryDelay } from "../public/js/rejoin.js";

const kept = new Map();
globalThis.sessionStorage = {
  getItem: (k) => kept.get(k) ?? null,
  setItem: (k, v) => kept.set(k, v),
  removeItem: (k) => kept.delete(k),
};

// the seat survives a refresh, and is forgotten on leaving
assert.equal(recallRoom(), null);
rememberRoom({ code: "ABCD", seat: "s3cret" });
assert.deepEqual(recallRoom(), { code: "ABCD", seat: "s3cret" });
forgetRoom();
assert.equal(recallRoom(), null);
kept.set("inkbound-room", "{broken");
assert.equal(recallRoom(), null);

// reconnect delays grow, then stay capped
assert.deepEqual([0, 1, 2, 5, 50].map((n) => retryDelay(n, 1)), [1000, 2000, 4000, 30000, 30000]);
assert.equal(retryDelay(0, 0), 750);

// kept scrolls: only plain PNG drawings and real chapters get through
const png = "data:image/png;base64,iVBORw0KGgo=";
const drawings = [png, `${png}" onerror="alert(1)`, "https://example.com/a.png",
  "data:image/svg+xml;base64,AAAA", { evil: 1 }, undefined];
assert.deepEqual(
  tidyScroll({ id: 1, history: [null, "x", ...drawings.map((drawing) => ({ drawing }))] })
    .history.map((h) => h.drawing),
  [png, undefined, undefined, undefined, undefined, undefined]);
assert.deepEqual(tidyScroll({ history: null }).history, []);

console.log("ok");
