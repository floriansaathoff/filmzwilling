// Browser flow for tests/test_e2e.py: open a film at its provider from a twin's film list, with
// the controller only (new tab, and same tab when the browser blocks it) and on a phone.
// node tests/e2e/watch_pad.mjs <base-url> [shot-dir]
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.argv[2];
const shotDir = process.argv[3];
const browser = await chromium.launch();
const errors = [];
const check = (cond, message) => { if (!cond) throw new Error(message); };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (path, body) => (await fetch(base + path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {})).json();
const padScript = () => {
  const names = ["a", "b", "x", "y", "lb", "rb", "lt", "rt", "select", "start", "ls", "rs", "up", "down", "left", "right", "home"];
  const pad = { id: "Test Controller (STANDARD GAMEPAD)", index: 0, connected: true, mapping: "standard", axes: [0, 0, 0, 0], buttons: names.map(() => ({ pressed: false, value: 0 })) };
  window.connectPad = () => { navigator.getGamepads = () => [pad]; window.dispatchEvent(new Event("gamepadconnected")); };
  window.padPress = async (name) => {
    const b = pad.buttons[names.indexOf(name)];
    b.pressed = true; b.value = 1;
    await new Promise((r) => setTimeout(r, 120));
    b.pressed = false; b.value = 0;
    await new Promise((r) => setTimeout(r, 60));
  };
};

try {
  const queue = await api("/api/queue?limit=32");
  for (const [i, item] of queue.items.entries()) await api("/api/rate", { film_id: item.film_id, score: (i * 7) % 11, context: "queue" });
  for (let i = 0; i < 100 && !(await api("/api/recommendations?limit=1")).items?.length; i++) await wait(200);
  const films = (await api("/api/twins/1?limit=100")).items;
  let filmId = null;
  for (const f of films) {
    if ((await api(`/api/films/${f.film_id}/media`)).watch.length > 1) { filmId = f.film_id; break; }
  }
  check(filmId, "no twin film with two providers");

  const context = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  // The redirect itself is covered by tests/test_watchlinks.py; no request leaves the machine here.
  await context.route("**/api/films/*/watch/*", (r) => r.fulfill({ contentType: "text/html", body: "<h1>provider</h1>" }));
  const open = async () => {
    const page = await context.newPage();
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.addInitScript(padScript);
    await page.goto(`${base}/zwillinge/1`);
    await page.evaluate(() => window.connectPad());
    await page.focus(`.tile[data-film-id="${filmId}"]`);
    await page.evaluate(() => window.padPress("a"));
    await page.waitForSelector(".sheet .btn-watch");
    await page.evaluate(() => window.padPress("right"));
    check(await page.evaluate(() => document.activeElement.classList.contains("btn-watch")), "D-pad right does not reach the provider button");
    return page;
  };

  const page = await open();
  await wait(900);
  if (shotDir) await page.screenshot({ path: `${shotDir}/watch-desktop.png` });
  const [tab] = await Promise.all([context.waitForEvent("page"), page.evaluate(() => window.padPress("a"))]);
  await tab.waitForURL(/\/api\/films\/\d+\/watch\/\d+/);
  check(page.url().includes("/zwillinge/1"), "the app itself should stay open");
  await tab.close();
  await page.evaluate(() => window.padPress("right"));
  check(await page.evaluate(() => document.activeElement.classList.contains("btn-watch-logo")), "second provider not reachable");

  const [clicked] = await Promise.all([context.waitForEvent("page"), page.click(".btn-watch")]);
  await clicked.waitForURL(/\/watch\/\d+/);

  const blocked = await open();
  await blocked.evaluate(() => { window.open = () => null; });
  await Promise.all([blocked.waitForURL(/\/watch\/\d+/), blocked.evaluate(() => { window.padPress("a"); })]);

  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  phone.on("pageerror", (e) => errors.push(String(e)));
  await phone.goto(`${base}/zwillinge/1`);
  await phone.tap(`.tile[data-film-id="${filmId}"]`);
  await phone.waitForSelector(".sheet .btn-watch");
  await wait(900);
  const outside = await phone.evaluate(() => [...document.querySelectorAll(".spot-buttons > *")].filter((n) => n.getBoundingClientRect().right > innerWidth).length);
  check(outside === 0, "phone: provider buttons leave the screen");
  if (shotDir) await phone.screenshot({ path: `${shotDir}/watch-phone.png` });

  check(errors.length === 0, `page errors: ${errors.join("; ")}`);
  console.log(JSON.stringify({ ok: true }));
} catch (error) {
  console.error(String((error && error.stack) || error), errors);
  process.exitCode = 1;
} finally {
  await browser.close();
}
