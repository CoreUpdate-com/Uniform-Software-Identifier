"""SQLite store of the dictionary.

Append-only by design: a row is never deleted when it leaves a repository
index. ``first_seen`` / ``last_seen`` say when a source listed it, so the
dictionary accumulates every version the daily runs have seen.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;

-- Observed identifiers listed by a public package index.
CREATE TABLE IF NOT EXISTS package (
    type TEXT NOT NULL, namespace TEXT NOT NULL, release TEXT NOT NULL,
    name TEXT NOT NULL, version TEXT NOT NULL,
    source TEXT, source_version TEXT, pocket TEXT, component TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    PRIMARY KEY (type, namespace, release, name, version)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS package_name ON package (name, version);
CREATE INDEX IF NOT EXISTS package_source ON package (source);

-- Updates and the build each one brings a product to (Microsoft's security update feed).
-- "slug" is the product name when the dictionary knows the product.
CREATE TABLE IF NOT EXISTS patch (
    authority TEXT NOT NULL, number TEXT NOT NULL, product TEXT NOT NULL, build TEXT NOT NULL,
    supersedes TEXT, released TEXT, slug TEXT, arch TEXT,
    PRIMARY KEY (authority, number, product)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS patch_build ON patch (slug, build);

-- Names registered on a language registry whose versions are not published in
-- bulk (pypi, npm). An identifier of these types is computed from the
-- installation record; the name is enough to recognise it.
CREATE TABLE IF NOT EXISTS pkgname (
    type TEXT NOT NULL, namespace TEXT NOT NULL, name TEXT NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    PRIMARY KEY (type, namespace, name)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS pkgname_name ON pkgname (name);

-- Windows packages of the winget community repository, every version.
CREATE TABLE IF NOT EXISTS winget (
    package_id TEXT NOT NULL, version TEXT NOT NULL, name TEXT NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    PRIMARY KEY (package_id, version)
) WITHOUT ROWID;
-- Keys an inventory can observe: MSI product and upgrade codes, package family
-- names, and winget's normalised display name and publisher.
CREATE TABLE IF NOT EXISTS winget_key (
    kind TEXT NOT NULL, key TEXT NOT NULL, package_id TEXT NOT NULL, version TEXT NOT NULL,
    PRIMARY KEY (kind, key, package_id, version)
) WITHOUT ROWID;

-- Every CPE name of the NVD dictionary and the identifier it converts to.
CREATE TABLE IF NOT EXISTS cpe (
    name TEXT PRIMARY KEY, part TEXT NOT NULL, vendor TEXT NOT NULL, product TEXT NOT NULL,
    deprecated INTEGER NOT NULL, title TEXT, usi TEXT, basis TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS cpe_pair ON cpe (vendor, product);
CREATE INDEX IF NOT EXISTS cpe_usi ON cpe (usi);

-- Provisional product names derived from the CPE dictionary.
CREATE TABLE IF NOT EXISTS product (
    slug TEXT NOT NULL, namespace TEXT NOT NULL DEFAULT '', class TEXT NOT NULL,
    label TEXT NOT NULL, vendor TEXT NOT NULL, cpe_product TEXT NOT NULL, names INTEGER NOT NULL,
    PRIMARY KEY (slug, namespace)
) WITHOUT ROWID;

-- Everything that leads to a product name. kind is "cpe" (key "vendor:product"),
-- "winget" (key: package identifier) or "name" (key: a display name reduced to
-- letters and digits). basis says which rule made the link.
CREATE TABLE IF NOT EXISTS product_alias (
    kind TEXT NOT NULL, key TEXT NOT NULL, slug TEXT NOT NULL, namespace TEXT NOT NULL DEFAULT '', basis TEXT NOT NULL,
    PRIMARY KEY (kind, key, slug, namespace)
) WITHOUT ROWID;

-- Other names of a product (registry/products/synonyms.yaml). kind is "former name"
-- (the product was renamed) or "other name". key is the name reduced to letters and digits.
CREATE TABLE IF NOT EXISTS synonym (
    key TEXT NOT NULL, slug TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL, note TEXT,
    PRIMARY KEY (key, slug)
) WITHOUT ROWID;

-- Branches (registry/products/branches.yaml): release lines that live side by side,
-- each a product of its own. "slug" is the branch, "parent" the product it is a branch of.
CREATE TABLE IF NOT EXISTS branch (
    slug TEXT PRIMARY KEY, parent TEXT NOT NULL, label TEXT NOT NULL, note TEXT
) WITHOUT ROWID;

-- The names ledger (ledger.py): the product name each source key received, kept
-- from one day to the next. kind is "cpe" (key "part:vendor:product") or
-- "winget" (key: package identifier). Rows are never deleted.
CREATE TABLE IF NOT EXISTS name_ledger (
    kind TEXT NOT NULL, key TEXT NOT NULL, namespace TEXT NOT NULL DEFAULT '', slug TEXT NOT NULL,
    first_seen TEXT NOT NULL, changed TEXT,
    PRIMARY KEY (kind, key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS name_ledger_slug ON name_ledger (slug, namespace);

-- Product names that were replaced: an identifier written with the old name leads to the new one.
-- An old name is never given to another product.
CREATE TABLE IF NOT EXISTS redirect (
    old TEXT PRIMARY KEY, new TEXT NOT NULL, date TEXT NOT NULL, note TEXT
) WITHOUT ROWID;

-- Full-text search over everything that has a name.
CREATE VIRTUAL TABLE IF NOT EXISTS label USING fts5 (text, kind UNINDEXED, ref UNINDEXED, tokenize = "unicode61 remove_diacritics 2");
"""


# Version of the layout above. A change that an existing dictionary cannot take
# with CREATE ... IF NOT EXISTS gets a new number and a step in _migrate.
SCHEMA_VERSION = 2
# Tables that only grow: a run that ends with fewer rows than it started with lost data.
APPEND_ONLY = ("package", "pkgname", "winget", "winget_key", "cpe", "patch", "name_ledger", "redirect")


class MissingDictionary(FileNotFoundError):
    """The dictionary file does not exist (it is downloaded or built with "usi sync")."""


def connect(path: Path, create: bool = True) -> sqlite3.Connection:
    if not create and not Path(path).is_file():
        raise MissingDictionary(f"no dictionary at {path}: build it with 'usi sync --db {path}', or download it from the release 'dictionary'")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA synchronous = NORMAL")
    db.executescript(SCHEMA)
    _migrate(db)
    return db


def _migrate(db: sqlite3.Connection) -> None:
    row = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    found = int(row[0]) if row else None
    if found is not None and found > SCHEMA_VERSION:
        raise RuntimeError(f"this dictionary has layout {found}; this version of usi reads up to {SCHEMA_VERSION}: update usi")
    # Version 1 (no number recorded) differs only by tables CREATE ... IF NOT EXISTS added.
    if found != SCHEMA_VERSION:
        set_meta(db, "schema_version", str(SCHEMA_VERSION))
        db.commit()


def append_only_counts(db: sqlite3.Connection) -> dict[str, int]:
    """Rows of the tables that only grow (a table an older dictionary does not have yet counts 0)."""
    present = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] if table in present else 0 for table in APPEND_ONLY}


def open_read_only(path: Path) -> sqlite3.Connection:
    """Open a dictionary without changing it: no table created, no migration (usi verify, export)."""
    if not Path(path).is_file():
        raise MissingDictionary(f"no dictionary at {path}")
    return sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True)


def set_meta(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))


def counts(db: sqlite3.Connection) -> dict:
    out = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in APPEND_ONLY + ("product",)}
    out["package_versions"] = {
        f"{t}:{ns or '-'}": n
        for t, ns, n in db.execute(
            "SELECT type, CASE WHEN type IN ('deb', 'rpm', 'apk') THEN namespace ELSE '' END, count(*) FROM package GROUP BY 1, 2 ORDER BY 1, 2"
        )
    }
    out["releases"] = {
        f"{t}:{ns}": " ".join(sorted(rels.split(","), key=lambda r: [int(x) if x.isdigit() else 0 for x in r.split(".")]))
        for t, ns, rels in db.execute(
            "SELECT type, namespace, group_concat(DISTINCT release) FROM package WHERE type IN ('deb', 'rpm', 'apk') GROUP BY 1, 2"
        )
    }
    out["names"] = dict(db.execute("SELECT type, count(*) FROM pkgname GROUP BY 1"))
    out["meta"] = dict(db.execute("SELECT key, value FROM meta"))
    return out
