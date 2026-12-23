import assert from "node:assert/strict";
import test from "node:test";

import { PIN_KEYS, PinEntry } from "../../src/filmzwilling/web/static/js/pin.js";

const type = (entry, digits) => [...digits].map((d) => entry.press(d)).at(-1);

test("keypad has three columns with every digit", () => {
  assert.equal(PIN_KEYS.length % 3, 0);
  for (let i = 0; i < 10; i++) assert.ok(PIN_KEYS.includes(String(i)));
});

test("four digits finish the entry, more are ignored", () => {
  const entry = new PinEntry();
  assert.equal(type(entry, "012").type, "typed");
  assert.deepEqual(entry.press("9"), { type: "done", pin: "0129" });
  assert.equal(entry.press("1").type, "ignored");
  entry.reset();
  assert.equal(entry.digits, "");
});

test("delete removes a digit, back leaves, other keys do nothing", () => {
  const entry = new PinEntry();
  assert.equal(entry.press("delete").type, "ignored");
  type(entry, "12");
  entry.press("delete");
  assert.equal(entry.digits, "1");
  assert.equal(entry.press("a").type, "ignored");
  assert.equal(entry.press("back").type, "leave");
});

test("a new PIN is typed twice", () => {
  const entry = new PinEntry({ confirm: true });
  assert.equal(type(entry, "1234").type, "repeat");
  assert.ok(entry.repeating);
  assert.deepEqual(type(entry, "1234"), { type: "done", pin: "1234" });
  type(entry, "1234");
  assert.equal(type(entry, "1235").type, "mismatch");
  assert.ok(!entry.repeating);
});
