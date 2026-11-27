"""Pull every open boulder of every Arkose bouldering gym into the database.

Usage::

    uv run climbing-pull                       # all gyms
    uv run climbing-pull --gym arkose/didot    # one gym (repeatable)

What it does, with few requests to Arkose's server:

1. **one** subscription to ``_gyms.info("arkose")``, which returns the full
   configuration of every Arkose gym (:func:`~climbing.arkose.client.select_gyms` keeps the bouldering
   gyms);
2. **one** ``_boulders.list`` subscription per gym, asking for all its open
   boulders at once, with a pause between gyms (``--delay``).

Photos are **not downloaded**: only their URLs are stored. Route setters are
stored as pseudonyms, keyed by ``data/.setter_key`` (created on first run;
see :mod:`climbing.database.db`). Running the pull
again updates existing boulders, adds new ones and records a new snapshot of
each boulder's counters (see :mod:`climbing.database.db`).

.. note::

    The ``_boulders.list`` publication only returns **open** boulders. A
    boulder that disappears between two pulls has been taken down; it stays in
    the database with its last known data, and can be re-fetched by id later
    to get its final statistics.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from tqdm import tqdm

from climbing.arkose.client import fetch_gyms, fetch_open_boulders
from climbing.database import db


def progress_bar(label: str, total: int | None, enabled: bool = True) -> tqdm:
    """A progress bar counting boulders, with the rate in boulders per second.

    Disabled bars (``enabled=False``) print nothing, so callers can always use
    one (e.g. in tests or when the output is not a terminal).
    """
    return tqdm(
        total=total,
        desc=f"{label[:30]:30}",
        unit=" boulders",
        bar_format="{desc} |{bar:25}| {n_fmt:>4}/{total_fmt:<4} "
        "[{elapsed}, {rate_fmt}]",
        disable=not enabled,
        leave=True,
    )


def pull(
    conn,
    gym_slugs: list[str] | None = None,
    delay: float = 3.0,
    log=print,
    setter_key: bytes | None = None,
    progress: bool = False,
) -> dict[str, int]:
    """Fetch gyms and their open boulders into ``conn``; return boulders per gym.

    ``setter_key`` enables pseudonymous setters (see :mod:`climbing.database.db`).
    ``progress`` shows one progress bar per gym instead of one line per gym.
    """
    fetched_at = db.now_utc()
    gyms = fetch_gyms()
    if gym_slugs:
        gyms = [g for g in gyms if g["slug"] in gym_slugs]
        missing = set(gym_slugs) - {g["slug"] for g in gyms}
        if missing:
            log(f"Unknown or non-bouldering gyms ignored: {', '.join(sorted(missing))}")
    counts = {}
    for i, gym in enumerate(gyms):
        if i:
            time.sleep(delay)
        expected = (gym.get("bouldersCounts") or {}).get("0")
        with progress_bar(gym["name"], expected, progress) as bar:
            boulders = fetch_open_boulders(
                gym["slug"], expected, on_boulder=lambda: bar.update(1)
            )
            bar.total = len(boulders)  # the count may differ slightly
            bar.refresh()
        with conn:  # one transaction per gym
            db.upsert_gym(conn, gym, fetched_at)
            for bid, doc in boulders.items():
                db.upsert_boulder(conn, bid, doc, gym, fetched_at, setter_key)
        counts[gym["slug"]] = len(boulders)
        if not progress:
            log(f"{gym['name']:32} {len(boulders):4} boulders (expected {expected})")
    return counts


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(
        description="Pull Arkose gyms and open boulders into SQLite"
    )
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB, help="database file")
    parser.add_argument(
        "--gym", action="append", help="only this gym slug (repeatable)"
    )
    parser.add_argument(
        "--key",
        type=Path,
        default=db.DEFAULT_KEY,
        help="secret key for setter pseudonyms (created if missing)",
    )
    parser.add_argument(
        "--delay", type=float, default=3.0, help="seconds between gyms (default: 3)"
    )
    args = parser.parse_args()

    conn = db.connect(args.db)
    counts = pull(
        conn,
        args.gym,
        args.delay,
        setter_key=db.load_or_create_key(args.key),
        progress=True,
    )
    total = conn.execute("SELECT COUNT(*) FROM boulders").fetchone()[0]
    print(
        f"\n{sum(counts.values())} boulders pulled from {len(counts)} gyms; "
        f"{total} boulders in {args.db}"
    )


if __name__ == "__main__":
    main()
