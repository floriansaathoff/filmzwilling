import { test } from "node:test";
import assert from "node:assert/strict";
import { applyKey, KEY_ROWS, PAD_KEYS, typedChar } from "../../src/filmzwilling/web/static/js/keyboard.js";

const typeAll = (keys) => keys.reduce((value, key) => applyKey(value, key).value, "");

test("rows are straight columns", () => {
  for (const row of KEY_ROWS) assert.equal(row.length, 11);
});

test("words start upper case, continue lower case", () => {
  assert.equal(typeAll(["D", "E", "R", "space", "P", "A", "T", "E"]), "Der Pate");
  assert.equal(typeAll(["Ü", "B", "E", "R"]), "Über");
  assert.equal(typeAll(["S", "P", "I", "D", "E", "R", "-", "M", "A", "N"]), "Spider-Man");
  assert.equal(typedChar("Stra", "ß"), "ß");
  assert.equal(typedChar("", "ß"), "ß");
  assert.equal(typedChar("Rocky ", "2"), "2");
});

test("space, backspace, clear, done", () => {
  assert.equal(applyKey("", "space").value, "");
  assert.equal(applyKey("Alien ", "space").value, "Alien ");
  assert.equal(applyKey("Alien", "backspace").value, "Alie");
  assert.equal(applyKey("", "backspace").value, "");
  assert.equal(applyKey("Alien", "clear").value, "");
  assert.deepEqual(applyKey("Alien", "done"), { value: "Alien", done: true });
  assert.equal(applyKey("x".repeat(200), "A").value.length, 200);
  assert.equal(applyKey("Alien", "unknown").value, "Alien");
});

test("controller shortcuts", () => {
  assert.deepEqual(PAD_KEYS, { x: "backspace", y: "space", start: "done" });
});
