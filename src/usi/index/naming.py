"""One simple name per product.

NVD spreads many products over several vendors (``notepad-plus-plus:notepad++``,
``don_ho:notepad++``, ``notepad_plus_plus:notepad++``) and reuses one product
string for unrelated programs (``git-scm:git`` and the Jenkins plugin
``jenkins:git``). This module decides, for every (vendor, product) pair, which
pairs are the same product and which product gets the plain name.

Rules, in order:

1. Hardware is a model, ``<vendor>_<product>``, and the device is named
   ``hardware`` under it (``usi:-:dell_latitude_7440:-:hardware``), whatever
   is decided for a product of the same vendor and name.
2. A reviewed decision in ``registry/products/overrides.yaml`` wins.
3. An operating system or application ``<model>_firmware`` is the firmware of that model,
   named ``firmware`` under the model.
4. Pairs sharing a product string are the same product when NVD deprecated one
   into the other, when the vendor is just the product's own name
   (``curl_project``, ``notepad-plus-plus``), or when the smaller one lists the
   same versions as the larger one and neither is a plugin of something else.
5. The plain name (``git``) goes to the group named after the product, else to
   a group holding at least 80 % of the names. Generic words (``server``,
   ``agent``) are never used alone.
6. Every other group is ``<vendor>_<product>``.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from .cpe_names import FIRMWARE_RULE, HARDWARE_RULE, firmware_model, hardware_model, slugify

DOMINANT = 0.8
_COMPACT_RE = re.compile(r"[^a-z0-9]")


def compact(text: str) -> str:
    """A key that ignores case, spaces and punctuation, but keeps ``+`` and ``#`` apart from nothing."""
    text = text.lower().replace("+", "plus").replace("#", "sharp").replace("&", "and")
    return _COMPACT_RE.sub("", text)


def trivial(vendor: str, product: str) -> bool:
    """The vendor is the product's own name: it says nothing about who else might use the name."""
    v, p = compact(vendor), compact(product)
    return bool(p) and v in (p, p + "project", "the" + p, p + "team", p + "org")


class Pair:
    __slots__ = ("active", "deprecated", "versions", "tsw")

    def __init__(self) -> None:
        self.active = 0
        self.deprecated = 0
        self.versions: set[str] = set()
        self.tsw: Counter = Counter()

    @property
    def weight(self) -> int:
        return self.active or self.deprecated

    @property
    def plugin_of(self) -> str | None:
        """The platform this pair is a plugin or module of, when nearly all its names say so."""
        if not self.tsw:
            return None
        value, count = self.tsw.most_common(1)[0]
        return value if value and count >= DOMINANT * sum(self.tsw.values()) else None


def assign(pairs: dict[tuple[str, str, str], Pair], edges: set[tuple[tuple, tuple]], overrides: dict[str, str],
           generic: set[str], merges: dict[str, str] | None = None) -> dict[tuple[str, str, str], tuple[str | None, str, str]]:
    """Return {(part, vendor, product): (namespace, slug, basis)}.

    overrides gives a pair a name of its own. merges says a pair is another
    name of an existing product (a synonym): it joins that product and does not
    prevent the product from holding its plain name.
    """
    out: dict[tuple, tuple] = {}
    merges = merges or {}
    merged: dict[tuple, str] = {}
    by_product: dict[str, list[tuple]] = defaultdict(list)
    for key in pairs:
        part, vendor, product = key
        if part == "h":  # a device is its model, whatever is decided for a product of the same vendor and name
            out[key] = (hardware_model(part, vendor, product), "hardware", HARDWARE_RULE)
        elif f"{vendor}:{product}" in overrides:
            out[key] = (None, overrides[f"{vendor}:{product}"], "reviewed decision")
        elif f"{vendor}:{product}" in merges:
            merged[key] = merges[f"{vendor}:{product}"]
        elif firmware_model(part, vendor, product):
            out[key] = (firmware_model(part, vendor, product), "firmware", FIRMWARE_RULE)
        else:
            by_product[product].append(key)

    linked = defaultdict(set)
    for a, b in edges:
        linked[a].add(b)
        linked[b].add(a)

    taken = {slug for namespace, slug, _ in out.values() if namespace is None}
    prefixed: list[tuple[list[tuple], str, str, str]] = []
    for product, keys in by_product.items():
        keys.sort(key=lambda k: (-pairs[k].weight, k))
        parent = {k: k for k in keys}

        def find(k):
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        reason = {}
        for k in keys:  # deprecated into another pair of the same product string
            for other in linked[k]:
                if other in parent and find(other) != find(k):
                    parent[find(k)] = find(other)
                    reason[k] = "NVD deprecated one name into the other"
        own = [k for k in keys if trivial(k[1], product)]
        for k in own[1:]:
            parent[find(k)] = find(own[0])
            reason[k] = "vendor is the product's own name"
        anchors = [k for k in keys if pairs[k].plugin_of is None]
        if anchors:
            # The largest pair that is not a plugin is the main one. A vendor named
            # after the product ("git_project") is a placeholder for it.
            anchor = anchors[0]
            if own and pairs[own[0]].plugin_of is None and find(own[0]) != find(anchor):
                parent[find(own[0])] = find(anchor)
            reference = set().union(*(pairs[k].versions for k in keys if find(k) == find(anchor)))
            for k in anchors:
                versions = pairs[k].versions
                if find(k) != find(anchor) and len(versions) >= 3 and len(versions & reference) >= DOMINANT * len(versions):
                    parent[find(k)] = find(anchor)
                    reason[k] = "lists the same versions as the main one"
        groups: dict[tuple, list[tuple]] = defaultdict(list)
        for k in keys:
            groups[find(k)].append(k)
        ranked = sorted(groups.values(), key=lambda g: -sum(pairs[k].weight for k in g))
        total = sum(pairs[k].weight for k in keys) or 1
        winner, why = None, ""
        if compact(product) in generic:
            why = "generic word, never used alone"
        elif own and any(pairs[k].plugin_of is None for k in groups[find(own[0])]):
            winner, why = groups[find(own[0])], "vendor is the product's own name"
        elif len(ranked) == 1:
            winner, why = ranked[0], "only one product has this name"
        elif sum(pairs[k].weight for k in ranked[0]) >= DOMINANT * total:
            winner, why = ranked[0], "holds most of the names"
        for group in ranked:
            lead = group[0]
            if group is winner and slugify(product) not in taken:
                slug = slugify(product)
                taken.add(slug)
                for k in group:
                    out[k] = (None, slug, reason.get(k, why))
            elif group is winner:
                prefixed.append((group, lead[1], product, "the plain name is already used by another product"))
            elif winner is not None:
                prefixed.append((group, lead[1], product, "another product has the plain name"))
            else:
                prefixed.append((group, lead[1], product, why or "no product clearly owns the plain name"))
    for group, vendor, product, why in prefixed:
        base = slug = slugify(f"{vendor}_{product}")
        number = 2
        while slug in taken:  # two different pairs whose names reduce to the same slug
            slug = f"{base}.{number}"
            number += 1
        taken.add(slug)
        for k in group:
            out[k] = (None, slug, why)
    for key, slug in merged.items():
        out[key] = (None, slug, "reviewed decision: another name of this product")
    # A pair that only exists as deprecated names follows the pair that replaced it.
    for key, pair in pairs.items():
        if pair.active == 0 and not out.get(key, (0, 0, ""))[2].startswith("reviewed decision"):
            targets = {out[t][:2] for t in linked[key] if t in out and pairs[t].active}
            if len(targets) == 1:
                namespace, slug = targets.pop()
                out[key] = (namespace, slug, "NVD deprecated this name into another product name")
    return out
