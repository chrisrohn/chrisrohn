"""Source plugins. Each exposes `fetch(cfg, profile, http) -> list[Item]`."""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from importlib import import_module

from ..models import Item
from ..util import CACHE_DIR, Deadline, log, read_versioned, write_versioned

HEALTH: dict[str, dict] = {}   # "<source or feed name>" -> {"ok": bool, "entries": n, "kept": n, "error": str|None}


def report(name: str, ok: bool, entries: int = 0, kept: int = 0, error: str | None = None) -> None:
    HEALTH[name] = {"ok": ok, "entries": entries, "kept": kept, "error": (error or None) and str(error)[:120]}


HEALTH_PATH = CACHE_DIR / "source_health.json"
QUIET_DAYS = 7      # a source that answers with nothing at all for this long is reported as broken, not as fine


def flag_silent(today: date | None = None) -> list[str]:
    """Sources that answer every request and give nothing back. Such a source looked healthy: Bandcamp changed its
    endpoint overnight on 2026-11-05 and went from 720 items a day to none, and for six weeks ⚙ said it was ok.
    data/cache/source_health.json remembers the last day each one gave anything; past QUIET_DAYS its health row turns
    red and says since when. (A blog whose posts were read and none matched is quiet, not silent: it has entries.)"""
    today = today or date.today()
    cache = read_versioned(HEALTH_PATH, 1, {"last": {}})
    last: dict[str, str] = cache.setdefault("last", {})
    silent = []
    for name, h in HEALTH.items():
        if not h["ok"]:
            continue
        if h["entries"] or h["kept"]:
            last[name] = today.isoformat()
            continue
        since = last.setdefault(name, today.isoformat())       # first seen silent: the week starts now
        if (today - date.fromisoformat(since)).days >= QUIET_DAYS:
            HEALTH[name] = {**h, "ok": False, "error": f"answers, but has given nothing since {since}"}
            silent.append(name)
    if HEALTH:
        write_versioned(HEALTH_PATH, 1, {"last": {n: d for n, d in last.items() if n in HEALTH}})
    if silent:
        log.warning("silent sources (they answer with nothing): %s", ", ".join(silent))
    return silent


# The order is the order they run in, against one time budget (`sources.time_budget_minutes`). The quick sources go
# first, the new-act source among them, so a slow day never leaves them out; the three artist watches go last
# because they are the slow ones. (Until 2026-11-05 the watches ran in the middle and spent the budget:
# lastfm_similar and difm were left out, and the day had 9 cards by new acts instead of ~120.)
# Removed 2026-12-22, none having given the feed a card in three months: reddit (its API answers 403), nts, mixcloud
# and the YouTube channel feeds (they answer, with nothing in the window that fits).
SOURCE_MODULES = {
    "listenbrainz_fresh": "listenbrainz",
    "lastfm_similar": "lastfm_similar",
    "kept_releases": "kept_releases",
    "musicbrainz_tags": "musicbrainz",
    "bandcamp": "bandcamp",
    "listenbrainz_playlists": "lb_playlists",
    "radio": "radio",
    "rss": "rss",
    "spotify": "spotify",
    "apple_music": "apple_music",
    "difm": "difm",
    "deezer": "deezer",
    "ytmusic_artists": "ytmusic_artists",
    "musicbrainz_artists": "musicbrainz_artists",
}
PER_FEED_HEALTH = {"rss", "radio", "apple_music", "difm", "lastfm_similar", "bandcamp"}   # these report for themselves (per feed / channel, or with their own error)
# The artist watches ask three different services, each at its own pace, so they run side by side: one after another
# they took 11 minutes and MusicBrainz, the last, never got through its share.
WATCHES = ("deezer", "ytmusic_artists", "musicbrainz_artists")


def _run(key: str, cfg: dict, profile: dict, http, deadline: Deadline | None) -> list[Item]:
    """One source's items; a failure or a spent budget is that source's own, and is said in ⚙ feed health."""
    if deadline is not None and deadline.expired:
        log.warning("source %s: the source time budget is spent; left for the next run", key)
        report(key, False, error="time budget spent; next run")
        return []
    try:
        fetch: Callable = import_module(f".{SOURCE_MODULES[key]}", __name__).fetch
        got = fetch(cfg, profile, http)
        log.info("source %s: %d items", key, len(got))
        if key not in PER_FEED_HEALTH:
            report(key, True, kept=len(got))
        return got
    except Exception as exc:  # noqa: BLE001
        log.exception("source %s failed: %s", key, exc)
        report(key, False, error=str(exc))
        return []
    finally:
        http.save()


def run_sources(cfg: dict, profile: dict, http, deadline: Deadline | None = None) -> list[Item]:
    """Every enabled source within `deadline`: the quick ones in turn, then the artist watches (WATCHES) side by side.
    The items come back in SOURCE_MODULES order whichever finished first. A source that would start after the budget
    is spent is left for the next run; the watches check the same budget inside their own loops (`http.deadline`)."""
    items: list[Item] = []
    http.deadline = deadline
    enabled = [k for k in SOURCE_MODULES if ((cfg.get("sources") or {}).get(k) or {}).get("enabled")]
    for key in enabled:
        if key not in WATCHES:
            items.extend(_run(key, cfg, profile, http, deadline))
    watches = [k for k in enabled if k in WATCHES]
    if watches:
        with ThreadPoolExecutor(max_workers=len(watches)) as pool:
            for got in pool.map(lambda k: _run(k, cfg, profile, http, deadline), watches):
                items.extend(got)
    flag_silent()
    return items
