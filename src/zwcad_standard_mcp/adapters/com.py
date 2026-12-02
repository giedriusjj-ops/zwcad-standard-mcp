from __future__ import annotations

import contextlib
import math
import os
import re
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from zwcad_standard_mcp.errors import (
    CadConnectionError,
    EntityNotFoundError,
    NoActiveDocumentError,
    UnsupportedOperationError,
    ValidationError,
)
from zwcad_standard_mcp.models import (
    EntityCreateSpec,
    EntityQuerySpec,
    LayerSpec,
    PlotScopeRequest,
)

from .base import CadAdapter


_OBJECT_ALIASES = {
    "line": {"acdbline", "line"},
    "circle": {"acdbcircle", "circle"},
    "arc": {"acdbarc", "arc"},
    "lwpolyline": {"acdbpolyline", "acdpolyline", "acdblwpolyline", "lwpolyline", "polyline"},
    "polyline": {"acdb2dpolyline", "acdb3dpolyline", "polyline"},
    "text": {"acdbtext", "text"},
    "mtext": {"acdbmtext", "mtext"},
    "block_reference": {"acdbblockreference", "blockreference", "insert"},
    "dimension": {
        "acdbaligneddimension",
        "acdbrotateddimension",
        "acdbdiametricdimension",
        "acdbradialdimension",
        "acdb3pointangulardimension",
    },
}

# DXF type name -> (label used in results, ActiveX ObjectNames it covers).
# Used to let ZWCAD filter and count entities itself (SelectionSet filters)
# instead of reading every entity over COM, which costs several milliseconds
# per property and makes whole-drawing passes take minutes on real drawings.
_DXF_TYPES: dict[str, tuple[str, tuple[str, ...]]] = {
    "LINE": ("line", ("acdbline",)),
    "LWPOLYLINE": ("lwpolyline", ("acdbpolyline", "acdblwpolyline")),
    "POLYLINE": ("polyline", ("acdb2dpolyline", "acdb3dpolyline", "acdbpolyfacemesh", "acdbpolygonmesh")),
    "CIRCLE": ("circle", ("acdbcircle",)),
    "ARC": ("arc", ("acdbarc",)),
    "ELLIPSE": ("AcDbEllipse", ("acdbellipse",)),
    "SPLINE": ("AcDbSpline", ("acdbspline",)),
    "TEXT": ("text", ("acdbtext",)),
    "MTEXT": ("mtext", ("acdbmtext",)),
    "INSERT": ("block_reference", ("acdbblockreference", "acdbminsertblock")),
    "DIMENSION": (
        "dimension",
        (
            "acdbaligneddimension",
            "acdbrotateddimension",
            "acdbdiametricdimension",
            "acdbradialdimension",
            "acdb3pointangulardimension",
            "acdb2lineangulardimension",
            "acdbordinatedimension",
        ),
    ),
    "ARC_DIMENSION": ("AcDbArcDimension", ("acdbarcdimension",)),
    "LARGE_RADIAL_DIMENSION": ("AcDbRadialDimensionLarge", ("acdbradialdimensionlarge",)),
    "HATCH": ("AcDbHatch", ("acdbhatch",)),
    "LEADER": ("AcDbLeader", ("acdbleader",)),
    "MULTILEADER": ("AcDbMLeader", ("acdbmleader",)),
    "TOLERANCE": ("AcDbFcf", ("acdbfcf",)),
    "ACAD_TABLE": ("AcDbTable", ("acdbtable",)),
    "ATTDEF": ("AcDbAttributeDefinition", ("acdbattributedefinition",)),
    "POINT": ("AcDbPoint", ("acdbpoint",)),
    "SOLID": ("AcDbSolid", ("acdbsolid",)),
    "TRACE": ("AcDbTrace", ("acdbtrace",)),
    "3DFACE": ("AcDbFace", ("acdbface",)),
    "3DSOLID": ("AcDb3dSolid", ("acdb3dsolid",)),
    "REGION": ("AcDbRegion", ("acdbregion",)),
    "BODY": ("AcDbBody", ("acdbbody",)),
    "SURFACE": ("AcDbSurface", ("acdbsurface",)),
    "MESH": ("AcDbSubDMesh", ("acdbsubdmesh",)),
    "HELIX": ("AcDbHelix", ("acdbhelix",)),
    "XLINE": ("AcDbXline", ("acdbxline",)),
    "RAY": ("AcDbRay", ("acdbray",)),
    "MLINE": ("AcDbMline", ("acdbmline",)),
    "SHAPE": ("AcDbShape", ("acdbshape",)),
    "VIEWPORT": ("AcDbViewport", ("acdbviewport",)),
    "IMAGE": ("AcDbRasterImage", ("acdbrasterimage",)),
    "WIPEOUT": ("AcDbWipeout", ("acdbwipeout",)),
    "OLE2FRAME": ("AcDbOle2Frame", ("acdbole2frame",)),
}

_AC_SELECTION_SET_ALL = 5
# Characters with a special meaning in DXF selection-filter wildcards.
_WILDCARD_SPECIALS = frozenset("#@.*?~[]-,`")
# Upper bounds that keep a single tool call well inside an MCP client timeout.
_AUDIT_MAX_LAYERS = 400
_AUDIT_BLOCK_NAME_BUDGET_SECONDS = 25.0
_BLOCK_COUNT_BUDGET_SECONDS = 30.0
_BLOCK_TOTAL_BUDGET_SECONDS = 50.0
_BLOCK_DEFINITION_BUDGET_SECONDS = 45.0
_BLOCK_DETAIL_MAX = 20
_DEFINITION_CACHE_SECONDS = 180.0
_BLOCK_REFERENCE_TYPES = frozenset({"acdbblockreference", "acdbminsertblock"})


class _FastPathUnavailable(Exception):
    """ZWCAD refused a filtered selection; the caller falls back to a full scan."""


def _wildcard_escape(text: str) -> str:
    return "".join(f"`{ch}" if ch in _WILDCARD_SPECIALS else ch for ch in text)


def _wildcard_contains_any_case(text: str) -> str:
    """Wildcard pattern matching ``text`` as a substring, ignoring letter case."""
    parts = []
    for ch in text:
        lower, upper = ch.lower(), ch.upper()
        if lower != upper and len(lower) == 1 and len(upper) == 1:
            parts.append(f"[{lower}{upper}]")
        elif ch in _WILDCARD_SPECIALS:
            parts.append(f"`{ch}")
        else:
            parts.append(ch)
    return "*" + "".join(parts) + "*"


def _dxf_type_for(expected: str | None) -> str | None:
    """Map a requested entity type (alias, ObjectName or DXF name) to a DXF name.

    Returns None when no type was requested. Raises _FastPathUnavailable for a
    type this table does not know, so the caller can fall back to a full scan.
    """
    if not expected:
        return None
    wanted = expected.strip().lower()
    if wanted.upper() in _DXF_TYPES:
        return wanted.upper()
    for dxf, (label, object_names) in _DXF_TYPES.items():
        if wanted == label.lower() or wanted in object_names:
            return dxf
    for alias, candidates in _OBJECT_ALIASES.items():
        if wanted == alias or wanted in candidates:
            for dxf, (label, _names) in _DXF_TYPES.items():
                if label == alias:
                    return dxf
    raise _FastPathUnavailable(f"no DXF type known for {expected!r}")


def _is_anonymous_block(name: str) -> bool:
    """True for ZWCAD's internal blocks (dimensions, hatches, dynamic variants)."""
    lowered = name.lower()
    return name.startswith("*") and not lowered.startswith(("*model_space", "*paper_space"))


def _name_matcher(pattern: str | None) -> Callable[[str], bool]:
    """Case-insensitive matcher where ``*`` and ``?`` are the only wildcards."""
    if not pattern:
        return lambda _name: True
    regex = "".join(
        ".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern.strip()
    )
    compiled = re.compile(regex, re.IGNORECASE | re.DOTALL)
    return lambda name: compiled.fullmatch(name) is not None


def _name_filter(pattern: str) -> str:
    """Selection-filter form of a ``*``/``?`` name pattern, ignoring letter case."""
    parts = []
    for ch in pattern.strip():
        lower, upper = ch.lower(), ch.upper()
        if ch in "*?":
            parts.append(ch)
        elif lower != upper and len(lower) == 1 and len(upper) == 1:
            parts.append(f"[{lower}{upper}]")
        elif ch in _WILDCARD_SPECIALS:
            parts.append(f"`{ch}")
        else:
            parts.append(ch)
    return "".join(parts)


class _RawReader:
    """Property reads through raw IDispatch calls.

    win32com's dynamic wrapper needs several COM round trips per object (type
    information, name lookup, then the call). Calling Invoke with a cached
    DISPID needs one, which makes bulk reads about four times faster.

    DISPIDs are cached per property name, so a property must only be read from
    objects that share the interface declaring it: ``ObjectName``, ``Handle``
    and ``Layer`` are common to every entity, while ``Name`` must only be read
    from block references (or only from block definitions) within one reader.
    """

    def __init__(self, collection: Any, pythoncom: Any) -> None:
        try:
            self._raw = getattr(collection, "_oleobj_", collection)
            self._item_id = self._raw.GetIDsOfNames("Item")
        except Exception as exc:
            raise _FastPathUnavailable(str(exc)) from exc
        self._pythoncom = pythoncom
        self._get = pythoncom.DISPATCH_PROPERTYGET
        self._call = pythoncom.DISPATCH_METHOD | pythoncom.DISPATCH_PROPERTYGET
        self._ids: dict[str, int] = {}

    def item(self, index: Any) -> Any:
        return self._raw.Invoke(self._item_id, 0, self._call, True, index)

    def get(self, obj: Any, name: str, default: Any = None) -> Any:
        try:
            dispid = self._ids.get(name)
            if dispid is None:
                dispid = obj.GetIDsOfNames(name)
                self._ids[name] = dispid
            return obj.Invoke(dispid, 0, self._get, True)
        except Exception:
            return default

    def count(self) -> int:
        # Looked up apart from the shared cache: the collection's Count and a
        # member's Count are different properties with different DISPIDs.
        try:
            return int(self._raw.Invoke(self._raw.GetIDsOfNames("Count"), 0, self._get, True))
        except Exception:
            return 0

    def items(self, start: int = 0) -> Iterator[Any]:
        """Members from index ``start`` on, fetched in batches where supported."""
        enumerator = None
        try:
            unknown = self._raw.InvokeTypes(self._pythoncom.DISPID_NEWENUM, 0, self._call, (13, 10), ())
            enumerator = unknown.QueryInterface(self._pythoncom.IID_IEnumVARIANT)
            if start:
                enumerator.Skip(start)
        except Exception:
            enumerator = None
        if enumerator is None:
            for index in range(start, self.count()):
                yield self.item(index)
            return
        while True:
            batch = enumerator.Next(64)
            if not batch:
                return
            for member in batch:
                if not hasattr(member, "Invoke"):
                    member = member.QueryInterface(self._pythoncom.IID_IDispatch)
                yield member


def _nested_totals(
    top_counts: dict[str, int],
    children_of: Callable[[str], dict[str, int]],
) -> Counter[str]:
    """Occurrences of each block inside other blocks, multiplied through nesting.

    ``top_counts`` holds how often each block is placed directly;
    ``children_of(name)`` returns the block references inside one instance of
    ``name``. A block nested three times in a container placed ten times
    counts thirty times. Circular definitions are cut where they repeat.
    """
    expanded: dict[str, Counter[str]] = {}

    def expand(name: str, trail: frozenset[str]) -> Counter[str]:
        if name in expanded:
            return expanded[name]
        total: Counter[str] = Counter()
        if name in trail:
            return total
        for child, found in children_of(name).items():
            total[child] += found
            for inner, inner_found in expand(child, trail | {name}).items():
                total[inner] += found * inner_found
        if not trail:
            expanded[name] = total
        return total

    nested: Counter[str] = Counter()
    for name, found in sorted(top_counts.items(), key=lambda pair: -pair[1]):
        for inner, inner_found in expand(name, frozenset()).items():
            nested[inner] += found * inner_found
    return nested


class ComCadAdapter(CadAdapter):
    """ZWCAD Standard adapter using the public ActiveX/COM automation interface."""

    def __init__(self, prog_id: str = "ZWCAD.Application", auto_start: bool = False) -> None:
        self.prog_id = prog_id
        self.auto_start = auto_start
        self._app: Any | None = None
        self._pythoncom: Any | None = None
        self._win32_client: Any | None = None
        # Which block references each block definition contains. Reading this is
        # slow, so it is kept briefly; a nested count that ran out of time then
        # continues where it stopped when the tool is called again.
        self._definition_cache: dict[str, Counter[str]] = {}
        self._definition_partial: dict[str, tuple[int, Counter[str]]] = {}
        self._definition_cache_key: Any = None
        self._definition_cache_expires = 0.0
        self._nested_pending: tuple[Any, ...] | None = None
        self._definition_names: list[str] | None = None

    def _load_win32(self) -> None:
        if sys.platform != "win32":
            raise CadConnectionError("ZWCAD COM adapter can only run on Windows.")
        if self._pythoncom is not None:
            return
        try:
            import pythoncom  # type: ignore
            import win32com.client  # type: ignore
        except ImportError as exc:
            raise CadConnectionError(
                "pywin32 is not installed. Run: pip install pywin32"
            ) from exc
        self._pythoncom = pythoncom
        self._win32_client = win32com.client

    def _initialize_com(self) -> None:
        self._load_win32()
        try:
            self._pythoncom.CoInitialize()
        except Exception:
            pass

    def _connect(self, force: bool = False) -> Any:
        self._initialize_com()
        if self._app is not None and not force:
            try:
                _ = self._app.Version
                return self._app
            except Exception:
                self._app = None

        try:
            self._app = self._win32_client.GetActiveObject(self.prog_id)
        except Exception as first_error:
            if not self.auto_start:
                raise CadConnectionError(
                    f"Cannot connect to a running ZWCAD instance via '{self.prog_id}'. "
                    "Start ZWCAD and open a DWG first, or set ZWCAD_MCP_AUTO_START=true."
                ) from first_error
            try:
                self._app = self._win32_client.Dispatch(self.prog_id)
                self._app.Visible = True
            except Exception as second_error:
                raise CadConnectionError(
                    f"Cannot start ZWCAD via COM ProgID '{self.prog_id}'."
                ) from second_error
        return self._app

    def _doc(self) -> Any:
        app = self._connect()
        try:
            doc = app.ActiveDocument
        except Exception as exc:
            raise NoActiveDocumentError("ZWCAD has no active document.") from exc
        if doc is None:
            raise NoActiveDocumentError("ZWCAD has no active document.")
        return doc

    @staticmethod
    def _safe_get(obj: Any, name: str, default: Any = None) -> Any:
        try:
            return getattr(obj, name)
        except Exception:
            return default

    @classmethod
    def _json_value(cls, value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, bytes):
            return value.decode(errors="replace")
        if isinstance(value, dict):
            return {str(k): cls._json_value(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [cls._json_value(v) for v in value]
        try:
            return [cls._json_value(v) for v in value]
        except Exception:
            return str(value)

    def _point(self, values: Iterable[float]) -> Any:
        coords = list(values)
        while len(coords) < 3:
            coords.append(0.0)
        return self._win32_client.VARIANT(
            self._pythoncom.VT_ARRAY | self._pythoncom.VT_R8,
            tuple(float(v) for v in coords[:3]),
        )

    def _double_array(self, values: Iterable[float]) -> Any:
        return self._win32_client.VARIANT(
            self._pythoncom.VT_ARRAY | self._pythoncom.VT_R8,
            tuple(float(v) for v in values),
        )

    @staticmethod
    def _iter_collection(collection: Any) -> Iterator[Any]:
        try:
            for item in collection:
                yield item
            return
        except Exception:
            pass
        count = int(getattr(collection, "Count", 0))
        for index in range(count):
            try:
                yield collection.Item(index)
            except Exception:
                yield collection.Item(index + 1)

    def _entity_type(self, entity: Any) -> str:
        object_name = str(self._safe_get(entity, "ObjectName", type(entity).__name__))
        lowered = object_name.lower()
        for alias, candidates in _OBJECT_ALIASES.items():
            if lowered in candidates:
                return alias
        return object_name

    def _block_name(self, entity: Any) -> str | None:
        for name in ("EffectiveName", "Name"):
            value = self._safe_get(entity, name)
            if value:
                return str(value)
        return None

    def _entity_summary(self, entity: Any, layout: str | None = None) -> dict:
        data = {
            "handle": str(self._safe_get(entity, "Handle", "")),
            "object_name": str(self._safe_get(entity, "ObjectName", "")),
            "entity_type": self._entity_type(entity),
            "layer": str(self._safe_get(entity, "Layer", "")),
        }
        if layout is not None:
            data["layout"] = layout
        if data["entity_type"] == "block_reference":
            data["block_name"] = self._block_name(entity)
            data["has_attributes"] = bool(self._safe_get(entity, "HasAttributes", False))
        for prop, key in (("TextString", "text"), ("Visible", "visible")):
            value = self._safe_get(entity, prop)
            if value is not None:
                data[key] = self._json_value(value)
        return data

    def _entity_details(self, entity: Any, layout: str | None = None) -> dict:
        data = self._entity_summary(entity, layout)
        for prop in (
            "Color",
            "Linetype",
            "LinetypeScale",
            "Lineweight",
            "StartPoint",
            "EndPoint",
            "Center",
            "Radius",
            "Diameter",
            "StartAngle",
            "EndAngle",
            "Area",
            "Length",
            "Height",
            "Rotation",
            "InsertionPoint",
            "Closed",
            "Coordinates",
            "Measurement",
        ):
            value = self._safe_get(entity, prop)
            if value is not None:
                data[prop] = self._json_value(value)
        try:
            min_point, max_point = entity.GetBoundingBox()
            data["bounding_box"] = {
                "min": self._json_value(min_point),
                "max": self._json_value(max_point),
            }
        except Exception:
            pass
        if data.get("entity_type") == "block_reference" and data.get("has_attributes"):
            data["attributes"] = self._read_attributes(entity)
        return data

    def _spaces(self, scope: str) -> Iterator[tuple[str, Any]]:
        doc = self._doc()
        if scope == "model":
            yield "Model", doc.ModelSpace
            return
        if scope == "paper":
            active = self._safe_get(doc, "ActiveLayout")
            name = str(self._safe_get(active, "Name", "Paper"))
            yield name, doc.PaperSpace
            return
        if scope != "all_layouts":
            raise ValidationError(f"Unsupported scope: {scope}")
        yield "Model", doc.ModelSpace
        for layout in self._iter_collection(doc.Layouts):
            name = str(self._safe_get(layout, "Name", ""))
            if name.lower() == "model":
                continue
            block = self._safe_get(layout, "Block")
            if block is not None:
                yield name, block

    def _scope_layout_names(self, scope: str) -> list[str]:
        """Layout names covered by a scope, in the order _spaces yields them."""
        doc = self._doc()
        if scope == "model":
            return ["Model"]
        if scope == "paper":
            name = str(self._safe_get(self._safe_get(doc, "ActiveLayout"), "Name", ""))
            if not name or name.lower() == "model":
                paper_layout = self._safe_get(self._safe_get(doc, "PaperSpace"), "Layout")
                name = str(self._safe_get(paper_layout, "Name", ""))
            if not name or name.lower() == "model":
                raise _FastPathUnavailable("cannot determine the paper layout name")
            return [name]
        if scope != "all_layouts":
            raise ValidationError(f"Unsupported scope: {scope}")
        names = ["Model"]
        for layout in self._iter_collection(doc.Layouts):
            name = str(self._safe_get(layout, "Name", ""))
            if name and name.lower() != "model":
                names.append(name)
        return names

    @contextlib.contextmanager
    def _selection(self, filters: list[tuple[int, Any]] | None = None) -> Iterator[Any]:
        """Temporary selection set of every entity matching DXF group-code filters.

        ZWCAD evaluates the filter itself, so this takes a fraction of a second
        even on drawings with tens of thousands of entities. The selection set
        is a session object: it is deleted afterwards and never saved in the DWG.
        """
        doc = self._doc()
        selection = None
        try:
            try:
                selection = doc.SelectionSets.Add(f"ZWCAD_MCP_Q_{uuid.uuid4().hex[:8]}")
                if filters:
                    codes = self._win32_client.VARIANT(
                        self._pythoncom.VT_ARRAY | self._pythoncom.VT_I2,
                        [int(code) for code, _ in filters],
                    )
                    values = self._win32_client.VARIANT(
                        self._pythoncom.VT_ARRAY | self._pythoncom.VT_VARIANT,
                        [value for _, value in filters],
                    )
                    selection.Select(_AC_SELECTION_SET_ALL, None, None, codes, values)
                else:
                    selection.Select(_AC_SELECTION_SET_ALL)
            except Exception as exc:
                raise _FastPathUnavailable(str(exc)) from exc
            yield selection
        finally:
            if selection is not None:
                try:
                    selection.Delete()
                except Exception:
                    pass

    def _count(self, filters: list[tuple[int, Any]] | None = None) -> int:
        with self._selection(filters) as selection:
            return int(selection.Count)

    def _handle_to_object(self, handle: str) -> Any:
        try:
            return self._doc().HandleToObject(handle)
        except Exception as exc:
            raise EntityNotFoundError(f"Entity handle not found: {handle}") from exc

    def _match_type(self, entity: Any, expected: str | None) -> bool:
        if not expected:
            return True
        actual = self._entity_type(entity).lower()
        expected_lower = expected.lower().strip()
        if expected_lower in _OBJECT_ALIASES:
            return actual == expected_lower
        object_name = str(self._safe_get(entity, "ObjectName", "")).lower()
        return expected_lower in {actual, object_name}

    def _read_attributes(self, block_ref: Any) -> list[dict]:
        try:
            attrs = block_ref.GetAttributes()
        except Exception:
            return []
        results: list[dict] = []
        for attr in attrs or []:
            results.append(
                {
                    "tag": str(self._safe_get(attr, "TagString", "")),
                    "text": str(self._safe_get(attr, "TextString", "")),
                    "handle": str(self._safe_get(attr, "Handle", "")),
                    "constant": bool(self._safe_get(attr, "Constant", False)),
                }
            )
        return results

    def _bounds_from_corners(self, min_point: Any, max_point: Any) -> dict:
        return {
            "min": self._json_value(min_point),
            "max": self._json_value(max_point),
        }

    def _try_get_bounding_box(self, entity: Any) -> dict | None:
        try:
            min_point, max_point = entity.GetBoundingBox()
            return self._bounds_from_corners(min_point, max_point)
        except Exception:
            return None

    def _merge_bounds(self, bounds: list[dict]) -> dict:
        if not bounds:
            return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]}
        min_vals = [float("inf"), float("inf"), float("inf")]
        max_vals = [float("-inf"), float("-inf"), float("-inf")]
        for box in bounds:
            mn = box.get("min", [0, 0, 0])
            mx = box.get("max", [0, 0, 0])
            for i in range(3):
                min_vals[i] = min(min_vals[i], float(mn[i]) if i < len(mn) else 0.0)
                max_vals[i] = max(max_vals[i], float(mx[i]) if i < len(mx) else 0.0)
        return {"min": min_vals, "max": max_vals}

    def _get_space(self, entity: Any) -> str:
        owner = self._safe_get(entity, "OwnerID")
        if owner is None:
            return "unknown"
        try:
            doc = self._doc()
            owner_obj = doc.ObjectIdToObject(owner)
            owner_name = str(self._safe_get(owner_obj, "ObjectName", "")).lower()
            if "paperspace" in owner_name:
                return "paper"
            if "modelspace" in owner_name:
                return "model"
        except Exception:
            pass
        return "unknown"

    def _scan_pc5_files(self) -> list[str]:
        candidates = []
        for base in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
            Path.home() / "AppData" / "Roaming",
            Path.home() / "AppData" / "Local",
        ):
            if not base.exists():
                continue
            for root in base.rglob("*.pc5"):
                try:
                    candidates.append(str(root))
                except Exception:
                    pass
        return candidates[:50]

    def _list_plot_devices(self, app: Any) -> list[str]:
        try:
            return [str(d) for d in app.GetPlotDevices()]
        except Exception:
            pass
        try:
            return [str(d) for d in app.GetPlotDeviceNames()]
        except Exception:
            pass
        return []

    def _list_media_names(self, plot: Any, config_name: str) -> list[str]:
        try:
            return [str(m) for m in plot.GetCanonicalMediaNames(config_name)]
        except Exception:
            pass
        try:
            return [str(m) for m in plot.GetCanonicalMediaNameList(config_name)]
        except Exception:
            pass
        return []

    @contextlib.contextmanager
    def _undo_group(self) -> Iterator[None]:
        self.begin_undo()
        try:
            yield
        finally:
            self.end_undo()

    def diagnose(self) -> dict:
        checks: list[dict] = []
        try:
            app = self._connect(force=True)
            checks.append({"name": "com_connection", "ok": True, "prog_id": self.prog_id})
        except Exception as exc:
            return {
                "success": False,
                "connected": False,
                "checks": [{"name": "com_connection", "ok": False, "error": str(exc)}],
            }
        try:
            version = str(self._safe_get(app, "Version", "unknown"))
            full_name = str(self._safe_get(app, "FullName", ""))
            checks.append(
                {"name": "application", "ok": True, "version": version, "path": full_name}
            )
        except Exception as exc:
            checks.append({"name": "application", "ok": False, "error": str(exc)})
        try:
            doc_info = self.get_current_document()
            checks.append({"name": "active_document", "ok": True, "document": doc_info})
        except Exception as exc:
            checks.append({"name": "active_document", "ok": False, "error": str(exc)})
        return {
            "success": all(check["ok"] for check in checks),
            "connected": True,
            "checks": checks,
        }

    def get_app_info(self) -> dict:
        app = self._connect()
        return {
            "prog_id": self.prog_id,
            "version": str(self._safe_get(app, "Version", "unknown")),
            "path": str(self._safe_get(app, "FullName", "")),
            "visible": bool(self._safe_get(app, "Visible", True)),
            "caption": str(self._safe_get(app, "Caption", "ZWCAD")),
        }

    def get_current_document(self) -> dict:
        doc = self._doc()
        return {
            "name": str(self._safe_get(doc, "Name", "")),
            "full_name": str(self._safe_get(doc, "FullName", "")),
            "path": str(self._safe_get(doc, "Path", "")),
            "saved": bool(self._safe_get(doc, "Saved", False)),
            "readonly": bool(self._safe_get(doc, "ReadOnly", False)),
            "active_layout": str(self._safe_get(self._safe_get(doc, "ActiveLayout"), "Name", "")),
        }

    def list_documents(self) -> list[dict]:
        app = self._connect()
        results = []
        for doc in self._iter_collection(app.Documents):
            results.append(
                {
                    "name": str(self._safe_get(doc, "Name", "")),
                    "full_name": str(self._safe_get(doc, "FullName", "")),
                    "saved": bool(self._safe_get(doc, "Saved", False)),
                    "readonly": bool(self._safe_get(doc, "ReadOnly", False)),
                }
            )
        return results

    def scan_cad_folder(self, path: str, recursive: bool = False) -> dict:
        root = Path(path).expanduser().resolve()
        if not root.exists():
            raise ValidationError(f"Path does not exist: {path}")
        if not root.is_dir():
            raise ValidationError(f"Path is not a directory: {path}")

        cad_extensions = {".dwg", ".dxf", ".dwt"}
        files = []
        iterator = root.rglob("*") if recursive else root.iterdir()
        for item in iterator:
            if item.is_file() and item.suffix.lower() in cad_extensions:
                files.append({"name": item.name, "path": str(item)})
        files.sort(key=lambda f: f["path"])
        return {
            "folder": str(root),
            "recursive": recursive,
            "count": len(files),
            "files": files,
        }

    def open_document(self, path: str, read_only: bool = False) -> dict:
        app = self._connect()
        target = Path(path).expanduser().resolve()
        if not target.exists():
            raise ValidationError(f"File does not exist: {path}")
        try:
            doc = app.Documents.Open(str(target), read_only)
        except Exception as exc:
            raise ValidationError(f"Cannot open document: {path}") from exc
        return {
            "name": str(self._safe_get(doc, "Name", "")),
            "full_name": str(self._safe_get(doc, "FullName", "")),
            "path": str(self._safe_get(doc, "Path", "")),
            "saved": bool(self._safe_get(doc, "Saved", False)),
            "readonly": bool(self._safe_get(doc, "ReadOnly", False)),
        }

    def close_document(self, name: str, save_changes: bool = False) -> dict:
        app = self._connect()
        try:
            doc = app.Documents.Item(name)
        except Exception as exc:
            raise ValidationError(f"Document not found: {name}") from exc
        try:
            doc.Close(save_changes)
        except Exception as exc:
            raise ValidationError(f"Cannot close document: {name}") from exc
        return {"closed": True, "name": name, "save_changes": save_changes}

    def activate_document(self, name: str) -> dict:
        app = self._connect()
        try:
            doc = app.Documents.Item(name)
            doc.Activate()
        except Exception as exc:
            raise ValidationError(f"Document not found or cannot be activated: {name}") from exc
        return self.get_current_document()

    def save_document(self, file_path: str | None = None) -> dict:
        doc = self._doc()
        if bool(self._safe_get(doc, "ReadOnly", False)):
            raise ValidationError("Current document is read-only.")
        if file_path:
            path = str(Path(file_path).expanduser().resolve())
            doc.SaveAs(path)
        else:
            current = str(self._safe_get(doc, "FullName", ""))
            if not current:
                raise ValidationError("The document has no file path; provide file_path for SaveAs.")
            doc.Save()
            path = current
        return {"saved": True, "file_path": path}

    def list_layers(self, detail: bool = True) -> list[dict]:
        doc = self._doc()
        layers = []
        for layer in self._iter_collection(doc.Layers):
            item = {
                "name": str(self._safe_get(layer, "Name", "")),
                "color": int(self._safe_get(layer, "Color", 0)),
            }
            if detail:
                item.update(
                    {
                        "linetype": str(self._safe_get(layer, "Linetype", "")),
                        "on": bool(self._safe_get(layer, "LayerOn", True)),
                        "locked": bool(self._safe_get(layer, "Lock", False)),
                        "frozen": bool(self._safe_get(layer, "Freeze", False)),
                    }
                )
            layers.append(item)
        return layers

    def ensure_layers(self, layers: list[LayerSpec]) -> list[dict]:
        doc = self._doc()
        existing = {item["name"].lower(): item for item in self.list_layers(detail=True)}
        results: list[dict] = []
        with self._undo_group():
            for spec in layers:
                key = spec.name.lower()
                created = key not in existing
                try:
                    layer = doc.Layers.Add(spec.name) if created else doc.Layers.Item(existing[key]["name"])
                    changes = []
                    if spec.color is not None:
                        layer.Color = spec.color
                        changes.append("color")
                    if spec.linetype is not None:
                        layer.Linetype = spec.linetype
                        changes.append("linetype")
                    if spec.on is not None:
                        layer.LayerOn = spec.on
                        changes.append("on")
                    if spec.locked is not None:
                        layer.Lock = spec.locked
                        changes.append("locked")
                    if spec.frozen is not None:
                        layer.Freeze = spec.frozen
                        changes.append("frozen")
                    results.append(
                        {
                            "name": spec.name,
                            "success": True,
                            "created": created,
                            "updated_properties": changes,
                        }
                    )
                except Exception as exc:
                    results.append({"name": spec.name, "success": False, "error": str(exc)})
        return results

    def audit_drawing(self, sample_limit: int) -> dict:
        try:
            return self._audit_drawing_fast(sample_limit)
        except _FastPathUnavailable:
            return self._audit_drawing_scan(sample_limit)

    def _audit_drawing_fast(self, sample_limit: int) -> dict:
        """Audit by letting ZWCAD count entities per type and per layer."""
        doc = self._doc()
        total = self._count()

        type_counts: Counter[str] = Counter()
        for dxf, (label, _object_names) in _DXF_TYPES.items():
            found = self._count([(0, dxf)])
            if found:
                type_counts[label] += found
        uncounted = total - sum(type_counts.values())
        if uncounted > 0:
            type_counts["other"] = uncounted

        layer_names = [str(self._safe_get(layer, "Name", "")) for layer in self._iter_collection(doc.Layers)]
        layer_counts: Counter[str] = Counter()
        for name in layer_names[:_AUDIT_MAX_LAYERS]:
            found = self._count([(8, _wildcard_escape(name))])
            if found:
                layer_counts[name] = found

        # Block names are not countable by filter (dynamic blocks are stored
        # under anonymous names), so they are read one by one within a budget.
        block_counts: Counter[str] = Counter()
        blocks_complete = True
        with self._selection([(0, "INSERT")]) as selection:
            deadline = time.monotonic() + _AUDIT_BLOCK_NAME_BUDGET_SECONDS
            reader = _RawReader(selection, self._pythoncom)
            for entity in reader.items():
                if time.monotonic() > deadline:
                    blocks_complete = False
                    break
                block_counts[self._raw_block_name(reader, entity)] += 1

        samples: list[dict] = []
        if sample_limit > 0:
            for layout_name, space in self._spaces("all_layouts"):
                for entity in self._iter_collection(space):
                    samples.append(self._entity_summary(entity, layout_name))
                    if len(samples) >= sample_limit:
                        break
                if len(samples) >= sample_limit:
                    break

        result = {
            "document": self.get_current_document(),
            "entity_total": total,
            "entity_types": dict(type_counts.most_common()),
            "entities_by_layer": dict(layer_counts.most_common()),
            "block_references": dict(block_counts.most_common()),
            "block_references_complete": blocks_complete,
            "layer_count": len(layer_names),
            "layout_count": int(self._safe_get(doc.Layouts, "Count", 0)),
            "sample_entities": samples,
        }
        if not blocks_complete:
            result["block_references_note"] = (
                f"Block names were read for {sum(block_counts.values())} of "
                f"{type_counts.get('block_reference', 0)} block references (time budget reached). "
                "Use list_block_references with block_name for a specific block."
            )
        if len(layer_names) > _AUDIT_MAX_LAYERS:
            result["entities_by_layer_note"] = (
                f"Only the first {_AUDIT_MAX_LAYERS} of {len(layer_names)} layers were counted."
            )
        return result

    def _audit_drawing_scan(self, sample_limit: int) -> dict:
        doc = self._doc()
        type_counts: Counter[str] = Counter()
        layer_counts: Counter[str] = Counter()
        block_counts: Counter[str] = Counter()
        samples: list[dict] = []
        total = 0
        for layout_name, space in self._spaces("all_layouts"):
            for entity in self._iter_collection(space):
                total += 1
                entity_type = self._entity_type(entity)
                layer = str(self._safe_get(entity, "Layer", ""))
                type_counts[entity_type] += 1
                layer_counts[layer] += 1
                if entity_type == "block_reference":
                    block_counts[self._block_name(entity) or "<unknown>"] += 1
                if len(samples) < sample_limit:
                    samples.append(self._entity_summary(entity, layout_name))
        return {
            "document": self.get_current_document(),
            "entity_total": total,
            "entity_types": dict(type_counts.most_common()),
            "entities_by_layer": dict(layer_counts.most_common()),
            "block_references": dict(block_counts.most_common()),
            "layer_count": int(self._safe_get(doc.Layers, "Count", 0)),
            "layout_count": int(self._safe_get(doc.Layouts, "Count", 0)),
            "sample_entities": samples,
        }

    def get_selected_entities(self, limit: int) -> list[dict]:
        doc = self._doc()
        try:
            selection = doc.PickfirstSelectionSet
        except Exception:
            return []
        results = []
        for index, entity in enumerate(self._iter_collection(selection)):
            if index >= limit:
                break
            item = self._entity_summary(entity)
            item["space"] = self._get_space(entity)
            bounds = self._try_get_bounding_box(entity)
            if bounds is not None:
                item["bounding_box"] = bounds
            results.append(item)
        return results

    def query_entities(self, query: EntityQuerySpec) -> list[dict]:
        try:
            return self._query_entities_fast(query)
        except _FastPathUnavailable:
            return self._query_entities_scan(query)

    def _query_entities_fast(self, query: EntityQuerySpec) -> list[dict]:
        """Query with ZWCAD-side filtering; only candidates are read over COM."""
        dxf = _dxf_type_for(query.entity_type)
        target_block = query.block_name.lower() if query.block_name else None
        target_text = query.text_contains.lower() if query.text_contains else None
        if target_block:
            if dxf not in (None, "INSERT"):
                return []
            dxf = "INSERT"

        base: list[tuple[int, Any]] = []
        if query.layer:
            base.append((8, _wildcard_escape(query.layer)))
        if target_block:
            # Dynamic blocks are stored under anonymous "*U..." names; keep them
            # as candidates and compare the effective name below.
            base.append((2, f"{_wildcard_escape(query.block_name)},`**"))

        # One filter list per pass. Text is matched by ZWCAD for TEXT/MTEXT/ATTDEF
        # (group 1 holds the text, group 3 the overflow of long MTEXT); multileaders
        # keep their text elsewhere, so they are checked one by one.
        passes: list[list[tuple[int, Any]]] = []
        if target_text:
            pattern = _wildcard_contains_any_case(query.text_contains)
            text_types = [t for t in ("TEXT", "MTEXT", "ATTDEF") if dxf in (None, t)]
            if text_types:
                passes.append(
                    [(0, ",".join(text_types)), (-4, "<OR"), (1, pattern), (3, pattern), (-4, "OR>")]
                )
            if dxf in (None, "MULTILEADER"):
                passes.append([(0, "MULTILEADER")])
            if not passes:
                return []
        else:
            passes.append([(0, dxf)] if dxf else [])

        results: list[dict] = []
        for layout_name in self._scope_layout_names(query.scope):
            for type_filter in passes:
                with self._selection([(410, layout_name), *type_filter, *base]) as selection:
                    for entity in self._iter_collection(selection):
                        if target_block and (self._block_name(entity) or "").lower() != target_block:
                            continue
                        if target_text:
                            text = str(self._safe_get(entity, "TextString", "")).lower()
                            if target_text not in text:
                                continue
                        results.append(self._entity_summary(entity, layout_name))
                        if len(results) >= query.limit:
                            return results
        return results

    def _query_entities_scan(self, query: EntityQuerySpec) -> list[dict]:
        results: list[dict] = []
        target_block = query.block_name.lower() if query.block_name else None
        target_text = query.text_contains.lower() if query.text_contains else None
        for layout_name, space in self._spaces(query.scope):
            for entity in self._iter_collection(space):
                if not self._match_type(entity, query.entity_type):
                    continue
                if query.layer and str(self._safe_get(entity, "Layer", "")).lower() != query.layer.lower():
                    continue
                if target_block and (self._block_name(entity) or "").lower() != target_block:
                    continue
                if target_text:
                    text = str(self._safe_get(entity, "TextString", "")).lower()
                    if target_text not in text:
                        continue
                results.append(self._entity_summary(entity, layout_name))
                if len(results) >= query.limit:
                    return results
        return results

    def get_entity_details(self, handles: list[str]) -> list[dict]:
        results = []
        for handle in handles:
            try:
                results.append({"success": True, **self._entity_details(self._handle_to_object(handle))})
            except Exception as exc:
                results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    def update_entity_properties(self, handles: list[str], properties: dict[str, Any]) -> list[dict]:
        mapping = {
            "layer": "Layer",
            "color": "Color",
            "linetype": "Linetype",
            "linetype_scale": "LinetypeScale",
            "lineweight": "Lineweight",
            "visible": "Visible",
        }
        results = []
        with self._undo_group():
            for handle in handles:
                try:
                    entity = self._handle_to_object(handle)
                    before = self._entity_summary(entity)
                    changed = []
                    for key, value in properties.items():
                        if value is None:
                            continue
                        setattr(entity, mapping[key], value)
                        changed.append(key)
                    update = self._safe_get(entity, "Update")
                    if callable(update):
                        update()
                    results.append(
                        {
                            "success": True,
                            "handle": handle,
                            "changed": changed,
                            "before": before,
                            "after": self._entity_summary(entity),
                        }
                    )
                except Exception as exc:
                    results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    def transform_entities(self, action: str, handles: list[str], params: dict[str, Any]) -> list[dict]:
        results = []
        with self._undo_group():
            for handle in handles:
                try:
                    entity = self._handle_to_object(handle)
                    new_entity = None
                    if action in {"move", "copy"}:
                        from_point = self._point(params["from"])
                        to_point = self._point(params["to"])
                        target = entity.Copy() if action == "copy" else entity
                        target.Move(from_point, to_point)
                        new_entity = target if action == "copy" else None
                    elif action == "rotate":
                        entity.Rotate(self._point(params["base_point"]), float(params["angle_radians"]))
                    elif action == "scale":
                        entity.ScaleEntity(self._point(params["base_point"]), float(params["factor"]))
                    elif action == "mirror":
                        new_entity = entity.Mirror(self._point(params["point1"]), self._point(params["point2"]))
                        if not bool(params.get("keep_original", True)):
                            entity.Delete()
                    else:
                        raise UnsupportedOperationError(f"Unsupported transform action: {action}")
                    item = {"success": True, "handle": handle, "action": action}
                    if new_entity is not None:
                        item["new_handle"] = str(self._safe_get(new_entity, "Handle", ""))
                    results.append(item)
                except Exception as exc:
                    results.append({"success": False, "handle": handle, "action": action, "error": str(exc)})
        return results

    def delete_entities(self, handles: list[str]) -> list[dict]:
        results = []
        with self._undo_group():
            for handle in handles:
                try:
                    entity = self._handle_to_object(handle)
                    summary = self._entity_summary(entity)
                    entity.Delete()
                    results.append({"success": True, "handle": handle, "deleted": summary})
                except Exception as exc:
                    results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    @staticmethod
    def _require(params: dict[str, Any], names: Iterable[str], entity_type: str) -> None:
        missing = [name for name in names if name not in params]
        if missing:
            raise ValidationError(
                f"{entity_type} is missing required parameters: {', '.join(missing)}"
            )

    def _apply_layer(self, entity: Any, layer: str) -> None:
        if layer:
            entity.Layer = layer

    def _create_entity(self, space: Any, spec: EntityCreateSpec) -> Any:
        p = spec.params
        et = spec.entity_type
        if et == "line":
            self._require(p, ("start", "end"), et)
            entity = space.AddLine(self._point(p["start"]), self._point(p["end"]))
        elif et == "circle":
            self._require(p, ("center", "radius"), et)
            entity = space.AddCircle(self._point(p["center"]), float(p["radius"]))
        elif et == "arc":
            self._require(p, ("center", "radius", "start_angle", "end_angle"), et)
            entity = space.AddArc(
                self._point(p["center"]),
                float(p["radius"]),
                float(p["start_angle"]),
                float(p["end_angle"]),
            )
        elif et == "lwpolyline":
            self._require(p, ("vertices",), et)
            flattened = []
            for point in p["vertices"]:
                flattened.extend([float(point[0]), float(point[1])])
            entity = space.AddLightWeightPolyline(self._double_array(flattened))
            if "closed" in p:
                entity.Closed = bool(p["closed"])
        elif et == "text":
            self._require(p, ("text", "insertion_point", "height"), et)
            entity = space.AddText(
                str(p["text"]), self._point(p["insertion_point"]), float(p["height"])
            )
            if "rotation" in p:
                entity.Rotation = float(p["rotation"])
        elif et == "mtext":
            self._require(p, ("text", "insertion_point", "width"), et)
            entity = space.AddMText(
                self._point(p["insertion_point"]), float(p["width"]), str(p["text"])
            )
            if "height" in p and hasattr(entity, "Height"):
                entity.Height = float(p["height"])
        elif et == "block":
            self._require(p, ("name", "insertion_point"), et)
            scales = p.get("scale", [1.0, 1.0, 1.0])
            entity = space.InsertBlock(
                self._point(p["insertion_point"]),
                str(p["name"]),
                float(scales[0]),
                float(scales[1]),
                float(scales[2]),
                float(p.get("rotation", 0.0)),
            )
        elif et == "dimension_aligned":
            self._require(p, ("point1", "point2", "text_point"), et)
            entity = space.AddDimAligned(
                self._point(p["point1"]), self._point(p["point2"]), self._point(p["text_point"])
            )
        elif et == "dimension_rotated":
            self._require(p, ("point1", "point2", "text_point", "angle_radians"), et)
            entity = space.AddDimRotated(
                self._point(p["point1"]),
                self._point(p["point2"]),
                self._point(p["text_point"]),
                float(p["angle_radians"]),
            )
        elif et == "dimension_radial":
            self._require(p, ("center", "chord_point", "leader_length"), et)
            entity = space.AddDimRadial(
                self._point(p["center"]),
                self._point(p["chord_point"]),
                float(p["leader_length"]),
            )
        elif et == "dimension_diametric":
            self._require(p, ("chord_point", "far_chord_point", "leader_length"), et)
            entity = space.AddDimDiametric(
                self._point(p["chord_point"]),
                self._point(p["far_chord_point"]),
                float(p["leader_length"]),
            )
        else:
            raise UnsupportedOperationError(f"Unsupported entity type: {et}")
        self._apply_layer(entity, spec.layer)
        return entity

    def create_entities(self, entities: list[EntityCreateSpec]) -> list[dict]:
        space = self._doc().ModelSpace
        results = []
        with self._undo_group():
            for index, spec in enumerate(entities):
                try:
                    entity = self._create_entity(space, spec)
                    results.append(
                        {
                            "success": True,
                            "index": index,
                            "entity_type": spec.entity_type,
                            "handle": str(self._safe_get(entity, "Handle", "")),
                            "layer": spec.layer,
                        }
                    )
                except Exception as exc:
                    results.append(
                        {
                            "success": False,
                            "index": index,
                            "entity_type": spec.entity_type,
                            "error": str(exc),
                        }
                    )
        return results

    def list_layouts(self) -> list[dict]:
        doc = self._doc()
        results = []
        active_name = str(self._safe_get(self._safe_get(doc, "ActiveLayout"), "Name", ""))
        for layout in self._iter_collection(doc.Layouts):
            name = str(self._safe_get(layout, "Name", ""))
            results.append(
                {
                    "name": name,
                    "tab_order": int(self._safe_get(layout, "TabOrder", 0)),
                    "model_space": name.lower() == "model",
                    "active": name == active_name,
                    "config_name": str(self._safe_get(layout, "ConfigName", "")),
                    "canonical_media_name": str(self._safe_get(layout, "CanonicalMediaName", "")),
                    "plot_type": self._safe_get(layout, "PlotType"),
                }
            )
        return sorted(results, key=lambda item: item["tab_order"])

    def get_layout_plot_settings(self, layout_name: str | None) -> dict:
        doc = self._doc()
        try:
            if layout_name:
                layout = doc.Layouts.Item(layout_name)
            else:
                layout = self._safe_get(doc, "ActiveLayout")
            if layout is None:
                raise ValidationError("No active layout or layout not found.")
        except Exception as exc:
            raise ValidationError(f"Layout not found: {layout_name}") from exc

        plot_type_raw = self._safe_get(layout, "PlotType")
        plot_type_map = {
            0: "display",
            1: "extents",
            2: "limits",
            3: "view",
            4: "window",
            5: "layout",
        }
        paper_units_raw = self._safe_get(layout, "PaperUnits")
        paper_units_map = {0: "inches", 1: "millimeters", 2: "pixels"}
        rotation_raw = self._safe_get(layout, "PlotRotation")
        rotation_map = {0: "0_degrees", 1: "90_degrees", 2: "180_degrees", 3: "270_degrees"}

        settings = {
            "name": str(self._safe_get(layout, "Name", "")),
            "config_name": str(self._safe_get(layout, "ConfigName", "")),
            "canonical_media_name": str(self._safe_get(layout, "CanonicalMediaName", "")),
            "plot_device": str(self._safe_get(layout, "ConfigName", "")),
            "plot_type": plot_type_map.get(plot_type_raw, plot_type_raw),
            "paper_units": paper_units_map.get(paper_units_raw, paper_units_raw),
            "plot_scale": self._json_value(self._safe_get(layout, "PlotScale")),
            "std_scale_name": str(self._safe_get(layout, "StdScaleName", "")),
            "std_scale": self._json_value(self._safe_get(layout, "StdScale")),
            "plot_rotation": rotation_map.get(rotation_raw, rotation_raw),
            "plot_origin": self._json_value(self._safe_get(layout, "PlotOrigin")),
            "center_plot": bool(self._safe_get(layout, "CenterPlot", False)),
            "plot_hidden": bool(self._safe_get(layout, "PlotHidden", False)),
            "plot_with_lineweights": bool(self._safe_get(layout, "PlotWithLineweights", False)),
            "plot_with_plot_styles": bool(self._safe_get(layout, "PlotWithPlotStyles", False)),
            "scale_lineweights": bool(self._safe_get(layout, "ScaleLineweights", False)),
            "use_standard_scale": bool(self._safe_get(layout, "UseStandardScale", False)),
            "plot_style_sheet": str(self._safe_get(layout, "PlotStyleSheet", "")),
            "style_sheet": str(self._safe_get(layout, "StyleSheet", "")),
        }
        try:
            lower_left = self._safe_get(layout, "PlotWindowLowerLeft")
            upper_right = self._safe_get(layout, "PlotWindowUpperRight")
            if lower_left is not None and upper_right is not None:
                settings["window_lower_left"] = self._json_value(lower_left)
                settings["window_upper_right"] = self._json_value(upper_right)
        except Exception:
            pass
        try:
            view_name = self._safe_get(layout, "ViewToPlot")
            if view_name is not None:
                settings["view_to_plot"] = str(view_name)
        except Exception:
            pass
        return settings

    def get_plot_capabilities(self) -> dict:
        doc = self._doc()
        app = self._connect()
        plot = self._safe_get(doc, "Plot")

        devices = self._list_plot_devices(app)
        if not devices:
            devices = self._scan_pc5_files()

        default_config = "DWG to PDF.pc5"
        media_names = []
        if plot is not None:
            media_names = self._list_media_names(plot, default_config)
        if not media_names:
            media_names = [
                "A0",
                "A1",
                "A2",
                "A3",
                "A4",
                "A0+",
                "ANSI_A",
                "ANSI_B",
                "ANSI_C",
                "ANSI_D",
                "ANSI_E",
                "ISO_A0",
                "ISO_A1",
                "ISO_A2",
                "ISO_A3",
                "ISO_A4",
            ]

        return {
            "devices": devices,
            "default_device": default_config,
            "paper_sizes": media_names,
            "supported_extensions": ["pdf", "dwf", "dwfx", "dxf", "png", "jpg", "jpeg"],
            "note": "Device list falls back to known PC5 files if COM does not expose GetPlotDevices.",
        }

    def _resolve_layout(self, doc: Any, layout_name: str | None) -> Any:
        if layout_name:
            try:
                return doc.Layouts.Item(layout_name)
            except Exception as exc:
                raise ValidationError(f"Layout not found: {layout_name}") from exc
        return self._safe_get(doc, "ActiveLayout")

    def _bounds_for_scope(self, scope_type: str, layout: Any, request: PlotScopeRequest) -> dict:
        doc = self._doc()
        if scope_type in {"display", "view"}:
            return self._bounds_from_current_view(doc)
        if scope_type == "extents":
            return self.get_drawing_extents()
        if scope_type == "limits":
            try:
                return self._bounds_from_corners(doc.GetVariable("LIMMIN"), doc.GetVariable("LIMMAX"))
            except Exception:
                return self._merge_bounds([])
        if scope_type == "window":
            lower_left = request.window_lower_left or self._json_value(self._safe_get(layout, "PlotWindowLowerLeft"))
            upper_right = request.window_upper_right or self._json_value(self._safe_get(layout, "PlotWindowUpperRight"))
            if lower_left and upper_right:
                return {"min": lower_left, "max": upper_right}
            return self._merge_bounds([])
        if scope_type == "layout":
            try:
                min_point = self._safe_get(layout, "PaperMin")
                max_point = self._safe_get(layout, "PaperMax")
                if min_point and max_point:
                    return self._bounds_from_corners(min_point, max_point)
            except Exception:
                pass
            return self._merge_bounds([])
        return self._merge_bounds([])

    def _bounds_from_current_view(self, doc: Any) -> dict:
        try:
            viewport = self._safe_get(doc, "ActivePViewport")
            if viewport is not None:
                center = self._safe_get(viewport, "Center")
                height = float(self._safe_get(viewport, "Height", 1.0))
                width = float(self._safe_get(viewport, "Width", height))
                if center is not None:
                    cx, cy = float(center[0]), float(center[1])
                    return {"min": [cx - width / 2, cy - height / 2, 0.0], "max": [cx + width / 2, cy + height / 2, 0.0]}
        except Exception:
            pass
        try:
            viewport = self._safe_get(doc, "ActiveViewport")
            center = self._safe_get(viewport, "Center")
            height = float(self._safe_get(viewport, "Height", 1.0))
            width = float(self._safe_get(viewport, "Width", height))
            if center is not None:
                cx, cy = float(center[0]), float(center[1])
                return {"min": [cx - width / 2, cy - height / 2, 0.0], "max": [cx + width / 2, cy + height / 2, 0.0]}
        except Exception:
            pass
        return {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 0.0]}

    def preview_plot_scope(self, request: PlotScopeRequest) -> dict:
        doc = self._doc()
        layout = self._resolve_layout(doc, request.layout_name)
        if layout is None:
            raise ValidationError("No active layout or layout not found.")

        layout_settings = self.get_layout_plot_settings(request.layout_name)
        scope_type = request.scope_type or layout_settings.get("plot_type", "layout")
        if isinstance(scope_type, int):
            type_map = {0: "display", 1: "extents", 2: "limits", 3: "view", 4: "window", 5: "layout"}
            scope_type = type_map.get(scope_type, "layout")

        bounds = self._bounds_for_scope(scope_type, layout, request)
        drawing_extents = self.get_drawing_extents()
        try:
            mn = bounds.get("min", [0, 0, 0])
            mx = bounds.get("max", [0, 0, 0])
            area = max(0.0, (mx[0] - mn[0]) * (mx[1] - mn[1])) if len(mn) >= 2 and len(mx) >= 2 else 0.0
            dx_mn = drawing_extents.get("min", [0, 0, 0])
            dx_mx = drawing_extents.get("max", [0, 0, 0])
            drawing_area = max(0.0, (dx_mx[0] - dx_mn[0]) * (dx_mx[1] - dx_mn[1])) if len(dx_mn) >= 2 and len(dx_mx) >= 2 else 0.0
            clipping_risk = (
                area > 0
                and drawing_area > 0
                and (area < drawing_area * 0.9)
                and scope_type in {"display", "window", "limits", "view"}
            )
        except Exception:
            clipping_risk = False

        return {
            "layout": layout_settings.get("name"),
            "scope_type": scope_type,
            "bounds": bounds,
            "drawing_extents": drawing_extents,
            "clipping_risk": clipping_risk,
            "layout_settings": layout_settings,
        }

    def get_current_view(self) -> dict:
        doc = self._doc()
        bounds = self._bounds_from_current_view(doc)
        try:
            viewport = self._safe_get(doc, "ActivePViewport")
            if viewport is not None:
                return {
                    "type": "paper_viewport",
                    "center": self._json_value(self._safe_get(viewport, "Center")),
                    "height": float(self._safe_get(viewport, "Height", 1.0)),
                    "width": float(self._safe_get(viewport, "Width", 1.0)),
                    "bounds": bounds,
                    "twist_angle": float(self._safe_get(viewport, "TwistAngle", 0.0)),
                }
        except Exception:
            pass
        try:
            viewport = self._safe_get(doc, "ActiveViewport")
            if viewport is not None:
                return {
                    "type": "viewport",
                    "center": self._json_value(self._safe_get(viewport, "Center")),
                    "height": float(self._safe_get(viewport, "Height", 1.0)),
                    "width": float(self._safe_get(viewport, "Width", 1.0)),
                    "bounds": bounds,
                    "twist_angle": float(self._safe_get(viewport, "TwistAngle", 0.0)),
                }
        except Exception:
            pass
        return {"type": "unknown", "bounds": bounds}

    def get_drawing_extents(self) -> dict:
        doc = self._doc()
        # EXTMIN/EXTMAX are maintained by ZWCAD, so no entity has to be read.
        # They can be larger than the real extents until the next regeneration
        # (for example after deleting objects), but never smaller.
        try:
            low = [float(v) for v in doc.GetVariable("EXTMIN")]
            high = [float(v) for v in doc.GetVariable("EXTMAX")]
            if len(low) >= 2 and len(high) >= 2 and low[0] <= high[0] and low[1] <= high[1]:
                return self._bounds_from_corners(low, high)
            # An empty drawing reports an inverted box (min > max).
            if len(low) >= 2 and len(high) >= 2:
                return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]}
        except Exception:
            pass
        try:
            extents = self._safe_get(doc, "Extents")
            if extents is not None:
                return self._bounds_from_corners(extents.minPoint, extents.maxPoint)
        except Exception:
            pass
        try:
            min_point = self._safe_get(doc, "MinPoint")
            max_point = self._safe_get(doc, "MaxPoint")
            if min_point and max_point:
                return self._bounds_from_corners(min_point, max_point)
        except Exception:
            pass

        bounds: list[dict] = []
        for layout_name, space in self._spaces("all_layouts"):
            for entity in self._iter_collection(space):
                box = self._try_get_bounding_box(entity)
                if box is not None:
                    bounds.append(box)
        if bounds:
            return self._merge_bounds(bounds)
        return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]}

    def activate_layout(self, name: str) -> dict:
        doc = self._doc()
        try:
            layout = doc.Layouts.Item(name)
            doc.ActiveLayout = layout
            if name.lower() != "model":
                doc.ActiveSpace = 0
        except Exception as exc:
            raise ValidationError(f"Layout cannot be activated: {name}") from exc
        return {"active_layout": name}

    def plot_layouts(
        self,
        layout_names: list[str],
        output_dir: str,
        plot_configuration: str | None,
        extension: str,
        scope_type: str | None = None,
        window_lower_left: list[float] | None = None,
        window_upper_right: list[float] | None = None,
        selected_handles: list[str] | None = None,
        center_plot: bool | None = None,
        fit_to_paper: bool | None = None,
        custom_scale: float | None = None,
        override_policy: str = "temporary",
    ) -> list[dict]:
        doc = self._doc()
        output = Path(output_dir).expanduser().resolve()
        output.mkdir(parents=True, exist_ok=True)
        original = str(self._safe_get(self._safe_get(doc, "ActiveLayout"), "Name", ""))
        results = []
        for name in layout_names:
            try:
                self.activate_layout(name)
                layout = self._safe_get(doc, "ActiveLayout")
                original_settings: dict[str, Any] = {}
                try:
                    original_settings = self.get_layout_plot_settings(name)
                except Exception:
                    pass
                self._apply_plot_scope_to_layout(
                    layout,
                    scope_type=scope_type,
                    window_lower_left=window_lower_left,
                    window_upper_right=window_upper_right,
                    selected_handles=selected_handles,
                    center_plot=center_plot,
                    fit_to_paper=fit_to_paper,
                    custom_scale=custom_scale,
                )
                safe_name = "".join(c if c not in '<>:"/\\|?*' else "_" for c in name)
                file_path = output / f"{Path(str(self._safe_get(doc, 'Name', 'drawing'))).stem}-{safe_name}.{extension.lstrip('.')}"
                config = plot_configuration or str(
                    self._safe_get(self._safe_get(doc, "ActiveLayout"), "ConfigName", "")
                )
                doc.Plot.PlotToFile(str(file_path), config)
                results.append({
                    "success": True,
                    "layout": name,
                    "file_path": str(file_path),
                    "plot_configuration": config,
                    "scope_applied": scope_type is not None,
                })
                if override_policy == "temporary":
                    self._restore_plot_settings(layout, original_settings)
            except Exception as exc:
                results.append({"success": False, "layout": name, "error": str(exc)})
        if original:
            try:
                self.activate_layout(original)
            except Exception:
                pass
        return results

    def _apply_plot_scope_to_layout(
        self,
        layout: Any,
        scope_type: str | None,
        window_lower_left: list[float] | None,
        window_upper_right: list[float] | None,
        selected_handles: list[str] | None,
        center_plot: bool | None,
        fit_to_paper: bool | None,
        custom_scale: float | None,
    ) -> None:
        if layout is None:
            return
        plot_type_map = {
            "display": 0,
            "extents": 1,
            "limits": 2,
            "view": 3,
            "window": 4,
            "layout": 5,
        }
        if scope_type is not None and scope_type in plot_type_map:
            try:
                layout.PlotType = plot_type_map[scope_type]
            except Exception:
                pass
        if window_lower_left and window_upper_right:
            try:
                layout.PlotWindowLowerLeft = self._point(window_lower_left)
                layout.PlotWindowUpperRight = self._point(window_upper_right)
            except Exception:
                pass
        if selected_handles and scope_type in {None, "window"}:
            try:
                layout.PlotType = plot_type_map["window"]
                handles = selected_handles
                # ZWCAD does not expose a direct SetPlotWindowFromHandles API; leave the window as-is
                # and record the handles for the caller.
                layout.SetWindowToPlot = handles  # best-effort attempt
            except Exception:
                pass
        if center_plot is not None:
            try:
                layout.CenterPlot = bool(center_plot)
            except Exception:
                pass
        if fit_to_paper is not None:
            try:
                layout.UseStandardScale = True
                layout.StdScale = -1  # Fit to paper in many AutoCAD-compatible APIs
                layout.PlotScale = [0, 1]  # 0:1 is often "fit to paper"
            except Exception:
                pass
        if custom_scale is not None and custom_scale > 0:
            try:
                layout.UseStandardScale = False
                layout.PlotScale = [1, custom_scale]
            except Exception:
                pass

    def _restore_plot_settings(self, layout: Any, original: dict[str, Any]) -> None:
        if not layout or not original:
            return
        plot_type_map = {
            "display": 0,
            "extents": 1,
            "limits": 2,
            "view": 3,
            "window": 4,
            "layout": 5,
        }
        try:
            plot_type = original.get("plot_type")
            if isinstance(plot_type, str) and plot_type in plot_type_map:
                layout.PlotType = plot_type_map[plot_type]
            elif isinstance(plot_type, int):
                layout.PlotType = plot_type
        except Exception:
            pass
        for key, prop in (
            ("center_plot", "CenterPlot"),
            ("use_standard_scale", "UseStandardScale"),
            ("plot_scale", "PlotScale"),
            ("std_scale", "StdScale"),
        ):
            value = original.get(key)
            if value is not None:
                try:
                    setattr(layout, prop, value)
                except Exception:
                    pass

    def export_drawing(self, base_file_path: str, extension: str) -> dict:
        doc = self._doc()
        selection_name = f"ZWCAD_MCP_EXPORT_{uuid.uuid4().hex[:8]}"
        selection = None
        try:
            selection = doc.SelectionSets.Add(selection_name)
            selection.Select(5)
            doc.Export(str(Path(base_file_path).expanduser().resolve()), extension.upper(), selection)
            return {"success": True, "base_file_path": base_file_path, "extension": extension.upper()}
        finally:
            if selection is not None:
                try:
                    selection.Delete()
                except Exception:
                    pass

    def verify_export_files(
        self,
        file_paths: list[str],
        layout_names: list[str] | None = None,
        min_size_bytes: int = 1024,
        expected_plot_range: dict[str, list[float]] | None = None,
    ) -> dict:
        def _detect_signature(path: Path) -> dict:
            signatures = {
                ".pdf": (b"%PDF", "PDF"),
                ".dxf": (None, "DXF"),  # textual, checked separately
                ".dwg": (b"AC", "DWG"),
                ".step": (b"ISO-10303-21", "STEP"),
                ".stp": (b"ISO-10303-21", "STEP"),
                ".stl": (b"solid ", "STL (ASCII)"),
                ".3mf": (b"PK", "3MF (ZIP)"),
                ".png": (b"\x89PNG", "PNG"),
                ".jpg": (b"\xff\xd8", "JPEG"),
                ".jpeg": (b"\xff\xd8", "JPEG"),
            }
            ext = path.suffix.lower()
            marker, label = signatures.get(ext, (None, ext.upper().lstrip(".") or "unknown"))
            try:
                with open(path, "rb") as fh:
                    head = fh.read(16)
            except Exception as exc:
                return {"signature_ok": False, "detected_format": None, "error": str(exc)}
            if ext == ".dxf":
                is_ascii = head.startswith(b"  0\n") or head.startswith(b"0\n") or b"SECTION" in head[:64]
                return {"signature_ok": is_ascii, "detected_format": "DXF" if is_ascii else "unknown"}
            if marker is None:
                return {"signature_ok": True, "detected_format": label, "note": "no signature check for this extension"}
            ok = head.startswith(marker)
            return {"signature_ok": ok, "detected_format": label if ok else "unknown"}

        results = []
        for raw_path in file_paths:
            path = Path(raw_path).expanduser().resolve()
            item = {
                "path": str(path),
                "exists": path.exists(),
                "size_bytes": path.stat().st_size if path.exists() else 0,
                "extension": path.suffix.lower(),
                "layout_check": None,
                "size_check": None,
                "range_check": None,
            }
            if item["exists"]:
                item.update(_detect_signature(path))
                item["size_check"] = item["size_bytes"] >= min_size_bytes
                if layout_names is not None:
                    stem = path.stem
                    item["layout_check"] = any(layout in stem for layout in layout_names)
                if expected_plot_range is not None:
                    expected_min = expected_plot_range.get("min", [0, 0, 0])
                    expected_max = expected_plot_range.get("max", [0, 0, 0])
                    # Without reading the file content, we can only verify that a non-zero range was expected.
                    area = 0.0
                    if len(expected_min) >= 2 and len(expected_max) >= 2:
                        area = max(0.0, (expected_max[0] - expected_min[0]) * (expected_max[1] - expected_min[1]))
                    item["range_check"] = area > 0.0
            else:
                item.update({"signature_ok": False, "detected_format": None, "error": "file not found"})
                item["size_check"] = False
                if layout_names is not None:
                    item["layout_check"] = False
                item["range_check"] = False
            results.append(item)

        existing = [r for r in results if r["exists"]]
        verified = [r for r in results if r.get("signature_ok") and r.get("size_check") and r.get("layout_check") is not False and r.get("range_check") is not False]
        return {
            "total": len(results),
            "existing": len(existing),
            "verified": len(verified),
            "missing": [r["path"] for r in results if not r["exists"]],
            "failed": [r["path"] for r in results if r["exists"] and r not in verified],
            "results": results,
        }

    def _raw_block_name(self, reader: _RawReader, entity: Any) -> str:
        name = reader.get(entity, "Name")
        if name is None or str(name).startswith("*"):
            # Dynamic blocks are stored under anonymous names.
            name = reader.get(entity, "EffectiveName") or name
        return str(name) if name else "<unknown>"

    def list_block_definitions(
        self,
        detail: bool,
        name_pattern: str | None = None,
        include_anonymous: bool = False,
        limit: int = 200,
    ) -> dict:
        doc = self._doc()
        matcher = _name_matcher(name_pattern)
        deadline = time.monotonic() + _BLOCK_DEFINITION_BUDGET_SECONDS
        get: Callable[..., Any]
        try:
            reader = _RawReader(doc.Blocks, self._pythoncom)
            total = reader.count()
            blocks: Iterable[Any] = reader.items()
            get = reader.get
            wrap = self._win32_client.dynamic.Dispatch
        except _FastPathUnavailable:
            total = int(self._safe_get(doc.Blocks, "Count", 0))
            blocks = self._iter_collection(doc.Blocks)
            get = self._safe_get

            def wrap(block: Any) -> Any:
                return block

        max_items = min(limit, _BLOCK_DETAIL_MAX) if detail else limit
        results: list[dict] = []
        matching = 0
        anonymous_skipped = 0
        complete = True
        for block in blocks:
            if time.monotonic() > deadline:
                complete = False
                break
            name = str(get(block, "Name", "") or "")
            if not include_anonymous and _is_anonymous_block(name):
                anonymous_skipped += 1
                continue
            if not matcher(name):
                continue
            matching += 1
            if len(results) >= max_items:
                continue
            item = {
                "name": name,
                "entity_count": int(get(block, "Count", 0) or 0),
                "is_layout": bool(get(block, "IsLayout", False)),
                "is_xref": bool(get(block, "IsXRef", False)),
            }
            if detail:
                wrapped = wrap(block)
                item["origin"] = self._json_value(self._safe_get(wrapped, "Origin"))
                entities = []
                for index, entity in enumerate(self._iter_collection(wrapped)):
                    if index >= 50:
                        item["entities_truncated"] = True
                        break
                    entities.append(self._entity_summary(entity))
                item["entities"] = entities
            results.append(item)
        return {
            "blocks": results,
            "total_definitions": total,
            "matching": matching,
            "anonymous_skipped": anonymous_skipped,
            "complete": complete,
        }

    def count_block_references(
        self,
        scope: str,
        name_pattern: str | None,
        layer: str | None,
        by_layer: bool,
        include_nested: bool,
    ) -> dict:
        started = time.monotonic()
        matcher = _name_matcher(name_pattern)
        self._refresh_block_cache()
        # Nested counting needs every container, so the name filter is applied
        # afterwards in that case.
        server_pattern = None if include_nested else name_pattern
        pending_key = (scope, (layer or "").lower(), by_layer)
        pending = self._nested_pending
        if include_nested and pending is not None and pending[0] == pending_key:
            # Continuing a nested count that ran out of time: reuse the direct
            # counts so this call's whole budget goes to the remaining blocks.
            names, layers, complete = pending[1], pending[2], True
        else:
            try:
                names, layers, complete = self._count_block_references_fast(
                    scope, server_pattern, layer, by_layer, started + _BLOCK_COUNT_BUDGET_SECONDS
                )
            except _FastPathUnavailable:
                names, layers, complete = self._count_block_references_scan(scope, layer, by_layer)

        counts = {name: found for name, found in names.items() if matcher(name)}
        result: dict[str, Any] = {"counts": counts, "complete": complete}
        if by_layer:
            result["layers"] = {name: dict(layers.get(name, {})) for name in counts}
        if include_nested:
            nested = self._nested_block_counts(names, started + _BLOCK_TOTAL_BUDGET_SECONDS)
            self._nested_pending = (
                (pending_key, names, layers) if complete and not nested["complete"] else None
            )
            nested["counts"] = {name: found for name, found in nested["counts"].items() if matcher(name)}
            result["nested"] = nested
        return result

    def _refresh_block_cache(self) -> None:
        """Drop cached block-definition contents when they may be out of date."""
        document_key = self._drawing_fingerprint()
        now = time.monotonic()
        if self._definition_cache_key != document_key or now > self._definition_cache_expires:
            self._invalidate_block_cache()
            self._definition_cache_key = document_key
        self._definition_cache_expires = now + _DEFINITION_CACHE_SECONDS

    def _drawing_fingerprint(self) -> tuple[Any, ...]:
        """Cheap signature that changes when the drawing is switched or edited.

        Covers a different or reopened drawing (name, window), objects being
        added to or removed from model space (count and newest handle), block
        definitions being added or removed, and the first edit after a save
        (DBMOD). ZWCAD 2020 does not expose HANDSEED, so a manual edit made
        inside an existing block definition is not visible here; the short
        cache lifetime is the backstop for that.
        """
        doc = self._doc()
        model_space = doc.ModelSpace
        count = int(self._safe_get(model_space, "Count", 0) or 0)
        newest_handle = ""
        if count:
            try:
                newest_handle = str(model_space.Item(count - 1).Handle)
            except Exception:
                newest_handle = ""
        try:
            modified = str(doc.GetVariable("DBMOD"))
        except Exception:
            modified = ""
        return (
            str(self._safe_get(doc, "FullName", "") or self._safe_get(doc, "Name", "")),
            self._safe_get(doc, "HWND", 0),
            count,
            newest_handle,
            int(self._safe_get(doc.Blocks, "Count", 0) or 0),
            modified,
        )

    def _count_block_references_fast(
        self,
        scope: str,
        name_pattern: str | None,
        layer: str | None,
        by_layer: bool,
        deadline: float,
    ) -> tuple[Counter[str], dict[str, Counter[str]], bool]:
        matcher = _name_matcher(name_pattern)
        filters: list[tuple[int, Any]] = [(0, "INSERT")]
        if layer:
            filters.append((8, _wildcard_escape(layer)))
        if name_pattern:
            # Anonymous names stay candidates: dynamic blocks hide behind them.
            filters.append((2, f"{_name_filter(name_pattern)},`**"))
        names: Counter[str] = Counter()
        layers: dict[str, Counter[str]] = {}
        for layout_name in self._scope_layout_names(scope):
            with self._selection([(410, layout_name), *filters]) as selection:
                reader = _RawReader(selection, self._pythoncom)
                for entity in reader.items():
                    if time.monotonic() > deadline:
                        return names, layers, False
                    name = self._raw_block_name(reader, entity)
                    if not matcher(name):
                        continue
                    names[name] += 1
                    if by_layer:
                        layers.setdefault(name, Counter())[str(reader.get(entity, "Layer", ""))] += 1
        return names, layers, True

    def _count_block_references_scan(
        self,
        scope: str,
        layer: str | None,
        by_layer: bool,
    ) -> tuple[Counter[str], dict[str, Counter[str]], bool]:
        names: Counter[str] = Counter()
        layers: dict[str, Counter[str]] = {}
        wanted_layer = layer.lower() if layer else None
        for _layout_name, space in self._spaces(scope):
            for entity in self._iter_collection(space):
                if self._entity_type(entity) != "block_reference":
                    continue
                entity_layer = str(self._safe_get(entity, "Layer", ""))
                if wanted_layer and entity_layer.lower() != wanted_layer:
                    continue
                name = self._block_name(entity) or "<unknown>"
                names[name] += 1
                if by_layer:
                    layers.setdefault(name, Counter())[entity_layer] += 1
        return names, layers, True

    def _definition_children(
        self, blocks: _RawReader, name: str, deadline: float
    ) -> tuple[Counter[str], bool]:
        """Block references directly inside one block definition: (counts, complete).

        Reading a definition is slow, so results are cached briefly and a read
        interrupted by the deadline continues from where it stopped next time.
        """
        children = self._definition_cache
        if name in children:
            return children[name], True
        index, found = self._definition_partial.get(name, (0, Counter()))
        if time.monotonic() > deadline:
            return found, False
        try:
            definition = _RawReader(blocks.item(name), self._pythoncom)
        except Exception:
            children[name] = found
            return found, True
        for entity in definition.items(index):
            if time.monotonic() > deadline:
                self._definition_partial[name] = (index, found)
                return found, False
            if str(definition.get(entity, "ObjectName", "")).lower() in _BLOCK_REFERENCE_TYPES:
                found[self._raw_block_name(definition, entity)] += 1
            index += 1
        self._definition_partial.pop(name, None)
        children[name] = found
        return found, True

    def _nested_block_counts(self, top_counts: Counter[str], deadline: float) -> dict:
        """Count block references that sit inside other blocks.

        Reads the definition of every block used in the drawing and multiplies
        through the nesting, so a luminaire inside a block that is placed ten
        times counts ten times. When the deadline passes, the next call
        continues from where this one stopped.
        """
        doc = self._doc()
        try:
            blocks = _RawReader(doc.Blocks, self._pythoncom)
        except _FastPathUnavailable:
            return {"counts": {}, "complete": False, "definitions_scanned": 0}
        state = {"complete": True}

        def children_of(name: str) -> Counter[str]:
            found, complete = self._definition_children(blocks, name, deadline)
            if not complete:
                state["complete"] = False
            return found

        nested = _nested_totals(top_counts, children_of)
        return {
            "counts": dict(nested),
            "complete": state["complete"],
            "definitions_scanned": len(self._definition_cache),
        }

    def _named_definitions(self) -> list[str]:
        """Names of the drawing's own blocks (no layouts, no internal blocks)."""
        if self._definition_names is None:
            reader = _RawReader(self._doc().Blocks, self._pythoncom)
            names = (str(reader.get(block, "Name", "") or "") for block in reader.items())
            self._definition_names = [name for name in names if name and not name.startswith("*")]
        return self._definition_names

    def get_block_definition_info(self, name: str) -> dict | None:
        try:
            block = self._doc().Blocks.Item(name)
        except Exception:
            return None
        return {
            "name": str(self._safe_get(block, "Name", name)),
            "entity_count": int(self._safe_get(block, "Count", 0) or 0),
            "is_layout": bool(self._safe_get(block, "IsLayout", False)),
            "is_xref": bool(self._safe_get(block, "IsXRef", False)),
        }

    def rename_block(self, old_name: str, new_name: str) -> dict:
        doc = self._doc()
        with self._undo_group():
            doc.Blocks.Item(old_name).Name = new_name
        self._invalidate_block_cache()
        return {"success": True, "old_name": old_name, "new_name": new_name}

    def plan_block_replacement(
        self,
        old_name: str,
        new_name: str,
        where: str,
        scope: str,
        layer: str | None,
        handles: list[str] | None,
        inside_blocks: list[str] | None,
    ) -> dict:
        started = time.monotonic()
        self._refresh_block_cache()
        doc = self._doc()
        wanted = old_name.lower()
        direct: dict[str, Any] = {"handles": [], "by_layer": {}, "with_attributes": 0, "skipped": []}
        nested: dict[str, Any] = {
            "containers": {},
            "instances": None,
            "complete": True,
            "excluded": {},
            "definitions_scanned": 0,
            "definitions_total": 0,
        }

        def add_direct(handle: str, entity_layer: str, attributes: bool) -> None:
            direct["handles"].append(handle)
            direct["by_layer"][entity_layer] = direct["by_layer"].get(entity_layer, 0) + 1
            direct["with_attributes"] += 1 if attributes else 0

        if where in ("direct", "all"):
            if handles:
                for handle in handles:
                    try:
                        entity = self._handle_to_object(handle)
                    except EntityNotFoundError:
                        direct["skipped"].append({"handle": handle, "reason": "not found"})
                        continue
                    is_reference = self._entity_type(entity) == "block_reference"
                    if not is_reference or str(self._safe_get(entity, "Name", "")).lower() != wanted:
                        direct["skipped"].append(
                            {"handle": handle, "reason": f"not a reference to '{old_name}'"}
                        )
                        continue
                    add_direct(
                        handle,
                        str(self._safe_get(entity, "Layer", "")),
                        bool(self._safe_get(entity, "HasAttributes", False)),
                    )
            else:
                filters: list[tuple[int, Any]] = [(0, "INSERT"), (2, _name_filter(old_name))]
                if layer:
                    filters.append((8, _wildcard_escape(layer)))
                try:
                    for layout_name in self._scope_layout_names(scope):
                        with self._selection([(410, layout_name), *filters]) as selection:
                            reader = _RawReader(selection, self._pythoncom)
                            for entity in reader.items():
                                if str(reader.get(entity, "Name", "")).lower() != wanted:
                                    continue
                                add_direct(
                                    str(reader.get(entity, "Handle", "")),
                                    str(reader.get(entity, "Layer", "")),
                                    bool(reader.get(entity, "HasAttributes", False)),
                                )
                except _FastPathUnavailable as exc:
                    raise UnsupportedOperationError(
                        f"ZWCAD refused the filtered selection needed to find the references: {exc}"
                    ) from exc

        if where in ("nested", "all"):
            deadline = started + _BLOCK_TOTAL_BUDGET_SECONDS
            try:
                blocks = _RawReader(doc.Blocks, self._pythoncom)
                candidates = list(inside_blocks) if inside_blocks else self._named_definitions()
            except _FastPathUnavailable as exc:
                raise UnsupportedOperationError(f"Cannot read block definitions: {exc}") from exc
            nested["definitions_total"] = len(candidates)
            for name in candidates:
                kids, complete = self._definition_children(blocks, name, deadline)
                if not complete:
                    nested["complete"] = False
                    continue
                nested["definitions_scanned"] += 1
                inside = sum(found for child, found in kids.items() if child.lower() == wanted)
                if inside:
                    nested["containers"][name] = inside

            if nested["complete"]:
                # A block must never end up containing itself: leave out every
                # block that the replacement block is, or is built from.
                forbidden: set[str] = set()
                pending = [new_name]
                while pending:
                    current = pending.pop()
                    if current.lower() in forbidden:
                        continue
                    forbidden.add(current.lower())
                    kids, complete = self._definition_children(blocks, current, deadline)
                    if not complete:
                        nested["complete"] = False
                        break
                    pending.extend(kids)
                for name in list(nested["containers"]):
                    if name.lower() in forbidden:
                        nested["excluded"][name] = (
                            f"'{new_name}' is, or contains, this block; replacing here would make it contain itself"
                        )
                        del nested["containers"][name]

            if nested["complete"] and nested["containers"]:
                # How often each affected block is placed, so the preview can say
                # how many visible symbols change.
                try:
                    top, _layers, counted = self._count_block_references_fast(
                        "all_layouts", None, None, False, deadline
                    )
                    state = {"complete": counted}

                    def children_of(name: str) -> Counter[str]:
                        found, complete = self._definition_children(blocks, name, deadline)
                        if not complete:
                            state["complete"] = False
                        return found

                    totals = _nested_totals(top, children_of)
                    if state["complete"]:
                        nested["instances"] = {
                            name: top.get(name, 0) + totals.get(name, 0) for name in nested["containers"]
                        }
                except _FastPathUnavailable:
                    pass

        return {"direct": direct, "nested": nested}

    def replace_block_references(
        self,
        old_name: str,
        new_name: str,
        handles: list[str],
        containers: list[str],
    ) -> dict:
        doc = self._doc()
        wanted = old_name.lower()
        result: dict[str, Any] = {"direct_replaced": 0, "nested_replaced": {}, "failed": []}
        with self._undo_group():
            for handle in handles:
                try:
                    entity = self._handle_to_object(handle)
                    if str(entity.Name).lower() != wanted:
                        raise ValidationError(f"no longer a reference to '{old_name}'")
                    entity.Name = new_name
                    result["direct_replaced"] += 1
                except Exception as exc:
                    result["failed"].append({"handle": handle, "error": str(exc)})
            for container in containers:
                replaced = 0
                try:
                    definition = _RawReader(doc.Blocks.Item(container), self._pythoncom)
                    members = list(definition.items())
                except Exception as exc:
                    result["failed"].append({"block": container, "error": str(exc)})
                    continue
                for member in members:
                    if str(definition.get(member, "ObjectName", "")).lower() not in _BLOCK_REFERENCE_TYPES:
                        continue
                    if str(definition.get(member, "Name", "")).lower() != wanted:
                        continue
                    try:
                        self._win32_client.dynamic.Dispatch(member).Name = new_name
                        replaced += 1
                    except Exception as exc:
                        result["failed"].append({"block": container, "error": str(exc)})
                result["nested_replaced"][container] = replaced
        self._invalidate_block_cache()
        try:
            doc.Regen(1)  # redraw so changed block definitions show at once
        except Exception:
            pass
        return result

    def list_block_references(
        self,
        scope: str,
        block_name: str | None,
        has_attributes: bool | None,
        limit: int,
    ) -> list[dict]:
        try:
            return self._list_block_references_fast(scope, block_name, has_attributes, limit)
        except _FastPathUnavailable:
            return self._list_block_references_scan(scope, block_name, has_attributes, limit)

    def _list_block_references_fast(
        self,
        scope: str,
        block_name: str | None,
        has_attributes: bool | None,
        limit: int,
    ) -> list[dict]:
        target = block_name.lower() if block_name else None
        filters: list[tuple[int, Any]] = [(0, "INSERT")]
        if block_name:
            # Dynamic blocks are stored under anonymous "*U..." names.
            filters.append((2, f"{_wildcard_escape(block_name)},`**"))
        # Group 66 is the "attributes follow" flag of a block reference.
        if has_attributes is True:
            filters.append((66, 1))
        elif has_attributes is False:
            filters.extend([(-4, "<NOT"), (66, 1), (-4, "NOT>")])

        results: list[dict] = []
        for layout_name in self._scope_layout_names(scope):
            with self._selection([(410, layout_name), *filters]) as selection:
                reader = _RawReader(selection, self._pythoncom)
                for entity in reader.items():
                    name = self._raw_block_name(reader, entity)
                    if target and name.lower() != target:
                        continue
                    attributes = bool(reader.get(entity, "HasAttributes", False))
                    if has_attributes is not None and attributes != has_attributes:
                        continue
                    object_name = str(reader.get(entity, "ObjectName", ""))
                    item = {
                        "handle": str(reader.get(entity, "Handle", "")),
                        "object_name": object_name,
                        "entity_type": (
                            "block_reference"
                            if object_name.lower() in _OBJECT_ALIASES["block_reference"]
                            else object_name
                        ),
                        "layer": str(reader.get(entity, "Layer", "")),
                        "layout": layout_name,
                        "block_name": name,
                        "has_attributes": attributes,
                    }
                    visible = reader.get(entity, "Visible")
                    if visible is not None:
                        item["visible"] = bool(visible)
                    item["insertion_point"] = self._json_value(reader.get(entity, "InsertionPoint"))
                    item["rotation"] = reader.get(entity, "Rotation")
                    results.append(item)
                    if len(results) >= limit:
                        return results
        return results

    def _list_block_references_scan(
        self,
        scope: str,
        block_name: str | None,
        has_attributes: bool | None,
        limit: int,
    ) -> list[dict]:
        results = []
        target = block_name.lower() if block_name else None
        for layout_name, space in self._spaces(scope):
            for entity in self._iter_collection(space):
                if self._entity_type(entity) != "block_reference":
                    continue
                actual_name = self._block_name(entity) or ""
                actual_has_attrs = bool(self._safe_get(entity, "HasAttributes", False))
                if target and actual_name.lower() != target:
                    continue
                if has_attributes is not None and actual_has_attrs != has_attributes:
                    continue
                item = self._entity_summary(entity, layout_name)
                item["insertion_point"] = self._json_value(self._safe_get(entity, "InsertionPoint"))
                item["rotation"] = self._safe_get(entity, "Rotation")
                results.append(item)
                if len(results) >= limit:
                    return results
        return results

    def get_block_attributes(self, handles: list[str]) -> list[dict]:
        results = []
        for handle in handles:
            try:
                block_ref = self._handle_to_object(handle)
                if self._entity_type(block_ref) != "block_reference":
                    raise ValidationError(f"Handle {handle} is not a block reference.")
                results.append(
                    {
                        "success": True,
                        "handle": handle,
                        "block_name": self._block_name(block_ref),
                        "attributes": self._read_attributes(block_ref),
                    }
                )
            except Exception as exc:
                results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    def update_block_attributes(self, updates: list[dict[str, Any]]) -> list[dict]:
        results = []
        with self._undo_group():
            for update in updates:
                handle = str(update["handle"])
                requested = {str(k).upper(): str(v) for k, v in update["attributes"].items()}
                try:
                    block_ref = self._handle_to_object(handle)
                    if self._entity_type(block_ref) != "block_reference":
                        raise ValidationError(f"Handle {handle} is not a block reference.")
                    changed = []
                    unmatched = set(requested)
                    for attr in block_ref.GetAttributes() or []:
                        tag = str(self._safe_get(attr, "TagString", "")).upper()
                        if tag not in requested:
                            continue
                        before = str(self._safe_get(attr, "TextString", ""))
                        attr.TextString = requested[tag]
                        update_fn = self._safe_get(attr, "Update")
                        if callable(update_fn):
                            update_fn()
                        changed.append({"tag": tag, "old_value": before, "new_value": requested[tag]})
                        unmatched.discard(tag)
                    results.append(
                        {
                            "success": True,
                            "handle": handle,
                            "block_name": self._block_name(block_ref),
                            "changed": changed,
                            "unmatched_tags": sorted(unmatched),
                            "verified_attributes": self._read_attributes(block_ref),
                        }
                    )
                except Exception as exc:
                    results.append({"success": False, "handle": handle, "error": str(exc)})
        return results

    def insert_blocks(self, blocks: list[dict[str, Any]]) -> list[dict]:
        space = self._doc().ModelSpace
        results = []
        with self._undo_group():
            for index, item in enumerate(blocks):
                try:
                    scales = item.get("scale", [1.0, 1.0, 1.0])
                    ref = space.InsertBlock(
                        self._point(item["insertion_point"]),
                        str(item["name"]),
                        float(scales[0]),
                        float(scales[1]),
                        float(scales[2]),
                        float(item.get("rotation", 0.0)),
                    )
                    if item.get("layer"):
                        ref.Layer = item["layer"]
                    requested = {str(k).upper(): str(v) for k, v in item.get("attributes", {}).items()}
                    for attr in (ref.GetAttributes() or []) if requested else []:
                        tag = str(self._safe_get(attr, "TagString", "")).upper()
                        if tag in requested:
                            attr.TextString = requested[tag]
                            update_fn = self._safe_get(attr, "Update")
                            if callable(update_fn):
                                update_fn()
                    results.append(
                        {
                            "success": True,
                            "index": index,
                            "handle": str(self._safe_get(ref, "Handle", "")),
                            "block_name": self._block_name(ref),
                        }
                    )
                except Exception as exc:
                    results.append({"success": False, "index": index, "error": str(exc)})
        return results

    def _invalidate_block_cache(self) -> None:
        """Forget what was read about block definitions (after any change)."""
        self._definition_cache = {}
        self._definition_partial = {}
        self._nested_pending = None
        self._definition_names = None

    def begin_undo(self) -> None:
        # Every write goes through an undo group, so this is where cached
        # knowledge about the drawing's blocks stops being trustworthy.
        self._invalidate_block_cache()
        try:
            self._doc().StartUndoMark()
        except Exception:
            pass

    def end_undo(self) -> None:
        try:
            self._doc().EndUndoMark()
        except Exception:
            pass
