"""Sandbox entrypoint for predicted-forex-week-01 (Python 3.13, stdlib).

The make.fun sandbox is network-isolated and takes no secrets; the
live bot runs on the entrant's own machine (python/main.py). All this
program does is copy the bind receipt PREDICTED.json from the
repository root (/bot) to /output/PREDICTED.json, byte for byte.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(bot_dir / "PREDICTED.json", output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"cannot copy PREDICTED.json from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
