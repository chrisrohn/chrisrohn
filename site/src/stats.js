// @ts-check
/* The Stats sheet: what this account keeps and skips (from the local ratings and their Drive mirror), and what the
 * daily build has learned from the playlists. Single-hue magnitude bars in the sheet's own ink; text stays text. */
import { sourceLabel } from "./feed.js";
import { state } from "./state.js";
import { $, esc } from "./dom.js";
import { isCurator } from "./auth.js";
import { learnLocal, keepsByWeek, KIND_LABELS } from "./rank.js";

/** @typedef {import("./types").LearnedRow} LearnedRow */

/** "saved·mid" → "acts in your playlists · mid". @param {string} name */
const kindLabel = name => { const [k, band] = name.split("·"); return (KIND_LABELS[k] || k) + (band ? ` · ${band}` : ""); };
/** @param {string} label @param {number} value @param {number} max @param {string} [note] */
const bar = (label, value, max, note = "") => `<div class="stat-row"><span class="stat-k">${esc(label)}</span><span class="stat-bar"><i style="width:${max ? Math.round(100 * value / max) : 0}%"></i></span><span class="stat-v">${esc(note || String(value))}</span></div>`;
/** Keep-rate rows for sources or tags, most-seen first, with the rate as the bar. @param {Record<string, LearnedRow>} table @param {number} top */
/** @param {Record<string, {n: number, k: number, rate: number}>} table @param {number} [top] @param {(name: string) => string} [label] */
function rates(table, top = 12, label = name => name.includes(":") ? name.split(":").slice(1).join(":") : name) {
  const rows = Object.entries(table).filter(([, r]) => r.n >= 3).sort((a, b) => b[1].n - a[1].n).slice(0, top);
  if (!rows.length) return `<p class="muted">Not enough rated tracks yet — a few days of keeps and skips and this fills in.</p>`;
  return rows.map(([name, r]) => bar(label(name), r.rate, 1, `${Math.round(r.rate * 100)}% · ${r.k}/${r.n}`)).join("");
}

/** What a feature of the keep model is, in words (discovery/model.py features). @type {Record<string, string>} */
const FEATURE_LABELS = { g_rate: "how the feed has been going lately", a_up: "keeps by the act", a_dn: "skips by the act", a_rate: "the act's keep rate", a_new: "an act never rated",
  a_lastup: "the act's last card was kept", a_lastdn: "the act's last card was skipped", a_streak: "skips in a row by the act", r_up: "you kept another song from the release", r_dn: "songs you skipped from the release", lib: "the act's songs in your playlists", lib0: "nothing by the act in your playlists",
  hp: "the station's plays of the act", hp0: "the station has never played the act", trk: "different songs by the act played", pptrk: "plays per song by the act", songplayed: "the station has played this very song",
  af: "the profile's affinity", y_none: "no release year known", y_cur: "released this year", y_age: "years since release", y_old: "older than the backfill window", nsrc: "found by several sources", collab: "a collaboration" };
/** @param {string} name */
function featureLabel(name) {
  if (name.startsWith("s:")) return `from ${sourceLabel(name.slice(2))}`;
  if (name.startsWith("k:")) return KIND_LABELS[name.slice(2)] || name.slice(2);
  if (name.startsWith("f:")) return `“${name.slice(2)}” in the title`;
  return FEATURE_LABELS[name] || name;
}
/** The keep model's report: how well it told keeps from skips on the newest cards it had not seen, against the
 * hand-weighted score; whether its chances came true; what moves a card most; and what the day's bar did. */
function modelReport() {
  const m = state.feed?.model; const q = state.feed?.quality;
  if (!m) return `<h3>The keep model</h3><p class="muted">Not ranking today: the build fits a model on every rated card and uses it only when it tells keeps from skips better than the hand-weighted score on the newest cards it has not seen (<code>model</code> in config.yaml).</p>`;
  const pct = (/** @type {number | undefined} */ v) => `${Math.round(100 * (v || 0))}%`;
  const cal = (m.calibration || []).map((c, i, all) => bar(i === 0 ? "least likely fifth" : i === all.length - 1 ? "most likely fifth" : `fifth ${i + 1}`, c.kept, 1, `said ${pct(c.said)} · kept ${pct(c.kept)}`)).join("");
  const top = m.strongest || []; const maxW = Math.max(0.01, ...top.map(([, w]) => Math.abs(w)));
  const day = q?.enabled ? ` Today's bar is a ${pct(q.bar)} chance (${pct(q.keep_rate)} is your keep rate of the last two weeks): ${q.over_bar} cards by acts the station plays cleared it${q.thin_day ? `, ${q.thin_day} more came back for a thin day` : ""}, ${q.held} wait under it and ${q.long_shots} of those are shown anyway as long shots${q.expected_keeps ? ` · about ${Math.round(q.expected_keeps)} keeps expected in the day` : ""}.` : "";
  return `<h3>The keep model</h3>
    <p class="muted">Fitted on ${m.outcomes.toLocaleString()} rated cards since ${esc(m.since || "?")} (${m.kept.toLocaleString()} kept). On the newest ${m.holdout.toLocaleString()} (from ${esc(m.holdout_from || "?")}), which it had not seen, it ranked a kept card above a skipped one ${pct(m.auc)} of the time; the hand-weighted score managed ${pct(m.auc_score)}${m.top_half_keeps ? `. Its better half held ${pct(m.top_half_keeps)} of the keeps (the score's: ${pct(m.top_half_keeps_score)})` : ""}. The % on a card is its chance of being kept.${day}</p>
    <h3>Did its chances come true?</h3><p class="muted">The held-out cards in fifths, from the ones it liked least to the ones it liked most: what it said, and what you did.</p>${cal}
    <h3>What moves a card most</h3>${top.map(([n, w]) => bar(featureLabel(n), Math.abs(w), maxW, `${w > 0 ? "+" : "−"}${Math.abs(w).toFixed(2)}`)).join("")}`;
}

export function openStats() {
  const mine = learnLocal(); const weeks = keepsByWeek(8); const maxW = Math.max(1, ...weeks.map(w => w.kept + w.skipped));
  const topArtists = Object.entries(mine.artists).filter(([, r]) => r.k > 1).sort((a, b) => b[1].k - a[1].k || b[1].n - a[1].n).slice(0, 10);
  const acct = isCurator()
    ? `<p class="muted">${mine.kept} kept · ${mine.skipped} skipped · ${mine.passed} left unrated for a few days${mine.keep_rate ? ` · you keep about ${Math.round(mine.keep_rate * 100)}% of what you judge` : ""}. Every keep and skip remembered by this account counts; the personal ranking on the cards is learned from exactly this.${mine.wrong ? ` ${mine.wrong} card${mine.wrong === 1 ? "" : "s"} flagged as the wrong video (≠) wait for the build to find another upload; they judge the pairing, not the song, so they count nowhere below.` : ""}</p>
       <h3>Keeps and skips by week</h3>${weeks.map(w => bar(w.label, w.kept + w.skipped, maxW, w.kept + w.skipped + w.wrong ? `${w.kept} kept · ${w.skipped} skipped${w.wrong ? ` · ${w.wrong} wrong video` : ""}` : "—")).join("")}
       <h3>Keep rate by source</h3>${rates(mine.sources, 12, sourceLabel)}
       <h3>Keep rate by tag</h3>${rates(mine.tags)}
       <h3>Keep rate by kind of act</h3><p class="muted">How the profile knew the artist, with its affinity band (high / mid / low).</p>${rates(mine.kinds || {}, 12, kindLabel)}
       ${topArtists.length ? `<h3>Most kept artists</h3>${topArtists.map(([n, r]) => bar(n, r.k, topArtists[0][1].k, `${r.k} of ${r.n}`)).join("")}` : ""}`
    : `<p class="muted">Sign in as a curator to see what this account keeps and skips.</p>`;
  const a = state.feed?.youtube?.audio; const cat = state.catalog?.audio;
  const plays = a ? `<p class="muted">Audio, not video: ${a.audio} of today's ${a.audio + a.video + a.unknown} playable cards play the audio track${a.video ? `, ${a.video} the official video (YouTube Music pairs no audio track with it yet; the build asks again every month)` : ""}${a.unknown ? `, ${a.unknown} an upload of unknown kind` : ""}${cat ? ` · catalog: ${cat.audio} of ${cat.audio + cat.video + cat.unknown} audio` : ""}.</p>` : "";
  const b = state.feed?.learned;
  const build = b && b.outcomes
    ? `<p class="muted">Since ${esc(b.since || "?")} the build has watched ${b.outcomes} tracks it showed: ${b.kept} reached a year playlist, ${b.skipped} the Skipped playlist, base keep rate ${Math.round(b.keep_rate * 100)}%. Sources and tags below move tomorrow's scores (bounded, see <code>learn</code> in config.yaml).</p>
       <h3>Keep rate by source (build)</h3>${rates(b.sources, 12, sourceLabel)}<h3>Keep rate by tag (build)</h3>${rates(b.tags)}${b.kinds ? `<h3>Keep rate by kind of act (build)</h3>${rates(b.kinds, 12, kindLabel)}` : ""}`
    : `<p class="muted">The daily build starts learning from the playlists once the feed has a few days of history behind it (tracks shown three or more days ago that did or did not reach a playlist). Nothing to show yet.</p>`;
  $("#stats-body").innerHTML = `<h3>This account</h3>${acct}<h3>The daily build</h3>${plays}${modelReport()}${build}`;
  $("#stats").showModal();
}
