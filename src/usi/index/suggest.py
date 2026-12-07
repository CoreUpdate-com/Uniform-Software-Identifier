"""Search as a person types: a product or package name in, identifiers and their versions out.

``suggest`` answers "what do you mean?": products first, then packages of
distributions and of language registries. ``versions`` lists the versions the
dictionary knows for one answer; for PyPI, npm and Go, whose versions are not
indexed in bulk, it asks the registry and remembers the answer for a day.
``build`` assembles the final identifier, also from a version typed by hand.
"""

from __future__ import annotations

import functools
import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

from ..ident import ANY, Usi, UsiError, parse_pattern
from ..types import normalize
from . import naming

_TOKEN_RE = re.compile(r"[a-z0-9+#]+(?:\.[a-z0-9+#]+)*")
_CHUNK_RE = re.compile(r"(\d+)")
_PEP503_RE = re.compile(r"[-_.]+")
_PARENS_RE = re.compile(r"\([^)]*\)")
_TYPED_VERSION_RE = re.compile(r"^v?\d+(?:\.\d+)+[0-9A-Za-z_.+-]*$")
DISTRO = ("deb", "rpm", "apk")
REGISTRY = {"pypi": "PyPI", "npm": "npm", "gem": "RubyGems", "cargo": "crates.io", "golang": "Go modules"}
LIVE_TTL = 24 * 3600
USER_AGENT = "usi-search/0.2"


def natural(version: str):
    """Sort key that orders 1.10 after 1.9."""
    return [(0, int(chunk)) if chunk.isdigit() else (1, chunk) for chunk in _CHUNK_RE.split(version.lower()) if chunk]


def _item(base: str, kind: str, type_: str, title: str, detail: str, score: tuple) -> dict:
    return {"base": base, "kind": kind, "type": type_, "title": title, "detail": detail, "_score": score}


def _products(db: sqlite3.Connection, query: str, tokens: list[str], out: dict) -> None:
    key = naming.compact(query)
    exact = [slug for (slug,) in db.execute("SELECT slug FROM product_alias WHERE kind = 'name' AND namespace = '' AND key = ?", (key,))]
    found: dict[str, int] = {slug: 0 for slug in exact}
    via: dict[str, tuple[str, str]] = {}  # product -> (the other name that matched, its kind)
    modeled: list[tuple[str, str]] = []  # (hardware model, name): the firmware of a model
    for slug, name, kind in db.execute("SELECT slug, name, kind FROM synonym WHERE key = ?", (key,)):
        found[slug] = 0
        via[slug] = (name, kind)
    if tokens:
        words = [re.sub(r"[^a-z0-9]", " ", t).split() for t in tokens]
        flat = [w for group in words for w in group]
        if flat:
            match = " ".join(f'"{w}"' for w in flat[:-1]) + f' "{flat[-1]}"*'
            for ref, kind, text in db.execute(
                "SELECT ref, kind, text FROM label WHERE label MATCH ? AND kind IN ('product', 'synonym') ORDER BY bm25(label) LIMIT 80", (match.strip(),)
            ):
                if ref.split(":")[2] != "-":
                    if kind == "product":
                        modeled.append((ref.split(":")[2], ref.rsplit(":", 1)[1]))
                    continue
                slug = ref.rsplit(":", 1)[1]
                if kind == "synonym" and slug not in found:
                    row = db.execute("SELECT name, kind FROM synonym WHERE slug = ? AND name = ?", (slug, text)).fetchone()
                    if row:
                        via[slug] = tuple(row)
                found.setdefault(slug, 1)
    _modeled(db, query, modeled, out)
    if not found:
        return
    marks = ",".join("?" * len(found))
    rows = db.execute(f"SELECT slug, label, class, names FROM product WHERE namespace = '' AND slug IN ({marks})", list(found)).fetchall()
    winget = {slug for (slug,) in db.execute(f"SELECT DISTINCT slug FROM product_alias WHERE kind = 'winget' AND slug IN ({marks})", list(found))}
    # Branches: a branch of a product that matched exactly is shown right after it.
    for slug, parent in db.execute(f"SELECT slug, parent FROM branch WHERE parent IN ({marks})", list(found)).fetchall():
        if found.get(parent) == 0 and found.get(slug, 1) != 0:
            found[slug] = 0.5
    marks = ",".join("?" * len(found))
    branch_of = {slug: {"product": parent, "label": label, "note": note} for slug, parent, label, note in db.execute(
        f"SELECT slug, parent, label, note FROM branch WHERE slug IN ({marks})", list(found))}
    branches: dict[str, list[dict]] = {}
    for slug, parent, label in db.execute(f"SELECT slug, parent, label FROM branch WHERE parent IN ({marks})", list(found)):
        branches.setdefault(parent, []).append({"product": slug, "label": label})
    aka: dict[str, list[dict]] = {}
    notes: dict[str, str] = {}
    for slug, name, kind, note in db.execute(f"SELECT slug, name, kind, note FROM synonym WHERE slug IN ({marks}) ORDER BY kind, name", list(found)):
        aka.setdefault(slug, []).append({"name": name, "kind": kind})
        if note:
            notes[slug] = note
    for slug, label, cls, names in rows:
        plain = naming.compact(slug) == key
        extra = len(set(re.findall(r"[a-z0-9]+", (label + " " + slug).lower())) - set(re.findall(r"[a-z0-9]+", query.lower())))
        kind = {"a": "application", "o": "operating system", "h": "hardware"}.get(cls, "product")
        known = f"{names} name(s) in NVD" if names else "not in NVD"
        detail = f"{label} - {known}" + (", in winget" if slug in winget else "")
        label = slug.replace("_", " ")
        # Exact names first; then packages and modules of that exact name; then products
        # whose label contains the words: the plain name, those NVD knows, the best known.
        item = _item(f"usi:-:-:-:{slug}", kind, "-", label, detail, (found[slug] if found[slug] < 1 else 2, 0 if plain else 1, 0 if names else 1, -min(names, 500) - (200 if slug in winget else 0), extra))
        # Other names of the product, and the one the query matched when it is not the product's own name.
        item["aka"] = aka.get(slug, [])
        item["branches"] = branches.get(slug, [])
        if slug in branch_of:
            item["branch_of"] = branch_of[slug]
        item["note"] = notes.get(slug)
        item["status"] = "reviewed" if slug in _reviewed() else "provisional"
        if slug in via and not plain:
            item["via"] = {"name": via[slug][0], "kind": via[slug][1]}
        out[item["base"]] = item


def _modeled(db: sqlite3.Connection, query: str, found: list[tuple[str, str]], out: dict) -> None:
    """Products under a hardware model ("usi:-:dell_latitude_7440:-:firmware"), found by the words of their label.
    The device itself ("usi:-:dell_latitude_7440:-:hardware") is titled by its model."""
    for namespace, slug in found:
        row = db.execute("SELECT label, class, names FROM product WHERE namespace = ? AND slug = ?", (namespace, slug)).fetchone()
        if not row:
            continue
        label, cls, names = row
        extra = len(set(re.findall(r"[a-z0-9]+", (label + " " + slug).lower())) - set(re.findall(r"[a-z0-9]+", query.lower())))
        kind = {"a": "application", "o": "operating system", "h": "hardware"}.get(cls, "product")
        detail = f"{label} - " + (f"{names} name(s) in NVD" if names else "not in NVD")
        title = namespace if slug == "hardware" else f"{slug} of {namespace}"
        item = _item(f"usi:-:{namespace}:-:{slug}", kind, "-", title.replace("_", " "), detail,
                     (2, 1, 0 if names else 1, -min(names, 500), extra))
        item.update({"aka": [], "branches": [], "note": None, "status": "provisional"})
        out[item["base"]] = item


def _packages(db: sqlite3.Connection, query: str, out: dict) -> None:
    name = query.strip()
    lower = name.lower()
    for type_, pkg, places, versions in db.execute(
        "SELECT type, name, count(DISTINCT namespace || ' ' || release), count(*) FROM package INDEXED BY package_name "
        "WHERE name IN (?, ?) AND type IN ('deb', 'rpm', 'apk') GROUP BY type, name", (name, lower)
    ):
        base = f"usi:{type_}:*:*:{pkg}"
        out[base] = _item(base, "package", type_, pkg, f"{type_} package in {places} distribution release(s), {versions} version(s)", (1, 0, 0, -versions, 0))
    scope, sep, rest = name.partition("/")
    scoped = bool(sep) and scope.startswith("@")
    module, _, last = name.rpartition("/")
    for type_, ns, pkg, versions in db.execute(
        "SELECT type, namespace, name, count(*) FROM package INDEXED BY package_name WHERE name = ? AND type IN ('gem', 'cargo', 'golang') "
        "AND (type <> 'golang' OR namespace = ?) GROUP BY 1, 2, 3", (last if module and not scoped else name, module)
    ):
        base = f"usi:{type_}:{ns or '-'}:-:{pkg}"
        out[base] = _item(base, "module", type_, f"{ns + '/' if ns else ''}{pkg}", f"{REGISTRY[type_]}, {versions} version(s)", (1, 1, 0, -versions, 0))
    for type_, ns, pkg in db.execute(
        "SELECT type, namespace, name FROM pkgname WHERE (type = 'pypi' AND namespace = '' AND name = ?) OR (type = 'npm' AND namespace = ? AND name = ?) "
        "OR (type = 'golang' AND namespace = ? AND name = ?)",
        (_PEP503_RE.sub("-", lower), scope if scoped else "", rest if scoped else name, module if module and not scoped else None, last),
    ):
        base = f"usi:{type_}:{ns or '-'}:-:{pkg}"
        out[base] = _item(base, "module", type_, f"{ns + '/' if ns else ''}{pkg}", f"{REGISTRY[type_]}; versions are read from the registry on demand", (1, 2, 0, 0, 0))


_CPE22_SPECIAL_RE = re.compile(r"([^A-Za-z0-9_.\-*])")


def cpe_to_formatted(text: str) -> str:
    """Complete a CPE 2.3 string to 13 fields, or bind a CPE 2.2 URI (``cpe:/a:haxx:curl:8.18.0``) to it."""
    text = text.strip()
    if text.lower().startswith("cpe:/"):
        parts = text[5:].split(":")
        fields = []
        for raw in (parts + [""] * 7)[:7]:
            value = urllib.parse.unquote(raw).lower()
            fields.append("*" if value == "" else "-" if value == "-" else _CPE22_SPECIAL_RE.sub(r"\\\1", value))
        part, vendor, product, version, update, edition, language = fields
        return ":".join(["cpe", "2.3", part, vendor, product, version, update, edition, language, "*", "*", "*", "*"])
    fields = _CPE_SPLIT_RE.split(text)
    if len(fields) < 5 or fields[0].lower() != "cpe" or fields[1] != "2.3":
        raise UsiError("a CPE name starts with cpe:2.3: or cpe:/ and names at least a part, a vendor and a product")
    return ":".join([f.lower() if i < 5 else f for i, f in enumerate((fields + ["*"] * 13)[:13])])


def from_cpe(db: sqlite3.Connection, text: str) -> tuple[str, str]:
    """Convert a CPE name to an identifier. Returns (identifier, how): ``how`` is
    ``cpe_exact``, ``cpe_deprecated``, ``cpe_pair`` (vendor and product known, this
    exact name is not in the NVD dictionary) or ``cpe_unknown`` (built mechanically)."""
    from .cpe_names import Converter, split

    name = cpe_to_formatted(text)
    row = db.execute("SELECT usi, deprecated FROM cpe WHERE name = ?", (name,)).fetchone()
    if row and row[0]:
        return row[0], "cpe_deprecated" if row[1] else "cpe_exact"
    fields = split(name)
    if fields is None:
        raise UsiError(f"not a CPE name: {text!r}")
    # The ledger knows the part: "a:cisco:ios" and "o:cisco:ios" may be two products.
    alias = db.execute("SELECT slug, namespace FROM name_ledger WHERE kind = 'cpe' AND key = ?",
                       (f"{fields['part']}:{fields['vendor']}:{fields['product']}",)).fetchone()
    if not alias and fields["part"] != "h":  # a device is never named after a product of the same vendor and name
        alias = db.execute("SELECT slug, namespace FROM product_alias WHERE kind = 'cpe' AND key = ?", (f"{fields['vendor']}:{fields['product']}",)).fetchone()
    names = {(fields["part"], fields["vendor"], fields["product"]): (alias[1] or None, alias[0], "")} if alias else {}
    branches = {(parent, label.lower()): slug for slug, parent, label in db.execute("SELECT slug, parent, label FROM branch")}
    converter = Converter(names, branches)
    if not alias:
        converter.observe(name, False)
    usi = converter.convert(name)
    if usi is None:
        raise UsiError(f"this CPE name cannot be converted: {text!r}")
    return usi, "cpe_pair" if alias else "cpe_unknown"


def _direct(db: sqlite3.Connection, query: str, registry) -> list[dict] | None:
    """An identifier pasted as it is: a USI, a Package URL or a CPE name. None when the query is plain words."""
    head = query.lower()
    if re.fullmatch(r"kb\s?\d{6,8}", head):  # a Microsoft update, typed as people say it
        number = "KB" + re.sub(r"\D", "", head)
        products = [p for (p,) in db.execute("SELECT DISTINCT product FROM patch WHERE number = ? ORDER BY product LIMIT 3", (number,))]
        return [{"base": f"usi:patch:microsoft:-:{number}", "kind": "update", "type": "patch", "title": number,
                 "detail": ", ".join(products) if products else "", "how": "" if products else "kb_unknown", "version": "", "direct": True}]
    try:
        if head.startswith("usi:"):
            usi, how, kind = normalize(parse_pattern(query)), "usi", "USI"
            moved = _renamed(db).get(usi.name) if usi.type == "-" and usi.namespace is None and isinstance(usi.name, str) else None
            if moved:  # a provisional name replaced after review keeps leading to its product
                usi = Usi(usi.type, usi.namespace, usi.release, moved, usi.version, usi.qualifiers)
                how = "renamed"
        elif head.startswith("pkg:"):
            from .. import registry as registry_module
            from ..purl import from_purl

            usi, how, kind = from_purl(query, registry or registry_module.load()), "purl", "Package URL"
        elif head.startswith("cpe:"):
            text, how = from_cpe(db, query)
            usi, kind = normalize(parse_pattern(text)), "CPE"
        else:
            return None
    except UsiError as exc:
        return [{"base": "", "kind": "error", "type": "", "title": query, "detail": str(exc), "error": True}]
    version = usi.version if isinstance(usi.version, str) else ""
    base = Usi(usi.type, usi.namespace, usi.release, usi.name, None, usi.qualifiers)
    title = usi.name.replace("_", " ") if isinstance(usi.name, str) else "*"
    return [{"base": str(base), "kind": kind, "type": usi.type if isinstance(usi.type, str) else "*", "title": title,
             "detail": how, "how": how, "version": version, "direct": True}]


@functools.lru_cache(maxsize=1)
def _reviewed() -> frozenset[str]:
    from .build import reviewed_names

    return frozenset(reviewed_names())


def _renamed(db: sqlite3.Connection) -> dict[str, str]:
    """Retired product names and the name that replaced each (the redirects of the names ledger)."""
    from .ledger import redirects

    return redirects(db)


def suggest(db: sqlite3.Connection, query: str, limit: int = 20, registry=None) -> list[dict]:
    """Answers for what a person typed: words, or an identifier pasted as it is (USI, Package URL, CPE)."""
    query = " ".join(query.split())
    if not query:
        return []
    direct = _direct(db, query, registry)
    if direct is not None:
        return direct
    out = _words(db, query)
    if not out and (_PARENS_RE.search(query) or any(_TYPED_VERSION_RE.match(word) for word in query.split())):
        # A name as Windows shows it, "7-Zip 26.03 (x64)": without what is in parentheses,
        # then without its last words, one at a time, until something is found. Only for what
        # looks like a name and a version: "no such thing" must not end as "no". The last
        # version among the words taken off is kept for the answers.
        words = _PARENS_RE.sub(" ", query).split()
        dropped: list[str] = []
        if words and " ".join(words) != query:
            out = _words(db, " ".join(words))
        while not out and len(words) > 1:
            dropped.insert(0, words.pop())
            out = _words(db, " ".join(words))
        version = next((word for word in reversed(dropped) if _TYPED_VERSION_RE.match(word)), None)
        if version:
            for item in out.values():
                item["version"] = version
    items = sorted(out.values(), key=lambda item: item["_score"])[:limit]
    for item in items:
        del item["_score"]
    return items


def _words(db: sqlite3.Connection, query: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    _products(db, query, _TOKEN_RE.findall(query.lower()), out)
    _packages(db, query, out)
    return out


def _live(db: sqlite3.Connection, type_: str, namespace: str, name: str) -> list[str] | None:
    """Versions of a PyPI, npm or Go package, asked from its registry and kept for a day."""
    db.execute("CREATE TABLE IF NOT EXISTS live_versions (type TEXT, namespace TEXT, name TEXT, fetched REAL, versions TEXT, PRIMARY KEY (type, namespace, name))")
    row = db.execute("SELECT fetched, versions FROM live_versions WHERE type = ? AND namespace = ? AND name = ?", (type_, namespace, name)).fetchone()
    if row and time.time() - row[0] < LIVE_TTL:
        return json.loads(row[1])
    quoted = urllib.parse.quote
    try:
        if type_ == "pypi":
            request = urllib.request.Request(f"https://pypi.org/pypi/{quoted(name)}/json", headers={"User-Agent": USER_AGENT})
            versions = list(json.load(urllib.request.urlopen(request, timeout=20)).get("releases", {}))
        elif type_ == "npm":
            full = f"{namespace}/{name}" if namespace else name
            request = urllib.request.Request(
                f"https://registry.npmjs.org/{quoted(full, safe='@')}", headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.npm.install-v1+json"}
            )
            versions = list(json.load(urllib.request.urlopen(request, timeout=20)).get("versions", {}))
        elif type_ == "golang":
            path = f"{namespace}/{name}" if namespace else name
            escaped = re.sub(r"[A-Z]", lambda m: "!" + m.group(0).lower(), path)
            request = urllib.request.Request(f"https://proxy.golang.org/{quoted(escaped)}/@v/list", headers={"User-Agent": USER_AGENT})
            versions = urllib.request.urlopen(request, timeout=20).read().decode("utf-8").split()
            if not versions:  # a module with pseudo-versions only: /@v/list omits them, @latest gives the last one
                request = urllib.request.Request(f"https://proxy.golang.org/{quoted(escaped)}/@latest", headers={"User-Agent": USER_AGENT})
                versions = [json.load(urllib.request.urlopen(request, timeout=20))["Version"]]
        else:
            return None
    except (urllib.error.URLError, OSError, ValueError):
        return json.loads(row[1]) if row else None
    db.execute("INSERT OR REPLACE INTO live_versions VALUES (?, ?, ?, ?, ?)", (type_, namespace, name, time.time(), json.dumps(versions)))
    db.commit()
    return versions


def versions(db: sqlite3.Connection, base: str, live: bool = True) -> dict:
    """Versions known for a base identifier (an identifier without version, or a distribution pattern)."""
    usi = normalize(parse_pattern(base))
    if usi.type == "-":
        found: dict[str, set[str]] = {}
        # Every CPE name converted to this product, whatever vendor and product NVD wrote.
        # The firmware of a hardware model carries the model in the namespace.
        low = f"usi:-:{usi.namespace if isinstance(usi.namespace, str) else '-'}:-:{usi.name}:"
        for (text,) in db.execute("SELECT DISTINCT usi FROM cpe WHERE usi >= ? AND usi < ? AND deprecated = 0", (low, low[:-1] + ";")):
            version = text.split("?", 1)[0][len(low):]
            if version and version != "*":
                found.setdefault(version, set()).add("NVD")
        # Packages of another release channel (Nightly, Beta...) are not versions of the product.
        for (package_id,) in db.execute("SELECT key FROM product_alias WHERE kind = 'winget' AND slug = ? AND basis NOT LIKE '%channel %'", (usi.name,)):
            for (version,) in db.execute("SELECT version FROM winget WHERE package_id = ?", (package_id,)):
                found.setdefault(version, set()).add("winget")
        ordered = sorted(found, key=natural, reverse=True)
        return {"groups": [{"label": "", "versions": [{"version": v, "source": "+".join(sorted(found[v]))} for v in ordered]}], "live": False}
    if usi.type in DISTRO:
        where, args = "type = ? AND name = ?", [usi.type, usi.name]
        if usi.namespace is not ANY:
            where, args = where + " AND namespace = ?", args + [usi.namespace]
        if usi.release not in (ANY, None):
            where, args = where + " AND release = ?", args + [usi.release]
        groups: dict[tuple[str, str], list] = {}
        for namespace, release, version, pocket in db.execute(f"SELECT namespace, release, version, pocket FROM package INDEXED BY package_name WHERE {where}", args):
            groups.setdefault((namespace, release), []).append({"version": version, "source": pocket or ""})
        ordered = sorted(groups, key=lambda k: (k[0], natural(k[1])), reverse=True)
        return {"groups": [
            {"label": f"{ns} {rel}".strip(), "namespace": ns, "release": rel, "versions": sorted(groups[(ns, rel)], key=lambda v: natural(v["version"]), reverse=True)}
            for ns, rel in ordered
        ], "live": False}
    namespace = usi.namespace if isinstance(usi.namespace, str) else ""
    listed = [v for (v,) in db.execute(
        "SELECT version FROM package INDEXED BY package_name WHERE name = ? AND type = ? AND namespace = ?", (usi.name, usi.type, namespace)
    )]
    asked = False
    if not listed and live:
        fetched = _live(db, usi.type, namespace, usi.name)
        asked = fetched is not None
        listed = fetched or []
    ordered = sorted(set(listed), key=natural, reverse=True)
    return {"groups": [{"label": "", "versions": [{"version": v, "source": REGISTRY.get(usi.type, "")} for v in ordered]}], "live": asked}


def build(base: str, version: str = "", namespace: str = "", release: str = "") -> str:
    """Assemble the final identifier. Raises UsiError when it is not valid."""
    usi = parse_pattern(base)
    if version.strip() == "-":  # as the search page says: "-" is not a version
        raise UsiError("a version is never '-': leave it empty for the product itself")
    fields = {"version": version.strip() or None}
    if namespace:
        fields["namespace"] = namespace
    if release:
        fields["release"] = release
    return str(normalize(Usi(usi.type, fields.get("namespace", usi.namespace), fields.get("release", usi.release), usi.name, fields["version"], usi.qualifiers)))


_CPE_SPLIT_RE = re.compile(r"(?<!\\):")


def _cpe_rows(db: sqlite3.Connection, base: str):
    """CPE rows converted to ``base`` (an identity without version) or to one of its versions."""
    for name, usi, deprecated in db.execute("SELECT name, usi, deprecated FROM cpe WHERE usi >= ? AND usi < ?", (base, base + "￿")):
        if usi[len(base):len(base) + 1] in ("", ":", "?"):
            yield name, usi.split("?", 1)[0], bool(deprecated)


def cpes(db: sqlite3.Connection, text: str, limit: int = 200) -> dict:
    """Every NVD CPE name associated with an identifier.

    ``products`` are the CPE vendor/product pairs that convert to the product,
    whatever the version. ``names`` are the CPE names of the exact identifier:
    of that version when the identifier has one, of the product itself
    otherwise. For a package (deb, rpm, pypi...) there is no CPE of its own:
    ``related`` gives the product of the same name, whose versions differ.
    """
    usi = normalize(parse_pattern(text))
    out = {"usi": str(usi), "products": [], "names": [], "total": 0, "related": None}
    if usi.type != "-":
        slug, basis = product_of_package(db, usi)
        if slug:
            out["related"] = cpes(db, f"usi:-:-:-:{slug}", limit)
            out["related"]["basis"] = basis
        return out
    product = Usi(usi.type, usi.namespace, usi.release, usi.name)
    base = product.identity
    wanted = None if usi.version in (None, ANY) else usi.without_qualifiers().identity
    pairs: dict[tuple[str, str, str], list] = {}
    exact = []
    for name, identity, deprecated in _cpe_rows(db, base):
        fields = _CPE_SPLIT_RE.split(name)
        entry = pairs.setdefault((fields[2], fields[3], fields[4]), [0, 0, set()])
        entry[1 if deprecated else 0] += 1
        if not deprecated:
            entry[2].add(fields[10])
        if identity == (wanted or base):
            exact.append({"cpe": name, "deprecated": deprecated})
    for (part, vendor, cpe_product), (active, deprecated, platforms) in sorted(pairs.items(), key=lambda kv: (-kv[1][0], kv[0])):
        # When NVD writes every name of the pair for one platform (node.js, wordpress...), the pattern says so.
        platform = next(iter(platforms)) if len(platforms) == 1 else "*"
        out["products"].append({
            "cpe": ":".join(["cpe", "2.3", part, vendor, cpe_product] + ["*"] * 5 + [platform, "*", "*"]),
            "names": active, "deprecated_names": deprecated,
        })
    exact.sort(key=lambda item: (item["deprecated"], item["cpe"]))
    out["total"] = len(exact)
    out["names"] = exact[:limit]
    return out


_EPOCH_RE = re.compile(r"^\d+:")
_PACKAGING_RE = re.compile(r"[+~](?:dfsg|ds|repack|really|git|svn|bzr|cvs|deb|ubuntu|nmu|b\d)", re.I)


def upstream_version(type_: str, version: str) -> str:
    """The publisher's version a distribution package is built from, read from the package version:
    ``8.5.0-2ubuntu10.6`` and ``1:8.5.0+dfsg-1`` are built from ``8.5.0``. It is a reading aid, not identity."""
    text = _EPOCH_RE.sub("", version)
    if type_ in ("deb", "rpm") and "-" in text:
        text = text.rsplit("-", 1)[0]
    elif type_ == "apk":
        text = re.sub(r"-r\d+$", "", text)
    return _PACKAGING_RE.split(text, 1)[0]


def _product_named(db: sqlite3.Connection, name: str) -> str | None:
    """The product a package name designates, when exactly one does."""
    key = naming.compact(name)
    slugs = [s for (s,) in db.execute("SELECT slug FROM product_alias WHERE kind = 'name' AND namespace = '' AND key = ?", (key,))]
    if len(slugs) > 1:
        slugs = [s for s in slugs if naming.compact(s) == key]
    return slugs[0] if len(slugs) == 1 else None


# What NVD writes in target_sw for the packages of each registry.
ECOSYSTEM = {"npm": ("node.js",), "pypi": ("python",), "gem": ("ruby", "rails"), "cargo": ("rust",), "golang": ("go",)}


def product_of_package(db: sqlite3.Connection, usi: Usi) -> tuple[str | None, str]:
    """The product a package belongs to, and why. None when nothing designates exactly one product.

    A distribution package is linked through its source package. A language
    package is linked to the product of that name NVD lists for its ecosystem;
    for a scoped npm package (``@angular/core``) the scope names the project.
    """
    if not isinstance(usi.name, str):
        return None, ""
    if usi.type in DISTRO:
        row = db.execute("SELECT source FROM package INDEXED BY package_name WHERE name = ? AND type = ? AND source IS NOT NULL LIMIT 1", (usi.name, usi.type)).fetchone()
        source = row[0] if row else usi.name
        return _product_named(db, source), "source package " + source
    scope = usi.namespace.lstrip("@") if isinstance(usi.namespace, str) and usi.namespace.startswith("@") else None
    candidates = [(scope + usi.name, "package name"), (scope, "package scope")] if scope else [(usi.name, "package name")]
    for candidate, what in candidates:
        key = naming.compact(candidate)
        slugs = sorted({s for (s,) in db.execute("SELECT slug FROM product_alias WHERE kind = 'name' AND namespace = '' AND key = ?", (key,))})
        listed = []
        for slug in slugs:
            for (pair,) in db.execute("SELECT key FROM product_alias WHERE kind = 'cpe' AND slug = ? AND namespace = ''", (slug,)).fetchall():
                vendor, _, product = pair.partition(":")
                if any(db.execute("SELECT 1 FROM cpe WHERE vendor = ? AND product = ? AND deprecated = 0 AND usi LIKE ? LIMIT 1",
                                  (vendor, product, f"%tsw={platform}%")).fetchone() for platform in ECOSYSTEM.get(usi.type, ())):
                    listed.append(slug)
                    break
        if len(listed) == 1:
            return listed[0], f"{what}; NVD lists this product for {ECOSYSTEM[usi.type][0]}"
        if not listed and not scope:
            slug = _product_named(db, candidate)
            if slug:
                return slug, what
    return None, ""


def relations(db: sqlite3.Connection, text: str, limit: int = 60) -> dict:
    """What an identifier is linked to. A link is never a synonym: each side is a thing of its own.

    - a distribution package: the product and version it is built from;
    - a product version: the packages built from it, which are the more precise identifiers;
    - an update (KB): the build it brings each product to, and the update it replaces;
    - a product build: the updates that bring it.
    """
    usi = normalize(parse_pattern(text))
    out = {"usi": str(usi), "product": None, "packages": [], "builds": [], "patches": [], "supersedes": []}
    if not isinstance(usi.name, str):
        return out
    version = usi.version if isinstance(usi.version, str) else None
    if usi.type in DISTRO or usi.type in ECOSYSTEM:
        slug, basis = product_of_package(db, usi)
        if slug:
            built_from = upstream_version(usi.type, version) if version and usi.type in DISTRO else version
            out["product"] = {"usi": f"usi:-:-:-:{slug}" + (f":{built_from}" if built_from else ""), "basis": basis}
    elif usi.type == "patch":
        seen = {}
        for product, build, supersedes, slug, arch in db.execute(
            "SELECT product, build, supersedes, slug, arch FROM patch WHERE number = ? ORDER BY product", (usi.name,)
        ):
            target = f"usi:-:-:-:{slug}:{build}" if slug else None
            entry = seen.setdefault((target, product if not slug else None, build), {"usi": target, "product": product, "build": build, "arch": []})
            if arch and arch not in entry["arch"]:
                entry["arch"].append(arch)
            if supersedes and supersedes not in out["supersedes"]:
                out["supersedes"].append(supersedes)
        out["builds"] = list(seen.values())[:limit]
        out["supersedes"] = [f"usi:patch:microsoft:-:{s}" if s.startswith("KB") else s for s in out["supersedes"]][:limit]
    elif usi.type == "-" and usi.namespace is None:
        if version:
            out["patches"] = [f"usi:patch:{authority}:-:{number}" for authority, number in db.execute(
                "SELECT DISTINCT authority, number FROM patch WHERE slug = ? AND build = ? ORDER BY number", (usi.name, version))][:limit]
        names = {usi.name} | {key.partition(":")[2] for (key,) in db.execute(
            "SELECT key FROM product_alias WHERE kind = 'cpe' AND slug = ? AND namespace = ''", (usi.name,))}
        marks = ",".join("?" * len(names))
        found = []
        for type_, namespace, release, name, package_version in db.execute(
            f"SELECT type, namespace, release, name, version FROM package INDEXED BY package_source WHERE source IN ({marks}) AND type IN ('deb', 'rpm', 'apk')", list(names)
        ):
            if version is None or upstream_version(type_, package_version) == version:
                found.append((namespace, tuple(natural(release)), type_, name, release, package_version))
        found.sort(reverse=True)
        out["packages_total"] = len(found)
        if version:
            out["packages"] = [{"usi": _text(t, ns, rel, name, v), "where": f"{ns} {rel}"} for ns, _, t, name, rel, v in found[:limit]]
        else:  # without a version, only say where the product is packaged
            places = sorted({(ns, rel_key, rel) for ns, rel_key, _, _, rel, _ in found}, reverse=True)
            out["packaged_in"] = [f"{ns} {rel}" for ns, _, rel in places]
    return out


def _text(type_, namespace, release, name, version) -> str:
    return str(normalize(Usi(type_, namespace or None, release or None, name, version)))


__all__ = ["UsiError", "build", "cpes", "natural", "relations", "suggest", "upstream_version", "versions"]
