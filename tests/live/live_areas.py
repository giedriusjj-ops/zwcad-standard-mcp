"""Live check: areas, counts per zone or container, and lengths.

Needs ZWCAD running and, in VERIFICATION_DIR, the two drawings that
live_placements.py uses. The script works on a throwaway copy of
luminaire-containers.dwg: it draws three zone outlines (one with an arc side,
one inside another), labels, and some cable geometry with plain ZWCAD calls,
then compares what the tools report with values worked out here without the
tools' own geometry code. The copy is closed without saving and deleted.

Usage:  python tests/live/live_areas.py VERIFICATION_DIR
"""

from __future__ import annotations

import math
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

import pythoncom
import win32com.client

from zwcad_standard_mcp.adapters.factory import build_adapter
from zwcad_standard_mcp.config import Settings
from zwcad_standard_mcp.geometry import outline_area
from zwcad_standard_mcp.placements import expand_placements, pattern_matcher
from zwcad_standard_mcp.services import CadService, LightingService

NESTED, EXPLODED, WORK = "luminaire-containers.dwg", "luminaire-containers-exploded.dwg", "live-areas-work.dwg"
LUMINAIRES = {"392 - LIGHT": 605, "spot light symbol": 294}
ZONES, LABELS, COPY_LABELS, CABLE = "MCP-TEST-ZONES", "MCP-TEST-LABELS", "MCP-TEST-COPY", "MCP-TEST-CABLE"
RUN_BLOCK = "MCP-TEST-RUN"
METRES = {4: 0.001, 5: 0.01, 6: 1.0}


def doubles(*values: float):
    return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(float(value) for value in values))


def clear_of(value: float, coordinates: list[float], gap: float = 1.0) -> float:
    """Move a boundary until no symbol is within ``gap`` of it, so that no symbol is a borderline case."""
    for _attempt in range(2000):
        if all(abs(value - coordinate) > gap for coordinate in coordinates):
            return value
        value += 7.3
    raise SystemExit("could not place a boundary clear of the symbols")


class Check:
    def __init__(self) -> None:
        self.failures = 0

    def same(self, what: str, found: object, expected: object) -> None:
        ok = found == expected
        self.failures += not ok
        print(f"  {'ok   ' if ok else 'WRONG'} {what}: {found!r}" + ("" if ok else f" (expected {expected!r})"), flush=True)

    def close(self, what: str, found: float | None, expected: float, relative: float = 1e-9) -> None:
        ok = found is not None and math.isclose(found, expected, rel_tol=relative, abs_tol=1e-6)
        self.failures += not ok
        print(f"  {'ok   ' if ok else 'WRONG'} {what}: {found!r}" + ("" if ok else f" (expected {expected!r})"), flush=True)


def main(folder: Path) -> int:
    pythoncom.CoInitialize()
    app = win32com.client.GetActiveObject("ZWCAD.Application")
    settings = Settings(adapter="com", allow_write=False)
    adapter = build_adapter(settings)
    cad = CadService(adapter, settings)
    lighting = LightingService(adapter, settings, cad)
    check = Check()

    def find(name: str):
        for index in range(app.Documents.Count):
            if app.Documents.Item(index).Name == name:
                return app.Documents.Item(index)
        return None

    def use(name: str):
        document = find(name) or app.Documents.Open(str(folder / name))
        document.Activate()
        for _wait in range(100):
            if app.ActiveDocument.Name == name:
                break
            time.sleep(0.1)
        if app.ActiveDocument.Name != name:
            raise SystemExit(f"active document is {app.ActiveDocument.Name}, expected {name}")
        return app.ActiveDocument

    def until_complete(call, **arguments: object) -> dict:
        started = time.perf_counter()
        for attempt in range(1, 31):
            result = call(**arguments)
            if not result.get("success", True):
                raise SystemExit(f"{call.__name__} failed: {result}")
            if result.get("complete", True):
                print(f"  ({call.__name__}: {time.perf_counter() - started:.1f}s, {attempt} call(s))", flush=True)
                return result
        raise SystemExit(f"{call.__name__}: not complete after 30 calls")

    previous = app.ActiveDocument.Name
    stale = find(WORK)
    if stale is not None:
        stale.Close(False)
    shutil.copyfile(folder / NESTED, folder / WORK)
    work = None
    try:
        # ---- where every luminaire really is, taken from the drawing ZWCAD itself exploded
        use(EXPLODED)
        for _attempt in range(12):
            sources = adapter.block_placement_sources("model", list(LUMINAIRES))
            if sources["complete"]:
                break
        else:
            raise SystemExit("exploded copy: not complete after 12 calls")
        placements, _not_expanded = expand_placements(
            sources["top"], sources["definitions"], pattern_matcher(list(LUMINAIRES))
        )
        symbols = [(item.block_name, item.position[0], item.position[1]) for item in placements if item.depth == 0]
        print(f"exploded copy: {len(symbols)} luminaires placed directly", flush=True)
        check.same("luminaires in the exploded copy", len(symbols), sum(LUMINAIRES.values()))
        xs, ys = sorted(x for _name, x, _y in symbols), sorted(y for _name, _x, y in symbols)
        x0, x1, y0, y1 = xs[0], xs[-1], ys[0], ys[-1]
        margin = 1000.0

        # ---- the test geometry, decided here
        split_x = clear_of(xs[len(xs) // 2], xs)
        middle_y = clear_of(ys[len(ys) // 2], ys)
        zone_a = (x0 - margin, y0 - margin, split_x, y1 + margin)
        zone_c = (x0 - margin / 2, y0 - margin / 2, clear_of(xs[len(xs) // 4], xs), middle_y)  # inside zone A
        b_left = clear_of(split_x + 50.0, xs)
        b_right = clear_of(max(xs[(len(xs) * 7) // 10], b_left + 500.0), xs)
        b_low, b_high = y0 - margin, middle_y
        radius, centre_y = (b_high - b_low) / 2, (b_high + b_low) / 2
        for _attempt in range(2000):  # the arc side must not pass within 1 unit of a symbol either
            if all(abs(math.hypot(x - b_right, y - centre_y) - radius) > 1.0 for _name, x, y in symbols if x > b_right):
                break
            b_right = clear_of(b_right + 7.3, xs)
        else:
            raise SystemExit("could not place the arc side clear of the symbols")

        def in_box(x: float, y: float, box: tuple[float, float, float, float]) -> bool:
            return box[0] < x < box[2] and box[1] < y < box[3]

        def owner(x: float, y: float) -> str:
            if in_box(x, y, zone_c):
                return "C"
            if in_box(x, y, zone_a):
                return "A"
            if in_box(x, y, (b_left, b_low, b_right, b_high)):
                return "B"
            if x >= b_right and math.hypot(x - b_right, y - centre_y) < radius:
                return "B"  # inside the half circle on zone B's right side
            return "none"

        expected: dict[str, Counter] = {key: Counter() for key in ("A", "B", "C", "none")}
        for name, x, y in symbols:
            expected[owner(x, y)][name] += 1
        print("worked out here:", {key: dict(value) for key, value in expected.items()}, flush=True)

        # ---- draw it into the throwaway copy with plain ZWCAD calls
        work = use(WORK)
        space = work.ModelSpace
        for layer in (ZONES, LABELS, COPY_LABELS, CABLE):
            work.Layers.Add(layer)

        def polyline(points: list[tuple[float, float]], layer: str, closed: bool, bulges: dict[int, float] | None = None):
            entity = space.AddLightWeightPolyline(doubles(*[value for pair in points for value in pair]))
            entity.Closed = closed
            entity.Layer = layer
            for index, bulge in (bulges or {}).items():
                entity.SetBulge(index, bulge)
            return entity

        def rectangle(box: tuple[float, float, float, float], bulges: dict[int, float] | None = None):
            left, low, right, high = box
            return polyline([(left, low), (right, low), (right, high), (left, high)], ZONES, True, bulges)

        handles = {
            "A": rectangle(zone_a).Handle,
            "C": rectangle(zone_c).Handle,
            # bulge 1 on the right side: a half circle bulging outwards
            "B": rectangle((b_left, b_low, b_right, b_high), {1: 1.0}).Handle,
        }
        open_handle = polyline(
            [(x0 - margin, y1 + 2 * margin), (x0, y1 + 2 * margin), (x0, y1 + 3 * margin)], ZONES, False
        ).Handle
        circle = space.AddCircle(doubles(x0 - 3 * margin, y0 - 3 * margin, 0), 100.0)
        circle.Layer = ZONES

        def text(value: str, x: float, y: float, layer: str = LABELS) -> None:
            space.AddText(value, doubles(x, y, 0), 200.0).Layer = layer

        text("Zone A", x0 - 0.75 * margin, y1 + 0.5 * margin)
        text("C1", x0 - 0.4 * margin, y0 - 0.4 * margin)
        text("C2", x0 - 0.3 * margin, y0 - 0.3 * margin)
        space.AddMText(doubles(b_left + 10, b_low + 300, 0), 2000.0, "\\A1;Zone B").Layer = LABELS

        base_x, base_y = x1 + 10 * margin, y0
        line = space.AddLine(doubles(base_x, base_y, 0), doubles(base_x + 3000, base_y + 4000, 0))
        bent = polyline(
            [(base_x, base_y + 5000), (base_x + 1000, base_y + 5000), (base_x + 1000, base_y + 6000)], CABLE, False, {1: 1.0}
        )
        arc = space.AddArc(doubles(base_x, base_y + 8000, 0), 700.0, 0.0, math.pi / 2)
        spline = space.AddSpline(
            doubles(base_x, base_y + 10000, 0, base_x + 500, base_y + 10400, 0, base_x + 1000, base_y + 10000, 0),
            doubles(1, 0, 0),
            doubles(1, 0, 0),
        )
        for entity in (line, arc, spline):
            entity.Layer = CABLE
        direct_by_zwcad = float(line.Length) + float(bent.Length) + float(arc.ArcLength)
        direct_by_formula = 5000.0 + 1000.0 + math.pi * 500.0 + 700.0 * math.pi / 2

        block = work.Blocks.Add(doubles(0, 0, 0), RUN_BLOCK)
        block.AddLine(doubles(0, 0, 0), doubles(2000, 0, 0)).Layer = CABLE
        block.AddLine(doubles(0, 100, 0), doubles(500, 100, 0)).Layer = "0"
        block.AddLine(doubles(0, 200, 0), doubles(300, 200, 0)).Layer = ZONES

        def place(x: float, sx: float, sy: float, layer: str) -> None:
            space.InsertBlock(doubles(base_x + x, base_y - 20000, 0), RUN_BLOCK, sx, sy, 1.0 if sx != sy else abs(sx), 0.3).Layer = layer

        place(0, 2, 2, CABLE)
        place(10000, 2, 2, CABLE)
        place(20000, -2, 2, CABLE)  # mirrored copy: still twice the size
        place(30000, 1, 2, CABLE)  # stretched: cannot be measured
        place(40000, 1, 1, "0")  # its layer-0 line is then shown on layer 0, not on the cable layer
        nested_expected = 3 * 2 * (2000.0 + 500.0) + 2000.0
        metres = METRES.get(int(work.GetVariable("INSUNITS")))
        print(f"drawn into {WORK}; drawing unit factor {metres}", flush=True)

        # ---- measure_areas
        print("measure_areas", flush=True)
        areas = until_complete(lighting.measure_areas, area_layer=ZONES, label_layer=LABELS)
        rows = {row["handle"]: row for row in areas["outlines"]}
        check.same("outlines read", sorted(rows), sorted(handles.values()))
        width_b, height_b = b_right - b_left, b_high - b_low
        formulas = {
            "A": ((zone_a[2] - zone_a[0]) * (zone_a[3] - zone_a[1]), 2 * (zone_a[2] - zone_a[0] + zone_a[3] - zone_a[1])),
            "C": ((zone_c[2] - zone_c[0]) * (zone_c[3] - zone_c[1]), 2 * (zone_c[2] - zone_c[0] + zone_c[3] - zone_c[1])),
            "B": (width_b * height_b + math.pi * radius**2 / 2, 2 * width_b + height_b + math.pi * radius),
        }
        for key, (area, perimeter) in formulas.items():
            row = rows.get(handles[key], {})
            check.close(f"zone {key} area", row.get("area"), area)
            check.close(f"zone {key} perimeter", row.get("perimeter"), perimeter)
            if metres:
                check.close(f"zone {key} area in m2", row.get("area_m2"), area * metres * metres)
        check.same("zone A label", rows.get(handles["A"], {}).get("label"), "Zone A")
        check.same("zone B label (formatting code removed)", rows.get(handles["B"], {}).get("label"), "Zone B")
        check.same("zone C label (two texts inside)", rows.get(handles["C"], {}).get("label"), None)
        check.same("zone C candidates", sorted(rows.get(handles["C"], {}).get("candidates", [])), ["C1", "C2"])
        check.same("zone C lies inside zone A", rows.get(handles["C"], {}).get("inside"), handles["A"])
        check.close("total without inner outlines", areas["total_area_without_inner"], formulas["A"][0] + formulas["B"][0])
        check.same("open polyline skipped", areas["skipped_open_outlines"], [open_handle])
        check.same("circle reported as not supported", areas.get("not_supported"), {"circles": 1})
        for outline in adapter.list_outlines(ZONES)["outlines"]:
            check.close(
                f"own area formula equals ZWCAD's Area for {outline.handle}",
                outline_area(outline.vertices, outline.bulges),
                outline.area,
            )

        # ---- count_blocks_by_area by outline
        print("count_blocks_by_area, group_by=outline", flush=True)
        counted = until_complete(
            lighting.count_blocks_by_area, name_patterns=list(LUMINAIRES), area_layer=ZONES, label_layer=LABELS
        )
        groups = {group["area"]: group for group in counted["groups"]}
        for key in ("A", "B", "C"):
            check.same(f"zone {key} counts", groups.get(handles[key], {}).get("counts"), dict(expected[key].most_common()))
        check.same("unassigned counts", counted["unassigned"]["counts"], dict(expected["none"].most_common()))
        check.same("total", counted["total"], sum(LUMINAIRES.values()))
        check.same("reconciles", counted["reconciles"], True)

        # ---- count_blocks_by_area by container, against a count made here with plain ZWCAD calls
        print("count_blocks_by_area, group_by=container", flush=True)
        contents: dict[str, list[str]] = {}

        def children(name: str) -> list[str]:
            if name not in contents:
                contents[name] = [
                    entity.Name for entity in work.Blocks.Item(name) if entity.ObjectName == "AcDbBlockReference"
                ]
            return contents[name]

        occurrences: Counter = Counter()

        def walk(name: str, times: int) -> None:
            occurrences[name] += times
            for child, number in Counter(children(name)).items():
                walk(child, times * number)

        for entity in space:
            if entity.ObjectName == "AcDbBlockReference":
                walk(entity.Name, 1)
        by_container = {}
        for name, kids in contents.items():
            inside = Counter(kid for kid in kids if kid in LUMINAIRES)
            if inside:
                by_container[name] = {"copies": occurrences[name], "total": occurrences[name] * sum(inside.values())}
        grouped = until_complete(lighting.count_blocks_by_area, name_patterns=list(LUMINAIRES), group_by="container")
        found = {group["container"]: {"copies": group["copies"], "total": group["total"]} for group in grouped["groups"]}
        check.same("containers and their totals", found, by_container)
        check.same("container totals reconcile", grouped["reconciles"], True)
        check.same("nothing unassigned (no luminaire is placed directly)", grouped["unassigned"]["total"], 0)

        per_copy = until_complete(
            lighting.count_blocks_by_area, name_patterns=list(LUMINAIRES), group_by="container", per_copy=True
        )
        check.same("one group per placed copy", len(per_copy["groups"]), sum(v["copies"] for v in by_container.values()))
        check.same("per-copy total", sum(group["total"] for group in per_copy["groups"]), sum(LUMINAIRES.values()))

        # ---- measure_lengths
        print("measure_lengths", flush=True)
        lengths = until_complete(lighting.measure_lengths, layer_pattern=CABLE)
        check.same("layers reported", [row["layer"] for row in lengths["layers"]], [CABLE])
        row = lengths["layers"][0] if lengths["layers"] else {}
        check.close("formula equals ZWCAD's own Length for the drawn objects", direct_by_formula, direct_by_zwcad)
        check.close("direct length", row.get("direct_length"), direct_by_zwcad)
        check.close("length inside blocks", row.get("nested_length"), nested_expected)
        check.same("objects measured", row.get("objects"), 3 + 3 * 2 + 1)
        if metres:
            check.close("total in metres", lengths.get("total_length_m"), (direct_by_zwcad + nested_expected) * metres)
        check.same("spline listed as not measured", lengths["not_measured"]["curves"], {CABLE: 1})
        check.same(
            "stretched copy listed as not measured",
            [item["block_name"] for item in lengths["not_measured"]["stretched_blocks"]],
            [RUN_BLOCK],
        )
        direct_only = until_complete(lighting.measure_lengths, layer_pattern=CABLE, include_nested=False)
        check.close("without blocks", direct_only["total_length"], direct_by_zwcad)

        # ---- naming one placed copy by a label inside it (drawing changes, so the drawing is read again)
        print("count_blocks_by_area, per_copy with a label", flush=True)
        listed = until_complete(
            cad.list_block_references, scope="model", block_name="spot light symbol", has_attributes=None, limit=1, include_nested=True
        )
        sample = listed["data"][0]
        copy_key = sample["path"].rsplit("/", 1)[0]
        text("COPY-X", sample["position"][0], sample["position"][1], COPY_LABELS)
        labelled = until_complete(
            lighting.count_blocks_by_area,
            name_patterns=list(LUMINAIRES),
            group_by="container",
            per_copy=True,
            label_layer=COPY_LABELS,
        )
        named = [group["copy"] for group in labelled["groups"] if group["label"] == "COPY-X"]
        check.same("exactly one copy is named by the label", len(named), 1)
        holder = next((group for group in labelled["groups"] if group["copy"] == copy_key), {})
        print(f"  the labelled symbol sits in copy {copy_key} of {holder.get('container')}; named copies: {named}", flush=True)
        check.same("per-copy total after the label", sum(group["total"] for group in labelled["groups"]), sum(LUMINAIRES.values()))
    finally:
        if work is not None:
            work.Close(False)
        (folder / WORK).unlink(missing_ok=True)
        for leftover in folder.glob("live-areas-work.*"):
            leftover.unlink(missing_ok=True)
        again = find(previous)
        if again is not None:
            again.Activate()
    print("MATCH" if not check.failures else f"MISMATCH ({check.failures})", flush=True)
    return 1 if check.failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
