"use strict";
// The route planner's engine: no DOM, no storage. Everything it needs from outside (a router, heights, OpenStreetMap)
// comes in as functions, so route.js wires it to the network and the tests to stand-ins.
//
//   profile()    the roads it wants, as a BRouter profile: back roads, bike routes and (when asked) dirt or climbs first;
//                a main road only for the short hop between two quiet ones; a busy crossing only at a light when there is one
//   parse()      a BRouter answer → points that know their road (its class, surface, traffic) and their junction
//   survey()     what the ride is like: quiet, dirt, main road, stops, lights, sight lines
//   rider()      your speed, learned from your own past rides (watts that explain each one, for its heart rate)
//   place()      today's intervals laid on the road where nothing interrupts them
//   withLaps()   the same hill, or the same clear stretch, again
//   plan()       tries loops all round the compass, sizes them, checks their crossings, and returns the best three
self.RouteCore = (() => {
  const C = /** @type {any} */ (self).RideCore;
  const { hav, bearing, turnAngle } = C;
  const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
  const median = xs => { const s = [...xs].sort((a, b) => a - b), n = s.length; return n ? (n % 2 ? s[n >> 1] : (s[n / 2 - 1] + s[n / 2]) / 2) : null; };

  // ── the roads: a BRouter profile ──────────────────────────────────────────────────────────────────────────
  /** @param {{style?: "quiet"|"climb"|"gravel"|"open", paved?: boolean, crossing?: boolean}} [o]
   *  open: long clear stretches for intervals (corners and junctions cost more). crossing: the router's map data knows how
   *  busy each crossing is (newer BRouter data; upload without it when the server doesn't know the tag). */
  function profile({ style = "quiet", paved = false, crossing = true } = {}) {
    const dirt = paved ? 6 : style === "gravel" ? 0 : style === "open" ? 0.5 : 0.15;
    const sealed = style === "gravel" ? 1.1 : 0;
    const track = paved ? 6 : style === "gravel" ? 0.1 : style === "open" ? 3 : 0.7;
    const climb = style === "climb";
    return `# Training route planner: ${style}${paved ? ", paved" : ""}
---context:global
assign validForBikes = true
assign turnInstructionMode = 0
assign considerTurnRestrictions = true
assign correctMisplacedViaPoints = false
assign uphillcost = 0
assign downhillcost = 0
assign uphillcutoff = 1.5
assign downhillcutoff = 1.5
assign elevationpenaltybuffer = 3
assign elevationmaxbuffer = 6

---context:way
assign bikeroute = or route_bicycle_icn=yes or route_bicycle_ncn=yes or route_bicycle_rcn=yes route_bicycle_lcn=yes
assign nodeaccessgranted = bikeroute
assign turncost = if junction=roundabout then 0 else ${style === "open" ? 140 : 50}
assign initialclassifier = 1
assign initialcost = 0

assign defaultaccess = if access= then ( not motorroad=yes ) else ( not access=private|no )
assign bikeaccess =
  if bicycle= then
  (
    if bicycle_road=yes then true
    else if vehicle= then ( if highway=footway|pedestrian|steps|bridleway then false else defaultaccess )
    else not vehicle=private|no
  )
  else not bicycle=private|no|dismount
assign footaccess = or bikeaccess or bicycle=dismount ( if foot= then defaultaccess else not foot=private|no )
assign accesspenalty = if bikeaccess then 0 else if footaccess then 8 else 10000

assign wrongway =
  if reversedirection=yes then
  (
    if oneway:bicycle=yes then true
    else if oneway= then junction=roundabout
    else oneway=yes
  )
  else oneway=-1
assign onewaypenalty = if ( not wrongway ) then 0 else if ( or oneway:bicycle=no cycleway=opposite|opposite_lane|opposite_track ) then 0 else 100

assign lane = or cycleway=lane|track or cycleway:right=lane|track or cycleway:left=lane|track or cycleway:both=lane|track shoulder=yes|right|both
assign sealed = or surface=asphalt|concrete|paved|paving_stones tracktype=grade1
assign loose = surface=unpaved|gravel|fine_gravel|compacted|dirt|ground|earth|pebblestone
assign rough = or surface=sand|mud|grass|cobblestone|clay|rock|stone smoothness=very_bad|horrible|very_horrible|impassable
assign mainroad = highway=trunk|trunk_link|primary|primary_link|secondary|secondary_link|tertiary|tertiary_link

assign traffic =
  if      estimated_traffic_class=2   then 0.1
  else if estimated_traffic_class=3   then 0.3
  else if estimated_traffic_class=4   then 0.8
  else if estimated_traffic_class=5   then 1.6
  else if estimated_traffic_class=6|7 then 3
  else 0
assign fast =
  if ( not mainroad ) then 0
  else if maxspeed=70              then 0.2
  else if maxspeed=80              then 0.4
  else if maxspeed=90|100          then 0.6
  else if maxspeed=110|120|130     then 1.2
  else 0
assign wide = if ( and mainroad lanes=3|4|5|6|7 ) then 1.5 else 0
assign busy = multiply ( add traffic add fast wide ) ( if lane then 0.6 else 1 )

assign surfacecost =
  if      rough         then ${style === "gravel" ? 0.6 : 4}
  else if loose         then ${dirt}
  else if highway=track then ( if sealed then ${sealed} else ${track} )
  else if highway=path  then ( if sealed then ${sealed} else ${paved ? 6 : style === "gravel" ? 0 : 2} )
  else ${sealed}

assign roadcost =
  if      highway=trunk|trunk_link         then 9
  else if highway=primary|primary_link     then 6
  else if highway=secondary|secondary_link then 2.8
  else if highway=tertiary|tertiary_link   then 1.5
  else if highway=unclassified             then 1.25
  else if highway=residential              then ${style === "open" ? 2 : 1.4}
  else if highway=living_street            then ${style === "open" ? 2.4 : 1.5}
  else if highway=cycleway                 then ${style === "open" ? 1.6 : 1.25}
  else if highway=service                  then 2.2
  else if highway=track                    then 1.3
  else if highway=path                     then ( if bicycle=yes|designated then ${style === "gravel" ? "1 else 1.2" : "1.4 else 3"} )
  else if highway=road                     then 2
  else if highway=footway|pedestrian       then ( if bicycle=yes|designated then 1.8 else 4 )
  else if highway=bridleway                then 6
  else if highway=steps                    then 40
  else 10000

assign want = add roadcost add surfacecost busy
assign liked = max 1 multiply want ( if ( or bikeroute bicycle_road=yes ) then 0.75 else 1 )
assign blocked = or highway=motorway|motorway_link or highway=proposed|construction|abandoned or highway= motorroad=yes
assign costfactor = if blocked then 10000 else min 9999 add ${climb ? "( multiply liked 1.7 )" : "liked"} add onewaypenalty accesspenalty
${climb ? `assign uphillcostfactor = max 1 ( if ( greater costfactor 9 ) then costfactor else ( multiply liked 0.8 ) )
assign downhillcostfactor = max 1 ( if ( greater costfactor 9 ) then costfactor else liked )
` : ""}assign dummyUsage = or estimated_forest_class= or tunnel= bridge=

---context:node
assign defaultaccess = if access= then true else not access=private|no
assign bikeaccess = or nodeaccessgranted=yes ( if bicycle= then ( if vehicle= then defaultaccess else not vehicle=private|no ) else not bicycle=private|no|dismount )
assign footaccess = or bicycle=dismount ( if foot= then defaultaccess else not foot=private|no )
assign light = or highway=traffic_signals crossing=traffic_signals
${crossing ? `assign crossingcost =
  if light then 0
  else if estimated_crossing_class=4 then 250
  else if estimated_crossing_class=5 then 800
  else if estimated_crossing_class=6 then 1500
  else 0` : "assign crossingcost = 0"}
assign haltcost = if light then ${style === "open" ? 200 : 50} else if highway=stop then ${style === "open" ? 200 : 40} else 0
assign initialcost = if bikeaccess then ( add crossingcost haltcost ) else if footaccess then 300 else 1000000
`;
  }

  // ── a BRouter answer, road by road ────────────────────────────────────────────────────────────────────────
  const tagsOf = s => { const o = {}; for (const kv of String(s || "").split(" ")) { const i = kv.indexOf("="); if (i > 0) o[kv.slice(0, i)] = kv.slice(i + 1); } return o; };
  /** The GeoJSON's line and its `messages` table → {points: [{lat, lon, ele, w, n}], ways: [tags]}: `w` is the road that led to
   *  the point (an index into ways), `n` the tags of the junction there. */
  function parse(j) {
    const f = j && Array.isArray(j.features) && j.features[0], co = f && f.geometry && f.geometry.coordinates;
    if (!Array.isArray(co) || co.length < 2) throw new Error("no route");
    /** @type {any[]} */
    const pts = co.filter(c => Array.isArray(c) && Number.isFinite(c[0]) && Number.isFinite(c[1])).map(c => ({ lat: c[1], lon: c[0], ele: Number.isFinite(c[2]) ? c[2] : null, w: -1, n: null }));
    const ways = [], seen = new Map(), msg = (f.properties && f.properties.messages) || [], head = msg[0] || [];
    const at = k => head.indexOf(k), iLon = at("Longitude"), iLat = at("Latitude"), iWay = at("WayTags"), iNode = at("NodeTags");
    let p = 1;
    if (iLon >= 0 && iLat >= 0 && iWay >= 0) for (const row of msg.slice(1)) {
      const lon = +row[iLon] / 1e6, lat = +row[iLat] / 1e6, key = String(row[iWay] || "");
      let e = p;
      while (e < pts.length && (Math.abs(pts[e].lon - lon) > 2e-6 || Math.abs(pts[e].lat - lat) > 2e-6)) e++;
      if (e >= pts.length) continue;   // a row between two points: its road is the next row's too
      if (!seen.has(key)) { seen.set(key, ways.length); ways.push(tagsOf(key)); }
      for (let i = p; i <= e; i++) pts[i].w = seen.get(key);
      if (iNode >= 0 && row[iNode]) pts[e].n = tagsOf(row[iNode]);
      p = e + 1;
    }
    for (let i = p; i < pts.length; i++) pts[i].w = p > 1 ? pts[p - 1].w : -1;
    pts[0].w = pts[1].w;
    return { points: dedupe(pts), ways };
  }
  const dedupe = pts => pts.filter((p, i) => !i || hav(pts[i - 1], p) >= 0.5);
  const cumOf = pts => { const c = new Float64Array(pts.length); for (let i = 1; i < pts.length; i++) c[i] = c[i - 1] + hav(pts[i - 1], pts[i]); return c; };

  /** Via points pull a ride down side streets and straight back, or round a block for nothing. Every such stub is cut: a place
   *  the ride comes back to within a third of its length, having mostly retraced its own steps (or only circled up to 1 km).
   *  `keep` says which are worth it: a dead-end dirt road on a dirt ride, a hill on a climbing one, a place you asked for. */
  function cutStubs(points, keep = null) {
    let pts = points.slice(), from = 0;
    const cell = p => [Math.round(p.lat * 2e4), Math.round(p.lon * 1.5e4)], spot = p => cell(p).join(":");   // about 5 m
    for (let guard = 0; guard < 200; guard++) {
      const cum = cumOf(pts), total = cum[cum.length - 1], later = new Map();
      pts.forEach((p, k) => { const s = spot(p); if (!later.has(s)) later.set(s, []); later.get(s).push(k); });
      let cut = null;
      for (let i = from; i < pts.length - 2 && !cut; i++) {
        const near = [], [la, lo] = cell(pts[i]);
        for (let a = -1; a <= 1; a++) for (let b = -1; b <= 1; b++) for (const j of later.get(`${la + a}:${lo + b}`) || []) if (j > i + 1 && cum[j] - cum[i] < total / 3 && hav(pts[i], pts[j]) < 5) near.push(j);
        for (const j of near.sort((a, b) => b - a)) {   // the longest way round first
          const len = cum[j] - cum[i], seen = new Set();
          let back = 0;
          for (let k = i + 1; k <= j; k++) { const a = spot(pts[k - 1]), b = spot(pts[k]), key = a < b ? `${a}|${b}` : `${b}|${a}`; if (seen.has(key)) back += 2 * (cum[k] - cum[k - 1]); else seen.add(key); }
          if (back / Math.max(1, len) <= 0.5 && len >= 1000) continue;
          if (keep && keep(pts.slice(i, j + 1))) i = j - 1; else cut = [i, j];   // one worth it is kept whole, to its tip
          break;
        }
      }
      if (!cut) return pts;
      pts = [...pts.slice(0, cut[0] + 1), ...pts.slice(cut[1] + 1)];
      from = Math.max(0, cut[0] - 2);
    }
    return pts;
  }
  /** An out-and-back worth its turn on a climbing ride: there's a hill in it, going out or coming back, of `least` metres at 2.5 %+. */
  const worthClimbing = (leg, least = 15) => {
    const cum = cumOf(leg);
    for (let j = 1; j < leg.length; j++) for (let i = j - 1; i >= 0; i--) { const up = (leg[j].ele ?? 0) - (leg[i].ele ?? 0); if (up >= least && up >= 0.025 * (cum[j] - cum[i])) return true; }
    return false;
  };

  // ── what each road is ─────────────────────────────────────────────────────────────────────────────────────
  const BASE = { cycleway: 0, path: 0, track: 0.02, bridleway: 0, footway: 0, pedestrian: 0, living_street: 0.1, residential: 0.15, service: 0.15, unclassified: 0.18, road: 0.2,
    tertiary: 0.35, secondary: 0.62, primary: 0.9, trunk: 1, motorway: 1 };
  const cls = t => String((t && t.highway) || "").replace(/_link$/, "");
  /** The speed limit in km/h, from the router's plain numbers or OpenStreetMap's "45 mph"; null when it isn't mapped. */
  const kph = t => { const m = /^(\d+)[\s_]*(mph)?/.exec(String((t && t.maxspeed) || "")); return m ? Math.round(+m[1] * (m[2] ? 1.609 : 1)) : null; };
  /** How much traffic to expect, 0 (none) to 1 (a highway): the road's class, held to the router's own estimate and lanes. */
  function traffic(t) {
    let x = BASE[cls(t)] ?? 0.3;
    const est = +(t && t.estimated_traffic_class);
    if (est >= 1) x = (x + clamp((est - 1) / 5, 0, 1)) / 2;
    if (+(t && t.lanes) >= 4) x = Math.max(x, 0.8);
    return x;
  }
  /** A main road: a trunk or primary road, or a secondary one that is wide or busy. */
  const isMajor = t => /^(motorway|trunk|primary)$/.test(cls(t)) || (cls(t) === "secondary" && (+t.lanes >= 4 || +t.estimated_traffic_class >= 5));
  const LOOSE = /^(unpaved|gravel|fine_gravel|compacted|dirt|ground|earth|pebblestone|sand|mud|grass|clay|rock|stone)$/, SEALED = /^(asphalt|concrete|paved|paving_stones|sett|cobblestone|metal|wood)$/;
  /** true dirt, false paved, null when the map doesn't say. */
  function isDirt(t) {
    const s = String((t && t.surface) || "");
    if (LOOSE.test(s)) return true;
    if (SEALED.test(s)) return false;
    const h = cls(t), g = String((t && t.tracktype) || "");
    if (h === "track") return g !== "grade1";
    if (h === "path" || h === "bridleway") return /^(yes|designated)$/.test(String(t.bicycle || "")) && !t["mtb:scale"] ? null : true;
    return /^(trunk|primary|secondary|tertiary|residential|living_street|cycleway)$/.test(h) ? false : null;
  }
  const isRough = t => /^(sand|mud|grass|rock|stone)$/.test(String((t && t.surface) || "")) || /^(very_bad|horrible|very_horrible|impassable)$/.test(String((t && t.smoothness) || ""));
  const onBikeRoute = t => cls(t) === "cycleway" || (t && (t.bicycle_road === "yes" || ["icn", "ncn", "rcn", "lcn"].some(k => t[`route_bicycle_${k}`] === "yes") || ["cycleway", "cycleway:right", "cycleway:both"].some(k => /^(lane|track)$/.test(t[k] || ""))));

  /** Whether the ride is on dirt between two points, and whether the map says so outright. A path with no surface mapped is settled
   *  by the dirt ride's own look at the network (`raw.dirtAt`), which knows a trail from a paved path beside a road. */
  function dirtOf(raw, i) {
    const t = raw.ways[raw.points[i].w] || {}, d = isDirt(t), s = String(t.surface || ""), known = LOOSE.test(s) || SEALED.test(s) || !!t.tracktype;
    if (known || !raw.dirtAt) return [d, known];
    const a = raw.points[i - 1], b = raw.points[i], k = raw.dirtAt({ lat: (a.lat + b.lat) / 2, lon: (a.lon + b.lon) / 2 });
    return /^(path|track|cycleway|footway|bridleway)$/.test(cls(t)) || k === 1 ? [k > 0, k === 1] : [d, false];
  }
  /** Everything the ride is made of. `osm` (crossings()) replaces the router's guess at busy crossings once it's been checked. */
  function survey(raw, route, osm = null) {
    const pts = raw.points, cum = cumOf(pts), total = cum[cum.length - 1], n = pts.length;
    const S = { total, quiet: 0, dirt: 0, fresh: 0, guess: 0, unknown: 0, rough: 0, major: 0, longestMajor: 0, bike: 0, traffic: 0, repeat: 0, halts: [], checked: !!osm, guessed: pts.some(p => p.n && p.n.estimated_crossing_class) };
    const seen = new Set();
    let run = 0, gap = 0;
    for (let i = 1; i < n; i++) {
      const t = raw.ways[pts[i].w] || {}, d = cum[i] - cum[i - 1], x = traffic(t), [dirt, sure] = dirtOf(raw, i);
      S.traffic += x * d;
      if (x < 0.5) S.quiet += d;
      if (dirt) { S.dirt += d; if (!sure) S.guess += d; } else if (dirt == null) S.unknown += d;
      if (isRough(t)) S.rough += d;
      if (onBikeRoute(t)) S.bike += d;
      if (isMajor(t)) { run += d + gap; gap = 0; S.major += d; S.longestMajor = Math.max(S.longestMajor, run); } else { gap += d; if (gap > 40) run = gap = 0; }
      const a = `${pts[i - 1].lat.toFixed(5)},${pts[i - 1].lon.toFixed(5)}`, b = `${pts[i].lat.toFixed(5)},${pts[i].lon.toFixed(5)}`, k = a < b ? `${a}|${b}` : `${b}|${a}`;
      if (seen.has(k)) S.repeat += d; else { seen.add(k); if (dirt) S.fresh += sure ? d : 0.7 * d; }
    }
    S.traffic /= Math.max(1, total);
    const add = (kind, along, i, extra = {}) => { const last = S.halts.findLast(h => h.kind === kind); if (!last || along - last.along > 45) S.halts.push({ kind, along, lat: pts[i].lat, lon: pts[i].lon, ...extra }); };
    for (let i = 1; i < n - 1; i++) {
      const t = pts[i].n;
      if (!t) continue;
      const lit = t.highway === "traffic_signals" || t.crossing === "traffic_signals";
      if (lit) add("light", cum[i], i);
      else if (t.highway === "stop") add("stop", cum[i], i);
      if (!osm && !lit && +t.estimated_crossing_class >= 5 && !isMajor(raw.ways[pts[i].w]) && !isMajor(raw.ways[pts[i + 1].w])) add("cross", cum[i], i, { road: "" });
    }
    for (const x of osm || []) S.halts.push(x.lit ? { kind: "light", along: x.along, lat: x.lat, lon: x.lon, road: x.road, over: true } : { kind: "cross", along: x.along, lat: x.lat, lon: x.lon, road: x.road, cls: x.cls });
    S.halts.sort((a, b) => a.along - b.along);
    S.halts = S.halts.filter((h, i) => { const next = S.halts[i + 1], prev = S.halts[i - 1]; return !(h.kind === "light" && !h.over && [prev, next].some(o => o && o.kind === "light" && o.over && Math.abs(o.along - h.along) < 60)); });
    for (const t of route.turns) if (Math.abs(t.angle ?? 90) >= 55) S.halts.push({ kind: Math.abs(t.angle ?? 90) >= 160 ? "uturn" : "turn", along: t.along });
    S.halts.sort((a, b) => a.along - b.along);
    S.stops = S.halts.filter(h => h.kind === "stop").length;
    S.lights = S.halts.filter(h => h.kind === "light").length;
    S.crossings = S.halts.filter(h => h.kind === "cross").length;
    S.litCrossings = S.halts.filter(h => h.kind === "light" && h.over).length;
    return S;
  }

  /** The line in pieces of like road, for the map: main road, dirt, bike path or an ordinary quiet road. */
  function pieces(raw) {
    const out = [];
    for (let i = 1; i < raw.points.length; i++) {
      const t = raw.ways[raw.points[i].w] || {}, kind = isMajor(t) ? "major" : dirtOf(raw, i)[0] ? "dirt" : cls(t) === "cycleway" ? "path" : "road", last = out[out.length - 1];
      if (last && last.kind === kind) last.pts.push(raw.points[i]); else out.push({ kind, pts: [raw.points[i - 1], raw.points[i]] });
    }
    return out;
  }

  // ── main-road crossings, from OpenStreetMap ───────────────────────────────────────────────────────────────
  /** A line thinned to what its shape needs (Douglas–Peucker, `tol` metres). */
  function simplify(pts, tol = 8) {
    if (pts.length < 3) return pts.slice();
    const ky = 111320, kx = ky * Math.cos(pts[0].lat * Math.PI / 180), X = pts.map(p => (p.lon - pts[0].lon) * kx), Y = pts.map(p => (p.lat - pts[0].lat) * ky);
    const keep = new Uint8Array(pts.length), stack = [[0, pts.length - 1]];
    keep[0] = keep[pts.length - 1] = 1;
    while (stack.length) {
      const [a, b] = stack.pop(), dx = X[b] - X[a], dy = Y[b] - Y[a], L = dx * dx + dy * dy;
      let far = 0, at = -1;
      for (let i = a + 1; i < b; i++) {
        const t = L ? clamp(((X[i] - X[a]) * dx + (Y[i] - Y[a]) * dy) / L, 0, 1) : 0, d = Math.hypot(X[a] + t * dx - X[i], Y[a] + t * dy - Y[i]);
        if (d > far) { far = d; at = i; }
      }
      if (far > tol) { keep[at] = 1; stack.push([a, at], [at, b]); }
    }
    return pts.filter((_, i) => keep[i]);
  }
  /** The main roads the lines meet, with their shape, and every traffic light by them. @param {any[][]} lines */
  function crossingQuery(lines) {
    const around = (l, r) => `(around:${r},${l.map(p => `${p.lat.toFixed(5)},${p.lon.toFixed(5)}`).join(",")})`;
    const L = lines.map(l => { let tol = 8, s = simplify(l, tol); while (s.length > 350) s = simplify(l, (tol *= 1.6)); return [s, Math.round(tol + 6)]; });
    return `[out:json][timeout:25];(${L.map(([l, r]) => `way["highway"~"^(trunk|primary|secondary)(_link)?$"]${around(l, r)};`).join("")});out tags geom qt;`
      + `(${L.map(([l]) => `node["highway"="traffic_signals"]${around(l, 55)};node["crossing"="traffic_signals"]${around(l, 35)};`).join("")});out qt;`;
  }
  /** Where a route goes straight over a main road at grade (they share a point of the map: a bridge doesn't), and whether
   *  there's a light within 45 m. The two halves of a divided road count once. */
  function crossings(raw, j) {
    const cell = 0.001, grid = new Map(), key = (la, lo) => `${Math.round(la / cell)}:${Math.round(lo / cell)}`, lights = [];
    for (const e of (j && j.elements) || []) {
      if (e.type === "node" && Number.isFinite(e.lat)) lights.push({ lat: e.lat, lon: e.lon });
      if (e.type !== "way" || !Array.isArray(e.geometry)) continue;
      for (const g of e.geometry) {
        if (!g || !Number.isFinite(g.lat)) continue;
        const k = key(g.lat, g.lon);
        if (!grid.has(k)) grid.set(k, []);
        grid.get(k).push({ lat: g.lat, lon: g.lon, t: e.tags || {} });
      }
    }
    // a county road at 35 mph isn't one to plan round: a secondary counts when it's wide or fast
    for (const vs of grid.values()) for (let i = vs.length - 1; i >= 0; i--) if (cls(vs[i].t) === "secondary" && !isMajor(vs[i].t) && !(kph(vs[i].t) >= 70)) vs.splice(i, 1);
    const near = p => { for (let a = -1; a <= 1; a++) for (let b = -1; b <= 1; b++) for (const v of grid.get(key(p.lat + a * cell, p.lon + b * cell)) || []) if (hav(p, v) < 4) return v; return null; };
    const pts = raw.points, cum = cumOf(pts), out = [], big = w => /^(trunk|primary|secondary)$/.test(cls(raw.ways[w]));
    for (let i = 1; i < pts.length - 1; i++) {
      if (big(pts[i].w) || big(pts[i + 1].w)) continue;   // riding on it, or turning onto it: that's counted as main road
      const v = near(pts[i]);
      if (!v) continue;
      const last = out[out.length - 1], lit = lights.some(s => hav(s, pts[i]) < 45);
      if (last && cum[i] - last.along < 70) { last.lit = last.lit || lit; continue; }
      out.push({ along: cum[i], lat: pts[i].lat, lon: pts[i].lon, lit, cls: cls(v.t), road: String(v.t.ref || v.t.name || "").slice(0, 40) });
    }
    return out;
  }

  /** The main roads and lights within `r` m of some crossings: what walls() needs. */
  const nearbyQuery = (points, r = 2500) => `[out:json][timeout:25];(${points.map(p => `way["highway"~"^(trunk|primary|secondary)$"](around:${r},${p.lat.toFixed(5)},${p.lon.toFixed(5)});`).join("")});out tags geom qt;`
    + `(${points.map(p => `node["highway"="traffic_signals"](around:${r},${p.lat.toFixed(5)},${p.lon.toFixed(5)});`).join("")});out qt;`;
  /** Lines the router may not cross: each main road the ride crosses unlit, for 2.5 km either way, open only at its lights. A
   *  road with no light that near is left alone (the crossing stays, and it's marked). @returns {{lat: number, lon: number}[][]} */
  function walls(bad, j, r = 2500) {
    const els = (j && j.elements) || [], lights = els.filter(e => e.type === "node" && Number.isFinite(e.lat)), out = [], done = new Set();
    const id = t => String((t && (t.ref || t.name)) || cls(t)).slice(0, 40);
    for (const x of bad) {
      const roads = els.filter(e => e.type === "way" && Array.isArray(e.geometry) && !done.has(e) && id(e.tags) === (x.road || x.cls));
      const near = roads.map(e => {   // the road's points every 40 m at most, so a gap at a light is a gap
        const pts = [];
        for (const g of e.geometry) { if (!g || !Number.isFinite(g.lat)) continue; const p = { lat: g.lat, lon: g.lon }, q = pts[pts.length - 1], d = q ? hav(q, p) : 0, n = Math.ceil(d / 40); for (let i = 1; i < n; i++) pts.push({ lat: q.lat + (p.lat - q.lat) * i / n, lon: q.lon + (p.lon - q.lon) * i / n }); pts.push(p); }
        return { e, pts: pts.filter(p => hav(p, x) <= r) };
      }).filter(w => w.pts.length > 1);
      const lit = lights.filter(s => hav(s, x) <= r && near.some(w => w.pts.some(p => hav(p, s) < 45)));
      if (!lit.length) continue;
      for (const { e, pts } of near) {
        done.add(e);
        let run = [];
        const end = () => { if (run.length > 1) out.push(simplify(run, 6)); run = []; };
        for (const p of pts) { if (lit.some(s => hav(s, p) < 60) || (run.length && hav(run[run.length - 1], p) > 60)) end(); if (!lit.some(s => hav(s, p) < 60)) run.push(p); }
        end();
      }
    }
    return out.slice(0, 60);
  }

  // ── you: how fast, from your own rides ────────────────────────────────────────────────────────────────────
  /** Watts as a share of threshold for each kind of step, and for a share of threshold heart rate. */
  const IF = { z1: 0.52, z2: 0.68, tempo: 0.82, race: 0.87, ss: 0.9, thr: 0.98, z5: 1.1, max: 1.25 };
  const effortOf = hr => clamp((hr - 0.35) / 0.65, 0.4, 1.1);
  const lean = g => clamp(1 + 2.2 * g, 0.55, 1.25);   // harder up, easier down: how pacePlan rides it too
  const surf = (mass, dirt) => ({ mass, ...(dirt ? C.SURFACE.gravel : C.SURFACE.road) });
  /** The rider: the threshold watts that explain your past rides' speeds (each one's distance, climbing, surface and heart
   *  rate), so an estimate already has your bike, tires and position in it. Without five of those: FTP, or a guess from weight.
   *  @param {any} cfg ride mode's config: `past` rows are [km, m up, moving minutes, HR as a share of LTHR (or 0), dirt 0/1] */
  function rider(cfg) {
    const c = cfg || {}, num = (x, d) => (Number.isFinite(+x) && +x > 0 ? +x : d), kg = num(c.weight_kg, 75), mass = kg + 11, fits = [];
    for (const r of Array.isArray(c.past) ? c.past.slice(0, 60) : []) {
      if (!Array.isArray(r) || !(r[0] >= 8) || !(r[2] >= 20)) continue;
      const D = r[0] * 1000, secs = r[2] * 60, g = clamp((+r[1] || 0) / (0.4 * D), 0, 0.12), o = surf(mass, r[4]);
      const time = p => D * (0.4 / C.speedFor(p * lean(g), g, o) + 0.4 / C.speedFor(p * lean(-g), -g, o) + 0.2 / C.speedFor(p, 0, o));
      if (D / secs < 2.5 || D / secs > 14) continue;
      let lo = 20, hi = 500;
      for (let i = 0; i < 30; i++) { const m = (lo + hi) / 2; if (time(m) > secs) lo = m; else hi = m; }
      fits.push(hi / (r[3] >= 0.5 && r[3] <= 1.15 ? effortOf(+r[3]) : IF.z2));
    }
    const known = num(c.ftp, 0) || num(c.eftp, 0) || num(c.cp, 0);
    return fits.length >= 5 ? { ftp: clamp(median(fits), 90, 450), mass, rides: fits.length, from: "rides" }
      : { ftp: known || clamp(2.5 * kg, 120, 300), mass, rides: 0, from: known ? "ftp" : "guess" };
  }
  const CH = 50;   // the course in chunks, m
  /** The route as the clock sees it: each 50 m chunk's grade, surface, traffic and sight line. */
  function course(raw, route) {
    const pts = raw.points, cum = cumOf(pts), n = Math.max(1, Math.ceil(route.total / CH)), g = new Float64Array(n), dirt = new Uint8Array(n), busy = new Float64Array(n), sight = new Uint8Array(n), brg = new Float64Array(n);
    let i = 1;
    for (let k = 0; k < n; k++) {
      const a = k * CH, b = Math.min(route.total, a + CH), mid = (a + b) / 2, ea = C.eleAt(route, a), eb = C.eleAt(route, b);
      g[k] = ea == null || eb == null || b - a < 5 ? 0 : clamp((eb - ea) / (b - a), -0.2, 0.2);
      while (i < pts.length - 1 && cum[i] < mid) i++;
      const t = raw.ways[pts[i].w] || {};
      dirt[k] = isDirt(t) ? 1 : 0; busy[k] = traffic(t);
      const p = C.pointAt(route, a), q = C.pointAt(route, b);
      brg[k] = bearing(p, q);
      sight[k] = +(t.estimated_forest_class || 0) >= 5 || (t.tunnel && t.tunnel !== "no") ? 0 : 1;
    }
    // you can see far enough (and be seen) where the road runs straight for 150 m each way and doesn't dip behind a crest
    for (let k = 0; k < n; k++) {
      const lo = Math.max(0, k - 3), hi = Math.min(n - 1, k + 3);
      if (Math.abs(turnAngle(brg[lo], brg[hi])) > 30) sight[k] = 0;
      const e = d => C.eleAt(route, clamp(d, 0, route.total)), m = e(k * CH);
      if (m != null && m - (e(k * CH - 150) + e(k * CH + 150)) / 2 > 2.5) sight[k] = 0;
    }
    return { n, total: route.total, g, dirt, busy, sight };
  }
  /** The clock at each chunk's end when every one is ridden at `watts` (eased for the grade). */
  function clockAt(co, you, watts) {
    const T = new Float64Array(co.n + 1), road = surf(you.mass, 0), loose = surf(you.mass, 1);
    for (let k = 0; k < co.n; k++) T[k + 1] = T[k] + (k === co.n - 1 ? Math.max(1, co.total - k * CH) : CH) / C.speedFor(watts * lean(co.g[k]), co.g[k], co.dirt[k] ? loose : road);
    return T;
  }
  const HALT = { stop: 6, light: 18, cross: 12, turn: 3, uturn: 8 };
  const waits = halts => halts.reduce((a, h) => a + (HALT[h.kind] || 0), 0);
  /** Seconds a route takes you at an intensity (share of threshold), waits at lights and stops in. */
  const rideTime = (co, you, halts, x = IF.z2) => clockAt(co, you, you.ftp * x)[co.n] + waits(halts);

  // ── the workout, on the road ──────────────────────────────────────────────────────────────────────────────
  const HARD = new Set(["tempo", "race", "ss", "thr", "z5", "max"]);
  /** The day's steps → easy riding and efforts. Short on-offs (a minute or less between) are one effort: they need one road. */
  function efforts(steps) {
    const out = [];
    for (const s of Array.isArray(steps) ? steps : []) {
      const min = +s.min, x = IF[s.zone] ?? IF.z2, hard = HARD.has(s.zone);
      if (!(min > 0)) continue;
      const last = out[out.length - 1], before = out[out.length - 2];
      if (hard && last && last.hard) { last.x = (last.x * last.min + x * min) / (last.min + min); last.min += min; last.peak = Math.max(last.peak, x); }
      else if (hard && last && !last.hard && last.min <= 1.05 && before && before.hard) { out.pop(); before.x = (before.x * before.min + last.x * last.min + x * min) / (before.min + last.min + min); before.min += last.min + min; before.peak = Math.max(before.peak, x); }
      else if (!hard && last && !last.hard) { last.x = (last.x * last.min + x * min) / (last.min + min); last.min += min; }
      else out.push({ hard, min, x, peak: x, name: String(s.name || (hard ? "Effort" : "Easy")).replace(/\s*[·(]?\s*\d+\s*\/\s*\d+\)?.*$/, "").slice(0, 40), zone: String(s.zone || "z2") });
    }
    return out;
  }
  /** Where a workout belongs: short, very hard efforts (and anything called a hill) go up one; longer ones want a clear road. */
  const terrainFor = items => { const e = items.filter(i => i.hard); return !e.length ? "any" : e.some(i => /hill|climb/i.test(i.name)) || e.every(i => i.peak >= IF.z5 && i.min <= 5.5) ? "hill" : "road"; };
  /** What a stretch costs an effort: things that stop you, traffic, blind bends and crests, and (on a clear road) coasting
   *  downhill or (on a hill) not climbing. 0 is perfect; 1 is about one stop sign. */
  function trouble(co, halts, a, b, terrain) {
    const ka = clamp(Math.floor(a / CH), 0, co.n - 1), kb = clamp(Math.ceil(b / CH), ka + 1, co.n), n = kb - ka;
    let down = 0, blind = 0, busy = 0, up = 0, count = 0, cost = 0;
    for (let k = ka; k < kb; k++) { if (co.g[k] < -0.02) down++; if (co.g[k] >= 0.025) up++; if (!co.sight[k]) blind++; if (co.busy[k] >= 0.6) busy++; }
    for (const h of halts) {
      if (h.along <= a + 15 || h.along >= b - 15) continue;
      const w = h.kind === "stop" ? 1 : h.kind === "light" ? 0.9 : h.kind === "cross" ? 1.3 : h.kind === "uturn" ? 1 : 0.45;
      cost += w; if (h.kind !== "turn") count++;
    }
    cost += (busy / n) * 1.5 + (terrain === "hill" ? (1 - up / n) * 3 + (blind / n) * 0.3 : (down / n) * 1.2 + (blind / n) * 0.9);
    return { cost, stops: count, sight: 1 - blind / n, up: up / n };
  }
  /** Lays a workout's efforts on the route: each starts as soon as it's due, or up to a while later (`slack` minutes shared by
   *  all of them) when that finds a better stretch. */
  function place(co, you, halts, items, terrain, slack = 25) {
    const clocks = new Map(), clock = x => { const k = Math.round(x * 50); if (!clocks.has(k)) clocks.set(k, clockAt(co, you, you.ftp * k / 50)); return clocks.get(k); };
    const secsAt = (T, d) => { const f = clamp(d / CH, 0, co.n), i = Math.min(co.n - 1, Math.floor(f)); return T[i] + (T[i + 1] - T[i]) * (f - i); };
    const go = (d, x, secs) => { const T = clock(x), want = secsAt(T, d) + secs; if (want >= T[co.n]) return Infinity; let lo = 0, hi = co.n; while (hi - lo > 1) { const m = (lo + hi) >> 1; if (T[m] <= want) lo = m; else hi = m; } return Math.min(co.total, (lo + (want - T[lo]) / Math.max(1e-6, T[hi] - T[lo])) * CH); };
    const easy = clock(IF.z2), out = [];
    let d = 0, due = 0, t = 0, room = slack * 60, missed = 0;   // d: the earliest an effort can start; due: where its time comes up
    // what has to fit after each item: the rest of the workout, with half its cool-down
    const after = items.map((_, i) => items.slice(i + 1).reduce((a, x, k, rest) => a + x.min * 60 * (!x.hard && k === rest.length - 1 ? 0.5 : 1), 0));
    for (const [n, it] of items.entries()) {
      if (!it.hard) {   // a recovery can be spun out slower, or turned round at the foot of the hill, so the next effort may start short of it
        const e = Math.min(co.total, go(d, it.x, it.min * 60));
        if (out.length) d = Math.min(e, go(d, it.x, it.min * 60 * 0.4));
        else d = Math.min(e, go(0, it.x, it.min * 60 * 0.85));   // a hill that comes up just before the warm-up's done is taken as it comes
        t += it.min * 60; due = e; continue;
      }
      let best = null;
      const starts = halts.map(h => h.along + 1).filter(a => a >= d);   // just past each turn and junction, and every 100 m
      for (let a = d; a < co.total; a += 100) starts.push(a);
      for (const a of starts.sort((x, y) => x - y)) {
        const ahead = secsAt(easy, a) - secsAt(easy, due), wait = out.length ? Math.max(0, ahead) : ahead;
        if (wait > room) break;
        const b = go(a, it.x, it.min * 60);
        if (!Number.isFinite(b) || (best && easy[co.n] - secsAt(easy, b) < after[n])) break;
        const q = trouble(co, halts, a, b, terrain), cost = q.cost + Math.abs(wait) / 60 * 0.03;
        if (!best || cost < best.total - 1e-9) best = { ...q, total: cost, from: a, to: b, wait };
      }
      if (!best) { missed++; continue; }
      room -= Math.max(0, best.wait); t += best.wait;
      out.push({ name: it.name, min: it.min, zone: it.zone, from: best.from, to: best.to, at: t, stops: best.stops, sight: best.sight, up: best.up, cost: best.cost });
      t += it.min * 60; d = due = best.to;
    }
    const secs = t + Math.max(0, easy[co.n] - secsAt(easy, d)) + waits(halts) * 0.7;
    return { efforts: out, missed, secs, clean: out.filter(e => !e.stops).length, cost: (out.reduce((a, e) => a + Math.min(4, e.cost), 0) + missed * 5) / Math.max(1, out.length + missed) };
  }

  // ── the same stretch again ────────────────────────────────────────────────────────────────────────────────
  /** Rides [from, to] (m along) `n` more times: back down it, then up again. */
  function withLaps(raw, from, to, n) {
    const pts = raw.points, cum = cumOf(pts), idx = d => { let b = 0; for (let i = 1; i < pts.length; i++) if (Math.abs(cum[i] - d) < Math.abs(cum[b] - d)) b = i; return b; };
    const a = idx(from), b = idx(to), out = pts.slice(0, b + 1);
    if (b <= a || n < 1) return raw;
    for (let k = 0; k < n; k++) {
      for (let i = b - 1; i >= a; i--) out.push({ ...pts[i], w: pts[i + 1].w });
      for (let i = a + 1; i <= b; i++) out.push({ ...pts[i] });
    }
    return { ...raw, points: [...out, ...pts.slice(b + 1)] };
  }
  /** A stretch can be lapped when it runs both ways, isn't a main road, and turning round doesn't mean crossing one. */
  function canLap(raw, from, to, halts = []) {
    const pts = raw.points, cum = cumOf(pts);
    for (let i = 1; i < pts.length; i++) {
      if (cum[i] <= from || cum[i - 1] >= to) continue;
      const t = raw.ways[pts[i].w] || {};
      if ((t.oneway && !/^(no|-1)$/.test(t.oneway)) || t.oneway === "-1" || t.junction === "roundabout" || traffic(t) >= 0.6) return false;
    }
    return !halts.some(h => (h.kind === "cross" || h.kind === "light") && h.along > from && h.along < to);
  }
  /** Fills a short climbing ride up to its size with laps of its best hills (up to three, a dozen times each at most). `size(raw)` measures in the goal's own
   *  unit (metres or seconds). @returns {{raw: any, laps: {n: number, len: number, gain: number}[]}} */
  function fillWithClimbs(raw, want, size) {
    const route = C.analyze(raw), sv = survey(raw, route), have = size(raw), used = [];
    const hills = route.climbs.filter(c => c.gain >= 12 && canLap(raw, c.start, c.end, sv.halts)).sort((a, b) => b.gain / b.len - a.gain / a.len);
    if (!hills.length || have >= want * 0.97) return { raw, laps: [] };
    const unit = c => Math.max(1, size(withLaps(raw, c.start, c.end, 1)) - have), rate = c => c.gain / unit(c), dozen = 11, pick = [];
    let left = want * 1.02 - have, out = raw;
    // the best hill first; another shares the laps when it climbs nearly as well, or when a dozen of the first aren't enough
    for (const c of hills.sort((a, b) => rate(b) - rate(a))) if (pick.length < 3 && (!pick.length || rate(c) > 0.8 * rate(pick[0]) || left > pick.reduce((a, p) => a + dozen * unit(p), 0) + unit(c))) pick.push(c);
    const plan = pick.map((c, i) => { const n = clamp(Math.floor(left / (pick.length - i) / unit(c)), 0, dozen); left -= n * unit(c); return { c, n }; });
    for (const p of plan) { const n = clamp(Math.floor(left / unit(p.c)), 0, dozen - p.n); p.n += n; left -= n * unit(p.c); }
    for (const { c, n } of plan.sort((a, b) => b.c.start - a.c.start)) if (n) { out = withLaps(out, c.start, c.end, n); used.push({ n: n + 1, len: c.len, gain: c.gain, grade: c.grade, lat: C.pointAt(route, c.start).lat, lon: C.pointAt(route, c.start).lon }); }
    return { raw: out, laps: used.reverse() };
  }
  /** The best stretch on a route for a workout's efforts, ridden back and forth: one effort (and its recovery) each way, and
   *  `more` laps on top (the first pass can come while you're still warming up). */
  function lapsForWorkout(raw, co, you, halts, items, terrain, more = 0) {
    const hard = items.filter(i => i.hard), long = hard.reduce((a, b) => (b.min > a.min ? b : a), hard[0]);
    if (!long || hard.length < 2) return null;
    const T = clockAt(co, you, you.ftp * long.x), warm = items[0].hard ? 0 : items[0].min * 60, E = clockAt(co, you, you.ftp * IF.z2);
    let best = null;
    for (let k = 0, e = 0; k < co.n; k += 2) {
      const secs = long.min * 60 * 1.08;   // a little over, so the turn comes after the effort
      while (e < co.n && T[e] - T[k] < secs) e++;
      if (T[e] - T[k] < secs) break;
      const a = k * CH, b = Math.min(co.total, e * CH), q = trouble(co, halts, a, b, terrain);
      if (!canLap(raw, a, b, halts)) continue;
      const cost = q.cost + Math.abs(E[k] - warm) / 60 * 0.03;
      if (!best || cost < best.cost) best = { a, b, cost };
    }
    if (!best || (terrain === "hill" && trouble(co, [], best.a, best.b, terrain).up < 0.5)) return null;   // no hill here to repeat
    const each = (terrain === "hill" ? hard.length - 1 : Math.ceil((hard.length - 1) / 2)) + more;
    return { raw: withLaps(raw, best.a, best.b, each), laps: [{ n: terrain === "hill" ? each + 1 : each * 2 + 1, len: best.b - best.a, stretch: terrain !== "hill", gain: Math.max(0, (C.eleAt(C.analyze(raw), best.b) ?? 0) - (C.eleAt(C.analyze(raw), best.a) ?? 0)) }] };
  }

  // ── finding the ride ──────────────────────────────────────────────────────────────────────────────────────
  const NAMES = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"];
  const R = 6371000, rad = d => d * Math.PI / 180;
  const move = (p, brg, d) => ({ lat: p.lat + d * Math.cos(rad(brg)) / R * 180 / Math.PI, lon: p.lon + d * Math.sin(rad(brg)) / (R * Math.cos(rad(p.lat))) * 180 / Math.PI });
  const midway = (a, b) => ({ lat: (a.lat + b.lat) / 2, lon: (a.lon + b.lon) / 2 });
  const midOf = (start, pts) => { let la = 0, lo = 0; for (const p of pts) { la += p.lat; lo += p.lon; } return bearing(start, { lat: la / pts.length, lon: lo / pts.length }); };
  /** The stretches two rides share, as a share of the shorter one. */
  function alike(a, b) {
    const keys = raw => { const s = new Set(); for (const p of raw.points) s.add(`${p.lat.toFixed(4)},${p.lon.toFixed(4)}`); return s; }, A = keys(a), B = keys(b);
    let n = 0;
    for (const k of A) if (B.has(k)) n++;
    return n / Math.max(1, Math.min(A.size, B.size));
  }
  /** One ride, measured and scored for what was asked (lower is better). */
  function judge(raw, req, osm = null, laps = []) {
    const route = C.analyze({ name: "", points: raw.points, marks: [] }), sv = survey(raw, route, osm), co = course(raw, route), you = req.you;
    const fit = req.items ? place(co, you, sv.halts, req.items, req.terrain) : null;
    const secs = fit ? fit.secs : rideTime(co, you, sv.halts), size = req.gain ? route.gain : req.metres ? route.total : secs, want = req.gain || req.metres || req.secs, km = Math.max(1, route.total / 1000), off = Math.abs(size / want - 1);
    const again = laps.reduce((a, l) => a + (l.n - 1) * 2 * l.len, 0), T = Math.max(1, sv.total);
    let score = 3.2 * sv.traffic + 7 * sv.major / T + clamp((sv.longestMajor - 400) / 400, 0, 4) * 0.7
      + sv.halts.reduce((a, h) => a + (h.kind === "cross" ? (h.cls === "secondary" ? 0.2 : 0.55) : 0), 0) * Math.min(1, 40 / km)
      + (sv.stops * 0.03 + sv.lights * 0.03) * Math.min(1, 40 / km) + Math.max(0, sv.repeat - again) / T * 1.8 + Math.max(0, off - 0.03) * 6 - 0.5 * sv.bike / T + (req.style === "gravel" ? 0 : sv.rough / T * 1.5);
    // so much climbing in the fewest miles: the miles are the score, and what's unpleasant adds a few
    if (req.gain) score = (T + 3 * sv.major + (req.surface === "dirt" ? 0.7 * (T - sv.dirt) : req.surface === "paved" ? 3 * sv.dirt : 0)) / 1000 + 0.3 * sv.crossings + 0.03 * sv.stops + 40 * Math.max(0, 0.97 - size / want) + 8 * Math.max(0, size / want - 1.06);
    else if (req.style === "climb") score -= clamp(route.gain / km, 0, 40) * 0.3;
    if (req.style === "gravel") score -= 10 * sv.fresh / T;   // different dirt: the same road back again counts once
    if (req.paved) score += 4 * sv.dirt / T;
    if (fit) score += 1.7 * fit.cost;
    if (req.wind != null && !laps.length) score += 0.15 * Math.cos(rad(turnAngle(midOf(req.start, raw.points.slice(0, Math.ceil(raw.points.length / 3))), req.wind))) * -1;   // into the wind first
    return { raw, route, sv, fit, land: req.terrain, secs, laps, score, osm, off, want };
  }
  /** A name you'd say: "Quiet loop northwest", "6 × the hill to the east". */
  function title(r, req) {
    const way = NAMES[Math.round(midOf(req.start, r.raw.points) / 45) % 8], top = r.laps.reduce((a, l) => (!a || l.n > a.n ? l : a), null);
    if (r.laps.length > 1) return `${r.laps.length} hills ${way}, repeated`;
    if (top && top.n > 1) return top.stretch ? `${top.n} × the clear stretch ${way}` : `${top.n} × the hill ${way}`;
    return `${req.gain ? "Climbing loop" : req.items ? "Workout loop" : req.style === "climb" ? "Climbing loop" : req.style === "gravel" ? "Dirt loop" : "Quiet loop"} ${way}`;
  }
  /** @type {any} the last climbing country looked at */
  let hillMemo = [];
  /** @type {any} the last network looked at: "show me others" and a new distance from the same place start from it */
  let memo = null;
  /** Runs jobs a few at a time (a free public router: never more than two of ours at once). */
  async function pool(jobs, n = 2) { let i = 0; await Promise.all(Array.from({ length: Math.min(n, jobs.length) }, async () => { while (i < jobs.length) await jobs[i++](); })); }

  /** Finds the ride. A dirt ride also takes io.tiles(list) → decoded map tiles, and tells io.dirt(all) what it found. The goal is a distance, a time or a workout; the start is a point; `io` reaches the world:
   *    io.route(points, nogos, style, walls) → BRouter's GeoJSON;  io.heights(points) → metres;  io.crossings(query) → Overpass's JSON
   *  (the last two may fail: the planner carries on without them). `show(rides, note)` gets the best so far as they come in.
   *  @param {{start: any, goal: {kind: "distance"|"time"|"workout"|"climb", gain?: number, surface?: string, metres?: number, secs?: number, steps?: any[], terrain?: string}, style?: string, paved?: boolean, laps?: boolean, you: any, avoid?: any[], through?: any[], wind?: number|null, turn?: number}} ask */
  async function plan(ask, io, show = () => {}, stopped = () => false) {
    const { start, goal, you } = ask, gain = goal.kind === "climb" ? goal.gain : 0, surface = gain ? goal.surface || "any" : "", style = gain ? "climb" : ask.style || "quiet", through = ask.through || [], avoid = (ask.avoid || []).map(p => ({ r: 60, ...p })), turn = ask.turn || 0, laps = ask.laps !== false;
    const items = goal.kind === "workout" ? efforts(goal.steps) : null, hard = !!items && items.some(i => i.hard), terrain = hard ? (goal.terrain && goal.terrain !== "auto" ? goal.terrain : terrainFor(items)) : "any";
    const secs = goal.kind === "distance" || gain ? 0 : goal.kind === "time" ? goal.secs : goal.secs || items.reduce((a, i) => a + i.min * 60, 0);
    const req = { start, you, style: hard ? (terrain === "hill" ? "climb" : style === "gravel" ? "gravel" : "quiet") : style, paved: gain ? surface === "paved" : !!ask.paved, gain, surface, items: hard ? items : null, terrain, metres: goal.kind === "distance" ? goal.metres : 0, secs, wind: ask.wind ?? null };
    const roads = gain ? (surface === "dirt" ? "gravel" : "climb") : hard && terrain === "road" && req.style !== "gravel" ? "open" : req.style, hilly = req.style === "climb";
    const x = items ? items.reduce((a, i) => a + i.x * i.min, 0) / Math.max(1, items.reduce((a, i) => a + i.min, 0)) : IF.z2;
    const flat = C.speedFor(you.ftp * x, 0, surf(you.mass, style === "gravel")) * (hilly ? 0.8 : 0.88), D = gain ? gain / 14 * 1000 * (laps ? 0.6 : 1) : req.metres || secs * flat;
    const measure = raw => { const r = C.analyze({ name: "", points: raw.points, marks: [] }); return gain ? r.gain : req.metres ? r.total : rideTime(course(raw, r), you, [], x); };
    const want = gain || req.metres || secs, found = [], failed = [];
    /** @type {any[]} */
    let high = null;
    if (hilly && io.heights) {   // where the hills are: the ground round the start, 200 points of it, then closer round the three highest
      const reach = clamp(D / 3, 2500, 16000), ring = Array.from({ length: 200 }, (_, i) => move(start, i * 137.508, reach * Math.sqrt((i + 0.5) / 200)));
      const rise = (pts, h, r) => pts.map((p, i) => ({ ...p, h: h[i], up: h[i] - Math.min(...pts.map((q, j) => (hav(p, q) < r && Number.isFinite(h[j]) ? h[j] : Infinity))) })).filter(p => Number.isFinite(p.up));
      try {
        const h = (await Promise.all([io.heights(ring.slice(0, 100)), io.heights(ring.slice(100))])).flat(), wide = rise(ring, h, Math.max(1500, reach * 0.3)), tops = [];
        for (const p of [...wide].sort((a, b) => b.up - a.up)) if (tops.length < 3 && tops.every(o => hav(o, p) > reach * 0.2)) tops.push(p);
        const close = tops.flatMap(p => Array.from({ length: 33 }, (_, i) => move(p, i * 137.508, reach * 0.12 * Math.sqrt((i + 0.5) / 33)))), h2 = await io.heights(close);
        high = [...wide, ...rise([...close, ...wide], [...h2, ...wide.map(p => p.h)], Math.max(1500, reach * 0.3)).slice(0, close.length)];
      } catch { high = null; }
    }
    /** A router's answer as a ride: its pointless stubs cut, the ones worth it kept (a dead-end dirt road on a dirt ride, a hill on a
     *  climbing one, a place you asked to go through). */
    const dress = (got, line, dirtAt = null) => {
      const raw = { ...got, line, ...(dirtAt ? { dirtAt } : {}) }, asked = leg => through.some(q => leg.some(p => hav(p, q) < 80));
      const dirty = leg => { const cum = cumOf(leg); if (cum[leg.length - 1] < 700) return false; let d = 0; for (let i = 1; i < leg.length; i++) if (dirtOf({ ...raw, points: leg }, i)[0]) d += cum[i] - cum[i - 1]; return d >= 0.6 * cum[leg.length - 1]; };
      raw.points = cutStubs(got.points, leg => asked(leg) || (hilly && worthClimbing(leg, gain ? 8 : 15)) || (req.style === "gravel" && dirty(leg)));
      return raw;
    };
    const publish = note => { if (stopped()) return; show(best(), note); };
    const climbs = r => Math.max(1, ...r.laps.map(l => l.n));
    /** The three best that aren't the same ride twice. */
    const best = () => {
      // "most climb" means against what this country has: the hilliest ride found sets the scale, however low the hills are
      const steep = r => r.route.gain / r.route.total, most = Math.max(1e-6, ...found.map(steep)), rank = r => r.score - (hilly && !req.items && !gain ? 4 * steep(r) / most : 0);
      const out = [];
      for (const r of [...found].sort((a, b) => rank(a) - rank(b))) if (out.length < 3 && out.every(o => (gain && climbs(o) >= 1.6 * climbs(r) || gain && climbs(r) >= 1.6 * climbs(o)) || alike(o.raw, r.raw) < 0.7)) out.push(r);
      return out.map(r => ({ ...r, name: title(r, req) }));
    };
    const near = r => r.off <= (gain ? 0.2 : r.fit ? 0.25 : 0.35), keep = r => { if (near(r)) found.push(r); };

    /** The same loop with its best hill (or clear stretch) ridden again and again, when that serves what was asked. */
    const lapped = raw => {
      if (!laps || (!hilly && !req.items)) return null;
      const rt = C.analyze({ name: "", points: raw.points, marks: [] });
      const co = course(raw, rt), halts = survey(raw, rt).halts;
      const ways = req.items ? (measure(raw) < want * 1.1 ? [0, 1].map(more => lapsForWorkout(raw, co, you, halts, req.items, req.terrain, more)) : []) : [fillWithClimbs(raw, want, measure)];
      return ways.filter(l => l && l.laps.length).map(l => judge({ ...l.raw, line: raw.line }, req, null, l.laps)).filter(near).sort((a, b) => a.score - b.score)[0] || null;
    };
    let scale = 1;
    const dirs = [0, 60, -60, 120, -120, 180].map(a => ((req.wind ?? 0) + a + turn * 30 + 360) % 360);
    const attempt = async (dir, share, hill = null, tour = null) => {
      let mine = scale;
      for (let go = 0; go < (hill || tour ? 1 : 2) && !stopped(); go++) {
        // a loop that way; or straight to a hill, and home another way
        let via = tour ? tour.slice() : hill ? [hill, move(midway(start, hill), bearing(start, hill) + 90, hav(start, hill) * 0.3)] : C.loopPoints(start, D * share, dir, mine);
        if (high && !hill && !tour) via = via.map(p => high.filter(h => hav(h, p) < D * share * 0.09 + 400).sort((a, b) => b.up - a.up)[0] || p);
        via = via.map(p => { const a = avoid.find(x => hav(x, p) < x.r + 400); return a ? move(a, bearing(a, p), a.r + 500) : p; });   // never aim at a place to avoid
        for (const q of through) {   // the places you want to pass go in where they add least
          const line = [start, ...via, start]; let at = 0, add = Infinity;
          for (let i = 0; i + 1 < line.length; i++) { const d = hav(line[i], q) + hav(q, line[i + 1]) - hav(line[i], line[i + 1]); if (d < add) { add = d; at = i; } }
          via.splice(at, 0, q);
        }
        let raw;
        try { raw = parse(await io.route([start, ...via, start], avoid, roads)); } catch (e) { failed.push(e); return; }
        raw = dress(raw, [start, ...via, start]);
        if (raw.points.length < 10) return;
        const got = measure(raw), r = got / (want * share);
        if (go === 0 && !hill && !tour && (req.items ? r < 0.97 * share || r > 1.12 : Math.abs(r - 1) > 0.1)) { mine = clamp(mine / r, 0.25, 3); scale = Math.sqrt(scale * mine); if (Math.abs(r - 1) > (share < 1 ? 0.3 : 0.1)) continue; }
        const again = lapped(raw);
        if (again) keep(again);
        keep(judge(raw, req));
        publish("Looking for more…");
        return;
      }
    };
    /** A ride with the ground's own height under it every 40 m, not only at the map's points: a straight road can go over a hill
     *  between two of them. A bridge keeps its deck level. */
    const lift = (raw, ground) => {
      const pts = [];
      for (const [i, p] of raw.points.entries()) {
        const q = raw.points[i - 1], n = q ? Math.ceil(hav(q, p) / 40) : 1, deck = q && /^(yes|viaduct|true)$/.test(String((raw.ways[p.w] || {}).bridge || ""));
        for (let k = 1; k < n; k++) pts.push({ lat: q.lat + (p.lat - q.lat) * k / n, lon: q.lon + (p.lon - q.lon) * k / n, w: p.w, n: null, ele: deck ? null : ground({ lat: q.lat + (p.lat - q.lat) * k / n, lon: q.lon + (p.lon - q.lon) * k / n }) });
        const next = raw.points[i + 1], over = deck && next && /^(yes|viaduct|true)$/.test(String((raw.ways[next.w] || {}).bridge || "")), h = over ? null : ground(p);
        pts.push({ ...p, ele: h == null || Number.isFinite(h) ? h : p.ele });
      }
      return { ...raw, points: pts, lifted: true };
    };
    /** So much climbing in the fewest miles (hill-core.js): with hills repeated, and as a loop that repeats none. */
    const climbRides = async () => {
      const DC = /** @type {any} */ (self).DirtCore, HC = /** @type {any} */ (self).HillCore;
      if (!io.tiles || !io.terrain) return false;
      // what a metre of each road counts for: a busy one is longer than it looks, and so is the wrong surface
      const weigh = e => { const busy = e.cost >= 9 ? 8 : e.cost >= 5 ? 4 : e.cost === 2.4 ? 1.8 : e.cost === 1.5 ? 1.3 : e.cost === 1.45 ? 1.15 : 1; return surface === "paved" ? (e.dirt ? 6 : busy) : surface === "dirt" ? (e.dirt ? 1 : 1.7 * busy) : e.dirt && e.cost === 0.75 ? 1.3 : busy; };
      const most = clamp(gain / 7 * 1000, 25000, 200000);
      /** The hills within `spread` metres, measured, and a solver for them. @returns {Promise<any>} */
      const land = async spread => {
        const key = JSON.stringify([start, Math.round(spread / 1500), avoid]);
        let m = hillMemo.find(x => x.key === key);
        if (!m) {
          publish(`Measuring every hill within ${io.far ? io.far(spread) : `${Math.round(spread / 1000)} km`}…`);
          const [parts, ground] = await Promise.all([io.tiles(DC.tiles(start, spread)), io.terrain(HC.tiles(start, spread))]);
          const net = DC.reachable(DC.network(parts, start, avoid), spread);
          m = { key, net, ground: HC.sampler(ground), by: {}, at: net ? DC.finder(net) : null };
          hillMemo = [m, ...hillMemo].slice(0, 2);
        }
        if (!m.net || stopped()) return null;
        publish("Finding the shortest way to climb it…");
        if (!m.by[surface] || m.by[surface].most < most) m.by[surface] = { most, solver: await HC.solver(HC.terrain(m.net, m.ground, weigh), most) };
        return m;
      };
      try {
        const spread = clamp(gain / 12 * 1000 * 0.36, 6000, 14000);
        let here = await land(spread);
        if (!here) return false;
        /** One planned ride, routed: its hills found again on the router's line, and climbed as often as it takes. */
        const make = (r, room) => base => {
          let raw = base.lifted ? base : lift(base, here.ground);
          const cum = cumOf(raw.points), nearest = (p, from) => { let b = -1; for (let i = from; i < raw.points.length; i++) if (hav(raw.points[i], p) < 30 && (b < 0 || hav(raw.points[i], p) < hav(raw.points[b], p))) b = i; else if (b >= 0 && cum[i] - cum[b] > 200) break; return b; };
          const spots = r.laps.map(l => { const a = nearest(l.a, 0), b = a < 0 ? -1 : nearest(l.b, a + 1); return b > a && a >= 0 ? { from: cum[a], to: cum[b], n: l.n, max: l.n + room, len: cum[b] - cum[a], up: (raw.points[b].ele ?? 0) - (raw.points[a].ele ?? 0), lat: l.a.lat, lon: l.a.lon } : null; }).filter(l => l && l.up > 4 && l.len < 4000);
          const size = ls => { let out = raw; for (const l of [...ls].sort((a, b) => b.from - a.from)) if (l.n > 0) out = withLaps(out, l.from, l.to, l.n); return { out, up: C.analyze({ name: "", points: out.points, marks: [] }).gain }; };
          let now = size(spots);
          for (let k = 0; k < 12 && spots.length; k++) {   // one more, or one less, until it's just there
            const best = [...spots].sort((a, b) => b.up / b.len - a.up / a.len), short = gain - now.up, l = short > 0 ? best.find(q => q.n < q.max) : best.filter(q => q.n > 0).pop();
            if (!l) break;
            const step = short > 0 ? Math.max(1, Math.round(short / l.up)) : -Math.max(1, Math.min(l.n, Math.floor(-short / l.up)));
            if (short <= 0 && -short < l.up) break;
            l.n = clamp(l.n + step, 0, l.max); const next = size(spots);
            now = next;
          }
          raw = { ...now.out, line: base.line, remake: make(r, room) };
          return judge(raw, req, null, spots.filter(l => l.n > 0).map(l => ({ n: l.n + 1, len: l.len, gain: l.up, lat: l.lat, lon: l.lon })));
        };
        const run = async (again, n, aim, cap = 60) => {
          const rides = await here.by[surface].solver.rides(aim, { laps: again, n, most: cap, seed: 1 + turn * 5 });
          const out = [];
          await pool(rides.map(r => async () => {
            if (stopped()) return;
            const via = r.via.slice();
            for (const q of through) { const l = [start, ...via, start]; let at = 0, add = Infinity; for (let i = 0; i + 1 < l.length; i++) { const d = hav(l[i], q) + hav(q, l[i + 1]) - hav(l[i], l[i + 1]); if (d < add) { add = d; at = i; } } via.splice(at, 0, q); }
            const line = [start, ...via, start];
            let base;
            try { base = dress(lift(parse(await io.route(line, avoid, roads)), here.ground), line, here.at); } catch (e) { failed.push(e); if (through.length) return; base = dress(lift(await onMap(r), here.ground), null, here.at); }
            const got = make(r, cap < 60 ? 2 : 8)(base); out.push(got); keep(got); publish("Finding the shortest way to climb it…");
          }));
          return out;
        };
        // the shortest there is, however often it goes up one hill; one with more hills and fewer repeats;
        if (laps) { const [r] = await run(true, 1, gain); if (!r || r.laps.some(l => l.n > 6)) await run(true, 1, gain, 4); }
        // and one with no hill twice: planned again if the road climbs less than the map had it
        let aim = gain;
        for (let go = 0, wide = false; go < 4 && !stopped(); go++) {
          const got = await run(false, go ? 1 : 2, aim), top = got.sort((a, b) => b.route.gain - a.route.gain)[0];
          if (got.some(r => r.off < 0.05)) break;
          if (top) { aim *= clamp(gain / top.route.gain, 0.8, 1.3); continue; }
          if (wide) break;   // not enough different hills near by: look further out, once
          wide = true;
          const further = await land(Math.min(20000, spread * 1.7));
          if (!further) break;
          here = further;
        }
        return found.length > 0;
      } catch (e) { if (io.debug) io.debug(e); return false; }
    };
    /** A dirt ride as the map's network has it, with the ground's height at 200 points along it. */
    const onMap = async r => {
      const name = c => (c >= 9 ? "trunk" : c >= 5 ? "primary" : c === 2.4 ? "secondary" : c === 1.45 ? "tertiary" : c === 1.5 ? "service" : c === 0.75 ? "path" : c === 1 ? "cycleway" : "unclassified");
      const ways = [], id = new Map(), pts = r.line.map((p, i) => { const { cost, dirt } = r.road[i], k = `${cost}:${dirt}`; if (!id.has(k)) { id.set(k, ways.length); ways.push({ highway: name(cost), ...(dirt === 1 ? { surface: "unpaved" } : {}) }); } return { ...p, ele: null, w: id.get(k), n: null }; });
      const points = dedupe(pts), cum = cumOf(points), total = cum[cum.length - 1];
      if (io.heights) try {
        const at = Array.from({ length: 200 }, (_, k) => k / 199 * total), idx = at.map(d => cum.findIndex(c => c >= d - 1e-6)).map(i => (i < 0 ? points.length - 1 : i)), h = (await Promise.all([idx.slice(0, 100), idx.slice(100)].map(l => io.heights(l.map(i => points[i]))))).flat();
        points.forEach((p, i) => { const f = cum[i] / total * 199, k = Math.min(198, Math.floor(f)); if (Number.isFinite(h[k]) && Number.isFinite(h[k + 1])) p.ele = h[k] + (h[k + 1] - h[k]) * (f - k); });
      } catch { /* without heights, then */ }
      return { points, ways };
    };
    /** Most dirt: every unpaved road, path and trail in reach, and the loops that string the most of them together (dirt-core.js),
     *  each then routed through its pieces. False when the map or the dirt isn't there: ordinary loops that lean to dirt then. */
    const dirtRides = async () => {
      const DC = /** @type {any} */ (self).DirtCore, reach = Math.min(D * 0.36, 30000), key = JSON.stringify([start, Math.ceil(reach / 1500), avoid]);
      try {
        if (!memo || memo.key !== key) {
          publish(`Mapping every dirt road and trail within ${io.far ? io.far(reach) : `${Math.round(reach / 1000)} km`}…`);
          const parts = await io.tiles(DC.tiles(start, reach));
          if (stopped()) return false;
          const g = DC.loopsOnly(DC.network(parts, start, avoid));
          memo = { key, g, all: g ? DC.all(g) : { lines: [], len: 0 }, at: g ? DC.finder(g) : null, most: 0, solver: null };
        }
        if (io.dirt) io.dirt(memo.all);
        if (!memo.g || memo.all.len < 500) return false;
        publish("Stringing the dirt together…");
        const most = D * 1.35;
        if (!memo.solver || memo.most < most) Object.assign(memo, { solver: await DC.solver(memo.g, most), most });
        let size = D;
        for (let go = 0; go < 2 && !stopped(); go++) {
          const rides = await memo.solver.rides(size, { n: go ? 3 : 1, seed: 1 + turn * 7 + go }), got = [];   // one first, to see how fast this country rides; then three the right size
          if (!rides.length) return false;
          await pool(rides.map(r => async () => {
            if (stopped()) return;
            let via = r.via.slice();
            for (const q of through) { const l = [start, ...via, start]; let at = 0, add = Infinity; for (let i = 0; i + 1 < l.length; i++) { const d = hav(l[i], q) + hav(q, l[i + 1]) - hav(l[i], l[i + 1]); if (d < add) { add = d; at = i; } } via.splice(at, 0, q); }
            const line = [start, ...via, start];
            let raw;
            try { raw = dress(parse(await io.route(line, avoid, roads)), line, memo.at); } catch (e) {   // the router's busy, or balked: the ride's already drawn on the map's own roads
              failed.push(e);
              if (through.length) return;
              raw = dress(await onMap(r), null, memo.at);
            }
            got.push(measure(raw) / want); keep(judge(raw, req)); publish("Stringing the dirt together…");
          }));
          if (got.length) size = clamp(size / /** @type {number} */ (median(got)), D * 0.6, most);
        }
        return found.length > 0;
      } catch { return false; }
    };
    // the first one alone: it learns how far the roads here stretch a loop, so the rest come out the right size at once
    const short = laps && (hilly || req.items) ? 0.6 : 1;
    let planned = req.style === "gravel" && !req.items && !req.paved && io.tiles ? await dirtRides() : false;
    if (stopped()) return [];
    if (!planned && gain) planned = await climbRides();
    if (stopped()) return [];
    if (!planned) await attempt(dirs[0], 1);
    if (!found.length && failed.some(e => e && e.down)) throw new Error("router");   // it isn't answering at all: say so now
    /** @type {any[]} */
    const hills = [], peaks = [];
    if (high) for (const h of high.filter(p => p.up >= 15 && hav(start, p) < D * 0.35).sort((a, b) => b.up - a.up)) if (peaks.length < 8 && peaks.every(o => hav(o, h) > 1500)) peaks.push(h);
    if (laps) hills.push(...peaks.slice(0, 2));
    // a tour of the high ground: every peak that fits the distance, in order round the start, with a leg the other way if there's room
    let tour = null;
    if (peaks.length > 1 && !req.items) {
      const round = ps => { const o = [...ps].sort((a, b) => bearing(start, a) - bearing(start, b)), l = [start, ...o, start]; return { o, len: l.slice(1).reduce((a, p, i) => a + hav(l[i], p), 0) * 1.35 }; };
      let picked = [];
      for (const p of peaks) if (round([...picked, p]).len <= D * 1.05) picked.push(p);
      const t = round(picked), spare = (D - t.len) / 1.35;
      if (picked.length && spare > D * 0.12) picked = [...picked, move(start, bearing(start, t.o[0]) + 180, spare / 2)];
      if (picked.length > 1) tour = round(picked).o;
    }
    if (!planned) await pool([...(tour ? [() => attempt(0, 1, null, tour)] : []), ...hills.map(h => () => attempt(0, 1, h)), ...dirs.slice(1, 6 - hills.length - (tour ? 1 : 0)).map((d, i) => () => (stopped() ? Promise.resolve() : attempt(d, i % 2 ? 1 : short)))]);
    // the best hill any of those roads went over is worth a trip of its own, if it hasn't had one
    if (hilly && laps && !planned && !stopped()) {
      const seen = found.flatMap(r => r.route.climbs.filter(c => c.gain >= 15 && canLap(r.raw, c.start, c.end, r.sv.halts)).map(c => ({ ...C.pointAt(r.route, c.end), worth: c.gain * Math.min(0.1, c.grade) }))).sort((a, b) => b.worth - a.worth);
      const more = seen.find(p => hav(start, p) < D * 0.35 && hills.every(o => hav(o, p) > 1200));
      if (more) await attempt(0, 1, more);
    }
    if (stopped()) return [];
    if (!found.length) throw new Error(failed.length ? "router" : "none");
    // no hill here long enough for the efforts (and none was insisted on): the same loops, judged as clear roads instead
    if (req.items && terrain === "hill" && (!goal.terrain || goal.terrain === "auto") && !found.some(r => r.fit.efforts.length && r.fit.efforts.every(e => e.up >= 0.5))) {
      req.terrain = "road";
      const plain = found.filter(r => !r.laps.length);
      found.splice(0, found.length, ...found.map(r => judge(r.raw, req, r.osm, r.laps)), ...plain.map(r => lapped(r.raw)).filter(Boolean));
    }

    // main roads crossed without a light: look them up, and ask again with those roads closed except at their lights
    publish("Checking the main-road crossings…");
    let top = best();
    const look = async rides => {
      const j = await io.crossings(crossingQuery(rides.map(r => r.raw.points)));
      return rides.map(r => { const c = judge(r.raw, req, crossings(r.raw, j), r.laps); const i = found.findIndex(f => f.raw === r.raw); if (i >= 0) found[i] = c; return c; });
    };
    try {
      top = await look(top);
      const redo = [], fix = top.filter(r => r.raw.line && !failed.some(e => e && e.down)).map(r => ({ r, bad: r.sv.halts.filter(h => h.kind === "cross").slice(0, 10) })).filter(x => x.bad.length);
      const area = fix.length && !stopped() ? await io.crossings(nearbyQuery(fix.flatMap(x => x.bad).filter((h, i, a) => a.findIndex(o => hav(o, h) < 800) === i))) : null;
      await pool(fix.map(({ r, bad }) => async () => {
        const shut = walls(bad, area);
        if (!shut.length || stopped()) return;
        try {
          const got = parse(await io.route(r.raw.line, avoid, roads, shut)), raw = dress(got, r.raw.line, r.raw.dirtAt);
          const n = r.raw.remake ? r.raw.remake(raw) : r.laps.length ? lapped(raw) : judge(raw, req);
          if (n && n.off <= Math.max(0.15, r.off)) redo.push({ n, r });
        } catch { /* no way round: the crossing stays, and it's marked */ }
      }));
      if (redo.length && !stopped()) {
        const again = await look(redo.map(x => x.n));
        again.forEach((n, i) => { if (n.score < redo[i].r.score) { const at = found.findIndex(f => f.raw === redo[i].r.raw); if (at >= 0) found[at] = n; } });
      }
    } catch { /* OpenStreetMap's busy: the router's own estimate of the crossings stands */ }
    const done = best();
    publish("");
    return done;
  }

  /** A found ride as ride mode keeps it: its line, and the marks to call out (each effort's start and end, unlit crossings). */
  function toRoute(r) {
    const mark = (at, name, kind) => { const p = C.pointAt(r.route, at); return { lat: p.lat, lon: p.lon, ele: null, name, kind, cue: false, at: Math.round(at) }; };
    const marks = [...(r.fit ? r.fit.efforts.flatMap((e, i) => [mark(e.from, `Effort ${i + 1}: ${Math.round(e.min * 10) / 10} min ${e.name}`, "sprint"), mark(e.to, `Effort ${i + 1} done`, "generic")]) : []),
      ...r.sv.halts.filter(h => h.kind === "cross").map(h => mark(h.along, h.road ? `Cross ${h.road}, no light` : "Busy crossing, no light", "danger"))];
    return { name: r.name, points: r.raw.points.map(p => ({ lat: p.lat, lon: p.lon, ele: p.ele })), marks: marks.sort((a, b) => a.at - b.at) };
  }

  return { profile, parse, tagsOf, cutStubs, traffic, isMajor, isDirt, survey, pieces, simplify, crossingQuery, crossings, nearbyQuery, walls, rider, course, rideTime, efforts, terrainFor, trouble, place,
    withLaps, canLap, fillWithClimbs, lapsForWorkout, plan, toRoute, alike, IF, kph };
})();
