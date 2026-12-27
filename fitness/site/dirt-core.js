"use strict";
// Most dirt: finds every unpaved road, track, path and trail in reach and works out the loop that strings the most of it
// together. The roads come from the map's own vector tiles (OpenFreeMap, zoom 14: every way, its class, its surface), so
// this runs on the phone, on the real network, before any router is asked:
//
//   network()   tiles → a graph of junctions and roads; ways a bike may not use are left out
//   loopsOnly() roads that only lead out and straight back are taken away, so no plan can hold a pointless out-and-back.
//               What stays: a dead end that's dirt itself (that's worth turning round for), and a short access road to a
//               trail system
//   best()      the loops within a distance that ride the most different dirt (an orienteering problem: which pieces, in
//               what order, joined by the quietest links), each a list of points to route through
self.DirtCore = (() => {
  const R = 111195, rad = d => d * Math.PI / 180;
  const yes = v => v === "yes" || v === "designated" || v === "permissive" || v === "official";

  /** The tiles to load round a point: every way close in (zoom 14), and the roads and main trails further out (13).
   *  @returns {number[][]} [z, x, y] */
  function tiles(p, reach, fine = 13500) {
    const out = [], span = (z, r) => { const n = 2 ** z, X = lon => (lon + 180) / 360 * n, Y = lat => (1 - Math.asinh(Math.tan(rad(lat))) / Math.PI) / 2 * n, cx = X(p.lon), cy = Y(p.lat), m = 40075016 * Math.cos(rad(p.lat)) / n, k = r / m, l = [];
      for (let x = Math.floor(cx - k); x <= Math.floor(cx + k); x++) for (let y = Math.floor(cy - k); y <= Math.floor(cy + k); y++) if (Math.hypot(Math.max(x - cx, 0, cx - x - 1), Math.max(y - cy, 0, cy - y - 1)) <= k) l.push([z, x, y]);
      return l; };
    if (reach <= fine) return span(14, reach);
    const near = new Map();   // whole zoom-13 tiles are swapped for their four zoom-14 ones, so no road is in twice
    for (const [, x, y] of span(14, fine)) near.set(`${x >> 1}:${y >> 1}`, [x >> 1, y >> 1]);
    for (const [x, y] of near.values()) for (const [a, b] of [[0, 0], [1, 0], [0, 1], [1, 1]]) out.push([14, 2 * x + a, 2 * y + b]);
    for (const [z, x, y] of span(13, Math.min(reach, 30000))) if (!near.has(`${x}:${y}`)) out.push([z, x, y]);
    return out;
  }

  /** What a way is to a dirt ride: null when a bike can't or shouldn't, else how surely it's dirt (1 mapped unpaved; 0.7 a trail or
   *  track whose surface isn't mapped; 0 not) and what a metre of it costs as a link. */
  function kind(p) {
    const cls = String(p.class || ""), sub = String(p.subclass || "");
    if (p.access === "no" || p.access === "private" || p.bicycle === "no" || p.indoor || /construction|motorway|raceway|ferry|rail|transit|aerialway|pier/.test(cls)) return null;
    if (/^(driveway|parking_aisle|drive-through|emergency_access)$/.test(String(p.service || ""))) return null;
    const loose = p.surface === "unpaved";
    if (cls === "path") {
      if (/^(steps|platform|corridor|elevator)$/.test(sub)) return null;
      if (/^(footway|pedestrian)$/.test(sub) && !yes(p.bicycle)) return null;   // a sidewalk or a walkers' trail, unless bikes are welcome
      if (sub === "bridleway" && !yes(p.bicycle)) return null;
      const dirt = loose ? 1 : p.surface !== "paved" && sub !== "cycleway" && !/^(footway|pedestrian)$/.test(sub) ? 0.7 : 0;
      return { dirt, cost: dirt ? 0.75 : sub === "cycleway" ? 1 : 1.2 };
    }
    const cost = { trunk: 9, primary: 5, secondary: 2.4, tertiary: 1.45, minor: 1.1, service: 1.5, track: 1.2, busway: 3 }[cls];
    if (cost == null) return null;
    const dirt = loose ? 1 : cls === "track" && p.surface !== "paved" ? 0.7 : 0;
    return { dirt, cost: dirt ? Math.min(0.7, cost) : cost };
  }

  /** Tiles, decoded → the network. @param {{tile: number[], lines: any[]}[]} parts lines as RideCore.mvtLines gives them @param {any[]} [avoid] places to keep away from */
  function network(parts, home, avoid = []) {
    const kx = R * Math.cos(rad(home.lat)), X = [], Y = [], grid = new Map(), xy = c => [(c[0] - home.lon) * kx, (c[1] - home.lat) * R];
    const key = (x, y) => x * 4194304 + y;
    const node = (x, y) => {   // points within 1.6 m are one junction: neighbouring tiles round the same point differently
      const gx = Math.round(x / 2), gy = Math.round(y / 2);
      for (let a = -1; a <= 1; a++) for (let b = -1; b <= 1; b++) { const i = grid.get(key(gx + a, gy + b)); if (i !== undefined && Math.hypot(X[i] - x, Y[i] - y) < 1.6) return i; }
      const i = X.length; X.push(x); Y.push(y); grid.set(key(gx, gy), i); return i;
    };
    /** @type {any[]} */
    let segs = [];
    const shut = avoid.map(p => { const [x, y] = xy([p.lon, p.lat]); return { x, y, r: p.r || 60 }; }), seen = new Set();
    let trails = 0;
    const add = (a, b, k, way, level, trail) => {
      if (a === b) return;
      const id = a < b ? key(a, b) : key(b, a);
      if (seen.has(id)) return;
      seen.add(id);
      if (shut.length && shut.some(s => { const dx = X[b] - X[a], dy = Y[b] - Y[a], t = Math.max(0, Math.min(1, ((s.x - X[a]) * dx + (s.y - Y[a]) * dy) / (dx * dx + dy * dy))); return Math.hypot(X[a] + t * dx - s.x, Y[a] + t * dy - s.y) < s.r; })) return;
      segs.push({ a, b, dirt: k.dirt, cost: k.cost, way, level, trail });
    };
    for (const { tile: [z, tx, ty], lines } of parts) {
      const n = 2 ** z, lon = x => x / n * 360 - 180, lat = y => Math.atan(Math.sinh(Math.PI * (1 - 2 * y / n))) * 180 / Math.PI, [x0, y0] = xy([lon(tx), lat(ty + 1)]), [x1, y1] = xy([lon(tx + 1), lat(ty)]);
      for (const l of lines) {
        const k = kind(l.props || {});
        if (!k) continue;
        const path = l.props.class === "path", trail = path ? (k.dirt === 0.7 ? ++trails : 0) : -1;   // -1 a road, 0 a path with a known surface
        const way = l.props.oneway === 1 && l.props.bicycle !== "opposite" ? 1 : l.props.oneway === -1 ? -1 : 0, level = l.props.brunnel === "bridge" ? 1 : l.props.brunnel === "tunnel" ? -1 : 0;
        let last = null;
        for (let i = 1; i < l.coords.length; i++) {   // each tile draws a little past its edge: cut there, or every road at an edge is in twice
          const [ax, ay] = xy(l.coords[i - 1]), [bx, by] = xy(l.coords[i]), dx = bx - ax, dy = by - ay;
          let t0 = 0, t1 = 1;
          for (const [p, q] of [[-dx, ax - x0], [dx, x1 - ax], [-dy, ay - y0], [dy, y1 - ay]]) { if (p === 0) { if (q < 0) t1 = -1; } else if (p < 0) t0 = Math.max(t0, q / p); else t1 = Math.min(t1, q / p); }
          if (t0 >= t1) { last = null; continue; }
          const a = last !== null && t0 === 0 ? last : node(ax + t0 * dx, ay + t0 * dy), b = node(ax + t1 * dx, ay + t1 * dy);
          add(a, b, k, way, level, trail); last = t1 === 1 ? b : null;
        }
      }
    }
    // a road that ends on another between its points, and two that cross without sharing one, meet there (a bridge doesn't)
    const cell = 50, cells = new Map(), at = (x, y) => key(Math.floor(x / cell), Math.floor(y / cell)), deg = new Uint8Array(X.length), cuts = new Map();
    for (const s of segs) { deg[s.a]++; deg[s.b]++; }
    segs.forEach((s, i) => { for (let gx = Math.floor(Math.min(X[s.a], X[s.b]) / cell); gx <= Math.floor(Math.max(X[s.a], X[s.b]) / cell); gx++) for (let gy = Math.floor(Math.min(Y[s.a], Y[s.b]) / cell); gy <= Math.floor(Math.max(Y[s.a], Y[s.b]) / cell); gy++) { const k = key(gx, gy); if (!cells.has(k)) cells.set(k, []); cells.get(k).push(i); } });
    const cut = (i, t, n) => { if (!cuts.has(i)) cuts.set(i, []); cuts.get(i).push([t, n]); };
    // a path with no surface mapped that runs beside a road is a paved side path, not a trail
    const beside = new Float64Array(trails + 1), whole = new Float64Array(trails + 1);
    for (const s of segs) {
      if (!(s.trail > 0)) continue;
      const dx = X[s.b] - X[s.a], dy = Y[s.b] - Y[s.a], d = Math.hypot(dx, dy), mx = X[s.a] + dx / 2, my = Y[s.a] + dy / 2;
      whole[s.trail] += d;
      let hit = false;
      for (let a = -1; a <= 1 && !hit; a++) for (let b = -1; b <= 1 && !hit; b++) for (const i of cells.get(at(mx + a * 25, my + b * 25)) || []) {
        const q = segs[i];
        if (q.trail !== -1) continue;
        const ex = X[q.b] - X[q.a], ey = Y[q.b] - Y[q.a], L = Math.hypot(ex, ey), t = Math.max(0, Math.min(1, ((mx - X[q.a]) * ex + (my - Y[q.a]) * ey) / (L * L)));
        if (Math.hypot(X[q.a] + t * ex - mx, Y[q.a] + t * ey - my) < 25 && Math.abs(dx * ey - dy * ex) < 0.4 * d * L) { hit = true; break; }
      }
      if (hit) beside[s.trail] += d;
    }
    for (const s of segs) if (s.trail > 0 && beside[s.trail] > whole[s.trail] / 2) { s.dirt = 0; s.cost = 1.2; }
    for (let e = 0, N = X.length; e < N; e++) {
      if (deg[e] !== 1) continue;
      let best = null;
      for (let a = -1; a <= 1; a++) for (let b = -1; b <= 1; b++) for (const i of cells.get(at(X[e] + a * 6, Y[e] + b * 6)) || []) {
        const s = segs[i];
        if (s.a === e || s.b === e) continue;
        const dx = X[s.b] - X[s.a], dy = Y[s.b] - Y[s.a], t = Math.max(0, Math.min(1, ((X[e] - X[s.a]) * dx + (Y[e] - Y[s.a]) * dy) / (dx * dx + dy * dy))), d = Math.hypot(X[s.a] + t * dx - X[e], Y[s.a] + t * dy - Y[e]);
        if (d < 5 && (!best || d < best.d)) best = { d, i, t };
      }
      if (best) cut(best.i, best.t, e);
    }
    for (const list of cells.values()) for (let a = 0; a < list.length; a++) for (let b = a + 1; b < list.length; b++) {
      const s = segs[list[a]], q = segs[list[b]];
      if (s.level !== q.level || s.a === q.a || s.a === q.b || s.b === q.a || s.b === q.b) continue;
      const rx = X[s.b] - X[s.a], ry = Y[s.b] - Y[s.a], sx = X[q.b] - X[q.a], sy = Y[q.b] - Y[q.a], D = rx * sy - ry * sx;
      if (Math.abs(D) < 1e-6) continue;
      const wx = X[q.a] - X[s.a], wy = Y[q.a] - Y[s.a], t = (wx * sy - wy * sx) / D, u = (wx * ry - wy * rx) / D;
      if (t <= 0.001 || t >= 0.999 || u <= 0.001 || u >= 0.999) continue;
      const n = node(X[s.a] + t * rx, Y[s.a] + t * ry);
      cut(list[a], t, n); cut(list[b], u, n);
    }
    if (cuts.size) segs = segs.flatMap((s, i) => {
      if (!cuts.has(i)) return [s];
      const ps = [s.a, ...cuts.get(i).sort((a, b) => a[0] - b[0]).map(c => c[1]), s.b], out = [];
      for (let k = 1; k < ps.length; k++) if (ps[k] !== ps[k - 1]) out.push({ ...s, a: ps[k - 1], b: ps[k] });
      return out;
    });
    const decks = new Set(); for (const s of segs) if (s.level) decks.add(s.a < s.b ? key(s.a, s.b) : key(s.b, s.a));
    return { ...contract(X, Y, segs, home, kx), deck: (a, b) => decks.has(a < b ? key(a, b) : key(b, a)) };
  }

  /** Junction to junction: the points between are kept with the road. */
  function contract(X, Y, segs, home, kx) {
    const N = X.length, adj = Array.from({ length: N }, () => /** @type {number[]} */ ([])), used = new Uint8Array(segs.length);
    segs.forEach((s, i) => { adj[s.a].push(i); adj[s.b].push(i); });
    const like = (s, q, n) => s.dirt === q.dirt && s.cost === q.cost && (s.way === 0 ? q.way === 0 : q.way !== 0 && ((s.b === n) === (q.a === n) ? s.way === q.way : s.way === -q.way));
    const through = n => adj[n].length === 2 && like(segs[adj[n][0]], segs[adj[n][1]], n), E = [], id = new Map(), nodes = [];
    const nid = n => { if (!id.has(n)) { id.set(n, nodes.length); nodes.push(n); } return id.get(n); };
    const walk = (n, i) => {
      const s0 = segs[i], pts = [n];
      let len = 0, at = n, k = i;
      for (;;) {
        used[k] = 1;
        const s = segs[k], to = s.a === at ? s.b : s.a;
        len += Math.hypot(X[to] - X[at], Y[to] - Y[at]); pts.push(to); at = to;
        if (at === n || !through(at)) break;
        const next = adj[at][0] === k ? adj[at][1] : adj[at][0];
        if (used[next]) break;
        k = next;
      }
      E.push({ a: nid(n), b: nid(at), len, dirt: s0.dirt, cost: s0.cost, way: s0.way === 0 ? 0 : (s0.a === n) ? s0.way : -s0.way, pts });
    };
    for (let n = 0; n < N; n++) if (adj[n].length && !through(n)) for (const i of adj[n]) if (!used[i]) walk(n, i);
    for (let i = 0; i < segs.length; i++) if (!used[i]) walk(segs[i].a, i);
    const x = Float64Array.from(nodes, n => X[n]), y = Float64Array.from(nodes, n => Y[n]);
    return { x, y, E, ll: n => ({ lat: home.lat + Y[n] / R, lon: home.lon + X[n] / kx }), at: (n) => [X[n], Y[n]], add: (px, py) => { X.push(px); Y.push(py); return X.length - 1; } };
  }

  /** Keeps only roads that can be ridden without turning back: those on some loop with the start's own neighbourhood. A
   *  road that's the only way to what's beyond it (a bridge, in graph terms) goes, and so does everything past it, unless
   *  it's dirt all the way for `dead` metres or more (a real dead-end dirt road is worth the turn; a scrap isn't), or a short one leads to a trail system worth it
   *  (`worth` times its own length in dirt that loops). */
  function loopsOnly(g, worth = 12, stem = 500, dead = 400) {
    const N = g.x.length, adj = Array.from({ length: N }, () => /** @type {number[]} */ ([]));
    g.E.forEach((e, i) => { adj[e.a].push(i); if (e.a !== e.b) adj[e.b].push(i); });
    const num = new Int32Array(N).fill(-1), low = new Int32Array(N), bridge = new Uint8Array(g.E.length), other = (i, n) => (g.E[i].a === n ? g.E[i].b : g.E[i].a);
    let t = 0;
    for (let r = 0; r < N; r++) {
      if (num[r] >= 0) continue;
      const st = [[r, -1, 0]]; num[r] = low[r] = t++;
      while (st.length) {
        const f = st[st.length - 1], [n, via] = f;
        if (f[2] < adj[n].length) {
          const i = adj[n][f[2]++], m = other(i, n);
          if (i === via || m === n) continue;
          if (num[m] < 0) { num[m] = low[m] = t++; st.push([m, i, 0]); } else low[n] = Math.min(low[n], num[m]);
        } else { st.pop(); if (st.length) { const p = st[st.length - 1][0]; low[p] = Math.min(low[p], low[n]); if (low[n] > num[p]) bridge[via] = 1; } }
      }
    }
    // the pieces left between bridges, each with its size and its dirt
    const part = new Int32Array(N).fill(-1), size = [], dirt = [];
    for (let r = 0; r < N; r++) {
      if (part[r] >= 0) continue;
      const c = size.length, q = [r]; part[r] = c; size.push(0); dirt.push(0);
      while (q.length) { const n = /** @type {number} */ (q.pop()); for (const i of adj[n]) if (!bridge[i]) { const e = g.E[i]; if (n === e.a) { size[c] += e.len; if (e.dirt) dirt[c] += e.len; } const m = other(i, n); if (part[m] < 0) { part[m] = c; q.push(m); } } }
    }
    let start = -1, near = Infinity;
    for (let n = 0; n < N; n++) { const d = Math.hypot(g.x[n], g.y[n]); if (size[part[n]] > 20000 && d < near) { near = d; start = n; } }
    if (start < 0) return null;
    const keep = new Set([part[start]]), stems = new Set(), queue = [part[start]], out = new Map();
    g.E.forEach((e, i) => { if (bridge[i]) for (const [n, m] of [[e.a, e.b], [e.b, e.a]]) { if (!out.has(part[n])) out.set(part[n], []); out.get(part[n]).push([i, m]); } });
    while (queue.length) {
      const c = queue.pop();
      for (const [i, m] of out.get(c) || []) {   // out along single roads, up to the stem's length, to dirt that loops
        const go = [[m, g.E[i].len, [i]]], seen = new Set([c]);
        while (go.length) {
          const [n, len, via] = /** @type {any} */ (go.pop()), p = part[n];
          if (len > stem || seen.has(p) || keep.has(p)) continue;
          seen.add(p);
          if (dirt[p] >= Math.max(1500, worth * len)) { keep.add(p); queue.push(p); for (const v of via) stems.add(v); continue; }
          for (const [j, k] of out.get(p) || []) if (!via.includes(j) && part[n] === part[other(j, k)]) go.push([k, len + g.E[j].len, [...via, j]]);
        }
      }
    }
    const E = [], on = new Uint8Array(N), got = new Uint8Array(g.E.length), take = i => { got[i] = 1; E.push(g.E[i]); on[g.E[i].a] = on[g.E[i].b] = 1; };
    g.E.forEach((e, i) => { if (bridge[i] ? stems.has(i) : keep.has(part[e.a])) take(i); });
    const edge = []; for (let n = 0; n < N; n++) if (on[n]) edge.push(n);
    while (edge.length) { const n = edge.pop(); for (const i of adj[n]) if (!got[i] && g.E[i].dirt) { const m = other(i, n); if (!on[m]) edge.push(m); take(i); } }
    return shrink(twigs(shrink({ ...g, E, start }), dead));
  }
  /** Dead ends less than `dead` metres deep come off, measured from their tip all the way back to a road that goes somewhere
   *  (side streets don't cut a long one short); of a dead end's own side branches, the short ones go too. */
  function twigs(g, dead) {
    const N = g.x.length, on = Array.from({ length: N }, () => new Set()), kids = new Map(), drop = new Set(), q = [];
    const ring = new Uint8Array(N);   // a trail that loops back to here: not a dead end
    for (const e of g.E) if (e.a === e.b) ring[e.a] = 1; else { on[e.a].add(e); on[e.b].add(e); }
    for (let n = 0; n < N; n++) if (on[n].size === 1 && n !== g.start && !ring[n]) q.push(n);
    const settle = (n, tip) => {   // a junction's branches: the deepest carries on down a dead end, the rest must be worth it by themselves
      const k = (kids.get(n) || []).sort((a, b) => b.d - a.d), best = tip ? k.shift() : null, all = best ? best.all.slice() : [];
      for (const b of k) if (b.d >= dead) all.push(...b.all); else for (const e of b.all) drop.add(e);
      return { d: best ? best.d : 0, all };
    };
    while (q.length) {
      const n = /** @type {number} */ (q.pop());
      if (on[n].size !== 1) continue;
      const [e] = on[n], m = e.a === n ? e.b : e.a, own = settle(n, true);
      kids.delete(n); on[n].clear(); on[m].delete(e);
      if (!kids.has(m)) kids.set(m, []);
      kids.get(m).push({ d: own.d + e.len, all: [...own.all, e] });
      if (on[m].size === 1 && m !== g.start && !ring[m]) q.push(m);
    }
    for (const n of [...kids.keys()]) settle(n, false);
    return { ...g, E: g.E.filter(e => !drop.has(e)) };
  }
  /** Junctions that aren't any more (their other roads are gone) are taken out, and the rest numbered afresh. */
  function shrink(g) {
    const at = new Map(), like = (e, f, n) => e !== f && e.dirt === f.dirt && e.cost === f.cost && (e.way === 0 ? f.way === 0 : f.way !== 0 && ((e.b === n) === (f.a === n) ? e.way === f.way : e.way === -f.way));
    const put = (n, e) => { if (!at.has(n)) at.set(n, new Set()); at.get(n).add(e); }, live = new Set(g.E);
    for (const e of g.E) { put(e.a, e); put(e.b, e); }
    for (const [n, set] of at) {
      if (set.size !== 2 || n === g.start) continue;
      const [e, f] = set;
      if (!like(e, f, n) || e.a === e.b || f.a === f.b) continue;
      const p = e.b === n ? e.pts : [...e.pts].reverse(), q = f.a === n ? f.pts : [...f.pts].reverse(), a = e.b === n ? e.a : e.b, b = f.a === n ? f.b : f.a;
      const j = { a, b, len: e.len + f.len, dirt: e.dirt, cost: e.cost, way: e.b === n ? e.way : -e.way, pts: [...p, ...q.slice(1)] };
      live.delete(e); live.delete(f); live.add(j); set.clear();
      at.get(a).delete(e); at.get(b).delete(f); put(a, j); put(b, j);
    }
    const id = new Map(), nid = n => { if (!id.has(n)) id.set(n, id.size); return id.get(n); }, start = nid(g.start), E = [...live].map(e => ({ ...e, a: nid(e.a), b: nid(e.b) })), old = [...id.keys()];
    return { ...g, E, start, x: Float64Array.from(old, n => g.x[n]), y: Float64Array.from(old, n => g.y[n]) };
  }

  /** A small seeded random, so the same question gets the same answer. */
  const dice = s => () => { s = (s + 0x6D2B79F5) | 0; let t = Math.imul(s ^ (s >>> 15), 1 | s); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };

  /** Ready to plan on: neighbours in flat arrays, and the dirt pieces worth going for. */
  function prepare(g) {
    const N = g.x.length, M = g.E.length, head = new Int32Array(N).fill(-1), next = new Int32Array(2 * M), to = new Int32Array(2 * M);
    g.E.forEach((e, i) => { for (const [k, a, b, bad] of [[2 * i, e.a, e.b, -1], [2 * i + 1, e.b, e.a, 1]]) { to[k] = b; if (e.way !== bad) { next[k] = head[a]; head[a] = k; } } });
    // dirt that runs straight on through a junction is one piece; a piece is up to 1.5 km, so a long trail can be joined partway
    const at = Array.from({ length: N }, () => /** @type {number[]} */ ([])), done = new Uint8Array(M), items = [];
    g.E.forEach((e, i) => { if (e.dirt) { at[e.a].push(i); at[e.b].push(i); } });
    const heading = (i, n) => { const e = g.E[i], p = e.a === n ? e.pts : [...e.pts].reverse(), [x0, y0] = g.at(p[0]), [x1, y1] = g.at(p[Math.min(p.length - 1, 3)]); return Math.atan2(y1 - y0, x1 - x0); };
    const grow = (n, chain) => { let len = chain.reduce((a, i) => a + g.E[i].len, 0); for (;;) { const last = chain[chain.length - 1], h = heading(last, n); let best = -1, turn = 0.9; for (const i of at[n]) if (!done[i] && g.E[i].way === 0) { const d = Math.abs(Math.atan2(Math.sin(heading(i, n) - h + Math.PI), Math.cos(heading(i, n) - h + Math.PI))); if (d < turn) { turn = d; best = i; } } if (best < 0 || len > 1500) return n; done[best] = 1; chain.push(best); len += g.E[best].len; n = g.E[best].a === n ? g.E[best].b : g.E[best].a; } };
    for (const i of g.E.map((_, i) => i).filter(i => g.E[i].dirt).sort((a, b) => g.E[b].len - g.E[a].len)) {
      if (done[i]) continue;
      done[i] = 1;
      const e = g.E[i], fore = [i];
      if (e.way !== 0) { const f = e.way === 1; items.push({ a: f ? e.a : e.b, b: f ? e.b : e.a, len: e.len, worth: e.len * e.dirt - 70, edges: fore, way: 1 }); continue; }
      const b = grow(e.b, fore), back = [i], a = grow(e.a, back), edges = [...back.slice(1).reverse(), ...fore];
      items.push({ a, b, len: edges.reduce((s, k) => s + g.E[k].len, 0), worth: edges.reduce((s, k) => s + g.E[k].len * g.E[k].dirt, 0) - 70, edges, way: 0 });
    }
    return { ...g, N, M, head, next, to, items: items.filter(x => x.worth > 40) };   // each piece costs 70 m of dirt for its trouble, so scraps aren't chased
  }

  /** Cheapest links from a node: cost decides, length is what the ride pays. `price` can make a road dearer (already ridden). */
  function reach(G, from, max, work, price = null, goal = -1) {
    const { cost, len, via, heap, hc } = work;
    cost.fill(Infinity); via.fill(-1); cost[from] = 0; len[from] = 0;
    let n = 0;
    const push = (v, c) => { let i = n++; while (i > 0) { const p = (i - 1) >> 1; if (hc[p] <= c) break; heap[i] = heap[p]; hc[i] = hc[p]; i = p; } heap[i] = v; hc[i] = c; };
    const pop = () => { const v = heap[0], lc = hc[--n], lv = heap[n]; let i = 0; for (;;) { let k = 2 * i + 1; if (k >= n) break; if (k + 1 < n && hc[k + 1] < hc[k]) k++; if (hc[k] >= lc) break; heap[i] = heap[k]; hc[i] = hc[k]; i = k; } heap[i] = lv; hc[i] = lc; return v; };
    push(from, 0);
    while (n) {
      const c = hc[0], v = pop();
      if (c > cost[v]) continue;
      if (v === goal) break;
      for (let k = G.head[v]; k >= 0; k = G.next[k]) {
        const e = G.E[k >> 1], w = G.to[k], c2 = c + e.len * e.cost * (price ? price[k >> 1] : 1) + 12, l2 = len[v] + e.len;
        if (c2 < cost[w] && l2 <= max) { cost[w] = c2; len[w] = l2; via[w] = k; push(w, c2); }
      }
    }
  }
  const bench = G => ({ cost: new Float64Array(G.N), len: new Float64Array(G.N), via: new Int32Array(G.N), heap: new Int32Array(4 * G.M + 8), hc: new Float64Array(4 * G.M + 8) });
  const DEEP = 100;
  const pause = () => new Promise(ok => setTimeout(ok, 0));

  /** Only the roads a ride this long could turn round on. */
  const within = (g, r) => { const near = n => Math.hypot(g.x[n] - g.x[g.start], g.y[n] - g.y[g.start]) <= r; return shrink({ ...g, E: g.E.filter(e => near(e.a) && near(e.b)) }); };
  /** Finds the rides with the most dirt on a network. Working out the links between all the pieces is most of the job and is done
   *  once, for rides up to `most` metres; then `rides(budget, …)` answers for any length up to that.
   *  @param {any} g loopsOnly's network @param {number} most
   *  @returns {Promise<{rides: (budget: number, o?: {n?: number, seed?: number, tries?: number}) => Promise<{len: number, dirt: number, repeat: number, via: any[], line: any[]}[]>}>} */
  async function solver(g, most) {
    let budget = most, rnd = dice(1);
    const G = prepare(within(g, most / 2)), work = bench(G);
    // the pieces that could be in such a ride at all, the longest and nearest first
    reach(G, G.start, budget, work);
    const home = Float64Array.from(work.len, (l, i) => (work.cost[i] < Infinity ? l : Infinity));
    const items = G.items.filter(x => home[x.a] + x.len + home[x.b] <= budget).sort((p, q) => q.len / (1500 + home[q.a] + home[q.b]) - p.len / (1500 + home[p.a] + home[p.b])).slice(0, Math.max(200, Math.min(440, Math.round(5e6 / G.N)))), K = items.length;   // more of them where the network is small
    if (!K) return { rides: async () => [] };
    const ends = [G.start, ...items.flatMap(x => [x.a, x.b])], P = ends.length, L = new Float64Array(P * P);   // link lengths between all their ends
    for (let i = 0; i < P; i++) { reach(G, ends[i], i ? most * 0.3 : most, work);   // no link between two pieces is worth a third of the ride
      for (let j = 0; j < P; j++) L[i * P + j] = work.cost[ends[j]] < Infinity ? work.len[ends[j]] : 1e9; if (i % 24 === 23) await pause(); }
    const inn = s => 1 + 2 * (s >> 1) + (s & 1), outt = s => 1 + 2 * (s >> 1) + 1 - (s & 1);   // a stop is an item and which end it's entered by
    const first = items.map(x => x.worth);
    let worth = first;
    /** Fills a tour as long as anything fits, taking what gives most dirt for the distance it adds. */
    const fill = (tour, len, wild) => {
      const inTour = new Uint8Array(K); for (const s of tour) inTour[s >> 1] = 1;
      for (;;) {
        let pick = null;
        for (let i = 0; i < K; i++) {
          if (inTour[i]) continue;
          for (let d = 0; d < (items[i].way ? 1 : 2); d++) {
            const s = 2 * i + d, a = inn(s), b = outt(s);
            for (let p = 0; p <= tour.length; p++) {
              const u = p ? outt(tour[p - 1]) : 0, v = p < tour.length ? inn(tour[p]) : 0, more = L[u * P + a] + items[i].len + L[b * P + v] - (tour.length ? L[u * P + v] : 0);
              if (len + more > budget) continue;
              const val = worth[i] * (1 + wild * (rnd() - 0.5)) / Math.max(30, more - 0.6 * items[i].len);
              if (!pick || val > pick.val) pick = { val, s, p, more };
            }
          }
        }
        if (!pick) return len;
        tour.splice(pick.p, 0, pick.s); inTour[pick.s >> 1] = 1; len += pick.more;
      }
    };
    const lengthOf = tour => { let l = 0, u = 0; for (const s of tour) { l += L[u * P + inn(s)] + items[s >> 1].len; u = outt(s); } return l + L[u * P]; }, dirtOf = tour => tour.reduce((a, s) => a + worth[s >> 1], 0);
    const piece = new Int32Array(G.M).fill(-1); items.forEach((x, i) => { for (const e of x.edges) piece[e] = i; });
    /** A sweeping loop some way round the compass that leans hard to dirt, as a first tour: the pieces it rides, in order. */
    const sweep = (brg, size) => {
      const x0 = G.x[G.start], y0 = G.y[G.start], r = budget * size / 7, cx = x0 + r * Math.sin(brg), cy = y0 + r * Math.cos(brg), stops = [-1, 0, 1].map(k => { const a = brg + k * Math.PI / 2, x = cx + r * Math.sin(a), y = cy + r * Math.cos(a); let b = G.start, d = Infinity; for (let n = 0; n < G.N; n++) { const q = (G.x[n] - x) ** 2 + (G.y[n] - y) ** 2; if (q < d && home[n] < Infinity) { d = q; b = n; } } return b; });
      const price = Float64Array.from(G.E, e => (e.dirt ? 0.8 : 2.4)), tour = [], rode = new Map(), path = [];
      let u = G.start;
      for (const v of [...stops, G.start]) {
        if (u === v) continue;
        reach(G, u, Infinity, work, price, v);
        if (work.cost[v] === Infinity) return { tour: [], path: [] };
        const ks = []; for (let n = v; n !== u;) { const k = work.via[n]; ks.push(k); n = G.to[k ^ 1]; }
        for (const k of ks.reverse()) { price[k >> 1] = 6; path.push(k); const i = piece[k >> 1]; if (i < 0) continue; if (!rode.has(i)) { rode.set(i, 0); tour.push(2 * i + (items[i].edges.indexOf(k >> 1) > (items[i].edges.length - 1) / 2 ? 1 : 0)); } rode.set(i, rode.get(i) + G.E[k >> 1].len); }
        u = v;
      }
      const t = tour.filter(s => rode.get(s >> 1) > 0.6 * items[s >> 1].len);
      for (let i = 0; i < t.length; i++) { const u = i ? outt(t[i - 1]) : 0, v = i + 1 < t.length ? inn(t[i + 1]) : 0, s = t[i]; if (!items[s >> 1].way && L[u * P + inn(s ^ 1)] + L[outt(s ^ 1) * P + v] < L[u * P + inn(s)] + L[outt(s) * P + v]) t[i] = s ^ 1; else if (items[s >> 1].way) t[i] = s & ~1; }
      while (t.length && lengthOf(t) > budget) t.splice(Math.floor(rnd() * t.length), 1);
      return { tour: t, path };
    };
    /** Untangles: any stretch of stops ridden the other way round when that's shorter. */
    const untangle = tour => { for (let again = true, k = 0; again && k < 6; k++) { again = false; for (let i = 0; i < tour.length; i++) for (let j = i + 1; j < tour.length; j++) { if (tour.slice(i, j + 1).some(s => items[s >> 1].way)) continue; const t = [...tour.slice(0, i), ...tour.slice(i, j + 1).reverse().map(s => s ^ 1), ...tour.slice(j + 1)]; if (lengthOf(t) < lengthOf(tour) - 1) { tour.splice(0, tour.length, ...t); again = true; } } } return tour; };
    /** What a way round adds up to. */
    const tally = (path, stops) => {
      const seen = new Set(); let len = 0, dirt = 0, value = 0, repeat = 0, rough = 0;
      for (const k of path) { const e = G.E[k >> 1]; len += e.len; if (seen.has(k >> 1)) repeat += e.len * (e.dirt ? 0.5 : 1); else {   // the way back down a dead-end dirt road is half forgiven
          seen.add(k >> 1); if (e.dirt) { dirt += e.len; value += e.len * e.dirt; } else rough += e.len * Math.max(0, e.cost - 1.5); } }
      return { len, dirt, repeat, path, score: value - 70 * stops - 200 * path.filter((k, i) => path[i + 1] === (k ^ 1)).length - 1.5 * repeat - 0.35 * rough - 4 * Math.max(0, len - budget * 1.03) };
    };
    /** The tour on the ground: every road it takes, a road already ridden costing four times as much, and what that adds up to. */
    const ride = tour => {
      const price = new Float64Array(G.M).fill(1), path = [], own = new Set(tour.flatMap(s => items[s >> 1].edges));
      for (const i of own) price[i] = 3;   // links leave the pieces still to come for their turn
      const take = k => { path.push(k); price[k >> 1] = 5; };
      let u = G.start;
      const link = v => { if (u === v) return true; reach(G, u, Infinity, work, price, v); if (work.cost[v] === Infinity) return false; const ks = []; for (let n = v; n !== u;) { const k = work.via[n]; ks.push(k); n = G.to[k ^ 1]; } ks.reverse().forEach(take); u = v; return true; };
      for (const s of tour) { const x = items[s >> 1]; if (!link(s & 1 ? x.b : x.a)) return null; const es = s & 1 ? [...x.edges].reverse() : x.edges; for (const i of es) { take(G.E[i].a === u ? 2 * i : 2 * i + 1); u = G.to[path[path.length - 1]]; } }
      if (!link(G.start)) return null;
      return tally(path, tour.length);
    };
    return { rides: async (length, { n = 3, seed = 1, tries = 8 } = {}) => {
    budget = Math.min(most, length); rnd = dice(seed); worth = [...first];
    const found = [];
    for (let k = 0; k < n; k++) {
      let top = null, topTour = [];
      const tours = [], heads = [];
      const spin = rnd() * Math.PI / 4;
      for (let t = 0; t < tries + 16; t++) {   // many starts (from nothing, and from sweeping loops), each improved by taking a bunch of stops out and filling again
        let tour = [];
        if (t >= tries) {   // the sweep itself is in the running too, sized to the distance
          const brg = spin + (t - tries) * Math.PI / 4, size = t - tries < 8 ? 0.95 : 0.7;
          let w = sweep(brg, size), r = tally(w.path, w.tour.length);
          if (r.len > 0 && Math.abs(r.len / budget - 1) > 0.04) { w = sweep(brg, size * budget / r.len); r = tally(w.path, w.tour.length); }
          tour = w.tour;
          if (r.path.length && (!top || r.score > top.score) && k === 0) { top = r; topTour = [...tour]; }
        }
        fill(tour, lengthOf(tour), t && t < tries ? 0.9 : 0); untangle(tour); fill(tour, lengthOf(tour), 0);
        for (let r = 0; r < (t < tries ? 24 : 8) && tour.length; r++) {
          const alt = [...tour], cut = 1 + Math.floor(rnd() * Math.min(alt.length, 2 + alt.length * 0.4)), p = Math.floor(rnd() * (alt.length - cut + 1));
          alt.splice(p, cut); fill(alt, lengthOf(alt), 0.5); untangle(alt);
          if (dirtOf(alt) > dirtOf(tour) + 1 || (dirtOf(alt) > dirtOf(tour) - 1 && lengthOf(alt) < lengthOf(tour))) tour = alt;
          if (r % 5 === 4) await pause();
        }
        if (tour.length) tours.push(tour);
        await pause();
      }
      for (let tour of tours.sort((a, b) => dirtOf(b) - dirtOf(a)).slice(0, 16)) {
        for (let r = ride(tour), drop = 0; r && drop < 7; drop++) {   // on the ground it can come out longer, or double back: let go of the stop that costs most
          if (!top || r.score > top.score) { top = r; topTour = [...tour]; }
          if (!drop) heads.push([r, [...tour]]); else if (r.score > heads[heads.length - 1][0].score) heads[heads.length - 1] = [r, [...tour]];
          if ((r.len <= budget * 1.03 && r.repeat < 0.03 * r.len) || tour.length < 2) break;
          const poor = tour.map((s, i) => { const u = i ? outt(tour[i - 1]) : 0, v = i + 1 < tour.length ? inn(tour[i + 1]) : 0; return { i, v: worth[s >> 1] / Math.max(1, L[u * P + inn(s)] + items[s >> 1].len + L[outt(s) * P + v] - L[u * P + v]) }; }).sort((a, b) => a.v - b.v).slice(0, 4);
          let b = null;
          for (const { i } of poor) { const c = [...tour.slice(0, i), ...tour.slice(i + 1)], q = ride(c); if (q && (!b || q.score > b.q.score)) b = { c, q }; }
          if (!b) break;
          tour = b.c; r = b.q;
          await pause();
        }
      }
      // the last improvements are judged on the ground itself, where links ride dirt too and a road counts once; a slightly worse
      // ride is sometimes taken on the way to a better one, less and less often
      for (const [first, tour0] of heads.sort((x, y) => y[0].score - x[0].score).slice(0, 6)) {
        let now = first, tour = tour0;
        for (let r = 0; r < DEEP && tour.length > 1; r++) {
          const alt = [...tour], cut = 1 + Math.floor(rnd() * Math.min(Math.max(5, alt.length * 0.5), alt.length - 1)), p = Math.floor(rnd() * (alt.length - cut + 1));
          alt.splice(p, cut); fill(alt, lengthOf(alt), 1.7); untangle(alt);
          const q = ride(alt);
          if (q && q.score > now.score + 500 * (1 - r / DEEP) * Math.log(rnd() + 1e-9)) { now = q; tour = alt; }
          if (q && q.score > top.score) { top = q; topTour = alt; }
          if (r % 3 === 2) await pause();
        }
      }
      if (!top || top.dirt < 100) break;
      found.push(top);
      for (const s of topTour) worth[s >> 1] *= 0.3;   // the next one looks elsewhere
    }
    return found.sort((x, y) => y.score - x.score).map(f => ({ score: f.score, len: f.len, dirt: f.dirt, repeat: f.repeat, ...points(G, f.path) }));
    } };
  }

  /** The ride as points to route through: the middle of every dirt road between two junctions, and of the longer links, so the
   *  router has no shortcut to take; and the tip of every dead end. */
  function points(G, path) {
    const line = [], road = [], want = [];   // road[i]: what leads to the i-th point
    const along = (p, d) => { for (let i = 1; i < p.length; i++) { const [x0, y0] = G.at(p[i - 1]), [x1, y1] = G.at(p[i]), l = Math.hypot(x1 - x0, y1 - y0); if (l >= d && l > 0) { const a = G.ll(p[i - 1]), b = G.ll(p[i]), t = d / l; return { lat: a.lat + (b.lat - a.lat) * t, lon: a.lon + (b.lon - a.lon) * t }; } d -= l; } return G.ll(p[p.length - 1]); };
    for (const [i, k] of path.entries()) {
      const e = G.E[k >> 1], p = k & 1 ? [...e.pts].reverse() : e.pts, n = e.dirt || e.pin ? (e.len < 70 ? 0 : Math.ceil(e.len / 900)) : e.len < 350 ? 0 : Math.ceil(e.len / 1500);
      for (const q of p) if (!line.length || line[line.length - 1] !== q) { line.push(q); road.push(e); }
      for (let j = 0; j < n; j++) want.push({ p: along(p, e.len * (j + 0.5) / n), w: e.len / n * (e.pin ? 6 : e.dirt ? 3 : 1) });
      if (path[i + 1] === (k ^ 1)) want.push({ p: G.ll(p[p.length - 1]), w: 1e6 });
    }
    const MAX = 130, bar = want.length > MAX ? want.map(v => v.w).sort((x, y) => y - x)[MAX - 1] : 0;
    return { via: want.filter(v => v.w >= bar).slice(0, MAX).map(v => v.p), line: line.map(G.ll), road: road.map(e => ({ cost: e.cost, dirt: e.dirt })) };
  }

  /** Everything that can be reached from the start, dead ends and all: a climbing ride decides for itself which are worth it. */
  function reachable(g, limit) {
    const N = g.x.length, on = Array.from({ length: N }, () => /** @type {any[]} */ ([])), seen = new Uint8Array(N);
    for (const e of g.E) if (Math.hypot(g.x[e.a], g.y[e.a]) < limit && Math.hypot(g.x[e.b], g.y[e.b]) < limit) { on[e.a].push(e); on[e.b].push(e); }
    let best = null;
    for (const n of Array.from({ length: N }, (_, i) => i).filter(i => on[i].length && Math.hypot(g.x[i], g.y[i]) < 5000).sort((a, b) => Math.hypot(g.x[a], g.y[a]) - Math.hypot(g.x[b], g.y[b]))) {
      if (seen[n]) continue;
      const q = [n], E = new Set(); seen[n] = 1;
      while (q.length) { const m = /** @type {number} */ (q.pop()); for (const e of on[m]) { E.add(e); const o = e.a === m ? e.b : e.a; if (!seen[o]) { seen[o] = 1; q.push(o); } } }
      if (!best || E.size > 20 * best.E.size) best = { start: n, E };   // the nearest road that's part of something
    }
    return best ? shrink({ ...g, E: [...best.E], start: best.start }) : null;
  }
  /** Is this spot on dirt the network knows (within 9 m)? 1 mapped unpaved, 0.7 a trail with no surface mapped, 0 no. */
  function finder(g) {
    const cells = new Map(), cell = 60, k0 = g.at(g.E[0] ? g.E[0].pts[0] : 0), o = g.ll(g.E[0] ? g.E[0].pts[0] : 0), kx = R * Math.cos(rad(o.lat));
    for (const e of g.E) if (e.dirt) for (let i = 1; i < e.pts.length; i++) { const [ax, ay] = g.at(e.pts[i - 1]), [bx, by] = g.at(e.pts[i]); for (let x = Math.floor(Math.min(ax, bx) / cell); x <= Math.floor(Math.max(ax, bx) / cell); x++) for (let y = Math.floor(Math.min(ay, by) / cell); y <= Math.floor(Math.max(ay, by) / cell); y++) { const k = x * 4194304 + y; if (!cells.has(k)) cells.set(k, []); cells.get(k).push([ax, ay, bx, by, e.dirt]); } }
    return p => {
      const x = k0[0] + (p.lon - o.lon) * kx, y = k0[1] + (p.lat - o.lat) * R;
      let best = 0;
      for (let a = -1; a <= 1; a++) for (let b = -1; b <= 1; b++) for (const [ax, ay, bx, by, d] of cells.get(Math.floor((x + a * 9) / cell) * 4194304 + Math.floor((y + b * 9) / cell)) || []) { if (d <= best) continue; const dx = bx - ax, dy = by - ay, t = Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1))); if (Math.hypot(ax + t * dx - x, ay + t * dy - y) < 9) best = d; }
      return best;
    };
  }
  /** Every piece of dirt in the network, for the map: [[{lat, lon}…]…], and how much there is (m). */
  function all(g) { const d = g.E.filter(e => e.dirt); return { lines: d.map(e => e.pts.map(g.ll)), len: d.reduce((a, e) => a + e.len, 0) }; }

  return { tiles, kind, network, loopsOnly, reachable, points, solver, finder, all };
})();
