// Shapes shared by the modules. feed.json is written by discovery/build.py (Item.to_dict + _public_item).
export interface YouTubeMatch { videoId: string | null; thumbnail?: string | null; year?: string | number | null; playlistId?: string | null; album?: string | null;
  video?: string | null; videoKind?: string | null }   // the official video YouTube Music pairs with the audio track (the Video tab lists it once the song is kept)
export interface FeedItem {
  id: string; artist: string; title: string; display?: string; display_title?: string; kind?: string;
  release?: string | null; release_type?: string | null; release_date?: string | null;   // the official release date, as much of it as is known: "2026-12-18", "2026-12" or "2026"
  date_source?: string | null; date_confidence?: string | null; date_doubt?: string;   // whose word it is, how sure, and what contradicts it
  date_kind?: string;   // feeds built before 2027-01-02 only: "sighting" marked a date that was no release date
  tier?: string | null; rank?: number | null;   // the share of the day it counts toward, and its place by relevance with the shares kept (discovery/recency.py)
  tags?: string[]; sources?: string[]; links?: Record<string, string | string[]>; artwork?: string | null; editorial?: boolean;
  year?: number | null; year_source?: string | null; year_confidence?: string | null; year_evidence?: string[]; original_year?: number | null;
  reissue_year?: number | null;   // a remaster / reissue / anniversary edition: the year of that reissue (year is the original's)
  youtube?: YouTubeMatch | null; score: number; reasons?: string[]; matched_artist?: string | null; match_kind?: string | null; affinity?: number | null; first_seen?: string | null;
  carried?: string | null;   // an unrated card from an earlier day, back in today's list: the day it was first shown
  newcomer?: boolean;   // by an act the station has never played, in the day's newcomer share
  p?: number;           // the keep model's chance (0–1) that this card gets kept; absent when no model ranked the day
  long_shot?: boolean;  // under the day's bar, shown anyway: one of the few that keep the model honest
  _pick?: boolean; _year?: string | number | null; _skipped?: boolean;
  plays?: number; loved?: boolean; first_played?: string | null; last_played?: string | null;   // catalog items: Last.fm play count, loved track, when the station first and last played it
  _concert?: boolean;   // a concert row's most popular song (concerts.js): playable, never rated
  _video?: VideoRow;    // a Video tab card (videos.js): plays the video itself; ▲︎/▼︎ approve it into the music-video playlist or pass
}
/** One upcoming show (data/concerts.json, discovery/concerts.py): the headliner is the most played act on the bill. */
export interface ConcertEvent {
  id: string; artist: string; artists: string[]; lineup: string[]; title?: string | null; date: string; time?: string | null;
  venue: string; city: string; region: string; country: string; lat?: number | null; lon?: number | null; miles?: number | null;
  tickets?: string | null; ticketer?: string | null; url?: string | null; status?: string | null; sources: string[]; links?: Record<string, string>;
  price?: { min?: number | null; max?: number | null; currency?: string | null; source?: string | null } | null; image?: string | null; festival?: boolean;
}
export interface ConcertArtist {
  plays: number; filed: number; via?: string[]; image?: string | null; links?: Record<string, string>;
  top_track: { id: string; title: string; source?: string | null; listeners?: number | null; plays?: number | null; url?: string | null;
    youtube?: { videoId?: string | null; thumbnail?: string | null; album?: string | null; playlistId?: string | null; year?: string | number | null } | null } | null;
}
export interface Concerts {
  generated_at: string; center?: { name?: string; lat: number; lon: number }; radius_miles: number; months_ahead?: number;
  artists_total?: number; artists_checked?: number; artists_with_shows?: number; sources?: string[];
  health?: Record<string, { ok: boolean; error?: string; [k: string]: any }>; count: number; events: ConcertEvent[]; artists: Record<string, ConcertArtist>;
}
export interface Catalog { generated_at: string; candidates: number; count: number; playable?: number; undated: number; pending?: number; sources: string[]; years: Record<string, { playlist: number; candidates: number }>; audio?: { audio: number; video: number; unknown: number };
  history?: { fetched_at?: string | null; tracks: number; scrobbles?: number | null; dated?: number; walked_back_to?: string | null; complete?: boolean }; items: FeedItem[] }
/** The keep model the build fitted on every rated card (discovery/model.py): how it did on the newest cards it had not seen. */
export interface KeepModelReport {
  outcomes: number; kept: number; since?: string | null; holdout: number; holdout_from?: string | null; auc: number; auc_score: number;
  top_half_keeps?: number; top_half_keeps_score?: number; base: number; features?: number;
  calibration?: Array<{ n: number; said: number; kept: number }>; strongest?: Array<[string, number]>;
}
export interface LearnedRow { n: number; k: number; rate: number; adj: number }
export interface LearnedSummary { outcomes: number; kept: number; skipped: number; keep_rate: number; since?: string | null; sources: Record<string, LearnedRow>; tags: Record<string, LearnedRow>; kinds?: Record<string, LearnedRow> }
export interface Feed {
  generated_at: string; station: string; site_name?: string; count: number; new_today: number; years?: number[];
  google?: { client_id?: string; curator_hashes?: string[]; curators?: string[]; guests?: boolean; guest_playlist_title_pattern?: string };
  youtube?: { playlist_title_pattern?: string; skipped_playlist_title?: string; playlists?: Record<string, string>; skipped_playlist_id?: string; skips_in_youtube?: boolean; daily_quota?: number;
    duplicates_count?: number; duplicates_kinds?: Record<string, number>; duplicates_checked_at?: string | null;
    unavailable_count?: number; unavailable_with_alt?: number; unavailable_pending?: number; region?: string;
    video_count?: number; video_with_audio?: number; video_pending?: number;   // playlist rows that are the video, not the audio track
    audio?: { audio: number; video: number; unknown: number };               // what the cards play: the audio track, the video, an unknown kind
    videos_playlist_id?: string; videos?: { with_video: number; no_video: number; pending: number } };   // the music-video playlist, and how many cards know their video side
  picks?: Array<{ artist: string; title: string; videoId?: string | null; year?: string; thumbnail?: string | null; album?: string | null }>;
  learned?: LearnedSummary;
  model?: KeepModelReport | null;   // absent or null: the day is ranked by the hand-weighted score, as before
  // the day's bar (discovery/recency.py): vetted cards under `bar` chance of a keep wait, bar a few long shots
  quality?: { enabled: boolean; bar?: number; keep_rate?: number; over_bar?: number; just_out?: number; thin_day?: number; long_shots?: number; held?: number; expected_keeps?: number | null };
  feed_health?: Record<string, { ok: boolean; entries: number; kept: number; error?: string | null }>;
  // the day's shares by official release date: each target and share counts everything newer too; kept false = too few new releases
  recency?: { enabled: boolean; kept: boolean; short: boolean; undated: number; shares: Array<{ id: string; days: number | null; target: number; count: number; share: number }>;
    available?: Record<string, number>; priority_since?: number; priority_count?: number };
  newcomers?: { shown: number; fitting: number; unfitting: number; share: number };   // acts new to the station in the day (discovery/newcomers.py)
  carried?: number; carryover_held?: number;   // unrated cards from earlier days back in today's list, and how many are remembered
  from_kept?: number;   // more songs from releases the curator kept
  rotation?: { enabled: boolean; waiting: number; acts: number; cooling: number; over_quota: number; per_artist: number; cooldown_days: number };   // songs waiting so other acts get a turn
  lastfm_user?: string; repo?: string; profile?: { built_at?: string; counts?: Record<string, number>; lastfm?: { ok: boolean; calls?: number; failed?: number; error?: string | null; since?: string | null; snapshot?: string | null } | null }; sources?: string[]; blogs?: string[]; items: FeedItem[];
}
export interface Rated {
  // "wrong": the card's YouTube match plays something else — the song itself was not judged; hidden while the build
  // still pairs it with that video, back as soon as the resolver finds another upload
  decision: "up" | "down" | "wrong" | "seen" | "undone"; at: number; year?: number | string; videoId?: string; artist?: string; title?: string;
  playlistItemId?: string; playlistId?: string; pending?: boolean; local?: boolean; duplicate?: boolean;
  queued?: boolean;   // made offline: filed on YouTube the next time the browser is online
  sources?: string[]; tags?: string[]; match_kind?: string | null; affinity?: number | null;   // what the card carried when it was rated: the personal ranking and the stats learn from these
}
export interface Auth { email?: string; name?: string; picture?: string; hash?: string; access_token?: string; expires_at: number }
/** A playlist row that will not play here: found greyed out by the build's scan (data/unavailable.json) or dead by the tab's audit. */
export interface Unavailable {
  year: string; playlistId: string; videoId: string; position?: number; artist: string; title: string; pending?: boolean;
  alt: { videoId: string; title?: string; album?: string | null; thumbnail?: string | null; videoType?: string } | null;
  why?: string;            // deleted | private | blocked | rejected | greyed (the build's scan) | video (the video, not the audio track)
  found?: "build" | "audit"; at?: number; itemId?: string;   // audit rows: when, and the playlist item to remove without a lookup
}
/** One video to review on the Video tab: a song the library holds (data/videos.json, discovery/videos.py) or one kept here whose card knows its video. */
export interface VideoRow {
  video: string; kind?: string | null; own?: boolean;   // the video's id and kind; own: the playlist row itself is the video
  videoId: string; year: string; years?: string[]; playlistId?: string | null; position?: number | null;
  artist: string; title: string; album?: string | null;
  plays?: number; pick?: boolean; via?: string;          // Last.fm plays of the song, one of the picks, how the video was found (pair or search)
  from?: "library" | "feed"; id?: string; at?: number;   // where it came from; a kept card's id and when it was kept
}
export interface Videos { generated_at: string; checked_at?: string | null; playlist_id: string; count: number; pending: number; no_video?: number; in_playlist?: number; decided?: number; looked_up?: number; order?: string; rows: VideoRow[] }
/** A decision on the Video tab (id:videos): approved (added to the music-video playlist), passed, or undone. */
export interface VideoMark { decision: "up" | "down" | "undone"; at: number; artist?: string; title?: string; year?: string | null; videoId?: string | null; playlistItemId?: string; playlistId?: string; pending?: boolean; local?: boolean; duplicate?: boolean }
/** One finding of the playability audit (audit.js), kept on this device. */
export interface AuditRow { year: string; playlistId: string; videoId: string; itemId: string; position: number; artist: string; title: string; why: string; at: number }
export interface Audit { years: Record<string, { at: number; tracks: number; dead: AuditRow[]; units: number }> }
/** A search result that can play here, offered as a replacement for a dead track. */
export interface Replacement extends VideoInfo { videoId: string }
/** One playlist row of a duplicated song, as the build's playlist scan saw it (title, edition, album, length, audio or video). */
export interface DupeEntry {
  year: string; playlistId: string; videoId: string; position: number;
  title?: string; edition?: string; label?: string; variation?: string; album?: string | null; duration?: number | null; videoType?: string | null; avail?: boolean;
  itemIds?: string[];   // live scan only: the playlistItem ids, so a removal needs no lookup
}
/** One song the year playlists hold more than once (data/duplicates.json, version 2), with every copy listed. */
export interface Dupe {
  key: string; artist: string; title: string; kind: string; kinds?: string[]; years: string[]; count: number; uploads?: number; editions?: string[];
  entries: DupeEntry[]; verified_year?: number; verified_source?: string;
  verified_strength?: string;    // "strong": a recording-level catalogue fact or two catalogues agreeing (discovery/years.py year_strength)
  verified_current?: boolean;
  verified_link?: string;        // the Discogs master the year comes from: shown as "Data provided by Discogs" (its API terms)    // found under the current matching rules (a remix never borrows the original's year)
  variation_years?: Record<string, { year: number; strength: string; current: boolean }>;   // each remix / live take dated as itself
  videoId?: string;   // version 1 reports: one item per video
  live?: boolean;     // built by the tab's own scan of a playlist, not by the daily build
}
/** What the tab knows about a video from a videos.list lookup (1 unit for up to 50 ids). */
export interface VideoInfo { title: string; channel: string; topic: boolean; seconds: number | null; views: number | null; published: string | null; blocked: boolean; embeddable: boolean; rejected?: boolean; missing?: boolean; age?: boolean }

/** What auto-clean fixes (the Cleanup tab's Auto-clean panel). */
export interface AutoCleanOpts { lookup: boolean; extra: boolean; dupes: boolean; audio: boolean; streamable: boolean; moves: boolean; dead: boolean }
/** The nightly clean-up's report (site/data/cleanup.json, discovery/cleanup.py). */
export interface NightlyOp { op: string; year: string; videoId: string; why: string; playlistId?: string; item?: string | null; at?: string; key?: string; artist?: string; title?: string; take?: string; cat?: string }
export interface NightlyCopy { year: string; playlistId: string; videoId: string; item: string | null; title: string; take: string; form: string; audio: boolean; why: string | null; seconds: number | null; link?: string }
export interface NightlyReview { key: string; artist: string; title: string; take: string; issue: string; detail: string; copies: NightlyCopy[]; year?: number; link?: string }
export interface Nightly {
  version: number; generated_at: string; day: string; mode: "live" | "plan"; units: number; budget: number;
  sign_in?: string;    // "ok", "not set up", "refused: …" or "wrong channel: …"
  channel?: string | null;   // the channel the sign-in belongs to
  armed?: boolean;     // a run started by hand has written once: the automatic runs write too
  library: { rows: number; songs: number; takes: number; checked: number; unplayable: number; videos: number };
  years: { looked_tonight: number; verified: number };
  done: Record<string, number>; writes: number; failed: number; stopped: string; pending: Record<string, number>; waiting: Record<string, number>;
  categories: Record<string, string>; changes: NightlyOp[]; recent: NightlyOp[]; review: NightlyReview[]; review_count: number;
  plan: { key: string; artist: string; title: string; take: string; cat: string; units: number; why: string[]; ops: NightlyOp[]; keep: NightlyCopy }[];
}
/** Auto-clean's settings on this device: the fixes, the quota kept back for the Feed, the evening run and the last run. */
export interface AutoClean {
  opts: AutoCleanOpts; reserve: number; evening: boolean; at: string; lastDay?: string; promptDay?: string;
  last?: { at: number; done: number; failed: number; units: number; left: number; stopped?: string };
}
export interface Settings {
  autoClean?: AutoClean;
  audition: boolean; auditionSeconds: number; auditionStart: number; deck: boolean | null; skipsInYouTube: boolean | null; dupesNoticed?: string; dupesDone: string[]; installDismissedAt?: number; shortlistSize: number;
  autoplay: boolean; shuffle: boolean; introDismissed?: boolean;
  background: boolean;   // keep playing when the screen goes off or another app comes in front (phones pause the embed by themselves; the player asks for it back)
  ghToken?: string | null;   // a fine-grained GitHub token (contents: write on the site repo) that lets the browser push data/ratings.json for the build to learn from
}
export interface Filters { v?: number; q: string; sourcesOff: string[]; blogsOff: string[]; sort: string; onlyNew: boolean; onlyKnown: boolean; onlyRecent: boolean; shortlist: boolean; catYear: string; catSort: string; catSourcesOff: string[]; conWhen: string; conRadius: string; conSort: string }
export interface State {
  feed: Feed | null; rated: Record<string, Rated>; auth: Auth | null; playlists: Record<string, any>; settings: Settings;
  deckIndex: number; auditionTimer: any; auditionTick: any; auditionArmed: string | null;
  quota: { day: string; units: number }; filters: Filters; view: string; order: string[]; currentId: string | null; rendered: number;
  playingId: string | null;     // the track in the player (currentId is the card the keyboard is on: they part when you browse while listening)
  shuffleOrder: string[]; shuffleFor: string;   // a shuffled copy of `order` while shuffle is on, and the order it was made from
  lastRated: string | null;     // the last thumb, for the z key
  badVideos: Record<string, number>; badVersion: number; ratedVersion: number; shortlistHidden: number; focusId: string | null; shareIn: { url?: string; text?: string; title?: string; artist?: string } | null;
  catalog: Catalog | null; catalogState: "idle" | "loading" | "ready" | "missing" | "failed"; index: Map<string, FeedItem>;
  concerts: Concerts | null; concertsState: "idle" | "loading" | "ready" | "missing" | "failed"; concertTracks: FeedItem[];
  videoTracks: FeedItem[];      // the Video tab's videos as cards, in the index under "video:<id>" 
  player: any; playerReady: boolean; pendingVideo: string | null; tokenClient: any; busy: Set<string>;
  sync: { fileId: string | null; at: number }; syncTimer: any;
  ghTimer: any; ghRetry: any; ghBusy: Promise<boolean> | null; ghAt: number; ghDirty: boolean; ghFails: number;
  ghErr: string | null; ghSaid: { msg: string; at: number } | null;
  ghSha: { sha: string; updatedAt: string; count: number } | null;   // the blob this browser last committed, so an unchanged sitting is recognised without downloading it
  nightly?: Nightly | null;     // the nightly clean-up's report (undefined until read)
  _years: number[]; dupes: Dupe[] | null; dupePage: number; dupeQT: any;
  videoInfo: Record<string, VideoInfo>;   // videos.list lookups made by the Cleanup tab this session
  liveDupes: Dupe[] | null; liveYear: string | null;   // the tab's own scan of one year playlist
  audit: Audit | null;                                  // the playability audit's findings (id:audit), loaded on first use
  videos: Videos | null; videosState: "idle" | "loading" | "ready" | "missing" | "failed"; videosPage: number; videosQT: any;   // the Video tab's report
  videoMarks: Record<string, VideoMark>; videoVersion: number;   // this account's decisions on the Video tab
  mvHeld: Set<string> | null; mvAt: number;              // what the music-video playlist held when it was last read, and when
  unavailable: Unavailable[] | null; library: any[] | null; notOwner: boolean; signingIn: Promise<boolean> | null; authCb: any; authErrCb: any; keepAliveAt: number;
  lastAuthError: { why: string; at: number } | null; ready: boolean; online: boolean; recentAt: number; recentVideos: Set<string>;
  apiLog: ApiEntry[];
}
/** One YouTube Data API request, as the API activity sheet shows it. */
export interface ApiEntry {
  at: number; method: string; path: string; params?: Record<string, any>;
  status: number; ok: boolean; units: number; ms: number;
  why: string;       // what the site was doing, in plain words ("Keep: verify … does not already hold this video")
  detail?: string;   // the track or playlist concerned
  error?: string;
}
