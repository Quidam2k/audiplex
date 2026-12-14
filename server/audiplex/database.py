from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from audiplex.config import get_settings


class Base(DeclarativeBase):
    pass


def _enable_foreign_keys(engine) -> None:
    """Make SQLite actually honour ON DELETE CASCADE (#3037).

    SQLite parses foreign keys but ignores them unless this pragma is set, and
    it is per-connection, not per-database. Without it every `ON DELETE
    CASCADE` in models.py was decoration: deleting a track left its
    `track_ratings` row behind pointing at a dead id — and since `tracks.id` is
    a plain INTEGER PRIMARY KEY, SQLite reuses rowids, so the orphan could
    later reattach to a DIFFERENT song. A rating silently moving to another
    track is worse than a rating lost.
    """

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # #3576 / failure #573: a roots rescan held the write lock long past
        # sqlite3's 5s default, so short writes (a star rating) failed with
        # 'database is locked'. Wait longer before giving up.
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()


def get_engine(database_url: str | None = None):
    url = database_url or get_settings().database_url
    engine = create_engine(url, connect_args={"check_same_thread": False})
    _enable_foreign_keys(engine)
    return engine


def get_session_factory(engine=None):
    if engine is None:
        engine = get_engine()
    return sessionmaker(bind=engine)


# Default session factory — overridden in tests
_engine = None
_SessionLocal = None


def _migrate_book_category(engine):
    inspector = inspect(engine)
    if "books" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("books")}
    if "category" in columns:
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE books ADD COLUMN category VARCHAR(50) "
            "NOT NULL DEFAULT 'audiobook_clean'"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_books_category ON books (category)"
        ))


def _migrate_chapter_file_path(engine):
    inspector = inspect(engine)
    if "chapters" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("chapters")}
    if "file_path" in cols:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE chapters ADD COLUMN file_path TEXT"))


def _migrate_book_series_raw(engine):
    """Add series_raw column and seed it from the old `series` value.

    Before this migration, the scanner stored the raw album tag in `series`.
    After it, `series` holds the parsed series name and `series_raw` keeps
    the original tag so the parser can be re-run on every scan.
    """
    inspector = inspect(engine)
    if "books" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("books")}
    if "series_raw" in cols:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE books ADD COLUMN series_raw VARCHAR(500)"))
        conn.execute(text("UPDATE books SET series_raw = series"))


def _migrate_book_series_source(engine):
    """Add series_source column to track where series info came from."""
    inspector = inspect(engine)
    if "books" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("books")}
    if "series_source" in cols:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE books ADD COLUMN series_source VARCHAR(20)"))
        conn.execute(text(
            "UPDATE books SET series_source = 'tag' WHERE series IS NOT NULL"
        ))


def _migrate_create_users_table(engine):
    """Create the users table for auth."""
    inspector = inspect(engine)
    if "users" in inspector.get_table_names():
        return
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE users ("
            "  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,"
            "  username VARCHAR(100) NOT NULL UNIQUE,"
            "  password_hash VARCHAR(200) NOT NULL,"
            "  display_name VARCHAR(200) NOT NULL,"
            "  is_admin BOOLEAN DEFAULT 0,"
            "  created_at TIMESTAMP"
            ")"
        ))


def _migrate_add_user_id_columns(engine):
    """Add user_id FK column to tables that need per-user scoping."""
    inspector = inspect(engine)
    targets = ["playback_positions", "playlists", "favorites", "play_stats"]
    for table_name in targets:
        if table_name not in inspector.get_table_names():
            continue
        cols = {c["name"] for c in inspector.get_columns(table_name)}
        if "user_id" in cols:
            continue
        with engine.begin() as conn:
            conn.execute(text(
                f"ALTER TABLE {table_name} ADD COLUMN user_id INTEGER REFERENCES users(id)"
            ))


def _migrate_playback_positions_constraint(engine):
    """Recreate playback_positions with (user_id, book_id) unique constraint."""
    inspector = inspect(engine)
    if "playback_positions" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("playback_positions")}
    if "user_id" not in cols:
        return
    for uc in inspector.get_unique_constraints("playback_positions"):
        if set(uc.get("column_names", [])) == {"user_id", "book_id"}:
            return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE playback_positions RENAME TO _pp_old"))
        conn.execute(text(
            "CREATE TABLE playback_positions ("
            "  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,"
            "  book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,"
            "  user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,"
            "  position_seconds REAL DEFAULT 0.0,"
            "  chapter_index INTEGER DEFAULT 0,"
            "  updated_at TIMESTAMP,"
            "  is_finished BOOLEAN DEFAULT 0,"
            "  UNIQUE(user_id, book_id)"
            ")"
        ))
        conn.execute(text(
            "INSERT INTO playback_positions"
            "  (id, book_id, user_id, position_seconds, chapter_index, updated_at, is_finished)"
            " SELECT id, book_id, user_id, position_seconds, chapter_index, updated_at, is_finished"
            " FROM _pp_old"
        ))
        conn.execute(text("DROP TABLE _pp_old"))


def _migrate_favorites_constraint(engine):
    """Recreate favorites with (user_id, entity_type, entity_key) unique constraint."""
    inspector = inspect(engine)
    if "favorites" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("favorites")}
    if "user_id" not in cols:
        return
    for uc in inspector.get_unique_constraints("favorites"):
        if set(uc.get("column_names", [])) == {"user_id", "entity_type", "entity_key"}:
            return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE favorites RENAME TO _fav_old"))
        conn.execute(text(
            "CREATE TABLE favorites ("
            "  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,"
            "  entity_type VARCHAR(20) NOT NULL,"
            "  entity_key VARCHAR(500) NOT NULL,"
            "  user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,"
            "  created_at TIMESTAMP,"
            "  UNIQUE(user_id, entity_type, entity_key)"
            ")"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_favorites_entity_type ON favorites (entity_type)"
        ))
        conn.execute(text(
            "INSERT INTO favorites (id, entity_type, entity_key, user_id, created_at)"
            " SELECT id, entity_type, entity_key, user_id, created_at FROM _fav_old"
        ))
        conn.execute(text("DROP TABLE _fav_old"))


def _migrate_create_track_tag_repairs(engine):
    """Create the tag-repair overlay table (#3037).

    Keyed by file_path, not track_id — see models.TrackTagRepair on why binding
    a repair to a reusable rowid would eventually move it onto another song.
    """
    inspector = inspect(engine)
    if "track_tag_repairs" in inspector.get_table_names():
        return
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE track_tag_repairs ("
            "  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,"
            "  file_path TEXT NOT NULL UNIQUE,"
            "  source_url VARCHAR(500),"
            "  proposed_artist VARCHAR(500),"
            "  proposed_title VARCHAR(500),"
            "  proposed_album VARCHAR(500),"
            "  confidence VARCHAR(20) NOT NULL,"
            "  source VARCHAR(20) NOT NULL DEFAULT 'parser',"
            "  evidence TEXT DEFAULT '',"
            "  status VARCHAR(20) NOT NULL DEFAULT 'pending_review',"
            "  created_at TIMESTAMP,"
            "  updated_at TIMESTAMP"
            ")"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_track_tag_repairs_status"
            " ON track_tag_repairs (status)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_track_tag_repairs_confidence"
            " ON track_tag_repairs (confidence)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_track_tag_repairs_source_url"
            " ON track_tag_repairs (source_url)"
        ))


def _migrate_create_dj_mix_specs(engine):
    """Create the DJ mix spec table (#5470/#5473/#5477).

    Stores named mix specifications: sources, balance, ahead depth, and
    cue list (patter + track injections at specific points).
    """
    inspector = inspect(engine)
    if "dj_mix_specs" in inspector.get_table_names():
        return
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE dj_mix_specs ("
            "  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,"
            "  name VARCHAR(100) NOT NULL UNIQUE,"
            "  request_text TEXT,"
            "  sources_json TEXT NOT NULL,"
            "  balance VARCHAR(20) NOT NULL DEFAULT 'even',"
            "  ahead INTEGER NOT NULL DEFAULT 4,"
            "  exclude_recent_hours REAL NOT NULL DEFAULT 12,"
            "  notes_json TEXT,"
            "  last_counts_json TEXT,"
            "  priority_lane INTEGER,"  # #1006: NULL = off
            "  created_at TIMESTAMP,"
            "  updated_at TIMESTAMP"
            ")"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dj_mix_specs_name ON dj_mix_specs (name)"
        ))


def _migrate_spec_priority_lane(engine):  # #1006
    """A spec opts its pool into the DJ "priorities" lane; NULL/0 = no lane."""
    inspector = inspect(engine)
    if "dj_mix_specs" not in inspector.get_table_names():
        return
    if "priority_lane" in {col["name"] for col in inspector.get_columns("dj_mix_specs")}:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE dj_mix_specs ADD COLUMN priority_lane INTEGER"))


def _migrate_track_content_kind(engine):  # #ride0928
    inspector = inspect(engine)
    if "tracks" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("tracks")}
    if "content_kind" in columns:
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE tracks ADD COLUMN content_kind VARCHAR(20) NOT NULL DEFAULT 'music'"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_tracks_content_kind ON tracks (content_kind)"
        ))


def _migrate_track_loudness(engine):  # #3255
    inspector = inspect(engine)
    if "tracks" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("tracks")}
    if "loudness_lufs" in columns:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE tracks ADD COLUMN loudness_lufs FLOAT"))


def _migrate_track_end_trim(engine):  # #5682
    inspector = inspect(engine)
    if "tracks" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("tracks")}
    if "end_trim_seconds" in columns:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE tracks ADD COLUMN end_trim_seconds FLOAT"))


def _migrate_track_tail_kind(engine):  # #4921
    inspector = inspect(engine)
    if "tracks" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("tracks")}
    with engine.begin() as conn:  # #4921
        if "tail_kind" not in columns:
            conn.execute(text("ALTER TABLE tracks ADD COLUMN tail_kind VARCHAR(8)"))  # #4921
        if "tail_trim" not in columns:
            conn.execute(text("ALTER TABLE tracks ADD COLUMN tail_trim FLOAT"))  # #4921


def _migrate_book_loudness(engine):  # #4222
    inspector = inspect(engine)
    if "books" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("books")}
    if "loudness_lufs" in columns:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE books ADD COLUMN loudness_lufs FLOAT"))


def _migrate_true_peak(engine):  # #5683
    inspector = inspect(engine)
    for table in ("tracks", "books"):
        if table not in inspector.get_table_names():
            continue
        if "true_peak_dbtp" in {col["name"] for col in inspector.get_columns(table)}:
            continue
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN true_peak_dbtp FLOAT"))


def _migrate_book_moov(engine):  # #4217
    inspector = inspect(engine)
    if "books" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("books")}
    with engine.begin() as conn:
        for col in ("moov_offset", "moov_size"):
            if col not in columns:
                conn.execute(text(f"ALTER TABLE books ADD COLUMN {col} INTEGER"))


def _migrate_track_energy(engine):  # #2806
    inspector = inspect(engine)
    if "tracks" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("tracks")}
    if "energy" in columns:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE tracks ADD COLUMN energy INTEGER"))


def _migrate_music_video_prompt_template(engine):  # #6867
    inspector = inspect(engine)
    if "music_video_jobs" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("music_video_jobs")}
    if "prompt_template" in columns:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE music_video_jobs ADD COLUMN prompt_template TEXT"))


def _migrate_music_video_aspect(engine):  # #6172
    inspector = inspect(engine)
    if "music_video_jobs" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("music_video_jobs")}
    if "aspect" in columns:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE music_video_jobs ADD COLUMN aspect VARCHAR(8) DEFAULT '16:9'"))


TEMPO_KEY_COLUMNS = (("bpm", "FLOAT"), ("bpm_conf", "FLOAT"), ("beat_offset", "FLOAT"),
                     ("musical_key", "VARCHAR(4)"), ("key_conf", "FLOAT"))


def _migrate_track_tempo_key(engine):  # #1002
    inspector = inspect(engine)
    if "tracks" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("tracks")}
    missing = [(n, t) for n, t in TEMPO_KEY_COLUMNS if n not in columns]
    if not missing:
        return
    with engine.begin() as conn:
        for name, typ in missing:
            conn.execute(text(f"ALTER TABLE tracks ADD COLUMN {name} {typ}"))


def _migrate_track_audio_profile(engine):  # #7335 / #3981
    """Create track_audio_profile and track_dips if missing (idempotent)."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "tracks" not in tables:
        return
    with engine.begin() as conn:
        if "track_audio_profile" not in tables:
            conn.execute(text(
                "CREATE TABLE track_audio_profile ("
                " track_id INTEGER PRIMARY KEY REFERENCES tracks(id),"
                " integrated_lufs FLOAT, intro_quiet_s FLOAT, outro_fade_s FLOAT,"
                " duration_s FLOAT, analyzed_at VARCHAR(40), analyzer_version VARCHAR(20))"
            ))
        if "track_dips" not in tables:
            conn.execute(text(
                "CREATE TABLE track_dips ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " track_id INTEGER NOT NULL REFERENCES tracks(id),"
                " start_s FLOAT NOT NULL, end_s FLOAT NOT NULL,"
                " depth_db FLOAT NOT NULL, kind VARCHAR(10) NOT NULL)"
            ))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_track_dips_track_id ON track_dips (track_id)"))
        dip_columns = {r[1] for r in conn.execute(text("PRAGMA table_info(track_dips)"))}  # #3981
        if "texture" not in dip_columns:  # #3981
            conn.execute(text("ALTER TABLE track_dips ADD COLUMN texture VARCHAR(24)"))  # #3981
        if "texture_conf" not in dip_columns:  # #3981
            conn.execute(text("ALTER TABLE track_dips ADD COLUMN texture_conf FLOAT"))  # #3981


def _migrate_book_shelf(engine):  # #7333
    inspector = inspect(engine)  # #7333
    if "books" not in inspector.get_table_names():  # #7333
        return  # #7333
    columns = {col["name"] for col in inspector.get_columns("books")}  # #7333
    with engine.begin() as conn:  # #7333
        if "shelf" not in columns:  # #7333
            conn.execute(text("ALTER TABLE books ADD COLUMN shelf VARCHAR(20)"))  # #7333
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_books_shelf ON books (shelf)"))  # #7333 every boot: survives an interrupted first run
        if "collection" not in columns:  # #7333
            conn.execute(text("ALTER TABLE books ADD COLUMN collection VARCHAR(200)"))  # #7333


def _migrate_user_token_epoch(engine):  # #16867 per-user token revocation
    inspector = inspect(engine)  # #16867
    if "users" not in inspector.get_table_names():  # #16867
        return  # #16867
    columns = {col["name"] for col in inspector.get_columns("users")}  # #16867
    if "token_epoch" not in columns:  # #16867
        with engine.begin() as conn:  # #16867
            conn.execute(text("ALTER TABLE users ADD COLUMN token_epoch INTEGER NOT NULL DEFAULT 0"))  # #16867


def _migrate_track_duplicate_of(engine):  # #8707
    inspector = inspect(engine)
    if "tracks" not in inspector.get_table_names():
        return
    if "duplicate_of" in {col["name"] for col in inspector.get_columns("tracks")}:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE tracks ADD COLUMN duplicate_of INTEGER"))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_tracks_duplicate_of ON tracks (duplicate_of)"
        ))


def init_db(database_url: str | None = None):
    """Initialize the database engine and session factory.

    Skips re-initialization if already set up (e.g. in tests).
    """
    global _engine, _SessionLocal
    if _engine is not None:
        Base.metadata.create_all(bind=_engine)
        return _engine
    _engine = get_engine(database_url)
    _SessionLocal = sessionmaker(bind=_engine)
    _migrate_book_category(_engine)
    _migrate_chapter_file_path(_engine)
    _migrate_book_series_raw(_engine)
    _migrate_book_series_source(_engine)
    _migrate_create_users_table(_engine)
    _migrate_add_user_id_columns(_engine)
    _migrate_playback_positions_constraint(_engine)
    _migrate_favorites_constraint(_engine)
    _migrate_create_track_tag_repairs(_engine)
    _migrate_create_dj_mix_specs(_engine)
    _migrate_spec_priority_lane(_engine)  # #1006
    _migrate_track_content_kind(_engine)  # #ride0928 (dj_pair_notes comes from create_all)
    _migrate_track_loudness(_engine)  # #3255
    _migrate_track_end_trim(_engine)  # #5682
    _migrate_track_tail_kind(_engine)  # #4921
    _migrate_book_loudness(_engine)  # #4222
    _migrate_track_energy(_engine)  # #2806 (dj_track_tags comes from create_all)
    _migrate_track_tempo_key(_engine)  # #1002
    _migrate_music_video_prompt_template(_engine)  # #6867
    _migrate_music_video_aspect(_engine)  # #6172
    _migrate_track_audio_profile(_engine)  # #7335 / #3981
    _migrate_track_duplicate_of(_engine)  # #8707
    _migrate_true_peak(_engine)  # #5683
    _migrate_book_moov(_engine)  # #4217
    _migrate_book_shelf(_engine)  # #7333
    _migrate_user_token_epoch(_engine)  # #16867
    from audiplex import start_claim  # #5848 A1 persisted first-one-there-wins claims
    start_claim.ensure_table(_engine)  # #5848 A1
    Base.metadata.create_all(bind=_engine)
    return _engine


def get_db():
    """FastAPI dependency that yields a database session."""
    if _SessionLocal is None:
        init_db()
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()
