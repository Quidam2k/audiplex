"""#5656: the /web playlist page shows its total length, as the bucket page does."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from audiplex.routers import web

JS = (Path(web.WEB_DIR) / "app.js").read_text(encoding="utf-8")


def _body(name: str) -> str:
    start = JS.index(f"async function {name}(")
    return JS[start:JS.index("\n}\n", start)]


def test_playlist_page_shows_total_length():
    assert "trackTotals(p.tracks)" in _body("showPlaylist")


def test_bucket_page_keeps_its_total_line():
    assert "trackTotals(tracks)" in _body("showBucket")


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_track_totals_text():
    fmt = re.search(r"function fmtDuration\(seconds\) \{.*?\n\}", JS, re.S).group(0)
    tot = re.search(r"function trackTotals\(tracks\) \{.*?\n\}", JS, re.S).group(0)
    script = (fmt + "\n" + tot + "\nconsole.log(trackTotals([{duration_seconds: 3600},"
              " {duration_seconds: 125.4}, {}]));")
    out = subprocess.run(["node", "-e", script], capture_output=True, encoding="utf-8", timeout=30)
    assert out.stdout.strip() == "3 tracks · 1:02:05"
