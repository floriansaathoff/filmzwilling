// Browser flow for tests/test_e2e.py: every page on a phone (390 x 844, touch) without sideways
// scrolling, phone layouts of sheet, filters and ratings, and the controller on the phone layout.
// node tests/e2e/phone_layout.mjs <base-url> [shot-dir]
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.argv[2];
const shotDir = process.argv[3];
const browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--use-angle=swiftshader", "--ignore-gpu-blocklist"] });
const page = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));

await page.addInitScript(() => {
  const names = ["a", "b", "x", "y", "lb", "rb", "lt", "rt", "select", "start", "ls", "rs", "up", "down", "left", "right", "home"];
  const pad = { id: "Test Controller (STANDARD GAMEPAD)", index: 0, connected: true, mapping: "standard", axes: [0, 0, 0, 0], buttons: names.map(() => ({ pressed: false, value: 0 })) };
  window.connectPad = () => { navigator.getGamepads = () => [pad]; };
  window.pad = {
    async press(name) {
      const b = pad.buttons[names.indexOf(name)];
      b.pressed = true; b.value = 1;
      await new Promise((r) => setTimeout(r, 250));
      b.pressed = false; b.value = 0;
      await new Promise((r) => setTimeout(r, 60));
    },
  };
});

const check = (cond, message) => { if (!cond) throw new Error(message); };
const api = async (path, body) => (await fetch(base + path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {})).json();
const shot = (name) => shotDir && page.screenshot({ path: `${shotDir}/phone-${name}.png`, fullPage: true });
const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

try {
  // Enough ratings for recommendations (and rows in "Meine Bewertungen").
  const queue = await api("/api/queue?limit=32");
  for (const [i, item] of queue.items.entries()) await api("/api/rate", { film_id: item.film_id, score: (i * 7) % 11, context: "queue" });
  for (let i = 0; i < 100 && !(await api("/api/recommendations?limit=1")).items?.length; i++) await new Promise((r) => setTimeout(r, 200));

  for (const path of ["/", "/empfehlungen", "/bewertungen", "/zuordnung", "/zwillinge", "/einstellungen", "/data-science", "/data-science#stats"]) {
    await page.goto(base + path, { waitUntil: "networkidle" });
    await page.waitForTimeout(300);
    check(await overflow() <= 0, `${path} scrolls sideways by ${await overflow()} px`);
    await shot(path.replace(/[/#]/g, "_") || "rate");
  }

  // The current page's tab is scrolled into view in the sideways tab strip.
  await page.goto(base + "/einstellungen", { waitUntil: "networkidle" });
  await page.waitForTimeout(600);
  const tab = await page.evaluate(() => {
    const r = document.querySelector(".tab.active").getBoundingClientRect();
    return { left: r.left, right: r.right };
  });
  check(tab.left >= 0 && tab.right <= 390, `active tab not visible: ${JSON.stringify(tab)}`);

  // Ratings: rows are stacked cards with a full-width action row.
  await page.goto(base + "/bewertungen", { waitUntil: "networkidle" });
  await page.waitForSelector("#ratings-table tbody tr");
  const display = await page.evaluate(() => getComputedStyle(document.querySelector("#ratings-table tbody tr")).display);
  check(display === "grid", `ratings rows are not cards: ${display}`);

  // Recommendations: the film sheet sits at the bottom edge; filter buttons stay on screen.
  await page.goto(base + "/empfehlungen", { waitUntil: "networkidle" });
  await page.tap("#recs-grid .tile");
  await page.waitForSelector(".sheet");
  await page.waitForTimeout(600);
  const sheet = await page.evaluate(() => document.querySelector(".sheet").getBoundingClientRect().bottom);
  check(Math.abs(sheet - 844) < 2, `sheet is not a bottom sheet (bottom ${sheet})`);
  await page.tap(".sheet-close");
  await page.waitForFunction(() => !document.querySelector(".sheet-layer"));
  await page.tap("#toggle-filters");
  await page.waitForTimeout(300);
  const actions = await page.evaluate(() => document.querySelector(".filter-actions").getBoundingClientRect().bottom);
  check(actions <= 844 + 1, `filter buttons below the screen (${actions})`);

  // Controller on the phone layout: the score buttons wrap into two rows, right still counts up.
  await page.goto(base + "/", { waitUntil: "networkidle" });
  await page.evaluate(() => window.connectPad());
  await page.evaluate(() => window.dispatchEvent(new Event("gamepadconnected")));
  await page.waitForSelector("#pad-indicator:not([hidden])");
  await page.evaluate(() => window.pad.press("right"));
  await page.waitForFunction(() => document.body.classList.contains("pad-mode"));
  const first = await page.evaluate(() => document.activeElement.dataset.score);
  check(first === "5", `first D-pad press should focus score 5, got ${first}`);
  await page.evaluate(() => window.pad.press("right"));
  const next = await page.evaluate(() => document.activeElement.dataset.score);
  check(next === "6", `right from 5 should go to 6 in the second row, got ${next}`);
  await page.evaluate(() => window.pad.press("left"));
  check(await page.evaluate(() => document.activeElement.dataset.score) === "5", "left from 6 should go back to 5");

  check(!errors.length, "page errors: " + errors.join("; "));
  console.log(JSON.stringify({ ok: true }));
} finally {
  await browser.close();
}
