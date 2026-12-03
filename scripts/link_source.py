"""Make the server importable from this folder without building or downloading anything.

Writes a .pth file into the virtual environment that points at ./src. This is
what an editable install does, minus the step where pip fetches build tools
that are not in the lock file.

Usage:  python scripts/link_source.py   (with the virtual environment's python)
"""

from __future__ import annotations

import sysconfig
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src"


def main() -> None:
    target = Path(sysconfig.get_paths()["purelib"]) / "zwcad_standard_mcp.pth"
    target.write_text(f"{SOURCE}\n", encoding="utf-8")
    print(f"{target} -> {SOURCE}")


if __name__ == "__main__":
    main()
