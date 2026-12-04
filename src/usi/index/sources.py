"""Readers of the public sources: package indexes, the winget index, the NVD CPE feed.

Each reader downloads to a cache directory and yields plain rows. Downloaded
files are untrusted data: they are parsed, never extracted nor executed.
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
import lzma
import re
import sqlite3
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

USER_AGENT = "usi-sync/0.2"
MAX_AGE = 20 * 3600  # a cached download younger than this is reused
_RPM = "{http://linux.duke.edu/metadata/common}"
_RPM_FMT = "{http://linux.duke.edu/metadata/rpm}"
_REPO = "{http://linux.duke.edu/metadata/repo}"
# "2:aspell-en-gb-0.33.7.1-25.3.rhel3.i386=RedHat/RPMS/..."
_HEADER_RE = re.compile(r"^(?P<epoch>\d+):(?P<name>.+)-(?P<ver>[^-]+)-(?P<rel>[^-]+)\.(?P<arch>[^.=]+)=")


def download(url: str, cache: Path, log=print, headers: dict | None = None, max_age: float = MAX_AGE) -> Path | None:
    """Return the cached file for ``url``, or None when the server has no such file."""
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / (hashlib.sha256(url.encode()).hexdigest()[:24] + "-" + url.rstrip("/").rsplit("/", 1)[-1][:60])
    missing = path.with_name(path.name + ".404")
    for known in (path, missing):
        if known.exists() and time.time() - known.stat().st_mtime < max_age:
            return path if known is path else None
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=120) as response, open(path.with_suffix(path.suffix + ".part"), "wb") as out:
                while chunk := response.read(1 << 20):
                    out.write(chunk)
            path.with_suffix(path.suffix + ".part").replace(path)
            missing.unlink(missing_ok=True)
            return path
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                missing.write_bytes(b"")
                return None
            # 403 is not "no such file": a server that refuses this machine must be
            # seen as a failure, not as a source that has become empty.
            log(f"  HTTP {exc.code} on {url}, attempt {attempt + 1}")
        except (urllib.error.URLError, OSError) as exc:
            log(f"  {type(exc).__name__} on {url}, attempt {attempt + 1}")
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"cannot download {url}")


def _stanzas(lines):
    """Yield RFC 822 style stanzas (deb Packages, APKINDEX) as dicts of first lines."""
    current: dict[str, str] = {}
    for line in lines:
        line = line.rstrip("\n")
        if not line:
            if current:
                yield current
            current = {}
        elif line[0] not in " \t" and ":" in line:
            key, _, value = line.partition(":")
            current[key] = value.strip()
    if current:
        yield current


class SourceMissing(RuntimeError):
    """A source the run cannot do without (one URL, no alternative) is not available today."""


# Indexes read and skipped by ``fetch`` since the last ``reset``: the run reports
# them, and a source that skipped half of its indexes or more has failed.
FETCHED: dict[str, list] = {"read": [], "skipped": []}


def reset() -> None:
    FETCHED["read"].clear()
    FETCHED["skipped"].clear()


def fetch(url: str, cache: Path, log=print, headers: dict | None = None, max_age: float = MAX_AGE) -> Path | None:
    """``download`` for one index among many: a server that keeps failing skips this index for
    today instead of stopping the run. The dictionary keeps what earlier runs read."""
    try:
        path = download(url, cache, log, headers, max_age)
        FETCHED["read"].append(url)
        return path
    except RuntimeError as exc:
        log(f"  skipped for today: {exc}")
        FETCHED["skipped"].append(url)
        return None


def required(path: Path | None, what: str) -> Path:
    if path is None:
        raise SourceMissing(f"{what}: the server has no such file")
    return path


def deb_packages(config: list[dict], cache: Path, log=print):
    """Rows (type, namespace, release, name, version, source, source_version, pocket, component)."""
    for entry in config:
        for release, codename in entry["releases"].items():
            for suite in entry["suites"]:
                for component in entry["components"]:
                    url = suite["url"].format(codename=codename, component=component)
                    path = download_any(url, cache, log)
                    if path is None:
                        continue
                    count = 0
                    with open_text(path) as handle:
                        for stanza in _stanzas(handle):
                            name, version = stanza.get("Package"), stanza.get("Version")
                            if not name or not version:
                                continue
                            source, _, source_version = stanza.get("Source", name).partition(" ")
                            source_version = source_version.strip("()") or version
                            count += 1
                            yield ("deb", entry["namespace"], str(release), name.lower(), version, source, source_version, suite["pocket"], component)
                    log(f"  deb {entry['namespace']} {release} {suite['pocket']}/{component}: {count}")


def open_text(path: Path):
    """Open a package index as text, whatever its compression (read from its first bytes, not its name)."""
    handle = open_binary(path)
    if handle is None:  # not compressed
        return open(path, encoding="utf-8", errors="replace")
    return io.TextIOWrapper(handle, encoding="utf-8", errors="replace")


def open_binary(path: Path):
    """Open a compressed file by its magic bytes; None when the format is not supported."""
    with open(path, "rb") as probe:
        magic = probe.read(6)
    if magic[:2] == b"\x1f\x8b":
        return gzip.open(path, "rb")
    if magic[:6] == b"\xfd7zXZ\x00":
        return lzma.open(path, "rb")
    if magic[:3] == b"BZh":
        return bz2.open(path, "rb")
    if magic[:5] == b"<?xml":
        return open(path, "rb")
    if magic[:4] == bytes.fromhex("28b52ffd"):  # zstd, used by recent repositories: standard library from Python 3.14
        try:
            from compression import zstd
        except ImportError:
            return None
        return zstd.open(path, "rb")
    return None


def download_any(url: str, cache: Path, log=print) -> Path | None:
    """Old archives only publish .gz or .bz2 where recent ones have .xz."""
    for candidate in dict.fromkeys((url, re.sub(r"\.xz$", ".gz", url), re.sub(r"\.xz$", ".bz2", url))):
        path = fetch(candidate, cache, log)
        if path is not None:
            return path
    return None


def rpm_targets(entry: dict):
    """Expand an rpm source entry into (release, repo label, base URL, format)."""
    if "majors" in entry:
        for release, major in entry["majors"].items():
            for directory in major["dirs"]:
                for repo in major["repos"]:
                    yield str(release), f"{directory}/{repo}", major["url"].format(dir=directory, repo=repo), major.get("format", "repodata")
    else:
        for release in entry["releases"]:
            for repo in entry["repos"]:
                yield str(release), repo, entry["url"].format(release=release, repo=repo), "repodata"


def rpm_headers(base: str, cache: Path, log=print):
    """Yield (name, version) from a yum-arch ``headers/header.info`` (CentOS 3)."""
    path = fetch(base + "headers/header.info", cache, log)
    if path is None:
        return
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            match = _HEADER_RE.match(line)
            if match and match["arch"] != "src":
                version = f"{match['ver']}-{match['rel']}"
                yield match["name"], version if match["epoch"] == "0" else f"{match['epoch']}:{version}"


def rpm_packages(config: list[dict], cache: Path, log=print):
    for entry in config:
        for release, repo, base, fmt in rpm_targets(entry):
            count = 0
            if fmt == "headers":
                for name, version in rpm_headers(base, cache, log):
                    count += 1
                    yield ("rpm", entry["namespace"], release, name, version, None, None, "release", repo)
                log(f"  rpm {entry['namespace']} {release} {repo}: {count}")
                continue
            repomd = fetch(base + "repodata/repomd.xml", cache, log)
            if repomd is None:
                continue
            href = None
            for data in ET.parse(repomd).getroot().iter(_REPO + "data"):
                if data.get("type") == "primary":
                    href = data.find(_REPO + "location").get("href")
            path = fetch(base + href, cache, log) if href else None
            if path is None:
                continue
            handle = open_binary(path)
            if handle is None:
                log(f"  rpm {entry['namespace']} {release} {repo}: skipped, compression not supported ({href.rsplit('.', 1)[-1]})")
                continue
            with handle:
                for _, element in ET.iterparse(handle):
                    if element.tag != _RPM + "package":
                        continue
                    name = element.findtext(_RPM + "name")
                    ver = element.find(_RPM + "version")
                    if name and ver is not None and element.findtext(_RPM + "arch") != "src":
                        epoch = ver.get("epoch") or "0"
                        version = f"{ver.get('ver')}-{ver.get('rel')}"
                        if epoch != "0":
                            version = f"{epoch}:{version}"
                        source_rpm = element.findtext(f"{_RPM}format/{_RPM_FMT}sourcerpm") or ""
                        source = source_rpm.rsplit("-", 2)[0] if source_rpm.count("-") >= 2 else None
                        count += 1
                        yield ("rpm", entry["namespace"], release, name, version, source, None, "release", repo)
                    element.clear()
            log(f"  rpm {entry['namespace']} {release} {repo}: {count}")


def apk_packages(config: list[dict], cache: Path, log=print):
    for entry in config:
        for release in entry["releases"]:
            for repo in entry["repos"]:
                path = fetch(entry["url"].format(release=release, repo=repo), cache, log)
                if path is None:
                    continue
                count = 0
                with tarfile.open(path, "r:gz") as archive:
                    member = archive.extractfile("APKINDEX")
                    for stanza in _stanzas(io.TextIOWrapper(member, encoding="utf-8", errors="replace")):
                        if stanza.get("P") and stanza.get("V"):
                            count += 1
                            yield ("apk", entry["namespace"], str(release), stanza["P"].lower(), stanza["V"], stanza.get("o"), None, "release", repo)
                log(f"  apk {entry['namespace']} {release} {repo}: {count}")


def winget(config: dict, cache: Path, log=print):
    """Return (versions, keys): rows (package_id, version, name) and (kind, key, package_id, version)."""
    path = required(download(config["url"], cache, log), "winget source index")
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index.db"
        index.write_bytes(archive.read("Public/index.db"))
        db = sqlite3.connect(index)
        try:
            versions = db.execute(
                "SELECT m.rowid, i.id, v.version, n.name FROM manifest m JOIN ids i ON i.rowid = m.id "
                "JOIN versions v ON v.rowid = m.version JOIN names n ON n.rowid = m.name"
            ).fetchall()
            by_manifest = {rowid: (package_id, version) for rowid, package_id, version, _ in versions}
            keys = []
            for kind, table, column in (
                ("productcode", "productcodes", "productcode"), ("upgradecode", "upgradecodes", "upgradecode"),
                ("pfn", "pfns", "pfn"), ("norm_name", "norm_names", "norm_name"), ("norm_publisher", "norm_publishers", "norm_publisher"),
            ):
                for manifest, key in db.execute(f"SELECT x.manifest, t.{column} FROM {table}_map x JOIN {table} t ON t.rowid = x.{column}"):
                    if manifest in by_manifest:
                        keys.append((kind, key.lower(), *by_manifest[manifest]))
        finally:
            db.close()
    log(f"  winget: {len({v[1] for v in versions})} packages, {len(versions)} versions, {len(keys)} keys")
    return [(package_id, version, name) for _, package_id, version, name in versions], keys


def msrc(config: dict, cache: Path, log=print):
    """Yield (KB number, product name, build it brings, KB it replaces, release month) from Microsoft's
    security update feed (MSRC CVRF). One document per month; old months are kept a long time in cache."""
    accept = {"Accept": "application/json"}
    base = config["url"].rstrip("/") + "/"
    index = required(download(base + "updates", cache / "msrc", log, accept), "Microsoft update list")
    documents = [item["ID"] for item in json.loads(index.read_text(encoding="utf-8"))["value"]]
    wanted = [d for d in documents if d[:4].isdigit() and int(d[:4]) >= int(config.get("since", 2016))]
    for position, month in enumerate(wanted):
        recent = position >= len(wanted) - 3
        path = fetch(base + "cvrf/" + month, cache / "msrc", log, accept, MAX_AGE if recent else 30 * 24 * 3600)
        if path is None:
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            log(f"  msrc {month}: unreadable document, skipped")
            continue
        names: dict[str, str] = {}

        def walk(node: dict) -> None:
            for product in node.get("FullProductName") or ():
                names[product["ProductID"]] = product["Value"]
            for branch in node.get("Branch") or ():
                walk(branch)

        walk(document.get("ProductTree") or {})
        seen = set()
        for vulnerability in document.get("Vulnerability") or ():
            for fix in vulnerability.get("Remediations") or ():
                number = ((fix.get("Description") or {}).get("Value") or "").strip()
                build = fix.get("FixedBuild")
                if not number.isdigit() or not build:
                    continue
                for product_id in fix.get("ProductID") or ():
                    row = ("KB" + number, names.get(product_id, product_id), build, fix.get("Supercedence") or None, month)
                    if row[:3] not in seen:
                        seen.add(row[:3])
                        yield row
        log(f"  msrc {month}: {len(seen)} update/product pairs")


def nvd_cpe(config: dict, cache: Path, log=print, local: Path | None = None):
    """Yield (cpe_name, deprecated, title, deprecated_by) from the NVD CPE dictionary feed."""
    path = local or required(download(config["url"], cache, log), "NVD CPE dictionary")
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith(".json"):
                continue
            for item in json.load(archive.extractfile(member)).get("products", []):
                cpe = item.get("cpe") or {}
                name = cpe.get("cpeName")
                if not name:
                    continue
                title = next((t.get("title") for t in cpe.get("titles") or [] if t.get("lang") == "en"), None)
                replaced = [d.get("cpeName") for d in cpe.get("deprecatedBy") or [] if d.get("cpeName")]
                yield name, bool(cpe.get("deprecated")), title, replaced
