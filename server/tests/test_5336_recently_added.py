"""#5336: GET /api/music/recently-added lists the newest tracks first, without clips."""

from datetime import datetime, timedelta, timezone

from audiplex.models import Album, Artist, Track


def test_recently_added_newest_first_no_clips(client, db_session):
    s = db_session
    artist = Artist(name="Newness Band")
    s.add(artist)
    s.flush()
    album = Album(title="Newness", artist_id=artist.id, folder_path="/m/Newness",
                  track_count=4, duration_seconds=0.0)
    s.add(album)
    s.flush()
    now = datetime.now(timezone.utc)
    rows = [("old", now - timedelta(days=90), "music"),
            ("newest", now, "music"),
            ("clip", now + timedelta(days=1), "clip"),
            ("middle", now - timedelta(days=1), "music"),
            ("tie", now - timedelta(days=90), "music")]  # same moment as "old", later id
    for n, (title, added, kind) in enumerate(rows, 1):
        s.add(Track(title=title, album_id=album.id, artist_id=artist.id, track_number=n,
                    duration_seconds=60.0, content_kind=kind, added_at=added,
                    file_path=f"/m/Newness/{n}.mp3"))
    s.commit()

    r = client.get("/api/music/recently-added")
    assert r.status_code == 200, r.text
    assert [t["title"] for t in r.json()] == ["newest", "middle", "tie", "old"]

    r = client.get("/api/music/recently-added", params={"limit": 2})
    assert [t["title"] for t in r.json()] == ["newest", "middle"]
