// @ts-check
/* Motion that reports a decision. A verdict re-renders the list at once (rating.js is optimistic), so the card that
 * leaves is drawn one last time as a ghost over the page: it flies off the way the verdict went (▲︎ right, ▼︎ left,
 * ≠ drops) in the verdict's colour, while the real list underneath has already moved on. Nothing waits for it, so
 * keyboard flow, tests and screen readers see the same instant update as before. Reduced motion: no ghost. */

const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** @param {string} id @param {"up" | "down" | "wrong"} decision */
export function flyOut(id, decision) {
  if (reduced()) return;
  const sel = `.card[data-id="${CSS.escape(id)}"], .dcard[data-id="${CSS.escape(id)}"]`;
  const el = /** @type {HTMLElement | null} */ (document.querySelector(sel));
  if (!el || !el.isConnected) return;
  const r = el.getBoundingClientRect();
  if (!r.width || r.bottom < 0 || r.top > window.innerHeight) return;   // off screen: nothing to see leave
  const g = /** @type {HTMLElement} */ (el.cloneNode(true));
  g.removeAttribute("tabindex"); g.removeAttribute("id"); g.setAttribute("aria-hidden", "true"); g.inert = true;
  g.querySelectorAll("[id]").forEach(n => n.removeAttribute("id"));
  g.classList.remove("current", "swiping", "playing");
  g.classList.add("fly-ghost", "fly-" + decision);
  Object.assign(g.style, { position: "fixed", left: r.left + "px", top: r.top + "px", width: r.width + "px", height: r.height + "px", margin: "0", zIndex: "15", pointerEvents: "none" });
  document.body.appendChild(g);
  const drop = () => g.remove();
  g.addEventListener("animationend", drop, { once: true });
  setTimeout(drop, 900);   // belt and braces: a tab in the background never fires animationend
}

/** The card that takes the place of one just decided: a short settle, so the eye finds where the list went on.
 * @param {HTMLElement | null | undefined} el */
export function arrive(el) {
  if (!el || reduced()) return;
  el.classList.remove("arrive"); void el.offsetWidth; el.classList.add("arrive");
  el.addEventListener("animationend", () => el.classList.remove("arrive"), { once: true });
}

/** A count that changed: the badge pulses once. @param {HTMLElement} el */
export function bump(el) {
  if (reduced()) return;
  el.classList.remove("bump"); void el.offsetWidth; el.classList.add("bump");
  el.addEventListener("animationend", () => el.classList.remove("bump"), { once: true });
}
