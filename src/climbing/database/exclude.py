"""Leave boulders out of the training set by hand.

Usage::

    uv run climbing-exclude ID [ID ...] --reason "marked with tape"
    uv run climbing-exclude "https://plus.arkose.com/tours?b=ID" --reason "..."
    uv run climbing-exclude --list
    uv run climbing-exclude --remove ID

Some boulders do not follow the usual rules: at some events, boulders are
marked with **tape** on the wall instead of being set with holds of one
colour, so their photo and hold colour say nothing reliable about them. They
are listed in the ``excluded_boulders`` table (see
:mod:`climbing.database.db`), with the reason, and ``training_set`` leaves
them out. Their data is kept: removing them from the list brings them back.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from climbing.database import db


def boulder_id(value: str) -> str:
    """The boulder id of an id or of an Arkose+ boulder link.

    >>> boulder_id("https://plus.arkose.com/tours?b=vNhigEmgpzFdN524w")
    'vNhigEmgpzFdN524w'
    >>> boulder_id("vNhigEmgpzFdN524w")
    'vNhigEmgpzFdN524w'
    """
    query = parse_qs(urlparse(value).query)
    return query["b"][0] if "b" in query else value.strip()


def exclude(conn: sqlite3.Connection, ids: Iterable[str], reason: str) -> list[str]:
    """Exclude these boulders (an existing entry gets the new reason).

    Raises :class:`KeyError` for an id not in ``boulders``; nothing is
    excluded then.
    """
    ids = list(ids)
    known = {
        r[0]
        for r in conn.execute(
            f"SELECT id FROM boulders WHERE id IN ({','.join('?' * len(ids))})", ids
        )
    }
    if missing := [i for i in ids if i not in known]:
        raise KeyError(f"unknown boulders: {', '.join(missing)}")
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO excluded_boulders (boulder_id, reason, excluded_at)"
            " VALUES (?, ?, ?)",
            [(i, reason, db.now_utc()) for i in ids],
        )
    return ids


def include(conn: sqlite3.Connection, ids: Iterable[str]) -> int:
    """Take these boulders off the list; return how many were on it."""
    with conn:
        cursor = conn.executemany(
            "DELETE FROM excluded_boulders WHERE boulder_id = ?", [(i,) for i in ids]
        )
    return cursor.rowcount


def excluded(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The excluded boulders, with their gym, sector, number and reason."""
    conn.row_factory = sqlite3.Row
    return conn.execute(
        """
        SELECT e.boulder_id, b.gym, b.zone, b.number, b.level_name, b.hold_color,
               e.reason, e.excluded_at
        FROM excluded_boulders e JOIN boulders b ON b.id = e.boulder_id
        ORDER BY b.gym, b.zone, b.number
        """
    ).fetchall()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("boulders", nargs="*", help="boulder ids or Arkose+ links")
    parser.add_argument("--reason", help="why (required to exclude)")
    parser.add_argument("--remove", action="store_true", help="take them off the list")
    parser.add_argument(
        "--list", action="store_true", help="show the excluded boulders"
    )
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB)
    args = parser.parse_args(argv)
    conn = db.connect(args.db)
    ids = [boulder_id(b) for b in args.boulders]
    if ids and args.remove:
        print(f"{include(conn, ids)} boulders back in the training set")
    elif ids:
        if not args.reason:
            parser.error("--reason is required")
        print(f"{len(exclude(conn, ids, args.reason))} boulders excluded")
    if args.list or not ids:
        for row in excluded(conn):
            print(
                f"{row['boulder_id']}  {row['gym']} sector {row['zone']} "
                f"no. {row['number']} ({row['level_name']}, {row['hold_color']}): "
                f"{row['reason']}"
            )


if __name__ == "__main__":
    main()
