"""Offline tests of the weekly update: two simulated weeks, no network."""

import json

from climbing.database import db
from climbing.database.update import apply_update

GYM = {
    "slug": "arkose/test",
    "name": "Arkose Test",
    "labels": {"6": "rouge", "7": "noir"},
    "holdsColors": {"6": "rouges"},
    "zones": {"1": {"name": "1"}, "2": {"name": "2"}},
    "zoneProfiles": {"1": [4], "2": [2, 13]},
    "routeTypes": [],
}


def boulder(**over):
    doc = {
        "gym": "arkose/test",
        "zone": 1,
        "boulderNum": 5,
        "label": 6,
        "grade": "3",
        "initialLabel": 6,
        "initialGrade": "3",
        "tempGrade": True,
        "holdsColor": 6,
        "sentsCount": 10,
        "createdAt": {"$date": 1764000000000},
        "picture": {"id": "pic"},
    }
    doc.update(over)
    return doc


def no_fetch(ids):
    raise AssertionError(f"unexpected fetch of {ids}")


WEEK1 = "2026-11-23T08:00:00+00:00"
WEEK2 = "2026-11-30T08:00:00+00:00"


def first_week(conn):
    return apply_update(
        conn,
        [GYM],
        {"arkose/test": {"a": boulder(), "b": boulder(zone=2)}},
        no_fetch,
        WEEK1,
    )


def test_first_run_adds_everything_and_watches_odd_walls():
    conn = db.connect(":memory:")
    report = first_week(conn)
    assert [a["id"] for a in report.added] == ["a", "b"]
    # Sector 2 carries code 13, still a hypothesis: listed in the watch list.
    assert any("`b`" in w and "13" in w for w in report.watch)
    assert not report.closed and not report.anomalies


def test_progress_grade_revision_and_anomaly():
    conn = db.connect(":memory:")
    first_week(conn)
    report = apply_update(
        conn,
        [GYM],
        {
            "arkose/test": {
                "a": boulder(
                    sentsCount=25, grade="4", tempGrade=False
                ),  # sends + regrade
                "b": boulder(zone=1),  # moved from sector 2 to 1: should never happen
            }
        },
        no_fetch,
        WEEK2,
    )
    assert report.progressed == 1 and report.new_sends == 15
    assert report.confirmed == 1
    assert report.grade_changes == [
        {
            "id": "a",
            "gym_name": "Arkose Test",
            "zone": 1,
            "before": "rouge 3/5",
            "after": "rouge 4/5",
            "suggested": None,
        }
    ]
    assert [(a["id"], a["fields"]) for a in report.anomalies] == [
        ("b", {"zone": (2, 1)})
    ]
    # The anomaly is reported but the database still takes the new value.
    assert conn.execute("SELECT zone FROM boulders WHERE id='b'").fetchone() == (1,)


def test_confirmation_without_change_is_counted_not_listed():
    conn = db.connect(":memory:")
    first_week(conn)
    report = apply_update(
        conn,
        [GYM],
        {"arkose/test": {"a": boulder(tempGrade=False), "b": boulder(zone=2)}},
        no_fetch,
        WEEK2,
    )
    assert report.confirmed == 1
    assert report.grade_changes == []
    assert "| provisional grades confirmed | 1 |" in report.to_markdown()


def test_several_moved_fields_make_one_entry():
    conn = db.connect(":memory:")
    first_week(conn)
    report = apply_update(
        conn,
        [GYM],
        {"arkose/test": {"a": boulder(), "b": boulder(zone=1, boulderNum=9)}},
        no_fetch,
        WEEK2,
    )
    assert len(report.anomalies) == 1
    assert report.anomalies[0]["fields"] == {"zone": (2, 1), "number": (5, 9)}
    assert "zone 2 → 1, number 5 → 9" in report.to_markdown()


def test_unlisted_boulder_is_closed_then_frozen():
    conn = db.connect(":memory:")
    first_week(conn)
    final = boulder(isClosed=True, sentsCount=40, closedAt={"$date": 1764604800000})
    fetched = []

    def fetch(ids):
        fetched.extend(ids)
        return {"a": final}

    report = apply_update(
        conn, [GYM], {"arkose/test": {"b": boulder(zone=2)}}, fetch, WEEK2
    )
    assert fetched == ["a"]
    assert [c["id"] for c in report.closed] == ["a"]
    assert report.closed[0]["sends"] == 40 and report.closed[0]["days"] == "7"
    row = conn.execute(
        "SELECT is_closed, sents_count FROM boulders WHERE id='a'"
    ).fetchone()
    assert row == (1, 40)

    # Week 3: even if "a" shows up again with other values, it stays frozen.
    later = "2026-12-07T08:00:00+00:00"
    report = apply_update(
        conn,
        [GYM],
        {"arkose/test": {"a": boulder(sentsCount=999), "b": boulder(zone=2)}},
        no_fetch,
        later,
    )
    assert conn.execute("SELECT sents_count FROM boulders WHERE id='a'").fetchone() == (
        40,
    )
    assert not report.added and not report.closed


def test_unlisted_but_not_found_or_still_open():
    conn = db.connect(":memory:")
    first_week(conn)
    report = apply_update(
        conn,
        [GYM],
        {"arkose/test": {}},
        lambda ids: {"b": boulder(zone=2)},  # "a" unknown, "b" still open
        WEEK2,
    )
    reasons = {u["id"]: u["reason"] for u in report.unlisted}
    assert "not found" in reasons["a"] and "still open" in reasons["b"]
    assert conn.execute(
        "SELECT COUNT(*) FROM boulders WHERE is_closed=1"
    ).fetchone() == (0,)


def test_network_failure_on_unlisted_keeps_them_open():
    conn = db.connect(":memory:")
    first_week(conn)

    def broken(ids):
        raise OSError("no network")

    report = apply_update(conn, [GYM], {"arkose/test": {}}, broken, WEEK2)
    assert report.errors and not report.unlisted and not report.closed


def test_gym_not_fetched_is_left_alone():
    conn = db.connect(":memory:")
    first_week(conn)
    report = apply_update(conn, [GYM], {}, no_fetch, WEEK2)  # gym failed to load
    assert not report.closed and not report.unlisted


def test_girly_is_watched_and_report_renders():
    conn = db.connect(":memory:")
    report = apply_update(
        conn, [GYM], {"arkose/test": {"a": boulder(girly=True)}}, no_fetch, WEEK1
    )
    assert any("girly" in w for w in report.watch)
    md = report.to_markdown()
    assert md.startswith("# Climbing database update, 2026-11-23 08:00 UTC")
    assert "## Added (1)" in md and "## Closed (0)" in md
    json.dumps(report.__dict__)  # plain data only


def test_backup_rotation_keeps_one_per_week(tmp_path):
    from climbing.database.update import backup, backups_to_delete

    # Mondays of 10 weeks, plus extra manual runs in the last week.
    weekly = [
        f"climbing-2026-{d}_0800.db"
        for d in (
            "09-21",
            "09-28",
            "10-05",
            "10-12",
            "10-19",
            "10-26",
            "11-02",
            "11-09",
            "11-16",
            "11-23",
        )
    ]
    manual = ["climbing-2026-11-24_1000.db", "climbing-2026-11-25_1000.db"]
    names = weekly + manual + ["climbing.backup-2026-11-27.db", "notes.txt"]
    deleted = backups_to_delete(names, recent=2, weeks=8)
    # The two oldest weeks go; manual runs don't push weeks out.
    assert deleted == weekly[:2]

    folder = tmp_path / "backups"
    folder.mkdir()
    for name in names:
        (folder / name).write_bytes(b"")
    src = tmp_path / "c.db"
    db.connect(src).close()
    made = backup(src, folder)
    assert made is not None and made.exists()
    left = {p.name for p in folder.iterdir()}
    assert made.name in left and "climbing.backup-2026-11-27.db" in left
    assert not set(weekly[:2]) & left


def test_auto_grading_suggestion_is_stored_and_reported():
    conn = db.connect(":memory:")
    first_week(conn)
    report = apply_update(
        conn,
        [GYM],
        {
            "arkose/test": {
                "a": boulder(grade="4", tempGrade=False, autoGrade="4"),
                "b": boulder(zone=2),
            }
        },
        no_fetch,
        WEEK2,
    )
    assert report.auto_suggestions == 1
    assert report.grade_changes[0]["suggested"] == "4"
    assert "(auto-grading suggested 4/5)" in report.to_markdown()
    assert conn.execute(
        "SELECT auto_sub_grade FROM boulders WHERE id='a'"
    ).fetchone() == ("4",)
    assert conn.execute(
        "SELECT fetched_at, auto_sub_grade FROM snapshots WHERE boulder_id='a' ORDER BY 1"
    ).fetchall() == [(WEEK1, None), (WEEK2, "4")]


def test_gym_configuration_changes_are_reported():
    conn = db.connect(":memory:")
    report = first_week(conn)
    assert report.gym_changes == [{"gym_name": "Arkose Test", "changes": None}]
    changed = {
        **GYM,
        "bouldersCounts": {"0": 99},  # volatile: ignored
        "zoneProfiles": {"1": [4], "2": [2, 13, 16], "3": [1]},
        "zones": {"1": {"name": "1"}},
        "labels": {"6": "rouge", "7": "noir", "8": "violet"},
    }
    report = apply_update(
        conn,
        [changed],
        {"arkose/test": {"a": boulder(), "b": boulder(zone=2)}},
        no_fetch,
        WEEK2,
    )
    assert report.gym_changes[0]["changes"] == [
        'labels: key 8 added "violet"',
        "zoneProfiles: sector 2 [2, 13] → [2, 13, 16]",
        "zoneProfiles: sector 3 added [1]",
        'zones: sector 2 removed (was {"name": "2"})',
    ]
    md = report.to_markdown()
    assert "## Gym configuration changes (1)" in md
    assert "- Arkose Test:\n  - labels: key 8 added" in md
    # The removed sector is kept: boulders may still refer to it.
    assert conn.execute("SELECT COUNT(*) FROM zones").fetchone() == (3,)
    # Nothing changed the week after: nothing reported.
    report = apply_update(
        conn,
        [changed],
        {"arkose/test": {"a": boulder(), "b": boulder(zone=2)}},
        no_fetch,
        "2026-12-07T08:00:00+00:00",
    )
    assert report.gym_changes == []


def test_route_types_are_compared_by_code():
    old = {"routeTypes": [[2, ["Haut du corps"]], [3, ["Jambes"]]]}
    new = {"routeTypes": [[3, ["Jambes"]], [2, ["Bras"]]]}
    assert db.gym_changes(old, new) == [
        'routeTypes: code 2 ["Haut du corps"] → ["Bras"]'
    ]
    assert db.gym_changes(old, {"routeTypes": old["routeTypes"][::-1]}) == []


def test_attention_lists_what_needs_a_look():
    from climbing.database.update import Report, attention

    report = Report(started_at=WEEK1)
    assert attention(report) == []  # a normal week: no notification
    report.added = [{}] * 30
    report.closed = [{}] * 5
    assert attention(report) == []
    report.errors = ["boom", "bang"]
    report.watch = ["girly"]
    assert attention(report) == ["2 errors", "1 watch-list item"]


def test_notify_builds_a_clickable_toast(monkeypatch, tmp_path):
    import subprocess
    import sys

    from climbing.database import update

    calls = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(kw["env"]))
    report = tmp_path / "r & d.md"
    assert update.notify("Errors <2>", "text", report)
    xml = calls[0]["CLIMBING_TOAST_XML"]
    assert "<text>Errors &lt;2&gt;</text>" in xml
    assert 'launch="file:///' in xml and "r%20%26%20d.md" in xml


def test_notify_never_raises(monkeypatch):
    import subprocess
    import sys

    from climbing.database import update

    def broken(*a, **kw):
        raise subprocess.TimeoutExpired("powershell", 30)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", broken)
    assert update.notify("t", "x") is False
    monkeypatch.setattr(sys, "platform", "linux")
    assert update.notify("t", "x") is False


def test_failed_gyms_are_retried_after_the_others():
    from climbing.database.update import fetch_all_open

    gyms = [{"slug": s, "name": s.upper()} for s in ("a", "b", "c")]
    calls, pauses = [], []
    failures = {"b": 1, "c": 5}  # b fails once, c always

    def fetch(gym):
        calls.append(gym["slug"])
        if failures.get(gym["slug"], 0) > 0:
            failures[gym["slug"]] -= 1
            raise OSError("connection reset")
        return {f"{gym['slug']}1": {}}

    open_by_gym, errors, retried = fetch_all_open(
        gyms,
        fetch,
        delay=3,
        retries=2,
        pause=60,
        log=lambda m: None,
        sleep=pauses.append,
    )
    assert calls == ["a", "b", "c", "b", "c", "c"]  # retries come after the others
    assert set(open_by_gym) == {"a", "b"}
    assert retried == ["B"]
    assert errors == ["c: connection reset (3 attempts)"]
    assert pauses.count(60) == 2


def test_no_retry_when_everything_works():
    from climbing.database.update import fetch_all_open

    pauses = []
    _, errors, retried = fetch_all_open(
        [{"slug": "a", "name": "A"}],
        lambda g: {},
        sleep=pauses.append,
        log=lambda m: None,
    )
    assert errors == [] and retried == [] and pauses == []


def test_retried_gyms_appear_in_the_report():
    from climbing.database.update import Report

    report = Report(started_at=WEEK1, retried=["Arkose Massy"])
    assert "| gyms fetched only on a retry | Arkose Massy |" in report.to_markdown()
