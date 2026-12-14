# audiplex-dj MCP — tool catalog

Every tool a persona can call, one line each. Source of truth for "what can the
DJ do?" — the host app's entry-point docs point here. A test
(`server/tests/test_ride0928_tools_catalog.py`) fails if a registered tool is
missing from this file, so adding a tool means adding its line.

**Talk guard (#ride0928):** every tool that can start audio on an idle player
(`dj_play_now`, `dj_queue`, `dj_play_next`, `dj_queue_by`, `dj_resume`,
`dj_play_stream`, `dj_mix`, `dj_folder`, `dj_pool_set`, `dj_transfer`, `dj_play_book`) is HELD
while the user is talking or typing (the host app's `speech_state.json`). They lead with
`RESULT sent= held= skipped_missing=[titles] phone_ack=`.

**First one there wins (#7408):** a music or book start (`dj_play_now`, `dj_play_stream`,
`dj_play_book`, `dj_resume`, `dj_pool_set` start_now or onto an idle player, `dj_mix` or `dj_queue_by` now onto an idle
player) takes a server claim first. If ANOTHER persona started something in the last 60 s, it answers
`NOT started, nothing was sent: Already started by <persona> (...) N s ago`. Leave it, or ask the user. Only if the user
asked for the change: pass `replace_reason` quoting their words or citing their msg id (logged). The user's own phone and web starts are never gated.

## Start and steer the music
- `dj_play_now` — play these track ids now, replacing the queue.
- `dj_queue` — append track ids to the end of the queue.
- `dj_play_next` — insert track ids right after the current song.
- `dj_queue_by` — resolve an artist/album/genre/folder/playlist/favorites/bucket/search NAME (or `tracks`: ids) and play or queue it.
- `dj_mix` — build or re-plan a balanced, shuffled mix from several sources; never interrupts the current song.
- `dj_mix_status` — did dj_mix's song-boundary swap (old phone builds) fire yet?
- `dj_folder` — one folder: shuffle it (via dj_mix), queue it, or save it as a playlist.
- `dj_play_stream` — play an external HTTP stream (e.g. Radio Free Luna).
- `dj_skip` / `dj_previous` — next / previous item in the queue. Pass `dj_skip(todd_asked=True)` only when the user asked for the skip: those count against the song when the DJ learns from the ride (#4057).
- `dj_pause` / `dj_resume` — pause / resume MUSIC (resume is talk-guarded). `dj_resume` checks the phone first: paused music → unpaused; an audiobook loaded → REFUSED, nothing changes, unless the user asked for his book (`book_ok=True`); nothing loaded → his last music queue back at the song and spot he left it, PAUSED (`play=True` restores and starts; phones <1.0.49 can't restore paused). To START music use `dj_pool_set(<lane>, start_now=True)`, never `dj_resume`. (#5892, #3601)
- `dj_seek` — jump to a position in the current track.
- `dj_volume` — app player volume 0-100, only when the user asks (todd_quote required, #3504).
- `dj_reorder` — move a queued item by index (indices from dj_now_playing).
- `dj_upcoming` — the upcoming queue in order, with each track's `#index` and mix source.
- `dj_remove` / `dj_insert` / `dj_swap` — edit what's still to come by `#index` (from dj_upcoming) or track id; one replace_upcoming, the current song is never touched.
- `dj_ban` / `dj_unban` / `dj_bans` — never pick a track again (every copy of the recording) in mixes and the pool; reversible; lists who banned what and why.
- `dj_star` — when the user says a rating out loud ("five stars", "four and a half"), set it: his own star field in the app, with his words + who heard it. Halves are kept (app 1.0.51+ shows them; older builds show the star below). (#6117) Replaces the old `five-star-verbal` tags; `{"kind": "rated", "query": "4"}` is a mix/pool source of his 4+ star tracks. (#3576)
- `dj_love` — **whenever the user says he loves a song** (chat, voice, ride, dead drop): "I love this", "one of my favorites", "this goes on anything about hope". With a number he SAID, it's `dj_star`; with none it tags `loved` + keeps his words, and sets NO stars (never invent a 5). Always pass his words; `private=True` when the reason is personal (stars count, words never go on air). `{"kind": "tag", "query": "loved"}` is a pool source. (#7230)
- `dj_loves` — every song he's said he loves, one list: his stars with his words, then loved songs with no number. Read before building a set. `dj_break_brief` shows these for Prev/Now/Next as colour, never a quote. (#7230)
- `dj_tag` / `dj_untag` / `dj_tags` — mood/vibe tags you apply by ear (never inferred); a tag is also a mix/pool source: `{"kind": "tag", "query": "chill"}`. (#2806)
- `dj_energy_set` — a set ordered by MEASURED energy (0-100): arc rise / peak / wind_down / steady, optional minutes, tags, energy window. Replaces what's after the current song. Unmeasured tracks are left out and counted. (#2806)
- `dj_harmonic_set` — a set where each hand-off is in a compatible KEY near the same TEMPO (measured BPM + Camelot key; half/double time counts), optional minutes, start track, bpm_tolerance, energy arc. Replaces what's after the current song. Unanalysed tracks are left out and counted. (#1002)
- `dj_crossfade` — overlap song ends 0-12 s (0 = off). PC speaker renderer only; the phone answers that it can't. Never for books, streams, clips. (#2806)

## Rolling pool, specs, cues (a whole ride)
- `dj_pool_set` — start the server-side rolling pool from a saved spec or inline sources; arms its cues. `start_now=True` also skips to the first pick and resumes in the same call (#4114: the ride start, no gap between tools).
- `dj_pool_status` — lanes, pending cues, chime and outro state.
- `dj_pool_stop` — stop the pool (what's queued keeps playing).
- `dj_pool_lane` — pause, resume or remove one lane of the running pool.
- `dj_spec_save` / `dj_spec_list` / `dj_spec_show` — save, list, show a named mix spec.
- `dj_spec_add` / `dj_spec_remove` — add or remove sources on a spec (re-syncs a live pool).
- `dj_spec_note` / `dj_spec_notes` — add / list cues on a spec (pre-rendered patter at song boundaries).
- `dj_chimes` — Westminster quarter chimes during a pool: on/off, volume, hour strikes.
- `dj_outro` — after the current song, play your spoken outro, then pause (ride end).
- `dj_outro_cancel` — disarm a pending outro.

## Voice
- `dj_break_brief` — everything to write a break: daypart, time, weather, Previous / Now playing / Next, DJ pair notes, and a loudness line per track (intro quiet, fade, dips; "not measured yet" until scripts/measure_profile.py has run). #3981
- `dj_announce` — synthesize your copy and queue it as a voice break (held while the user talks).
- `dj_patter` — turn the bridge watcher's automatic between-song patter on/off.

## What's playing, and is the phone alive
- `dj_now_playing` — current track, queue with indices, liveness, `missing_on_phone`.
- `dj_command_status` — did the phone ack a command, and what did it say.
- `dj_device_status` — is a player connected and polling right now.
- `dj_devices` / `dj_transfer` — list renderers; hand playback to another device (talk-guarded); a playing audiobook follows too (#2680).
- `dj_play_book` — play an audiobook on the phone or PC from the saved position, or `position_seconds` / `from_end_seconds` (Audible's "time left"); an explicit start is saved first (#3713; talk-guarded).
- `dj_set_book_position` — set a book's saved position without playing, so Continue lands there (#3713).
- `dj_find_episode` — find one Scrape-list episode by title words (optional `channel`), newest first; `play=True` starts it when exactly one matches or at `pick=N`, via `dj_play_book` (talk-guarded, first-one-wins). Ambiguous matches are listed, nothing plays. (#8026)
- `dj_scrape_new` — Scrape-list episodes the owner has probably not heard, newest first, optionally only those that fit `max_minutes`: read-only, for making an OFFER yourself ("a new Rational Animations, 12 min, want it while you fold?"). "Unheard" is only approximate: one saved spot per channel, not per episode. (#8026)
- `dj_link_history` — when the phone's link dropped and came back (survives restarts).
- `dj_client_log` / `dj_client_exits` — phone diagnostics: player errors, process exits.

## Library: browse and find
- `dj_library` — survey the library (folders, roots, what's untagged).
- `dj_tracks` — list tracks with ids.
- `dj_search` — find tracks by name.
- `dj_set_kind` — mark tracks/folders music | podcast | clip | ambient (only music goes into mixes and pools).

## the user's listening and taste
- `dj_history` — what the user actually played, newest first.
- `dj_cooldown` — what he heard recently enough that a pick would repeat it.
- `dj_check_picks` — before queueing: which picks repeat something recent, and why (advisory).
- `dj_track_ratings` — his own 1-5 star ratings from the phone.
- `dj_track_stats` — completion rates and where skips land, with each track's loudness line (intro quiet, fade, dips) when measured. #3981
- `dj_pair_note` / `dj_pair_notes` — write / read DJ notes on a track or a track_a -> track_b pairing (kept across rides).
- `dj_song_context` — everything stored about one song (JSON): sourced facts, measured bpm/key/energy, his stars/loved/tags, pair notes. Love words never included. (#3984)
- `dj_lyrics` — stored lyrics for one song, on demand only (pass `verse='X'` for the matching stanzas). For understanding: on air quote at most one short line, never sing or read them. (#8201, catalogued #3921)
- `dj_plays_well_after` — "what plays well after this, and why": library songs with stored-evidence reasons (pair note, shared writer, sample/cover link, shared theme, tag/bucket, key+tempo, energy, release year); "never after" notes veto. (#3984)
- `dj_theme_songs` — songs about a theme ("war", "hope", "robots"): his tags, bucket names, sourced song notes, then lyrics (one quoted line). Use it for theme mixes; `dj_search` is titles only. (#3984, #10124)
- Queue-time notes (#3984): dj_play_now / dj_queue / dj_play_next / dj_queue_by / dj_mix end with a CONTEXT block of sourced facts for the first 5 queued songs and any stored link between neighbours (CAUTION on a vetoed pair). Omitted when slow (>1.5 s), unknown, or the queue guard dropped tracks.
- `dj_what_was_that` — the user asked "what was that?": names the last (or current) song and has the DJ name it the next 3 plays (#3912).
- `dj_callouts` — which songs a DJ bridge names: whole-album deep cuts yes, the user's faster/slower picks and hits no; show or set per pool lane (#3912).

## Themed buckets
- `dj_bucket_list` / `dj_bucket_show` — list buckets; show one.
- `dj_bucket_save` / `dj_bucket_edit` — build or refine a bucket.
- `dj_bucket_load` — drop a bucket into a mix spec as its own lane.

## Discovery (music the library doesn't have)
- `dj_recommend` — propose a track not in the library, logged.
- `dj_rate` — record how a recommendation landed.
- `dj_taste` — what's been learned about his taste.
- `dj_find_candidates` — find downloadable sources for a recommendation.
- `dj_ingest` — download an APPROVED candidate, tag it, rescan.
- `dj_add_file` — add ANY local audio file (mixtape, recording, download) to the library: copy, tag, rescan, returns the id for dj_play_now (#7243).
- `dj_fetch_from_playlists` — fetch a track covered by the user's standing playlist approval (#3245).

## Sleep engine
- `dj_bed_play` / `dj_bed_stop` / `dj_bed_volume` — the looping sleep-bed layer.
- `dj_sleep_timer` / `dj_cancel_sleep_timer` — fade out and pause the main player after N minutes. Checked (#3505): if the phone's app is too old or silent, the server runs the fade itself; the first line says which path is armed.

## Stopping (#3505)
- `dj_stop_after_current` — "stop after this song": trims the queue, stops the pool, latches against refills, pauses at the song's end on any phone build, then verifies playing=no.
- `dj_stop_status` — the verdict (VERIFIED or NOT verified) and whether the stop latch is on. Never tell the user it stopped until this says VERIFIED.
- `dj_stop_cancel` — cancel the stop and lift the latch. While the latch is on, dj_queue/dj_play_next answer STOPPED; that's deliberate. dj_play_now also lifts it; it expires after 3 h.
- `dj_stop` (reason, todd_quote) — #4011: the user's own stop. Pauses, stops the pool, refuses pending starts, and sets a PERSISTED latch with no timer. Every start (play_now, resume, queue, play_next, play_stream, play_book, activate, announce, bed_play, refills) is refused until the user lifts it. resume, dj_stop_cancel and DELETE scheduled-stop do NOT lift it. A stop is lifted only by the user's own words about music.
- `dj_stop_lift` (todd_quote) — #4011: the only lift for dj_stop. Quote is required. Phone play, Bluetooth reconnect and audio focus never lift it.
- Command tools (pause, skip, volume, seek, previous, reorder, bed_*) now lead with DONE only when the phone acked ok; otherwise NOT DONE.
- `dj_sleep_start` — "sleep mode". No args: the playing book fades out after 30 min while the brown-noise bed (found by title in the library) crossfades in; `bed_mode="under"` keeps the bed underneath from the start.
