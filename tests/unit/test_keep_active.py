"""tools/keep_active.sh against a fake GitHub API: STATUS.md is committed only when needed.

Runs where bash and GNU date exist (Linux CI).
"""

import base64
import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "keep_active.sh"
pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="needs a POSIX shell with GNU date")

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
assert args[0] == "api", args
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(args[1:]) + "\n")
if "-X" in args:
    print("abc")
    sys.exit(0)
path = args[1]
if path == "repos/o/r":
    print("main")
elif path == "repos/o/r/commits/main":
    print(os.environ["FAKE_LAST"])
elif path.startswith("repos/o/r/contents/STATUS.md"):
    sha = os.environ.get("FAKE_STATUS_SHA")
    if not sha:
        sys.exit("HTTP 404: Not Found")
    print(sha)
else:
    sys.exit("unexpected " + path)
'''


def run(tmp_path, days_ago, *args, status_sha=""):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    last = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    log = tmp_path / "calls.log"
    log.write_text("")
    environment = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GH_REPO": "o/r", "FAKE_LAST": last,
                   "FAKE_LOG": str(log), "FAKE_STATUS_SHA": status_sha, "GITHUB_RUN_ID": "42"}
    result = subprocess.run(["bash", str(SCRIPT), *args], env=environment, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    puts = [c for c in map(json.loads, log.read_text().splitlines()) if "-X" in c]
    return result.stdout, puts


def fields(call):
    return dict(call[i + 1].split("=", 1) for i, a in enumerate(call) if a == "-f")


def test_recent_commit_nothing_to_do(tmp_path):
    out, puts = run(tmp_path, 3)
    assert puts == [] and "nothing to commit" in out


def test_old_commit_creates_status(tmp_path):
    out, puts = run(tmp_path, 26)
    assert len(puts) == 1
    f = fields(puts[0])
    assert f["branch"] == "main" and "sha" not in f
    text = base64.b64decode(f["content"]).decode()
    assert "60 days" in text and "/o/r/actions/runs/42" in text


def test_old_commit_replaces_status(tmp_path):
    _, puts = run(tmp_path, 40, status_sha="deadbeef")
    assert fields(puts[0])["sha"] == "deadbeef"


def test_force_and_threshold(tmp_path):
    assert len(run(tmp_path, 1, "25", "--force")[1]) == 1
    assert run(tmp_path, 10, "11")[1] == []
    assert len(run(tmp_path, 10, "10")[1]) == 1
