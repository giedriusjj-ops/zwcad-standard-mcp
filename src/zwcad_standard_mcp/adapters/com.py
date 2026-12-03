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
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from zwcad_standard_mcp.areas import Outline
from zwcad_standard_mcp.text_labels import multiline_code, visible_text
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
from zwcad_standard_mcp.placements import Definition, Reference, pattern_matcher, relevant_blocks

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
# A finished read of a named drawing is kept this long, so that two large drawings can be
# read over several calls; it is dropped as soon as that drawing's fingerprint changes.
_DOCUMENT_SOURCES_SECONDS = 900.0
_ACTIVATE_WAIT_SECONDS = 10.0
_BLOCK_REFERENCE_TYPES = frozenset({"acdbblockreference", "acdbminsertblock"})
_NAME_FILTER_CHUNK = 15
# DXF type -> the property holding its length.
_LENGTH_PROPERTIES = {
    "LINE": "Length",
    "LWPOLYLINE": "Length",
    "POLYLINE": "Length",
    "ARC": "ArcLength",
    "CIRCLE": "Circumference",
}
_LENGTH_OBJECTS = {
    "acdbline": "Length",
    "acdbpolyline": "Length",
    "acdb2dpolyline": "Length",
    "acdb3dpolyline": "Length",
    "acdbarc": "ArcLength",
    "acdbcircle": "Circumference",
}
# Drawn runs whose length is not read: they are counted and reported instead.
_NOT_MEASURED_DXF = "SPLINE,ELLIPSE,MLINE,HELIX"
_CURVE_OBJECTS = frozenset({"acdbspline", "acdbellipse", "acdbmline", "acdbhelix"})
_EXTENTS_BUDGET_SECONDS = 20.0
# DXF type / object name -> kind of text object.
_TEXT_DXF = {"TEXT": "text", "MTEXT": "mtext", "MULTILEADER": "mleader"}
# Table cells: every row type (data, title, header); alignments; share of a cell a sample symbol may fill.
_TABLE_ALL_ROWS = 7
_CELL_MIDDLE_LEFT, _CELL_MIDDLE_CENTER, _CELL_MIDDLE_RIGHT = 4, 5, 6
_SYMBOL_FILL = 0.7
_TEXT_OBJECTS = {"acdbtext": "text", "acdbmtext": "mtext", "acdbmleader": "mleader", "acdbattribute": "attribute"}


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

    def call(self, obj: Any, name: str, *arguments: Any) -> Any:
        """Call a method that returns a value, such as ``GetBulge(index)``."""
        dispid = self._ids.get(name)
        if dispid is None:
            dispid = obj.GetIDsOfNames(name)
            self._ids[name] = dispid
        return obj.Invoke(dispid, 0, self._call, True, *arguments)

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


def _shown_times(top_counts: Mapping[str, int], children: Mapping[str, Sequence[str]]) -> Counter[str]:
    """How often each block is shown: placed directly plus inside other blocks.

    Names are lower case in the result. ``children`` maps a block to the
    blocks referenced inside one copy of it. Circular definitions are cut
    where they repeat, so this always ends.
    """
    inside = {name.lower(): Counter(child.lower() for child in inner) for name, inner in children.items()}
    top: Counter[str] = Counter()
    for name, count in top_counts.items():
        top[name.lower()] += int(count)
    shown = Counter(top)
    shown.update(_nested_totals(dict(top), lambda name: inside.get(name, Counter())))
    return shown


def _reader_for(readers: dict[str, "_RawReader"], object_name: str, collection: Any, pythoncom: Any) -> "_RawReader":
    """One reader per object type: a property such as Length is a different one on each type."""
    reader = readers.get(object_name)
    if reader is None:
        reader = readers[object_name] = _RawReader(collection, pythoncom)
    return reader


class ComCadAdapter(CadAdapter):
    """ZWCAD Standard adapter using the public ActiveX/COM automation interface."""

    def __init__(self, prog_id: str = "ZWCAD.Application", auto_start: bool = False) -> None:
        self.prog_id = prog_id
        self.auto_start = auto_start
        self._app: Any | None = None
        self._pythoncom: Any | None = None
        self._win32_client: Any | None = None
        # Which block references each block definition contains. Reading this is
        # slow, so it is kept while a read is unfinished: a nested count that ran
        # out of time then continues where it stopped when the tool is called
        # again. The tool wrapper calls release_readings() after every finished
        # answer, so nothing read for one question is reused for the next.
        self._definition_cache: dict[str, Counter[str]] = {}
        # Where in each definition its block references sit: (index, block name).
        self._definition_members: dict[str, list[tuple[int, str]]] = {}
        self._definition_partial: dict[str, tuple[int, Counter[str], list[tuple[int, str]]]] = {}
        # Position, scale and rotation of block references already read.
        self._reference_cache: dict[tuple[str, Any], Reference] = {}
        self._definition_meta: dict[str, tuple[tuple[float, float, float], bool]] = {}
        self._top_names_cache: dict[str, Counter[str]] = {}
        # Lengths already measured: per layer for model space, per block definition.
        self._length_done: dict[str, dict[str, Any]] = {}
        self._length_partial: dict[tuple[str, str], tuple[int, int, float, int]] = {}
        self._definition_lengths: dict[str, dict[str, Any]] = {}
        self._definition_length_partial: dict[str, tuple[int, dict, dict]] = {}
        self._definition_extents: dict[str, Any] = {}
        self._constant_attributes: dict[str, tuple[tuple[str, str], ...]] = {}
        # Text objects already read: per (layout, type) and per block definition.
        self._direct_texts_done: dict[tuple[str, str], list[dict]] = {}
        self._direct_texts_partial: dict[tuple[str, str], tuple[int, list[dict]]] = {}
        self._definition_texts: dict[str, list[dict]] = {}
        self._definition_texts_partial: dict[str, tuple[int, list[dict]]] = {}
        self._definition_cache_key: Any = None
        self._document_sources: dict[Any, tuple[Any, dict, float]] = {}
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
        document_key = self._drawing_fingerprint(self._doc())
        now = time.monotonic()
        if self._definition_cache_key != document_key or now > self._definition_cache_expires:
            # Finished reads of other open drawings stay: a comparison reads two drawings in turn.
            self._forget_active_drawing()
            self._definition_cache_key = document_key
        self._definition_cache_expires = now + _DEFINITION_CACHE_SECONDS

    def _drawing_fingerprint(self, doc: Any) -> tuple[Any, ...]:
        """Cheap signature that changes when the drawing is switched or edited.

        Covers a different or reopened drawing (name, window), objects being
        added to or removed from model space (count and newest handle), block
        definitions being added or removed, and the first edit after a save
        (DBMOD). It does NOT see an edit that adds or removes nothing once the
        drawing is already modified: moving a symbol, changing a layer or a
        text, stretching a line, editing inside a block definition. So it only
        guards an unfinished read that continues over several calls; finished
        answers never rely on it, because release_readings() drops everything.
        """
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
        index, found, members = self._definition_partial.get(name, (0, Counter(), []))
        if time.monotonic() > deadline:
            return found, False
        try:
            definition = _RawReader(blocks.item(name), self._pythoncom)
        except Exception:
            children[name] = found
            self._definition_members[name] = members
            return found, True
        for entity in definition.items(index):
            if time.monotonic() > deadline:
                self._definition_partial[name] = (index, found, members)
                return found, False
            if str(definition.get(entity, "ObjectName", "")).lower() in _BLOCK_REFERENCE_TYPES:
                child = self._raw_block_name(definition, entity)
                found[child] += 1
                members.append((index, child))
            index += 1
        self._definition_partial.pop(name, None)
        children[name] = found
        self._definition_members[name] = members
        return found, True

    def _reference_attributes(self, reader: _RawReader, entity: Any, name: str) -> tuple[tuple[str, str], ...]:
        """(TAG, value) of one block reference: its own attributes, then the block's constant ones."""

        def pairs(items: Any) -> list[tuple[str, str]]:
            found = []
            for item in items or []:
                tag = str(self._safe_get(item, "TagString", "") or "").upper()
                if tag:
                    found.append((tag, str(self._safe_get(item, "TextString", "") or "")))
            return found

        own: list[tuple[str, str]] = []
        wrapped = None
        if bool(reader.get(entity, "HasAttributes", False)):
            wrapped = self._win32_client.Dispatch(entity)
            try:
                own = pairs(wrapped.GetAttributes())
            except Exception:
                own = []
        # Constant attributes belong to the block, so one reference answers for all.
        constant = self._constant_attributes.get(name.lower())
        if constant is None:
            try:
                wrapped = wrapped or self._win32_client.Dispatch(entity)
                constant = tuple(pairs(wrapped.GetConstantAttributes()))
            except Exception:
                constant = ()
            self._constant_attributes[name.lower()] = constant
        return (*own, *constant)

    def _read_reference(
        self, reader: _RawReader, entity: Any, name: str, layout: str, with_attributes: bool = False
    ) -> Reference:
        """Position, scale, rotation and layer of one block reference."""

        def triple(value: Any) -> tuple[float, float, float] | None:
            try:
                x, y, z = (float(part) for part in value)
            except Exception:
                return None
            return (x, y, z)

        handle = str(reader.get(entity, "Handle", "") or "")
        insertion = triple(reader.get(entity, "InsertionPoint"))
        if insertion is None:
            # A made-up position would be wrong silently; refuse instead.
            raise UnsupportedOperationError(f"Cannot read the position of block reference {handle} ('{name}').")
        scale = []
        for prop in ("XScaleFactor", "YScaleFactor", "ZScaleFactor"):
            value = reader.get(entity, prop)
            scale.append(1.0 if value is None else float(value))
        return Reference(
            handle=handle,
            name=name,
            layer=str(reader.get(entity, "Layer", "0") or "0"),
            insertion=insertion,
            scale=(scale[0], scale[1], scale[2]),
            rotation=float(reader.get(entity, "Rotation", 0.0) or 0.0),
            normal=triple(reader.get(entity, "Normal")) or (0.0, 0.0, 1.0),
            layout=layout,
            is_array=str(reader.get(entity, "ObjectName", "")).lower() == "acdbminsertblock",
            attributes=self._reference_attributes(reader, entity, name) if with_attributes else None,
        )

    def block_placement_sources(
        self, scope: str, name_patterns: list[str], with_attributes: bool = False, document: str | None = None
    ) -> dict:
        if document is None:
            return self._scan_placement_sources(scope, name_patterns, with_attributes)
        target = self._find_document(document)
        key = (
            self._document_identity(target),
            scope,
            tuple(sorted(pattern.strip().lower() for pattern in name_patterns)),
            bool(with_attributes),
        )
        now = time.monotonic()
        self._document_sources = {k: v for k, v in self._document_sources.items() if v[2] > now}
        kept = self._document_sources.get(key)
        if kept is not None and kept[0] == self._drawing_fingerprint(target):
            return kept[1]
        with self._as_active(target):
            result = self._scan_placement_sources(scope, name_patterns, with_attributes)
        if result["complete"]:
            self._document_sources[key] = (
                self._drawing_fingerprint(target),
                result,
                time.monotonic() + _DOCUMENT_SOURCES_SECONDS,
            )
        return result

    @staticmethod
    def _same_path(left: str, right: str) -> bool:
        return left.replace("\\", "/").rstrip("/").lower() == right.replace("\\", "/").rstrip("/").lower()

    def _find_document(self, document: str) -> Any:
        """The open drawing with that full path, or with that name when only one has it."""
        wanted = str(document).strip()
        named: list[Any] = []
        for doc in self._iter_collection(self._connect().Documents):
            full_name = str(self._safe_get(doc, "FullName", "") or "")
            if full_name and self._same_path(full_name, wanted):
                return doc
            if str(self._safe_get(doc, "Name", "") or "").lower() == wanted.lower():
                named.append(doc)
        if len(named) == 1:
            return named[0]
        if named:
            raise ValidationError(f"More than one open drawing is called {wanted}; give its full path.")
        raise ValidationError(f"Document is not open in ZWCAD: {wanted}")

    def _document_identity(self, doc: Any) -> tuple[str, Any]:
        return (
            str(self._safe_get(doc, "FullName", "") or self._safe_get(doc, "Name", "") or "").lower(),
            self._safe_get(doc, "HWND", 0),
        )

    def _activate(self, doc: Any, required: bool = True) -> None:
        """Make ``doc`` the active drawing and wait until ZWCAD has really switched."""
        wanted = self._document_identity(doc)
        try:
            doc.Activate()
            deadline = time.monotonic() + _ACTIVATE_WAIT_SECONDS
            while time.monotonic() < deadline:
                if self._document_identity(self._doc()) == wanted:
                    return
                time.sleep(0.1)
            raise ValidationError("ZWCAD did not switch drawings in time.")
        except Exception as exc:
            if required:
                raise ValidationError(f"Cannot switch to drawing {wanted[0]}: {exc}") from exc

    @contextlib.contextmanager
    def _as_active(self, target: Any) -> Iterator[None]:
        """Read another open drawing: switch to it, and back to the drawing that was active."""
        previous = self._doc()
        if self._document_identity(previous) == self._document_identity(target):
            yield
            return
        self._activate(target)
        try:
            yield
        finally:
            self._activate(previous, required=False)
            if self._document_identity(self._doc()) != self._document_identity(previous):
                name = str(self._safe_get(previous, "Name", "") or self._document_identity(previous)[0])
                other = str(self._safe_get(target, "Name", "") or self._document_identity(target)[0])
                raise UnsupportedOperationError(
                    f"ZWCAD did not switch back to {name} after reading {other}: {other} is now the active "
                    f"drawing. Activate {name} in ZWCAD (or with activate_document) before the next call, "
                    "otherwise the next tool would work on the wrong drawing."
                )

    def _scan_placement_sources(self, scope: str, name_patterns: list[str], with_attributes: bool = False) -> dict:
        started = time.monotonic()
        deadline = started + _BLOCK_TOTAL_BUDGET_SECONDS
        self._refresh_block_cache()
        try:
            return self._block_placement_sources(scope, name_patterns, started, deadline, with_attributes)
        except _FastPathUnavailable as exc:
            raise UnsupportedOperationError(
                f"This ZWCAD version cannot filter block references for scope '{scope}': {exc}"
            ) from exc

    def _block_graph(
        self, scope: str, blocks: _RawReader, started: float, deadline: float
    ) -> tuple[Counter[str], dict[str, list[str]], list[str]] | None:
        """Blocks placed directly in ``scope`` and what each contains at any depth.

        Returns (top-level counts, container -> child names, every block name
        reached), or None when the time limit stopped the read; the next call
        continues from what is cached.
        """
        names = self._top_names_cache.get(scope)
        if names is None:
            names, _layers, complete = self._count_block_references_fast(
                scope, None, None, False, started + _BLOCK_COUNT_BUDGET_SECONDS
            )
            if not complete:
                return None
            self._top_names_cache[scope] = names
        children: dict[str, list[str]] = {}
        reached: list[str] = []
        pending = list(names)
        seen: set[str] = set()
        while pending:
            name = pending.pop()
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            reached.append(name)
            _found, complete = self._definition_children(blocks, name, deadline)
            if not complete:
                return None
            members = self._definition_members.get(name, [])
            if members:
                children[name] = [child for _index, child in members]
                pending.extend(children[name])
        return names, children, reached

    def set_reference_layers(self, changes: list[dict[str, Any]], layer: str, create_layer: bool = False) -> list[dict]:
        doc = self._doc()
        existing = {item["name"].lower(): item["name"] for item in self.list_layers(detail=False)}
        results: list[dict] = []
        with self._undo_group():
            name = existing.get(layer.lower())
            if name is None:
                if not create_layer:
                    raise ValidationError(f"Layer not found: {layer}")
                doc.Layers.Add(layer)
                name = layer
            for change in changes:
                handle, container = str(change["handle"]), change.get("container")
                expected = str(change["block_name"])
                outcome: dict[str, Any] = {"handle": handle, "container": container}
                try:
                    entity = self._handle_to_object(handle)
                    if self._entity_type(entity) != "block_reference":
                        raise ValidationError(f"Handle {handle} is not a block reference.")
                    names = {str(self._safe_get(entity, prop) or "").lower() for prop in ("EffectiveName", "Name")}
                    if expected.lower() not in names:
                        raise ValidationError(f"Handle {handle} is not a reference of block '{expected}'.")
                    owner = self._owner_block(entity)
                    if owner is not None:
                        owner_name, is_layout = owner
                        if container and owner_name.lower() != str(container).lower():
                            raise ValidationError(f"Handle {handle} is inside block '{owner_name}', not '{container}'.")
                        if not container and not is_layout:
                            raise ValidationError(f"Handle {handle} is inside block '{owner_name}', not placed directly.")
                    old = str(self._safe_get(entity, "Layer", "") or "")
                    entity.Layer = name
                    outcome.update(success=True, old_layer=old, new_layer=name)
                except Exception as exc:
                    outcome.update(success=False, error=str(exc))
                results.append(outcome)
        self._invalidate_block_cache()
        return results

    def _owner_block(self, entity: Any) -> tuple[str, bool] | None:
        """Name of the block or layout that holds an entity, and whether it is a layout; None when unknown."""
        try:
            owner = self._doc().ObjectIdToObject(entity.OwnerID)
            return str(owner.Name), bool(self._safe_get(owner, "IsLayout", False))
        except Exception:
            return None

    # ------------------------------------------------------------------ outlines, labels, lengths

    def drawing_units(self) -> int:
        try:
            return int(self._doc().GetVariable("INSUNITS"))
        except Exception:
            return 0

    def list_outlines(self, layer: str) -> dict:
        layer_filter = (8, _name_filter(layer))
        outlines: list[Outline] = []
        open_handles: list[str] = []
        not_supported: dict[str, int] = {}
        with self._selection([(410, "Model"), (0, "LWPOLYLINE"), layer_filter]) as selection:
            reader = _RawReader(selection, self._pythoncom)
            for entity in reader.items():
                handle = str(reader.get(entity, "Handle", "") or "")
                if not bool(reader.get(entity, "Closed", False)):
                    open_handles.append(handle)
                    continue
                normal = reader.get(entity, "Normal")
                try:
                    flat = abs(float(normal[2]) - 1.0) < 1e-9
                except Exception:
                    flat = True
                coordinates = reader.get(entity, "Coordinates")
                area = reader.get(entity, "Area")
                length = reader.get(entity, "Length")
                if not flat or coordinates is None or area is None or length is None:
                    not_supported["polylines_not_drawn_flat"] = not_supported.get("polylines_not_drawn_flat", 0) + 1
                    continue
                values = [float(value) for value in coordinates]
                vertices = tuple((values[index], values[index + 1]) for index in range(0, len(values) - 1, 2))
                try:
                    bulges = tuple(float(reader.call(entity, "GetBulge", index)) for index in range(len(vertices)))
                except Exception:
                    not_supported["polylines_not_drawn_flat"] = not_supported.get("polylines_not_drawn_flat", 0) + 1
                    continue
                outlines.append(
                    Outline(
                        handle=handle,
                        vertices=vertices,
                        bulges=bulges,
                        area=float(area),
                        length=float(length),
                        layer=str(reader.get(entity, "Layer", layer) or layer),
                    )
                )
        for label, dxf in (("old_style_polylines", "POLYLINE"), ("circles", "CIRCLE")):
            found = self._count([(410, "Model"), (0, dxf), layer_filter])
            if found:
                not_supported[label] = found
        return {"outlines": outlines, "open": open_handles, "not_supported": not_supported}

    @staticmethod
    def _point_or_none(value: Any) -> tuple[float, float, float] | None:
        try:
            x, y, z = (float(part) for part in value)
        except Exception:
            return None
        return (x, y, z)

    def _attribute_texts(
        self, entity: Any, container: str | None, in_xref: bool, layout: str | None = None
    ) -> list[dict]:
        """The attribute values attached to one block reference, as text objects."""
        found = []
        try:
            reference = self._win32_client.Dispatch(entity)
            attributes = reference.GetAttributes()
        except Exception:
            return found
        owner = str(self._safe_get(reference, "Handle", "") or "") or None
        for attribute in attributes or []:
            raw = self._safe_get(attribute, "TextString")
            if raw is None:
                continue
            found.append(
                {
                    "handle": str(self._safe_get(attribute, "Handle", "") or ""),
                    "kind": "attribute",
                    "raw": str(raw),
                    "layer": str(self._safe_get(attribute, "Layer", "0") or "0"),
                    "container": container,
                    "tag": str(self._safe_get(attribute, "TagString", "") or "").upper(),
                    "position": self._point_or_none(self._safe_get(attribute, "InsertionPoint")),
                    "in_xref": in_xref,
                    "layout": layout,
                    "owner": owner,
                }
            )
        return found

    def _text_item(
        self, reader: _RawReader, entity: Any, kind: str, container: str | None, in_xref: bool, layout: str | None = None
    ) -> dict | None:
        raw = reader.get(entity, "TextString")
        if raw is None:
            return None
        return {
            "handle": str(reader.get(entity, "Handle", "") or ""),
            "kind": kind,
            "raw": str(raw),
            "layer": str(reader.get(entity, "Layer", "0") or "0"),
            "container": container,
            "tag": None,
            "position": self._point_or_none(reader.get(entity, "InsertionPoint")),
            "in_xref": in_xref,
            "layout": layout,
            "owner": None,
        }

    def _direct_texts(self, scope: str, deadline: float) -> list[dict] | None:
        """Text objects placed directly in the layouts of ``scope``; None when out of time (resumable)."""
        collected: list[dict] = []
        for layout in self._scope_layout_names(scope):
            for dxf, kind in (*_TEXT_DXF.items(), ("INSERT", "attribute")):
                key = (layout, dxf)
                done = self._direct_texts_done.get(key)
                if done is None:
                    index, items = self._direct_texts_partial.get(key, (0, []))
                    filters: list[tuple[int, Any]] = [(410, layout), (0, dxf)]
                    if kind == "attribute":
                        filters.append((66, 1))  # only references that carry attributes
                    with self._selection(filters) as selection:
                        reader = _RawReader(selection, self._pythoncom)
                        for entity in reader.items(index):
                            if time.monotonic() > deadline:
                                self._direct_texts_partial[key] = (index, items)
                                return None
                            if kind == "attribute":
                                items.extend(self._attribute_texts(entity, None, False, layout))
                            else:
                                item = self._text_item(reader, entity, kind, None, False, layout)
                                if item is not None:
                                    items.append(item)
                            index += 1
                    self._direct_texts_partial.pop(key, None)
                    self._direct_texts_done[key] = done = items
                collected.extend(done)
        return collected

    def _nested_texts(
        self, scope: str, inside_blocks: list[str] | None, started: float, deadline: float
    ) -> tuple[list[dict], dict[str, int]] | None:
        """Text objects inside the blocks used in ``scope``, and how often each block is shown."""
        blocks = _RawReader(self._doc().Blocks, self._pythoncom)
        graph = self._block_graph(scope, blocks, started, deadline)
        if graph is None:
            return None
        names, children, reached = graph
        occurrences = _shown_times(names, children)
        wanted = pattern_matcher(inside_blocks) if inside_blocks else None
        collected: list[dict] = []
        instances: dict[str, int] = {}
        for name in reached:
            if wanted is not None and not wanted(name):
                continue
            items = self._definition_texts.get(name.lower())
            if items is None:
                index, items = self._definition_texts_partial.get(name.lower(), (0, []))
                try:
                    block = blocks.item(name)
                    kinds = _RawReader(block, self._pythoncom)
                except Exception:
                    self._definition_texts[name.lower()] = []
                    continue
                # Blocks that come from an external reference cannot be edited here.
                in_xref = bool(blocks.get(block, "IsXRef", False)) or "|" in name
                readers: dict[str, _RawReader] = {}
                for entity in kinds.items(index):
                    if time.monotonic() > deadline:
                        self._definition_texts_partial[name.lower()] = (index, items)
                        return None
                    object_name = str(kinds.get(entity, "ObjectName", "")).lower()
                    kind = _TEXT_OBJECTS.get(object_name)
                    if kind is not None and kind != "attribute":
                        reader = _reader_for(readers, object_name, block, self._pythoncom)
                        item = self._text_item(reader, entity, kind, name, in_xref)
                        if item is not None:
                            items.append(item)
                    elif object_name in _BLOCK_REFERENCE_TYPES:
                        reader = _reader_for(readers, object_name, block, self._pythoncom)
                        if bool(reader.get(entity, "HasAttributes", False)):
                            items.extend(self._attribute_texts(entity, name, in_xref))
                    index += 1
                self._definition_texts_partial.pop(name.lower(), None)
                self._definition_texts[name.lower()] = items
            if items:
                collected.extend(items)
                instances[name] = occurrences[name.lower()]
        return collected, instances

    def list_text_objects(
        self, where: str, layer: str | None, inside_blocks: list[str] | None, scope: str
    ) -> dict:
        if where not in {"direct", "nested", "all"}:
            raise ValidationError(f"Unsupported where: {where}")
        started = time.monotonic()
        deadline = started + _BLOCK_TOTAL_BUDGET_SECONDS
        self._refresh_block_cache()
        result: dict[str, Any] = {"objects": [], "instances": {}, "complete": False}
        objects: list[dict] = []
        instances: dict[str, int] = {}
        try:
            if where in {"direct", "all"}:
                direct = self._direct_texts(scope, deadline)
                if direct is None:
                    return result
                objects.extend(direct)
            if where in {"nested", "all"}:
                nested = self._nested_texts(scope, inside_blocks, started, deadline)
                if nested is None:
                    return result
                objects.extend(nested[0])
                instances = nested[1]
        except _FastPathUnavailable as exc:
            raise UnsupportedOperationError(
                f"This ZWCAD version cannot filter objects for scope '{scope}': {exc}"
            ) from exc
        if layer:
            objects = [item for item in objects if item["layer"].lower() == layer.lower()]
        used = {item["container"] for item in objects if item["container"]}
        result["objects"] = [dict(item) for item in objects]
        result["instances"] = {name: count for name, count in instances.items() if name in used}
        result["complete"] = True
        return result

    def set_text_values(self, changes: list[dict[str, Any]]) -> list[dict]:
        results: list[dict] = []
        with self._undo_group():
            for change in changes:
                handle = str(change["handle"])
                outcome: dict[str, Any] = {"handle": handle}
                try:
                    entity = self._handle_to_object(handle)
                    kind = _TEXT_OBJECTS.get(str(self._safe_get(entity, "ObjectName", "")).lower())
                    if kind is None:
                        raise ValidationError(f"Handle {handle} is not a text object.")
                    if str(entity.TextString) != change["old"]:
                        raise ValidationError("The text changed since it was read; preview again.")
                    entity.TextString = change["new"]
                    shown = visible_text(str(entity.TextString), kind)
                    if shown != visible_text(str(change["new"]), kind):
                        problem = f"ZWCAD shows {shown!r} after the change, which is not what was asked."
                        try:
                            entity.TextString = change["old"]
                            now = str(entity.TextString)
                        except Exception as undo_error:
                            now = f"unknown ({undo_error})"
                        if now != change["old"]:
                            raise ValidationError(
                                f"{problem} The old text could not be restored either: it now reads {now!r}. "
                                f"Correct this text by hand; it was {change['old']!r}."
                            )
                        raise ValidationError(f"{problem} The old text was put back.")
                    update = self._safe_get(entity, "Update")
                    if callable(update):
                        update()
                    outcome.update(success=True)
                except Exception as exc:
                    outcome.update(success=False, error=str(exc))
                results.append(outcome)
        self._invalidate_block_cache()
        return results

    def block_extents(self, names: list[str]) -> dict[str, Any]:
        self._refresh_block_cache()
        doc = self._doc()
        deadline = time.monotonic() + _EXTENTS_BUDGET_SECONDS
        result: dict[str, Any] = {}
        for name in names:
            key = name.lower()
            if key not in self._definition_extents:
                box = None
                try:
                    low_x = low_y = math.inf
                    high_x = high_y = -math.inf
                    for entity in self._iter_collection(doc.Blocks.Item(name)):
                        if time.monotonic() > deadline:
                            raise TimeoutError
                        try:
                            low, high = entity.GetBoundingBox()
                        except Exception:
                            continue  # objects without extents, such as empty text
                        low_x, low_y = min(low_x, float(low[0])), min(low_y, float(low[1]))
                        high_x, high_y = max(high_x, float(high[0])), max(high_y, float(high[1]))
                    if low_x <= high_x and low_y <= high_y:
                        box = ((low_x, low_y), (high_x, high_y))
                except TimeoutError:
                    result[name] = None  # not cached: a later call may finish it
                    continue
                except Exception:
                    box = None
                self._definition_extents[key] = box
            result[name] = self._definition_extents[key]
        return result

    def measure_direct_lengths(self, layer_pattern: str | None) -> dict:
        self._refresh_block_cache()
        deadline = time.monotonic() + _BLOCK_TOTAL_BUDGET_SECONDS
        doc = self._doc()
        matcher = _name_matcher(layer_pattern)
        layer_reader = _RawReader(doc.Layers, self._pythoncom)
        layer_names = [str(layer_reader.get(layer, "Name", "") or "") for layer in layer_reader.items()]
        result: dict[str, Any] = {"layers": {}, "curves": {}, "complete": False}
        measured = ",".join(_LENGTH_PROPERTIES)
        for layer in layer_names:
            if not layer or not matcher(layer):
                continue
            key = layer.lower()
            done = self._length_done.get(key)
            if done is None:
                layer_filter = (8, _wildcard_escape(layer))
                objects, length, unreadable = 0, 0.0, 0
                if self._count([(410, "Model"), (0, measured), layer_filter]):
                    for dxf, prop in _LENGTH_PROPERTIES.items():
                        start, counted, total, missing = self._length_partial.get((key, dxf), (0, 0, 0.0, 0))
                        if start < 0:  # this type is finished for this layer
                            objects, length, unreadable = objects + counted, length + total, unreadable + missing
                            continue
                        with self._selection([(410, "Model"), (0, dxf), layer_filter]) as selection:
                            kinds = _RawReader(selection, self._pythoncom)
                            # One DXF type can hold several object types (POLYLINE: 2D, 3D, meshes).
                            readers: dict[str, _RawReader] = {}
                            for entity in kinds.items(start):
                                if time.monotonic() > deadline:
                                    self._length_partial[(key, dxf)] = (start, counted, total, missing)
                                    return result
                                object_name = str(kinds.get(entity, "ObjectName", "")).lower()
                                reader = _reader_for(readers, object_name, selection, self._pythoncom)
                                value = reader.get(entity, prop)
                                if value is None:
                                    missing += 1  # for example a mesh stored as a polyline
                                else:
                                    counted += 1
                                    total += float(value)
                                start += 1
                        self._length_partial[(key, dxf)] = (-1, counted, total, missing)
                        objects, length, unreadable = objects + counted, length + total, unreadable + missing
                curves = unreadable + self._count([(410, "Model"), (0, _NOT_MEASURED_DXF), layer_filter])
                done = {"objects": objects, "length": length, "curves": curves}
                self._length_done[key] = done
            if done["objects"]:
                result["layers"][layer] = {"objects": done["objects"], "length": done["length"]}
            if done["curves"]:
                result["curves"][layer] = done["curves"]
        result["complete"] = True
        return result

    def definition_lengths(self, scope: str) -> dict:
        started = time.monotonic()
        deadline = started + _BLOCK_TOTAL_BUDGET_SECONDS
        self._refresh_block_cache()
        result: dict[str, Any] = {"definitions": {}, "complete": False}
        try:
            blocks = _RawReader(self._doc().Blocks, self._pythoncom)
            graph = self._block_graph(scope, blocks, started, deadline)
        except _FastPathUnavailable as exc:
            raise UnsupportedOperationError(
                f"This ZWCAD version cannot filter block references for scope '{scope}': {exc}"
            ) from exc
        if graph is None:
            return result
        _names, _children, reached = graph
        for name in reached:
            data = self._definition_lengths.get(name.lower())
            if data is None:
                index, layers, curves = self._definition_length_partial.get(name.lower(), (0, {}, {}))
                try:
                    block = blocks.item(name)
                    kinds = _RawReader(block, self._pythoncom)
                except Exception:
                    self._definition_lengths[name.lower()] = {"layers": {}, "curves": {}}
                    continue
                # One reader per object type: Length is a different property on each.
                readers: dict[str, _RawReader] = {}
                for entity in kinds.items(index):
                    if time.monotonic() > deadline:
                        self._definition_length_partial[name.lower()] = (index, layers, curves)
                        return result
                    object_name = str(kinds.get(entity, "ObjectName", "")).lower()
                    prop = _LENGTH_OBJECTS.get(object_name)
                    if prop is not None or object_name in _CURVE_OBJECTS:
                        reader = _reader_for(readers, object_name, block, self._pythoncom)
                        layer = str(reader.get(entity, "Layer", "0") or "0")
                        value = reader.get(entity, prop) if prop is not None else None
                        if value is None:
                            curves[layer] = curves.get(layer, 0) + 1
                        else:
                            entry = layers.setdefault(layer, {"objects": 0, "length": 0.0})
                            entry["objects"] += 1
                            entry["length"] += float(value)
                    index += 1
                self._definition_length_partial.pop(name.lower(), None)
                data = {"layers": layers, "curves": curves}
                self._definition_lengths[name.lower()] = data
            if data["layers"] or data["curves"]:
                result["definitions"][name] = data
        result["complete"] = True
        return result

    def _block_placement_sources(
        self, scope: str, name_patterns: list[str], started: float, deadline: float, with_attributes: bool = False
    ) -> dict:
        layouts = self._scope_layout_names(scope)
        blocks = _RawReader(self._doc().Blocks, self._pythoncom)
        result: dict[str, Any] = {"top": [], "definitions": {}, "complete": False, "definitions_scanned": 0}

        # 1 and 2. Which blocks are placed directly, and what each contains at
        # any depth (slow the first time, resumable).
        graph = self._block_graph(scope, blocks, started, deadline)
        result["definitions_scanned"] = len(self._definition_cache)
        if graph is None:
            return result
        names, children, reached = graph

        # 3. Only blocks that match, or contain a match, need their geometry read.
        matcher = pattern_matcher(name_patterns)
        if name_patterns:
            relevant = {name.lower() for name in relevant_blocks(children, matcher)}

            def needed(name: str) -> bool:
                return name.lower() in relevant or matcher(name)
        else:

            def needed(name: str) -> bool:
                return True

        # 4. The direct references of those blocks.
        top: list[Reference] = []
        result["top"] = top
        wanted_top = sorted(name for name in names if needed(name))
        name_filters: list[str | None]
        if not name_patterns:
            name_filters = [None]
        else:
            name_filters = [
                ",".join(_wildcard_escape(name) for name in wanted_top[start : start + _NAME_FILTER_CHUNK]) + ",`**"
                for start in range(0, len(wanted_top), _NAME_FILTER_CHUNK)
            ]
        taken: set[tuple[str, str]] = set()
        for layout_name in layouts:
            for name_filter in name_filters:
                filters: list[tuple[int, Any]] = [(410, layout_name), (0, "INSERT")]
                if name_filter is not None:
                    filters.append((2, name_filter))
                with self._selection(filters) as selection:
                    reader = _RawReader(selection, self._pythoncom)
                    for entity in reader.items():
                        name = self._raw_block_name(reader, entity)
                        if not needed(name):
                            continue
                        handle = str(reader.get(entity, "Handle", "") or "")
                        if (layout_name, handle) in taken:
                            continue  # anonymous names are candidates in every chunk
                        taken.add((layout_name, handle))
                        reference = self._reference_cache.get(("", handle))
                        # Attributes are read only for the blocks asked for, not their containers.
                        attributes_wanted = with_attributes and matcher(name)
                        if reference is None or (attributes_wanted and reference.attributes is None):
                            if time.monotonic() > deadline:
                                return result
                            reference = self._read_reference(reader, entity, name, layout_name, attributes_wanted)
                            self._reference_cache[("", handle)] = reference
                        top.append(reference)

        # 5. The references inside each container that matter.
        definitions: dict[str, Definition] = {}
        result["definitions"] = definitions
        # A block that holds no other block is included too: its base point decides where
        # its own contents (a label, for example) are shown.
        for name in reached:
            if not needed(name):
                continue
            members = self._definition_members.get(name, []) if name in children else []
            meta = self._definition_meta.get(name.lower())
            block = None
            if meta is None or members:
                if time.monotonic() > deadline:
                    return result
                try:
                    block = blocks.item(name)
                except Exception:
                    if members:
                        raise
                    continue  # not a definition that can be opened by name; the base point stays (0, 0, 0)
            if meta is None:
                try:
                    x, y, z = (float(part) for part in blocks.get(block, "Origin", (0.0, 0.0, 0.0)))
                except Exception:
                    x, y, z = 0.0, 0.0, 0.0
                meta = ((x, y, z), bool(blocks.get(block, "IsXRef", False)))
                self._definition_meta[name.lower()] = meta
            definition_reader = _RawReader(block, self._pythoncom) if members else None
            references: list[Reference] = []
            for index, child in members:
                if not needed(child):
                    continue
                key = (name.lower(), index)
                reference = self._reference_cache.get(key)
                attributes_wanted = with_attributes and matcher(child)
                if reference is None or (attributes_wanted and reference.attributes is None):
                    if time.monotonic() > deadline:
                        return result
                    entity = definition_reader.item(index)
                    if self._raw_block_name(definition_reader, entity) != child:
                        # The definition changed since it was scanned: start over next call.
                        self._invalidate_block_cache()
                        return result
                    reference = self._read_reference(definition_reader, entity, child, "", attributes_wanted)
                    self._reference_cache[key] = reference
                references.append(reference)
            definitions[name] = Definition(name=name, origin=meta[0], is_xref=meta[1], references=tuple(references))

        result["complete"] = True
        return result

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

    def draw_table(
        self,
        insertion: list[float],
        rows: list[list[str]],
        layer: str,
        text_height: float,
        column_widths: list[float],
        row_height: float,
        symbols: list[str | None] | None = None,
    ) -> dict:
        doc = self._doc()
        space = doc.ModelSpace
        columns = len(column_widths)
        x, y, z = (float(value) for value in (list(insertion) + [0.0, 0.0, 0.0])[:3])
        samples = sorted({name for name in (symbols or []) if name})
        extents = self.block_extents(samples) if samples else {}
        existing = {item["name"].lower(): item["name"] for item in self.list_layers(detail=False)}
        created: list[Any] = []
        symbol_handles: list[str] = []
        failed: list[dict[str, str]] = []
        with self._undo_group():
            try:
                name = existing.get(layer.lower())
                if name is None:
                    doc.Layers.Add(layer)
                    name = layer
                table = space.AddTable(self._point((x, y, z)), len(rows), columns, float(row_height), float(column_widths[0]))
                created.append(table)
                self._try_set(table, "RegenerateTableSuppressed", True)
                table.Layer = name
                self._try_set(table, "FlowDirection", 0)
                self._try_set(table, "TitleSuppressed", False)
                self._try_set(table, "HeaderSuppressed", False)
                self._try_set(table, "HorzCellMargin", float(text_height) * 0.5)
                self._try_set(table, "VertCellMargin", float(text_height) * 0.25)
                table.SetTextHeight(_TABLE_ALL_ROWS, float(text_height))
                table.SetAlignment(_TABLE_ALL_ROWS, _CELL_MIDDLE_LEFT)
                for column, width in enumerate(column_widths):
                    table.SetColumnWidth(column, float(width))
                written: dict[tuple[int, int], str] = {}
                for row, cells in enumerate(rows):
                    for column, text in enumerate(cells[:columns]):
                        written[(row, column)] = multiline_code(str(text))
                        if text:
                            table.SetText(row, column, written[(row, column)])
                    table.SetRowHeight(row, float(row_height))
                    if row:
                        table.SetCellAlignment(row, columns - 1, _CELL_MIDDLE_RIGHT)
                table.SetCellAlignment(0, 0, _CELL_MIDDLE_CENTER)
                self._try_set(table, "RegenerateTableSuppressed", False)
                table.Update()
                for (row, column), text in written.items():
                    shown = str(table.GetText(row, column) or "")
                    if shown != text:
                        raise ValidationError(
                            f"The table cell in row {row + 1}, column {column + 1} holds {shown!r} instead of {text!r}."
                        )
                heights = [float(table.GetRowHeight(row)) for row in range(len(rows))]
                top = y
                for row, block in enumerate(symbols or []):
                    if block:
                        try:
                            box = extents.get(block)
                            size = max(box[1][0] - box[0][0], box[1][1] - box[0][1]) if box else 0.0
                            if size <= 0:
                                raise ValidationError("The size of the block could not be read.")
                            scale = _SYMBOL_FILL * min(float(column_widths[0]), heights[row]) / size
                            point = (
                                x + float(column_widths[0]) / 2 - scale * (box[0][0] + box[1][0]) / 2,
                                top - heights[row] / 2 - scale * (box[0][1] + box[1][1]) / 2,
                                z,
                            )
                            sample = self._place_sample(space, self._point(point), block, scale, name)
                            created.append(sample)
                            symbol_handles.append(str(sample.Handle))
                        except Exception as exc:
                            failed.append({"block_name": block, "error": str(exc)})
                    top -= heights[row]
                result = {
                    "handle": str(table.Handle),
                    "symbol_handles": symbol_handles,
                    "symbols_failed": failed,
                    "width": float(table.Width),
                    "height": float(table.Height),
                }
            except Exception:
                for item in reversed(created):
                    with contextlib.suppress(Exception):
                        item.Delete()
                raise
        self._invalidate_block_cache()
        return result

    @staticmethod
    def _place_sample(space: Any, point: Any, block: str, scale: float, layer: str) -> Any:
        """Insert one sample symbol on ``layer``; if it cannot go there it is removed again, never left behind."""
        sample = space.InsertBlock(point, block, scale, scale, scale, 0.0)
        try:
            sample.Layer = layer
        except Exception:
            with contextlib.suppress(Exception):
                sample.Delete()
            raise
        return sample

    @staticmethod
    def _try_set(target: Any, name: str, value: Any) -> None:
        """Set a property that not every ZWCAD version has; the caller verifies what matters afterwards."""
        with contextlib.suppress(Exception):
            setattr(target, name, value)

    def release_readings(self) -> None:
        self._invalidate_block_cache()
        self._definition_cache_key = None
        self._definition_cache_expires = 0.0

    def _invalidate_block_cache(self) -> None:
        """Forget everything that was read, also from other open drawings (after any change)."""
        self._forget_active_drawing()
        self._document_sources = {}

    def _forget_active_drawing(self) -> None:
        """Forget what was read from the active drawing."""
        self._definition_cache = {}
        self._definition_members = {}
        self._definition_partial = {}
        self._reference_cache = {}
        self._definition_meta = {}
        self._top_names_cache = {}
        self._length_done = {}
        self._length_partial = {}
        self._definition_lengths = {}
        self._definition_length_partial = {}
        self._definition_extents = {}
        self._constant_attributes = {}
        self._direct_texts_done = {}
        self._direct_texts_partial = {}
        self._definition_texts = {}
        self._definition_texts_partial = {}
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
