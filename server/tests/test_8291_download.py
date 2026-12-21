"""#8291 /web's Download link: dl=1 on a signed stream adds Content-Disposition: attachment and nothing else.
The signature and expiry checks still apply, so an unsigned, tampered or expired dl=1 link is refused."""
from urllib.parse import parse_qsl, urlsplit

from audiplex.models import Chapter
from audiplex.routers import streaming

from tests.test_8154_signed_stream import DATA, _book, _mint


def test_download_flag_saves_the_book(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path)
    url = _mint(client, book_id)["url"]
    played = client.get(url)
    assert played.status_code == 200
    assert "content-disposition" not in played.headers
    saved = client.get(url + "&dl=1")
    assert saved.status_code == 200
    assert saved.content == DATA
    disposition = saved.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert ".m4b" in disposition


def test_download_flag_keeps_range(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path)
    url = _mint(client, book_id)["url"]
    response = client.get(url + "&dl=1", headers={"Range": "bytes=0-9"})
    assert response.status_code == 206
    assert response.content == DATA[:10]
    assert response.headers["content-disposition"].startswith("attachment;")


def test_download_needs_a_good_signature(client, db_session, tmp_path, monkeypatch):
    book_id = _book(db_session, tmp_path)
    result = _mint(client, book_id)
    url = urlsplit(result["url"])
    params = dict(parse_qsl(url.query), dl="1")

    unsigned = {k: v for k, v in params.items() if k != "sig"}
    assert client.get(url.path, params=unsigned).status_code == 422

    tampered = dict(params, sig=params["sig"][:-1] + ("0" if params["sig"][-1] != "0" else "1"))
    assert client.get(url.path, params=tampered).status_code == 401

    monkeypatch.setattr(streaming.time, "time", lambda: result["expires_at"] + 1)
    assert client.get(url.path, params=params).status_code == 401


def test_download_track_of_misc_book(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path, category="audiobook_misc")
    path = tmp_path / "01 Fünf Track.mp3"
    path.write_bytes(b"track bytes" * 50)
    db_session.add(Chapter(book_id=book_id, index=0, title="Track 0", start_seconds=0,
                           end_seconds=60, file_path=str(path)))
    db_session.commit()
    url = _mint(client, book_id)["track_urls"][0]
    response = client.get(url + "&dl=1")
    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert "filename*=UTF-8''01%20F%C3%BCnf%20Track.mp3" in disposition


def test_download_name_is_header_safe():
    from starlette.responses import Response

    response = streaming._as_download(Response(b"x"), '/lib/bad\r\nX-Evil: 1 "q".m4b', True)
    value = response.headers["content-disposition"]
    assert "\r" not in value and "\n" not in value
    assert 'filename="bad__X-Evil: 1 _q_.m4b"' in value
    assert "filename*=UTF-8''bad%0D%0AX-Evil%3A%201%20%22q%22.m4b" in value
