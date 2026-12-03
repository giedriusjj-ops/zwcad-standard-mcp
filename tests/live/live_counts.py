"""Live check: counts made through the placements engine equal the plain counts.

Needs ZWCAD running with VERIFICATION_DIR/luminaire-containers.dwg available.
Nothing is modified.

Usage:  python tests/live/live_counts.py VERIFICATION_DIR [--reference PREFIX NAME=TOTAL ...]

With --reference, an already open drawing whose name starts with PREFIX is also
checked: for each NAME=TOTAL the engine's direct + nested count of block NAME
must equal TOTAL.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pythoncom
import win32com.client

from zwcad_standard_mcp.adapters.factory import build_adapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.services import CadService

COPY = "luminaire-containers.dwg"


def main(arguments: list[str]) -> int:
    folder = Path(arguments[0])
    reference_prefix, expected = None, {}
    if "--reference" in arguments:
        position = arguments.index("--reference")
        reference_prefix = arguments[position + 1]
        expected = {name: int(total) for name, total in (item.rsplit("=", 1) for item in arguments[position + 2 :])}

    pythoncom.CoInitialize()
    app = win32com.client.GetActiveObject("ZWCAD.Application")
    settings = Settings(adapter="com", allow_write=False)
    service = CadService(build_adapter(settings), settings)
    failures = 0

    def activate(prefix: str, open_from: Path | None = None) -> str:
        for index in range(app.Documents.Count):
            document = app.Documents.Item(index)
            if document.Name.startswith(prefix):
                break
        else:
            if open_from is None:
                raise SystemExit(f"no open drawing starts with {prefix!r}")
            document = app.Documents.Open(str(open_from))
        document.Activate()
        for _wait in range(100):
            if app.ActiveDocument.Name == document.Name:
                break
            time.sleep(0.1)
        return app.ActiveDocument.Name

    def until_complete(**arguments: object) -> dict:
        started = time.perf_counter()
        for attempt in range(1, 16):
            result = service.count_block_references(limit=100000, **arguments)
            if result["complete"] and result.get("nested_complete", True):
                print(f"  {arguments}: {time.perf_counter() - started:.1f}s, {attempt} call(s)", flush=True)
                return result
        raise SystemExit(f"not complete after 15 calls: {arguments}")

    previous = app.ActiveDocument.Name
    try:
        print("drawing:", activate(COPY, folder / COPY), flush=True)
        plain = {row["block_name"]: row for row in until_complete(include_nested=True)["data"]}
        engine = {row["block_name"]: row for row in until_complete(include_nested=True, by_layer=True)["data"]}
        different = [
            name
            for name in sorted(set(plain) | set(engine))
            if (plain.get(name, {}).get("count"), plain.get(name, {}).get("nested_count"))
            != (engine.get(name, {}).get("count"), engine.get(name, {}).get("nested_count"))
        ]
        print(f"  {len(plain)} block names; differing between the two ways of counting: {len(different)}", flush=True)
        for name in different[:10]:
            print("   ", name, plain.get(name), engine.get(name), flush=True)
        unbalanced = [name for name, row in engine.items() if sum(row["layers"].values()) != row["total_count"]]
        print(f"  per-layer breakdowns that do not add up to the total: {len(unbalanced)}", flush=True)
        failures += bool(different) + bool(unbalanced)

        if reference_prefix:
            print("drawing:", activate(reference_prefix), flush=True)
            for name, total in expected.items():
                row = {r["block_name"]: r for r in until_complete(name_pattern=name, include_nested=True, by_layer=True)["data"]}.get(name)
                found = row["total_count"] if row else 0
                verdict = "ok" if found == total else "WRONG"
                print(f"  {name}: {found} (expected {total}) {verdict}; layers {row['layers'] if row else {}}", flush=True)
                failures += found != total
    finally:
        for index in range(app.Documents.Count):
            if app.Documents.Item(index).Name == previous:
                app.Documents.Item(index).Activate()
    print("MATCH" if not failures else "MISMATCH", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
