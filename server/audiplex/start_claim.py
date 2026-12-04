# First-one-there-wins gate for AI persona music/book starts (#7408).  # #7408
import itertools  # #7408
import logging  # #7408
import re  # #7408
import threading  # #7408

WINDOW_S = 60.0  # #7408
KINDS = {"music", "book"}  # #7408

_LOG = logging.getLogger(__name__)  # #7408
_LOCK = threading.Lock()  # #7408
_CLAIMS: list[dict] = []  # #7408
_IDS = itertools.count(1)  # #7408
_MSG_ID = re.compile(r"\bmsg\s*#?\d+|\b\d{5,}\b", re.IGNORECASE)  # #7408
_QUOTED = re.compile(r'"[^"]+"|\u201c[^\u201d]+\u201d')  # #7408
_HINT = " A replace_reason must quote Todd's words or cite his msg id."  # #7408


def persona_of(source: str | None) -> str | None:  # #7408
    if not isinstance(source, str) or "/" not in source:  # #7408
        return None  # #7408
    rest = source.split("/", 1)[1]  # #7408
    persona = rest.split(":", 1)[0].strip().lower()  # #7408
    return persona or None  # #7408


def _tool_of(source: str) -> str:  # #7408
    rest = source.split("/", 1)[1]  # #7408
    return rest.split(":", 1)[1].strip() if ":" in rest else ""  # #7408


def _prune(now: float) -> None:  # #7408
    _CLAIMS[:] = [c for c in _CLAIMS if now - c["at"] < WINDOW_S]  # #7408


def _reason_ok(reason: str) -> bool:  # #7408
    text = (reason or "").strip()  # #7408
    if len(text) < 12:  # #7408
        return False  # #7408
    return bool(_MSG_ID.search(text) or _QUOTED.search(text))  # #7408


def claim(kind: str, what: str, source: str, now: float, replace_reason: str = "") -> dict:  # #7408
    if kind not in KINDS:  # #7408
        raise ValueError(f"unknown kind: {kind!r}")  # #7408
    persona = persona_of(source)  # #7408
    if persona is None:  # #7408
        return {"ok": True, "gated": False}  # #7408
    with _LOCK:  # #7408
        _prune(now)  # #7408
        live = max(_CLAIMS, key=lambda c: (c["at"], c["id"])) if _CLAIMS else None  # #7408
        overrode = None  # #7408
        if live is not None and live["persona"] != persona:  # #7408
            age = now - live["at"]  # #7408
            where = f"{live['tool']}: {live['what']}" if live["what"] else live["tool"]  # #7408
            detail = (  # #7408
                f"Already started by {live['persona']} ({where}) {int(age)} s ago; "  # #7408
                "first one there wins. Leave it, or ask Todd."  # #7408
            )  # #7408
            if not replace_reason:  # #7408
                return {"ok": False, "holder": live["persona"], "detail": detail}  # #7408
            if not _reason_ok(replace_reason):  # #7408
                return {"ok": False, "holder": live["persona"], "detail": detail + _HINT}  # #7408
            overrode = live["persona"]  # #7408
            _LOG.warning(  # #7408
                "start claim override: %s replaced %s, reason: %s",  # #7408
                persona, overrode, replace_reason.strip(),  # #7408
            )  # #7408
        claim_id = next(_IDS)  # #7408
        _CLAIMS.append({  # #7408
            "persona": persona, "tool": _tool_of(source), "kind": kind,  # #7408
            "what": what, "at": now, "id": claim_id,  # #7408
        })  # #7408
        result = {"ok": True, "gated": True, "claim_id": claim_id}  # #7408
        if overrode is not None:  # #7408
            result["overrode"] = overrode  # #7408
        return result  # #7408


def release(claim_id: int, source: str) -> bool:  # #7408
    persona = persona_of(source)  # #7408
    if persona is None:  # #7408
        return False  # #7408
    with _LOCK:  # #7408
        for held in _CLAIMS:  # #7408
            if held["id"] == claim_id and held["persona"] == persona:  # #7408
                _CLAIMS.remove(held)  # #7408
                return True  # #7408
    return False  # #7408


def reset() -> None:  # tests only  # #7408
    global _IDS  # #7408
    with _LOCK:  # #7408
        _CLAIMS.clear()  # #7408
        _IDS = itertools.count(1)  # #7408
