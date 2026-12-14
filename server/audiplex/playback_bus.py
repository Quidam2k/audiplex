"""In-memory playback command bus + now-playing state (DJ remote, v1).

The DJ agent POSTs commands here; the Android client long-polls them and
writes back its now-playing state.

v1 is single-device / single-household (locked decision Q5), so the bus is
GLOBAL — one queue, one state — rather than keyed per user. Any authenticated
caller shares it, so the agent (service-account token) and the device (Todd's
token) reach the same queue without device-targeting. Per-user keying is a
documented future extension.

Cold-start = Option A: a command waits in the queue until the client drains
it, so it survives the client being asleep (it executes on the next wake).
State lives in process memory only and does NOT survive a server restart —
acceptable for v1.

Liveness (#900/#2961): the bus also records WHEN the device last polled, last
took delivery of a command, and last reported state. Without those three
timestamps the DJ tools cannot tell "no player is alive" from "the player is
idle" from "the player reported half an hour ago and has since died" — they all
looked identical, which is exactly what made the 2026-08-14 test fail silently.
A poll is the strongest liveness signal we have: the client re-issues it every
~25s whether or not anything is playing.

Client log (#2961): the app ships player errors and process-exit reasons here
so a silent death on the phone is diagnosable from the server without adb.

Process-exit entries are ALSO appended to disk (#3021). The ring buffer is
memory-only, and the phone advances its own report watermark as soon as the
server takes an entry — so a restart between delivery and a human reading it
destroys that death report permanently: the phone will never re-send it and
Android eventually rolls the record out of its own history. Everything else in
the log is reconstructible; a process-exit report is not, which is why it is
the one category that gets persisted.

Command registry + ACK (#900 Phase 3a). Commands used to live in an
asyncio.Queue, which DESTROYED the record on delivery: `next()` popped it
before the HTTP response was even written, so a client that disconnected
mid-response lost the command silently and the DJ could never say more than
"queued, hopefully". Commands now live in a bounded registry with a status
(queued → delivered → acked/failed) and the queue is gone. Delivery marks;
it does not consume. An un-acked delivery is retried after
REDELIVER_AFTER_SECONDS, so the semantics are at-least-once and the CLIENT
dedupes by command id — losing a command is unrecoverable, repeating one is
noise (ruling on plan-back #9245 Q2).

Link history (#3031). `_last_poll_at` alone is a single float in process
memory, which meant "did the link hold overnight?" was unanswerable even
after the FGS shipped — the 08-18 morning check could see two point samples
and nothing in between. Polls are now kept in a bounded in-memory ring, and
GAPS are appended to disk, because a gap is the only part worth surviving a
restart. A server restart deliberately does NOT record a gap (the device did
nothing wrong); it records a resume marker instead, so an auditor can tell
"continuous" from "we simply weren't watching".
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field  # #7335
from pathlib import Path
from typing import Any, Deque, Optional

from audiplex import queue_guard  # #7335
from audiplex import loudness_live  # #3504
from audiplex import tail_shape  # #4921
from audiplex import app_installs  # #4456

# How long after the last poll we still consider a device connected. The client
# re-issues its long-poll immediately after each 25s timeout, so anything past
# ~2 missed cycles means it is gone, not slow.
DEVICE_STALE_AFTER_SECONDS = 60.0

# The reserved id for the legacy/anonymous renderer — today's Android app, which
# long-polls with no device_id. It auto-registers under this id so device
# targeting is uniform, and it is always a valid transfer target (the phone is
# assumed present even before its first poll of this process).
LEGACY_DEVICE_ID = "phone"

CLIENT_LOG_CAPACITY = 200

# An un-acked delivery is re-offered after this long. 60s is comfortably past
# a normal dispatch (which acks in well under a second) and past one 25s
# long-poll cycle, so a healthy device is never handed the same command twice.
REDELIVER_AFTER_SECONDS = 60.0

# Commands kept for status lookup after they finish. Bounded so a long-lived
# server cannot grow this without limit; the DJ only ever asks about recent ones.
COMMAND_HISTORY_CAPACITY = 200

# ~24h of polls at the client's ~25s cadence. In memory only — the durable
# artifact is the gap log, since a gap is the thing worth auditing later.
POLL_HISTORY_CAPACITY = 3600

# Two missed long-poll cycles. Past this the device was gone, not slow.
LINK_GAP_THRESHOLD_SECONDS = 120.0

# Append-only JSONL of process-exit reports. Overridable so tests never touch
# the real file.
EXIT_LOG_PATH = Path(
    os.environ.get("AUDIPLEX_EXIT_LOG")
    or Path(__file__).resolve().parent.parent / "data" / "client-exits.jsonl"
)

# Append-only JSONL of link gaps and resumes. Overridable so tests never touch
# the real file.
LINK_LOG_PATH = Path(
    os.environ.get("AUDIPLEX_LINK_LOG")
    or Path(__file__).resolve().parent.parent / "data" / "link-history.jsonl"
)

# Rotating JSONL of every client-log entry and command transition (#3249).
# The client log and the command registry are memory-only, so on 2026-09-26
# and 09-27 the ~6 s-early halt at a ride's end was undiagnosable: two server
# restarts wiped both before anyone read them. Size-capped and rotated so it
# can never grow without bound; lives under server/data/, which is outside
# every library root, so no scan or phone sync will pick it up as content.
DIAG_LOG_PATH = Path(
    os.environ.get("AUDIPLEX_DIAG_LOG")
    or Path(__file__).resolve().parent.parent / "data" / "playback-diag.jsonl"
)
# #3504: measure queued tracks that have no loudness_lufs (loudness_live). Tests turn it off.
LIVE_LOUDNESS = True  # #3504
# #3601: the last real music queue each renderer reported, so a queue the DJ
# built survives the phone app being killed (it lives only in phone RAM) and a
# server restart. One small JSON doc, written atomically.
LAST_QUEUE_PATH = Path(
    os.environ.get("AUDIPLEX_LAST_QUEUE")
    or Path(__file__).resolve().parent.parent / "data" / "last_queue.json"
)
LAST_QUEUE_REFRESH_SECONDS = 30.0  # #3601: keep position fresh while playing
DIAG_LOG_MAX_BYTES = 5 * 1024 * 1024
DIAG_LOG_BACKUPS = 3


# Command lifecycle. `failed` is a terminal ACK too: the device told us it
# could not carry the command out, which is a FAR better answer than silence
# and is exactly what the 2026-08-14 test lacked.
STATUS_QUEUED = "queued"
STATUS_DELIVERED = "delivered"
STATUS_ACKED = "acked"
STATUS_FAILED = "failed"

TERMINAL_STATUSES = (STATUS_ACKED, STATUS_FAILED)


QUEUE_CHUNK = 40  # #3644: same as the MCP's #3249 chunk

# #3552: commands that leave the player paused, for pause_observed attribution.
PAUSE_CMDS = {"pause", "deactivate", "stop_after_current", "replace_upcoming", "sleep_timer"}

# #5836: commands that say what the player should be doing NOW. A newer one retires an owed
# supersede_on_newer command (the outro pause). Queue edits (the pool's top-ups, queue,
# play_next, announce), beds and volume do not: they arrive at every boundary on their own.
SUPERSEDING_CMDS = {"play_now", "resume", "pause", "skip", "previous", "seek", "play_book",
                    "play_stream", "stop_after_current", "deactivate", "activate", "sleep_timer"}
# #5836: a paused report must stand this long before a playing one counts as a resume.
RESUME_MIN_PAUSED_S = 1.0


def _redeliver_after(rec: "PlaybackCommandRecord") -> float:  # #5836
    return rec.redeliver_after_s if rec.redeliver_after_s is not None else REDELIVER_AFTER_SECONDS  # #5836


@dataclass
class PlaybackCommandRecord:
    id: int
    type: str
    payload: dict[str, Any]
    created_at: float
    status: str = STATUS_QUEUED
    delivered_at: float = 0.0
    delivery_count: int = 0
    acked_at: float = 0.0
    ack_status: Optional[str] = None
    ack_detail: str = ""
    # Set for a command meant for one device regardless of which is active —
    # the transfer handshake's deactivate/activate. None follows the active device.
    target_device_id: Optional[str] = None
    # #3552: who sent it ("<user>/<persona>:<tool>", "scheduled_stop", ...),
    # so a pause nobody admits to can be traced to its caller.
    source: str = "server"
    # #7335: what queue_guard dropped or moved on this command, shown to the caller.
    guard_notes: list[str] = field(default_factory=list)  # #7335
    # #5836: per-command delivery policy. None = the bus default (60 s, no expiry).
    redeliver_after_s: Optional[float] = None  # #5836 re-offer an un-acked delivery after this long
    expires_at: Optional[float] = None  # #5836 past this it is retired as expired, never delivered
    supersede_on_newer: bool = False  # #5836 a newer command, or the device resuming play, retires it

    def summary(self) -> dict[str, Any]:
        """What the DJ tools render — the whole point of the registry."""
        return {
            "id": self.id,
            "type": self.type,
            "status": self.status,
            "created_at": self.created_at,
            "delivered_at": self.delivered_at or None,
            "delivery_count": self.delivery_count,
            "acked_at": self.acked_at or None,
            "ack_status": self.ack_status,
            "ack_detail": self.ack_detail,
            "target_device_id": self.target_device_id,
            "source": self.source,  # #3552
        }


@dataclass
class DeviceRecord:
    """A renderer that has announced itself on the bus.

    `last_seen` is bumped on every poll/state/ack from the device; it is the
    same liveness signal the phone's ~25s long-poll already provides, so a
    device that stops polling ages out of `connected` on its own.
    """
    id: str
    name: str
    type: str
    first_seen: float
    last_seen: float


class PlaybackBus:
    def __init__(self, seq_start: Optional[int] = None) -> None:
        self._commands: "OrderedDict[int, PlaybackCommandRecord]" = OrderedDict()
        self._saved_queue_at: dict[str, tuple] = {}  # #3601
        self._arrival: Optional[asyncio.Event] = None
        # Command ids start at wall-clock ms, not 0 (#2843). They live only in
        # memory, so a counter from 0 hands out 1, 2, ... again after every
        # restart — and a phone still holding "already executed 1, 2" in its
        # dedupe set silently no-ops them. Seeding from the clock keeps ids
        # monotonic across restarts. Tests pass 0 via reset() for stable ids.
        self._seq: int = int(time.time() * 1000) if seq_start is None else seq_start
        # Now-playing per device (device_id -> (state, reported_at)). Kept apart
        # so an idle PC's empty reports can't overwrite the phone's now-playing.
        self._states: dict[str, tuple[dict[str, Any], float]] = {}
        self._paused_since: dict[str, float] = {}  # #5836 when each device's play->pause happened
        self._last_poll_at: float = 0.0
        self._last_delivered_at: float = 0.0
        self._last_delivered: Optional[PlaybackCommandRecord] = None
        self._client_log: Deque[dict[str, Any]] = deque(maxlen=CLIENT_LOG_CAPACITY)
        self._log_seq: int = 0
        self._poll_history: Deque[float] = deque(maxlen=POLL_HISTORY_CAPACITY)
        self._seen_poll_this_process: bool = False
        # Device registry + Spotify-Connect-style active-device targeting. Empty
        # + active_device_id None == pre-device behavior: the phone is served,
        # which is what keeps it byte-identical when no PC is present.
        self._devices: "OrderedDict[str, DeviceRecord]" = OrderedDict()
        self._active_device_id: Optional[str] = None

    def reset(self) -> None:
        """Drop all state — used by tests, which share this global singleton.

        Ids restart at 1 here so tests can assert on them; production never
        resets, so its ids stay clock-seeded.
        """
        PlaybackBus.__init__(self, seq_start=0)

    def _event(self) -> asyncio.Event:
        """The "a command arrived" signal, created lazily.

        Built on first use rather than in __init__ because the singleton is
        constructed at import time, before any event loop exists — binding an
        Event to the wrong loop is how this class would hang under a test that
        spins up its own.
        """
        if self._arrival is None:
            self._arrival = asyncio.Event()
        return self._arrival

    async def enqueue(
        self, type: str, payload: dict[str, Any], source: str = "server"
    ) -> PlaybackCommandRecord:
        return self._enqueue(type, payload, source=source)

    def _enqueue(
        self,
        type: str,
        payload: dict[str, Any],
        target_device_id: Optional[str] = None,
        source: str = "server",
        redeliver_after_s: Optional[float] = None,  # #5836
        expires_at: Optional[float] = None,  # #5836
        supersede_on_newer: bool = False,  # #5836
    ) -> PlaybackCommandRecord:
        guard_notes: list[str] = []  # #7335
        if queue_guard.is_agent_source(source) and type in queue_guard.GUARDED_OPS:  # #7335
            payload, guard_notes, all_dropped = self._guard_payload(type, payload, source)  # #7335
            if all_dropped:  # #7335: nothing left to send, so nothing is queued
                return PlaybackCommandRecord(  # #7335
                    id=0, type=type, payload=payload, created_at=time.time(), status=STATUS_FAILED,  # #7335
                    ack_detail="queue guard dropped every track", source=source, guard_notes=guard_notes,  # #7335
                )  # #7335
        self._seq += 1
        rec = PlaybackCommandRecord(
            id=self._seq,
            type=type,
            payload=payload,
            created_at=time.time(),
            target_device_id=target_device_id,
            source=source,
            guard_notes=guard_notes,  # #7335
            redeliver_after_s=redeliver_after_s,  # #5836
            expires_at=expires_at,  # #5836
            supersede_on_newer=supersede_on_newer,  # #5836
        )
        if type in SUPERSEDING_CMDS:  # #5836 a newer playback command retires a still-owed outro pause
            self._retire_superseded(f"superseded by #{rec.id} {type}")  # #5836
        refusal = self._todd_stop_refusal(type, payload, source)  # #4011
        if refusal:  # #4011
            self._refuse(rec, refusal)  # #4011
        elif LIVE_LOUDNESS and type in queue_guard.GUARDED_OPS and isinstance(payload, dict):  # #3504
            loudness_live.schedule(payload.get("track_ids") or [], _pool_session)  # #3504
            tail_shape.schedule(payload.get("track_ids") or [], _pool_session)  # #4921 label how it ends
        self._commands[rec.id] = rec
        while len(self._commands) > COMMAND_HISTORY_CAPACITY:
            self._commands.popitem(last=False)
        _append_diag("cmd_queued", _cmd_diag(rec))
        self._event().set()
        return rec

    def _guard_payload(self, type: str, payload: Any, source: str) -> tuple[Any, list[str], bool]:  # #7335
        # queue_guard over an agent batch: (payload, notes, every track dropped).  # #7335
        # Fails open: if the guard cannot read its inputs the command goes out  # #7335
        # unchanged, because a repeat is cheaper than silence.  # #7335
        ids = payload.get("track_ids") if isinstance(payload, dict) else None  # #7335
        if not isinstance(ids, list) or not ids:  # #7335
            return payload, [], False  # #7335
        try:  # #7335
            state = self.get_state() or {}  # #7335
            track = state.get("track") or {}  # #7335
            current = track.get("id") if isinstance(track, dict) else None  # #7335
            idx = state.get("queue_index") or 0  # #7335
            queue = [q for q in state.get("queue") or [] if isinstance(q, dict)]  # #7335
            upcoming = [q.get("id") for q in queue  # #7335
                        if (q.get("index") or 0) > idx and isinstance(q.get("id"), int)]  # #7335
            reserved = [t for rec in self._commands.values()  # #7335
                        if rec.status in (STATUS_QUEUED, STATUS_DELIVERED) and rec.type in ("queue", "play_next")  # #7335
                        for t in (rec.payload.get("track_ids") or []) if isinstance(t, int)]  # #7335
            if type == "replace_upcoming":  # #7335: the replace discards the surviving queue
                upcoming, reserved = [], []  # #7335
            from audiplex.dj_pool import owner_user_id  # #7335
            db = _pool_session()  # #7335
            try:  # #7335
                inp = queue_guard.load_guard_input(  # #7335
                    db, op=type, incoming=[int(t) for t in ids],  # #7335
                    current_id=current if isinstance(current, int) else None,  # #7335
                    upcoming=upcoming, reserved=reserved,  # #7335
                    owner_id=owner_user_id(db), now=time.time(),  # #7335
                )  # #7335
            finally:  # #7335
                db.close()  # #7335
            result = queue_guard.apply_guard(inp)  # #7335
        except Exception as e:  # #7335
            print(f"[queue_guard] skipped, sent unguarded: {e}", flush=True)  # #7335
            return payload, [], False  # #7335
        return {**payload, "track_ids": result.kept}, result.notes, not result.kept  # #7335

    def _todd_stop_refusal(self, type: str, payload: Any, source: str) -> Optional[str]:  # #4011
        """Refusal text while Todd's stop latch is set; None to let it through.

        Checked at enqueue AND at delivery (_claim), so a command queued before
        the latch never reaches the phone after it. Fails closed on any error.
        """
        from audiplex import todd_stop  # #4011
        from audiplex.config import get_settings  # #4011
        try:  # #4011
            owner = get_settings().dj_owner_username  # #4011
            return todd_stop.gate(type, payload or {}, source, owner, time.time())  # #4011
        except Exception as e:  # #4011
            print(f"[todd_stop] gate failed, refusing start: {e}", flush=True)  # #4011
            return None if type not in todd_stop.START_CMDS else (  # #4011
                "Todd's stop latch could not be read; start refused.")  # #4011

    def _refuse(self, rec: PlaybackCommandRecord, detail: str) -> None:  # #4011
        """Mark a command refused: it is never delivered, and the reason is its ack."""  # #4011
        rec.status = STATUS_FAILED  # #4011
        rec.ack_status = "refused"  # #4011
        rec.ack_detail = detail  # #4011
        rec.acked_at = time.time()  # #4011
        _append_diag("cmd_refused", {"id": rec.id, "type": rec.type, "source": rec.source})  # #4011

    def cancel_outstanding_starts(self) -> int:  # #4011
        """dj_stop: refuse every start command still queued or unacked (they would retry after 60 s)."""  # #4011
        from audiplex.todd_stop import START_CMDS  # #4011
        n = 0  # #4011
        for rec in self._commands.values():  # #4011
            if rec.status in (STATUS_QUEUED, STATUS_DELIVERED) and rec.type in START_CMDS:  # #4011
                self._refuse(rec, "cancelled by Todd's DJ stop")  # #4011
                n += 1  # #4011
        return n  # #4011

    def retire_todd_stop_pauses(self) -> int:  # #2345
        """dj_stop_lift: the stop's own pause is void once Todd lifts the stop.

        2026-11-11 19:41Z: dj_stop queued its pause behind 7 commands, Todd lifted the latch,
        and the phone ran the pause 1.3 s AFTER the lift; the mix sat paused 57 s. Retire
        every todd_stop pause still queued or delivered-unacked (an unacked one would be
        redelivered after 60 s). Already-acked ones are history and untouched."""
        n = 0  # #2345
        for rec in self._commands.values():  # #2345
            if (rec.source == "todd_stop" and rec.type == "pause"  # #2345
                    and rec.status in (STATUS_QUEUED, STATUS_DELIVERED)):  # #2345
                self._retire(rec, "superseded", "Todd lifted his stop before this pause was heard")  # #2345
                n += 1  # #2345
        return n  # #2345

    def _retire(self, rec: PlaybackCommandRecord, ack_status: str, detail: str) -> None:  # #5836
        """End an owed command without the device: it is never delivered again."""  # #5836
        rec.status = STATUS_FAILED  # #5836
        rec.ack_status = ack_status  # #5836
        rec.ack_detail = detail  # #5836
        rec.acked_at = time.time()  # #5836
        _append_diag(f"cmd_{ack_status}", {  # #5836 cmd_expired / cmd_superseded: how often the long-poll drops one
            "id": rec.id, "type": rec.type, "source": rec.source,  # #5836
            "delivery_count": rec.delivery_count, "detail": detail,  # #5836
        })  # #5836
        logging.getLogger(__name__).warning("command #%s %s %s: %s", rec.id, rec.type, ack_status, detail)  # #5836

    def _retire_superseded(self, detail: str) -> None:  # #5836
        for rec in self._commands.values():  # #5836
            if rec.supersede_on_newer and rec.status in (STATUS_QUEUED, STATUS_DELIVERED):  # #5836
                self._retire(rec, "superseded", detail)  # #5836

    def _claim(self, now: float, poller_id: str) -> Optional[PlaybackCommandRecord]:
        """The oldest command owed to `poller_id`, or None.

        Owed means never delivered, or delivered long enough ago that the ack
        should have come back and did not — AND this poller is the one the bus
        is currently targeting. When targeting is off (no active device, or the
        active device has gone stale) only the phone is eligible: a PC renderer
        that is merely running must never race the phone for commands, or the
        phone-alone behavior (rider R1) would break the moment a PC came online.
        """
        route = self._target_device_id(now) or LEGACY_DEVICE_ID
        for rec in self._commands.values():
            if (rec.target_device_id or route) != poller_id:
                continue
            if (rec.expires_at is not None and now >= rec.expires_at  # #5836 too late to mean anything: retire, never deliver
                    and rec.status in (STATUS_QUEUED, STATUS_DELIVERED)):  # #5836
                self._retire(rec, "expired", f"expired {now - rec.expires_at:.1f}s past its deadline, "  # #5836
                             f"{rec.delivery_count} delivery(ies) unacked")  # #5836
                continue  # #5836
            if rec.status == STATUS_QUEUED or (
                rec.status == STATUS_DELIVERED
                and now - rec.delivered_at >= _redeliver_after(rec)  # #5836
            ):
                refusal = self._todd_stop_refusal(rec.type, rec.payload, rec.source)  # #4011
                if refusal:  # #4011
                    self._refuse(rec, refusal)  # #4011
                    continue  # #4011
                rec.status = STATUS_DELIVERED
                rec.delivered_at = now
                rec.delivery_count += 1
                self._last_delivered = rec
                self._last_delivered_at = now
                _append_diag("cmd_delivered", {
                    "id": rec.id, "type": rec.type, "poller": poller_id,
                    "delivery_count": rec.delivery_count,
                })
                return rec
        return None

    def _next_redelivery_in(self, now: float) -> Optional[float]:
        """Seconds until the earliest un-acked delivery becomes re-offerable."""
        waits = [
            _redeliver_after(rec) - (now - rec.delivered_at)  # #5836 per-command policy
            for rec in self._commands.values()
            if rec.status == STATUS_DELIVERED
        ]
        return min(waits) if waits else None

    async def next(
        self,
        timeout: float,
        device_id: Optional[str] = None,
        device_name: Optional[str] = None,
        device_type: Optional[str] = None,
    ) -> Optional[PlaybackCommandRecord]:
        """Block up to `timeout` seconds for the next command. None on timeout.

        Records the poll itself as a liveness beat: a client that times out
        empty-handed has still proven it is alive and listening. A paramless
        poll (today's Android app) registers under LEGACY_DEVICE_ID so device
        targeting can treat it uniformly without any client change.

        Delivery MARKS the record, it does not consume it — the command stays
        in the registry until the device acks, so a client that dies between
        this response and dispatch is offered it again instead of losing it.
        """
        poller_id = device_id or LEGACY_DEVICE_ID
        self.register_device(poller_id, device_name, device_type)
        self._record_poll()
        deadline = time.time() + timeout
        while True:
            # Clear before claiming, so an enqueue racing this loop re-sets the
            # event and the wait below returns at once instead of parking.
            self._event().clear()
            now = time.time()
            rec = self._claim(now, poller_id)
            if rec is not None:
                return rec
            remaining = deadline - now
            if remaining <= 0:
                return None
            redeliver_in = self._next_redelivery_in(now)
            wait = remaining if redeliver_in is None else min(remaining, redeliver_in)
            try:
                await asyncio.wait_for(self._event().wait(), timeout=max(wait, 0.0))
            except asyncio.TimeoutError:
                pass

    def unclaim(self, command_id: int) -> bool:  # #7650
        """Offer a delivered command again at once: its poller hung up before
        the reply went out (a reloaded browser tab, a killed client), so no
        device has it. Without this it waits out the redelivery delay."""
        rec = self._commands.get(command_id)
        if rec is None or rec.status != STATUS_DELIVERED:
            return False
        rec.status = STATUS_QUEUED
        _append_diag("cmd_unclaimed", {"id": rec.id, "type": rec.type})
        if self._arrival is not None:
            self._event().set()
        return True

    def ack(
        self, command_id: int, status: str, detail: str = ""
    ) -> Optional[PlaybackCommandRecord]:
        """Record the device's outcome for a command. None if we never had it.

        `status` is the device's word for what happened: 'ok' when it acted,
        anything else (no_tracks, error, ...) when it could not. Either way the
        command leaves the outstanding set — a command the device explicitly
        failed must not be redelivered forever.
        """
        rec = self._commands.get(command_id)
        if rec is None:
            return None
        rec.status = STATUS_ACKED if status == "ok" else STATUS_FAILED
        rec.ack_status = status
        rec.ack_detail = detail
        rec.acked_at = time.time()
        _append_diag("cmd_ack", {
            "id": rec.id, "type": rec.type, "status": status, "detail": detail,
        })
        if rec.type == "deactivate" and rec.target_device_id:
            # The old device has paused and posted its final state (or said it
            # can't — an older app acks unknown_type); either way hand over now.
            self._send_handoff(
                rec.target_device_id,
                rec.payload.get("handoff_to"),
                bool(rec.payload.get("was_playing")),
            )
        return rec

    def command(self, command_id: int) -> Optional[PlaybackCommandRecord]:
        return self._commands.get(command_id)

    def commands(self, limit: int = 20) -> list[dict[str, Any]]:
        """Recent commands, oldest first — reads like the log it is."""
        records = list(self._commands.values())
        return [r.summary() for r in (records[-limit:] if limit > 0 else records)]

    def pending(self) -> int:
        """Commands never yet handed to the device."""
        return sum(1 for r in self._commands.values() if r.status == STATUS_QUEUED)

    def outstanding(self) -> int:
        """Commands the device has not finished with — queued OR un-acked.

        Distinct from pending() on purpose: a delivered-but-un-acked command is
        exactly the state that used to be invisible, and it is the one worth
        alarming on.
        """
        return sum(
            1 for r in self._commands.values() if r.status not in TERMINAL_STATUSES
        )

    def _record_poll(self) -> None:
        """Log the liveness beat, and any gap that preceded it.

        Only gaps and resumes reach disk. Writing every poll would be ~3.5k
        lines a day to say "still fine"; the question anyone actually asks
        later is "when was it NOT fine".
        """
        now = time.time()
        previous = self._last_poll_at
        self._last_poll_at = now
        self._poll_history.append(now)
        if not self._seen_poll_this_process:
            self._seen_poll_this_process = True
            # A restart is OUR discontinuity, not the device's. Recording it as
            # a gap would manufacture link failures out of every deploy.
            _append_link_event({"event": "resumed", "at": now, "after_restart": True})
            return
        if previous and now - previous > LINK_GAP_THRESHOLD_SECONDS:
            _append_link_event(
                {
                    "event": "gap",
                    "from": previous,
                    "to": now,
                    "seconds": round(now - previous, 1),
                }
            )

    def poll_history(self, limit: int = 200) -> list[float]:
        """Recent poll timestamps, oldest first (in-memory, this process only)."""
        entries = list(self._poll_history)
        return entries[-limit:] if limit > 0 else entries

    # ----- Device registry + active-device targeting (Spotify-Connect style) -----

    def register_device(
        self,
        device_id: str,
        name: Optional[str] = None,
        type: Optional[str] = None,
    ) -> DeviceRecord:
        """Upsert a device and bump its liveness. Called on every poll."""
        now = time.time()
        rec = self._devices.get(device_id)
        if rec is None:
            rec = DeviceRecord(
                id=device_id,
                name=name or device_id,
                type=type or "unknown",
                first_seen=now,
                last_seen=now,
            )
            self._devices[device_id] = rec
        else:
            rec.last_seen = now
            if name:
                rec.name = name
            if type:
                rec.type = type
        return rec

    def touch_device(self, device_id: str) -> None:
        """Bump a known device's liveness without changing its metadata."""
        rec = self._devices.get(device_id)
        if rec is not None:
            rec.last_seen = time.time()

    def _target_device_id(self, now: float) -> Optional[str]:
        """Which device commands go to right now, or None for 'anyone'.

        None (no active device, or the active device has aged past
        DEVICE_STALE_AFTER_SECONDS) is the fallback that stops a sleeping or
        closed PC from stranding playback (rider R2): commands revert to the
        phone.
        """
        if self._active_device_id is None:
            return None
        active = self._devices.get(self._active_device_id)
        if active is None or now - active.last_seen > DEVICE_STALE_AFTER_SECONDS:
            return None
        return self._active_device_id

    def set_active_device(self, device_id: str) -> Optional[DeviceRecord]:
        """Make `device_id` the active renderer. None if it is unknown.

        The phone (LEGACY_DEVICE_ID) is always accepted so playback can be
        handed back to it even before it has polled this process. Wakes any
        parked poller so the newly-active device can claim immediately.
        """
        if device_id != LEGACY_DEVICE_ID and device_id not in self._devices:
            return None
        rec = self._devices.get(device_id)
        if rec is None:
            # Register the phone lazily so it shows up in devices() as active.
            rec = self.register_device(device_id, name="Phone", type="android")
        self._active_device_id = device_id
        if self._arrival is not None:
            self._event().set()
        return rec

    def transfer(self, device_id: str) -> Optional[DeviceRecord]:
        """Make `device_id` the renderer and move what was playing onto it.

        Handshake: the previous renderer gets a targeted `deactivate` (pause +
        post final state); its ack triggers a targeted `activate` to the new
        device carrying the queue and exact position. If the previous renderer
        is not live, the handoff is sent straight away from its last report.
        None if the device is unknown.
        """
        now = time.time()
        # The DECLARED renderer, even if it has gone stale: a PC that slept
        # mid-song still holds the queue the phone should pick up.
        prev = self._active_device_id or LEGACY_DEVICE_ID
        rec = self.set_active_device(device_id)
        if rec is None or prev == device_id:
            return rec
        prev_state = self.get_state(prev) or {}
        was_playing = bool(prev_state.get("playing"))
        prev_rec = self._devices.get(prev)
        if prev_rec is not None and now - prev_rec.last_seen < DEVICE_STALE_AFTER_SECONDS:
            self._enqueue(
                "deactivate",
                {"handoff_to": device_id, "was_playing": was_playing},
                target_device_id=prev,
                source="transfer",
            )
        else:
            self._send_handoff(prev, device_id, was_playing)
        return rec

    def _send_handoff(self, from_id: str, to_id: Optional[str], was_playing: bool) -> None:
        """Queue the `activate` that resumes `from_id`'s music on `to_id`."""
        if not to_id:
            return
        state = self.get_state(from_id) or {}
        index = state.get("queue_index") or 0
        # Real tracks only, from the current one on: voice clips and streams
        # report non-positive ids and can't be replayed elsewhere.
        upcoming = [
            q for q in state.get("queue") or [] if q.get("index", 0) >= index
        ]
        track_ids = [q["id"] for q in upcoming if isinstance(q.get("id"), int) and q["id"] > 0]
        current = (state.get("track") or {}).get("id")
        resumes_current = bool(track_ids) and track_ids[0] == current
        payload = {
            "from_device": from_id,
            "track_ids": track_ids,
            "position_ms": int(state.get("position_ms") or 0) if resumes_current else 0,
            "playing": was_playing and bool(track_ids),
        }
        book = None if track_ids else _handoff_book(state)
        if book is not None:
            # #2680: an audiobook follows too. A phone that predates this sees
            # empty track_ids and just becomes the target, as before.
            payload.update(book_id=book["book_id"], position_ms=book["position_ms"], playing=was_playing)
        self._enqueue("activate", payload, target_device_id=to_id, source="transfer")

    @property
    def active_device_id(self) -> Optional[str]:
        return self._active_device_id

    def devices(self) -> list[dict[str, Any]]:
        """Every known renderer, with liveness + which one is active."""
        now = time.time()
        out = []
        for rec in self._devices.values():
            age = now - rec.last_seen
            out.append(
                {
                    "id": rec.id,
                    "name": rec.name,
                    "type": rec.type,
                    "last_seen_at": rec.last_seen,
                    "last_seen_age_seconds": round(age, 1),
                    "connected": age < DEVICE_STALE_AFTER_SECONDS,
                    "active": rec.id == self._active_device_id,
                }
            )
        return out

    def set_state(self, state: dict[str, Any], device_id: Optional[str] = None) -> None:
        device_key = device_id or LEGACY_DEVICE_ID
        prev = self._states.get(device_key)
        self._states[device_key] = (state, time.time())
        # #3249: log a state line only when play/pause, track or queue index
        # changes, so a halt ("paused 6 s before the end") is on disk without
        # writing every heartbeat.
        if prev is None or _state_key(prev[0]) != _state_key(state):
            track = state.get("track") or {}
            _append_diag("state", {
                "device": device_key,
                "playing": state.get("playing"),
                "track_id": track.get("id") if isinstance(track, dict) else None,
                "position_ms": state.get("position_ms"),
                "duration_ms": state.get("duration_ms"),
                "queue_index": state.get("queue_index"),
                "queue_length": state.get("queue_length"),
                "volume": state.get("volume"),  # #3504
            })
            if prev is not None and prev[0].get("playing") and not state.get("playing"):
                _append_diag("pause_observed", self._pause_cause(device_key))  # #3552
            if not state.get("playing"):  # #5836 the pause start, not the last paused report
                self._paused_since.setdefault(device_key, time.time())  # #5836
            paused_since = self._paused_since.pop(device_key, None) if state.get("playing") else None  # #5836
            if (paused_since is not None  # #5836 only set by an earlier paused report
                    and time.time() - paused_since >= RESUME_MIN_PAUSED_S):  # #5836 not a sub-second gap between items
                # Playback resumed (Todd pressed play, or anything else): an outro pause
                # still owed must never re-pause him now.  # #5836
                self._retire_superseded(f"device {device_key} resumed playback")  # #5836
        elif _volume_moved(prev[0].get("volume"), state.get("volume")):  # #3504 gain audit: ducks + per-track gain
            track = state.get("track") or {}  # #3504
            _append_diag("volume", {  # #3504
                "device": device_key, "volume": state.get("volume"),  # #3504
                "track_id": track.get("id") if isinstance(track, dict) else None,  # #3504
                "position_ms": state.get("position_ms"),  # #3504
            })  # #3504


        self._maybe_save_queue(state, device_key)  # #3601
        rec = self._devices.get(device_key)  # #4456
        app_installs.record(device_key, getattr(rec, "name", None),  # #4456 fail-soft, throttled
                            state.get("app_version_name"), state.get("app_version_code"))  # #4456

        # Hook: top_up the DJ pool if it's running (#5495, item 1)
        self._maybe_top_up_pool(state, device_key)
        # Same place: DJ trigger cues at track boundaries (#5480 #5515)
        self._maybe_run_triggers(state, device_key)

    def _pause_cause(self, device_key: str) -> dict[str, Any]:
        """The newest pause-type command sent in the last 15 s, if any (#3552).
        None means the phone paused itself (focus, headphones, a tap); its own
        pause_source client-log line says which."""
        now = time.time()
        for rec in reversed(self._commands.values()):
            if now - rec.created_at > 15:
                break
            if rec.type in PAUSE_CMDS:
                return {"device": device_key, "command_id": rec.id, "type": rec.type,
                        "source": rec.source, "age_s": round(now - rec.created_at, 1)}
        return {"device": device_key, "command_id": None, "source": "device"}

    def _maybe_save_queue(self, state: dict[str, Any], device_key: str) -> None:
        """Persist a resume snapshot on a track/index/play change, or every
        LAST_QUEUE_REFRESH_SECONDS while playing (#3601). Never overwrites a
        real queue with an empty one: a relaunched app reports nothing, and
        that report is exactly when the snapshot is needed."""
        snap = queue_snapshot(state)
        if snap is None:
            return
        now = time.time()
        last = self._saved_queue_at.get(device_key)
        if last and last[0] == _state_key(state) and (
            not state.get("playing") or now - last[1] < LAST_QUEUE_REFRESH_SECONDS
        ):
            return
        self._saved_queue_at[device_key] = (_state_key(state), now)
        _save_last_queue(device_key, {**snap, "device": device_key, "at": now})

    def _renderer_id(self) -> str:
        """The device whose now-playing counts: the live active one, else the phone."""
        return self._target_device_id(time.time()) or LEGACY_DEVICE_ID

    def get_state(self, device_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        entry = self._states.get(device_id or self._renderer_id())
        if entry is None:
            return None
        state, at = entry
        return {**state, "updated_at": at}

    def device_status(self) -> dict[str, Any]:
        """Everything the DJ needs to tell a dead player from a quiet one."""
        now = time.time()

        def age(ts: float) -> Optional[float]:
            return round(now - ts, 1) if ts else None

        poll_age = age(self._last_poll_at)
        last = self._last_delivered
        state_at = self._states.get(self._renderer_id(), (None, 0.0))[1]
        return {
            "connected": poll_age is not None and poll_age < DEVICE_STALE_AFTER_SECONDS,
            "last_poll_at": self._last_poll_at or None,
            "last_poll_age_seconds": poll_age,
            "last_state_at": state_at or None,
            "last_state_age_seconds": age(state_at),
            "ever_reported_state": bool(state_at),
            "last_command_id": last.id if last else None,
            "last_command_type": last.type if last else None,
            "last_command_delivered_at": self._last_delivered_at or None,
            "last_command_delivered_age_seconds": age(self._last_delivered_at),
            # The ack is the answer to "did it actually land", which is the
            # question the 2026-08-14 test could not ask (#900 Phase 3a).
            "last_command_status": last.status if last else None,
            "last_command_ack_status": last.ack_status if last else None,
            "last_command_ack_detail": last.ack_detail if last else "",
            "pending": self.pending(),
            "outstanding": self.outstanding(),
            "polls_recorded": len(self._poll_history),
            # Which renderer commands currently target. active_device_id is the
            # DECLARED active device; effective_target_device_id is None when it
            # has gone stale and playback has fallen back to the phone.
            "active_device_id": self._active_device_id,
            "effective_target_device_id": self._target_device_id(now),
            "devices": self.devices(),
        }

    def _maybe_top_up_pool(self, state: dict[str, Any], device_key: str) -> None:
        """Keep the DJ pool `ahead` tracks deep, append-only (#5495 item 1).

        Runs on the renderer's state reports, once per track change: a report
        for the same current track is the phone repeating itself, and topping
        up again before it has applied the last "queue" command would double
        the picks. Paused, a live stream (-1) or a DJ break (<0) never tops up.
        """
        try:
            from audiplex.dj_pool import get_pool

            pool = get_pool()
            if not pool.is_active() or device_key != self._renderer_id():
                return
            from audiplex.scheduled_stop import controller as stop_controller

            if stop_controller.latch_active(time.time()):  # #3505: Todd asked it to stop
                return
            track = state.get("track") or {}
            current = track.get("id") if isinstance(track, dict) else None
            if current is None or current < 0 or not state.get("playing"):
                return
            previous = pool.state.get("last_topup_current_track_id")
            if current == previous:
                return  # no track change since the last look

            idx = state.get("queue_index") or 0
            queue = [q for q in state.get("queue") or [] if isinstance(q, dict)]
            after = [q.get("id") for q in queue if (q.get("index") or 0) > idx]
            in_queue = [q.get("id") for q in queue if isinstance(q.get("id"), int)]

            db = _pool_session()
            try:
                result = pool.top_up(
                    current_track_id=current,
                    upcoming_track_ids=[current] + after,
                    current_played_track_ids=in_queue,
                    db=db,
                    previous_track_id=previous,
                )
            finally:
                if db is not None:
                    db.close()
            cue_ids = list(result.get("cue_picks") or [])
            if cue_ids:  # #3644: a cue's track plays next, not after a deep queue
                self._enqueue("play_next", {"track_ids": cue_ids}, source="dj_pool:cue")
            fill = [t for t in result.get("picks") or [] if t not in cue_ids]
            if fill:
                self.send_tracks("queue", fill, source="dj_pool:top_up")
        except Exception as e:  # never let the pool break a state report
            print(f"[dj_pool] top-up skipped: {e}", flush=True)

    def send_tracks(self, first_type: str, ids: list[int], source: str = "server") -> list[int]:
        """`first_type` with the first QUEUE_CHUNK ids, then `queue` chunks in
        order (#3644, same chunking as the MCP's #3249): the phone resolves a
        list one lookup batch at a time, so a 300-track list must not arrive as
        one command. Returns the command ids."""
        sent = [self._enqueue(first_type, {"track_ids": list(ids[:QUEUE_CHUNK])}, source=source).id]
        for i in range(QUEUE_CHUNK, len(ids), QUEUE_CHUNK):
            sent.append(self._enqueue("queue", {"track_ids": list(ids[i:i + QUEUE_CHUNK])},
                                      source=source).id)
        return sent

    def replan_pool(self, source: str) -> dict[str, Any]:
        """Re-pick the renderer's queue after the current song from the pool's
        lanes as they are now, and replace it (#3644). Used after a lane pause/
        remove or a spec edit, which a deep queue would otherwise hide for hours."""
        from audiplex.dj_pool import get_pool
        from audiplex.scheduled_stop import controller as stop_controller

        pool = get_pool()
        state = self.get_state() or {}
        track = state.get("track") or {}
        current = track.get("id") if isinstance(track, dict) else None
        if not pool.is_active() or current is None or current < 0:
            return {"replanned": False, "reason": "no pool or nothing playing"}
        if state.get("queue_origin") == "manual":  # #7295 review: an album/playlist Todd started is not the pool's to rewrite
            return {"replanned": False, "reason": "a manual queue is playing"}
        if stop_controller.latch_active(time.time()):
            return {"replanned": False, "reason": "a stop is latched"}
        idx = state.get("queue_index") or 0
        queue = [q for q in state.get("queue") or [] if isinstance(q, dict)]
        after = [q.get("id") for q in queue if (q.get("index") or 0) > idx and isinstance(q.get("id"), int)]
        before = [q.get("id") for q in queue if (q.get("index") or 0) < idx and isinstance(q.get("id"), int)]
        db = _pool_session()
        try:
            picks = pool.replan(current, after, before, db=db)
        finally:
            if db is not None:
                db.close()
        pool.state["last_topup_current_track_id"] = current
        pool._persist()
        if not picks:  # never empty the queue just because nothing is eligible
            return {"replanned": False, "reason": "no eligible picks; queue left as it is"}
        ids = self.send_tracks("replace_upcoming", picks, source=source)
        return {"replanned": True, "count": len(picks), "command_ids": ids}

    def _maybe_run_triggers(self, state: dict[str, Any], device_key: str) -> None:
        """Feed the renderer's report to the DJ trigger engine (#5480 #5515).
        Runs whether or not a pool is active: an armed ride outro needs no pool."""
        try:
            if device_key != self._renderer_id():
                return
            from audiplex import dj_triggers

            dj_triggers.on_state(state, self)
        except Exception as e:  # never let a cue break a state report
            print(f"[dj_triggers] boundary skipped: {e}", flush=True)

    def add_client_log(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Append a client-shipped log entry. Server clock is authoritative for
        ordering; the client's own timestamp is kept alongside it."""
        self._log_seq += 1
        record = {**entry, "id": self._log_seq, "received_at": time.time()}
        self._client_log.append(record)
        if record.get("event") == "process_exit":
            _persist_exit(record)
        _append_diag("client_log", record)
        return record

    def client_log(self, limit: int = 50) -> list[dict[str, Any]]:
        """Most recent entries last, oldest first — reads like a log file."""
        entries = list(self._client_log)
        return entries[-limit:] if limit > 0 else entries


def _persist_exit(record: dict[str, Any]) -> None:
    """Append one process-exit report to the on-disk log.

    Best-effort by design: this runs inside the request that accepts the
    report, and a disk problem must not turn into a 500 that makes the phone
    treat the entry as undelivered. Losing the durable copy is bad; losing the
    entry AND the phone's watermark position is worse.
    """
    try:
        EXIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(EXIT_LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError:
        pass


def _append_link_event(record: dict[str, Any]) -> None:
    """Append one link gap/resume to disk.

    Best-effort like the exit log: this runs inside the device's long-poll, and
    a disk problem must never turn the liveness beat into a 500.
    """
    try:
        LINK_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LINK_LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError:
        pass


def read_link_history(limit: int = 50) -> list[dict[str, Any]]:
    """Link gaps and resumes that survived a restart, oldest first.

    This is the durable answer to "did the link actually hold overnight" — a
    question that was unanswerable on 2026-08-18 because the only record was a
    single in-memory float (#3031).
    """
    try:
        with open(LINK_LOG_PATH, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines[-limit:] if limit > 0 else lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def queue_snapshot(state: dict[str, Any]) -> Optional[dict[str, Any]]:
    """What it takes to put this music queue back (#3601), or None when there
    is nothing replayable (empty, a book, only clips/streams).

    Real tracks only (voice clips and streams report non-positive ids). If the
    current item is a clip, resume at the next real track from its start.
    """
    queue = sorted(
        (q for q in state.get("queue") or [] if isinstance(q, dict)),
        key=lambda q: q.get("index") or 0,
    )
    real = [q for q in queue if isinstance(q.get("id"), int) and q["id"] > 0]
    if not real or state.get("book"):
        return None
    qi = state.get("queue_index") or 0
    track = state.get("track") or {}
    current = track.get("id") if isinstance(track, dict) else None
    at = next((n for n, q in enumerate(real) if (q.get("index") or 0) >= qi), len(real) - 1)
    on_current = (real[at].get("index") or 0) == qi and real[at]["id"] == current
    return {
        "track_ids": [q["id"] for q in real],
        "index": at,
        "track_id": real[at]["id"],
        "title": real[at].get("title"),
        "artist": real[at].get("artist"),
        "position_ms": int(state.get("position_ms") or 0) if on_current else 0,
        "playing": bool(state.get("playing")),
        "origin": state.get("queue_origin"),
    }


def _save_last_queue(device_key: str, snap: dict[str, Any]) -> None:
    """Atomic write (temp + rename): a restart mid-write can't corrupt it (#3601)."""
    try:
        data = read_last_queues()
        data[device_key] = snap
        LAST_QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = LAST_QUEUE_PATH.with_name(LAST_QUEUE_PATH.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, LAST_QUEUE_PATH)
    except OSError:
        pass


def read_last_queues() -> dict[str, Any]:
    """{device: snapshot} as last persisted; {} when none or unreadable (#3601)."""
    try:
        data = json.loads(LAST_QUEUE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _state_key(state: dict[str, Any]) -> tuple:
    track = state.get("track") or {}
    tid = track.get("id") if isinstance(track, dict) else None
    return (bool(state.get("playing")), tid, state.get("queue_index"))


def _volume_moved(before: Any, after: Any) -> bool:  # #3504
    """A reported player volume changed by more than 1% of full scale."""  # #3504
    if not isinstance(after, (int, float)):  # #3504
        return False  # #3504
    return not isinstance(before, (int, float)) or abs(after - before) > 0.01  # #3504


def _cmd_diag(rec: PlaybackCommandRecord) -> dict[str, Any]:
    """A command's diag line. Track lists are summarized (count + first few
    ids), since a 990-track queue would otherwise put ~10 KB per line."""
    payload = dict(rec.payload or {})
    ids = payload.get("track_ids")
    if isinstance(ids, list) and len(ids) > 5:
        payload["track_ids"] = ids[:5]
        payload["track_count"] = len(ids)
    return {"id": rec.id, "type": rec.type, "payload": payload,
            "target": rec.target_device_id, "source": rec.source}


def _append_diag(kind: str, record: dict[str, Any]) -> None:
    """Append one line to the rotating playback diag log (#3249).

    Best-effort like the exit and link logs: this runs inside a phone request
    or a DJ command, and a disk problem must never become a 500 there.
    """
    try:
        path = DIAG_LOG_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= DIAG_LOG_MAX_BYTES:
            for n in range(DIAG_LOG_BACKUPS - 1, 0, -1):
                older = path.with_name(f"{path.name}.{n}")
                if older.exists():
                    os.replace(older, path.with_name(f"{path.name}.{n + 1}"))
            os.replace(path, path.with_name(f"{path.name}.1"))
        line = {"kind": kind, "at": time.time(), **record}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, default=str) + "\n")
    except OSError:
        pass


def read_diag_history(limit: int = 200, kind: Optional[str] = None) -> list[dict[str, Any]]:
    """Recent diag lines from the current file, oldest first, optionally one kind."""
    try:
        with open(DIAG_LOG_PATH, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if kind is None or rec.get("kind") == kind:
            out.append(rec)
    return out[-limit:] if limit > 0 else out


def read_persisted_exits(limit: int = 50) -> list[dict[str, Any]]:
    """Process-exit reports that survived a restart, oldest first."""
    try:
        with open(EXIT_LOG_PATH, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines[-limit:] if limit > 0 else lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


# #2680: how fresh the phone's saved book position must be for a handoff to
# treat it as "the book that is playing". The phone saves every 30 s while a
# book plays; anything older means the phone was on music or idle.
BOOK_HANDOFF_FRESH_SECONDS = 120


def _handoff_book(state: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The audiobook a handoff should carry, or None (#2680).

    The PC reports its book in state["book"] with a book-global position. The
    phone reports no book id, only track=None, so its book is the most recently
    saved unfinished position, and only if that save is fresh. A phone playing
    music reports a track, so it can never be mistaken for a book.
    """
    book = state.get("book")
    if isinstance(book, dict) and isinstance(book.get("id"), int):
        return {"book_id": book["id"], "position_ms": int(state.get("position_ms") or 0)}
    if state.get("track") is not None or not state:
        return None
    try:
        db = _book_session()
    except Exception:
        logging.getLogger(__name__).exception("book handoff: no DB session")
        return None
    if db is None:
        return None
    try:
        from datetime import datetime, timedelta, timezone

        from audiplex.models import PlaybackPosition

        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
            seconds=BOOK_HANDOFF_FRESH_SECONDS
        )
        row = (
            db.query(PlaybackPosition)
            .filter(
                PlaybackPosition.is_finished == False,  # noqa: E712
                PlaybackPosition.updated_at >= cutoff,
            )
            .order_by(PlaybackPosition.updated_at.desc())
            .first()
        )
        if row is None:
            return None
        # The phone's own report (book-global, a few seconds old) beats its
        # progress save (up to 30 s old) when it has one.
        reported = int(state.get("position_ms") or 0)
        return {
            "book_id": row.book_id,
            "position_ms": reported if reported > 0 else int(row.position_seconds * 1000),
        }
    finally:
        db.close()


def _book_session():
    """DB session for the phone-book handoff lookup (#2680; tests patch this)."""
    return _pool_session()


# Module-level singleton (single-device v1).
def _pool_session():
    """A DB session for the DJ pool top-up hook (#5495; tests monkeypatch this)."""
    from audiplex import database

    if database._SessionLocal is None:
        database.init_db()
    return database._SessionLocal()


bus = PlaybackBus()
