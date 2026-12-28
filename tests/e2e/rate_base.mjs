// Browser flow for tests/test_e2e.py: data-quality bar and year filter on the rating page, with the
// controller on the desktop and by touch on a phone.
// node tests/e2e/rate_base.mjs <base-url> [shot-dir]
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.argv[2];
const shotDir = process.argv[3];
const browser = await chromium.launch();
const errors = [];
const padScript = () => {
  const names = ["a", "b", "x", "y", "lb", "rb", "lt", "rt", "select", "start", "ls", "rs", "up", "down", "left", "right", "home"];
  const pad = { id: "Test Controller (STANDARD GAMEPAD)", index: 0, connected: true, mapping: "standard", axes: [0, 0, 0, 0], buttons: names.map(() => ({ pressed: false, value: 0 })) };
  window.connectPad = () => { navigator.getGamepads = () => [pad]; window.dispatchEvent(new Event("gamepadconnected")); };
  window.pad = {
    async press(name) {
      const b = pad.buttons[names.indexOf(name)];
      b.pressed = true; b.value = 1;
      await new Promise((r) => setTimeout(r, 120));
      b.pressed = false; b.value = 0;
      await new Promise((r) => setTimeout(r, 60));
    },
  };
};

const check = (cond, message) => { if (!cond) throw new Error(message); };
const api = async (path, body, method = "POST") => (await fetch(base + path, body ? { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {})).json();
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const year = async () => (await api("/api/settings")).queue_min_year;

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.addInitScript(padScript);
  await page.goto(`${base}/`);
  await page.waitForSelector("#film-title:not(:empty)");
  await page.evaluate(() => window.connectPad());
  await wait(200);
  const press = async (...names) => { for (const n of names) await page.evaluate((b) => window.pad.press(b), n); };
  const level = () => page.getAttribute("#quality", "data-level");
  const inYear = () => page.evaluate(() => document.activeElement.closest("#year-filter") ? document.activeElement.dataset.dir : null);
  const shot = async (name) => { if (shotDir) { await wait(900); await page.screenshot({ path: `${shotDir}/rate-${name}.png` }); } };
  check((await level()) === "low", "bar should start red");
  await shot("low");

  // Start jumps to the filter and back; the D-pad gets there as well.
  await press("start");
  check((await inYear()) === "1", "Start should focus the year filter");
  await press("start");
  check((await page.evaluate(() => document.activeElement.dataset.score)) === "5", "Start should return to the notes");
  for (let i = 0; i < 5 && !(await inYear()); i++) await press("down");
  check(await inYear(), "D-pad does not reach the year filter");
  if ((await inYear()) === "-1") await press("right");
  check((await inYear()) === "1", "right should reach +");

  // 1930 ... 1990: the label reacts at once, the queue follows.
  await press("a", "a", "a", "a", "a", "a", "a");
  check((await page.textContent("#year-label")) === "ab 1990", `label: ${await page.textContent("#year-label")}`);
  await page.waitForResponse((r) => r.url().includes("/api/queue"));
  check((await year()) === 1990, `saved year: ${await year()}`);
  await wait(200);
  const shown = async () => Number((await page.textContent("#film-meta .meta-pill")).trim());
  for (let i = 0; i < 25; i++) {
    check((await shown()) >= 1990, `film from ${await shown()} is shown`);
    await page.keyboard.press(String((i * 7) % 10));
  }
  check(await inYear(), "rating by key should not move the focus");
  await press("left");
  check((await inYear()) === "-1", "left should reach -");
  await press("up");
  check(!(await inYear()), "up should leave the year filter");

  // The bar follows the ratings.
  for (let i = 0; i < 35; i++) await page.keyboard.press(String((i * 7) % 10));
  await page.waitForFunction(() => document.querySelector("#quality").dataset.level === "medium");
  await shot("medium");
  await api("/api/settings", { queue_min_year: 0 }, "PUT");
  for (let i = 0; i < 6; i++) {
    const { items } = await api("/api/queue?limit=30");
    await Promise.all(items.map((item, j) => api("/api/rate", { film_id: item.film_id, score: (j * 7) % 11 })));
  }
  await page.reload();
  await page.waitForSelector("#film-title:not(:empty)");
  await page.evaluate(() => window.connectPad());
  await shot("later");
  const later = await level();
  check(later === "high", `bar should be green after 230 ratings: ${later}`);

  // No film left after the year: the filter stays reachable.
  await page.evaluate(() => document.querySelectorAll(".pad-focus").forEach((n) => n.classList.remove("pad-focus")));
  await api("/api/settings", { queue_min_year: 2100 }, "PUT");
  await page.reload();
  await page.waitForSelector("#empty:not([hidden])");
  await page.evaluate(() => window.connectPad());
  await wait(200);
  check(await page.isVisible("#empty-year"), "empty page should explain the filter");
  await shot("empty");
  await press("start", "left", "a", ...Array(18).fill("a"));
  check((await page.textContent("#year-label")) === "alle Jahre", `label: ${await page.textContent("#year-label")}`);
  await page.waitForSelector("#film-title:not(:empty)", { timeout: 5000 });
  await page.close();

  // --- phone ---
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  phone.on("pageerror", (e) => errors.push(String(e)));
  await phone.goto(`${base}/`);
  await phone.waitForSelector("#film-title:not(:empty)");
  const before = await year();
  check(before === 0, `year after stepping back: ${before}`);
  await phone.tap('#year-filter [data-dir="1"]');
  await phone.goto(`${base}/suche`); // leaving right away must not lose the change
  for (let i = 0; i < 30 && (await year()) === before; i++) await wait(100);
  check((await year()) === 1930, `year after leaving: ${await year()}, before ${before}`);
  await phone.goto(`${base}/`);
  await phone.waitForSelector("#film-title:not(:empty)");
  const wide = await phone.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  check(wide <= 0, `phone scrolls sideways by ${wide} px`);
  if (shotDir) { await wait(900); await phone.screenshot({ path: `${shotDir}/rate-phone.png`, fullPage: true }); }

  check(errors.length === 0, errors.join("\n"));
  console.log(JSON.stringify({ ok: true, later }));
} finally {
  await browser.close();
}
