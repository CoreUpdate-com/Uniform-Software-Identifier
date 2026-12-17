"""Daily synchronisation: read the public sources and update the dictionary."""

from __future__ import annotations

import datetime
import json
import re
import time
import sqlite3
from pathlib import Path

import yaml

from .. import _paths
from ..resolve import windows
from . import guard, ledger, naming, registries, sources, store
from .cpe_names import Converter, slugify, split

ROOT = _paths.root()
DEFAULT_DB = ROOT / "out" / "usi.sqlite"
DEFAULT_CACHE = ROOT / "out" / "cache"
ALL = ("deb", "rpm", "apk", "winget", "nvd", "gem", "cargo", "pypi", "npm", "golang", "msrc")
GO_START = "2019-01-01T00:00:00Z"


def _batches(rows, size=20000):
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _packages(db: sqlite3.Connection, rows, today: str) -> int:
    total = 0
    for batch in _batches(rows):
        db.executemany(
            "INSERT INTO package (type, namespace, release, name, version, source, source_version, pocket, component, first_seen, last_seen) "
            f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{today}', '{today}') "
            "ON CONFLICT (type, namespace, release, name, version) DO UPDATE SET last_seen = excluded.last_seen",
            batch,
        )
        db.commit()
        total += len(batch)
    return total


def _versions(db: sqlite3.Connection, type_: str, pairs, today: str) -> int:
    """Versions of a registry without distributions: namespace and release are not applicable."""
    return _packages(db, ((type_, "", "", name, version, None, None, None, None) for name, version in pairs), today)


def _names(db: sqlite3.Connection, type_: str, names, today: str) -> int:
    total = 0
    for batch in _batches(names):
        rows = []
        for name in batch:
            scope, sep, rest = name.partition("/")
            rows.append((type_, scope, rest) if sep and scope.startswith("@") else (type_, "", name))
        db.executemany(
            f"INSERT INTO pkgname (type, namespace, name, first_seen, last_seen) VALUES (?, ?, ?, '{today}', '{today}') "
            "ON CONFLICT (type, namespace, name) DO UPDATE SET last_seen = excluded.last_seen",
            rows,
        )
        db.commit()
        total += len(rows)
    return total


def _golang(db: sqlite3.Connection, config: dict, today: str, log) -> None:
    """Read the next pages of the Go module index: module names only, like PyPI and npm.

    The index lists every version ever published (tens of millions); versions are
    asked from proxy.golang.org when a module is looked up. The cursor is saved
    with each batch, so a run that stops halfway resumes where it was. Reading
    stops after ``seconds_per_run``: the index server, not the writing, sets the pace.
    """
    row = db.execute("SELECT value FROM meta WHERE key = 'go_since'").fetchone()
    cursor = row[0] if row else GO_START
    deadline = time.monotonic() + float(config.get("seconds_per_run", 7200))
    names: set[tuple[str, str]] = set()
    entries = 0

    def flush() -> None:
        db.executemany(
            f"INSERT INTO pkgname (type, namespace, name, first_seen, last_seen) VALUES ('golang', ?, ?, '{today}', '{today}') "
            "ON CONFLICT (type, namespace, name) DO UPDATE SET last_seen = excluded.last_seen",
            sorted(names),
        )
        store.set_meta(db, "go_since", cursor)
        db.commit()
        names.clear()

    for path, _version, timestamp in registries.go_index(config, cursor, int(config.get("pages_per_run", 100000)), log):
        namespace, _, name = path.rpartition("/")
        names.add((namespace, name))
        cursor = timestamp
        entries += 1
        if entries % 20000 == 0:
            flush()
            if time.monotonic() > deadline:
                break
    flush()
    log(f"  golang: {entries} index entries read, index followed up to {cursor}")


def _go_names_only(db: sqlite3.Connection, log) -> None:
    """One-time move (dictionaries built before 2026-12-08): Go versions stored as packages
    become module names. Runs before the rows are counted, so the guards see the new layout."""
    if not db.execute("SELECT 1 FROM package WHERE type = 'golang' LIMIT 1").fetchone():
        return
    moved = db.execute(
        "INSERT INTO pkgname (type, namespace, name, first_seen, last_seen) "
        "SELECT 'golang', namespace, name, min(first_seen), max(last_seen) FROM package WHERE type = 'golang' GROUP BY namespace, name "
        "ON CONFLICT (type, namespace, name) DO UPDATE SET first_seen = min(first_seen, excluded.first_seen), last_seen = max(last_seen, excluded.last_seen)"
    ).rowcount
    removed = db.execute("DELETE FROM package WHERE type = 'golang'").rowcount
    db.commit()
    db.execute("VACUUM")  # the file, and the compressed release, shrink only after this
    log(f"  golang: {removed} stored versions replaced by {moved} module names (versions are asked from the Go proxy)")


_ARCH = {"x64": "x64", "arm64": "arm64", "32-bit": "x86", "itanium": "ia64"}


def microsoft_product(name: str, known: set[str]) -> tuple[str | None, str | None]:
    """(product name, architecture) for a product as Microsoft's update feed writes it:
    "Windows 11 Version 24H2 for x64-based Systems" is windows_11_24h2, x64. None when the dictionary has no such product."""
    text = name.lower()
    found = re.search(r"\bfor (x64|arm64|32-bit|itanium)", text)
    text = re.sub(r"\s*\(server core installation\)", "", text)
    text = re.sub(r"\s+for\s+.*$", "", text)
    text = text.replace(" version ", " ").replace(",", "").replace(" edition", "")
    slug = slugify(text)
    return next((c for c in (slug, "microsoft_" + slug) if c in known), None), _ARCH.get(found.group(1)) if found else None


def _msrc(db: sqlite3.Connection, config: dict, cache: Path, log) -> None:
    known = {slug for (slug,) in db.execute("SELECT slug FROM product WHERE namespace = ''")}
    rows = []
    for number, product, build, supersedes, month in sources.msrc(config, cache, log):
        slug, arch = microsoft_product(product, known)
        if supersedes and supersedes.strip().isdigit():
            supersedes = "KB" + supersedes.strip()
        rows.append(("microsoft", number, product, build, supersedes, month, slug, arch))
    db.executemany(
        "INSERT OR REPLACE INTO patch (authority, number, product, build, supersedes, released, slug, arch) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows
    )
    db.commit()
    linked = sum(1 for row in rows if row[6])
    log(f"  msrc: {len({r[1] for r in rows})} updates, {len(rows)} update/product pairs, {linked} linked to a product of the dictionary")


def _winget(db: sqlite3.Connection, config: dict, cache: Path, today: str, log) -> None:
    versions, keys = sources.winget(config, cache, log)
    db.executemany(
        f"INSERT INTO winget (package_id, version, name, first_seen, last_seen) VALUES (?, ?, ?, '{today}', '{today}') "
        "ON CONFLICT (package_id, version) DO UPDATE SET last_seen = excluded.last_seen, name = excluded.name",
        versions,
    )
    db.executemany("INSERT OR IGNORE INTO winget_key (kind, key, package_id, version) VALUES (?, ?, ?, ?)", keys)
    db.commit()


def _follow_redirects(db: sqlite3.Connection, kind: str) -> None:
    """Entries of the ledger that lead to a retired name lead to the name that replaced it."""
    for old, new in db.execute("SELECT old, new FROM redirect").fetchall():
        db.execute("UPDATE name_ledger SET slug = ? WHERE kind = ? AND slug = ? AND namespace = ''", (new, kind, old))  # never kind "retired"


NVD_SHRINK = 0.9
NAMES_HISTORY_DAYS = 30


def _record_names(db: sqlite3.Connection, today: str, source: str, counts: dict) -> None:
    """Names given today, per source, kept for 30 days (meta "names_history"): the baseline of the brake."""
    row = db.execute("SELECT value FROM meta WHERE key = 'names_history'").fetchone()
    history = json.loads(row[0]) if row else {}
    history.setdefault(today, {})[source] = counts
    keep = sorted(history)[-NAMES_HISTORY_DAYS:]
    store.set_meta(db, "names_history", json.dumps({day: history[day] for day in keep}, sort_keys=True))
    store.set_meta(db, "names_today", json.dumps(history[today], sort_keys=True))


def _nvd(db: sqlite3.Connection, config: dict, cache: Path, today: str, log, local: Path | None, registry_root: Path,
         max_new_names: int | None = None) -> None:
    # First pass: what the whole dictionary says about each (part, vendor, product) pair.
    pairs: dict[tuple[str, str, str], naming.Pair] = {}
    edges: set[tuple[tuple, tuple]] = set()
    count = 0
    for name, deprecated, _, replaced in sources.nvd_cpe(config, cache, log, local):
        fields = split(name)
        if fields is None:
            continue
        count += 1
        key = (fields["part"], fields["vendor"], fields["product"])
        pair = pairs.setdefault(key, naming.Pair())
        if deprecated:
            pair.deprecated += 1
            for other in replaced:
                target = split(other)
                if target and (target["part"], target["vendor"], target["product"]) != key:
                    edges.add((key, (target["part"], target["vendor"], target["product"])))
        else:
            pair.active += 1
            pair.tsw[fields["target_sw"] if fields["target_sw"] not in ("*", "-") else ""] += 1
        if fields["version"] not in ("*", "-"):
            pair.versions.add(fields["version"])
    overrides = yaml.safe_load((registry_root / "products" / "overrides.yaml").read_text(encoding="utf-8"))
    merges = {key: entry["product"] for entry in _synonyms(registry_root) for key in entry.get("cpe") or ()}
    decided = _decided(registry_root, overrides)
    shifted = _review(registry_root).get("version_in_product") or {}
    decided.update({key: entry["product"] for entry in _branches(registry_root) for key in entry.get("cpe") or ()})
    names = naming.assign(pairs, edges, decided, {naming.compact(w) for w in overrides.get("generic") or ()}, merges)
    routed = {(entry["of"], edition.lower()): entry["product"] for entry in _branches(registry_root) for edition in entry.get("editions") or ()}
    components = _components(registry_root)
    for (part, vendor, product), found in list(names.items()):
        rule = ((components.get(vendor) or {}).get("products") or {}).get(product)
        if rule:  # the pair is a technical component under another name
            names[(part, vendor, product)] = (None, rule if isinstance(rule, str) else rule["product"], "reviewed decision: technical component")
    # A feed much smaller than the last one read is a broken download or a broken
    # publication: reading it would make the dictionary forget nothing, but names
    # would be decided on a part of NVD. Skip it for today.
    previous = int((db.execute("SELECT value FROM meta WHERE key = 'nvd_names'").fetchone() or ["0"])[0])
    if count < NVD_SHRINK * previous:
        raise sources.SourceMissing(f"NVD feed of {count} names, against {previous} at the last reading: not read today")
    names, report = ledger.stabilise(names, ledger.load(db, "cpe"), set(ledger.redirects(db)) | ledger.retired(db))
    moved = sum(1 for _, _, basis in report["changed"].values() if basis == ledger.FOLLOWS_NVD)
    guard.check_new_names(len(report["created"]), moved, len(pairs), max_new_names, log)
    made = ledger.write(db, "cpe", report["new"], report["changed"], today, log)
    _follow_redirects(db, "winget")
    store.set_meta(db, "nvd_names", str(count))
    _record_names(db, today, "nvd", {"pairs": len(report["new"]), "created": len(report["created"]),
                                     "changed": len(report["changed"]), "redirects": made})
    converter = Converter(names, routed, components, {tuple(key.split(":", 1)) for key in shifted})
    log(f"  nvd: {count} names, {len(pairs)} vendor/product pairs, {len({(n, s) for n, s, _ in names.values()})} products")
    log(f"  names: {len(report['new'])} new pairs, {len(report['created'])} new product names, "
        f"{len(report['changed'])} moved by a decision or by NVD, {made} redirects")

    products: dict[tuple[str, str], list] = {}
    titles: dict[str, set[str]] = {}

    def rows():
        for name, deprecated, title, replaced in sources.nvd_cpe(config, cache, log, local):
            fields = split(name)
            if fields is None:
                continue
            # A name replaced by exactly one other takes its identifier. A name
            # split into several (one per architecture, for instance) keeps its own.
            targets = {converter.convert(r) for r in replaced} if deprecated else set()
            usi = targets.pop() if len(targets) == 1 else converter.convert(name)
            basis = "deprecated" if deprecated and replaced else "auto"
            if not deprecated:
                namespace, slug = converter.slug_of(fields)
                if title and namespace is None and not converter.component(fields):
                    # The title is the display name followed by the version: keep what precedes it.
                    cut = title.find(fields["version"]) if fields["version"] not in ("*", "-") else -1
                    key = naming.compact(title[:cut] if cut > 0 else title)
                    if len(key) >= 3:
                        titles.setdefault(key, set()).add(slug)
                entry = products.setdefault((slug, namespace or ""), [fields["part"], fields["vendor"], fields["product"], 0, None])
                entry[3] += 1
                if title and (entry[4] is None or len(title) < len(entry[4])):
                    entry[4] = title
            yield name, fields["part"], fields["vendor"], fields["product"], int(deprecated), title, usi, basis

    for batch in _batches(rows()):
        db.executemany(
            f"INSERT INTO cpe (name, part, vendor, product, deprecated, title, usi, basis, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{today}', '{today}') "
            "ON CONFLICT (name) DO UPDATE SET deprecated = excluded.deprecated, title = excluded.title, usi = excluded.usi, "
            "basis = excluded.basis, last_seen = excluded.last_seen",
            batch,
        )
        db.commit()
    db.execute("DELETE FROM product")
    db.executemany(
        "INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (slug, namespace, part, _label(vendor, product, slug, components), vendor, product, total)
            for (slug, namespace), (part, vendor, product, total, _title) in products.items()
        ],
    )
    # The conversion table: every NVD vendor/product pair and the product name it leads to.
    # Display names read from the NVD titles; a title shared by many products says nothing.
    db.execute("DELETE FROM product_alias WHERE kind = 'title'")
    db.executemany(
        "INSERT OR IGNORE INTO product_alias (kind, key, slug, namespace, basis) VALUES ('title', ?, ?, '', 'NVD title')",
        [(key, slug) for key, found in titles.items() if len(found) <= 2 for slug in found],
    )
    db.execute("DELETE FROM product_alias WHERE kind = 'cpe'")
    db.executemany(
        "INSERT OR IGNORE INTO product_alias (kind, key, slug, namespace, basis) VALUES ('cpe', ?, ?, ?, ?)",
        [(f"{vendor}:{product}", slug, namespace or "", basis) for (_part, vendor, product), (namespace, slug, basis) in names.items()],
    )
    db.commit()
    log(f"  nvd: {len(products)} products with at least one current name")


def _review(registry_root: Path) -> dict:
    """registry/products/review.yaml: the names review (decisions in the form of overrides.yaml, and pairs whose
    product field holds a version)."""
    path = registry_root / "products" / "review.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def _decided(registry_root: Path, overrides: dict) -> dict[str, str]:
    """Every reviewed "vendor:product" -> product name: overrides, the names review, branches. A key is decided once."""
    decided = dict(overrides.get("cpe") or {})
    review = _review(registry_root)
    for key, name in list((review.get("cpe") or {}).items()) + list((review.get("version_in_product") or {}).items()):
        if key in decided:
            raise ValueError(f"{key} is decided twice in registry/products/")
        decided[key] = name
    return decided


def reviewed_names(registry_root: Path | None = None) -> set[str]:
    """Product names a person decided in a registry file: they are stable. Every other name is provisional."""
    root = (registry_root or ROOT / "registry") / "products"
    load = lambda name: (yaml.safe_load((root / name).read_text(encoding="utf-8")) or {}) if (root / name).exists() else {}  # noqa: E731
    names = set((load("overrides.yaml").get("cpe") or {}).values())
    names |= {name for section in ("cpe", "version_in_product") for name in (load("review.yaml").get(section) or {}).values()}
    names |= {entry["product"] for entry in load("synonyms.yaml").get("synonyms") or ()}
    names |= {name for entry in load("branches.yaml").get("branches") or () for name in (entry["product"], entry.get("of")) if name}
    names |= {rule["product"] for rule in load("families.yaml").get("families") or ()}
    names |= _component_slugs({}) | {s for rules in _components(registry_root or ROOT / "registry").values() for s in _component_slugs(rules)}
    names |= {entry["to"] for entry in renamed(registry_root)}
    names |= {entry["product"] for entry in load("listed.yaml").get("products") or ()}
    return names


def renamed(registry_root: Path | None = None) -> list[dict]:
    """Provisional names replaced after review: [{from, to, date, note}]."""
    path = (registry_root or ROOT / "registry") / "products" / "renamed.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("renamed") or [] if path.exists() else []


def _components(registry_root: Path) -> dict:
    path = registry_root / "products" / "components.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("vendors") or {} if path.exists() else {}


def _component_slugs(rules: dict) -> set[str]:
    found = list((rules.get("products") or {}).values()) + list((rules.get("in_version") or {}).values())
    return {rule if isinstance(rule, str) else rule["product"] for rule in found}


def _label(vendor: str, product: str, slug: str, components: dict) -> str:
    """Words the search matches a product on. A technical component is known by its own name, not by the NVD product it was filed under."""
    if slug in _component_slugs(components.get(vendor) or {}):
        product = slug if slug.startswith(vendor) else f"{vendor} {slug}"
        return product.replace("_", " ")
    return f"{vendor} {product}".replace("_", " ")


def _apply_components(db: sqlite3.Connection, registry_root: Path, log) -> None:
    """Apply the component rules to a dictionary that is already built.

    Only the CPE names of the vendors that have rules are converted again; a full
    pass over the NVD feed gives the same result.
    """
    components = _components(registry_root)
    routed = {(entry["of"], edition.lower()): entry["product"] for entry in _branches(registry_root) for edition in entry.get("editions") or ()}
    for vendor, rules in components.items():
        slugs = dict(db.execute("SELECT key, slug FROM product_alias WHERE kind = 'cpe' AND namespace = '' AND key >= ? AND key < ?", (vendor + ":", vendor + ";")))
        names = {(part, vendor, product): (None, slugs[f"{vendor}:{product}"], "")
                 for part, product in db.execute("SELECT DISTINCT part, product FROM cpe WHERE vendor = ?", (vendor,)) if f"{vendor}:{product}" in slugs}
        converter = Converter(names, routed, {vendor: rules})
        moved: dict[str, str | None] = {}
        counts: dict[str, list] = {}
        followers = []
        for name, old, deprecated, basis in db.execute("SELECT name, usi, deprecated, basis FROM cpe WHERE vendor = ?", (vendor,)).fetchall():
            fields = split(name)
            if fields is None:
                continue
            if deprecated and basis == "deprecated":
                followers.append((name, old))  # it follows the name that replaces it
                continue
            new = converter.convert(name)
            if not deprecated:
                namespace, slug = converter.slug_of(fields)
                if namespace is None:
                    entry = counts.setdefault(slug, [fields["part"], fields["product"], 0])
                    entry[2] += 1
            if new and new != old:
                db.execute("UPDATE cpe SET usi = ? WHERE name = ?", (new, name))
                moved[old] = new if moved.get(old, new) == new else None
        for name, old in followers:
            if moved.get(old):
                db.execute("UPDATE cpe SET usi = ? WHERE name = ?", (moved[old], name))
        for product, rule in (rules.get("products") or {}).items():
            db.execute("UPDATE OR REPLACE product_alias SET slug = ?, basis = 'reviewed decision: technical component' WHERE kind = 'cpe' AND key = ? AND namespace = ''",
                       (rule if isinstance(rule, str) else rule["product"], f"{vendor}:{product}"))
            _ledger_move(db, vendor, product, rule if isinstance(rule, str) else rule["product"], datetime.date.today().isoformat(),
                         "reviewed decision: technical component", log)
        # Products of this vendor that no name leads to any more, and the components that appear.
        for (slug,) in db.execute("SELECT slug FROM product WHERE vendor = ? AND namespace = '' AND names > 0", (vendor,)).fetchall():
            if slug not in counts and not db.execute("SELECT 1 FROM product_alias WHERE kind = 'cpe' AND slug = ? AND namespace = ''", (slug,)).fetchone():
                db.execute("DELETE FROM product WHERE slug = ? AND namespace = ''", (slug,))
                db.execute("DELETE FROM product_alias WHERE slug = ? AND namespace = '' AND kind = 'title'", (slug,))
        for slug, (part, product, total) in counts.items():
            row = db.execute("SELECT vendor FROM product WHERE slug = ? AND namespace = ''", (slug,)).fetchone()
            if row is None:
                db.execute("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', ?, ?, ?, ?, ?)",
                           (slug, part, _label(vendor, product, slug, components), vendor, product, total))
            elif row[0] == vendor:
                db.execute("UPDATE product SET names = ?, label = CASE WHEN ? THEN ? ELSE label END WHERE slug = ? AND namespace = ''",
                           (total, int(slug in _component_slugs(rules)), _label(vendor, product, slug, components), slug))
            elif slug in _component_slugs(rules):
                log(f"  components: {slug!r} is already the name of a product of {row[0]}; the {vendor} component joins it")
        db.commit()
        log(f"  components: {vendor}: {sum(1 for v in moved.values() if v)} identifiers changed, {len(_component_slugs(rules))} component names")


def _component_names(db: sqlite3.Connection, registry_root: Path) -> None:
    """A technical component is found by its own name, even when NVD has no product of that name."""
    for rules in _components(registry_root).values():
        for slug in _component_slugs(rules):
            if db.execute("SELECT 1 FROM product WHERE slug = ? AND namespace = ''", (slug,)).fetchone():
                db.execute("INSERT OR IGNORE INTO product_alias (kind, key, slug, namespace, basis) VALUES ('name', ?, ?, '', 'technical component')",
                           (naming.compact(slug), slug))
    db.commit()


def _branches(registry_root: Path) -> list[dict]:
    path = registry_root / "products" / "branches.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("branches") or [] if path.exists() else []


def _store_branches(db: sqlite3.Connection, registry_root: Path, log) -> None:
    """Record the branches. A branch NVD only writes as an edition of its product
    (Firefox ESR) has no pair of its own: its product entry is created here."""
    db.execute("DELETE FROM branch")
    for entry in _branches(registry_root):
        parent = db.execute("SELECT class, label, vendor FROM product WHERE slug = ? AND namespace = ''", (entry["of"],)).fetchone()
        if parent is None:
            log(f"  branches: {entry['of']!r} is not in the dictionary, entry skipped")
            continue
        slug = entry["product"]
        listed = db.execute("SELECT count(*) FROM cpe WHERE usi = ? OR usi LIKE ?", (f"usi:-:-:-:{slug}", f"usi:-:-:-:{slug}:%")).fetchone()[0]
        db.execute(
            "INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', ?, ?, ?, ?, ?) "
            "ON CONFLICT (slug, namespace) DO UPDATE SET names = max(names, excluded.names)",
            (slug, parent[0], f"{parent[1]} {entry['label']}".lower(), parent[2], slug, max(listed, 1)),
        )
        db.execute("INSERT INTO branch (slug, parent, label, note) VALUES (?, ?, ?, ?)", (slug, entry["of"], entry["label"], entry.get("note")))
    db.commit()
    log(f"  branches: {db.execute('SELECT count(*) FROM branch').fetchone()[0]}")


def _branch_names(db: sqlite3.Connection) -> None:
    """Every name of a product followed by the branch label names the branch: "mozilla firefox esr"."""
    for slug, parent, label in db.execute("SELECT slug, parent, label FROM branch").fetchall():
        keys = [key for (key,) in db.execute("SELECT key FROM product_alias WHERE kind = 'name' AND slug = ? AND namespace = ''", (parent,))]
        for key in keys:
            branch_key = key + naming.compact(label)
            db.execute("DELETE FROM product_alias WHERE kind = 'name' AND key = ?", (branch_key,))
            db.execute("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES ('name', ?, ?, '', ?)", (branch_key, slug, f"branch {label} of {parent}"))
    db.commit()


def _listed(registry_root: Path) -> list[dict]:
    path = registry_root / "products" / "listed.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("products") or [] if path.exists() else []


def _store_listed(db: sqlite3.Connection, registry_root: Path, log) -> None:
    """Create the products no source lists (registry/products/listed.yaml). Before the
    winget packages are linked, so that a package of the same name joins the product.
    A product a source lists since keeps its entry."""
    made = 0
    for entry in _listed(registry_root):
        slug = entry["product"]
        row = db.execute("SELECT vendor FROM product WHERE slug = ? AND namespace = ''", (slug,)).fetchone()
        if row is None:
            db.execute("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', ?, ?, ?, ?, 1)",
                       (slug, entry.get("part", "a"), entry["names"][0].lower(), entry["vendor"], slug))
            made += 1
        elif (row[0] or "").lower() != entry["vendor"]:
            log(f"  listed: {slug!r} is already the name of a product of {row[0]}, entry skipped")
    db.commit()
    log(f"  listed: {made} products created, {len(_listed(registry_root))} listed")


def _listed_names(db: sqlite3.Connection, registry_root: Path) -> None:
    """The names of the listed products lead to them: a reviewed decision, over the automatic links."""
    for entry in _listed(registry_root):
        slug = entry["product"]
        row = db.execute("SELECT vendor FROM product WHERE slug = ? AND namespace = ''", (slug,)).fetchone()
        if row is None or (row[0] or "").lower() != entry["vendor"]:
            continue
        keys = {naming.compact(name) for name in entry["names"]} | {naming.compact(slug)}
        db.executemany("DELETE FROM product_alias WHERE kind = 'name' AND key = ? AND namespace = ''", [(key,) for key in keys])
        db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES ('name', ?, ?, '', 'reviewed decision: listed product')",
                       [(key, slug) for key in keys])
    db.commit()


def _synonyms(registry_root: Path) -> list[dict]:
    path = registry_root / "products" / "synonyms.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("synonyms") or [] if path.exists() else []


def _store_synonyms(db: sqlite3.Connection, registry_root: Path, log) -> None:
    """Record the other names of products, and make each of them lead to its product."""
    known = {slug for (slug,) in db.execute("SELECT slug FROM product WHERE namespace = ''")}
    db.execute("DELETE FROM synonym")
    rows = []
    for entry in _synonyms(registry_root):
        if entry["product"] not in known:
            log(f"  synonyms: product {entry['product']!r} is not in the dictionary, entry skipped")
            continue
        for kind, field in (("former name", "formerly"), ("other name", "also")):
            for name in entry.get(field) or ():
                rows.append((naming.compact(name), entry["product"], name, kind, entry.get("note")))
    db.executemany("INSERT OR REPLACE INTO synonym (key, slug, name, kind, note) VALUES (?, ?, ?, ?, ?)", rows)
    # A synonym is a reviewed decision: it replaces whatever the automatic rules said about that name.
    db.executemany("DELETE FROM product_alias WHERE kind = 'name' AND key = ?", [(row[0],) for row in rows])
    db.executemany(
        "INSERT OR IGNORE INTO product_alias (kind, key, slug, namespace, basis) VALUES ('name', ?, ?, '', ?)",
        [(key, slug, f"{kind}: {name}") for key, slug, name, kind, _ in rows],
    )
    db.commit()
    log(f"  synonyms: {len(rows)} names for {len({row[1] for row in rows})} products")


# Parts of a winget identifier that name a release channel, and the value of the qualifier "channel".
CHANNELS = {"beta": "beta", "nightly": "nightly", "developeredition": "developer", "dev": "dev", "canary": "canary",
            "insiders": "insiders", "preview": "preview", "alpha": "alpha", "earlyaccess": "early-access", "rc": "rc"}


def winget_channel(package_id: str) -> str | None:
    """The release channel a winget identifier names (``Mozilla.Firefox.Nightly.MSIX`` -> ``nightly``), if any."""
    for part in package_id.split(".")[1:]:
        found = CHANNELS.get(part.lower())
        if found:
            return found
    return None


def weak_name(slug: str) -> bool:
    """A name that says nothing: none, no Latin letter, or at most two characters."""
    return slug == "unnamed" or not re.search(r"[a-z]", slug) or len(naming.compact(slug)) <= 2


def _link_names(db: sqlite3.Connection, log, today: str = "") -> None:
    """Link winget packages and display names to product names.

    A winget package joins an existing product when its publisher and name match
    a vendor and product, or when its name alone matches a single product. A
    package that matches nothing becomes a product named after it. A package the
    names ledger knows keeps the name it received, unless a reviewed branch now
    names it.
    """
    held = ledger.load(db, "winget")
    moved = ledger.redirects(db)
    gone = ledger.retired(db)
    # A package linked to a device or a firmware held its plain name (before December 2026 devices had plain
    # names), and a package whose display name has no Latin letters got a name without meaning ("unnamed",
    # "360" for seven programs of one publisher). Such a package is linked again, without a redirect: the old
    # name led to several things or to a device. A name nobody holds any more is never given again.
    models = {namespace for (namespace,) in db.execute("SELECT DISTINCT namespace FROM name_ledger WHERE kind = 'cpe' AND namespace <> ''")}
    relinked: dict[str, tuple[str, str]] = {}
    new_entries: dict[str, tuple] = {}
    changes: dict[str, tuple] = {}
    by_vendor_product: dict[str, set[str]] = {}
    by_product: dict[str, set[str]] = {}
    for key, slug in db.execute("SELECT key, slug FROM product_alias WHERE kind = 'cpe' AND namespace = ''"):
        vendor, _, product = key.partition(":")
        by_vendor_product.setdefault(naming.compact(vendor + product), set()).add(slug)
        by_product.setdefault(naming.compact(product), set()).add(slug)
    by_title: dict[str, set[str]] = {}
    for key, slug in db.execute("SELECT key, slug FROM product_alias WHERE kind = 'title'"):
        by_title.setdefault(key, set()).add(slug)
    # Products created from winget by an earlier run are rebuilt from scratch (NVD products have names > 0).
    db.execute("DELETE FROM product WHERE names = 0")
    slugs = {slug for (slug,) in db.execute("SELECT slug FROM product WHERE namespace = ''")}
    links, names, created = [], {}, {}
    stats: dict[str, int] = {}
    slug_of: dict[str, str] = {}
    branch_of = {(parent, label.lower()): slug for slug, parent, label in db.execute("SELECT slug, parent, label FROM branch")}
    # Shortest identifiers first: "Mozilla.Firefox" is seen before its variants "Mozilla.Firefox.fr".
    for package_id, display in db.execute("SELECT package_id, max(name) FROM winget GROUP BY package_id ORDER BY length(package_id), package_id"):
        key = windows.analyze(display, "").key or display.lower()
        publisher, _, package = package_id.partition(".")
        last = package_id.rsplit(".", 1)[-1]
        # A display name without Latin letters, or reduced to two characters, names nothing: the last part of
        # the package identifier does ("360.360SE" -> 360se, "360.NamiAI" -> namiai), unless it says the same.
        if weak_name(slugify(key)) and not weak_name(slugify(last)) and naming.compact(last) != naming.compact(key):
            key = last
        elif slugify(key) == "unnamed" or not re.search(r"[a-z]", slugify(key)):
            key = last
        k_name, k_full, k_package = naming.compact(key), naming.compact(publisher + package), naming.compact(package)
        slug, basis = None, ""
        parts = package_id.split(".")
        base = next((".".join(parts[:n]) for n in range(len(parts) - 1, 1, -1) if ".".join(parts[:n]) in slug_of), None)
        for candidates, why in (
            (by_vendor_product.get(k_name), "publisher and name"), (by_vendor_product.get(k_full), "publisher and name"),
            ({slug_of[base]} if base else None, "variant of another winget package"),
            (by_title.get(k_name), "NVD title"), (by_product.get(k_name), "name"), (by_product.get(k_package), "name"),
        ):
            if not candidates:
                continue
            if len(candidates) == 1:
                slug, basis = next(iter(candidates)), why
            else:  # several products share the name: only the one that holds the plain name is safe
                plain = [s for s in candidates if naming.compact(s) in (k_name, k_package)]
                if len(plain) == 1:
                    slug, basis = plain[0], why + ", product holding the plain name"
            if slug:
                break
        if slug is None:
            slug = ledger.resolve(slugify(key), moved)
            if slug in gone:  # a name taken back is never given again
                slug = next(f"{slug}.{n}" for n in range(2, 10**6) if f"{slug}.{n}" not in gone)
            if slug in slugs:
                basis = "same name as an existing product"
            elif not naming.compact(slug) or slug == "unnamed":  # never a name that names nothing
                continue
            else:
                basis = "new product named after the winget package"
        # "Mozilla.Firefox.ESR": a part of the identifier that names a branch of the product.
        for part in parts[1:]:
            branch = branch_of.get((slug, part.lower()))
            if branch:
                slug, basis = branch, basis + ", branch named in the identifier"
                break
        known = held.get(package_id)
        if known is None:
            new_entries[package_id] = (None, slug)
        else:
            kept = ledger.resolve(known[1], moved)
            if kept != slug and (kept in gone or kept in models or (weak_name(kept) and not weak_name(slug))):
                relinked[package_id] = (kept, slug)
                basis += ", linked again (its name named a device, or nothing)"
            elif kept != slug and "branch named in the identifier" not in basis:
                slug, basis = kept, "name kept from an earlier day"
            elif kept != slug:
                changes[package_id] = ((None, kept), (None, slug), "reviewed decision: branch named in the identifier")
        if slug not in slugs:
            slugs.add(slug)
            created[slug] = (slug, "", "a", display, publisher, package, 0)
        # "Mozilla.Firefox.Nightly": the same product on another release channel. It is
        # found under the product, but its versions are not versions of the product.
        channel = winget_channel(package_id)
        if channel:
            basis += f", channel {channel}"
        stats[basis] = stats.get(basis, 0) + 1
        slug_of[package_id] = slug
        links.append((package_id, slug, basis))
        names.setdefault(k_name, set()).add(slug)
    db.executemany("INSERT OR IGNORE INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, ?, ?, ?, ?, ?, ?)", list(created.values()))
    day = today or datetime.date.today().isoformat()
    db.executemany("UPDATE name_ledger SET slug = ?, changed = ? WHERE kind = 'winget' AND key = ?", [(new, day, key) for key, (_, new) in relinked.items()])
    for old in sorted({old for old, _ in relinked.values()}):
        if not ledger.held(db, old):
            db.execute("INSERT OR IGNORE INTO name_ledger (kind, key, namespace, slug, first_seen, changed) VALUES ('retired', ?, '', ?, ?, NULL)", (old, old, day))
    if relinked:
        log(f"  winget: {len(relinked)} packages linked again (their name named a device, or nothing)")
    existing = {slug for (slug,) in db.execute("SELECT DISTINCT slug FROM name_ledger WHERE namespace = '' AND kind <> 'retired'")}
    made = ledger.write(db, "winget", new_entries, changes, today or datetime.date.today().isoformat(), log)
    _record_names(db, today or datetime.date.today().isoformat(), "winget",
                  {"pairs": len(new_entries), "created": len({s for _, s in new_entries.values() if s not in existing}),
                   "changed": len(changes), "redirects": made})
    log(f"  winget: {len(new_entries)} new packages in the names ledger, {len(changes)} moved by a decision, {made} redirects")
    db.execute("DELETE FROM product_alias WHERE kind IN ('winget', 'name')")
    db.executemany("INSERT OR IGNORE INTO product_alias (kind, key, slug, namespace, basis) VALUES ('winget', ?, ?, '', ?)", links)
    # Display-name keys: product strings and vendor + product, then winget names.
    for source, why in ((by_product, "NVD product name"), (by_vendor_product, "NVD vendor and product name"), (by_title, "NVD title")):
        for key, found in source.items():
            for slug in found:
                names.setdefault(key, set())
                db.execute("INSERT OR IGNORE INTO product_alias (kind, key, slug, namespace, basis) VALUES ('name', ?, ?, '', ?)", (key, slug, why))
    for key, found in names.items():
        for slug in found:
            db.execute("INSERT OR IGNORE INTO product_alias (kind, key, slug, namespace, basis) VALUES ('name', ?, ?, '', 'winget package name')", (key, slug))
    db.commit()
    for basis, total in sorted(stats.items(), key=lambda kv: -kv[1]):
        log(f"  winget: {total:>6} packages linked by: {basis}")


def _ledger_move(db: sqlite3.Connection, vendor: str, product: str, target: str, today: str, note: str, log) -> None:
    """A reviewed decision moved the NVD pair vendor:product (application or system) to the product target: record it in the ledger.
    A device keeps its model form."""
    keys = [ledger.cpe_key(part, vendor, product) for part in ("a", "o")]
    changed = {key: ((namespace or None, slug), (None, target), note)
               for key, namespace, slug in db.execute("SELECT key, namespace, slug FROM name_ledger WHERE kind = 'cpe' AND key IN (?, ?)", keys)
               if (namespace or None, slug) != (None, target)}
    if changed:
        ledger.write(db, "cpe", {}, changed, today, log)


def _apply_renames(db: sqlite3.Connection, registry_root: Path, log) -> None:
    """Apply registry/products/renamed.yaml: a reviewed new name for a product, the old one becoming a redirect."""
    total = 0
    for entry in renamed(registry_root):
        old, new = entry["from"], entry["to"]
        if not ledger.rename(db, old, new, str(entry.get("date") or datetime.date.today().isoformat()), entry.get("note")):
            continue
        total += 1
        prefix = f"usi:-:-:-:{old}"
        for name, usi in db.execute("SELECT name, usi FROM cpe WHERE usi = ? OR usi LIKE ? OR usi LIKE ?", (prefix, prefix + ":%", prefix + "?%")).fetchall():
            db.execute("UPDATE cpe SET usi = ? WHERE name = ?", (f"usi:-:-:-:{new}" + usi[len(prefix):], name))
        db.execute("UPDATE OR REPLACE product_alias SET slug = ? WHERE slug = ? AND namespace = ''", (new, old))
        db.execute("UPDATE OR IGNORE product SET slug = ? WHERE slug = ? AND namespace = ''", (new, old))
        db.execute("DELETE FROM product WHERE slug = ? AND namespace = ''", (old,))
        db.execute("UPDATE patch SET slug = ? WHERE slug = ?", (new, old))
    db.commit()
    if total:
        log(f"  renames: {total} reviewed renames applied")


def _apply_decisions(db: sqlite3.Connection, registry_root: Path, log, today: str = "") -> None:
    """Apply the synonym and branch files to a dictionary that is already built.

    A full pass over the NVD feed does the same; this one only touches the pairs
    the files name, so a new synonym takes seconds, not minutes.
    """
    moved = 0
    for entry in _synonyms(registry_root):
        target = entry["product"]
        for key in entry.get("cpe") or ():
            row = db.execute("SELECT slug FROM product_alias WHERE kind = 'cpe' AND key = ? AND namespace = ''", (key,)).fetchone()
            if row is None or row[0] == target:
                continue
            old, (vendor, _, product) = row[0], key.partition(":")
            for name, usi in db.execute("SELECT name, usi FROM cpe WHERE vendor = ? AND product = ?", (vendor, product)).fetchall():
                prefix = f"usi:-:-:-:{old}"
                if usi and (usi == prefix or usi[len(prefix):len(prefix) + 1] in (":", "?")) and usi.startswith(prefix):
                    db.execute("UPDATE cpe SET usi = ? WHERE name = ?", (f"usi:-:-:-:{target}" + usi[len(prefix):], name))
                    moved += 1
            db.execute("UPDATE OR REPLACE product_alias SET slug = ?, basis = 'reviewed decision: another name of this product' "
                       "WHERE kind = 'cpe' AND key = ?", (target, key))
            _ledger_move(db, vendor, product, target, today or datetime.date.today().isoformat(), "reviewed decision: another name of this product", log)
            if not db.execute("SELECT 1 FROM product_alias WHERE kind = 'cpe' AND slug = ? AND namespace = ''", (old,)).fetchone():
                count = db.execute("SELECT names FROM product WHERE slug = ? AND namespace = ''", (old,)).fetchone()
                db.execute("DELETE FROM product WHERE slug = ? AND namespace = ''", (old,))
                db.execute("UPDATE product SET names = names + ? WHERE slug = ? AND namespace = ''", (count[0] if count else 0, target))
                db.execute("UPDATE OR IGNORE product_alias SET slug = ? WHERE slug = ? AND kind IN ('title', 'winget')", (target, old))
    for entry in _branches(registry_root):
        for key in entry.get("cpe") or ():  # a pair NVD has for the branch itself
            db.execute("UPDATE OR REPLACE product_alias SET slug = ?, basis = 'reviewed decision' WHERE kind = 'cpe' AND key = ?", (entry["product"], key))
            _ledger_move(db, *key.split(":", 1), entry["product"], today or datetime.date.today().isoformat(), "reviewed decision: branch", log)
        for edition in entry.get("editions") or ():
            for (key,) in db.execute("SELECT key FROM product_alias WHERE kind = 'cpe' AND slug = ? AND namespace = ''", (entry["of"],)).fetchall():
                vendor, _, product = key.partition(":")
                like = f"usi:-:-:-:{entry['of']}%edition={edition}%"
                for name, usi in db.execute("SELECT name, usi FROM cpe WHERE vendor = ? AND product = ? AND usi LIKE ?", (vendor, product, like)).fetchall():
                    head, _, query = usi.partition("?")
                    rest = "&".join(q for q in query.split("&") if q.lower() != f"edition={edition}")
                    renamed = f"usi:-:-:-:{entry['product']}" + head[len(f"usi:-:-:-:{entry['of']}"):] + ("?" + rest if rest else "")
                    db.execute("UPDATE cpe SET usi = ? WHERE name = ?", (renamed, name))
                    moved += 1
    db.commit()
    log(f"  decisions: {moved} CPE names moved to the product their synonym or branch names")


def _labels(db: sqlite3.Connection, log) -> None:
    """Rebuild the full-text index from the tables."""
    db.execute("DELETE FROM label")
    db.execute(
        "INSERT INTO label (text, kind, ref) SELECT label || ' ' || replace(slug, '_', ' '), 'product', "
        "'usi:-:' || CASE WHEN namespace = '' THEN '-' ELSE namespace END || ':-:' || slug FROM product"
    )
    db.execute(
        "INSERT INTO label (text, kind, ref) SELECT max(name) || ' ' || replace(package_id, '.', ' '), 'winget', package_id FROM winget GROUP BY package_id"
    )
    db.execute("INSERT INTO label (text, kind, ref) SELECT name, 'synonym', 'usi:-:-:-:' || slug FROM synonym")
    db.execute("INSERT INTO label (text, kind, ref) SELECT DISTINCT name, 'package', name FROM package WHERE type IN ('deb', 'rpm', 'apk')")
    db.commit()
    log(f"  labels: {db.execute('SELECT count(*) FROM label').fetchone()[0]}")


def sync(db_path: Path = DEFAULT_DB, cache: Path = DEFAULT_CACHE, only=ALL, nvd_file: Path | None = None,
         registry_root: Path | None = None, log=print, max_new_names: int | None = None) -> dict:
    """Read the sources named in ``only`` and update the dictionary.

    Each source is a step of its own: a source that fails today is reported and
    skipped, the dictionary keeps what earlier runs read from it. Its status is
    kept in meta ("source:<name>": last good day, last failure, duration), so a
    source failing day after day is seen (``guard.stale``). The append-only
    tables are counted before and after: a run that lost rows raises GuardError.
    """
    config = yaml.safe_load(((registry_root or ROOT / "registry") / "sources.yaml").read_text(encoding="utf-8"))
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    db = store.connect(db_path)
    root = registry_root or ROOT / "registry"
    failed: list[str] = []
    durations: dict[str, float] = {}
    _go_names_only(db, log)  # before counting: the guards compare the new layout with itself
    before = store.append_only_counts(db)

    def step(name: str, work, source: bool = True) -> None:
        log(f"[{name}]")
        sources.reset()
        began = time.monotonic()
        error = None
        try:
            work()
            read, skipped = len(sources.FETCHED["read"]), len(sources.FETCHED["skipped"])
            if skipped and skipped >= read:
                raise sources.SourceMissing(f"{skipped} of {read + skipped} indexes could not be read")
        except guard.GuardError:
            db.rollback()
            raise
        except Exception as exc:  # noqa: BLE001 - any failure of one source must not stop the others
            db.rollback()
            error = f"{type(exc).__name__}: {exc}"
            failed.append(name)
            log(f"  {name}: FAILED today ({error})")
        durations[name] = round(time.monotonic() - began, 1)
        if source:
            key = f"source:{name}"
            row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            status = json.loads(row[0]) if row else {}
            status.update({"seconds": durations[name], "skipped": len(sources.FETCHED["skipped"])})
            if error:
                status.update({"failed": today, "error": error[:300]})
            else:
                status["ok"] = today
            store.set_meta(db, key, json.dumps(status, sort_keys=True))
            db.commit()

    try:
        if "names" in only or "nvd" in only or "winget" in only:
            _apply_renames(db, root, log)
        for kind, reader in (("deb", sources.deb_packages), ("rpm", sources.rpm_packages), ("apk", sources.apk_packages)):
            if kind in only:
                step(kind, lambda kind=kind, reader=reader: log(f"  {kind}: {_packages(db, reader(config[kind], cache, log), today)} rows read"))
        if "gem" in only:
            step("gem", lambda: _versions(db, "gem", registries.gems(config["gem"], cache, log), today))
        if "cargo" in only:
            step("cargo", lambda: _versions(db, "cargo", registries.crates(config["cargo"], cache, log), today))
        if "pypi" in only:
            step("pypi", lambda: _names(db, "pypi", registries.pypi_names(config["pypi"], cache, log), today))
        if "npm" in only:
            step("npm", lambda: _names(db, "npm", registries.npm_names(config["npm"], cache, log), today))
        if "golang" in only:
            step("golang", lambda: _golang(db, config["golang"], today, log))
        if "winget" in only:
            step("winget", lambda: _winget(db, config["winget"], cache, today, log))
        if "nvd" in only:
            step("nvd", lambda: _nvd(db, config["nvd"], cache, today, log, nvd_file, root, max_new_names))
        if "msrc" in only:  # after nvd: updates are linked to the product names of today
            step("msrc", lambda: _msrc(db, config["msrc"], cache, log))
        if "names" in only:  # only re-apply the reviewed files of registry/products/
            log("[decisions]")
            _apply_components(db, root, log)
            _apply_decisions(db, root, log, today)
        if "nvd" in only or "winget" in only or "names" in only:
            def names() -> None:
                _store_branches(db, root, log)
                _store_listed(db, root, log)
                _link_names(db, log, today)
                _component_names(db, root)
                _listed_names(db, root)
                _store_synonyms(db, root, log)
                _branch_names(db)
            step("product names", names, source=False)
        step("labels", lambda: _labels(db, log), source=False)
        lost = guard.shrink(before, store.append_only_counts(db))
        if lost:
            raise guard.GuardError("rows lost during the run: " + "; ".join(lost))
        if any(kind in only for kind in ALL):  # "names" alone reads no source
            store.set_meta(db, "last_sync", today)
        store.set_meta(db, "last_failures", ",".join(failed))
        store.set_meta(db, "last_durations", json.dumps(durations))
        db.commit()
        counts = store.counts(db)
        counts["failed_today"] = failed
        counts["durations"] = durations
        counts["sources"] = guard.source_status(db)
        counts["stale"] = guard.stale(db, today)
        return counts
    finally:
        db.close()
