# SPDX-License-Identifier: GPL-3.0-or-later
"""3D Lineweights for IngeTrazo.

Extract edges from selected objects, groups, faces, or loose lines and
convert them into exportable 3D solid face geometry (box beams, hexagonal
or octagonal tubes) sized and styled according to each edge's layer
lineweight, color, and linetype.

Because every extracted line is built from real closed 3D faces with
outward normals and vertex/face colors, the result stays visible at its
true thickness in external 3D viewers (GLB, OBJ, STL, Three.js, etc.).

Install this single Python file in an IngeTrazo plugins folder, restart
IngeTrazo, and open Extensions > 3D Lineweights...

Copyright (C) 2026 Contributors.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import uuid

try:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QColor, QMatrix4x4, QVector3D
    from PySide6.QtWidgets import (
        QCheckBox,
        QColorDialog,
        QComboBox,
        QDoubleSpinBox,
        QFormLayout,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QMessageBox,
        QPushButton,
        QTableWidget,
        QTableWidgetItem,
        QVBoxLayout,
        QWidget,
    )
except Exception:  # pragma: no cover - PyQt6 fallback
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtGui import QColor, QMatrix4x4, QVector3D
    from PyQt6.QtWidgets import (
        QCheckBox,
        QColorDialog,
        QComboBox,
        QDoubleSpinBox,
        QFormLayout,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QMessageBox,
        QPushButton,
        QTableWidget,
        QTableWidgetItem,
        QVBoxLayout,
        QWidget,
    )

try:
    from core.group import Group
except Exception:  # pragma: no cover
    Group = None
try:
    from core.history import Command
except Exception:  # pragma: no cover
    class Command:  # type: ignore[no-redef]
        pass
try:
    import core.layers as core_layers
    from core.layers import DEFAULT_LAYER
except Exception:  # pragma: no cover
    core_layers = None
    DEFAULT_LAYER = "Layer 0"
try:
    from core.mesh import Edge, Face, Mesh
except Exception:  # pragma: no cover
    Edge = Face = Mesh = None
try:
    from tools.base import Tool
except Exception:  # pragma: no cover
    class Tool:  # type: ignore[no-redef]
        pass

log = logging.getLogger("ingetrazo.plugins.lineweights_3d")

PLUGIN_KEY = "lineweights_3d"
PLUGIN_NAME = "3D Lineweights"
STATE_VERSION = 1
DEFAULT_LINEWEIGHT_MM = 0.25
DEFAULT_COLOR = (0.10, 0.10, 0.10)
DEFAULT_THICKNESS_SCALE = 10.0  # 0.25 mm * 10 = 0.0025 m (matches dimensions_3d)

STANDARD_WEIGHTS_MM = [
    0.05, 0.09, 0.13, 0.15, 0.18, 0.20,
    0.25, 0.30, 0.35, 0.40, 0.50, 0.60,
    0.70, 0.80, 0.90, 1.00, 1.40, 2.00,
]

PROFILES = (
    ("Square (box beam, 6 faces)", "square"),
    ("Hexagonal (8 faces)", "hex"),
    ("Octagonal (10 faces)", "oct"),
)

# Dash patterns in millimetres (positive = solid, negative = gap).
# Scaled by the same dash_scale multiplier into world units.
_LINETYPE_ALIASES = {
    "": "SOLID", "SOLID": "SOLID", "CONTINUOUS": "SOLID", "CONTINUA": "SOLID",
    "DASHED": "DASHED", "DASH": "DASHED", "HIDDEN": "DASHED",
    "OCULTA": "DASHED", "TRACEJADA": "DASHED",
    "DOT": "DOT", "DOTTED": "DOT", "PONTILHADA": "DOT",
    "DASHDOT": "DASHDOT", "DASH_DOT": "DASHDOT",
    "CENTER": "CENTER", "CENTRE": "CENTER", "CENTERLINE": "CENTER", "CENTRO": "CENTER",
    "PHANTOM": "PHANTOM",
    "DIVIDE": "DIVIDE",
    "BORDER": "BORDER",
}

_LINETYPE_PATTERNS = {
    "SOLID": [],
    "DASHED": [12.0, -6.0],
    "DOT": [1.5, -5.0],
    "DASHDOT": [12.0, -5.0, 1.5, -5.0],
    "CENTER": [24.0, -5.0, 4.0, -5.0],
    "PHANTOM": [24.0, -5.0, 4.0, -5.0, 4.0, -5.0],
    "DIVIDE": [12.0, -5.0, 1.5, -5.0, 1.5, -5.0],
    "BORDER": [12.0, -4.0, 12.0, -4.0, 1.5, -4.0],
}


# ---------- host / document resolution ----------
def _resolved(value):
    if callable(value):
        try:
            return value()
        except Exception:
            return None
    return value


def _document_window(candidate):
    if candidate is None:
        return None
    try:
        win = candidate.window()
    except Exception:
        return None
    if win is None or not hasattr(win, "documents"):
        return None
    return win


def _active_document(app, viewport=None):
    for owner in (app, _resolved(getattr(app, "window", None)), viewport):
        if owner is None:
            continue
        method = getattr(owner, "active_document", None)
        if callable(method):
            try:
                doc = method()
            except Exception:
                doc = None
            if doc is not None:
                return doc
    return None


def _active_viewport(app, fallback=None):
    win = _document_window(fallback)
    if win is not None:
        vp = _resolved(getattr(win, "viewport", None))
        if vp is not None:
            return vp
    doc = _active_document(app, fallback)
    vp = _resolved(getattr(doc, "viewport", None)) if doc is not None else None
    if vp is not None:
        return vp
    if app is not None:
        vp = _resolved(getattr(app, "viewport", None))
        if vp is not None:
            return vp
    return fallback


def _viewport_scene(viewport):
    if viewport is None:
        return None
    for attr in ("scene", "model"):
        scene = _resolved(getattr(viewport, attr, None))
        if scene is not None:
            return scene
    return None


def _get_layers(scene):
    return list(getattr(scene, "layers", None) or [])


def _layer_name(layer) -> str | None:
    if isinstance(layer, str):
        return layer or None
    name = getattr(layer, "name", None)
    return str(name) if name is not None else None


def _clean_rgb(raw, fallback=DEFAULT_COLOR) -> tuple[float, float, float]:
    try:
        if raw is None:
            return tuple(fallback)
        vals = [float(c) for c in list(raw)[:3]]
        if len(vals) != 3:
            return tuple(fallback)
        if any(v > 1.0 for v in vals):
            vals = [v / 255.0 for v in vals]
        return tuple(max(0.0, min(1.0, v)) for v in vals)
    except Exception:
        return tuple(fallback)


def _layer_color_rgb(layer) -> tuple[float, float, float]:
    colour = None
    if core_layers is not None:
        try:
            colour = core_layers.layer_color(layer)
        except Exception:
            colour = None
    if not colour:
        colour = getattr(layer, "color", None) or DEFAULT_COLOR
    return _clean_rgb(colour)


def _weight_map(scene) -> dict[str, float]:
    result = {}
    for layer in _get_layers(scene):
        name = _layer_name(layer)
        if not name:
            continue
        lw = getattr(layer, "lineweight", None)
        result[name] = float(lw) if lw and float(lw) > 0 else DEFAULT_LINEWEIGHT_MM
    return result


def _color_map(scene) -> dict[str, tuple[float, float, float]]:
    result = {}
    for layer in _get_layers(scene):
        name = _layer_name(layer)
        if name:
            result[name] = _layer_color_rgb(layer)
    return result


def _linetype_map(scene) -> dict[str, str]:
    result = {}
    for layer in _get_layers(scene):
        name = _layer_name(layer)
        if not name:
            continue
        raw = str(getattr(layer, "linetype", "") or "").strip().upper()
        raw = raw.replace("-", "_").replace(" ", "_")
        result[name] = _LINETYPE_ALIASES.get(raw, "SOLID")
    return result


# ---------- vector / transform helpers ----------
def _identity():
    return QMatrix4x4()


def _as_qvec(value) -> QVector3D:
    if isinstance(value, QVector3D):
        return QVector3D(value)
    pos = value
    for attr in ("position", "pos", "p"):
        if hasattr(value, attr):
            pos = getattr(value, attr)
            break
    if callable(pos):
        try:
            pos = pos()
        except Exception:
            pass
    if hasattr(pos, "x"):
        cx = pos.x() if callable(pos.x) else pos.x
        cy = pos.y() if callable(pos.y) else pos.y
        raw_z = getattr(pos, "z", 0.0)
        cz = raw_z() if callable(raw_z) else raw_z
        return QVector3D(float(cx), float(cy), float(cz))
    return QVector3D(
        float(pos[0]),
        float(pos[1]),
        float(pos[2]) if len(pos) > 2 else 0.0,
    )


def _map_point(matrix: QMatrix4x4, value) -> QVector3D:
    return matrix.map(_as_qvec(value))


def _unit(vec: QVector3D) -> QVector3D | None:
    length = vec.length()
    if length <= 1e-12:
        return None
    return vec / length


def _pt_key(pt: QVector3D, ndigits: int = 7) -> tuple[float, float, float]:
    return (round(float(pt.x()), ndigits),
            round(float(pt.y()), ndigits),
            round(float(pt.z()), ndigits))


def _edge_ends(edge):
    v0 = getattr(edge, "v0", None)
    v1 = getattr(edge, "v1", None)
    if v0 is not None and v1 is not None:
        return v0, v1
    a = getattr(edge, "a", None)
    b = getattr(edge, "b", None)
    if a is not None and b is not None:
        return a, b
    verts = getattr(edge, "vertices", None)
    if callable(verts):
        try:
            verts = verts()
        except Exception:
            verts = None
    if verts and len(verts) >= 2:
        return verts[0], verts[1]
    return None, None


def _edge_is_soft(edge) -> bool:
    for attr in ("soft", "smooth", "soften"):
        if getattr(edge, attr, False):
            return True
    attrs = getattr(edge, "attrs", None)
    if isinstance(attrs, dict):
        for key in ("soft", "smooth", "soften"):
            if attrs.get(key):
                return True
    return False


def _edge_is_hidden(edge) -> bool:
    if getattr(edge, "hidden", False):
        return True
    attrs = getattr(edge, "attrs", None)
    if isinstance(attrs, dict) and attrs.get("hidden"):
        return True
    return False


def _walk_group(group, matrix=None, parent_layer=None):
    mat = QMatrix4x4(matrix) if matrix is not None else _identity()
    xform = getattr(group, "xform", None)
    if xform is not None:
        mat = mat * xform
    raw_layer = getattr(group, "layer", None)
    layer = _layer_name(raw_layer) or parent_layer
    yield group, mat, layer
    for child in list(getattr(group, "children", None) or []):
        yield from _walk_group(child, mat, layer)


def _mesh_locations(scene) -> list[dict]:
    locations = []
    seen = set()
    for root_name in ("loose_mesh", "mesh"):
        mesh = getattr(scene, root_name, None)
        if mesh is not None and id(mesh) not in seen:
            seen.add(id(mesh))
            locations.append({
                "mesh": mesh,
                "matrix": _identity(),
                "layer": None,
            })
    for group in list(getattr(scene, "groups", None) or []):
        for placed, mat, layer in _walk_group(group):
            mesh = getattr(placed, "mesh", None)
            if mesh is not None:
                locations.append({
                    "mesh": mesh,
                    "matrix": mat,
                    "layer": layer,
                })
    return locations


def _extract_segments_from_items(
    scene,
    items,
    skip_soft: bool = True,
    skip_hidden: bool = True,
    included_layers: set[str] | None = None,
) -> dict[str, list[tuple[QVector3D, QVector3D]]]:
    """Collect deduplicated 3D segments grouped by layer name from items.

    Supports Groups (recursive with world transforms), Faces
    (outer loop + hole loops), and loose or grouped Edges.
    """
    selection = list(items or ())
    if not selection:
        return {}

    mesh_locs = _mesh_locations(scene)
    grouped: dict[str, list[tuple[QVector3D, QVector3D]]] = {}
    seen: set[tuple[str, tuple, tuple]] = set()

    def add_segment(layer_name: str, a: QVector3D, b: QVector3D) -> None:
        if (b - a).length() <= 1e-8:
            return
        lname = layer_name or DEFAULT_LAYER
        if included_layers is not None and lname not in included_layers:
            return
        ka, kb = _pt_key(a), _pt_key(b)
        if ka == kb:
            return
        ek = (lname, ka, kb) if ka <= kb else (lname, kb, ka)
        if ek in seen:
            return
        seen.add(ek)
        grouped.setdefault(lname, []).append((a, b))

    def edge_layer_name(edge, fallback_layer: str | None) -> str:
        raw = getattr(edge, "layer", None)
        name = _layer_name(raw)
        if not name:
            attrs = getattr(edge, "attrs", None)
            if isinstance(attrs, dict) and attrs.get("layer"):
                name = _layer_name(attrs.get("layer"))
        return name or fallback_layer or DEFAULT_LAYER

    def add_edge(edge, matrix: QMatrix4x4, fallback_layer: str | None) -> None:
        if skip_hidden and _edge_is_hidden(edge):
            return
        if skip_soft and _edge_is_soft(edge):
            return
        v0, v1 = _edge_ends(edge)
        if v0 is None or v1 is None:
            return
        a = _map_point(matrix, v0)
        b = _map_point(matrix, v1)
        add_segment(edge_layer_name(edge, fallback_layer), a, b)

    def add_face(face, matrix: QMatrix4x4, fallback_layer: str | None) -> None:
        attrs = getattr(face, "attrs", None) or {}
        flayer = _layer_name(attrs.get("layer")) or fallback_layer or DEFAULT_LAYER
        loops = []
        loop = getattr(face, "loop", None) or getattr(face, "vertices", None)
        if loop:
            loops.append(list(loop))
        for hole in (getattr(face, "hole_loops", None)
                     or getattr(face, "holes", None) or ()):
            if hole:
                loops.append(list(hole))
        for ring in loops:
            pts = [_map_point(matrix, v) for v in ring]
            if len(pts) < 2:
                continue
            for i in range(len(pts)):
                add_segment(flayer, pts[i], pts[(i + 1) % len(pts)])

    def is_group(item) -> bool:
        if Group is not None and isinstance(item, Group):
            return True
        return hasattr(item, "mesh") and hasattr(item, "children")

    def is_edge(item) -> bool:
        if Edge is not None and isinstance(item, Edge):
            return True
        v0, v1 = _edge_ends(item)
        return v0 is not None and v1 is not None and not hasattr(item, "loop")

    def is_face(item) -> bool:
        if Face is not None and isinstance(item, Face):
            return True
        return hasattr(item, "loop") or (
            hasattr(item, "vertices") and hasattr(item, "triangulate")
        )

    for item in selection:
        if is_group(item):
            for placed, mat, glayer in _walk_group(item):
                if getattr(placed, "hidden", False):
                    continue
                mesh = getattr(placed, "mesh", None)
                if mesh is None:
                    continue
                edges = list(getattr(mesh, "edges", None) or [])
                if edges:
                    for edge in edges:
                        add_edge(edge, mat, glayer)
                else:
                    for face in list(getattr(mesh, "faces", None) or []):
                        add_face(face, mat, glayer)
        elif is_edge(item):
            matched = False
            for loc in mesh_locs:
                if item in (getattr(loc["mesh"], "edges", None) or ()):
                    add_edge(item, loc["matrix"], loc["layer"])
                    matched = True
                    break
            if not matched:
                add_edge(item, _identity(), None)
        elif is_face(item):
            matched = False
            for loc in mesh_locs:
                if item in (getattr(loc["mesh"], "faces", None) or ()):
                    add_face(item, loc["matrix"], loc["layer"])
                    matched = True
                    break
            if not matched:
                add_face(item, _identity(), None)

    return grouped


def _extract_segments_from_selection(
    scene,
    skip_soft: bool = True,
    skip_hidden: bool = True,
    included_layers: set[str] | None = None,
) -> dict[str, list[tuple[QVector3D, QVector3D]]]:
    """Collect deduplicated 3D segments from the current scene selection."""
    selection = list(getattr(scene, "selection", None) or [])
    if not selection:
        raise ValueError(
            "Select an object, group, faces, or edges first."
        )
    return _extract_segments_from_items(
        scene,
        selection,
        skip_soft=skip_soft,
        skip_hidden=skip_hidden,
        included_layers=included_layers,
    )


def _is_group_obj(item) -> bool:
    if Group is not None and isinstance(item, Group):
        return True
    return hasattr(item, "mesh") and hasattr(item, "children")


def _ensure_source_id(group) -> str:
    """Ensure a reference Group has a persistent plugin source_id."""
    ext = getattr(group, "ext", None)
    if not isinstance(ext, dict):
        ext = {}
        try:
            group.ext = ext
        except Exception:
            return ""
    meta = ext.get(PLUGIN_KEY)
    if not isinstance(meta, dict):
        meta = {}
        ext[PLUGIN_KEY] = meta
    sid = str(meta.get("source_id") or "").strip()
    if not sid:
        sid = uuid.uuid4().hex
        meta["source_id"] = sid
    return sid


def _find_source_groups(scene, source_ids: list[str]) -> list:
    """Locate live reference Groups in scene matching stored source_ids."""
    wanted = {str(s) for s in (source_ids or ()) if s}
    if not wanted:
        return []
    found = []
    seen = set()
    for grp, _container, _idx in _group_locations(scene):
        meta = (getattr(grp, "ext", None) or {}).get(PLUGIN_KEY)
        if not isinstance(meta, dict):
            continue
        if meta.get("kind") == "lineweights_root":
            continue
        sid = str(meta.get("source_id") or "").strip()
        if sid and sid in wanted and id(grp) not in seen:
            seen.add(id(grp))
            found.append(grp)
    return found


_SRC_ATTR_KEY = f"{PLUGIN_KEY}_src"


def _ensure_geom_source_id(item) -> str:
    """Ensure a loose Edge or Face has a persistent plugin source ID in attrs."""
    attrs = getattr(item, "attrs", None)
    if not isinstance(attrs, dict):
        attrs = {}
        try:
            item.attrs = attrs
        except Exception:
            return ""
    sid = str(attrs.get(_SRC_ATTR_KEY) or "").strip()
    if not sid:
        sid = uuid.uuid4().hex
        attrs[_SRC_ATTR_KEY] = sid
    return sid


def _find_source_geoms(scene, geom_ids: list[str]) -> list:
    """Locate live Edges/Faces in scene matching stored source_geom_ids."""
    wanted = {str(s) for s in (geom_ids or ()) if s}
    if not wanted:
        return []
    found = []
    seen = set()
    for loc in _mesh_locations(scene):
        mesh = loc.get("mesh")
        if mesh is None:
            continue
        for collection in (
            getattr(mesh, "edges", None) or (),
            getattr(mesh, "faces", None) or (),
        ):
            for item in collection:
                attrs = getattr(item, "attrs", None)
                if not isinstance(attrs, dict):
                    continue
                sid = str(attrs.get(_SRC_ATTR_KEY) or "").strip()
                if sid and sid in wanted and id(item) not in seen:
                    seen.add(id(item))
                    found.append(item)
    return found


# ---------- linetype splitting ----------
def _split_linetype_segments(
    start: QVector3D,
    end: QVector3D,
    linetype: str,
    dash_scale: float = 1.0,
) -> list[tuple[QVector3D, QVector3D]]:
    """Split a 3D segment according to a CAD linetype pattern."""
    pattern = _LINETYPE_PATTERNS.get(_LINETYPE_ALIASES.get(
        str(linetype or "SOLID").upper(), "SOLID"), [])
    if not pattern:
        return [(start, end)]
    delta = end - start
    total = delta.length()
    if total <= 1e-9:
        return []
    direction = delta / total
    # Pattern numbers are in mm; convert to metres (model units) * dash_scale.
    scale = max(0.01, float(dash_scale)) * 0.005
    scaled = [v * scale for v in pattern]
    if sum(abs(v) for v in scaled) <= 1e-9:
        return [(start, end)]

    out = []
    pos = 0.0
    idx = 0
    while pos < total - 1e-9:
        step = scaled[idx % len(scaled)]
        idx += 1
        length = abs(step)
        if length <= 1e-9:
            continue
        nxt = min(total, pos + length)
        if step > 0.0 and nxt - pos > 1e-9:
            out.append((start + direction * pos, start + direction * nxt))
        pos = nxt
    return out


# ---------- 3D solid beam / tube geometry ----------
def _set_face_color(face, color: tuple[float, float, float] | None) -> None:
    if face is None:
        return
    if color is None:
        face.attrs.pop("color", None)
    else:
        face.attrs["color"] = list(color)
    face.attrs["back"] = True


def _add_face(mesh, points, color: tuple[float, float, float] | None) -> None:
    face = mesh.add_face(points)
    _set_face_color(face, color)


def _beam_frame(start: QVector3D, end: QVector3D):
    delta = end - start
    axis = _unit(delta)
    if axis is None:
        return None
    up = QVector3D(0.0, 0.0, 1.0)
    side = up - axis * QVector3D.dotProduct(up, axis)
    if side.length() <= 1e-6:
        up = QVector3D(0.0, 1.0, 0.0)
        side = up - axis * QVector3D.dotProduct(up, axis)
    side = _unit(side)
    if side is None:
        return None
    normal = _unit(QVector3D.crossProduct(axis, side))
    if normal is None:
        return None
    return axis, side, normal


def _add_solid_line(
    mesh,
    start: QVector3D,
    end: QVector3D,
    width: float,
    color: tuple[float, float, float] | None,
    profile: str = "square",
    cap_overlap: bool = True,
) -> int:
    """Build one closed, watertight 3D prism representing a line segment.

    Returns the number of faces added.
    """
    if width <= 1e-9:
        return 0
    frame = _beam_frame(start, end)
    if frame is None:
        return 0
    axis, side, normal = frame
    if cap_overlap:
        ext = axis * (width * 0.5)
        start = start - ext
        end = end + ext

    if profile == "hex":
        sides = 6
        radius = width * 0.5
        angles = [2.0 * math.pi * i / sides for i in range(sides)]
    elif profile == "oct":
        sides = 8
        radius = width * 0.5
        angles = [2.0 * math.pi * i / sides for i in range(sides)]
    else:
        # Square box beam (6 faces) matching dimensions_3d.py convention.
        sides = 4
        radius = width * 0.5
        half_s = side * radius
        half_n = normal * radius
        ring_a = [
            start - half_s - half_n,
            start + half_s - half_n,
            start + half_s + half_n,
            start - half_s + half_n,
        ]
        ring_b = [
            end - half_s - half_n,
            end + half_s - half_n,
            end + half_s + half_n,
            end - half_s + half_n,
        ]
        _add_face(mesh, [ring_a[0], ring_a[3], ring_a[2], ring_a[1]], color)
        _add_face(mesh, [ring_b[0], ring_b[1], ring_b[2], ring_b[3]], color)
        for i in range(4):
            j = (i + 1) % 4
            _add_face(mesh, [ring_a[i], ring_a[j], ring_b[j], ring_b[i]], color)
        return 6

    ring_a = [
        start + side * (radius * math.cos(a)) + normal * (radius * math.sin(a))
        for a in angles
    ]
    ring_b = [
        end + side * (radius * math.cos(a)) + normal * (radius * math.sin(a))
        for a in angles
    ]
    _add_face(mesh, list(reversed(ring_a)), color)
    _add_face(mesh, list(ring_b), color)
    for i in range(sides):
        j = (i + 1) % sides
        _add_face(mesh, [ring_a[i], ring_a[j], ring_b[j], ring_b[i]], color)
    return sides + 2


def _build_lineweights_group(
    grouped_segments: dict[str, list[tuple[QVector3D, QVector3D]]],
    weights_mm: dict[str, float],
    colors_rgb: dict[str, tuple[float, float, float]],
    linetypes: dict[str, str],
    options: dict,
    source_name: str = "Selection",
    source_ids: list[str] | None = None,
    source_geom_ids: list[str] | None = None,
    included_layers: set[str] | None = None,
):
    """Build a parent Group containing one child Group per extracted layer."""
    use_layer_colors = bool(options.get("use_layer_colors", True))
    custom_color = _clean_rgb(options.get("custom_color", DEFAULT_COLOR))
    profile = str(options.get("profile", "square"))
    thickness_scale = max(0.01, float(options.get("thickness_scale", DEFAULT_THICKNESS_SCALE)))
    dash_scale = max(0.01, float(options.get("dash_scale", 1.0)))
    cap_overlap = bool(options.get("cap_overlap", True))

    children = []
    total_segments = 0
    total_faces = 0
    serialized_layers = {}

    for layer_name in sorted(grouped_segments.keys()):
        segs = grouped_segments[layer_name]
        if not segs:
            continue
        lw_mm = float(weights_mm.get(layer_name, DEFAULT_LINEWEIGHT_MM))
        width = max(1e-5, (lw_mm / 1000.0) * thickness_scale)
        color = _clean_rgb(colors_rgb.get(layer_name, DEFAULT_COLOR)) if use_layer_colors else custom_color
        ltype = _LINETYPE_ALIASES.get(str(linetypes.get(layer_name, "SOLID")).upper(), "SOLID")

        mesh = Mesh()
        seg_count = 0
        face_count = 0
        serialized_segs = []
        for a, b in segs:
            serialized_segs.append([
                [float(a.x()), float(a.y()), float(a.z())],
                [float(b.x()), float(b.y()), float(b.z())],
            ])
            pieces = _split_linetype_segments(a, b, ltype, dash_scale=dash_scale)
            for p0, p1 in pieces:
                added = _add_solid_line(
                    mesh, p0, p1, width, color,
                    profile=profile, cap_overlap=cap_overlap,
                )
                if added > 0:
                    seg_count += 1
                    face_count += added

        if face_count <= 0:
            continue

        child = Group(mesh, name=f"3D LW: {layer_name} ({lw_mm:.2f} mm)"[:60])
        child.layer = None if layer_name == DEFAULT_LAYER else layer_name
        child.ext = {
            PLUGIN_KEY: {
                "version": STATE_VERSION,
                "layer": layer_name,
                "lineweight_mm": lw_mm,
                "linetype": ltype,
                "color": list(color),
            }
        }
        children.append(child)
        total_segments += seg_count
        total_faces += face_count
        serialized_layers[layer_name] = serialized_segs

    if not children:
        raise ValueError("No valid 3D line segments could be built from the selection.")

    parent_mesh = Mesh()
    parent = Group(parent_mesh, name=f"3D Lineweights ({source_name})"[:60])
    parent.children = children
    parent.ext = {
        PLUGIN_KEY: {
            "version": STATE_VERSION,
            "kind": "lineweights_root",
            "source_name": source_name,
            "source_ids": list(source_ids or ()),
            "source_geom_ids": list(source_geom_ids or ()),
            "included_layers": sorted(included_layers) if included_layers is not None else None,
            "layers": serialized_layers,
            "options": {
                "use_layer_colors": use_layer_colors,
                "custom_color": list(custom_color),
                "profile": profile,
                "thickness_scale": thickness_scale,
                "dash_scale": dash_scale,
                "skip_soft": bool(options.get("skip_soft", True)),
                "skip_hidden": bool(options.get("skip_hidden", True)),
                "cap_overlap": cap_overlap,
            },
        }
    }
    return parent, total_segments, total_faces, len(children)


# ---------- undoable commands ----------
class _ReplaceGroupsCommand(Command):
    """Undoable insertion or replacement of generated 3D lineweight groups."""

    def __init__(self, scene, replacements: list[tuple], additions: list):
        self._replacements = replacements
        self._additions = additions
        self._selection = list(getattr(scene, "selection", ()) or ())

    @staticmethod
    def _bump(scene) -> None:
        scene.version = getattr(scene, "version", 0) + 1

    def do(self, scene) -> None:
        for parent, old, new, index in self._replacements:
            if old in parent:
                parent.remove(old)
            parent.insert(min(index, len(parent)), new)
        scene.groups.extend(self._additions)
        scene.selection.clear()
        for _parent, _old, new, _index in self._replacements:
            scene.selection.add(new)
        for group in self._additions:
            scene.selection.add(group)
        self._bump(scene)

    def undo(self, scene) -> None:
        for group in self._additions:
            if group in scene.groups:
                scene.groups.remove(group)
        for parent, old, new, index in self._replacements:
            if new in parent:
                parent.remove(new)
            parent.insert(min(index, len(parent)), old)
        scene.selection.clear()
        for item in self._selection:
            scene.selection.add(item)
        self._bump(scene)


def _execute(viewport, command) -> None:
    viewport.history.execute(command)
    err = getattr(viewport.history, "last_error", None)
    if err:
        raise RuntimeError(err)
    notify = getattr(viewport, "notify_scene_changed", None)
    if callable(notify):
        notify()
    viewport.update()


def _group_locations(scene):
    def walk(container):
        for idx, grp in enumerate(list(container)):
            yield grp, container, idx
            children = getattr(grp, "children", None)
            if isinstance(children, list):
                yield from walk(children)
    groups = getattr(scene, "groups", None)
    if isinstance(groups, list):
        yield from walk(groups)


def _selection_label(scene) -> str:
    sel = list(getattr(scene, "selection", None) or ())
    if len(sel) == 1:
        name = str(getattr(sel[0], "name", "") or "").strip()
        if name:
            return name
    return f"{len(sel)} items" if len(sel) > 1 else "Selection"


def extract_3d_lineweights(
    app,
    viewport=None,
    options: dict | None = None,
    weights_override: dict[str, float] | None = None,
    colors_override: dict[str, tuple[float, float, float]] | None = None,
    included_layers: set[str] | None = None,
):
    """Extract selected geometry into exportable 3D lineweight face groups."""
    vp = _active_viewport(app, viewport)
    scene = _viewport_scene(vp)
    if scene is None:
        raise ValueError("No active scene found.")
    opts = dict(options or {})
    grouped = _extract_segments_from_selection(
        scene,
        skip_soft=bool(opts.get("skip_soft", True)),
        skip_hidden=bool(opts.get("skip_hidden", True)),
        included_layers=included_layers,
    )
    if not grouped:
        raise ValueError(
            "No edges matched the selected layers and filters."
        )
    weights = _weight_map(scene)
    if weights_override:
        weights.update(weights_override)
    colors = _color_map(scene)
    if colors_override:
        colors.update(colors_override)
    linetypes = _linetype_map(scene)

    source_ids = []
    source_geom_ids = []
    for item in list(getattr(scene, "selection", None) or ()):
        if _is_group_obj(item):
            item_meta = (getattr(item, "ext", None) or {}).get(PLUGIN_KEY)
            if isinstance(item_meta, dict) and item_meta.get("kind") == "lineweights_root":
                continue
            sid = _ensure_source_id(item)
            if sid and sid not in source_ids:
                source_ids.append(sid)
        elif hasattr(item, "attrs"):
            gsid = _ensure_geom_source_id(item)
            if gsid and gsid not in source_geom_ids:
                source_geom_ids.append(gsid)

    parent, seg_count, face_count, layer_count = _build_lineweights_group(
        grouped, weights, colors, linetypes, opts,
        source_name=_selection_label(scene),
        source_ids=source_ids,
        source_geom_ids=source_geom_ids,
        included_layers=included_layers,
    )
    _execute(vp, _ReplaceGroupsCommand(scene, [], [parent]))
    return parent, seg_count, face_count, layer_count


def update_selected_3d_lineweights(
    app,
    viewport=None,
    options: dict | None = None,
    weights_override: dict[str, float] | None = None,
    colors_override: dict[str, tuple[float, float, float]] | None = None,
    included_layers: set[str] | None = None,
):
    """Rebuild selected generated 3D Lineweights groups using current settings.

    When the original reference Group(s) still exist in the scene (matched via
    persistent ``source_id``), geometry is re-extracted live so edits, moves,
    rotations, scales, and layer changes on the reference object are tracked.
    Falls back to the stored segment snapshot if the source was deleted or came
    from loose edges/faces.
    """
    vp = _active_viewport(app, viewport)
    scene = _viewport_scene(vp)
    if scene is None:
        raise ValueError("No active scene found.")
    selection = set(id(item) for item in list(getattr(scene, "selection", None) or ()))
    if not selection:
        raise ValueError("Select a generated '3D Lineweights' group to update.")

    weights = _weight_map(scene)
    if weights_override:
        weights.update(weights_override)
    colors = _color_map(scene)
    if colors_override:
        colors.update(colors_override)
    linetypes = _linetype_map(scene)
    opts = dict(options or {})

    # Build index of all lineweights_root groups and locate targets from:
    # (1) selected lineweights_root directly,
    # (2) selected child layer group ("3D LW: ...") inside a lineweights_root,
    # (3) selected reference group linked via source_id.
    root_entries = []
    selected_source_ids = set()
    selected_geom_ids = set()
    for item in list(getattr(scene, "selection", None) or ()):
        if not _is_group_obj(item):
            attrs = getattr(item, "attrs", None)
            if isinstance(attrs, dict):
                gsid = str(attrs.get(_SRC_ATTR_KEY) or "").strip()
                if gsid:
                    selected_geom_ids.add(gsid)
    for grp, container, idx in _group_locations(scene):
        data = (getattr(grp, "ext", None) or {}).get(PLUGIN_KEY)
        if isinstance(data, dict) and data.get("kind") == "lineweights_root":
            root_entries.append((grp, container, idx, data))
        elif id(grp) in selection and isinstance(data, dict):
            sid = str(data.get("source_id") or "").strip()
            if sid:
                selected_source_ids.add(sid)

    targets = []
    seen_targets = set()
    for grp, container, idx, data in root_entries:
        matched = id(grp) in selection
        if not matched:
            for ch in (getattr(grp, "children", None) or ()):
                if id(ch) in selection:
                    matched = True
                    break
        if not matched and selected_source_ids:
            stored_sids = {str(s) for s in (data.get("source_ids") or ()) if s}
            if stored_sids & selected_source_ids:
                matched = True
        if not matched and selected_geom_ids:
            stored_gids = {str(s) for s in (data.get("source_geom_ids") or ()) if s}
            if stored_gids & selected_geom_ids:
                matched = True
        if matched and id(grp) not in seen_targets:
            seen_targets.add(id(grp))
            targets.append((grp, container, idx, data))

    replacements = []
    totals = [0, 0, 0]
    live_count = 0
    for grp, container, idx, data in targets:

        stored_source_ids = list(data.get("source_ids") or ())
        stored_geom_ids = list(data.get("source_geom_ids") or ())
        stored_layers = data.get("included_layers")
        effective_layers = (
            set(included_layers)
            if included_layers is not None
            else (set(stored_layers) if isinstance(stored_layers, list) else None)
        )
        stored_opts = data.get("options") if isinstance(data.get("options"), dict) else {}
        skip_soft = bool(opts.get("skip_soft", stored_opts.get("skip_soft", True)))
        skip_hidden = bool(opts.get("skip_hidden", stored_opts.get("skip_hidden", True)))

        grouped = {}
        source_items = []
        source_items.extend(_find_source_groups(scene, stored_source_ids))
        source_items.extend(_find_source_geoms(scene, stored_geom_ids))
        if source_items:
            live_grouped = _extract_segments_from_items(
                scene,
                source_items,
                skip_soft=skip_soft,
                skip_hidden=skip_hidden,
                included_layers=effective_layers,
            )
            if live_grouped:
                grouped = live_grouped
                live_count += 1

        if not grouped:
            raw_layers = data.get("layers") or {}
            for lname, seg_list in raw_layers.items():
                if effective_layers is not None and str(lname) not in effective_layers:
                    continue
                pts_list = []
                for pair in seg_list:
                    if len(pair) == 2 and len(pair[0]) == 3 and len(pair[1]) == 3:
                        pts_list.append((
                            QVector3D(float(pair[0][0]), float(pair[0][1]), float(pair[0][2])),
                            QVector3D(float(pair[1][0]), float(pair[1][1]), float(pair[1][2])),
                        ))
                if pts_list:
                    grouped[str(lname)] = pts_list

        if not grouped:
            continue
        merged_opts = dict(stored_opts)
        merged_opts.update(opts)
        updated, sc, fc, lc = _build_lineweights_group(
            grouped, weights, colors, linetypes, merged_opts,
            source_name=str(data.get("source_name") or "Updated"),
            source_ids=stored_source_ids,
            source_geom_ids=stored_geom_ids,
            included_layers=effective_layers,
        )
        replacements.append((container, grp, updated, idx))
        totals[0] += sc
        totals[1] += fc
        totals[2] += lc

    if not replacements:
        raise ValueError(
            "No generated '3D Lineweights' group (or linked reference group) is selected."
        )
    _execute(vp, _ReplaceGroupsCommand(scene, replacements, []))
    return len(replacements), totals[0], totals[1], totals[2], live_count


# ---------- side-tray panel ----------
class Lineweights3DPanel(QWidget):
    def __init__(self, app=None, viewport=None):
        super().__init__()
        self._app = app
        self._viewport = viewport
        self._bound_scene = None
        self._building = False
        self._loading_state = False

        self.use_layer_colors = True
        self.custom_color = DEFAULT_COLOR
        self.profile = "square"
        self.thickness_scale = DEFAULT_THICKNESS_SCALE
        self.dash_scale = 1.0
        self.skip_soft = True
        self.skip_hidden = True
        self.cap_overlap = True

        self._excluded_layers: set[str] = set()
        self._layer_colors: dict[str, tuple[float, float, float]] = {}
        self._layer_weights: dict[str, float] = {}

        self._build()
        self.refresh()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._follow_view)
        self._timer.start(400)

    def _scene(self):
        vp = _active_viewport(self._app, self._viewport)
        if vp is not None:
            self._viewport = vp
        return _viewport_scene(vp)

    def _build(self) -> None:
        self.setWindowTitle(PLUGIN_NAME)
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        self._status = QLabel(
            "Select an object, group, faces, or lines, then click "
            "Extract 3D Lineweights."
        )
        self._status.setWordWrap(True)
        self._status.setStyleSheet("font-weight: bold;")
        root.addWidget(self._status)

        top = QHBoxLayout()
        self._chk_use_colors = QCheckBox("Use Layer Colors")
        self._chk_use_colors.setChecked(self.use_layer_colors)
        self._chk_use_colors.toggled.connect(self._on_use_colors)
        top.addWidget(self._chk_use_colors)
        self._btn_custom_color = QPushButton("Line color")
        self._btn_custom_color.setEnabled(not self.use_layer_colors)
        self._btn_custom_color.clicked.connect(self._pick_custom_color)
        top.addWidget(self._btn_custom_color)
        top.addStretch(1)
        btn_ref = QPushButton("Refresh")
        btn_ref.clicked.connect(self.refresh)
        top.addWidget(btn_ref)
        root.addLayout(top)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(
            ["Extract", "Layer", "Color", "Lineweight (mm)"]
        )
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QTableWidget.SelectRows)
        root.addWidget(self._table)

        prow = QHBoxLayout()
        prow.addWidget(QLabel("Apply to selected:"))
        self._combo_preset = QComboBox()
        for w in STANDARD_WEIGHTS_MM:
            self._combo_preset.addItem(f"{w:.2f} mm", w)
        self._combo_preset.setCurrentText("0.25 mm")
        prow.addWidget(self._combo_preset)
        btn_set = QPushButton("Set")
        btn_set.clicked.connect(self._apply_preset)
        prow.addWidget(btn_set)
        root.addLayout(prow)

        form = QFormLayout()
        self._combo_profile = QComboBox()
        for label, value in PROFILES:
            self._combo_profile.addItem(label, value)
        self._combo_profile.currentIndexChanged.connect(self._on_profile)
        form.addRow("3D profile", self._combo_profile)

        self._spin_scale = QDoubleSpinBox()
        self._spin_scale.setRange(0.1, 500.0)
        self._spin_scale.setSingleStep(1.0)
        self._spin_scale.setDecimals(2)
        self._spin_scale.setValue(self.thickness_scale)
        self._spin_scale.setToolTip(
            "Multiplier converting layer lineweight (mm) to 3D thickness "
            "in model units (10.0 makes 0.25 mm -> 0.0025 m)."
        )
        self._spin_scale.valueChanged.connect(self._on_scale)
        form.addRow("Thickness scale (x)", self._spin_scale)

        self._spin_dash = QDoubleSpinBox()
        self._spin_dash.setRange(0.05, 50.0)
        self._spin_dash.setSingleStep(0.1)
        self._spin_dash.setDecimals(2)
        self._spin_dash.setValue(self.dash_scale)
        self._spin_dash.valueChanged.connect(self._on_dash)
        form.addRow("Dash scale", self._spin_dash)
        root.addLayout(form)

        flags = QHBoxLayout()
        self._chk_skip_soft = QCheckBox("Skip soft/smooth")
        self._chk_skip_soft.setChecked(self.skip_soft)
        self._chk_skip_soft.toggled.connect(self._on_skip_soft)
        flags.addWidget(self._chk_skip_soft)
        self._chk_skip_hidden = QCheckBox("Skip hidden")
        self._chk_skip_hidden.setChecked(self.skip_hidden)
        self._chk_skip_hidden.toggled.connect(self._on_skip_hidden)
        flags.addWidget(self._chk_skip_hidden)
        self._chk_cap = QCheckBox("Cap corners")
        self._chk_cap.setChecked(self.cap_overlap)
        self._chk_cap.toggled.connect(self._on_cap)
        flags.addWidget(self._chk_cap)
        root.addLayout(flags)

        self._btn_extract = QPushButton("Extract 3D Lineweights")
        self._btn_extract.setMinimumHeight(34)
        self._btn_extract.setStyleSheet("font-size: 14px; font-weight: bold; padding: 6px;")
        self._btn_extract.clicked.connect(self._on_extract)
        root.addWidget(self._btn_extract)

        self._btn_update = QPushButton("Update selected 3D Lineweights")
        self._btn_update.clicked.connect(self._on_update)
        root.addWidget(self._btn_update)

    # ---------- state persistence ----------
    def _store_state(self, scene=None) -> None:
        scene = scene if scene is not None else self._scene()
        if scene is None:
            return
        try:
            data = getattr(scene, "plugin_data", None)
            if not isinstance(data, dict):
                data = {}
                scene.plugin_data = data
            state = {
                "version": STATE_VERSION,
                "use_layer_colors": bool(self.use_layer_colors),
                "custom_color": list(self.custom_color),
                "profile": str(self.profile),
                "thickness_scale": float(self.thickness_scale),
                "dash_scale": float(self.dash_scale),
                "skip_soft": bool(self.skip_soft),
                "skip_hidden": bool(self.skip_hidden),
                "cap_overlap": bool(self.cap_overlap),
                "excluded_layers": sorted(self._excluded_layers),
                "layer_colors": {
                    str(k): list(v) for k, v in self._layer_colors.items()
                },
                "layer_weights": {
                    str(k): float(v) for k, v in self._layer_weights.items()
                },
            }
            json.dumps(state)
            data[PLUGIN_KEY] = state
        except Exception:
            log.exception("3D Lineweights: could not save plugin state")

    def _load_state(self, scene) -> None:
        self._loading_state = True
        try:
            self.use_layer_colors = True
            self.custom_color = DEFAULT_COLOR
            self.profile = "square"
            self.thickness_scale = DEFAULT_THICKNESS_SCALE
            self.dash_scale = 1.0
            self.skip_soft = True
            self.skip_hidden = True
            self.cap_overlap = True
            self._excluded_layers = set()
            self._layer_colors = {}
            self._layer_weights = {}

            raw = None
            data = getattr(scene, "plugin_data", None) if scene is not None else None
            if isinstance(data, dict):
                raw = data.get(PLUGIN_KEY)
            if isinstance(raw, dict):
                self.use_layer_colors = bool(raw.get("use_layer_colors", True))
                self.custom_color = _clean_rgb(raw.get("custom_color", DEFAULT_COLOR))
                self.profile = str(raw.get("profile", "square"))
                try:
                    self.thickness_scale = max(0.1, float(raw.get("thickness_scale", DEFAULT_THICKNESS_SCALE)))
                except Exception:
                    pass
                try:
                    self.dash_scale = max(0.05, float(raw.get("dash_scale", 1.0)))
                except Exception:
                    pass
                self.skip_soft = bool(raw.get("skip_soft", True))
                self.skip_hidden = bool(raw.get("skip_hidden", True))
                self.cap_overlap = bool(raw.get("cap_overlap", True))
                for n in raw.get("excluded_layers") or ():
                    self._excluded_layers.add(str(n))
                for k, v in (raw.get("layer_colors") or {}).items():
                    self._layer_colors[str(k)] = _clean_rgb(v)
                for k, v in (raw.get("layer_weights") or {}).items():
                    try:
                        self._layer_weights[str(k)] = max(0.05, float(v))
                    except Exception:
                        pass

            self._chk_use_colors.setChecked(self.use_layer_colors)
            self._btn_custom_color.setEnabled(not self.use_layer_colors)
            idx = self._combo_profile.findData(self.profile)
            if idx >= 0:
                self._combo_profile.setCurrentIndex(idx)
            self._spin_scale.setValue(self.thickness_scale)
            self._spin_dash.setValue(self.dash_scale)
            self._chk_skip_soft.setChecked(self.skip_soft)
            self._chk_skip_hidden.setChecked(self.skip_hidden)
            self._chk_cap.setChecked(self.cap_overlap)
        finally:
            self._loading_state = False

    def _follow_view(self) -> None:
        scene = self._scene()
        if scene is not self._bound_scene or len(_get_layers(scene)) != self._table.rowCount():
            self.refresh()

    def refresh(self) -> None:
        scene = self._scene()
        if scene is not self._bound_scene:
            self._bound_scene = scene
            self._load_state(scene)
        self._building = True
        try:
            self._table.setRowCount(0)
            for row, layer in enumerate(_get_layers(scene)):
                name = _layer_name(layer) or f"Layer {row}"
                self._table.insertRow(row)

                chk = QCheckBox()
                chk.setChecked(name not in self._excluded_layers)
                chk.toggled.connect(lambda on, n=name: self._on_layer_include(n, on))
                self._table.setCellWidget(row, 0, chk)

                item = QTableWidgetItem(name)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                self._table.setItem(row, 1, item)

                rgb = self._layer_colors.get(name, _layer_color_rgb(layer))
                btn = QPushButton()
                btn.setStyleSheet(
                    "background-color: rgb(%d,%d,%d)"
                    % (int(rgb[0] * 255), int(rgb[1] * 255), int(rgb[2] * 255))
                )
                btn.clicked.connect(
                    lambda _c=False, n=name, b=btn: self._pick_layer_color(n, b)
                )
                self._table.setCellWidget(row, 2, btn)

                raw_lw = self._layer_weights.get(
                    name, getattr(layer, "lineweight", None) or DEFAULT_LINEWEIGHT_MM
                )
                sp = QDoubleSpinBox()
                sp.setRange(0.05, 5.00)
                sp.setSingleStep(0.05)
                sp.setDecimals(2)
                sp.setSuffix(" mm")
                sp.setValue(float(raw_lw))
                sp.valueChanged.connect(lambda v, obj=layer, n=name: self._on_lw(obj, n, v))
                self._table.setCellWidget(row, 3, sp)
        finally:
            self._building = False

    # ---------- UI handlers ----------
    def _on_use_colors(self, on: bool) -> None:
        if self._loading_state:
            return
        self.use_layer_colors = bool(on)
        self._btn_custom_color.setEnabled(not self.use_layer_colors)
        self._store_state()

    def _pick_custom_color(self) -> None:
        chosen = QColorDialog.getColor(
            QColor.fromRgbF(*self.custom_color), self, "Custom line color"
        )
        if chosen.isValid():
            self.custom_color = (chosen.redF(), chosen.greenF(), chosen.blueF())
            self._store_state()

    def _pick_layer_color(self, name: str, btn: QPushButton) -> None:
        current = self._layer_colors.get(name, DEFAULT_COLOR)
        chosen = QColorDialog.getColor(
            QColor.fromRgbF(*current), self, f"Color for {name}"
        )
        if chosen.isValid():
            rgb = (chosen.redF(), chosen.greenF(), chosen.blueF())
            self._layer_colors[name] = rgb
            btn.setStyleSheet(f"background-color: {chosen.name()}")
            self._store_state()

    def _on_layer_include(self, name: str, on: bool) -> None:
        if self._building or self._loading_state:
            return
        if on:
            self._excluded_layers.discard(name)
        else:
            self._excluded_layers.add(name)
        self._store_state()

    def _on_lw(self, obj, name: str, val: float) -> None:
        if self._building or self._loading_state:
            return
        rounded = round(float(val), 3)
        self._layer_weights[name] = rounded
        try:
            obj.lineweight = rounded
        except Exception:
            pass
        self._store_state()

    def _apply_preset(self) -> None:
        w = float(self._combo_preset.currentData())
        rows = {i.row() for i in self._table.selectedIndexes()} or set(
            range(self._table.rowCount())
        )
        for r in rows:
            sp = self._table.cellWidget(r, 3)
            if isinstance(sp, QDoubleSpinBox):
                sp.setValue(w)

    def _on_profile(self, _idx: int) -> None:
        if self._loading_state:
            return
        self.profile = str(self._combo_profile.currentData() or "square")
        self._store_state()

    def _on_scale(self, val: float) -> None:
        if self._loading_state:
            return
        self.thickness_scale = float(val)
        self._store_state()

    def _on_dash(self, val: float) -> None:
        if self._loading_state:
            return
        self.dash_scale = float(val)
        self._store_state()

    def _on_skip_soft(self, on: bool) -> None:
        if self._loading_state:
            return
        self.skip_soft = bool(on)
        self._store_state()

    def _on_skip_hidden(self, on: bool) -> None:
        if self._loading_state:
            return
        self.skip_hidden = bool(on)
        self._store_state()

    def _on_cap(self, on: bool) -> None:
        if self._loading_state:
            return
        self.cap_overlap = bool(on)
        self._store_state()

    def _options(self) -> dict:
        return {
            "use_layer_colors": self.use_layer_colors,
            "custom_color": self.custom_color,
            "profile": self.profile,
            "thickness_scale": self.thickness_scale,
            "dash_scale": self.dash_scale,
            "skip_soft": self.skip_soft,
            "skip_hidden": self.skip_hidden,
            "cap_overlap": self.cap_overlap,
        }

    def _included_layers(self) -> set[str] | None:
        scene = self._scene()
        if scene is None:
            return None
        names = {_layer_name(l) for l in _get_layers(scene) if _layer_name(l)}
        names.add(DEFAULT_LAYER)
        return {n for n in names if n not in self._excluded_layers}

    def _on_extract(self) -> None:
        try:
            _grp, seg_count, face_count, layer_count = extract_3d_lineweights(
                self._app,
                viewport=self._viewport,
                options=self._options(),
                weights_override=dict(self._layer_weights),
                colors_override=dict(self._layer_colors),
                included_layers=self._included_layers(),
            )
            self._status.setText(
                f"Extracted {seg_count} 3D line segment(s) ({face_count} faces) "
                f"across {layer_count} layer(s). Ctrl+Z to undo."
            )
        except Exception as exc:
            log.exception("3D Lineweights extraction failed")
            self._status.setText(str(exc))
            QMessageBox.warning(self, PLUGIN_NAME, str(exc))

    def _on_update(self) -> None:
        try:
            gcount, seg_count, face_count, layer_count, live_count = update_selected_3d_lineweights(
                self._app,
                viewport=self._viewport,
                options=self._options(),
                weights_override=dict(self._layer_weights),
                colors_override=dict(self._layer_colors),
                included_layers=self._included_layers(),
            )
            src_info = (
                f"{live_count} from live reference"
                if live_count == gcount
                else f"{live_count}/{gcount} from live reference"
            )
            self._status.setText(
                f"Updated {gcount} group(s) ({src_info}): {seg_count} 3D line segment(s) "
                f"({face_count} faces) across {layer_count} layer(s)."
            )
        except Exception as exc:
            log.exception("3D Lineweights update failed")
            self._status.setText(str(exc))
            QMessageBox.warning(self, PLUGIN_NAME, str(exc))


# ---------- tool & registration ----------
_APP = None
_PANEL = None


class Lineweights3DTool(Tool):
    name = PLUGIN_NAME
    description = (
        "Extract edges from selected objects, groups, or lines as "
        "exportable 3D solid faces following layer lineweights."
    )
    uses_snap = False
    allow_inferences = False

    def on_activate(self, viewport) -> None:
        if _APP is not None and _PANEL is not None:
            try:
                _APP.show_panel(_PANEL)
            except Exception:
                pass
            try:
                _PANEL._viewport = viewport
                _PANEL.refresh()
            except Exception:
                pass


def setup(app):
    global _APP, _PANEL
    _APP = app
    viewport = _resolved(getattr(app, "viewport", None))
    panel = Lineweights3DPanel(app=app, viewport=viewport)
    _PANEL = panel
    dock = None
    for attempt in (
        lambda: app.add_panel(PLUGIN_NAME, panel, name=PLUGIN_KEY),
        lambda: app.add_panel(PLUGIN_NAME, panel),
    ):
        try:
            dock = attempt()
            break
        except Exception:
            continue
    if dock is not None:
        _PANEL = dock
        for attr in ("refresh", "_viewport"):
            try:
                setattr(dock, attr, getattr(panel, attr))
            except Exception:
                pass
    try:
        app.add_menu_action(
            PLUGIN_NAME + "...",
            lambda _c=False, d=_PANEL: app.show_panel(d),
            tip="Extract exportable 3D lineweights from selected geometry.",
        )
    except Exception:
        log.exception("Could not add menu action for %s", PLUGIN_NAME)
    return _PANEL