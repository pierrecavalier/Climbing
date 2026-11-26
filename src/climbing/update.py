"""Weekly update of the database, with a Markdown report.

Usage::

    uv run python -m climbing.update            # writes logs/<date>_<time>.md

What one run does:

1. fetches every Arkose bouldering gym and its **open** boulders
   (:mod:`climbing.pull`);
2. **new boulders** are added to the database;
3. boulders that are **open in the database but no longer listed** are fetched
   one by one by id: if Arkose says they are closed, their final values are
   stored and they become **frozen** (never updated again);
4. **other open boulders** are updated and each change is classified
   (:data:`climbing.db.PROGRESS_FIELDS`, :data:`~climbing.db.GRADE_FIELDS`,
   :data:`~climbing.db.STABLE_FIELDS`):

   - progress (sends, flashes, likes, 7-day score): counted, not listed;
   - grade revisions: listed;
   - changes to fields that should never change: listed as anomalies;

5. the database is backed up first (``data/backups/``, last 4 kept), then a
   report is written to ``logs/`` (Markdown: readable as text, rendered by
   VS Code), with a "watch list" for things worth a look: a boulder flagged
   ``girly``, or new boulders on a wall whose profile code is unknown or only
   a hypothesis.

The logic (:func:`apply_update`) is separated from the network (:func:`update`)
so it can be tested offline.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from websockets.exceptions import WebSocketException

from climbing import db
from climbing.pull import fetch_boulders_by_id, fetch_gyms, fetch_open_boulders
from climbing.wall_profiles import WALL_PROFILES

#: Errors that mean "Arkose could not be reached or refused a request".
NETWORK_ERRORS = (OSError, TimeoutError, RuntimeError, WebSocketException)

#: Backups of the database taken before each run, and how many to keep.
BACKUP_DIR = Path("data/backups")
BACKUPS_KEPT = 4

#: Default folder for the reports, git-ignored because they contain Arkose data.
DEFAULT_LOG_DIR = Path("logs")


@dataclass
class Report:
    """Everything a run did, rendered by :meth:`to_markdown`."""

    started_at: str
    finished_at: str = ""
    gyms: int = 0
    open_fetched: int = 0
    added: list[dict] = field(default_factory=list)
    closed: list[dict] = field(default_factory=list)
    grade_changes: list[dict] = field(default_factory=list)
    anomalies: list[dict] = field(default_factory=list)
    unlisted: list[dict] = field(default_factory=list)
    progressed: int = 0
    new_sends: int = 0
    watch: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_markdown(self) -> str:
        """Render the report as Markdown."""
        out = [
            f"# Climbing database update, {self.started_at[:16].replace('T', ' ')} UTC",
            "",
            "| | |",
            "|---|---|",
            f"| gyms | {self.gyms} |",
            f"| open boulders fetched | {self.open_fetched} |",
            f"| **added** | **{len(self.added)}** |",
            f"| **closed** | **{len(self.closed)}** |",
            f"| grade revisions | {len(self.grade_changes)} |",
            f"| boulders with new sends | {self.progressed} (+{self.new_sends} sends) |",
            f"| unexpected changes | {len(self.anomalies)} |",
            f"| no longer listed, not closed | {len(self.unlisted)} |",
            f"| errors | {len(self.errors)} |",
            "",
        ]

        def section(title: str, items: list[str]) -> None:
            out.extend([f"## {title} ({len(items)})", ""])
            out.extend(items or ["_none_"])
            out.append("")

        section("Errors", [f"- {e}" for e in self.errors])
        section("Watch list", [f"- {w}" for w in self.watch])
        section(
            "Added",
            [
                f"- {a['gym_name']}, sector {a['zone']}, n°{a['number']}: "
                f"{a['level_name']} {a['sub_grade']}/5 (`{a['id']}`)"
                for a in self.added
            ],
        )
        section(
            "Closed",
            [
                f"- {c['gym_name']}, sector {c['zone']}: {c['initial']} → "
                f"**{c['final']}**, {c['sends']} sends, open {c['days']} days "
                f"(`{c['id']}`)"
                for c in self.closed
            ],
        )
        section(
            "Grade revisions",
            [
                f"- {g['gym_name']}, sector {g['zone']}: {g['before']} → "
                f"**{g['after']}** (`{g['id']}`)"
                for g in self.grade_changes
            ],
        )
        section(
            "Unexpected changes",
            [
                f"- {a['gym_name']} `{a['id']}`: {a['field']}: {a['old']!r} → {a['new']!r}"
                for a in self.anomalies
            ],
        )
        section(
            "No longer listed but not closed",
            [f"- {u['gym_name']} `{u['id']}`: {u['reason']}" for u in self.unlisted],
        )
        out.append(f"_Finished at {self.finished_at[:19].replace('T', ' ')} UTC._")
        return "\n".join(out) + "\n"


def _grade(gym: dict, level, sub_grade, temp) -> str:
    """Readable grade, e.g. ``"rouge 3/5 (provisional)"``."""
    name = gym.get("labels", {}).get(str(level), f"level {level}")
    return f"{name} {sub_grade}/5" + (" (provisional)" if temp else "")


def _days(start: str | None, end: str | None) -> str:
    if not start or not end:
        return "?"
    return str((datetime.fromisoformat(end) - datetime.fromisoformat(start)).days)


def apply_update(
    conn,
    gyms: list[dict],
    open_by_gym: dict[str, dict[str, dict]],
    fetch_by_id: Callable[[list[str]], dict[str, dict]],
    fetched_at: str,
    setter_key: bytes | None = None,
) -> Report:
    """Apply one update to ``conn`` and return what happened.

    Parameters
    ----------
    gyms
        Gym documents (from :func:`climbing.pull.fetch_gyms`).
    open_by_gym
        ``gym slug -> {boulder id: document}`` of the boulders currently open.
    fetch_by_id
        Function fetching boulders by id, used for boulders that left the open
        list (in production :func:`climbing.pull.fetch_boulders_by_id`).
    """
    report = Report(started_at=fetched_at, gyms=len(gyms))
    gym_by_slug = {g["slug"]: g for g in gyms}
    disappeared: dict[str, str] = {}  # boulder id -> gym slug

    for gym in gyms:
        slug = gym["slug"]
        open_docs = open_by_gym.get(slug)
        if open_docs is None:
            continue  # this gym could not be fetched: leave its boulders alone
        known_open = {
            bid
            for (bid,) in conn.execute(
                "SELECT id FROM boulders WHERE gym = ? AND is_closed = 0", (slug,)
            )
        }
        with conn:
            db.upsert_gym(conn, gym, fetched_at)
            for bid, doc in open_docs.items():
                change = db.upsert_boulder(conn, bid, doc, gym, fetched_at, setter_key)
                _record(report, change, bid, doc, gym)
        report.open_fetched += len(open_docs)
        for bid in known_open - set(open_docs):
            disappeared[bid] = slug

    if disappeared:
        fetch_failed = False
        try:
            final_docs = fetch_by_id(sorted(disappeared))
        except NETWORK_ERRORS as e:  # they stay open, retried next run
            report.errors.append(
                f"could not fetch {len(disappeared)} unlisted boulders: {e}"
            )
            final_docs, fetch_failed = {}, True
        with conn:
            for bid, slug in sorted(disappeared.items()):
                gym = gym_by_slug[slug]
                final = final_docs.get(bid)
                if final is None:
                    if not fetch_failed:
                        report.unlisted.append(
                            {
                                "id": bid,
                                "gym_name": gym.get("name"),
                                "reason": "not found by id (deleted?)",
                            }
                        )
                    continue
                change = db.upsert_boulder(
                    conn, bid, final, gym, fetched_at, setter_key
                )
                if change.status != "closed":
                    report.unlisted.append(
                        {
                            "id": bid,
                            "gym_name": gym.get("name"),
                            "reason": "still open according to Arkose (hidden?)",
                        }
                    )
                _record(report, change, bid, final, gym)

    report.finished_at = db.now_utc()
    return report


def _record(
    report: Report, change: db.BoulderChange, bid: str, doc: dict, gym: dict
) -> None:
    """Add one boulder's outcome to the report."""
    name = gym.get("name", gym.get("slug"))
    zone = doc.get("zone")
    if doc.get("girly"):
        report.watch.append(f"`{bid}` ({name}, sector {zone}) has `girly: true`")

    if change.status == "added":
        report.added.append(
            {
                "id": bid,
                "gym_name": name,
                "zone": zone,
                "number": doc.get("boulderNum"),
                "level_name": gym.get("labels", {}).get(str(doc.get("label")), "?"),
                "sub_grade": doc.get("grade"),
            }
        )
        codes = (gym.get("zoneProfiles") or {}).get(str(zone), [])
        odd = [
            c
            for c in codes
            if c not in WALL_PROFILES or WALL_PROFILES[c].confidence == "hypothesis"
        ]
        if odd:
            report.watch.append(
                f"new boulder `{bid}` on {name} sector {zone}, wall codes {codes} "
                f"(unknown or hypothesis: {odd})"
            )
        return

    if change.status == "closed":
        report.closed.append(
            {
                "id": bid,
                "gym_name": name,
                "zone": zone,
                "initial": _grade(
                    gym, doc.get("initialLabel"), doc.get("initialGrade"), False
                ),
                "final": _grade(
                    gym, doc.get("label"), doc.get("grade"), doc.get("tempGrade")
                ),
                "sends": doc.get("sentsCount"),
                "days": _days(
                    db.ejson_date(doc.get("createdAt")),
                    db.ejson_date(doc.get("closedAt")),
                ),
            }
        )

    ch = change.changes
    if any(k in ch for k in ("level", "sub_grade", "temp_grade")):
        old = {
            k: ch[k][0] if k in ch else None
            for k in ("level", "sub_grade", "temp_grade")
        }
        before = _grade(
            gym,
            old["level"] if "level" in ch else doc.get("label"),
            old["sub_grade"] if "sub_grade" in ch else doc.get("grade"),
            old["temp_grade"] if "temp_grade" in ch else doc.get("tempGrade"),
        )
        after = _grade(gym, doc.get("label"), doc.get("grade"), doc.get("tempGrade"))
        report.grade_changes.append(
            {
                "id": bid,
                "gym_name": name,
                "zone": zone,
                "before": before,
                "after": after,
            }
        )
    for k in db.STABLE_FIELDS:
        if k in ch:
            report.anomalies.append(
                {
                    "id": bid,
                    "gym_name": name,
                    "field": k,
                    "old": ch[k][0],
                    "new": ch[k][1],
                }
            )
    if "sents_count" in ch:
        old_s, new_s = ch["sents_count"]
        report.progressed += 1
        report.new_sends += (new_s or 0) - (old_s or 0)


def update(
    conn,
    gyms: list[dict] | None = None,
    delay: float = 3.0,
    setter_key: bytes | None = None,
    log=print,
) -> Report:
    """Fetch everything from Arkose and apply one update (network side).

    ``gyms`` can be passed if already fetched (see :func:`wait_for_network`).
    """
    fetched_at = db.now_utc()
    if gyms is None:
        gyms = fetch_gyms()
    open_by_gym: dict[str, dict[str, dict]] = {}
    errors = []
    for i, gym in enumerate(gyms):
        if i:
            time.sleep(delay)
        try:
            expected = (gym.get("bouldersCounts") or {}).get("0")
            open_by_gym[gym["slug"]] = fetch_open_boulders(gym["slug"], expected)
            log(f"{gym['name']:32} {len(open_by_gym[gym['slug']]):4} open boulders")
        except NETWORK_ERRORS as e:  # skip this gym, keep the others
            errors.append(f"{gym['slug']}: {e}")
            log(f"{gym['name']:32} ERROR {e}")
    report = apply_update(
        conn, gyms, open_by_gym, fetch_boulders_by_id, fetched_at, setter_key
    )
    report.errors[:0] = errors
    return report


def backup(
    db_path: Path, backup_dir: Path = BACKUP_DIR, keep: int = BACKUPS_KEPT
) -> Path | None:
    """Copy the database before an update, keeping only the ``keep`` newest copies.

    Uses SQLite's backup API, which gives a consistent copy even if the file
    is open elsewhere.
    """
    if not db_path.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"climbing-{datetime.now():%Y-%m-%d_%H%M}.db"
    src, dst = sqlite3.connect(db_path), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    for old in sorted(backup_dir.glob("climbing-*.db"))[:-keep]:
        old.unlink()
    return target


def wait_for_network(attempts: int = 10, pause: float = 30.0, log=print) -> list[dict]:
    """Fetch the gyms, retrying: at logon the network may not be ready yet."""
    for attempt in range(1, attempts + 1):
        try:
            return fetch_gyms()
        except NETWORK_ERRORS as e:
            log(f"network not ready ({e}), attempt {attempt}/{attempts}")
            if attempt == attempts:
                raise
            time.sleep(pause)
    return []


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(
        description="Weekly update of the climbing database"
    )
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB, help="database file")
    parser.add_argument("--key", type=Path, default=db.DEFAULT_KEY, help="setter key")
    parser.add_argument(
        "--logs", type=Path, default=DEFAULT_LOG_DIR, help="report folder"
    )
    parser.add_argument("--delay", type=float, default=3.0, help="seconds between gyms")
    args = parser.parse_args()

    args.logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    report_path = args.logs / f"{stamp}.md"
    try:
        gyms = wait_for_network()
        backup(args.db)
        conn = db.connect(args.db)
        report = update(conn, gyms, args.delay, db.load_or_create_key(args.key))
    except Exception as e:  # noqa: BLE001 - always leave a report, whatever failed
        report_path.write_text(
            f"# Climbing database update, {stamp}\n\n**Failed:** {e}\n",
            encoding="utf-8",
        )
        print(f"Update failed: {e} (see {report_path})")
        sys.exit(1)
    report_path.write_text(report.to_markdown(), encoding="utf-8")
    print(
        f"\n{len(report.added)} added, {len(report.closed)} closed, "
        f"{len(report.grade_changes)} grade revisions, {len(report.anomalies)} "
        f"unexpected changes, {len(report.errors)} errors. Report: {report_path}"
    )
    sys.exit(1 if report.errors else 0)


if __name__ == "__main__":
    main()
