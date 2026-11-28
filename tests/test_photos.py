"""Offline tests of the photo download: a fake fetch, no network."""

import hashlib

import httpx

from climbing.database import db, photos
from climbing.database.update import Report, add_photos

GYM = {"slug": "arkose/test", "name": "Arkose Test", "routeTypes": []}
T = "2026-11-27T00:00:00+00:00"


def name(picture_id, ext="jpg"):
    """File name of the fake image of ``picture_id`` (see fake_fetch)."""
    return photos.file_name(f"img {picture_id}".encode(), ext)


def boulder(pic, fmt="jpg", created=1764000000000, temp=False):
    return {
        "gym": "arkose/test",
        "label": 6,
        "grade": "3",
        "tempGrade": temp,
        "createdAt": {"$date": created},
        "picture": {"id": pic, "format": fmt, "width": 1000, "ratio": 0.75},
    }


def database():
    conn = db.connect(":memory:")
    db.upsert_gym(conn, GYM, T)
    db.upsert_boulder(conn, "old", boulder("p_old", created=1700000000000), GYM, T)
    db.upsert_boulder(conn, "new", boulder("p_new", "webp"), GYM, T)
    db.upsert_boulder(conn, "nopic", {"gym": "arkose/test"}, GYM, T)
    return conn


def fake_fetch(missing_full=(), not_found=(), offline=False):
    calls = []

    def fetch(picture_id, ext, client):
        calls.append(picture_id)
        if offline:
            raise httpx.ConnectError("offline")
        if picture_id in not_found:
            request = httpx.Request("GET", "https://s3/x")
            raise httpx.HTTPStatusError(
                "404", request=request, response=httpx.Response(404, request=request)
            )
        resolution = "800" if picture_id in missing_full else "full"
        return (
            f"img {picture_id}".encode(),
            f"https://s3/{picture_id}.{ext}",
            resolution,
        )

    fetch.calls = calls
    return fetch


def test_missing_photos_oldest_first_and_only_with_a_picture():
    conn = database()
    assert photos.missing_photos(conn) == [
        ("old", "p_old", "jpg"),
        ("new", "p_new", "webp"),
    ]


def test_download_saves_files_and_rows(tmp_path):
    conn = database()
    report = photos.download_photos(
        conn, tmp_path, fetch=fake_fetch(missing_full={"p_new"}), sleep=lambda s: None
    )
    assert report.downloaded == 2 and report.only_800 == ["new"]
    assert (tmp_path / name("p_old")).read_bytes() == b"img p_old"
    assert not list(tmp_path.glob("*.part"))
    row = conn.execute(
        "SELECT path, resolution, bytes, sha256 FROM photos WHERE boulder_id = 'new'"
    ).fetchone()
    assert row == (
        name("p_new", "webp"),
        "800",
        9,
        hashlib.sha256(b"img p_new").hexdigest(),
    )
    assert photos.missing_photos(conn) == []  # nothing left for the next run


def test_new_picture_is_downloaded_again(tmp_path):
    conn = database()
    photos.download_photos(conn, tmp_path, fetch=fake_fetch(), sleep=lambda s: None)
    db.upsert_boulder(conn, "old", boulder("p_old2", created=1700000000000), GYM, T)
    assert photos.missing_photos(conn) == [("old", "p_old2", "jpg")]
    photos.download_photos(conn, tmp_path, fetch=fake_fetch(), sleep=lambda s: None)
    assert conn.execute(
        "SELECT path FROM photos WHERE boulder_id = 'old'"
    ).fetchone() == (name("p_old2"),)
    assert (tmp_path / name("p_old")).exists()  # the old file is kept


def test_shared_image_is_stored_once(tmp_path):
    conn = database()

    def same_image(picture_id, ext, client):
        return b"one wall", f"https://s3/{picture_id}.{ext}", "full"

    photos.download_photos(conn, tmp_path, fetch=same_image, sleep=lambda s: None)
    paths = {p for (p,) in conn.execute("SELECT path FROM photos")}
    assert len(paths) == 2  # one per extension (jpg and webp)
    assert len(list(tmp_path.iterdir())) == 2


def test_missing_photo_is_reported_and_retried_later(tmp_path):
    conn = database()
    report = photos.download_photos(
        conn, tmp_path, fetch=fake_fetch(not_found={"p_old"}), sleep=lambda s: None
    )
    assert report.downloaded == 1
    assert report.errors == ["photo of `old`: HTTP 404"]
    assert photos.missing_photos(conn) == [("old", "p_old", "jpg")]


def test_stops_after_repeated_network_failures(tmp_path, monkeypatch):
    conn = database()
    for i in range(10):
        db.upsert_boulder(conn, f"b{i}", boulder(f"p{i}"), GYM, T)
    fetch = fake_fetch(offline=True)
    report = photos.download_photos(conn, tmp_path, fetch=fetch, sleep=lambda s: None)
    assert len(fetch.calls) == photos.MAX_NETWORK_FAILURES
    assert report.remaining == 12 - photos.MAX_NETWORK_FAILURES
    assert "stopped" in report.errors[0]


def test_limit(tmp_path):
    conn = database()
    report = photos.download_photos(
        conn, tmp_path, limit=1, fetch=fake_fetch(), sleep=lambda s: None
    )
    assert report.downloaded == 1


def test_training_set_gives_the_photo_file(tmp_path):
    conn = database()
    photos.download_photos(conn, tmp_path, fetch=fake_fetch(), sleep=lambda s: None)
    assert dict(conn.execute("SELECT id, photo_path FROM training_set")) == {
        "old": name("p_old"),
        "new": name("p_new", "webp"),
    }


def test_weekly_report_counts_photos(tmp_path):
    conn = database()
    report = Report(started_at=T, finished_at=T)
    add_photos(
        report,
        conn,
        tmp_path,
        fetch=fake_fetch(not_found={"p_new"}),
        sleep=lambda s: None,
    )
    assert (report.photos, report.photos_bytes) == (1, 9)
    assert report.errors == ["photo of `new`: HTTP 404"]
    assert "| photos downloaded | 1 (0 MB, 0 only at 800 px) |" in report.to_markdown()


def test_version_4_database_gets_the_photos_table(tmp_path):
    path = tmp_path / "v4.db"
    conn = db.connect(path)
    conn.execute("DROP VIEW training_set")  # it uses photos
    conn.execute("DROP TABLE photos")
    conn.execute("PRAGMA user_version = 4")
    assert db.migrate(conn) == [5, 6]
    assert conn.execute("SELECT COUNT(*) FROM photos").fetchone() == (0,)
