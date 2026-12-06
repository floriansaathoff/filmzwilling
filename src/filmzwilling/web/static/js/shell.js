// Loaded on every page: header glass on scroll, sound toggle and controller support.
import "./gamepad.js";
import { setSound, soundOn } from "./sfx.js";

const bar = document.querySelector(".topbar");
const onScroll = () => bar && bar.classList.toggle("scrolled", window.scrollY > 8);
window.addEventListener("scroll", onScroll, { passive: true });
onScroll();

const sound = document.getElementById("sound-toggle");
function renderSound() {
  if (!sound) return;
  const on = soundOn();
  sound.setAttribute("aria-pressed", String(on));
  sound.querySelector("use")?.setAttribute("href", `/static/icons.svg#${on ? "volume" : "mute"}`);
}
sound?.addEventListener("click", () => {
  setSound(!soundOn());
  renderSound();
});
renderSound();

// Phones: the tab bar scrolls sideways, so bring the current page's tab into view and show
// fades only on the sides where more tabs are hidden.
const tabs = document.querySelector(".tabs");
const activeTab = tabs?.querySelector(".tab.active");
function renderTabFades() {
  if (!tabs) return;
  const max = tabs.scrollWidth - tabs.clientWidth;
  tabs.classList.toggle("more-left", tabs.scrollLeft > 4);
  tabs.classList.toggle("more-right", tabs.scrollLeft < max - 4);
}
if (tabs) {
  if (activeTab && tabs.scrollWidth > tabs.clientWidth) {
    tabs.scrollLeft = activeTab.offsetLeft - (tabs.clientWidth - activeTab.offsetWidth) / 2;
  }
  tabs.addEventListener("scroll", renderTabFades, { passive: true });
  window.addEventListener("resize", renderTabFades);
  renderTabFades();
}
