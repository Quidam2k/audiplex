"""Audiplex — self-hosted audiobook server."""

import asyncio
import logging
import re  # #8154
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from audiplex.config import cors_origins_at_import, get_settings  # #16867
from audiplex.database import get_db, init_db
from audiplex.routers import app as app_router
from audiplex.routers import files as files_router  # #5485
from audiplex.routers import buckets as buckets_router  # #11055
from audiplex.routers import mix_notes as mix_notes_router  # #7167
from audiplex.routers import mix_regions as mix_regions_router  # #7332
from audiplex.routers import mix_waypoints as mix_waypoints_router  # #7344
from audiplex.routers import migration as migration_router  # #7052
from audiplex.routers import dj_learn as dj_learn_router  # #4057
from audiplex.routers import (
    auth_router,
    dj_voice,
    library,
    music,
    music_video,
    playback,
    progress,
    streaming,
    web,
)
from audiplex.scanner import scan_library

logger = logging.getLogger("audiplex")


class _RedactSig(logging.Filter):  # #8154
    """Keep signed-URL signatures (?sig=, /web's book streams and music videos) out of the access log."""

    _RE = re.compile(r"([?&]sig=)[^&\s\"]+")  # #8154

    def filter(self, record: logging.LogRecord) -> bool:  # #8154
        if isinstance(record.args, tuple):  # #8154 uvicorn.access always logs (client, method, path, ver, status)
            record.args = tuple(self._RE.sub(r"\1REDACTED", a) if isinstance(a, str) else a for a in record.args)  # #8154
        return True  # #8154


logging.getLogger("uvicorn.access").addFilter(_RedactSig())  # #8154


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: create tables and optionally scan library."""
    logging.basicConfig(level=logging.INFO)
    settings = get_settings()

    logger.info("Starting Audiplex server")
    init_db(settings.database_url)
    try:  # #7333 fill the shelf columns now, not only at the next scan (a fresh migration leaves them NULL)
        from audiplex.database import get_db as _get_db  # #7333
        from audiplex.shelves import apply_shelves  # #7333
        _gen = _get_db()  # #7333
        _db = next(_gen)  # #7333
        try:  # #7333
            logger.info("Shelves: %d book(s) reclassified", apply_shelves(_db))  # #7333
        finally:  # #7333
            _gen.close()  # #7333
    except Exception:  # #7333
        logger.error("Shelves: startup apply failed (books stay where they were)", exc_info=True)  # #7333

    if settings.scan_on_startup:
        logger.info("Running startup library scan...")
        db_gen = get_db()
        db = next(db_gen)
        try:
            result = scan_library(db, settings.library_roots, settings.cover_cache_dir)
            logger.info(
                f"Scan complete: {result.added} added, {result.updated} updated, "
                f"{result.removed} removed, {len(result.errors)} errors"
            )
        finally:
            try:
                next(db_gen)
            except StopIteration:
                pass

    # DJ trigger clock feed: quarter chimes + clock cues (#5499).
    from audiplex import dj_triggers
    from audiplex.playback_bus import bus

    ticker = asyncio.create_task(dj_triggers.run_ticker(bus))
    # #3505: verified stop-after-current / fade-then-pause jobs.
    from audiplex import scheduled_stop

    stop_ticker = asyncio.create_task(scheduled_stop.run_ticker(bus))
    # #9295: new meditation files appear without a restart (add-only).
    from audiplex import meditation_watch

    meditation_ticker = asyncio.create_task(meditation_watch.run_ticker())
    _resume_music_video_worker(settings)
    try:
        yield
    finally:
        ticker.cancel()
        stop_ticker.cancel()
        meditation_ticker.cancel()
        dj_triggers.set_loop(None)


def _resume_music_video_worker(settings):
    """#6172: a restart mid-render picks the queue back up (finished clips are kept)."""
    from pathlib import Path

    from audiplex.database import _SessionLocal
    from audiplex.models import MusicVideoJob
    from audiplex.music_video import worker

    db = _SessionLocal()
    try:
        active = db.query(MusicVideoJob).filter(MusicVideoJob.status.in_(worker.ACTIVE)).count()
    finally:
        db.close()
    if active and worker.spawn_worker(Path(settings.music_video_dir).resolve()):
        logger.info("Music-video worker restarted for %d queued job(s)", active)


app = FastAPI(title="Audiplex", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins_at_import(),  # #16867 was ["*"]
    allow_credentials=False,  # #16867 bearer tokens, never cookies
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router.router)
app.include_router(library.router)
app.include_router(streaming.router)
app.include_router(progress.router)
app.include_router(music.router)
app.include_router(playback.router)
app.include_router(dj_voice.router)
app.include_router(dj_learn_router.router)  # #4057
app.include_router(music_video.router)  # #6172
app.include_router(app_router.router)
app.include_router(files_router.router)  # #5485
app.include_router(buckets_router.router)  # #11055 DJ buckets for /web
app.include_router(mix_notes_router.router)  # #7167 mix review voice notes
app.include_router(mix_regions_router.router)  # #7332 mix review spans
app.include_router(mix_waypoints_router.router)  # #7344 mix review jump markers (reads #7246 sidecar)
app.include_router(migration_router.router)  # #7052 P3 export inventory
app.include_router(web.router)  # #2806 browser UI at /web


@app.get("/api/health")
def health():
    return {"status": "ok"}
