"""Offline tests for whose page and whose release it is (discovery/identity.py and the two artist watches)."""
from __future__ import annotations

from datetime import date, timedelta

from discovery import identity, util
from discovery.models import Item

TODAY = date(2027, 1, 2)
KNOWN = identity.KnownSongs([["AIR", "La Femme d'Argent", 90, True], ["AIR", "Kelly Watch the Stars", 40, False], ["AIR", "Sexy Boy", 300, False], ["Brandenburg", "Questions", 2, False],
                             ["Jungle", "Busy Earnin'", 50, False], ["Mari Ma", "Дом", 3, False]], [{"artist": "Parcels - Topic", "title": "Tieduprightnow"}])


def test_the_station_knows_an_act_by_its_most_played_songs_then_its_playlists():
    assert KNOWN.of("Air") == ["Sexy Boy", "La Femme d'Argent", "Kelly Watch the Stars"] and KNOWN.of("Parcels") == ["Tieduprightnow"] and KNOWN.of("Nobody") == []


def test_a_kept_song_makes_its_act_welcome():
    kept = identity.KnownSongs([["Brandenburg", "Questions", 2, False]], None, {"k": {"decision": "up", "artist": "Brandenburg", "title": "Голограмма"}, "d": {"decision": "down", "artist": "Slove", "title": "Сон"}})
    new = Item(artist="Brandenburg", title="Петербург", kind="release", release_date=TODAY)
    assert identity.strangers([new], kept, TODAY) == [new] and identity.strangers([new], KNOWN, TODAY) == [] and kept.of("Slove") == []


def _rel(artist, title, days=1, **kw):
    return Item(artist=artist, title=title, kind="release", release=title, release_date=TODAY - timedelta(days=days), sources=["deezer"], **kw)


def test_strangers_of_the_same_name_are_left_out():
    keep = [_rel("Brandenburg", "Holy Places"), _rel("Mari Ma", "Окна"), _rel("Моя Мишель", "Курточка"), _rel("Nobody Known", "트라이앵글"), _rel("Jungle", "Röda Blått Ångström")]
    out = [_rel("Brandenburg", "Голограмма"), _rel("Jungle", "ぼくはまだ歌えない - boku wa")]
    assert identity.strangers([*keep, *out], KNOWN, TODAY) == keep         # no songs to go by: nobody is judged
    flood = [_rel("Jungle", f"Deep Sleep {n}", n) for n in range(6)]
    older, songs = _rel("Jungle", "Volcano", 200), [Item(artist="Jungle", title=f"T{n}", release="Volcano", release_date=TODAY, from_kept="Volcano") for n in range(9)]
    assert identity.strangers([*flood, older, *songs], KNOWN, TODAY) == [older, *songs]
    assert len(identity.strangers(flood[:4], KNOWN, TODAY)) == 4


class Deezer:
    """Three pages called Air: a namesake the search lists first, one with a stray remix, and the act's."""
    deadline = None
    fans = {666: 5, 7: 90, 369: 346_395}
    tops = {666: ["Nobody"], 7: ["Sexy Boy (Remix by X)"], 369: ["Sexy Boy", "Kelly Watch The Stars", "Cherry Blossom Girl"]}

    def __init__(self, listed=(666, 7, 369)):
        self.asked, self.listed = [], listed

    def get(self, url, params=None, **kw):
        self.asked.append(url)
        if url.endswith("/search/artist"):
            return {"data": [{"name": "Air", "id": i, "nb_fan": self.fans[i]} for i in self.listed]}
        if url.endswith("/top"):
            return {"data": [{"title": t} for t in self.tops[int(url.split("/")[-2])]]}
        return {"data": [{"title": "Sexy Boy", "artist": {"name": "AIR", "id": 369}}] if "Sexy Boy" in params["q"] else []}


def test_deezer_takes_the_page_that_shares_the_most_songs_with_the_station():
    from discovery.sources import deezer
    http, cache = Deezer(), {"air": {"id": 666}}                            # found by name, before songs were compared
    assert deezer._artist_id(http, "AIR", cache, KNOWN.of("AIR")) == 369 and cache["air"] == {"id": 369, "shared": 2}
    asked = len(http.asked)
    assert deezer._artist_id(http, "AIR", cache, KNOWN.of("AIR")) == 369 and len(http.asked) == asked      # proved once
    assert deezer._artist_id(Deezer((666, 7)), "AIR", {}, KNOWN.of("AIR")) == 369          # not among the names listed: found by its song
    # nothing to go by, or nothing shared: the page most people follow, as unproved
    cache = {}
    assert deezer._artist_id(http, "Air", cache, []) == 369 and cache["air"]["shared"] == 0
    assert deezer._artist_id(Deezer((666, 7)), "Air", {}, ["a", "b", "c"]) == 7


def test_the_youtube_music_watch_leaves_another_acts_page(tmp_path, monkeypatch):
    from discovery.sources import ytmusic_artists as yta
    monkeypatch.setattr(yta, "CACHE", tmp_path / "yta.json")
    monkeypatch.setattr(identity.KnownSongs, "load", classmethod(lambda cls, profile: KNOWN))
    year = str(date.today().year)
    page = lambda *singles, songs=(): {"songs": {"results": [{"title": t} for t in songs]}, "singles": {"results": [{"title": t, "year": year, "browseId": "MPRE" + t} for t in singles]}}  # noqa: E731
    pages = {"UCwrong": page("Stranger"), "UCair": page("New Air"), "UCjungle": page("New Jungle", songs=["Busy Earnin' (Live)"])}
    searched = []

    class YT:
        def search(self, q, filter=None, limit=None):
            searched.append((q, filter))
            return [{"title": q[4:], "artists": [{"name": "AIR", "id": "UCstray" if "Argent" in q else "UCair"}]}]

        def get_artist(self, bid):
            return pages[bid]
    monkeypatch.setattr(yta, "ytmusic", lambda cfg: YT())
    util.write_json(yta.CACHE, {"v": yta.CACHE_VERSION, "ids": {"air": "UCwrong", "jungle": "UCjungle"}, "cursor": 0,
                                "known": {"air": {"at": date.today().isoformat(), "ids": {"MPREStranger": ""}}}})
    profile = {"artists": {"air": {"name": "AIR", "affinity": 1, "kind": "direct"}, "jungle": {"name": "Jungle", "affinity": 0.9, "kind": "direct"}}}
    out = yta.fetch(util.load_config(), profile, None)
    assert sorted(i.title for i in out) == ["New Air", "New Jungle"] and not any(i.arrived for i in out)     # its own page, read for the first time: nothing "just arrived"
    stored = util.read_json(yta.CACHE, {})
    assert stored["ids"] == {"air": "UCair", "jungle": "UCjungle"} and set(stored["proof"]) == {"air", "jungle"} and all(stored["proof"].values())
    assert [q for q, _ in searched] == ["AIR Sexy Boy", "AIR La Femme d'Argent", "AIR Kelly Watch the Stars"]                                                          # Jungle's own page already proved it
    yta.fetch(util.load_config(), profile, None)
    assert len(searched) == 3
