from __future__ import annotations

import code
import json
import math
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

import numpy as np
import ifcopenshell
import ifcopenshell.geom


STOREY_NAME = "4TH BASEMENT FLOOR PLAN"
MIN_UPWARD_NORMAL_Z = 0.20
OUTPUT_NAME = "b4_floor_surface_mesh.npz"
SUMMARY_NAME = "ifc_mesh_summary.json"


def choose_file(title: str, filetypes):
    value = filedialog.askopenfilename(title=title, filetypes=filetypes)
    if not value:
        raise RuntimeError(f"No file selected: {title}")
    return Path(value)


def choose_folder(title: str):
    value = filedialog.askdirectory(title=title, mustexist=True)
    if not value:
        raise RuntimeError(f"No folder selected: {title}")
    return Path(value)


def safe_text(value):
    return str(value) if value is not None else ""


def get_storey(model):
    matches = []
    for storey in model.by_type("IfcBuildingStorey"):
        name = safe_text(getattr(storey, "Name", None)).strip()
        if name.casefold() == STOREY_NAME.casefold():
            matches.append(storey)

    if len(matches) != 1:
        available = [
            {
                "entity_id": s.id(),
                "name": safe_text(getattr(s, "Name", None)),
                "long_name": safe_text(getattr(s, "LongName", None)),
            }
            for s in model.by_type("IfcBuildingStorey")
        ]
        raise RuntimeError(
            f"Expected exactly one storey named {STOREY_NAME!r}, "
            f"found {len(matches)}.\nAvailable storeys:\n"
            + json.dumps(available, indent=2)
        )
    return matches[0]


def get_directly_contained_slabs(storey):
    contained = []
    for rel in getattr(storey, "ContainsElements", []) or []:
        for element in getattr(rel, "RelatedElements", []) or []:
            if element.is_a("IfcSlab"):
                contained.append(element)

    # Remove duplicate references while preserving order.
    seen = set()
    unique = []
    for element in contained:
        if element.id() not in seen:
            seen.add(element.id())
            unique.append(element)
    return unique


def make_geom_settings():
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)
    return settings


def extract_triangles(element, settings, min_normal_z):
    """
    Return upward-facing triangles and their source metadata.
    IfcOpenShell geometry vertices are in SI units (metres).
    """
    shape = ifcopenshell.geom.create_shape(settings, element)
    geom = shape.geometry

    verts = np.asarray(geom.verts, dtype=np.float64).reshape((-1, 3))
    faces = np.asarray(geom.faces, dtype=np.int64).reshape((-1, 3))

    if len(verts) == 0 or len(faces) == 0:
        return np.empty((0, 3, 3), dtype=np.float64)

    tri = verts[faces]  # (face_count, 3, 3)

    v1 = tri[:, 1] - tri[:, 0]
    v2 = tri[:, 2] - tri[:, 0]
    cross = np.cross(v1, v2)
    twice_area = np.linalg.norm(cross, axis=1)

    valid_area = twice_area > 1e-12
    normal_z = np.zeros(len(tri), dtype=np.float64)
    normal_z[valid_area] = cross[valid_area, 2] / twice_area[valid_area]

    keep = valid_area & (normal_z >= min_normal_z)
    return tri[keep]


def main():
    root = tk.Tk()
    root.withdraw()

    ifc_path = choose_file(
        "Select N4.ifc",
        [("IFC model", "*.ifc"), ("All files", "*.*")]
    )
    output_dir = choose_folder("Select the project output folder")
    output_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 72)
    print("BIM POINTCLOUD ANALYZER - IFC B4 FLOOR MESH EXPORT")
    print("=" * 72)
    print(f"IFC:              {ifc_path}")
    print(f"Target storey:    {STOREY_NAME}")
    print(f"Normal threshold: {MIN_UPWARD_NORMAL_Z:.2f}")
    print("Opening IFC and creating world-coordinate geometry ...", flush=True)

    started = time.time()
    model = ifcopenshell.open(str(ifc_path))
    storey = get_storey(model)
    slabs = get_directly_contained_slabs(storey)

    print(f"Matched storey entity: #{storey.id()}")
    print(f"Storey elevation:      {getattr(storey, 'Elevation', None)}")
    print(f"Directly contained IfcSlab elements: {len(slabs)}")

    if not slabs:
        raise RuntimeError(
            "No directly contained IfcSlab elements found. "
            "Do not silently substitute a different storey or all slabs."
        )

    settings = make_geom_settings()

    all_triangles = []
    all_entity_ids = []
    all_global_ids = []
    all_names = []
    element_records = []
    failed = []

    for number, element in enumerate(slabs, start=1):
        name = safe_text(getattr(element, "Name", None))
        guid = safe_text(getattr(element, "GlobalId", None))
        print(
            f"[{number}/{len(slabs)}] IFC #{element.id()} "
            f"{name[:65]}",
            flush=True
        )

        try:
            triangles = extract_triangles(
                element, settings, MIN_UPWARD_NORMAL_Z
            )

            if len(triangles):
                all_triangles.append(triangles)
                all_entity_ids.append(
                    np.full(len(triangles), element.id(), dtype=np.int64)
                )
                all_global_ids.append(
                    np.full(len(triangles), guid, dtype=f"<U{max(1, len(guid))}")
                )
                all_names.append(
                    np.full(len(triangles), name, dtype=f"<U{max(1, len(name))}")
                )

            # Surface area from retained upward-facing triangles.
            if len(triangles):
                cross = np.cross(
                    triangles[:, 1] - triangles[:, 0],
                    triangles[:, 2] - triangles[:, 0]
                )
                area = float(np.linalg.norm(cross, axis=1).sum() * 0.5)
                zmin = float(triangles[:, :, 2].min())
                zmax = float(triangles[:, :, 2].max())
            else:
                area, zmin, zmax = 0.0, None, None

            element_records.append({
                "entity_id": int(element.id()),
                "global_id": guid,
                "name": name,
                "ifc_predefined_type": safe_text(
                    getattr(element, "PredefinedType", None)
                ),
                "upward_triangle_count": int(len(triangles)),
                "upward_triangle_area_m2": area,
                "upward_triangle_z_min_m": zmin,
                "upward_triangle_z_max_m": zmax,
            })

        except Exception as exc:
            failed.append({
                "entity_id": int(element.id()),
                "global_id": guid,
                "name": name,
                "error": repr(exc),
            })
            print(f"    GEOMETRY ERROR: {exc}", flush=True)

    if not all_triangles:
        raise RuntimeError(
            "No upward-facing slab triangles were exported. "
            "Check IFC geometry settings and face orientation."
        )

    triangles = np.concatenate(all_triangles, axis=0).astype(
        np.float64, copy=False
    )
    entity_ids = np.concatenate(all_entity_ids)
    global_ids = np.concatenate(all_global_ids)
    names = np.concatenate(all_names)

    # Global mesh summary.
    cross = np.cross(
        triangles[:, 1] - triangles[:, 0],
        triangles[:, 2] - triangles[:, 0]
    )
    areas = np.linalg.norm(cross, axis=1) * 0.5
    z_values = triangles[:, :, 2].reshape(-1)

    mesh_path = output_dir / OUTPUT_NAME
    np.savez_compressed(
        mesh_path,
        triangles=triangles,
        source_entity_ids=entity_ids,
        source_global_ids=global_ids,
        source_names=names,
    )

    elapsed = time.time() - started
    summary = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "source_ifc": str(ifc_path),
        "ifc_schema": getattr(model, "schema", None),
        "target_storey": STOREY_NAME,
        "storey_entity_id": int(storey.id()),
        "storey_elevation_ifc_units": getattr(storey, "Elevation", None),
        "storey_directly_contained_slab_count": len(slabs),
        "geometry_success_count": len(element_records),
        "geometry_failure_count": len(failed),
        "minimum_upward_normal_z": MIN_UPWARD_NORMAL_Z,
        "coordinate_note": (
            "IfcOpenShell geometry was requested with USE_WORLD_COORDS=True. "
            "Vertex coordinates are expected in SI metres. Verify the exported "
            "bounds against the E57 project coordinates before comparison."
        ),
        "triangle_count": int(len(triangles)),
        "upward_triangle_area_sum_m2": float(areas.sum()),
        "xyz_bounds_m": {
            "min": triangles.reshape(-1, 3).min(axis=0).tolist(),
            "max": triangles.reshape(-1, 3).max(axis=0).tolist(),
        },
        "triangle_vertex_z_percentiles_m": {
            "p05": float(np.percentile(z_values, 5)),
            "p50": float(np.percentile(z_values, 50)),
            "p95": float(np.percentile(z_values, 95)),
        },
        "mesh_file": mesh_path.name,
        "mesh_file_size_bytes": mesh_path.stat().st_size,
        "elapsed_seconds": round(elapsed, 2),
        "elements": element_records,
        "failed_elements": failed,
        "status": "MESH_EXPORTED_REQUIRES_COORDINATE_AND_GEOMETRY_QA",
    }

    summary_path = output_dir / SUMMARY_NAME
    summary_path.write_text(
        json.dumps(summary, indent=2, default=str),
        encoding="utf-8"
    )

    print()
    print("=" * 72)
    print("IFC MESH EXPORT COMPLETE")
    print("=" * 72)
    print(f"Storey:              #{storey.id()} {STOREY_NAME}")
    print(f"Contained slabs:     {len(slabs)}")
    print(f"Geometry failures:   {len(failed)}")
    print(f"Upward triangles:    {len(triangles):,}")
    print(f"Upward triangle area:{areas.sum():,.3f} m2")
    print(f"XYZ min:             {summary['xyz_bounds_m']['min']}")
    print(f"XYZ max:             {summary['xyz_bounds_m']['max']}")
    print(f"Mesh:                {mesh_path}")
    print(f"Summary:             {summary_path}")
    print(f"Elapsed:             {elapsed / 60:.1f} minutes")

    if len(slabs) != 75:
        print(
            "\nWARNING: The matched storey contains a different number of "
            "directly contained slabs than the earlier extraction (75). "
            "Check the IFC storey and containment relationships."
        )
    if failed:
        print("\nWARNING: Some slab geometries failed. Review failed_elements.")

    messagebox.showinfo(
        "IFC mesh export complete",
        f"Exported {len(triangles):,} upward-facing triangles "
        f"from {len(slabs)} slabs.\n\n"
        f"Summary:\n{summary_path}"
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        traceback.print_exc()
        try:
            messagebox.showerror("IFC mesh export failed", str(exc))
        except Exception:
            pass
        sys.exit(1)

p = Path("/mnt/data/ifc_b4_surface_mesh.py")
p.write_text(code, encoding="utf-8")
print(f"Created: {p} ({p.stat().st_size:,} bytes)")