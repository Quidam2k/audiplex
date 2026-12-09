"""#7096: /web has a browser tab icon, and the page's add labels say a picker opens."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from audiplex.routers import web


@pytest.fixture
def anon():
    app = FastAPI()
    app.include_router(web.router)
    return TestClient(app)


def test_icon_served_as_svg(anon):
    r = anon.get("/web/icon.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in r.text
    assert "<script" not in r.text.lower()  # an svg can carry script; ours must not
    assert r.headers["x-content-type-options"] == "nosniff"


def test_page_links_the_icon(anon):
    assert '<link rel="icon" href="icon.svg"' in anon.get("/web/").text


def test_icon_is_the_phone_icon(anon):
    """#7629: the tab icon is the phone launcher's headphones, in the phone's colours."""
    svg = anon.get("/web/icon.svg").text
    phone = (Path(web.WEB_DIR).parents[2] / "android/app/src/main/res/drawable/ic_launcher_foreground.xml").read_text(encoding="utf-8")
    path = phone.split('android:pathData="')[1].split('"')[0]
    assert path in svg and "#FFB74D" in svg and "#1E1E1E" in svg


def test_manifest_and_png_icons_served(anon):
    """#7629: the page is installable (own window) with the phone icon at 192 and 512."""
    import json
    r = anon.get("/web/manifest.webmanifest")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")
    m = json.loads(r.text)
    assert m["start_url"] == "/web/" and m["display"] == "standalone"
    for icon in m["icons"]:
        ir = anon.get("/web/" + icon["src"])
        assert ir.status_code == 200 and ir.headers["content-type"].startswith(icon["type"])
    for size in (192, 512):
        assert anon.get(f"/web/icon-{size}.png").content[:8] == b"\x89PNG\r\n\x1a\n"
    page = anon.get("/web/").text
    assert '<link rel="manifest" href="manifest.webmanifest">' in page
    assert '<link rel="apple-touch-icon" href="icon-192.png">' in page


def test_desktop_icon_exists_but_is_not_served(anon):
    """#7629: audiplex.ico is for the desktop shortcut only; the allowlist doesn't serve it."""
    assert (Path(web.WEB_DIR) / "audiplex.ico").read_bytes()[:4] == b"\x00\x00\x01\x00"
    assert anon.get("/web/audiplex.ico").status_code == 404


def test_add_labels_and_add_songs_box_present():
    js = (Path(web.WEB_DIR) / "app.js").read_text(encoding="utf-8")
    assert '"Add to a bucket…"' in js and '"Add to a playlist…"' in js
    assert '"Copy to another bucket…"' in js
    assert js.count("addSongsBox(") == 4  # the definition, the bucket view, the playlist view, the side pane


def test_side_by_side_hooks_present():
    """Slice B: the toggle, the pane and the left selection bar exist; the e2e covers behaviour."""
    html = (Path(web.WEB_DIR) / "index.html").read_text(encoding="utf-8")
    js = (Path(web.WEB_DIR) / "app.js").read_text(encoding="utf-8")
    for hook in ('id="side-toggle"', 'id="side-pane"', 'id="sel-left"'):
        assert hook in html
    assert 'matchMedia("(min-width: 1100px)")' in js
    # Ctrl/Shift-click is caught in the capture phase, before any row button can play
    assert "e.stopPropagation();  // Jarvis (1)" in js
