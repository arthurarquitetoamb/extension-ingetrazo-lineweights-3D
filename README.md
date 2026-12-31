# 3D Lineweights for IngeTrazo

A single-file IngeTrazo plugin that extracts edges from selected objects, groups (recursively with transforms), faces (including hole loops), or loose lines and converts them into **closed, exportable 3D solid face geometry** grouped by layer.

Because every extracted line is built from real 3D faces (box beams, hexagonal tubes, or octagonal tubes) with outward normals, `color` attributes, and `back=True`, lineweights, colors, and CAD linetypes remain visible at their true thickness in external 3D viewers (GLB, OBJ, STL).

<img width="1600" height="899" alt="descriptive_geometry_3d" src="https://github.com/user-attachments/assets/5569aa2c-216a-4609-a989-d7386846932b" />


## Features

- **Layer-aware extraction**: Automatically groups extracted lines into sub-groups by layer (`3D LW: <layer> (<mm> mm)`) inside a parent `3D Lineweights (<selection>)` group.
- **Standard ISO lineweights**: Editable table with `0.05` to `2.00 mm` presets (default `0.25 mm`, scaled by `10x` to match `0.0025 m` model width), color pickers, and **Set** batch assignment for selected table rows (or all layers when no row is selected).
- **CAD linetypes in 3D**: Supports `SOLID`, `DASHED`, `DOT`, and `DASHDOT` patterns with adjustable dash scale.
- **Solid extrusion profiles**:
  - **Square** (6 faces per segment) — lowest polygon count
  - **Hexagonal** (8 faces per segment) — smoother silhouette
  - **Octagonal** (10 faces per segment) — roundest profile
- **Non-destructive & live-linked**: Keeps the original geometry intact and attaches persistent source IDs to both reference **Groups** (`ext["lineweights_3d"]["source_id"]`) and loose **Edges/Faces** (`attrs["lineweights_3d_src"]`).
- **Smart Update**: Clicking **Update selected 3D Lineweights** works whether you select the generated `3D Lineweights` root group, any child `3D LW: ...` layer group, the linked reference group, or a linked loose edge/face. It re-extracts live edits (moves, rotations, scales, added/removed edges, layer changes) and automatically falls back to the stored snapshot if the source geometry was deleted.
- **Filters & corner overlap**: Skip soft/smoothed or hidden edges, filter which layers to extract, and enable `cap_overlap` for cleaner joints.
- **Full Undo/Redo**: Wrapped in IngeTrazo `Command` history (`Ctrl+Z`).
- **Per-document state**: Panel settings persist inside `scene.plugin_data["lineweights_3d"]`.

## Installation

1. Copy `lineweights_3d.py` into your IngeTrazo plugins folder.
2. Restart IngeTrazo.
3. Open **`Extensions > 3D Lineweights...`**.

## Usage

1. Select an object, group (including nested groups), faces, or loose edges.
2. In the **3D Lineweights** panel, check which layers to extract and adjust **Lineweight (mm)**, **Color**, **Profile**, **Thickness scale**, and **Dash scale**.
3. Use **Refresh** after renaming a layer or changing its color/lineweight/linetype directly in IngeTrazo's native Layers panel.
4. Click **Extract 3D Lineweights** to create the grouped 3D solid lines.
5. After editing the reference object or changing panel settings, select either the generated `3D Lineweights` group (or a child layer group) or the linked reference object/edge and click **Update selected 3D Lineweights**.

## Compatibility

Tested on **IngeTrazo 0.6.6**.

## License

This project is licensed under the **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)**.

Copyright (C) 2026 Contributors.
