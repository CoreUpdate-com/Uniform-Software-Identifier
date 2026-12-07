"""Static export of the dictionary: ``usi export``.

The search site works without any server: it reads small JSON files from any
static host (GitHub Pages). Each table is a hash table spread over files: the
file of a key is given by the first hexadecimal digits of the SHA-256 of the
key, so any tool, in any language, finds it with one request.

    site/index.html
    site/data/v1/manifest.json         what follows, the hash rule, the date
    site/data/v1/<table>/<hex>.json.gz {key: value, ...}, gzip-compressed
    site/data/v1/search/<ab>.json.gz   products whose name has a word starting with "ab"
    site/data/v1/synonyms.json.gz, branches.json.gz
    site/data/v1/renamed.json.gz       [{from, to, date, note}]: retired names and their replacement

Tables (key -> value):
    cpe   CPE 2.3 formatted name -> [usi, deprecated]
    pair  "vendor:product" and "part:vendor:product" -> [product name, namespace or null]
          (look up the second first: NVD has 800 vendor:product pairs naming an
          application and an operating system that are two products)
    name  name reduced to letters and digits -> [product names]
    meta  product (usi without version) -> [label, class, NVD names, in winget, "reviewed" or "provisional"]
    ver   product -> {"v": [[version, source]], "p": {build: [update]},
                      "k": {upstream version: {"t": total, "u": [[usi, where]]}}, "in": [where packaged]}
    cpen  product -> {"pairs": [[cpe pattern, active, deprecated]], "n": {version or "": [[cpe name, deprecated]]}}
    pkg   "type:namespace:name" (namespace "*" for a distribution package, "-" for none) ->
          {"g": [[namespace, release, [[version, pocket]]]]} or {"v": [versions]} or {"live": 1},
          plus "prod": [product name, basis] when the package belongs to a product
    kb    update number -> {"b": [{usi, product, build, arch}], "s": [replaced updates], "pr": [products]}

The format of the files is fixed by "format" in the manifest; a change of
layout gets a new directory (data/v2).
"""

from __future__ import annotations

import collections
import datetime
import gzip
import hashlib
import json
import re
import shutil
import sqlite3
from pathlib import Path

from . import naming
from .suggest import DISTRO, ECOSYSTEM, natural, upstream_version

FORMAT = "usi-static/1"
DIGITS = {"cpe": 3, "pair": 2, "name": 3, "meta": 3, "ver": 3, "cpen": 3, "pkg": 3, "kb": 2}
CPE_NAMES_PER_VERSION = 200
PACKAGES_PER_VERSION = 60
_WORD_RE = re.compile(r"[a-z0-9]+")
_PART_ORDER = {"a": 0, "o": 1, "h": 2}


def shard(key: str, digits: int) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:digits]


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class _Table:
    """Collects the entries of one table, then writes one file per shard."""

    def __init__(self, root: Path, name: str):
        self.dir, self.digits = root / name, DIGITS[name]
        self.parts: dict[str, list[str]] = collections.defaultdict(list)
        self.keys = 0

    def add(self, key: str, value) -> None:
        self.parts[shard(key, self.digits)].append(_dump(key) + ":" + _dump(value))
        self.keys += 1

    def write(self) -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        biggest = 0
        for name, items in self.parts.items():
            biggest = max(biggest, _write(self.dir / f"{name}.json.gz", "{" + ",".join(items) + "}"))
        info = {"digits": self.digits, "keys": self.keys, "files": len(self.parts), "largest_file": biggest}
        self.parts.clear()
        return info


def _write(path: Path, text: str) -> int:
    """Write a gzip file, identical from one run to the next for the same content. Returns its size."""
    data = gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0)
    path.write_bytes(data)
    return len(data)


def _base(usi: str) -> tuple[str, str | None]:
    """(product identifier without version, version) of a product identifier."""
    head = usi.split("?", 1)[0]
    fields = head.split(":", 5)
    return ":".join(fields[:5]), (fields[5] if len(fields) > 5 else None)


def _qualifier(usi: str, key: str) -> str | None:
    _, _, query = usi.partition("?")
    for item in query.split("&"):
        name, _, value = item.partition("=")
        if name == key:
            return value
    return None


def export(db: sqlite3.Connection, out: Path, registry=None, page: str | None = None, log=print, registry_root: Path | None = None) -> dict:
    data = out / "data" / "v1"
    if data.exists():
        shutil.rmtree(data)
    data.mkdir(parents=True)
    tables: dict[str, dict] = {}

    # --- what links names to products
    name_alias: dict[str, set[str]] = collections.defaultdict(set)
    for key, slug in db.execute("SELECT key, slug FROM product_alias WHERE kind = 'name' AND namespace = ''"):
        name_alias[key].add(slug)
    pairs_of: dict[str, list[str]] = collections.defaultdict(list)
    pair = _Table(data, "pair")
    plain: dict[str, list] = {}
    for key, slug, namespace in db.execute("SELECT key, slug, namespace FROM name_ledger WHERE kind = 'cpe' ORDER BY key"):
        part, _, short = key.partition(":")
        pair.add(key, [slug, namespace or None])
        # "vendor:product" alone: the application if there is one, then the system, then the hardware.
        if short not in plain or _PART_ORDER.get(part, 9) < _PART_ORDER.get(plain[short][0], 9):
            plain[short] = [part, slug, namespace or None]
    if not plain:  # a dictionary built before the names ledger
        for key, slug, namespace in db.execute("SELECT key, slug, namespace FROM product_alias WHERE kind = 'cpe' ORDER BY key, slug"):
            plain.setdefault(key, ["", slug, namespace or None])
    for short, (_, slug, namespace) in plain.items():
        pair.add(short, [slug, namespace])
        if not namespace:
            pairs_of[slug].append(short)
    tables["pair"] = pair.write()
    name = _Table(data, "name")
    for key, slugs in name_alias.items():
        name.add(key, sorted(slugs))
    tables["name"] = name.write()
    log(f"  export: {tables['pair']['keys']} CPE pairs, {tables['name']['keys']} names")

    # --- CPE names: conversion table, versions and CPE names of each product
    cpe = _Table(data, "cpe")
    versions: dict[str, dict[str, set[str]]] = collections.defaultdict(dict)
    cpen: dict[str, dict] = {}
    on_platform: set[tuple[str, str]] = set()  # (vendor:product, target_sw) seen on a current name
    for cpe_name, usi, deprecated in db.execute("SELECT name, usi, deprecated FROM cpe WHERE usi IS NOT NULL"):
        cpe.add(cpe_name, [usi, deprecated])
        fields = re.split(r"(?<!\\):", cpe_name)
        base, version = _base(usi)
        doc = cpen.setdefault(base, {"pairs": {}, "n": {}})
        entry = doc["pairs"].setdefault(":".join(fields[2:5]), [0, 0, set()])
        entry[1 if deprecated else 0] += 1
        if not deprecated:
            entry[2].add(fields[10])
            if version and version != "*":
                versions[base].setdefault(version, set()).add("NVD")
            tsw = _qualifier(usi, "tsw")
            if tsw:
                on_platform.add((f"{fields[3]}:{fields[4]}", tsw))
        if version != "*":
            doc["n"].setdefault(version or "", []).append([cpe_name, deprecated])
    tables["cpe"] = cpe.write()
    table = _Table(data, "cpen")
    for base, doc in cpen.items():
        pairs = []
        for key, (active, deprecated, platforms) in sorted(doc["pairs"].items(), key=lambda kv: (-kv[1][0], kv[0])):
            platform = next(iter(platforms)) if len(platforms) == 1 else "*"
            pairs.append([":".join(["cpe", "2.3", key] + ["*"] * 5 + [platform, "*", "*"]), active, deprecated])
        names = {}
        for version, rows in doc["n"].items():
            rows.sort(key=lambda r: (r[1], r[0]))
            names[version] = rows[:CPE_NAMES_PER_VERSION] + ([["+", len(rows)]] if len(rows) > CPE_NAMES_PER_VERSION else [])
        table.add(base, {"pairs": pairs, "n": names})
    cpen.clear()
    tables["cpen"] = table.write()
    log(f"  export: {tables['cpe']['keys']} CPE names, {tables['cpen']['keys']} products with CPE names")

    def named(text: str) -> str | None:
        key = naming.compact(text)
        slugs = name_alias.get(key, set())
        if len(slugs) > 1:
            slugs = {s for s in slugs if naming.compact(s) == key}
        return next(iter(slugs)) if len(slugs) == 1 else None

    def ecosystem_product(type_: str, namespace: str, pkg: str) -> tuple[str | None, str]:
        scope = namespace[1:] if namespace.startswith("@") else None
        for candidate, what in ([(scope + pkg, "package name"), (scope, "package scope")] if scope else [(pkg, "package name")]):
            slugs = sorted(name_alias.get(naming.compact(candidate), ()))
            listed = [s for s in slugs if any((p, platform) in on_platform for p in pairs_of.get(s, ()) for platform in ECOSYSTEM[type_])]
            if len(listed) == 1:
                return listed[0], f"{what}; NVD lists this product for {ECOSYSTEM[type_][0]}"
            if not listed and not scope:
                slug = named(candidate)
                if slug:
                    return slug, what
        return None, ""

    # --- products: description, winget versions, updates
    from .build import reviewed_names

    reviewed = reviewed_names(registry_root)
    meta = _Table(data, "meta")
    winget_slugs = {slug for (slug,) in db.execute("SELECT DISTINCT slug FROM product_alias WHERE kind = 'winget'")}
    products = db.execute("SELECT slug, namespace, label, class, names FROM product").fetchall()
    for slug, namespace, label, cls, names in products:
        meta.add(f"usi:-:{namespace or '-'}:-:{slug}", [label, cls, names, int(slug in winget_slugs and not namespace), "reviewed" if slug in reviewed else "provisional"])
    tables["meta"] = meta.write()
    for slug, version in db.execute("SELECT a.slug, w.version FROM product_alias a JOIN winget w ON w.package_id = a.key WHERE a.kind = 'winget' AND a.basis NOT LIKE '%channel %'"):
        versions[f"usi:-:-:-:{slug}"].setdefault(version, set()).add("winget")
    patches: dict[str, dict[str, list[str]]] = collections.defaultdict(dict)
    kb = _Table(data, "kb")
    rows = db.execute("SELECT authority, number, product, build, supersedes, slug, arch FROM patch ORDER BY number, product").fetchall()
    by_number: dict[str, dict] = {}
    for authority, number, product, build, supersedes, slug, arch in rows:
        doc = by_number.setdefault(number, {"b": {}, "s": [], "pr": []})
        target = f"usi:-:-:-:{slug}:{build}" if slug else None
        entry = doc["b"].setdefault(f"{target}|{product if not slug else ''}|{build}", {"usi": target, "product": product, "build": build, "arch": []})
        if arch and arch not in entry["arch"]:
            entry["arch"].append(arch)
        if supersedes and supersedes not in doc["s"]:
            doc["s"].append(supersedes)
        if product not in doc["pr"]:
            doc["pr"].append(product)
        if slug:
            listed = patches[f"usi:-:-:-:{slug}"].setdefault(build, [])
            entry_id = f"usi:patch:{authority}:-:{number}"
            if entry_id not in listed:
                listed.append(entry_id)
    for number, doc in by_number.items():
        kb.add(number, {"b": list(doc["b"].values()), "s": [f"usi:patch:microsoft:-:{s}" if s.startswith("KB") else s for s in doc["s"]], "pr": doc["pr"][:3]})
    tables["kb"] = kb.write()

    # --- distribution packages, and the products they are built from
    by_source: dict[str, set[str]] = collections.defaultdict(set)
    for slug, namespace, *_ in products:
        if namespace:
            continue
        by_source[slug].add(slug)
        for key in pairs_of.get(slug, ()):
            by_source[key.partition(":")[2]].add(slug)
    built: dict[str, dict] = collections.defaultdict(lambda: {"k": collections.defaultdict(list), "in": set()})
    pkg = _Table(data, "pkg")
    current, groups, source = None, {}, None

    def flush() -> None:
        type_, pkg_name = current
        ordered = sorted(groups, key=lambda k: (k[0], natural(k[1])), reverse=True)
        doc = {"g": [[ns, rel, sorted(groups[(ns, rel)], key=lambda v: natural(v[0]), reverse=True)] for ns, rel in ordered]}
        slug = named(source or pkg_name)
        if slug:
            doc["prod"] = [slug, "source package " + (source or pkg_name)]
        pkg.add(f"{type_}:*:{pkg_name}", doc)

    for type_, namespace, release, pkg_name, version, pkg_source, pocket in db.execute(
        "SELECT type, namespace, release, name, version, source, pocket FROM package WHERE type IN ('deb', 'rpm', 'apk') ORDER BY type, name"
    ):
        if (type_, pkg_name) != current:
            if current:
                flush()
            current, groups, source = (type_, pkg_name), {}, None
        groups.setdefault((namespace, release), []).append([version, pocket or ""])
        source = source or pkg_source
        for slug in by_source.get(pkg_source, ()) if pkg_source else ():
            doc = built[slug]
            doc["k"][upstream_version(type_, version)].append((namespace, tuple(natural(release)), type_, pkg_name, release, version))
            doc["in"].add((namespace, tuple(natural(release)), release))
    if current:
        flush()
    log(f"  export: {pkg.keys} distribution package names")

    # --- language registries
    current, listed = None, []
    for type_, namespace, pkg_name, version in db.execute(
        "SELECT type, namespace, name, version FROM package WHERE type NOT IN ('deb', 'rpm', 'apk') ORDER BY type, namespace, name"
    ):
        if (type_, namespace, pkg_name) != current:
            if current:
                _module(pkg, current, listed, ecosystem_product)
            current, listed = (type_, namespace, pkg_name), []
        listed.append(version)
    if current:
        _module(pkg, current, listed, ecosystem_product)
    for type_, namespace, pkg_name in db.execute("SELECT type, namespace, name FROM pkgname"):
        doc = {"live": 1}
        if type_ in ECOSYSTEM:
            slug, basis = ecosystem_product(type_, namespace, pkg_name)
            if slug:
                doc["prod"] = [slug, basis]
        pkg.add(f"{type_}:{namespace or '-'}:{pkg_name}", doc)
    tables["pkg"] = pkg.write()
    log(f"  export: {tables['pkg']['keys']} package and module names")

    # --- versions and links of each product
    ver = _Table(data, "ver")
    for base in set(versions) | {f"usi:-:-:-:{s}" for s in built} | set(patches):
        doc = {"v": [[v, "+".join(sorted(src))] for v, src in sorted(versions.get(base, {}).items(), key=lambda kv: natural(kv[0]), reverse=True)]}
        if base in patches:
            doc["p"] = patches[base]
        slug = base.rsplit(":", 1)[1]
        if base.startswith("usi:-:-:-:") and slug in built:
            links = built[slug]
            doc["k"] = {}
            for version, found in links["k"].items():
                found.sort(reverse=True)
                doc["k"][version] = {"t": len(found), "u": [[_usi(t, ns, rel, n, v), f"{ns} {rel}"] for ns, _, t, n, rel, v in found[:PACKAGES_PER_VERSION]]}
            doc["in"] = [f"{ns} {rel}" for ns, _, rel in sorted(links["in"], reverse=True)]
        ver.add(base, doc)
    tables["ver"] = ver.write()
    versions.clear()
    built.clear()

    # --- search by words: products and their other names
    search: dict[str, dict[str, list]] = collections.defaultdict(dict)
    synonyms = db.execute("SELECT key, slug, name, kind, note FROM synonym ORDER BY slug, kind, name").fetchall()
    described = {slug: (label, cls, names) for slug, namespace, label, cls, names in products if not namespace}

    def index(text: str, slug: str, other: str) -> None:
        label, cls, names = described[slug]
        words = sorted(set(_WORD_RE.findall(text.lower())))
        entry = [slug, " ".join(words), names, cls, int(slug in winget_slugs), label, other, "reviewed" if slug in reviewed else "provisional"]
        for word in words:
            search[word[:2]][f"{slug}|{other}"] = entry

    for slug, (label, _, _) in described.items():
        index(label + " " + slug.replace("_", " "), slug, "")
    for _, slug, other, _, _ in synonyms:
        if slug in described:
            index(other, slug, other)
    # Products under a hardware model (the firmware of a model): found by the words of their label.
    for slug, namespace, label, cls, names in products:
        if namespace:
            words = sorted(set(_WORD_RE.findall((label + " " + slug.replace("_", " ")).lower())))
            entry = [slug, " ".join(words), names, cls, 0, label, "", "provisional", namespace]
            for word in words:
                search[word[:2]][f"{namespace}:{slug}|"] = entry
    folder = data / "search"
    folder.mkdir()
    for prefix, entries in search.items():
        _write(folder / f"{prefix}.json.gz", _dump(list(entries.values())))
    tables["search"] = {"files": len(search), "entries": sum(len(e) for e in search.values())}
    _write(data / "synonyms.json.gz", _dump([list(row) for row in synonyms]))
    branches = db.execute("SELECT slug, parent, label, note FROM branch ORDER BY parent, slug").fetchall()
    _write(data / "branches.json.gz", _dump([list(row) for row in branches]))
    _write(data / "renamed.json.gz", _dump([{"from": old, "to": new, "date": date, "note": note}
                                            for old, new, date, note in db.execute("SELECT old, new, date, note FROM redirect ORDER BY old")]))
    from .names import owners

    _write(data / "owners.json.gz", _dump(sorted(owners(db))))  # products holding their plain name, for name lookups

    # --- manifest
    distro = {}
    if registry is not None:
        for ns in registry.namespaces.values():
            distro[ns.id] = {"purl_type": ns.purl_type, "purl_namespace": ns.purl_namespace, "codenames": {c: r for r, c in ns.releases.items() if c},
                             "components": ns.release_components, "has_releases": bool(ns.releases)}
    from .. import types as types_module

    types = {name: [rules.namespace_case, rules.name_case, rules.name_rule, rules.version_case, rules.version_rule, rules.kind]
             for name, rules in types_module.load().items()}
    last_sync = (db.execute("SELECT value FROM meta WHERE key = 'last_sync'").fetchone() or [None])[0]
    counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("product", "package", "pkgname", "cpe")}
    manifest = {
        "format": FORMAT, "hash": "sha256", "built": datetime.date.today().isoformat(), "last_sync": last_sync,
        "summary": "{:,} products, {:,} package versions, {:,} module names, {:,} CPE names".format(
            counts["product"], counts["package"], counts["pkgname"], counts["cpe"]),
        "tables": {name: info["digits"] for name, info in tables.items() if "digits" in info},
        "sizes": tables, "distro": distro,
        "schema": (db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() or [None])[0],
        "sources": {key[len("source:"):]: {k: v for k, v in json.loads(value).items() if k in ("ok", "failed")}
                    for key, value in db.execute("SELECT key, value FROM meta WHERE key LIKE 'source:%'")},
        # "reviewed": a person decided the name. "provisional": given by the automatic rules; it does not
        # change by itself (names ledger), and a review may still replace it, leaving a redirect.
        "status": ["reviewed", "provisional"],
        "types": types,  # [namespace case, name case, name rule, version case, version rule, kind] of each type
        "rule": "file of a key: <table>/<first N hex digits of sha256(utf-8 key)>.json.gz (a gzip-compressed JSON object), N given per table",
    }
    (data / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    if page is not None:
        (out / "index.html").write_text(page, encoding="utf-8", newline="\n")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return manifest


def _module(table: _Table, current, listed, ecosystem_product) -> None:
    type_, namespace, pkg_name = current
    doc = {"v": sorted(set(listed), key=natural, reverse=True)}
    if type_ in ECOSYSTEM:
        slug, basis = ecosystem_product(type_, namespace, pkg_name)
        if slug:
            doc["prod"] = [slug, basis]
    table.add(f"{type_}:{namespace or '-'}:{pkg_name}", doc)


def _usi(type_: str, namespace: str, release: str, pkg_name: str, version: str) -> str:
    return f"usi:{type_}:{namespace or '-'}:{release or '-'}:{pkg_name}:{version}"


def release_files(db: sqlite3.Connection, out: Path) -> list[Path]:
    """Flat files for a release: the conversion table and the product list, gzip-compressed TSV."""
    out.mkdir(parents=True, exist_ok=True)
    written = []
    path = out / "cpe-usi.tsv.gz"
    with gzip.open(path, "wt", encoding="utf-8", newline="\n") as handle:
        handle.write("cpe\tusi\tdeprecated\n")
        for cpe_name, usi, deprecated in db.execute("SELECT name, usi, deprecated FROM cpe WHERE usi IS NOT NULL ORDER BY name"):
            handle.write(f"{cpe_name}\t{usi}\t{deprecated}\n")
    written.append(path)
    path = out / "products.tsv.gz"
    with gzip.open(path, "wt", encoding="utf-8", newline="\n") as handle:
        handle.write("usi\tlabel\tclass\tnvd_names\n")
        for slug, namespace, label, cls, names in db.execute("SELECT slug, namespace, label, class, names FROM product ORDER BY slug"):
            handle.write(f"usi:-:{namespace or '-'}:-:{slug}\t{label}\t{cls}\t{names}\n")
    written.append(path)
    from .ledger import dump

    written.append(dump(db, out / "names.tsv.gz"))  # the names given so far: what a rebuild cannot compute again
    return written
