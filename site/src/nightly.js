// @ts-check
/* The nightly clean-up, as the Cleanup tab shows it: what last night's run on the server changed and why (each
 * removal undoable), what it was not sure of and left as it was, and what the next nights will do. It asks nothing: what
 * is left is looked up again by itself, and the buttons on it are there to overrule it, not because it waits.
 *
 * The run itself is discovery/cleanup.py (the Cleanup workflow): every year playlist read and every video checked
 * with YouTube, each song cut to one copy of each take — the regular version over a radio edit, the audio track over
 * the video, the original issue over a remaster, a playable upload in place of a dead one — filed in the
 * year the evidence proves (discovery/evidence.py). It reports to data/cleanup.json. A decision made here ("keep as is", "right year", an undo) is a mark in
 * settings.dupesDone, travels with the ratings file (github.js → `cleanup.holds`), and the next night honours it.
 *
 * The report is written once a night, so it still lists a question after it has been answered. What is answered is
 * therefore taken off the list here, from the marks: a hold for good (the run honours it), a move until the next
 * report (which either no longer lists the song or shows it again, should the move not have held). */
import { state } from "./state.js";
import { $, esc, relTime, toast } from "./dom.js";
import { isOwner } from "./auth.js";
import { titleFor, addToPlaylist, removePlaylistItem, playlistItemsFor, knownYear } from "./youtube.js";
import { mark, marked, unmark } from "./dupes.js";

/** @typedef {import("./types").Nightly} Nightly */
/** @typedef {import("./types").NightlyReview} Review */

const LIVE_FOR_MS = 48 * 3600e3;
/** @type {Record<string, string>} */
const ISSUE = {
  "year-in-doubt": "the sources disagree on the year",
  "weak-year": "maybe in the wrong year", "later-year": "a later year, one catalogue only", "year-after-filing": "catalogue year after you filed it", "no-playlist": "no playlist for its year",
  "no-replacement": "will not play, nothing to replace it", "many-copies": "too many copies to remove unattended", "held-wrong-year": "marked fine, but in the wrong year",
};
/** @type {Record<string, string>} */
const WHY = { deleted: "deleted", private: "private", rejected: "rejected", blocked: "blocked here", embed: "will not embed", age: "age-restricted", greyed: "greyed out" };

/** @returns {Promise<Nightly | null>} */
export async function loadNightly() {
  if (state.nightly !== undefined) return state.nightly || null;
  try { const r = await fetch("/data/cleanup.json", { cache: "no-cache" }); state.nightly = r.ok ? await r.json() : null; }
  catch { state.nightly = null; }
  return state.nightly || null;
}
/** The server's run writes to the playlists and ran in the last two days: the browser's evening run stands down. */
export const nightlyLive = () => !!(state.nightly && state.nightly.mode === "live" && Date.now() - Date.parse(state.nightly.generated_at) < LIVE_FOR_MS);

/** @param {string} vid */
const thumb = vid => `<img class="cthumb" src="https://i.ytimg.com/vi/${esc(vid)}/default.jpg" alt="" loading="lazy">`;
/** @param {string} vid @param {string} [pid] */
const open = (vid, pid) => `<a href="https://music.youtube.com/watch?v=${esc(vid)}${pid ? `&list=${esc(pid)}` : ""}" target="_blank" rel="noopener">▶︎</a>`;

/** A question about the year the song is filed in (answered by "the year is right"), not about a copy. @param {Review} r */
const yearIssue = r => r.issue === "year-in-doubt" || r.issue === "weak-year" || r.issue === "later-year" || r.issue === "year-after-filing" || r.issue === "held-wrong-year";
/** The hold that answers a question: the nightly run reads it from the ratings file and stops asking. @param {Review} r */
const holdFor = r => `${r.key}|${yearIssue(r) ? "yearok" : "keep"}`;
/** The mark a move leaves, up to its time: "<song>|nmoved|<take>|<year>|<when>". @param {Review} r */
const movedPrefix = r => `${r.key}|nmoved|${encodeURIComponent(r.take)}|`;
/** Moved here since the report was written. @param {Review} r @param {Nightly} n */
function movedSince(r, n) {
  const pre = movedPrefix(r); const since = Date.parse(n.generated_at) || 0;
  return (state.settings.dupesDone || []).some(m => m.startsWith(pre) && Number(m.split("|")[4]) > since);
}
/** The questions still open: the report's, minus what has been answered on any device of this account since. @param {Nightly} n */
export const openReview = n => (n.review || []).filter(r => !marked(holdFor(r)) && !movedSince(r, n));
/** How many are open, counting the ones past what the report lists. @param {Nightly} n */
const openCount = n => Math.max(0, (n.review_count || 0) - ((n.review || []).length - openReview(n).length));

export async function renderNightly() {
  const box = $("#cl-nightly"); if (!box) return;
  const n = await loadNightly();
  if (!n) { box.hidden = true; return; }
  box.hidden = false;
  const cats = n.categories || {};
  const done = Object.entries(n.done || {}).map(([k, v]) => `${v.toLocaleString()} ${cats[k] || k}`).join(" · ");
  const pending = Object.entries(n.pending || {}).reduce((t, [, v]) => t + v, 0);
  const waiting = Object.entries(n.waiting || {}).map(([k, v]) => `${v.toLocaleString()} ${k}`).join(" · ");
  const lib = n.library || /** @type {Nightly["library"]} */ ({});
  const review = openReview(n); const asks = openCount(n);
  // a re-render (every thumb, sync and push draws the tab again) must not fold the list back up or lose the place in it
  const was = /** @type {HTMLDetailsElement | null} */ (box.querySelector(".cl-nightly-review")); const folded = was ? !was.open : true;
  const s = n.sign_in || "";
  const why = !s || s === "not set up" ? "it has no YouTube sign-in yet: run <b>Actions → Connect YouTube</b> (SETUP.md §4)"
    : s.startsWith("refused") ? `its YouTube sign-in was refused (expired or revoked): run <b>Actions → Connect YouTube</b> again <span class="muted">(${esc(s.slice(0, 120))})</span>`
    : s.startsWith("wrong channel") ? `${esc(s)} — run <b>Actions → Connect YouTube</b> and pick the channel that owns the playlists`
    : !n.armed ? `signed in as ${esc(n.channel || "the playlists' owner")}, and waiting for you to start it: read the plan below, then run <b>Actions → Cleanup</b> once with <i>Plan only</i> unticked — after that it runs every night by itself`
    : `it was run as plan only${n.channel ? ` (signed in as ${esc(n.channel)})` : ""}`;
  const head = n.mode === "live"
    ? `Signed in as ${esc(n.channel || "the playlists' owner")} · last run ${esc(relTime(new Date(n.generated_at)))}: ${done ? esc(done) : "nothing needed changing"} · ${n.writes.toLocaleString()} writes, ${n.units.toLocaleString()} YouTube units${n.failed ? ` · ${n.failed} failed` : ""}${n.stopped ? ` · stopped: ${esc(n.stopped)}` : ""}`
    : `Not writing: ${why}. Below is what a night would do, planned ${esc(relTime(new Date(n.generated_at)))}.`;
  box.innerHTML = `<h3>Nightly clean-up</h3>
    <p class="muted">${head}</p>
    <p class="muted">${lib.rows ? `${lib.rows.toLocaleString()} rows · ${lib.songs.toLocaleString()} songs · ${lib.takes.toLocaleString()} takes${lib.checked ? ` · every copy checked with YouTube (${lib.unplayable.toLocaleString()} will not play here, ${lib.videos.toLocaleString()} videos)` : ""}` : ""}${n.years ? ` · ${n.years.verified.toLocaleString()} takes year-verified under the current rules (${n.years.looked_tonight.toLocaleString()} tonight)` : ""}</p>
    <p class="muted">${pending ? `${pending.toLocaleString()} fixes ${n.mode === "live" ? "for the next nights" : "planned"} (${Object.entries(n.pending || {}).map(([k, v]) => `${v.toLocaleString()} ${cats[k] || k}`).join(" · ")})` : "Nothing left to fix"}${waiting ? ` · waiting: ${esc(waiting)}` : ""}${asks ? ` · <span class="cl-nightly-asks">${asks.toLocaleString()}</span> left as they are and looked up again by themselves` : ""}</p>
    ${review.length ? `<details class="cl-nightly-review"${folded ? "" : " open"}><summary>Left as they are (<span class="cl-nightly-asks">${asks.toLocaleString()}</span>)</summary><div class="dupes">${review.map(reviewHtml).join("")}</div></details>` : ""}
    ${(n.mode === "live" ? n.recent : []).length ? `<details><summary>Recent changes (${n.recent.length.toLocaleString()}, newest first)</summary><ol class="cl-auto-list">${[...n.recent].reverse().map(changeHtml).join("")}</ol></details>` : ""}
    ${n.plan && n.plan.length ? `<details><summary>${n.mode === "live" ? "Planned for the next nights" : "What a night would do"} (${pending.toLocaleString()})</summary><ol class="cl-auto-list">${n.plan.slice(0, 300).map(p => `<li><span class="flag">${esc(p.cat)}</span> <b>${esc(p.artist)}</b> - ${esc(p.title)}${p.take !== "original" ? ` <span class="muted">(${esc(p.take.replace(/^[a-z]+:/, ""))})</span>` : ""} <span class="muted">· ${esc(p.why.join("; "))}${p.keep && p.keep.link ? ` · <a href="${esc(p.keep.link)}" target="_blank" rel="noopener">Data provided by Discogs</a>` : ""} · ${p.ops.map(o => `${o.op === "insert" ? "add to" : "remove from"} ${esc(o.year)}`).join(", ")}</span></li>`).join("")}</ol></details>` : ""}`;
}
/** @param {import("./types").NightlyOp} e */
function changeHtml(e) {
  const undo = e.op === "delete" && isOwner() ? ` <button class="btn ghost small" type="button" data-nundo="${esc(e.playlistId || "")}|${esc(e.videoId)}|${esc(e.key || "")}|${esc(e.cat || "")}" title="add it back to ${esc(titleFor(e.year))} and keep it from now on (50 units)">undo</button>` : "";
  return `<li>${thumb(e.videoId)} ${e.op === "insert" ? "added to" : "removed from"} <b>${esc(e.year)}</b> · <b>${esc(e.artist || "")}</b> - ${esc(e.title || "")}${e.take && e.take !== "original" ? ` (${esc(e.take.replace(/^[a-z]+:/, ""))})` : ""} ${open(e.videoId, e.playlistId)} <span class="muted">· ${esc(e.why)}${e.at ? ` · ${esc(relTime(new Date(e.at)))}` : ""}</span>${undo}</li>`;
}
/** @param {Review} r */
function reviewHtml(r) {
  const canMove = yearIssue(r) && r.year && (knownYear(String(r.year)) || state.playlists[String(r.year)]) && r.copies.every(c => c.item);
  return `<div class="dupe" data-nkey="${esc(r.key)}" data-ntake="${esc(r.take)}">
      <div class="dupe-song"><span class="dname"><b>${esc(r.artist)}</b> - ${esc(r.title)}${r.take !== "original" ? ` <span class="muted">(${esc(r.take.replace(/^[a-z]+:/, ""))})</span>` : ""}</span> <span class="flags"><span class="flag ${yearIssue(r) ? "versions" : "dead"}">${esc(ISSUE[r.issue] || r.issue)}</span></span></div>
      <p class="muted">${esc(r.detail)}${r.link ? ` · <a href="${esc(r.link)}" target="_blank" rel="noopener">Data provided by Discogs</a>` : ""}</p>
      <div class="dupe-entries">${r.copies.map(c => `<span class="chip ${c.why ? "wrong" : ""}">${thumb(c.videoId)}${esc(c.year)} · ${esc(c.form === "regular" ? "" : c.form === "radio" ? "radio edit · " : "extended · ")}${c.audio ? "audio" : "video"}${c.why ? ` · ${esc(WHY[c.why] || c.why)}` : ""} ${open(c.videoId, c.playlistId)}</span>`).join("")}</div>
      ${isOwner() ? `<div class="dupe-actions">
        ${canMove ? `<button class="btn ghost small" type="button" data-nmove="${esc(String(r.year))}" title="add it to ${esc(titleFor(String(r.year)))} and take it out of where it is (about ${50 + 50 * r.copies.length} units)">move to ${esc(String(r.year))}</button>` : ""}
        <button class="btn ghost small" type="button" data-nhold="1" title="the nightly run leaves it as it is from now on">${yearIssue(r) ? "the year is right · keep it" : "keep as is"}</button>
      </div>` : ""}
    </div>`;
}

/** @param {MouseEvent} e */
async function onClick(e) {
  const t = /** @type {HTMLElement} */ (/** @type {HTMLElement} */ (e.target).closest("button[data-nundo], button[data-nhold], button[data-nmove]")); if (!t) return;
  const btn = /** @type {HTMLButtonElement} */ (t);
  if (t.dataset.nundo) {
    const [pid, vid, key, cat] = t.dataset.nundo.split("|");
    if (!confirm("Add this copy back to the playlist, and have the nightly run keep it from now on? (50 quota units)")) return;
    btn.disabled = true;
    try {
      await addToPlaylist(pid, vid, { why: "Cleanup: undo a removal the nightly clean-up made", detail: vid });
      // the next night must not take it out again: the song is kept as it is (a swap: the copy is kept as it is)
      mark(...(cat === "audio" || cat === "streamable" ? [`unavkeep:${pid}:${vid}`] : []), ...(key ? [`${key}|keep`] : []));
      btn.textContent = "added back"; toast("Added back · the nightly run keeps it from now on");
    } catch (err) { btn.disabled = false; toast("Could not add it back: " + /** @type {Error} */ (err).message, true); }
    return;
  }
  const el = /** @type {HTMLElement} */ (t.closest("[data-nkey]")); const key = el.dataset.nkey || "";
  const r = (state.nightly?.review || []).find(x => x.key === key && x.take === el.dataset.ntake); if (!r) return;
  if (t.dataset.nhold) {
    const hold = holdFor(r);
    mark(hold); answered(el);
    toast(`Kept as it is · ${r.artist} - ${r.title}`, false, { label: "Undo", fn: () => { unmark(hold); renderNightly(); } });
    return;
  }
  if (t.dataset.nmove) {
    const year = t.dataset.nmove; const pid = knownYear(year) || state.playlists[year];
    if (!confirm(`Move “${r.artist} - ${r.title}” to ${titleFor(year)}? (about ${50 + 50 * r.copies.length} quota units)`)) return;
    btn.disabled = true;
    try {
      const detail = `${r.artist} - ${r.title}`;
      const keep = r.copies.find(c => !c.why) || r.copies[0];
      // The report is from last night: the playlists may have moved on since (a row moved here already, on another
      // device, or by the run itself). So the target year is asked first — never a second copy of what is there —
      // and a row that is gone under its old id is looked up by its video, and counts as moved when it is not there.
      const there = r.copies.some(c => c.playlistId === pid && c.videoId === keep.videoId)
        || (await playlistItemsFor(pid, keep.videoId, { why: `Cleanup: is it in ${titleFor(year)} already?`, detail })).length > 0;
      if (!there) await addToPlaylist(pid, keep.videoId, { why: `Cleanup: move to ${titleFor(year)}, the year you confirmed`, detail });
      for (const c of r.copies) if (c.playlistId !== pid) await removeCopy(c, { why: `Cleanup: take the copy out of ${titleFor(c.year)} after moving it to ${titleFor(year)}`, detail });
      mark(`${movedPrefix(r)}${year}|${Date.now()}`); answered(el);
      toast(`Moved to ${year} · ${r.artist} - ${r.title}`);
    } catch (err) { btn.disabled = false; toast("Could not move it: " + /** @type {Error} */ (err).message, true); }
  }
}
/** Take one listed copy out of its playlist. The id in the report can be stale: then the playlist is asked which rows
 * hold the video now (1 unit), and those go; none means it is already out, which is what was wanted.
 * @param {Review["copies"][number]} c @param {{why?: string, detail?: string}} ctx */
async function removeCopy(c, ctx) {
  try { if (c.item) return await removePlaylistItem(c.item, ctx); }
  catch (err) { if (!gone(err)) throw err; }
  for (const id of await playlistItemsFor(c.playlistId, c.videoId, { ...ctx, why: `${ctx.why || "Cleanup"} (its row has changed since the report: looked up again)` })) await removePlaylistItem(id, ctx);
}
/** YouTube's answer for a row that is not there any more. @param {unknown} err */
const gone = err => /** @type {any} */ (err)?.status === 404 || /not ?found/i.test(String(/** @type {Error} */ (err)?.message || ""));
/** An answered question leaves the list and the counts follow, without drawing the panel again. @param {HTMLElement} el */
function answered(el) {
  const box = $("#cl-nightly"); el.remove();
  if (!box || !state.nightly) return;
  const left = openCount(state.nightly);
  if (!left || !box.querySelector(".cl-nightly-review .dupe")) { renderNightly(); return; }
  for (const s of box.querySelectorAll(".cl-nightly-asks")) s.textContent = left.toLocaleString();
}

export function wireNightly() {
  const box = $("#cl-nightly"); if (!box) return;
  box.addEventListener("click", onClick);
}
