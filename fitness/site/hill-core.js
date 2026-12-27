"use strict";
// Climb so much, in as few miles as possible: the network dirt-core.js builds from the map's tiles, with the ground's height
// under every road (AWS Terrain Tiles), and a search for the shortest ride whose climbs add up to what was asked.
//
//   sampler()   terrain tiles → the height of any point
//   terrain()   every road's profile, cut at each crest and dip, so a road is a climb one way and a descent the other
//   solver()    the shortest rides with a given climb: which hills, in what order, how many times each
self.HillCore = (() => {
  const DC = /** @type {any} */ (self).DirtCore;
  const STEP = 25;   // a road's profile, m between heights

  /** Terrarium tiles (height = R·256 + G + B/256 − 32768) → the height of a point, between its four pixels; NaN off the map.
   *  @param {{z: number, x: number, y: number, size: number, h: Float32Array}[]} tiles all of one zoom */
  function sampler(tiles) {
    const at = new Map(tiles.map(t => [`${t.x}:${t.y}`, t])), z = tiles.length ? tiles[0].z : 0, S = tiles.length ? tiles[0].size : 256, n = 2 ** z * S;
    const px = (x, y) => { const t = at.get(`${Math.floor(x / S)}:${Math.floor(y / S)}`); return t ? t.h[(y - t.y * S) * S + (x - t.x * S)] : NaN; };
    return p => {
      const x = (p.lon + 180) / 360 * n - 0.5, y = (1 - Math.asinh(Math.tan(p.lat * Math.PI / 180)) / Math.PI) / 2 * n - 0.5, i = Math.floor(x), j = Math.floor(y), u = x - i, v = y - j;
      return (px(i, j) * (1 - u) + px(i + 1, j) * u) * (1 - v) + (px(i, j + 1) * (1 - u) + px(i + 1, j + 1) * u) * v;
    };
  }
  /** The terrain tiles that cover a circle. @returns {number[][]} */
  function tiles(p, reach) {
    const z = reach > 12000 ? 12 : 13, n = 2 ** z, m = 40075016 * Math.cos(p.lat * Math.PI / 180) / n, cx = (p.lon + 180) / 360 * n, cy = (1 - Math.asinh(Math.tan(p.lat * Math.PI / 180)) / Math.PI) / 2 * n, k = (reach + 300) / m, out = [];
    for (let x = Math.floor(cx - k); x <= Math.floor(cx + k); x++) for (let y = Math.floor(cy - k); y <= Math.floor(cy + k); y++) out.push([z, x, y]);
    return out;
  }

  /** The climbing in a line of heights, as ride mode counts it: a rise or a fall counts once it's 3 m. */
  const gainOf = h => { let up = 0, ref = h[0]; for (const x of h) { if (x - ref >= 3) { up += x - ref; ref = x; } else if (x - ref <= -3) ref = x; } return up; };

  /** Heights smoothed over 100 m, as ride mode's profile is. */
  const smooth = h => h.map((_, i) => { const a = Math.max(0, i - 2), b = Math.min(h.length - 1, i + 2); let t = 0; for (let k = a; k <= b; k++) t += h[k]; return t / (b - a + 1); });
  /** Heights under every road, and each road cut at its crests and dips (6 m or more). `weigh(e)` is what a metre of it counts for
   *  (1 a road worth taking; more for a busy one, or the wrong surface). Dead ends that don't climb come off. */
  function terrain(g, ground, weigh) {
    const x = [...g.x], y = [...g.y], E = [];
    for (const e of g.E) {
      const d = [0], h = [], pos = [[0, 0]], over = [];   // along, height, [segment, share of it], under a bridge deck
      let along = 0;
      h.push(ground(g.ll(e.pts[0]))); over.push(false);
      for (let i = 1; i < e.pts.length; i++) {
        const [ax, ay] = g.at(e.pts[i - 1]), [bx, by] = g.at(e.pts[i]), L = Math.hypot(bx - ax, by - ay), deck = g.deck && g.deck(e.pts[i - 1], e.pts[i]), n = Math.max(1, Math.ceil(L / STEP)), a = g.ll(e.pts[i - 1]), b = g.ll(e.pts[i]);
        if (deck) over[over.length - 1] = over[over.length - 1] || (i > 1 && g.deck(e.pts[i - 2], e.pts[i - 1]));
        for (let k = 1; k <= n; k++) { d.push(along + L * k / n); pos.push([i - 1, k / n]); h.push(ground({ lat: a.lat + (b.lat - a.lat) * k / n, lon: a.lon + (b.lon - a.lon) * k / n })); over.push(!!deck && k < n); }
        along += L;
      }
      const good = i => !over[i] && Number.isFinite(h[i]);
      let last = -1;
      for (let i = 0; i < h.length; i++) if (good(i)) { for (let j = last + 1; j < i; j++) h[j] = last < 0 ? h[i] : h[last] + (h[i] - h[last]) * (d[j] - d[last]) / Math.max(1e-6, d[i] - d[last]); last = i; }
      for (let j = last + 1; j < h.length; j++) h[j] = last < 0 ? 0 : h[last];
      // evenly spaced, and smoothed over 100 m as ride mode's profile is
      const n = Math.max(1, Math.round(along / STEP)), raw = new Float64Array(n + 1), s = new Float64Array(n + 1);
      for (let i = 0, k = 0; i <= n; i++) { const t = along * i / n; while (k < d.length - 2 && d[k + 1] < t) k++; raw[i] = h[k] + (h[k + 1] - h[k]) * Math.max(0, Math.min(1, (t - d[k]) / Math.max(1e-6, d[k + 1] - d[k]))); }
      for (let i = 0; i <= n; i++) { const w = Math.min(2, i, n - i); let a = 0; for (let k = i - w; k <= i + w; k++) a += raw[k]; s[i] = a / (2 * w + 1); }
      const cuts = [];
      let lo = 0, hi = 0, way = 0;
      for (let i = 1; i <= n; i++) {
        if (s[i] > s[hi]) hi = i;
        if (s[i] < s[lo]) lo = i;
        if (way >= 0 && s[hi] - s[i] >= 6) { if (hi > 0) cuts.push(hi); way = -1; lo = i; hi = i; } else if (way <= 0 && s[i] - s[lo] >= 6) { if (lo > 0) cuts.push(lo); way = 1; hi = i; lo = i; }
      }
      let from = 0, a = e.a, p0 = [e.pts[0]], seg = 1;
      for (const c of [...cuts, n]) {
        if (c <= from) continue;
        const t = along * c / n, pts = p0.slice();
        let b = e.b, next = [];
        if (c < n) {
          let run = 0; for (let i = 1; i < seg; i++) { const [ax, ay] = g.at(e.pts[i - 1]), [bx, by] = g.at(e.pts[i]); run += Math.hypot(bx - ax, by - ay); }
          for (; seg < e.pts.length; seg++) { const [ax, ay] = g.at(e.pts[seg - 1]), [bx, by] = g.at(e.pts[seg]), L = Math.hypot(bx - ax, by - ay); if (run + L >= t) { const f = L ? (t - run) / L : 0, id = g.add(ax + (bx - ax) * f, ay + (by - ay) * f); pts.push(id); next = [id]; b = x.length; x.push(ax + (bx - ax) * f); y.push(ay + (by - ay) * f); break; } run += L; pts.push(e.pts[seg]); }
        } else for (; seg < e.pts.length; seg++) pts.push(e.pts[seg]);
        const prof = s.slice(from, c + 1), bare = Array.from(raw.slice(from, c + 1)), len = along * (c - from) / n;
        E.push({ ...e, a, b, pts, len, prof, bare, up: gainOf(prof), down: gainOf([...prof].reverse()), eff: len * weigh(e), pin: false });
        a = b; p0 = next; from = c;
      }
    }
    // dead ends that don't climb 8 m are never worth the way back
    const N = x.length, on = Array.from({ length: N }, () => new Set()), out = new Set(), q = [];
    for (const e of E) if (e.a !== e.b) { on[e.a].add(e); on[e.b].add(e); }
    const flat = e => Math.max(e.up, e.down) < 8;
    for (let n = 0; n < N; n++) if (on[n].size === 1 && n !== g.start) q.push(n);
    while (q.length) { const n = /** @type {number} */ (q.pop()); if (on[n].size !== 1) continue; const [e] = on[n]; if (!flat(e)) continue; const m = e.a === n ? e.b : e.a; out.add(e); on[n].clear(); on[m].delete(e); if (on[m].size === 1 && m !== g.start) q.push(m); }
    return { ...g, x: Float64Array.from(x), y: Float64Array.from(y), E: E.filter(e => !out.has(e)) };
  }

  /** The hills: roads that go up, joined where one runs on into the next, each to be ridden upwards. `lap` is the part of it that
   *  climbs most for its length, there and back: what to repeat. */
  function hills(g) {
    const N = g.x.length, below = Array.from({ length: N }, () => /** @type {number[]} */ ([])), above = Array.from({ length: N }, () => /** @type {number[]} */ ([])), used = new Set(), out = [];
    const rises = k => { const e = g.E[k >> 1]; return (k & 1 ? e.down : e.up) >= 3 && (k & 1 ? e.down : e.up) / e.len >= 0.015 && e.way !== (k & 1 ? 1 : -1); };   // k: a road and its direction
    const from = k => (k & 1 ? g.E[k >> 1].b : g.E[k >> 1].a), to = k => (k & 1 ? g.E[k >> 1].a : g.E[k >> 1].b), up = k => (k & 1 ? g.E[k >> 1].down : g.E[k >> 1].up);
    const all = []; g.E.forEach((_, i) => { for (const k of [2 * i, 2 * i + 1]) if (rises(k)) { all.push(k); above[from(k)].push(k); below[to(k)].push(k); } });
    const dir = (k, end) => { const e = g.E[k >> 1], p = k & 1 ? [...e.pts].reverse() : e.pts, [a, b] = end ? [p[Math.max(0, p.length - 3)], p[p.length - 1]] : [p[0], p[Math.min(p.length - 1, 2)]], [x0, y0] = g.at(a), [x1, y1] = g.at(b); return Math.atan2(y1 - y0, x1 - x0); };
    const bend = (a, b) => Math.abs(Math.atan2(Math.sin(a - b), Math.cos(a - b)));
    for (const k of all.sort((a, b) => up(b) - up(a))) {
      if (used.has(k >> 1)) continue;
      const chain = [k]; used.add(k >> 1);
      for (const [list, end] of [[above, true], [below, false]]) for (let len = 0; len < 3000;) {
        const tip = end ? chain[chain.length - 1] : chain[0], n = end ? to(tip) : from(tip);
        const c = list[n].filter(j => !used.has(j >> 1) && bend(dir(end ? tip : j, true), dir(end ? j : tip, false)) < 1.4).sort((a, b) => up(b) / g.E[b >> 1].len - up(a) / g.E[a >> 1].len)[0];
        if (c === undefined) break;
        used.add(c >> 1); len += g.E[c >> 1].len; if (end) chain.push(c); else chain.unshift(c);
      }
      const len = chain.reduce((a, j) => a + g.E[j >> 1].len, 0), rise = chain.reduce((a, j) => a + up(j), 0);
      if (rise < 7) continue;
      // the best part to repeat: 250 m or more, on roads quiet enough to turn round on
      const h = [], w = [];
      for (const j of chain) { const e = g.E[j >> 1], p = j & 1 ? [...e.prof].reverse() : [...e.prof], st = e.len / Math.max(1, e.prof.length - 1), ok = e.way === 0 && e.eff / e.len < 2; for (let i = h.length ? 1 : 0; i < p.length; i++) { h.push(p[i]); w.push({ st: i ? st : 0, ok, wt: e.eff / e.len }); } }
      let lap = null;
      for (let i = 0; i < h.length; i++) { let l = 0, eff = 0; for (let j = i + 1; j < h.length; j++) { if (!w[j].ok) break; l += w[j].st; eff += w[j].st * w[j].wt; const a = h[j] - h[i]; if (l >= 250 && a >= 6) { const up = a * (1 - 50 / l), v = up / (2 * eff + 80);   // smoothing takes the point off a turn-round
          if (!lap || v > lap.v) lap = { v, i, j, len: l, eff: 2 * eff + 80, up }; } if (l > 3000) break; } }
      const spot = m => { let d = w.slice(1, m + 1).reduce((a, q) => a + q.st, 0); for (const j of chain) { const e = g.E[j >> 1]; if (d <= e.len + 1e-6 || j === chain[chain.length - 1]) { const p = j & 1 ? [...e.pts].reverse() : e.pts; for (let i = 1; i < p.length; i++) { const [ax, ay] = g.at(p[i - 1]), [bx, by] = g.at(p[i]), L = Math.hypot(bx - ax, by - ay); if (d <= L || i === p.length - 1) { const f = L ? Math.min(1, d / L) : 0, a = g.ll(p[i - 1]), b = g.ll(p[i]); return { lat: a.lat + (b.lat - a.lat) * f, lon: a.lon + (b.lon - a.lon) * f }; } d -= L; } } d -= e.len; } return null; };
      out.push({ a: from(chain[0]), b: to(chain[chain.length - 1]), len, up: rise, eff: chain.reduce((a, j) => a + g.E[j >> 1].eff, 0), path: chain, lap: lap && { up: lap.up, len: lap.len, eff: lap.eff, a: spot(lap.i), b: spot(lap.j) } });
    }
    return out;
  }

  const CREDIT = 25;   // metres of road a link may add for each metre it climbs: it's climbing that needn't be found elsewhere
  /** @param {any} g terrain()'s network @returns {Promise<{rides: (target: number, o?: {laps?: boolean, n?: number, seed?: number, most?: number}) => Promise<any[]>, hills: number}>} */
  async function solver(g, limit) {
    const N = g.x.length, M = g.E.length, head = new Int32Array(N).fill(-1), next = new Int32Array(2 * M), to = new Int32Array(2 * M), ups = new Float64Array(2 * M);
    g.E.forEach((e, i) => { for (const [k, a, b, bad, up] of [[2 * i, e.a, e.b, -1, e.up], [2 * i + 1, e.b, e.a, 1, e.down]]) { to[k] = b; ups[k] = up; if (e.way !== bad) { next[k] = head[a]; head[a] = k; } } });
    const cost = new Float64Array(N), eff = new Float64Array(N), rise = new Float64Array(N), via = new Int32Array(N), heap = new Int32Array(4 * M + 8), hc = new Float64Array(4 * M + 8), pause = () => new Promise(ok => setTimeout(ok, 0));
    const reach = (from, max, price = null, goal = -1) => {
      cost.fill(Infinity); via.fill(-1); cost[from] = eff[from] = rise[from] = 0;
      let n = 0;
      const push = (v, c) => { let i = n++; while (i > 0) { const p = (i - 1) >> 1; if (hc[p] <= c) break; heap[i] = heap[p]; hc[i] = hc[p]; i = p; } heap[i] = v; hc[i] = c; };
      const pop = () => { const v = heap[0], lc = hc[--n], lv = heap[n]; let i = 0; for (;;) { let k = 2 * i + 1; if (k >= n) break; if (k + 1 < n && hc[k + 1] < hc[k]) k++; if (hc[k] >= lc) break; heap[i] = heap[k]; hc[i] = hc[k]; i = k; } heap[i] = lv; hc[i] = lc; return v; };
      push(from, 0);
      while (n) {
        const c = hc[0], v = pop();
        if (c > cost[v]) continue;
        if (v === goal) break;
        for (let k = head[v]; k >= 0; k = next[k]) {
          const e = g.E[k >> 1], w = to[k], used = price ? price[k >> 1] : 1, c2 = c + (used > 1 ? e.eff * used : Math.max(0.35 * e.eff, e.eff - CREDIT * ups[k])) + 6;
          if (c2 < cost[w] && eff[v] + e.eff <= max) { cost[w] = c2; eff[w] = eff[v] + e.eff; rise[w] = rise[v] + ups[k]; via[w] = k; push(w, c2); }
        }
      }
    };
    reach(g.start, limit);
    const far = Float64Array.from(eff, (l, i) => (cost[i] < Infinity ? l : Infinity)), worth = q => Math.max(q.up / (q.eff + far[q.a] + far[q.b]), 0.35 * q.up / (q.eff + 300) * Math.min(1, 6000 / (far[q.a] + 1)));
    const H = hills(g).filter(q => far[q.a] < limit / 2 && far[q.b] < limit / 2).sort((p, q) => worth(q) - worth(p)).slice(0, Math.max(180, Math.min(320, Math.round(4e6 / N)))), K = H.length;
    if (!K) return { hills: 0, rides: async () => [] };
    const ends = [g.start, ...H.flatMap(q => [q.a, q.b])], P = ends.length, L = new Float64Array(P * P), U = new Float64Array(P * P);
    for (let i = 0; i < P; i++) { reach(ends[i], i ? Math.min(limit * 0.6, 16000) : limit); for (let j = 0; j < P; j++) { const ok = cost[ends[j]] < Infinity; L[i * P + j] = ok ? eff[ends[j]] : 1e9; U[i * P + j] = ok ? rise[ends[j]] : 0; } if (i % 16 === 15) await pause(); }
    const inn = i => 1 + 2 * i, outt = i => 2 + 2 * i;

    /** Everything a list of hills adds up to: [{i, n}], n the extra laps. */
    const sum = tour => { let l = 0, u = 0, at = 0; for (const { i, n } of tour) { l += L[at * P + inn(i)] + H[i].eff + (n ? n * H[i].lap.eff : 0); u += U[at * P + inn(i)] + H[i].up + (n ? n * H[i].lap.up : 0); at = outt(i); } return { l: l + L[at * P], u: u + U[at * P] }; };
    /** The tour on the ground: links avoid roads already ridden; its climb is read off its whole profile. */
    const ride = tour => {
      const price = new Float64Array(M).fill(1), path = [];
      for (const { i } of tour) for (const k of H[i].path) price[k >> 1] = 2.5;
      let u = g.start;
      const take = k => { path.push(k); price[k >> 1] = 4; u = to[k]; };
      const link = v => { if (u === v) return true; reach(u, Infinity, price, v); if (cost[v] === Infinity) return false; const ks = []; for (let n = v; n !== u;) { const k = via[n]; ks.push(k); n = to[k ^ 1]; } ks.reverse().forEach(take); return true; };
      for (const { i } of tour) { if (!link(H[i].a)) return null; H[i].path.forEach(take); }
      if (!link(g.start)) return null;
      const seen = new Set(), h = [];
      let len = 0, l = 0, repeat = 0;
      for (const k of path) { const e = g.E[k >> 1], p = k & 1 ? [...e.bare].reverse() : e.bare; for (let i = h.length ? 1 : 0; i < p.length; i++) h.push(p[i]); len += e.len; l += e.eff; if (seen.has(k >> 1)) repeat += e.len; else seen.add(k >> 1); }
      let up = gainOf(smooth(h));
      for (const { i, n } of tour) if (n) { up += n * H[i].lap.up; len += 2 * n * H[i].lap.len; l += n * H[i].lap.eff; }
      return { path, len, up, repeat, l: l + (again ? 0.6 : 2) * repeat, tour };
    };
    let again = true;
    return { hills: K, rides: async (target, { laps = true, n = 2, seed = 1, most: cap = 60 } = {}) => {   // cap: the most extra times up one hill
      let s = seed;
      again = laps;
      const rnd = () => { s = (s + 0x6D2B79F5) | 0; let t = Math.imul(s ^ (s >>> 15), 1 | s); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
      const shy = new Float64Array(K).fill(1), found = [];   // hills an earlier ride used cost more in the next
      /** Adds hills (or laps of one) until the climb is there, taking what climbs most for the road it adds. No hill
       *  more than `cap` extra times, unless nothing else will do. */
      const fill = (tour, want, wild) => {
        let most = cap;
        const on = new Uint8Array(K); for (const { i } of tour) on[i] = 1;
        let u = sum(tour).u;
        while (u < want) {
          let pick = null;
          const left = want - u;
          for (let i = 0; i < K; i++) {
            if (on[i]) continue;
            for (let p = 0; p <= tour.length; p++) {
              const a = p ? outt(tour[p - 1].i) : 0, b = p < tour.length ? inn(tour[p].i) : 0, dl = (L[a * P + inn(i)] + H[i].eff + L[outt(i) * P + b] - (tour.length ? L[a * P + b] : 0)) * shy[i], du = U[a * P + inn(i)] + H[i].up + U[outt(i) * P + b] - (tour.length ? U[a * P + b] : 0);
              if (du < 1 || dl > 1e8) continue;
              // a hill nearby is worth more than its first climb: it can be climbed again
              const lap = laps && H[i].lap ? H[i].lap : null, k = lap ? Math.min(most, Math.max(0, Math.ceil((left - du) / lap.up))) : 0, one = Math.min(du, left) / Math.max(20, dl), many = k ? Math.min(left, du + k * lap.up) / Math.max(20, dl + k * lap.eff * shy[i]) : 0, v = Math.max(one, many) * (1 + wild * (rnd() - 0.5));
              if (!pick || v > pick.v) pick = { v, i, p };
            }
          }
          if (laps) for (const t of tour) { const q = H[t.i].lap; if (q && t.n < most) { const v = Math.min(q.up, left) / (q.eff * shy[t.i]) * (1 + wild * (rnd() - 0.5)); if (!pick || v > pick.v) pick = { v, t }; } }
          if (!pick) { if (laps && most < 60) { most += 6; continue; } return false; }
          if (pick.t) pick.t.n++; else { tour.splice(pick.p, 0, { i: pick.i, n: 0 }); on[pick.i] = 1; }
          const q = sum(tour); u = q.u;
          if (tour.length > 60 || q.l > 4e5) return false;
        }
        // whatever turned out not to be needed goes
        for (let again = true; again;) { again = false; for (let k = 0; k < tour.length; k++) { const t = tour[k]; if (t.n) { t.n--; const q = sum(tour); if (q.u >= want) { again = true; continue; } t.n++; } else if (tour.length > 1) { const c = [...tour.slice(0, k), ...tour.slice(k + 1)], q = sum(c); if (q.u >= want && q.l < sum(tour).l) { tour.splice(k--, 1); again = true; } } } }
        return true;
      };
      const copy = t => t.map(q => ({ ...q })), size = t => t.reduce((a, { i, n }) => a + (shy[i] - 1) * (H[i].eff + n * (H[i].lap ? H[i].lap.eff : 0)), sum(t).l);
      for (let k = 0; k < n; k++) {
        let want = target, top = null;
        for (let fit = 0; fit < 4; fit++) {   // hills counted one by one come out a little different on the road: aim off until it fits
          const tours = [];
          for (let t = 0; t < 12; t++) {
            let tour = [];
            if (!fill(tour, want, t ? 0.8 : 0)) continue;
            let best = copy(tour);
            for (let r = 0; r < 160; r++) {
              const alt = copy(tour), p = Math.floor(rnd() * alt.length), q = rnd();
              if (q < 0.3 && alt[p].n) alt[p].n = Math.floor(rnd() * alt[p].n); else if (q < 0.45 && alt.length > 1) { const [m] = alt.splice(p, 1); alt.splice(Math.floor(rnd() * (alt.length + 1)), 0, m); } else alt.splice(p, 1 + Math.floor(rnd() * Math.min(4, alt.length * 0.6)));
              if (!fill(alt, want, 0.9)) continue;
              if (size(alt) < size(tour) - 250 * (1 - r / 160) * Math.log(rnd() + 1e-9)) tour = alt;
              if (size(tour) < size(best)) best = copy(tour);
            }
            tours.push(best);
            await pause();
          }
          if (!tours.length) break;
          let got = null;
          for (const t of tours.sort((a, b) => size(a) - size(b)).slice(0, 6)) { const r = ride(t); if (!r) continue; r.v = r.l + t.reduce((a, { i }) => a + (shy[i] - 1) * H[i].eff, 0) + Math.max(0, target - r.up) * 120; if (!got || r.v < got.v) got = r; await pause(); }
          if (!got) break;
          if (!top || got.v < top.v) top = got;
          if (Math.abs(got.up / target - 1) < 0.02) break;
          want *= Math.max(0.7, Math.min(1.5, target / got.up));
        }
        if (!top || top.up < target * 0.9) break;
        found.push(top);
        for (const { i } of top.tour) shy[i] = 1.6;
      }
      return found.sort((a, b) => a.l - b.l).map(f => {
        for (const e of g.E) e.pin = false;
        for (const k of f.path) g.E[k >> 1].pin = true;   // every road of it: a router's shortcut would go round the hill
        return { len: f.len, up: f.up, repeat: f.repeat, laps: f.tour.filter(t => t.n).map(t => ({ n: t.n, ...H[t.i].lap })), ...DC.points(g, f.path) };
      });
    } };
  }
  return { sampler, tiles, terrain, hills, solver, gainOf };
})();
