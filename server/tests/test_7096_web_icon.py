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
    assert js.count("addSongsBox(") == 3  # the definition, the bucket view, the playlist view
