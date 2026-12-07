"""Regenerate spec/types.json and spec/vectors/purl.json from the Package URL specification.

    python tools/purl_types.py <purl-spec archive (.tar.gz from GitHub)>

USI package types mirror Package URL: same type names, same case and
normalisation rules. This tool reads the PURL type definitions and tests
(MIT licence, https://github.com/package-url/purl-spec) and writes:

    spec/types.json          one entry per type: the PURL rules plus the USI-only types
    spec/vectors/purl.json   the PURL "validate" tests, used to check the mirror

The archive is read in memory and never extracted. Review the diff before
committing: a change here changes canonical identifiers.
"""

from __future__ import annotations

import json
import re
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Types whose packages are built per distribution release: the USI namespace is
# the os-release ID and the release field is used.
DISTRO = {
    "deb": {
        "version_rule": "drop_zero_epoch",
        "source": "dpkg status database, fields Package and Version (dpkg-query -W -f='${Package} ${Version}'). "
                  "The ':arch' suffix printed by 'dpkg -l' is not part of the name; Architecture goes to the arch qualifier.",
    },
    "rpm": {
        "version_rule": "drop_zero_epoch",
        "source": "rpm database, %{NAME} and [%{EPOCH}:]%{VERSION}-%{RELEASE}; the epoch is written only when it is set "
                  "and not 0. %{ARCH} goes to the arch qualifier.",
    },
    "apk": {
        "version_rule": None,
        "source": "/lib/apk/db/installed, fields P (name) and V (version); field A goes to the arch qualifier.",
    },
    "alpm": {
        "version_rule": None,
        "source": "pacman local database, %NAME% and %VERSION%; %ARCH% goes to the arch qualifier.",
    },
}

NAME_RULES = {"pypi": "pep503", "mlflow": "mlflow"}

SOURCES = {
    "pypi": "Installed *.dist-info/METADATA (or *.egg-info/PKG-INFO), fields Name and Version.",
    "npm": "package.json of the installed package, fields name and version; the scope is the namespace.",
    "maven": "pom.properties or the POM of the artefact: groupId (namespace), artifactId (name), version.",
    "nuget": "The .nuspec of the installed package: id and version.",
    "gem": "The installed gemspec: name and version.",
    "cargo": "Cargo.lock or the crate manifest: name and version.",
    "golang": "go.mod / build info: module path (last segment is the name, the rest is the namespace) and version.",
    "oci": "The digest of the platform-specific image manifest that was pulled (not the manifest list). "
           "Repository and tag are the repository_url and tag qualifiers.",
}

# Types that exist in USI only. Package URL has no equivalent.
USI_ONLY = {
    "-": {
        "kind": "product",
        "release": "optional", "namespace": "optional", "namespace_case": "lower", "name_case": "lower", "name_rule": "slug",
        "version_case": "preserve", "version_rule": None,
        "source": "Named by the USI registry. Namespace and release are '-' except for a hardware model (the device, named "
                  "'hardware', and firmware numbered per model), where the namespace is the hardware model slug and the release "
                  "its hardware revision.",
    },
    "appx": {
        "kind": "native",
        "release": "prohibited", "namespace": "prohibited", "namespace_case": "preserve", "name_case": "lower", "name_rule": None,
        "version_case": "preserve", "version_rule": None,
        "source": "Get-AppxPackage: Name and Version. PublisherId goes to the publisher qualifier when the tool has it: "
                  "many inventories only report the name, so it cannot be part of what every tool computes.",
    },
    "android": {
        "kind": "native",
        "release": "prohibited", "namespace": "prohibited", "namespace_case": "preserve", "name_case": "preserve", "name_rule": None,
        "version_case": "preserve", "version_rule": None,
        "source": "PackageManager: packageName (applicationId) and versionName. versionCode goes to the vcode qualifier.",
    },
    "ios": {
        "kind": "native",
        "release": "prohibited", "namespace": "prohibited", "namespace_case": "preserve", "name_case": "lower", "name_rule": None,
        "version_case": "preserve", "version_rule": None,
        "source": "Info.plist: CFBundleIdentifier and CFBundleShortVersionString. CFBundleVersion goes to the build qualifier.",
    },
    "macos": {
        "kind": "native",
        "release": "prohibited", "namespace": "prohibited", "namespace_case": "preserve", "name_case": "lower", "name_rule": None,
        "version_case": "preserve", "version_rule": None,
        "source": "Info.plist of the application bundle: CFBundleIdentifier and CFBundleShortVersionString. "
                  "CFBundleVersion goes to the build qualifier.",
    },
    "patch": {
        "kind": "native",
        "release": "optional", "namespace": "required", "namespace_case": "lower", "name_case": "preserve", "name_rule": None,
        "version_case": "preserve", "version_rule": None,
        "source": "The patch number as its issuing authority writes it (KB5044284). The namespace is the authority; "
                  "the release is the product branch when the authority reuses a number across branches, else '-'.",
    },
}


def case(flag) -> str:
    return "lower" if flag is False else "preserve"


def main() -> int:
    archive = tarfile.open(sys.argv[1])
    members = {m.name.split("/", 1)[1]: m for m in archive.getmembers() if "/" in m.name}

    def load(name):
        return json.load(archive.extractfile(members[name]))

    types = {}
    vectors = []
    for name in sorted(members):
        match = re.fullmatch(r"types/([a-z0-9-]+)-definition\.json", name)
        if not match:
            continue
        definition = load(name)
        key = definition["type"]
        namespace = definition.get("namespace_definition") or {}
        ident = definition.get("name_definition") or {}
        version = definition.get("version_definition") or {}
        entry = {
            "kind": "distro" if key in DISTRO else "package",
            "purl": True,
            "namespace": namespace.get("requirement") or "optional",
            "release": "optional" if key in DISTRO else "prohibited",
            "namespace_case": case(namespace.get("case_sensitive")),
            "name_case": case(ident.get("case_sensitive")),
            "name_rule": NAME_RULES.get(key),
            "version_case": case(version.get("case_sensitive")),
            "version_rule": None,
            "source": SOURCES.get(key),
        }
        entry.update(DISTRO.get(key, {}))
        types[key] = entry
        for test in load(f"tests/types/{key}-test.json")["tests"]:
            if test["test_type"] == "validate" and not test.get("expected_failure"):
                vectors.append({"input": test["input"], "canonical": test["expected_output"]})
    for key, entry in USI_ONLY.items():
        types[key] = {"purl": False, **entry}

    out = {
        "comment": "Normative type table of USI. Package types mirror Package URL (type definitions of "
                   "https://github.com/package-url/purl-spec, MIT licence); generated by tools/purl_types.py.",
        "types": dict(sorted(types.items())),
    }
    (ROOT / "spec" / "types.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8", newline="\n")
    seen, unique = set(), []
    for item in vectors:
        key = (item["input"], item["canonical"])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    purl = {
        "comment": "Package URL 'validate' tests (input -> canonical PURL) from https://github.com/package-url/purl-spec "
                   "(MIT licence). USI must convert each canonical PURL to an identifier and back without loss.",
        "validate": unique,
    }
    (ROOT / "spec" / "vectors" / "purl.json").write_text(json.dumps(purl, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(len(types), "types,", len(unique), "PURL vectors")
    return 0


if __name__ == "__main__":
    sys.exit(main())
