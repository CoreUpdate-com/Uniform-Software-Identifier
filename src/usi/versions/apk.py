"""Alpine (apk-tools) version ordering.

Format: ``digits{.digits}[letter]{_suffix[digits]}[~hash][-r<digits>]``.
Checked against ``apk version -t`` (see tools/vercmp_conformance.py). Strings
that do not match the format compare as plain text.
"""

from __future__ import annotations

import re

_PRE = {"alpha": -4, "beta": -3, "pre": -2, "rc": -1}
_POST = {"cvs": 1, "svn": 2, "git": 3, "hg": 4, "p": 5}
_VERSION_RE = re.compile(
    r"^(?P<nums>\d+(?:\.\d+)*)(?P<letter>[a-z])?(?P<suffixes>(?:_[a-z]+\d*)*)"
    r"(?:~(?P<hash>[0-9a-f]+))?(?:-r(?P<rev>\d+))?$"
)
_SUFFIX_RE = re.compile(r"_([a-z]+)(\d*)")


def _cmp(a, b) -> int:
    return (a > b) - (a < b)


def _parse(version: str):
    match = _VERSION_RE.match(version)
    if not match:
        return None
    suffixes = []
    for name, number in _SUFFIX_RE.findall(match.group("suffixes")):
        rank = _PRE.get(name, _POST.get(name))
        if rank is None:
            return None
        suffixes.append((rank, int(number or 0)))
    return (
        match.group("nums").split("."),
        match.group("letter") or "",
        suffixes,
        # No revision sorts before -r0.
        int(match.group("rev")) if match.group("rev") else -1,
    )


def _cmp_component(index: int, a: str, b: str) -> int:
    # After the first component, a leading zero makes the component a fraction
    # (1.01 < 1.1): compare as text.
    if index > 0 and (a.startswith("0") or b.startswith("0")):
        return _cmp(a, b)
    return _cmp(int(a), int(b))


def compare(a: str, b: str) -> int:
    pa, pb = _parse(a), _parse(b)
    if pa is None or pb is None:
        return _cmp(a, b)
    nums_a, letter_a, suf_a, rev_a = pa
    nums_b, letter_b, suf_b, rev_b = pb
    for index, (x, y) in enumerate(zip(nums_a, nums_b)):
        result = _cmp_component(index, x, y)
        if result:
            return result
    if len(nums_a) != len(nums_b):
        return _cmp(len(nums_a), len(nums_b))
    if letter_a != letter_b:
        return _cmp(letter_a, letter_b)
    for x, y in zip(suf_a, suf_b):
        if x != y:
            return _cmp(x, y)
    if len(suf_a) != len(suf_b):
        longer, sign = (suf_a, 1) if len(suf_a) > len(suf_b) else (suf_b, -1)
        # An extra pre-release suffix sorts before the bare version; a
        # post-release suffix sorts after it.
        return sign if longer[min(len(suf_a), len(suf_b))][0] > 0 else -sign
    return _cmp(rev_a, rev_b)
