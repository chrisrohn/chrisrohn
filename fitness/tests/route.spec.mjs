// The route planner (/route.html): its engine on a made-up county (roads.mjs, whose router runs the planner's own road
// profile), and the page: what you ask for, the three rides it finds, and one of them kept and opened in ride mode.
// BRouter, Overpass, Open-Meteo and the map all answer from the test.
import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { DATA, watch, axe } from "./fixtures.mjs";
import { encodeTile } from "./mvt.mjs";
import * as W from "./roads.mjs";

test.use({ baseURL: "http://127.0.0.1:8766" });
test.describe.configure({ mode: "parallel" });   // the page spaces its requests out, so its tests mostly wait

const g = /** @type {any} */ (globalThis);
g.self = g;
for (const f of ["ride-core.js", "dirt-core.js", "hill-core.js", "route-core.js"]) (0, eval)(readFileSync(new URL(`../site/${f}`, import.meta.url), "utf8"));
const E = g.RouteCore, C = g.RideCore, D = g.DirtCore, HC = g.HillCore;

const step = (min, zone, name) => ({ min, zone, name });
const VO2 = [step(15, "z2", "Warm-up"), ...[1, 2, 3, 4, 5].flatMap(i => [step(3, "z5", `VO2 ${i}/5`), step(3, "z1", "Easy")]), step(10, "z1", "Cool-down")];
const THR = [step(15, "z2", "Warm-up"), step(8, "thr", "Threshold 1/3"), step(4, "z1", "Easy"), step(8, "thr", "Threshold 2/3"), step(4, "z1", "Easy"), step(8, "thr", "Threshold 3/3"), step(10, "z1", "Cool-down")];
const you = E.rider({ ftp: 220, weight_kg: 75 });
/** Plans on the county. @param {any} ask @param {any} [over] */
async function plan(ask, over = {}) {
  const calls = { route: 0, osm: 0 };
  const io = { route: async (p, n, s, walls) => { calls.route++; return W.route(p, n, E.profile({ style: s, paved: !!ask.paved }), walls); }, heights: async p => p.map(W.ground), crossings: async () => { calls.osm++; return W.osm(); }, tiles: async () => ONE(W.mapLines()), terrain: async l => W.terrain(l), ...over };
  return { rides: await E.plan({ start: W.HOME, you, ...ask }, io), calls };
}
/** Lines as one big decoded tile (zoom 8 holds the whole county). */
const ONE = lines => [{ tile: [8, 67, 94], lines }];
const km = n => ({ kind: "distance", metres: n * 1000 });

test.describe("the planner's engine", () => {
  test("the road profile: quiet roads and bike routes first, main roads only when there's no other way, dirt when asked", () => {
    const cost = (tags, o = {}) => W.readProfile(E.profile(o)).way(tags).costfactor;
    const lane = cost({ highway: "unclassified", surface: "asphalt" }), collector = cost({ highway: "tertiary", surface: "asphalt" }), secondary = cost({ highway: "secondary", surface: "asphalt" }), primary = cost({ highway: "primary", surface: "asphalt" });
    expect(lane).toBeLessThan(collector); expect(collector).toBeLessThan(secondary); expect(secondary).toBeLessThan(primary);
    expect(primary).toBeGreaterThan(4 * lane);
    expect(cost({ highway: "unclassified", surface: "asphalt", route_bicycle_rcn: "yes" })).toBeLessThan(lane);
    expect(cost({ highway: "tertiary", surface: "asphalt", estimated_traffic_class: "5" })).toBeGreaterThan(secondary);
    expect(cost({ highway: "secondary", maxspeed: "90" })).toBeGreaterThan(cost({ highway: "secondary", maxspeed: "90", shoulder: "yes" }));
    for (const shut of [{ highway: "motorway" }, { highway: "primary", motorroad: "yes" }, { highway: "residential", access: "private" }, { route: "ferry" }]) expect(cost(shut)).toBeGreaterThanOrEqual(9999);
    expect(cost({ highway: "residential", oneway: "yes", reversedirection: "yes" })).toBeGreaterThan(90);
    const dirt = { highway: "unclassified", surface: "gravel" };
    expect(cost(dirt, { style: "gravel" })).toBeLessThan(cost({ highway: "unclassified", surface: "asphalt" }, { style: "gravel" }));
    expect(cost(dirt, { paved: true })).toBeGreaterThan(secondary);
    const hill = W.readProfile(E.profile({ style: "climb" })).way({ highway: "unclassified", surface: "asphalt" });
    expect(hill.uphillcostfactor).toBeLessThan(hill.costfactor);
    // nothing may cost less than 1 per metre: BRouter's search depends on it
    for (const style of ["quiet", "climb", "gravel", "open"]) for (const highway of ["cycleway", "track", "unclassified", "path"]) { const w = W.readProfile(E.profile({ style })).way({ highway, bicycle: "designated", surface: "gravel", route_bicycle_lcn: "yes", bicycle_road: "yes" }); expect(Math.min(w.costfactor, w.uphillcostfactor ?? 1)).toBeGreaterThanOrEqual(1); }
    // a busy crossing costs a detour unless there's a light
    const node = W.readProfile(E.profile()).node;
    expect(node({ estimated_crossing_class: "6" }).initialcost).toBeGreaterThan(10 * node({ highway: "traffic_signals", estimated_crossing_class: "6" }).initialcost);
    expect(E.profile({ crossing: false })).not.toContain("estimated_crossing_class");
  });

  test("by distance: the right length, on quiet roads, over main roads at the lights", async () => {
    const { rides, calls } = await plan({ goal: km(40) });
    expect(rides).toHaveLength(3);
    for (const r of rides) { expect(r.route.total).toBeGreaterThan(35000); expect(r.route.total).toBeLessThan(45000); expect(r.sv.longestMajor).toBeLessThan(900); expect(r.sv.quiet / r.sv.total).toBeGreaterThan(0.95); expect(r.route.loop).toBe(true); }
    expect(rides[0].sv.checked).toBe(true);
    expect(rides[0].sv.crossings).toBe(0);                  // every main road crossed at a light
    expect(rides[0].sv.litCrossings).toBeGreaterThan(1);
    expect(calls.route).toBeLessThan(18);                   // a free public router: few, and never many at once
    expect(E.alike(rides[0].raw, rides[1].raw)).toBeLessThan(0.7);
    const again = await plan({ goal: km(40), turn: 1 });    // "show me others"
    expect(E.alike(rides[0].raw, again.rides[0].raw)).toBeLessThan(0.95);
  });

  test("the most climbing: laps of the best hill when they help, and none when they're off", async () => {
    const quiet = (await plan({ goal: km(40) })).rides[0], laps = (await plan({ goal: km(40), style: "climb" })).rides[0], once = (await plan({ goal: km(40), style: "climb", laps: false })).rides[0];
    expect(laps.route.gain).toBeGreaterThan(300);
    expect(laps.route.gain).toBeGreaterThan(3 * once.route.gain);
    expect(once.route.gain).toBeGreaterThan(quiet.route.gain + 30);
    expect(laps.laps[0].n).toBeGreaterThan(4);
    expect(laps.name).toMatch(/^\d+ × the hill/);
    expect(once.laps).toEqual([]);
    expect(laps.route.total).toBeLessThan(44000);
    expect(E.canLap(laps.raw, 0, 800, [{ kind: "cross", along: 400 }])).toBe(false);   // never turning round across a main road
  });

  test("the most dirt, for a time; and none when you want pavement", async () => {
    const dirt = (await plan({ goal: { kind: "time", secs: 7200 }, style: "gravel" })).rides[0], paved = (await plan({ goal: { kind: "time", secs: 7200 }, paved: true })).rides[0];
    expect(dirt.sv.dirt / dirt.sv.total).toBeGreaterThan(0.85);
    expect(dirt.sv.repeat / dirt.sv.total).toBeLessThan(0.06);                        // different dirt, not the same mile twice
    expect(paved.sv.dirt).toBe(0);
    for (const r of [dirt, paved]) { expect(r.secs).toBeGreaterThan(6300); expect(r.secs).toBeLessThan(8300); }
  });

  test("the dirt network: what counts, and which dead ends are worth it", async () => {
    const way = (props, ...pts) => ({ props, coords: pts.map(([e, n]) => { const p = W.at(e, n); return [p.lon, p.lat]; }) }), paved = { class: "minor", surface: "paved" }, dirt = { class: "minor", surface: "unpaved" };
    const kinds = [[dirt, 1], [{ class: "track" }, 0.7], [{ class: "path", subclass: "path" }, 0.7], [{ class: "path", subclass: "cycleway", surface: "unpaved" }, 1], [{ class: "path", subclass: "path", surface: "paved" }, 0], [{ class: "path", subclass: "cycleway" }, 0], [paved, 0]];
    for (const [p, d] of kinds) expect(D.kind(p).dirt).toBe(d);
    for (const p of [{ class: "motorway" }, { ...dirt, access: "no" }, { class: "path", subclass: "path", bicycle: "no" }, { class: "path", subclass: "footway", surface: "unpaved" }, { class: "path", subclass: "steps" }, { class: "service", service: "driveway", surface: "unpaved" }]) expect(D.kind(p)).toBeNull();
    // a 6 km square of paved road with things hanging off it
    const square = way(paved, [0, 0], [6000, 0], [6000, 6000], [0, 6000], [0, 0]);
    const g = D.loopsOnly(D.network(ONE([square,
      way(paved, [3000, 0], [3000, -900]),                                            // a paved dead end: never
      way(dirt, [1000, 0], [1000, -900]), way(dirt, [1000, -700], [1200, -700]),      // a dirt one, 900 m: worth the turn (its 200 m side street isn't)
      way(dirt, [2000, 0], [2000, -200]),                                             // a scrap of dirt
      way(dirt, [0, 3000], [6000, 3000]),                                             // dirt right across, its ends on the paved roads
      way({ class: "path", subclass: "path" }, [500, 12], [5500, 12]), way(paved, [500, 0], [500, 12]), way(paved, [5500, 0], [5500, 12]),   // a path beside a road: paved, whatever isn't said
      way(paved, [6000, 5000], [6300, 5000]), way({ class: "path", subclass: "path" }, [6300, 5000], [7800, 5000], [7800, 6500], [6300, 6500], [6300, 5000]),   // trails behind a short access road
    ]), W.HOME));
    const has = (e, n) => D.finder(g)(W.at(e, n)), len = D.all(g).len;
    expect(has(1000, -800)).toBe(1); expect(has(1100, -700)).toBe(0); expect(has(2000, -100)).toBe(0); expect(has(3000, 3000)).toBe(1); expect(has(3000, 12)).toBe(0); expect(has(7000, 5000)).toBe(0.7);
    expect(len).toBeGreaterThan(900 + 6000 + 6000 - 60); expect(len).toBeLessThan(900 + 6000 + 6000 + 60);
    expect(g.E.some(e => e.pts.some(p => g.ll(p).lat < W.at(0, -950).lat || (Math.abs(g.ll(p).lon - W.at(3000, 0).lon) < 1e-5 && g.ll(p).lat < W.at(0, -10).lat)))).toBe(false);
    const [r] = await (await D.solver(g, 40000)).rides(34000);
    expect(r.dirt).toBeGreaterThan(11500); expect(r.len).toBeLessThan(35100);
    // the same place twice over a tile edge is still one road
    const [a, b] = [D.tiles(W.HOME, 3000), D.tiles(W.HOME, 20000)];
    expect(new Set(a.map(String)).size).toBe(a.length); expect(b.filter(t => t[0] === 13).length).toBeGreaterThan(10);
    expect(b.filter(t => t[0] === 14).every(([, x, y]) => !b.some(([z, X, Y]) => z === 13 && X === x >> 1 && Y === y >> 1))).toBe(true);
  });

  test("a stub stays only when it's the point: dirt on a dirt ride, a hill on a climbing one, a place you asked for", async () => {
    const p = (e, n, ele = 1) => ({ ...W.at(e, n), w: 0, n: null, ele }), road = [0, 200, 400, 600].map(e => p(e, 0)), on = [800, 1000, 3000, 6000].map(e => p(e, 0)), len = l => l.reduce((a, q, i) => a + (i ? C.hav(l[i - 1], q) : 0), 0);
    const stub = [150, 300, 450, 460, 450, 300, 150, 0].map(n => p(600, n)), block = [[600, 200], [800, 200], [800, 0], [600, 0]].map(([e, n]) => p(e, n));
    expect(len(E.cutStubs([...road, ...stub, ...on]))).toBeCloseTo(6000, -2);
    expect(len(E.cutStubs([...road, ...block, ...on]))).toBeCloseTo(6000, -2);          // round the block and back
    expect(len(E.cutStubs([...road, ...stub, ...on], () => true))).toBeGreaterThan(6900);
    expect(len(E.cutStubs([...road, ...stub, ...on], leg => len(leg) > 800))).toBeGreaterThan(6900);   // kept whole, not whittled down from its tip
    // a router that always turns into a dead end on the way: gone from a quiet ride, kept where you asked to go
    const side = W.at(0, -400), detour = async (q, n, s, walls) => { const j = W.route(q, n, E.profile({ style: s }), walls), c = j.features[0].geometry.coordinates; const k = c.findIndex((x, i) => i > 8 && Math.abs(x[0] - W.HOME.lon) < 1e-6); if (k < 0) return j; const [lon, lat, e] = c[k]; c.splice(k + 1, 0, [lon + 0.004, lat, e], [lon + 0.008, lat, e], [lon + 0.004, lat, e], [lon, lat, e]); return j; };
    expect(side).toBeTruthy();
    for (const r of (await plan({ goal: km(30) }, { route: detour })).rides) expect(len(E.cutStubs(r.raw.points))).toBeCloseTo(len(r.raw.points), 0);
  });

  test("so much climbing in the fewest miles: repeats when they're shorter, and a loop with none", async () => {
    const { rides, calls } = await plan({ goal: { kind: "climb", gain: 300, surface: "any" } });
    expect(rides.length).toBeGreaterThan(1);
    for (const r of rides) { expect(r.route.gain).toBeGreaterThan(285); expect(r.route.gain).toBeLessThan(345); }
    expect(rides.map(r => r.route.total)).toEqual(rides.map(r => r.route.total).sort((a, b) => a - b));       // shortest first
    expect(rides[0].laps.length).toBeGreaterThan(0);
    expect(rides[0].route.total).toBeLessThan(28000);                                                       // "Most climb" takes 40 km for 380 m
    expect(calls.route).toBeLessThan(14);
    const once = (await plan({ laps: false, goal: { kind: "climb", gain: 120, surface: "any" } })).rides;
    expect(once.length).toBeGreaterThan(0);
    for (const r of once) { expect(r.laps).toEqual([]); expect(r.route.gain).toBeGreaterThan(100); }
    const more = (await plan({ goal: { kind: "climb", gain: 600, surface: "any" } })).rides[0];
    expect(more.route.total).toBeGreaterThan(rides[0].route.total); expect(more.route.gain).toBeGreaterThan(575);
  });

  test("climbing on pavement, or on dirt", async () => {
    const share = r => r.sv.dirt / r.sv.total, paved = (await plan({ paved: true, goal: { kind: "climb", gain: 300, surface: "paved" } })).rides[0], dirt = (await plan({ goal: { kind: "climb", gain: 300, surface: "dirt" } })).rides[0];
    expect(share(paved)).toBeLessThan(0.02);
    expect(share(dirt)).toBeGreaterThan(0.5);
    for (const r of [paved, dirt]) expect(r.route.gain).toBeGreaterThan(285);
  });

  test("the ground under a road: heights between its points, crests cut, a bridge level, a hill's best part", () => {
    const flat = HC.sampler([{ z: 1, x: 0, y: 0, size: 4, h: Float32Array.from({ length: 16 }, (_, i) => i % 4) }]);
    expect(flat({ lon: -180 + 180 * 1 / 4, lat: 40 })).toBeCloseTo(0.5, 5);                                      // halfway between two pixels
    expect(HC.gainOf([0, 2, 0, 2, 10, 4, 9])).toBe(15);
    // a straight 4 km road with one point at each end, over a 60 m hill at 1 km; a square to be part of; and a gully under a bridge
    const way = (props, ...pts) => ({ props, coords: pts.map(([e, n]) => { const p = W.at(e, n); return [p.lon, p.lat]; }) }), road = { class: "minor", surface: "paved" }, east = p => (p.lon - W.HOME.lon) * 82240, north = p => (p.lat - W.HOME.lat) * 111195;
    const ground = p => { const e = east(p), n = north(p); return (Math.abs(n) < 200 ? Math.max(0, 60 - Math.abs(e - 1000) * 0.08) : 0) - (Math.abs(n - 1000) < 50 && Math.abs(e - 2000) < 60 ? 30 : 0); };
    const net = D.reachable(D.network(ONE([way(road, [0, 0], [4000, 0]), way(road, [4000, 0], [4000, 1000]), way(road, [4000, 1000], [2080, 1000]), way({ ...road, brunnel: "bridge" }, [2080, 1000], [1920, 1000]), way(road, [1920, 1000], [0, 1000]), way(road, [0, 1000], [0, 0]), way(road, [3000, 0], [3000, -600])]), W.HOME), 9000);
    const g = HC.terrain(net, ground, () => 1), top = g.E.filter(e => Math.max(e.up, e.down) > 40);
    expect(top).toHaveLength(2);                                                    // up one side, down the other: cut at the crest
    expect(g.E.every(e => e.pts.every(p => north(g.ll(p)) > -100))).toBe(true);     // the flat dead end came off
    expect(Math.max(...g.E.filter(e => e.pts.some(p => north(g.ll(p)) > 900)).map(e => e.up))).toBeLessThan(3);   // the bridge stays level over its gully
    const [h] = HC.hills(g).sort((a, b) => b.up - a.up);
    expect(h.up).toBeGreaterThan(48); expect(h.lap.up / h.lap.len).toBeGreaterThan(0.06);
  });

  test("a dirt ride still comes when the router's down or the map is: from the map's own roads, or as an ordinary loop", async () => {
    const no = async () => { throw Object.assign(new Error("busy"), { down: true }); };
    const [r] = (await plan({ goal: km(40), style: "gravel" }, { route: no })).rides;
    expect(r.sv.dirt / r.sv.total).toBeGreaterThan(0.8); expect(r.route.hasEle).toBe(true); expect(Math.abs(r.route.total - 40000)).toBeLessThan(4000);
    const [q] = (await plan({ goal: km(41), avoid: [W.at(9000, 9000)], style: "gravel" }, { tiles: no })).rides;
    expect(q.sv.dirt / q.sv.total).toBeGreaterThan(0.6);
  });

  test("a workout: short hard efforts up a hill, long ones on a clear road", async () => {
    expect(E.terrainFor(E.efforts(VO2))).toBe("hill"); expect(E.terrainFor(E.efforts(THR))).toBe("road");
    const hill = (await plan({ goal: { kind: "workout", steps: VO2 } })).rides[0];
    expect(hill.fit.efforts).toHaveLength(5);
    expect(hill.fit.clean).toBe(5);
    for (const e of hill.fit.efforts) expect(e.up).toBeGreaterThan(0.6);
    expect(hill.fit.efforts[0].at).toBeGreaterThanOrEqual(0.85 * 15 * 60 - 1);
    const road = (await plan({ goal: { kind: "workout", steps: THR } })).rides[0];
    expect(road.fit.missed).toBe(0);
    expect(road.fit.clean).toBeGreaterThanOrEqual(2);
    for (const e of road.fit.efforts) expect(e.sight).toBeGreaterThan(0.7);
    // no hills in reach: the clearest road instead, unless hills were asked for
    const flat = { route: async (p, n, s, walls) => { const j = W.route(p, n, E.profile({ style: s }), walls); for (const c of j.features[0].geometry.coordinates) c[2] = 250; return j; }, heights: async p => p.map(() => 250) };
    const level = (await plan({ goal: { kind: "workout", steps: VO2 } }, flat)).rides;
    expect(level[0].land).toBe("road");
    expect(level[0].fit.missed).toBe(0);
    expect(level[0].fit.clean).toBeGreaterThanOrEqual(4);
    expect((await plan({ goal: { kind: "workout", steps: VO2, terrain: "hill" } }, flat)).rides[0].land).toBe("hill");
    // short on-offs stay together: one stretch of road for the set
    expect(E.efforts([step(10, "z2", "Warm-up"), ...Array.from({ length: 16 }, (_, i) => step(0.5, i % 2 ? "z1" : "max", "30 s")), step(10, "z1", "Cool-down")]).filter(i => i.hard)).toHaveLength(1);
    // the marks ride mode calls out sit where they belong, laps or not
    const kept = C.analyze(E.toRoute(hill)), starts = kept.pois.filter(p => /^Effort \d: /.test(p.name));
    expect(starts.map(p => p.along)).toEqual(hill.fit.efforts.map(e => Math.round(e.from)));
    expect(C.analyze(C.unstore(JSON.parse(JSON.stringify(C.storable(E.toRoute(hill), { id: "x" }))))).pois).toHaveLength(kept.pois.length);
  });

  test("your speed comes from your own rides", () => {
    const past = (kph, hr = 0.85, dirt = 0) => Array.from({ length: 9 }, () => [40, 250, Math.round(40 / kph * 60), hr, dirt]);
    const slow = E.rider({ weight_kg: 75, past: past(23) }), fast = E.rider({ weight_kg: 75, past: past(31) });
    expect(fast.ftp).toBeGreaterThan(slow.ftp + 40);
    expect(E.rider({ weight_kg: 75, past: past(27, 0.95) }).ftp).toBeLessThan(E.rider({ weight_kg: 75, past: past(27, 0.75) }).ftp);   // the same speed at a higher heart rate: less in hand
    expect(slow).toMatchObject({ from: "rides", rides: 9 });
    expect(E.rider({ ftp: 250 })).toMatchObject({ ftp: 250, from: "ftp" });
    expect(E.rider({ past: [["x"], null, [40, 1e9, -1]] })).toMatchObject({ from: "guess" });
    const raw = E.parse(W.route([W.HOME, W.at(8000, 0), W.at(8000, 8000), W.HOME], [], E.profile())), rt = C.analyze({ name: "", points: raw.points }), co = E.course(raw, rt);
    expect(E.rideTime(co, fast, [])).toBeLessThan(E.rideTime(co, slow, []));
    expect(E.rideTime(co, fast, [{ kind: "stop", along: 100 }])).toBeGreaterThan(E.rideTime(co, fast, []));
  });

  test("reading the router's answer: roads, dead ends cut, bridges aren't crossings, avoided places avoided", async () => {
    const raw = E.parse(W.route([W.HOME, W.at(4800, 0)], [], E.profile()));
    expect(raw.points.every(p => p.w >= 0)).toBe(true);
    expect(raw.ways.map(w => w.highway)).toContain("tertiary");
    const there = [0, 100, 200, 300].map(e => ({ ...W.at(e, 0), w: 0, n: null, ele: 1 })), spur = [100, 200, 100].map(n => ({ ...W.at(300, n), w: 0, n: null, ele: 1 })), on = [300, 400, 500].map(e => ({ ...W.at(e, 0), w: 0, n: null, ele: 1 }));
    expect(E.cutStubs([...there, ...spur, ...on])).toHaveLength(6);
    const crossing = { type: "way", tags: { highway: "primary", ref: "M-43" }, geometry: [W.at(300, -500), W.at(300, 0), W.at(300, 500)] }, line = { points: [...there, ...on.slice(1)], ways: [{ highway: "unclassified" }] };
    expect(E.crossings(line, { elements: [crossing] })).toMatchObject([{ lit: false, road: "M-43" }]);
    expect(E.crossings(line, { elements: [crossing, { type: "node", ...W.at(320, 10) }] })).toMatchObject([{ lit: true }]);
    expect(E.crossings(line, { elements: [{ ...crossing, geometry: [W.at(250, -500), W.at(250, 500)] }] })).toEqual([]);   // it passes over: no shared point
    expect(E.crossings(line, { elements: [{ ...crossing, tags: { highway: "secondary", maxspeed: "35 mph" } }] })).toEqual([]);
    expect(E.crossings(line, { elements: [{ ...crossing, tags: { highway: "secondary", maxspeed: "55 mph" } }] })).toHaveLength(1);
    const base = (await plan({ goal: km(30) })).rides[0], spot = base.raw.points[Math.round(base.raw.points.length / 16) * 8];   // a junction halfway round
    for (const r of (await plan({ goal: km(30), avoid: [spot] })).rides) expect(Math.min(...r.raw.points.map(p => C.hav(p, spot)))).toBeGreaterThan(50);
    const by = W.at(3200, -3200);
    for (const r of (await plan({ goal: km(40), through: [by] })).rides) expect(Math.min(...r.raw.points.map(p => C.hav(p, by)))).toBeLessThan(450);
  });

  test("it carries on without heights or OpenStreetMap, and says so when the router is down", async () => {
    const no = async () => { throw new Error("busy"); };
    const r = (await plan({ goal: km(30), style: "climb" }, { heights: no, crossings: no })).rides;
    expect(r.length).toBeGreaterThan(0);
    expect(r[0].sv.checked).toBe(false);
    await expect(plan({ goal: km(30) }, { route: no })).rejects.toThrow("router");
  });

  test("ride mode keeps its place on hill laps", () => {
    // 1 km out, then a 600 m hill ridden up, down, up and down again on the same road
    const out = [], put = e => out.push({ ...W.at(e, 0), ele: 200 + Math.max(0, e - 1000) * 0.06 });
    for (let e = 0; e <= 1600; e += 20) put(e);
    for (let lap = 0; lap < 2; lap++) { for (let e = 1580; e >= 1000; e -= 20) put(e); if (!lap) for (let e = 1020; e <= 1600; e += 20) put(e); }
    const route = C.analyze({ name: "laps", points: out }), nav = C.navigator(route);
    let d = 0, now = 0, worst = 0, wrong = false;
    for (; d < route.total - 30; d += 6) { const p = C.pointAt(route, d), s = nav.update({ lat: p.lat, lon: p.lon, acc: 5 }, C.pointAt(route, d + 5).brg, 6, (now += 1000)); worst = Math.max(worst, Math.abs(s.along - d)); wrong ||= s.wrongWay; }
    expect(worst).toBeLessThan(40);
    expect(wrong).toBe(false);
  });
});

const LINES = W.mapLines();
const H = { "Access-Control-Allow-Origin": "*", "Content-Type": "application/json" };
/** The services, over the county. `old`: a router whose map data doesn't know crossings. @param {import("@playwright/test").Page} page */
async function world(page, { old = false, down = false, refuse = 0 } = {}) {
  const calls = { profiles: [], routes: [], osm: 0, tiles: 0, ground: 0 }, profiles = new Map(), ctx = page.context(), json = o => ({ status: 200, headers: H, body: JSON.stringify(o) });
  const points = s => s.split("|").map(x => { const [lon, lat, r] = x.split(",").map(Number); return { lon, lat, r }; });
  await ctx.route("https://brouter.de/**", r => {
    const u = new URL(r.request().url());
    if (refuse-- > 0) return r.fulfill({ status: 403, body: "Forbidden" });   // no CORS header: the page only sees a failed request
    if (down) return r.fulfill({ status: 503, headers: H, body: "" });
    if (u.pathname === "/brouter/profile") {
      const text = r.request().postData() || "", id = `custom_${1000 + calls.profiles.length}`;
      calls.profiles.push(text); profiles.set(id, text);
      return r.fulfill(json({ profileid: id, ...(old && text.includes("estimated_crossing_class") ? { error: "Profile error: unknown lookup" } : {}) }));
    }
    calls.routes.push(u);
    const walls = (u.searchParams.get("polylines") || "").split("|").filter(Boolean).map(w => { const a = w.split(",").map(Number); return Array.from({ length: a.length / 2 }, (_, i) => ({ lon: a[2 * i], lat: a[2 * i + 1] })); });
    return r.fulfill(json(W.route(points(u.searchParams.get("lonlats") || ""), u.searchParams.get("nogos") ? points(u.searchParams.get("nogos") || "") : [], profiles.get(u.searchParams.get("profile")), walls)));
  });
  await ctx.route("https://api.open-meteo.com/**", r => {
    const u = new URL(r.request().url());
    if (!u.pathname.endsWith("/elevation")) return r.fulfill(json({ current: { wind_speed_10m: 18, wind_direction_10m: 270 } }));
    const lo = (u.searchParams.get("longitude") || "").split(",").map(Number);
    return r.fulfill(json({ elevation: (u.searchParams.get("latitude") || "").split(",").map((la, i) => W.ground({ lat: +la, lon: lo[i] })) }));
  });
  await ctx.route("https://s3.amazonaws.com/elevation-tiles-prod/**", r => { calls.ground++; const [z, x, y] = r.request().url().match(/(\d+)\/(\d+)\/(\d+)\.png/).slice(1).map(Number); return r.fulfill({ status: 200, headers: { "Access-Control-Allow-Origin": "*", "Content-Type": "image/png" }, body: W.terrainPng(z, x, y) }); });
  await ctx.route("https://overpass-api.de/**", r => { calls.osm++; return r.fulfill(json(W.osm())); });
  await ctx.route("https://tiles.openfreemap.org/planet", r => r.fulfill(json({ tiles: ["https://tiles.openfreemap.org/planet/test/{z}/{x}/{y}.pbf"] })));
  await ctx.route("https://tiles.openfreemap.org/planet/test/**", r => {
    calls.tiles++;
    const [z, x, y] = r.request().url().match(/(\d+)\/(\d+)\/(\d+)\.pbf/).slice(1).map(Number);
    return r.fulfill({ status: 200, headers: { "Access-Control-Allow-Origin": "*", "Content-Type": "application/x-protobuf" }, body: Buffer.from(encodeTile(z, x, y, { transportation: LINES })) });
  });
  await ctx.route("https://tiles.openfreemap.org/styles/**", r => r.fulfill(json({ version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": "#e7e3da" } }] })));
  return calls;
}
const now = new Date(), TODAY = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
const CFG = { lthr: 160, ftp: 220, weight_kg: 75, units: "imperial", days: [{ date: TODAY, title: "VO2 intervals", session: "5 × 3 min.", minutes: 55, indoor: false, steps: VO2 }, { date: TODAY, title: "Commute in", minutes: 40, leg: "in", steps: [step(40, "z2", "Ride in")] }] };
const setUp = (page, cfg = /** @type {any} */ (CFG), home = true) => page.addInitScript(([c, h]) => {
  if (localStorage.getItem("fitness-ride-config")) return;
  localStorage.setItem("fitness-ride-config", JSON.stringify(c)); localStorage.setItem("fitness-units", "mi");
  if (h) localStorage.setItem("fitness-ride-home", JSON.stringify(h));
}, [cfg, home ? W.HOME : null]);
const found = page => expect(page.locator("#find")).toHaveText("Show me others", { timeout: 25_000 });

test.describe("the planner's page", () => {
  test("a distance, three rides, and one kept and opened in ride mode", async ({ page }) => {
    const problems = watch(page), calls = await world(page);
    await setUp(page, { ...CFG, days: [] });
    await page.goto("/route.html");
    await page.getByRole("button", { name: "Distance", exact: true }).click();
    await expect(page.locator("#amount")).toHaveText("25mi");
    await page.getByRole("button", { name: "Less", exact: true }).click();
    await page.getByRole("button", { name: "Most dirt" }).click();
    expect(await axe(page)).toEqual([]);
    await page.getByRole("button", { name: "Find my ride" }).click();
    await found(page);
    await expect(page.locator("#rides > li")).toHaveCount(3);
    await expect(page.locator("#rides > li.on")).toContainText("Dirt loop");
    expect(calls.tiles).toBeGreaterThan(20);
    await expect(page.locator("#key-all")).toBeVisible();                         // all the dirt in reach is on the map too
    await expect(page.locator("#rides > li.on .facts")).toContainText("Main-road crossings");
    expect(calls.profiles).toHaveLength(1);                                       // its road preferences go up once
    expect(calls.routes.every(u => u.searchParams.get("profile") === "custom_1000")).toBe(true);
    expect(await axe(page)).toEqual([]);
    await page.locator("#rides .pick").nth(1).click();
    await expect(page.locator("#rides .pick").nth(1)).toHaveAttribute("aria-expanded", "true");
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "GPX" }).click();
    expect((await download).suggestedFilename()).toMatch(/^Dirt-loop-.*mi\.gpx$/);
    await page.getByRole("button", { name: "Ride it" }).click();
    await page.waitForURL("**/ride.html?page=map");
    await expect.poll(() => page.evaluate(() => /** @type {any} */ (window).__ride?.NAV.route?.name)).toMatch(/^Dirt loop .* mi$/);
    expect(problems).toEqual([]);
  });

  test("type the climbing you want: the shortest ways to get it, kept for next time", async ({ page }) => {
    const problems = watch(page), calls = await world(page);
    await setUp(page, { ...CFG, days: [] });
    await page.goto("/route.html");
    await page.getByRole("button", { name: "Climb", exact: true }).click();
    const box = page.getByLabel("How much climbing");
    await expect(box).toHaveValue("1000");
    await page.getByRole("button", { name: "More", exact: true }).click();
    await expect(box).toHaveValue("1250");
    await box.fill("50"); await box.blur();
    await expect(box).toHaveValue("100");                                          // held to what makes sense
    await box.fill("900");
    await page.getByRole("button", { name: "Paved" }).click();
    expect(await axe(page)).toEqual([]);
    await box.press("Enter");
    await found(page);
    const on = page.locator("#rides > li.on");
    await expect(on).toContainText(/9\d\d ft up/);
    await expect(on).toContainText(/the hill|hills/);
    await expect(on.locator(".facts")).toContainText("None mapped");              // no dirt
    expect(calls.ground).toBeGreaterThan(8);
    expect(calls.profiles[0]).toContain("climb, paved");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.reload();
    await expect(box).toHaveValue("900");
    await expect(page.getByRole("button", { name: "Paved" })).toHaveAttribute("aria-pressed", "true");
    expect(problems).toEqual([]);
  });

  test("today's workout opens straight from the dashboard's link, and finds a hill for it", async ({ page }) => {
    const problems = watch(page);
    await world(page); await setUp(page);
    await page.goto(`/route.html?day=${TODAY}`);
    await expect(page.locator("#day option")).toHaveCount(1);                     // a commute's road is set: not offered
    await expect(page.locator("#day-what")).toContainText("Best up a hill");
    await found(page);
    const on = page.locator("#rides > li.on");
    await expect(on).toContainText("× the hill"); await expect(on).toContainText("every effort uninterrupted");
    await expect(on.locator(".facts")).toContainText("Effort 5 · 3 min");
    await on.getByRole("button", { name: "Save" }).click();
    await expect(on.getByRole("button", { name: "Saved" })).toBeDisabled();
    const rows = await page.evaluate(() => /** @type {any} */ (window).FitnessUI.db.all("routes"));
    expect(rows).toHaveLength(1);
    expect(rows[0].marks.filter(m => /^Effort \d: 3 min VO2/.test(m.name))).toHaveLength(5);
    expect(problems).toEqual([]);
  });

  test("a tap on the map starts there, goes through there or never goes there", async ({ page }) => {
    const calls = await world(page);
    await setUp(page, { ...CFG, days: [] });
    await page.goto("/route.html");
    await page.waitForFunction(() => /** @type {any} */ (window).__route);
    const tap = (e, n, what) => page.evaluate(([p, w]) => { /** @type {any} */ (window).__route.tapped(p.lat, p.lon); /** @type {any} */ (document.querySelector(`[data-pin=${w}]`)).click(); }, /** @type {[any, string]} */ ([W.at(e, n), what]));
    await tap(1600, 1600, "start"); await tap(3200, 0, "through"); await tap(-1600, 0, "avoid");
    await expect(page.locator("#from-what")).toHaveText("the pin on the map");
    await expect(page.locator("#pins li")).toHaveCount(2);
    await page.locator("#find").click();
    await found(page);
    expect(calls.routes[0].searchParams.get("lonlats").split("|")[0]).toBe(`${W.at(1600, 1600).lon.toFixed(6)},${W.at(1600, 1600).lat.toFixed(6)}`);
    expect(calls.routes.every(u => (u.searchParams.get("nogos") || "").startsWith(`${W.at(-1600, 0).lon.toFixed(6)},`))).toBe(true);
    await page.reload();
    await page.locator("#more-opts summary").click();
    await expect(page.locator("#pins li")).toHaveCount(1);                        // avoided for good, until you say otherwise
    await page.getByRole("button", { name: "Remove Avoid 1" }).click();
    await expect(page.locator("#pins li")).toHaveCount(0);
  });

  test("a router that turns a burst away is asked again, a little later", async ({ page }) => {
    const calls = await world(page, { refuse: 2 });
    await setUp(page, { ...CFG, days: [] });
    await page.goto("/route.html");
    await page.locator("#find").click();
    await found(page);
    await expect(page.locator("#rides > li")).toHaveCount(3);
    expect(calls.profiles).toHaveLength(1);
  });

  test("an older router, no router, no location: it says what to do", async ({ page, context }) => {
    test.setTimeout(75_000);   // it asks a silent router four times before giving up
    const calls = await world(page, { old: true });
    await setUp(page, { ...CFG, days: [] });
    await page.goto("/route.html");
    await page.locator("#find").click();
    await found(page);
    expect(calls.profiles).toHaveLength(2);
    expect(calls.profiles[1]).not.toContain("estimated_crossing_class");
    const bare = await context.newPage();
    await context.unroute("https://brouter.de/**");
    await world(bare, { down: true });
    await bare.goto("/route.html");
    await bare.locator("#find").click();
    await expect(bare.locator("#msg")).toContainText("The route service didn't answer", { timeout: 60_000 });
    await bare.evaluate(() => localStorage.removeItem("fitness-ride-home"));
    await bare.reload();
    await bare.locator("#find").click();
    await expect(bare.locator("#msg")).toContainText("Tap the map where you start");
  });

  test("a small phone: everything you need to ask fits, and nothing scrolls sideways", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    await world(page); await setUp(page);
    await page.goto("/route.html");
    const box = await page.locator("#find").boundingBox();
    expect((box?.y ?? 9999) + (box?.height ?? 0)).toBeLessThanOrEqual(740);
    await page.locator("#find").click();
    await found(page);
    await expect.poll(async () => (await page.locator("#rides .pick").first().boundingBox())?.y ?? 9999).toBeLessThan(420);   // the rides come up under the map
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });

  test("the dashboard and ride mode lead here", async ({ page }) => {
    await world(page);
    await page.goto("/");
    await page.evaluate(d => { localStorage.setItem("fitness-dashboard", JSON.stringify(d)); localStorage.setItem("fitness-ride-config", JSON.stringify(d.ride)); }, DATA);
    await page.goto("/#ride"); await page.reload();
    await expect(page.locator("#ride-mode a", { hasText: "Find a ride" })).toHaveAttribute("href", "route.html");
    expect(DATA.ride.past.length).toBeGreaterThan(4);
    await page.goto("/route.html");
    await expect(page.locator("#speed")).toContainText("learned from your last");
    await page.goto("/ride.html?page=map");
    await page.locator("#btn-routes").click();
    await expect(page.getByRole("link", { name: "Find me a ride" })).toHaveAttribute("href", "route.html");
  });
});
