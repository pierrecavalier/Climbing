"""Weekly update of the database, with a Markdown report.

Usage::

    uv run climbing-update            # writes logs/<date>_<time>.md

What one run does:

1. fetches every Arkose bouldering gym and its **open** boulders
   (:mod:`climbing.database.pull`); a gym that fails is retried after the others, up
   to :data:`GYM_RETRIES` times (:func:`fetch_all_open`);
2. **new boulders** are added to the database;
3. boulders that are **open in the database but no longer listed** are fetched
   one by one by id: if Arkose says they are closed, their final values are
   stored and they become **frozen** (never updated again);
4. **other open boulders** are updated and each change is classified
   (:data:`climbing.database.db.PROGRESS_FIELDS`, :data:`~climbing.database.db.GRADE_FIELDS`,
   :data:`~climbing.database.db.STABLE_FIELDS`):

   - progress (sends, flashes, likes, 7-day score): counted, not listed;
   - grade revisions: listed;
   - changes to fields that should never change: listed as anomalies;

5. the **photos** not downloaded yet (new boulders) are saved to
   ``data/photos/`` (:func:`add_photos`, :mod:`climbing.database.photos`); a
   photo that cannot be fetched is listed as an error;
6. the database is backed up first (``data/backups/``, one per week kept, see
   :func:`backups_to_delete`), then a
   report is written to ``logs/`` (Markdown: readable as text, rendered by
   VS Code), with a "watch list" for things worth a look: a boulder flagged
   ``girly``, or new boulders on a wall whose profile code is unknown or only
   a hypothesis;
7. if the report needs a look (errors, unexpected changes, watch list, gym
   configuration changes, unlisted boulders) or the run failed, a **Windows
   notification** says so; clicking it opens the report (:func:`notify`,
   disabled with ``--no-notify``).

The logic (:func:`apply_update`) is separated from the network (:func:`update`)
so it can be tested offline.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from climbing.arkose.client import (
    NETWORK_ERRORS,
    fetch_boulders_by_id,
    fetch_gyms,
    fetch_open_boulders,
)
from climbing.arkose.wall_profiles import WALL_PROFILES
from climbing.database import db, photos
from climbing.database.pull import progress_bar

#: Backups of the database taken before each run, and how many to keep.
BACKUP_DIR = Path("data/backups")
#: Backup rotation: the newest :data:`BACKUPS_RECENT` copies are kept, plus
#: the first copy of each of the last :data:`BACKUPS_WEEKS` weeks.
BACKUPS_RECENT = 2
BACKUPS_WEEKS = 8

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
    gym_changes: list[dict] = field(default_factory=list)
    retried: list[str] = field(default_factory=list)
    confirmed: int = 0
    auto_suggestions: int = 0
    progressed: int = 0
    new_sends: int = 0
    photos: int = 0
    photos_bytes: int = 0
    photos_only_800: int = 0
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
            f"| provisional grades confirmed | {self.confirmed} |",
            f"| grade changes (colour or sub-grade) | {len(self.grade_changes)} |",
            f"| new or changed auto-grading suggestions | {self.auto_suggestions} |",
            f"| boulders with new sends | {self.progressed} (+{self.new_sends} sends) |",
            f"| boulders with unexpected changes | {len(self.anomalies)} |",
            f"| no longer listed, not closed | {len(self.unlisted)} |",
            f"| gyms with configuration changes | {len(self.gym_changes)} |",
            (
                f"| photos downloaded | {self.photos} "
                f"({self.photos_bytes / 1e6:.0f} MB, "
                f"{self.photos_only_800} only at 800 px) |"
            ),
            f"| errors | {len(self.errors)} |",
            f"| gyms fetched only on a retry | {', '.join(self.retried) or 0} |",
            "",
        ]

        def section(title: str, items: list[str]) -> None:
            out.extend([f"## {title} ({len(items)})", ""])
            out.extend(items or ["_none_"])
            out.append("")

        section("Errors", [f"- {e}" for e in self.errors])
        section("Watch list", [f"- {w}" for w in self.watch])
        section(
            "Gym configuration changes",
            [
                f"- {g['gym_name']}: new gym"
                if g["changes"] is None
                else f"- {g['gym_name']}:\n"
                + "\n".join(f"  - {c}" for c in g["changes"])
                for g in self.gym_changes
            ],
        )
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
            "Grade changes",
            [
                f"- {g['gym_name']}, sector {g['zone']}: {g['before']} → "
                f"**{g['after']}**"
                + (
                    f" (auto-grading suggested {g['suggested']}/5)"
                    if g["suggested"]
                    else ""
                )
                + f" (`{g['id']}`)"
                for g in self.grade_changes
            ],
        )
        section(
            "Unexpected changes",
            [
                f"- {a['gym_name']} `{a['id']}`: "
                + ", ".join(
                    f"{k} {old!r} → {new!r}" for k, (old, new) in a["fields"].items()
                )
                for a in self.anomalies
            ],
        )
        section(
            "No longer listed but not closed",
            [f"- {u['gym_name']} `{u['id']}`: {u['reason']}" for u in self.unlisted],
        )
        out.append(f"_Finished at {self.finished_at[:19].replace('T', ' ')} UTC._")
        return "\n".join(out) + "\n"


def _grade(gym: dict, level, sub_grade) -> str:
    """Readable grade, e.g. ``"rouge 3/5"``."""
    name = gym.get("labels", {}).get(str(level), f"level {level}")
    return f"{name} {sub_grade}/5"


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
        Gym documents (from :func:`climbing.arkose.client.fetch_gyms`).
    open_by_gym
        ``gym slug -> {boulder id: document}`` of the boulders currently open.
    fetch_by_id
        Function fetching boulders by id, used for boulders that left the open
        list (in production :func:`climbing.arkose.client.fetch_boulders_by_id`).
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
            changes = db.upsert_gym(conn, gym, fetched_at)
            if changes is None or changes:
                report.gym_changes.append(
                    {"gym_name": gym.get("name"), "changes": changes}
                )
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
                    gym, doc.get("initialLabel"), doc.get("initialGrade")
                ),
                "final": _grade(gym, doc.get("label"), doc.get("grade")),
                "sends": doc.get("sentsCount"),
                "days": _days(
                    db.ejson_date(doc.get("createdAt")),
                    db.ejson_date(doc.get("closedAt")),
                ),
            }
        )

    ch = change.changes
    if ch.get("auto_sub_grade", (None, None))[1] is not None:
        report.auto_suggestions += 1
    # A provisional grade becoming final is counted, not listed.
    if "temp_grade" in ch and ch["temp_grade"][0] and not ch["temp_grade"][1]:
        report.confirmed += 1
    # Only an actual change of colour or sub-grade is listed.
    if "level" in ch or "sub_grade" in ch:
        before = _grade(
            gym,
            ch["level"][0] if "level" in ch else doc.get("label"),
            ch["sub_grade"][0] if "sub_grade" in ch else doc.get("grade"),
        )
        report.grade_changes.append(
            {
                "id": bid,
                "gym_name": name,
                "zone": zone,
                "before": before,
                "after": _grade(gym, doc.get("label"), doc.get("grade")),
                "suggested": doc.get("autoGrade"),
            }
        )
    # Unexpected changes: one entry per boulder, listing every field that moved.
    moved = {k: ch[k] for k in db.STABLE_FIELDS if k in ch}
    if moved:
        report.anomalies.append({"id": bid, "gym_name": name, "fields": moved})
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
    progress: bool = False,
) -> Report:
    """Fetch everything from Arkose and apply one update (network side).

    ``gyms`` can be passed if already fetched (see :func:`wait_for_network`).
    ``progress`` shows progress bars instead of one line per gym.
    """
    fetched_at = db.now_utc()
    if gyms is None:
        gyms = fetch_gyms()

    def fetch_gym(gym: dict) -> dict[str, dict]:
        expected = (gym.get("bouldersCounts") or {}).get("0")
        with progress_bar(gym["name"], expected, progress) as bar:
            docs = fetch_open_boulders(
                gym["slug"], expected, on_boulder=lambda: bar.update(1)
            )
            bar.total = len(docs)
            bar.refresh()
        if not progress:
            log(f"{gym['name']:32} {len(docs):4} open boulders")
        return docs

    open_by_gym, errors, retried = fetch_all_open(gyms, fetch_gym, delay, log=log)

    def fetch_closed(ids: list[str]) -> dict[str, dict]:
        def once() -> dict[str, dict]:
            with progress_bar("Unlisted boulders (by id)", len(ids), progress) as bar:
                return fetch_boulders_by_id(ids, on_boulder=lambda: bar.update(1))

        try:
            return once()
        except NETWORK_ERRORS as e:  # one more try, then apply_update reports it
            log(f"unlisted boulders: {e}, retrying in {RETRY_PAUSE:.0f} s")
            time.sleep(RETRY_PAUSE)
            return once()

    report = apply_update(conn, gyms, open_by_gym, fetch_closed, fetched_at, setter_key)
    report.errors[:0] = errors
    report.retried = retried
    return report


#: Extra rounds for gyms whose boulders could not be fetched, and the pause
#: before each round (a network glitch or a busy server usually passes).
GYM_RETRIES = 2
RETRY_PAUSE = 60.0


def fetch_all_open(
    gyms: list[dict],
    fetch_gym: Callable[[dict], dict[str, dict]],
    delay: float = 3.0,
    retries: int = GYM_RETRIES,
    pause: float = RETRY_PAUSE,
    log=print,
    sleep: Callable[[float], object] = time.sleep,
) -> tuple[dict[str, dict[str, dict]], list[str], list[str]]:
    """Fetch the open boulders of every gym, retrying the gyms that failed.

    Failed gyms are retried after all the others, up to ``retries`` more
    rounds, ``pause`` seconds apart. A gym that still fails is left out:
    :func:`apply_update` leaves its boulders alone until next week.

    Returns ``(open_by_gym, errors, retried)``: the boulders of each fetched
    gym, one error per gym that failed every attempt, and the names of the
    gyms that only succeeded on a retry.
    """
    open_by_gym: dict[str, dict[str, dict]] = {}
    last_error: dict[str, Exception] = {}
    pending = list(gyms)
    for attempt in range(1 + retries):
        if attempt:
            log(f"retrying {len(pending)} gym(s) in {pause:.0f} s")
            sleep(pause)
        failed = []
        for i, gym in enumerate(pending):
            if i:
                sleep(delay)
            try:
                open_by_gym[gym["slug"]] = fetch_gym(gym)
            except NETWORK_ERRORS as e:  # skip this gym for now, keep the others
                log(f"{gym['name']:32} ERROR {e}")
                last_error[gym["slug"]] = e
                failed.append(gym)
        pending = failed
        if not pending:
            break
    errors = [
        f"{g['slug']}: {last_error[g['slug']]} ({1 + retries} attempts)"
        for g in pending
    ]
    retried = [g["name"] for g in gyms if g["slug"] in last_error and g not in pending]
    return open_by_gym, errors, retried


def backups_to_delete(
    names: list[str], recent: int = BACKUPS_RECENT, weeks: int = BACKUPS_WEEKS
) -> list[str]:
    """Choose which backups to delete, from their file names.

    Keeps the ``recent`` newest copies (a manual run that goes wrong can be
    undone) and, for each of the last ``weeks`` ISO weeks that have a backup,
    the **first** copy of the week: the state before that week's update. So
    running the update by hand several times cannot push older weeks out.
    Names that are not ``climbing-YYYY-MM-DD_HHMM.db`` are left alone.

    >>> names = ["climbing-2026-11-23_0800.db", "climbing-2026-11-27_1049.db",
    ...          "climbing-2026-11-27_1110.db", "climbing-2026-11-27_1426.db"]
    >>> backups_to_delete(names, recent=2, weeks=8)
    ['climbing-2026-11-27_1049.db']
    """
    dated = []
    for name in names:
        try:
            when = datetime.strptime(name, "climbing-%Y-%m-%d_%H%M.db")
        except ValueError:
            continue
        dated.append((when, name))
    dated.sort()
    keep = {name for _, name in dated[-recent:]} if recent > 0 else set()
    first_of_week: dict[tuple[int, int], str] = {}
    for when, name in dated:
        first_of_week.setdefault(when.isocalendar()[:2], name)
    keep.update(first_of_week[w] for w in sorted(first_of_week)[-weeks:])
    return [name for _, name in dated if name not in keep]


def backup(db_path: Path, backup_dir: Path = BACKUP_DIR) -> Path | None:
    """Copy the database before an update, then rotate the copies
    (:func:`backups_to_delete`).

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
    for name in backups_to_delete([p.name for p in backup_dir.glob("climbing-*.db")]):
        (backup_dir / name).unlink()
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


def attention(report: Report) -> list[str]:
    """What in a report deserves a notification, e.g. ``["2 errors"]``.

    Errors, unexpected changes, the watch list, gym configuration changes and
    boulders that left the list without being closed. Empty for a normal week.
    """
    counts = [
        (len(report.errors), "error"),
        (len(report.anomalies), "unexpected change"),
        (len(report.watch), "watch-list item"),
        (len(report.gym_changes), "gym configuration change"),
        (len(report.unlisted), "unlisted boulder"),
    ]
    return [f"{n} {what}{'s' if n > 1 else ''}" for n, what in counts if n]


#: AppUserModelID the notifications are shown under: Windows PowerShell's, which
#: is registered on every Windows, so no setup is needed.
TOAST_APP_ID = (
    r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
)

_TOAST_SCRIPT = """
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:CLIMBING_TOAST_XML)
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:CLIMBING_TOAST_APP).Show($toast)
"""


def notify(title: str, text: str, open_path: Path | None = None) -> bool:
    """Show a Windows notification; clicking it opens ``open_path``.

    Uses the WinRT toast API through PowerShell, so it needs no extra package.
    Never raises: returns ``False`` if the notification could not be shown
    (other OS, PowerShell missing…), so the update itself never fails for it.
    """
    if sys.platform != "win32":
        return False
    launch = (
        f' activationType="protocol" launch="{escape(open_path.resolve().as_uri())}"'
        if open_path
        else ""
    )
    xml = (
        f"<toast{launch}><visual><binding template='ToastGeneric'>"
        f"<text>{escape(title)}</text><text>{escape(text)}</text>"
        "</binding></visual></toast>"
    )
    env = {**os.environ, "CLIMBING_TOAST_XML": xml, "CLIMBING_TOAST_APP": TOAST_APP_ID}
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _TOAST_SCRIPT],
            env=env,
            check=True,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def add_photos(report: Report, conn, photo_dir: Path, **kwargs) -> None:
    """Download the photos still missing (new boulders) and add the outcome
    to ``report``. ``kwargs`` go to :func:`climbing.database.photos.download_photos`.
    """
    todo = len(photos.missing_photos(conn))
    with progress_bar("Photos", todo) as bar:
        result = photos.download_photos(
            conn, photo_dir, on_photo=lambda: bar.update(1), **kwargs
        )
    report.photos = result.downloaded
    report.photos_bytes = result.bytes
    report.photos_only_800 = len(result.only_800)
    report.errors.extend(result.errors)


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
    parser.add_argument(
        "--photos", type=Path, default=photos.PHOTO_DIR, help="photo folder"
    )
    parser.add_argument(
        "--no-notify",
        action="store_true",
        help="no Windows notification (by default, one is shown when the report "
        "needs a look)",
    )
    args = parser.parse_args()

    args.logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    report_path = args.logs / f"{stamp}.md"
    try:
        gyms = wait_for_network()
        backup(args.db)
        conn = db.connect(args.db)
        report = update(
            conn, gyms, args.delay, db.load_or_create_key(args.key), progress=True
        )
        add_photos(report, conn, args.photos)
    except Exception as e:  # noqa: BLE001 - always leave a report, whatever failed
        report_path.write_text(
            f"# Climbing database update, {stamp}\n\n**Failed:** {e}\n",
            encoding="utf-8",
        )
        print(f"Update failed: {e} (see {report_path})")
        if not args.no_notify:
            notify("Climbing update failed", str(e)[:200], report_path)
        sys.exit(1)
    report_path.write_text(report.to_markdown(), encoding="utf-8")
    summary = (
        f"{len(report.added)} added, {len(report.closed)} closed, "
        f"{len(report.grade_changes)} grade revisions"
    )
    print(
        f"\n{summary}, {len(report.anomalies)} unexpected changes, "
        f"{len(report.errors)} errors. Report: {report_path}"
    )
    needs_look = attention(report)
    if needs_look and not args.no_notify:
        notify(
            "Climbing update: " + ", ".join(needs_look),
            f"{summary}. Click to open the report.",
            report_path,
        )
    sys.exit(1 if report.errors else 0)


if __name__ == "__main__":
    main()
