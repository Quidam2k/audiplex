"""#5695: a DJ break played by the Audiplex app itself, over the end of the song.

An "over" break (dj_prepare) used to go out only through the Pantheon hook
(DJ_OVER_MUSIC_CMD -> speech_clip), so it played on Pantheon's speech path with its
chirps and its chat bubble. A phone build that has the overlay player gets an
`overlay_clip` bus command instead: the stored clip, the track it belongs to, and the
position in that track where it starts. The phone ducks the music, plays the clip on a
second player, and brings the music back. The placement is the same as the Pantheon
hook's (dj_callout_overlay.place): centred on the song's end, inside the stretch where
nobody sings (#990, dj_vocal_window: one rule for both). In public mode that stretch must
also be quiet, and the music is not dipped.

Exactly one path per break: the caller picks overlay OR the hook, never both, and an
overlay the phone drops is not retried anywhere.
"""

from __future__ import annotations

import math
import os
from typing import Optional

from audiplex import dj_vocal_window, public_mode  # #990

OVERLAY_MIN_VERSION_CODE = 84  # #5695 the first app build with the overlay player
START_LATENCY_S = 0.2          # #5695 the phone polls every 100 ms and its player is already prepared
DUCK_TO = 0.35                 # #5695 the music's level under the clip; #990 the default of the duck_to setting
DUCK_MIN, DUCK_NONE = 0.05, 1.0  # #990 what the phone accepts (OverlayRules.duckTo); 1.0 = not dipped
COMMAND_DELAY_S = 2.0          # #990 a line whose start has passed starts about this long after the hand-off
EXPIRE_AFTER_END_S = 30.0      # #5695 the command is useless once the song is well over


def enabled() -> bool:  # #5695 DJ_OVERLAY=off sends every over break to the Pantheon hook, as before
    return os.environ.get("DJ_OVERLAY", "on").strip().lower() not in ("off", "0", "false", "no")


def phone_has_overlay(state: Optional[dict]) -> bool:  # #5695
    code = (state or {}).get("app_version_code")
    return isinstance(code, int) and code >= OVERLAY_MIN_VERSION_CODE


def transition_window(out_id: Optional[int], in_id: Optional[int],
                      out_len_s: Optional[float] = None) -> dict:  # #990
    """dj_vocal_window.window for this break. No trusted timing = no room, never a guess."""
    return dj_vocal_window.window(out_id, in_id, public=public_mode.placement_public(), out_len_s=out_len_s)


def duck_to(pool=None, public: Optional[bool] = None) -> float:  # #990
    """Public: the music keeps its level (msg 57242). Private: the duck_to setting."""
    if public_mode.placement_public() if public is None else public:
        return DUCK_NONE
    from audiplex import dj_prepare

    return dj_prepare.settings(pool)["duck_to"]


def lead_before_end(speech_s: float, fade_s: float, intro_s: float) -> Optional[float]:  # #5695
    """Seconds before the song's end the clip starts; None when it cannot fit the window.
    dj_callout_overlay.place, relative to the end instead of an epoch."""
    try:
        if not all(math.isfinite(v) for v in (speech_s, fade_s, intro_s)):
            return None
        if speech_s <= 0 or min(fade_s, intro_s) < 0 or speech_s > fade_s + intro_s:
            return None
        # release = clamp(end - speech/2, end - fade, end + intro - speech) - latency
        rel = min(max(-speech_s / 2.0, -fade_s), intro_s - speech_s) - START_LATENCY_S
        return -rel
    except Exception:
        return None


def payload(e: dict, state: dict, next_id: Optional[int], pool=None,
            left_s: Optional[float] = None) -> Optional[dict]:  # #5695
    """The overlay_clip payload for a ready over-break, or None (no duration, no fit, no
    track length): the caller then uses the Pantheon hook, which applies the same window.
    left_s (#990) = seconds until the song's end. The phone plays a line whose start has passed at
    once, so a late one must still end before the next singer; if not, None (the hook logs it)."""
    speech = e.get("clip_duration")
    dur_ms = state.get("duration_ms") or 0
    if not isinstance(speech, (int, float)) or dur_ms <= 0 or e.get("clip_id") is None:
        return None
    # #990 found when the line was filed, outside the lock; the caller drops a break whose mode
    # changed since. No window (filed before this build): the hook, which looks it up itself.
    win = e.get("window")
    if not win:
        return None
    lead = lead_before_end(float(speech), win["tail_s"], win["head_s"])
    if lead is None:
        return None
    if left_s is not None and left_s - COMMAND_DELAY_S < float(speech) - win["head_s"]:  # #990
        return None
    start_at_ms = max(0, int(round(dur_ms - lead * 1000.0)))
    clip_id = int(e["clip_id"])
    return {
        "clip_id": clip_id,
        "clip_url": f"/api/dj/clips/{clip_id}",
        "title": e.get("title") or "DJ break",
        "duration_seconds": float(speech),
        "for_track_id": int(e["for_track"]),
        "start_at_ms": start_at_ms,
        "duck_to": duck_to(pool, win["public"]),  # #990 one reading of the mode for both
    }
