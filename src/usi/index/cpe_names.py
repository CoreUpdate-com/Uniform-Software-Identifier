"""Mechanical conversion of NVD CPE names to USI product identifiers.

This is the automatic first pass: every CPE name gets an identifier, and the
result is marked ``auto``. It does not merge products that NVD lists under
several vendors and it does not yet route plugins and modules to their
ecosystem; a reviewed mapping replaces it entry by entry.

Rules:
- the unit is the (part, vendor, product) pair;
- the slug is the product string when a single vendor uses it among the names
  that are not deprecated, otherwise ``<vendor>_<product>``;
- hardware is a model, ``<vendor>_<product>``, and the device itself is the
  component ``hardware`` under it: ``usi:-:<vendor>_<model>:-:hardware``;
- an operating system or application ``<model>_firmware`` is the firmware of that
  model, whether or not NVD lists the hardware: ``usi:-:<vendor>_<model>:-:firmware:<version>``;
- the CPE ``update`` is appended to the version; version ``-`` gives an
  identifier without version, version ``*`` a pattern;
- language, sw_edition, target_sw and target_hw become qualifiers;
- a deprecated name takes the identifier of the name that replaces it, unless it
  was split into several names, in which case it keeps its own.
"""

from __future__ import annotations

import re

from ..ident import ANY, Usi, UsiError
from ..types import normalize

_SLUG_BAD_RE = re.compile(r"[^a-z0-9._+-]+")
_FIELD_SPLIT_RE = re.compile(r"(?<!\\):")
_UNESCAPE_RE = re.compile(r"\\(.)")
_DOTTED_RELEASE_RE = re.compile(r"\d\.\d\d")
FIELDS = ("part", "vendor", "product", "version", "update", "edition", "language", "sw_edition", "target_sw", "target_hw", "other")


def split(name: str) -> dict[str, str] | None:
    """Split a CPE 2.3 formatted string. Values keep ``*`` and ``-``; escapes are removed."""
    parts = _FIELD_SPLIT_RE.split(name)
    if len(parts) != 13 or parts[0] != "cpe" or parts[1] != "2.3":
        return None
    out = {}
    for key, raw in zip(FIELDS, parts[2:]):
        out[key] = raw if raw in ("*", "-") else _UNESCAPE_RE.sub(r"\1", raw)
    return out


def slugify(text: str) -> str:
    text = text.lower()
    if text.startswith("."):
        text = "dot" + text[1:]
    text = _SLUG_BAD_RE.sub("_", text).lstrip("_-.+").rstrip("_")
    return text or "unnamed"


FIRMWARE_RULE = "firmware of a hardware model"
HARDWARE_RULE = "hardware model"
MODEL_RULES = (FIRMWARE_RULE, HARDWARE_RULE)


def hardware_model(part: str, vendor: str, product: str) -> str | None:
    """The model slug when the pair is a device ("h:dell:latitude_7440"): its identifier is ``usi:-:<model>:-:hardware``."""
    return slugify(f"{vendor}_{product}") if part == "h" else None


def firmware_model(part: str, vendor: str, product: str) -> str | None:
    """The hardware model slug when the pair is the firmware of a model ("o:dell:latitude_7440_firmware").
    NVD writes some firmware as applications ("a:cisco:rv082_dual_wan_vpn_router_firmware"): the same product."""
    if part in ("a", "o") and product.endswith("_firmware") and slugify(product[: -len("_firmware")]) != "unnamed":
        return slugify(f"{vendor}_{product[: -len('_firmware')]}")
    return None


def _rule(rule) -> dict | None:
    return {"product": rule} if isinstance(rule, str) else rule


class Converter:
    """Holds what the whole dictionary says about pairs, then converts names one by one."""

    def __init__(self, names: dict | None = None, branches: dict | None = None, components: dict | None = None,
                 shifted: set[tuple[str, str]] | None = None) -> None:
        # {(vendor, product)} where NVD wrote the version in the product field ("siteminder_federation:12.0").
        self.shifted = shifted or set()
        # {vendor: {"products": {cpe product: rule}, "in_version": {token: rule}}}: reviewed rules for
        # vendors whose technical components NVD writes under marketing products, or inside the
        # version field ("sap_basis_757"). A rule is a product name, or {product, variant}.
        self.components = components or {}
        # {(product name, edition): branch name}: NVD sometimes records a branch
        # (Firefox ESR) as an edition of the main product.
        self.branches = branches or {}
        # {(part, vendor, product): (namespace, slug, basis)} decided by usi.index.naming
        # for the whole dictionary. Without it, the fallback below looks at vendors only.
        self.names = names or {}
        self.vendors: dict[str, set[str]] = {}  # product string -> vendors using it (parts a and o, not deprecated)

    def observe(self, name: str, deprecated: bool) -> None:
        fields = split(name)
        if fields is None or deprecated:
            return
        if fields["part"] != "h":
            self.vendors.setdefault(fields["product"], set()).add(fields["vendor"])

    def product(self, fields: dict[str, str]) -> tuple[str | None, str]:
        """Return (namespace, slug) for a pair."""
        vendor, product = fields["vendor"], fields["product"]
        decided = self.names.get((fields["part"], vendor, product))
        if decided:
            return decided[0], decided[1]
        prefixed = slugify(f"{vendor}_{product}")
        if fields["part"] == "h":
            return prefixed, "hardware"
        model = firmware_model(fields["part"], vendor, product)
        if model:
            return model, "firmware"
        if len(self.vendors.get(product, ())) <= 1:
            return None, slugify(product)
        return None, prefixed

    def component(self, fields: dict[str, str]) -> tuple[str, str, str | None] | None:
        """(product name, version, variant) when a reviewed rule names the technical component behind this CPE name."""
        rules = self.components.get(fields["vendor"])
        if not rules:
            return None
        version = fields["version"]
        rule = _rule((rules.get("products") or {}).get(fields["product"]))
        if version not in ("*", "-"):
            low = version.lower()
            for token in sorted(rules.get("in_version") or {}, key=len, reverse=True):
                if low == token or low.startswith(token + "_"):
                    # "sap_basis_757": the component, then its release. The component alone gives no version.
                    hidden, version = _rule(rules["in_version"][token]), version[len(token) + 1:] or "-"
                    # When the NVD product is a component shipped inside the one the token names (the ICM
                    # of kernel "krnl64uc_7.22"), the token only gives the release and the build variant.
                    if rule and rule.get("part_of") == hidden["product"]:
                        rule = {"product": rule["product"], "variant": hidden.get("variant") or rule.get("variant")}
                    else:
                        rule = hidden
                    break
        if rule is None:
            return None
        # NVD writes the release of some components both ways ("757", "7.57"): the component's own notation wins.
        if rule["product"] in (rules.get("undotted") or ()) and _DOTTED_RELEASE_RE.fullmatch(version):
            version = version.replace(".", "")
        # "patch_level10", "sp_level_0031": a level, written after the release like the vendor's own numbering.
        update = fields["update"]
        if version not in ("*", "-") and update not in ("*", "-"):
            for prefix in sorted(rules.get("levels") or (), key=len, reverse=True):
                if update.startswith(prefix) and update[len(prefix):].isdigit():
                    version, fields["update"] = f"{version}.{int(update[len(prefix):])}", "*"
                    break
        return rule["product"], version, rule.get("variant")

    def slug_of(self, fields: dict[str, str]) -> tuple[str | None, str]:
        """(namespace, product name) of a CPE name, component rules included."""
        found = self.component(fields)
        return (None, found[0]) if found else self.product(fields)

    def convert(self, name: str) -> str | None:
        fields = split(name)
        if fields is None:
            return None
        namespace, slug = self.product(fields)
        version, variant = fields["version"], None
        found = self.component(fields)
        if found:
            namespace, (slug, version, variant) = None, found
        if (fields["vendor"], fields["product"]) in self.shifted and version in ("*", "-"):
            version = fields["product"]
        if version == "*":
            version = ANY
        elif version == "-":
            version = None
        elif fields["update"] not in ("*", "-"):
            version = f"{version}-{fields['update']}"
        qualifiers = []
        edition = fields["sw_edition"] if fields["sw_edition"] not in ("*", "-") else fields["edition"]
        branch = self.branches.get((slug, edition.lower())) if namespace is None else None
        if branch:
            slug, edition = branch, "*"
        if variant and edition in ("*", "-", ""):
            edition = variant
        for key, value in (("lang", fields["language"]), ("edition", edition), ("tsw", fields["target_sw"]), ("arch", fields["target_hw"])):
            if value not in ("*", "-", ""):
                qualifiers.append((key, value))
        try:
            return str(normalize(Usi("-", namespace, None, slug, version, tuple(qualifiers))))
        except UsiError:
            return None
