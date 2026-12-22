"""#8246: the PT set was renamed to the morning set; its old and spoken names still find it."""

import json

from sqlalchemy import text

from audiplex.database import _migrate_create_dj_mix_specs
from audiplex import ride_fallback
from audiplex.routers import playback


def _spec(db, name):
    db.execute(text("INSERT INTO dj_mix_specs (name, sources_json) VALUES (:n, :s)"),
               {"n": name, "s": json.dumps([{"kind": "bucket", "query": "pt slow", "label": "pt slow"}])})
    db.commit()


def test_old_and_spoken_names_find_the_morning_set(db_session):
    _migrate_create_dj_mix_specs(db_session.get_bind())
    _spec(db_session, "todd-morning-mix")
    for name in ("todd-morning-mix", "todd-pt-mix", "PT set list", "pt-set-list", "Morning Set List"):
        row = playback._spec_row(db_session, name)
        assert row is not None and row[1] == "todd-morning-mix", name


def test_exact_name_still_wins_and_unknown_misses(db_session):
    _migrate_create_dj_mix_specs(db_session.get_bind())
    _spec(db_session, "todd-morning-mix")
    _spec(db_session, "todd-pt-mix")  # a real row under the old name is never shadowed by the alias
    assert playback._spec_row(db_session, "todd-pt-mix")[1] == "todd-pt-mix"
    assert playback._spec_row(db_session, "no-such-set") is None


def test_ride_fallback_lanes_answer_to_the_old_name(db_session):
    _migrate_create_dj_mix_specs(db_session.get_bind())
    _spec(db_session, "todd-morning-mix")
    seen = []
    def fake_ids(db, src, roots):
        seen.append(src["label"])
        return [1, 2]
    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(ride_fallback, "_source_ids", fake_ids)
    try:
        lanes, skipped = ride_fallback.ride_lanes(db_session, "todd-pt-mix", music_roots=[])
    finally:
        mp.undo()
    assert seen == ["pt slow"] and lanes == {"pt slow": [1, 2]} and skipped == []


def test_alias_never_shadows_a_real_row_in_another_case(db_session):  # Codex review
    _migrate_create_dj_mix_specs(db_session.get_bind())
    _spec(db_session, "todd-morning-mix")
    _spec(db_session, "PT set list")
    assert playback._spec_row(db_session, "pt set list") is None
    assert playback._spec_row(db_session, "PT set list")[1] == "PT set list"


def test_the_new_name_finds_the_row_still_stored_under_the_old_one(db_session):  # #8430
    # 2026-12-21: Jarvis asked for todd-morning-mix; the live row is still named todd-pt-mix.
    _migrate_create_dj_mix_specs(db_session.get_bind())
    _spec(db_session, "todd-pt-mix")
    for name in ("todd-morning-mix", "todd-pt-mix", "PT set list", "pt setlist", "Morning Set"):
        row = playback._spec_row(db_session, name)
        assert row is not None and row[1] == "todd-pt-mix", name
    assert playback._spec_row(db_session, "todd-ride-mix") is None
