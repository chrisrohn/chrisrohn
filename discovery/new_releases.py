"""New music keeps its place at the top: this year's releases hold a share of every stretch of the day's list.

The keep model ranks a card by its chance of being kept, and a well-loved song from 2007 that a radio channel played
last night beats nearly any new single there: you know the act and often the song. When the hourly spin log arrived
(2026-12-17) the top of the feed filled with them: on 12-21, 40 of the first 60 cards were from 2020 or earlier and
12 from 2026, on a feed that is there to find new music. Both lists are worth having, so they are dealt like the
newcomers: of the acts the station plays, `share` of the list from the top down is current releases for as long as
the day has them, each list in its own order, and an older song still gets every other place.

A current release is this year's (or one that came out in the last `ranking.fresh_days`, so December's are still
current in January) by its verified year; a reissue, a remaster or an old song sighted this week is not."""
from __future__ import annotations

from datetime import date, timedelta

from .models import Item

DEFAULTS = {"enabled": True, "share": 0.5}


def settings(cfg: dict) -> dict:
    c = cfg.get("new_releases")
    return {**DEFAULTS, **(c if isinstance(c, dict) else {})}


def is_current(it: Item, cfg: dict, today: date | None = None) -> bool:
    today = today or date.today()
    if it.reissue_year or it.original_year:
        return False
    since = (today - timedelta(days=int((cfg.get("ranking") or {}).get("fresh_days", 90) or 90))).year
    when = it.new_since()
    year = it.year or (when.year if when else it.stated_year)
    return bool(year) and int(year) >= since


def came_out_within(it: Item, days: int, today: date | None = None) -> bool:
    """Out in the last `days` by a stated release date or its arrival on the act's page; a sighting proves nothing."""
    when = it.new_since()
    return bool(days and when) and 0 <= ((today or date.today()) - when).days <= days


def lead(items: list[Item], cfg: dict, today: date | None = None) -> list[Item]:
    """`items` (in score order) with the current releases dealt in at `share` of every stretch while they last. One
    that outranks its neighbours keeps its place; one that is moved up takes a score between its new neighbours', so
    the site's sort by score keeps the deal. The chance on the card (keep_p) stays what the model said."""
    c = settings(cfg)
    share = min(1.0, max(0.0, float(c["share"])))
    if not c["enabled"] or not share:
        return items
    new = [i for i in items if is_current(i, cfg, today)]
    old = [i for i in items if not is_current(i, cfg, today)]
    if not new or not old:
        return items
    out: list[Item] = []
    ni = oi = 0
    while ni < len(new) or oi < len(old):
        due = ni < len(new) and (oi >= len(old) or ni < (len(out) + 1) * share or new[ni].score >= old[oi].score)
        it = new[ni] if due else old[oi]
        if due:
            ni += 1
            below = old[oi].score if oi < len(old) else None
            if below is not None and it.score < below:
                it.score = round((out[-1].score + below) / 2 if out else below + 0.001, 5)
        else:
            oi += 1
        out.append(it)
    return out
