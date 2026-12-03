"""From a display name to a product name.

Three ways, tried in this order, and the answer always says which one applied:

    family   a rule of registry/products/families.yaml: a component of a known product
    name     the name is one the dictionary knows for exactly one product
    part     the name starts with the name of exactly one product ("citrix workspace
             inside"): it is a part of that product, and its version is not the product's
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import yaml

from .. import _paths
from . import naming

ROOT = _paths.root()
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def owners(db: sqlite3.Connection) -> set[str]:
    """Products that own their plain name beyond doubt: "python" next to "microsoft_python"."""
    return {
        slug for (slug,) in db.execute(
            "SELECT DISTINCT slug FROM product_alias WHERE kind = 'cpe' AND namespace = '' AND basis IN "
            "('vendor is the product''s own name', 'NVD deprecated one name into the other', 'reviewed decision')"
        )
    }


class _Lazy:
    """A read-only mapping that asks for each key when it is needed, and remembers the answer."""

    def __init__(self, ask) -> None:
        self.ask, self.seen = ask, {}

    def get(self, key):
        if key not in self.seen:
            found = self.ask(key)
            self.seen[key] = set(found) if found else None
        return self.seen[key]


class NameIndex:
    def __init__(self, db: sqlite3.Connection | None = None, registry_root: Path | None = None, source=None) -> None:
        """Names come from the dictionary file (``db``), or, one at a time, from the static
        files of ``usi export`` (``source``, a :class:`usi.index.static.StaticData`)."""
        if source is not None:
            self.keys = _Lazy(source.names)
            self.owners = source.owners()
        else:
            self.keys: dict[str, set[str]] = {}
            for key, slug in db.execute("SELECT key, slug FROM product_alias WHERE kind = 'name' AND namespace = ''"):
                self.keys.setdefault(key, set()).add(slug)
            self.owners = owners(db)
        rules = yaml.safe_load(((registry_root or ROOT / "registry") / "products" / "families.yaml").read_text(encoding="utf-8"))
        self.families = [(re.compile(r["match"]), r["product"], r.get("version", "drop")) for r in rules["families"]]

    def family(self, key: str) -> tuple[str, str] | None:
        """(product, version rule) of the first family rule that matches. The version rule is
        "keep", "drop", or a template such as "1.8.0_{1}" filled from the groups of the match."""
        for pattern, product, version in self.families:
            match = pattern.search(key)
            if match:
                if version not in ("keep", "drop"):
                    version = "=" + version.format("", *match.groups())  # {1} is the first group
                return product, version
        return None

    def lookup(self, key: str) -> tuple[str | None, str, bool]:
        """Return (product name or None, how it was found, whether the entry carries the product's version).

        ``key`` is a display name without version, architecture or language, in lowercase.
        """
        rule = self.family(key)
        if rule:
            return rule[0], "family", rule[1] == "keep"
        compact = naming.compact(key)
        found = self.keys.get(compact)
        if found:
            if len(found) == 1:
                return next(iter(found)), "name", True
            plain = [slug for slug in found if naming.compact(slug) == compact and slug in self.owners]
            if len(plain) == 1:
                return plain[0], "name", True
            return None, "several products have this name", False
        tokens = key.split()
        for size in range(len(tokens) - 1, 1, -1):
            found = self.keys.get(naming.compact(" ".join(tokens[:size])))
            if found and len(found) == 1:
                return next(iter(found)), "part", False
        return None, "not in the dictionary", False

    def lookup_identifier(self, identifier: str) -> tuple[str | None, str, bool]:
        """Same for a dotted identifier such as an AppX name (``Microsoft.WindowsCalculator``)."""
        words = _CAMEL_RE.sub(" ", identifier.replace(".", " ").replace("_", " ")).lower()
        product, how, keep = self.lookup(words)
        return product, how, keep and how != "part"
