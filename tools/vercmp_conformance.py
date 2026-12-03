"""Check the version comparators against the real package managers.

    1. pairs   build pair files from crafted versions and, optionally, a list of real ones
    2. run the three container commands printed by ``pairs``
    3. check   compare the answers of dpkg / rpm / apk with usi.versions

--versions takes a TSV of "family<TAB>package<TAB>version" lines (deb or rpm). If
those versions were observed on real systems, keep that file and the pair files
in a private directory.
"""

from __future__ import annotations

import argparse
import random
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from usi.versions import apk, deb, rpm  # noqa: E402

CRAFTED = {
    "deb": [
        "1.0", "1.0-0", "1.0-1", "1.0~rc1-1", "1.0~~-1", "1:0.9", "0:1.0-1", "1.0+dfsg-1", "1.0+really0.9-1",
        "1.0-1ubuntu2.8", "1.0-1ubuntu2.10", "1.0-1+deb12u1", "1.0-1~deb12u1", "1.0-1~bpo12+1", "1.0-1+b1",
        "1.0a", "1.0A", "1.0.", "1.00", "1.0-1build1", "2:1.0-1", "1.0+", "1.0-", "1.0~", "1.0-1.", "10", "9",
    ],
    "rpm": [
        "1.0-1", "1.0-1.el9", "1.0-1.el9_6", "1.0-1.el9_6.1", "1.0-10.el9", "1.0~rc1-1", "1.0^git1-1", "1.0-1^1",
        "1:0.9-1", "0:1.0-1", "1.0a-1", "1.0A-1", "1.00-1", "1.0.0-1", "1.0-1.0.1.el9", "1.0-1.el9.rocky.0.1",
        "1.0-1.module+el8.9.0+1+abc", "1.0_1-1", "1.0+1-1", "10-1", "9-1", "1.0", "1.0~-1", "1.0~^1-1", "a-1", "1a-1",
    ],
    "apk": [
        "1.0", "1.0-r0", "1.0-r1", "1.0-r10", "1.0.0", "1.1", "1.10", "1.9", "1.01", "1.1a", "1.1b", "1.1_alpha",
        "1.1_alpha1", "1.1_alpha2", "1.1_beta", "1.1_pre", "1.1_rc1", "1.1_rc2", "1.1_p1", "1.1_p2", "1.1_git",
        "1.1_git20240101", "1.1_cvs", "1.1_svn", "1.1_hg", "1.1_rc1_p1", "1.1_p1_rc1", "1.1a_rc1", "2", "10", "0.9",
        "3.0.15-r0", "3.0.15-r1", "1.1_rc1-r3", "1.1_p1-r0", "1.0.1", "1.0.01", "1.0.10", "20240101", "1.1_beta2",
    ],
}
COMMANDS = """
Run (the directory is mounted at /data):

  docker run --rm -v "<dir>:/data" debian:stable-slim sh /data/run_deb.sh
  docker run --rm -v "<dir>:/data" rockylinux:9 python3 /data/run_rpm.py
  docker run --rm -v "<dir>:/data" alpine:3 sh /data/run_apk.sh
"""
RUN_DEB = """#!/bin/sh
tab=$(printf '\\t')
while IFS="$tab" read -r a b; do
  dpkg --compare-versions "$a" lt "$b" 2>/dev/null; lt=$?
  dpkg --compare-versions "$a" eq "$b" 2>/dev/null; eq=$?
  if [ "$lt" -gt 1 ] || [ "$eq" -gt 1 ]; then r=invalid
  elif [ "$lt" -eq 0 ]; then r=-1
  elif [ "$eq" -eq 0 ]; then r=0
  else r=1; fi
  printf '%s\\t%s\\t%s\\n' "$a" "$b" "$r"
done < /data/deb_pairs.tsv > /data/deb_result.tsv
"""
RUN_APK = """#!/bin/sh
tab=$(printf '\\t')
while IFS="$tab" read -r a b; do
  case "$(apk version -t "$a" "$b")" in
    "<") r=-1 ;; "=") r=0 ;; ">") r=1 ;; *) r=invalid ;;
  esac
  printf '%s\\t%s\\t%s\\n' "$a" "$b" "$r"
done < /data/apk_pairs.tsv > /data/apk_result.tsv
"""
RUN_RPM = """import rpm

def split(evr):
    epoch = "0"
    head, sep, rest = evr.partition(":")
    if sep and head.isdigit():
        epoch, evr = head, rest
    version, sep, release = evr.rpartition("-")
    if not sep:
        return epoch, evr, None
    return epoch, version, release

with open("/data/rpm_pairs.tsv", encoding="utf-8") as src, open("/data/rpm_result.tsv", "w", encoding="utf-8") as out:
    for line in src:
        a, b = line.rstrip("\\n").split("\\t")
        ea, va, ra = split(a)
        eb, vb, rb = split(b)
        if ra is None or rb is None:
            ra = rb = ""
        out.write("%s\\t%s\\t%d\\n" % (a, b, rpm.labelCompare((ea, va, ra), (eb, vb, rb))))
"""


def _pairs(versions_by_name: dict[str, set[str]], limit: int, rng: random.Random) -> list[tuple[str, str]]:
    pairs = set()
    everything = sorted({v for versions in versions_by_name.values() for v in versions})
    for name in sorted(versions_by_name):
        versions = sorted(versions_by_name[name])
        pairs.update(zip(versions, versions[1:]))
    pairs = rng.sample(sorted(pairs), min(len(pairs), limit * 3 // 4))
    while len(pairs) < limit and len(everything) > 1:
        pairs.append(tuple(rng.sample(everything, 2)))
    return pairs


def cmd_pairs(args) -> int:
    observed = {"deb": defaultdict(set), "rpm": defaultdict(set)}
    if args.versions:
        for line in args.versions.read_text(encoding="utf-8").splitlines():
            fields = line.split("\t")
            if len(fields) == 3 and fields[0] in observed and fields[2].strip():
                observed[fields[0]][fields[1]].add(fields[2].strip())
    args.dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261126)
    for family in ("deb", "rpm", "apk"):
        crafted = CRAFTED[family]
        pairs = [(a, b) for a in crafted for b in crafted]
        if family in observed:
            pairs += _pairs(observed[family], args.limit, rng)
        (args.dir / f"{family}_pairs.tsv").write_text(
            "".join(f"{a}\t{b}\n" for a, b in pairs), encoding="utf-8", newline="\n"
        )
        print(f"{family}: {len(pairs)} pairs")
    (args.dir / "run_deb.sh").write_text(RUN_DEB, encoding="utf-8", newline="\n")
    (args.dir / "run_apk.sh").write_text(RUN_APK, encoding="utf-8", newline="\n")
    (args.dir / "run_rpm.py").write_text(RUN_RPM, encoding="utf-8", newline="\n")
    print(COMMANDS.replace("<dir>", str(args.dir.resolve())))
    return 0


def cmd_check(args) -> int:
    failed = False
    for family, module in (("deb", deb), ("rpm", rpm), ("apk", apk)):
        path = args.dir / f"{family}_result.tsv"
        if not path.exists():
            print(f"{family}: no result file, not checked")
            failed = True
            continue
        total = mismatches = invalid = 0
        examples = []
        for line in path.read_text(encoding="utf-8").splitlines():
            a, b, expected = line.split("\t")
            if expected == "invalid":
                invalid += 1
                continue
            total += 1
            got = module.compare(a, b)
            if got != int(expected):
                mismatches += 1
                if len(examples) < args.examples:
                    examples.append(f"    {a!r} vs {b!r}: tool={expected} usi={got}")
        print(f"{family}: {total} pairs compared, {mismatches} mismatches, {invalid} rejected by the tool")
        print("\n".join(examples))
        failed = failed or mismatches > 0
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    pairs = sub.add_parser("pairs")
    pairs.add_argument("--versions", type=Path, help="TSV: family, package, version")
    pairs.add_argument("--dir", type=Path, required=True)
    pairs.add_argument("--limit", type=int, default=6000)
    pairs.set_defaults(func=cmd_pairs)
    check = sub.add_parser("check")
    check.add_argument("--dir", type=Path, required=True)
    check.add_argument("--examples", type=int, default=15)
    check.set_defaults(func=cmd_check)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
