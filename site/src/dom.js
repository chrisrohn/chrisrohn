// @ts-check
/* Small DOM and text helpers. */

/** @param {string} s @param {ParentNode} [el] @returns {any} */
export const $ = (s, el = document) => el.querySelector(s);
/** @param {string} s @param {ParentNode} [el] @returns {any[]} */
export const $$ = (s, el = document) => [...el.querySelectorAll(s)];
/** @param {unknown} s */
export const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] || c);
// feed links come from blog RSS, the one input nobody vets: only http(s) may become an href
/** @param {unknown} u @returns {string | null} */
export const safeUrl = u => { const v = Array.isArray(u) ? u[0] : u; return typeof v === "string" && /^https?:\/\/\S+$/i.test(v.trim()) ? v.trim() : null; };
/** @param {unknown} a @param {unknown} b */
export const sameName = (a, b) => String(a || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "") === String(b || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
/** Accents folded, & as "and", punctuation to spaces: the same normalisation the build uses (discovery/util.norm). @param {string | null | undefined} s */
export const norm = s => String(s || "").toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/&/g, " and ").replace(/[^\p{L}\p{N}]+/gu, " ").trim();
/** @param {Date} d */
export function relTime(d) { const m = Math.round((Date.now() - d.getTime()) / 60000); if (m < 60) return m + " min ago"; const h = Math.round(m / 60); if (h < 36) return h + " h ago"; return Math.round(h / 24) + " d ago"; }
/** @param {number} a @param {number} b */
export const range = (a, b) => { const r = []; for (let y = a; y >= b; y--) r.push(y); return r; };
/** A quiet tap on the phone's motor for a decision, where the browser allows it. @param {number} [ms] */
export function buzz(ms = 12) { try { if (navigator.vibrate) navigator.vibrate(ms); } catch { /* ignore */ } }

/** The card's own address on this site (?t=<id>). @param {string} id */
export const permalink = id => `${location.origin}${location.pathname}?t=${encodeURIComponent(id)}`;
/** The system share sheet, where there is one (phones, Safari, Chromium on Windows/ChromeOS); otherwise copy the link.
 * What travels is the card's own page here (it opens on the card, and plays), with the YouTube link in the text. */
export const canShare = () => typeof navigator.share === "function";
/** @param {import("./types").FeedItem} it */
export async function shareTrack(it) {
  const title = `${it.artist} - ${it.display_title || it.title}`;
  const yt = it.youtube && it.youtube.videoId ? "https://music.youtube.com/watch?v=" + it.youtube.videoId : (safeUrl(Object.values(it.links || {})[0]) || "");
  const url = it._pick || it._video ? (yt || location.origin) : permalink(it.id);   // a pick or a video has no card of its own here
  try { await navigator.share({ title, text: `${title} · via Chris Rohn's New Music${yt && url !== yt ? ` · ${yt}` : ""}`, url }); }
  catch (e) {
    if (/** @type {Error} */ (e).name === "AbortError") return;
    try { await navigator.clipboard.writeText(url); toast("Link copied"); } catch { toast("Could not share this one", true); }
  }
}

/** Copy a link or a line of text, with a toast either way. @param {string} text */
export async function copyText(text) { try { await navigator.clipboard.writeText(text); toast("Link copied"); } catch { toast("Could not copy — the link is " + text, true); } }

/* The toast: one line about what just happened. Its colour and glyph say which verdict it reports (▲︎ kept, ▼︎ skipped,
 * ≠ wrong video, ! an error), the fuse along its foot shows how long Undo stays on offer, hovering or focusing it
 * holds the fuse, and ✕ or Esc dismisses it at once. */
/** @type {any} */
let toastTimer;
let toastLeft = 0, toastStarted = 0;
const GLYPH = /^([▲▼≠⚠])[\uFE0E\uFE0F]?/;
/** @param {HTMLElement} t */
function hideToast(t) {
  clearTimeout(toastTimer); if (t.style.display === "none") return;
  t.classList.add("out");
  const gone = () => { if (t.classList.contains("out")) { t.style.display = "none"; t.classList.remove("out"); } };
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) gone(); else setTimeout(gone, 200);
}
/** @param {HTMLElement} t @param {number} ms */
function armToast(t, ms) { clearTimeout(toastTimer); toastLeft = ms; toastStarted = Date.now(); toastTimer = setTimeout(() => hideToast(t), ms); }
/** @param {string} msg @param {boolean} [err] @param {{label: string, fn: () => void}} [action] */
export function toast(msg, err = false, action) {
  let t = $(".toast");
  if (!t) {
    t = document.createElement("div"); t.className = "toast"; t.setAttribute("aria-live", "polite"); t.setAttribute("aria-atomic", "true"); document.body.appendChild(t);
    // a reader holds it: the fuse and the timer stop while the pointer or the focus is on it
    const hold = () => { clearTimeout(toastTimer); toastLeft = Math.max(0, toastLeft - (Date.now() - toastStarted)); };
    const resume = () => { if (t.style.display !== "none" && !t.matches(":hover, :focus-within")) armToast(t, Math.max(1200, toastLeft)); };
    t.addEventListener("pointerenter", hold); t.addEventListener("pointerleave", resume);
    t.addEventListener("focusin", hold); t.addEventListener("focusout", () => setTimeout(resume, 0));
    t.addEventListener("keydown", (/** @type {KeyboardEvent} */ e) => { if (e.key === "Escape") { e.stopPropagation(); hideToast(t); } });
  }
  const g = GLYPH.exec(msg);
  const kind = err ? "err" : g ? { "▲": "up", "▼": "down", "≠": "wrong", "⚠": "err" }[g[1]] : "info";
  const ms = err ? 7000 : (action ? 8000 : 2600);
  t.className = "toast " + kind; t.style.display = ""; t.setAttribute("role", err ? "alert" : "status");
  t.style.setProperty("--fuse", ms + "ms");
  const ic = document.createElement("span"); ic.className = "toast-ic"; ic.setAttribute("aria-hidden", "true");
  ic.textContent = g ? g[0] : err ? "!" : "✓";
  const text = document.createElement("span"); text.className = "toast-msg"; text.textContent = g ? msg.slice(g[0].length) : " " + msg;
  const parts = [ic, text];
  if (action) { const b = document.createElement("button"); b.type = "button"; b.className = "btn ghost"; b.textContent = action.label; b.addEventListener("click", () => { hideToast(t); action.fn(); }); parts.push(b); }
  const x = document.createElement("button"); x.type = "button"; x.className = "toast-x"; x.setAttribute("aria-label", "dismiss"); x.title = "dismiss (esc)"; x.innerHTML = '<span aria-hidden="true">×</span>'; x.addEventListener("click", () => hideToast(t));
  const fuse = document.createElement("i"); fuse.className = "toast-fuse"; fuse.setAttribute("aria-hidden", "true");
  t.replaceChildren(...parts, x, fuse);
  armToast(t, ms);
}
/** True while any toast is still being read: a background notice waits its turn rather than replacing what the
 * person just did (a toast held under the pointer stays busy until it is let go). */
export function toastBusy() { const t = $(".toast"); return !!(t && t.style.display !== "none" && !t.classList.contains("out")); }
/** Dismiss the toast now (Esc with nothing else to close). Returns whether there was one. */
export function dismissToast() { const t = $(".toast"); if (!t || t.style.display === "none" || t.classList.contains("out")) return false; hideToast(t); return true; }
/** The screen reader's line: what changed on the page, said once, politely. @param {string} msg */
export function announce(msg) { const l = $("#live"); if (!l || l.textContent === msg) return; l.textContent = msg; }
