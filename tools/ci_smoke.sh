#!/usr/bin/env bash
# What a user and the daily workflow do, end to end, on a small scale:
# build the package with the latest setuptools, install it normally (not in
# development mode) away from the source tree, then run the tool from another
# folder: conversions, a sync of one small source, the static export and its
# size check. Used by .github/workflows/ci.yml; runs on any Linux with Python 3.11+.
#
# usage: tools/ci_smoke.sh [python]      (needs network access for the sync)
set -euo pipefail
PYTHON=${1:-python3}
SRC=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

echo "== build the package (latest setuptools, isolated build)"
"$PYTHON" -m pip wheel -q --no-deps -w "$WORK/wheel" "$SRC"
echo "== install it apart from the source tree"
"$PYTHON" -m pip install -q --target "$WORK/site" "$WORK"/wheel/*.whl pyyaml
export PYTHONPATH="$WORK/site"
USI="$PYTHON -m usi"
cd "$WORK"   # far from the repository: the installed copy must find its registry and type table

echo "== conversions"
test "$($USI from-purl 'pkg:deb/debian/curl@7.88.1-10+deb12u15?distro=debian-12')" = "usi:deb:debian:12:curl:7.88.1-10+deb12u15"
test "$($USI from-purl 'pkg:rpm/redhat/bind@9.16.23-1.el9?distro=redhat-9.4')" = "usi:rpm:rhel:9:bind:9.16.23-1.el9"
$USI to-cpe "usi:-:-:-:curl:8.5.0" >/dev/null

echo "== scan of this machine"
$USI scan -o scan.json
"$PYTHON" -c "import json; d = json.load(open('scan.json')); print(d['system'], d['counts'])"

echo "== sync of one small source, then the static export"
$USI sync --db usi.sqlite --cache cache --only apk > sync.log
$USI export --db usi.sqlite --site site --release release > export.log
test -f site/index.html && test -f site/data/v1/manifest.json && test -f release/cpe-usi.tsv.gz && test -f release/names.tsv.gz
echo "== checks of the daily run"
$USI verify --db usi.sqlite
$USI check --db usi.sqlite --days 3
$USI names dump names.tsv.gz --db usi.sqlite >/dev/null
if $USI stats --db missing.sqlite 2>/dev/null; then echo "a missing dictionary must be an error"; exit 1; fi
test ! -e missing.sqlite
"$PYTHON" - <<'EOF'
import gzip, hashlib, json, pathlib
data = pathlib.Path("site/data/v1")
manifest = json.loads((data / "manifest.json").read_text())
key = "apk:*:musl"
digits = manifest["tables"]["pkg"]
path = data / "pkg" / (hashlib.sha256(key.encode()).hexdigest()[:digits] + ".json.gz")
doc = json.loads(gzip.decompress(path.read_bytes()))[key]
assert doc["g"] and doc["g"][0][0] == "alpine", doc
print("static files: musl in", len(doc["g"]), "Alpine releases;", manifest["summary"])
EOF
size=$(du -sb site | cut -f1)
echo "static site: $size bytes"
echo "== all good"
