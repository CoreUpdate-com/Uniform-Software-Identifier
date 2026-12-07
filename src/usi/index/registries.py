"""Readers of the language registries: RubyGems, crates.io, PyPI, npm and the Go module index.

Where a registry publishes everything in one file (RubyGems, crates.io) every
version is read. Where it does not (PyPI, npm) every package name is read; an
identifier of those types is computed from the installation record anyway, and
the dictionary only needs the name to recognise it.
"""

from __future__ import annotations

import json
import re
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .sources import MAX_AGE, USER_AGENT, download, required

_PEP503_RE = re.compile(r"[-_.]+")


def gems(config: dict, cache: Path, log=print):
    """Yield (name, version) for every gem version of rubygems.org (compact index)."""
    path = required(download(config["url"], cache, log), config["url"])
    seen = set()
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if line.startswith("---") or line.startswith("created_at"):
                continue
            fields = line.split(" ")
            if len(fields) < 2:
                continue
            for item in fields[1].split(","):
                if not item or item.startswith("-"):  # a leading "-" marks a yanked version
                    continue
                version = item.split("-", 1)[0]  # "1.0-java": the platform is not part of the version
                if (fields[0], version) not in seen:
                    seen.add((fields[0], version))
                    yield fields[0], version
    log(f"  gem: {len(seen)} versions")


def crates(config: dict, cache: Path, log=print):
    """Yield (name, version) for every crate version (crates.io index)."""
    path = required(download(config["url"], cache, log), config["url"])
    count = 0
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            parts = member.name.split("/")
            if not member.isfile() or len(parts) < 3 or parts[1].startswith(".") or parts[-1] == "config.json":
                continue
            for line in archive.extractfile(member):
                try:
                    entry = json.loads(line)
                    name, version = entry["name"], entry["vers"]
                except (ValueError, KeyError, TypeError):
                    continue
                count += 1
                yield name, version
    log(f"  cargo: {count} versions")


def pypi_names(config: dict, cache: Path, log=print) -> list[str]:
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / "pypi-simple.json"
    if not path.exists() or time.time() - path.stat().st_mtime > MAX_AGE:
        request = urllib.request.Request(config["url"], headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.pypi.simple.v1+json"})
        with urllib.request.urlopen(request, timeout=300) as response:
            path.write_bytes(response.read())
    names = {_PEP503_RE.sub("-", p["name"]).lower() for p in json.loads(path.read_text(encoding="utf-8"))["projects"]}
    log(f"  pypi: {len(names)} names")
    return sorted(names)


def npm_names(config: dict, cache: Path, log=print, page: int = 10000):
    """Yield every package name of the npm registry, read page by page."""
    start, total = None, 0
    while True:
        url = f"{config['url']}?limit={page}"
        if start is not None:
            url += "&startkey=" + urllib.parse.quote(json.dumps(start))
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=180) as response:
                    rows = json.load(response)["rows"]
                break
            except (urllib.error.URLError, OSError, ValueError):
                time.sleep(5 * (attempt + 1))
        else:
            raise RuntimeError("cannot read the npm name listing")
        fresh = [r["id"] for r in rows if r["id"] != start]
        yield from fresh
        total += len(fresh)
        if len(rows) < page:
            break
        start = rows[-1]["id"]
    log(f"  npm: {total} names")


def go_index(config: dict, since: str, pages: int, log=print):
    """Yield (module path, version, timestamp) from index.golang.org after ``since``."""
    for _ in range(pages):
        url = f"{config['url']}?since={urllib.parse.quote(since)}&limit=2000"
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=120) as response:
                    lines = response.read().decode("utf-8").splitlines()
                break
            except (urllib.error.URLError, OSError) as exc:
                if attempt == 2:
                    raise
                log(f"  {type(exc).__name__} on {url}, attempt {attempt + 1}")
                time.sleep(10 * (attempt + 1))
        for line in lines:
            entry = json.loads(line)
            yield entry["Path"], entry["Version"], entry["Timestamp"]
        if len(lines) < 2000:
            return
        since = json.loads(lines[-1])["Timestamp"]
