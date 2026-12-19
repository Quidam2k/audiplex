"""#8154 signed stream URLs for /web's <audio>: one book, one user, expiring, revocable; Bearer routes unchanged; sig= redacted from the access log."""
import hashlib
import logging
import time
from urllib.parse import parse_qsl, urlsplit

from audiplex.models import Book, Chapter, User
from audiplex.routers import streaming

DATA = b"0123456789" * 100


def _book(db, tmp_path, data=DATA, **kwargs):
    digest = hashlib.sha256(data).hexdigest()
    path = tmp_path / f"{digest}.m4b"
    path.write_bytes(data)
    book = Book(
        title=path.stem,
        file_path=str(path),
        file_size=len(data),
        file_hash=digest,
        **kwargs,
    )
    db.add(book)
    db.commit()
    return book.id


def _mint(client, book_id):
    response = client.post(f"/api/stream/{book_id}/url")
    assert response.status_code == 200, response.text
    return response.json()


def test_mint_and_stream(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path)
    result = _mint(client, book_id)
    url = result["url"]
    assert url.startswith(f"/api/stream/{book_id}/signed?")
    assert result["track_urls"] == []
    assert abs(result["expires_at"] - time.time() - streaming.STREAM_URL_TTL) <= 60

    response = client.get(url)
    assert response.status_code == 200
    assert response.content == DATA

    response = client.get(url, headers={"Range": "bytes=0-9"})
    assert response.status_code == 206
    assert response.content == DATA[:10]


def test_bearer_stream(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path)
    url = f"/api/stream/{book_id}"
    response = client.get(url)
    assert response.status_code == 200
    assert response.content == DATA

    response = client.get(url, headers={"Range": "bytes=0-9"})
    assert response.status_code == 206
    assert response.content == DATA[:10]


def test_signed_url_bound_to_book(client, db_session, tmp_path):
    book_a = _book(db_session, tmp_path)
    book_b = _book(db_session, tmp_path, data=b"another book")
    query = urlsplit(_mint(client, book_a)["url"]).query
    assert client.get(f"/api/stream/{book_b}/signed?{query}").status_code == 401


def test_tampered_and_missing_signature(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path)
    url = urlsplit(_mint(client, book_id)["url"])
    params = dict(parse_qsl(url.query))
    sig = params["sig"]
    params["sig"] = sig[:-1] + ("0" if sig[-1] != "0" else "1")
    assert client.get(url.path, params=params).status_code == 401

    del params["sig"]
    assert client.get(url.path, params=params).status_code == 422


def test_expired_signed_url(client, db_session, tmp_path, monkeypatch):
    book_id = _book(db_session, tmp_path)
    result = _mint(client, book_id)
    monkeypatch.setattr(streaming.time, "time", lambda: result["expires_at"] + 1)
    assert client.get(result["url"]).status_code == 401


def test_revoked_signed_url(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path)
    url = _mint(client, book_id)["url"]
    user = db_session.query(User).one()
    user.token_epoch = 1
    db_session.commit()
    assert client.get(url).status_code == 401


def test_scrape_url_owner_only(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path, shelf="scrape")
    user = db_session.query(User).one()
    user.is_admin = False
    db_session.commit()
    assert client.post(f"/api/stream/{book_id}/url").status_code == 404

    user.is_admin = True
    db_session.commit()
    assert client.post(f"/api/stream/{book_id}/url").status_code == 200


def test_misc_signed_track_urls(client, db_session, tmp_path):
    book_id = _book(db_session, tmp_path, category="audiobook_misc")
    tracks = [b"first track" * 100, b"second track" * 100]
    for index in (1, 0):
        path = tmp_path / f"track-{index}.mp3"
        path.write_bytes(tracks[index])
        db_session.add(
            Chapter(
                book_id=book_id,
                index=index,
                title=f"Track {index}",
                start_seconds=index * 60,
                end_seconds=(index + 1) * 60,
                file_path=str(path),
            )
        )
    db_session.commit()

    result = _mint(client, book_id)
    assert result["url"] is None
    urls = result["track_urls"]
    assert len(urls) == 2
    for index, url in enumerate(urls):
        assert url.startswith(f"/api/stream/{book_id}/track/{index}/signed?")

    response = client.get(urls[1])
    assert response.status_code == 200
    assert response.content == tracks[1]


def test_access_log_redacts_signature():
    from audiplex.main import _RedactSig

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5", "GET", "/api/stream/3/signed?u=1&exp=9&sig=abcdef0123", "1.1", 200),
        None,
    )
    _RedactSig().filter(record)
    message = record.getMessage()
    assert "abcdef0123" not in message
    assert "sig=REDACTED" in message
    assert "u=1&exp=9" in message
