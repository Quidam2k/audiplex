import pytest  # #7408

from audiplex import start_claim  # #7408

KAREN = "admin/karen:dj_pool_set"  # #7408
JARVIS = "admin/jarvis:play_now"  # #7408


def setup_function(_fn):  # #7408
    start_claim.reset()  # #7408


def test_persona_of():  # #7408
    assert start_claim.persona_of("admin") is None  # #7408
    assert start_claim.persona_of("admin/karen:dj_pool_set") == "karen"  # #7408
    assert start_claim.persona_of("admin/Karen:x") == "karen"  # #7408
    assert start_claim.persona_of("admin/") is None  # #7408
    assert start_claim.persona_of(None) is None  # #7408


def test_second_persona_refused():  # #7408
    assert start_claim.claim("music", "PT set", KAREN, 0)["ok"]  # #7408
    res = start_claim.claim("music", "other", JARVIS, 11)  # #7408
    assert res["ok"] is False  # #7408
    assert res["holder"] == "karen"  # #7408
    assert res["detail"].startswith("Already started by karen (dj_pool_set: PT set) 11 s ago")  # #7408


def test_other_kind_refused():  # #7408
    start_claim.claim("music", "PT set", KAREN, 0)  # #7408
    assert start_claim.claim("book", "Dune", JARVIS, 5)["ok"] is False  # #7408


def test_same_persona_passes():  # #7408
    start_claim.claim("music", "PT set", KAREN, 0)  # #7408
    assert start_claim.claim("music", "more", KAREN, 10)["ok"] is True  # #7408


def test_window_ends():  # #7408
    start_claim.claim("music", "PT set", KAREN, 0)  # #7408
    assert start_claim.claim("music", "x", JARVIS, 61)["ok"] is True  # #7408


def test_todd_never_claims_or_gated():  # #7408
    assert start_claim.claim("music", "x", "admin", 0) == {"ok": True, "gated": False}  # #7408
    assert start_claim.claim("music", "y", JARVIS, 1)["ok"] is True  # #7408
    res = start_claim.claim("music", "z", "admin", 2)  # #7408
    assert res["ok"] is True  # #7408
    assert res["gated"] is False  # #7408


def test_override_with_quote():  # #7408
    start_claim.claim("music", "PT set", KAREN, 0)  # #7408
    reason = 'Todd msg 72790: "play the Kothbiro instead"'  # #7408
    res = start_claim.claim("music", "Kothbiro", JARVIS, 5, replace_reason=reason)  # #7408
    assert res["ok"] is True  # #7408
    assert res["overrode"] == "karen"  # #7408
    assert start_claim.claim("music", "PT set", KAREN, 6)["ok"] is False  # #7408


def test_bad_override_refused():  # #7408
    start_claim.claim("music", "PT set", KAREN, 0)  # #7408
    res = start_claim.claim("music", "x", JARVIS, 5, replace_reason="I think it is better")  # #7408
    assert res["ok"] is False  # #7408
    assert "msg id" in res["detail"]  # #7408


def test_release():  # #7408
    cid = start_claim.claim("music", "PT set", KAREN, 0)["claim_id"]  # #7408
    assert start_claim.release(cid, JARVIS) is False  # #7408
    assert start_claim.release(cid, KAREN) is True  # #7408
    assert start_claim.claim("music", "x", JARVIS, 1)["ok"] is True  # #7408


def test_bad_kind():  # #7408
    with pytest.raises(ValueError):  # #7408
        start_claim.claim("video", "x", KAREN, 0)  # #7408


def test_endpoint_refuses_second_persona_and_frees_on_release(client):  # #7408
    start_claim.reset()  # #7408
    r = client.post("/api/playback/start-claim", json={"kind": "music", "what": "PT set", "source": "karen:dj_pool_set"})  # #7408
    assert r.status_code == 200 and r.json()["gated"] is True  # #7408
    cid = r.json()["claim_id"]  # #7408
    r2 = client.post("/api/playback/start-claim", json={"kind": "music", "source": "jarvis:dj_play_now"})  # #7408
    assert r2.status_code == 409 and r2.json()["detail"].startswith("Already started by karen (dj_pool_set: PT set)")  # #7408
    assert client.post("/api/playback/start-claim", json={"kind": "music"}).json()["gated"] is False  # #7408 the app never gated
    assert client.delete(f"/api/playback/start-claim/{cid}", params={"source": "karen:dj_pool_set"}).json() == {"released": True}  # #7408
    assert client.post("/api/playback/start-claim", json={"kind": "book", "source": "jarvis:dj_play_book"}).status_code == 200  # #7408
    assert client.post("/api/playback/start-claim", json={"kind": "video", "source": "jarvis:x"}).status_code == 422  # #7408
