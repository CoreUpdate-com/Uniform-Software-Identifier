"""From a display name to a product name.

Three ways, tried in this order, and the answer always says which one applied:

    family   a rule of registry/products/families.yaml: a component of a known product
    name     the name is one the dictionary knows for exactly one product, possibly
             followed by a version, an edition or a language ("citrix workspace 2507",
             "microsoft 365 apps for business")
    part     the name starts with the name of exactly one product and the rest names a
             component ("citrix workspace inside", "lenovo vantage service"): it is a part
             of that product, and its version is not the product's

The prefix is safe only when the rest says "component", and names no other product
("... plug-in for <another product>", "... Data Tools"). "Microsoft Azure Information
Protection" is not Azure, "Windows Mobile Extension SDK" is not Windows Mobile: a rest
without a component word, or with a word that names another product, finds nothing.
The prefix is the longest known name of two words or more, and never a generic word
or a name of two characters.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from pathlib import Path

import yaml

from .. import _paths
from . import naming

ROOT = _paths.root()
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
# Words after a product name that still name the product itself.
_VERSION_WORD_RE = re.compile(r"^(v?\d+([._-]\d+)*[a-z]?|\d{4}|ltsr|lts|cu\d+|sp\d+|r\d+|x64|x86|arm64|\(?(64|32)-bit\)?)$")
_SAME_PRODUCT = {"-", "for", "edition", "business", "enterprise", "home", "professional", "pro", "education", "student", "standard",
                 "english", "français", "francais", "deutsch", "español", "espanol", "italiano", "nederlands", "português", "portugues",
                 "version", "localdb", "express", "voor", "bedrijven", "für", "unternehmen", "pour", "entreprise", "entreprises", "para", "empresas"}
# Words after a product name that make the entry a component of it.
_COMPONENT = {"inside", "plugin", "plug-in", "plugins", "add-in", "addin", "add-ins", "addins", "extension", "extensions", "service", "services",
              "helper", "provider", "component", "components", "mui", "pack", "update", "updater", "installer", "libs", "headers",
              "redistributables", "driver", "drivers", "core", "module", "modules", "agent", "launcher", "connector", "integration"}
# Words after a product name that name another product.
_OTHER_PRODUCT = {"sdk", "reader", "code", "webview2", "viewer", "maintenance", "studio", "server", "kit", "shell", "player", "browser"}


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
        root = (registry_root or ROOT / "registry") / "products"
        rules = yaml.safe_load((root / "families.yaml").read_text(encoding="utf-8"))
        overrides = yaml.safe_load((root / "overrides.yaml").read_text(encoding="utf-8")) or {}
        self.generic = {naming.compact(word) for word in overrides.get("generic") or ()}
        self.families = [(re.compile(r["match"]), r["product"], r.get("version", "drop"), tuple(r.get("systems") or ())) for r in rules["families"]]
        builtin = yaml.safe_load((root / "builtin.yaml").read_text(encoding="utf-8")) if (root / "builtin.yaml").exists() else {}
        self.systems = {entry["system"]: (entry["product"], {naming.compact(unicodedata.normalize("NFC", name)) for name in entry["names"]})
                        for entry in (builtin or {}).get("systems") or ()}

    def builtin(self, system: str, name: str) -> str | None:
        """The product of the system ``name`` is built into (registry/products/builtin.yaml), if it is one."""
        product, names = self.systems.get(system, (None, ()))
        return product if naming.compact(unicodedata.normalize("NFC", name)) in names else None  # macOS writes "é" as "e" and an accent

    def family(self, key: str, system: str = "windows") -> tuple[str, str] | None:
        """(product, version rule) of the first family rule that matches. The version rule is
        "keep", "drop", or a template such as "1.8.0_{1}" filled from the groups of the match.
        A rule with ``systems`` applies to the names of those systems only."""
        for pattern, product, version, systems in self.families:
            if systems and system not in systems:
                continue
            match = pattern.search(key)
            if match:
                if version not in ("keep", "drop"):
                    version = "=" + version.format("", *match.groups())  # {1} is the first group
                return product, version
        return None

    def lookup(self, key: str, system: str = "windows") -> tuple[str | None, str, bool]:
        """Return (product name or None, how it was found, whether the entry carries the product's version).

        ``key`` is a display name without version, architecture or language, in lowercase,
        as the inventory of ``system`` reports it.
        """
        rule = self.family(key, system)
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
            if not found:
                continue
            if len(found) != 1:
                break  # the longest known name is ambiguous: a shorter one would only be a guess
            product, rest = next(iter(found)), tokens[size:]
            if len(naming.compact(product)) <= 2 or naming.compact(product) in self.generic:
                break
            if all(_VERSION_WORD_RE.match(word) or word in _SAME_PRODUCT for word in rest):
                return product, "name", True
            if any(word in _OTHER_PRODUCT for word in rest) or not any(word in _COMPONENT for word in rest):
                break
            if "for" in rest or "pour" in rest:
                break  # "plug-in for <another product>": a part of which one is not said by the name
            return product, "part", False
        return None, "not in the dictionary", False

    def lookup_identifier(self, identifier: str) -> tuple[str | None, str, bool]:
        """Same for a dotted identifier such as an AppX name (``Microsoft.WindowsCalculator``)."""
        words = _CAMEL_RE.sub(" ", identifier.replace(".", " ").replace("_", " ")).lower()
        product, how, keep = self.lookup(words)
        return product, how, keep and how != "part"
