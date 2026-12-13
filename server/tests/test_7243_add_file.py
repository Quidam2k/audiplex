"""#7243 dj_add_file: add any local audio file to the music library on request."""
import asyncio
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from audiplex_mcp import server as mcp  # noqa: E402

AUDIO = (".mp3", ".m4a", ".flac", ".wav")


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    music = tmp_path / "music"
    music.mkdir()
    src = tmp_path / "src" / "mix.mp3"
    src.parent.mkdir()
    src.write_bytes(b"ID3" + b"\x01" * 5000)
    state = {"dur": 120.0, "library": [], "scans": 0, "kinds": [], "tags": [],
             "scan_error": None, "gets": []}

    async def music_root():
        return music

    async def all_tracks():
        return list(state["library"])

    async def scan():
        state["scans"] += 1
        assert not list(music.rglob("*.partial")), "rescan saw a half-copied file"
        for f in music.rglob("*"):
            if f.suffix.lower() in AUDIO:
                state["library"].append({
                    "id": 501, "title": f.stem, "artist_name": f.parent.parent.name,
                    "duration_seconds": 10, "file_size": f.stat().st_size,
                    "folder": str(f.parent),
                })
        if state["scan_error"]:
            raise state["scan_error"]
        return {"added": 1, "updated": 0, "removed": 0}

    async def get(path):
        prefix = "/api/music/folders/tracks?path="
        assert path.startswith(prefix)
        folder = unquote(path[len(prefix):].split("&")[0])
        state["gets"].append(folder)
        # case-SENSITIVE, like the server's _is_within on Album.folder_path
        return [t for t in state["library"] if t.get("folder") == folder]

    async def set_kind(ids, kind):
        state["kinds"].append((ids, kind))
        return {"kind": kind, "updated": len(ids)}

    monkeypatch.setattr(mcp, "TASTE_DB", tmp_path / "taste.db")
    monkeypatch.setattr(mcp, "STAGING_DIR", tmp_path / "staging")
    monkeypatch.setattr(mcp, "_music_root", music_root)
    monkeypatch.setattr(mcp, "_all_music_tracks", all_tracks)
    monkeypatch.setattr(mcp, "_scan_music", scan)
    monkeypatch.setattr(mcp, "_get", get)
    monkeypatch.setattr(mcp, "_set_kind", set_kind)
    monkeypatch.setattr(mcp, "_audio_duration", lambda p: state["dur"])
    monkeypatch.setattr(mcp, "_write_tags_any", lambda p, *a: state["tags"].append((p.name, a)))
    monkeypatch.setattr(mcp, "ADD_POLL_SECONDS", 0)
    monkeypatch.setattr(mcp, "ADD_POLL_INTERVAL", 0)
    return {"music": music, "src": src, "state": state, "tmp": tmp_path}


def add(ctx, **kw):
    args = {"path": str(ctx["src"]), "approval": "Todd msg 71013: add it",
            "title": "Man & Machine v5", "artist": "Pumpkin Spice", "album": "Mixtapes"}
    args.update(kw)
    return asyncio.run(mcp.dj_add_file(**args))


def audio_files(ctx):
    return [f for f in ctx["music"].rglob("*") if f.is_file()]


def test_empty_approval_refused(ctx):
    assert add(ctx, approval="  ").startswith("Refusing")
    assert audio_files(ctx) == []


def test_missing_file_refused(ctx):
    assert "no file at" in add(ctx, path=str(ctx["tmp"] / "nope.mp3"))


def test_bad_extension_refused(ctx):
    txt = ctx["tmp"] / "notes.txt"
    txt.write_text("x")
    assert "isn't a format" in add(ctx, path=str(txt))


def test_invalid_kind_refused(ctx):
    assert "kind 'song'" in add(ctx, kind="song")


def test_longform_refused_without_flag(ctx):
    ctx["state"]["dur"] = 7200.0
    out = add(ctx)
    assert "allow_longform=True" in out
    assert audio_files(ctx) == []


def test_longform_mixtape_lands_tagged_and_stays_music(ctx):  # #7768
    ctx["state"]["dur"] = 7200.0
    before = ctx["src"].read_bytes()
    out = add(ctx, allow_longform=True)

    dest = ctx["music"] / "Pumpkin Spice" / "Mixtapes" / "Man & Machine v5.mp3"
    assert dest.read_bytes() == before
    assert ctx["src"].read_bytes() == before  # source untouched
    assert "dj_play_now([501])" in out
    assert ctx["state"]["kinds"] == []  # #7768 length never makes a clip
    name, args = ctx["state"]["tags"][0]
    assert name.endswith(".mp3.partial")  # tagged before it gets an audio name
    assert args == (".mp3", "Man & Machine v5", "Pumpkin Spice", "Mixtapes")
    assert not list(ctx["music"].rglob("*.partial"))

    with sqlite3.connect(ctx["tmp"] / "taste.db") as conn:
        row = conn.execute(
            "SELECT query, url, approval, ingested_path FROM candidates").fetchone()
    assert row[0] == mcp.LOCAL_ADD_QUERY
    assert row[1] == ctx["src"].resolve().as_uri()
    assert row[2] == "Todd msg 71013: add it"
    assert row[3] == str(dest)


def test_same_source_twice_reports_existing(ctx):
    add(ctx)
    out = add(ctx)
    assert out.startswith("Already added")
    assert "dj_play_now([501])" in out
    assert ctx["state"]["scans"] == 1
    assert len(audio_files(ctx)) == 1


def test_library_title_match_refused(ctx):
    ctx["state"]["library"] = [{"id": 9, "title": "Man & Machine v5"}]
    out = add(ctx)
    assert "allow_duplicate=True" in out
    assert audio_files(ctx) == []


def test_short_file_no_kind_change(ctx):
    out = add(ctx)
    assert "dj_play_now([501])" in out
    assert ctx["state"]["kinds"] == []


def test_genre_layout(ctx):
    add(ctx, genre="Electronic")
    assert (ctx["music"] / "Artists & Albums" / "Electronic" / "Pumpkin Spice"
            / "Mixtapes" / "Man & Machine v5.mp3").is_file()


def test_scan_timeout_still_finds_track(ctx):
    ctx["state"]["scan_error"] = httpx.ReadTimeout("slow")
    out = add(ctx)
    assert "still running server-side" in out
    assert "dj_play_now([501])" in out


def test_scan_failure_then_retry_finishes_without_copying(ctx):
    ctx["state"]["dur"] = 7200.0
    ctx["state"]["scan_error"] = RuntimeError("boom")
    out = add(ctx, allow_longform=True, kind="ambient")  # #7768
    assert "RESCAN FAILED" in out and "same path" in out
    ctx["state"]["scan_error"] = None
    ctx["state"]["library"].clear()
    mtime = (ctx["music"] / "Pumpkin Spice" / "Mixtapes" / "Man & Machine v5.mp3").stat().st_mtime_ns
    out = add(ctx, kind="ambient")  # #7768 retry: no allow_longform needed, nothing copied
    assert out.startswith("Already added")
    assert "dj_play_now([501])" in out
    assert ctx["state"]["kinds"] == [([501], "ambient")]  # #7768
    assert (ctx["music"] / "Pumpkin Spice" / "Mixtapes" / "Man & Machine v5.mp3").stat().st_mtime_ns == mtime


def test_lookup_miss_says_kind_not_set(ctx):
    ctx["state"]["dur"] = 7200.0

    async def empty(path):
        return []
    mcp_get = mcp._get
    try:
        mcp._get = empty
        out = add(ctx, allow_longform=True, kind="ambient")  # #7768
    finally:
        mcp._get = mcp_get
    assert "NOT IN THE CATALOG YET and kind ambient is NOT set" in out
    assert ctx["state"]["kinds"] == []


def test_connect_timeout_is_a_failure_not_a_wait(ctx):
    ctx["state"]["scan_error"] = httpx.ConnectTimeout("down")
    out = add(ctx)
    assert "RESCAN FAILED (connect timeout" in out
    assert "still running" not in out


def test_existing_folder_spelling_is_reused(ctx):
    (ctx["music"] / "pumpkin spice" / "mixtapes").mkdir(parents=True)
    out = add(ctx)
    assert "dj_play_now([501])" in out
    assert (ctx["music"] / "pumpkin spice" / "mixtapes" / "Man & Machine v5.mp3").is_file()
    assert ctx["state"]["gets"][-1] == str(ctx["music"] / "pumpkin spice" / "mixtapes")


def test_deleted_copy_can_be_added_again(ctx):
    add(ctx)
    dest = ctx["music"] / "Pumpkin Spice" / "Mixtapes" / "Man & Machine v5.mp3"
    dest.unlink()
    ctx["state"]["library"].clear()
    out = add(ctx)
    assert out.startswith("Added:")
    assert dest.is_file()


def test_no_deadline_for_add_file():
    assert mcp.TOOL_DEADLINES["dj_add_file"] is None


def test_copy_background_copies_bytes(tmp_path):
    src = tmp_path / "a.bin"
    src.write_bytes(bytes(range(256)) * 50000)  # > one chunk
    dst = tmp_path / "b.bin"
    mcp._copy_background(src, dst)
    assert dst.read_bytes() == src.read_bytes()


FFMPEG = shutil.which("ffmpeg") or (mcp.FFMPEG_FALLBACK if Path(mcp.FFMPEG_FALLBACK).exists() else None)


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
@pytest.mark.parametrize("ext", [".mp3", ".flac", ".ogg", ".opus", ".m4a", ".wav"])
def test_real_tags_written_on_partial_name(tmp_path, ext):
    from mutagen import File as MutagenFile

    made = tmp_path / f"tone{ext}"
    if ext == ".mp3":  # this ffmpeg build has no MP3 encoder: 40 silent 128k/44.1k frames
        made.write_bytes((bytes([0xFF, 0xFB, 0x90, 0x64]) + bytes(413)) * 40)
    else:
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1", "-strict", "-2", str(made)],
                       check=True, timeout=60)
    partial = tmp_path / f"x{ext}.partial"
    partial.write_bytes(made.read_bytes())
    mcp._write_tags_any(partial, ext, "T", "A", "Al")
    final = tmp_path / f"x{ext}"
    partial.rename(final)
    audio = MutagenFile(str(final), easy=True)
    assert audio is not None
    if ext != ".wav":
        assert audio["title"] == ["T"] and audio["artist"] == ["A"] and audio["album"] == ["Al"]


def test_retry_after_lookup_miss_sets_kind_without_rescan(ctx):  # #7243
    ctx["state"]["dur"] = 7200.0
    real_get = mcp._get

    async def empty(path):
        return []
    mcp._get = empty
    try:
        add(ctx, allow_longform=True, kind="ambient")  # #7768  # scan "lands" it, but the lookup gave up
    finally:
        mcp._get = real_get
    assert ctx["state"]["kinds"] == []
    out = add(ctx, kind="ambient")  # #7768
    assert out.startswith("Already added")
    assert ctx["state"]["kinds"] == [([501], "ambient")]  # #7768
    assert ctx["state"]["scans"] == 1
    assert "dj_play_now([501])" in out


def test_longform_retry_without_kind_never_tags_clip(ctx):  # #7768
    ctx["state"]["dur"] = 7200.0
    ctx["state"]["scan_error"] = RuntimeError("boom")
    add(ctx, allow_longform=True)
    ctx["state"]["scan_error"] = None
    ctx["state"]["library"].clear()
    out = add(ctx)
    assert out.startswith("Already added")
    assert ctx["state"]["kinds"] == []
