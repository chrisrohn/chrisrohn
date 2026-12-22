// The flow around a ride: the Trainer / Outside switch (dashboard and ride mode), the coach's review, and what ride mode
// does by itself: starting, laps, the rear radar, finishing a ride left open, and sending it when signal is back.
import { test, expect } from "@playwright/test";
import { deflateRawSync, inflateRawSync } from "node:zlib";
import { DATA, watch, axe } from "./fixtures.mjs";

test.use({ baseURL: "http://127.0.0.1:8766" });   // the Training app's own origin (playwright.config.mjs)

const phoneLink = d => "/#d=" + deflateRawSync(Buffer.from(JSON.stringify(d))).toString("base64url");
const today = new Date();
const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const step = (name, min, zone, lo, hi, cue = "") => ({ name, min, zone, lo, hi, cue });
const RIDE = { lthr: 160, max_hr: 185, rest_hr: 50, sex: "male", wheel_m: 2.29, fuel_every_min: 20, units: "metric", ftp: 200, weight_kg: 80,
  days: [{ date: iso(today), title: "Trainer endurance", session: "Steady", minutes: 60, load: 45, indoor: true, trainer_season: true, steps: [step("Trainer steady", 60, "z2", 81, 89)],
    other: { indoor: false, title: "Easy gravel", session: "Outside", minutes: 80, steps: [step("Gravel steady", 80, "z2", 81, 89)] } }] };
const link = plan => "/ride.html#z=" + deflateRawSync(Buffer.from(JSON.stringify(plan))).toString("base64url");
const quiet = problems => problems.filter(p => !/Failed to load resource|status of (404|503)|ERR_INTERNET_DISCONNECTED|ERR_FAILED/.test(p));
const CLOUD = JSON.stringify({ repo: "me/training-data", token: "github_pat_test", branch: "main" });
const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*", "Access-Control-Allow-Methods": "GET, POST", "Content-Type": "application/json" };
/** GitHub's API: takes the dispatches, has no state. */
async function github(page) {
  const sent = [];
  await page.context().route("https://api.github.com/**", route => {
    const req = route.request();
    if (req.method() === "POST") sent.push(JSON.parse(req.postData() || "{}").inputs);
    return req.method() === "GET" ? route.fulfill({ status: 404, headers: CORS, body: "{}" }) : route.fulfill({ status: 204, headers: CORS, body: "" });
  });
  await page.context().route(/open-meteo|openfreemap|brouter/, route => route.fulfill({ status: 503, headers: CORS, body: "" }));
  return sent;
}
const from64 = code => Buffer.from(code.replace(/^\w+:/, ""), "base64url");
/** @param {import("@playwright/test").Page} page @param {(w: any) => void} fn */
const inRide = (page, fn) => page.evaluate(`(${fn})(window.__ride)`);

test.describe("trainer or outside", () => {
  test("the season's switch turns the week at once, one day can differ, it lasts, and the sync is told", async ({ page }) => {
    const problems = watch(page), sent = await github(page);
    await page.goto(phoneLink(DATA));
    await page.locator("#tab-plan").click();
    const i = DATA.plan.days.slice(0, 7).findIndex(d => d.other), day = DATA.plan.days[i], away = day.indoor ? "out" : "in";
    expect(i).toBeGreaterThanOrEqual(0);
    await page.locator(`[data-venue="${away}"]`).click();
    await expect(page.locator(`[data-venue="${away}"]`)).toHaveAttribute("aria-pressed", "true");
    const row = page.locator(`.week-ahead details[data-day="${day.date}"]`);
    await expect(row.locator("summary .what")).toContainText(day.other.title);
    await row.locator("summary").click();
    await row.locator("[data-venue-day]").click();                       // this one day back again
    await expect(row.locator("summary .what")).toContainText(day.title);
    await expect(row).toHaveAttribute("open", "");                       // it stays open under the thumb
    expect(await axe(page)).toEqual([]);
    expect(await page.evaluate(() => localStorage.getItem("fitness-venue-pending"))).toContain("venue:");
    await page.evaluate(c => localStorage.setItem("fitness-cloud", c), CLOUD);
    await page.reload();                                                 // kept, and sent now that the sync is connected
    await expect.poll(() => sent.filter(x => x.code && x.code.startsWith("venue:")).length).toBe(1);
    expect(JSON.parse(from64(sent.find(x => x.code.startsWith("venue:")).code).toString())).toMatchObject({ mode: away, days: { [day.date]: away === "in" ? "out" : "in" } });
    expect(quiet(problems)).toEqual([]);
  });

  test("ride mode has the same switch on the session, and remembers it", async ({ page }) => {
    const problems = watch(page);
    await github(page);
    await page.goto(link(RIDE));
    await expect(page.locator("#venue")).toBeVisible();
    await expect(page.locator('#venue [data-where="in"]')).toHaveAttribute("aria-pressed", "true");
    await page.locator('#venue [data-where="out"]').click();
    await expect(page.locator("#day option").first()).toContainText("Easy gravel");
    await expect(page.locator("#step-name")).toContainText("Easy gravel");
    expect(await page.evaluate(() => JSON.parse(localStorage.getItem("fitness-venue") || "{}").days)).toEqual({ [iso(today)]: "out" });
    await page.goto("about:blank"); await page.goto(link(RIDE));
    await expect(page.locator('#venue [data-where="out"]')).toHaveAttribute("aria-pressed", "true");
    expect(await axe(page)).toEqual([]);
    expect(quiet(problems)).toEqual([]);
  });

  test("a season's choice ends with its season", async ({ page }) => {
    await page.goto("/ride.html");
    const got = await page.evaluate(() => {
      const V = /** @type {any} */ (window).FitnessUI.venue, dec = { date: "2026-12-20", trainer_season: true, indoor: true }, mar = { date: "2027-03-02", trainer_season: false, indoor: false };
      const v = V.set({ mode: "out" }, "2026-12-20", null, dec);
      return [V.where(dec, v), V.where({ date: "2027-01-10", trainer_season: true }, v), V.set({ mode: "in" }, "2027-02-20", null, dec) && V.where(mar, V.read(null, dec)), V.read(null, mar).mode];
    });
    expect(got).toEqual(["out", "out", "out", "auto"]);
  });

  test("the coach's review: every line judged, worst first, on the Plan tab", async ({ page }) => {
    await page.goto(phoneLink(DATA));
    await page.locator("#tab-plan").click();
    await expect(page.locator("#review li")).toHaveCount(DATA.review.items.length);
    await expect(page.locator("#review")).toContainText(DATA.review.headline);
    const order = DATA.review.items.map(x => ["fix", "watch", "good"].indexOf(x.state));
    expect(order).toEqual([...order].sort((a, b) => a - b));
  });
});

test.describe("ride mode by itself", () => {
  /** Recording, with `mins` ridden. */
  async function riding(page, mins = 30) {
    await page.goto(link(RIDE));
    await page.locator("#btn-start").click();
    await page.evaluate(m => { const w = /** @type {any} */ (window).__ride; w.S.elapsed = m * 60; w.S.moving = m * 60; w.S.dist = m * 450; w.live.hr = 140; w.live.hrAt = Date.now() + 9e5; }, mins);
    await page.waitForTimeout(1200);
  }

  test("a lap says itself over the screen; the lap, power and zone fields fill in", async ({ page }) => {
    const problems = watch(page);
    await github(page);
    await page.addInitScript(f => localStorage.setItem("fitness-ride-fields", f), JSON.stringify({ workout: ["laphr", "zone", "np", "kj", "kcal", "lastlap"], data: ["lthrpct", "avgpw", "ftppct", "wkg", "vam", "avgcad", "lapspd", "lappw", "gps"], cols: 3 }));
    await riding(page);
    await inRide(page, w => { w.live.power = 150; w.live.pw = [[Date.now(), 150]]; w.live.powerAt = Date.now() + 9e5; w.S.np4 = 160 ** 4 * 600; w.S.npSecs = 600; w.S.pwSum = 150 * 1800; w.S.pwSecs = 1800; });
    await page.waitForTimeout(4200);
    await expect(page.locator("#t-laphr")).toHaveText("140");
    await expect(page.locator("#t-zone")).toHaveText("Z2");
    await expect(page.locator("#t-np")).toContainText("160");
    await expect(page.locator("#t-kj")).toContainText(/27[0-2]/);
    await page.locator("#btn-lap").click();
    await expect(page.locator("#lapbanner")).toBeVisible();
    await expect(page.locator("#lapbanner")).toContainText("Lap 1");
    await expect(page.locator("#lapbanner")).toContainText("140 bpm");
    await expect(page.locator("#t-lastlap")).toContainText("30:0");
    await page.locator("#tab-data").click();
    await expect(page.locator("#d-lthrpct")).toContainText("88%");
    await expect(page.locator("#d-ftppct")).toContainText("75%");
    await expect(page.locator("#d-wkg")).toHaveText("1.9");
    expect(await axe(page)).toEqual([]);
    expect(quiet(problems)).toEqual([]);
  });

  test("the rear radar: cars on the strip, nearest first, the fast one marked, and clear again", async ({ page }) => {
    await github(page);
    await riding(page);
    await inRide(page, w => {
      w.conn.radar = { gatt: { connected: true } };
      w.onRadar(new DataView(new Uint8Array([0x12, 0x83, 90, 65, 0x8F, 28, 45]).buffer));
    });
    await expect(page.locator("#radar")).toBeVisible();
    await expect(page.locator("#radar i")).toHaveCount(2);
    await expect(page.locator("#radar i.fast")).toHaveCount(1);
    await expect(page.locator("#radar-d")).toHaveText("28");
    await expect(page.locator("#radar-sr")).toHaveText("2 cars behind");
    await inRide(page, w => w.onRadar(new DataView(new Uint8Array([0x13]).buffer)));
    await expect(page.locator("#radar i")).toHaveCount(0);
    await expect(page.locator("#radar-sr")).toHaveText("Clear behind");
  });

  test("rolling with nothing recording: it asks, and Start records", async ({ page }) => {
    await github(page);
    await page.goto(link(RIDE));
    await page.evaluate(() => { const w = /** @type {any} */ (window).__ride; setInterval(() => { w.live.gpsSpeed = 6; w.live.gpsAt = Date.now(); }, 200); });
    await expect(page.locator("#rolling")).toBeVisible({ timeout: 15000 });
    await page.locator("#rolling-yes").click();
    await expect(page.locator("#btn-start")).toContainText("Pause");
    await expect(page.locator("#rolling")).toBeHidden();
  });

  test("a ride left open ends where you stopped, and is sent", async ({ page }) => {
    const sent = await github(page);
    await page.addInitScript(c => localStorage.setItem("fitness-cloud", c), CLOUD);
    await riding(page);
    await page.evaluate(() => { const w = /** @type {any} */ (window).__ride; w.S.start = Date.now() - 100 * 60e3; w.S.paused = true; w.S.pauses.push([Date.now() - 61 * 60e3, 0]); });
    await expect.poll(() => sent.filter(x => x.code.startsWith("ride:")).length).toBe(1);
    const ride = JSON.parse(inflateRawSync(from64(sent[0].code)).toString());
    expect(Math.abs((Date.now() - ride.end) / 60e3 - 61)).toBeLessThan(1);   // not the hour at the café table
    await expect(page.locator("#btn-start")).toHaveText("Start");
  });

  test("no signal at End: the ride waits, and goes when signal is back", async ({ page }) => {
    const sent = await github(page);
    await page.addInitScript(c => localStorage.setItem("fitness-cloud", c), CLOUD);
    await riding(page);
    await page.context().setOffline(true);
    await page.locator("#btn-end").click();
    await page.locator("#ask-yes").click();
    await expect(page.locator("#sum-sync")).toContainText("as soon as there");
    expect(sent.length).toBe(0);
    await page.context().setOffline(false);
    await expect.poll(() => sent.length, { timeout: 15000 }).toBeGreaterThanOrEqual(1);
    await expect(page.locator("#sum-sync")).toContainText("Garmin Connect has it in a minute or two");
    await page.waitForTimeout(1500);
    expect(sent.length).toBe(1);                                          // the page or the service worker, never both
  });
});
