"""Read the static files of ``usi export``, from a folder or from a web site (GitHub Pages).

This is also the reference reader for other tools: the file of a key is
``<table>/<first N hex digits of sha256(key)>.json.gz``, N given per table by
``manifest.json``. A request only says which file is wanted, never which key:
each file holds dozens to thousands of keys.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import urllib.request
from pathlib import Path

USER_AGENT = "usi/0.2"
# Where the daily build publishes the files (GitHub Pages of the repository).
PUBLIC = "https://coreupdate-com.github.io/Uniform-Software-Identifier/data/v1/"


class StaticData:
    def __init__(self, base: str | Path = PUBLIC, timeout: float = 30) -> None:
        text = str(base)
        self.remote = text.startswith(("http://", "https://"))
        self.base = (text.rstrip("/") + "/") if self.remote else Path(text)
        if not self.remote and (self.base / "data" / "v1").is_dir():  # the site folder rather than its data folder
            self.base = self.base / "data" / "v1"
        self.timeout, self.files = timeout, {}
        self.manifest = self._read("manifest.json")
        if not isinstance(self.manifest, dict) or "tables" not in self.manifest:
            raise ValueError(f"no USI static data at {base}")

    def _read(self, path: str):
        if self.remote:
            request = urllib.request.Request(self.base + path, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return None
                raise
        else:
            file = self.base / path
            if not file.is_file():
                return None
            raw = file.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))

    def file(self, path: str):
        if path not in self.files:
            self.files[path] = self._read(path)
        return self.files[path]

    def get(self, table: str, key: str):
        """The value of ``key`` in ``table``, or None."""
        digits = self.manifest["tables"][table]
        doc = self.file(f"{table}/{hashlib.sha256(key.encode('utf-8')).hexdigest()[:digits]}.json.gz") or {}
        return doc.get(key)

    def names(self, key: str) -> list[str] | None:
        """Products a name (reduced to letters and digits) designates."""
        return self.get("name", key)

    def owners(self) -> set[str]:
        return set(self.file("owners.json.gz") or ())

    def has_product(self, base: str) -> bool:
        return self.get("meta", base) is not None
