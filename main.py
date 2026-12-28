"""Sandbox entrypoint for predicted-crypto-week-02 (Python 3.13, stdlib only).

The make.fun grading sandbox runs offline with env_secrets: false. This
program's whole job is to copy the bind-by-receipt file PREDICTED.json from
the repository root to /output/PREDICTED.json, byte for byte. The live
trading bot (bot.py) runs on the entrant's own infrastructure; nothing
here trades, and nothing else written here is scored. The copy is exact
(shutil.copyfile) so the two sandbox executions the grader runs produce
byte-identical output.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def find_bind_file() -> Path:
    candidates = [
        Path(__file__).resolve().parent / "PREDICTED.json",
        Path("/bot/PREDICTED.json"),
        Path.cwd() / "PREDICTED.json",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("PREDICTED.json not found beside main.py, /bot, or cwd")


def main() -> int:
    source = find_bind_file()
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    destination = out_dir / "PREDICTED.json"
    shutil.copyfile(source, destination)
    print(f"copied {source} -> {destination} ({destination.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
