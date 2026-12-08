"""
Generic IFC storey floor-surface extractor.

- Selects an IFC file and output folder using dialogs.
- Lists IfcBuildingStorey objects and lets the user choose one.
- Extracts configured IFC element types linked through containment, spatial decomposition, or nesting.
- Creates world-coordinate triangle mesh, element inventory, GeoJSON footprint,
  and a JSON summary.

Coordinates emitted by IfcOpenShell geometry are expected in metres.
Always inspect the summary and geometry QA before using the outputs downstream.
"""

from pathlib import Path
import csv
import json
import math
import os
import tkinter as tk
from tkinter import filedialog, messagebox

import numpy as np
import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.unit

try:
    from shapely.geometry import Polygon, mapping
    from shapely.ops import unary_union
except ImportError as exc:
    raise SystemExit(
        "Shapely is required. Install with: py -m pip install shapely"
    ) from exc


# Defaults are starting points, not a universal definition of floor surfaces.
DEFAULT_ELEMENT_TYPES = ["IfcSlab"]
DEFAULT_MIN_UPWARD_NORMAL_Z = 0.2
WRITE_PER_ELEMENT_FOOTPRINTS = True


def choose_file(title, filetypes):
    configured = os.environ.get("BPA_IFC_PATH")
    if configured:
        return Path(configured)
    root = tk.Tk()
    root.withdraw()
    path = filedialog.askopenfilename(title=title, filetypes=filetypes)
    root.destroy()
    return Path(path) if path else None


def choose_folder(title):
    configured = os.environ.get("BPA_IFC_OUTPUT_DIR")
    if configured:
        return Path(configured)
    root = tk.Tk()
    root.withdraw()
    path = filedialog.askdirectory(title=title)
    root.destroy()
    return Path(path) if path else None


def safe_name(value):
    import re
    value = re.sub(r'[<>:"/\\\\|?*]', "_", str(value or "unnamed"))
    value = re.sub(r"\s+", "_", value.strip())
    return value[:80] or "unnamed"


def get_storeys(model):
    scale = float(ifcopenshell.util.unit.calculate_unit_scale(model))
    rows = []
    for storey in model.by_type("IfcBuildingStorey"):
        elevation = getattr(storey, "Elevation", None)
        rows.append({
            "entity": storey,
            "entity_id": int(storey.id()),
            "global_id": getattr(storey, "GlobalId", ""),
            "name": getattr(storey, "Name", None) or
                    getattr(storey, "LongName", None) or
                    f"IfcBuildingStorey_{storey.id()}",
            "long_name": getattr(storey, "LongName", None),
            "elevation_raw": float(elevation) if elevation is not None else None,
            "elevation_m": float(elevation) * scale if elevation is not None else None,
        })
    rows.sort(key=lambda r: (
        r["elevation_m"] is None,
        r["elevation_m"] if r["elevation_m"] is not None else 0.0,
        r["name"].casefold()
    ))
    return rows, scale


def choose_storey(storeys):
    if not storeys:
        raise RuntimeError("No IfcBuildingStorey entities were found in this IFC.")

    print("\nAvailable IFC storeys:")
    for i, row in enumerate(storeys, start=1):
        elev = row["elevation_m"]
        elev_text = f"{elev:.3f} m" if elev is not None else "elevation unknown"
        print(f"  {i:>2}. {row['name']} | #{row['entity_id']} | {elev_text}")

    configured_index = os.environ.get("BPA_IFC_STOREY_INDEX")
    if configured_index:
        index = int(configured_index)
        if 1 <= index <= len(storeys):
            return storeys[index - 1]
        raise ValueError(f"BPA_IFC_STOREY_INDEX must be between 1 and {len(storeys)}")

    while True:
        raw = input("\nEnter the storey number to extract (or Q to quit): ").strip()
        if raw.lower() == "q":
            return None
        try:
            index = int(raw)
            if 1 <= index <= len(storeys):
                return storeys[index - 1]
        except ValueError:
            pass
        print(f"Please enter a number from 1 to {len(storeys)}, or Q.")


def related_storey_products(storey):
    """Collect products linked to a storey through common IFC spatial relations."""
    products = {}
    visited_spatial = set()
    queue = [storey]

    while queue:
        spatial = queue.pop(0)
        spatial_id = int(spatial.id())
        if spatial_id in visited_spatial:
            continue
        visited_spatial.add(spatial_id)

        for relation in getattr(spatial, "ContainsElements", []) or []:
            for product in getattr(relation, "RelatedElements", []) or []:
                if product.is_a("IfcProduct"):
                    products[int(product.id())] = product

        for attr in ("IsDecomposedBy", "IsNestedBy"):
            for relation in getattr(spatial, attr, []) or []:
                for child in getattr(relation, "RelatedObjects", []) or []:
                    if child.is_a("IfcSpatialElement") or child.is_a("IfcSpatialStructureElement"):
                        queue.append(child)

    # Include product components (for example, decomposed assemblies).
    pending = list(products.values())
    while pending:
        parent = pending.pop()
        for attr in ("IsDecomposedBy", "IsNestedBy"):
            for relation in getattr(parent, attr, []) or []:
                for child in getattr(relation, "RelatedObjects", []) or []:
                    if child.is_a("IfcProduct") and int(child.id()) not in products:
                        products[int(child.id())] = child
                        pending.append(child)

    return list(products.values())


def choose_element_types():
    print("\nIFC element classes to extract.")
    print("Enter comma-separated IFC class names; press Enter for IfcSlab.")
    print("Examples: IfcSlab, IfcStairFlight, IfcRampFlight, IfcBuildingElementProxy")
    raw = os.environ.get("BPA_IFC_ELEMENT_TYPES", "").strip()
    if not raw:
        raw = input("Element classes [IfcSlab]: ").strip()
    selected = [item.strip() for item in raw.split(",") if item.strip()] if raw else DEFAULT_ELEMENT_TYPES[:]
    return list(dict.fromkeys(selected))


def choose_normal_threshold():
    raw = os.environ.get("BPA_IFC_NORMAL_THRESHOLD", "").strip()
    if not raw:
        raw = input(f"Minimum upward-facing normal Z [{DEFAULT_MIN_UPWARD_NORMAL_Z}]: ").strip()
    if not raw:
        return DEFAULT_MIN_UPWARD_NORMAL_Z
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("Normal threshold must be a number between -1 and 1.") from exc
    if not -1.0 <= value <= 1.0:
        raise ValueError("Normal threshold must be between -1 and 1.")
    return value


def create_geom_settings():
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True) # type: ignore
    return settings


def extract_product_triangles(product, settings, min_normal_z):
    shape = ifcopenshell.geom.create_shape(settings, product)
    geom = shape.geometry # type: ignore

    vertices = np.asarray(geom.verts, dtype=np.float64).reshape((-1, 3)) # type: ignore
    faces = np.asarray(geom.faces, dtype=np.int64).reshape((-1, 3)) # type: ignore

    if len(vertices) == 0 or len(faces) == 0:
        return np.empty((0, 3, 3), dtype=np.float64), 0, 0

    all_triangles = vertices[faces]
    edge1 = all_triangles[:, 1] - all_triangles[:, 0]
    edge2 = all_triangles[:, 2] - all_triangles[:, 0]
    cross = np.cross(edge1, edge2)
    lengths = np.linalg.norm(cross, axis=1)

    valid = lengths > 1e-12
    normals_z = np.zeros(len(faces), dtype=np.float64)
    normals_z[valid] = cross[valid, 2] / lengths[valid]

    upward = valid & (normals_z >= min_normal_z)
    selected = all_triangles[upward]
    return selected, int(len(faces) - np.count_nonzero(valid)), int(np.count_nonzero(valid & ~upward))


def triangle_area_3d(triangles):
    if len(triangles) == 0:
        return 0.0
    cross = np.cross(
        triangles[:, 1] - triangles[:, 0],
        triangles[:, 2] - triangles[:, 0]
    )
    return float(0.5 * np.linalg.norm(cross, axis=1).sum())


def triangle_area_xy(triangles):
    if len(triangles) == 0:
        return 0.0
    p = triangles[:, :, :2]
    cross_z = (
        (p[:, 1, 0] - p[:, 0, 0]) * (p[:, 2, 1] - p[:, 0, 1])
        - (p[:, 1, 1] - p[:, 0, 1]) * (p[:, 2, 0] - p[:, 0, 0])
    )
    return float(0.5 * np.abs(cross_z).sum())


def polygons_from_triangles(triangles):
    polygons = []
    for tri in triangles:
        coords = [(float(p[0]), float(p[1])) for p in tri]
        try:
            polygon = Polygon(coords)
            if not polygon.is_empty and polygon.area > 1e-12:
                if not polygon.is_valid:
                    polygon = polygon.buffer(0)
                if not polygon.is_empty:
                    polygons.append(polygon)
        except Exception:
            continue
    if not polygons:
        return None
    result = unary_union(polygons)
    if not result.is_valid:
        result = result.buffer(0)
    return result


def write_geojson(path, features, metadata):
    document = {
        "type": "FeatureCollection",
        "name": path.stem,
        "properties": metadata,
        "features": features
    }
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")


def main():
    print("=" * 72)
    print("BIM Point Cloud Analyzer | Phase 2 - Generic IFC Extraction")
    print("=" * 72)

    ifc_path = choose_file("Select IFC model", [("IFC files", "*.ifc"), ("All files", "*.*")])
    if not ifc_path:
        print("Cancelled: no IFC selected.")
        return

    output_dir = choose_folder("Select output folder for IFC extraction")
    if not output_dir:
        print("Cancelled: no output folder selected.")
        return
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"\nOpening: {ifc_path}")
    model = ifcopenshell.open(str(ifc_path))
    storeys, unit_scale = get_storeys(model)
    selected_storey = choose_storey(storeys)
    if selected_storey is None:
        print("Cancelled.")
        return

    print(f"\nSelected storey: {selected_storey['name']} (#{selected_storey['entity_id']})")
    print(f"IFC schema: {model.schema}")
    print(f"IFC length unit scale to metres: {unit_scale}")

    element_types = choose_element_types()
    min_upward_normal_z = choose_normal_threshold()

    related = related_storey_products(selected_storey["entity"])
    candidates = [
        p for p in related
        if any(p.is_a(type_name) for type_name in element_types)
    ]

    if not candidates:
        available = sorted({p.is_a() for p in related})
        raise RuntimeError(
            "No elements matched the selected IFC classes. "
            f"Related products: {len(related)}. Available classes: {available[:40]}"
        )

    print(f"Related products found: {len(related)}")
    print(f"Candidate elements ({', '.join(element_types)}): {len(candidates)}")
    print(f"Minimum upward normal Z: {min_upward_normal_z}")

    settings = create_geom_settings()
    all_triangles = []
    source_entity_ids = []
    source_global_ids = []
    source_names = []
    source_types = []
    inventory_rows = []
    geojson_features = []

    geometry_success = 0
    geometry_failure = 0
    degenerate_total = 0
    non_upward_total = 0

    for number, product in enumerate(candidates, start=1):
        entity_id = int(product.id())
        global_id = getattr(product, "GlobalId", "") or f"ENTITY_{entity_id}"
        name = getattr(product, "Name", None) or f"{product.is_a()}_{entity_id}"
        ifc_type = product.is_a()

        print(f"[{number}/{len(candidates)}] {name} ({ifc_type}, #{entity_id})")

        try:
            triangles, degenerate_count, non_upward_count = extract_product_triangles(
                product, settings, min_upward_normal_z
            )
            degenerate_total += degenerate_count
            non_upward_total += non_upward_count

            if len(triangles) == 0:
                inventory_rows.append({
                    "entity_id": entity_id,
                    "global_id": global_id,
                    "name": name,
                    "ifc_type": ifc_type,
                    "geometry_status": "NO_UPWARD_TRIANGLES",
                    "triangle_count": 0,
                    "area_3d_m2": 0.0,
                    "projected_area_xy_m2": 0.0,
                    "min_z_m": None,
                    "max_z_m": None,
                    "mean_z_m": None,
                    "degenerate_triangle_count": degenerate_count,
                    "non_upward_triangle_count": non_upward_count,
                })
                continue

            geometry_success += 1
            all_triangles.append(triangles)
            source_entity_ids.extend([entity_id] * len(triangles))
            source_global_ids.extend([global_id] * len(triangles))
            source_names.extend([name] * len(triangles))
            source_types.extend([ifc_type] * len(triangles))

            flat_z = triangles[:, :, 2].ravel()
            inventory_rows.append({
                "entity_id": entity_id,
                "global_id": global_id,
                "name": name,
                "ifc_type": ifc_type,
                "geometry_status": "OK",
                "triangle_count": int(len(triangles)),
                "area_3d_m2": triangle_area_3d(triangles),
                "projected_area_xy_m2": triangle_area_xy(triangles),
                "min_z_m": float(flat_z.min()),
                "max_z_m": float(flat_z.max()),
                "mean_z_m": float(flat_z.mean()),
                "degenerate_triangle_count": degenerate_count,
                "non_upward_triangle_count": non_upward_count,
            })

            if WRITE_PER_ELEMENT_FOOTPRINTS:
                footprint = polygons_from_triangles(triangles)
                if footprint is not None and not footprint.is_empty:
                    geojson_features.append({
                        "type": "Feature",
                        "properties": {
                            "entity_id": entity_id,
                            "global_id": global_id,
                            "name": name,
                            "ifc_type": ifc_type,
                            "triangle_count": int(len(triangles)),
                            "projected_area_xy_m2": float(footprint.area)
                        },
                        "geometry": mapping(footprint)
                    })

        except Exception as exc:
            geometry_failure += 1
            inventory_rows.append({
                "entity_id": entity_id,
                "global_id": global_id,
                "name": name,
                "ifc_type": ifc_type,
                "geometry_status": "FAILED",
                "triangle_count": 0,
                "area_3d_m2": 0.0,
                "projected_area_xy_m2": 0.0,
                "min_z_m": None,
                "max_z_m": None,
                "mean_z_m": None,
                "degenerate_triangle_count": 0,
                "non_upward_triangle_count": 0,
                "error": str(exc)
            })
            print(f"    Geometry failed: {exc}")

    if all_triangles:
        triangles_array = np.concatenate(all_triangles, axis=0)
    else:
        triangles_array = np.empty((0, 3, 3), dtype=np.float64)

    mesh_path = output_dir / "floor_surface_mesh.npz"
    np.savez_compressed(
        mesh_path,
        triangles=triangles_array,
        source_entity_ids=np.asarray(source_entity_ids, dtype=np.int64),
        source_global_ids=np.asarray(source_global_ids, dtype=str),
        source_names=np.asarray(source_names, dtype=str),
        source_types=np.asarray(source_types, dtype=str),
    )

    inventory_path = output_dir / "element_inventory.csv"
    fieldnames = [
        "entity_id", "global_id", "name", "ifc_type", "geometry_status",
        "triangle_count", "area_3d_m2", "projected_area_xy_m2",
        "min_z_m", "max_z_m", "mean_z_m",
        "degenerate_triangle_count", "non_upward_triangle_count", "error"
    ]
    with inventory_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(inventory_rows)

    feature_path = output_dir / "floor_element_footprints.geojson"
    write_geojson(feature_path, geojson_features, {
        "source_ifc": str(ifc_path.resolve()),
        "schema": model.schema,
        "storey_name": selected_storey["name"],
        "storey_entity_id": selected_storey["entity_id"],
        "coordinate_note": "IFC geometry world coordinates; XY values in metres; no EPSG assigned."
    })

    if len(triangles_array):
        xyz = triangles_array.reshape(-1, 3)
        bounds = {
            "min": xyz.min(axis=0).tolist(),
            "max": xyz.max(axis=0).tolist()
        }
        z_percentiles = {
            "p05": float(np.percentile(xyz[:, 2], 5)),
            "p50": float(np.percentile(xyz[:, 2], 50)),
            "p95": float(np.percentile(xyz[:, 2], 95))
        }
    else:
        bounds = None
        z_percentiles = None

    summary = {
        "status": "EXTRACTION_COMPLETE_REQUIRES_QA",
        "source_ifc": str(ifc_path.resolve()),
        "ifc_schema": model.schema,
        "length_unit_scale_to_m": unit_scale,
        "selected_storey": {
            "name": selected_storey["name"],
            "entity_id": selected_storey["entity_id"],
            "global_id": selected_storey["global_id"],
            "elevation_m": selected_storey["elevation_m"]
        },
        "candidate_element_types": element_types,
        "related_product_count": len(related),
        "candidate_element_count": len(candidates),
        "geometry_success_count": geometry_success,
        "geometry_failure_count": geometry_failure,
        "minimum_upward_normal_z": min_upward_normal_z,
        "triangle_count": int(len(triangles_array)),
        "upward_triangle_area_sum_3d_m2": triangle_area_3d(triangles_array),
        "upward_triangle_projected_area_sum_m2": triangle_area_xy(triangles_array),
        "xyz_bounds_m": bounds,
        "triangle_vertex_z_percentiles_m": z_percentiles,
        "degenerate_triangle_count": degenerate_total,
        "non_upward_triangle_count": non_upward_total,
        "outputs": {
            "mesh": mesh_path.name,
            "inventory": inventory_path.name,
            "element_footprints": feature_path.name
        },
        "limitations": [
            "Products are collected through containment, spatial decomposition, and product decomposition/nesting; unusual IFC relationships may still be missed.",
            "Only configured IFC element types are extracted; default is IfcSlab.",
            "Upward-facing triangles are a geometric filter, not proof that a surface is a usable floor.",
            "The projected element footprints may include overlaps between elements.",
            "No IFC/E57 coordinate alignment is established by this extraction.",
            "No EPSG or geospatial reference system is inferred.",
            "Manual review of element_inventory.csv and the footprint geometry is required."
        ]
    }

    summary_path = output_dir / "ifc_extraction_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("\n" + "=" * 72)
    print("IFC EXTRACTION FINISHED")
    print(f"Triangles: {len(triangles_array):,}")
    print(f"Geometry success: {geometry_success}")
    print(f"Geometry failures: {geometry_failure}")
    print(f"Mesh: {mesh_path}")
    print(f"Inventory: {inventory_path}")
    print(f"Footprints: {feature_path}")
    print(f"Summary: {summary_path}")
    print("=" * 72)

    root = tk.Tk()
    root.withdraw()
    messagebox.showinfo(
        "IFC Extraction Complete",
        f"Storey: {selected_storey['name']}\n"
        f"Elements: {len(candidates)}\n"
        f"Triangles: {len(triangles_array):,}\n"
        f"Geometry failures: {geometry_failure}\n\n"
        f"Outputs saved to:\n{output_dir}\n\n"
        "Review the inventory and geometry before continuing."
    )
    root.destroy()


if __name__ == "__main__":
    main()
