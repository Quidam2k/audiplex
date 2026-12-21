"""#2021 isolated end-to-end: a NAMED /web tab is that computer's speaker.

    C:\\Python311\\python.exe windows_client/scripts/e2e_named_tab_isolated.py [--port 8198] [--keep]

Stands up a throwaway server (temp config + fresh DB, three silent MP3s) and opens
/web in HEADLESS Chromium (muted, never a window) with localStorage
"audiplex.renderer.name" = "E2E Athena". Then checks:
  (a) the tab registers idle on load as web-e2e-athena / "E2E Athena";
  (b) while idle it takes nothing: a play_now goes to a fake phone (paramless polls);
  (c) a reload keeps the same id, with no second web device;
  (d) a duplicate tab keeps a per-tab id and does not join the bus;
  (e) the real MCP dj_transfer("E2E Athena") moves the phone's queue + spot to the tab;
  (f) skip and pause from the DJ drive the tab;
  (g) back to the phone: the tab hands over, then stays on the bus idle;
  (h) a tab with no name behaves as before (#7650: joins only when picked);
  (i) clearing the name turns the tab back into a plain one (renaming is refused while it plays).
Refuses :8100, the live DB and a busy port. Exit 0 = every check passed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import logging

logging.getLogger("httpx").setLevel(logging.WARNING)

REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / "server"
LIVE_PORT = 8100
LIVE_DB = (SERVER / "audiplex.db").resolve()
NAME, DEV_ID = "E2E Athena", "web-e2e-athena"
PHONE_SEEK_MS = 30_000

failures: list[str] = []
t0 = time.monotonic()


def note(msg: str) -> None:
    print(f"[{time.monotonic() - t0:6.2f}s] {msg}", flush=True)


def check(ok, what: str) -> bool:
    note(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)
    return bool(ok)


def wait(pred, timeout: float, step: float = 0.25):
    deadline = time.monotonic() + timeout
    while True:
        try:
            v = pred()
        except Exception:  # a page mid-reload, a busy server
            v = None
        if v or time.monotonic() >= deadline:
            return v
        time.sleep(step)


def guard(port: int, db: Path) -> None:
    if port == LIVE_PORT:
        sys.exit(f"refusing to run against the live port {LIVE_PORT}")
    if db.resolve() == LIVE_DB:
        sys.exit(f"refusing to run against the live DB {LIVE_DB}")
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            sys.exit(f"refusing: something is already listening on :{port}")


def mint(tmp: Path, env: dict, username: str | None) -> str:
    cmd = [sys.executable, "-m", "audiplex.create_service_token"] + (["--username", username] if username else [])
    out = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        if "AUDIPLEX_TOKEN=" in line:
            return line.split("AUDIPLEX_TOKEN=", 1)[1].strip()
    raise RuntimeError(f"no token in: {out}")


def silent_mp3(path: Path, n: int) -> None:
    for codec in (["-c:a", "mp3_mf", "-b:a", "128k", "-frame_size", "1152"], ["-c:a", "libmp3lame"]):
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                            "-t", "120", *codec, "-metadata", f"title=E2E Silence {n}", "-metadata", "artist=E2E Artist",
                            "-metadata", "album=E2E Album", "-metadata", f"track={n}", str(path)])
        if r.returncode == 0:
            return
    raise RuntimeError("ffmpeg could not make an MP3")


class FakePhone(threading.Thread):
    """Polls the bus exactly like the real phone (no device params), acks, keeps a clock."""

    def __init__(self, base: str, token: str) -> None:
        super().__init__(daemon=True)
        self.http = httpx.Client(base_url=base, headers={"Authorization": f"Bearer {token}"}, timeout=40)
        self.cmds: list[dict] = []
        self.queue: list[int] = []
        self.playing = False
        self.pos_ms = 0
        self.since = time.monotonic()
        self.stopped = False

    def position(self) -> int:
        return self.pos_ms + (int((time.monotonic() - self.since) * 1000) if self.playing else 0)

    def seek(self, ms: int) -> None:
        self.pos_ms, self.since = ms, time.monotonic()

    def got(self, kind: str) -> list[dict]:
        return [c for c in self.cmds if c["type"] == kind]

    def report(self) -> None:
        q = self.queue
        self.http.post("/api/playback/state", json={
            "playing": self.playing, "track": {"id": q[0], "title": "t", "artist": "a"} if q else None,
            "book": None, "position_ms": self.position(), "duration_ms": 120000, "queue_length": len(q),
            "queue_index": 0, "queue": [{"index": i, "id": x, "title": "t", "artist": "a"} for i, x in enumerate(q)],
            "volume": 1.0, "app_version_name": "e2e"})

    def run(self) -> None:
        last = 0.0
        while not self.stopped:
            try:
                r = self.http.get("/api/playback/command/next")
            except httpx.HTTPError:
                time.sleep(0.5)
                continue
            if r.status_code == 200:
                cmd = r.json()
                self.cmds.append(cmd)
                p = cmd.get("payload") or {}
                if cmd["type"] in ("play_now", "activate") and p.get("track_ids"):
                    self.queue = [int(x) for x in p["track_ids"]]
                    self.seek(int(p.get("position_ms") or 0))
                    self.playing = p.get("playing", True) is not False
                elif cmd["type"] == "deactivate":
                    self.seek(self.position())
                    self.playing = False
                    self.report()  # the handoff reads this exact spot
                self.http.post(f"/api/playback/command/{cmd['id']}/ack", json={"status": "ok", "detail": ""})
            if self.playing and time.monotonic() - last > 1:
                last = time.monotonic()
                try:
                    self.report()
                except httpx.HTTPError:
                    pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8198)
    ap.add_argument("--keep", action="store_true", help="keep the temp folder")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="audiplex-e2e-named-"))
    db = tmp / "audiplex.db"
    guard(args.port, db)
    base = f"http://127.0.0.1:{args.port}"
    music = tmp / "lib" / "music" / "E2E Artist" / "E2E Album"
    music.mkdir(parents=True)
    for n in (1, 2, 3):
        silent_mp3(music / f"0{n} E2E Silence {n}.mp3", n)
    speech = tmp / "speech_state.json"
    speech.write_text("{}", encoding="utf-8")  # nobody talking
    (tmp / "config.yaml").write_text(json.dumps({
        "library_roots": [{"path": str(tmp / "lib" / "music"), "category": "music"}],
        "database_url": f"sqlite:///{db.as_posix()}", "port": args.port,
        "cover_cache_dir": str(tmp / "covers"), "dj_clip_dir": str(tmp / "dj_clips"),
        "jwt_secret": "e2e-named-" + "0" * 40}), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(SERVER), "DJ_SPEECH_STATE_FILE": str(speech),
           "AUDIPLEX_EXIT_LOG": str(tmp / "exits.jsonl"), "AUDIPLEX_LINK_LOG": str(tmp / "link.jsonl"),
           "AUDIPLEX_DIAG_LOG": str(tmp / "diag.jsonl"), "AUDIPLEX_DJ_POOL_STATE": str(tmp / "pool.json"),
           "AUDIPLEX_CHIME_CACHE_DIR": str(tmp / "chimes")}
    log = open(tmp / "server.log", "w", encoding="utf-8")
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "audiplex.main:app", "--host", "127.0.0.1",
                               "--port", str(args.port)], cwd=tmp, env=env, stdout=log, stderr=subprocess.STDOUT)
    pw = browser = phone = None
    try:
        if not wait(lambda: httpx.get(f"{base}/docs", timeout=2).status_code == 200, 60):
            raise RuntimeError("server did not come up")
        dj_token = mint(tmp, env, None)
        web_token, phone_token = mint(tmp, env, "e2e-web"), mint(tmp, env, "e2e-phone")
        dj = httpx.Client(base_url=base, headers={"Authorization": f"Bearer {dj_token}"}, timeout=30)
        dj.post("/api/library/scan")

        def tracks():
            ids = [t["id"] for a in dj.get("/api/music/artists").json()
                   for t in dj.get(f"/api/music/artists/{a['id']}/tracks").json()]
            return sorted(ids) if len(ids) >= 3 else None

        t1, t2, t3 = (wait(tracks, 60) or [None] * 3)[:3]
        if t1 is None:
            raise RuntimeError("tracks never scanned")
        note(f"server :{args.port} up in {tmp}; tracks {[t1, t2, t3]}")

        def devices() -> dict:
            return dj.get("/api/playback/devices").json()

        def dev(i: str) -> dict | None:
            return next((d for d in devices()["devices"] if d["id"] == i), None)

        def cmd(kind: str, payload: dict | None = None) -> None:
            dj.post("/api/playback/command", json={"type": kind, "payload": payload or {}}).raise_for_status()

        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True, args=["--mute-audio", "--autoplay-policy=no-user-gesture-required"])
        init = ("(() => { const s = (k, v) => { if (localStorage.getItem(k) === null) localStorage.setItem(k, v); };"
                f" s('audiplex.token', {json.dumps(web_token)});")
        ctx = browser.new_context()
        # The name is seeded once per tab (sessionStorage survives a reload), so clearing it in (i) sticks.
        ctx.add_init_script(init + " if (!sessionStorage.getItem('e2e.seeded')) {"
                            f" localStorage.setItem('audiplex.renderer.name', {json.dumps(NAME)});"
                            " sessionStorage.setItem('e2e.seeded', '1'); } })();")
        page = ctx.new_page()
        page.goto(f"{base}/web/")
        ev = page.evaluate
        strip_hidden = lambda pg: pg.evaluate("document.getElementById('rd-strip').hidden")  # noqa: E731

        # (a)
        d = wait(lambda: (x := dev(DEV_ID)) and x["connected"] and x, 15)
        check(d and d["name"] == NAME and not d["active"], f"(a) tab registers idle as {DEV_ID} / {NAME!r}: {d}")
        check(ev("[RD.named, RD.running, RD.active]") == [True, True, False], "(a) RD named, polling, not active")
        check(strip_hidden(page), "(a) 'Playing here' strip hidden while idle")

        # (b)
        phone = FakePhone(base, phone_token)
        phone.start()
        cmd("play_now", {"track_ids": [t1, t2, t3]})
        check(wait(lambda: phone.got("play_now"), 10), "(b) untargeted play_now goes to the phone")
        time.sleep(3)
        check(ev("RD.queue.length") == 0, "(b) idle tab took nothing")
        phone.seek(PHONE_SEEK_MS)

        # (c)
        page.reload()
        check(wait(lambda: ev("RD.running && RD.id") == DEV_ID, 15), "(c) reload keeps id and rejoins")
        devs = devices()["devices"]
        check(sum(x["id"] == DEV_ID for x in devs) == 1 and
              not [x for x in devs if x["type"] == "web" and x["connected"] and x["id"] != DEV_ID],
              f"(c) one web device only: {[(x['id'], x['connected']) for x in devs]}")

        # (d)
        page2 = ctx.new_page()
        page2.goto(f"{base}/web/")
        time.sleep(3)
        r2 = page2.evaluate("[RD.id, RD.named, RD.running]")
        check(r2[0] != DEV_ID and r2[1] is False and r2[2] is False, f"(d) duplicate tab stays a plain tab: {r2}")
        check(ev("RD.id") == DEV_ID, "(d) first tab keeps the name")
        page2.close()

        # (e) the real MCP tool, by name
        (tmp / "pantheon").mkdir()  # an empty Pantheon root: nothing real is read
        os.environ.update(AUDIPLEX_URL=base, AUDIPLEX_TOKEN=dj_token, DJ_SPEECH_STATE_FILE=str(speech),
                          AUDIPLEX_PANTHEON_ROOT=str(tmp / "pantheon"))
        sys.path.insert(0, str(REPO))
        from audiplex_mcp import server as mcp_server
        tool = getattr(mcp_server.dj_transfer, "fn", mcp_server.dj_transfer)
        out: list[str] = []  # Playwright's sync API owns this thread's event loop
        def call() -> None:
            try:
                out.append(asyncio.run(tool(NAME)))
            except Exception as e:  # noqa: BLE001 - reported, then the checks below fail
                out.append(f"ERROR {type(e).__name__}: {e}")
        th = threading.Thread(target=call)
        th.start()
        th.join(60)
        note("dj_transfer -> " + (out[0] if out else "(no reply)").replace("\n", " | "))
        check(wait(lambda: phone.got("deactivate"), 15), "(e) phone told to hand over")
        check(wait(lambda: devices()["active_device_id"] == DEV_ID, 15), "(e) server: tab is the active device")
        check(wait(lambda: ev("RD.active && !document.getElementById('rd-strip').hidden"), 15),
              "(e) tab active, strip showing")
        check(wait(lambda: ev("RD.queue.map(t => t.id)") == [t1, t2, t3], 10), "(e) tab has the phone's queue")
        pos = wait(lambda: ev("RD.audio && !RD.audio.paused && RD.queue[RD.index].id === %d && RD.audio.currentTime * 1000" % t1), 15)
        handed = phone.pos_ms  # where the phone paused on deactivate (seek + the seconds it kept playing)
        check(pos and handed >= PHONE_SEEK_MS and 0 <= pos - handed < 3000,
              f"(e) tab plays track 1 from the phone's spot: tab {pos:.0f} ms, phone paused at {handed} ms")
        st = wait(lambda: (s := dj.get(f"/api/playback/state?device_id={DEV_ID}").json()) and
                  (s.get("track") or {}).get("id") == t1 and s, 10)
        check(st, "(e) server sees the tab's state on track 1")

        dialogs: list[int] = []
        on_dialog = lambda dlg: (dialogs.append(1), dlg.dismiss())  # noqa: E731
        page.on("dialog", on_dialog)
        refused = ev("rdNameThis()")
        page.remove_listener("dialog", on_dialog)
        check(refused is False and not dialogs and ev("RD.id") == DEV_ID, "(e) renaming is refused while this tab plays")

        # (f)
        cmd("skip")
        check(wait(lambda: ev("RD.queue[RD.index].id") == t2, 10), "(f) DJ skip moves the tab to track 2")
        cmd("pause")
        check(wait(lambda: ev("RD.audio.paused"), 5), "(f) DJ pause pauses the tab")

        # (g)
        dj.post("/api/playback/devices/phone/activate").raise_for_status()
        act = wait(lambda: [c for c in phone.got("activate") if (c.get("payload") or {}).get("track_ids")], 15)
        check(act and int(act[-1]["payload"]["track_ids"][0]) == t2, f"(g) phone resumes track 2: {act and act[-1]['payload']}")
        check(wait(lambda: ev("!RD.active && RD.running"), 10), "(g) tab handed over and stays on the bus")
        check(strip_hidden(page), "(g) strip hidden again")
        d = dev(DEV_ID)
        check(d and d["connected"] and not d["active"], f"(g) still connected, idle: {d}")

        # (h)
        ctx2 = browser.new_context()
        ctx2.add_init_script(init + " })();")
        p3 = ctx2.new_page()
        p3.goto(f"{base}/web/")
        time.sleep(3)
        r3 = p3.evaluate("[RD.id, RD.named, RD.running]")
        check(r3[0].startswith("web-127.0.0.1-") and r3[1] is False and r3[2] is False, f"(h) unnamed tab as before: {r3}")
        check(not [x for x in devices()["devices"] if x["type"] == "web" and x["connected"] and x["id"] != DEV_ID],
              "(h) unnamed tab did not join the bus")
        ctx2.close()

        # (i)
        page.once("dialog", lambda dlg: dlg.accept(""))
        try:
            ev("rdNameThis()")
        except Exception:
            pass  # the page reloads under the call
        page.wait_for_load_state("load")
        check(wait(lambda: ev("[RD.named, RD.running]") == [False, False], 10), "(i) cleared name = plain tab again")
    finally:
        if phone:
            phone.stopped = True
        if browser:
            browser.close()
        if pw:
            pw.stop()
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()
        if failures:
            print("--- server.log tail ---\n" + (tmp / "server.log").read_text(encoding="utf-8")[-3000:])
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
    note(f"{'PASS' if not failures else 'FAIL'}: {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
