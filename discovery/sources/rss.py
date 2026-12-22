"""Music-blog / radio RSS feeds (Pitchfork, Gorilla vs. Bear, Stereogum, Hype Machine, KEXP, Bandcamp Daily...).

Headlines become cards only when they are about one song: `Artist – "Track"`, or `Artist shares new single "Track"`
with a known artist opening the headline (see discovery/headlines.py). News, listicles, interviews, tour dates and
the like are dropped, however many artist names they mention. A feed with `albums: <category>` in config.yaml reviews
records: only its posts filed there are read, and `Artist, “Title”` is a release (Bandcamp Daily's Album of the Day).

Most blogs' hosts turn unknown agents away, so a feed is asked for as a browser would; one with `agent: own` is asked
under this project's own name, for a host that serves readers which say who they are and challenges ones that claim to
be a browser and are not (Bandcamp, since late October 2026).

Feeds are fetched a few at a time (MAX_WORKERS threads) with conditional GETs — the Http layer keeps each feed's
ETag / Last-Modified and hands back the stored text on 304 — and then read in configured order, so the output is the
same whichever feed answered first. Look-back: `sources.rss.days` (else listenbrainz_fresh.days, else 10), +4 days
of slack for slow blogs.
"""
from __future__ import annotations

import html
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

import feedparser

from ..headlines import headline_track
from ..models import Item
from ..util import BROWSER_USER_AGENT, USER_AGENT, Http, log, norm, parse_date, safe_url, source_days, struct_time_to_date
from . import report

STRIP_HTML = re.compile(r"<[^>]+>")
MAX_WORKERS = 6
FEED_HEADERS = {"User-Agent": BROWSER_USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"}


def _headers(feed: dict) -> dict[str, str]:
    return {**FEED_HEADERS, "User-Agent": USER_AGENT} if feed.get("agent") == "own" else dict(FEED_HEADERS)


def _not_a_feed(body: Any) -> str:
    """What came back in place of a feed: a page is named by its title ("Client Challenge" is a bot check)."""
    m = re.search(r"<title[^>]*>([^<]+)", str(body or "")[:20_000], re.I)
    return f"not a feed: a page titled “{html.unescape(m.group(1)).strip()}”" if m else "no entries (not a feed?)"


def fetch_all(http: Http, requests: list[tuple[str, dict]], workers: int = MAX_WORKERS) -> list[Any]:
    """GET every (url, headers) concurrently (text, uncached, conditional); results in input order, an Exception where one failed."""
    def one(request: tuple[str, dict]) -> Any:
        url, headers = request
        try:
            return http.get(url, as_json=False, cache=False, conditional=True, headers=headers)
        except Exception as exc:  # noqa: BLE001
            return exc
    if not requests:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(requests)))) as pool:
        return list(pool.map(one, requests))


def fetch(cfg: dict, profile: dict, http: Http) -> list[Item]:
    scfg = cfg["sources"]["rss"]
    days = source_days(cfg, "rss")
    since = date.today() - timedelta(days=days + 4)
    artists = profile["artists"]
    out: list[Item] = []
    feeds = [f for f in (scfg.get("feeds") or []) if f.get("url")]
    bodies = fetch_all(http, [(f["url"], _headers(f)) for f in feeds], int(scfg.get("workers", MAX_WORKERS)))
    for feed, raw in zip(feeds, bodies, strict=True):
        name = feed["name"]
        if isinstance(raw, Exception):
            log.warning("rss %s: %s", name, raw)
            report(name, False, error=raw)
            continue
        parsed = feedparser.parse(raw)
        if not parsed.entries:
            report(name, False, error=_not_a_feed(raw))
            continue
        n = 0
        feed_words = {w for w in norm(name).split() if len(w) > 3}   # "Clash" magazine must not become The Clash
        for entry in parsed.entries[:80]:
            title = html.unescape(STRIP_HTML.sub("", entry.get("title") or "")).strip()
            link = safe_url(entry.get("link"))
            when = None
            for k in ("published_parsed", "updated_parsed"):
                if entry.get(k):
                    when = struct_time_to_date(entry[k])
                    break
            if when is None:
                when = parse_date(entry.get("published") or entry.get("updated"))
            if when and when < since:
                continue
            summary = html.unescape(STRIP_HTML.sub(" ", entry.get("summary") or entry.get("description") or "")).strip()
            summary = re.sub(r"\s+", " ", summary)[:280]
            tags = [norm(t.get("term")) for t in (entry.get("tags") or []) if t.get("term")]

            hit = headline_track(title, artists, feed_words)
            if hit and feed.get("albums"):
                hit = (hit[0], hit[1], "release") if norm(feed["albums"]) in tags and norm(hit[0]) != "various artists" else None
            if not hit:
                continue
            artist, track, kind = hit
            out.append(Item(
                artist=artist,
                title=track,
                kind=kind,
                release=track if kind == "release" else None,
                release_date=when, date_kind="sighting",
                tags=tags,
                sources=[f"rss:{name}"],
                links={"article": link} if link else {},
                editorial=True,
                blurb=summary or None,
            ))
            n += 1
        report(name, True, entries=len(parsed.entries), kept=n)
        log.info("rss %s: %d/%d entries kept", name, n, len(parsed.entries))
    return out
