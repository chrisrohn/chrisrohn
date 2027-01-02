// @ts-check
/* "find year": a one-tap MusicBrainz lookup from the browser for a card the build could not date.
 *
 * MusicBrainz's web service answers cross-origin requests, so the same question the build asks (the recordings that
 * match artist + title, and the earliest release of each) can be asked here on demand, one card at a time, at the
 * one-request-a-second pace MusicBrainz asks for. The answer goes into the card's year select, with the evidence in
 * the badge's tooltip, and Keep files it there. Nothing is written anywhere until the thumb. */
import { $, esc, toast } from "./dom.js";
import { YEAR_FREE, editionOf } from "./editions.js";
import { fileYear } from "./years.js";

/** @typedef {import("./types").FeedItem} FeedItem */

const MB = "https://musicbrainz.org/ws/2/recording";
const EXCLUDE = ["compilation", "live", "dj-mix", "remix", "mixtape/street"];
const UNOFFICIAL = /^(promotion|bootleg|pseudo-release|cancelled)$/i;   // never came out (years.py _UNOFFICIAL)
let last = 0;   // MusicBrainz asks for one request per second per client

/** @param {string} s */
const norm = s => String(s || "").toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/&/g, " and ").replace(/[^\p{L}\p{N}]+/gu, " ").trim();
/** The same song and the same take (years.py _title_ok): a remix is only ever dated by that remix, the original (and its
 * radio edit or extended mix) only by the original. @param {string} a @param {string} b */
const sameTake = (a, b) => { const x = editionOf(a), y = editionOf(b); return norm(x.core) === norm(y.core) && x.variant === y.variant; };
// a reissue's version notes ("[2026 Remaster]", "(7\" Version, 2026 Remaster)", "- Remastered 2011"): the catalogues
// file the original under the song's own title (discovery/years.py base_title)
const VERSION = String.raw`re-?master(?:ed)?|re-?issue|re-?release|anniversary|deluxe|expanded|edition|version|edit|mono|stereo|single|mix|bonus|\d+\s*(?:"|''|inch)`;
const VERSION_GROUP = new RegExp(String.raw`\s*[([][^()[\]]*\b(?:${VERSION})[^()[\]]*[)\]]`, "gi");
const VERSION_DASH = new RegExp(String.raw`\s+[-–—]\s+[^-–—]*\b(?:${VERSION})\b[^-–—]*$`, "i");
/** @param {string} s */
export const baseTitle = s => { let t = String(s || ""); for (let i = 0; i < 4; i++) { const n = t.replace(VERSION_GROUP, "").replace(VERSION_DASH, "").trim(); if (n === t) break; t = n; } return t || String(s || ""); };
/** @param {string} s */
const lucene = s => s.replace(/[+\-&|!(){}[\]^"~*?:\\/]/g, " ").replace(/\s+/g, " ").trim();

/** Every year MusicBrainz knows for recordings that match the card, earliest first. @param {FeedItem} it */
export async function findYears(it) {
  const wait = 1100 - (Date.now() - last); if (wait > 0) await new Promise(r => setTimeout(r, wait));
  last = Date.now();
  const reissue = it.reissue_year || it.year_source === "reissue";
  const title = reissue ? baseTitle(it.display_title || it.title) : it.display_title || it.title;
  const q = `artist:"${lucene(it.artist)}" AND recording:"${lucene(title)}"`;
  const r = await fetch(`${MB}?query=${encodeURIComponent(q)}&fmt=json&limit=15`, { headers: { Accept: "application/json" } });
  if (!r.ok) throw new Error(`MusicBrainz answered ${r.status}`);
  const data = await r.json();
  const ours = norm(it.artist), edition = editionOf(title).edition, own = YEAR_FREE.has(edition);
  const exclude = EXCLUDE.filter(t => t !== edition);   // a remix counts on a remix release, a live take on a live album
  /** @type {{year: number, release: string, date: string}[]} */
  const found = [];
  for (const rec of data.recordings || []) {
    const credit = (rec["artist-credit"] || []).map((/** @type {any} */ c) => norm(c.name || c.artist?.name || "")).join(" ");
    if (!credit.includes(ours) && !ours.includes(credit)) continue;
    if (!sameTake(rec.title, title)) continue;
    for (const rel of rec.releases || []) {
      const rg = rel["release-group"] || {};
      if (UNOFFICIAL.test(rel.status || "") || (rg["secondary-types"] || []).some((/** @type {string} */ t) => exclude.includes(t.toLowerCase()))) continue;
      // a take of its own is dated by its release alone: a 2023 remix on a new edition sits in the 2007 single's group
      const date = (own ? rel.date : rg["first-release-date"] || rel.date) || ""; const y = parseInt(date.slice(0, 4), 10);
      if (it.reissue_year && y >= it.reissue_year) continue;   // the reissue itself, not the original
      if (Number.isFinite(y)) found.push({ year: y, release: rel.title || rg.title || "?", date });
    }
  }
  found.sort((a, b) => a.year - b.year || a.date.localeCompare(b.date));
  return found;
}

/** The control on a card with no year: ask MusicBrainz, fill the year select, explain in the badge. @param {HTMLElement} el @param {FeedItem} it */
export function addYearFinder(el, it) {
  const host = $(".links, .dlinks", el); if (!host) return;
  const b = document.createElement("button"); b.type = "button"; b.className = "share find-year"; b.textContent = "find year"; b.title = "ask MusicBrainz for this recording's earliest release";
  b.addEventListener("click", async e => {
    e.stopPropagation(); b.disabled = true; b.textContent = "asking…";
    try {
      const years = await findYears(it);
      const sel = $(".year", el); const badge = $(".yearbadge", el);
      if (!years.length) { b.textContent = "no match"; toast(`MusicBrainz has no dated release for ${it.artist} – ${it.display_title || it.title} — try the Discogs link`, true); return; }
      const best = years[0];
      if (sel) { sel.value = String(fileYear(best.year)); sel.classList.remove("unknown"); sel.classList.add("attention"); setTimeout(() => sel.classList.remove("attention"), 1500); }
      if (badge) { badge.textContent = `${best.year} · MusicBrainz`; badge.className = "yearbadge medium"; badge.title = years.slice(0, 8).map(y => `${y.year} · ${y.release}`).join("\n"); }
      b.textContent = `${best.year} (${years.length} release${years.length === 1 ? "" : "s"})`;
      toast(`${it.artist} – ${it.display_title || it.title}: earliest release ${best.year} (${esc(best.release)}) — Keep files it in ${fileYear(best.year)}`);
    } catch (err) { b.disabled = false; b.textContent = "find year"; toast("Year lookup failed: " + /** @type {Error} */ (err).message, true); }
  });
  host.appendChild(b);
}

/** A Discogs search for the card, for the ones nobody has catalogued. @param {FeedItem} it */
export const discogsSearch = it => `https://www.discogs.com/search/?q=${encodeURIComponent(`${it.artist} ${it.display_title || it.title}`)}&type=all`;
