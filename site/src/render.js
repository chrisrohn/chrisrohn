// @ts-check
/* Cards (list view, paged as you scroll) and the one-card deck (phones).
 * Cards are keyed by id and reused between renders: a thumb, a filter or a keystroke moves the elements that are
 * still visible and builds only the new ones, instead of rebuilding every card on screen. */
import { state, items, catalogItems, byId, decisionFor, badVideo, hiddenBy, persist, PAGE } from "./state.js";
import { $, $$, esc, safeUrl, sameName, canShare, shareTrack, copyText, permalink, buzz, announce } from "./dom.js";
import { isCurator, isSignedIn } from "./auth.js";
import { dateText, dateTitle, yearBadge, fillYearSelect, matchLabel, isMatchReason } from "./years.js";
import { titleFor } from "./youtube.js";
import { visibleItems, searchFor, credit, parseQuery, termText, dropTerm, fillSources, buildTime, waitingForToday, sourceLabel } from "./feed.js";
import { rate, undo, restoreAll } from "./rating.js";
import { play, toggle, refreshNow } from "./player.js";
import { personal, scoreOf, modelScored } from "./rank.js";
import { addYearFinder, discogsSearch } from "./yearfind.js";
import { renderDupes, openCleanup } from "./dupes.js";
import { renderNightly } from "./nightly.js";
import { syncUrl } from "./url.js";
import { openArtist } from "./artist.js";
import { renderConcerts, concertsCount } from "./concerts.js";
import { renderVideos, videosCount, ensureVideoRendered, VIDEOS_TITLE } from "./videos.js";
import { numberTabs } from "./nav.js";
import { arrive, bump } from "./motion.js";

/** @typedef {import("./types").FeedItem} FeedItem */

const isPhone = () => window.matchMedia("(max-width: 760px)").matches;
/** One card at a time: the Feed, the Catalog and the Video tab (the tabs whose cards take a verdict). Phones by default. */
export const deckOn = () => (state.settings.deck == null ? isPhone() : !!state.settings.deck) && (state.view === "feed" || state.view === "catalog" || state.view === "videos");

/** @type {IntersectionObserver | null} */
let more = null;
/** @type {FeedItem[]} */
let lastVis = [];
/** Built cards by view + id; dropped with the feed they were built from. @type {Map<string, HTMLElement>} */
const cards = new Map();
let cardsFor = "";

export function render() {
  const list = $("#list"); const vis = visibleItems(); state.order = vis.map(i => i.id); lastVis = vis;
  const stamp = `${state.feed?.generated_at || ""}|${state.videos?.generated_at || ""}|${isCurator()}`; if (cardsFor !== stamp) { cards.clear(); cardsFor = stamp; }
  const videos = state.view === "videos";
  document.body.classList.toggle("deck-mode", deckOn());
  document.body.classList.toggle("deck-videos", deckOn() && videos);   // the Video tab as a deck: ▼︎ pass / ▶ / ▲︎ add at the foot, no ≠, the tab's own filters behind the button
  $$("#layout-toggle, #vid-layout").forEach(b => { b.textContent = deckOn() ? "list view" : "card view"; });
  deckActionsFor(videos);
  // the Video tab draws its own cards (renderVideos below): into its own list, or into the shared deck
  if (deckOn()) { list.replaceChildren(); if (!videos) renderDeck(vis); }
  else {
    showDeck(false);
    // keep as many cards as were already on screen (a rating re-renders the list and must not jump back to the top)
    const keep = state.rendered; state.rendered = 0;
    if (videos) list.replaceChildren(); else appendCards(Math.max(PAGE, keep));
  }
  // the Concerts and Video tabs: sections of their own; their rows become the queue (state.order) before the player reads it
  const concerts = state.view === "concerts"; $("#concerts").hidden = !concerts; if (concerts) renderConcerts();
  $("#videos").hidden = !videos; if (videos) renderVideos(false);
  refreshNow();
  const cleanup = state.view === "cleanup"; $("#cleanup").hidden = !cleanup; if (cleanup) { renderNightly(); renderDupes(false); }
  // the Video deck's empty state is renderVideos's own (it is also redrawn without render(): a verdict, an undo, the playlist read)
  if (!(videos && deckOn())) { const empty = $("#empty"); empty.hidden = vis.length > 0 || cleanup || concerts || videos; if (!empty.hidden) fillEmpty(empty); }
  // the pills show exactly what each tab would list right now: unrated tracks under the current filters (the
  // shortlist counted in full), the library's recent picks plus everything thumbed up, and this feed's skips
  const hidden = state.shortlistHidden; const full = (/** @type {string} */ v) => { const n = visibleItems(v).length; return v === state.view ? n + hidden : n + state.shortlistHidden; };
  const counts = { feed: full("feed"), picks: visibleItems("picks").length, skipped: isCurator() ? visibleItems("skipped").length : 0, catalog: state.catalog ? full("catalog") : 0,
    cleanup: openCleanup(), concerts: concertsCount(), videos: videosCount() };
  state.shortlistHidden = hidden;
  for (const [k, n] of Object.entries(counts)) {
    const el = $("#count-" + k); if (!el) continue;
    const text = (k === "catalog" && !state.catalog) || n == null ? "…" : String(n);
    if (el.textContent !== text) { const was = el.textContent; el.textContent = text; if (was && was !== "…" && text !== "…" && was !== "0") bump(el); }
    el.classList.toggle("zero", text === "0");
  }
  $(".tab[data-view=feed]").title = `${items().filter(i => !decisionFor(i.id)).length} unrated in the whole feed · ${items().length} total`;
  $$(".tab").forEach(t => { const on = t.dataset.view === state.view; t.classList.toggle("active", on); t.setAttribute("aria-selected", String(on)); t.tabIndex = on ? 0 : -1; });
  $("#filters").classList.toggle("picks", state.view === "picks" || state.view === "skipped");
  $("#filters").classList.toggle("cleanup", cleanup);
  $("#filters").classList.toggle("catalog", state.view === "catalog");
  $("#filters").classList.toggle("concerts", concerts);
  $("#filters").classList.toggle("videos", videos);
  renderChips();
  renderIntro();
  numberTabs();
  syncUrl();
  const name = { feed: "candidates", catalog: "catalog tracks", picks: "picks", skipped: "skipped tracks", cleanup: "cleanup items", concerts: "shows", videos: "videos" }[state.view] || "items";
  announce(cleanup ? `Cleanup: ${counts.cleanup} to review` : videos ? `Videos: ${counts.videos ?? 0} to review` : concerts ? `Concerts: ${counts.concerts ?? 0} shows listed` : `${vis.length}${state.shortlistHidden && (state.view === "feed" || state.view === "catalog") ? ` of ${vis.length + state.shortlistHidden}` : ""} ${name} shown`);
}
/** The active search terms as chips, each with its own ✕, so two tags combine and any one can go. */
function renderChips() {
  const box = $("#chips"); if (!box) return;
  const terms = state.view === "cleanup" || state.view === "videos" ? [] : parseQuery(state.filters.q.trim());   // the concert list searches too
  box.hidden = !terms.length;
  box.replaceChildren(...terms.map(t => {
    const b = document.createElement("button"); b.type = "button"; b.className = "chip qchip" + (t.not ? " not" : "");
    b.innerHTML = `${t.field ? `<span class="muted">${esc(t.field)}:</span>` : ""}${t.not ? "−" : ""}${esc(t.value)} <span class="x" aria-hidden="true">✕</span>`;
    b.title = `remove “${termText(t.field, t.value)}” from the search`; b.setAttribute("aria-label", b.title);
    b.addEventListener("click", () => dropTerm(t));
    return b;
  }), ...(terms.length > 1 ? [(() => { const c = document.createElement("button"); c.type = "button"; c.className = "linkish"; c.textContent = "clear all"; c.addEventListener("click", () => searchFor("", { add: false })); return c; })()] : []));
}
/** A one-time card for a first visit: what this is, how to listen, what signing in adds. Decided from local state
 * alone, so boot() can show it before the feed arrives and the list renders under it instead of pushing it down. */
export function renderIntro() {
  const el = $("#intro"); if (!el) return;
  el.hidden = !!state.settings.introDismissed || isSignedIn() || state.view !== "feed";
}
/** Render up to `count` cards of the current list; a sentinel at the end pulls in the next page. @param {number} count */
function appendCards(count) {
  const list = $("#list"); const tpl = $("#card-tpl");
  const to = Math.min(count, lastVis.length);
  const els = [];
  if (state.view === "skipped" && lastVis.length > 1 && isCurator()) els.push(restoreNote());
  for (let i = 0; i < to; i++) {
    const it = lastVis[i]; const el = cardFor(it, tpl);
    const im = /** @type {HTMLImageElement | null} */ (el.querySelector(".art img")); if (im && i < 8) im.loading = "eager";
    el.classList.toggle("current", state.currentId === it.id);
    el.classList.toggle("playing", state.playingId === it.id && $("#p-toggle").classList.contains("playing"));
    els.push(el);
  }
  state.rendered = to;
  const tail = [];
  if (to < lastVis.length) {
    const s = document.createElement("div"); s.id = "more-sentinel"; s.className = "more-sentinel"; s.textContent = `${lastVis.length - to} more…`; tail.push(s);
    if (!more) more = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) appendCards(state.rendered + PAGE); }, { rootMargin: "600px" });
    more.observe(s);
  } else if ((state.view === "feed" || state.view === "catalog") && state.shortlistHidden) tail.push(showAllNote());
  list.replaceChildren(...els, ...tail);
}
/** The card for one item: built once per view and kept, so a re-render moves it rather than rebuilding it (the
 * Video tab's list draws from the same cache). @param {FeedItem} it @param {HTMLTemplateElement} [tpl] */
export function cardFor(it, tpl = $("#card-tpl")) {
  const key = `${state.view}|${it.id}`;
  let el = cards.get(key); if (!el) { el = card(it, tpl); cards.set(key, el); }
  else if (el.dataset.rv !== String(state.ratedVersion)) applyLearned(el, it);   // a thumb since: the learned bonus and its reasons move
  return el;
}
/** The shortlist's tail: how many more the filters would allow, and a way to see them. */
function showAllNote() {
  const s = document.createElement("div"); s.id = "shortlist-note"; s.className = "more-sentinel shortlist-note";
  s.innerHTML = `shortlist: the ${lastVis.length} most relevant${state.view === "feed" && state.filters.sort === "date" ? ", newest first" : ""} · <button type="button" class="linkish" id="show-all">show all ${lastVis.length + state.shortlistHidden}</button>`;
  $("#show-all", s).addEventListener("click", showAll);
  return s;
}
/** The Skipped tab's head: restore everything listed (or just today's) in one go. */
function restoreNote() {
  const s = document.createElement("div"); s.className = "more-sentinel restore-note";
  const today = Date.now() - 86400e3; const recent = lastVis.filter(i => (state.rated[i.id]?.at || 0) > today);
  s.innerHTML = `${lastVis.length} skipped · <button type="button" class="linkish" id="restore-all">restore all</button>${recent.length && recent.length < lastVis.length ? ` · <button type="button" class="linkish" id="restore-today">restore the last 24 h (${recent.length})</button>` : ""}`;
  $("#restore-all", s).addEventListener("click", () => restoreAll(lastVis.map(i => i.id)));
  const rt = $("#restore-today", s); if (rt) rt.addEventListener("click", () => restoreAll(recent.map(i => i.id)));
  return s;
}
/** The deck or the list, on the tab that is open (the feed's filter strip and the Video tab's own row each carry the button). */
export function toggleLayout() { state.settings.deck = !deckOn(); persist(); render(); }
export function showAll() { state.filters.shortlist = false; $("#shortlist").checked = false; persist(); render(); }
/** Make sure the card for `id` exists in the list (it may sit beyond the rendered page). @param {string} id */
export function ensureRendered(id) {
  if (state.view === "videos") { ensureVideoRendered(id); return; }
  const i = state.order.indexOf(id);
  if (i >= 0 && i >= state.rendered && !deckOn()) appendCards(Math.ceil((i + 1) / PAGE) * PAGE);
}

/** The pinned buttons under the deck read as the tab's verdicts: keep / skip / ≠ on the Feed and the Catalog, add / pass on
 * the Video tab (a video has no wrong-video flag, so ≠ steps aside there — see .deck-videos in style.css). @param {boolean} videos */
function deckActionsFor(videos) {
  const up = $("#deck-up"), dn = $("#deck-down"); if (!up || !dn) return;
  if (up.dataset.videos === String(videos)) return;
  up.dataset.videos = dn.dataset.videos = String(videos);
  up.innerHTML = `<span aria-hidden="true">&#x25B2;&#xFE0E;</span> ${videos ? "add" : "keep"}`; up.title = videos ? `add this video to ${VIDEOS_TITLE} (u)` : "thumbs up"; up.setAttribute("aria-label", videos ? "add this video to the music-video playlist" : "keep this track");
  dn.innerHTML = `<span aria-hidden="true">&#x25BC;&#xFE0E;</span> ${videos ? "pass" : "skip"}`; dn.title = videos ? `pass: not for ${VIDEOS_TITLE} (d · free, remembered)` : "thumbs down"; dn.setAttribute("aria-label", videos ? "pass on this video" : "skip this track");
}

/** The deck's own parts come and go; the player inside it stays (an iframe moved in the DOM would reload and stop
 * the music), so the section itself is never hidden, only emptied of layout (.off). @param {boolean} on */
function showDeck(on) { $("#deck").classList.toggle("off", !on); $$("#deck-top, #deck-card, #deck-actions").forEach(el => { el.hidden = !on; }); }

let lastDeckId = "";
/** @param {FeedItem[]} vis */
export function renderDeck(vis) {
  const host = $("#deck-card");
  if (!vis.length) { showDeck(false); host.replaceChildren(); return; }
  showDeck(true);
  state.deckIndex = Math.max(0, Math.min(state.deckIndex, vis.length - 1));
  const it = vis[state.deckIndex];
  const dc = $("#deck-count"); dc.replaceChildren(`${state.deckIndex + 1} / ${vis.length}`);
  if (state.shortlistHidden && (state.view === "feed" || state.view === "catalog")) { const b = document.createElement("button"); b.type = "button"; b.className = "linkish"; b.textContent = `+${state.shortlistHidden}`; b.title = `shortlist: the ${vis.length} most relevant — show all ${vis.length + state.shortlistHidden}`; b.addEventListener("click", showAll); dc.append(" ", b); }
  $("#deck-prev").disabled = state.deckIndex === 0;
  const el = $("#deck-tpl").content.firstElementChild.cloneNode(true);
  el.dataset.id = it.id;
  el.setAttribute("aria-label", credit(it));
  const yt = /** @type {Partial<import("./types").YouTubeMatch>} */ (it.youtube || {});
  const img = $("img", el); if (it.artwork || yt.thumbnail) { img.src = it.artwork || yt.thumbnail; dropIfDead(img); } else img.remove();
  if (!yt.videoId) $(".dplay", el).remove();
  if (badVideo(yt.videoId)) el.classList.add("noembed");
  const da = $(".dartist", el); da.textContent = it.artist; da.title = `everything by ${it.artist}`;
  da.addEventListener("click", (/** @type {Event} */ e) => { e.stopPropagation(); openArtist(it.artist); });
  $(".dtitle", el).textContent = it.display_title || it.title;
  $(".release", el).textContent = [it.release_type, it.release && !sameName(it.release, it.title) ? it.release : null].filter(Boolean).join(" · ");
  $(".date", el).textContent = dateText(it); $(".date", el).title = dateTitle(it);
  const yb = $(".yearbadge", el);
  if (it._video) {   // the playlist years the song is filed in (a kept song: the year it was kept into), as on its list card
    const years = (it._video.years && it._video.years.length ? it._video.years : [it._video.year]).filter(Boolean);
    if (years.length) { yb.textContent = years.join(", "); yb.title = `in ${years.map(y => titleFor(y)).join(", ")}`; } else yb.remove();
  } else { const badge = yearBadge(it); yb.classList.add(badge.conf); yb.title = badge.title; yb.textContent = badge.text; }
  const why = [matchLabel(it)].filter(Boolean);
  for (const r of it.reasons || []) if (!isMatchReason(r)) why.push(r);
  if (!it._video) why.push(...personal(it).why);   // nothing is learned from a video
  $(".dwhy", el).textContent = why.join(" · ");
  $(".dtags", el).replaceChildren(...(it.tags || []).slice(0, 4).map(tagButton));
  $(".dsources", el).innerHTML = (it.sources || []).map(s => `<span class="src ${esc(s.split(":")[0])}">${esc(sourceLabel(s))}</span>`).join("");
  const links = [];
  if (yt.videoId) links.push(`<a href="https://music.youtube.com/watch?v=${esc(yt.videoId)}" target="_blank" rel="noopener">${it._video ? "video on YouTube Music" : "YouTube Music"}</a>`);
  for (const [k, u] of Object.entries(it.links || {})) if (safeUrl(u)) links.push(`<a href="${esc(safeUrl(u))}" target="_blank" rel="noopener">${esc(k)}</a>`);
  if (it.year == null && !it._pick && !it._video) links.push(`<a href="${esc(discogsSearch(it))}" target="_blank" rel="noopener">discogs</a>`);
  $(".dlinks", el).innerHTML = links.join("");
  if (it.year == null && !it._pick && !it._video && isCurator()) addYearFinder(el, it);
  if (!it._pick && !it._video) addPermalink($(".dlinks", el), it);
  addShare($(".dlinks", el), it);
  // a video goes to the one music-video playlist: no year to choose (deckYear() then reads nothing, and rate() hands the verdict to videos.js)
  if (it._video) $(".year", el).remove(); else fillYearSelect($(".year", el), it);
  $(".dart", el).addEventListener("click", () => { if (yt.videoId) { if (state.playingId === it.id && state.playerReady) toggle(); else play(it.id); } });
  attachSwipe(el, it, 110);
  if (state.playingId === it.id) el.classList.add("current");
  host.replaceChildren(el);
  if (lastDeckId && lastDeckId !== it.id) arrive(el);   // a new card on the deck settles in; a redraw of the same one does not
  lastDeckId = it.id;
  $("#deck-play").classList.toggle("playing", state.playingId === it.id && state.playerReady && state.player.getPlayerState && state.player.getPlayerState() === 1);
  $("#deck-play").disabled = !yt.videoId;
}
export const deckItem = () => { const id = $("#deck-card .dcard")?.dataset.id; return id ? byId(id) : null; };
export function deckYear() { const s = $("#deck-card .year"); return s && s.value ? +s.value : undefined; }

/** A tag chip that adds itself to the search when pressed (so two tags combine). @param {string} t */
function tagButton(t) { const b = document.createElement("button"); b.type = "button"; b.className = "tag"; b.textContent = t; b.title = `add “${t}” to the search`; b.addEventListener("click", e => { e.stopPropagation(); searchFor(termText("tag", t)); }); return b; }

/** @param {FeedItem} it @param {HTMLTemplateElement} tpl @returns {HTMLElement} */
function card(it, tpl) {
  const el = /** @type {HTMLElement} */ (/** @type {HTMLElement} */ (tpl.content.firstElementChild).cloneNode(true));
  el.dataset.id = it.id;
  el.setAttribute("aria-label", credit(it));
  const yt = /** @type {Partial<import("./types").YouTubeMatch>} */ (it.youtube || {});
  const art = $(".art", el); const img = $("img", art);
  if (it.artwork || yt.thumbnail) { img.src = it.artwork || yt.thumbnail; dropIfDead(img); } else img.remove();
  if (!yt.videoId) art.classList.add("unplayable");
  if (badVideo(yt.videoId)) { el.classList.add("noembed"); art.title = "YouTube would not embed this video here recently — open it in YouTube Music"; }
  if (it.first_seen && it.first_seen === state.feed?.generated_at?.slice(0, 10) && !it._pick) el.classList.add("new");
  const artist = $(".artist", el); artist.textContent = it.artist; artist.title = `everything by ${it.artist} (the artist sheet)`;
  artist.addEventListener("click", (/** @type {Event} */ e) => { e.stopPropagation(); openArtist(it.artist); });
  const m = $(".match", el);
  if (it.match_kind) { m.textContent = matchLabel(it); m.classList.add(it.match_kind); m.title = `why: open ${it.matched_artist && it.matched_artist !== it.artist ? it.matched_artist : it.artist}`; m.addEventListener("click", (/** @type {Event} */ e) => { e.stopPropagation(); openArtist(it.match_kind === "similar" ? it.artist : (it.matched_artist || it.artist)); }); } else m.remove();
  $(".title", el).textContent = it.display_title || it.title;
  $(".release", el).textContent = [it.release_type, it.release && !sameName(it.release, it.title) ? it.release : null].filter(Boolean).join(" · ");
  $(".date", el).textContent = dateText(it); $(".date", el).title = dateTitle(it);
  const yb = $(".yearbadge", el);
  if (it._pick) yb.remove();
  else if (it._video) {   // the playlist years the song is filed in (a kept song: the year it was kept into)
    const years = (it._video.years && it._video.years.length ? it._video.years : [it._video.year]).filter(Boolean);
    if (years.length) { yb.textContent = years.join(", "); yb.title = `in ${years.map(y => titleFor(y)).join(", ")}`; } else yb.remove();
  }
  else { const badge = yearBadge(it); yb.classList.add(badge.conf); yb.title = badge.title; yb.textContent = badge.text; }
  applyLearned(el, it);
  $(".tags", el).replaceChildren(...(it.tags || []).slice(0, 6).map(tagButton));
  $(".sources", el).innerHTML = (it.sources || []).map(s => `<span class="src ${esc(s.split(":")[0])}" title="${esc(sourceLabel(s))}">${esc(sourceLabel(s))}</span>`).join("");
  const links = [];
  if (yt.videoId) links.push(`<a href="https://music.youtube.com/watch?v=${esc(yt.videoId)}" target="_blank" rel="noopener">${it._video ? "video on YouTube Music" : "YouTube Music"}</a>`);
  if (yt.playlistId) links.push(`<a href="https://music.youtube.com/playlist?list=${esc(yt.playlistId)}" target="_blank" rel="noopener">full release</a>`);
  if (!yt.videoId) links.push(`<a href="https://music.youtube.com/search?q=${encodeURIComponent(it.artist + " " + it.title)}" target="_blank" rel="noopener">search YouTube Music</a>`);
  for (const [k, u] of Object.entries(it.links || {})) if (safeUrl(u)) links.push(`<a href="${esc(safeUrl(u))}" target="_blank" rel="noopener">${esc(k)}</a>`);
  links.push(`<a href="https://www.last.fm/music/${encodeURIComponent(it.artist)}" target="_blank" rel="noopener">last.fm</a>`);
  if (it.year == null && !it._pick && !it._video) links.push(`<a href="${esc(discogsSearch(it))}" target="_blank" rel="noopener">discogs</a>`);
  $(".links", el).innerHTML = links.join("");
  if (it.year == null && !it._pick && !it._skipped && !it._video && isCurator()) addYearFinder(el, it);
  if (!it._pick && !it._video) addPermalink($(".links", el), it);
  addShare($(".links", el), it);
  const ysel = $(".year", el);
  if (it._video) {
    // a video: no year to choose (it goes to the one music-video playlist) and no wrong-video flag; ▲︎ adds, ▼︎ passes
    ysel.remove(); $(".btn.wrong", el).remove();
    const up = $(".btn.up", el), dn = $(".btn.down", el);
    up.title = `add this video to ${VIDEOS_TITLE} (u)`; up.setAttribute("aria-label", "add this video to the music-video playlist");
    dn.title = `pass: not for ${VIDEOS_TITLE} (d · free, remembered)`; dn.setAttribute("aria-label", "pass on this video");
    up.addEventListener("click", (/** @type {Event} */ e) => { e.stopPropagation(); rate(it.id, "up"); });
    dn.addEventListener("click", (/** @type {Event} */ e) => { e.stopPropagation(); rate(it.id, "down"); });
  }
  else if (it._pick) { ysel.remove(); $(".thumbs", el).remove(); const st = document.createElement("div"); st.className = "status"; st.textContent = it._year ? `in ${titleFor(it._year)}` : ""; $(".side", el).appendChild(st); }
  else if (it._skipped) {
    ysel.remove(); $(".thumbs", el).remove();
    const r = decisionFor(it.id); const wrong = r?.decision === "wrong"; const ago = r?.at ? `${Math.max(0, Math.round((Date.now() - r.at) / 86400e3))} d ago` : "";
    const st = document.createElement("div"); st.className = "status" + (wrong ? " wrong" : "");
    st.textContent = wrong ? `≠ wrong video${ago ? ` · ${ago}` : ""}` : r?.at ? `skipped ${ago}${r.local ? "" : " · on YouTube"}` : "skipped";
    if (wrong) st.title = "The YouTube match played something else. The card stays out until the daily build pairs the track with another upload (the ratings file tells it which one was wrong), or until you restore it.";
    const b = document.createElement("button"); b.type = "button"; b.className = "btn restore"; b.textContent = "restore"; b.title = r?.playlistItemId ? "Take it out of the Skipped playlist (50 quota units) and back into the feed" : "Back into the feed";
    b.addEventListener("click", e => { e.stopPropagation(); undo(it.id); });
    $(".side", el).append(st, b);
  } else {
    fillYearSelect(ysel, it);
    $(".btn.up", el).addEventListener("click", (/** @type {Event} */ e) => { e.stopPropagation(); rate(it.id, "up", +ysel.value || undefined); });
    $(".btn.down", el).addEventListener("click", (/** @type {Event} */ e) => { e.stopPropagation(); rate(it.id, "down", +ysel.value || undefined); });
    const wb = $(".btn.wrong", el); if (!yt.videoId) wb.remove(); else wb.addEventListener("click", (/** @type {Event} */ e) => { e.stopPropagation(); rate(it.id, "wrong"); });
  }
  art.addEventListener("click", () => { if (yt.videoId) play(it.id); });
  el.addEventListener("dblclick", () => { if (yt.videoId) play(it.id); });
  if (!it._pick && !it._skipped) attachSwipe(el, it);
  el.addEventListener("focus", () => { state.currentId = it.id; $$(".card.current").forEach(c => c.classList.remove("current")); el.classList.add("current"); });
  return el;
}
/** The parts of a card that this account's ratings change: the score and the "you keep …" reasons. @param {HTMLElement} el @param {FeedItem} it */
function applyLearned(el, it) {
  const p = it._pick || it._video ? { adj: 0, why: [] } : personal(it);   // nothing is learned from a pick or a video
  const why = (it.reasons || []).filter(r => !isMatchReason(r)); why.push(...p.why);
  $(".reasons", el).textContent = why.join(" · ");
  const sc = $(".score", el);
  if (it.p != null && !it._pick && !it._video) {   // the keep model's own words: a chance, not a score
    const pct = Math.max(1, Math.round(100 * /** @type {number} */ (it.p)));
    sc.textContent = `${pct}%`; sc.dataset.p = String(pct); sc.style.setProperty("--p", String(pct));
    sc.title = `about ${pct} in 100 cards like this one get kept (the build's keep model, fitted on every card you have rated)${it.long_shot ? " · a long shot: under today's bar, shown to keep the model honest" : ""}${modelScored(it) ? "" : " · an act new to the station: placed by the newcomer lane, not by this chance"}${Math.abs(p.adj) >= 0.5 ? ` · your latest thumbs move it ${p.adj > 0 ? "up" : "down"} the list` : ""}`;
  } else {
    sc.textContent = it.score ? scoreOf(it).toFixed(1) : ""; delete sc.dataset.p;
    sc.title = p.adj ? `build score ${it.score.toFixed(1)} ${p.adj > 0 ? "+" : "−"} ${Math.abs(p.adj).toFixed(1)} learned from your keeps and skips` : "relevance score";
  }
  el.classList.toggle("long-shot", !!it.long_shot);
  el.dataset.rv = String(state.ratedVersion);
}
/** Artwork URLs come from many CDNs and some die: show the plain tile rather than a broken-image glyph. @param {HTMLImageElement} img */
function dropIfDead(img) { img.addEventListener("error", () => img.remove(), { once: true }); }
/** A "share" control at the end of the links, only where the browser has a share sheet. @param {HTMLElement} host @param {FeedItem} it */
function addShare(host, it) {
  if (!canShare()) return;
  const b = document.createElement("button"); b.type = "button"; b.className = "share"; b.textContent = "share"; b.title = "share this track";
  b.addEventListener("click", e => { e.stopPropagation(); shareTrack(it); });
  host.appendChild(b);
}
/** The card's own address on this site (?t=<id>), copied to the clipboard. @param {HTMLElement} host @param {FeedItem} it */
function addPermalink(host, it) {
  const b = document.createElement("button"); b.type = "button"; b.className = "share"; b.textContent = "link"; b.title = "copy a link to this card";
  b.addEventListener("click", e => { e.stopPropagation(); copyText(permalink(it.id)); });
  host.appendChild(b);
}
export { permalink };
/** Swipe right to keep, left to skip: pointer events, so a finger, a pen or a trackpad drag all count (a mouse does
 * not: a drag to select text must not file a track). A short buzz marks the decision on phones. @param {HTMLElement} el @param {FeedItem} it @param {number} [threshold] */
function attachSwipe(el, it, threshold = 90) {
  let x0 = 0, y0 = 0, dx = 0, active = false, id = -1;
  const reset = () => { active = false; id = -1; el.style.transform = ""; el.classList.remove("swipe-up", "swipe-down", "swiping"); };
  el.addEventListener("pointerdown", e => {
    if (!isCurator() || e.pointerType === "mouse" || !e.isPrimary) return;
    x0 = e.clientX; y0 = e.clientY; dx = 0; active = true; id = e.pointerId; el.classList.add("swiping");
  });
  el.addEventListener("pointermove", e => {
    if (!active || e.pointerId !== id) return; dx = e.clientX - x0;
    if (Math.abs(e.clientY - y0) > 40 && Math.abs(dx) < 30) { reset(); return; }   // a scroll, not a swipe
    if (Math.abs(dx) > 12 && !el.hasPointerCapture(id)) { try { el.setPointerCapture(id); } catch { /* ignore */ } }
    el.style.transform = `translateX(${dx}px) rotate(${dx / 40}deg)`;
    el.classList.toggle("swipe-up", dx > 60); el.classList.toggle("swipe-down", dx < -60);
  });
  const end = (/** @type {PointerEvent} */ e) => {
    if (!active || e.pointerId !== id) return; active = false; el.classList.remove("swiping");
    const ysel = $(".year", el); const year = ysel && ysel.value ? +ysel.value : undefined;
    if (dx > threshold) { buzz(); rate(it.id, "up", year); } else if (dx < -threshold) { buzz(); rate(it.id, "down", year); }
    reset();
  };
  el.addEventListener("pointerup", end); el.addEventListener("pointercancel", end);
}
/** @param {string} id */
export function focusCard(id) { ensureRendered(id); const el = $(`.card[data-id="${CSS.escape(id)}"]`); if (el) { el.focus({ preventScroll: false }); el.scrollIntoView({ block: "center", behavior: "smooth" }); } }

/** An empty list is a question ("why is there nothing here?"), and the answer is never the same twice: the day's
 * build has not landed, or it has and every card in it is rated, or the filters are hiding a feed that is full.
 * Each one gets its own words and the button that resolves it, rather than one line about filters. @param {HTMLElement} box */
function fillEmpty(box) {
  box.replaceChildren();
  /** @param {string} label @param {() => void} onClick */
  const act = (label, onClick) => { const b = document.createElement("button"); b.type = "button"; b.className = "btn ghost small"; b.textContent = label; b.addEventListener("click", onClick); return b; };
  /** @param {string} text @param {...(HTMLElement | string)} rest */
  const say = (text, ...rest) => { const p = document.createElement("p"); p.className = "empty-say"; p.textContent = text; box.append(p); if (rest.length) { const row = document.createElement("div"); row.className = "empty-acts"; row.append(...rest); box.append(row); } };
  const goTab = (/** @type {string} */ v) => { const t = /** @type {HTMLElement | null} */ ($(`.tab[data-view=${v}]`)); if (t) t.click(); };
  const clearFilters = () => act("clear the filters", () => {
    Object.assign(state.filters, { q: "", sourcesOff: [], blogsOff: [], onlyNew: false, onlyKnown: false, onlyRecent: false, shortlist: false });
    /** @type {Array<["q" | "onlyNew" | "onlyKnown" | "onlyRecent" | "shortlist", string]>} */
    const pairs = [["q", "#q"], ["onlyNew", "#only-new"], ["onlyKnown", "#only-known"], ["onlyRecent", "#only-recent"], ["shortlist", "#shortlist"]];
    for (const [k, sel] of pairs) {
      const el = /** @type {HTMLInputElement | null} */ ($(sel)); if (!el) continue;
      if (el.type === "checkbox") el.checked = !!state.filters[k]; else el.value = "";
    }
    persist(); fillSources(); render();
  });

  if (state.view === "catalog") {
    const note = { idle: "Opening the catalog…", loading: "Loading the catalog…", missing: "No catalog yet — it appears after the next daily build, then grows for a couple of weeks as the lookups work through your Last.fm history.", failed: "Could not load the catalog.", ready: "" }[state.catalogState];
    if (note) { say(note); if (state.catalogState === "failed") box.append(" ", act("Retry", () => import("./feed.js").then(m => m.loadCatalog(true)))); return; }
    const total = catalogItems().filter(i => !hiddenBy(i)).length;
    return total ? say(`${total} catalog candidates, none of them matching these filters.`, clearFilters()) : say("Every catalog candidate has been rated. The next daily build tops it up.");
  }
  if (state.view === "skipped") return say("Nothing skipped from this feed.");
  if (state.view === "picks") return say("No picks yet — a ▲︎ Keep puts a track here and in the year's playlist.");

  // the feed
  const all = items();
  const unrated = all.filter(i => !hiddenBy(i));
  const built = buildTime();
  const late = waitingForToday();
  if (!all.length) return say(late ? "The feed is empty and today's build has not landed yet." : "This build produced no cards at all — worth a look at the Discover workflow.");
  if (!isCurator()) return say("Nothing matches these filters.", clearFilters());
  if (!unrated.length) {
    say(late
      ? `You have rated all ${all.length} cards of ${built ? built.toLocaleDateString() : "the last"} build, and today's has not landed yet. It is retried every hour until it lands and appears here on its own.`
      : `That is the whole day: all ${all.length} cards of this build are rated. The next one lands in the morning.`,
      act(`the catalog${state.catalog ? ` · ${catalogItems().filter(i => !hiddenBy(i)).length}` : ""}`, () => goTab("catalog")),
      act("what you skipped", () => goTab("skipped")));
    return;
  }
  const why = [];
  if (state.filters.q) why.push("the search");
  if (state.filters.onlyRecent) why.push("“last 12 months only”");
  if (state.filters.onlyNew) why.push("“new today”");
  if (state.filters.onlyKnown) why.push("“known artists”");
  if ((state.filters.sourcesOff || []).length) why.push("the source chips");
  say(`${unrated.length} unrated ${unrated.length === 1 ? "card is" : "cards are"} in this build, all of them hidden${why.length ? " by " + why.join(", ") : " by these filters"}.`, clearFilters());
}
