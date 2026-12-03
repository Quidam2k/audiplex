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
