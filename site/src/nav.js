// @ts-check
/* Getting around: each tab keeps its own scroll position, the number keys open tabs (1 = the first one on screen),
 * ? opens the shortcuts sheet, the tab strip on a phone scrolls the open tab into view and fades the edge that has
 * more behind it, the sticky header's height is published as --top-h (so a focused card or an anchor clears it),
 * and past a couple of screens a plate offers the way back to the top. */
import { state } from "./state.js";
import { $, $$ } from "./dom.js";

/** Where each tab was left: its scroll offset and how many cards it had drawn. @type {Map<string, {y: number, rendered: number}>} */
const left = new Map();

/** Before a tab switch: remember where this one is. @param {string} view */
export function leaveView(view) { left.set(view, { y: window.scrollY, rendered: state.rendered || 0 }); }
/** Before rendering the tab switched to: give it back as many cards as it had, so its old offset exists. @param {string} view */
export function prepareView(view) { state.rendered = left.get(view)?.rendered || 0; }
/** After rendering it: back to where it was (the top, the first time). @param {string} view */
export function restoreView(view) {
  const y = left.get(view)?.y || 0;
  requestAnimationFrame(() => window.scrollTo({ top: y, behavior: "instant" }));
}

/** The tabs a person can see right now, in order. */
const visibleTabs = () => /** @type {HTMLElement[]} */ ($$(".tab")).filter(t => !t.hidden && getComputedStyle(t).display !== "none");

/** Number the visible tabs for the 1–9 keys (the curator's extra tabs shift the count). */
export function numberTabs() {
  const on = visibleTabs();
  $$(".tab").forEach((/** @type {HTMLElement} */ t) => {
    const n = on.indexOf(t) + 1;
    if (n > 0 && n < 10) { t.setAttribute("aria-keyshortcuts", String(n)); t.dataset.key = String(n); }
    else { t.removeAttribute("aria-keyshortcuts"); delete t.dataset.key; }
  });
  const list = $("#keys-tabs");
  if (list) list.replaceChildren(...on.slice(0, 9).map((t, i) => {
    const row = document.createElement("div"); row.className = "key-row";
    const kk = document.createElement("span"); kk.className = "kk"; const k = document.createElement("kbd"); k.textContent = String(i + 1); kk.append(k);
    const d = document.createElement("span"); d.textContent = (t.firstChild?.textContent || t.dataset.view || "").trim();
    row.append(kk, d); return row;
  }));
}
/** The n-th visible tab, from the number keys. @param {number} n */
export function openTabNumber(n) { const t = visibleTabs()[n - 1]; if (t && !t.classList.contains("active")) t.click(); return !!t; }

/** Keep the open tab in sight in a strip that scrolls sideways (phones). @param {boolean} [smooth] */
export function revealActiveTab(smooth = true) {
  const strip = $(".tabs"), t = $(".tab.active"); if (!strip || !t) return;
  if (strip.scrollWidth <= strip.clientWidth + 1) return;
  const from = t.offsetLeft, to = from + t.offsetWidth;
  if (from >= strip.scrollLeft && to <= strip.scrollLeft + strip.clientWidth) return;
  strip.scrollTo({ left: from - (strip.clientWidth - t.offsetWidth) / 2, behavior: smooth ? "smooth" : "instant" });
}

export function wireNav() {
  // the header's height, for scroll-margin and scroll-padding
  const top = $(".top");
  if (top) new ResizeObserver(() => document.documentElement.style.setProperty("--top-h", Math.round(top.getBoundingClientRect().height) + "px")).observe(top);

  // the tab strip's fades: only on the side that has more
  const strip = $(".tabs");
  const edges = () => {
    const more = strip.scrollWidth > strip.clientWidth + 1;
    strip.classList.toggle("more-left", more && strip.scrollLeft > 4);
    strip.classList.toggle("more-right", more && strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 4);
  };
  strip.addEventListener("scroll", edges, { passive: true });
  new ResizeObserver(() => { edges(); revealActiveTab(false); }).observe(strip);
  edges();

  // the plate back to the top, once the list is a couple of screens deep
  const up = $("#to-top");
  if (up) {
    let ticking = false;
    const check = () => { ticking = false; up.hidden = window.scrollY < window.innerHeight * 1.6; };
    window.addEventListener("scroll", () => { if (!ticking) { ticking = true; requestAnimationFrame(check); } }, { passive: true });
    up.addEventListener("click", () => {
      window.scrollTo({ top: 0, behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
      $("#main")?.focus({ preventScroll: true });
    });
    check();
  }

  // the shortcuts sheet
  const sheet = /** @type {HTMLDialogElement | null} */ ($("#keys"));
  const btn = $("#keys-btn");
  if (sheet && btn) btn.addEventListener("click", () => { numberTabs(); sheet.showModal(); });
  numberTabs();
}

/** The ? key. */
export function openShortcuts() { const sheet = /** @type {HTMLDialogElement | null} */ ($("#keys")); if (sheet && !sheet.open) { numberTabs(); sheet.showModal(); } }
