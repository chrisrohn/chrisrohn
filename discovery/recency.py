"""The day's shares by official release date, and its order: the newest release at the top.

The curator's rule (2027-01-02), in config.yaml under `recency`: of the whole feed, at least 25% came out in the last
two weeks, 50% in the last three months (those two weeks included) and 65% in the last year. The rest is relevant music
from any time, most of it from the last three years. The dates are official release dates (release_dates.py), never the
day a blog, a station or a playlist had the song.

How a day is made:
  * Every candidate goes to the shelf its date puts it on. One that claims to be recent must have had that date checked;
    one nobody can date is not in the day at all: it waits until somebody can (`is_settled`).
  * Inside a shelf relevance decides, as before: for acts the station plays, the keep model's chance against the day's
    bar (`quality`, lower for new releases); acts new to the station must fit its sound and hold their share
    (`newcomers`). What is under the bar is a reserve, used only when a shelf would leave the day too short.
  * The shares are kept by sizing the day, not by stretching a date: with 60 relevant songs from the last two weeks the
    day is 240 cards. Only under `min_cards` do the reserves come in, and only under `floor_cards` do the shares give
    way, and the site then says so.
  * The list is ordered by release date. `rank` says how relevant each card is with the shares kept in every prefix, so
    the site's shortlist of the first 60 has the same make-up as the day."""
from __future__ import annotations

import hashlib
import math
from datetime import date

from . import newcomers
from .models import Item
from .release_dates import is_settled, start_of
from .util import log

DEFAULTS = {"enabled": True, "shares": [{"id": "2w", "days": 14, "share": 0.25}, {"id": "3m", "days": 92, "share": 0.5}, {"id": "1y", "days": 365, "share": 0.65}],
            "priority_years": 3, "priority_share": 0.75, "min_cards": 120, "floor_cards": 40}
QUALITY = {"enabled": True, "floor": 0.6, "new_floor": 0.4, "new_days": 92, "long_shots": 0.05}
OLDER = "older"


def settings(cfg: dict) -> dict:
    c = cfg.get("recency")
    out = {**DEFAULTS, **(c if isinstance(c, dict) else {})}
    out["shares"] = sorted(out["shares"], key=lambda s: int(s["days"]))
    return out


def shelf_of(it: Item, c: dict, today: date) -> str:
    """Which share a dated item counts toward: the shortest window its whole possible date lies in."""
    age = (today - start_of(it)).days
    return next((s["id"] for s in c["shares"] if age <= int(s["days"])), OLDER)


def size_of(supply: list[int], shares: list[float], cap: int) -> int:
    """The longest day these supplies (newest shelf first) can make with every cumulative share kept."""
    n, have = min(cap, sum(supply)), 0
    for s, share in zip(supply, shares, strict=False):
        have += s
        n = min(n, math.floor(have / share + 1e-9) if share else n)
    return n


def quotas(n: int, supply: list[int], shares: list[float]) -> list[int]:
    """How many cards of a day of `n` each shelf gives: its own share, and what an older shelf lacks goes to the newest
    one with more to give, so a shortage never makes the day older."""
    marks = [min(n, math.ceil(n * s - 1e-9)) for s in shares] + [n]
    want = [m - (marks[i - 1] if i else 0) for i, m in enumerate(marks)]
    take = [min(w, s) for w, s in zip(want, supply, strict=True)]
    left = n - sum(take)
    for i, s in enumerate(supply):
        more = min(left, s - take[i])
        take[i] += more
        left -= more
    return take


def _gate(items: list[Item], cfg: dict, profile: dict, c: dict, today: date) -> tuple[list[Item], list[Item], dict]:
    """(what is relevant enough for the day, the reserve under the bar, what the bar did). Newcomers that do not fit the
    station's sound are in neither."""
    q = {**QUALITY, **((cfg.get("quality") or {}) if isinstance(cfg.get("quality"), dict) else {})}
    model, hist, ncfg = profile.get("model"), profile.get("history"), cfg.get("newcomers") or {}
    bar = new_bar = 0.0
    if model and q.get("enabled", True):
        bar = round(float(q["floor"]) * model.base, 4)
        new_bar = min(bar, round(float(q["new_floor"]) * model.base, 4))
    # a source whose word alone has meant little (`recency.weak_sources`): what only it vouches for is reserve
    unproven = set(c.get("weak_sources") or ())
    weak = lambda i: bool(unproven and i.sources) and {s.split(":")[0] for s in i.sources} <= unproven   # noqa: E731
    ok: list[Item] = []
    reserve: list[Item] = []
    fitting = unfitting = just_out = 0
    for it in items:
        it.newcomer = ncfg.get("enabled", True) and newcomers.is_newcomer(it, hist)
        if it.newcomer:
            why = newcomers.fit_evidence(it, profile, ncfg)
            if not why:
                unfitting += 1
                continue
            fitting += 1
            alone = why.startswith("your genres") and not ncfg.get("tags_alone", False)
            if "new to the station" not in it.reasons:
                it.reasons.insert(0, "new to the station")
            if why not in it.reasons and not any(r.startswith("like ") for r in it.reasons):
                it.reasons.append(why)
            (reserve if alone or weak(it) else ok).append(it)
            continue
        p = it.keep_p or 0.0
        recent = (today - start_of(it)).days <= int(q["new_days"])
        just_out += recent and new_bar <= p < bar
        (ok if p >= (new_bar if recent else bar) and not weak(it) else reserve).append(it)
    stats = {"enabled": bool(bar), "bar": bar, "keep_rate": model.base if model else None, "over_bar": sum(1 for i in ok if not i.newcomer), "just_out": just_out,
             "fitting": fitting, "unfitting": unfitting, "long_shot_share": float(q["long_shots"]) if bar else 0.0}
    return ok, reserve, stats


def _one_more(held: list[Item]) -> list[Item]:
    """The best waiting song of each act: one act with a flood of new releases must not become the day's newest share."""
    seen: set[str] = set()
    out = []
    for it in sorted(held, key=lambda i: (-i.score, i.key)):
        if it.artist_norm not in seen:
            seen.add(it.artist_norm)
            out.append(it)
    return out


def _choose(pool: list[Item], n: int, share_new: float) -> list[Item]:
    """The `n` most relevant of a shelf, acts new to the station holding their share of it while both kinds last."""
    est = [i for i in pool if not i.newcomer]
    new = [i for i in pool if i.newcomer]
    n_new = min(len(new), max(round(n * share_new), n - len(est)))
    return est[: n - n_new] + new[:n_new]


def _rank(chosen: list[list[Item]]) -> None:
    """`rank` 1…n: each shelf in its own order of relevance, dealt so that every prefix holds the day's shares."""
    total = sum(len(s) for s in chosen)
    dealt = [0] * len(chosen)
    for k in range(1, total + 1):
        i = max((i for i in range(len(chosen)) if dealt[i] < len(chosen[i])), key=lambda i: (len(chosen[i]) * k / total - dealt[i], -i))
        chosen[i][dealt[i]].rank = k
        dealt[i] += 1


def order(items: list[Item]) -> list[Item]:
    """Newest official release first; within a day, the more relevant card."""
    return sorted(items, key=lambda i: (-(start_of(i) or date.min).toordinal(), i.rank or 0, -i.score, i.artist_norm))


def compose(items: list[Item], held: list[Item], cfg: dict, profile: dict, max_items: int, today: date | None = None) -> tuple[list[Item], dict, dict]:
    """(the day in order, what the site says about its shares, what it says about the bar). `held` are the songs whose
    act has had its turn (rotation.py): a last reserve, for the recent shelves only."""
    today = today or date.today()
    c = settings(cfg)
    ids = [s["id"] for s in c["shares"]] + [OLDER]
    shares = [float(s["share"]) for s in c["shares"]] if c["enabled"] else [0.0] * len(c["shares"])
    year = max((int(s["days"]) for s in c["shares"]), default=365)
    placed = [i for i in items if is_settled(i, today, year)]
    waiting = len(items) - len(placed)
    ok, reserve, q = _gate(placed, cfg, profile, c, today)
    extra = _one_more([i for i in held if is_settled(i, today, year) and shelf_of(i, c, today) != OLDER])
    relevance = lambda i: (-i.score, i.artist_norm, i.key)   # noqa: E731
    good: dict[str, list[Item]] = {t: [] for t in ids}
    spare: dict[str, list[Item]] = {t: [] for t in ids}
    for it in sorted(ok, key=relevance):
        good[shelf_of(it, c, today)].append(it)
    for part in (sorted(reserve, key=relevance), sorted(_gate(extra, cfg, profile, c, today)[0], key=relevance)):
        for it in part:
            spare[shelf_of(it, c, today)].append(it)
    # the remainder is any year's, the last few first
    since = today.year - int(c["priority_years"])
    near = [i for i in good[OLDER] if (i.year or 0) >= since]
    far = [i for i in good[OLDER] if (i.year or 0) < since]

    supply = [len(good[t]) for t in ids]
    both = [len(good[t]) + len(spare[t]) for t in ids]
    n = size_of(supply, shares, max_items)
    target = min(int(c["min_cards"]), max_items)
    if n < target:
        n = max(n, min(target, size_of(both, shares, max_items)))
    floor = min(int(c["floor_cards"]), max_items, sum(both))
    short = n < floor
    n = max(n, floor)
    take = quotas(n, both, shares)
    ncfg = cfg.get("newcomers") or {}
    share_new = min(0.9, max(0.0, float(ncfg.get("share", 0.3))))
    chosen: list[list[Item]] = []
    long_shots = thin = 0
    for t, k in zip(ids, take, strict=True):
        pool = good[t]
        if t == OLDER:
            first = _choose(near, min(len(near), round(k * float(c["priority_share"]))), share_new)
            got = {id(i) for i in first}
            pool = first + [i for i in sorted([*near, *far], key=relevance) if id(i) not in got]
            picked = first + _choose(pool[len(first):], k - len(first), share_new)
        else:
            picked = _choose(pool, k, share_new)
        under = [i for i in spare[t] if not i.newcomer]
        if len(picked) < k:
            fill = spare[t][: k - len(picked)]
            for it in fill:
                it.reasons.append("under the usual bar: a thin day")
            thin += len(fill)
            picked += fill
        else:       # a few cards from under the bar, drawn by the date, so the model is checked against what it would hide
            shots = sorted(under, key=lambda i: hashlib.sha1(f"{today.isoformat()}|{i.key}".encode()).hexdigest())[: round(k * q["long_shot_share"])]
            for it in shots:
                it.long_shot = True
                it.reasons.append("a long shot: shown to keep the ranking honest")
            long_shots += len(shots)
            picked = picked[: k - len(shots)] + shots
        for it in picked:
            it.tier = t
        chosen.append(picked)
    _rank(chosen)
    day = order([i for s in chosen for i in s])
    rows, have = [], 0
    for s, got in zip([*c["shares"], {"id": OLDER, "days": None, "share": 1.0}], chosen, strict=True):
        have += len(got)
        rows.append({"id": s["id"], "days": s["days"], "target": s["share"], "count": len(got), "share": round(have / len(day), 3) if day else 0.0})
    kept = all(r["share"] + 1e-9 >= r["target"] for r in rows) if day else True
    report = {"enabled": bool(c["enabled"]), "shares": rows, "kept": kept, "short": short, "undated": waiting,
              "available": {t: len(good[t]) for t in ids}, "priority_since": since, "priority_count": sum(1 for i in chosen[-1] if (i.year or 0) >= since)}
    quality = {"enabled": q["enabled"], "bar": q["bar"], "keep_rate": q["keep_rate"], "over_bar": q["over_bar"], "just_out": q["just_out"], "thin_day": thin,
               "long_shots": long_shots, "held": max(0, len(reserve) - long_shots - thin)}
    new = sum(1 for i in day if i.newcomer)
    report["newcomers"] = {"shown": new, "fitting": q["fitting"], "unfitting": q["unfitting"], "share": round(new / len(day), 3) if day else 0.0}
    log.info("recency: %d cards; %s; relevant supply %s; %d songs wait for a checked release date%s", len(day),
             ", ".join(f"{r['id']} {r['count']} ({r['share']:.0%} so far, {r['target']:.0%} wanted)" for r in rows), report["available"], waiting,
             "" if kept else " — TOO FEW NEW RELEASES to keep the shares")
    return day, report, quality
