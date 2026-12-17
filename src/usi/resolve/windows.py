"""First half of the Windows resolver: everything that needs no product registry.

A Windows inventory gives a display name and a version. This module turns the
display name into a stable **name key** by removing what is not identity:

    sanitize -> classify -> extract qualifiers (arch, lang, scope, version) -> key

The second half (name key -> registry slug, per-product version rules) needs
the upstream product registry and is not implemented here.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field

ANALYZER_VERSION = "windows-0.1"

CLASS_APPLICATION = "application"
CLASS_APPX = "appx_package"        # MSIX / Store package identity name
CLASS_UPDATE = "kb_update"         # patches are not products
CLASS_DRIVER = "driver_package"    # driver store entries
CLASS_COMPONENT = "component"      # sub-component of a suite, named mechanically
CLASS_WEB = "web_shortcut"         # installed web app / site shortcut
CLASS_JUNK = "junk"                # placeholders, binary garbage, empty

_INVISIBLE_RE = re.compile("[­​-‏‪-‮⁠-⁤﻿]")
_CONTROL_RE = re.compile("[\x00-\x1f\x7f-\x9f]")
_MARKS_RE = re.compile(r"\((?:R|TM|C)\)|[®™©]", re.I)

_PLACEHOLDER_RE = re.compile(r"\$\{\{|\{[a-z_]+\}|%[A-Z][A-Z_]+%|![A-Z]{4,}!|^<[A-Za-z ]+>$")
_KB_BARE_RE = re.compile(r"^KB\d{6,8}$", re.I)
_KB_IN_NAME_RE = re.compile(r"\((?:KB|Ko)\d{6,8}\)", re.I)
_DRIVER_RE = re.compile(
    r"^(?:Windows Driver Package|Package de pilotes Windows|Windows-Treiberpaket|"
    r"Paquete de controladores de Windows|Pacchetto driver Windows) - ",
    re.I,
)
_WEB_RE = re.compile(r"^(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/\S*|-[0-9A-F]{8})$", re.I)
_SAP_COMPONENT_RE = re.compile(r"-\d+\.\d+(?:\.\d+)?-(?:core|[a-z]{2}(?:_[a-z]{2})?)-(?:nu|32|64)$")
_APPX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9_-]+)+$")
_FOUR_PART_RE = re.compile(r"^\d+(?:\.\d+){3}$")

_ARCH = {
    "x64": "x64", "amd64": "x64", "x86_64": "x64", "win64": "x64", "64-bit": "x64", "64bit": "x64",
    "64-bits": "x64", "64 bit": "x64", "64 bits": "x64",
    "x86": "x86", "win32": "x86", "32-bit": "x86", "32bit": "x86", "32-bits": "x86", "32 bit": "x86", "32 bits": "x86",
    "arm64": "arm64", "aarch64": "arm64",
}
_ARCH_FREE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(x64|amd64|x86_64|x86|arm64|aarch64|win64|win32|64[- ]?bits?|32[- ]?bits?)"
    r"(?:\s+edition)?(?![A-Za-z0-9_])",
    re.I,
)
_SCOPE = {
    "all users", "current user", "user", "remove only", "machine", "machine - msi", "user setup", "system",
    "per user", "per machine", "tous les utilisateurs", "utilisateur actuel",
}
_LANG_WORDS = {
    "english": "en", "french": "fr", "francais": "fr", "français": "fr", "german": "de", "deutsch": "de",
    "spanish": "es", "español": "es", "espanol": "es", "italian": "it", "italiano": "it", "dutch": "nl",
    "nederlands": "nl", "portuguese": "pt", "japanese": "ja", "chinese": "zh", "korean": "ko",
    "russian": "ru", "polish": "pl", "swedish": "sv", "danish": "da", "norwegian": "nb", "finnish": "fi",
    "czech": "cs", "turkish": "tr", "greek": "el", "hungarian": "hu", "romanian": "ro", "arabic": "ar",
}
_MS_LANG = {"enu": "en", "fra": "fr", "deu": "de", "esn": "es", "ita": "it", "jpn": "ja", "nld": "nl", "ptb": "pt-br"}
_LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[a-z]{2,4})?$", re.I)
_ISO_LANGS = frozenset(
    "ar bg ca cs da de el en es et fi fr he hi hr hu id it ja ko lt lv nb nl no pl pt ro ru sk sl sr sv th tr uk vi zh".split()
)
_GROUP_RE = re.compile(r"\(([^()]*)\)")
_LOCALE_SUFFIX_RE = re.compile(r"\s-\s([a-z]{2}-[a-z]{2,4})(\.proof)?$", re.I)
_WORD_SUFFIX_RE = re.compile(r"\s-\s([A-Za-zÀ-ſ]+)$")
_VERSION_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?:v(?:ersion)?\s?)?(\d+(?:\.\d+)+(?:[-+_][0-9A-Za-z.]+)?)(?![A-Za-z0-9])", re.I
)
_EMPTY_GROUP_RE = re.compile(r"\(\s*\)|\[\s*\]")
_EDGE_PUNCT = " -_,;:|/"


@dataclass
class Analysis:
    cls: str
    name: str                      # sanitized display name
    key: str = ""                  # name key (applications) or identity name (AppX)
    qualifiers: dict[str, str] = field(default_factory=dict)
    name_version: str | None = None
    flags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "class": self.cls,
            "name": self.name,
            "key": self.key,
            "qualifiers": dict(sorted(self.qualifiers.items())),
            "name_version": self.name_version,
            "flags": self.flags,
            "analyzer_version": ANALYZER_VERSION,
        }


def sanitize(name: str) -> tuple[str, list[str]]:
    """Unicode-normalize a display name. Returns (clean name, flags)."""
    flags = []
    text = html.unescape(unicodedata.normalize("NFKC", name))
    text = _INVISIBLE_RE.sub("", text)
    if _CONTROL_RE.search(text):
        flags.append("control_chars")
        text = _CONTROL_RE.sub(" ", text)
    if "�" in text:
        flags.append("mojibake")
    return " ".join(text.split()), flags


def classify(name: str, version: str, flags: list[str]) -> str:
    if not name or "control_chars" in flags or _PLACEHOLDER_RE.search(name) or _PLACEHOLDER_RE.search(version):
        return CLASS_JUNK
    if _KB_BARE_RE.match(name) or _KB_IN_NAME_RE.search(name):
        return CLASS_UPDATE
    if _DRIVER_RE.match(name):
        return CLASS_DRIVER
    if " " not in name:
        if _SAP_COMPONENT_RE.search(name):
            return CLASS_COMPONENT
        if _WEB_RE.match(name):
            return CLASS_WEB
        if _APPX_RE.match(name) and any(c.isupper() for c in name) and _FOUR_PART_RE.match(version):
            return CLASS_APPX
    return CLASS_APPLICATION


def _group_tokens(inner: str) -> dict[str, str] | None:
    """Qualifiers carried by a parenthesised group, or None if it is not one."""
    text = inner.strip().lower()
    if text in _SCOPE:
        return {"scope": text}
    if text in _LANG_WORDS:
        return {"lang": _LANG_WORDS[text]}
    found: dict[str, str] = {}
    for token in re.split(r"[\s,]+", text):
        if token in _ARCH:
            if found.get("arch", _ARCH[token]) != _ARCH[token]:
                return None  # two architectures: a cross tool, keep the group
            found["arch"] = _ARCH[token]
        elif token in ("edition", "version", "bit"):
            continue
        elif _LOCALE_RE.match(token) and token.split("-")[0] in _ISO_LANGS and ("arch" in found or "-" in token):
            found["lang"] = token
        else:
            return None
    return found or None


def analyze(raw_name: str, raw_version: str = "") -> Analysis:
    name, flags = sanitize(raw_name)
    version = " ".join(raw_version.split())
    cls = classify(name, version, flags)
    result = Analysis(cls, name, flags=flags)
    if cls == CLASS_APPX:
        result.key = name
        return result
    if cls == CLASS_COMPONENT:  # "platform.sdk.java-4.0-core-32": the component, without version, language and architecture
        result.key = _SAP_COMPONENT_RE.sub("", name).lower()
        return result
    if cls != CLASS_APPLICATION:
        return result

    qualifiers: dict[str, str] = {}
    work = _MARKS_RE.sub("", name)

    def take_group(match: re.Match) -> str:
        found = _group_tokens(match.group(1))
        if found is None:
            return match.group(0)
        for key, value in found.items():
            qualifiers.setdefault(key, value)
        return " "

    work = _GROUP_RE.sub(take_group, work)

    match = _LOCALE_SUFFIX_RE.search(work)
    if match and match.group(1).split("-")[0].lower() in _ISO_LANGS:
        qualifiers.setdefault("lang", match.group(1).lower())
        if match.group(2):
            flags.append("proofing_component")
        work = work[: match.start()]
    else:
        match = _WORD_SUFFIX_RE.search(work)
        if match:
            word = match.group(1).lower()
            lang = _LANG_WORDS.get(word) or _MS_LANG.get(word)
            if lang:
                qualifiers.setdefault("lang", lang)
                work = work[: match.start()]

    # The version column quoted verbatim in the name, then any dotted version.
    if version and len(version) >= 3:
        exact = re.compile(r"(?<![A-Za-z0-9.])v?" + re.escape(version) + r"(?![A-Za-z0-9])", re.I)
        if exact.search(work):
            work = exact.sub(" ", work)
            result.name_version = version
            flags.append("version_in_name")
    for match in _VERSION_TOKEN_RE.finditer(work):
        if result.name_version is None:
            result.name_version = match.group(1)
    work = _VERSION_TOKEN_RE.sub(" ", work)
    if result.name_version and version and "version_in_name" not in flags:
        a, b = result.name_version, version
        if not (a.startswith(b) or b.startswith(a)):
            flags.append("version_differs")

    def take_arch(match: re.Match) -> str:
        token = re.sub(r"\s+edition$", "", match.group(0).lower()).replace(" ", "-")
        token = token if token in _ARCH else re.sub(r"-?bits?$", "-bit", token)
        qualifiers.setdefault("arch", _ARCH.get(token, token))
        return " "

    work = _ARCH_FREE_RE.sub(take_arch, work)

    previous = None
    while previous != work:
        previous = work
        work = _EMPTY_GROUP_RE.sub(" ", work)
        work = " ".join(work.split()).strip(_EDGE_PUNCT)
        work = re.sub(r"\s-(?:\s-)+\s", " - ", work)
    result.key = work.casefold()
    if "scope" in qualifiers:
        flags.append("scope:" + qualifiers.pop("scope"))
    result.qualifiers = qualifiers
    if not result.key:
        result.cls = CLASS_JUNK
        flags.append("empty_key")
    return result
