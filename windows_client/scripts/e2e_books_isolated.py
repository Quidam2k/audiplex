r"""#8154 + #8158 isolated, headless /web Books check.

C:\Python311\python.exe windows_client/scripts/e2e_books_isolated.py [--port 8187] [--keep]

Uses a throwaway library and SQLite DB, headless Chrome and a fake phone.
"""
from __future__ import annotations

import argparse, json, logging, os, re, shutil, socket, sqlite3
import subprocess, sys, tempfile, threading, time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import Error, sync_playwright

logging.getLogger("httpx").setLevel(logging.WARNING)
REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / "server"
LIVE_PORT, LIVE_DB = 8100, (SERVER / "audiplex.db").resolve()
TITLE, RECAP = "E2E Book", "E2E Recap One"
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

@contextmanager
def stage(label):
    try:
        yield
    except Exception as exc:
        check(False, f"{label} {type(exc).__name__}: {exc}")

def guard(port: int, db: Path) -> None:
    if port == LIVE_PORT or not 1 <= port <= 65535:
        sys.exit(f"refusing live or invalid port {port}")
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
    raise RuntimeError("no token in service token output")

def fixture(tmp, db, port):
    books, misc = tmp / "lib/books", tmp / "lib/misc"
    book = books / "E2E Author/E2E Book/E2E Book.m4b"
    recap = books / "Narrated/WBtW Recaps/Ep1/Ep1.m4b"
    for folder in (book.parent, recap.parent, misc / "E2E Misc"):
        folder.mkdir(parents=True)
    ff = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono"]
    # Chapters come from a Libation-style .cue, the scanner's first choice (ffmpeg's embedded
    # chapters hit a timebase quirk in the fallback path and land at 0.2 s / 0.4 s).
    book.with_suffix(".cue").write_text('FILE "E2E Book.m4b" MP3\n' + "".join(
        f'  TRACK {i + 1:02d} AUDIO\n    TITLE "{name}"\n    INDEX 01 {i * 200 // 60:02d}:{i * 200 % 60:02d}:00\n'
        for i, name in enumerate(("Opening", "Middle", "Ending"))), encoding="utf-8")
    for path, seconds, title in ((book, "600", TITLE), (recap, "60", RECAP)):
        tags = ["-metadata", "artist=E2E Author", "-metadata", "album=E2E Book"] if path == book else []
        subprocess.run([*ff, *tags, "-t", seconds, "-c:a", "aac", "-b:a", "32k", "-metadata",
                        f"title={title}", "-f", "mp4", "-movflags", "+faststart", str(path)], check=True)
    # AAC .m4a, not mp3: silent mp3_mf output has no duration mutagen can read, so every track would start at 0.
    for name in ("01 Part One.m4a", "02 Part Two.m4a"):
        subprocess.run([*ff, "-t", "30", "-c:a", "aac", "-b:a", "32k", "-metadata", "album=E2E Misc",
                        "-movflags", "+faststart", str(misc / "E2E Misc" / name)], check=True)
    speech = tmp / "speech_state.json"
    speech.write_text("{}", encoding="utf-8")
    (tmp / "config.yaml").write_text(json.dumps({
        "library_roots": [{"path": str(books), "category": "audiobook_clean"},
                          {"path": str(misc), "category": "audiobook_misc"}],
        "database_url": f"sqlite:///{db.as_posix()}", "port": port, "scan_on_startup": False,
        "cover_cache_dir": str(tmp / "covers"), "dj_clip_dir": str(tmp / "dj_clips"),
        "jwt_secret": os.urandom(32).hex(),
        "dj_owner_username": "dj-agent"}), encoding="utf-8")  # #8291 /pause-book writes the owner's place: the tab's own user here
    return {**os.environ, "PYTHONPATH": str(SERVER), "DJ_SPEECH_STATE_FILE": str(speech),
            "AUDIPLEX_EXIT_LOG": str(tmp / "exits.jsonl"), "AUDIPLEX_LINK_LOG": str(tmp / "link.jsonl"),
            "AUDIPLEX_DIAG_LOG": str(tmp / "diag.jsonl"), "AUDIPLEX_DJ_POOL_STATE": str(tmp / "pool.json"),
            "AUDIPLEX_CHIME_CACHE_DIR": str(tmp / "chimes")}

class FakePhone(threading.Thread):
    def __init__(self, base, token):
        super().__init__(daemon=True)
        self.base, self.token = base, token
        self.cmds = []
        self.stopped = False

    def run(self):
        with httpx.Client(base_url=self.base, headers={"Authorization": f"Bearer {self.token}"}, timeout=40) as http:
            while not self.stopped:
                try:
                    r = http.get("/api/playback/command/next").raise_for_status()
                    if r.status_code == 200:
                        cmd = r.json()
                        self.cmds.append(cmd)
                        http.post(f"/api/playback/command/{cmd['id']}/ack", json={"status": "ok"}).raise_for_status()
                except httpx.HTTPError:
                    time.sleep(0.5)

    def received(self, since, book_id, ms=None):
        for cmd in self.cmds[since:]:
            p = cmd.get("payload") or {}
            if cmd["type"] == "play_book" and p.get("book_id") == book_id:
                return "position_ms" not in p if ms is None else p.get("position_ms") == ms
        return False

def scan(api):
    api.post("/api/library/scan").raise_for_status()

    def books(query=""):
        return api.get("/api/library/books" + query).raise_for_status().json()

    book = wait(lambda: next(b for b in books("?shelf=books") if b["title"] == TITLE), 60)
    check(book, "scan found E2E Book on Books")
    check(wait(lambda: any(b["title"] == RECAP for b in books("?shelf=pantheon")), 15), "scan found recap on Pantheon")
    misc = wait(lambda: next(b for b in books() if "E2E Misc" in b["title"] or "Part" in b["title"]), 15)
    if not check(misc, "scan found misc book"):
        note(f"GET /api/library/books returned {books()}")
    return book and book["id"], misc

def exercise(page, api, phone, book_id, misc):
    urls = []
    page.on("request", lambda req: urls.append(req.url))
    page.set_default_timeout(7000)
    page.goto(str(api.base_url.join("/web/")))
    page.wait_for_selector("#device option", state="attached")
    ev, loc = page.evaluate, page.locator
    tab = loc('button.tab[data-tab="books"]')
    head, rows = loc(".book-head"), loc("ol.book-chapters li")
    play = head.get_by_role("button", name="Play", exact=True)
    resume = head.get_by_role("button", name="Continue", exact=True)
    pause = loc('#bk-bar button[aria-label="Pause"]')
    progress_url = f"/api/progress/{book_id}"

    def progress():
        return api.get(progress_url).raise_for_status().json()

    def card(title):
        label = loc("span.title", has_text=re.compile("^" + re.escape(title) + "$"))
        return loc("button.book-card", has=label).first  # also appears under Continue listening

    def open_book(title):
        tab.click()
        card(title).click()
        head.locator("h2").wait_for()

    def here():
        page.wait_for_function("Array.from(document.querySelectorAll('#device option')).some(o => o.value === rdHere().id)", timeout=15000)
        page.select_option("#device", ev("rdHere().id"))
        page.wait_for_timeout(1000)

    with stage("(a) shelves"):
        tab.click()
        check(wait(card(TITLE).is_visible, 7) and loc('button.chip[aria-pressed="true"]:text-is("Books")').is_visible(),
              "(a) Books shows E2E Book")
        loc('button.chip:text-is("Pantheon")').click()
        check(loc('h3:text-is("D&D")').is_visible(), "(a) Pantheon shows D&D")
        check(card(RECAP).is_visible(), "(a) Pantheon shows E2E Recap One")
        loc('button.chip:text-is("Books")').click()

    with stage("(b) search"):
        page.fill("#filter", "e2e book")
        page.wait_for_timeout(1500)
        check("Search:" in loc("#crumbs").inner_text() and card(TITLE).is_visible(), "(b) search finds E2E Book")
        page.fill("#filter", "")

    with stage("(c) book page"):
        open_book(TITLE)
        check(head.locator("h2").inner_text() == TITLE, "(c) E2E Book heading")
        check(rows.count() == 3, "(c) three chapters")
        check(play.is_visible(), "(c) new book offers Play")

    with stage("(d) in-tab playback"):
        here()
        play.click()
        start = ev("BK.audio?.currentTime ?? 0")
        check(wait(lambda: loc("#bk-bar").is_visible() and ev(
            "t => BK.audio?.paused === false && BK.audio.currentTime > t + 2", start), 15),
            "(d) player visible and audio advances over two seconds")
    stream = f"/api/stream/{book_id}"
    check(any(stream + "/signed?" in u for u in urls), "(d) signed book stream requested")
    check(not any(urlsplit(u).path.rstrip("/") == stream for u in urls), "(d) no unsigned stream request")

    with stage("(e) Middle"):
        rows.locator('button[aria-label="Play Middle"]').click()
        check(wait(lambda: ev("BK.ready && bkPosition() >= 199 && bkPosition() <= 215"), 10), "(e) Middle at 200 s")

    saved = None
    with stage("(f) pause"):
        pause.click()
        saved = wait(lambda: 199 <= (p := progress()["position_seconds"]) <= 220 and p, 5)
        check(saved, f"(f) pause saved Middle at {saved} s")

    with stage("(g) reload and continue"):
        page.reload()
        page.wait_for_selector("#device option", state="attached")
        open_book(TITLE)
        check(resume.is_visible(), "(g) Continue offered")
        check(head.get_by_role("button", name="Start over", exact=True).is_visible(), "(g) Start over offered")
        check(loc('ol.book-chapters li.current button[aria-label="Play Middle"]').is_visible(), "(g) Middle is current")
        here()
        resume.click()
        check(saved and wait(lambda: ev("s => BK.playing && BK.ready && !BK.audio.paused && "
                                        "Math.abs(bkPosition() - s) <= 5", saved), 15), "(g) resumes at saved position")

    # A PLAYING tab's next save is newer than the other device's write, so latest-wins keeps the tab's
    # place (as on the phone); the paused-tab rule (#8158) is (i). The 409 path fires when the tab's
    # sample is OLDER than the stored row, so set the tab's clock 2 min behind to force it.
    with stage("(h) newer progress"):
        check(ev("BK.playing && !BK.audio.paused"), "(h) tab playing before remote update")
        ev("Date.now = (n => () => n() - 120000)(Date.now)")
        api.put(progress_url, json={"position_seconds": 450, "chapter_index": 2, "is_finished": False,
                                    "client_updated_at": datetime.now(timezone.utc).isoformat()}).raise_for_status()
        check(wait(lambda: ev("BK.playing === false && Math.abs(bkPosition() - 450) <= 5"), 25),
              "(h) a stale tab save gets 409: the tab pauses and adopts 450 s")
        pos = progress()["position_seconds"]
        check(abs(pos - 450) <= 1, f"(h) server retained 450 s (got {pos})")

    with stage("(i) paused progress"):
        if ev("BK.playing"):  # still exercise paused saves if (h) failed
            pause.click()
            page.wait_for_timeout(1000)
        stamp = progress()["updated_at"]
        page.wait_for_timeout(17000)
        check(stamp and progress()["updated_at"] == stamp and ev("!BK.playing"), "(i) paused tab did not save")

    with stage("(j) misc book"):
        if check(misc, "(j) misc book available"):
            open_book(misc["title"])
            here()
            rows.nth(1).locator("button").click()
            check(wait(lambda: ev("BK.audio?.src.includes('/track/1/signed?') && !BK.audio.paused"), 15),
                  "(j) second misc chapter plays signed track 1")
            loc('#bk-bar button[aria-label="Stop book"]').click()

    # #8291 a book playing in the tab is on the playback bus: the DJ sees it, pauses it, moves it.
    def state():
        return api.get("/api/playback/state").raise_for_status().json()

    def command(type_, **payload):
        api.post("/api/playback/command", json={"type": type_, "payload": payload}).raise_for_status()

    with stage("(m) book on the bus"):
        page.reload()  # drop (h)'s 2-minute clock skew, or every save here would 409
        page.wait_for_selector("#device option", state="attached")
        check(ev("Date.now() - performance.timeOrigin - performance.now()") < 5000, "(m) tab clock is true again")
        open_book(TITLE)
        here()
        resume.click()
        check(wait(lambda: ev("BK.playing && BK.ready && !BK.audio.paused"), 15), "(m) book plays here")
        check(wait(lambda: (s := state())["playing"] and (s.get("book") or {}).get("id") == book_id
                   and s.get("track") is None, 10), "(m) bus state shows the book playing, no track")
        r = api.post("/api/playback/pause-book", json={"source": "e2e"}).raise_for_status().json()
        check(r.get("paused") and (r.get("book") or {}).get("id") == book_id, f"(m) /pause-book saw the book ({r})")
        check(wait(lambda: ev("!BK.playing && BK.audio.paused"), 10), "(m) /pause-book paused the tab")
        command("play_book", book_id=book_id, position_ms=100000)
        check(wait(lambda: ev("BK.playing && BK.ready && !BK.audio.paused && Math.abs(bkPosition() - 100) <= 5"), 15),
              "(m) play_book from the bus plays here at 100 s")
        command("seek", position_ms=300000)
        check(wait(lambda: ev("BK.ready && Math.abs(bkPosition() - 300) <= 5"), 10), "(m) bus seek moves the book")
        check(wait(lambda: abs((state().get("position_ms") or 0) - 300000) <= 6000, 12), "(m) bus state follows the seek")
        command("sleep_timer", minutes=0.05, fade_seconds=1)  # #8291 3 s
        check(wait(lambda: ev("!BK.playing && BK.audio.paused && BK.sleep === null"), 10),
              "(m) the DJ's sleep_timer fades and pauses the book here")
        command("resume")
        check(wait(lambda: ev("BK.playing && !BK.audio.paused"), 10), "(m) resume after sleep")
        command("pause")
        check(wait(lambda: ev("!BK.playing && BK.audio.paused"), 10), "(m) bus pause pauses the book")
        command("resume")
        check(wait(lambda: ev("BK.playing && !BK.audio.paused"), 10), "(m) bus resume resumes the book")

    with stage("(k) phone"):
        phone.start()
        device = wait(lambda: next(d["id"] for d in api.get("/api/playback/devices").json()["devices"]
                                   if d.get("type") != "web" and d["connected"]), 10)
        if check(device, "(k) phone connected"):
            ev("loadDevices()")
            page.wait_for_timeout(2000)
            check(ev("BK.playing && !BK.audio.paused"), "(k) book still playing here before the handoff")
            before = ev("bkPosition()")  # #8291
            mark = len(phone.cmds)
            page.select_option("#device", device)
            page.wait_for_timeout(1000)
            # #8291 handoff: the tab pauses, saves its place, and the phone is told to resume the book there
            handed = wait(lambda: next((c["payload"] for c in phone.cmds[mark:] if c["type"] == "activate"
                                        and (c.get("payload") or {}).get("book_id") == book_id), None), 10)
            tab_pos = ev("bkPosition()")
            check(abs(tab_pos - before) <= 4 and abs(tab_pos - 450) > 30,
                  f"(k) the handoff paused where it was playing ({before:.1f} -> {tab_pos:.1f} s), no 409 jump")
            check(handed and abs(handed.get("position_ms", 0) / 1000 - tab_pos) <= 3,
                  f"(k) handoff activate carries the book at the tab's place ({handed}, tab {tab_pos:.1f} s)")
            check(ev("!BK.playing && BK.audio.paused"), "(k) the tab paused on handoff")
            check(wait(lambda: abs(progress()["position_seconds"] - tab_pos) <= 3, 5),
                  "(k) the tab's place was saved to the server before the phone read it (#8158)")
            open_book(TITLE)
            mark = len(phone.cmds)
            resume.click()
            check(wait(lambda: phone.received(mark, book_id), 10), "(k) Continue sends play_book without position_ms")
            mark = len(phone.cmds)
            rows.locator('button[aria-label="Play Ending"]').click()
            check(wait(lambda: phone.received(mark, book_id, 400000), 10), "(k) Ending sends play_book at 400000 ms")

    # #8291 phase B: flags, download, sleep timer (incl. a late tick), re-arm on reload.
    def devices():
        return api.get("/api/playback/devices").raise_for_status().json()

    def favs():
        return {(f["entity_type"], f["entity_key"]) for f in api.get("/api/music/favorites").json()}

    bar_play = loc('#bk-bar button[aria-label="Play"]')
    with stage("(n) flags and download"):
        open_book(TITLE)
        head.get_by_role("button", name="Want to read").click()
        check(wait(lambda: ("to_read", str(book_id)) in favs(), 5), "(n) Want to read is saved")
        head.locator("button.fav").click()
        check(wait(lambda: ("book", str(book_id)) in favs(), 5), "(n) the star is saved")
        with page.expect_download(timeout=15000) as dl:
            head.get_by_role("button", name="Download", exact=True).click()
        check(dl.value.suggested_filename.endswith(".m4b"), f"(n) Download saves the .m4b ({dl.value.suggested_filename})")
        if misc:
            open_book(misc["title"])
            head.get_by_role("button", name="Download", exact=True).click()
            links = loc(".bk-downloads a")
            check(wait(lambda: links.count() == 2, 5) and all("dl=1" in links.nth(i).get_attribute("href") for i in range(2)),
                  "(n) a book in several files lists a link per file")

    with stage("(o) sleep timer"):
        phone_id = next((d["id"] for d in devices()["devices"] if d.get("type") != "web"), None)
        check(devices()["active_device_id"] == phone_id, "(o) the phone holds the bus before the press")
        mark = len(phone.cmds)
        check(ev("BK.book && !BK.playing"), "(o) the book is in the bar, paused")
        bar_play.click()
        tab_id = ev("RD.id")
        check(wait(lambda: devices()["active_device_id"] == tab_id, 10), "(o) a Play press on the bar takes the bus")
        page.wait_for_timeout(3000)
        check(ev("BK.playing && !BK.audio.paused"), "(o) the hand-back did not replace the book")
        check(any(c["type"] == "deactivate" for c in phone.cmds[mark:]), "(o) the phone was told to stop")
        ev("bkSleepStart({seconds: 8})")
        check(wait(lambda: ev("BK.playing && BK.audio.volume < 0.9"), 9), "(o) the book fades in the last seconds")
        check(wait(lambda: ev("!BK.playing && BK.audio.paused && BK.sleep === null"), 6), "(o) then pauses")
        fired = ev("bkPosition()")
        check(ev("BK.audio.volume === 1"), "(o) the volume is back up for next time")
        check(wait(lambda: ev("BK.ready") and abs(progress()["position_seconds"] - fired) <= 1, 10),
              f"(o) the place saved is the rewound one ({fired:.1f} s)")
        check(ev("JSON.parse(localStorage.getItem(BK_REARM_KEY)).id") == book_id, "(o) the bar is armed for a reload")
        bar_play.click()
        check(wait(lambda: ev("BK.playing && !BK.audio.paused"), 10), "(o) one Play press brings it back")
        ev("bkSleepStart({seconds: 2}); clearInterval(BK.sleep.timer)")  # a background tab: no ticks at all
        page.wait_for_timeout(4000)
        check(ev("BK.playing && !BK.audio.paused"), "(o) no tick, no pause (the deadline passed silently)")
        ev("bkSleepTick()")  # the late tick
        check(wait(lambda: ev("!BK.playing && BK.audio.paused"), 3), "(o) a late tick still fades out and pauses")

    with stage("(p) re-arm on reload"):
        ev("loadDevices()")
        page.wait_for_timeout(1000)
        page.select_option("#device", phone_id)  # the phone has the bus; the reload must not take it
        check(wait(lambda: devices()["active_device_id"] == phone_id, 10), "(p) the phone has the bus")
        mark = len(phone.cmds)
        page.reload()
        page.wait_for_selector("#device option", state="attached")
        check(wait(lambda: ev("BK.book?.id") == book_id and loc("#bk-bar").is_visible(), 15),
              "(p) the book is back in the bar after the reload")
        page.wait_for_timeout(3000)
        check(ev("!BK.playing && BK.audio.paused && RD.program !== 'book'"), "(p) paused, and nothing auto-plays")
        check(devices()["active_device_id"] == phone_id and not any(
            c["type"] == "deactivate" for c in phone.cmds[mark:]), "(p) the reload did not take the bus")
        bar_play.click()
        check(wait(lambda: ev("BK.playing && !BK.audio.paused"), 10), "(p) one Play press plays it")
        check(wait(lambda: devices()["active_device_id"] == ev("RD.id"), 10), "(p) and takes the bus")

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8187)
    ap.add_argument("--keep", action="store_true", help="keep the temp folder")
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="audiplex-e2e-books-"))
    note(f"temp dir: {tmp}")
    db, log = tmp / "audiplex.db", tmp / "server.log"
    base = f"http://127.0.0.1:{args.port}"
    phone = None
    try:
        guard(args.port, db)
        env = fixture(tmp, db, args.port)
        with log.open("w", encoding="utf-8") as out, stage("server/browser"):
            server = subprocess.Popen([sys.executable, "-m", "uvicorn", "audiplex.main:app", "--host", "127.0.0.1",
                                       "--port", str(args.port)], cwd=tmp, env=env, stdout=out, stderr=subprocess.STDOUT)
            try:
                if not wait(lambda: httpx.get(f"{base}/docs", timeout=2).status_code == 200, 60) or server.poll() is not None:
                    raise RuntimeError("server did not come up")
                owner = mint(tmp, env, None)
                phone = FakePhone(base, mint(tmp, env, "e2e-phone"))
                # /scan requires admin. Promote the default service account only in this throwaway DB.
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("UPDATE users SET is_admin=1 WHERE username='dj-agent'")
                with httpx.Client(base_url=base, headers={"Authorization": f"Bearer {owner}"}, timeout=30) as api:
                    book_id, misc = scan(api)
                    with sync_playwright() as pw:
                        flags = ["--mute-audio", "--autoplay-policy=no-user-gesture-required"]
                        try:
                            browser = pw.chromium.launch(channel="chrome", headless=True, args=flags)
                        except Error:
                            note("Chrome unavailable, falling back to bundled Chromium. AAC checks may fail.")
                            browser = pw.chromium.launch(headless=True, args=flags)
                        try:
                            ctx = browser.new_context(bypass_csp=True)
                            ctx.add_init_script(f"localStorage.setItem('audiplex.token', {json.dumps(owner)});")
                            exercise(ctx.new_page(), api, phone, book_id, misc)
                        finally:
                            browser.close()
            finally:
                if phone:
                    phone.stopped = True
                server.terminate()
                try:
                    server.wait(10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                if phone and phone.is_alive():
                    phone.join(3)
        data = log.read_text(encoding="utf-8", errors="replace")
        check("/signed?u=" in data and "sig=REDACTED" in data and not re.search(r"sig=[0-9a-f]{64}", data),
              "(l) server.log redacts signed stream signatures")
    except (Exception, SystemExit) as exc:
        check(False, f"{type(exc).__name__}: {exc}")
    finally:
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
    note("FAILURES:\n" + "\n".join(failures) if failures else "ALL PASS")
    return int(bool(failures))

if __name__ == "__main__":
    sys.exit(main())
