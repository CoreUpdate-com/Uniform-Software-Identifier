"""Where the data files of the repository are (registry/, spec/).

From a checkout, the repository root. From the single-file executable built by
PyInstaller, the folder it unpacks itself into, where the build copies them.
"""

from __future__ import annotations

import sys
from pathlib import Path


def root() -> Path:
    bundle = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and bundle:
        return Path(bundle)
    return Path(__file__).resolve().parents[2]
