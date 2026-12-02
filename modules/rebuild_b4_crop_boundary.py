"""
Rebuild the B4 crop boundary from the existing IFC floor mesh and Phase 4 target classification.

- Does NOT read or modify the E57.
- Does NOT rerun IFC geometry extraction.
- Uses mesh element GlobalIds and the user's include_in_target decisions.
- If no classification CSV is supplied, writes a review template and stops safely.
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

try:
    import numpy as np
    from shapely.geometry import Polygon, mapping
    from shapely.ops import unary_union
except ImportError as exc:
    raise SystemExit(
        "Missing dependencies. Run:\n"
        "py -m pip install numpy shapely\n\n"
        f"Details: {exc}"
    )

ID_ALIASES = {
    "global_id", "globalid", "ifc_global_id", "source_global_id",
    "guid", "ifc_guid", "globalid_ifc"
}
INCLUDE_ALIASES = {
    "include_in_target", "includeintarget", "include_target",
    "target_include", "include", "selected_for_target"
}

def norm(value):
    return "".join(ch.lower() for ch in str(value).strip() if ch.isalnum() or ch == "_")

def parse_bool(value):
    s = str(value).strip().lower()
    if s in {"true", "1", "yes", "y", "include", "included", "target"}:
        return True
    if s in {"false", "0", "no", "n", "exclude", "excluded", "non_target"}:
        return False
    return None

def choose_file(title, filetypes):
    return filedialog.askopenfilename(title=title, filetypes=filetypes)

def choose_dir(title):
    return filedialog.askdirectory(title=title)

def load_classification(csv_path):
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("Classification CSV has no header row.")
        fields = reader.fieldnames
        normalized = {norm(x): x for x in fields}
        id_col = next((normalized[x] for x in ID_ALIASES if x in normalized), None)
        include_col = next((normalized[x] for x in INCLUDE_ALIASES if x in normalized), None)
        if not id_col or not include_col:
            raise ValueError(
                "Could not identify required columns.\n"
                f"Detected columns: {fields}\n\n"
                "Required: a Global ID column and an include_in_target column."
            )
        decisions = {}
        rows = list(reader)
        for row in rows:
            gid = str(row.get(id_col, "")).strip()
            val = parse_bool(row.get(include_col, ""))
            if gid and val is not None:
                decisions[gid] = val
        return decisions, fields, len(rows), id_col, include_col

def main():
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)

    messagebox.showinfo(
        "Rebuild B4 crop boundary",
        "Select the existing floor_surface_mesh.npz, then the Phase 4 classification CSV.\n"
        "The E57 is not opened or modified."
    )

    mesh_path = choose_file(
        "Select existing floor_surface_mesh.npz",
        [("NumPy archive", "*.npz"), ("All files", "*.*")]
    )
    if not mesh_path:
        return

    class_path = choose_file(
        "Select Phase 4 classification CSV (include_in_target decisions)",
        [("CSV files", "*.csv"), ("All files", "*.*")]
    )
    if not class_path:
        messagebox.showwarning(
            "Classification required",
            "No classification CSV was selected. To avoid including excluded slabs by mistake, "
            "this tool will not create a boundary from all mesh elements."
        )
        return

    output_dir = choose_dir("Select output folder (e.g. output\\NTU_N1_B4)")
    if not output_dir:
        return

    try:
        decisions, fields, row_count, id_col, include_col = load_classification(class_path)
        with np.load(mesh_path, allow_pickle=True) as data:
            required = {"triangles", "source_global_ids"}
            missing = required - set(data.files)
            if missing:
                raise ValueError(f"Mesh archive is missing fields: {sorted(missing)}")
            triangles = np.asarray(data["triangles"], dtype=np.float64)
            gids = np.asarray(data["source_global_ids"]).astype(str)

        if triangles.ndim != 3 or triangles.shape[1:] != (3, 3):
            raise ValueError(f"Unexpected triangles shape: {triangles.shape}")
        if len(gids) != len(triangles):
            raise ValueError(
                "Mesh source_global_ids length does not match triangle count. "
                "This mesh format may store IDs differently."
            )

        by_gid = {}
        for tri, gid in zip(triangles, gids):
            if decisions.get(gid) is True:
                xy = tri[:, :2]
                poly = Polygon(xy)
                if not poly.is_empty and poly.is_valid and poly.area > 1e-10:
                    by_gid.setdefault(gid, []).append(poly)

        included_gids = sorted(by_gid)
        if not included_gids:
            raise ValueError(
                "No mesh Global IDs were marked include_in_target=True. "
                "Check that the selected CSV belongs to this IFC/project."
            )

        element_geometries = []
        for gid, polys in by_gid.items():
            element_geometries.append(unary_union(polys))
        target_union = unary_union(element_geometries)
        if target_union.is_empty:
            raise ValueError("The resulting target boundary is empty.")

        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        geojson_path = out / "b4_floor_union_geojson.geojson"
        summary_path = out / "b4_floor_union_geojson_summary.json"

        feature = {
            "type": "Feature",
            "properties": {
                "name": "B4 provisional target floor union",
                "source_mesh": str(Path(mesh_path).resolve()),
                "source_classification": str(Path(class_path).resolve()),
                "included_element_count": len(included_gids),
                "coordinate_units": "metres (IFC project coordinates)",
            },
            "geometry": mapping(target_union),
        }
        fc = {"type": "FeatureCollection", "features": [feature]}
        geojson_path.write_text(json.dumps(fc, ensure_ascii=False), encoding="utf-8")

        summary = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "status": "BOUNDARY_REBUILT_REQUIRES_QA",
            "mesh_file": str(Path(mesh_path).resolve()),
            "classification_file": str(Path(class_path).resolve()),
            "classification_rows": row_count,
            "classification_global_id_column": id_col,
            "classification_include_column": include_col,
            "mesh_triangle_count": int(len(triangles)),
            "mesh_unique_global_id_count": int(len(set(gids))),
            "included_element_count": int(len(included_gids)),
            "included_global_ids": included_gids,
            "target_union_area_m2": float(target_union.area),
            "bounds_xy_m": [float(v) for v in target_union.bounds],
            "output_geojson": str(geojson_path.resolve()),
            "limitations": [
                "Boundary is a 2D XY union of the selected upward mesh triangles.",
                "Classification decisions must be checked against the intended target scope.",
                "This does not validate scan-to-IFC registration.",
                "This does not prove unobstructed point-cloud visibility.",
            ],
        }
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

        messagebox.showinfo(
            "Boundary created",
            f"Created:\n{geojson_path}\n\n"
            f"Included elements: {len(included_gids)}\n"
            f"Target union area: {target_union.area:.3f} m²\n\n"
            "Review the summary before using this boundary for E57 cropping."
        )
    except Exception as exc:
        messagebox.showerror("Boundary rebuild failed", str(exc))
        raise

if __name__ == "__main__":
    main()
