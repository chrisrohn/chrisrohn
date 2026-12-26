"use strict";
// Shared by the dashboard (shell.js) and ride mode (ride.js), inlined first in each page's <head>:
//   theme  the one light / dark rule: battery saver's black, else the choice made here, else ("auto") the phone's;
//          applied at once, before anything paints, so a dark page never flashes white
//   venue  the Trainer / Outside switch: one choice for both pages, kept on this phone and sent to the sync (fitness/venue.py)
//   ask    the themed confirm sheet (#ask in each page), resolved true for its yes button
//   config what ride mode and the route planner know about you: from a link, the build, or this phone's copy
//   db     the routes, rides and tracks kept on this phone (ride mode and the route planner)
self.FitnessUI = (() => {
  const deviceDark = matchMedia("(prefers-color-scheme: dark)");
  /** The stored choice: "light", "dark" or "auto" (dark when nothing's chosen yet). */
  const pref = () => { try { return localStorage.getItem("fitness-theme") || "dark"; } catch { return "dark"; } };
  /** The theme to show now. @param {boolean} [saver] battery saver on: always black */
  const theme = (saver = false) => { if (saver) return "dark"; const t = pref(); return t === "auto" ? (deviceDark.matches ? "dark" : "light") : t; };
  /** @param {boolean} [saver] */
  const apply = (saver = false) => { document.documentElement.dataset.theme = theme(saver); };
  apply();
  /** @param {string} title @param {string} text @param {string} yes @param {{danger?: boolean}} [opt] @returns {Promise<boolean>} */
  function ask(title, text, yes, { danger = false } = {}) {
    const $ = id => /** @type {HTMLElement} */ (document.getElementById(id));
    const d = /** @type {HTMLDialogElement | null} */ (document.getElementById("ask"));
    if (!d || typeof d.showModal !== "function") return Promise.resolve(confirm(`${title} ${text}`.trim()));
    $("ask-h").textContent = title; $("ask-p").textContent = text; $("ask-p").hidden = !text;
    const y = $("ask-yes"); y.textContent = yes; y.classList.toggle("danger", danger); y.classList.toggle("primary", !danger);
    d.returnValue = "";
    return new Promise(res => { d.addEventListener("close", () => res(d.returnValue === "yes"), { once: true }); d.showModal(); $("ask-no").focus(); });
  }
  // Trainer or outside. The calendar decides (trainer from December to February) until you say otherwise, for a day or for
  // the rest of the season. Each planned ride carries its other version (day.other), so a switch shows at once, offline too;
  // the sync then builds the whole plan around it. The newest choice wins between this phone and the sync's.
  const VENUE_KEY = "fitness-venue";
  const okDay = /^\d{4}-\d\d-\d\d$/;
  const venueOf = o => {
    const v = o && typeof o === "object" ? o : {}, days = v.days && typeof v.days === "object" ? v.days : {};
    return { mode: v.mode === "in" || v.mode === "out" ? v.mode : "auto", since: okDay.test(String(v.since || "")) ? String(v.since) : null, at: Number.isFinite(+v.at) ? +v.at : 0, cal: v.cal === "in" || v.cal === "out" ? v.cal : null,
      days: Object.fromEntries(Object.entries(days).filter(([d, w]) => okDay.test(d) && (w === "in" || w === "out"))) };
  };
  const venue = {
    /** @param {any} [server] the sync's copy, in the dashboard's data @param {any} [today] today's planned day: a season's choice
     *  ends with the season it was made in */
    read(server, today) {
      let mine = null;
      try { mine = JSON.parse(localStorage.getItem(VENUE_KEY) || "null"); } catch { /* none */ }
      const a = venueOf(mine), b = venueOf(server);
      const v = mine && a.at >= b.at ? a : b;
      if (v.cal && today && today.trainer_season != null && (today.trainer_season ? "in" : "out") !== v.cal) { v.mode = "auto"; v.since = v.cal = null; }
      return v;
    },
    /** Where a day is ridden: its own choice, the season's (while the season it was made in lasts), else the calendar. */
    where(day, v) {
      const cal = (day.trainer_season ?? day.indoor) ? "in" : "out";
      if (v.days[day.date]) return v.days[day.date];
      return v.mode !== "auto" && v.since && day.date >= v.since && (!v.cal || v.cal === cal) && (new Date(`${day.date}T12:00`).getTime() - new Date(`${v.since}T12:00`).getTime()) / 864e5 < 120 ? v.mode : cal;
    },
    /** The day as it's ridden: itself, or its other version with this one kept to switch back to. */
    apply(day, v) {
      const o = day && day.other;
      if (!o || (this.where(day, v) === "in") === !!day.indoor) return day;
      const { indoor, title, session, minutes, steps, alt } = day;
      return { ...day, indoor: !!o.indoor, title: o.title, session: o.session, minutes: o.minutes, steps: o.steps, alt: o.alt, other: { indoor, title, session, minutes, steps, alt }, switched: true };
    },
    /** Save a change ({day, where} or {mode}) made on `today` (its planned day says which season it is); days gone by are let go. */
    set(change, today, server, planned) {
      const v = this.read(server, planned);
      if (change.day) v.days[change.day] = change.where; else { v.mode = change.mode; v.since = change.mode === "auto" ? null : today; v.cal = v.since && planned ? (planned.trainer_season ? "in" : "out") : null; v.days = {}; }
      v.days = Object.fromEntries(Object.entries(v.days).filter(([d]) => d >= today));
      v.at = Date.now();
      try { localStorage.setItem(VENUE_KEY, JSON.stringify(v)); } catch { /* private mode: it holds until a reload */ }
      return v;
    },
    code: v => "venue:" + btoa(JSON.stringify(v)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""),
  };
  // A link from the dashboard (#z= deflate-raw, or #c= plain; base64url JSON) > inlined by the build > the last one saved on
  // this phone. A fragment never reaches the server, and it's treated as untrusted text.
  /** @param {string} inlined the id of the page's JSON script */
  async function config(inlined) {
    const bytes = s => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));
    const inflate = s => new Response(new Blob([bytes(s)]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).text();
    const frag = new URLSearchParams(location.hash.slice(1)), z = frag.get("z"), c = frag.get("c");
    let cfg = null;
    if (z != null || c != null) {
      try {
        cfg = JSON.parse(z != null ? await inflate(z) : new TextDecoder().decode(bytes(c || "")));
        if (!cfg || typeof cfg !== "object" || !Array.isArray(cfg.days)) throw new Error("not a ride plan");
        try { localStorage.setItem("fitness-ride-config", JSON.stringify(cfg)); } catch { /* private mode */ }
      } catch { cfg = null; }
      history.replaceState(null, "", location.pathname + location.search);
    }
    if (!cfg) { try { const t = (document.getElementById(inlined)?.textContent || "").trim(); if (t.startsWith("{")) cfg = JSON.parse(t); } catch { cfg = null; } }
    if (!cfg) { try { cfg = JSON.parse(localStorage.getItem("fitness-ride-config") || "null"); } catch { cfg = null; } }
    return cfg;
  }
  const db = (() => {
    let opening = null;
    const open = () => opening || (opening = new Promise((res, rej) => {
      const r = indexedDB.open("fitness-ride", 1);
      r.onupgradeneeded = () => { const d = r.result; d.createObjectStore("routes", { keyPath: "id" }); d.createObjectStore("rides", { keyPath: "id" }); d.createObjectStore("tracks", { keyPath: "id" }); d.createObjectStore("chunks"); };
      r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
    }));
    const run = async (store, mode, fn) => {
      const d = await open();
      return new Promise((res, rej) => { const t = d.transaction(store, mode), q = fn(t.objectStore(store)); t.oncomplete = () => res(q && "result" in q ? q.result : undefined); t.onerror = t.onabort = () => rej(t.error); });
    };
    return {
      put: (s, v, k) => run(s, "readwrite", o => (k === undefined ? o.put(v) : o.put(v, k))), get: (s, k) => run(s, "readonly", o => o.get(k)),
      all: s => run(s, "readonly", o => o.getAll()), del: (s, k) => run(s, "readwrite", o => o.delete(k)),
      range: (s, from, to) => run(s, "readonly", o => o.getAll(IDBKeyRange.bound(from, to))), delRange: (s, from, to) => run(s, "readwrite", o => o.delete(IDBKeyRange.bound(from, to))),
    };
  })();
  return { deviceDark, pref, theme, apply, ask, venue, config, db };
})();
