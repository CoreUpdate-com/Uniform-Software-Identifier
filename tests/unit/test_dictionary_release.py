"""tools/dictionary_release.sh against a fake release: the dictionary is never lost.

gh is replaced by a script keeping the assets in a folder; it can be told to
fail on one upload, as a network cut would. zstd is replaced by gzip when the
machine has no zstd. Runs where bash, sha256sum and split exist (Linux CI).
"""

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "dictionary_release.sh"
pytestmark = pytest.mark.skipif(sys.platform == "win32" or not all(shutil.which(t) for t in ("bash", "sha256sum", "split", "gzip")),
                                reason="needs a POSIX shell with coreutils")

FAKE_GH = r'''#!/usr/bin/env python3
import fnmatch, json, os, shutil, sys
store = os.environ["FAKE_RELEASE"]
args = sys.argv[1:]
assert args[0] == "release", args
cmd, rest = args[1], args[2:]
exists = os.path.isdir(store)
if cmd == "view":
    if not exists:
        sys.exit(1)
    if "--json" in rest:
        for name in sorted(os.listdir(store)):
            print(name)
elif cmd == "create":
    os.makedirs(store, exist_ok=True)
elif cmd == "upload":
    files = [a for a in rest[1:] if not a.startswith("--")]
    for f in files:
        name = os.path.basename(f)
        if name == os.environ.get("FAKE_FAIL_UPLOAD"):
            if "--clobber" in rest and os.path.exists(os.path.join(store, name)):
                os.remove(os.path.join(store, name))  # gh deletes the old asset, then the upload is cut
            sys.exit("upload cut")
        if os.path.exists(os.path.join(store, name)) and "--clobber" not in rest:
            sys.exit("asset exists")
        shutil.copy(f, os.path.join(store, name))
elif cmd == "download":
    pattern = rest[rest.index("--pattern") + 1]
    folder = rest[rest.index("--dir") + 1]
    found = [n for n in os.listdir(store) if fnmatch.fnmatch(n, pattern)] if exists else []
    if not found:
        sys.exit("no assets match")
    os.makedirs(folder, exist_ok=True)
    for n in found:
        shutil.copy(os.path.join(store, n), os.path.join(folder, n))
elif cmd == "delete-asset":
    os.remove(os.path.join(store, rest[1]))
'''

FAKE_ZSTD = r'''#!/usr/bin/env bash
# zstd -q -T0 -10 -c FILE  |  zstd -q -d -o OUT -f  (stdin)
if [[ " $* " == *" -d "* ]]; then
    out=""; while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out=$2; shift; done
    gzip -dc > "$out"
else
    gzip -c "${@: -1}"
fi
'''


@pytest.fixture()
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("gh", FAKE_GH), ("usi", f'#!/usr/bin/env bash\nexec "{sys.executable}" -m usi "$@"\n')):
        (bin_dir / name).write_text(text)
    if not shutil.which("zstd"):
        (bin_dir / "zstd").write_text(FAKE_ZSTD)
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    environment = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_RELEASE=str(tmp_path / "release"),
                       WORK=str(tmp_path / "work"), PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT / "src"), os.environ.get("PYTHONPATH")))))
    return tmp_path, environment


def run(env, *args, run_id=None, fail=None):
    tmp, environment = env
    environment = dict(environment, GITHUB_RUN_ID=str(run_id or 1), GITHUB_RUN_ATTEMPT="1")
    if fail:
        environment["FAKE_FAIL_UPLOAD"] = fail
    return subprocess.run(["bash", str(SCRIPT), *args], env=environment, capture_output=True, text=True, cwd=tmp)


def make_db(path: Path, rows: int):
    from usi.index import store

    path.unlink(missing_ok=True)
    db = store.connect(path)
    db.executemany("INSERT INTO pkgname VALUES ('pypi', '', ?, '2026-12-05', '2026-12-05')", [(f"name{n}",) for n in range(rows)])
    db.commit()
    db.close()


def rows(path: Path) -> int:
    db = sqlite3.connect(path)
    try:
        return db.execute("SELECT count(*) FROM pkgname").fetchone()[0]
    finally:
        db.close()


def publish(env, rows_count, run_id, fail=None):
    tmp, _ = env
    make_db(tmp / "usi.sqlite", rows_count)
    files = tmp / "files"
    files.mkdir(exist_ok=True)
    (files / "names.tsv.gz").write_bytes(b"")
    return run(env, "publish", str(tmp / "usi.sqlite"), str(files), run_id=run_id, fail=fail)


def assets(env):
    return sorted(os.listdir(env[0] / "release"))


def test_no_dictionary_stops_the_run_unless_bootstrap_is_asked(env):
    tmp, _ = env
    result = run(env, "restore", str(tmp / "out" / "usi.sqlite"))
    assert result.returncode == 1 and "bootstrap=true" in result.stdout
    assert run(env, "restore", str(tmp / "out" / "usi.sqlite"), "--bootstrap").returncode == 0


def test_generations_are_published_kept_and_restored(env):
    tmp, _ = env
    assert publish(env, 10, 1).returncode == 0
    assert publish(env, 20, 2).returncode == 0
    assert publish(env, 30, 3).returncode == 0
    found = assets(env)
    assert "usi-g1-1.sqlite.zst.00" not in found  # two generations kept, no more
    assert {"usi-g2-1.sqlite.zst.00", "usi-g3-1.sqlite.zst.00", "usi.sha256", "usi.previous.sha256", "stats.json"} <= set(found)
    out = tmp / "out" / "usi.sqlite"
    result = run(env, "restore", str(out))
    assert result.returncode == 0, result.stdout + result.stderr
    assert rows(out) == 30


def test_a_damaged_generation_falls_back_to_the_one_before(env):
    tmp, _ = env
    publish(env, 10, 1)
    publish(env, 20, 2)
    part = tmp / "release" / "usi-g2-1.sqlite.zst.00"
    part.write_bytes(part.read_bytes()[:-5] + b"xxxxx")
    out = tmp / "out" / "usi.sqlite"
    result = run(env, "restore", str(out))
    assert result.returncode == 0 and "restored the one before" in result.stdout, result.stdout + result.stderr
    assert rows(out) == 10


def test_an_upload_cut_on_the_pointer_leaves_a_complete_dictionary(env):
    tmp, _ = env
    publish(env, 10, 1)
    publish(env, 20, 2)
    assert publish(env, 30, 3, fail="usi.sha256").returncode != 0
    out = tmp / "out" / "usi.sqlite"
    result = run(env, "restore", str(out))
    assert result.returncode == 0, result.stdout + result.stderr
    assert rows(out) == 20  # the pointer of yesterday, saved as previous before the cut


def test_the_first_layout_is_taken_over(env):
    tmp, _ = env
    make_db(tmp / "old.sqlite", 7)
    release = tmp / "release"
    release.mkdir()
    zstd = shutil.which("zstd")
    with open(release / "usi.sqlite.zst.00", "wb") as handle:
        subprocess.run([zstd, "-q", "-c", str(tmp / "old.sqlite")] if zstd else ["gzip", "-c", str(tmp / "old.sqlite")], stdout=handle, check=True)
    out = tmp / "out" / "usi.sqlite"
    result = run(env, "restore", str(out))
    assert result.returncode == 0 and "first layout" in result.stdout, result.stdout + result.stderr
    assert rows(out) == 7
    assert publish(env, 8, 1).returncode == 0
    assert "usi.sqlite.zst.00" not in assets(env)
