import os
import secrets
import tempfile
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings


class LibraryRoot(BaseModel):
    path: str
    category: str = "audiobook_clean"  # "audiobook_clean" | "audiobook_misc" | "scrape" (#4047) | "spoken_word" (#8338)
    # Music only (#5448): folders under this root to leave out of the scan,
    # relative to the root. "." means the root's own loose files. Used when a
    # removable drive holds the full tree and part of it has been copied to a
    # permanent root, so the copy isn't catalogued twice.
    exclude: list[str] = Field(default_factory=list)
    # Music only (#ride0928): music | podcast | clip | ambient for every track
    # under this root. Unset = folder-name rules (scanners/music.py), else music.
    content_kind: str | None = None


class Settings(BaseSettings):
    library_roots: list[LibraryRoot] = Field(default_factory=list)
    library_paths: list[str] = Field(default_factory=list)  # legacy shim
    database_url: str = "sqlite:///./audiplex.db"
    host: str = "0.0.0.0"
    port: int = 8100
    cover_cache_dir: str = "./covers"
    dj_clip_dir: str = "./dj_clips"
    # #6172 music videos: job clips, finished mp4s and the analysis cache.
    music_video_dir: str = "./music_videos"
    # #7167 mix review voice notes (the owner's own audio; never leaves this box).
    mix_notes_dir: str = "./mix_notes"
    # #7052 P3: the old phone app's export inventories (every upload kept).
    migration_dir: str = "./migration"
    scan_on_startup: bool = True
    apk_output_dir: str = "../android/app/build/outputs/apk/debug"
    jwt_secret: str = ""
    token_expiry_hours: int = 720
    # #16867: browser origins allowed to call this API cross-origin. Empty: no
    # client needs it (the app and scripts send no Origin; the /web page is
    # same-origin). It was "*", which let any page on any device read every
    # bearer-free response. Add an exact origin here if a real client needs it.
    cors_origins: list[str] = Field(default_factory=list)  # #16867
    dj_owner_username: str = "admin"
    # #7915: the owner's phone signs in with a paired device secret instead of a password
    # (POST /api/auth/device; pairing is approved by a person via python -m audiplex.device_auth).
    # Off = that endpoint answers 404. Ships dormant: turning it on is the owner's decision.
    device_auth_enabled: bool = False  # #7915
    # Recency cooldown (#948). Twenty minutes at BOTH levels is Todd's stated
    # number, not a derived one — revisit the work-level figure against real
    # listening data rather than guessing a different one now.
    dj_recording_cooldown_minutes: int = 20
    dj_work_cooldown_minutes: int = 20
    # #1006 (Todd msg 21355): "YouTube folder + Cirque heavier WITHOUT looping the same
    # 12 songs". Members of a group are boosted inside every pool lane; a pool whose
    # spec opts in (priority_lane) also gets a "priorities" lane of all members. A member
    # heard within dj_priority_cooldown_days is not picked fresh, and no group takes more
    # than max_share of any dj_priority_share_window tracks (~an hour). [] turns it off.
    dj_priority_groups: list[dict] = Field(default_factory=lambda: [
        {"name": "youtube", "folder_segments": ["Todd Walker - music"], "boost": 1.5},
        {"name": "cirque", "folder_segments": ["Cirque Du Soleil"],
         "artists": ["Cirque du Soleil"], "boost": 1.5},
    ])
    dj_priority_cooldown_days: float = 7.0
    dj_priority_max_share: float = 0.34
    dj_priority_share_window: int = 15
    # #5867: the phone's shuffle keeps versions of one song at least this far apart
    # (more on a long list; see shuffle_spacing). 0 turns the spacing off.
    shuffle_work_gap_minutes: int = 60
    # #7109: per-track gain normalization for music. If enabled, each track is
    # attenuated (never boosted) to reach the target loudness level.
    # Persona TTS measures ~-20 LUFS (#7136, 40 renders, -18.5..-20.6; #3504
    # re-measured 43 clips, median -19.8). #3504 Todd msg 42748: music MATCHES
    # the voices ("once the music levels match your voice levels, I'm good"),
    # so -20, not #7136's -24 (4 LU under, which he found too quiet at max volume).
    normalize_music: bool = False
    music_target_lufs: float = -20.0  # #3504
    # #4118: how far a quiet track may be RAISED toward the target. 0 = attenuate-only
    # (old apps never raise; a raise needs the app's LoudnessEnhancer limiter).
    music_max_boost_db: float = 0.0
    # #5683: a raise never pushes a track's measured true peak past this (dBTP). A peak
    # that is not measured yet keeps the raise at unknown_peak_max_boost_db (the old +6).
    true_peak_ceiling_dbtp: float = -1.5
    unknown_peak_max_boost_db: float = 6.0
    # #5683: dB of peak the app's limiter may shave on a raise (what +6 always did). 0 = strict ceiling.
    limiter_budget_db: float = 6.0
    # #3501 Todd 10/20 (Pantheon msg 46601): if a DJ ride shows 2+ too-quiet presses, the
    # DJ music drops 3 dB. Applied to the served music target ONLY while a DJ pool runs;
    # cut-only, clamped to -12. 0 = off (default). Flip on Todd's word: DJ_MUSIC_OFFSET_DB=-3.
    dj_music_offset_db: float = 0.0
    # #4222 Todd 10/9: voices are never cut; books are RAISED to the voice level.
    # Served by GET /api/playback/gain/book/{id}; the app applies it post-trip.
    # The voices' FILE level; as heard they get up to +9.5 dB from TtsBoost, so
    # raise this to the heard level post-trip or most books get no raise (#4222).
    book_target_lufs: float = -20.0
    book_max_boost_db: float = 12.0  # gain above 1.0 needs a limiter on the phone
    # #4056: pool picks lean on song memory (#3984): a linked song weighs 2x
    # inside its lane. Rotation is untouched. False is the rollback.
    dj_context_picks: bool = True

    @model_validator(mode="after")
    def _ensure_jwt_secret(self):
        if not self.jwt_secret:
            self.jwt_secret = secrets.token_hex(32)
        return self

    @model_validator(mode="after")
    def _fold_legacy_library_paths(self):
        if not self.library_roots and self.library_paths:
            self.library_roots = [LibraryRoot(path=p) for p in self.library_paths]
        return self


def _load_yaml_config(config_path: Path | None = None) -> dict:
    """Load config.yaml from the given path or default locations."""
    if config_path and config_path.exists():
        with open(config_path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    # Check common locations
    candidates = [
        Path("config.yaml"),
        Path(__file__).parent.parent / "config.yaml",
    ]
    for path in candidates:
        if path.exists():
            with open(path, encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
    return {}


def _resolve_config_path(config_path: str | None = None) -> Path:
    """The config.yaml to read/write: explicit path, first existing default, else the cwd default."""
    yaml_path = Path(config_path) if config_path else None
    if yaml_path and yaml_path.exists():
        return yaml_path
    candidates = [Path("config.yaml"), Path(__file__).parent.parent / "config.yaml"]
    for p in candidates:
        if p.exists():
            return p
    return candidates[0]


def _write_yaml_atomic(yaml_path: Path, data: dict) -> None:
    """Write config.yaml via a temp file + rename so a crash mid-write can't
    truncate the file (it holds the JWT secret and library roots)."""
    fd, tmp_name = tempfile.mkstemp(
        dir=str(yaml_path.parent) or ".", suffix=".tmp", text=True
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, default_flow_style=False, allow_unicode=True)
        os.replace(tmp_name, yaml_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _persist_jwt_secret(secret: str, config_path: str | None = None):
    """Write a generated JWT secret back to config.yaml so it survives restarts."""
    yaml_path = _resolve_config_path(config_path)

    data: dict = {}
    if yaml_path.exists():
        with open(yaml_path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

    data["jwt_secret"] = secret
    _write_yaml_atomic(yaml_path, data)


def set_library_roots_for_category(
    category: str, paths: list[str], config_path: str | None = None
) -> None:
    """Replace all library roots of one category with `paths`, leaving other
    categories untouched. Persists to config.yaml and clears the settings cache
    so the change takes effect on the next get_settings() without a restart.
    """
    yaml_path = _resolve_config_path(config_path)

    data: dict = {}
    if yaml_path.exists():
        with open(yaml_path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

    existing = data.get("library_roots") or []
    kept = [
        r for r in existing
        if not (isinstance(r, dict) and r.get("category") == category)
    ]
    # Keep per-root options (e.g. `exclude`, #5448) for paths that survive.
    prior = {
        r["path"]: r for r in existing
        if isinstance(r, dict) and r.get("category") == category and r.get("path")
    }
    kept.extend(prior.get(p) or {"path": p, "category": category} for p in paths)
    data["library_roots"] = kept

    _write_yaml_atomic(yaml_path, data)

    get_settings.cache_clear()


def cors_origins_at_import() -> list[str]:  # #16867
    """The CORS allow-list, read when main.py builds the app. Read-only on
    purpose: get_settings() would persist a fresh jwt_secret when config.yaml
    has none, and importing main (tests do) must never write config."""
    origins = _load_yaml_config(None).get("cors_origins") or []  # #16867
    if isinstance(origins, str):  # #16867 a bare string would be split into characters
        origins = [origins]  # #16867
    # #16867 exact origins only: "*" would put back the hole this list closed.
    return [str(o).strip() for o in origins if str(o).strip() not in ("", "*")]  # #16867


@lru_cache
def get_settings(config_path: str | None = None) -> Settings:
    """Load settings from config.yaml, with env var overrides."""
    yaml_config = _load_yaml_config(Path(config_path) if config_path else None)
    settings = Settings(**yaml_config)
    if "jwt_secret" not in yaml_config or not yaml_config.get("jwt_secret"):
        _persist_jwt_secret(settings.jwt_secret, config_path)
    return settings
