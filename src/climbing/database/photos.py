"""Download the boulder photos to disk and record them in the ``photos`` table.

Usage::

    uv run climbing-photos              # every photo not downloaded yet
    uv run climbing-photos --limit 20   # just a few, e.g. to test

Each photo is saved at full resolution (the 800 px version when the full one
is missing) to ``data/photos/``. The ``photos`` table (see
:mod:`climbing.database.db`) records which file belongs to which boulder, and
``training_set.photo_path`` gives it next to the grade.

**One photo, several boulders.** Arkose often photographs a wall once and uses
the same image for every boulder set on it, under different picture ids: the
boulders are told apart only by their hold colour and their hold frame
(``crop_*``). Files are therefore named after their content
(:func:`file_name`), so an image shared by several boulders is stored once.

The weekly update (:mod:`climbing.database.update`) calls
:func:`download_photos` after each run, so new boulders get their photo
within a week, before Arkose could delete it. A boulder whose photo changes
(new ``picture_id``) gets the new one; the old file is kept.

Photos are fetched one at a time with a pause (:data:`DELAY`) to keep the load
on Arkose's servers low. They belong to Arkose: personal use only, never
publish them. ``data/`` is git-ignored, and the photos are **not** in the
database backups (``data/backups/``): keep a copy of ``data/photos/``
elsewhere if they matter.
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from climbing.arkose.boulder import fetch_picture
from climbing.database import db
from climbing.database.pull import progress_bar

#: Folder of the photo files (git-ignored, like all of ``data/``).
PHOTO_DIR = Path("data/photos")

#: Seconds between two downloads.
DELAY = 0.5

#: Consecutive network failures after which the download stops (the network
#: or the server is down; the next run will resume).
MAX_NETWORK_FAILURES = 5


@dataclass
class PhotoReport:
    """What :func:`download_photos` did."""

    downloaded: int = 0
    bytes: int = 0
    #: Boulder ids whose full-resolution photo was missing (800 px saved).
    only_800: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    #: Photos left to download when the run stopped early.
    remaining: int = 0


def missing_photos(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """``(boulder id, picture id, extension)`` of every photo not downloaded
    yet, oldest boulders first (their photo is the most likely to disappear).
    """
    return conn.execute(
        """
        SELECT b.id, b.picture_id, COALESCE(b.picture_format, 'jpg')
        FROM boulders b
        LEFT JOIN photos p ON p.boulder_id = b.id AND p.picture_id = b.picture_id
        WHERE b.picture_id IS NOT NULL AND p.boulder_id IS NULL
        ORDER BY b.created_at, b.id
        """
    ).fetchall()


def file_name(content: bytes, ext: str) -> str:
    """File name of a photo: the start of its SHA-256, so identical images
    share one file.

    >>> file_name(b"img", "jpg")
    'b29814cf5792e684cd75.jpg'
    """
    return f"{hashlib.sha256(content).hexdigest()[:20]}.{ext}"


def save_photo(
    conn: sqlite3.Connection,
    photo_dir: Path,
    boulder_id: str,
    picture_id: str,
    ext: str,
    content: bytes,
    url: str,
    resolution: str,
) -> Path:
    """Write the file (unless an identical one exists), then record it in
    ``photos``; return the file's path.

    The file is written under a temporary name and renamed, so an interrupted
    run never leaves a truncated photo behind a ``photos`` row.
    """
    photo_dir.mkdir(parents=True, exist_ok=True)
    path = photo_dir / file_name(content, ext)
    if not path.exists():
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(content)
        tmp.replace(path)
    conn.execute(
        """
        INSERT INTO photos (boulder_id, picture_id, path, source_url, resolution,
                            bytes, sha256, downloaded_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (boulder_id) DO UPDATE SET
            picture_id = excluded.picture_id, path = excluded.path,
            source_url = excluded.source_url, resolution = excluded.resolution,
            bytes = excluded.bytes, sha256 = excluded.sha256,
            downloaded_at = excluded.downloaded_at
        """,
        (
            boulder_id,
            picture_id,
            path.name,
            url,
            resolution,
            len(content),
            hashlib.sha256(content).hexdigest(),
            db.now_utc(),
        ),
    )
    return path


def download_photos(
    conn: sqlite3.Connection,
    photo_dir: Path = PHOTO_DIR,
    limit: int | None = None,
    delay: float = DELAY,
    fetch: Callable[[str, str, httpx.Client], tuple[bytes, str, str]] = fetch_picture,
    on_photo: Callable[[], object] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> PhotoReport:
    """Download the photos listed by :func:`missing_photos` (at most ``limit``).

    A photo that cannot be found (HTTP error) is reported and skipped; it is
    tried again on the next run. After :data:`MAX_NETWORK_FAILURES` network
    failures in a row, the run stops. Each photo is committed on its own, so
    an interrupted run keeps what it downloaded.
    """
    todo = missing_photos(conn)[:limit]
    report = PhotoReport()
    failures = 0
    with httpx.Client(timeout=60, follow_redirects=True) as client:
        for i, (boulder_id, picture_id, ext) in enumerate(todo):
            if i:
                sleep(delay)
            try:
                content, url, resolution = fetch(picture_id, ext, client)
            except httpx.HTTPStatusError as e:
                report.errors.append(
                    f"photo of `{boulder_id}`: HTTP {e.response.status_code}"
                )
                failures = 0
            except httpx.HTTPError as e:
                failures += 1
                if failures >= MAX_NETWORK_FAILURES:
                    report.remaining = len(todo) - i - 1
                    report.errors.append(
                        f"photos: {failures} network failures in a row ({e}), "
                        f"stopped with {report.remaining} left"
                    )
                    break
            else:
                failures = 0
                with conn:
                    save_photo(
                        conn,
                        photo_dir,
                        boulder_id,
                        picture_id,
                        ext,
                        content,
                        url,
                        resolution,
                    )
                report.downloaded += 1
                report.bytes += len(content)
                if resolution != "full":
                    report.only_800.append(boulder_id)
            if on_photo is not None:
                on_photo()
    return report


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB, help="database file")
    parser.add_argument("--dir", type=Path, default=PHOTO_DIR, help="photo folder")
    parser.add_argument("--limit", type=int, help="download at most this many")
    parser.add_argument(
        "--delay", type=float, default=DELAY, help="seconds between downloads"
    )
    args = parser.parse_args()

    conn = db.connect(args.db)
    todo = len(missing_photos(conn)[: args.limit])
    with progress_bar("Photos", todo) as bar:
        report = download_photos(
            conn, args.dir, args.limit, args.delay, on_photo=lambda: bar.update(1)
        )
    print(
        f"{report.downloaded} photos downloaded ({report.bytes / 1e6:.0f} MB), "
        f"{len(report.only_800)} only at 800 px, {len(report.errors)} errors."
    )
    for error in report.errors:
        print(f"- {error}")


if __name__ == "__main__":
    main()
