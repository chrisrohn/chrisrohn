"use strict";
// Find a ride: say how much (a workout, a time or a distance) and what kind (quiet, the most climbing, the most dirt), and get
// three to choose from, on back roads and bike routes. The engine is route-core.js; this is its page: the map, the panel, and
// the three services it asks (BRouter for roads, OpenStreetMap's Overpass for the main-road crossings, Open-Meteo for heights
// and wind). "Ride it" keeps the route with ride mode's own and opens it there. Where you start stays on this phone; the
// services only see the points a route goes through.
(async () => {
  const UI = /** @type {any} */ (self).FitnessUI, C = /** @type {any} */ (self).RideCore, E = /** @type {any} */ (self).RouteCore, DB = UI.db;
  const $ = id => /** @type {any} */ (document.getElementById(id));
  const all = q => /** @type {any[]} */ ([...document.querySelectorAll(q)]);
  const ls = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { if (v == null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const jget = (k, d) => { try { return JSON.parse(ls.get(k) || "null") ?? d; } catch { return d; } };
  const el = (tag, cls = "", text = "") => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };
  const timed = (url, ms = 8000, init = {}) => { const ctl = new AbortController(), t = setTimeout(() => ctl.abort(), ms); return fetch(url, { ...init, signal: ctl.signal }).finally(() => clearTimeout(t)); };
  const point = p => (p && Number.isFinite(+p.lat) && Number.isFinite(+p.lon) && Math.abs(+p.lat) <= 85 && Math.abs(+p.lon) <= 180 ? { lat: +p.lat, lon: +p.lon } : null);
  UI.deviceDark.addEventListener("change", () => { UI.apply(); restyle(); });

  // ── you: the sync's numbers, as ride mode has them ────────────────────────────────────────────────────────
  const cfg = (await UI.config("route-data")) || { days: [] };
  const own = (jget("fitness-ride-prefs", {}) || {}).own || {}, mine = k => (Array.isArray(own[k]) && +own[k][0] > 0 ? +own[k][0] : undefined);
  const you = E.rider({ ...cfg, ftp: mine("ftp") ?? cfg.ftp, weight_kg: mine("weight") ?? cfg.weight_kg });
  const km = (ls.get("fitness-units") || (cfg.units === "metric" ? "km" : "mi")) === "km", UNIT = km ? 1000 : 1609.344, unit = km ? "km" : "mi";
  const dist = m => `${(m / UNIT).toFixed(m / UNIT < 9.95 ? 1 : 0)} ${unit}`, short = m => (m / UNIT < 0.1 ? (km ? `${Math.round(m / 10) * 10} m` : `${Math.round(m * 3.28084 / 50) * 50} ft`) : `${(m / UNIT).toFixed(1)} ${unit}`);
  const high = m => `${Math.round(km ? m : m * 3.28084).toLocaleString()} ${km ? "m" : "ft"}`;
  const hm = s => { const m = Math.round(s / 60); return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`; };
  $("speed").textContent = you.from === "rides" ? `Times are at your endurance pace, learned from your last ${you.rides} outdoor rides.`
    : you.from === "ftp" ? "Times are worked out from your FTP and weight. They'll follow your own rides once the sync has five." : "Times are a guess until your training data is on this phone.";

  // ── the days with something to ride: each as it's ridden outside ──────────────────────────────────────────
  const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`, today = iso(new Date());
  const days = (Array.isArray(cfg.days) ? cfg.days : []).filter(d => d && d.date >= today && !d.race && !d.leg)
    .map(d => { const o = d.indoor && d.other && !d.other.indoor ? { ...d, ...d.other } : d; return { date: String(d.date), title: String(o.title || "Ride"), session: String(o.session || ""), steps: Array.isArray(o.steps) ? o.steps : [], inside: !!d.indoor }; })
    .map(d => ({ ...d, secs: d.steps.reduce((a, s) => a + (+s.min || 0) * 60, 0) })).filter(d => d.secs >= 20 * 60);
  const DOW = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  for (const [i, d] of days.entries()) $("day").add(new Option(`${d.date === today ? "Today" : DOW[new Date(`${d.date}T12:00`).getDay()]} · ${d.title} · ${hm(d.secs)}`, String(i)));

  // ── what you asked for, kept for next time ────────────────────────────────────────────────────────────────
  const saved = jget("fitness-route-ask", {}) || {}, q = new URLSearchParams(location.search), asked = days.findIndex(d => d.date === q.get("day"));
  const num = (x, lo, hi, d) => (Number.isFinite(+x) && +x >= lo && +x <= hi ? +x : d), one = (x, xs) => (xs.includes(x) ? x : xs[0]);
  const A = {
    goal: asked >= 0 ? "workout" : days[0] && days[0].date === today && !days[0].inside ? "workout" : one(saved.goal, ["time", "distance", "workout", "climb"]),
    day: Math.max(0, asked), mins: num(saved.mins, 30, 720, 90), dist: num(saved.dist, 5, 200, km ? 40 : 25), kind: one(saved.kind, ["quiet", "climb", "gravel"]), climb: num(saved.climb, 50, 20000, km ? 300 : 1000), top: one(saved.top, ["any", "paved", "dirt"]), land: "auto",
    paved: saved.paved === true, laps: saved.laps !== false, from: one(saved.from, ["home", "here"]),
  };
  if (!days.length && A.goal === "workout") A.goal = "time";
  if (!days.length) $("ask-form").querySelector("[data-goal=workout]").hidden = true;
  const keepAsk = () => ls.set("fitness-route-ask", JSON.stringify({ goal: A.goal, mins: A.mins, dist: A.dist, kind: A.kind, climb: A.climb, top: A.top, paved: A.paved, laps: A.laps, from: A.from === "pin" ? "home" : A.from }));
  let home = point(jget("fitness-ride-home", null)), here = null, pinned = null, through = [], avoid = (jget("fitness-route-avoid", []) || []).map(point).filter(Boolean).slice(0, 40);
  const start = () => (A.from === "pin" ? pinned : A.from === "here" ? here : home);
  const msg = t => { $("msg").textContent = t; };

  const nothing = () => (A.goal !== "climb" ? "Nothing the right size came back from here. Try another distance or start." : A.laps ? "Couldn't find that much climbing from here. Try less, or another start." : "There isn't that much climbing in reach without repeating a hill. Turn on repeats under Options, or try less.");
  const hardDay = () => A.goal === "workout" && days[A.day] && E.efforts(days[A.day].steps).some(i => i.hard);
  function paint() {
    const press = (sel, key, v) => all(sel).forEach(b => b.setAttribute("aria-pressed", String(b.dataset[key] === v)));
    press("[data-goal]", "goal", A.goal); press("[data-kind]", "kind", A.kind); press("[data-land]", "land", A.land); press("[data-top]", "top", A.top);
    $("by-workout").hidden = A.goal !== "workout"; $("by-amount").hidden = A.goal === "workout";
    $("kinds").hidden = hardDay() || A.goal === "climb"; $("tops").hidden = $("typed").hidden = A.goal !== "climb"; $("amount").hidden = A.goal === "climb"; $("o-paved-row").hidden = A.goal === "climb";
    if (document.activeElement !== $("amount-in")) $("amount-in").value = String(A.climb);
    $("amount-in").max = km ? "6000" : "20000"; $("amount-unit").textContent = `${km ? "m" : "ft"} up`; $("lands").hidden = !hardDay();
    if (A.goal === "workout") {
      const d = days[A.day]; $("day").value = String(A.day);
      const land = hardDay() ? E.terrainFor(E.efforts(d.steps)) : "";
      $("day-what").textContent = `${d.session}${land ? ` ${land === "hill" ? "Best up a hill." : "Best on a clear road: few stops, long sight lines."}` : ""}${d.inside ? " (Planned for the trainer.)" : ""}`.trim();
    }
    $("amount").innerHTML = A.goal === "distance" ? `${A.dist}<small>${unit}</small>` : `${hm(A.mins * 60)}<small>h</small>`;
    $("from-home").hidden = !home; $("from-home").setAttribute("aria-pressed", String(A.from === "home" && !!home)); $("from-here").setAttribute("aria-pressed", String(A.from === "here"));
    $("set-home").hidden = !start() || (A.from === "home" && !!home);
    $("from-what").textContent = A.from === "pin" && pinned ? "the pin on the map" : "or tap the map";
    $("o-paved").checked = A.paved; $("o-laps").checked = A.laps;
    $("pins").replaceChildren(...[["Ride through", through], ["Avoid", avoid]].flatMap(([name, list]) => /** @type {any[]} */ (list).map((p, i) => {
      const li = el("li"), b = el("button", "chip", "Remove"); /** @type {any} */ (b).type = "button"; b.setAttribute("aria-label", `Remove ${name} ${i + 1}`);
      b.addEventListener("click", () => { list.splice(i, 1); changed(); });
      li.append(el("span", "", `${name} ${i + 1}`), b); return li;
    })));
    drawPins();
  }
  function changed() { ls.set("fitness-route-avoid", avoid.length ? JSON.stringify(avoid) : null); keepAsk(); paint(); }
  all("[data-goal]").forEach(b => b.addEventListener("click", () => { A.goal = b.dataset.goal; changed(); drawDirt(); }));
  all("[data-kind]").forEach(b => b.addEventListener("click", () => { A.kind = b.dataset.kind; if (A.kind === "gravel") A.paved = false; changed(); drawDirt(); }));
  all("[data-land]").forEach(b => b.addEventListener("click", () => { A.land = b.dataset.land; changed(); }));
  all("[data-top]").forEach(b => b.addEventListener("click", () => { A.top = b.dataset.top; changed(); }));
  $("day").addEventListener("change", () => { A.day = +$("day").value; A.land = "auto"; changed(); });
  const CLIMB = km ? [50, 6000, 50] : [100, 20000, 250];
  const setClimb = v => { A.climb = Math.max(CLIMB[0], Math.min(CLIMB[1], Math.round(v))); };
  $("amount-in").addEventListener("input", () => { const v = $("amount-in").valueAsNumber; if (v >= CLIMB[0] && v <= CLIMB[1]) { A.climb = Math.round(v); keepAsk(); } });
  $("amount-in").addEventListener("change", () => { const v = $("amount-in").valueAsNumber; if (Number.isFinite(v)) setClimb(v); $("amount-in").value = String(A.climb); changed(); });
  const step = up => { if (A.goal === "climb") { setClimb((up > 0 ? Math.floor(A.climb / CLIMB[2]) : Math.ceil(A.climb / CLIMB[2])) * CLIMB[2] + up * CLIMB[2]); $("amount-in").value = String(A.climb); } else if (A.goal === "distance") A.dist = Math.max(5, Math.min(km ? 200 : 150, A.dist + up * 5)); else A.mins = Math.max(30, Math.min(720, A.mins + up * 15)); changed(); };
  $("less").addEventListener("click", () => step(-1)); $("more").addEventListener("click", () => step(1));
  $("o-paved").addEventListener("change", () => { A.paved = $("o-paved").checked; if (A.paved && A.kind === "gravel") A.kind = "quiet"; changed(); });
  $("o-laps").addEventListener("change", () => { A.laps = $("o-laps").checked; changed(); });
  $("from-home").addEventListener("click", () => { A.from = "home"; changed(); centre(); });
  $("from-here").addEventListener("click", () => locate());
  $("set-home").addEventListener("click", () => { const p = start(); if (!p) return; home = { lat: Math.round(p.lat * 1e5) / 1e5, lon: Math.round(p.lon * 1e5) / 1e5 }; ls.set("fitness-ride-home", JSON.stringify(home)); A.from = "home"; changed(); msg("Home saved on this phone."); });
  /** Where you are now. @returns {Promise<boolean>} */
  async function locate() {
    A.from = "here"; msg("Finding where you are…"); paint();
    try {
      const p = await new Promise((ok, no) => navigator.geolocation.getCurrentPosition(ok, no, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 }));
      here = { lat: p.coords.latitude, lon: p.coords.longitude }; msg(""); changed(); centre(); return true;
    } catch { msg("Couldn't get your location. Tap the map where you start."); return false; }
  }

  // ── the services ──────────────────────────────────────────────────────────────────────────────────────────
  const ROUTER = "https://brouter.de/brouter", BUILTIN = { gravel: "gravel", climb: "trekking", open: "fastbike-verylowtraffic", quiet: "fastbike-verylowtraffic" };
  // the router is a free public one that turns away a burst (a refusal a page can't read: it looks like a lost connection), so
  // requests start a little apart, and one it refuses waits and asks again
  let slot = 0;
  async function ask(url, ms, init = {}) {
    for (let go = 0; ; go++) {
      const at = Math.max(Date.now(), slot); slot = at + 700;
      await new Promise(ok => setTimeout(ok, at - Date.now()));
      let r = null, text = "";
      try { r = await timed(url, ms, init); text = await r.text(); } catch (e) { if (go >= 3 || !navigator.onLine || /** @type {any} */ (e).name === "AbortError") throw Object.assign(new Error("router"), { down: true }); }
      if (r && (go >= 3 || !([403, 429, 503].includes(r.status) || /watchdog/.test(text.slice(0, 200))))) { if ([403, 429, 502, 503, 504].includes(r.status)) throw Object.assign(new Error("router"), { down: true }); return { ok: r.ok, status: r.status, text }; }
      slot = Math.max(slot, Date.now() + 2000 * (go + 1) ** 1.5);
    }
  }
  const uploads = new Map();   // the planner's own road preferences, given to the router once per visit
  function roads(style) {
    const paved = A.goal === "climb" ? A.top === "paved" : A.paved, key = `${style}:${paved}`;
    if (!uploads.has(key)) uploads.set(key, (async () => {
      for (const crossing of [true, false]) {   // a router with older map data doesn't know crossings: ask again without them
        const r = await ask(`${ROUTER}/profile`, 20000, { method: "POST", body: E.profile({ style, paved, crossing }) });
        const j = JSON.parse(r.text);
        if (r.ok && !j.error && /^custom_\d+$/.test(j.profileid)) return j.profileid;
      }
      throw new Error("profile");
    })().catch(e => { if (e.down) { uploads.delete(key); throw e; } return BUILTIN[style] || "trekking"; }));   // its own low-traffic and gravel profiles stand in
    return uploads.get(key);
  }
  const io = {
    async route(points, nogos, style, walls = []) {
      const r = await ask(`${C.brouterVia(points, await roads(style)).replace("&timode=3", "")}${nogos.length ? `&nogos=${nogos.map(g => `${g.lon.toFixed(6)},${g.lat.toFixed(6)},${Math.round(g.r)}`).join("|")}` : ""}${walls.length ? `&polylines=${walls.map(w => w.map(p => `${p.lon.toFixed(5)},${p.lat.toFixed(5)}`).join(",")).join("|")}` : ""}`, 45000);
      const text = r.text;
      if (!r.ok || !text.trimStart().startsWith("{")) throw new Error(text.slice(0, 200) || `router ${r.status}`);
      return JSON.parse(text);
    },
    /** The map's own tiles, decoded: every road, path and trail near the start (kept in the map's offline cache, so once is enough). */
    async tiles(list) {
      const t = await (await timed("https://tiles.openfreemap.org/planet", 10000)).json(), url = t.tiles && t.tiles[0], out = [], left = list.slice();
      if (!url) throw new Error("tiles");
      await Promise.all(Array.from({ length: 8 }, async () => {
        while (left.length) {
          const [z, x, y] = left.pop();
          for (let go = 0; go < 2; go++) try {
            const r = await timed(url.replace("{z}", z).replace("{x}", x).replace("{y}", y), 20000);
            if (r.ok) { out.push({ tile: [z, x, y], lines: C.mvtLines(new Uint8Array(await r.arrayBuffer()), z, x, y, ["transportation"]).transportation }); break; }
            if (r.status === 404) break;   // open water: nothing there
          } catch { /* once more, then without it */ }
        }
      }));
      if (out.length < list.length * 0.8) throw new Error("tiles");
      return out;
    },
    /** The ground's height, as tiles of pixels: red, green and blue make a height in metres. */
    async terrain(list) {
      const out = [], left = list.slice();
      await Promise.all(Array.from({ length: 6 }, async () => {
        while (left.length) {
          const [z, x, y] = left.pop();
          for (let go = 0; go < 2; go++) try {
            const r = await timed(`https://s3.amazonaws.com/elevation-tiles-prod/terrarium/${z}/${x}/${y}.png`, 20000);
            if (!r.ok) break;
            const b = await createImageBitmap(await r.blob(), { colorSpaceConversion: "none", premultiplyAlpha: "none" }), cv = document.createElement("canvas"); cv.width = b.width; cv.height = b.height;
            const g = /** @type {any} */ (cv.getContext("2d", { willReadFrequently: true })); g.drawImage(b, 0, 0);
            const d = g.getImageData(0, 0, b.width, b.height).data, h = new Float32Array(b.width * b.height);
            for (let i = 0; i < h.length; i++) h[i] = d[4 * i] * 256 + d[4 * i + 1] + d[4 * i + 2] / 256 - 32768;
            out.push({ z, x, y, size: b.width, h }); b.close(); break;
          } catch { /* once more, then without it */ }
        }
      }));
      if (out.length < list.length * 0.8) throw new Error("terrain");
      return out;
    },
    far: m => dist(m),
    dirt(all) { M.dirt = all; drawDirt(); },
    async heights(points) {
      const p = new URLSearchParams({ latitude: points.map(x => x.lat.toFixed(4)).join(","), longitude: points.map(x => x.lon.toFixed(4)).join(",") });
      const r = await timed(`https://api.open-meteo.com/v1/elevation?${p}`, 10000);
      if (!r.ok) throw new Error(`heights ${r.status}`);
      return (await r.json()).elevation;
    },
    async crossings(query) {
      const r = await timed("https://overpass-api.de/api/interpreter", 30000, { method: "POST", body: new URLSearchParams({ data: query }) });
      if (!r.ok) throw new Error(`crossings ${r.status}`);
      return r.json();
    },
  };
  /** Where the wind is from, for a ride today: out into it, home with it. */
  async function wind(p) {
    if (A.goal === "workout" && days[A.day].date !== today) return null;
    try {
      const r = await timed(`https://api.open-meteo.com/v1/forecast?${new URLSearchParams({ latitude: p.lat.toFixed(2), longitude: p.lon.toFixed(2), current: "wind_speed_10m,wind_direction_10m", wind_speed_unit: "kmh" })}`, 5000), j = await r.json();
      return j.current && j.current.wind_speed_10m >= 10 && Number.isFinite(j.current.wind_direction_10m) ? j.current.wind_direction_10m : null;
    } catch { return null; }
  }

  // ── finding ───────────────────────────────────────────────────────────────────────────────────────────────
  let run = 0, turn = 0, rides = [], on = 0, busy = false, lastAsk = "";
  $("ask-form").addEventListener("submit", e => { e.preventDefault(); find(); });
  async function find() {
    if (!start() && !(await locate())) return;
    const from = start();
    const same = JSON.stringify([A, from, through, avoid]);
    turn = same === lastAsk ? turn + 1 : 0;   // asked the same again: other ways round
    lastAsk = same;
    const me = ++run, d = days[A.day];
    busy = true; rides = []; on = 0; $("find").disabled = true; $("find").textContent = "Looking…"; msg("Looking down the back roads…"); paintRides(); drawRides();
    try {
      const goal = A.goal === "climb" ? { kind: "climb", gain: km ? A.climb : A.climb * 0.3048, surface: A.top } : A.goal === "distance" ? { kind: "distance", metres: A.dist * UNIT } : A.goal === "time" ? { kind: "time", secs: A.mins * 60 } : { kind: "workout", steps: d.steps, secs: d.secs, terrain: A.land };
      const got = await E.plan({ start: from, goal, style: A.kind, paved: A.goal === "climb" ? A.top === "paved" : A.paved, laps: A.laps, you, avoid, through, wind: await wind(from), turn }, io,
        (best, note) => { if (me !== run) return; const cur = rides[on] && rides[on].raw; rides = best; on = Math.max(0, best.findIndex(r => r.raw === cur)); msg(note); paintRides(); drawRides(); }, () => me !== run);
      if (me !== run) return;
      const flat = got.length && got[0].fit && A.land === "auto" && got[0].land === "road" && E.terrainFor(E.efforts(d.steps)) === "hill";
      rides = got; on = 0; msg(flat ? "No hill near here is long enough for these efforts, so they're on the clearest road." : got.length ? "" : nothing()); paintRides();
      document.body.classList.toggle("found", got.length > 0);
      if (M.map) M.map.resize();
      drawRides(true);
      if (got.length && innerWidth < 860) $("rides").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
    } catch (e) {
      if (me !== run) return;
      msg(!navigator.onLine ? "You're offline. Finding a route needs a signal; your saved routes are in ride mode." : /** @type {any} */ (e).message === "router" ? "The route service didn't answer. It's free and sometimes busy: try again in a minute." : nothing());
    } finally { if (me === run) { busy = false; $("find").disabled = false; $("find").textContent = rides.length ? "Show me others" : "Find my ride"; } }
  }
  for (const id of ["ask-form"]) $(id).addEventListener("click", () => { if (!busy) $("find").textContent = rides.length && JSON.stringify([A, start(), through, avoid]) === lastAsk ? "Show me others" : "Find my ride"; });

  // ── the three, and the one you're looking at ──────────────────────────────────────────────────────────────
  const pct = x => `${Math.round(100 * x)}%`;
  function facts(r) {
    const s = r.sv, T = Math.max(1, s.total), out = [], add = (k, v, bad = false) => out.push([k, v, bad]);
    add("Quiet roads and paths", pct(s.quiet / T));
    if (s.bike / T >= 0.02) add("On bike routes", pct(s.bike / T));
    add("Dirt and gravel", s.dirt / T < 0.01 ? "None mapped" : `${pct(s.dirt / T)} · ${dist(s.dirt)}`);
    if (s.guess > 300) add("Of that, trail with no surface mapped", dist(s.guess));
    add("Main road", s.major < 30 ? "None" : `${short(s.major)}${s.major > s.longestMajor + 60 ? `, ${short(s.longestMajor)} at most in one go` : ""}`, s.longestMajor > 1200);
    const X = s.crossings + s.litCrossings, bad = [...new Set(s.halts.filter(h => h.kind === "cross" && h.road).map(h => h.road))].slice(0, 3).join(", ");
    add("Main-road crossings", !s.checked ? (s.crossings ? `${s.crossings} without a light (not double-checked)` : s.guessed ? "No busy one without a light (not double-checked)" : "Not checked") : !X ? "None" : s.crossings ? `${s.litCrossings} of ${X} at a light${bad ? `, none at ${bad}` : ""}` : X === 1 ? "1, at a light" : `All ${X} at a light`, s.crossings > 0);
    const some = (n, one) => `${n || "No"} ${one}${n === 1 ? "" : "s"}`;
    add("On the way (as mapped)", `${some(s.stops, "stop sign")}, ${some(s.lights, "light").toLowerCase()}`);
    if (r.laps.length > 3) { const n = r.laps.map(l => l.n), lo = Math.min(...n), hi = Math.max(...n); add("The hills", `${r.laps.length}, ${lo === hi ? lo : `${lo} to ${hi}`} times each`); }
    else if (A.goal === "climb" && !r.laps.length && s.repeat / T > 0.08) add("Road ridden twice", `${pct(s.repeat / T)} · no hill repeated on purpose`);
    if (r.laps.length <= 3) for (const l of r.laps) add(l.stretch ? "Clear stretch" : "The hill", l.stretch ? `${dist(l.len)}, ridden ${l.n} times` : `${dist(l.len)}, ${high(l.gain)} up${l.len ? ` (${pct(l.gain / l.len)})` : ""}, ${l.n} times`);
    if (r.fit) r.fit.efforts.forEach((e, i) => add(`Effort ${i + 1} · ${Math.round(e.min * 10) / 10} min`, `Start at ${dist(e.from)}, ${hm(e.at)} · ${e.stops ? `${e.stops} stop${e.stops > 1 ? "s" : ""}` : "no stops"}${e.up > 0.5 ? " · uphill" : e.sight >= 0.8 ? " · clear view" : ""}`, e.stops > 0));
    return out;
  }
  function hills(r) {
    const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg"), p = r.route.prof;
    svg.setAttribute("viewBox", "0 0 1000 100"); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("class", "hills"); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", `Elevation: ${high(r.route.gain)} of climbing`);
    if (!p) return svg;
    const n = Math.min(400, p.ele.length), span = Math.max(30, p.max - p.min), pts = Array.from({ length: n }, (_, i) => `${(i / (n - 1) * 1000).toFixed(1)},${(94 - (p.ele[Math.round(i / (n - 1) * (p.ele.length - 1))] - p.min) / span * 86).toFixed(1)}`);
    const put = (tag, cls, at) => { const e = document.createElementNS(NS, tag); e.setAttribute("class", cls); for (const k of Object.keys(at)) e.setAttribute(k, String(at[k])); svg.append(e); };
    put("polygon", "ground", { points: `0,100 ${pts.join(" ")} 1000,100` });
    for (const e of (r.fit && r.fit.efforts) || []) put("rect", "eff", { x: e.from / r.route.total * 1000, y: 0, width: Math.max(2, (e.to - e.from) / r.route.total * 1000), height: 100 });
    put("polyline", "line", { points: pts.join(" ") });
    return svg;
  }
  function paintRides() {
    $("rides").replaceChildren(...rides.map((r, i) => {
      const li = el("li", i === on ? "on" : ""), b = /** @type {any} */ (el("button", "pick")), s = r.sv, T = Math.max(1, s.total);
      b.type = "button"; b.setAttribute("aria-expanded", String(i === on));
      b.append(el("b", "", r.name), el("span", "nums", `${dist(r.route.total)} · ${high(r.route.gain)} up · ${hm(r.secs)}`),
        el("span", "sub", [`${pct(s.quiet / T)} quiet`, s.dirt / T >= 0.05 ? `${pct(s.dirt / T)} dirt` : "", A.goal === "climb" ? (r.laps.length ? "" : "no repeats") : "", s.checked && s.crossings ? `${s.crossings} crossing${s.crossings > 1 ? "s" : ""} without a light` : "",
          r.fit ? (r.fit.efforts.length && r.fit.clean === r.fit.efforts.length ? "every effort uninterrupted" : `${r.fit.clean} of ${r.fit.efforts.length + r.fit.missed} efforts uninterrupted`) : ""].filter(Boolean).join(" · ")));
      b.addEventListener("click", () => { on = i; paintRides(); drawRides(true); });
      li.append(b);
      if (i === on) {
        const open = el("div", "open"), ul = el("ul", "facts"), act = el("div", "ract");
        for (const [k, v, bad] of facts(r)) { const x = el("li", bad ? "bad" : ""); x.append(el("span", "", k), el("span", "", v)); ul.append(x); }
        const btn = (t, cls, fn) => { const x = /** @type {any} */ (el("button", `chip ${cls}`, t)); x.type = "button"; x.addEventListener("click", () => fn(x)); act.append(x); };
        btn("Ride it", "primary", async () => { const id = await keep(r); if (!id) return; ls.set("fitness-ride-route", id); location.href = "ride.html?page=map"; });
        btn("Save", "", async x => { if (await keep(r)) { x.textContent = "Saved"; x.disabled = true; } });
        btn("GPX", "", () => {
          const url = URL.createObjectURL(new Blob([C.routeGPX(C.analyze(E.toRoute(r)))], { type: "application/gpx+xml" })), a = /** @type {any} */ (el("a"));
          a.href = url; a.download = `${r.name.replace(/[^\w\d-]+/g, "-").replace(/^-|-$/g, "")}-${(r.route.total / UNIT).toFixed(0)}${unit}.gpx`; a.click(); setTimeout(() => URL.revokeObjectURL(url), 10000);
        });
        open.append(hills(r), act, ul); li.append(open);
      }
      return li;
    }));
  }
  /** The route into ride mode's own list (once), its marks and all. */
  async function keep(r) {
    if (r.kept) return r.kept;
    try {
      const raw = E.toRoute(r), id = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 7)}`, a = C.analyze({ ...raw, id });
      await DB.put("routes", C.storable({ ...raw, name: `${raw.name} · ${dist(a.total)}` }, { id, added: Date.now(), dist: a.total, gain: a.gain, climbs: a.climbs.length, turns: a.turns.length, made: true }));
      return (r.kept = id);
    } catch { msg("This browser won't keep routes (private mode?). Use GPX instead."); return null; }
  }

  // ── the map (MapLibre, OpenFreeMap), or the lines drawn plainly without it ─────────────────────────────────
  const M = { dirt: null, map: null, lib: null, ready: false, plain: false, marks: [], pins: [] }, STYLE = "https://tiles.openfreemap.org/styles/liberty";
  const css = n => getComputedStyle(document.body).getPropertyValue(n).trim() || "#888", dark = () => document.documentElement.dataset.theme !== "light";
  const fc = f => ({ type: "FeatureCollection", features: f }), line = (pts, properties = {}) => ({ type: "Feature", properties, geometry: { type: "LineString", coordinates: pts.map(p => [p.lon, p.lat]) } });
  async function openMap() {
    const plain = why => { M.plain = true; $("map").hidden = true; $("crumb").hidden = false; $("mapnote").textContent = why; $("mapnote").hidden = !why; drawRides(); };
    try {
      const probe = document.createElement("canvas");
      if (!(probe.getContext("webgl2") || probe.getContext("webgl"))) return plain("This browser can't draw the full map; showing the route's shape.");
      if (!document.querySelector("link[data-maplibre]")) { const l = /** @type {any} */ (el("link")); l.rel = "stylesheet"; l.href = "vendor/maplibre-gl.css"; l.dataset.maplibre = "1"; document.head.append(l); }
      M.lib = await import("./vendor/maplibre-gl.mjs");
      let style = null;
      try { const r = await timed(STYLE, 8000); if (r.ok) { const j = await r.json(); style = dark() ? C.nightStyle(j) : j; } } catch { /* below: a blank ground still shows the routes */ }
      if (!style) { $("mapnote").textContent = "The map's roads didn't load; routes still show."; $("mapnote").hidden = false; } else $("mapnote").hidden = true;
      const s = start(), map = new M.lib.Map({ container: "map", style: style || { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": css("--raised") } }] }, center: s ? [s.lon, s.lat] : [-85.6, 43.2], zoom: s ? 11 : 6, attributionControl: { compact: true }, dragRotate: false, pitchWithRotate: false, maxPitch: 0 });
      M.map = map;
      map.on("error", () => { /* a missing tile: the rest still draws */ });
      map.on("load", () => {
        M.ready = true;
        for (const l of map.getStyle().layers || []) if (l["source-layer"] === "poi" || /^poi/.test(l.id)) map.setLayoutProperty(l.id, "visibility", "none");
        for (const id of ["dirt", "others", "effort", "road"]) map.addSource(id, { type: "geojson", data: fc([]) });
        const join = { "line-join": "round", "line-cap": "round" }, w = (a, b) => ["interpolate", ["linear"], ["zoom"], 9, a, 15, b];
        map.addLayer({ id: "dirt", type: "line", source: "dirt", layout: join, paint: { "line-color": css("--s3"), "line-width": w(1, 3), "line-opacity": 0.65 } });
        map.addLayer({ id: "others", type: "line", source: "others", layout: join, paint: { "line-color": css("--muted"), "line-width": w(2, 5), "line-opacity": 0.7 } });
        map.addLayer({ id: "effort", type: "line", source: "effort", layout: join, paint: { "line-color": css("--s2"), "line-width": w(12, 24), "line-opacity": 0.4 } });
        map.addLayer({ id: "casing", type: "line", source: "road", layout: join, paint: { "line-color": dark() ? "#000000" : "#ffffff", "line-width": w(6, 13) } });
        map.addLayer({ id: "road", type: "line", source: "road", layout: join, paint: { "line-color": ["match", ["get", "kind"], "major", css("--ink"), "dirt", css("--s3"), "path", css("--s2"), css("--accent")], "line-width": w(3.5, 8) } });
        drawDirt(); drawRides(true); drawPins();
      });
      map.on("click", e => {
        const hit = M.ready ? map.queryRenderedFeatures([[e.point.x - 10, e.point.y - 10], [e.point.x + 10, e.point.y + 10]], { layers: ["others"] })[0] : null;
        if (hit) { on = +hit.properties.i; paintRides(); drawRides(); return; }
        tapped(e.lngLat.lat, e.lngLat.lng);
      });
    } catch { plain("The map couldn't start here; showing the route's shape."); }
  }
  function restyle() { if (!M.map) return; M.map.remove(); Object.assign(M, { map: null, ready: false, marks: [], pins: [] }); openMap(); }
  const centre = () => { const s = start(); if (M.map && s) M.map.easeTo({ center: [s.lon, s.lat], zoom: Math.max(11, M.map.getZoom()) }); };
  const dot = (cls, text, p, label) => { const e = el("div", `dot ${cls}`, text); e.setAttribute("role", "img"); e.setAttribute("aria-label", label); return new M.lib.Marker({ element: e }).setLngLat([p.lon, p.lat]).addTo(M.map); };
  function drawPins() {
    if (!M.ready) return;
    M.pins.forEach(m => m.remove()); M.pins = [];
    const s = start();
    if (s) M.pins.push(dot("start", "S", s, "Start"));
    through.forEach((p, i) => M.pins.push(dot("", String(i + 1), p, `Ride through ${i + 1}`))); avoid.forEach(p => M.pins.push(dot("avoid", "×", p, "Avoid")));
  }
  /** Every piece of dirt the search found in reach, under the rides: what there is, and what a ride leaves out. */
  function drawDirt() {
    const l = (M.dirt && A.kind === "gravel" && A.goal !== "climb" && M.dirt.lines) || [];
    $("key-all").hidden = !l.length;
    if (M.ready) M.map.getSource("dirt").setData(fc(l.map(p => line(p))));
  }
  function drawRides(fit = false) {
    const r = rides[on];
    $("key").hidden = !r; $("key-effort").hidden = !(r && r.fit && r.fit.efforts.length);
    if (M.plain) return crumb();
    if (!M.ready) return;
    const set = (id, f) => M.map.getSource(id).setData(fc(f)), part = (a, b) => { const out = [C.pointAt(r.route, a)]; r.route.pts.forEach((p, i) => { if (r.route.cum[i] > a && r.route.cum[i] < b) out.push(p); }); out.push(C.pointAt(r.route, b)); return out; };
    set("others", rides.map((x, i) => line(x.raw.points, { i })).filter((_, i) => i !== on));
    set("road", r ? E.pieces(r.raw).map(p => line(p.pts, { kind: p.kind })) : []);
    set("effort", r && r.fit ? r.fit.efforts.map(e => line(part(e.from, e.to))) : []);
    M.marks.forEach(m => m.remove()); M.marks = [];
    if (!r) return;
    for (const h of r.sv.halts) if (h.kind === "cross") M.marks.push(dot("cross", "!", h, `Crosses ${h.road || "a main road"} without a light`)); else if (h.over) M.marks.push(dot("light", "✓", h, `Crosses ${h.road || "a main road"} at a light`));
    for (const l of r.laps) if (Number.isFinite(l.lat)) M.marks.push(dot("lap", `${l.n}×`, l, `A hill ridden ${l.n} times`));
    if (fit) M.map.fitBounds(r.route.bounds, { padding: 36, duration: 400 });
  }
  function crumb() {
    const cv = $("crumb"), g = cv.getContext("2d"), W = cv.clientWidth, H = cv.clientHeight, k = devicePixelRatio || 1;
    if (!g || !W) return;
    cv.width = W * k; cv.height = H * k; g.scale(k, k);
    if (!rides.length) return;
    const P = rides.flatMap(r => r.raw.points), la = P.map(p => p.lat), lo = P.map(p => p.lon), min = a => a.reduce((x, y) => Math.min(x, y)), max = a => a.reduce((x, y) => Math.max(x, y));
    const a0 = min(la), a1 = max(la), o0 = min(lo), o1 = max(lo), c = Math.cos((a0 + a1) / 2 * Math.PI / 180), z = Math.min((W - 40) / Math.max(1e-6, (o1 - o0) * c), (H - 40) / Math.max(1e-6, a1 - a0));
    const draw = (pts, colour, w) => { g.beginPath(); pts.forEach((p, i) => g[i ? "lineTo" : "moveTo"](W / 2 + (p.lon - (o0 + o1) / 2) * c * z, H / 2 - (p.lat - (a0 + a1) / 2) * z)); g.strokeStyle = colour; g.lineWidth = w; g.lineJoin = "round"; g.stroke(); };
    rides.forEach((r, i) => { if (i !== on) draw(r.raw.points, css("--muted"), 2); });
    const col = { major: css("--ink"), dirt: css("--s3"), path: css("--s2"), road: css("--accent") };
    for (const p of E.pieces(rides[on].raw)) draw(p.pts, col[p.kind], 4);
  }
  window.addEventListener("resize", () => { if (M.plain) crumb(); });

  // a tap on the map: start here, go through here, or never here
  let tap = null, tapMark = null;
  const closePin = () => { $("pin").hidden = true; tap = null; if (tapMark) { tapMark.remove(); tapMark = null; } };
  function tapped(lat, lon) { closePin(); tap = { lat: Math.round(lat * 1e6) / 1e6, lon: Math.round(lon * 1e6) / 1e6 }; $("pin").hidden = false; if (M.ready) tapMark = dot("", "?", tap, "The place you tapped"); }
  all("[data-pin]").forEach(b => b.addEventListener("click", () => {
    const p = tap, what = b.dataset.pin; closePin();
    if (!p || what === "no") return;
    if (what === "start") { pinned = p; A.from = "pin"; } else if (what === "through") through = [...through, p].slice(-5); else avoid = [...avoid, p].slice(-40);
    if (what !== "start") $("more-opts").open = true;
    changed();
  }));

  if ("serviceWorker" in navigator && window.isSecureContext && location.protocol !== "file:") navigator.serviceWorker.register("sw.js").catch(() => {});
  if (!home && A.from === "home") A.from = "here";
  paint(); paintRides();
  /** @type {any} */ (window).__route = { A, you, io, E, M, days, find, tapped, get rides() { return rides; } };
  openMap();
  if (asked >= 0 && start()) find();   // from "Find a route for this": straight to it
})();
