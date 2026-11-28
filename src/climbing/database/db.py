"""SQLite storage for Arkose gyms and boulders.

The database is a single file (by default ``data/climbing.db``) that can be
opened with Python's built-in :mod:`sqlite3`, `DB Browser for SQLite
<https://sqlitebrowser.org/>`_, or loaded into pandas with
``pandas.read_sql("SELECT * FROM boulders_full", conn)``.

.. rubric:: Tables

==========================  ======================================================
table                       content
==========================  ======================================================
``gyms``                    one row per gym, with its full configuration
``zones``                   one row per sector: wall-profile codes and labels
``route_types``             each gym's style catalog (code, label, parent)
``boulders``                one row per boulder, updated at every pull
``boulder_route_types``     the style codes of each boulder (one row per code)
``snapshots``               one row per boulder **per pull**: counters and grade
                            at that time, to follow how they evolve
``boulder_setters``         pseudonymous route setters of each boulder (see below)
``photos``                  downloaded photo files (see :mod:`climbing.database.photos`)
``excluded_boulders``       boulders left out of ``training_set`` by hand, and why
``boulders_full`` (view)    boulders joined with their sector's wall profile
``training_set`` (view)     boulders usable to learn grades (see below)
==========================  ======================================================

Views are defined in :data:`VIEWS` and rebuilt each time the database is
opened, so they always match the code.

.. rubric:: Training set

``training_set`` keeps the boulders whose grade is **confirmed**
(``temp_grade = 0``), with a grade and a photo, and only the columns useful to
learn grades, minus the boulders listed in ``excluded_boulders`` (e.g.
boulders marked with tape instead of coloured holds; see
:mod:`climbing.database.exclude`): target (``grade_score``, or ``level`` + ``sub_grade``), hints
(setter's and auto-grading's grades, styles, wall profile, hold colour), photo
(URLs, and ``photo_path`` once downloaded) and hold frame. ``final`` is 1 once the boulder is taken down: its grade can
no longer change. A confirmed grade is rarely revised, so open boulders are
kept too; filter on ``final = 1`` for the strictest set. ``sents_count`` and
``day7_sents_ratio`` are measured after opening, from climbers' results: as
model inputs they predict the grade the way Arkose's auto-grading does, not
from the boulder itself, so leave them out to learn from the photo.

.. rubric:: Design choices

- **Photos are files, not database content.** They are downloaded once, at
  full resolution, to ``data/photos/`` (see :mod:`climbing.database.photos`);
  the ``photos`` table only records which file belongs to which boulder. This
  keeps the database, and its weekly backups, small. Their URLs
  (:data:`climbing.arkose.boulder.S3_URL`) are kept too.
- **Raw documents are kept** in ``raw_json`` columns, so no field is lost,
  including ones not decoded yet. SQLite can query them with ``json_extract``.
- **Personal data is removed** before storage (see :data:`PERSONAL_FIELDS`):
  lists of climbers who sent, liked or follow a boulder, setter profiles, and
  staff names or e-mails. Only aggregate counters are kept.
- **Dates** are stored as ISO 8601 strings in UTC.

.. rubric:: Schema versions and migrations

The database records its schema version (``PRAGMA user_version``, see
:func:`schema_version`). :func:`connect` creates a new database at the latest
version, and upgrades an existing one by applying the missing
:data:`MIGRATIONS` in order, each in its own transaction: a failed step leaves
the database as it was. The data collected so far is irreplaceable, so the
schema is never changed by hand: edit :data:`SCHEMA` for new databases, add a
migration for existing ones, and add a test that migrates an old database.

=======  ==========================================================
version  change
=======  ==========================================================
1        initial schema (databases created before versioning)
2        ``auto_sub_grade`` in ``boulders`` and ``snapshots``: the
         sub-grade suggested by Arkose's auto-grading
3        photo size, hold frame (``crop_*``) and URLs of the
         derived images in ``boulders`` (see :func:`picture_columns`)
4        ``grade_score``, ``initial_grade_score`` and
         ``auto_grade_score``: grades on one numeric scale
5        ``photos`` table: the downloaded photo files (see
         :mod:`climbing.database.photos`)
6        ``excluded_boulders`` table: boulders left out of
         ``training_set`` by hand
=======  ==========================================================

.. rubric:: Route setters (pseudonymous)

To compare how each setter grades (e.g. initial vs. final grade), boulders
are linked to their setters through **pseudonyms**, never names or account
ids. A pseudonym is an HMAC-SHA256 of the identifier with a secret key kept
outside the database (:data:`DEFAULT_KEY`, created on first use): the same
setter always gets the same pseudonym, but the database alone cannot tell who
it is. Each boulder can have rows of two kinds (``role`` column):

- ``"setter"``: one row per name listed in ``routeSetter`` (a boulder is often
  set by two people). Names are scoped to the gym before hashing, since the
  same first name in two gyms is usually two people;
- ``"account"``: the ``setterId`` account, global across gyms. It is probably
  the person who *entered* the boulder in the app, not necessarily a setter.

This is pseudonymisation, not anonymisation: someone who knows a gym may guess
who a pseudonym is from the boulders it set. Keep per-setter results private.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from climbing.arkose.boulder import S3_URL, boulder_from_docs, picture_format
from climbing.arkose.wall_profiles import wall_profile_names

#: Default location of the database file.
DEFAULT_DB = Path("data/climbing.db")

#: Default location of the secret key used for setter pseudonyms. Keep it out
#: of the database and out of git (``data/`` is git-ignored); without it, the
#: pseudonyms cannot be linked back to people.
DEFAULT_KEY = Path("data/.setter_key")

#: Fields removed from boulder documents before storage, because they identify people.
PERSONAL_FIELDS = frozenset(
    {
        "sentsList",
        "flashesList",
        "likesList",
        "dislikesList",
        "projectsList",
        "followers",
        "commentsList",
        "reportsList",
        "challenges",  # climber-vs-climber challenges, with their account ids
        "setterId",
        "setterProfile",
        "routeSetter",
    }
)

#: Fields removed from gym documents before storage (staff names and e-mails).
PERSONAL_GYM_FIELDS = frozenset({"managersEmails", "routeSetters"})

#: The ``photos`` table, part of :data:`SCHEMA` (also created by migration 5).
PHOTOS_TABLE = """
CREATE TABLE IF NOT EXISTS photos (
    boulder_id      TEXT PRIMARY KEY REFERENCES boulders(id),
    picture_id      TEXT NOT NULL,      -- Arkose photo id (boulders.picture_id)
    path            TEXT NOT NULL,      -- file name in the photo folder
                                        -- (data/photos/), not in the database
    source_url      TEXT NOT NULL,      -- URL it was downloaded from
    resolution      TEXT NOT NULL,      -- "full", or "800" when the full one
                                        -- was missing
    bytes           INTEGER NOT NULL,   -- file size
    sha256          TEXT NOT NULL,      -- checksum of the file
    downloaded_at   TEXT NOT NULL
);
"""

#: The ``excluded_boulders`` table, part of :data:`SCHEMA` (also created by
#: migration 6).
EXCLUDED_TABLE = """
CREATE TABLE IF NOT EXISTS excluded_boulders (
    boulder_id  TEXT PRIMARY KEY REFERENCES boulders(id),
    reason      TEXT NOT NULL,      -- why, e.g. "marked with tape"
    excluded_at TEXT NOT NULL
);
"""

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS gyms (
    slug                TEXT PRIMARY KEY,   -- e.g. "arkose/massy"
    name                TEXT,
    city                TEXT,
    country             TEXT,
    boulder_life_days   INTEGER,            -- average days before a boulder is taken down
    open_boulders       INTEGER,            -- open boulders at the last pull
    raw_json            TEXT NOT NULL,      -- full gym document, staff data removed
    fetched_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS zones (
    gym             TEXT NOT NULL REFERENCES gyms(slug),
    zone            INTEGER NOT NULL,   -- sector number
    name            TEXT,
    profiles        TEXT NOT NULL,      -- JSON list of wall-profile codes
    profile_names   TEXT NOT NULL,      -- JSON list of inferred labels
    PRIMARY KEY (gym, zone)
);

CREATE TABLE IF NOT EXISTS route_types (
    gym         TEXT NOT NULL REFERENCES gyms(slug),
    code        INTEGER NOT NULL,
    label       TEXT NOT NULL,
    parent      INTEGER,                -- category code, NULL for top level
    useful      INTEGER,                -- 1 if shown in the public filter
    PRIMARY KEY (gym, code)
);

CREATE TABLE IF NOT EXISTS boulders (
    id                  TEXT PRIMARY KEY,
    gym                 TEXT NOT NULL REFERENCES gyms(slug),
    zone                INTEGER,        -- sector number (see zones)
    number              INTEGER,        -- boulder number shown in the app
    level               INTEGER,        -- 3 (jaune) to 8 (violet)
    level_name          TEXT,           -- colour name of the level
    sub_grade           TEXT,           -- "1" (easy) to "5" (hard) within the level
    points              INTEGER,        -- points for a send; grows with the grade
    initial_level       INTEGER,        -- level given by the setter
    initial_sub_grade   TEXT,           -- sub-grade given by the setter
    grade_score         INTEGER AS ((level - 3) * 5 + CAST(sub_grade AS INTEGER)),
                                        -- grade on one scale: 1 (jaune 1) to
                                        -- 30 (violet 5); computed, not stored
    initial_grade_score INTEGER AS ((initial_level - 3) * 5 + CAST(initial_sub_grade AS INTEGER)),
                                        -- same for the setter's grade
    auto_grade_score    INTEGER AS ((level - 3) * 5 + CAST(auto_sub_grade AS INTEGER)),
                                        -- same for the auto-grading suggestion
    temp_grade          INTEGER,        -- 1 while the grade is provisional
    auto_sub_grade      TEXT,           -- sub-grade suggested by Arkose's
                                        -- auto-grading, when it made one
    hold_color          TEXT,           -- actual colour of the holds
    route_type_names    TEXT,           -- JSON list of readable styles
    sents_count         INTEGER,        -- climbers who logged a send
    flashes_count       INTEGER,        -- sends on the first try
    likes_count         INTEGER,
    day7_sents_ratio    REAL,           -- Arkose "day7SentsCount": 0-1 success
                                        -- score over the first 7 days, feeds
                                        -- auto-grading; NULL before day 7 and
                                        -- for levels 3-4. Higher = easier
    is_closed           INTEGER NOT NULL DEFAULT 0,  -- 1 once taken down
    created_at          TEXT,           -- opening date
    closed_at           TEXT,           -- planned or actual take-down date
    picture_id          TEXT,
    picture_format      TEXT,
    picture_url         TEXT,           -- full resolution
    picture_url_800     TEXT,           -- 800 px wide
    picture_width       INTEGER,        -- full-resolution width in px
    picture_height      INTEGER,        -- full-resolution height in px
    crop_x              REAL,           -- frame around one of the boulder's
                                        -- holds, chosen by the setter: left
                                        -- edge in % of the photo width
    crop_y              REAL,           -- top edge in % of the photo height
    crop_width          REAL,           -- in % of the photo width (always 20)
    crop_height         REAL,           -- in % of the photo height
    picture_zoom_url    TEXT,           -- 100 px thumbnail of the framed hold
    picture_highlighted_url TEXT,       -- photo with the frame drawn on it
    raw_json            TEXT NOT NULL,  -- full boulder document, personal data removed
    first_seen          TEXT NOT NULL,  -- first pull that saw it
    last_seen           TEXT NOT NULL   -- last pull that saw it open
);
CREATE INDEX IF NOT EXISTS boulders_gym_zone ON boulders (gym, zone);

CREATE TABLE IF NOT EXISTS boulder_route_types (
    boulder_id  TEXT NOT NULL REFERENCES boulders(id),
    code        INTEGER NOT NULL,       -- style code (see route_types)
    PRIMARY KEY (boulder_id, code)
);

CREATE TABLE IF NOT EXISTS snapshots (
    boulder_id      TEXT NOT NULL REFERENCES boulders(id),
    fetched_at      TEXT NOT NULL,      -- time of the pull
    level           INTEGER,
    sub_grade       TEXT,
    temp_grade      INTEGER,
    auto_sub_grade  TEXT,               -- auto-grading suggestion at that time
    grade_score     INTEGER AS ((level - 3) * 5 + CAST(sub_grade AS INTEGER)),
                                        -- see boulders.grade_score
    auto_grade_score INTEGER AS ((level - 3) * 5 + CAST(auto_sub_grade AS INTEGER)),
                                        -- see boulders.auto_grade_score
    sents_count     INTEGER,
    flashes_count   INTEGER,
    likes_count     INTEGER,
    is_closed       INTEGER,
    PRIMARY KEY (boulder_id, fetched_at)
);

CREATE TABLE IF NOT EXISTS boulder_setters (
    boulder_id  TEXT NOT NULL REFERENCES boulders(id),
    setter      TEXT NOT NULL,      -- pseudonym, e.g. "s_3f9a1c2b7e"
    role        TEXT NOT NULL,      -- "setter" (routeSetter) or "account" (setterId)
    PRIMARY KEY (boulder_id, setter, role)
);
CREATE INDEX IF NOT EXISTS boulder_setters_setter ON boulder_setters (setter);
"""
    + PHOTOS_TABLE
    + EXCLUDED_TABLE
)

#: Views, dropped and recreated by :func:`connect` every time: they hold no
#: data, so changing one needs no migration.
VIEWS = """
DROP VIEW IF EXISTS boulders_full;
CREATE VIEW boulders_full AS
SELECT b.*, z.profiles AS wall_profiles, z.profile_names AS wall_profile_names
FROM boulders b
LEFT JOIN zones z ON z.gym = b.gym AND z.zone = b.zone;

-- Boulders usable to learn grades: confirmed grade, photo, no raw document.
DROP VIEW IF EXISTS training_set;
CREATE VIEW training_set AS
SELECT
    b.id, b.gym, b.zone, b.number, b.created_at, b.closed_at,
    b.is_closed AS final,  -- 1: taken down, the grade can no longer change
    b.level, b.level_name, b.sub_grade,
    b.grade_score, b.initial_grade_score, b.auto_grade_score,
    b.hold_color,
    json_extract(b.raw_json, '$.routeTypes') AS route_types,
    b.route_type_names,
    z.profiles AS wall_profiles, z.profile_names AS wall_profile_names,
    b.sents_count, b.day7_sents_ratio,
    b.picture_url, b.picture_url_800, b.picture_width, b.picture_height,
    b.crop_x, b.crop_y, b.crop_width, b.crop_height,
    p.path AS photo_path  -- downloaded photo, in data/photos/ (NULL if not yet)
FROM boulders b
LEFT JOIN zones z ON z.gym = b.gym AND z.zone = b.zone
LEFT JOIN photos p ON p.boulder_id = b.id AND p.picture_id = b.picture_id
WHERE b.temp_grade = 0
  AND b.grade_score IS NOT NULL
  AND b.picture_url IS NOT NULL
  AND b.id NOT IN (SELECT boulder_id FROM excluded_boulders);
"""


def _migrate_to_2(conn: sqlite3.Connection) -> None:
    """Store Arkose's suggested sub-grade (``autoGrade``) in its own column."""
    conn.execute("ALTER TABLE boulders ADD COLUMN auto_sub_grade TEXT")
    conn.execute("ALTER TABLE snapshots ADD COLUMN auto_sub_grade TEXT")
    conn.execute(
        "UPDATE boulders SET auto_sub_grade = json_extract(raw_json, '$.autoGrade')"
    )
    # Only the latest snapshot of each boulder matches the stored raw_json.
    conn.execute(
        """
        UPDATE snapshots SET auto_sub_grade = (
            SELECT b.auto_sub_grade FROM boulders b WHERE b.id = snapshots.boulder_id)
        WHERE fetched_at = (
            SELECT b.last_seen FROM boulders b WHERE b.id = snapshots.boulder_id)
        """
    )


def _migrate_to_3(conn: sqlite3.Connection) -> None:
    """Store the photo size, the hold frame (``picture.crop``) and the URLs of
    the derived images in their own columns."""
    for col in PICTURE_COLUMNS:
        kind = "TEXT" if col.endswith("_url") else "REAL"
        if col in ("picture_width", "picture_height"):
            kind = "INTEGER"
        conn.execute(f"ALTER TABLE boulders ADD COLUMN {col} {kind}")
    rows = conn.execute("SELECT id, raw_json FROM boulders").fetchall()
    sets = ", ".join(f"{c} = :{c}" for c in PICTURE_COLUMNS)
    conn.executemany(
        f"UPDATE boulders SET {sets} WHERE id = :id",
        [{"id": i, **picture_columns(json.loads(raw))} for i, raw in rows],
    )


def _migrate_to_4(conn: sqlite3.Connection) -> None:
    """Add the numeric grades, as generated columns (computed when read)."""
    score = "INTEGER AS (({level} - 3) * 5 + CAST({sub} AS INTEGER))"
    for table, col, level, sub in (
        ("boulders", "grade_score", "level", "sub_grade"),
        ("boulders", "initial_grade_score", "initial_level", "initial_sub_grade"),
        ("boulders", "auto_grade_score", "level", "auto_sub_grade"),
        ("snapshots", "grade_score", "level", "sub_grade"),
        ("snapshots", "auto_grade_score", "level", "auto_sub_grade"),
    ):
        conn.execute(
            f"ALTER TABLE {table} ADD COLUMN {col} {score.format(level=level, sub=sub)}"
        )


def _migrate_to_5(conn: sqlite3.Connection) -> None:
    """Add the ``photos`` table (downloaded photo files)."""
    conn.execute(PHOTOS_TABLE)


def _migrate_to_6(conn: sqlite3.Connection) -> None:
    """Add the ``excluded_boulders`` table."""
    conn.execute(EXCLUDED_TABLE)


#: Schema migrations: ``version -> (description, function)``. Each function
#: brings a database from ``version - 1`` to ``version``. To change the schema:
#: update :data:`SCHEMA` (for new databases) **and** add a migration here (for
#: existing ones), then bump :data:`SCHEMA_VERSION`.
MIGRATIONS = {
    2: ("store Arkose's suggested sub-grade (autoGrade)", _migrate_to_2),
    3: ("photo size, hold frame and derived image URLs", _migrate_to_3),
    4: ("numeric grades (grade_score columns)", _migrate_to_4),
    5: ("photos table (downloaded photo files)", _migrate_to_5),
    6: ("excluded_boulders table", _migrate_to_6),
}

#: Version of a database created from :data:`SCHEMA`.
SCHEMA_VERSION = max(MIGRATIONS)


def schema_version(conn: sqlite3.Connection) -> int:
    """Schema version stored in the database (``PRAGMA user_version``).

    Databases created before versioning existed report 0; they are version 1.
    """
    return conn.execute("PRAGMA user_version").fetchone()[0] or 1


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply the missing migrations, oldest first; return the versions applied.

    Each migration runs in its own transaction together with the version bump:
    if it fails, the database is left exactly as it was before that step.
    """
    applied = []
    for version in sorted(v for v in MIGRATIONS if v > schema_version(conn)):
        conn.execute("BEGIN")
        try:
            MIGRATIONS[version][1](conn)
            conn.execute(f"PRAGMA user_version = {int(version)}")
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
        applied.append(version)
    return applied


def connect(path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    """Open the database, creating it or migrating it to the latest schema.

    - a new database is created from :data:`SCHEMA` at :data:`SCHEMA_VERSION`;
    - an existing one gets the missing :data:`MIGRATIONS` (see :func:`migrate`).

    Use ``":memory:"`` for a throwaway in-memory database (handy in tests).
    """
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    is_new = not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1"
    ).fetchone()
    if is_new:
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
    else:
        migrate(conn)
        conn.executescript(SCHEMA)  # adds brand-new tables or indexes
    conn.executescript(VIEWS)
    return conn


def load_or_create_key(path: Path | str = DEFAULT_KEY) -> bytes:
    """Return the secret key for setter pseudonyms, creating it on first use."""
    path = Path(path)
    if path.exists():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    path.write_bytes(key)
    return key


def pseudonym(key: bytes, *parts: str) -> str:
    """Stable, non-reversible pseudonym for an identifier (HMAC-SHA256).

    >>> pseudonym(b"k", "arkose/massy", "chris") == pseudonym(b"k", "arkose/massy", "chris")
    True
    >>> pseudonym(b"k", "arkose/massy", "chris") == pseudonym(b"other", "arkose/massy", "chris")
    False
    """
    digest = hmac.new(key, "".join(parts).encode("utf-8"), hashlib.sha256)
    return "s_" + digest.hexdigest()[:10]


def setter_pseudonyms(doc: dict, gym_slug: str, key: bytes) -> set[tuple[str, str]]:
    """``{(pseudonym, role)}`` for a boulder document's setters.

    Names from ``routeSetter`` are normalised (trimmed, case-folded) and scoped
    to the gym; the ``setterId`` account is hashed on its own.
    """
    rows = set()
    for name in doc.get("routeSetter") or []:
        name = str(name).strip().casefold()
        if name:
            rows.add((pseudonym(key, "name", gym_slug, name), "setter"))
    if doc.get("setterId"):
        rows.add((pseudonym(key, "account", str(doc["setterId"])), "account"))
    return rows


def now_utc() -> str:
    """Current time as an ISO 8601 UTC string, e.g. ``"2026-11-26T19:30:00+00:00"``."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def ejson_date(value) -> str | None:
    """Convert a Meteor date (``{"$date": milliseconds}``) to ISO 8601 UTC.

    >>> ejson_date({"$date": 0})
    '1970-01-01T00:00:00+00:00'
    >>> ejson_date(None) is None
    True
    """
    if not isinstance(value, dict) or "$date" not in value:
        return None
    ts = value["$date"] / 1000
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds")


def strip_fields(doc: dict, fields: frozenset[str]) -> dict:
    """Return a copy of ``doc`` without the given top-level fields."""
    return {k: v for k, v in doc.items() if k not in fields}


#: Columns of ``boulders`` filled by :func:`picture_columns`.
PICTURE_COLUMNS = (
    "picture_width",
    "picture_height",
    "crop_x",
    "crop_y",
    "crop_width",
    "crop_height",
    "picture_zoom_url",
    "picture_highlighted_url",
)


def picture_columns(doc: dict) -> dict:
    """Decode the ``picture`` object of a boulder document.

    Arkose stores, besides the photo id, its width and ``ratio`` (width /
    height), a ``crop`` frame around one of the boulder's holds (``x``, ``y``,
    ``width``, ``height`` in % of the photo, origin at the top left) and the
    ids of images derived from the photo: a thumbnail of the framed hold
    (``zoom``, in ``bouldersZooms/``) and the photo with the frame drawn on it
    (``highlighted``, in ``bouldersPicsHighlighted/``). Missing values give
    ``None``.
    """
    pic = doc.get("picture") or {}
    crop = pic.get("crop") or {}
    ext = picture_format(doc)
    width, ratio = pic.get("width"), pic.get("ratio")
    height = round(width / ratio) if width and ratio else None

    def url(folder: str, key: str) -> str | None:
        return f"{S3_URL}/{folder}/{pic[key]}.{ext}" if pic.get(key) else None

    return {
        "picture_width": width,
        "picture_height": height,
        "crop_x": crop.get("x"),
        "crop_y": crop.get("y"),
        "crop_width": crop.get("width"),
        "crop_height": crop.get("height"),
        "picture_zoom_url": url("bouldersZooms", "zoom"),
        "picture_highlighted_url": url("bouldersPicsHighlighted", "highlighted"),
    }


def _bool(value) -> int | None:
    return None if value is None else int(bool(value))


#: Gym fields that change all the time and are not reported by :func:`gym_changes`.
GYM_VOLATILE_FIELDS = frozenset({"bouldersCounts"})

#: How :func:`gym_changes` names the keys of some dictionaries.
_GYM_KEY_NAMES = {"zones": "sector", "zoneProfiles": "sector", "routeTypes": "code"}


def _short(value, limit: int = 60) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def gym_changes(old: dict, new: dict) -> list[str]:
    """Describe how a gym's configuration changed between two documents.

    Fields in :data:`GYM_VOLATILE_FIELDS` are ignored. Dictionaries (sectors,
    wall profiles, colours…) and the style catalog are compared entry by
    entry, e.g. ``zoneProfiles: sector 12 [4] → [4, 13]``.

    >>> gym_changes({"zoneProfiles": {"12": [4]}}, {"zoneProfiles": {"12": [4, 13]}})
    ['zoneProfiles: sector 12 [4] → [4, 13]']
    """
    out = []
    for key in sorted((set(old) | set(new)) - GYM_VOLATILE_FIELDS):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        if key == "routeTypes":
            a = {str(code): info for code, info in a or []}
            b = {str(code): info for code, info in b or []}
        if not isinstance(a, dict) or not isinstance(b, dict):
            out.append(f"{key}: {_short(a)} → {_short(b)}")
            continue
        name = _GYM_KEY_NAMES.get(key, "key")
        for sub in sorted(set(a) | set(b), key=lambda k: (len(k), k)):
            if sub not in a:
                out.append(f"{key}: {name} {sub} added {_short(b[sub])}")
            elif sub not in b:
                out.append(f"{key}: {name} {sub} removed (was {_short(a[sub])})")
            elif a[sub] != b[sub]:
                out.append(f"{key}: {name} {sub} {_short(a[sub])} → {_short(b[sub])}")
    return out


def upsert_gym(
    conn: sqlite3.Connection, gym: dict, fetched_at: str
) -> list[str] | None:
    """Insert or update a gym, its sectors and its style catalog.

    Returns ``None`` for a new gym, else its configuration changes since the
    last pull (see :func:`gym_changes`). Sectors that left the gym document
    are kept in ``zones``: closed boulders may still refer to them.
    """
    slug = gym["slug"]
    clean = strip_fields(gym, PERSONAL_GYM_FIELDS)
    old = conn.execute("SELECT raw_json FROM gyms WHERE slug = ?", (slug,)).fetchone()
    conn.execute(
        """
        INSERT INTO gyms (slug, name, city, country, boulder_life_days,
                          open_boulders, raw_json, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (slug) DO UPDATE SET
            name = excluded.name, city = excluded.city,
            country = excluded.country,
            boulder_life_days = excluded.boulder_life_days,
            open_boulders = excluded.open_boulders,
            raw_json = excluded.raw_json, fetched_at = excluded.fetched_at
        """,
        (
            slug,
            gym.get("name"),
            gym.get("city"),
            gym.get("country"),
            gym.get("bouldersLifeLength"),
            (gym.get("bouldersCounts") or {}).get("0"),
            json.dumps(clean, ensure_ascii=False),
            fetched_at,
        ),
    )
    zones = gym.get("zones") or {}
    profiles = gym.get("zoneProfiles") or {}
    for zone in sorted(set(zones) | set(profiles), key=int):
        codes = profiles.get(zone, [])
        conn.execute(
            """
            INSERT INTO zones (gym, zone, name, profiles, profile_names)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (gym, zone) DO UPDATE SET
                name = excluded.name, profiles = excluded.profiles,
                profile_names = excluded.profile_names
            """,
            (
                slug,
                int(zone),
                (zones.get(zone) or {}).get("name"),
                json.dumps(codes),
                json.dumps(wall_profile_names(codes), ensure_ascii=False),
            ),
        )
    for code, info in gym.get("routeTypes") or []:
        parent = info[6] if len(info) > 6 and info[6] is not False else None
        conn.execute(
            """
            INSERT INTO route_types (gym, code, label, parent, useful)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (gym, code) DO UPDATE SET
                label = excluded.label, parent = excluded.parent,
                useful = excluded.useful
            """,
            (slug, code, info[0], parent, _bool(info[1] if len(info) > 1 else None)),
        )
    return None if old is None else gym_changes(json.loads(old[0]), clean)


#: Boulder columns expected to grow over a boulder's life (not reported one by one).
PROGRESS_FIELDS = ("sents_count", "flashes_count", "likes_count", "day7_sents_ratio")

#: Boulder columns that change when a grade is revised or confirmed, or when
#: Arkose's auto-grading makes or changes its suggestion.
GRADE_FIELDS = ("level", "sub_grade", "temp_grade", "points", "auto_sub_grade")

#: Boulder columns that should never change once a boulder is open; a change is
#: reported as an anomaly by :mod:`climbing.database.update`.
STABLE_FIELDS = (
    "gym",
    "zone",
    "number",
    "initial_level",
    "initial_sub_grade",
    "created_at",
    "hold_color",
    "picture_id",
    "route_type_names",
)


@dataclass
class BoulderChange:
    """What :func:`upsert_boulder` did to one boulder."""

    status: str
    """``"added"``, ``"updated"``, ``"closed"`` (taken down by this call) or
    ``"frozen"`` (already closed in the database: left untouched)."""

    changes: dict[str, tuple] = field(default_factory=dict)
    """``column -> (old, new)`` for the columns of :data:`PROGRESS_FIELDS`,
    :data:`GRADE_FIELDS` and :data:`STABLE_FIELDS` that changed."""


def upsert_boulder(
    conn: sqlite3.Connection,
    boulder_id: str,
    doc: dict,
    gym: dict,
    fetched_at: str,
    setter_key: bytes | None = None,
) -> BoulderChange:
    """Insert or update a boulder, its styles and setters, and add a snapshot.

    ``first_seen`` is kept from the first insertion; ``last_seen`` is set to
    ``fetched_at``. Personal fields are removed from ``raw_json``. Setters are
    stored as pseudonyms (see above) only when ``setter_key`` is given.

    A boulder already marked closed in the database is **frozen**: it is left
    untouched and ``status == "frozen"`` is returned.
    """
    cursor = conn.execute("SELECT * FROM boulders WHERE id = ?", (boulder_id,))
    old_row = cursor.fetchone()
    columns = [d[0] for d in cursor.description]
    old = dict(zip(columns, old_row)) if old_row else None
    if old and old["is_closed"]:
        return BoulderChange("frozen")

    b = boulder_from_docs(boulder_id, doc, gym)
    clean = strip_fields(doc, PERSONAL_FIELDS)
    ext = picture_format(doc)
    row = {
        "id": boulder_id,
        "gym": b.gym,
        "zone": b.zone,
        "number": b.number,
        "level": b.level,
        "level_name": b.level_name,
        "sub_grade": b.sub_grade,
        "points": b.points,
        "initial_level": doc.get("initialLabel"),
        "initial_sub_grade": doc.get("initialGrade"),
        "temp_grade": _bool(doc.get("tempGrade")),
        "auto_sub_grade": doc.get("autoGrade"),
        "hold_color": b.hold_color,
        "route_type_names": json.dumps(b.route_type_names, ensure_ascii=False),
        "sents_count": doc.get("sentsCount"),
        "flashes_count": doc.get("flashesCount"),
        "likes_count": doc.get("likesCount"),
        "day7_sents_ratio": doc.get("day7SentsCount"),
        "is_closed": int(bool(doc.get("isClosed"))),
        "created_at": ejson_date(doc.get("createdAt")),
        "closed_at": ejson_date(doc.get("closedAt")),
        "picture_id": b.picture_id,
        "picture_format": ext,
        "picture_url": b.picture_url,
        "picture_url_800": (
            f"{S3_URL}/800/bouldersPics/{b.picture_id}.{ext}" if b.picture_id else None
        ),
        **picture_columns(doc),
        "raw_json": json.dumps(clean, ensure_ascii=False),
        "first_seen": fetched_at,
        "last_seen": fetched_at,
    }
    cols = ", ".join(row)
    marks = ", ".join(f":{k}" for k in row)
    updates = ", ".join(
        f"{k} = excluded.{k}" for k in row if k not in ("id", "first_seen")
    )
    conn.execute(
        f"INSERT INTO boulders ({cols}) VALUES ({marks}) "
        f"ON CONFLICT (id) DO UPDATE SET {updates}",
        row,
    )
    conn.execute("DELETE FROM boulder_route_types WHERE boulder_id = ?", (boulder_id,))
    conn.executemany(
        "INSERT INTO boulder_route_types (boulder_id, code) VALUES (?, ?)",
        [(boulder_id, c) for c in dict.fromkeys(b.route_types)],
    )
    if setter_key is not None:
        conn.execute("DELETE FROM boulder_setters WHERE boulder_id = ?", (boulder_id,))
        conn.executemany(
            "INSERT INTO boulder_setters (boulder_id, setter, role) VALUES (?, ?, ?)",
            [
                (boulder_id, s, role)
                for s, role in setter_pseudonyms(doc, b.gym, setter_key)
            ],
        )
    conn.execute(
        """
        INSERT OR REPLACE INTO snapshots (boulder_id, fetched_at, level, sub_grade,
            temp_grade, auto_sub_grade, sents_count, flashes_count, likes_count,
            is_closed)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            boulder_id,
            fetched_at,
            row["level"],
            row["sub_grade"],
            row["temp_grade"],
            row["auto_sub_grade"],
            row["sents_count"],
            row["flashes_count"],
            row["likes_count"],
            row["is_closed"],
        ),
    )
    if old is None:
        return BoulderChange("added")
    watched = PROGRESS_FIELDS + GRADE_FIELDS + STABLE_FIELDS
    changes = {k: (old[k], row[k]) for k in watched if old[k] != row[k]}
    return BoulderChange("closed" if row["is_closed"] else "updated", changes)


def wall_profile_distribution(
    conn: sqlite3.Connection,
) -> tuple[dict[int, tuple[int, int]], int, int]:
    """Count, for each wall-profile code, the gyms and sectors that carry it.

    Returns ``(distribution, n_gyms, n_sectors)`` where ``distribution`` maps
    ``code -> (gyms, sectors)``. Used to build the documentation table
    (:func:`climbing.arkose.wall_profiles.rst_table`).
    """
    gyms: dict[int, set[str]] = {}
    sectors: dict[int, int] = {}
    for gym, profiles in conn.execute("SELECT gym, profiles FROM zones"):
        for code in set(json.loads(profiles)):
            gyms.setdefault(code, set()).add(gym)
            sectors[code] = sectors.get(code, 0) + 1
    n_gyms = conn.execute("SELECT COUNT(*) FROM gyms").fetchone()[0]
    n_sectors = conn.execute("SELECT COUNT(*) FROM zones").fetchone()[0]
    return {c: (len(gyms[c]), sectors[c]) for c in gyms}, n_gyms, n_sectors


#: Relations that are real but not declared as foreign keys (composite keys),
#: shown in :func:`mermaid_er`: ``(parent, child, shared key)``.
IMPLICIT_RELATIONS = [
    ("zones", "boulders", "gym + zone"),
    ("route_types", "boulder_route_types", "gym + code"),
]

#: Words describing each relation in :func:`mermaid_er`, read from parent to
#: child: ``(parent, child) -> verb``. The shared key is added in parentheses.
RELATION_WORDS = {
    ("gyms", "zones"): "has sectors",
    ("gyms", "route_types"): "defines styles",
    ("gyms", "boulders"): "hosts",
    ("zones", "boulders"): "contains",
    ("route_types", "boulder_route_types"): "labels",
    ("boulders", "boulder_route_types"): "is tagged with",
    ("boulders", "snapshots"): "is recorded at each pull in",
    ("boulders", "boulder_setters"): "is set by",
}


def mermaid_er(conn: sqlite3.Connection) -> str:
    """Render the database schema as a Mermaid ``erDiagram``.

    Built from SQLite's own catalog (tables, columns, primary and foreign
    keys), so the diagram always matches :data:`SCHEMA`. Used by the
    documentation build.
    """
    tables = [
        name
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
        )
    ]
    lines = ["erDiagram", "    direction LR"]
    relations = []
    for table in tables:
        fks = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
        fk_cols = {fk[3] for fk in fks}
        lines.append(f"    {table} {{")
        for _, col, ctype, _, _, pk, _ in conn.execute(
            f"PRAGMA table_xinfo({table})"  # xinfo: includes generated columns
        ):
            keys = ",".join(k for k, on in (("PK", pk), ("FK", col in fk_cols)) if on)
            lines.append(f"        {ctype or 'TEXT'} {col}{' ' + keys if keys else ''}")
        lines.append("    }")
        relations += [(fk[2], table, fk[3]) for fk in fks]

    def label(parent: str, child: str, key: str) -> str:
        words = RELATION_WORDS.get((parent, child))
        return f"{words} ({key})" if words else key

    lines += [
        f'    {parent} ||--o{{ {child} : "{label(parent, child, key)}"'
        for parent, child, key in relations
    ]
    lines += [
        f'    {parent} ||..o{{ {child} : "{label(parent, child, key)}"'
        for parent, child, key in IMPLICIT_RELATIONS
    ]
    return "\n".join(lines) + "\n"


def column_comments(schema: str = SCHEMA) -> dict[tuple[str, str], str]:
    """Read the ``-- comments`` written next to each column in the SQL schema.

    Returns ``{(table, column): comment}``; comment lines that continue on
    the next lines are joined.

    >>> schema = '''
    ... CREATE TABLE IF NOT EXISTS t (
    ...     a INTEGER,  -- first
    ...                 -- line two
    ...     b TEXT
    ... );'''
    >>> column_comments(schema)
    {('t', 'a'): 'first line two'}
    """
    comments: dict[tuple[str, str], str] = {}
    table = ""
    last: tuple[str, str] | None = None
    for line in schema.splitlines():
        if m := re.match(r"\s*CREATE TABLE IF NOT EXISTS (\w+)", line):
            table, last = m.group(1), None
        elif m := re.match(r"\s+(\w+)\s+[A-Z]+\b.*?--\s*(.*)$", line):
            last = (table, m.group(1))
            comments[last] = m.group(2).strip()
        elif (m := re.match(r"\s+--\s*(.*)$", line)) and last:
            comments[last] = (comments.get(last, "") + " " + m.group(1)).strip()
        elif m := re.match(r"\s+(\w+)\s+[A-Z]+", line):
            # A long column definition may carry its comment on the next lines.
            last = (table, m.group(1))
    return comments


def rst_tables(conn: sqlite3.Connection) -> str:
    """Describe every table as a small reStructuredText table (one per table).

    Columns: name, type, key (primary / foreign, with the target) and the
    description taken from :func:`column_comments`. Built from SQLite's
    catalog, like :func:`mermaid_er`.
    """
    comments = column_comments()
    out = []
    for (table,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
    ):
        fks = {
            fk[3]: f"{fk[2]}.{fk[4]}"
            for fk in conn.execute(f"PRAGMA foreign_key_list({table})")
        }
        out += [
            f".. rubric:: {table}",
            "",
            ".. list-table::",
            "   :header-rows: 1",
            "   :widths: 25 12 18 45",
            "",
            "   * - column",
            "     - type",
            "     - key",
            "     - description",
        ]
        for _, col, ctype, _, _, pk, _ in conn.execute(
            f"PRAGMA table_xinfo({table})"  # xinfo: includes generated columns
        ):
            keys = (["PK"] if pk else []) + ([f"FK → {fks[col]}"] if col in fks else [])
            out += [
                f"   * - ``{col}``",
                f"     - {ctype}",
                f"     - {', '.join(keys)}",
                f"     - {comments.get((table, col), '')}",
            ]
        out.append("")
    return "\n".join(out)
