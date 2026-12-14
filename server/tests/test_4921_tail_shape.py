"""#4921: label how a song ends (cliff / stinger / natural) so the DJ phone fades a cliff."""  # #4921

import subprocess
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy.orm import sessionmaker

from audiplex import tail_shape
from audiplex.models import Track

R = tail_shape.RATE  # #4921


def _db(level_db):  # #4921
    return 10 ** (level_db / 20.0)


def _noise(seconds, level_db, seed=0):  # #4921 white noise at an RMS level
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(int(R * seconds))
    return x / np.sqrt(np.mean(x * x)) * _db(level_db)


def test_sustained_loud_cut_off_is_cliff():  # #4921
    assert tail_shape.classify(_noise(3, -12), R) == "cliff"


def test_fade_out_is_natural():  # #4921
    x = _noise(3, -12)
    x[-int(R * 2):] *= np.linspace(1, 0, int(R * 2))
    assert tail_shape.classify(x, R) == "natural"


def test_already_ended_is_natural():  # #4921
    x = _noise(3, -12)
    x[int(R * 2):] = 0
    assert tail_shape.classify(x, R) == "natural"


def test_hit_then_decay_is_stinger_not_cliff():  # #4921
    x = _noise(3, -40)
    hit = int(R * 2.2)
    n = len(x) - hit
    env = _db(-3) * np.exp(np.linspace(0, np.log(_db(-60) / _db(-3)), n))
    x[hit:] = _noise(n / R, 0, seed=1)[:n] * env
    assert tail_shape.classify(x, R) == "stinger"


@pytest.mark.parametrize("x", [np.zeros(R * 3), _noise(0.5, -12), np.array([0.1, np.nan] * R * 2)])
def test_unsure_is_natural(x):  # #4921 bias to natural (Jarvis b)
    assert tail_shape.classify(x, R) == "natural"


def test_quiet_cut_off_is_natural():  # #4921 below the cliff floor
    assert tail_shape.classify(_noise(3, -38), R) == "natural"


def test_read_tail_argv(monkeypatch):  # #4921 served audio: -sseof, or the 3 s before the #5682 cut
    seen = []

    def fake_run(argv, **kw):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=np.zeros(100, np.float32).tobytes())

    monkeypatch.setattr(tail_shape.subprocess, "run", fake_run)
    assert len(tail_shape.read_tail("a.mp3")) == 100
    assert "-sseof" in seen[-1] and "-ss" not in seen[-1]
    tail_shape.read_tail("a.mp3", end_trim=60.0)
    argv = seen[-1]
    assert argv[argv.index("-ss") + 1] == "57.000" and argv[argv.index("-t") + 1] == "3.000"
    assert argv.index("-ss") < argv.index("-i")
    monkeypatch.setattr(tail_shape.subprocess, "run",
                        lambda argv, **kw: SimpleNamespace(returncode=1, stdout=b""))
    with pytest.raises(RuntimeError):
        tail_shape.read_tail("a.mp3")


def test_measure_missing_relabels_on_new_trim(db_engine, sample_track, tmp_path):  # #4921 Karen (1)
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x")
    Session = sessionmaker(bind=db_engine)
    db = Session()
    t = db.get(Track, sample_track.id)
    t.file_path = str(f)
    db.commit()
    db.close()
    calls = []

    def measure(path, end_trim):
        calls.append(end_trim)
        return "cliff"

    assert tail_shape.measure_missing([sample_track.id], Session, measure) == {sample_track.id: "cliff"}
    assert tail_shape.measure_missing([sample_track.id], Session, measure) == {}  # up to date
    db = Session()
    t = db.get(Track, sample_track.id)
    t.end_trim_seconds = 200.0
    db.commit()
    db.close()
    assert tail_shape.measure_missing([sample_track.id], Session, measure) == {sample_track.id: "cliff"}
    assert calls == [None, 200.0]
    db = Session()
    t = db.get(Track, sample_track.id)
    assert (t.tail_kind, t.tail_trim) == ("cliff", 200.0)
    db.close()


def test_schedule_off_when_not_live(monkeypatch):  # #4921
    monkeypatch.setattr(tail_shape, "LIVE", False)
    assert tail_shape.schedule([1, 2], lambda: None) is None


def test_backfill_waits_on_gate_and_selects_stale(tmp_path):  # #4921
    import sqlite3
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import tail_shape_backfill as bf

    con = sqlite3.connect(tmp_path / "t.db")
    con.execute("CREATE TABLE tracks (id INTEGER, title TEXT, file_path TEXT, content_kind TEXT,"
                " end_trim_seconds FLOAT, tail_kind TEXT, tail_trim FLOAT)")
    con.executemany("INSERT INTO tracks VALUES (?,?,?,?,?,?,?)", [
        (1, "new", "a", "music", None, None, None),
        (2, "done", "b", "music", None, "natural", None),
        (3, "retrimmed", "c", "music", 90.0, "cliff", None),
        (4, "book clip", "d", "clip", None, None, None)])
    todo = bf.select_todo(con)
    assert [r[0] for r in todo] == [1, 3]
    gates = iter([False, True, True])
    sleeps = []
    res = bf.run(con, todo, measure=lambda p, t: "cliff", gate=lambda: next(gates),
                 sleep=sleeps.append, emit=lambda s: None)
    assert res["cliff"] == 2 and sleeps == [60.0]
    assert con.execute("SELECT tail_trim FROM tracks WHERE id = 3").fetchone() == (90.0,)
    assert bf.select_todo(con) == []
