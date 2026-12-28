// Browser flow for tests/test_e2e.py: set a PIN, add a second profile, switch and delete it,
// all with the controller only, plus the phone layout of the picker and the PIN pad.
// node tests/e2e/profiles_pad.mjs <base-url> [shot-dir]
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
  navigator.getGamepads = () => [pad];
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
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.addInitScript(padScript);
  // The last press of a flow may navigate away while it is still being released.
  const press = async (...names) => {
    for (const n of names) await page.evaluate((b) => window.pad.press(b), n).catch((e) => { if (!/context was destroyed|navigation/i.test(String(e))) throw e; });
  };
  const focused = () => page.evaluate(() => document.activeElement?.dataset?.key || document.activeElement?.id || document.activeElement?.textContent);
  const shot = async (name) => { if (shotDir) { await wait(700); await page.screenshot({ path: `${shotDir}/${name}.png` }); } };
  // Walk on the keypad from the focused key to each digit with the D-pad.
  const at = (d) => (d === "0" ? [1, 3] : [(Number(d) - 1) % 3, Math.floor((Number(d) - 1) / 3)]);
  const onKey = (p) => p.evaluate(() => document.activeElement?.closest(".pin-key")?.dataset.key || null);
  const pin = async (digits) => {
    // No key is selected at first; the first press on the D-pad starts in the middle.
    if (!(await onKey(page))) {
      await press("down");
      check((await onKey(page)) === "5", `D-pad should start at 5, got ${await onKey(page)}`);
    }
    for (const d of digits) {
      let [x, y] = at(await focused());
      const [tx, ty] = at(d);
      while (x !== tx) { await press(tx > x ? "right" : "left"); x += Math.sign(tx - x); }
      while (y !== ty) { await press(ty > y ? "down" : "up"); y += Math.sign(ty - y); }
      check((await focused()) === d, `D-pad should reach ${d}, got ${await focused()}`);
      await press("a");
    }
  };
  // Move with the D-pad until the wanted element has the focus.
  const reach = async (selector, dir, max = 14) => {
    for (let i = 0; i < max; i++) {
      if (await page.evaluate((s) => document.activeElement?.matches(s), selector)) return;
      await press(dir);
    }
    throw new Error(`controller cannot reach ${selector}, focus on ${await focused()}`);
  };

  // One profile without PIN: the app opens directly, the avatar leads to the picker.
  await page.goto(`${base}/einstellungen`);
  await page.waitForSelector("#profile-link");
  const boxes = (p) => p.$$eval(".topbar-right > *", (n) => n.filter((x) => x.offsetWidth).map((x) => [x.offsetWidth, x.offsetHeight, getComputedStyle(x).borderRadius].join(" ")));
  const header = await boxes(page);
  check(header.length === 3 && new Set(header).size === 1, `header buttons differ: ${header.join(" | ")}`);
  await page.focus("#open-data-science");
  await press("down");
  check((await focused()).includes("Wechseln"), `profile card not reachable: ${await focused()}`);
  await shot("settings");
  await press("a");
  await page.waitForSelector(".profile-tile");
  check((await focused()).includes("PIN festlegen"), `picker should focus the profile: ${await focused()}`);
  await press("a");
  await page.waitForSelector(".pin-pad");
  await pin("1234");
  check((await page.textContent(".pin-head p")).includes("noch einmal"), "PIN should be asked twice");
  await pin("1230");
  check((await page.textContent(".pin-head p")).includes("verschieden"), "mismatch not reported");
  await pin("1234");
  await pin("1234");
  await page.waitForSelector('body[data-page="settings"]');

  // Add a profile with the on-screen keyboard.
  await page.goto(`${base}/profil`);
  await page.waitForSelector(".profile-tile");
  await reach("#profile-add", "right");
  await press("a");
  await page.waitForSelector("#profile-name");
  await press("a");
  check(await page.isVisible("#profile-osk"), "A on the name should open the keyboard");
  await press("a", "down", "a", "x", "start");
  check((await page.inputValue("#profile-name")) === "A", `typed "${await page.inputValue("#profile-name")}"`);
  check(!(await page.isVisible("#profile-osk")), "Start should close the keyboard");
  await reach(".color-key", "up");
  await press("right", "a");
  await shot("new-profile");
  await reach('button[type="submit"]', "down");
  await press("a");
  await page.waitForSelector(".pin-pad");
  await pin("9870");
  await pin("9870");
  await page.waitForSelector('body[data-page="rate"]');
  const second = await page.evaluate(() => document.body.dataset.profile);
  check(second !== "1", "the new profile should be active");

  // Switching: wrong PIN, delete with X, right PIN, B goes back.
  await page.goto(`${base}/profil?next=/bewertungen`);
  await page.waitForSelector(".profile-tile");
  await shot("picker");
  await reach('.profile-tile[data-id="1"]', "left");
  await press("a");
  await page.waitForSelector(".pin-pad");
  check((await onKey(page)) === null, `key ${await onKey(page)} is selected when the PIN pad opens`);
  await shot("pin-start");
  await press("a");
  check((await onKey(page)) === "5" && (await page.$$(".pin-dots .on")).length === 0, "the first A should only show the selection");
  await pin("5555");
  await page.waitForFunction(() => document.querySelector(".pin-head p").textContent.includes("Falsche PIN"));
  await pin("19");
  await press("x");
  check((await page.$$(".pin-dots .on")).length === 1, "X should delete one digit");
  await shot("pin");
  await press("b");
  await page.waitForSelector(".profile-tile");
  await press("a");
  await page.waitForSelector(".pin-pad");
  await page.keyboard.type("1234"); // a real keyboard works as well
  await page.waitForSelector('body[data-page="ratings"]');
  check((await page.evaluate(() => document.body.dataset.profile)) === "1", "first profile should be active");

  // A page of the other profile is refused instead of writing into this one.
  const status = await page.evaluate(async (id) => (await fetch("/api/progress", { headers: { "X-Profile": id } })).status, second);
  check(status === 409, `stale page got ${status}`);

  // Delete the second profile with the controller.
  await page.request.post(`${base}/api/profiles/${second}/login`, { data: { pin: "9870" } });
  await page.goto(`${base}/profil?edit=1`);
  await page.waitForSelector("#profile-name");
  await shot("edit");
  await reach(".button-row button", "down");
  await reach('button[type="submit"]', "left", 4);
  for (let i = 0; i < 4 && !(await focused()).includes("löschen"); i++) await press("right");
  check((await focused()).includes("löschen"), `delete button not reachable: ${await focused()}`);
  await press("a");
  await page.waitForSelector("#keep-profile");
  await press("right", "a");
  await page.waitForSelector(".pin-pad");
  await pin("9870");
  await page.waitForSelector(".profile-tile");
  check((await page.$$(".profile-tile[data-id]")).length === 1, "profile was not deleted");
  await context.close();

  // --- phone ---
  const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  const mobile = await phone.newPage();
  mobile.on("pageerror", (e) => errors.push(String(e)));
  await mobile.goto(`${base}/bewertungen`);
  await mobile.waitForSelector(".profile-tile");
  await mobile.tap(".profile-tile");
  await mobile.waitForSelector(".pin-pad");
  check((await onKey(mobile)) === null, "no key should be selected on the phone");
  const fits = await mobile.evaluate(() => ({ wide: document.documentElement.scrollWidth <= innerWidth, bottom: document.querySelector(".pin-pad").getBoundingClientRect().bottom <= innerHeight }));
  check(fits.wide && fits.bottom, `PIN pad does not fit the phone: ${JSON.stringify(fits)}`);
  if (shotDir) { await wait(700); await mobile.screenshot({ path: `${shotDir}/pin-phone.png` }); }
  for (const d of "1234") await mobile.tap(`.pin-key[data-key="${d}"]`);
  await mobile.waitForSelector('body[data-page="ratings"]');
  await mobile.waitForSelector("#profile-link");
  const small = await boxes(mobile);
  check(small.length === 2 && new Set(small).size === 1, `header buttons differ on the phone: ${small.join(" | ")}`);
  if (shotDir) { await mobile.goto(`${base}/einstellungen`); await wait(900); await mobile.screenshot({ path: `${shotDir}/settings-phone.png` }); }
  check(errors.length === 0, errors.join("\n"));
  console.log(JSON.stringify({ ok: true }));
} finally {
  await browser.close();
}
