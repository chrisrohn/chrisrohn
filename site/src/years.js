// @ts-check
/* Which year a card files into, and how the badge explains it. Pure: no DOM beyond the select it fills. */
import { state } from "./state.js";

/** @typedef {import("./types").FeedItem} FeedItem */

// The build already weighed every date it could find (catalogues, store dates, the YouTube album year, the release
// date YouTube Music states for the upload); when it says
// "unknown" the only date left is the day a blog or channel mentioned the track, and that is not a release year.
// null here makes the card show "year?" and Keep asks you to pick. Picks carry their playlist year in _year.
/** @param {FeedItem} it @returns {number | null} */
export const yearGuess = it => {
  if (Number.isFinite(it.year)) return /** @type {number} */ (it.year);
  if (it._pick) { const y = parseInt(String(it._year || it.release_date || ""), 10); return Number.isFinite(y) ? y : null; }
  return null;
};
/** @param {FeedItem} it */
export const yearOf = it => yearGuess(it) ?? new Date().getFullYear();
/** The earliest year playlist (`youtube_music.first_year`): it holds everything released then or before. */
export const firstYear = () => { const ys = (state._years || []).map(Number).filter(Number.isFinite); return ys.length ? Math.min(...ys) : 1979; };
/** The year playlist a release year files into: the year itself, or the earliest playlist for anything older (1975 → 1979).
 * @template {number | string | null | undefined} T @param {T} y @returns {T extends null | undefined ? null : number} */
export const fileYear = y => { const n = parseInt(String(y ?? ""), 10); return /** @type {any} */ (Number.isFinite(n) ? Math.max(n, firstYear()) : null); };
/** A year playlist's name in a select: the earliest one says it also holds the years before it. @param {number | string} y */
export const yearLabel = y => Number(y) === firstYear() ? `${y} & earlier` : String(y);
/** @param {HTMLSelectElement} ysel @param {FeedItem} it */
export function fillYearSelect(ysel, it) {
  const g = yearGuess(it);
  ysel.innerHTML = (g == null ? `<option value="">year?</option>` : "") + state._years.map(y => `<option value="${y}">${yearLabel(y)}</option>`).join("");
  // a release older than the earliest playlist files into it: a 1975 track's select reads "1979 & earlier"
  ysel.value = g == null ? "" : String(fileYear(g)); ysel.classList.toggle("unknown", g == null);
  if (g != null && fileYear(g) !== g) ysel.title = `released ${g}: filed in ${fileYear(g)}, which holds everything from ${fileYear(g)} and before`;
}
/** @type {Record<string, string>} */
export const YEAR_SOURCE = { musicbrainz: "verified: MusicBrainz's earliest release of this exact recording (identified via ListenBrainz)", "musicbrainz-search": "verified: earliest MusicBrainz release matching artist + title", "musicbrainz-isrc": "verified: earliest MusicBrainz release sharing this track's ISRC", discogs: "verified: Discogs master (original issue) year", deezer: "earliest release on Deezer", itunes: "earliest release on Apple Music", "release-date": "the release date the source itself stated", "youtube-released": "the release date the label delivered with the audio track on YouTube", played: "every date found is later than the day the station first played this song, so none of them is its release — find year asks MusicBrainz, or pick the year yourself", "ytmusic-year": "the release year YouTube Music states on the artist page", isrc: "from the ISRC registration year only", youtube: "from the YouTube album only", "ytmusic-date": "from the release date YouTube Music states for this upload only — the catalogues have no date", reissue: "a remaster / reissue: its own date is the reissue's, and no catalogue knows the original yet — find year asks MusicBrainz, or pick the original year yourself", anniversary: "the anniversary edition's year minus its anniversary (a catalogue date replaces it when one is found)", unknown: "no release date found anywhere — find year asks MusicBrainz, or pick the year yourself", pending: "not looked up yet — the next build will; Keep asks for the year meanwhile" };
/** The card's official release date, as far as it is known; "" for a feed built before 2027-01-02 that only had a sighting. @param {FeedItem} it */
export const officialDate = it => (it.date_kind === "sighting" ? "" : it.release_date || "");
/** …as the day a sort reads: a year or a month counts from its first day. @param {FeedItem} it */
export const dateKey = it => { const d = officialDate(it); return d.length === 4 ? `${d}-01-01` : d.length === 7 ? `${d}-01` : d; };
/** …and as the card says it: "Dec 18, 2026", "Dec 2026", nothing for a bare year (the badge beside it has that). @param {FeedItem} it */
export function dateText(it) {
  const d = officialDate(it); if (it._pick || it._video) return it.release_date || "";
  if (d.length < 7) return "";
  return new Date(`${dateKey(it)}T12:00:00`).toLocaleDateString("en-US", d.length === 7 ? { month: "short", year: "numeric" } : { month: "short", day: "numeric", year: "numeric" });
}
/** @param {FeedItem} it */
export const dateTitle = it => (officialDate(it) ? `official release date: ${officialDate(it)}${it.date_source ? ` · ${it.date_source}` : ""}${it.date_confidence === "high" ? " ✓" : ""}` : "");
/** Out in the last `days`, by the official date; a bare year never is. @param {FeedItem} it @param {number} days */
export const releasedWithin = (it, days) => officialDate(it).length > 4 && Date.now() - new Date(`${dateKey(it)}T00:00:00`).getTime() <= (days + 1) * 86400e3;
/** The badge text: verified year, unverified guess, reissue notice, or "year unknown". @param {FeedItem} it */
export function yearBadge(it) {
  const conf = it.year_confidence || "low";
  const mark = conf === "high" ? " ✓" : conf === "medium" ? "" : " ?";
  const text = it.reissue_year && it.original_year ? `${it.original_year}${mark} · reissue ${it.reissue_year}`
    : it.original_year ? `reissue? originally ${it.original_year}`
    : it.year_source === "reissue" ? `reissue${it.reissue_year ? " " + it.reissue_year : ""} · year?`
    : it.year_source === "pending" ? "year pending"
    : it.year_source === "unknown" ? (yearGuess(it) == null ? "year unknown" : `${yearGuess(it)}? · unverified`)
    : (conf === "high" ? `${yearOf(it)} ✓` : conf === "medium" ? `${yearOf(it)}` : `${yearOf(it)} ?`);
  return { text, conf, title: (YEAR_SOURCE[it.year_source || ""] || "") + (it.date_doubt ? `\ndoubted: ${it.date_doubt}` : "") + ((it.year_evidence || []).length ? "\n" + (it.year_evidence || []).join("\n") : "") };
}
/** @param {string} r */
export const isMatchReason = r => /^(you play |similar to |a top .* act on Last\.fm$|a top genre act on Last\.fm$|.* is in your playlists$)/.test(r);
/** @param {FeedItem} it */
export function matchLabel(it) {
  if (it.match_kind === "direct") return it.matched_artist === it.artist ? "you play them" : "you play " + it.matched_artist;
  if (it.match_kind === "saved") return it.matched_artist === it.artist ? "in your playlists" : it.matched_artist + " is in your playlists";
  if (it.match_kind === "similar") return (it.reasons || []).find(r => r.startsWith("similar to ")) || "similar artist";
  // a top act of a genre you play, from Last.fm's tag charts: the reason names the tags
  if (it.match_kind === "genre") return (it.reasons || []).find(r => r.startsWith("a top ")) || "your genres";
  return "";
}
