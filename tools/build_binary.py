"""Build the single-file executable ``usi`` (``usi.exe`` on Windows) with PyInstaller.

usage: python tools/build_binary.py [--dist out/bin] [--work <folder for temporary files>]

The executable carries the registry and the type table; it needs no Python and
no dictionary file. Requires: pip install pyinstaller pyyaml
"""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path, default=ROOT / "out" / "bin")
    parser.add_argument("--work", type=Path, default=Path(tempfile.gettempdir()) / "usi-pyinstaller")
    args = parser.parse_args()
    import PyInstaller.__main__

    data = [(ROOT / "registry", "registry"), (ROOT / "spec" / "types.json", "spec"), (ROOT / "src" / "usi" / "web" / "page.html", "usi/web")]
    hidden = ["usi.scan", "usi.index.static", "usi.index.names", "usi.index.export", "usi.index.build", "usi.web.server"]
    PyInstaller.__main__.run([
        "--onefile", "--name", "usi", "--clean", "--noconfirm",
        "--paths", str(ROOT / "src"),
        "--distpath", str(args.dist.resolve()), "--workpath", str(args.work), "--specpath", str(args.work),
        *[item for source, target in data for item in ("--add-data", f"{source}{os.pathsep}{target}")],
        *[item for module in hidden for item in ("--hidden-import", module)],
        str(ROOT / "src" / "usi" / "__main__.py"),
    ])


if __name__ == "__main__":
    main()
