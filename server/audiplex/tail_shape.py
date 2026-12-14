"""Label how a song ENDS, so the DJ phone can fade one that stops dead (#4921).

Some tracks (live recordings, radio rips) are cut off mid-sound. In DJ mode the phone
fades those out over its last 2.5 s instead of letting them slam to silence. But some
songs end on a deliberate hit (a stinger) and must NOT fade (Todd msg 49161), and a
wrong fade on a real ending is worse than a missed cliff, so anything unsure is
'natural'.

We look at the last 3 s of the audio the phone is actually SERVED: when #5682 cuts the
stream at tracks.end_trim_seconds, the 3 s before that cut. tracks.tail_trim records
the trim it was measured at, so a new trim relabels the track.
"""  # #4921

from __future__ import annotations

import math
import os
import subprocess
import threading
from typing import Callable, Iterable

import numpy as np

CLIFF_FLOOR_DB = -30.0   # #4921 last 300 ms must be at least this loud
CLIFF_SPREAD_DB = 6.0    # #4921 ...and every window within this of the last-1.5 s max
CLIFF_TAIL_S = 0.3       # #4921
LOOK_S = 1.5             # #4921
STINGER_JUMP_DB = 10.0   # #4921 a hit: this far above the median of the 10 windows before it
STINGER_DECAY_DB = 12.0  # #4921 ...then falls this far (or below SILENT_DB) by the end
SILENT_DB = -45.0        # #4921
WINDOW_S = 0.05          # #4921
RATE = 22050             # #4921

_BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)  # #4921
_in_flight: set[int] = set()  # #4921
_lock = threading.Lock()  # #4921
LIVE = True  # #4921 tests turn it off


def _window_db(samples: np.ndarray, rate: int) -> np.ndarray:  # #4921
    n = max(1, int(round(rate * WINDOW_S)))
    usable = (len(samples) // n) * n
    frames = samples[len(samples) - usable:].reshape(-1, n).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    return 20.0 * np.log10(np.maximum(rms, 1e-6))  # floor -120 dBFS


def classify(samples, rate: int = RATE) -> str:  # #4921
    """'cliff', 'stinger' or 'natural' for the last ~3 s of a song. Never raises."""
    try:
        x = np.asarray(samples, dtype=np.float64).ravel()
        if x.size < rate * LOOK_S or not np.all(np.isfinite(x)):
            return "natural"
        db = _window_db(x, rate)
        look = db[-int(round(LOOK_S / WINDOW_S)):]
        tail = db[-int(round(CLIFF_TAIL_S / WINDOW_S)):]
        if look.max() <= SILENT_DB:
            return "natural"
        # stinger first: a hit that then decays is never a cliff (#4921)
        start = len(db) - len(look)
        for i in range(start, len(db)):
            before = db[max(0, i - 10):i]
            if len(before) < 5 or db[i] < db[i - 1] or db[i] <= SILENT_DB:
                continue
            if db[i] - float(np.median(before)) >= STINGER_JUMP_DB:
                peak = float(db[i:].max())
                end = float(db[-3:].mean())
                if peak - end >= STINGER_DECAY_DB or end <= SILENT_DB:
                    return "stinger"
        tail_level = 10.0 * math.log10(max(float(np.mean(10.0 ** (tail / 10.0))), 1e-12))
        if tail_level > CLIFF_FLOOR_DB and float(look.max() - tail.min()) <= CLIFF_SPREAD_DB:
            return "cliff"
        return "natural"
    except Exception:
        return "natural"


def read_tail(path: str, end_trim: float | None = None, ffmpeg: str = "ffmpeg",
              seconds: float = 3.0, rate: int = RATE, timeout: float = 60) -> np.ndarray:  # #4921
    """Decode the last `seconds` of the served audio to mono float32 (1 thread, below-normal)."""
    if end_trim is not None and end_trim > 0:
        seek = ["-ss", f"{max(0.0, end_trim - seconds):.3f}", "-t", f"{min(seconds, end_trim):.3f}"]
    else:
        seek = ["-sseof", f"-{seconds:.3f}"]
    argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-threads", "1", *seek, "-i", path,
            "-map", "0:a:0", "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout,
                          creationflags=_BELOW_NORMAL if os.name == "nt" else 0)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg exited with status {proc.returncode}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def measure_tail(path: str, end_trim: float | None = None, ffmpeg: str = "ffmpeg") -> str:  # #4921
    return classify(read_tail(path, end_trim, ffmpeg), RATE)


def is_stale(track) -> bool:  # #4921 unlabelled, or labelled at a different #5682 trim
    return track.tail_kind is None or track.tail_trim != track.end_trim_seconds


def measure_missing(ids: Iterable[int], session_factory: Callable, measure=measure_tail) -> dict[int, str]:  # #4921
    """Label the given music tracks whose tail_kind is missing or stale."""
    from audiplex.models import Track

    done: dict[int, str] = {}
    db = session_factory()
    try:
        for track in db.query(Track).filter(Track.id.in_(list(ids))).all():
            if getattr(track, "content_kind", "music") not in (None, "music") or not track.file_path:
                continue
            if not is_stale(track) or not os.path.isfile(track.file_path):
                continue
            try:
                kind = measure(track.file_path, track.end_trim_seconds)
            except Exception as e:
                print(f"[tail_shape] {track.id}: {e}", flush=True)
                continue
            track.tail_kind, track.tail_trim = kind, track.end_trim_seconds
            db.commit()
            done[track.id] = kind
    finally:
        db.close()
    return done


def schedule(ids: Iterable[int], session_factory: Callable) -> threading.Thread | None:  # #4921
    """Label queued tracks in a daemon thread; None when nothing to do."""
    if not LIVE:
        return None
    with _lock:
        todo = [int(t) for t in ids if isinstance(t, int) and t > 0 and t not in _in_flight]
        _in_flight.update(todo)
    if not todo:
        return None

    def run():
        try:
            measure_missing(todo, session_factory)
        except Exception as e:
            print(f"[tail_shape] skipped: {e}", flush=True)
        finally:
            with _lock:
                _in_flight.difference_update(todo)

    thread = threading.Thread(target=run, name="tail_shape", daemon=True)
    thread.start()
    return thread
