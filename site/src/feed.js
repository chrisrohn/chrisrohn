// @ts-check
/* The feed: loading feed.json, the filter bar, the search grammar, and which items are visible in each view. */
import { state, persist, items, catalogItems, allItems, byId, reindex, hiddenBy, reconcileRated, STALE_AFTER_MS } from "./state.js";
import { $, $$, esc, relTime, range, toast, norm } from "./dom.js";
import { isSignedIn, isOwner, isCurator, tokenValid, emailHash, applyMode, ensureTokenClient, keepAlive } from "./auth.js";
import { pullRatings } from "./sync.js";
import { refreshRecent } from "./youtube.js";
import { render, deckOn, focusCard } from "./render.js";
import { scoreOf, invalidateRank } from "./rank.js";
import { loadVideos, reconcileVideos, videoItems } from "./videos.js";
import { dateKey, fileYear, releasedWithin, yearLabel } from "./years.js";
import { showBuildStatus } from "./buildstatus.js";

/** @typedef {import("./types").FeedItem} FeedItem */

const REFRESH_AFTER_MS = 30 * 60e3;   // an app left open: look for a newer daily build when it comes back to the foreground
const WAITING_POLL_MS = 4 * 60e3;     // …but while the day's build is still missing, look far more often (see watchForToday)
let loadedAt = 0;

// same URL every time: GitHub Pages answers 304 from the ETag when nothing changed, and the service worker keeps one copy
const fetchFeed = () => fetch("data/feed.json", { cache: "no-cache" }).then(r => r.ok ? r.json() : Promise.reject(new Error("feed.json " + r.status)));
/** Every card plays: the build only writes songs with their YouTube Music audio track, and a feed written before that
 * rule (or a stale copy of one) still carries cards with no match, which could neither be played nor filed nor
 * skipped. They are dropped on the way in, whatever file they came from. @param {FeedItem[] | undefined} list */
const playable = list => (list || []).filter(i => i.youtube && i.youtube.videoId);
/** @param {import("./types").Feed} feed */
function absorb(feed) {
  // one card per id whatever the build wrote: a second item with the same id would share the first one's card element
  const seen = new Set(); feed.items = playable(feed.items).filter(i => !seen.has(i.id) && seen.add(i.id));
  state.feed = feed; loadedAt = Date.now();
  hays.clear(); memo.clear(); invalidateRank(); reindex();
  reconcileRated(); reconcileVideos();
  if (isOwner()) {
    for (const [y, pid] of Object.entries((feed.youtube && feed.youtube.playlists) || {})) state.playlists[y] = state.playlists[y] || pid;
    if (feed.youtube && feed.youtube.skipped_playlist_id) state.playlists.__skipped = state.playlists.__skipped || feed.youtube.skipped_playlist_id;
  }
  persist();
  fillYears();
  fillSources();
  renderMeta();
}

/** The feed, with a few retries on a flaky connection before giving up to the Retry button. */
async function fetchFeedPatiently() {
  const waits = [2000, 6000, 15000];
  for (let i = 0; ; i++) {
    try { return await fetchFeed(); }
    catch (e) {
      if (i >= waits.length || (/** @type {Error} */ (e).message || "").endsWith(" 404")) throw e;
      $("#meta").textContent = `loading feed… (retrying, ${i + 1}/${waits.length})`;
      await new Promise(r => setTimeout(r, waits[i]));
    }
  }
}
export async function load() {
  const feed = await fetchFeedPatiently();
  if (isSignedIn() && state.auth && !state.auth.hash) state.auth.hash = await emailHash(state.auth.email);   // accounts remembered before hashes existed
  absorb(feed);
  state.ready = true; $("#settings-btn").disabled = false;
  applyMode();
  render();
  openPermalink();
  if (isCurator() || state.view === "catalog") loadCatalog().catch(() => {});
  if (isCurator() || state.view === "videos") loadVideos().catch(() => {});   // the Video tab's pill counts from the start
  if (isCurator() && tokenValid()) pullRatings().then(() => refreshRecent()).catch(() => {});
  if (isSignedIn()) ensureTokenClient().catch(() => {});
  // after the tap or key has done its work, never on pointerdown: the silent refresh opens a Google popup, and a
  // popup opened mid-click swallows the click (the tab you tapped would not open). A timeout after the event still
  // sits inside the browser's user-activation window, so the popup is allowed.
  const later = () => setTimeout(keepAlive, 0);
  document.addEventListener("click", later, { capture: true, passive: true });
  document.addEventListener("keyup", later, { capture: true, passive: true });
}
/** A newer build than the one on screen? Swap it in without losing the place in the deck. Resolves true if it changed. */
export async function refreshFeed(force = false) {
  if (!state.ready || (!force && Date.now() - loadedAt < REFRESH_AFTER_MS)) return false;
  loadedAt = Date.now();
  const feed = await fetchFeed();
  if (feed.generated_at === state.feed?.generated_at) return false;
  const keep = deckOnId();
  absorb(feed);
  render();
  if (state.catalogState === "ready") loadCatalog(true).catch(() => {});
  if (state.videosState === "ready") loadVideos(true).catch(() => {});
  if (keep) { const i = state.order.indexOf(keep); if (i >= 0) { state.deckIndex = i; render(); } }
  toast(`Today's feed is in · ${feed.new_today} new`);
  return true;
}
/* The catalog (data/catalog.json): candidates for the earlier years, from your Last.fm history. Loaded the first
 * time the Catalog tab opens (a curator gets it straight away), and again when a newer build lands. */
export async function loadCatalog(force = false) {
  if (state.catalogState === "loading" || (state.catalogState === "ready" && !force)) return;
  state.catalogState = "loading"; render();
  try {
    const r = await fetch("data/catalog.json", { cache: "no-cache" });
    if (r.status === 404) { state.catalogState = "missing"; render(); return; }
    if (!r.ok) throw new Error("catalog.json " + r.status);
    const cat = await r.json();
    if (cat.generated_at !== state.catalog?.generated_at) { cat.items = playable(cat.items); state.catalog = cat; memo.clear(); reindex(); reconcileRated(); }
    state.catalogState = "ready";
  } catch (e) { state.catalogState = "failed"; toast("Could not load the catalog: " + /** @type {Error} */ (e).message, true); }
  fillSources(); fillCatalogYears(); render();
}
/** The year select in the Catalog view: every playlist year with how full it is and how many candidates wait. */
export function fillCatalogYears() {
  const sel = $("#cat-year"); const cat = state.catalog; if (!sel || !cat) return;
  const years = Object.entries(cat.years || {}).sort((a, b) => Number(b[0]) - Number(a[0]));
  const h = cat.history;
  const hist = h ? ` · history: ${h.tracks} tracks${h.walked_back_to ? `, plays read back to ${h.complete ? "the start" : h.walked_back_to}` : ""}` : "";
  sel.innerHTML = `<option value="">all years · ${cat.count} candidates${cat.playable && cat.playable > cat.count ? ` of ${cat.playable}` : ""}${cat.pending ? ` · ${cat.pending} more being dated` : ""}${hist}</option>` + (cat.undated ? `<option value="?">year unknown · ${cat.undated}</option>` : "") +
    years.map(([y, v]) => `<option value="${y}"${v.candidates ? "" : " disabled"}>${yearLabel(y)} · ${v.playlist} in playlist · ${v.candidates} here</option>`).join("");
  sel.value = state.filters.catYear || "";
  if (sel.value !== (state.filters.catYear || "")) { state.filters.catYear = ""; sel.value = ""; }
}
/** ?t=<id> (a share, the RSS feed): put that card on screen — by searching for it if the filters would hide it.
 * Also the share target and ?artist=: a link from another app is looked up in the feed; a name opens the artist sheet. */
function openPermalink() {
  const share = state.shareIn; state.shareIn = null;
  let id = state.focusId; state.focusId = null;
  if (share && !id && (share.url || share.text)) {
    const text = [share.url, share.text, share.title].filter(Boolean).join(" ");
    const vid = (/(?:youtu\.be\/|[?&]v=|\/watch\?v=)([\w-]{11})/.exec(text) || [])[1];
    const bare = (share.url || "").split("?")[0];
    const hit = vid ? allItems().find(i => i.youtube && i.youtube.videoId === vid) : allItems().find(i => bare && Object.values(i.links || {}).some(u => String(u).split("?")[0] === bare));
    if (hit) id = hit.id;
    else {
      const q = (share.title || share.text || "").replace(/https?:\/\/\S+/g, "").trim().slice(0, 80);
      if (q) { searchFor(q, { add: false }); toast(`Shared: “${q}” — searching the feed for it`); }
      else if (share.url) toast("That link is not in the feed", true);
    }
  }
  if (share && share.artist) import("./artist.js").then(m => m.openArtist(share.artist || "")).catch(() => {});
  if (!id) return;
  const it = byId(id); if (!it) { toast("That track is no longer in the feed", true); return; }
  if (state.view !== "feed") { state.view = "feed"; $$(".tab").forEach(x => x.classList.toggle("active", x.dataset.view === "feed")); render(); }
  if (!state.order.includes(id)) searchFor(`${it.artist} ${it.display_title || it.title}`, { add: false });   // the search index joins the fields with spaces
  if (!state.order.includes(id)) {
    // a link means "show me this one": the toggles that hide it (new today, known artists, recent) step aside
    const f = state.filters; Object.assign(f, { onlyNew: false, onlyKnown: false, onlyRecent: false });
    /** @type {Array<["onlyNew" | "onlyKnown" | "onlyRecent", string]>} */
    const pairs = [["onlyNew", "#only-new"], ["onlyKnown", "#only-known"], ["onlyRecent", "#only-recent"]];
    for (const [k, id2] of pairs) { const cb = $(id2); if (cb) cb.checked = f[k]; }
    persist(); render();
  }
  if (!state.order.includes(id)) { toast(`${credit(it)} is hidden by your filters`, true); return; }
  if (deckOn()) { state.deckIndex = state.order.indexOf(id); render(); } else focusCard(id);
}
/** The track showing in the deck, so a refresh can stay on it. */
function deckOnId() { const el = $("#deck-card .dcard"); return el ? /** @type {HTMLElement} */ (el).dataset.id : null; }

const FIRST_SLOT_HOUR = 3;   // the day's build starts from 02:00 New York and takes ~30 min; before 03:00 nothing is late yet
/** True while what is on screen was built on an earlier day and the morning's first build should already have
 * landed. Between midnight and then the day's feed is not late, it is simply not due. */
export function waitingForToday() {
  const when = buildTime(); const now = new Date();
  return !!when && when.toDateString() !== now.toDateString() && now.getHours() >= FIRST_SLOT_HOUR;
}
/** When the feed on screen was built. */
export function buildTime() { const g = state.feed?.generated_at; return g ? new Date(g) : null; }

export function renderMeta() {
  const f = /** @type {import("./types").Feed} */ (state.feed);
  const when = buildTime();
  // what the day is made of, by official release date (discovery/recency.py): each share counts everything newer
  const r = f.recency?.enabled ? f.recency : null;
  const named = /** @type {Record<string, string>} */ ({ "2w": "last 2 weeks", "3m": "last 3 months", "1y": "last year" });
  const shares = r ? " · " + r.shares.filter(s => s.days).map(s => `${Math.round(100 * s.share)}% from the ${named[s.id] || `last ${s.days} days`}`).join(", ") + (r.kept ? "" : " (too few new releases today)") : "";
  const undated = r?.undated ? ` · ${r.undated} wait for a confirmed release date` : "";
  // songs held back so other acts get a turn (discovery/rotation.py): by acts rated lately, or past the day's quota per act
  const turns = f.rotation?.waiting ? ` · ${f.rotation.waiting} by ${f.rotation.acts} recent acts wait their turn` : "";
  // more songs from releases you kept (sources/kept_releases.py)
  const more = f.from_kept ? ` · ${f.from_kept} more from releases you kept` : "";
  // unrated cards from earlier days, back in today's list (discovery/carryover.py)
  const carried = f.carried ? ` · ${f.carried} still waiting from earlier days` : "";
  // acts new to the station, spread through the day (discovery/newcomers.py)
  const fresh = f.newcomers?.shown ? ` · ${f.newcomers.shown} by acts new to the station` : "";
  // the keep model's reading of the day (discovery/model.py, recency.py): what it should yield, and what waits under the bar
  const q = f.quality?.enabled ? f.quality : null;
  const yieldOf = q?.expected_keeps ? ` · ≈ ${Math.round(q.expected_keeps)} keeps expected` : "";
  const held = q?.held ? ` · ${q.held} under a ${Math.round(100 * (q.bar || 0))}% chance wait` : "";
  $("#meta").textContent = `${f.count} candidates${shares}${yieldOf}${held}${undated}${fresh}${more}${carried}${turns} · ${f.new_today} new today · built ${when ? relTime(when) : "?"} · profile: ${f.profile?.counts?.direct ?? "?"} artists + ${f.profile?.counts?.similar ?? "?"} similar + ${f.profile?.counts?.genre ?? 0} from your genres`;
  // Last.fm refusing the station's key: the profile is carried from its last good build and the newcomer source is dry
  const lf = f.profile?.lastfm; const notice = $("#notice");
  notice.hidden = !(lf && lf.ok === false);
  if (!notice.hidden && lf) notice.innerHTML = `Last.fm has refused the station's API key since ${esc(lf.since || "?")}${lf.error ? ` (${esc(lf.error)})` : ""}. The taste profile is carried from its last good build${lf.snapshot ? ` (${esc(lf.snapshot.slice(0, 10))})` : ""} and no new similar-artist tracks are being found. Check the key at <a href="https://www.last.fm/api/accounts" target="_blank" rel="noopener">last.fm/api/accounts</a> and the repository's <code>LASTFM_API_KEY</code> secret.`;
  // Two different pieces of news, and the day's feed being late is the common one: it deserves its own words rather
  // than a screen that just says there is nothing to rate. Anything past STALE_AFTER_MS is a real breakage.
  const stale = $("#stale"); const age = when ? Date.now() - when.getTime() : 0;
  const broken = !!when && age > STALE_AFTER_MS;
  stale.hidden = !(broken || waitingForToday());
  stale.classList.toggle("waiting", !broken);
  if (!stale.hidden && when) {
    stale.textContent = broken
      ? `This feed is ${Math.round(age / 86400e3)} days old — the daily build has not run since ${when.toLocaleDateString()}. Check the Discover workflow on GitHub.`
      : `Today's build has not landed yet — this is ${when.toLocaleDateString()}'s feed, built ${relTime(when)}. It is retried every hour until it lands, and this page picks it up on its own.`;
  }
  showBuildStatus(stale);   // …and what the workflow is doing about it right now: building, queued, failed, or not started
  $("#lfm").href = "https://www.last.fm/user/" + (f.lastfm_user || "tt_discotheque");
  const rev = $("#tb-rev"); if (rev && when) rev.textContent = when.toISOString().slice(0, 10);   // title block: revision = build date
  document.title = `${f.site_name || "Chris Rohn's New Music"} · ${f.new_today} new`;
  watchForToday();
}
/** @type {any} */
let waitTimer = null;
/** While the day's build is still missing, look for it every few minutes instead of every half hour, so a tab left
 * open overnight has the morning feed on it by the time it is read — no reload, no pull. Idle once it has landed. */
function watchForToday() {
  clearTimeout(waitTimer); waitTimer = null;
  if (!waitingForToday()) return;   // armed from the first load too: refreshFeed waits for `ready` on its own
  waitTimer = setTimeout(() => {
    waitTimer = null;   // this one has fired: a new build re-arms through renderMeta, an unchanged one below
    refreshFeed(true).catch(() => {}).finally(() => { if (!waitTimer) watchForToday(); });
  }, WAITING_POLL_MS);
}
function fillYears() { const f = state.feed; state._years = (f?.years && f.years.length) ? f.years : range(new Date().getFullYear(), 1979); }
/** @type {Record<string, string>} */
const SOURCE_LABELS = { "ytmusic:kept": "More from a release you kept", listenbrainz: "ListenBrainz", musicbrainz: "MusicBrainz", bandcamp: "Bandcamp", deezer: "Deezer", "deezer-editorial": "Deezer editorial", "deezer-related": "Deezer related", ytmusic: "YouTube Music", radio: "Radio plays", rss: "Blogs", spotify: "Spotify", apple: "Apple Music",
  "lastfm:history": "Play history", "lastfm:top tracks": "Most played", "lastfm:loved": "Loved", "lastfm:artist top": "Your artists' hits", "lastfm:similar top": "Similar artists' hits" };
/** A source as the site names it: the family's full name ("ytmusic" → "YouTube Music", never an abbreviation of a
 * trademark), a named feed by its own name ("rss:Gorilla vs. Bear" → "Gorilla vs. Bear"). @param {string} s */
export function sourceLabel(s) { const [k, ...rest] = String(s).split(":"); return SOURCE_LABELS[s] || rest.join(":") || SOURCE_LABELS[k] || k; }
/** The source chips: the feed's source families, or the catalog's Last.fm lists, whichever tab is open. */
export function fillSources() {
  const box = $("#sources"); const catalog = state.view === "catalog";
  const key = catalog ? "catSourcesOff" : "sourcesOff";
  const names = catalog ? (state.catalog?.sources || []) : (state.feed?.sources || []); const off = new Set(state.filters[key] || []);
  const blogs = catalog ? [] : (state.feed?.blogs || []); const boff = new Set(state.filters.blogsOff || []);
  const blogCount = blogs.filter(b => !boff.has(b)).length;
  box.innerHTML = names.map(s => `<label class="${off.has(s) ? "" : "on"}"><input type="checkbox" value="${esc(s)}" ${off.has(s) ? "" : "checked"}> ${esc(sourceLabel(s))}</label>` +
      (s === "rss" && blogs.length ? `<button class="all pick" type="button" id="blogs-btn" title="choose which blogs, stations and channels">${blogCount}/${blogs.length} feeds ▾</button>` : "")).join("") +
    (names.length > 1 ? `<button class="all" type="button" data-all="1">all</button><button class="all" type="button" data-all="0">none</button>` : "");
  $$("input", box).forEach(cb => cb.addEventListener("change", () => { const set = new Set(state.filters[key] || []); cb.checked ? set.delete(cb.value) : set.add(cb.value); state.filters[key] = [...set]; cb.parentElement.classList.toggle("on", cb.checked); persist(); render(); }));
  $$("button.all[data-all]", box).forEach(b => b.addEventListener("click", () => { state.filters[key] = b.dataset.all === "1" ? [] : [...names]; persist(); fillSources(); render(); }));
  const bb = $("#blogs-btn"); if (bb) bb.addEventListener("click", openBlogPicker);
}
/** A named feed as the site lists it: blogs by name, stations and channels by their full label ("radio:KEXP"). @param {string} b */
const feedLabel = b => (b.includes(":") ? `${b.split(":")[0]} · ${b.split(":").slice(1).join(":")}` : b);
function openBlogPicker() {
  const blogs = state.feed?.blogs || []; const boff = new Set(state.filters.blogsOff || []);
  /** @type {Record<string, number>} */
  const counts = {}; for (const it of items()) for (const s of it.sources || []) if (s.includes(":")) { const k = s.startsWith("rss:") ? s.slice(4) : s; counts[k] = (counts[k] || 0) + 1; }
  const body = $("#blogs-body");
  body.innerHTML = blogs.map(b => `<label class="chk"><input type="checkbox" value="${esc(b)}" ${boff.has(b) ? "" : "checked"}> ${esc(feedLabel(b))} <span class="muted">(${counts[b] || 0})</span></label>`).join("");
  $$("input", body).forEach(cb => cb.addEventListener("change", () => { const set = new Set(state.filters.blogsOff || []); cb.checked ? set.delete(cb.value) : set.add(cb.value); state.filters.blogsOff = [...set]; persist(); render(); }));
  $("#blogs-all").onclick = () => { state.filters.blogsOff = []; persist(); openBlogPicker(); render(); };
  $("#blogs-none").onclick = () => { state.filters.blogsOff = [...blogs]; persist(); openBlogPicker(); render(); };
  const dlg = $("#blogs"); if (!dlg.open) { dlg.showModal(); dlg.addEventListener("close", () => fillSources(), { once: true }); }
}
/** @param {string} s */
const sourceOn = s => {
  const fam = s.split(":")[0];
  if ((state.filters.sourcesOff || []).includes(fam)) return false;
  const boff = state.filters.blogsOff || [];
  if (s.includes(":") && (boff.includes(s) || (fam === "rss" && boff.includes(s.slice(4))))) return false;
  return true;
};

/* ---- search ----
 * Free text matches artist, title, release, tags and reasons with accents folded (bjork finds Björk); every word
 * must match; "quoted phrases" stay together; tag:x, artist:x, source:x, year:2014 aim at one field; -word
 * excludes. A tag or an artist on a card adds its own term, so two tags combine. */
/** @type {Map<string, {hay: string, tags: string[], artist: string, sources: string[], year: string}>} */
const hays = new Map();
/** @param {FeedItem} i */
const hay = i => { let h = hays.get(i.id); if (h == null) { h = { hay: norm([i.artist, i.display_title || i.title, i.release, ...(i.tags || []), ...(i.reasons || [])].join(" ")), tags: (i.tags || []).map(norm), artist: norm(i.artist), sources: (i.sources || []).map(s => s.toLowerCase()), year: i.year != null ? String(i.year) : "" }; hays.set(i.id, h); } return h; };
/** @typedef {{field: string, value: string, not: boolean}} Term */
/** @param {string} q @returns {Term[]} */
export function parseQuery(q) {
  /** @type {Term[]} */ const out = [];
  const re = /(-)?(?:(tag|artist|source|year|src):)?(?:"([^"]*)"|(\S+))/g; let m;
  while ((m = re.exec(q))) { const value = (m[3] ?? m[4] ?? "").trim(); if (!value) continue; out.push({ field: m[2] === "src" ? "source" : (m[2] || ""), value, not: !!m[1] }); }
  return out;
}
/** @param {FeedItem} i @param {Term[]} terms */
function matches(i, terms) {
  const h = hay(i);
  for (const t of terms) {
    const v = norm(t.value); let ok;
    if (t.field === "tag") ok = h.tags.some(x => x === v || x.includes(v));
    else if (t.field === "artist") ok = h.artist === v || h.artist.includes(v);
    else if (t.field === "source") ok = h.sources.some(s => s.includes(t.value.toLowerCase()));
    else if (t.field === "year") ok = h.year === t.value;
    else ok = h.hay.includes(v);
    if (ok === t.not) return false;
  }
  return true;
}
/** One term the way the box spells it. @param {string} field @param {string} value */
export const termText = (field, value) => `${field ? field + ":" : ""}${/[\s"]/.test(value) || field ? `"${value.replace(/"/g, "")}"` : value}`;
/** @param {FeedItem} i */
export const credit = i => i.display || `${i.artist} - ${i.display_title || i.title}`;
/** @param {NonNullable<import("./types").Feed["picks"]>[number]} p @param {number} i @returns {FeedItem} */
function pickAsItem(p, i) { return { id: "pick" + i, artist: p.artist, title: p.title, release: p.album, sources: [], tags: [], reasons: [], score: 0, youtube: p.videoId ? { videoId: p.videoId, thumbnail: p.thumbnail } : null, artwork: p.thumbnail, release_date: p.year ? String(p.year) : null, _pick: true, _year: p.year }; }

/** A tag or an artist name on a card is a filter: the search box takes it (added to what is there, so filters
 * combine; `add: false` replaces), so it is visible, listed as a chip, and easy to clear. @param {string} text @param {{add?: boolean}} [opts] */
export function searchFor(text, { add = true } = {}) {
  const cur = state.filters.q.trim();
  const has = add && parseQuery(cur).some(t => termText(t.field, t.value) === text);
  state.filters.q = has ? cur : (add && cur ? `${cur} ${text}` : text); $("#q").value = state.filters.q; persist(); render();
  // on a phone the filter strip is folded away: unfold it so the search box (and how to clear it) is in view
  if (window.matchMedia("(max-width: 760px)").matches && !document.body.classList.contains("filters-open")) { document.body.classList.add("filters-open"); const b = $("#filters-more"); if (b) { b.textContent = "hide filters ▴"; b.setAttribute("aria-expanded", "true"); } }
}
/** Drop one term from the query (a chip's ✕). @param {Term} term */
export function dropTerm(term) {
  const rest = parseQuery(state.filters.q).filter(t => !(t.field === term.field && t.value === term.value && t.not === term.not));
  state.filters.q = rest.map(t => (t.not ? "-" : "") + termText(t.field, t.value)).join(" "); $("#q").value = state.filters.q; persist(); render();
}

/* The visible list is memoised on everything it depends on: filters, view, the feed build, the ratings and the
 * embed blacklist. A render asks for both tabs' lists (the pills), a keystroke re-asks with one thing changed. */
/** @type {Map<string, {list: FeedItem[], hidden: number}>} */
const memo = new Map();
/** @param {string} [view] @returns {FeedItem[]} */
export function visibleItems(view = state.view) { return computeVisible(view).list; }
/** @param {string} view */
function computeVisible(view) {
  // the Video tab's list lives in videos.js, keyed on its own filters and decisions (never memoised here): the deck's pages and the player's queue read it through this one door
  if (view === "videos") return { list: videoItems(), hidden: 0 };
  const key = `${view}|${JSON.stringify(state.filters)}|${state.ratedVersion}|${state.feed?.generated_at || ""}|${state.catalog?.generated_at || ""}|${state.badVersion}|${Number(state.settings.shortlistSize) || 60}`;
  const hit = memo.get(key); if (hit) { if (view === "feed" || view === "catalog") state.shortlistHidden = hit.hidden; return hit; }
  const res = { list: listFor(view), hidden: 0 };
  const f = state.filters;
  const sortKey = view === "catalog" ? f.catSort : f.sort;
  const byDate = view === "feed" && sortKey === "date";
  if ((view === "feed" || view === "catalog") && f.shortlist && (sortKey === "score" || !sortKey || byDate) && !f.q) {
    const n = Math.max(10, Number(state.settings.shortlistSize) || 60);
    if (res.list.length > n) {
      res.hidden = res.list.length - n;
      // by date, the shortlist is the n most relevant cards in the order of the list: the build ranks them so that any
      // number of them holds the day's shares of new releases (discovery/recency.py)
      const top = byDate ? new Set(res.list.slice().sort((a, b) => (a.rank || 1e9) - (b.rank || 1e9) || scoreOf(b) - scoreOf(a)).slice(0, n)) : null;
      res.list = top ? res.list.filter(i => top.has(i)) : res.list.slice(0, n);
    }
  }
  if (view === "feed" || view === "catalog") state.shortlistHidden = res.hidden;
  if (memo.size > 8) memo.delete(/** @type {string} */ (memo.keys().next().value));
  memo.set(key, res);
  return res;
}
/** @param {string} view @returns {FeedItem[]} */
function listFor(view) {
  const f = state.filters; const terms = parseQuery(f.q.trim());
  if (view === "picks") {
    const picks = (state.feed?.picks || []).map(pickAsItem);
    const mine = Object.entries(state.rated).filter(([, r]) => r.decision === "up").sort((a, b) => b[1].at - a[1].at)
      .map(([id, r]) => byId(id) || /** @type {FeedItem} */ ({ id, artist: r.artist || "", title: r.title || "", sources: r.sources || [], tags: r.tags || [], reasons: [], score: 0, youtube: { videoId: r.videoId || null }, release_date: String(r.year), _pick: true, _year: r.year }));
    const seen = new Set(); /** @type {FeedItem[]} */ const all = [];
    for (const it of [...mine, ...picks]) { const k = ((it.youtube && it.youtube.videoId) || it.id); if (seen.has(k)) continue; seen.add(k); all.push({ ...it, _pick: true, _year: it._year || (state.rated[it.id] && state.rated[it.id].year) }); }
    return all.filter(i => !terms.length || matches(i, terms));
  }
  if (view === "cleanup" || view === "concerts") return [];   // the Cleanup and Concerts tabs are sections of their own, not lists of cards
  if (view === "skipped") {
    // what this account thumbed down or flagged as the wrong video and is still in the feed or the catalog, newest
    // first; Undo brings any back (a flag whose video the build has since replaced is already back on its own)
    return allItems().filter(i => { const d = hiddenBy(i)?.decision; return (d === "down" || d === "wrong") && (!terms.length || matches(i, terms)); })
      .sort((a, b) => (state.rated[b.id]?.at || 0) - (state.rated[a.id]?.at || 0)).map(i => ({ ...i, _skipped: true }));
  }
  if (view === "catalog") {
    const off = new Set(f.catSourcesOff || []); const y = f.catYear || "";
    const list = catalogItems().filter(i => {
      if (hiddenBy(i)) return false;
      if (terms.length && !matches(i, terms)) return false;
      if (off.size && !(i.sources || []).some(s => !off.has(s))) return false;
      if (y === "?" ? i.year != null : (y && String(fileYear(i.year)) !== y)) return false;   // "1979" holds 1979 and before
      return true;
    });
    /** @type {Record<string, (a: FeedItem, b: FeedItem) => number>} */
    const ccmp = {
      score: (a, b) => scoreOf(b) - scoreOf(a) || b.score - a.score,
      plays: (a, b) => (b.plays || 0) - (a.plays || 0) || scoreOf(b) - scoreOf(a),
      // a track the scrobble walk has not reached yet is older than any it has: it sorts last (first played: unknown last too)
      last: (a, b) => String(b.last_played || "").localeCompare(String(a.last_played || "")) || (b.plays || 0) - (a.plays || 0),
      first: (a, b) => String(b.first_played || "").localeCompare(String(a.first_played || "")) || (b.plays || 0) - (a.plays || 0),
      year: (a, b) => (b.year || 0) - (a.year || 0) || scoreOf(b) - scoreOf(a),
      artist: (a, b) => a.artist.localeCompare(b.artist),
    };
    return list.sort(ccmp[f.catSort] || ccmp.score);
  }
  const today = state.feed?.generated_at?.slice(0, 10);
  const list = items().filter(i => {
    if (hiddenBy(i)) return false;
    if (terms.length && !matches(i, terms)) return false;
    if (!(i.sources || []).some(sourceOn)) return false;
    if (f.onlyNew && i.first_seen !== today) return false;
    if (f.onlyKnown && !i.match_kind) return false;
    if (f.onlyRecent && !releasedWithin(i, 365)) return false;
    return true;
  });
  /** @type {Record<string, (a: FeedItem, b: FeedItem) => number>} */
  const cmp = {
    score: (a, b) => scoreOf(b) - scoreOf(a) || b.score - a.score,
    raw: (a, b) => b.score - a.score,
    date: (a, b) => dateKey(b).localeCompare(dateKey(a)) || (a.rank || 1e9) - (b.rank || 1e9) || b.score - a.score,
    seen: (a, b) => String(b.first_seen || "").localeCompare(String(a.first_seen || "")) || b.score - a.score,
    artist: (a, b) => a.artist.localeCompare(b.artist),
  };
  return list.sort(cmp[f.sort] || cmp.date);
}
