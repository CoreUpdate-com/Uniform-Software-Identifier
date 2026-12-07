"""Checks that stop a daily run from publishing a damaged dictionary, or say when it is getting old.

- ``check_new_names``: a day that names far more new products than usual means
  the ledger was lost or NVD changed how it writes vendors. Report only until a
  limit is given (``usi sync --max-new-names``), then the NVD step fails.
- ``shrink``: the append-only tables never lose rows.
- ``stale``: sources whose last good reading is too old.
- ``verify``: a dictionary restored from the release is sound and not older
  than the one the last run published.
"""

from __future__ import annotations

import json
import sqlite3

from . import store

STALE_DAYS = 3


class GuardError(RuntimeError):
    """A check failed: the run must not publish what it built."""


def check_new_names(new: int, total: int, limit: int | None, log=print) -> None:
    if limit is not None and new > limit:
        raise GuardError(f"{new} new NVD pairs to name today (limit {limit}, {total} pairs in the feed): "
                         "the names ledger may be lost or NVD changed its vendor names; not written")
    if new > max(200, total // 200):
        log(f"  WARNING names: {new} new pairs to name today, far more than usual")


def shrink(before: dict[str, int], after: dict[str, int]) -> list[str]:
    return [f"{table}: {before[table]} rows before, {after.get(table, 0)} after" for table in before if after.get(table, 0) < before[table]]


def source_status(db: sqlite3.Connection) -> dict[str, dict]:
    return {key[len("source:"):]: json.loads(value) for key, value in db.execute("SELECT key, value FROM meta WHERE key LIKE 'source:%'")}


def stale(db: sqlite3.Connection, today: str, days: int = STALE_DAYS) -> dict[str, str]:
    """{source: last good day} for the sources not read successfully for more than ``days`` days."""
    import datetime

    limit = (datetime.date.fromisoformat(today) - datetime.timedelta(days=days)).isoformat()
    return {name: status.get("ok") or "never" for name, status in source_status(db).items() if (status.get("ok") or "") < limit}


def verify(db: sqlite3.Connection, previous_stats: dict | None = None) -> list[str]:
    """Problems of a restored dictionary: damaged file, older layout than this code, fewer rows than last published."""
    problems = []
    result = db.execute("PRAGMA quick_check").fetchall()
    if result != [("ok",)]:
        problems.append("damaged file: " + "; ".join(r[0] for r in result[:5]))
        return problems
    row = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone() else None
    if row and int(row[0]) > store.SCHEMA_VERSION:
        problems.append(f"layout {row[0]}, newer than this version of usi reads ({store.SCHEMA_VERSION})")
    if previous_stats:
        now = store.append_only_counts(db)
        for table, count in now.items():
            published = previous_stats.get(table)
            if isinstance(published, int) and count < published:
                problems.append(f"{table}: {count} rows, the last published dictionary had {published}")
    return problems
