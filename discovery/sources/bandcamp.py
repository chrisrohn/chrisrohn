"""Bandcamp Discover — releases per tag (the same JSON endpoint bandcamp.com's own Discover page uses).

Each tag is asked for every configured slice: "new" (newest arrivals, source "bandcamp") and "top" (what the
Discover page is selling best — a human-filtered shelf, so those items are editorial, source "bandcamp:top").
No key. Unofficial: overnight on 2026-11-05 every field was renamed (band_name → bandName, item_url → itemUrl, the
featured track → playerData), and for six weeks the source read 720 rows a day and made nothing of them. Both spellings
are read now, and answers that yield no release are reported as an error (⚙ feed health, and the log says what came).
A label's page names the label as the band, so the album artist it states comes first.
"""
from __future__ import annotations

from ..models import Item
from ..util import Http, log, parse_date
from . import report

DISCOVER_URL = "https://bandcamp.com/api/discover/1/discover_web"
IMG = "https://f4.bcbits.com/img/a{img}_7.jpg"
DEFAULT_SLICES = ["new", "top"]


def _post(http: Http, tag: str, size: int, cursor: str = "*", slice_: str = "new") -> dict:
    body = {
        "tag_norm_names": [tag],
        "geoname_id": 0,
        "slice": slice_,
        "time_facet_id": None,
        "cursor": cursor,
        "size": size,
        "include_result_types": ["a", "s"],
        "category_id": 0,
    }
    return http.post(DISCOVER_URL, json_body=body, headers={"Content-Type": "application/json", "Accept": "application/json"})


def _first(row: dict, *names: str):
    """The first of these fields the row states: the endpoint has spelled them both ways."""
    return next((row[n] for n in names if row.get(n) not in (None, "")), None)


def fetch(cfg: dict, profile: dict, http: Http) -> list[Item]:
    scfg = cfg["sources"]["bandcamp"]
    per = int(scfg.get("per_tag", 60))
    slices = [str(s) for s in (scfg.get("slices") or DEFAULT_SLICES)]
    out: list[Item] = []
    seen: set[str] = set()
    asked = listed = 0
    error: str | None = None
    shape = ""
    for tag, slice_ in ((t, s) for t in (scfg.get("tags") or []) for s in slices):
        try:
            data = _post(http, tag, per, slice_=slice_)
        except Exception as exc:  # noqa: BLE001
            log.warning("bandcamp tag %s (%s) failed: %s", tag, slice_, exc)
            error = str(exc)
            continue
        asked += 1
        editorial = slice_ == "top"
        label = "bandcamp:top" if editorial else "bandcamp"
        results = data.get("results") or data.get("items") or []
        listed += len(results)
        shape = shape or str({k: type(v).__name__ for k, v in data.items()})[:300]
        for r in results:
            url = str(_first(r, "itemUrl", "item_url", "url") or "").split("?from=")[0]
            if not url or url in seen:
                continue
            seen.add(url)
            artist = _first(r, "albumArtist", "album_artist", "bandName", "band_name", "artist") or ""
            title = _first(r, "title", "album_title") or ""
            if not artist or not title:
                continue
            featured = _first(r, "playerData", "featured_track") or {}
            ftitle = featured.get("title") if isinstance(featured, dict) else None
            item_type = _first(r, "itemType", "item_type", "type") or "a"
            tags = [tag.replace("-", " ")]
            for t in r.get("tags") or r.get("genres") or []:
                name = t.get("norm_name") if isinstance(t, dict) else t
                if name:
                    tags.append(str(name).replace("-", " "))
            img = (r.get("primaryImage") or {}).get("imageId") or _first(r, "item_image_id", "art_id")
            out.append(Item(
                artist=artist,
                title=ftitle or title,
                kind="track" if (ftitle or item_type == "t") else "release",
                release=title,
                release_type="Single" if item_type == "t" else ("Album" if int(_first(r, "trackCount", "track_count") or 0) >= 7 else "EP"),
                release_date=parse_date(_first(r, "releaseDate", "release_date")),
                tags=tags,
                sources=[label],
                links={"bandcamp": url},
                artwork=IMG.format(img=img) if img else None,
                blurb=_first(r, "bandLocation", "band_location"),
                editorial=editorial,
            ))
    if asked and not out:
        # what came back, so the log says how the endpoint changed rather than only that it did
        error = f"{asked} answers with no release in them ({listed} rows)"
        log.warning("bandcamp: %s; the answer looks like %s", error, shape)
    report("bandcamp", bool(out) or not error, entries=listed, kept=len(out), error=None if out else error)
    return out
