"""Pull every open boulder of every Arkose bouldering gym into the database.

Usage::

    uv run python -m climbing.pull                       # all gyms
    uv run python -m climbing.pull --gym arkose/didot    # one gym (repeatable)

What it does, with few requests to Arkose's server:

1. **one** subscription to ``_gyms.info("arkose")``, which returns the full
   configuration of every Arkose gym (:func:`select_gyms` keeps the bouldering
   gyms);
2. **one** ``_boulders.list`` subscription per gym, asking for all its open
   boulders at once, with a pause between gyms (``--delay``).

Photos are **not downloaded**: only their URLs are stored. Route setters are
stored as pseudonyms, keyed by ``data/.setter_key`` (created on first run;
see :mod:`climbing.db`). Running the pull
again updates existing boulders, adds new ones and records a new snapshot of
each boulder's counters (see :mod:`climbing.db`).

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

from climbing import db
from climbing.arkose_scrapper import DDPClient

#: Sort order used by the Arkose+ app for its boulder list.
LIST_SORT = {"isClosed": 1, "createdAt": -1, "boulderNum": -1, "label": -1}


def select_gyms(gyms: list[dict]) -> list[dict]:
    """Keep the Arkose bouldering gyms among the documents of ``_gyms.info("arkose")``.

    A gym is kept if it is a direct child of ``arkose``, holds boulders
    (``appType == "boulders"``; rope gyms are ``"ropes"``), is not hidden or
    closed, and is not a contest.

    >>> select_gyms([
    ...     {"slug": "arkose/didot", "appType": "boulders", "parentGyms": ["arkose"]},
    ...     {"slug": "arkose/issy", "appType": "ropes", "parentGyms": ["arkose"]},
    ...     {"slug": "arkose/massy/2023", "appType": "boulders",
    ...      "parentGyms": ["arkose/massy"]},
    ... ])[0]["slug"]
    'arkose/didot'
    """
    kept = [
        g
        for g in gyms
        if g.get("appType") == "boulders"
        and g.get("parentGyms") == ["arkose"]
        and not g.get("hidden")
        and not g.get("closed")
        and not g.get("hasContest")
    ]
    return sorted(kept, key=lambda g: g["slug"])


def fetch_gyms() -> list[dict]:
    """Return the full configuration of every Arkose bouldering gym (one request)."""
    with DDPClient() as ddp:
        ddp.subscribe("_gyms.info", "arkose")
    return select_gyms(list(ddp.collections.get("gyms", {}).values()))


def fetch_open_boulders(gym_slug: str, expected: int | None = None) -> dict[str, dict]:
    """Return ``{boulder_id: document}`` for all open boulders of a gym.

    ``expected`` (the gym's ``bouldersCounts``) sets the page size so that one
    request is enough; a margin covers boulders added in the meantime.
    """
    limit = max(200, (expected or 0) + 50)
    with DDPClient() as ddp:
        ddp.subscribe(
            "_boulders.list",
            {"gym": gym_slug, "isClosed": None},
            LIST_SORT,
            limit,
            None,
        )
    return {
        bid: doc
        for bid, doc in ddp.collections.get("boulders", {}).items()
        if doc.get("gym") == gym_slug
    }


def fetch_boulders_by_id(ids: list[str], delay: float = 0.2) -> dict[str, dict]:
    """Fetch boulders one by one by id, open or not, over a single connection.

    Used for boulders that left the open list (probably taken down) to get
    their final state. Ids that the server does not know are simply missing
    from the result.
    """
    with DDPClient() as ddp:
        for i, bid in enumerate(ids):
            if i:
                time.sleep(delay)
            ddp.subscribe("_boulders.boulder", bid)
    found = ddp.collections.get("boulders", {})
    return {bid: found[bid] for bid in ids if bid in found}


def pull(
    conn,
    gym_slugs: list[str] | None = None,
    delay: float = 3.0,
    log=print,
    setter_key: bytes | None = None,
) -> dict[str, int]:
    """Fetch gyms and their open boulders into ``conn``; return boulders per gym.

    ``setter_key`` enables pseudonymous setters (see :mod:`climbing.db`).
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
        boulders = fetch_open_boulders(gym["slug"], expected)
        with conn:  # one transaction per gym
            db.upsert_gym(conn, gym, fetched_at)
            for bid, doc in boulders.items():
                db.upsert_boulder(conn, bid, doc, gym, fetched_at, setter_key)
        counts[gym["slug"]] = len(boulders)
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
        conn, args.gym, args.delay, setter_key=db.load_or_create_key(args.key)
    )
    total = conn.execute("SELECT COUNT(*) FROM boulders").fetchone()[0]
    print(
        f"\n{sum(counts.values())} boulders pulled from {len(counts)} gyms; "
        f"{total} boulders in {args.db}"
    )


if __name__ == "__main__":
    main()
