// A small made-up county for the route planner's tests: a grid of roads every 800 m round a home, with main roads, dirt, hills
// and a few traffic lights, and stand-ins for the three services over it. The router runs the planner's own BRouter profile
// (a reader of the profile language, below), so what the tests see is the road preferences themselves at work.
import { crc32, deflateSync } from "node:zlib";

const LAT0 = 42.3, LON0 = -85.5, KY = 111195, KX = KY * Math.cos(LAT0 * Math.PI / 180), STEP = 800, N = 16;
export const HOME = { lat: LAT0, lon: LON0 };
export const at = (e, n) => ({ lat: +(LAT0 + n / KY).toFixed(6), lon: +(LON0 + e / KX).toFixed(6) });
export const ground = p => { const e = (p.lon - LON0) * KX, n = (p.lat - LAT0) * KY; return 250 + 70 * Math.exp(-((e - 4000) ** 2 + (n - 3200) ** 2) / 1100 ** 2) + 45 * Math.exp(-((e + 4800) ** 2 + (n + 2400) ** 2) / 900 ** 2); };

/** The road along grid line i: a primary at ±4 and ±12, collectors every fourth, and dirt on every third of the rest. */
function road(i) {
  if (Math.abs(i) % 8 === 4) return { highway: "primary", surface: "asphalt", maxspeed: "90", lanes: "4", estimated_traffic_class: "6" };
  if (i % 4 === 0) return { highway: "tertiary", surface: "asphalt", estimated_traffic_class: "2" };
  return i % 3 === 0 ? { highway: "unclassified", surface: "gravel" } : { highway: "unclassified", surface: "asphalt" };
}
const main = i => Math.abs(i) % 8 === 4;
/** Collectors get a light where they meet a primary; the small roads don't. */
export const light = (x, y) => (main(x) && y % 4 === 0) || (main(y) && x % 4 === 0);
const node = (x, y) => (light(x, y) ? { highway: "traffic_signals" } : main(x) !== main(y) ? { estimated_crossing_class: "6" } : null);

// ── the profile language ────────────────────────────────────────────────────────────────────────────────────
export function readProfile(text) {
  const parts = { global: [], way: [], node: [] };
  let ctx = "global";
  for (const raw of text.split("\n")) {
    const m = /^---context:(\w+)/.exec(raw);
    if (m) { ctx = m[1]; continue; }
    parts[ctx].push(...raw.replace(/#.*/, "").trim().split(/\s+/).filter(Boolean));
  }
  /** Runs one context's assignments for some tags; throws on anything BRouter's own reader would refuse. */
  const run = (tokens, tags, vars) => {
    let i = 0;
    const next = want => { const t = tokens[i++]; if (t === undefined) throw new Error("profile ends early"); if (want && t !== want) throw new Error(`expected ${want}, got ${t}`); return t; };
    const two = { or: (a, b) => +!!(a || b), and: (a, b) => +!!(a && b), xor: (a, b) => +(!!a !== !!b), multiply: (a, b) => a * b, add: (a, b) => a + b, sub: (a, b) => a - b, divide: (a, b) => a / b, max: Math.max, min: Math.min,
      equal: (a, b) => +(a === b), greater: (a, b) => +(a > b), lesser: (a, b) => +(a < b) };
    const expr = () => {
      const t = next();
      if (t === "(") { const v = expr(); next(")"); return v; }
      if (t === "if") { const c = expr(); next("then"); const a = expr(); next("else"); const b = expr(); return c ? a : b; }
      if (t === "switch") { const c = expr(), a = expr(), b = expr(); return c ? a : b; }
      if (t === "not") return +!expr();
      if (two[t]) { const a = expr(), b = expr(); return two[t](a, b); }
      if (t === "true" || t === "false") return +(t === "true");
      if (/^-?[\d.]+$/.test(t)) return +t;
      if (t.includes("=")) { const [k, v] = [t.slice(0, t.indexOf("=")), t.slice(t.indexOf("=") + 1)]; return +(v ? v.split("|").includes(tags[k] || "") : !tags[k]); }
      if (t in vars) return vars[t];
      throw new Error(`unknown word ${t}`);
    };
    while (i < tokens.length) { next("assign"); const name = next(); if (tokens[i] === "=") i++; vars[name] = expr(); }
    return vars;
  };
  const globals = run(parts.global, {}, {}), ways = new Map(), nodes = new Map();
  const memo = (m, part, tags) => { const k = JSON.stringify(tags || {}); if (!m.has(k)) m.set(k, run(part, tags || {}, { ...globals })); return m.get(k); };
  return { way: tags => memo(ways, parts.way, tags), node: tags => memo(nodes, parts.node, tags) };
}

/** The county as the map's vector tiles have it (OpenMapTiles classes), one road to a grid line. */
export function mapLines() {
  const span = [...Array(2 * N + 1).keys()].map(i => i - N), out = [];
  for (const i of span) { const t = road(i), props = { class: t.highway === "unclassified" ? "minor" : t.highway, surface: t.surface === "gravel" ? "unpaved" : "paved" };
    for (const c of [span.map(j => at(i * STEP, j * STEP)), span.map(j => at(j * STEP, i * STEP))]) out.push({ props, coords: c.map(p => [p.lon, p.lat]) }); }
  return out;
}

/** The county's ground as terrain tiles, decoded: [{z, x, y, size, h}]. */
export const terrain = (list, size = 64) => list.map(([z, x, y]) => {
  const n = 2 ** z * size, h = new Float32Array(size * size);
  for (let j = 0; j < size; j++) for (let i = 0; i < size; i++) h[j * size + i] = ground({ lon: (x * size + i + 0.5) / n * 360 - 180, lat: Math.atan(Math.sinh(Math.PI * (1 - 2 * (y * size + j + 0.5) / n))) * 180 / Math.PI });
  return { z, x, y, size, h };
});
/** One of them as the PNG the web serves: height = R·256 + G + B/256 − 32768. */
export function terrainPng(z, x, y, size = 256) {
  const [{ h }] = terrain([[z, x, y]], size), raw = Buffer.alloc(size * (size * 3 + 1));
  for (let j = 0; j < size; j++) for (let i = 0; i < size; i++) { const v = Math.round((h[j * size + i] + 32768) * 256), o = j * (size * 3 + 1) + 1 + i * 3; raw[o] = v >> 16; raw[o + 1] = (v >> 8) & 255; raw[o + 2] = v & 255; }
  const chunk = (t, d) => { const b = Buffer.concat([Buffer.from(t, "latin1"), d]), out = Buffer.alloc(d.length + 12); out.writeUInt32BE(d.length, 0); b.copy(out, 4); out.writeUInt32BE(crc32(b), d.length + 8); return out; }, head = Buffer.alloc(13);
  head.writeUInt32BE(size, 0); head.writeUInt32BE(size, 4); head[8] = 8; head[9] = 2;
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", head), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}

// ── the services ────────────────────────────────────────────────────────────────────────────────────────────
const id = (x, y) => (y + N) * (2 * N + 1) + x + N;
/** BRouter over the grid. @param {{lat: number, lon: number}[]} points @param {{lat: number, lon: number, r: number}[]} nogos @param {string} profile @param {any[][]} [walls] */
export function route(points, nogos, profile, walls = []) {
  const P = readProfile(profile), size = (2 * N + 1) ** 2;
  const snap = p => [Math.max(-N, Math.min(N, Math.round((p.lon - LON0) * KX / STEP))), Math.max(-N, Math.min(N, Math.round((p.lat - LAT0) * KY / STEP)))];
  const shut = (x, y) => nogos.some(g => Math.hypot((g.lon - LON0) * KX - x * STEP, (g.lat - LAT0) * KY - y * STEP) <= g.r);
  const flat = p => [(p.lon - LON0) * KX, (p.lat - LAT0) * KY], W = walls.map(w => w.map(flat)), side = (a, b, c) => Math.sign((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]));
  const meets = (a, b, c, d) => side(a, b, c) * side(a, b, d) <= 0 && side(c, d, a) * side(c, d, b) <= 0;
  const walled = (a, b) => W.some(w => w.some((p, i) => i && meets(a, b, w[i - 1], p)));
  const coords = [], messages = [["Longitude", "Latitude", "Elevation", "Distance", "CostPerKm", "ElevCost", "TurnCost", "NodeCost", "InitialCost", "WayTags", "NodeTags", "Time", "Energy"]];
  const text = t => Object.entries(t).map(([k, v]) => `${k}=${v}`).join(" ");
  const put = p => coords.push([p.lon, p.lat, Math.round(ground(p) * 4) / 4]);
  for (let leg = 0; leg + 1 < points.length; leg++) {
    const [sx, sy] = snap(points[leg]), [gx, gy] = snap(points[leg + 1]), cost = new Float64Array(size).fill(Infinity), from = new Int32Array(size).fill(-1), done = new Uint8Array(size), open = [[0, sx, sy]];
    cost[id(sx, sy)] = 0;
    while (open.length) {
      let b = 0;
      for (let i = 1; i < open.length; i++) if (open[i][0] < open[b][0]) b = i;
      const [c, x, y] = open.splice(b, 1)[0], k = id(x, y);
      if (done[k]) continue;
      done[k] = 1;
      if (x === gx && y === gy) break;
      for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        const X = x + dx, Y = y + dy;
        if (Math.abs(X) > N || Math.abs(Y) > N || (shut(X, Y) && !(X === gx && Y === gy))) continue;
        if (W.length && walled([x * STEP, y * STEP], [X * STEP, Y * STEP])) continue;
        const way = P.way(road(dx ? y : x)), up = ground(at(X * STEP, Y * STEP)) - ground(at(x * STEP, y * STEP));
        const cf = up / STEP > 0.015 && way.uphillcostfactor ? way.uphillcostfactor : way.costfactor, k2 = id(X, Y), c2 = c + STEP * cf + P.node(node(X, Y)).initialcost;
        if (c2 < cost[k2]) { cost[k2] = c2; from[k2] = k; open.push([c2, X, Y]); }
      }
    }
    const path = [];
    for (let k = id(gx, gy); k >= 0; k = from[k]) path.push([k % (2 * N + 1) - N, Math.floor(k / (2 * N + 1)) - N]);
    path.reverse();
    if (!coords.length) put(at(sx * STEP, sy * STEP));
    for (let i = 1; i < path.length; i++) {
      const [ax, ay] = path[i - 1], [bx, by] = path[i], tags = road(ax !== bx ? ay : ax), n = node(bx, by);
      for (let s = 1; s <= 8; s++) put(at((ax + (bx - ax) * s / 8) * STEP, (ay + (by - ay) * s / 8) * STEP));
      const e = coords[coords.length - 1];
      messages.push([String(Math.round(e[0] * 1e6)), String(Math.round(e[1] * 1e6)), "250", String(STEP), "1000", "0", "0", "0", "0", text(tags), n ? text(n) : "", "0", "0"]);
    }
  }
  return { type: "FeatureCollection", features: [{ type: "Feature", properties: { creator: "test", messages }, geometry: { type: "LineString", coordinates: coords } }] };
}
/** The main roads and the lights, as Overpass gives them. */
export function osm() {
  const elements = [], span = [...Array(2 * N + 1).keys()].map(i => i - N);
  for (const i of span.filter(main)) elements.push({ type: "way", tags: { highway: "primary", ref: `M-${50 + i}` }, geometry: span.map(j => at(i * STEP, j * STEP)) }, { type: "way", tags: { highway: "primary", name: `Main ${i}` }, geometry: span.map(j => at(j * STEP, i * STEP)) });
  for (const x of span) for (const y of span) if (light(x, y)) elements.push({ type: "node", ...at(x * STEP + 6, y * STEP), tags: { highway: "traffic_signals" } });
  return { elements };
}
