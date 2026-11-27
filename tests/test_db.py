import json
import sqlite3

from climbing.database import db

GYM = {
    "slug": "arkose/test",
    "name": "Arkose Test",
    "city": "Paris",
    "bouldersLifeLength": 31,
    "bouldersCounts": {"0": 1},
    "labels": {"8": "violet"},
    "holdsColors": {"8": "violettes"},
    "zones": {"13": {"name": "13", "left": 12, "right": 14}},
    "zoneProfiles": {"13": [5]},
    "routeTypes": [
        [41, ["Physique", True, False, False, False, "", False, [2]]],
        [2, ["Haut du corps", True, True, True, True, "", 41]],
    ],
    "managersEmails": {"managers": ["someone@example.com"]},
    "routeSetters": ["Alice"],
}

BOULDER = {
    "gym": "arkose/test",
    "zone": 13,
    "boulderNum": 13,
    "label": 8,
    "grade": "3",
    "initialLabel": 8,
    "initialGrade": "2",
    "tempGrade": True,
    "arbitraryPoints": 800,
    "holdsColor": 8,
    "routeTypes": [41, 2],
    "sentsCount": 10,
    "sentsList": ["user1", "user2"],
    "challenges": [{"challengingId": "u1", "challengedId": "u2", "winnerId": "u1"}],
    "setterProfile": {"name": "Chris"},
    "routeSetter": ["Chris"],
    "createdAt": {"$date": 1764000000000},
    "picture": {
        "id": "pic123",
        "format": "webp",
        "width": 1512,
        "ratio": 0.75,
        "crop": {"x": 6.5, "y": 55.5, "width": 20, "height": 15},
        "zoom": "z1",
        "highlighted": "h1",
        "share": "s1",
    },
}

S3 = "https://socialboulder.s3-eu-west-1.amazonaws.com"


def setup():
    conn = db.connect(":memory:")
    db.upsert_gym(conn, GYM, "2026-11-26T00:00:00+00:00")
    db.upsert_boulder(conn, "b1", BOULDER, GYM, "2026-11-26T00:00:00+00:00")
    return conn


def test_boulder_row_is_decoded():
    conn = setup()
    row = conn.execute(
        "SELECT level_name, sub_grade, initial_sub_grade, temp_grade, points, "
        "hold_color, route_type_names, picture_url, picture_url_800, created_at "
        "FROM boulders WHERE id = 'b1'"
    ).fetchone()
    assert row[:6] == ("violet", "3", "2", 1, 800, "violettes")
    assert json.loads(row[6]) == ["Physique : Haut du corps"]
    assert row[7].endswith("/bouldersPics/pic123.webp")
    assert row[8].endswith("/800/bouldersPics/pic123.webp")
    assert row[9].startswith("2025-11-24")


def test_personal_data_is_not_stored():
    conn = setup()
    raw = json.loads(conn.execute("SELECT raw_json FROM boulders").fetchone()[0])
    assert {"sentsList", "setterProfile", "routeSetter", "challenges"}.isdisjoint(raw)
    assert raw["sentsCount"] == 10
    gym_raw = json.loads(conn.execute("SELECT raw_json FROM gyms").fetchone()[0])
    assert {"managersEmails", "routeSetters"}.isdisjoint(gym_raw)


def test_zones_route_types_and_view():
    conn = setup()
    assert conn.execute(
        "SELECT code FROM boulder_route_types ORDER BY code"
    ).fetchall() == [
        (2,),
        (41,),
    ]
    assert conn.execute(
        "SELECT label, parent FROM route_types WHERE code = 2"
    ).fetchone() == ("Haut du corps", 41)
    profiles, names = conn.execute(
        "SELECT wall_profiles, wall_profile_names FROM boulders_full"
    ).fetchone()
    assert json.loads(profiles) == [5]
    assert json.loads(names) == ["fort dévers"]


def test_second_pull_updates_and_keeps_history():
    conn = setup()
    later = dict(BOULDER, sentsCount=25, grade="4", tempGrade=False)
    db.upsert_boulder(conn, "b1", later, GYM, "2026-12-03T00:00:00+00:00")
    assert conn.execute("SELECT COUNT(*) FROM boulders").fetchone()[0] == 1
    first, last, grade = conn.execute(
        "SELECT first_seen, last_seen, sub_grade FROM boulders"
    ).fetchone()
    assert first.startswith("2026-11-26")
    assert last.startswith("2026-12-03")
    assert grade == "4"
    history = conn.execute(
        "SELECT sents_count, sub_grade FROM snapshots ORDER BY fetched_at"
    ).fetchall()
    assert history == [(10, "3"), (25, "4")]


def test_picture_size_frame_and_derived_images():
    conn = setup()
    row = conn.execute(
        "SELECT picture_width, picture_height, crop_x, crop_y, crop_width, "
        "crop_height, picture_zoom_url, picture_highlighted_url FROM boulders"
    ).fetchone()
    assert row == (
        1512,
        2016,
        6.5,
        55.5,
        20,
        15,
        f"{S3}/bouldersZooms/z1.webp",
        f"{S3}/bouldersPicsHighlighted/h1.webp",
    )


def test_grade_scores():
    conn = setup()  # violet 3, set as violet 2
    assert conn.execute(
        "SELECT grade_score, initial_grade_score, auto_grade_score FROM boulders"
    ).fetchone() == (28, 27, None)
    assert conn.execute("SELECT grade_score FROM snapshots").fetchall() == [(28,)]
    assert conn.execute("SELECT grade_score FROM boulders_full").fetchone() == (28,)
    # Bounds of the scale: jaune 1 = 1, violet 5 = 30.
    for level, sub, score in ((3, "1", 1), (8, "5", 30)):
        db.upsert_boulder(
            conn, "b9", {**BOULDER, "label": level, "grade": sub}, GYM, "t"
        )
        assert conn.execute(
            "SELECT grade_score FROM boulders WHERE id = 'b9'"
        ).fetchone() == (score,)


def test_comments_of_generated_columns():
    comments = db.column_comments()
    assert comments[("boulders", "grade_score")].startswith("grade on one scale")
    assert "``grade_score``" in db.rst_tables(db.connect(":memory:"))


def test_boulder_without_picture():
    conn = db.connect(":memory:")
    db.upsert_gym(conn, GYM, "t")
    db.upsert_boulder(conn, "b2", {**BOULDER, "picture": None}, GYM, "t")
    assert conn.execute(
        "SELECT picture_url, picture_url_800 FROM boulders"
    ).fetchone() == (None, None)
    assert db.picture_columns({"picture": None}) == dict.fromkeys(db.PICTURE_COLUMNS)


KEY = b"test-key"


def test_setters_are_pseudonymous_and_stable():
    conn = db.connect(":memory:")
    db.upsert_gym(conn, GYM, "t")
    doc = {**BOULDER, "routeSetter": ["Chris", " emile "], "setterId": "acc42"}
    db.upsert_boulder(conn, "b1", doc, GYM, "t", setter_key=KEY)
    rows = conn.execute(
        "SELECT setter, role FROM boulder_setters ORDER BY role, setter"
    ).fetchall()
    assert [r[1] for r in rows] == ["account", "setter", "setter"]
    assert all(r[0].startswith("s_") for r in rows)
    dump = "\n".join(conn.iterdump())
    for secret in ("Chris", "chris", "emile", "acc42"):
        assert secret not in dump
    # Same setter, other boulder, other case: same pseudonym.
    db.upsert_boulder(
        conn, "b2", {**BOULDER, "routeSetter": ["CHRIS"]}, GYM, "t", setter_key=KEY
    )
    chris = db.pseudonym(KEY, "name", "arkose/test", "chris")
    assert conn.execute(
        "SELECT COUNT(*) FROM boulder_setters WHERE setter = ?", (chris,)
    ).fetchone() == (2,)


def test_pseudonym_depends_on_key_and_gym():
    a = db.pseudonym(KEY, "name", "arkose/massy", "chris")
    assert a != db.pseudonym(b"other", "name", "arkose/massy", "chris")
    assert a != db.pseudonym(KEY, "name", "arkose/didot", "chris")


def test_no_setters_without_key():
    conn = setup()
    assert conn.execute("SELECT COUNT(*) FROM boulder_setters").fetchone() == (0,)


def test_key_is_created_once(tmp_path):
    path = tmp_path / "key"
    first = db.load_or_create_key(path)
    assert len(first) == 32
    assert db.load_or_create_key(path) == first


def test_mermaid_er_matches_schema():
    er = db.mermaid_er(db.connect(":memory:"))
    assert er.startswith("erDiagram\n")
    for table in ("gyms", "zones", "boulders", "snapshots", "boulder_setters"):
        assert f"    {table} {{" in er
    assert "TEXT id PK" in er
    assert 'gyms ||--o{ boulders : "hosts (gym)"' in er
    assert 'zones ||..o{ boulders : "contains (gym + zone)"' in er


def test_rst_tables_describe_every_column():
    text = db.rst_tables(db.connect(":memory:"))
    assert ".. rubric:: boulders" in text
    assert "FK → gyms.slug" in text
    assert "3 (jaune) to 8 (violet)" in text
    # A comment spread over several lines is joined.
    assert "Higher = easier" in db.column_comments()[("boulders", "day7_sents_ratio")]


def test_new_database_is_at_latest_version():
    conn = db.connect(":memory:")
    assert db.schema_version(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == []


#: Columns added after version 1.
V1_MISSING = {
    "auto_sub_grade",
    *db.PICTURE_COLUMNS,
    "grade_score",
    "initial_grade_score",
    "auto_grade_score",
}


def schema_without(columns: set[str]) -> str:
    """Today's schema minus some columns (and their comment lines): an old schema."""
    kept, dropping = [], False
    for line in db.SCHEMA.splitlines():
        words = line.split()
        if words and words[0] in columns:
            dropping = True
        elif not (dropping and words and words[0] == "--"):
            dropping = False
            kept.append(line)
    return "\n".join(kept)


def old_database(path, raw: dict):
    """A version-1 database (no auto_sub_grade, no picture columns, no version)."""
    old = sqlite3.connect(path)
    old.executescript(schema_without(V1_MISSING))
    old.execute(
        "INSERT INTO gyms (slug, raw_json, fetched_at) VALUES ('arkose/test', '{}', 't')"
    )
    old.execute(
        "INSERT INTO boulders (id, gym, raw_json, first_seen, last_seen) "
        "VALUES ('b1', 'arkose/test', ?, 't1', 't2')",
        (json.dumps(raw),),
    )
    old.executemany(
        "INSERT INTO snapshots (boulder_id, fetched_at) VALUES ('b1', ?)",
        [("t1",), ("t2",)],
    )
    old.commit()
    old.close()


def test_old_schema_helper_drops_comment_lines():
    text = schema_without(V1_MISSING)
    assert "auto_sub_grade" not in text and "crop_" not in text
    assert "grade_score" not in text and "initial_level - 3" not in text
    assert "auto-grading, when it made one" not in text
    assert "Higher = easier" in text  # other comments kept


def test_old_database_is_migrated_and_backfilled(tmp_path):
    path = tmp_path / "old.db"
    old_database(path, {"autoGrade": "3", "picture": BOULDER["picture"]})

    conn = db.connect(path)  # migrates on opening
    assert db.schema_version(conn) == db.SCHEMA_VERSION
    assert conn.execute("SELECT auto_sub_grade FROM boulders").fetchone() == ("3",)
    # Only the latest snapshot matches the stored document.
    assert conn.execute(
        "SELECT fetched_at, auto_sub_grade FROM snapshots ORDER BY 1"
    ).fetchall() == [("t1", None), ("t2", "3")]
    assert conn.execute(
        "SELECT picture_width, picture_height, crop_x, crop_height, picture_zoom_url "
        "FROM boulders"
    ).fetchone() == (1512, 2016, 6.5, 15, f"{S3}/bouldersZooms/z1.webp")
    # Generated grade columns work on migrated rows too (level unknown here).
    conn.execute("UPDATE boulders SET level = 6, sub_grade = '2'")
    assert conn.execute(
        "SELECT grade_score, auto_grade_score FROM boulders"
    ).fetchone() == (
        17,
        18,
    )
    conn.close()
    assert db.migrate(db.connect(path)) == []  # nothing left to do


def test_failed_migration_leaves_database_untouched(tmp_path, monkeypatch):
    path = tmp_path / "c.db"
    conn = db.connect(path)
    conn.execute("PRAGMA user_version = 1")  # pretend migration 2 is pending

    def broken(c):
        c.execute("ALTER TABLE gyms ADD COLUMN half_done TEXT")
        raise RuntimeError("boom")

    monkeypatch.setitem(db.MIGRATIONS, 2, ("broken", broken))
    try:
        db.migrate(conn)
    except RuntimeError:
        pass
    assert db.schema_version(conn) == 1
    cols = [r[1] for r in conn.execute("PRAGMA table_info(gyms)")]
    assert "half_done" not in cols


def test_training_set_keeps_confirmed_boulders_with_a_photo():
    conn = setup()  # b1: provisional grade
    confirmed = {**BOULDER, "tempGrade": False}
    db.upsert_boulder(conn, "b2", confirmed, GYM, "t")
    db.upsert_boulder(conn, "b3", {**confirmed, "picture": None}, GYM, "t")
    db.upsert_boulder(conn, "b4", {**confirmed, "isClosed": True}, GYM, "t")
    rows = conn.execute(
        "SELECT id, final, grade_score, route_types, wall_profile_names, crop_x "
        "FROM training_set ORDER BY id"
    ).fetchall()
    assert rows == [
        ("b2", 0, 28, "[41,2]", '["fort dévers"]', 6.5),
        ("b4", 1, 28, "[41,2]", '["fort dévers"]', 6.5),
    ]
    cols = [r[1] for r in conn.execute("PRAGMA table_info(training_set)")]
    assert "raw_json" not in cols


def test_views_follow_the_code(tmp_path):
    path = tmp_path / "v.db"
    conn = db.connect(path)
    conn.executescript(
        "DROP VIEW training_set; CREATE VIEW training_set AS SELECT 1 AS old;"
    )
    conn.close()
    conn = db.connect(path)  # reopening rebuilds the views
    cols = [r[1] for r in conn.execute("PRAGMA table_info(training_set)")]
    assert "grade_score" in cols and "old" not in cols
