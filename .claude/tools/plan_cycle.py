#!/usr/bin/env python3
"""The retired name of ``daily_cycle.py``, kept readable for one day.

A daily session launched before the rename holds this path in its launcher
loop (``live-name``) and its skills' text. This shim runs the renamed tool
with the same arguments, so that session's calls keep working. Delete it the
day after the rename merges.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import daily_cycle  # noqa: E402

if __name__ == "__main__":
    sys.exit(daily_cycle.main())
