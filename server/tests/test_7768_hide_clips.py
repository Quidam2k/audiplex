"""#7768: content_kind='clip' tracks stay out of music browse, search and shuffle
lists, and still play through a playlist."""

from datetime import datetime, timezone

import pytest

from audiplex.models import Album, Artist, Playlist, PlaylistTrack, PlayStat, Track, User
from audiplex.routers.music import get_music_roots

ROOT = "/m"


@pytest.fixture
def lib(client, db_session):
    """A music album, a clip-only album by a clip-only artist, and a mixed album."""
    s = db_session
    band, reader = Artist(name="Zebra Band"), Artist(name="Zebra Reader")
    s.add_all([band, reader])
    s.flush()
    ids = {}

    def album(key, artist, folder, kinds):
        al = Album(title=f"Zebra {key}", artist_id=artist.id, genre="Zed",
                   folder_path=folder, track_count=len(kinds), duration_seconds=0.0)
        s.add(al)
        s.flush()
        tracks = []
        for n, kind in enumerate(kinds, 1):
            t = Track(title=f"Zebra {key} {n}", album_id=al.id, artist_id=artist.id,
                      track_number=n, duration_seconds=60.0, content_kind=kind,
                      file_path=f"{folder}/{n}.mp3")
            s.add(t)
            tracks.append(t)
        s.flush()
        ids[key] = (al.id, [t.id for t in tracks])

    album("songs", band, f"{ROOT}/Songs", ["music", "music"])
    album("passages", reader, f"{ROOT}/Clips/Passages", ["clip", "clip"])
    album("mixed", band, f"{ROOT}/Mixed", ["music", "clip"])

    user = s.query(User).first()
    everything = [i for _, tids in ids.values() for i in tids]
    for tid in everything:
        for event, secs in (("complete", 60.0), ("skip", 1.0), ("skip", 1.0)):
            s.add(PlayStat(user_id=user.id, track_id=tid, event=event,
                           played_seconds=secs, timestamp=datetime.now(timezone.utc)))
    playlist = Playlist(user_id=user.id, name="Passage Deck")
    s.add(playlist)
    s.flush()
    for pos, tid in enumerate(ids["passages"][1]):
        s.add(PlaylistTrack(playlist_id=playlist.id, track_id=tid, position=pos))
    s.commit()

    client.app.dependency_overrides[get_music_roots] = lambda: [ROOT]
    clips = set(ids["passages"][1]) | {ids["mixed"][1][1]}
    return {
        "client": client,
        "clips": clips,
        "songs": set(everything) - clips,
        "clip_album": ids["passages"][0],
        "mixed_album": ids["mixed"][0],
        "reader": reader.id,
        "band": band.id,
        "playlist": playlist.id,
    }


def get(lib, url, **params):
    r = lib["client"].get(f"/api/music{url}", params=params)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("path, params", [
    ("/genres/Zed/tracks", {}),
    ("/folders/tracks", {"path": ROOT}),
    ("/most-played", {}),
])
def test_flat_lists_have_no_clips(lib, path, params):
    assert {t["id"] for t in get(lib, path, **params)} == lib["songs"]


def test_artist_tracks_and_likely_skips_have_no_clips(lib):
    assert {t["id"] for t in get(lib, f"/artists/{lib['band']}/tracks")} == lib["songs"]
    assert get(lib, f"/artists/{lib['reader']}/tracks") == []
    assert {r["track"]["id"] for r in get(lib, "/likely-skips")} == lib["songs"]


def test_browse_lists_drop_clip_only_albums_and_artists(lib):
    assert [a["id"] for a in get(lib, "/artists")] == [lib["band"]]
    assert lib["clip_album"] not in {a["id"] for a in get(lib, "/albums")}
    assert len(get(lib, "/albums")) == 2
    assert get(lib, f"/albums", artist_id=lib["reader"]) == []
    assert get(lib, f"/artists/{lib['reader']}")["albums"] == []
    assert get(lib, "/genres") == [{"name": "Zed", "album_count": 2}]


def test_folders_drop_the_clips_folder(lib):
    listing = get(lib, "/folders", path=ROOT)
    assert [f["name"] for f in listing["folders"]] == ["Mixed", "Songs"]
    assert get(lib, "/folders/match", q="passages") == []
    assert lib["client"].get("/api/music/folders", params={"path": f"{ROOT}/Clips"}).status_code == 404


def test_search_finds_no_clips(lib):
    for q in ("zebra", "zebra pasages"):  # exact pass, then the typo pass
        found = get(lib, "/search", q=q)
        assert not lib["clips"] & {t["id"] for t in found["tracks"]}
        assert lib["clip_album"] not in {a["id"] for a in found["albums"]}
        assert lib["reader"] not in {a["id"] for a in found["artists"]}


def test_clips_still_play_through_the_playlist(lib):
    passages = lib["clips"]
    detail = get(lib, f"/playlists/{lib['playlist']}")
    assert len(detail["tracks"]) == 2
    assert len(get(lib, f"/albums/{lib['clip_album']}")["tracks"]) == 2
    ids = ",".join(str(i) for i in passages)
    assert {t["id"] for t in get(lib, "/tracks", ids=ids)} == passages
    r = lib["client"].post("/api/music/shuffle-order", json={"track_ids": sorted(passages)})
    assert sorted(r.json()["track_ids"]) == sorted(passages)


def test_file_landing_lookup_can_still_see_clips(lib):
    got = get(lib, "/folders/tracks", path=ROOT, include_clips="true")
    assert {t["id"] for t in got} == lib["songs"] | lib["clips"]


def test_a_library_shuffle_never_contains_a_clip(lib):  # #8081 phone check, server side
    pool = set()
    for path, params in (("/genres/Zed/tracks", {}), ("/folders/tracks", {"path": ROOT}), ("/most-played", {})):
        pool |= {t["id"] for t in get(lib, path, **params)}
    pool |= {t["id"] for t in get(lib, "/search", q="zebra")["tracks"]}
    assert pool and not lib["clips"] & pool
    r = lib["client"].post("/api/music/shuffle-order", json={"track_ids": sorted(pool)})
    assert r.status_code == 200 and not lib["clips"] & set(r.json()["track_ids"])
