// Browser flow for tests/test_e2e.py: a button that is still held while the next page loads must not
// act there again (it used to select note 5 on the rating page or skip a page).
// node tests/e2e/pad_carry.mjs <base-url>
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.argv[2];
const browser = await chromium.launch();
const check = (cond, message) => { if (!cond) throw new Error(message); };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  // The held buttons live in localStorage, so they stay pressed across page loads like real ones.
  await page.addInitScript(() => {
    const names = ["a", "b", "x", "y", "lb", "rb", "lt", "rt", "select", "start", "ls", "rs", "up", "down", "left", "right", "home"];
    navigator.getGamepads = () => {
      const held = (localStorage.getItem("test-held") || "").split(",");
      return [{ id: "Test Controller", index: 0, connected: true, mapping: "standard", axes: [0, 0, 0, 0], buttons: names.map((n) => ({ pressed: held.includes(n), value: held.includes(n) ? 1 : 0 })) }];
    };
  });
  const hold = (name) => page.evaluate((n) => localStorage.setItem("test-held", n), name);
  const focused = () => page.evaluate(() => (document.activeElement === document.body ? null : document.activeElement.outerHTML.slice(0, 90)));
  const marked = () => page.evaluate(() => document.querySelectorAll(".pad-focus").length);

  // A on the tab "Bewerten", held until the rating page is there.
  await page.goto(`${base}/bewertungen`);
  await wait(300);
  await page.evaluate(() => document.querySelector('.tabs a[href="/"]').focus());
  await Promise.all([page.waitForURL(`${base}/`), hold("a")]);
  await page.waitForSelector("#film-title:not(:empty)");
  await wait(600);
  check((await focused()) === null && (await marked()) === 0, `preselected after opening: ${await focused()}`);
  await hold("");
  await wait(100);
  check((await focused()) === null, "releasing the button should not select anything");

  // The next real press works at once.
  await hold("down");
  await wait(100);
  await hold("");
  check(await page.evaluate(() => document.activeElement.dataset.score === "5"), "D-pad should start at note 5");

  // The same for every other tab, opened with a held A.
  const state = () => page.evaluate(() => ({
    path: location.pathname,
    focus: document.activeElement === document.body ? "" : document.activeElement.id || document.activeElement.className,
    keyboard: Boolean(document.querySelector("#osk:not([hidden])")),
  }));
  const tabs = await page.$$eval(".tabs .tab", (n) => n.map((t) => t.getAttribute("href")));
  const wrong = [];
  for (const href of tabs) {
    await page.goto(`${base}${href === "/" ? "/bewertungen" : "/"}`);
    await wait(150);
    await page.evaluate((h) => document.querySelector(`.tabs a[href="${h}"]`).focus(), href);
    await Promise.all([page.waitForURL((u) => u.pathname === href), hold("a")]);
    await wait(500);
    const now = await state();
    // The search page focuses its field itself; the held A must not open the keyboard there.
    const expected = href === "/suche" ? "search-input" : "";
    if (now.path !== href || now.focus !== expected || now.keyboard) wrong.push(`${href}: ${JSON.stringify(now)}`);
    await hold("");
    await wait(50);
  }
  check(wrong.length === 0, `held A acted again on ${wrong.join(", ")}`);

  // A held shoulder button switches one page, not several.
  const path = (p) => (url) => url.pathname === p;
  await page.goto(`${base}/`);
  await wait(150);
  await Promise.all([page.waitForURL(path("/empfehlungen")), hold("rb")]);
  await wait(900);
  check((await state()).path === "/empfehlungen", `held RB went on to ${page.url()}`);
  await hold("");
  await wait(100);
  await Promise.all([page.waitForURL(path("/suche")), hold("rb")]);
  await hold("");

  check(errors.length === 0, errors.join("\n"));
  console.log(JSON.stringify({ ok: true }));
} finally {
  await browser.close();
}
