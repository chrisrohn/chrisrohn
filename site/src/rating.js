// @ts-check
/* Keep / skip / wrong video / Undo. Optimistic: the card disappears at once; YouTube, the Drive mirror and the ratings
 * file follow. Offline, a keep is queued and filed the moment the network is back.
 * "Wrong video" (≠) is the third verdict: the card's YouTube match plays something other than the title it shows. It
 * judges the pairing, not the song — free, never filed on YouTube, kept out of the keep rates — and tells the build to
 * resolve the track again without that upload. */
import { state, persist, byId, skipsInYouTube, quotaLeft } from "./state.js";
import { $, toast } from "./dom.js";
import { isCurator, ensureToken, needSignIn } from "./auth.js";
import { yearGuess, yearOf } from "./years.js";
import { checkYear } from "./yearcheck.js";
import { schedulePush } from "./sync.js";
import { titleFor, skippedTitle, playlistFor, skippedPlaylist, addToPlaylist, removePlaylistItem, playlistItemsFor, knownYear } from "./youtube.js";
import { render, deckOn, deckItem, focusCard } from "./render.js";
import { play, stopPlayer, playerActive, autoplayOn } from "./player.js";
import { credit } from "./feed.js";
import { rateVideo, undoVideo, videoMark, VIDEO_ID } from "./videos.js";
import { flyOut, arrive } from "./motion.js";

const UP = "▲︎", DN = "▼︎", NE = "≠";   // the same glyphs as the buttons

/** Move on from a card that just left the list (a feed card rated, a video decided): focus (and, if it was playing,
 * play) the next one. @param {string} id @param {number} idx @param {boolean} wasPlaying */
export function moveOn(id, idx, wasPlaying) {
  if (deckOn()) { const nxt = deckItem(); if (nxt && wasPlaying && autoplayOn() && nxt.youtube?.videoId) play(nxt.id); else if (wasPlaying && !nxt) stopPlayer(); }
  else if (state.view === "feed" || state.view === "catalog" || state.view === "videos") { const next = state.order[idx] || state.order[idx - 1]; if (next) { focusCard(next); if (wasPlaying && autoplayOn() && byId(next)?.youtube?.videoId) play(next); } else if (wasPlaying) stopPlayer(); }
}

/** @typedef {"up" | "down" | "wrong"} Decision */
/** @param {string} id @param {Decision} decision @param {number | undefined} [year] */
export async function rate(id, decision, year) {
  if (!isCurator()) return;
  if (state.busy.has(id)) return;
  const it = byId(id); if (!it) return;
  if (it._video) { rateVideo(it, decision); return; }   // a Video tab card: ▲︎ files into the music-video playlist, ▼︎ passes (videos.js)
  if (it._concert) { toast(`${credit(it)} is a concert row's most popular song — it can be kept from the Feed or the Catalog when it turns up there`, true); return; }
  const vid = it.youtube && it.youtube.videoId;
  if (!vid) { toast(decision === "wrong" ? "This card has no YouTube match to be wrong" : "No YouTube match for this one — open it via the search link instead", true); return; }
  if (decision === "up" && !year && yearGuess(it) == null) {
    // nothing says when this came out — never guess "this year" on your behalf
    const sel = $(`.card[data-id="${CSS.escape(id)}"] .year, .dcard[data-id="${CSS.escape(id)}"] .year`);
    if (sel) { sel.focus(); sel.classList.add("attention"); setTimeout(() => sel.classList.remove("attention"), 1500); }
    toast(`Release year unknown for ${credit(it)} — pick the year playlist first (the YouTube Music link may show it)`, true);
    return;
  }
  year = year || yearOf(it);
  if (decision === "up" && !it._pick) {
    // nothing is filed on a year no one has checked, nor under a year after the song was out (yearcheck.js)
    const checked = await checkYear(it, +year);
    if (checked == null) return;
    year = checked;
  }
  const needsYouTube = decision === "up" || (decision === "down" && skipsInYouTube());
  const wasPlaying = state.playingId === id && playerActive(); const idx = state.order.indexOf(id);
  // the card's sources, tags and how the profile knew the act travel with the rating: the personal ranking learns from them
  const base = { decision, year, videoId: vid, artist: it.artist, title: it.display_title || it.title, sources: it.sources || [], tags: it.tags || [], match_kind: it.match_kind || null, affinity: it.affinity ?? null, at: Date.now() };
  if (needsYouTube && !state.online) {
    // no network: remember the decision, hide the card, file it when the connection is back (see replayQueued)
    state.rated[id] = { ...base, queued: true, pending: true }; state.lastRated = id; persist(); flyOut(id, decision); render(); moveOn(id, idx, wasPlaying);
    toast(`${decision === "up" ? UP : DN} ${credit(it)} — queued, files when you are back online`, false, { label: "Undo", fn: () => undo(id) });
    return;
  }
  if (needsYouTube) { if (!(await ensureToken())) { needSignIn("Could not refresh your Google sign-in"); return; } }
  state.busy.add(id);
  // optimistic: hide it now, move focus to the next card
  // the card's sources and tags travel with the rating: the personal ranking and the stats learn from them later
  state.rated[id] = { ...base, pending: true }; state.lastRated = id;
  persist();
  flyOut(id, decision);   // the card leaves the way the verdict went, drawn over the list that has already moved on
  render();
  moveOn(id, idx, wasPlaying);
  if (!needsYouTube) {
    // free: no YouTube quota. Synced across your devices through the Drive app-data file (and the ratings file).
    state.rated[id] = { ...state.rated[id], pending: false, local: true }; persist(); state.busy.delete(id); schedulePush();
    toast(decision === "wrong" ? `${NE} ${credit(it)} — wrong video, hidden until the build finds another upload` : `${DN} ${credit(it)}`, false, { label: "Undo", fn: () => undo(id) });
    return;
  }
  try {
    const pid = decision === "up" ? await playlistFor(String(year)) : await skippedPlaylist();
    if (decision === "up") {
      // never file the same video twice. This year's playlist was read a moment ago (refreshRecent), so the 1-unit
      // probe is only spent when that reading is stale or the target is another year
      const fresh = pid === (knownYear(year) || state.playlists[String(year)]) && String(year) === String(new Date().getFullYear()) && Date.now() - state.recentAt < 30 * 60e3;
      const present = fresh ? (state.recentVideos.has(vid) ? ["known"] : []) : await playlistItemsFor(pid, vid, { why: `Keep: verify “${titleFor(year)}” does not already hold this video before adding it`, detail: credit(it) });
      if (present.length) {
        state.rated[id] = { ...state.rated[id], pending: false, duplicate: true, playlistId: pid };
        persist(); schedulePush(); state.busy.delete(id);
        toast(`Already in ${titleFor(year)} — ${credit(it)} was not added again`, false, { label: "Undo", fn: () => undo(id) });
        return;
      }
    }
    const itemId = await addToPlaylist(pid, vid, { why: decision === "up" ? `Keep: add the approved track to “${titleFor(year)}”` : `Skip: file the track into the unlisted “${skippedTitle()}” playlist`, detail: credit(it) });
    state.rated[id] = { ...state.rated[id], playlistItemId: itemId, playlistId: pid, pending: false };
    if (decision === "up") state.recentVideos.add(vid);
    persist(); schedulePush();
    const left = Math.floor(quotaLeft() / 50);
    // a kept song whose card knows its video: the video is now on the Video tab, waiting for its own verdict
    const video = decision === "up" && it.youtube && it.youtube.video ? " · its video is on the Video tab" : "";
    toast((decision === "up" ? `${UP} ${credit(it)} → ${titleFor(year)}` : `${DN} ${credit(it)} → ${skippedTitle()}`) + (left < 40 ? ` · ${left} saves left today` : "") + video, false, { label: "Undo", fn: () => undo(id) });
  } catch (e) {
    delete state.rated[id]; persist(); render();
    const msg = /** @type {Error} */ (e).message;
    if (/sign-in needs a refresh/i.test(msg)) needSignIn(`Could not file ${credit(it)}`); else toast(`Could not file ${credit(it)}: ${msg}`, true);
  } finally { state.busy.delete(id); }
}
/** @param {string} id */
export async function undo(id) {
  const r = state.rated[id]; if (!r || r.decision === "undone") return;
  try {
    if (r.playlistItemId) await removePlaylistItem(r.playlistItemId, { why: `Undo: remove the track the curator just took back from “${r.decision === "up" ? titleFor(r.year || "") : skippedTitle()}”`, detail: `${r.artist || ""} - ${r.title || ""}` });
    state.rated[id] = { decision: "undone", at: Date.now() };   // a tombstone: other devices un-hide it too
    if (state.lastRated === id) state.lastRated = null;
    persist(); render(); schedulePush(); toast("Undone");
  } catch (e) { toast("Undo failed: " + /** @type {Error} */ (e).message, true); }
}
/** The z key: take back the last thumb. */
export function undoLast() {
  const id = state.lastRated;
  // back to the card that came back: the deck turns to it, the list scrolls to it
  const backTo = () => { if (!id) return; if (deckOn()) { const i = state.order.indexOf(id); if (i >= 0) { state.deckIndex = i; render(); } } else focusCard(id); arrive($(`.card[data-id="${CSS.escape(id)}"], .dcard[data-id="${CSS.escape(id)}"]`)); };
  if (id && id.startsWith(VIDEO_ID)) {   // the last verdict was on the Video tab
    const v = id.slice(VIDEO_ID.length); if (!videoMark(v)) { toast("Nothing to undo"); return; }
    undoVideo(v).then(() => { if (state.view === "videos") backTo(); }); return;
  }
  const r = id && state.rated[id];
  if (!id || !r || r.decision === "undone") { toast("Nothing to undo"); return; }
  const it = byId(id);
  undo(id).then(() => { if (it) backTo(); });
}
/** Restore a batch of skips and wrong-video flags (the Skipped tab's "restore all"). Local ones are free; skips filed on YouTube cost a removal each. @param {string[]} ids */
export async function restoreAll(ids) {
  const filed = ids.filter(id => state.rated[id]?.playlistItemId).length;
  if (!ids.length) return;
  if (!confirm(`Restore ${ids.length} skipped track${ids.length === 1 ? "" : "s"} to the feed?${filed ? ` ${filed} of them sit in the Skipped playlist on YouTube: ${filed * 50} quota units to take them out.` : ""}`)) return;
  let n = 0;
  for (const id of ids) { const r = state.rated[id]; if (!r || (r.decision !== "down" && r.decision !== "wrong")) continue; try { if (r.playlistItemId) await removePlaylistItem(r.playlistItemId, { why: `Restore: remove the track from the “${skippedTitle()}” playlist so it returns to the feed`, detail: `${r.artist || ""} - ${r.title || ""}` }); state.rated[id] = { decision: "undone", at: Date.now() }; n++; } catch (e) { toast("Could not restore one: " + /** @type {Error} */ (e).message, true); break; } }
  persist(); render(); schedulePush(); toast(`Restored ${n}`);
}
/** Back online: file what was decided while offline, oldest first. */
export async function replayQueued() {
  const queued = Object.entries(state.rated).filter(([, r]) => r && r.queued && (r.decision === "up" || r.decision === "down")).sort((a, b) => (a[1].at || 0) - (b[1].at || 0));
  if (!queued.length || !isCurator()) return;
  toast(`Back online — filing ${queued.length} queued rating${queued.length === 1 ? "" : "s"}`);
  for (const [id, r] of queued) {
    if (!byId(id)) { state.rated[id] = { ...r, queued: false, pending: false, local: r.decision === "down" }; continue; }   // the track left the feed: keep the decision, nothing to file
    delete state.rated[id];
    await rate(id, /** @type {Decision} */ (r.decision), typeof r.year === "number" ? r.year : undefined);
  }
  persist(); render();
}
