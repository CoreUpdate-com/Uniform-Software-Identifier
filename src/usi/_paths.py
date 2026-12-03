"""Where the data files of the repository are (registry/, spec/).

- From a checkout (or an editable install): the repository root.
- From the single-file executable built by PyInstaller: the folder it unpacks
  itself into, where the build copies them.
- From an ordinary installation (``pip install``): ``<prefix>/share/usi``,
  where the package installs them (``[tool.setuptools.data-files]``).
"""

from __future__ import annotations

import site
import sys
from pathlib import Path


def _candidates() -> list[Path]:
    here = Path(__file__).resolve()
    found = [here.parents[2]]  # src/usi/_paths.py -> repository root
    for base in (sys.prefix, sys.exec_prefix, getattr(site, "USER_BASE", None) or site.getuserbase()):
        found.append(Path(base) / "share" / "usi")
    found.append(here.parents[1] / "share" / "usi")  # pip install --target <dir>: <dir>/usi/_paths.py
    return found


def root() -> Path:
    bundle = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and bundle:
        return Path(bundle)
    candidates = _candidates()
    for candidate in candidates:
        if (candidate / "registry").is_dir() and (candidate / "spec" / "types.json").is_file():
            return candidate
    return candidates[0]
