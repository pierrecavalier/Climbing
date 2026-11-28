"""Tests of the hand-made exclusion list."""

import pytest

from climbing.database import db, exclude

GYM = {"slug": "arkose/test", "name": "Arkose Test", "routeTypes": []}
T = "2026-11-28T00:00:00+00:00"


def database():
    conn = db.connect(":memory:")
    db.upsert_gym(conn, GYM, T)
    for i in ["a", "b"]:
        doc = {
            "gym": "arkose/test",
            "label": 6,
            "grade": "3",
            "tempGrade": False,
            "picture": {"id": f"p_{i}", "format": "jpg", "width": 1000, "ratio": 0.75},
        }
        db.upsert_boulder(conn, i, doc, GYM, T)
    return conn


def in_training_set(conn):
    return {r[0] for r in conn.execute("SELECT id FROM training_set")}


def test_excluded_boulders_leave_the_training_set_and_can_come_back():
    conn = database()
    assert in_training_set(conn) == {"a", "b"}
    exclude.exclude(conn, ["a"], "marked with tape")
    assert in_training_set(conn) == {"b"}
    assert [r["reason"] for r in exclude.excluded(conn)] == ["marked with tape"]
    assert exclude.include(conn, ["a"]) == 1
    assert in_training_set(conn) == {"a", "b"}


def test_unknown_boulders_exclude_nothing():
    conn = database()
    with pytest.raises(KeyError, match="zzz"):
        exclude.exclude(conn, ["a", "zzz"], "typo")
    assert exclude.excluded(conn) == []


def test_command_line_takes_links(tmp_path, capsys):
    path = tmp_path / "c.db"
    conn = database()
    conn.commit()
    copy = db.connect(path)
    conn.backup(copy)
    copy.close()
    exclude.main(
        ["https://plus.arkose.com/test?b=a", "--reason", "tape", "--db", str(path)]
    )
    assert "1 boulders excluded" in capsys.readouterr().out
    exclude.main(["--db", str(path)])
    assert "a  arkose/test sector" in capsys.readouterr().out


def test_version_5_database_gets_the_exclusion_table(tmp_path):
    conn = db.connect(tmp_path / "v5.db")
    conn.execute("DROP VIEW training_set")  # it uses excluded_boulders
    conn.execute("DROP TABLE excluded_boulders")
    conn.execute("PRAGMA user_version = 5")
    assert db.migrate(conn) == [6]
    conn.close()
    conn = db.connect(tmp_path / "v5.db")  # views rebuilt
    assert conn.execute("SELECT COUNT(*) FROM training_set").fetchone() == (0,)
