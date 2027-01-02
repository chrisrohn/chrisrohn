// Loads the site against the committed feed.json and checks the things a visitor does first. Any uncaught error or
// console error fails the test, so a broken app.js can't reach GitHub Pages.
import { test, expect } from "@playwright/test";

const SITE_FILES = "/index.html";

async function open(page, path = SITE_FILES) {
  const errors = [];
  page.on("pageerror", e => errors.push("pageerror: " + e.message));
  // artwork and the YouTube player come from other hosts, which a sandboxed CI runner may not reach: only script errors count
  page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  await page.goto(path);
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  return errors;
}

/** Wait for the history entry a sheet or dialog pushed to be gone again. Closing one by its own control (Esc, ✕,
 * "not now") pops that entry with history.back(), a traversal the browser process commits on its own time; a reload
 * or goto issued while it is still pending is cancelled with net::ERR_ABORTED, and a dialog opened meanwhile lands on
 * the entry about to be popped and closes with it. Fast enough locally to never show; a CI runner is not. */
async function layersSettled(page) {
  await expect.poll(() => page.evaluate(() => !(history.state && history.state.layer)), { timeout: 10_000 }).toBeTruthy();
}

test("feed renders, filters work, controls unlock, no console errors", async ({ page }) => {
  const errors = await open(page);
  const feed = await page.evaluate(() => fetch("data/feed.json").then(r => r.json()));
  await expect(page.locator("#meta")).toContainText(`${feed.count} candidates`);
  // list view on a desktop viewport; deck mode on a phone
  const cards = page.locator("#list .card");
  expect(await cards.count()).toBeGreaterThan(50);
  // a first visit shows the shortlist (the 60 most relevant); the pill counts everything the filters allow
  const total = Number(await page.locator("#count-feed").innerText());
  expect(await cards.count()).toBe(Math.min(60, total));
  if (total > 60) {
    await expect(page.locator("#shortlist-note")).toContainText(`show all ${total}`);
    await page.click("#show-all");
    await expect(page.locator("#shortlist")).not.toBeChecked();
    // the full list is paged: 80 cards first, the rest as you scroll
    await expect.poll(() => cards.count()).toBe(Math.min(80, total));
    if (total > 80) {
      await page.locator("#more-sentinel").scrollIntoViewIfNeeded();
      await expect.poll(() => cards.count()).toBeGreaterThan(80);
    }
  }
  // a tag on a card is a filter: it lands in the search box and narrows the list
  const tag = page.locator("#list .card .tag").first();
  if (await tag.count()) {
    const t = await tag.innerText();
    await tag.click();
    await expect(page.locator("#q")).toHaveValue(`tag:"${t.toLowerCase()}"`);
    await expect.poll(() => cards.count()).toBeLessThan(total);
    // …as a chip, and the address follows; the chip's ✕ takes the term out again
    await expect(page.locator("#chips .qchip")).toHaveCount(1);
    expect(new URL(page.url()).searchParams.get("q")).toBe(`tag:"${t.toLowerCase()}"`);
    await page.locator("#chips .qchip").click();
    await expect(page.locator("#q")).toHaveValue("");
    await expect.poll(() => cards.count()).toBeGreaterThan(50);
    expect(new URL(page.url()).search).toBe(total > 60 ? "?shortlist=0" : "");   // "show all" above is part of the address; the search term is gone
  }
  // the sign-in button and settings unlock once the feed is in (they read feed.json)
  await expect(page.locator("#signin")).toBeEnabled();
  await expect(page.locator("#settings-btn")).toBeEnabled();
  // search narrows the list (debounced); every word must match; artist: aims at one field; accents are folded
  const first = await cards.first().locator(".artist").innerText();
  const before = await cards.count();
  await page.fill("#q", first.slice(0, Math.min(6, first.length)));
  await expect.poll(() => cards.count()).toBeLessThan(before);
  await page.fill("#q", `artist:"${first}"`);
  await expect.poll(() => cards.count()).toBeGreaterThan(0);
  expect(await cards.locator(".artist").allInnerTexts()).toEqual(expect.arrayContaining([first]));
  await page.fill("#q", `${first.slice(0, 4)} zzzz-nothing-has-this`);
  await expect.poll(() => cards.count()).toBe(0);
  await page.fill("#q", "");
  await expect.poll(() => cards.count()).toBeGreaterThan(50);
  // the artist name opens the artist sheet with everything by them
  await cards.first().locator(".artist").click();
  await expect(page.locator("#artist")).toBeVisible();
  await expect(page.locator("#artist-name")).toHaveText(first, { ignoreCase: true });   // the card uppercases the name in CSS; the sheet shows it as written
  expect(await page.locator("#artist .arow").count()).toBeGreaterThan(0);
  await page.keyboard.press("Escape");
  await expect(page.locator("#artist")).toBeHidden();
  await layersSettled(page);
  // a first visit shows the intro card; ✕ dismisses it for good
  await expect(page.locator("#intro")).toBeVisible();
  await page.click("#intro-x");
  await expect(page.locator("#intro")).toBeHidden();
  await page.reload();
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator("#intro")).toBeHidden();
  // no thumbs, no Skipped tab for a listener; no fabricated years
  await expect(page.locator("#list .card .btn.up").first()).toBeHidden();
  await expect(page.locator(".tab[data-view=skipped]")).toBeHidden();
  const unknown = feed.items.find(i => i.year_source === "unknown" && i.youtube);
  if (unknown) {
    const card = page.locator(`.card[data-id="${unknown.id}"]`);
    if (await card.count()) await expect(card.locator(".yearbadge")).toHaveText("year unknown");
  }
  // keyboard: j focuses the first card; a stray "u" with nothing current must not throw
  await page.locator("#meta").click();   // leave the search box, then drive the list from the keyboard
  await page.keyboard.press("u");
  await page.keyboard.press("j");
  await expect(page.locator(".card.current")).toHaveCount(1);
  const current = await page.locator(".card.current").getAttribute("data-id");
  await page.keyboard.press("ArrowRight");   // seek, never a thumb: the card stays
  await expect(page.locator(`.card[data-id="${current}"]`)).toHaveCount(1);
  await page.keyboard.press("Escape");
  await page.keyboard.press("j");            // Esc kept the place: j moves on from the same card, not from the top
  await expect(page.locator(".card.current")).toHaveCount(1);
  expect(await page.locator(".card.current").getAttribute("data-id")).not.toBe(await page.locator("#list .card").first().getAttribute("data-id"));
  expect(errors).toEqual([]);
});

test("a feed written before the audio rule: cards with no YouTube match never render, in the feed or the catalog", async ({ page }) => {
  // a stale feed.json (or a cached one) can still carry matchless cards, which could neither play nor be filed nor skipped
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const base = feed.items.find(i => i.youtube && i.youtube.videoId);
  const ghost = { ...base, id: "ghost-1", artist: "The Supermen Lovers", title: "Coco Bingo", display: "The Supermen Lovers - Coco Bingo", youtube: null, reasons: ["no YouTube match yet"], score: 9.9 };
  const ghost2 = { ...base, id: "ghost-2", artist: "TEED", title: "Household Goods", display: "TEED - Household Goods", youtube: { videoId: null }, score: 9.8 };
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); j.items = [ghost, ghost2, ...j.items]; j.count += 2; await r.fulfill({ json: j }); });
  await page.route("**/data/catalog.json", async r => { const j = await (await r.fetch()).json(); j.items = [{ ...ghost, id: "ghost-cat", plays: 40 }, ...(j.items || [])]; await r.fulfill({ json: j }); });
  const errors = await open(page);
  await expect(page.locator("#list .card").first()).toBeVisible();
  await expect(page.locator('.card[data-id="ghost-1"]')).toHaveCount(0);
  await expect(page.locator('.card[data-id="ghost-2"]')).toHaveCount(0);
  expect(await page.locator(".art.unplayable").count()).toBe(0);
  await page.fill("#q", "Coco Bingo");
  await expect(page.locator("#list .card")).toHaveCount(0);
  await page.fill("#q", "");
  await page.click(".tab[data-view=catalog]");
  await expect(page.locator("#count-catalog")).not.toHaveText("…", { timeout: 15_000 });
  await expect(page.locator('.card[data-id="ghost-cat"]')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("settings dialog opens and lists feed health", async ({ page }) => {
  const errors = await open(page);
  await page.click("#settings-btn");
  await expect(page.locator("#settings")).toBeVisible();
  expect(await page.locator("#s-feeds span").count()).toBeGreaterThan(10);
  await expect(page.locator("#s-quota")).toContainText("YouTube API units");
  // the stats sheet opens from ⚙ and, for a listener, explains what it would show
  await page.click("#s-stats");
  await expect(page.locator("#settings")).toBeHidden();
  await expect(page.locator("#stats")).toBeVisible();
  await expect(page.locator("#stats-body")).toContainText("The daily build");
  expect(errors).toEqual([]);
});

test("a card's permalink (?t=id) opens on that card, even past the shortlist", async ({ page }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  // a low-ranked playable, recent track: the shortlist would not show it, so the site has to search for it
  const playable = feed.items.filter(i => i.youtube && i.youtube.videoId && !(Number.isFinite(i.year) && i.year < new Date().getFullYear() - 1));
  const target = playable[playable.length - 1];
  const errors = await open(page, `/?t=${encodeURIComponent(target.id)}`);
  const card = page.locator(`.card[data-id="${target.id}"]`);
  await expect(card).toBeVisible();
  await expect(card).toHaveClass(/current/);
  await expect(page.locator("#q")).not.toHaveValue("");
  expect(errors).toEqual([]);
});

test("a rated track feeds the personal ranking and the stats", async ({ page }) => {
  // pretend this account kept four tracks from one blog and skipped three from another (the Drive mirror shape)
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const blogs = [...new Set(feed.items.flatMap(i => i.sources || []).filter(s => s.startsWith("rss:")))];
  const only = src => feed.items.filter(i => (i.sources || []).includes(src) && !(i.sources || []).some(s => s !== src && blogs.includes(s)));
  // the kept-from blog must also carry three playable, recent tracks beyond the four keeps: a flagged one, a replaced one, and one left for the ranking to score
  const usable = src => only(src).filter(i => i.youtube?.videoId && !(Number.isFinite(i.year) && i.year < new Date().getFullYear() - 1));
  const first = blogs.find(s => usable(s).length >= 7);
  const srcs = [first, ...blogs.filter(s => s !== first && only(s).length >= 4)].slice(0, 2);
  test.skip(!first || srcs.length < 2, "needs a blog with seven or more playable tracks of its own, and another with four, in the committed feed");
  const rated = {};
  only(srcs[0]).slice(0, 4).forEach((i, n) => { rated[i.id] = { decision: "up", at: Date.now() - n * 1000, videoId: i.youtube?.videoId, artist: i.artist, title: i.title, sources: i.sources, tags: i.tags, year: i.year }; });
  only(srcs[1]).slice(0, 3).forEach((i, n) => { rated[i.id] = { decision: "down", at: Date.now() - n * 1000, local: true, videoId: i.youtube?.videoId, artist: i.artist, title: i.title, sources: i.sources, tags: i.tags }; });
  // …and flagged one of the kept-from blog's videos as the wrong one (judges the pairing, not the song: no verdict for the learner)
  const flagged = only(srcs[0]).find(i => !rated[i.id] && i.youtube?.videoId);
  rated[flagged.id] = { decision: "wrong", at: Date.now() - 9000, local: true, videoId: flagged.youtube.videoId, artist: flagged.artist, title: flagged.title, sources: flagged.sources, tags: flagged.tags };
  // a flag whose video the build has since replaced is no flag: that card is back on its own
  const replaced = only(srcs[0]).find(i => !rated[i.id] && i.youtube?.videoId);
  rated[replaced.id] = { decision: "wrong", at: Date.now() - 9500, local: true, videoId: "old-video-id", artist: replaced.artist, title: replaced.title };
  await page.addInitScript(([r, hash]) => {
    localStorage.setItem("id:rated", JSON.stringify(r));
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:filters", JSON.stringify({ shortlist: false }));
  }, [rated, feed.google.curator_hashes[0]]);
  // a remembered account with no live token: every tap starts a silent refresh, so Google's script is a stand-in here
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  const errors = await open(page);
  await expect(page.locator("body")).toHaveClass(/curator/);
  // the Skipped tab lists the three local skips and the wrong-video flag (not the replaced one) and offers to restore them
  await page.click(".tab[data-view=skipped]");
  await expect(page.locator("#list .card")).toHaveCount(4);
  await expect(page.locator(`.card[data-id="${flagged.id}"] .status`)).toHaveText(/≠ wrong video/);
  await expect(page.locator(`.card[data-id="${replaced.id}"]`)).toHaveCount(0);
  await expect(page.locator("#restore-all")).toContainText("restore all");
  await expect(page.locator("#list .card .btn.restore").first()).toBeVisible();
  await page.locator("#list .card:not(:has(.status.wrong)) .btn.restore").first().click();
  await expect(page.locator("#list .card")).toHaveCount(3);
  // z takes back the last thumb from the keyboard, too (the restore above was not a thumb: nothing to undo)
  await page.locator("#meta").click();
  await page.keyboard.press("z");
  await expect(page.locator(".toast")).toContainText("Nothing to undo");
  // a track from the kept-from blog carries a learned bonus on its score (four keeps: a nudge, not yet a reason line)
  await page.click(".tab[data-view=feed]");
  const next = only(srcs[0]).find(i => !rated[i.id] && i.youtube?.videoId && !(Number.isFinite(i.year) && i.year < new Date().getFullYear() - 1));
  await page.fill("#q", next.title);
  const liked = page.locator(`.card[data-id="${next.id}"]`);
  await expect(liked).toBeVisible();
  await expect(liked.locator(".score")).toHaveAttribute("title", /\+ 0\.\d learned from your keeps and skips/);
  // the third verdict: ≠ on the card hides it as "wrong video" (free, no year needed), z brings it straight back
  await expect(liked.locator(".btn.wrong")).toBeVisible();
  await liked.locator(".btn.wrong").click();
  await expect(liked).toHaveCount(0);
  await expect(page.locator(".toast")).toContainText("wrong video");
  await page.locator("#meta").click();
  await page.keyboard.press("z");
  await expect(page.locator(`.card[data-id="${next.id}"]`)).toBeVisible();
  // the x key does the same from the keyboard
  await page.locator(`.card[data-id="${next.id}"]`).focus();
  await page.keyboard.press("x");
  await expect(page.locator(`.card[data-id="${next.id}"]`)).toHaveCount(0);
  await page.click("#settings-btn"); await page.click("#s-stats");
  await expect(page.locator("#stats-body")).toContainText("4 kept · 2 skipped");   // the flags judge no song: they count nowhere
  await expect(page.locator("#stats-body")).toContainText("3 cards flagged as the wrong video");
  await expect(page.locator("#stats-body")).toContainText("Keep rate by source");
  expect(errors).toEqual([]);
});

test("the third verdict: ≠ wrong video hides a card without judging the song, until the build swaps the video", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const playable = feed.items.filter(i => i.youtube && i.youtube.videoId && !(Number.isFinite(i.year) && i.year < new Date().getFullYear() - 1));
  const [flagged, replaced] = playable;
  const rated = {
    // flagged on another device: hidden while the build still pairs the track with that video
    [flagged.id]: { decision: "wrong", at: Date.now() - 9000, local: true, videoId: flagged.youtube.videoId, artist: flagged.artist, title: flagged.title, sources: flagged.sources, tags: flagged.tags },
    // flagged, and the build has since resolved the track to another upload: the flag is spent, the card is back
    [replaced.id]: { decision: "wrong", at: Date.now() - 9500, local: true, videoId: "old-video-id", artist: replaced.artist, title: replaced.title },
  };
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.addInitScript(([r, hash]) => {
    localStorage.setItem("id:rated", JSON.stringify(r));
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:filters", JSON.stringify({ shortlist: false, onlyRecent: false }));
  }, [rated, feed.google.curator_hashes[0]]);
  await ctx.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));   // no live token: the silent refresh a tap starts must never reach a real popup
  const page = await ctx.newPage();
  const errors = await open(page);
  await expect(page.locator("body")).toHaveClass(/curator/);
  await expect(page.locator(`.card[data-id="${replaced.id}"]`)).toBeVisible();
  await expect(page.locator(`.card[data-id="${flagged.id}"]`)).toHaveCount(0);
  // every playable card carries the three verdicts; ≠ names what it does
  const first = page.locator("#list .card").first();
  await expect(first.locator(".thumbs .btn")).toHaveCount(3);
  await expect(first.locator(".btn.wrong")).toHaveText("≠");
  await expect(first.locator(".btn.wrong")).toHaveAttribute("title", /wrong video \(x\)/);
  // the Skipped tab lists the live flag as "wrong video" (not the spent one) and restores it
  await page.click(".tab[data-view=skipped]");
  await expect(page.locator("#list .card")).toHaveCount(1);
  await expect(page.locator(`.card[data-id="${flagged.id}"] .status`)).toHaveText(/≠ wrong video · \d+ d ago/);
  await expect(page.locator(`.card[data-id="${flagged.id}"] .status`)).toHaveClass(/wrong/);
  await page.locator(`.card[data-id="${flagged.id}"] .btn.restore`).click();
  await expect(page.locator("#list .card")).toHaveCount(0);
  // ≠ on a card: gone at once, free (no year needed, no sign-in refresh), with Undo in the toast and on z
  await page.click(".tab[data-view=feed]");
  const target = page.locator(`.card[data-id="${flagged.id}"]`);
  await expect(target).toBeVisible();
  const before = Number(await page.locator("#count-feed").innerText());   // the pill counts the whole list; the page is paged
  await target.locator(".btn.wrong").click();
  await expect(target).toHaveCount(0);
  await expect(page.locator(".toast")).toContainText(new RegExp(`≠ ${flagged.artist.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}.*wrong video`));
  await expect(page.locator("#count-feed")).toHaveText(String(before - 1));
  await page.locator("#meta").click();
  await page.keyboard.press("z");
  await expect(target).toBeVisible();
  await expect(page.locator("#count-feed")).toHaveText(String(before));
  // the x key does the same for the card the keyboard is on
  await target.focus();
  await page.keyboard.press("x");
  await expect(target).toHaveCount(0);
  const stored = await page.evaluate(id => JSON.parse(localStorage.getItem("id:rated") || "{}")[id], flagged.id);
  expect(stored.decision).toBe("wrong"); expect(stored.videoId).toBe(flagged.youtube.videoId); expect(stored.local).toBe(true);
  // the flags judge no song: the stats count them apart and they teach the ranking nothing
  await page.click("#settings-btn"); await page.click("#s-stats");
  await expect(page.locator("#stats-body")).toContainText("0 kept · 0 skipped");
  await expect(page.locator("#stats-body")).toContainText("2 cards flagged as the wrong video");
  expect(errors).toEqual([]);
  await ctx.close();
  // on the phone deck the same verdict is the ≠ button beside skip and keep
  const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, serviceWorkers: "block" });
  await phone.addInitScript(([hash]) => { localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash })); localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now() })); }, [feed.google.curator_hashes[0]]);
  const pp = await phone.newPage();
  const perrors = await open(pp);
  await expect(pp.locator("body")).toHaveClass(/deck-mode/);
  const deckId = await pp.locator("#deck-card .dcard").getAttribute("data-id");
  await expect(pp.locator("#deck-wrong")).toBeVisible();
  for (const sel of ["#deck-wrong", "#deck-down", "#deck-up", "#deck-play"]) { const box = await pp.locator(sel).boundingBox(); expect(box.height, sel).toBeGreaterThanOrEqual(40); expect(box.x + box.width, sel).toBeLessThanOrEqual(390); }
  await pp.click("#deck-wrong");
  await expect(pp.locator(".toast")).toContainText("wrong video");
  await expect(pp.locator("#deck-card .dcard")).not.toHaveAttribute("data-id", deckId);
  expect(perrors).toEqual([]);
  await phone.close();
});

test("phone viewport uses the deck", async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  const page = await ctx.newPage();
  const errors = await open(page);
  await expect(page.locator("body")).toHaveClass(/deck-mode/);
  await expect(page.locator("#deck-card .dcard")).toHaveCount(1);
  await page.click("#deck-next");
  await expect(page.locator("#deck-count")).toContainText("2 /");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("phone list view: compact header, folded filters, no broken artwork glyphs", async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  await ctx.addInitScript(() => localStorage.setItem("id:settings", JSON.stringify({ deck: false })));
  const page = await ctx.newPage();
  const errors = await open(page);
  await expect(page.locator("body")).not.toHaveClass(/deck-mode/);
  // the sticky header and the folded filter strip together leave most of the screen to the cards
  const top = await page.locator(".top").boundingBox(); const filters = await page.locator("#filters").boundingBox();
  expect(top.height + filters.height).toBeLessThan(220);
  await expect(page.locator("#sources")).toBeHidden();
  // phones get the install offer as a bar under the header, never a header button; ✕ dismisses it
  await expect(page.locator("#install-btn")).toBeHidden();
  await expect(page.locator("#install-bar")).toBeVisible();
  await page.click("#install-bar-x");
  await expect(page.locator("#install-bar")).toBeHidden();
  await page.click("#filters-more");
  await expect(page.locator("#sources")).toBeVisible();
  await expect(page.locator("#filters-more")).toHaveText(/hide/);
  // every tappable control clears the 40px touch-target floor
  for (const sel of ["#filters-more", "#layout-toggle", "#settings-btn", "#theme-btn", ".tab", "#signin"]) {
    const box = await page.locator(sel).first().boundingBox(); expect(box.height, sel).toBeGreaterThanOrEqual(40);
  }
  expect(errors).toEqual([]);
  await ctx.close();
});

test("manifest is installable: icons, screenshots and shortcuts all resolve", async ({ page, request }) => {
  await open(page);
  const feed = await page.evaluate(() => fetch("data/feed.json").then(r => r.json()));
  for (const p of ["/sw.js", "/manifest.webmanifest", "/feed.xml", "/data/duplicates.json", "/privacy.html", "/terms.html"]) {
    const r = await request.get(p); expect(r.ok(), p).toBeTruthy();
  }
  const m = await (await request.get("/manifest.webmanifest")).json();
  expect(m.id).toBe("/"); expect(m.display).toBe("standalone"); expect(m.start_url).toMatch(/^\//);
  expect(m.icons.some(i => i.sizes === "512x512" && /maskable/.test(i.purpose))).toBeTruthy();
  expect(m.screenshots.filter(s => s.form_factor === "narrow").length).toBeGreaterThanOrEqual(1);
  expect(m.screenshots.filter(s => s.form_factor === "wide").length).toBeGreaterThanOrEqual(1);
  expect(m.shortcuts.length).toBeGreaterThanOrEqual(2);
  const files = [...m.icons.map(i => i.src), ...m.screenshots.map(s => s.src), ...m.shortcuts.flatMap(s => (s.icons || []).map(i => i.src))];
  for (const f of new Set(files)) { const r = await request.get(f); expect(r.ok(), f).toBeTruthy(); }
  // the shortcut URLs land on the right tab / filter and leave a clean address
  await page.goto("/?view=picks&source=shortcut");
  await expect(page.locator(".tab[data-view=picks]")).toHaveClass(/active/);
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  expect(new URL(page.url()).search).toBe("?view=picks");   // the view is the address (shareable); the shortcut marker is gone
  await page.goto("/?new=1");
  await expect(page.locator("#only-new")).toBeChecked();
  // the share target: a YouTube link shared from another app opens on its card
  const shared = feed.items.find(i => i.youtube && i.youtube.videoId && !(Number.isFinite(i.year) && i.year < new Date().getFullYear() - 1));
  await page.goto(`/?url=${encodeURIComponent("https://music.youtube.com/watch?v=" + shared.youtube.videoId)}&title=x`);
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator(`.card[data-id="${shared.id}"]`)).toHaveClass(/current/);
  expect(m.share_target.params.url).toBe("url");
});

test("theme toggle: header button, ⚙ select and the t key switch, persist and follow the device", async ({ browser }) => {
  const ctx = await browser.newContext({ colorScheme: "light" });
  const page = await ctx.newPage();
  const errors = await open(page);
  const html = page.locator("html"), btn = page.locator("#theme-btn");
  const bg = c => expect(page.locator("body")).toHaveCSS("background-color", c);   // retries through the .2s fade
  // theme.js collapses the page's media-qualified pair into the one media-less meta it owns, so a pinned choice
  // actually reaches the browser chrome (a media-qualified meta is matched against the device, never the pin)
  const themeColor = () => page.evaluate(() => [...document.querySelectorAll('meta[name="theme-color"]')].map(m => `${m.getAttribute("content")}${m.getAttribute("media") ? " @" + m.getAttribute("media") : ""}`));
  const iosBar = () => page.getAttribute('meta[name="apple-mobile-web-app-status-bar-style"]', "content");
  // fresh visit: following the device (light here), nothing pinned
  await expect(html).not.toHaveAttribute("data-theme");
  await expect(html).toHaveAttribute("data-scheme", "light");
  await bg("rgb(231, 227, 218)");
  expect(await themeColor()).toEqual(["#e7e3da"]);
  expect(await iosBar()).toBe("default");
  await expect(btn).toHaveAttribute("title", /system.*now light.*switch to light/);
  // system → light → dark, the button says where it is going next, the browser chrome follows
  await btn.click();
  await expect(html).toHaveAttribute("data-theme", "light");
  await btn.click();
  await expect(html).toHaveAttribute("data-theme", "dark");
  await expect(html).toHaveAttribute("data-scheme", "dark");
  await bg("rgb(28, 28, 26)");
  expect(await themeColor()).toEqual(["#1c1c1a"]);
  expect(await iosBar()).toBe("black-translucent");
  await expect(btn).toHaveAttribute("title", /dark.*switch to system/);
  // the player and the footer sit on the same board as the page, in either scheme
  await expect(page.locator("footer")).toHaveCSS("background-color", "rgb(38, 38, 35)");
  await page.evaluate(() => { document.querySelector("#player").hidden = false; });
  await expect(page.locator("#player .player-meta")).toHaveCSS("background-color", "rgb(38, 38, 35)");
  await expect(page.locator("#player")).toHaveCSS("color", "rgb(235, 231, 220)");
  // dark is pinned: it survives a reload with no flash of light (theme.js runs in <head>) and a device on light
  await page.reload();
  expect(await page.evaluate(() => localStorage.getItem("id:theme"))).toBe("dark");
  await expect(html).toHaveAttribute("data-theme", "dark");
  await bg("rgb(28, 28, 26)");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  // ⚙ → Theme shows the same choice and can set it back to the device
  await page.click("#settings-btn");
  await expect(page.locator("#s-theme")).toHaveValue("dark");
  await page.selectOption("#s-theme", "auto");
  await expect(html).not.toHaveAttribute("data-theme");
  await bg("rgb(231, 227, 218)");
  await page.keyboard.press("Escape");
  await layersSettled(page);
  // the t key cycles too, with a toast
  await page.locator("#meta").click();
  await page.keyboard.press("t");
  await expect(html).toHaveAttribute("data-theme", "light");
  await expect(page.locator(".toast")).toContainText(/Theme: light/);
  await page.keyboard.press("t");
  await expect(html).toHaveAttribute("data-theme", "dark");
  // "system" follows the device when it changes; a pinned choice does not
  await ctx.setOffline(false);
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(html).toHaveAttribute("data-theme", "dark");
  await page.keyboard.press("t");   // → system
  await expect(html).not.toHaveAttribute("data-theme");
  await expect(html).toHaveAttribute("data-scheme", "dark");
  await bg("rgb(28, 28, 26)");
  expect(await themeColor()).toEqual(["#1c1c1a"]);
  await page.emulateMedia({ colorScheme: "light" });
  await expect(html).toHaveAttribute("data-scheme", "light");
  await bg("rgb(231, 227, 218)");
  expect(await themeColor()).toEqual(["#e7e3da"]);
  // the legal pages share the switch and the saved choice
  await page.keyboard.press("t"); await page.keyboard.press("t");   // → light → dark
  await page.goto("/privacy.html");
  await expect(html).toHaveAttribute("data-theme", "dark");
  await bg("rgb(28, 28, 26)");
  await page.click("#theme-btn");
  await expect(html).not.toHaveAttribute("data-theme");
  await bg("rgb(231, 227, 218)");
  await page.goto("/terms.html");
  await expect(page.locator("#theme-btn")).toBeVisible();
  await expect(html).not.toHaveAttribute("data-theme");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("service worker installs, caches the shell and answers offline", async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  const errors = await open(page);
  // 127.0.0.1 is a secure context, so the worker registers here just as it does on https
  const active = await page.evaluate(() => Promise.race([navigator.serviceWorker.ready.then(r => !!r.active), new Promise(r => setTimeout(() => r(false), 15_000))]));
  expect(active, "service worker active").toBeTruthy();
  // precache: the shell and the feed are in the build cache without a second visit
  await expect.poll(async () => page.evaluate(async () => {
    const keys = await caches.keys(); const c = await caches.open(keys.find(k => k.startsWith("newmusic-") && k !== "newmusic-art") || "");
    // the stylesheet and the theme script are content-hashed by build.mjs: the page says which names this build uses
    const css = document.querySelector('link[rel="stylesheet"]')?.getAttribute("href") || "/style.css";
    const theme = document.querySelector('script[src*="theme."]')?.getAttribute("src") || "/theme.js";
    const need = ["/", css, theme, "/data/feed.json", "/privacy.html", "/manifest.webmanifest"];
    const hits = await Promise.all(need.map(p => c.match(location.origin + p)));
    return hits.filter(Boolean).length;
  }), { timeout: 15_000 }).toBe(6);
  // no install prompt from headless Chromium: the Install button falls back to the how-to sheet, and ⚙ names the build
  await page.click("#install-btn");
  await expect(page.locator("#install-help")).toBeVisible();
  expect(await page.locator("#install-steps li").count()).toBeGreaterThan(0);
  await page.click("#install-later");
  await page.keyboard.press("Escape");
  await expect(page.locator("#install-btn")).toBeHidden();   // "not now" sticks
  await layersSettled(page);
  await page.click("#settings-btn");
  await expect(page.locator("#s-build")).toHaveText(/build [0-9a-f]{6,}/);
  await expect(page.locator("#s-update-btn")).toBeVisible();
  await page.keyboard.press("Escape");
  await layersSettled(page);   // the reload below must not race the history.back() that Escape just queued
  // offline: the controlled page reloads from the cache with the feed intact. "ready" resolves while the worker is
  // still activating, and it claims this page (controller set) from inside its activate step; a navigation handed to
  // a worker that is still activating can be dropped on a slow runner (net::ERR_ABORTED on the reload), so wait
  // until it is fully activated as well as controlling the page before pulling the network
  await expect.poll(() => page.evaluate(() => !!navigator.serviceWorker.controller && navigator.serviceWorker.controller.state === "activated"), { timeout: 15_000 }).toBeTruthy();
  await ctx.setOffline(true);
  await page.reload();
  await expect(page.locator("#meta")).toContainText("candidates", { timeout: 15_000 });
  await expect(page.locator("#offline")).toBeVisible();
  // the Cleanup reports are part of the shell now: answered from the cache too
  expect(await page.evaluate(() => fetch("/data/duplicates.json").then(r => r.ok).catch(() => false))).toBeTruthy();
  await ctx.setOffline(false);
  await expect(page.locator("#offline")).toBeHidden();
  expect(errors.filter(e => !/Failed to load resource|net::ERR_INTERNET_DISCONNECTED/.test(e))).toEqual([]);
  await ctx.close();
});

/** A small catalog.json in the shape discovery/catalog.py writes, made from the committed feed's playable tracks. */
async function catalogFixture() {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const playable = feed.items.filter(i => i.youtube && i.youtube.videoId).slice(0, 40);
  const years = {};
  const items = playable.map((i, n) => {
    const year = n % 5 === 0 ? null : 1995 + (n % 20);
    if (year) years[year] = { playlist: 30 + n, candidates: (years[year]?.candidates || 0) + 1 };
    // every year fact is the fixture's own: a reissue in the committed feed ("originally 2004") must not leak into it
    return { ...i, id: "cat" + i.id, year, year_source: year ? "musicbrainz-search" : "unknown", year_confidence: year ? "high" : "low", original_year: null, backfill: false, year_evidence: [], release_date: null, first_seen: feed.generated_at.slice(0, 10),
      sources: n % 3 ? ["lastfm:top tracks"] : ["lastfm:loved", "lastfm:artist top"], plays: 200 - n, loved: n % 3 === 0, score: 8 - n / 10, reasons: [`${200 - n} plays`] };
  });
  return { generated_at: feed.generated_at, candidates: 500, count: items.length, undated: items.filter(i => !i.year).length, sources: ["lastfm:artist top", "lastfm:loved", "lastfm:top tracks"], years, items };
}

test("the Catalog tab: earlier years with a year select, or a note until the first build", async ({ browser }) => {
  // the service worker would answer data/catalog.json itself, past the route below: keep it out of this test
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  const page = await ctx.newPage();
  // before the daily job has ever built one, the tab explains itself instead of failing
  // before the first Catalog build there is no catalog.json: the tab says so (the served site may well have one by now)
  await page.route("**/data/catalog.json", r => r.fulfill({ status: 404, body: "" }));
  let errors = await open(page);
  await page.click(".tab[data-view=catalog]");
  await expect(page.locator("#empty")).toContainText("No catalog yet");
  await page.unroute("**/data/catalog.json");
  expect(errors).toEqual([]);
  // with a catalog: cards, Last.fm source chips, and the year select narrows the list
  const cat = await catalogFixture();
  await page.route("**/data/catalog.json", route => route.fulfill({ json: cat }));
  errors = await open(page, "/?view=catalog");
  const cards = page.locator("#list .card");
  await expect.poll(() => cards.count()).toBe(cat.count);
  await expect(page.locator("#count-catalog")).toHaveText(String(cat.count));
  await expect(page.locator("#sources label").first()).toContainText(/Your artists|Loved|Most played/);
  await expect(page.locator("#cat-year")).toBeVisible();
  await expect(page.locator("#sort")).toBeHidden();
  await expect(cards.first().locator(".reasons")).toContainText("plays");
  const year = Object.keys(cat.years)[0];
  await page.selectOption("#cat-year", year);
  await expect.poll(() => cards.count()).toBe(cat.years[year].candidates);
  await expect(cards.first().locator(".yearbadge")).toContainText(year);
  await page.selectOption("#cat-year", "?");
  await expect.poll(() => cards.count()).toBe(cat.undated);
  await expect(cards.first().locator(".yearbadge")).toHaveText("year unknown");
  // back to the feed: the feed's own chips and sort return
  await page.click(".tab[data-view=feed]");
  await expect(page.locator("#sort")).toBeVisible();
  await expect(page.locator("#cat-year")).toBeHidden();
  await expect(page.locator("#sources label").first()).not.toContainText(/Most played/);
  expect(errors).toEqual([]);
  await ctx.close();
});

test("find year: an undated catalog card asks MusicBrainz and fills its year select", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const base = feed.items.find(i => i.youtube && i.youtube.videoId);
  const item = { ...base, id: "cat-undated", artist: "Chromeo", title: "Night By Night", display_title: "Night By Night", display: "Chromeo - Night By Night", year: null, year_source: "unknown", year_confidence: "low", backfill: false, year_evidence: [], release_date: null, sources: ["lastfm:top tracks"], plays: 120, loved: false, score: 5, reasons: ["120 plays"] };
  const cat = { generated_at: feed.generated_at, candidates: 1, count: 1, undated: 1, pending: 3, sources: ["lastfm:top tracks"], years: { 2010: { playlist: 5, candidates: 0 } }, items: [item] };
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.addInitScript(([hash]) => { localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash })); }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  await page.route("**/data/catalog.json", r => r.fulfill({ json: cat }));
  await page.route("https://musicbrainz.org/ws/2/recording*", r => r.fulfill({ json: { recordings: [
    { title: "Night By Night", "artist-credit": [{ name: "Chromeo" }], releases: [
      { title: "Business Casual", date: "2010-09-14", "release-group": { "primary-type": "Album", "first-release-date": "2010-09-14" } },
      { title: "Night By Night (Remixes)", date: "2010-06-01", "release-group": { "primary-type": "Single", "secondary-types": ["Remix"], "first-release-date": "2010-06-01" } },
      { title: "Now That's What I Call Indie", date: "2011-01-01", "release-group": { "primary-type": "Album", "secondary-types": ["Compilation"], "first-release-date": "2011-01-01" } }] },
    { title: "Night By Night", "artist-credit": [{ name: "Somebody Else" }], releases: [{ title: "Other", date: "1999-01-01", "release-group": { "first-release-date": "1999-01-01" } }] },
  ] } }));
  const errors = await open(page, "/?view=catalog");
  const card = page.locator('.card[data-id="cat-undated"]');
  await expect(card).toBeVisible();
  await expect(card.locator(".yearbadge")).toHaveText("year unknown");
  await expect(card.locator("a", { hasText: "discogs" })).toHaveAttribute("href", /discogs\.com\/search/);
  await expect(page.locator("#cat-year option").first()).toContainText("3 more being dated");
  await card.locator(".find-year").click();
  await expect(card.locator(".year")).toHaveValue("2010");          // the album, not the remix single, not the compilation, not the other artist
  await expect(card.locator(".yearbadge")).toHaveText("2010 · MusicBrainz");
  await expect(card.locator(".find-year")).toHaveText("2010 (1 release)");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("find year on a remix takes the remix's own release, never its original's", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const base = feed.items.find(i => i.youtube && i.youtube.videoId);
  const title = "Blue Monday (Purple Disco Machine Remix)";
  const item = { ...base, id: "cat-remix", artist: "New Order", title: "Blue Monday", display_title: title, display: `New Order - ${title}`, year: null, year_source: "unknown", year_confidence: "low", original_year: null, reissue_year: null, year_evidence: [], release_date: null, sources: ["lastfm:top tracks"], plays: 12, loved: false, score: 5, reasons: [] };
  const cat = { generated_at: feed.generated_at, candidates: 1, count: 1, undated: 1, pending: 0, sources: ["lastfm:top tracks"], years: {}, items: [item] };
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.addInitScript(([hash]) => { localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash })); }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  await page.route("**/data/catalog.json", r => r.fulfill({ json: cat }));
  // MusicBrainz lists the original too, files the remix in the 1983 single's group, and knows a promo of it from the year before
  const group = { "primary-type": "Single", "first-release-date": "1983-03-07" };
  await page.route("https://musicbrainz.org/ws/2/recording*", r => r.fulfill({ json: { recordings: [
    { title: "Blue Monday", "artist-credit": [{ name: "New Order" }], releases: [{ title: "Blue Monday", date: "1983-03-07", status: "Official", "release-group": group }] },
    { title, "artist-credit": [{ name: "New Order" }], releases: [
      { title: "Blue Monday (promo)", date: "2025-11-01", status: "Promotion", "release-group": group },
      { title: "Blue Monday (Remixes)", date: "2026-12-18", status: "Official", "release-group": { ...group, "secondary-types": ["Remix"] } }] },
  ] } }));
  const errors = await open(page, "/?view=catalog");
  const card = page.locator('.card[data-id="cat-remix"]');
  await card.locator(".find-year").click();
  await expect(card.locator(".year")).toHaveValue("2026");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("the feed opens newest official release first, and its shortlist keeps the day's shares", async ({ page }) => {
  // a browser that saved the old defaults (by score, older songs hidden) gets the new ones once
  await page.addInitScript(() => { if (!localStorage.getItem("seeded")) { localStorage.setItem("seeded", "1"); localStorage.setItem("id:filters", JSON.stringify({ sort: "score", onlyRecent: true, shortlist: true })); } });
  const day = 86400e3, iso = n => new Date(Date.now() - n * day).toISOString().slice(0, 10);
  await page.route("**/data/feed.json", async r => {
    const j = await (await r.fetch()).json();
    const base = j.items.find(i => i.youtube && i.youtube.videoId);
    // 200 cards, 25 / 25 / 15 / 35%; the older ones score highest, and `rank` deals them as the build does
    const mix = n => { const k = n % 20; return k < 5 ? ["2w", iso(n % 14)] : k < 10 ? ["3m", iso(15 + n % 70)] : k < 13 ? ["1y", iso(100 + n)] : ["older", n % 2 ? "2011" : iso(600 + n)]; };
    j.items = Array.from({ length: 200 }, (_, n) => { const [tier, release_date] = mix(n); return { ...base, id: `c${n}`, artist: `Act ${n}`, title: `Song ${n}`, display_title: `Song ${n}`, date_kind: undefined, release_date, date_source: "Deezer", date_confidence: "high", year: Number(release_date.slice(0, 4)), tier, rank: n + 1, score: tier === "older" ? 9 : 1, sources: ["deezer"], youtube: { ...base.youtube, videoId: `v${n}` } }; });
    j.count = 200;
    j.recency = { enabled: true, kept: true, short: false, undated: 7, shares: [{ id: "2w", days: 14, target: 0.25, count: 50, share: 0.25 }, { id: "3m", days: 92, target: 0.5, count: 50, share: 0.5 }, { id: "1y", days: 365, target: 0.65, count: 30, share: 0.65 }, { id: "older", days: null, target: 1, count: 70, share: 1 }] };
    await r.fulfill({ json: j });
  });
  const errors = await open(page);
  await expect(page.locator("#meta")).toContainText("25% from the last 2 weeks, 50% from the last 3 months, 65% from the last year");
  await expect(page.locator("#meta")).toContainText("7 wait for a confirmed release date");
  await expect(page.locator("#sort")).toHaveValue("date");
  const ids = await page.locator("#list .card").evaluateAll(els => els.map(e => Number(e.dataset.id.slice(1))));
  expect(ids.length).toBe(60);
  expect(Math.max(...ids)).toBe(59);                                            // the sixty the build ranks first …
  const key = n => { const k = n % 20; return k < 5 ? iso(n % 14) : k < 10 ? iso(15 + n % 70) : k < 13 ? iso(100 + n) : n % 2 ? "2011-01-01" : iso(600 + n); };
  const dates = ids.map(key);
  expect(dates).toEqual([...dates].sort().reverse());                           // … in the order of their release dates
  expect(dates.filter(d => d >= iso(14)).length).toBe(15);
  await expect(page.locator("#list .card .date").first()).toHaveText(new Date(`${dates[0]}T12:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }));
  await expect(page.locator("#list .card .date").first()).toHaveAttribute("title", /official release date: .* · Deezer ✓/);
  await page.check("#only-recent");
  await expect.poll(() => page.locator("#list .card").count()).toBe(60);
  expect(Number(await page.locator("#count-feed").innerText())).toBe(130);
  expect(errors).toEqual([]);
});

test("the Cleanup tab: the duplicate report, filters, and the bulk button once a year is chosen", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  test.skip(!feed.youtube.duplicates_count, "the committed feed reports no duplicates");
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.addInitScript(([hash]) => { localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash })); }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  // the committed report is whatever the last nightly clean-up left: it may hold no "same video twice in a year" at
  // all (the first real run removed every one, 2026-11-30), so the test brings one of its own for that view
  const yx = Object.keys(feed.youtube.playlists).filter(k => k < String(new Date().getFullYear())).sort().reverse()[0];
  await page.route("**/data/duplicates.json", async r => {
    const j = await (await r.fetch()).json();
    const e = position => ({ year: yx, playlistId: feed.youtube.playlists[yx], videoId: "twiceVid001", position, title: "Twice", edition: "original", label: "", videoType: "MUSIC_VIDEO_TYPE_ATV" });
    j.duplicates.unshift({ key: "test-twice", artist: "Test Artist", title: "Twice", kind: "same-video", kinds: ["same-video"], years: [yx], count: 2, uploads: 1, editions: ["original"], entries: [e(3), e(9)] });
    await r.fulfill({ json: j });
  });
  const errors = await open(page);
  const tab = page.locator(".tab[data-view=cleanup]");
  await expect(tab).toBeVisible();
  // the pill counts every open item: duplicated songs, rows that will not stream here, rows filed as the video
  await expect(page.locator("#count-cleanup")).toHaveText(String(feed.youtube.duplicates_count + (feed.youtube.unavailable_count || 0) + (feed.youtube.video_count || 0)));
  await tab.click();
  await expect(page.locator("#cleanup")).toBeVisible();
  await expect(page.locator("#list .card")).toHaveCount(0);
  await expect(page.locator("#filters")).toBeHidden();
  await expect(page.locator("#cl-summary")).toContainText(`${feed.youtube.duplicates_count} duplicated songs`);
  await expect(page.locator("#cl-quota")).toContainText("removals possible today");
  await expect(page.locator("#cl-dupe-kinds")).toContainText(/extra copy|two years|several uploads|versions/);
  await expect.poll(() => page.locator("#cl-dupes .dupe").count()).toBeGreaterThan(10);
  await expect(page.locator("#cl-dupe-shown")).toContainText(/\d+ songs/);
  // every song lays out its copies as rows: a keep radio, a thumbnail that plays, the year, the edition, the actions
  // (a song whose copies are two rows: the same video twice in one year folds into one ×2 row)
  const song = page.locator("#cl-dupes .dupe").filter({ has: page.locator(".drow + .drow") }).first();
  await expect(song.locator(".flag").first()).toBeVisible();
  expect(await song.locator(".drow").count()).toBeGreaterThan(1);
  const row = song.locator(".drow").first();
  await expect(row.locator(".keep")).toBeVisible();
  await expect(row.locator(".dthumb img")).toHaveAttribute("src", /i\.ytimg\.com\/vi\//);
  await expect(row.locator(".ded")).toBeVisible();
  await expect(row.locator("button[data-fix=one]")).toBeVisible();
  await expect(row.locator(".dmove option").first()).toHaveText("move to…");
  // choosing a copy arms "keep the chosen copy"; nothing is sent until that is pressed and confirmed
  await expect(song.locator("button[data-act=keep]")).toBeDisabled();
  await row.locator(".keep").check();
  await expect(song.locator("button[data-act=keep]")).toBeEnabled();
  await expect(song.locator("button[data-act=details]")).toHaveText("look up the copies");
  await expect(page.locator("#cl-dupe-lookup")).toBeVisible();
  // a same-video duplicate offers to keep one of its copies; the bulk button waits for a kind and a year
  await expect(page.locator("#cl-dupe-bulk")).toBeHidden();
  await page.selectOption("#cl-dupe-kind", "same-video");
  await expect(page.locator("#cl-dupes .dupe .flag.same-video").first()).toBeVisible();
  const year = await page.locator("#cl-dupes .dupe button[data-fix=extra]").first().getAttribute("data-year");   // a year that has an extra copy
  await page.selectOption("#cl-dupe-yr", year);
  await expect(page.locator("#cl-dupe-bulk")).toBeVisible();
  await expect(page.locator("#cl-dupe-bulk")).toContainText(`extra copies in ${year}`);
  await expect(page.locator("#cl-dupes .dupe button[data-fix=extra]").first()).toBeVisible();
  await expect(page.locator("#cl-dupes .dupe button[data-fix=extra]").first()).toContainText("keep one of ×");
  // the other views: two editions of a song show both edition tags; the sort menu reorders; the filter narrows by title
  await page.selectOption("#cl-dupe-yr", "");
  await page.selectOption("#cl-dupe-kind", "versions");
  await expect(page.locator("#cl-dupe-bulk")).toBeHidden();
  const versions = page.locator("#cl-dupes .dupe").first();
  expect(new Set(await versions.locator(".drow .ded").allTextContents()).size).toBeGreaterThan(1);
  await page.selectOption("#cl-dupe-sort", "artist");
  const artists = await page.locator("#cl-dupes .dupe .dname b").allTextContents();
  expect(artists.slice(0, 5)).toEqual([...artists.slice(0, 5)].sort((a, b) => a.localeCompare(b)));
  await page.fill("#cl-dupe-q", "zzzz-no-such-song");
  await expect(page.locator("#cl-dupes")).toContainText("nothing matches");
  await page.fill("#cl-dupe-q", "");
  // "looks fine" dismisses a song without a request; it moves to the dismissed view, the pill drops, and reopen brings it back
  await page.selectOption("#cl-dupe-kind", "");
  const before = Number(await page.locator("#count-cleanup").textContent());
  const first = page.locator("#cl-dupes .dupe").first(); const key = await first.getAttribute("data-key");
  await first.locator("button[data-act=ok]").click();
  await expect(page.locator(`#cl-dupes .dupe[data-key="${key}"]`)).toHaveCount(0);
  await expect(page.locator("#count-cleanup")).toHaveText(String(before - 1));
  await expect(page.locator(".toast")).toContainText("Dismissed");
  await page.selectOption("#cl-dupe-kind", "dismissed");
  await expect(page.locator(`#cl-dupes .dupe[data-key="${key}"]`)).toHaveClass(/dismissed/);
  await page.locator(`#cl-dupes .dupe[data-key="${key}"] button[data-act=reopen]`).click();
  await expect(page.locator(`#cl-dupes .dupe[data-key="${key}"]`)).toHaveCount(0);
  await expect(page.locator("#count-cleanup")).toHaveText(String(before));
  expect(JSON.parse(await page.evaluate(() => localStorage.getItem("id:settings") || "{}")).dupesDone).toEqual([]);
  // the live scan and the audit have their own year menus, filled from the feed's years
  expect(await page.locator("#cl-dupe-year option").count()).toBeGreaterThan(10);
  expect(await page.locator("#cl-audit-year option").count()).toBeGreaterThan(10);
  await expect(page.locator("#cl-audit-summary")).toContainText("Nothing audited on this device yet");
  // Settings points here too
  await page.click("#settings-btn");
  await expect(page.locator("#s-dupes-summary")).toContainText("duplicated songs");
  await page.click("#s-cleanup");
  await expect(page.locator("#settings")).toBeHidden();
  await expect(page.locator("#cleanup")).toBeVisible();
  expect(errors).toEqual([]);
  await ctx.close();
});

test("Cleanup: a song's copies can be looked up, played in place, kept, removed or moved — each a verified, tapped request", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const y1 = Object.keys(feed.youtube.playlists).sort().reverse()[0], y0 = String(Number(y1) - 1);
  test.skip(!feed.youtube.playlists[y0], "the committed feed pins fewer than two year playlists");
  const P = feed.youtube.playlists;
  // one song, three copies: the audio track filed twice in y1 and once in y0, and the official video in y1 — verified as y0
  const report = { version: 2, checked_at: new Date().toISOString(), count: 1, kinds: { "same-video": 1, "cross-year": 1, "same-song": 1 }, duplicates: [{
    key: "song1", artist: "Roosevelt", title: "Lovers", kind: "same-video", kinds: ["same-video", "cross-year", "same-song"], years: [y1, y0], count: 4, uploads: 2, editions: ["original"], verified_year: Number(y0), verified_source: "MusicBrainz recording", verified_strength: "strong", verified_current: true,
    entries: [{ year: y1, playlistId: P[y1], videoId: "audioA", position: 10, title: "Lovers", edition: "original", label: "", album: "Roosevelt", duration: 241, videoType: "MUSIC_VIDEO_TYPE_ATV" },
      { year: y1, playlistId: P[y1], videoId: "audioA", position: 40, title: "Lovers", edition: "original", label: "" },
      { year: y1, playlistId: P[y1], videoId: "videoB", position: 41, title: "Lovers (Official Video)", edition: "original", label: "Official Video", videoType: "MUSIC_VIDEO_TYPE_OMV" },
      { year: y0, playlistId: P[y0], videoId: "audioA", position: 3, title: "Lovers", edition: "original", label: "" }] }] };
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(([hash]) => {
    if (window !== window.top) return;   // the in-place player's frame: no storage of its own to set
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now(), deck: false }));
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  page.on("dialog", d => d.accept());
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); Object.assign(j.youtube, { duplicates_count: 1, duplicates_kinds: report.kinds, unavailable_count: 0, video_count: 0 }); await r.fulfill({ json: j }); });
  await page.route("**/data/duplicates.json", r => r.fulfill({ json: report }));
  const calls = [];
  // the playlists as YouTube would answer for them: two items of audioA in y1, one in y0, one of videoB in y1 — kept in step with every add and delete
  const held = { [`${P[y1]}|audioA`]: ["PLI-a1", "PLI-a2"], [`${P[y1]}|videoB`]: ["PLI-b1"], [`${P[y0]}|audioA`]: ["PLI-a0"] };
  const parse = t => { try { return JSON.parse(t || ""); } catch { return t; } };
  await page.route("https://www.googleapis.com/**", async route => {
    const req = route.request(); const u = new URL(req.url()); const params = Object.fromEntries(u.searchParams);
    const body = parse(req.postData()); calls.push({ method: req.method(), path: u.pathname, params, body });
    if (u.pathname.startsWith("/drive/") || u.pathname.startsWith("/upload/")) return route.fulfill({ json: { files: [], id: "drive-1" } });
    if (u.pathname === "/youtube/v3/videos") return route.fulfill({ json: { items: [
      { id: "audioA", snippet: { title: "Lovers", channelTitle: "Roosevelt - Topic", publishedAt: "2016-08-01T00:00:00Z" }, contentDetails: { duration: "PT4M1S" }, statistics: { viewCount: "1200000" }, status: { embeddable: true, uploadStatus: "processed" } },
      { id: "videoB", snippet: { title: "Roosevelt - Lovers (Official Video)", channelTitle: "Roosevelt", publishedAt: "2016-07-20T00:00:00Z" }, contentDetails: { duration: "PT4M20S", regionRestriction: { blocked: ["US"] } }, statistics: { viewCount: "300000" }, status: { embeddable: true, uploadStatus: "processed" } }] } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET") return route.fulfill({ json: { items: (held[`${params.playlistId}|${params.videoId}`] || []).map(id => ({ id })) } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "POST") { const k = `${body.snippet.playlistId}|${body.snippet.resourceId.videoId}`; (held[k] = held[k] || []).push("PLI-new"); return route.fulfill({ json: { id: "PLI-new" } }); }
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "DELETE") { for (const k of Object.keys(held)) held[k] = held[k].filter(id => id !== params.id); return route.fulfill({ status: 204, body: "" }); }
    return route.fulfill({ status: 404, json: { error: { message: "unexpected " + u.pathname } } });
  });
  await page.goto("/index.html?view=cleanup");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator("#cleanup")).toBeVisible();
  const song = page.locator('#cl-dupes .dupe[data-key="song1"]');
  await expect(song).toBeVisible();
  await expect(song.locator(".flag")).toHaveText(["extra copy", "two years", "several uploads"]);
  await expect(song.locator("span.verified")).toContainText(`earliest release ${y0} ✓`);
  await expect(song.locator(".drow")).toHaveCount(3);              // the two y1 rows of audioA fold into one ×2 row
  const a1 = song.locator(`.drow[data-vid=audioA][data-year="${y1}"]`), b1 = song.locator(`.drow[data-vid=videoB]`), a0 = song.locator(`.drow[data-vid=audioA][data-year="${y0}"]`);
  await expect(a1).toHaveClass(/wrong/); await expect(a0).not.toHaveClass(/wrong/);   // the catalogues say y0
  await expect(a1.locator(".dmeta")).toContainText("4:01 · audio track · Roosevelt · #11, #41 · ×2 copies");
  await expect(a1.locator("button[data-fix=extra]")).toHaveText("keep one of ×2");
  await expect(b1.locator(".dlabel")).toHaveText("Official Video");
  await expect(a1.locator(`.dmove option[value="${y0}"]`)).toHaveText(`${y0} ✓ verified`);
  await expect(song.locator("button[data-act=moveall]")).toHaveCount(0);   // one copy already sits in the verified year
  // look up the copies: one videos.list for both uploads, then the rows say what YouTube knows
  await song.locator("button[data-act=details]").click();
  await expect(b1.locator(".dmeta")).toContainText("4:20 · Roosevelt · 300K views · uploaded 2016-07 · #42 · ✗ blocked here");
  await expect(b1).toHaveClass(/dead/);
  await expect(a1.locator(".dmeta")).toContainText("1.2M views");
  expect(calls.filter(c => c.path === "/youtube/v3/videos").map(c => c.params.id)).toEqual(["audioA,videoB"]);
  await expect(song.locator("button[data-act=details]")).toHaveCount(0);
  // play in place: an embedded player under the song, the row lit; the same button closes it
  await b1.locator("button[data-act=play]").click();
  await expect(song.locator(".dupe-player iframe")).toHaveAttribute("src", /youtube-nocookie\.com\/embed\/videoB/);
  await expect(b1).toHaveClass(/playing/);
  await b1.locator("button[data-act=play]").click();
  await expect(song.locator(".dupe-player iframe")).toHaveCount(0);
  // keep one of ×2: verify which items hold the video (1 unit), delete the second only
  await a1.locator("button[data-fix=extra]").click();
  await expect(a1.locator(".dmeta")).not.toContainText("×2 copies");
  expect(calls.filter(c => c.method === "DELETE").map(c => c.params.id)).toEqual(["PLI-a2"]);
  await expect(song.locator(".flag")).toHaveText(["two years", "several uploads"]);   // the extra copy is solved, the rest remains
  // move the video copy to the verified year: verify the target does not hold it, add it there, remove it here
  await b1.locator(".dmove").selectOption(y0);
  await expect(song.locator(`.drow[data-vid=videoB][data-year="${y0}"] .dmeta`)).toContainText("moved here just now");
  const add = calls.find(c => c.method === "POST");
  expect(add.body.snippet.playlistId).toBe(P[y0]); expect(add.body.snippet.resourceId.videoId).toBe("videoB");
  expect(calls.filter(c => c.method === "DELETE").map(c => c.params.id)).toEqual(["PLI-a2", "PLI-b1"]);
  await expect(song.locator(".flag")).toHaveText(["two years", "several uploads"]);   // the audio track is still in both years; y0 now holds two uploads
  // keep the chosen copy: the y0 audio track stays, the y1 copy and the video just moved both go (a verify and a delete each)
  await a0.locator(".keep").check();
  await song.locator("button[data-act=keep]").click();
  await expect(page.locator(".toast")).toContainText("Kept one · removed 2");
  expect(calls.filter(c => c.method === "DELETE").map(c => c.params.id)).toEqual(["PLI-a2", "PLI-b1", "PLI-a1", "PLI-new"]);
  await expect(song).toHaveCount(0);   // one copy left, in the verified year: nothing left to solve, the song leaves the list
  await expect(page.locator("#count-cleanup")).toHaveText("0");
  // the marks that remember all this travel with the ratings
  const done = JSON.parse(await page.evaluate(() => localStorage.getItem("id:settings") || "{}")).dupesDone;
  expect(done).toEqual([`song1|${P[y1]}|audioA|one`, `song1|${P[y1]}|videoB|gone`, `song1|${P[y0]}|videoB|in|${y0}`, `song1|${P[y1]}|audioA|gone`, `song1|${P[y0]}|videoB|gone`]);
  expect(errors).toEqual([]);
  await ctx.close();
});

test("Cleanup: an extra copy YouTube does not hold is confirmed against the whole playlist, then cleared; one the quick lookup missed is still removed", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  // not this year's (the Feed reads that one by itself), and not next year's either once that is pinned (2027 was, 2026-11-30)
  const y = Object.keys(feed.youtube.playlists).filter(k => k < String(new Date().getFullYear())).sort().reverse()[0]; const pid = feed.youtube.playlists[y];
  const e = (vid, position) => ({ year: y, playlistId: pid, videoId: vid, position, title: vid, edition: "original", label: "", videoType: "MUSIC_VIDEO_TYPE_ATV" });
  // ghost: the build read one playlist item twice; hidden: really added twice, but the videoId lookup answers with one
  const report = { version: 2, checked_at: new Date().toISOString(), count: 2, kinds: { "same-video": 2 }, duplicates: [
    { key: "ghost", artist: "The Swiss", title: "ghostC", kind: "same-video", kinds: ["same-video"], years: [y], count: 2, uploads: 1, editions: ["original"], entries: [e("ghostC", 104), e("ghostC", 835)] },
    { key: "hidden", artist: "STRFKR", title: "hiddenD", kind: "same-video", kinds: ["same-video"], years: [y], count: 2, uploads: 1, editions: ["original"], entries: [e("hiddenD", 518), e("hiddenD", 951)] }] };
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(([hash]) => {
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now(), deck: false }));
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  page.on("dialog", d => d.accept());
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); Object.assign(j.youtube, { duplicates_count: 2, duplicates_kinds: report.kinds, unavailable_count: 0, video_count: 0 }); await r.fulfill({ json: j }); });
  await page.route("**/data/duplicates.json", r => r.fulfill({ json: report }));
  const calls = [];
  let items = [["PLI-c1", "ghostC"], ["PLI-d1", "hiddenD"], ["PLI-d2", "hiddenD"]];
  await page.route("https://www.googleapis.com/**", async route => {
    const req = route.request(); const u = new URL(req.url()); const params = Object.fromEntries(u.searchParams);
    calls.push({ method: req.method(), path: u.pathname, params });
    if (u.pathname.startsWith("/drive/") || u.pathname.startsWith("/upload/")) return route.fulfill({ json: { files: [], id: "drive-1" } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET" && params.videoId) return route.fulfill({ json: { items: items.filter(([, v]) => v === params.videoId).slice(0, 1).map(([id]) => ({ id })) } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET") return route.fulfill({ json: { items: items.map(([id, v]) => ({ id, snippet: { resourceId: { videoId: v } } })) } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "DELETE") { items = items.filter(([id]) => id !== params.id); return route.fulfill({ status: 204, body: "" }); }
    return route.fulfill({ status: 404, json: { error: { message: "unexpected " + u.pathname } } });
  });
  await page.goto("/index.html?view=cleanup");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  const ghost = page.locator('#cl-dupes .dupe[data-key="ghost"]'), hidden = page.locator('#cl-dupes .dupe[data-key="hidden"]');
  await expect(ghost).toBeVisible(); await expect(hidden).toBeVisible();
  await ghost.locator("button[data-fix=extra]").click();
  await expect(page.locator(".toast")).toContainText("YouTube holds just one copy");
  await expect(ghost).toHaveCount(0);                                                  // cleared, nothing deleted
  expect(calls.filter(c => c.method === "DELETE")).toHaveLength(0);
  expect(calls.filter(c => c.method === "GET" && c.path === "/youtube/v3/playlistItems" && c.params.playlistId === pid && !c.params.videoId)).toHaveLength(1);   // the whole playlist, read once
  await hidden.locator("button[data-fix=extra]").click();
  await expect(hidden).toHaveCount(0);
  expect(calls.filter(c => c.method === "DELETE").map(c => c.params.id)).toEqual(["PLI-d2"]);   // the second copy goes, the first stays
  expect(calls.filter(c => c.method === "GET" && c.path === "/youtube/v3/playlistItems" && c.params.playlistId === pid && !c.params.videoId)).toHaveLength(1);   // the reading was reused
  expect(errors).toEqual([]);
  await ctx.close();
});

test("Cleanup: auto-clean spends what the Feed leaves of the day's quota — best copy of each take kept, two takes left alone, recommended swaps taken — and leaves the rest for another day", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const ys = Object.keys(feed.youtube.playlists).sort().reverse(); const ya = ys[1], yb = ys[2];
  test.skip(!yb, "the committed feed pins fewer than three year playlists");
  const P = feed.youtube.playlists;
  const e = (year, videoId, position, title, extra = {}) => ({ year, playlistId: P[year], videoId, position, title, edition: "original", label: "", videoType: "MUSIC_VIDEO_TYPE_ATV", ...extra });
  const report = { version: 2, checked_at: new Date().toISOString(), count: 4, kinds: { "same-video": 1, "cross-year": 1, versions: 1, "same-song": 1 }, duplicates: [
    { key: "songX", artist: "Jungle", title: "Busy Earnin'", kind: "same-video", kinds: ["same-video"], years: [ya], count: 2, uploads: 1, editions: ["original"], entries: [e(ya, "vidE", 5, "Busy Earnin'"), e(ya, "vidE", 9, "Busy Earnin'")] },
    { key: "songZ", artist: "Röyksopp", title: "Running to the Sea", kind: "versions", kinds: ["versions"], years: [ya, yb], count: 2, uploads: 2, editions: ["original", "remix"], entries: [e(ya, "vidO", 3, "Running to the Sea"), e(yb, "vidR", 7, "Running to the Sea (Seth Troxler Remix)", { edition: "remix", label: "Seth Troxler Remix" })] },
    { key: "songY", artist: "Phoenix", title: "Lisztomania", kind: "cross-year", kinds: ["cross-year"], years: [ya, yb], count: 2, uploads: 1, editions: ["original"], verified_year: Number(yb), verified_source: "MusicBrainz recording", verified_strength: "strong", verified_current: true, entries: [e(ya, "vidC", 11, "Lisztomania"), e(yb, "vidC", 2, "Lisztomania")] },
    { key: "songW", artist: "Roosevelt", title: "Lovers", kind: "same-song", kinds: ["same-song"], years: [ya], count: 2, uploads: 2, editions: ["original"], entries: [e(ya, "vidA", 20, "Lovers"), e(ya, "vidV", 21, "Lovers (Official Video)", { label: "Official Video", videoType: "MUSIC_VIDEO_TYPE_OMV" })] }] };
  const unavailable = { rows: [
    { year: yb, playlistId: P[yb], videoId: "vidQ", position: 4, artist: "Caribou", title: "Home", why: "video", pending: false, alt: { videoId: "audQ", title: "Home", videoType: "MUSIC_VIDEO_TYPE_ATV" } },
    { year: ya, playlistId: P[ya], videoId: "vidD", position: 8, artist: "Tame Impala", title: "Borderline", why: "blocked", pending: false, alt: { videoId: "altD", title: "Borderline", videoType: "MUSIC_VIDEO_TYPE_ATV" } },
    { year: ya, playlistId: P[ya], videoId: "vidN", position: 30, artist: "Nobody", title: "Nothing", why: "blocked", pending: false, alt: null }] };
  const limit = Number(feed.youtube.daily_quota) || 60000;
  // what is left after the reserve: the lookup (1), the trim (51), the video swap (102), two removals (51 each) and 71 spare — not the dead-track swap (102)
  const used = limit - (500 + 1 + 51 + 102 + 102 + 51 + 20);
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(([hash, used]) => {
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now(), deck: false }));
    localStorage.setItem("id:quota", JSON.stringify({ day: new Date().toLocaleDateString("en-CA", { timeZone: "America/Los_Angeles" }), units: used }));
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0], used]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  page.on("dialog", d => d.accept());
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); Object.assign(j.youtube, { duplicates_count: 4, duplicates_kinds: report.kinds, unavailable_count: 2, video_count: 1 }); await r.fulfill({ json: j }); });
  await page.route("**/data/duplicates.json", r => r.fulfill({ json: report }));
  await page.route("**/data/unavailable.json", r => r.fulfill({ json: unavailable }));
  // the quota left is this test's own: the committed nightly report's spend for today would count against it
  await page.route("**/data/cleanup.json", r => r.fulfill({ status: 404, body: "" }));
  const calls = [];
  const held = { [`${P[ya]}|vidE`]: ["PLI-e1", "PLI-e2"], [`${P[ya]}|vidC`]: ["PLI-c1"], [`${P[yb]}|vidC`]: ["PLI-c0"], [`${P[ya]}|vidA`]: ["PLI-a"], [`${P[ya]}|vidV`]: ["PLI-v"], [`${P[yb]}|vidQ`]: ["PLI-q"], [`${P[ya]}|vidD`]: ["PLI-d"] };
  const parse = t => { try { return JSON.parse(t || ""); } catch { return t; } };
  await page.route("https://www.googleapis.com/**", async route => {
    const req = route.request(); const u = new URL(req.url()); const params = Object.fromEntries(u.searchParams);
    const body = parse(req.postData()); calls.push({ method: req.method(), path: u.pathname, params, body });
    if (u.pathname.startsWith("/drive/") || u.pathname.startsWith("/upload/")) return route.fulfill({ json: { files: [], id: "drive-1" } });
    if (u.pathname === "/youtube/v3/videos") return route.fulfill({ json: { items: params.id.split(",").map(id => ({ id, snippet: { title: id, channelTitle: id === "vidV" ? "Roosevelt" : "Artist - Topic" }, contentDetails: { duration: "PT4M" }, statistics: { viewCount: "10" }, status: { embeddable: true, uploadStatus: "processed" } })) } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET") return route.fulfill({ json: { items: params.videoId ? (held[`${params.playlistId}|${params.videoId}`] || []).map(id => ({ id })) : [] } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "POST") { const k = `${body.snippet.playlistId}|${body.snippet.resourceId.videoId}`; (held[k] = held[k] || []).push("PLI-new-" + body.snippet.resourceId.videoId); return route.fulfill({ json: { id: "PLI-new-" + body.snippet.resourceId.videoId } }); }
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "DELETE") { for (const k of Object.keys(held)) held[k] = held[k].filter(id => id !== params.id); return route.fulfill({ status: 204, body: "" }); }
    return route.fulfill({ status: 404, json: { error: { message: "unexpected " + u.pathname } } });
  });
  await page.goto("/index.html?view=cleanup");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator("#cl-auto")).toBeVisible();
  // the safe fixes are on, the destructive ones off; the plan is costed against what is left after the Feed's reserve
  await expect(page.locator('#cl-auto input[data-opt="dupes"]')).toBeChecked();
  await expect(page.locator('#cl-auto input[data-opt="dead"]')).not.toBeChecked();
  await expect(page.locator("#cl-auto-est")).toContainText("5 fixes");   // the original and its remix are two takes: nothing to fix, nothing to mark
  // what the plan leaves out says why: the dead track with no replacement waits for the opt-in removal
  await expect(page.locator("#cl-auto-est")).toContainText("Not in the plan: 1 dead tracks with no replacement");
  await expect(page.locator("#cl-auto-go")).toHaveText("Use what's left today: 4 of 5 fixes");
  await page.click("#cl-auto-preview");
  await expect(page.locator("#cl-auto-plan")).toContainText("1 extra copies trimmed");
  await expect(page.locator("#cl-auto-plan")).not.toContainText("Röyksopp");
  await expect(page.locator("#cl-auto-plan li.later")).toContainText("Tame Impala - Borderline");
  await page.click("#cl-auto-go");
  await expect(page.locator("#cl-auto-status")).toContainText("left for another day", { timeout: 15_000 });
  await expect(page.locator("#cl-auto-status")).toContainText("1 extra copies trimmed · 1 videos swapped for the audio track · 2 songs cut to one copy of each take");
  // the second copy of vidE, the copy of vidC outside its verified year, the video beside the audio track and the swapped video go; nothing else
  expect(calls.filter(c => c.method === "DELETE").map(c => c.params.id).sort()).toEqual(["PLI-c1", "PLI-e2", "PLI-q", "PLI-v"]);
  expect(calls.filter(c => c.method === "POST").map(c => `${c.body.snippet.playlistId}|${c.body.snippet.resourceId.videoId}`).sort()).toEqual([`${P[yb]}|audQ`]);
  expect(calls.filter(c => c.path === "/youtube/v3/videos")).toHaveLength(1);   // every copy looked up in one request
  const done = JSON.parse(await page.evaluate(() => localStorage.getItem("id:settings") || "{}"));
  expect(done.dupesDone).not.toContain("songZ|ok");   // never marked fine behind the curator's back: a wrong year found later still shows
  expect(done.dupesDone).toEqual(expect.arrayContaining([`songX|${P[ya]}|vidE|one`, `songY|${P[ya]}|vidC|gone`, `unav:${P[yb]}:vidQ`, `songW|${P[ya]}|vidV|gone`]));
  expect(done.dupesDone).not.toContain(`unav:${P[ya]}:vidD`);
  expect(done.autoClean.last).toMatchObject({ done: 4, failed: 0, left: 1, stopped: "quota" });
  // what is left is the one swap tomorrow's quota pays for
  await expect(page.locator("#cl-auto-go")).toHaveText("Use what's left today: 0 of 1 fixes");
  await expect(page.locator("#cl-auto-go")).toBeDisabled();
  expect(errors).toEqual([]);
  await ctx.close();
});

test("Cleanup: the playability audit finds deleted and blocked tracks, offers a replacement search, and removes a dead row by its item id", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const y = Object.keys(feed.youtube.playlists).sort().reverse()[0]; const pid = feed.youtube.playlists[y];
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(([hash]) => {
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now(), deck: false }));
    localStorage.setItem("id:rated", JSON.stringify({ kept1: { decision: "up", year: 2020, videoId: "gone1", artist: "Sébastien Tellier", title: "La Ritournelle", at: Date.now() } }));
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  page.on("dialog", d => d.accept());
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); Object.assign(j.youtube, { duplicates_count: 0, duplicates_kinds: {}, unavailable_count: 0, video_count: 0 }); await r.fulfill({ json: j }); });
  const calls = [];
  const parse = t => { try { return JSON.parse(t || ""); } catch { return t; } };
  await page.route("https://www.googleapis.com/**", async route => {
    const req = route.request(); const u = new URL(req.url()); const params = Object.fromEntries(u.searchParams);
    calls.push({ method: req.method(), path: u.pathname, params, body: parse(req.postData()) });
    if (u.pathname.startsWith("/drive/") || u.pathname.startsWith("/upload/")) return route.fulfill({ json: { files: [], id: "drive-1" } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET" && !params.videoId) return route.fulfill({ json: { items: [
      { id: "PLI-1", snippet: { title: "Deleted video", position: 0, resourceId: { videoId: "gone1" } } },
      { id: "PLI-2", snippet: { title: "Jungle - Keep Moving (Official Video)", videoOwnerChannelTitle: "Jungle", position: 1, resourceId: { videoId: "blocked1" } } },
      { id: "PLI-3", snippet: { title: "Lovers", videoOwnerChannelTitle: "Roosevelt - Topic", position: 2, resourceId: { videoId: "fine1" } } }] } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET") return route.fulfill({ json: { items: [] } });
    if (u.pathname === "/youtube/v3/videos") { const ids = params.id.split(","); return route.fulfill({ json: { items: [
      ...(ids.includes("blocked1") ? [{ id: "blocked1", snippet: { title: "Jungle - Keep Moving (Official Video)", channelTitle: "Jungle" }, contentDetails: { duration: "PT3M30S", regionRestriction: { blocked: ["US", "CA"] } }, statistics: { viewCount: "5000" }, status: { embeddable: true, uploadStatus: "processed" } }] : []),
      ...(ids.includes("fine1") ? [{ id: "fine1", snippet: { title: "Lovers", channelTitle: "Roosevelt - Topic" }, contentDetails: { duration: "PT4M1S" }, statistics: { viewCount: "10" }, status: { embeddable: true, uploadStatus: "processed" } }] : []),
      ...(ids.includes("alt1") ? [{ id: "alt1", snippet: { title: "Keep Moving", channelTitle: "Jungle - Topic", publishedAt: "2021-08-13T00:00:00Z" }, contentDetails: { duration: "PT3M31S" }, statistics: { viewCount: "2000000" }, status: { embeddable: true, uploadStatus: "processed" } }] : []),
      ...(ids.includes("alt2") ? [{ id: "alt2", snippet: { title: "Jungle - Keep Moving (Live)", channelTitle: "KEXP" }, contentDetails: { duration: "PT4M0S", regionRestriction: { allowed: ["GB"] } }, statistics: { viewCount: "900000" }, status: { embeddable: true, uploadStatus: "processed" } }] : [])] } }); }
    if (u.pathname === "/youtube/v3/search") return route.fulfill({ json: { items: [{ id: { videoId: "alt2" } }, { id: { videoId: "alt1" } }, { id: { videoId: "blocked1" } }] } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "POST") return route.fulfill({ json: { id: "PLI-new" } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "DELETE") return route.fulfill({ status: 204, body: "" });
    return route.fulfill({ status: 404, json: { error: { message: "unexpected " + u.pathname } } });
  });
  await page.goto("/index.html?view=cleanup");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator("#cleanup")).toBeVisible();
  await page.selectOption("#cl-audit-year", y);
  const n0 = calls.length;   // sign-in already read this year's playlist once (the duplicate guard); the audit's own reads start here
  await page.click("#cl-audit-one");
  await expect(page.locator("#cl-audit-status")).toContainText(`3 tracks, 2 cannot play in US (2 units)`);
  await expect(page.locator("#cl-audit-summary")).toContainText("1 year audited on this device · 2 tracks cannot play in US");
  await expect(page.locator("#cl-audit-done span").first()).toContainText(`${y} 2 ✗`);
  await expect(page.locator("#count-cleanup")).toHaveText("2");
  // the playlist was read once, every video checked once: two units for the year
  expect(calls.slice(n0).filter(c => c.path === "/youtube/v3/playlistItems").length).toBe(1);
  expect(calls.slice(n0).filter(c => c.path === "/youtube/v3/videos").map(c => c.params.id)).toEqual(["gone1,blocked1,fine1"]);
  // the findings sit under "not streamable here", with why — and the deleted video still has the name the site kept for it
  await page.locator(".toast .btn", { hasText: "Show" }).click();
  await expect(page.locator("#cl-dupe-kind")).toHaveValue("unavailable");
  const dead = page.locator(`#cl-dupes .dupe[data-key="unav:${pid}:gone1"]`), blocked = page.locator(`#cl-dupes .dupe[data-key="unav:${pid}:blocked1"]`);
  await expect(dead.locator(".flag.dead")).toHaveText("deleted video");
  await expect(dead.locator(".dname")).toContainText("Sébastien Tellier - La Ritournelle");
  await expect(blocked.locator(".flag.dead")).toHaveText("blocked here");
  await expect(blocked.locator(".dname")).toContainText("Jungle - Keep Moving");
  await expect(blocked).toContainText("no other upload found yet — the next build looks");
  // find a replacement now: one search (100 units), the results checked (1 unit), the audio track offered first and the one blocked here left out
  await blocked.locator("button[data-find]").click();
  await expect(blocked.locator(".dalt")).toHaveCount(1);
  await expect(blocked.locator(".dalt .ded")).toHaveText("audio track");
  await expect(blocked.locator(".dalt .dmeta")).toContainText("3:31 · Jungle - Topic · 2M views · uploaded 2021-08");
  const search = calls.find(c => c.path === "/youtube/v3/search");
  expect(search.params).toMatchObject({ q: "Jungle Keep Moving", type: "video", videoCategoryId: "10", regionCode: "US" });
  // use it: verify the playlist does not hold it, add it, and delete the dead row by the item id the audit already knows (no lookup)
  await blocked.locator("button[data-use=alt1]").click();
  await expect(page.locator(".toast")).toContainText(`Swapped · Jungle - Keep Moving (Official Video) → ${y} | Indie Discotheque`);
  expect(calls.find(c => c.method === "POST").body.snippet.resourceId.videoId).toBe("alt1");
  expect(calls.filter(c => c.method === "DELETE").map(c => c.params.id)).toEqual(["PLI-2"]);
  expect(calls.filter(c => c.path === "/youtube/v3/playlistItems" && c.method === "GET" && c.params.videoId).map(c => c.params.videoId)).toEqual(["alt1"]);
  await expect(blocked).toHaveCount(0);
  // the deleted row: nothing to search by on YouTube, so remove it — again by its item id
  await dead.locator("button[data-drop]").click();
  await expect(page.locator(".toast")).toContainText("Removed 1");
  expect(calls.filter(c => c.method === "DELETE").map(c => c.params.id)).toEqual(["PLI-2", "PLI-1"]);
  await expect(page.locator("#count-cleanup")).toHaveText("0");
  await expect(page.locator("#cl-dupes")).toBeEmpty();   // nothing left to list at all
  // what was found and is still there is what the ratings file carries to the build: nothing now, both rows are gone
  expect(JSON.parse(await page.evaluate(() => localStorage.getItem("id:audit") || "{}")).years[y].dead).toEqual([]);
  expect(errors).toEqual([]);
  await ctx.close();
});

test("Cleanup: tracks that will not stream here list their streamable counterpart and a swap", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const rows = [
    { year: "2021", playlistId: "PL2021", videoId: "dead1", position: 3, artist: "Jungle", title: "Keep Moving", alt: { videoId: "live1", title: "Keep Moving", album: "Loving In Stereo", videoType: "MUSIC_VIDEO_TYPE_ATV" }, pending: false },
    { year: "2016", playlistId: "PL2016", videoId: "dead2", position: 9, artist: "Roosevelt", title: "Lovers", alt: null, pending: false },
    { year: "2016", playlistId: "PL2016", videoId: "dead3", position: 1, artist: "Nobody", title: "Nothing", alt: null, pending: true },
  ];
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.addInitScript(([hash]) => { localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash })); }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); Object.assign(j.youtube, { unavailable_count: 3, unavailable_with_alt: 1, unavailable_pending: 1, video_count: 0 }); await r.fulfill({ json: j }); });
  await page.route("**/data/unavailable.json", r => r.fulfill({ json: { count: 3, with_counterpart: 1, pending: 1, rows } }));
  const errors = await open(page);
  // the pills prove the feed (with its counts) and the catalog are both in before the tab is clicked: under
  // Playwright's request interception a report fetched while the catalog is still streaming can stall
  await expect(page.locator("#count-cleanup")).toHaveText(String((feed.youtube.duplicates_count || 0) + 3));
  await expect(page.locator("#count-catalog")).not.toHaveText("…", { timeout: 15_000 });
  await page.click(".tab[data-view=cleanup]");
  expect(errors).toEqual([]);   // a script error on the way would otherwise hide behind the next assertion's timeout
  const where = () => page.evaluate(() => ({ search: location.search, active: document.activeElement && document.activeElement.outerHTML.slice(0, 80), body: document.body.className, tab: document.querySelector(".tab.active")?.getAttribute("data-view"), cleanupHidden: document.querySelector("#cleanup").hidden, toast: document.querySelector(".toast")?.textContent || "" }));
  await expect.poll(async () => JSON.stringify(await where()), { timeout: 5000 }).toContain('"cleanupHidden":false');
  await expect(page.locator("#cl-summary")).toContainText("3 not streamable here (1 with a streamable counterpart, 1 still being searched)");
  await page.selectOption("#cl-dupe-kind", "unavailable");
  await expect(page.locator("#cl-dupes .dupe.unav")).toHaveCount(3);
  const first = page.locator('#cl-dupes .dupe[data-key="unav:PL2021:dead1"]');
  await expect(first.locator(".chip.ok")).toContainText("Keep Moving · audio");
  await expect(first.locator("button[data-swap]")).toHaveText("swap (100 units)");
  await expect(page.locator('#cl-dupes .dupe[data-key="unav:PL2016:dead2"]')).toContainText("no other upload found");
  await expect(page.locator('#cl-dupes .dupe[data-key="unav:PL2016:dead2"] button[data-drop]')).toBeVisible();
  await expect(page.locator('#cl-dupes .dupe[data-key="unav:PL2016:dead3"]')).toContainText("search pending");
  await expect(page.locator("#cl-dupe-bulk")).toBeHidden();
  await page.selectOption("#cl-dupe-yr", "2021");
  await expect(page.locator("#cl-dupe-bulk")).toHaveText("swap all 1 in 2021 for streamable uploads…");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("Cleanup: playlist rows filed as the video list their audio track and a swap", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const rows = [
    { year: "2024", playlistId: "PL2024", videoId: "omv1", position: 0, artist: "Jungle", title: "Candle Flame", alt: { videoId: "atv1", title: "Candle Flame", album: "Volcano", videoType: "MUSIC_VIDEO_TYPE_ATV" }, pending: false, why: "video" },
    { year: "2019", playlistId: "PL2019", videoId: "ugc1", position: 5, artist: "Someone", title: "Upload", alt: null, pending: false, why: "video" },
    { year: "2016", playlistId: "PL2016", videoId: "dead2", position: 9, artist: "Roosevelt", title: "Lovers", alt: null, pending: false, why: "greyed" },
  ];
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.addInitScript(([hash]) => { localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash })); }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); Object.assign(j.youtube, { unavailable_count: 1, unavailable_with_alt: 0, unavailable_pending: 0, video_count: 2, video_with_audio: 1, video_pending: 0 }); await r.fulfill({ json: j }); });
  await page.route("**/data/unavailable.json", r => r.fulfill({ json: { count: 1, with_counterpart: 0, pending: 0, video: 2, video_with_audio: 1, video_pending: 0, rows } }));
  const errors = await open(page);
  await expect(page.locator("#count-cleanup")).toHaveText(String((feed.youtube.duplicates_count || 0) + 3));   // dead rows and video rows both count
  await expect(page.locator("#count-catalog")).not.toHaveText("…", { timeout: 15_000 });
  await page.click(".tab[data-view=cleanup]");
  expect(errors).toEqual([]);
  await expect(page.locator("#cl-summary")).toContainText("1 not streamable here");
  await expect(page.locator("#cl-summary")).toContainText("2 filed as the video rather than the audio track (1 with the audio track found)");
  await page.selectOption("#cl-dupe-kind", "unavailable");
  await expect(page.locator("#cl-dupes .dupe.unav")).toHaveCount(1);                       // the video rows have their own list
  await page.selectOption("#cl-dupe-kind", "video");
  await expect(page.locator("#cl-dupes .dupe.unav.video")).toHaveCount(2);
  const first = page.locator('#cl-dupes .dupe[data-key="unav:PL2024:omv1"]');
  await expect(first.locator(".flag")).toHaveText("the video, not the audio track");
  await expect(first.locator(".chip.wrong")).toContainText("▶︎ video");
  await expect(first.locator(".chip.ok")).toContainText("Candle Flame · audio");
  await expect(first.locator("button[data-swap]")).toHaveText("swap (100 units)");
  const second = page.locator('#cl-dupes .dupe[data-key="unav:PL2019:ugc1"]');
  await expect(second).toContainText("pairs no audio track with this video yet");
  await expect(second.locator("button[data-drop]")).toHaveCount(0);                        // a playing video is never offered a bare removal
  await page.selectOption("#cl-dupe-yr", "2024");
  await expect(page.locator("#cl-dupe-bulk")).toHaveText("swap all 1 in 2024 for the audio track…");
  // keeping the video costs nothing, drops the row from the list and the pill, and can be undone
  await page.selectOption("#cl-dupe-yr", "");
  // once the report is read the pill counts the songs still to deal with (songs with several takes, each kept once, are not)
  const before = Number(await page.locator("#count-cleanup").textContent());
  await second.locator('button[data-act="keepvideo"]').click();
  await expect(page.locator("#cl-dupes .dupe.unav.video")).toHaveCount(1);
  await expect(page.locator("#count-cleanup")).toHaveText(String(before - 1));
  expect(errors).toEqual([]);
  await ctx.close();
});

test("a lapsed sign-in refreshes itself after the first tap, and the tap still counts", async ({ browser }) => {
  // a remembered curator with no token: the first interaction quietly asks Google for a new one, which opens a popup;
  // that must happen after the tap has done its work, or the popup swallows the tap (the tab never opened)
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.addInitScript(([hash]) => { localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash })); }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  // a stand-in for accounts.google.com/gsi/client: the token client opens a popup on request, then reports it closed
  let popups = 0; ctx.on("page", () => popups++);
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: `
    window.google = { accounts: { oauth2: { initTokenClient(cfg) { return { requestAccessToken() {
      const w = window.open("about:blank", "gis", "width=500,height=600");
      setTimeout(() => { try { if (w) w.close(); } catch {} cfg.error_callback && cfg.error_callback({ type: "popup_closed" }); }, 300);
    } }; } } } };` }));
  await page.goto("/index.html");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator("#count-catalog")).not.toHaveText("…", { timeout: 15_000 });
  await page.waitForFunction(() => !!(window.google && window.google.accounts));   // the sign-in script is in: the refresh will fire on this tap
  await page.click(".tab[data-view=cleanup]");
  await expect(page.locator("#cleanup")).toBeVisible();
  await expect.poll(() => popups).toBe(1);
  await expect(page.locator(".toast")).toContainText("sign-in needs a refresh");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("a Keep verifies the playlist, adds the track, Undo removes it — and the API activity sheet shows each request", async ({ browser }) => {
  // a signed-in curator with a live token; every Google API answered here, so the whole flow runs without the network
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const year = new Date().getFullYear();
  const target = feed.items.find(i => i.youtube && i.youtube.videoId && i.year === year);
  test.skip(!target || !feed.youtube.playlists[String(year)], "the committed feed has no playable track for this year");
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(([hash]) => {
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now(), deck: false, shortlistSize: 500 }));
    localStorage.setItem("id:filters", JSON.stringify({ q: "", sourcesOff: [], blogsOff: [], sort: "score", onlyNew: false, onlyKnown: false, onlyRecent: false, shortlist: false }));
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  /** @type {{method: string, path: string, params: Record<string, string>, body: any}[]} */
  const calls = [];
  await page.route("https://www.googleapis.com/**", async route => {
    const req = route.request(); const u = new URL(req.url()); const params = Object.fromEntries(u.searchParams);
    const body = req.postData() ? (() => { try { return JSON.parse(req.postData() || ""); } catch { return req.postData(); } })() : null;
    calls.push({ method: req.method(), path: u.pathname, params, body });
    if (u.pathname.startsWith("/drive/")) return route.fulfill({ json: { files: [] } });                  // no ratings mirror yet
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET") return route.fulfill({ json: { items: [] } });   // the playlist does not hold it
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "POST") return route.fulfill({ json: { id: "PLI-test-1", snippet: body.snippet } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "DELETE") return route.fulfill({ status: 204, body: "" });
    return route.fulfill({ status: 404, json: { error: { message: "unexpected " + u.pathname } } });
  });
  await page.goto("/index.html");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator("body")).toHaveClass(/curator/);
  // on sign-in the site reads this year's playlist so that Keep never files a second copy
  await expect.poll(() => calls.filter(c => c.method === "GET" && c.path === "/youtube/v3/playlistItems" && c.params.playlistId === feed.youtube.playlists[String(year)]).length).toBeGreaterThan(0);
  const card = page.locator(`.card[data-id="${target.id}"]`);
  // the list is paged: early in January this year's first track can sit below the first 80 cards
  await expect(async () => {
    if (!(await card.count())) await page.locator("#more-sentinel").scrollIntoViewIfNeeded({ timeout: 1000 });
    expect(await card.count()).toBe(1);
  }).toPass({ timeout: 10_000 });
  await card.scrollIntoViewIfNeeded();
  await card.locator(".btn.up").click();
  await expect(page.locator(".toast")).toContainText(`${year} | Indie Discotheque`);
  const add = calls.find(c => c.method === "POST" && c.path === "/youtube/v3/playlistItems");
  expect(add.body.snippet.playlistId).toBe(feed.youtube.playlists[String(year)]);
  expect(add.body.snippet.resourceId.videoId).toBe(target.youtube.videoId);
  await expect(card).toBeHidden();
  // Undo takes the item out again: one DELETE by playlist item id
  await page.locator(".toast .btn", { hasText: "Undo" }).click();
  await expect.poll(() => calls.filter(c => c.method === "DELETE" && c.path === "/youtube/v3/playlistItems").length).toBe(1);
  expect(calls.find(c => c.method === "DELETE").params.id).toBe("PLI-test-1");
  await expect(card).toBeVisible();
  // the API activity sheet tells the same story in plain words, newest first, with the cost of each request
  await page.click("#settings-btn"); await page.click("#s-apilog");
  await expect(page.locator("#apilog")).toBeVisible();
  await expect(page.locator("#apilog-summary")).toContainText(/2 writes \(50 units each\)/);
  const rows = page.locator("#apilog .api-row");
  await expect(rows.first()).toContainText("DELETE");
  await expect(rows.first()).toContainText("Undo: remove the track the curator just took back");
  await expect(rows.nth(1)).toContainText("POST");
  await expect(rows.nth(1)).toContainText(`Keep: add the approved track to “${year} | Indie Discotheque”`);
  await expect(rows.nth(1)).toContainText(target.artist.slice(0, 12));
  await expect(rows.nth(1)).toContainText("50u");
  await expect(page.locator("#apilog .api-row.read").first()).toContainText(`Verify what “${year} | Indie Discotheque” already holds`);
  await page.click("#apilog-clear");
  await expect(page.locator("#apilog-summary")).toContainText("No YouTube API requests yet");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("the ratings push survives a dropped connection: quiet retry, no re-upload when the repo already matches", async ({ browser }) => {
  // the push that feeds the build runs from a phone on a patchy connection: a failed one must say something useful,
  // keep the decisions, go up by itself when the network returns — and never re-upload 450 KB the repo already has
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  test.skip(!feed.repo, "the committed feed does not name its repository");
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(([hash]) => {
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now(), deck: false, ghToken: "github_pat_test" }));
    localStorage.setItem("id:rated", JSON.stringify({ abc123: { decision: "down", year: 2026, videoId: "v1", artist: "A Band", title: "A Song", at: 1 } }));
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));

  const { createHash } = await import("node:crypto");
  const blobSha = text => { const b = Buffer.from(text, "utf8"); return createHash("sha1").update(Buffer.concat([Buffer.from(`blob ${b.length}\0`), b])).digest("hex"); };
  let offline = true, stored = null;                       // the repo's copy of data/ratings.json, once a PUT lands
  const calls = [];
  await page.route("https://api.github.com/**", async route => {
    const req = route.request(); const u = new URL(req.url());
    calls.push({ method: req.method(), path: u.pathname });
    if (offline) return route.abort("connectionfailed");
    if (req.method() === "GET") return route.fulfill({ json: stored ? [{ name: "ratings.json", type: "file", sha: blobSha(stored) }] : [] });
    stored = Buffer.from(JSON.parse(req.postData() || "{}").content, "base64").toString("utf8");
    return route.fulfill({ json: { content: { path: "data/ratings.json" }, commit: { sha: "deadbeef" } } });
  });
  await page.goto("/index.html");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator("body")).toHaveClass(/curator/);

  // a push with no connection: plain words, the decisions kept, and not one byte of "Failed to fetch"
  await page.click("#settings-btn");
  await page.click("#s-gh-push");
  await expect(page.locator(".toast")).toContainText("no connection to GitHub", { timeout: 20_000 });
  await expect(page.locator(".toast")).toContainText("when the connection is back");
  await expect(page.locator(".toast")).not.toContainText("Failed to fetch");
  await expect(page.locator("#s-gh-status")).toContainText("1 decisions still to reach " + feed.repo);
  expect(calls.length).toBeGreaterThan(1);                 // it tried more than once before giving up on this round

  // the network returns: the waiting sitting goes up on its own, with no tap
  offline = false;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect.poll(() => stored, { timeout: 20_000 }).not.toBeNull();
  expect(JSON.parse(stored).rated.abc123.decision).toBe("down");
  expect(JSON.parse(stored).count).toBe(1);
  // the file's sha came from the directory listing: the 450 KB file itself is never downloaded to find that out
  expect(calls.some(c => c.method === "GET" && c.path.endsWith("/contents/data"))).toBe(true);
  expect(calls.some(c => c.path.endsWith("/contents/data/ratings.json") && c.method === "GET")).toBe(false);

  // nothing rated since: the same decisions are recognised from the sha alone, so there is no second commit
  const puts = calls.filter(c => c.method === "PUT").length;
  await page.click("#s-gh-push");
  await expect(page.locator(".toast")).toContainText("already has these ratings", { timeout: 20_000 });
  expect(calls.filter(c => c.method === "PUT").length).toBe(puts);
  await expect(page.locator("#s-gh-status")).toContainText("1 decisions shared");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("a feed built on an earlier day says the morning build is late, and an all-rated day says so instead of going blank", async ({ browser }) => {
  const live = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  // the same feed, built the day before yesterday morning: what the site serves whenever the daily job is late
  const built = new Date(); built.setDate(built.getDate() - 1); built.setHours(6, 55, 0, 0);
  const feed = { ...live, generated_at: built.toISOString() };
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  const morning = new Date(); morning.setHours(8, 30, 0, 0);   // read over coffee, whatever hour CI happens to run at
  await ctx.route("**/data/feed.json", r => r.fulfill({ json: feed }));
  /** @type {any[]} */ let runs = [];   // the Actions API the late bar reads (1b fills it in)
  await ctx.route("https://api.github.com/repos/**/actions/workflows/discover.yml/runs*", r => r.fulfill({ json: { total_count: runs.length, workflow_runs: runs } }));
  // each step gets a fresh page: a renderer worn down by the previous document (a whole feed rated, then re-listed)
  // has crashed on a CI runner while navigating to the next one, taking the test with it
  /** @type {import("@playwright/test").Page} */
  let page;
  const fresh = async () => { if (page) await page.close(); page = await ctx.newPage(); await page.clock.setFixedTime(morning); return page; };

  // 1. late, but nothing is wrong upstream: the quiet bar, not the "something failed" one
  let errors = await open(await fresh());
  const bar = page.locator("#stale");
  await expect(bar).toBeVisible();
  await expect(bar).toHaveClass(/waiting/);
  await expect(bar).toContainText("Today's build has not landed yet");
  await expect(bar).not.toContainText("days old");
  expect(errors).toEqual([]);

  // 1b. …and what the Discover workflow is doing about it, from the Actions API: a run under way names its step and
  // what is left (timed from the recent builds), and links to itself; a failed one says so and points at the next try
  const iso = (/** @type {number} */ min) => new Date(morning.getTime() + min * 60e3).toISOString();
  const done = (id, start, took, conclusion = "success") => ({ id, status: "completed", conclusion, event: "schedule", html_url: `https://github.com/x/runs/${id}`, created_at: iso(start), run_started_at: iso(start), updated_at: iso(start + took) });
  runs = [{ id: 9, status: "in_progress", conclusion: null, event: "schedule", html_url: "https://github.com/x/runs/9", created_at: iso(-10), run_started_at: iso(-10), updated_at: iso(-1) }, done(8, -1500, 30), done(7, -1520, 0.2), done(6, -2900, 30)];
  await ctx.route("https://api.github.com/repos/**/actions/runs/9/jobs*", r => r.fulfill({ json: { jobs: [{ name: "build", status: "in_progress", steps: [{ name: "Set up job", status: "completed" }, { name: "Build the feed", status: "in_progress" }] }] } }));
  errors = await open(await fresh());
  const run = page.locator("#stale .run");
  await expect(run).toContainText("Building now");
  await expect(run).toContainText("“Build the feed”");
  await expect(run).toContainText("about 20 min to go");   // the 30-minute builds, not the slot that stopped in seconds
  await expect(run.locator("a")).toHaveAttribute("href", "https://github.com/x/runs/9");
  expect(errors).toEqual([]);
  runs = [done(10, -40, 12, "failure"), done(8, -1500, 30)];
  errors = await open(await fresh());
  const failed = page.locator("#stale .run");
  await expect(failed).toContainText("The last attempt (scheduled run");
  await expect(failed).toContainText("failed");
  await expect(failed.locator("a").first()).toHaveAttribute("href", "https://github.com/x/runs/10");
  expect(errors).toEqual([]);
  // the hourly checks that stop in seconds are not "the last attempt": the bar says when the next try is due instead
  runs = [done(12, -20, 0.3), done(11, -80, 0.2)];
  errors = await open(await fresh());
  const idle = page.locator("#stale .run");
  await expect(idle).toContainText("tried every hour");
  await expect(idle).not.toContainText("The last attempt");
  await expect(idle).not.toContainText("finished at");
  expect(errors).toEqual([]);
  runs = [];
  await ctx.unroute("https://api.github.com/repos/**/actions/runs/9/jobs*");

  // 2. …and every card of it rated: the reason, the counts, and the two tabs that still have something in them
  const rated = {};
  for (const i of feed.items) rated[i.id] = { decision: "down", local: true, at: Date.now(), videoId: i.youtube?.videoId, artist: i.artist, title: i.title };
  await ctx.addInitScript(([r, hash]) => {
    localStorage.setItem("id:rated", JSON.stringify(r));
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
  }, [rated, feed.google.curator_hashes[0]]);
  errors = await open(await fresh());
  const empty = page.locator("#empty");
  await expect(empty).toBeVisible();
  await expect(empty).toContainText(`You have rated all ${feed.items.length} cards`);
  await expect(empty).toContainText("today's has not landed yet");
  await expect(empty.locator("button", { hasText: "what you skipped" })).toBeVisible();
  await empty.locator("button", { hasText: "what you skipped" }).click();
  await expect(page.locator("#list .card").first()).toBeVisible();
  expect(errors).toEqual([]);

  // 3. a full feed hidden behind the filters is a different sentence, and one button undoes it
  await ctx.addInitScript(() => localStorage.setItem("id:rated", "{}"));
  errors = await open(await fresh(), "/?q=zzzz-nothing-has-this");
  const hidden = page.locator("#empty");
  await expect(hidden).toContainText(/unrated cards? (is|are) in this build/);
  await expect(hidden).toContainText("the search");
  await hidden.locator("button", { hasText: "clear the filters" }).click();
  await expect(page.locator("#q")).toHaveValue("");
  await expect.poll(() => page.locator("#list .card").count()).toBeGreaterThan(50);
  expect(errors).toEqual([]);
  await ctx.close();
});

test("a feed older than a day and a half is an alarm, not a late morning", async ({ browser }) => {
  const live = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  // …at an hour when the morning's first build is not even due: a real breakage says so whatever the clock reads
  const night = new Date(); night.setHours(1, 15, 0, 0);
  const feed = { ...live, generated_at: new Date(night.getTime() - 4 * 86400e3).toISOString() };   // four days before the clock the page will see
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  const page = await ctx.newPage();
  await page.clock.setFixedTime(night);
  await page.route("**/data/feed.json", r => r.fulfill({ json: feed }));
  const errors = await open(page);
  const bar = page.locator("#stale");
  await expect(bar).toBeVisible();
  await expect(bar).not.toHaveClass(/waiting/);
  await expect(bar).toContainText("4 days old");
  await expect(bar).toContainText("Discover workflow");
  expect(errors).toEqual([]);
  await ctx.close();
});

/** A concert list the way discovery/concerts.py writes it, dated from today so the "this week" filter has something to keep. */
function concertsFixture() {
  const day = n => { const x = new Date(); x.setDate(x.getDate() + n); return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`; };
  return {
    generated_at: new Date().toISOString(), center: { name: "Detroit, MI", lat: 42.3314, lon: -83.0458 }, radius_miles: 150, months_ahead: 12,
    artists_total: 1200, artists_checked: 900, artists_with_shows: 2, sources: ["bandsintown", "jambase", "ticketmaster"], health: { bandsintown: { ok: true }, ticketmaster: { ok: true }, jambase: { ok: true } }, count: 3,
    events: [
      { id: "bit:1", artist: "Cut Copy", artists: ["Cut Copy"], lineup: ["Cut Copy", "Opener"], date: day(3), time: "20:00", venue: "Saint Andrew's Hall", city: "Detroit", region: "MI", country: "United States", miles: 0.4,
        tickets: "https://www.axs.com/events/1/cut-copy", ticketer: "AXS", url: "https://www.bandsintown.com/e/1", status: "available", sources: ["bandsintown"], links: { bandsintown: "https://www.bandsintown.com/e/1" }, festival: false },
      { id: "tm:2", artist: "Jungle", artists: ["Jungle"], lineup: ["Jungle"], date: day(40), time: "19:30", venue: "Royal Oak Music Theatre", city: "Royal Oak", region: "MI", country: "United States", miles: 14.2,
        tickets: "https://www.ticketmaster.com/event/2", ticketer: "Ticketmaster", url: "https://www.ticketmaster.com/event/2", status: "onsale", sources: ["ticketmaster"], price: { min: 35, max: 65, currency: "USD" }, links: { ticketmaster: "https://www.ticketmaster.com/event/2" }, festival: false },
      { id: "bit:3", artist: "Cut Copy", artists: ["Cut Copy"], lineup: ["Cut Copy"], date: day(100), time: null, venue: "Agora", city: "Cleveland", region: "OH", country: "United States", miles: 90.5,
        tickets: null, ticketer: null, url: "https://www.bandsintown.com/e/3", status: null, sources: ["bandsintown"], links: { bandsintown: "https://www.bandsintown.com/e/3" }, festival: false },
    ],
    artists: {
      "Cut Copy": { plays: 143, filed: 4, via: ["lastfm:12month", "playlists"], image: null, top_track: { id: "concert-cutcopy-01", title: "Hearts on Fire", source: "lastfm", listeners: 1200000, youtube: { videoId: "dQw4w9WgXcQ", thumbnail: null } },
        links: { "last.fm": "https://www.last.fm/music/Cut%20Copy", songkick: "https://www.songkick.com/search?query=Cut%20Copy&type=artists" } },
      "Jungle": { plays: 80, filed: 0, via: ["lastfm:12month"], image: null, top_track: { id: "concert-jungle-01", title: "Back on 74", source: "deezer", youtube: null }, links: {} },
    },
  };
}

test("the Concerts tab: shows nearby, soonest first, with the ticket seller named and each act's most popular song in the queue", async ({ browser }) => {
  const ctx = await browser.newContext({ serviceWorkers: "block" });   // page.route must see the fetch, not a worker
  const page = await ctx.newPage();
  await page.route("**/data/concerts.json", route => route.fulfill({ json: concertsFixture() }));
  const errors = await open(page);
  await expect(page.locator("#count-concerts")).toHaveText("…");   // not loaded until the tab opens
  await page.click(".tab[data-view=concerts]");
  await expect(page.locator("#concerts")).toBeVisible();
  const rows = page.locator("#con-list .show");
  await expect(rows).toHaveCount(3);
  await expect(page.locator("#count-concerts")).toHaveText("3");
  await expect(page.locator("#con-summary")).toContainText("3 shows within 150 miles of Detroit, MI by 2 artists you played this year");
  await expect(page.locator("#con-summary")).toContainText("900 of 1,200 played artists checked so far");
  // the credits line names every listing the rows came from; JamBase's Developer tier requires its wording, linked
  await expect(page.locator("#con-credits")).toHaveText("Listings: Bandsintown · Concert data provided by JamBase · Ticketmaster");
  await expect(page.locator("#con-credits a", { hasText: "Concert data provided by JamBase" })).toHaveAttribute("href", "https://www.jambase.com");
  expect(new URL(page.url()).searchParams.get("view")).toBe("concerts");
  // the feed's controls step aside; the tab's own take their place
  await expect(page.locator("#sort")).toBeHidden();
  await expect(page.locator("#con-when")).toBeVisible();
  // soonest first, under month headings; the ticket button names the seller; distance, bill and plays on the row
  const first = rows.first();
  await expect(first.locator(".artist")).toHaveText("Cut Copy");
  await expect(first.locator(".show-side .tickets")).toHaveText("Tickets · AXS");
  await expect(first.locator(".show-side .tickets")).toHaveAttribute("href", "https://www.axs.com/events/1/cut-copy");
  await expect(first.locator(".show-venue")).toContainText("Saint Andrew's Hall · Detroit, MI · under a mile");
  await expect(first.locator(".show-why")).toHaveText("you played them 143 times this year · 4 tracks filed this year · also on the bill: Opener");
  await expect(first.locator(".show-track b")).toHaveText("Hearts on Fire");
  await expect(first.locator(".show-track")).toContainText("1,200,000 listeners on Last.fm");
  await expect(first.locator(".show-track a")).toHaveAttribute("href", "https://music.youtube.com/watch?v=dQw4w9WgXcQ");
  await expect(first.locator(".links a").first()).toHaveText("tickets · AXS");
  await expect(first.locator(".flag.soon")).toHaveText("this week");
  expect(await page.locator("#con-list .con-month").count()).toBeGreaterThanOrEqual(2);
  const second = rows.nth(1);
  await expect(second.locator(".show-venue")).toContainText("Royal Oak Music Theatre · Royal Oak, MI · 14 mi");
  await expect(second.locator(".show-side .price")).toHaveText("$35–$65");   // Ticketmaster's face value, under the button
  await expect(first.locator(".show-side .price")).toHaveCount(0);            // Bandsintown lists no prices
  await expect(second.locator(".show-side .tickets")).toHaveText("Tickets · Ticketmaster");
  await expect(second.locator(".show-track .tplay")).toBeDisabled();           // no YouTube match for that song yet
  await expect(second.locator(".show-track a")).toHaveAttribute("href", /music\.youtube\.com\/search\?q=Jungle/);
  await expect(rows.nth(2).locator(".show-side a")).toHaveText("Details");   // no ticket link: the event page
  // when, how far, in what order — and the address follows
  await page.selectOption("#con-when", "7"); await expect(rows).toHaveCount(1);
  expect(new URL(page.url()).searchParams.get("when")).toBe("7");
  await page.selectOption("#con-when", ""); await expect(rows).toHaveCount(3);
  await page.selectOption("#con-radius", "50"); await expect(rows).toHaveCount(2);
  await page.selectOption("#con-radius", "");
  await page.selectOption("#con-sort", "plays");
  await expect(page.locator("#con-list .con-month")).toHaveCount(0);
  await expect(rows.nth(2).locator(".artist")).toHaveText("Jungle");
  await page.selectOption("#con-sort", "date");
  // search matches venues, cities and the songs too
  await page.fill("#q", "royal oak"); await expect(rows).toHaveCount(1); await expect(rows.first().locator(".artist")).toHaveText("Jungle");
  await page.fill("#q", "hearts on fire"); await expect(rows).toHaveCount(2);
  await page.fill("#q", ""); await expect(rows).toHaveCount(3);
  // the rows' songs are the queue: space plays the first one, and its row lights up
  await page.locator("#meta").click();
  await page.keyboard.press(" ");
  await expect(page.locator("#player")).toBeVisible();
  await expect(page.locator("#now")).toContainText("Cut Copy");
  await expect(page.locator("#now")).toContainText("Hearts on Fire");
  await expect(page.locator("#np-eyebrow")).toContainText("No. 01 / 1");   // one song in the queue: both Cut Copy rows share it, Jungle's has no video yet
  await expect(rows.first()).toHaveClass(/current/);
  await page.keyboard.press("Escape");
  await expect(page.locator("#player")).toBeHidden();
  // the artist sheet lists their dates and hands over to the tab filtered to them
  await rows.first().locator(".artist").click();
  await expect(page.locator("#artist")).toBeVisible();
  await expect(page.locator("#artist .ashows")).toContainText("Saint Andrew's Hall, Detroit");
  await expect(page.locator("#artist .ashows")).toContainText("Agora, Cleveland");
  await page.click("#artist-shows");
  await expect(page.locator("#artist")).toBeHidden();
  await expect(page.locator("#q")).toHaveValue('artist:"Cut Copy"');
  await expect(rows).toHaveCount(2);
  expect(errors).toEqual([]);
  await ctx.close();
});

test("no concert list yet: the Concerts tab says so instead of an empty sheet", async ({ browser }) => {
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  const page = await ctx.newPage();
  await page.route("**/data/concerts.json", route => route.fulfill({ status: 404, body: "" }));
  const errors = await open(page, "/?view=concerts");
  await expect(page.locator("#concerts")).toBeVisible();
  await expect(page.locator("#con-empty")).toContainText("No concert list yet");
  await expect(page.locator("#count-concerts")).toHaveText("…");
  await expect(page.locator(".tab[data-view=concerts]")).toHaveClass(/active/);
  expect(errors).toEqual([]);
  await ctx.close();
});

test("the Video tab: kept songs' videos and the library's, played in place, added to the music-video playlist or passed", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const playable = feed.items.filter(i => i.youtube && i.youtube.videoId).slice(0, 3);
  const [kept, unkept, keptNoVideo] = playable;
  // real-looking ids: the YouTube iframe API loads on a runner with network and throws "Invalid video id" on anything shorter than 11 characters
  const report = { generated_at: new Date().toISOString(), checked_at: new Date().toISOString(), playlist_id: "PLVIDS", count: 3, pending: 4, no_video: 10, in_playlist: 2, decided: 1, rows: [
    { video: "libv1000000", kind: "MUSIC_VIDEO_TYPE_OMV", own: false, videoId: "liba1000000", year: "2024", years: ["2024", "2019"], playlistId: "PL2024", position: 3, artist: "Jungle", title: "Candle Flame", album: "Volcano" },
    { video: "libv2000000", kind: "MUSIC_VIDEO_TYPE_UGC", own: true, videoId: "libv2000000", year: "2019", years: ["2019"], playlistId: "PL2019", position: 8, artist: "Someone", title: "Upload", album: null },
    { video: "heldv000000", kind: "MUSIC_VIDEO_TYPE_OMV", own: false, videoId: "helda000000", year: "2016", years: ["2016"], playlistId: "PL2016", position: 1, artist: "Roosevelt", title: "Lovers", album: "Roosevelt" },
  ] };
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(([hash, keptId, keptNoVideoId]) => {
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now(), deck: false }));
    // two songs kept on this account: one whose card knows its video (it belongs on the tab), one without a video (it does not)
    localStorage.setItem("id:rated", JSON.stringify({ [keptId]: { decision: "up", at: Date.now() - 60e3, year: 2026 }, [keptNoVideoId]: { decision: "up", at: Date.now() - 30e3, year: 2026 } }));
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0], kept.id, keptNoVideo.id]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  await page.route("**/data/feed.json", async r => {
    const j = await (await r.fetch()).json();
    Object.assign(j.youtube, { videos_playlist_id: "PLVIDS", videos: { with_video: 2, no_video: 1, pending: 0 } });
    // the kept song and an unkept one both know their video; only the kept one belongs on the tab. The kept song
    // without one is made so here: the committed feed decides which cards come first, and the build may already
    // have found that card's video (it did on 2026-09-21), which is the case the pill must not count.
    for (const it of j.items) {
      if (it.id === kept.id) Object.assign(it.youtube, { video: "keptv000000", videoKind: "MUSIC_VIDEO_TYPE_OMV" });
      if (it.id === unkept.id) Object.assign(it.youtube, { video: "unkeptv0000", videoKind: "MUSIC_VIDEO_TYPE_OMV" });
      if (it.id === keptNoVideo.id) { delete it.youtube.video; delete it.youtube.videoKind; }
    }
    await r.fulfill({ json: j });
  });
  // a curator's catalog loads in the background and can hold the same songs under the same ids (the committed one
  // did on 2026-10-12, with the kept-without-video song's video in it): it gets the feed's treatment, so the tab
  // counts the fixture's videos whatever the data commits bring
  await page.route("**/data/catalog.json", async r => {
    const j = await (await r.fetch()).json();
    for (const it of j.items || []) {
      if (!it.youtube) continue;
      if (it.id === kept.id) Object.assign(it.youtube, { video: "keptv000000", videoKind: "MUSIC_VIDEO_TYPE_OMV" });
      if (it.id === unkept.id) Object.assign(it.youtube, { video: "unkeptv0000", videoKind: "MUSIC_VIDEO_TYPE_OMV" });
      if (it.id === keptNoVideo.id) { delete it.youtube.video; delete it.youtube.videoKind; }
    }
    await r.fulfill({ json: j });
  });
  await page.route("**/data/videos.json", r => r.fulfill({ json: report }));
  // the fixture's thumbnails don't exist either, and offline they fail: the card drops a dead image (dropIfDead)
  await page.route("https://i.ytimg.com/**", r => r.fulfill({ contentType: "image/gif", body: Buffer.from("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7", "base64") }));
  // the fixture's videos do not exist on YouTube: with the player script loaded (a runner with network) the real player
  // would answer "not found", and the site's "Can't embed this one" toast would replace the Undo toast the test clicks.
  // What is under test is the site's own queue, cards and thumbs, so the player script stays out, as it does offline.
  await page.route("https://www.youtube.com/**", r => r.abort());
  const calls = [];
  const parse = t => { try { return JSON.parse(t || ""); } catch { return t; } };
  await page.route("https://www.googleapis.com/**", async route => {
    const req = route.request(); const u = new URL(req.url()); const params = Object.fromEntries(u.searchParams);
    const body = parse(req.postData()); calls.push({ method: req.method(), path: u.pathname, params, body });
    if (u.pathname.startsWith("/drive/") || u.pathname.startsWith("/upload/")) return route.fulfill({ json: { files: [], id: "drive-1" } });
    // the music-video playlist holds one of the report's videos already; every other playlist read is empty
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET") return route.fulfill({ json: { items: params.playlistId === "PLVIDS" && !params.videoId ? [{ id: "PLI-held", snippet: { resourceId: { videoId: "heldv000000" } } }] : [] } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "POST") return route.fulfill({ json: { id: "PLI-video-1" } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "DELETE") return route.fulfill({ status: 204, body: "" });
    return route.fulfill({ status: 404, json: { error: { message: "unexpected " + u.pathname } } });
  });
  await page.goto("/index.html");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  const tab = page.locator(".tab[data-view=videos]");
  await expect(tab).toBeVisible();
  // the pill: the library's three rows plus the kept song's video (the unkept song's and the kept-without-video one never count)
  await expect(page.locator("#count-videos")).toHaveText("4", { timeout: 15_000 });
  await tab.click();
  await expect(page.locator("#videos")).toBeVisible();
  await expect(page.locator("#list .card")).toHaveCount(0);
  await expect(page.locator("#filters")).toBeHidden();
  // opening the tab reads the music-video playlist (1 unit per 50): what it holds is hidden, the pill follows
  await expect.poll(() => calls.filter(c => c.path === "/youtube/v3/playlistItems" && c.method === "GET" && c.params.playlistId === "PLVIDS" && !c.params.videoId).length).toBe(1);
  // the list is a ledger of cards like the feed's, one per video, under "video:" ids of their own
  const rows = page.locator("#vid-list .card");
  await expect(rows).toHaveCount(3);
  await expect(page.locator('#vid-list .card[data-id="video:heldv000000"]')).toHaveCount(0);
  await expect(page.locator("#count-videos")).toHaveText("3");
  await expect(page.locator("#vid-summary")).toContainText("3 videos to review");
  await expect(page.locator("#vid-summary")).toContainText("4 rows still being asked");
  await expect(page.locator("#vid-summary")).toContainText("1 from songs kept here");
  await expect(page.locator("#vid-quota")).toContainText("approvals possible today");
  // the kept song's video leads (kept most recently), then the library's, newest year first; each card says what it is and where from
  await expect(rows.nth(0)).toHaveAttribute("data-id", "video:keptv000000");
  await expect(rows.nth(0).locator(".release")).toHaveText(/^official video/);
  await expect(rows.nth(0).locator(".reasons")).toHaveText(/^kept here \d+ min ago$/);
  await expect(rows.nth(0).locator(".sources .src")).toHaveText("kept here");
  await expect(rows.nth(0).locator(".artist")).toHaveText(kept.artist);
  await expect(rows.nth(0).locator(".art img")).toHaveAttribute("src", "https://i.ytimg.com/vi/keptv000000/mqdefault.jpg");
  await expect(rows.nth(1)).toHaveAttribute("data-id", "video:libv1000000");
  await expect(rows.nth(1).locator(".release")).toHaveText("official video · Volcano");
  await expect(rows.nth(1).locator(".yearbadge")).toHaveText("2024, 2019");
  await expect(rows.nth(1).locator(".reasons")).toHaveText("in 2024 | Indie Discotheque, 2019 | Indie Discotheque · #4");
  await expect(rows.nth(1).locator(".sources .src")).toHaveText("year playlists");
  await expect(rows.nth(1).locator(".links a").nth(0)).toHaveAttribute("href", "https://music.youtube.com/watch?v=libv1000000");
  await expect(rows.nth(1).locator(".links a").nth(1)).toHaveText("audio track");
  await expect(rows.nth(1).locator(".links a").nth(1)).toHaveAttribute("href", "https://music.youtube.com/watch?v=liba1000000");
  await expect(rows.nth(2).locator(".release")).toHaveText(/^upload/);
  await expect(rows.nth(2).locator(".reasons")).toContainText("the playlist row itself is the video");
  // a video's card has the two verdicts and no year select, no wrong-video flag, no score, no permalink
  await expect(rows.nth(0).locator(".btn.up")).toHaveAttribute("title", "add this video to the music-video playlist (u)");
  await expect(rows.nth(0).locator(".btn.down")).toHaveAttribute("title", /pass: not for the music-video playlist \(d/);
  await expect(rows.nth(0).locator(".btn.wrong, .year, .share:has-text('link')")).toHaveCount(0);
  await expect(page.locator('#vid-list .card[data-id="video:unkeptv0000"]')).toHaveCount(0);
  // filters: where from, year, name
  await page.selectOption("#vid-source", "library");
  await expect(rows).toHaveCount(2);
  await page.selectOption("#vid-year", "2019");
  await expect(rows).toHaveCount(2);   // Candle Flame is filed in 2019 too
  await page.selectOption("#vid-year", "2024");
  await expect(rows).toHaveCount(1);
  await page.selectOption("#vid-year", ""); await page.selectOption("#vid-source", "");
  await page.fill("#vid-q", "zzzz-no-such-video");
  await expect(page.locator("#vid-empty")).toContainText("Nothing matches");
  await page.fill("#vid-q", "");
  await expect(rows).toHaveCount(3);
  // ▶ plays the video itself in the site's player, the cards are the queue: j moves on, the card lights up, Esc closes
  await rows.nth(1).locator(".art").click();
  await expect(page.locator("#player")).toBeVisible();
  await expect(page.locator("#player")).toHaveClass(/video/);
  await expect(page.locator("#p-wrong")).toBeHidden();   // a video has no wrong-video flag
  await expect(page.locator("#now")).toContainText("Volcano");
  await expect(page.locator("#np-spec")).toContainText("official video · in 2024 | Indie Discotheque");
  await expect(page.locator("#np-eyebrow")).toContainText("No. 02 / 3");
  await expect(page.locator("#np-next")).toContainText("Upload");   // up next: the card below
  await expect(rows.nth(1)).toHaveClass(/current/);
  await page.keyboard.press("j");
  await expect(rows.nth(2)).toHaveClass(/current/);
  await expect(rows.nth(1)).not.toHaveClass(/current/);
  await expect(page.locator("#np-eyebrow")).toContainText("No. 03 / 3");
  await page.keyboard.press("Escape");
  await expect(page.locator("#player")).toBeHidden();
  // ▲︎ add: the playlist was read a moment ago, so the add is the only request — into the music-video playlist, nowhere else
  const before = calls.length;
  await rows.nth(0).locator(".btn.up").click();
  await expect(page.locator(".toast")).toContainText("→ the music-video playlist");
  await expect(page.locator('#vid-list .card[data-id="video:keptv000000"]')).toHaveCount(0);
  await expect(page.locator("#count-videos")).toHaveText("2");
  const writes = calls.slice(before).filter(c => c.path === "/youtube/v3/playlistItems" && c.method === "POST");
  expect(writes).toHaveLength(1);
  expect(writes[0].body.snippet.playlistId).toBe("PLVIDS"); expect(writes[0].body.snippet.resourceId.videoId).toBe("keptv000000");
  expect(calls.slice(before).filter(c => c.method === "GET" && c.path === "/youtube/v3/playlistItems")).toHaveLength(0);
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("id:videos") || "{}").keptv000000?.playlistItemId)).toBe("PLI-video-1");
  // the d key passes the card the keyboard is on (focus moved on to the next card when the first left): free, remembered, gone
  await expect(rows.first()).toBeFocused();
  const passes = calls.length;
  await page.keyboard.press("d");
  await expect(page.locator(".toast")).toContainText("passed");
  await expect(page.locator('#vid-list .card[data-id="video:libv1000000"]')).toHaveCount(0);
  expect(calls.slice(passes).filter(c => c.path === "/youtube/v3/playlistItems")).toHaveLength(0);
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("id:videos") || "{}").libv1000000?.decision)).toBe("down");
  // z takes the last verdict back for free; the pill and the list follow
  await page.keyboard.press("z");
  await expect(page.locator('#vid-list .card[data-id="video:libv1000000"]')).toHaveCount(1);
  await expect(page.locator("#count-videos")).toHaveText("2");
  // the player's own thumbs judge what plays: ▼︎ on the bar passes the playing video, and autoplay moves on to the next
  await page.locator('#vid-list .card[data-id="video:libv2000000"] .art').click();
  await expect(page.locator("#now")).toContainText("Someone - Upload");
  await page.click("#p-down");
  await expect(page.locator(".toast")).toContainText("passed");
  await expect(page.locator('#vid-list .card[data-id="video:libv2000000"]')).toHaveCount(0);
  await expect(page.locator("#now")).toContainText("Candle Flame");   // libv1000000 sat before it: the only card left plays
  await expect(page.locator("#count-videos")).toHaveText("1");
  await page.locator(".toast .btn").click();   // Undo on the toast
  await expect(page.locator('#vid-list .card[data-id="video:libv2000000"]')).toHaveCount(1);
  await expect(page.locator("#count-videos")).toHaveText("2");
  await page.keyboard.press("Escape");
  await expect(page.locator("#player")).toBeHidden();
  // the decisions reach the build with the ratings file (`videos`), and a reload keeps them
  await page.reload();
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  await expect(page.locator("#count-videos")).toHaveText("2", { timeout: 15_000 });
  const marks = await page.evaluate(() => JSON.parse(localStorage.getItem("id:videos") || "{}"));
  expect(marks.keptv000000.decision).toBe("up"); expect(marks.libv1000000.decision).toBe("undone"); expect(marks.libv2000000.decision).toBe("undone");
  // Settings points here too
  await page.click("#settings-btn");
  await expect(page.locator("#s-videos-summary")).toContainText("videos to review");
  await page.click("#s-videos");
  await expect(page.locator("#settings")).toBeHidden();
  await expect(page.locator("#videos")).toBeVisible();
  expect(errors).toEqual([]);
  await ctx.close();
});

test("the Video tab on a phone is the Feed's deck: one video at a time, pass / play / add pinned at the foot, the player as the card's picture", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const report = { generated_at: new Date().toISOString(), checked_at: new Date().toISOString(), playlist_id: "PLVIDS", count: 3, pending: 0, no_video: 0, in_playlist: 0, decided: 0, rows: [
    { video: "libv1000000", kind: "MUSIC_VIDEO_TYPE_OMV", own: false, videoId: "liba1000000", year: "2024", years: ["2024", "2019"], playlistId: "PL2024", position: 3, artist: "Jungle", title: "Candle Flame", album: "Volcano" },
    { video: "libv2000000", kind: "MUSIC_VIDEO_TYPE_UGC", own: true, videoId: "libv2000000", year: "2019", years: ["2019"], playlistId: "PL2019", position: 8, artist: "Someone", title: "Upload", album: null },
    { video: "libv3000000", kind: "MUSIC_VIDEO_TYPE_OMV", own: false, videoId: "liba3000000", year: "2016", years: ["2016"], playlistId: "PL2016", position: 1, artist: "Roosevelt", title: "Lovers", album: "Roosevelt" },
  ] };
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  await ctx.addInitScript(([hash]) => {
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now() }));
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); Object.assign(j.youtube, { videos_playlist_id: "PLVIDS" }); await r.fulfill({ json: j }); });
  await page.route("**/data/videos.json", r => r.fulfill({ json: report }));
  await page.route("https://www.youtube.com/**", r => r.abort());
  const calls = [];
  await page.route("https://www.googleapis.com/**", async route => {
    const req = route.request(); const u = new URL(req.url()); calls.push({ method: req.method(), path: u.pathname, params: Object.fromEntries(u.searchParams) });
    if (u.pathname.startsWith("/drive/") || u.pathname.startsWith("/upload/")) return route.fulfill({ json: { files: [], id: "drive-1" } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET") return route.fulfill({ json: { items: [] } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "POST") return route.fulfill({ json: { id: "PLI-video-1" } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "DELETE") return route.fulfill({ status: 204, body: "" });
    return route.fulfill({ status: 404, json: { error: { message: "unexpected " + u.pathname } } });
  });
  await page.goto("/index.html");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  // the Feed is a deck on a phone, with keep / skip / ≠ under it
  await expect(page.locator("body")).toHaveClass(/deck-mode/);
  await expect(page.locator("#deck-up")).toHaveText(/keep/);
  await expect(page.locator("#count-videos")).toHaveText("3", { timeout: 15_000 });
  await page.locator(".tab[data-view=videos]").click();
  // …and so is the Video tab: the same deck, one video card at a time, the tab's own sheet folded away behind "filters"
  await expect(page.locator("body")).toHaveClass(/deck-videos/);
  await expect(page.locator("#videos")).toBeHidden();
  await expect(page.locator("#vid-list .card")).toHaveCount(0);
  await expect(page.locator("#list .card")).toHaveCount(0);
  const card = page.locator("#deck-card .dcard");
  await expect(card).toHaveCount(1);
  await expect(card).toHaveAttribute("data-id", "video:libv1000000");
  await expect(page.locator("#deck-count")).toHaveText("1 / 3");
  await expect(card.locator(".dartist")).toHaveText("Jungle");
  await expect(card.locator(".dtitle")).toHaveText("Candle Flame");
  await expect(card.locator(".release")).toHaveText("official video · Volcano");
  await expect(card.locator(".yearbadge")).toHaveText("2024, 2019");
  await expect(card.locator(".dwhy")).toHaveText("in 2024 | Indie Discotheque, 2019 | Indie Discotheque · #4");
  await expect(card.locator(".dsources .src")).toHaveText("year playlists");
  await expect(card.locator(".dlinks a").nth(0)).toHaveText("video on YouTube Music");
  await expect(card.locator(".dlinks a").nth(1)).toHaveText("audio track");
  await expect(card.locator(".year, .share:has-text('link')")).toHaveCount(0);   // no year to choose, no permalink
  // the vote buttons at the foot read as the tab's verdicts, ≠ has no meaning for a video, and every one is a full-size target inside the screen
  await expect(page.locator("#deck-wrong")).toBeHidden();
  await expect(page.locator("#deck-up")).toHaveText(/add/);
  await expect(page.locator("#deck-down")).toHaveText(/pass/);
  for (const sel of ["#deck-down", "#deck-play", "#deck-up"]) { const box = await page.locator(sel).boundingBox(); expect(box.height, sel).toBeGreaterThanOrEqual(40); expect(box.x + box.width, sel).toBeLessThanOrEqual(390); }
  const actions = await page.locator("#deck-actions").boundingBox();
  expect(actions.y + actions.height).toBeGreaterThan(800);   // pinned at the bottom of the screen
  // "filters" opens the tab's own sheet — summary, quota and the where / year / order filters — over the deck; a filter turns the deck to its first card
  await page.click("#deck-filters");
  await expect(page.locator("#videos")).toBeVisible();
  await expect(page.locator("#filters")).toBeHidden();   // the Feed's own strip stays folded: these are the tab's filters
  await expect(page.locator("#vid-summary")).toContainText("3 videos to review");
  const sheet = await page.locator("#videos").boundingBox(); const deckTop = await page.locator("#deck-top").boundingBox();
  expect(sheet.y + sheet.height).toBeLessThanOrEqual(deckTop.y + 1);   // above the deck, clear of the pinned bar
  await page.selectOption("#vid-year", "2019");
  await expect(page.locator("#deck-count")).toHaveText("1 / 2");
  await page.selectOption("#vid-year", "");
  await page.click("#deck-filters");
  await expect(page.locator("#videos")).toBeHidden();
  await expect(page.locator("#deck-count")).toHaveText("1 / 3");
  // ▶ plays the video in the player, drawn as the card's picture (in flow above the card, not a bar over the page)
  await page.click("#deck-play");
  await expect(page.locator("#player")).toBeVisible();
  await expect(page.locator("#player")).toHaveClass(/video/);
  await expect(page.locator("#now")).toContainText("Candle Flame");
  expect(await page.locator("#player").evaluate(el => getComputedStyle(el).position)).toBe("static");
  const frame = await page.locator("#player").boundingBox(); const body = await card.boundingBox();
  expect(frame.y + frame.height).toBeLessThanOrEqual(body.y + 1);   // the player sits right above the card's text
  await expect(card.locator(".dart")).toBeHidden();                  // no second picture under it
  await expect(card).toHaveClass(/current/);
  // later ›  walks on without a verdict and the player follows; ‹ back returns
  await page.click("#deck-next");
  await expect(page.locator("#deck-count")).toHaveText("2 / 3");
  await expect(page.locator("#now")).toContainText("Someone - Upload");
  await page.click("#deck-prev");
  await expect(page.locator("#deck-count")).toHaveText("1 / 3");
  // ▼︎ pass: free, remembered; the next card slides in and, with autoplay on, plays
  const passes = calls.length;
  await page.click("#deck-down");
  await expect(page.locator(".toast")).toContainText("passed");
  await expect(card).toHaveAttribute("data-id", "video:libv2000000");
  await expect(page.locator("#deck-count")).toHaveText("1 / 2");
  await expect(page.locator("#now")).toContainText("Someone - Upload");
  await expect(page.locator("#count-videos")).toHaveText("2");
  expect(calls.slice(passes).filter(c => c.path === "/youtube/v3/playlistItems")).toHaveLength(0);
  // z takes it back and turns the deck to the card that came back
  await page.keyboard.press("z");
  await expect(card).toHaveAttribute("data-id", "video:libv1000000");
  await expect(page.locator("#deck-count")).toHaveText("1 / 3");
  // ▲︎ add: one add into the music-video playlist, the card leaves the deck
  const before = calls.length;
  await page.click("#deck-up");
  await expect(page.locator(".toast")).toContainText("→ the music-video playlist");
  await expect(card).toHaveAttribute("data-id", "video:libv2000000");
  const writes = calls.slice(before).filter(c => c.path === "/youtube/v3/playlistItems" && c.method === "POST");
  expect(writes).toHaveLength(1);
  await expect(page.locator("#count-videos")).toHaveText("2");
  // a swipe left passes the card under the finger, as on the Feed
  const box = await card.boundingBox();
  await page.mouse.move(box.x + box.width * 0.7, box.y + box.height * 0.6);
  await card.dispatchEvent("pointerdown", { pointerId: 1, pointerType: "touch", isPrimary: true, clientX: box.x + box.width * 0.7, clientY: box.y + box.height * 0.6, bubbles: true });
  await card.dispatchEvent("pointermove", { pointerId: 1, pointerType: "touch", isPrimary: true, clientX: box.x + box.width * 0.7 - 160, clientY: box.y + box.height * 0.6, bubbles: true });
  await card.dispatchEvent("pointerup", { pointerId: 1, pointerType: "touch", isPrimary: true, clientX: box.x + box.width * 0.7 - 160, clientY: box.y + box.height * 0.6, bubbles: true });
  await expect(page.locator(".toast")).toContainText("Someone - Upload — passed");
  await expect(card).toHaveAttribute("data-id", "video:libv3000000");
  await expect(page.locator("#deck-count")).toHaveText("1 / 1");
  // the last verdict empties the deck: the page says so where the Feed's deck would
  await page.click("#deck-down");
  await expect(page.locator("#deck-card .dcard")).toHaveCount(0);
  await expect(page.locator("#empty")).toBeVisible();
  await expect(page.locator("#empty")).toContainText("Nothing to review");
  await expect(page.locator("#player")).toBeHidden();   // nothing left to play
  // the list view is one tap away and shows the same tab as cards
  await page.keyboard.press("z");
  await expect(page.locator("#deck-card .dcard")).toHaveCount(1);
  await page.click("#deck-filters");
  await page.click("#vid-layout");
  await expect(page.locator("body")).not.toHaveClass(/deck-mode/);
  await expect(page.locator("#vid-layout")).toHaveText("card view");
  await expect(page.locator("#vid-list .card")).toHaveCount(1);
  expect(errors).toEqual([]);
  await ctx.close();
});

test("no video list yet, and a listener: the Video tab says so, and only a curator sees it", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  const page = await ctx.newPage();
  await page.route("**/data/videos.json", r => r.fulfill({ status: 404, body: "" }));
  const errors = await open(page);
  await expect(page.locator(".tab[data-view=videos]")).toBeHidden();            // curators only
  await ctx.addInitScript(([hash]) => { localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash })); }, [feed.google.curator_hashes[0]]);
  const curator = await ctx.newPage();
  await curator.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); Object.assign(j.youtube, { videos_playlist_id: "PLVIDS" }); await r.fulfill({ json: j }); });
  await curator.route("**/data/videos.json", r => r.fulfill({ status: 404, body: "" }));
  await open(curator, "/index.html?view=videos");
  await expect(curator.locator("#videos")).toBeVisible();
  await expect(curator.locator("#vid-summary")).toContainText("the library's own list appears after the first Videos workflow run");
  await expect(curator.locator("#count-videos")).toHaveText("0");
  expect(errors).toEqual([]);
  await ctx.close();
});

test("background play: a pause the browser makes while the page is hidden is answered with play; the listener's own pause is kept", async ({ browser }) => {
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  const page = await ctx.newPage();
  const errors = await open(page);
  // a stand-in for the YouTube IFrame API: the page never reaches www.youtube.com here, and the test needs to raise its events
  await page.evaluate(() => {
    const log = window.__yt = { plays: 0, pauses: 0, state: -1, cfg: null };
    window.YT = {
      PlayerState: { UNSTARTED: -1, ENDED: 0, PLAYING: 1, PAUSED: 2, BUFFERING: 3, CUED: 5 },
      Player: class { constructor(_id, cfg) { log.cfg = cfg; setTimeout(() => cfg.events.onReady(), 0); }
        loadVideoById() { log.state = 1; } playVideo() { log.plays++; log.state = 1; } pauseVideo() { log.pauses++; log.state = 2; } stopVideo() { log.state = -1; }
        getPlayerState() { return log.state; } getDuration() { return 200; } getCurrentTime() { return 10; } getVideoData() { return { video_id: "v" }; } },
    };
    window.onYouTubeIframeAPIReady();
  });
  await expect.poll(() => page.evaluate(() => !!window.__yt.cfg)).toBeTruthy();
  const fire = st => page.evaluate(s => { window.__yt.state = s; window.__yt.cfg.events.onStateChange({ data: s }); }, st);
  const setVisibility = v => page.evaluate(v => { Object.defineProperty(document, "visibilityState", { get: () => v, configurable: true }); Object.defineProperty(document, "hidden", { get: () => v === "hidden", configurable: true }); document.dispatchEvent(new Event("visibilitychange")); }, v);
  const plays = () => page.evaluate(() => window.__yt.plays);
  await page.locator("#list .card .art").first().click();
  await expect(page.locator("#player")).toBeVisible();
  await fire(1);
  await expect(page.locator("#p-toggle")).toHaveClass(/playing/);
  // the screen goes off: the browser pauses the embed, the site asks for it back at once
  await setVisibility("hidden");
  await fire(2);
  expect(await plays()).toBe(1);
  // the browser pauses it back: answered again after a short gap, twice more with longer ones, then no more (four a stretch)
  await fire(1); await fire(2); expect(await plays()).toBe(1);
  await expect.poll(plays, { timeout: 2000 }).toBe(2);
  await fire(1); await fire(2); await expect.poll(plays, { timeout: 3000 }).toBe(3);
  await fire(1); await fire(2); await expect.poll(plays, { timeout: 5000 }).toBe(4);
  await fire(1); await fire(2); await page.waitForTimeout(3500); expect(await plays()).toBe(4);
  // back in front: the track was paused by the browser and not the listener, so it carries on
  await fire(2);
  await setVisibility("visible");
  expect(await plays()).toBe(5);
  await fire(1);
  // the listener presses pause, then locks the phone: nothing brings it back
  await page.click("#p-toggle");
  expect(await page.evaluate(() => window.__yt.pauses)).toBe(1);
  await fire(2);
  await setVisibility("hidden");
  await fire(2);
  await setVisibility("visible");
  expect(await plays()).toBe(5);
  // play again, then switch the setting off: a hidden pause stays a pause
  await page.click("#p-toggle"); await fire(1);
  expect(await plays()).toBe(6);
  await page.click("#settings-btn");
  await expect(page.locator("#s-background")).toBeChecked();
  await page.locator("#s-background").uncheck();
  await page.locator("#settings .btn.primary").click();
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem("id:settings")).background)).toBe(false);
  await setVisibility("hidden");
  await fire(2);
  await setVisibility("visible");
  expect(await plays()).toBe(6);
  expect(errors).toEqual([]);
  await ctx.close();
});

test("Cleanup: the nightly clean-up's report — last night's changes undoable, its questions answered, its spend counted in the day's quota", async ({ browser }) => {
  const feed = await fetch("http://127.0.0.1:8765/data/feed.json").then(r => r.json());
  const y = Object.keys(feed.youtube.playlists).sort().reverse()[1]; const pid = feed.youtube.playlists[y];
  const y2 = Object.keys(feed.youtube.playlists).sort().reverse()[2]; const pid2 = feed.youtube.playlists[y2];
  const day = new Date().toLocaleDateString("en-CA", { timeZone: "America/Los_Angeles" });
  const nightly = { version: 1, generated_at: new Date(Date.now() - 7 * 3600e3).toISOString(), day, mode: "live", sign_in: "ok", channel: "Indie Discotheque", units: 1234, budget: 40000,
    library: { rows: 100, songs: 90, takes: 95, checked: 100, unplayable: 3, videos: 4 }, years: { looked_tonight: 12, verified: 60 },
    done: { dupes: 1 }, writes: 1, failed: 0, stopped: "", pending: { moves: 2 }, waiting: { "year re-check under the current rules": 5 },
    categories: { dupes: "songs cut to one copy of each take", moves: "songs moved to their verified year" },
    changes: [], recent: [{ at: new Date().toISOString(), op: "delete", playlistId: pid, year: y, videoId: "radioE", item: "PLI-r", key: "songR", artist: "Roosevelt", title: "Lovers", take: "original", cat: "dupes", why: "the radio edit: the regular version stays" }],
    review: [{ key: "songT", artist: "Z", title: "Tune", take: "original", issue: "weak-year", detail: "MusicBrainz search says 2020, but nothing corroborates it: check before moving", year: 2020,
      copies: [{ year: y, playlistId: pid, videoId: "tuneA", item: "PLI-t", title: "Tune", take: "", form: "regular", audio: true, why: null, seconds: 200 }] },
    { key: "songD", artist: "D", title: "Dead", take: "original", issue: "no-replacement", detail: "will not play (blocked in the region) and no playable upload of this take was found",
      copies: [{ year: y, playlistId: pid, videoId: "deadA", item: "PLI-d", title: "Dead", take: "", form: "regular", audio: true, why: "blocked", seconds: 200 }] },
    { key: "songV", artist: "V", title: "Moved", take: "original", issue: "weak-year", detail: `Apple Music says ${y2}, but nothing corroborates it: check before moving`, year: Number(y2),
      copies: [{ year: y, playlistId: pid, videoId: "moveA", item: "PLI-stale", title: "Moved", take: "", form: "regular", audio: true, why: null, seconds: 200 }] }],
    review_count: 3, plan: [{ key: "songM", artist: "A", title: "B", take: "original", cat: "moves", units: 100, why: ["filed in 2019: the earliest release of the song (MusicBrainz recording, strong)"], ops: [{ op: "insert", year: "2019", videoId: "m1", why: "" }, { op: "delete", year: y, videoId: "m1", why: "" }], keep: {} }] };
  const ctx = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(([hash]) => {
    localStorage.setItem("id:auth", JSON.stringify({ email: "curator@example.com", name: "Curator", hash }));
    if (!localStorage.getItem("id:settings")) localStorage.setItem("id:settings", JSON.stringify({ introDismissed: true, installDismissedAt: Date.now(), deck: false }));   // a reload keeps what was decided
    sessionStorage.setItem("id:token", JSON.stringify({ access_token: "test-token", expires_at: Date.now() + 3600e3 }));
  }, [feed.google.curator_hashes[0]]);
  const page = await ctx.newPage();
  const errors = []; page.on("pageerror", e => errors.push("pageerror: " + e.message)); page.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push("console: " + m.text()); });
  page.on("dialog", d => d.accept());
  await page.route("https://accounts.google.com/gsi/client", r => r.fulfill({ contentType: "application/javascript", body: "window.google = { accounts: { oauth2: { initTokenClient() { return { requestAccessToken() {} }; } } } };" }));
  await page.route("**/data/cleanup.json", r => r.fulfill({ json: nightly }));
  const calls = [];
  await page.route("https://www.googleapis.com/**", async route => {
    const req = route.request(); const u = new URL(req.url()); calls.push({ method: req.method(), path: u.pathname, body: req.postData() });
    if (u.pathname.startsWith("/drive/") || u.pathname.startsWith("/upload/")) return route.fulfill({ json: { files: [], id: "drive-1" } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "POST") return route.fulfill({ json: { id: "PLI-back" } });
    // the playlists as they are now, not as last night's report has them: the row to move sits under a new id
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "GET" && u.searchParams.get("videoId")) return route.fulfill({ json: { items: u.searchParams.get("playlistId") === pid && u.searchParams.get("videoId") === "moveA" ? [{ id: "PLI-new" }] : [] } });
    if (u.pathname === "/youtube/v3/playlistItems" && req.method() === "DELETE") return u.searchParams.get("id") === "PLI-new" ? route.fulfill({ status: 204, body: "" }) : route.fulfill({ status: 404, json: { error: { message: "Playlist item not found." } } });
    return route.fulfill({ status: 404, json: { error: { message: "unexpected " + u.pathname } } });
  });
  await page.goto("/index.html?view=cleanup");
  await expect(page.locator("#meta")).not.toHaveText(/loading feed/, { timeout: 15_000 });
  const box = page.locator("#cl-nightly");
  await expect(box).toBeVisible();
  await expect(box).toContainText("1 songs cut to one copy of each take · 1 writes, 1,234 YouTube units");
  await expect(box).toContainText("Signed in as Indie Discotheque");
  await expect(box).toContainText("2 fixes for the next nights (2 songs moved to their verified year) · waiting: 5 year re-check under the current rules · 3 left as they are and looked up again by themselves");
  await expect(page.locator("#cl-quota")).toContainText("~1,234 of");   // the server's spend counts against the same project's quota
  // nothing waits: what was left is folded away, and can be overruled
  await expect(box.locator(".cl-nightly-review")).not.toHaveAttribute("open", "");
  await box.locator(".cl-nightly-review summary").click();
  // the year is right as filed — remembered as a hold the next night honours
  const q = box.locator('[data-nkey="songT"]');
  await expect(q).toContainText("maybe in the wrong year");
  await q.locator("button[data-nhold]").click();
  await expect(q).toHaveCount(0);
  await expect(box.locator(".cl-nightly-review summary")).toHaveText("Left as they are (2)");
  // a copy that will not play and has no replacement: kept as it is
  await box.locator('[data-nkey="songD"] button[data-nhold]').click();
  await expect(box.locator('[data-nkey="songD"]')).toHaveCount(0);
  // the report is only written once a night: drawing the tab again must not bring an answered question back
  await page.click(".tab[data-view=feed]");
  await page.click(".tab[data-view=cleanup]");
  await expect(box.locator(".cl-nightly-review .dupe")).toHaveCount(1);
  await expect(box).toContainText("1 left as they are");
  // a move whose row has changed since the report: looked up again by its video instead of failing on the old id
  const mv = box.locator('[data-nkey="songV"]');
  const before = calls.length;   // the page's own reads at start-up are not part of the move
  await mv.locator("button[data-nmove]").click();
  await expect(mv).toHaveCount(0);
  await expect(page.locator(".toast")).toContainText(`Moved to ${y2}`);
  const moved = calls.slice(before).filter(c => c.path === "/youtube/v3/playlistItems").map(c => c.method);
  expect(moved).toEqual(["GET", "POST", "DELETE", "GET", "DELETE"]);   // in the target already? add · the stale id · where is it now? · gone
  expect(JSON.parse(calls.find(c => c.method === "POST").body).snippet).toMatchObject({ playlistId: pid2, resourceId: { videoId: "moveA" } });
  await expect(box).not.toContainText("left as they are");
  calls.length = 0;
  // undo a removal: added back, and kept from now on
  await box.locator("summary", { hasText: "Recent changes" }).click();
  await box.locator("button[data-nundo]").click();
  await expect(box.locator("button[data-nundo]")).toHaveText("added back");
  const add = calls.find(c => c.method === "POST"); expect(JSON.parse(add.body).snippet).toMatchObject({ playlistId: pid, resourceId: { videoId: "radioE" } });
  const marks = JSON.parse(await page.evaluate(() => localStorage.getItem("id:settings") || "{}")).dupesDone;
  expect(marks).toEqual(expect.arrayContaining(["songT|yearok", "songD|keep", "songR|keep"]));
  expect(marks.some(m => m.startsWith(`songV|nmoved|original|${y2}|`))).toBe(true);
  // … and neither does a reload, until a newer report is in: then a move that did not hold is asked about again
  await page.reload();
  await expect(box).not.toContainText("left as they are");
  await expect(box.locator(".cl-nightly-review")).toHaveCount(0);
  nightly.generated_at = new Date(Date.now() + 60e3).toISOString();
  await page.reload();
  await expect(box.locator(".cl-nightly-review .dupe")).toHaveCount(1);
  await box.locator(".cl-nightly-review summary").click();
  await expect(box.locator('[data-nkey="songV"]')).toBeVisible();
  expect(errors).toEqual([]);
  await ctx.close();
});

test("a day ranked by the keep model: the chance on the card, the day's yield, the Last.fm notice and the Stats report", async ({ page }) => {
  await page.route("**/data/feed.json", async r => {
    const j = await (await r.fetch()).json();
    j.items = j.items.filter(i => i.youtube && i.youtube.videoId).slice(0, 12).map((it, n) => ({ ...it, newcomer: false, carried: null, date_kind: "release", release_date: `2026-12-${30 - n}`, p: n === 3 ? 0.04 : 0.62 - n * 0.03, score: n === 3 ? 0.4 : 6.2 - n * 0.3, ...(n === 3 ? { long_shot: true, reasons: ["a long shot: shown to keep the ranking honest"] } : {}) }));
    j.count = j.items.length;
    j.model = { outcomes: 17158, kept: 4100, since: "2026-09-20", holdout: 3432, holdout_from: "2026-11-18", auc: 0.727, auc_score: 0.654, top_half_keeps: 0.74, top_half_keeps_score: 0.67, base: 0.221, features: 53,
      calibration: [{ n: 686, said: 0.07, kept: 0.06 }, { n: 686, said: 0.15, kept: 0.14 }, { n: 686, said: 0.24, kept: 0.2 }, { n: 687, said: 0.36, kept: 0.3 }, { n: 687, said: 0.6, kept: 0.53 }],
      strongest: [["a_lastup", 0.81], ["s:radio:DI.FM electropop", 0.77], ["y_cur", -0.42], ["k:direct", 0.3], ["f:live", -0.6]] };
    j.quality = { enabled: true, bar: 0.133, keep_rate: 0.221, over_bar: 11, thin_day: 0, long_shots: 1, held: 96, expected_keeps: 5.4 };
    j.profile = { ...j.profile, lastfm: { ok: false, calls: 5, failed: 5, error: "HTTP 403: Invalid API key (Last.fm error 10)", since: "2026-12-02", snapshot: "2026-11-28T03:00:00+00:00" } };
    await r.fulfill({ json: j });
  });
  const errors = await open(page);
  await expect(page.locator("#meta")).toContainText("≈ 5 keeps expected");
  await expect(page.locator("#meta")).toContainText("96 under a 13% chance wait");
  // the cards say a chance, in the build's order; the long shot is last and says what it is
  const scores = await page.locator("#list .card .score").allTextContents();
  expect(scores[0]).toBe("62%");
  expect(scores.every(s => /^\d+%$/.test(s))).toBe(true);
  const shot = page.locator("#list .card.long-shot");
  await expect(shot).toHaveCount(1);
  await expect(shot.locator(".score")).toHaveText("4%");
  await expect(shot.locator(".score")).toHaveAttribute("title", /long shot/);
  await expect(shot.locator(".reasons")).toContainText("a long shot");
  // Last.fm refusing the key is said in words (to curators: the element is theirs), with what to do about it
  const notice = page.locator("#notice");
  await expect(notice).toHaveJSProperty("hidden", false);
  await expect(notice).toContainText("refused the station's API key since 2026-12-02");
  await expect(notice).toContainText("2026-11-28");
  await expect(notice.locator("a")).toHaveAttribute("href", "https://www.last.fm/api/accounts");
  // ⚙ → Stats: the test the model passed, whether its chances came true, and what moves a card
  await page.click("#settings-btn");
  await page.click("#s-stats");
  const stats = page.locator("#stats-body");
  await expect(stats).toContainText("73% of the time; the hand-weighted score managed 65%");
  await expect(stats).toContainText("Today's bar is a 13% chance");
  await expect(stats).toContainText("most likely fifth");
  await expect(stats).toContainText("said 60% · kept 53%");
  await expect(stats).toContainText("the act's last card was kept");
  await expect(stats).toContainText("released this year");
  expect(errors).toEqual([]);
});

test("a day no model ranked reads as before: scores, no notice, and Stats says the model is standing down", async ({ page }) => {
  await page.route("**/data/feed.json", async r => { const j = await (await r.fetch()).json(); delete j.model; delete j.quality; for (const it of j.items) { delete it.p; delete it.long_shot; } if (j.profile) delete j.profile.lastfm; await r.fulfill({ json: j }); });
  const errors = await open(page);
  await expect(page.locator("#list .card").first()).toBeVisible();
  const scores = await page.locator("#list .card .score").allTextContents();
  expect(scores.some(s => s.includes("%"))).toBe(false);
  await expect(page.locator("#meta")).not.toContainText("keeps expected");
  await expect(page.locator("#notice")).toHaveJSProperty("hidden", true);
  await page.click("#settings-btn");
  await page.click("#s-stats");
  await expect(page.locator("#stats-body")).toContainText("Not ranking today");
  expect(errors).toEqual([]);
});

test("the player lines up with the list and its three zones share one frame", async ({ browser }) => {
  for (const [width, height] of [[1536, 800], [1100, 800], [800, 700]]) {
    const ctx = await browser.newContext({ viewport: { width, height }, serviceWorkers: "block" });
    const page = await ctx.newPage();
    await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, route => route.abort());
    await page.goto("/index.html");
    await page.locator("#list .card .art").first().click();
    await expect(page.locator("#player")).toBeVisible();
    await page.evaluate(() => document.body.classList.add("curator"));   // the verdict column at its fullest
    for (const extra of [0, 60]) {   // as drawn, then with a zone grown well past the video's own height
      const box = await page.evaluate(px => {
        /** @type {HTMLElement} */ (document.querySelector(".np-spec")).style.paddingBottom = `${px}px`;
        const rect = sel => { const r = document.querySelector(sel).getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }; };
        return { list: rect("#list"), frame: rect(".player-frame"), meta: rect(".player-meta"), side: rect(".player-side"),
          thumbs: new Set([...document.querySelectorAll(".player-side .thumbs .btn")].map(b => Math.round(b.getBoundingClientRect().top))).size };
      }, extra);
      const at = `${width}px wide, +${extra}px`;
      expect(box.frame.left, at).toBeCloseTo(box.list.left, 0);
      expect(box.side.right, at).toBeCloseTo(box.list.right, 0);
      for (const zone of [box.meta, box.side]) { expect(zone.top, at).toBeCloseTo(box.frame.top, 0); expect(zone.bottom, at).toBeCloseTo(box.frame.bottom, 0); }
      expect(box.frame.bottom - box.frame.top, at).toBeGreaterThanOrEqual(204);
      expect(box.thumbs, at).toBe(1);
    }
    await ctx.close();
  }
});
