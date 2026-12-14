from datetime import datetime, timezone

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from audiplex.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    token_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)  # #16867


class Book(Base):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    author: Mapped[str | None] = mapped_column(String(500))
    narrator: Mapped[str | None] = mapped_column(String(500))
    series: Mapped[str | None] = mapped_column(String(500))
    series_sequence: Mapped[str | None] = mapped_column(String(50))
    series_raw: Mapped[str | None] = mapped_column(String(500))
    series_source: Mapped[str | None] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(
        String(50), default="audiobook_clean", nullable=False, index=True
    )
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    file_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    cue_path: Mapped[str | None] = mapped_column(Text)
    has_cover: Mapped[bool] = mapped_column(Boolean, default=False)
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    file_hash: Mapped[str | None] = mapped_column(String(64))
    added_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)
    # #4222: sampled EBU R128 loudness (LUFS), filled by scripts/measure_book_loudness.py.
    loudness_lufs: Mapped[float | None] = mapped_column(Float, nullable=True)
    true_peak_dbtp: Mapped[float | None] = mapped_column(Float, nullable=True)  # #5683 caps the raise
    # #4217: byte range of the moov index atom, filled lazily by GET /api/books/{id}.
    moov_offset: Mapped[int | None] = mapped_column(Integer, nullable=True)
    moov_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # #7333: which top-level shelf shows the book ('pantheon' = things we made; NULL/'books' = Books)
    # and its group on that shelf. Separate from category, which is the playback format.
    shelf: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)  # #7333
    collection: Mapped[str | None] = mapped_column(String(200), nullable=True)  # #7333

    chapters: Mapped[list["Chapter"]] = relationship(
        back_populates="book", cascade="all, delete-orphan", order_by="Chapter.index"
    )
    progress: Mapped[list["PlaybackPosition"]] = relationship(
        back_populates="book", cascade="all, delete-orphan"
    )


class Chapter(Base):
    __tablename__ = "chapters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    index: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    start_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    end_seconds: Mapped[float | None] = mapped_column(Float)
    file_path: Mapped[str | None] = mapped_column(Text)

    book: Mapped["Book"] = relationship(back_populates="chapters")


class PlaybackPosition(Base):
    __tablename__ = "playback_positions"
    __table_args__ = (UniqueConstraint("user_id", "book_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    position_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    chapter_index: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)
    is_finished: Mapped[bool] = mapped_column(Boolean, default=False)

    book: Mapped["Book"] = relationship(back_populates="progress")


class Artist(Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(500), nullable=False, unique=True)
    added_at: Mapped[datetime] = mapped_column(default=_utcnow)

    albums: Mapped[list["Album"]] = relationship(
        back_populates="artist", cascade="all, delete-orphan"
    )
    tracks: Mapped[list["Track"]] = relationship(back_populates="artist")


class Album(Base):
    __tablename__ = "albums"
    # Identity is folder_path (unique below). The same (artist, title) can
    # legitimately appear under multiple genre folders in Todd's library
    # (e.g., a Lovage album cross-filed under both "Rock" and
    # "Ambient, Electronic, Trip-Hop").

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artist_id: Mapped[int] = mapped_column(
        ForeignKey("artists.id", ondelete="CASCADE"), index=True
    )
    genre: Mapped[str | None] = mapped_column(String(200), index=True)
    year: Mapped[int | None] = mapped_column(Integer)
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    track_count: Mapped[int] = mapped_column(Integer, default=0)
    has_cover: Mapped[bool] = mapped_column(Boolean, default=False)
    folder_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    added_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)

    artist: Mapped["Artist"] = relationship(back_populates="albums")
    tracks: Mapped[list["Track"]] = relationship(
        back_populates="album",
        cascade="all, delete-orphan",
        order_by="(Track.disc_number, Track.track_number)",
    )


class Track(Base):
    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    album_id: Mapped[int] = mapped_column(
        ForeignKey("albums.id", ondelete="CASCADE"), index=True
    )
    artist_id: Mapped[int] = mapped_column(
        ForeignKey("artists.id", ondelete="CASCADE"), index=True
    )
    disc_number: Mapped[int] = mapped_column(Integer, default=1)
    track_number: Mapped[int] = mapped_column(Integer, default=0)
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    file_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    file_hash: Mapped[str | None] = mapped_column(String(64))
    # #ride0928: music | podcast | clip | ambient. Only 'music' goes into DJ mixes/pools.
    content_kind: Mapped[str] = mapped_column(
        String(20), default="music", server_default="music", nullable=False, index=True
    )
    # #3255: EBU R128 integrated loudness (LUFS), filled by scripts/measure_loudness.py.
    loudness_lufs: Mapped[float | None] = mapped_column(Float, nullable=True)
    true_peak_dbtp: Mapped[float | None] = mapped_column(Float, nullable=True)  # #5683 caps the raise
    # #2806: 0-100 measured energy (loudness + onset density), filled by scripts/measure_energy.py.
    energy: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # #1002: tempo + key from scripts/measure_tempo_key.py. musical_key is a Camelot
    # code ('8B' = C major, '8A' = A minor); beat_offset = first beat (s) mod one beat.
    bpm: Mapped[float | None] = mapped_column(Float, nullable=True)
    bpm_conf: Mapped[float | None] = mapped_column(Float, nullable=True)
    beat_offset: Mapped[float | None] = mapped_column(Float, nullable=True)
    musical_key: Mapped[str | None] = mapped_column(String(4), nullable=True)
    key_conf: Mapped[float | None] = mapped_column(Float, nullable=True)
    # #8707: id of the canonical copy of this recording (dedup.py). Set = hidden from
    # the flat library lists; still in its own folder/album, playlists and the DJ.
    duplicate_of: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # #5682: stream a copy cut here (trailing silence / hidden bit); the file itself is never edited.
    end_trim_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    # #4921: how the served audio ENDS ('cliff' stops dead, 'stinger' ends on a hit, 'natural');
    # tail_trim = the end_trim_seconds it was measured at, so a new trim relabels it.
    tail_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)  # #4921
    tail_trim: Mapped[float | None] = mapped_column(Float, nullable=True)  # #4921
    added_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)

    album: Mapped["Album"] = relationship(back_populates="tracks")
    artist: Mapped["Artist"] = relationship(back_populates="tracks")
    playlist_entries: Mapped[list["PlaylistTrack"]] = relationship(
        back_populates="track", cascade="all, delete-orphan"
    )
    play_stats: Mapped[list["PlayStat"]] = relationship(
        back_populates="track", cascade="all, delete-orphan"
    )


class Playlist(Base):
    __tablename__ = "playlists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(500), nullable=False)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)

    entries: Mapped[list["PlaylistTrack"]] = relationship(
        back_populates="playlist",
        cascade="all, delete-orphan",
        order_by="PlaylistTrack.position",
    )


class PlaylistTrack(Base):
    __tablename__ = "playlist_tracks"
    __table_args__ = (UniqueConstraint("playlist_id", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    playlist_id: Mapped[int] = mapped_column(
        ForeignKey("playlists.id", ondelete="CASCADE"), index=True
    )
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    playlist: Mapped["Playlist"] = relationship(back_populates="entries")
    track: Mapped["Track"] = relationship(back_populates="playlist_entries")


class PlayStat(Base):
    __tablename__ = "play_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    event: Mapped[str] = mapped_column(String(20), nullable=False)
    played_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    timestamp: Mapped[datetime] = mapped_column(default=_utcnow, index=True)

    track: Mapped["Track"] = relationship(back_populates="play_stats")


class TrackRating(Base):
    """Todd's 1-5 star rating for a track (#3024).

    Its own table rather than a Favorite row: Favorite is binary with a
    polymorphic string key and no room for a score. Tracks only — the DJ
    reasons about what to play next, and a starred album says much less about
    the next three minutes than a starred track does.

    Distinct from the MCP-side `recs` table, which rates RECOMMENDATIONS the
    DJ made about music that may not be in the library at all. These are
    ratings of tracks that exist here.
    """

    __tablename__ = "track_ratings"
    __table_args__ = (UniqueConstraint("user_id", "track_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    # #6117: stars in 0.5 steps. The column was declared INTEGER; SQLite's
    # affinity keeps 4.5 as REAL there, so no table change was needed.
    rating: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str] = mapped_column(String(500), default="")
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow)


class DjTrackWeight(Base):
    """How likely the pool is to pick a track, learned from Todd's rides (#4057).

    1.0 is neutral. Weight 0 is a soft, reversible drop: the pool skips it and
    a 4+ star rating restores it (dj_learn.restore). Only Todd's own skips move
    it down; DJ-initiated skips are attributed away by dj_learn.
    """

    __tablename__ = "dj_track_weights"

    track_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    ride_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    skip_rides: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow)


class DjLearnRun(Base):
    """One ride's learning pass (#4057); its presence makes a replay a no-op."""

    __tablename__ = "dj_learn_runs"

    ride_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    since: Mapped[datetime] = mapped_column()
    until: Mapped[datetime] = mapped_column()
    summary: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)


# Favorite uses a polymorphic key so genres (string-keyed) and
# tracks/albums/artists/books (int-keyed) share one table.
class Favorite(Base):
    __tablename__ = "favorites"
    __table_args__ = (UniqueConstraint("user_id", "entity_type", "entity_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    entity_key: Mapped[str] = mapped_column(String(500), nullable=False)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)


class TrackTagRepair(Base):
    """A proposed correction to one file's artist/title, and the case for it.

    An OVERLAY, not an edit. Todd's original files are never rewritten and the
    YouTube channel tag stays where it is, because it is the evidence — once
    overwritten there is no second opinion left to appeal to.

    Keyed by `file_path` rather than `track_id` for a specific reason: the music
    scanner used to delete every track in a changed album and re-insert it, and
    `tracks.id` is a plain INTEGER PRIMARY KEY, so SQLite reuses rowids. A
    repair bound to a track id would follow the id onto a DIFFERENT song. The
    path outlives the row; `source_url` (the YouTube URL from the file's comment
    tag) outlives even a rename, which is why both are kept.

    `status` gates writing, and only `high` confidence is ever set to `applied`
    automatically. A wrong artist is worse than a blank one: identity keys
    derive from normalized(title, artist), so a bad guess quietly poisons
    ratings and cooldown, while a blank one only limits them.
    """

    __tablename__ = "track_tag_repairs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    source_url: Mapped[str | None] = mapped_column(String(500), index=True)
    proposed_artist: Mapped[str | None] = mapped_column(String(500))
    proposed_title: Mapped[str | None] = mapped_column(String(500))
    proposed_album: Mapped[str | None] = mapped_column(String(500))
    confidence: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(20), default="parser", nullable=False)
    evidence: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(
        String(20), default="pending_review", nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)


class DjPairNote(Base):
    """A DJ's note about a track, or about playing track_a into track_b (#ride0928).

    Lives in audiplex.db so what a persona learned on one ride ("this into that
    is a great lift", "never after the ballad") is there on the next. track_b
    NULL = a note about track_a alone.
    """

    __tablename__ = "dj_pair_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_a: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    track_b: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    persona: Mapped[str | None] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)


class RatingFloor(Base):
    """#5908: one auto-floor decision per (track, source) - the log Todd vetoes from."""

    __tablename__ = "rating_floors"
    __table_args__ = (UniqueConstraint("track_id", "source_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(Integer, index=True)
    source_id: Mapped[str] = mapped_column(String(64))  # e.g. "upload:6339"
    outcome: Mapped[str] = mapped_column(String(20))  # raised | kept | vetoed
    old_rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    new_rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    reason: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)


class DjBan(Base):
    """A track the DJ must never pick again (#2806). Reversible: delete the row.

    Honored by mix plans and pool picks, across every copy of the same
    recording. An explicit dj_play_now by id still plays: a song asked for by
    name wins.
    """

    __tablename__ = "dj_bans"

    track_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reason: Mapped[str | None] = mapped_column(Text)
    persona: Mapped[str | None] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)


class DjTrackTag(Base):
    """A mood/vibe tag the DJ put on a track (#2806): "chill", "anthem", "rainy".

    Applied by a DJ persona (or Todd), never inferred. Tags feed dj_energy_set
    filters and the 'tag' mix/pool source. Reversible: delete the row.
    """

    __tablename__ = "dj_track_tags"

    track_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tag: Mapped[str] = mapped_column(String(40), primary_key=True, index=True)
    persona: Mapped[str | None] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)


class DjClipUse(Base):
    """One play of a SAVED DJ clip (#5648): a bank clip used because every live
    render try failed. The reuse cap reads this: none within 7 days, at most 2
    in 30 days, so the fallback never becomes the same clips over and over."""

    __tablename__ = "dj_clip_uses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    clip_key: Mapped[str] = mapped_column(String(120), index=True)
    voice: Mapped[str] = mapped_column(String(50), default="")
    reason: Mapped[str | None] = mapped_column(Text)
    used_at: Mapped[datetime] = mapped_column(default=_utcnow, index=True)


class TrackAudioProfile(Base):
    """Per-track loudness profile from scripts/measure_profile.py (#7335 / #3981).

    integrated_lufs mirrors tracks.loudness_lufs. intro_quiet_s / outro_fade_s are
    None when the track never sustains a loud level. Rows are replaced on re-analysis.
    """

    __tablename__ = "track_audio_profile"

    track_id: Mapped[int] = mapped_column(Integer, ForeignKey("tracks.id"), primary_key=True)
    integrated_lufs: Mapped[float | None] = mapped_column(Float, nullable=True)
    intro_quiet_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    outro_fade_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    analyzed_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    analyzer_version: Mapped[str | None] = mapped_column(String(20), nullable=True)


class TrackDip(Base):
    """A loudness dip inside a track (#7335 / #3981): >= 8 dB below its local median for >= 2 s.

    kind is "intro", "mid" or "outro". Rows are replaced whenever the track is re-analyzed.
    """

    __tablename__ = "track_dips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(Integer, ForeignKey("tracks.id"), index=True)
    start_s: Mapped[float] = mapped_column(Float, nullable=False)
    end_s: Mapped[float] = mapped_column(Float, nullable=False)
    depth_db: Mapped[float] = mapped_column(Float, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    texture: Mapped[str | None] = mapped_column(String(24), nullable=True)  # #3981 scripts/dip_texture.py hint
    texture_conf: Mapped[float | None] = mapped_column(Float, nullable=True)  # #3981


class MusicVideoJob(Base):
    """One "Music video" render (#6172): a song, the images Todd picked, a direction.

    image_paths is a JSON list of clips {"path", "sing", "prompt"}: an absolute
    path inside image_folder (the folder he chose in the UI; the router refuses
    anything else), whether that clip lip syncs to the song, and a per-clip
    Direction override. Older rows hold plain path strings; the worker reads both. The worker process
    (music_video/worker.py) moves status queued -> analyzing -> rendering ->
    stitching -> done | failed | cancelled.
    """

    __tablename__ = "music_video_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(Integer, index=True)
    quality: Mapped[str] = mapped_column(String(10), default="draft")
    aspect: Mapped[str] = mapped_column(String(8), default="16:9")  # planner.ASPECTS key
    image_folder: Mapped[str] = mapped_column(Text)
    image_paths: Mapped[str] = mapped_column(Text)  # JSON list
    direction: Mapped[str] = mapped_column(Text, default="")
    prompt_template: Mapped[str | None] = mapped_column(Text, nullable=True)  # #6867, None = default
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    clips_total: Mapped[int] = mapped_column(Integer, default=0)
    clips_done: Mapped[int] = mapped_column(Integer, default=0)
    plan_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)


class MixNote(Base):
    """A timecoded voice note left while reviewing a long mix in /web (#7167).

    The audio is the owner's own voice: it stays as a bare file in
    settings.mix_notes_dir on this box. Pantheon fetches it with the dj-agent
    token, transcribes it locally and PUTs the text back (transcript_status
    pending -> done | failed).
    """

    __tablename__ = "mix_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    track_id: Mapped[int] = mapped_column(Integer, index=True)
    position_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    audio_file: Mapped[str] = mapped_column(String(100), nullable=False)
    mime: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript_status: Mapped[str] = mapped_column(String(12), default="pending", index=True)


class MixRegion(Base):
    """A span of a mix marked in /web review (#7332), e.g. "room for more spoken word".

    Drawn and resized over the review timeline; one row per span, owner-scoped.
    A later clip-placement pass reads them with GET /api/mix-regions?track_id=.
    The table comes from create_all at startup (no column migration needed).
    """

    __tablename__ = "mix_regions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    track_id: Mapped[int] = mapped_column(Integer, index=True)
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="spoken_word_room")
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=_utcnow, onupdate=_utcnow)


class DeviceCredential(Base):  # #7915
    """A phone that may swap its device secret for its owner's token (#7915).

    Rows are born 'pending' and only a person makes them 'approved'
    (python -m audiplex.device_auth approve ... --owner-confirmed ...). Only the
    sha256 of the secret is stored; the secret itself lives on the phone.
    """  # #7915
    __tablename__ = "device_credentials"  # #7915

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)  # #7915
    device_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)  # #7915
    secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # #7915 sha256 hex
    label: Mapped[str] = mapped_column(String(100), nullable=False, default="")  # #7915
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")  # #7915 pending|approved|revoked
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)  # #7915
    created_at: Mapped[datetime] = mapped_column(default=_utcnow)  # #7915
    approved_at: Mapped[datetime | None] = mapped_column(nullable=True)  # #7915
    approved_note: Mapped[str | None] = mapped_column(String(300), nullable=True)  # #7915 the owner's yes, as evidence
    last_used_at: Mapped[datetime | None] = mapped_column(nullable=True)  # #7915
