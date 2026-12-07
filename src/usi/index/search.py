"""Propose identifiers for a name, as an inventory reports it.

A result never hides how it was obtained. ``basis`` is one of:

    index    the exact package and version is listed by a distribution index
    os       computed from the host system; the version is not in the index
    name     the name exists; the version or the distribution was not given
    winget   the name is a Windows package known to the winget repository
    cpe      the product is known by this name and this version exists in the NVD dictionary
    product  the product is known by this name; the version is not in the NVD dictionary
    label    a product whose name contains the words of the query

Nothing is picked silently: every candidate is returned, best first.
"""

from __future__ import annotations

import re
import sqlite3

from ..ident import ANY, Usi, UsiError
from ..registry import Registry
from ..resolve import windows
from ..types import normalize
from . import naming

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_GUID_RE = re.compile(r"^\{?[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}?$")
ORDER = {"index": 0, "os": 1, "cpe": 2, "product": 3, "winget": 4, "name": 5, "label": 6}


def _text(type_, namespace, release, name, version) -> str | None:
    try:
        return str(normalize(Usi(type_, namespace, release or None, name, version)))
    except UsiError:
        return None


def _packages(db, registry, name, version, os_name, os_version, out) -> None:
    ns = registry.by_os_name(os_name) if os_name else None
    release = ns.normalize_release(os_version) if ns and os_version else None
    where, args = "type IN ('deb', 'rpm', 'apk') AND name IN (?, ?)", [name, name.lower()]
    if ns:
        where += " AND namespace = ?"
        args.append(ns.id)
        if release:
            where += " AND release = ?"
            args.append(release)
    rows = db.execute(f"SELECT type, namespace, release, name, version, pocket FROM package WHERE {where}", args).fetchall()
    if not rows:
        return
    if version:
        exact = [r for r in rows if r[4] == version]
        for type_, namespace, rel, pkg, ver, pocket in exact:
            out.append({"usi": _text(type_, namespace, rel, pkg, ver), "basis": "index", "evidence": f"{namespace} {rel} {pocket}"})
        if exact:
            return
        if ns and release:
            out.append({"usi": _text(ns.family, ns.id, release, rows[0][3], version), "basis": "os",
                        "evidence": "this version is not in the index (older, third-party or not yet synchronised)"})
            return
        for type_ in sorted({r[0] for r in rows}):
            out.append({"usi": _text(type_, ns.id if ns else ANY, ANY, name.lower() if type_ != "rpm" else name, version), "basis": "name",
                        "evidence": "package name known; this version is in no indexed release"})
        return
    seen = {}
    for type_, namespace, rel, pkg, ver, _ in rows:
        seen.setdefault((type_, namespace, rel, pkg), []).append(ver)
    for (type_, namespace, rel, pkg), versions in sorted(seen.items()):
        out.append({"usi": _text(type_, namespace, rel, pkg, ANY), "basis": "name", "evidence": f"{len(versions)} version(s) indexed"})


REGISTRY = {"pypi": "pypi.org", "npm": "the npm registry", "gem": "rubygems.org", "cargo": "crates.io", "golang": "the Go module index"}
_PEP503_RE = re.compile(r"[-_.]+")


def _registries(db, name, version, only, out) -> None:
    """Language registries: pypi, npm, gem, cargo, golang."""
    scope, sep, rest = name.partition("/")
    scoped = bool(sep) and scope.startswith("@")
    found: dict[tuple[str, str, str], bool] = {}  # (type, namespace, name) -> this version is listed
    # Registries whose versions are indexed.
    if not scoped:
        namespace, _, last = name.rpartition("/")
        for type_, ns, pkg, ver in db.execute(
            "SELECT type, namespace, name, version FROM package WHERE type IN ('gem', 'cargo', 'golang') AND name = ? "
            "AND (type <> 'golang' OR namespace = ?)", (last if namespace else name, namespace)
        ):
            key = (type_, ns, pkg)
            found[key] = found.get(key, False) or ver == version
    # Registries whose names only are indexed.
    go_module, _, go_last = name.rpartition("/")
    for type_, ns, pkg in db.execute(
        "SELECT type, namespace, name FROM pkgname WHERE (type = 'pypi' AND namespace = '' AND name = ?) OR (type = 'npm' AND namespace = ? AND name = ?) "
        "OR (type = 'golang' AND namespace = ? AND name = ?)",
        (_PEP503_RE.sub("-", name).lower(), scope if scoped else "", rest if scoped else name, go_module if not scoped else None, go_last),
    ):
        found.setdefault((type_, ns, pkg), False)
    for (type_, ns, pkg), listed in sorted(found.items()):
        if only and type_ != only:
            continue
        where = REGISTRY[type_]
        if not version:
            out.append({"usi": _text(type_, ns or None, None, pkg, ANY), "basis": "name", "evidence": f"registered on {where}"})
        elif listed:
            out.append({"usi": _text(type_, ns or None, None, pkg, version), "basis": "index", "evidence": f"this version is listed by {where}"})
        else:
            note = "versions are not indexed" if type_ in ("pypi", "npm", "golang") else "this version is not listed"
            out.append({"usi": _text(type_, ns or None, None, pkg, version), "basis": "name", "evidence": f"registered on {where}; {note}"})


def _fts(text: str) -> str | None:
    tokens = _TOKEN_RE.findall(text.lower())
    return " ".join(f'"{t}"' for t in tokens) if tokens else None


def _products(db, query, version, out) -> None:
    analysis = windows.analyze(query, version or "")
    wanted = analysis.name_version or version
    compact = "".join(_TOKEN_RE.findall(analysis.key))
    if _GUID_RE.match(query.strip()):
        code = "{" + query.strip().strip("{}").lower() + "}"
        for package_id, ver in db.execute("SELECT package_id, version FROM winget_key WHERE kind = 'productcode' AND key = ?", (code,)):
            out.append({"usi": None, "basis": "winget", "evidence": f"MSI product code of winget package {package_id} {ver}"})
    # A name the dictionary links to a product: NVD names and winget package names.
    for slug, why in db.execute(
        "SELECT slug, basis FROM product_alias WHERE kind = 'name' AND namespace = '' AND key = ?", (naming.compact(analysis.key),)
    ):
        usi = _text("-", None, None, slug, wanted)
        in_cpe = bool(wanted) and db.execute("SELECT 1 FROM cpe WHERE usi = ? LIMIT 1", (usi,)).fetchone()
        out.append({"usi": usi, "basis": "cpe" if in_cpe else "product", "evidence": f"product name ({why})"})
    if compact:
        for (package_id,) in db.execute("SELECT DISTINCT package_id FROM winget_key WHERE kind = 'norm_name' AND key = ?", (compact,)):
            known = bool(wanted) and db.execute("SELECT 1 FROM winget WHERE package_id = ? AND version = ?", (package_id, wanted)).fetchone()
            linked = db.execute("SELECT slug, basis FROM product_alias WHERE kind = 'winget' AND key = ?", (package_id,)).fetchone()
            usi = _text("-", None, None, linked[0], wanted) if linked else None
            channel = re.search(r"channel (\S+)", linked[1]) if linked else None
            if usi and channel:  # Firefox Nightly is Firefox on the nightly channel
                usi += "?channel=" + channel.group(1)
            out.append({"usi": usi, "basis": "winget",
                        "evidence": f"winget package {package_id}" + (f", version {wanted} listed" if known else "")})
    match = _fts(analysis.key)
    if not match:
        return
    rows = db.execute(
        "SELECT ref, text, bm25(label) FROM label WHERE label MATCH ? AND kind = 'product' ORDER BY bm25(label) LIMIT 40", (match,)
    ).fetchall()
    key_tokens = set(_TOKEN_RE.findall(analysis.key))
    for ref, text, _score in rows:
        slug = ref.rsplit(":", 1)[1]
        # Rank: every word of the query is in the label; fewer extra words is better.
        extra = len(set(_TOKEN_RE.findall(text)) - key_tokens)
        usi = f"{ref}:{wanted}" if wanted else ref
        try:
            usi = str(normalize(Usi("-", None if ref.split(":")[2] == "-" else ref.split(":")[2], None, slug, wanted or None)))
        except UsiError:
            pass
        in_cpe = bool(wanted) and db.execute("SELECT 1 FROM cpe WHERE usi = ? LIMIT 1", (usi,)).fetchone()
        out.append({"usi": usi, "basis": "cpe" if in_cpe else "label", "evidence": text, "_extra": extra})


def search(db: sqlite3.Connection, registry: Registry, query: str, version: str | None = None,
           os_name: str | None = None, os_version: str | None = None, limit: int = 10, only: str | None = None) -> list[dict]:
    """``only`` restricts the answer to one type (``pypi``, ``npm``, ``gem``, ``cargo``, ``golang``, ``deb``...)."""
    query, version = query.strip(), (version or "").strip() or None
    out: list[dict] = []
    if query:
        if only in (None, "deb", "rpm", "apk"):
            _packages(db, registry, query, version, os_name, os_version, out)
        if not os_name and only not in ("deb", "rpm", "apk"):
            _registries(db, query, version, only, out)
        if only is None and (not os_name or not out):
            _products(db, query, version, out)
        if only in ("deb", "rpm", "apk"):
            out[:] = [item for item in out if item["usi"] and item["usi"].split(":")[1] == only]
    out.sort(key=lambda r: (ORDER[r["basis"]], r.pop("_extra", 0)))
    seen, unique = set(), []
    for item in out:
        key = (item["usi"], item["basis"], item["evidence"] if item["usi"] is None else None)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique[:limit]
