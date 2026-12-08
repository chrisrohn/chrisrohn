// @ts-check
/* The year check before a Keep files a card: nothing goes into a year playlist on a year no one has checked.
 *
 * The build gives every card a `year_check` (discovery/years.py): "" when a catalogue settled the year, "pending" when
 * no catalogue had been asked yet (the build ran out of time; the next Catalog run asks), "unverified" when only the
 * upload itself (YouTube, the source's own date) says an older year, and "conflict" when a catalogue, a store or the
 * upload dates the song earlier than the year chosen. A Keep on any of those first asks MusicBrainz here (one request,
 * yearfind.js): when it agrees, the card is filed at once; otherwise the year select is set to the earliest year any
 * of them knows, the toast says who said what, and the next Keep files whatever the select then shows. A year picked
 * by hand is never second-guessed. And whatever the card or the select says, nothing is filed under a year after the
 * song was out: not after this year, nor after the day the feed first showed it. */
import { $, toast } from "./dom.js";
import { findYears } from "./yearfind.js";

/** @typedef {import("./types").FeedItem} FeedItem */

/** ids whose year the user chose by hand, or that a check has already put to them this session */
const settled = new Set();
/** ids being checked right now (a second press waits for the first) */
const checking = new Set();

/** @param {FeedItem} it */
const credit = it => it.display || `${it.artist} - ${it.display_title || it.title}`;

/** The latest year a card can be filed under: it plays, so it is out — never after this year, nor after the day the
 * feed first showed it. @param {FeedItem} [it] */
export function latestYear(it) {
  const now = new Date().getFullYear();
  const seen = parseInt(String(it?.first_seen || "").slice(0, 4), 10);
  return Number.isFinite(seen) && seen < now ? seen : now;
}

/** The user chose this card's year in its select: that is the year, no check. @param {string} id */
export const markPicked = id => { settled.add(id); };

/** Whether a Keep on this card checks its year first. @param {FeedItem} it */
export const needsCheck = it => !!it.year_check && !it._pick && !it._video && !settled.has(it.id);

/** @param {string} id @returns {HTMLSelectElement | null} */
const selectFor = id => $(`.card[data-id="${CSS.escape(id)}"] .year, .dcard[data-id="${CSS.escape(id)}"] .year`);

/** Put a year in the card's select and draw the eye to it. @param {string} id @param {number} year */
function propose(id, year) {
  const sel = selectFor(id);
  if (!sel) return;
  if (![...sel.options].some(o => o.value === String(year))) sel.add(new Option(String(year), String(year)), 0);
  sel.value = String(year); sel.classList.remove("unknown"); sel.classList.add("attention");
  setTimeout(() => sel.classList.remove("attention"), 2500);
  sel.focus();
}

const SAID = /** @type {Record<string, string>} */ ({ pending: "no catalogue has been asked yet", unverified: "only the upload itself dates it", conflict: "the sources disagree" });

/** Check a card's year before a Keep files it. Resolves to the year to file under, or null when the Keep must wait
 * for the user (the select now shows the year to confirm, the toast says why).
 * @param {FeedItem} it @param {number} year @returns {Promise<number | null>} */
export async function checkYear(it, year) {
  const top = latestYear(it);
  if (year > top) {
    // a song in the feed is out: a year still to come is an announced album or a slip of the select
    propose(it.id, Math.min(top, it.year && it.year <= top ? it.year : top));
    toast(`${credit(it)} is out already: it cannot go into the ${year} playlist — ${top} or earlier`, true);
    return null;
  }
  if (!needsCheck(it)) return year;
  if (checking.has(it.id)) return null;
  checking.add(it.id);
  /** @type {{year: number, release: string, date: string}[] | null} */
  let mb;
  try { mb = (await findYears(it)).filter(y => y.year <= top); } catch { mb = null; } finally { checking.delete(it.id); }
  settled.add(it.id);              // asked once: the next Keep files what the select shows
  const first = mb && mb.length ? mb[0] : null;
  const why = it.year_check || "";
  if (first && first.year === year && why !== "conflict") return year;                   // MusicBrainz confirms it
  if (!first && mb && why === "pending" && year >= new Date().getFullYear()) return year;   // a new release no catalogue has yet
  const evidence = (it.year_evidence || []).slice(0, 4).join(", ");
  if (first && first.year !== year) {
    const pick = Math.min(first.year, year);      // the earliest release of the song is its year
    propose(it.id, pick);
    toast(`Year check — MusicBrainz's earliest release of ${credit(it)} is ${first.year} (${first.release}); the card said ${year}${evidence ? ` (${evidence})` : ""}. ${pick} is selected: Keep again to file it there, or pick another year.`, true);
    return null;
  }
  propose(it.id, year);
  const asked = mb === null ? "MusicBrainz could not be asked" : first ? `MusicBrainz agrees on ${year}` : "MusicBrainz does not know this recording";
  toast(`Year check — ${credit(it)}: ${SAID[why] || "unverified"}${evidence ? ` (${evidence})` : ""}; ${asked}. Keep again to file it under ${year}, or pick the year first.`, true);
  return null;
}
