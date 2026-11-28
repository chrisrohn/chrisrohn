// @ts-check
/* Auto-clean: the Cleanup tab's backlog worked through with the YouTube quota the Feed leaves over — the same rules
 * as the nightly clean-up on the server (discovery/cleanup.py), for doing it now from the browser.
 *
 * One plan covers everything the tab can fix: each take of each song cut to one copy (an unremixed song keeps its
 * regular version, the extended mix only without one, the radio edit only when it is all there is; each remix the
 * same way; the copy that stays plays here and on the site, is the audio track, the original issue rather than a
 * remaster), videos swapped for their audio track, dead tracks swapped for a streamable upload, songs moved to their
 * verified year (only on a strong verdict found under the current matching rules), and — when asked — dead tracks
 * without a replacement removed. Different takes (two remixes, a live take) are never a problem: each stays once.
 * The plan runs best value first and stops when only the reserve kept back for the Feed is left; it is worked out
 * afresh from the reports and the synced marks every time, so the next run (tomorrow, or the evening run) picks up
 * exactly where this one stopped. It runs while the site is open: the YouTube sign-in lives in the browser. */
import { state, persist, quotaLeft, quotaLimit, ptDay } from "./state.js";
import { $, $$, esc, toast } from "./dom.js";
import { isOwner, tokenValid } from "./auth.js";
import { titleFor, videoDetails } from "./youtube.js";
import { FORM_RANK, EDITION_NAME } from "./editions.js";
import { audit, auditDrop } from "./audit.js";
import { READ, WRITE, cleanupHooks, capMarks, loadReports, viewOf, verifiedFor, trusted, marked, unavailableRows, unavOpen, unavKey, isVideoRow, removeRow, moveRow, swapTrack, readingOf, freshReading, moveYears, renderDupes, renderLive, mark } from "./dupes.js";
import { nightlyLive } from "./nightly.js";

/** @typedef {import("./types").Dupe} Dupe */
/** @typedef {import("./types").Unavailable} Unavailable */
/** @typedef {import("./types").AutoCleanOpts} Opts */
/** @typedef {import("./types").AutoClean} Config */
/** @typedef {import("./dupes.js").Row} Row */
/** @typedef {{ kind: "trim" | "remove" | "move" | "swap" | "drop", d?: Dupe, r?: Row, u?: Unavailable, year?: string, use?: string, pid: string, cost: number }} Op */
/** @typedef {{ cat: Cat, label: string, ops: Op[], cost: number, key?: string }} Job */
/** @typedef {"extra" | "audio" | "streamable" | "dupes" | "moves" | "dead"} Cat */

/** What each kind of fix is called, in the order a run takes them: free first, then the safest and the most fixes per
 * unit (a removal is 51, a swap 102), so a short day still clears the most from the list. */
/** @type {Record<Cat, string>} */
const CAT = { extra: "extra copies trimmed", audio: "videos swapped for the audio track", dupes: "songs cut to one copy of each take", streamable: "dead tracks swapped for a streamable upload", moves: "songs moved to their verified year", dead: "dead tracks removed" };
const ORDER = /** @type {Cat[]} */ (Object.keys(CAT));
/** @type {Opts} */
const DEFAULT_OPTS = { lookup: true, extra: true, dupes: true, audio: true, streamable: true, moves: true, dead: false };
/** @returns {Config} */
export function config() {
  const c = state.settings.autoClean;
  if (c && c.opts) {
    // retired options: "mark songs with only editions as fine" (different takes are no problem now, nothing to mark)
    // and "keep one edition" (each remix is kept once); moving to the verified year is on, now that only a trusted year moves
    const o = /** @type {any} */ (c.opts); if ("versionsOk" in o || "versions" in o) { delete o.versionsOk; delete o.versions; o.moves = true; }
    c.opts = { ...DEFAULT_OPTS, ...c.opts }; return c;
  }
  state.settings.autoClean = { opts: { ...DEFAULT_OPTS }, reserve: 500, evening: false, at: "22:00" };
  return state.settings.autoClean;
}

// ------------------------------------------------------------------ the plan
/** Will not play here or on the site: greyed out, deleted, blocked, embedding off, age-restricted, or found dead by the audit.
 * @param {Set<string>} dead @param {Row} r */
function isDead(dead, r) { const i = state.videoInfo[r.videoId]; return !r.avail || !!(i && (i.blocked || i.missing || i.rejected || i.age || i.embeddable === false)) || dead.has(`${r.pid}|${r.videoId}`); }
const REISSUE = /re-?master|re-?issue|anniversary|deluxe|expanded|legacy edition|collector/i;
/** What makes one copy of a take better than another, whatever year it is in (lowest first): plays here, the regular
 * length, the audio track, the original issue rather than a remaster (discovery/cleanup.py quality, the same order).
 * @param {Set<string>} dead @param {Row} r */
function quality(dead, r) { const i = state.videoInfo[r.videoId]; return [isDead(dead, r) ? 1 : 0, FORM_RANK[r.form] ?? 3, r.videoType === "MUSIC_VIDEO_TYPE_ATV" || (i && i.topic) ? 0 : 1, REISSUE.test(`${r.title} ${r.album || ""} ${i ? i.title : ""}`) ? 1 : 0]; }
/** @param {number[]} a @param {number[]} b */
const cmp = (a, b) => { for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] - b[i]; return 0; };
/** The copy of a take that stays: the best copy, then the one in the trusted verified year, the earliest year, the one filed first.
 * @param {Dupe} d @param {Row[]} rows @param {Set<string>} dead */
export function keeperOf(d, rows, dead) {
  /** @param {Row} r */
  const score = r => { const v = verifiedFor(d, r); return [...quality(dead, r), trusted(v) && r.year !== /** @type {{year: string}} */ (v).year ? 1 : 0, Number(r.year) || 9999, r.positions.length ? Math.min(...r.positions) : 1e9]; };
  return rows.map(r => ({ r, s: score(r) })).sort((a, b) => cmp(a.s, b.s) || a.r.videoId.localeCompare(b.r.videoId))[0].r;
}
/** What one song needs, as ops run in order. @param {Dupe} d @param {Opts} o @param {Set<string>} dead @param {string} scope a year, or "" for all @returns {Job | null} */
function planSong(d, o, dead, scope) {
  const v = viewOf(d); if (!v.open) return null;
  const rows = v.rows;
  /** @type {Op[]} */ const ops = [];
  /** @type {Set<Row>} */ const removed = new Set();
  /** @type {Set<Row>} */ const trimmed = new Set();
  /** @type {Map<Row, string>} */ const moved = new Map();
  /** @param {Row} r */
  const inScope = r => !scope || r.year === scope;
  // one group per take: the original (with its radio edit and extended mix), each remix, each live take…
  /** @type {Map<string, Row[]>} */ const groups = new Map();
  for (const r of rows) groups.set(r.variation, [...(groups.get(r.variation) || []), r]);
  const held = !d.live && v.dismissed;   // "looks fine": every copy stays; only a trusted wrong year still moves
  let cat = /** @type {Cat | ""} */ ("");
  for (const g of groups.values()) {
    const k = keeperOf(d, g, dead);
    const ver = verifiedFor(d, k); const vy = trusted(ver) ? /** @type {{year: string}} */ (ver).year : "";
    if (o.dupes && !held) for (const r of g) {
      if (r === k || !inScope(r)) continue;
      // as good a copy in another year, with no trusted year to choose by: which year is right waits for the verdict
      if (!vy && r.year !== k.year && cmp(quality(dead, r), quality(dead, k)) <= 0) continue;
      ops.push({ kind: "remove", d, r, pid: r.pid, cost: READ + WRITE * r.copies }); removed.add(r); if (!cat || cat === "extra") cat = "dupes";
    }
    if (o.extra && !held) for (const r of g) if (!removed.has(r) && r.copies > 1 && inScope(r)) { ops.push({ kind: "trim", d, r, pid: r.pid, cost: READ + WRITE * (r.copies - 1) }); trimmed.add(r); if (!cat) cat = "extra"; }
    const left = g.filter(r => !removed.has(r));
    if (o.moves && vy && left.length === 1 && left[0] === k && k.year !== vy && inScope(k) && moveYears().includes(vy) && !marked(`${d.key}|yearok`)) {
      ops.push({ kind: "move", d, r: k, year: vy, pid: k.pid, cost: READ + WRITE + READ + WRITE * (trimmed.has(k) ? 1 : k.copies) }); moved.set(k, vy); if (!cat || cat === "extra") cat = "moves";
    }
  }
  if (!ops.length || !cat) return null;
  return { cat, label: `${d.artist} - ${d.title}`, ops, cost: ops.reduce((n, op) => n + op.cost, 0), key: d.key };
}
/** Every job for the songs and tracks in scope, best value first. @param {Opts} o @param {string} scope @param {Dupe[]} [songs] the live scan's songs instead of the report */
export function plan(o, scope, songs) {
  const deadRows = unavailableRows().filter(u => !isVideoRow(u));
  const dead = new Set(deadRows.map(u => `${u.playlistId}|${u.videoId}`));
  /** @type {Job[]} */ const jobs = [];
  for (const d of songs || state.dupes || []) { const j = planSong(d, o, dead, scope); if (j) jobs.push(j); }
  if (!songs) {
    const gone = new Set(jobs.flatMap(j => j.ops.filter(op => op.kind === "remove" && op.r).map(op => `${op.pid}|${/** @type {Row} */ (op.r).videoId}`)));
    for (const u of unavailableRows().filter(unavOpen)) {
      if (scope && u.year !== scope) continue;
      if (gone.has(`${u.playlistId}|${u.videoId}`)) continue;   // the song's own clean-up takes this copy out anyway
      const name = u.artist || u.title ? `${u.artist} - ${u.title}` : `row #${(u.position || 0) + 1} of ${titleFor(u.year)}`;
      const removal = u.itemId ? WRITE : READ + WRITE;
      if (u.alt && (isVideoRow(u) ? o.audio : o.streamable)) jobs.push({ cat: isVideoRow(u) ? "audio" : "streamable", label: name, ops: [{ kind: "swap", u, use: u.alt.videoId, pid: u.playlistId, cost: READ + WRITE + removal }], cost: READ + WRITE + removal });
      else if (!isVideoRow(u) && !u.alt && !u.pending && o.dead) jobs.push({ cat: "dead", label: name, ops: [{ kind: "drop", u, pid: u.playlistId, cost: removal }], cost: removal });
    }
  }
  jobs.sort((a, b) => ORDER.indexOf(a.cat) - ORDER.indexOf(b.cat) || (a.ops[0].pid || "").localeCompare(b.ops[0].pid || "") || a.cost - b.cost);
  return jobs;
}
/** What the plan cannot reach and why, so a list that never empties says what it waits on.
 * @param {Opts} o @param {string} scope @param {Job[]} jobs @returns {string[]} */
export function leftOut(o, scope, jobs) {
  const planned = new Set(jobs.map(j => j.key).filter(Boolean));
  const swapped = new Set(jobs.flatMap(j => j.ops.filter(op => op.u).map(op => unavKey(/** @type {Unavailable} */ (op.u)))));
  const rows = unavailableRows().filter(unavOpen).filter(u => (!scope || u.year === scope) && !swapped.has(unavKey(u)));
  const n = { waiting: 0, noAudio: 0, deadOff: 0, audioOff: 0, swapOff: 0, songs: 0 };
  for (const u of rows) {
    if (u.alt) { if (isVideoRow(u)) n.audioOff++; else n.swapOff++; }
    else if (u.pending) n.waiting++;
    else if (isVideoRow(u)) n.noAudio++;
    else n.deadOff++;   // planned (and so not here) when removing dead tracks is on
  }
  for (const d of state.dupes || []) { const v = viewOf(d); if (v.open && !planned.has(d.key) && (!scope || v.rows.some(r => r.year === scope))) n.songs++; }
  /** @type {[number, string][]} */
  const parts = [
    [n.waiting, "waiting on the nightly build's counterpart search"],
    [n.noAudio, "videos with no audio track on YouTube Music yet"],
    [n.deadOff, "dead tracks with no replacement (tick “remove dead tracks” to clear them)"],
    [n.swapOff, "dead tracks with a replacement (streamable swaps are off)"],
    [n.audioOff, "videos with an audio track (audio swaps are off)"],
    [n.songs, "songs that only need a fix switched off above"],
  ];
  return parts.filter(([k]) => k > 0).map(([k, what]) => `${k.toLocaleString()} ${what}`);
}
/** Songs and copies in scope that YouTube has not been asked about this session. @param {string} scope */
function unlooked(scope) {
  const vids = new Set();
  for (const d of state.dupes || []) { const v = viewOf(d); if (!v.open || (scope && !v.rows.some(r => r.year === scope))) continue; for (const r of v.rows) if (!state.videoInfo[r.videoId]) vids.add(r.videoId); }
  return [...vids];
}
/** @param {Job[]} jobs */
function tally(jobs) {
  /** @type {Partial<Record<Cat, { n: number, units: number }>>} */ const by = {};
  for (const j of jobs) { const t = by[j.cat] || (by[j.cat] = { n: 0, units: 0 }); t.n++; t.units += j.cost; }
  return by;
}
/** How much of a plan today's quota covers after the reserve. @param {Job[]} jobs @param {number} budget */
function fits(jobs, budget) { let units = 0, n = 0; for (const j of jobs) { if (units + j.cost > budget) continue; units += j.cost; n++; } return { n, units }; }

// ------------------------------------------------------------------ the run
/** @type {{ on: boolean, stop: boolean, done: number, failed: number, total: number, startLeft: number, cats: Partial<Record<Cat, number>> }} */
const run = { on: false, stop: false, done: 0, failed: 0, total: 0, startLeft: 0, cats: {} };
export const autoCleanRunning = () => run.on;
export function stopAutoClean() { if (run.on) { run.stop = true; status("stopping after this fix…"); } }
/** @param {string} msg */
function status(msg) { const s = $("#cl-auto-status"); if (s) s.textContent = msg; }
/** Tracks per year playlist, for whether reading it whole is cheaper than one lookup per fix. @param {string} year */
const pagesOf = year => { const n = state.catalog?.years?.[year]?.playlist || audit().years[year]?.tracks || 2000; return Math.ceil(n / 50); };
/** @param {Op} op */
async function doOp(op) {
  const d = /** @type {Dupe} */ (op.d), r = /** @type {Row} */ (op.r);
  switch (op.kind) {
    case "trim": await removeRow(d, r, true, `Auto-clean: remove the extra copy of a song added twice to “${titleFor(r.year)}” (one copy stays)`); return;
    case "remove": await removeRow(d, r, false, `Auto-clean: remove a duplicate copy from “${titleFor(r.year)}” (the best copy of the song stays)`); break;
    case "move": await moveRow(d, r, /** @type {string} */ (op.year)); return;
    case "swap": case "drop": {
      const u = /** @type {Unavailable} */ (op.u);
      await swapTrack(u, op.use || "");
      mark(unavKey(u)); auditDrop(u.playlistId, u.videoId);
      for (const s of state.dupes || []) if (s.entries.some(e => e.playlistId === u.playlistId && e.videoId === u.videoId)) mark(`${s.key}|${u.playlistId}|${u.videoId}|gone`);
      return;
    }
  }
  // a removed copy that was also listed as not playing here is dealt with too
  const u = unavailableRows().find(x => x.playlistId === r.pid && x.videoId === r.videoId);
  if (u) { mark(unavKey(u)); auditDrop(u.playlistId, u.videoId); }
}
/** Spend what is left of today's quota, down to the reserve, on the plan — in one tab at a time: every open tab checks
 * for the evening run, and two runs would spend the quota twice on the same fixes. @param {{ auto?: boolean, live?: boolean }} [how] */
export async function runAutoClean(how = {}) {
  if (run.on) return;
  const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
  if (!locks) return runHere(how);
  await locks.request("id:autoclean", { ifAvailable: true }, async lock => {
    if (!lock) { toast("Auto-clean is already running in another tab", true); return; }
    await runHere(how);
  });
}
/** @param {{ auto?: boolean, live?: boolean }} how */
async function runHere({ auto = false, live = false }) {
  if (run.on) return;
  if (!isOwner()) { toast("Auto-clean edits the Indie Discotheque playlists: sign in as the curator first", true); return; }
  const c = config(); const o = live ? { ...c.opts, audio: false, streamable: false, dead: false, lookup: false } : c.opts;
  const scope = live ? "" : $("#cl-dupe-yr")?.value || "";
  Object.assign(run, { on: true, stop: false, done: 0, failed: 0, total: 0, startLeft: quotaLeft() }); run.cats = {};
  ui();
  /** @type {string} */ let stopped = "";
  try {
    status("reading the reports…");
    if (!live) await loadReports();
    const budget = () => quotaLeft() - c.reserve;
    if (o.lookup) {
      const vids = unlooked(scope); const cost = Math.ceil(vids.length / 50);
      if (vids.length && cost <= budget()) { status(`asking YouTube about ${vids.length.toLocaleString()} copies (${cost} units) so the best copy stays…`); await videoDetails(vids, { why: "Auto-clean: look up every copy (playable here, audio track or video) to choose the one that stays", detail: `${vids.length} videos` }); }
    }
    const songs = live ? state.liveDupes || [] : undefined;
    const jobs = plan(o, scope, songs);
    run.total = jobs.length;
    /** @type {Map<string, number>} */ const perPid = new Map();
    for (const j of jobs) for (const op of j.ops) if (op.pid && op.kind !== "swap" && op.kind !== "drop") perPid.set(op.pid, (perPid.get(op.pid) || 0) + 1);
    let skipped = 0, sinceRender = 0;
    for (const [i, j] of jobs.entries()) {
      if (run.stop) { stopped = "stopped"; break; }
      if (j.cost && j.cost > budget()) { skipped++; if (budget() < READ + WRITE) { stopped = "quota"; break; } continue; }
      status(`${i + 1} of ${jobs.length.toLocaleString()} · ${CAT[j.cat]} · ${j.label}`);
      bar(i / jobs.length);
      try {
        for (const op of j.ops) {
          // many fixes in one playlist: read it whole once (1 unit per 50 tracks) instead of one lookup per fix
          if (op.r && !live && !freshReading(op.pid) && (perPid.get(op.pid) || 0) >= pagesOf(op.r.year) && pagesOf(op.r.year) <= budget()) await readingOf(op.pid, op.r.year);
          await doOp(op);
          if (op.pid) perPid.set(op.pid, (perPid.get(op.pid) || 1) - 1);
        }
        run.done++; run.cats[j.cat] = (run.cats[j.cat] || 0) + 1;
      } catch (e) {
        run.failed++; const msg = /** @type {Error} */ (e).message;
        if (/quota/i.test(msg)) { stopped = "quota"; break; }
        if (/sign-in|sign in|session expired/i.test(msg)) { stopped = "sign-in"; break; }
        if (run.failed >= 10 && run.failed > run.done) { stopped = "errors: " + msg; break; }
      }
      if (++sinceRender >= 25) { sinceRender = 0; live ? renderLive() : renderDupes(false); }
    }
    if (!stopped && skipped) stopped = "quota";
    const left = Math.max(0, jobs.length - run.done - run.failed);
    c.last = { at: Date.now(), done: run.done, failed: run.failed, units: Math.max(0, run.startLeft - quotaLeft()), left, ...(stopped ? { stopped } : {}) };
    persist();
    const what = ORDER.filter(k => run.cats[k]).map(k => `${run.cats[k]} ${CAT[k]}`).join(" · ") || "nothing to do";
    const tail = stopped === "quota" ? ` · ${left.toLocaleString()} left for another day` : stopped === "sign-in" ? " · stopped: sign in again to carry on" : stopped === "stopped" ? ` · stopped, ${left.toLocaleString()} left` : stopped ? ` · stopped (${stopped})` : "";
    status(`${auto ? "Evening run: " : ""}${what}${run.failed ? ` · ${run.failed} failed` : ""} (${c.last.units.toLocaleString()} units)${tail}`);
    toast(`Auto-clean: ${run.done.toLocaleString()} fixed${run.failed ? ` · ${run.failed} failed` : ""}${tail}`, !!run.failed && !run.done);
  } catch (e) {
    status(""); toast("Auto-clean stopped: " + /** @type {Error} */ (e).message, true);
  } finally {
    run.on = false; bar(null);
    live ? renderLive() : renderDupes(false);
    ui();
  }
}
/** @param {number | null} f */
function bar(f) { const b = /** @type {HTMLProgressElement | null} */ ($("#cl-auto-bar")); if (!b) return; b.hidden = f == null; if (f != null) b.value = f; }

// ------------------------------------------------------------------ the evening run
/** The run is due when the chosen local time has passed within the current quota day and today has not run yet.
 * @param {Date} [now] */
export function eveningDue(now = new Date()) {
  const c = config(); if (!c.evening || c.lastDay === ptDay(now)) return false;
  const [h, m] = (c.at || "22:00").split(":").map(Number);
  const t = new Date(now); t.setHours(h || 0, m || 0, 0, 0); if (t > now) t.setDate(t.getDate() - 1);
  return ptDay(t) === ptDay(now);
}
function eveningCheck() {
  // the server's nightly clean-up does this every night with no tab open: the browser's evening run stands down
  if (run.on || !isOwner() || !state.online || !eveningDue() || nightlyLive()) return;
  const c = config();
  if (!tokenValid()) {
    // the sign-in has lapsed and a fresh one needs a tap: ask once a day
    if (c.promptDay === ptDay()) return;
    c.promptDay = ptDay(); persist();
    toast("Evening clean-up is due: tap Start to spend what is left of today's quota", false, { label: "Start", fn: () => { config().lastDay = ptDay(); persist(); runAutoClean({ auto: true }); } });
    return;
  }
  c.lastDay = ptDay(); persist();
  toast("Evening clean-up: spending what is left of today's quota on the Cleanup list", false, { label: "Stop", fn: stopAutoClean });
  const t0 = Date.now();
  runAutoClean({ auto: true }).then(() => {
    // the sign-in lapsed mid-run: not done for the day, so the next check offers it with one tap
    const cc = config(); if (cc.last && cc.last.at >= t0 && cc.last.stopped === "sign-in" && cc.lastDay === ptDay()) { delete cc.lastDay; delete cc.promptDay; persist(); }
  });
}
/** What another tab saved: its marks joined to this tab's (else this tab's next save would write its older list back
 * and fixes already made would be listed again), and its evening run counted, so this tab does not run it twice.
 * @param {StorageEvent} e */
function fromOtherTab(e) {
  if (e.key !== "id:settings" || !e.newValue) return;
  /** @type {any} */ let other; try { other = JSON.parse(e.newValue); } catch { return; }
  const mine = state.settings.dupesDone || []; const have = new Set(mine);
  const add = (Array.isArray(other?.dupesDone) ? other.dupesDone : []).filter(/** @param {string} m */ m => !have.has(m));
  if (add.length) state.settings.dupesDone = capMarks([...mine, ...add]);
  const oc = other?.autoClean; const c = config();
  if (oc?.lastDay && (!c.lastDay || oc.lastDay > c.lastDay)) c.lastDay = oc.lastDay;
  if (oc?.last && (!c.last || oc.last.at > c.last.at)) c.last = oc.last;
  if (add.length && !run.on) renderDupes(false); else estimate();
}
/** When the quota resets, in the viewer's own time. */
function resetLocal() {
  const now = new Date(); const pt = new Date(now.toLocaleString("en-US", { timeZone: "America/Los_Angeles" }));
  const next = new Date(now.getTime() + ((24 * 60 - (pt.getHours() * 60 + pt.getMinutes())) * 60e3));
  return next.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

// ------------------------------------------------------------------ the panel
let estTimer = 0;
/** The estimate under the buttons, redrawn whenever the tab is (debounced: the plan walks every song). */
function estimate() {
  clearTimeout(estTimer);
  estTimer = window.setTimeout(() => {
    const est = $("#cl-auto-est"); if (!est || run.on) return;
    if (!isOwner()) { est.textContent = "Sign in as the curator to clean up automatically."; return; }
    if (state.dupes == null && !state.unavailable) { est.textContent = "Open the list once to load the reports, then the plan is costed here."; return; }
    const c = config(); const scope = $("#cl-dupe-yr")?.value || "";
    const jobs = plan(c.opts, scope); const total = jobs.reduce((n, j) => n + j.cost, 0);
    const budget = Math.max(0, quotaLeft() - c.reserve); const f = fits(jobs, budget);
    const daily = Math.max(1, quotaLimit() - c.reserve);
    const go = /** @type {HTMLButtonElement} */ ($("#cl-auto-go"));
    go.disabled = !jobs.length || (!f.n && jobs.some(j => j.cost > 0));
    go.textContent = jobs.length ? `Use what's left today: ${f.n.toLocaleString()} of ${jobs.length.toLocaleString()} fixes` : "Nothing to fix";
    est.textContent = jobs.length
      ? `${jobs.length.toLocaleString()} fixes${scope ? ` in ${scope}` : ""}, ≈${total.toLocaleString()} units in all · ${quotaLeft().toLocaleString()} left today, ${c.reserve.toLocaleString()} kept back for the Feed → ${f.n.toLocaleString()} fixes now (≈${f.units.toLocaleString()} units)${f.n < jobs.length ? ` · the rest takes about ${Math.max(1, Math.ceil((total - f.units) / daily))} more day${Math.ceil((total - f.units) / daily) === 1 ? "" : "s"} of unused quota` : ""}`
      : `Nothing for these settings${scope ? ` in ${scope}` : ""}: the list is clean, or only needs the fixes that are switched off.`;
    const out = leftOut(c.opts, scope, jobs);
    if (out.length) est.textContent += ` · Not in the plan: ${out.join(" · ")}.`;
    if (nightlyLive()) est.textContent += " · The nightly clean-up on the server does all of this every night by itself; this is for doing it now.";
    const last = c.last; const l = $("#cl-auto-last");
    if (l) l.textContent = last ? `Last run ${new Date(last.at).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" })}: ${last.done.toLocaleString()} fixed${last.failed ? `, ${last.failed} failed` : ""}, ${last.units.toLocaleString()} units` : "";
    if (!$("#cl-auto-plan")?.hidden) preview(jobs, budget);
  }, 60);
}
/** The plan, by kind of fix and song by song (the first 150). @param {Job[]} jobs @param {number} budget */
function preview(jobs, budget) {
  const box = $("#cl-auto-plan"); if (!box) return;
  const by = tally(jobs); let units = 0;
  const today = new Set(); for (const j of jobs) { if (units + j.cost > budget) continue; units += j.cost; today.add(j); }
  /** @param {Op} op */
  const line = op => op.kind === "trim" ? `trim ×${op.r?.copies} in ${op.r?.year}` : op.kind === "remove" ? `remove ${op.r?.year} ${EDITION_NAME[op.r?.edition || ""] || ""}${op.r?.videoType === "MUSIC_VIDEO_TYPE_ATV" ? " audio" : ""}` : op.kind === "move" ? `move ${op.r?.year} → ${op.year}` : op.kind === "swap" ? `swap in ${op.u?.year}` : `remove dead copy in ${op.u?.year}`;
  box.innerHTML = `<ul class="cl-auto-tally">${ORDER.filter(k => by[k]).map(k => `<li><b>${(by[k]?.n || 0).toLocaleString()}</b> ${esc(CAT[k])} <span class="muted">≈${(by[k]?.units || 0).toLocaleString()} units</span></li>`).join("")}</ul>`
    + `<ol class="cl-auto-list">${jobs.slice(0, 150).map(j => `<li class="${today.has(j) ? "" : "later"}"><span class="flag">${esc(j.cat)}</span> ${esc(j.label)} <span class="muted">${esc(j.ops.map(line).join(", "))}${j.cost ? ` · ${j.cost} units` : " · free"}${today.has(j) ? "" : " · another day"}</span></li>`).join("")}</ol>`
    + (jobs.length > 150 ? `<p class="muted">…and ${(jobs.length - 150).toLocaleString()} more.</p>` : "");
}
function ui() {
  const go = /** @type {HTMLButtonElement | null} */ ($("#cl-auto-go")); if (!go) return;
  const stop = $("#cl-auto-stop"); stop.hidden = !run.on; go.hidden = run.on;
  $$("#cl-auto input, #cl-auto select").forEach(el => { /** @type {HTMLInputElement} */ (el).disabled = run.on; });
  const live = /** @type {HTMLButtonElement | null} */ ($("#cl-live-auto")); if (live) live.disabled = run.on;
  if (!run.on) estimate();
}
/** The panel's controls, wired once. */
export function wireAutoClean() {
  const c = config();
  $$("#cl-auto input[data-opt]").forEach(el => {
    const box = /** @type {HTMLInputElement} */ (el); const k = /** @type {keyof Opts} */ (box.dataset.opt);
    box.checked = !!c.opts[k];
    box.addEventListener("change", () => { config().opts[k] = box.checked; persist(); estimate(); });
  });
  const reserve = /** @type {HTMLSelectElement} */ ($("#cl-auto-reserve"));
  reserve.value = String(c.reserve); if (reserve.value !== String(c.reserve)) { reserve.value = "500"; c.reserve = 500; }
  reserve.addEventListener("change", () => { config().reserve = Number(reserve.value) || 0; persist(); estimate(); });
  const evening = /** @type {HTMLInputElement} */ ($("#cl-auto-evening")), at = /** @type {HTMLInputElement} */ ($("#cl-auto-at"));
  evening.checked = !!c.evening; at.value = c.at || "22:00";
  const resetNote = () => { $("#cl-auto-reset").textContent = `The quota resets at ${resetLocal()} your time; the evening run needs the site open in a tab.`; };
  evening.addEventListener("change", () => { const cc = config(); cc.evening = evening.checked; if (evening.checked && eveningDue()) cc.lastDay = ptDay(); persist(); toast(evening.checked ? `Every evening at ${at.value} the Cleanup list gets what is left of the day's quota (from tomorrow)` : "Evening clean-up off"); });
  at.addEventListener("change", () => { config().at = at.value || "22:00"; persist(); });
  $("#cl-auto-go").addEventListener("click", () => {
    const cc = config(); const left = Math.max(0, quotaLeft() - cc.reserve);
    if (!confirm(`Spend up to ${left.toLocaleString()} of the ${quotaLeft().toLocaleString()} YouTube units left today on the Cleanup list${$("#cl-dupe-yr")?.value ? ` (${$("#cl-dupe-yr").value} only)` : ""}, keeping ${cc.reserve.toLocaleString()} back for the Feed?\n\nCopies are removed for good (re-adding is up to you); every request is listed under ⚙ → API activity. Stop any time.`)) return;
    runAutoClean();
  });
  $("#cl-auto-stop").addEventListener("click", stopAutoClean);
  $("#cl-auto-preview").addEventListener("click", () => { const p = $("#cl-auto-plan"); p.hidden = !p.hidden; $("#cl-auto-preview").textContent = p.hidden ? "Preview the plan" : "Hide the plan"; estimate(); });
  $("#cl-live-auto").addEventListener("click", () => {
    if (!confirm(`Clean ${titleFor(state.liveYear || "")} as scanned: one copy of each take stays (the regular version over its radio edit, each remix once, extra copies trimmed). Up to ${Math.max(0, quotaLeft() - config().reserve).toLocaleString()} units.`)) return;
    runAutoClean({ live: true });
  });
  cleanupHooks.onRender = () => { resetNote(); estimate(); };
  window.addEventListener("storage", fromOtherTab);
  window.setInterval(eveningCheck, 60e3);
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") eveningCheck(); });
  window.setTimeout(eveningCheck, 8000);   // after the feed and the sign-in have settled
}
