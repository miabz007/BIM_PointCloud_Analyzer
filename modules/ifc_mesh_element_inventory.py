
import csv
from pathlib import Path
from tkinter import Tk, filedialog

import numpy as np


def triangle_areas(triangles):
    """Calculate 3D surface area and XY projected area."""
    a = triangles[:, 1] - triangles[:, 0]
    b = triangles[:, 2] - triangles[:, 0]

    area_3d = np.linalg.norm(np.cross(a, b), axis=1) / 2.0

    cross_z = (
        a[:, 0] * b[:, 1]
        - a[:, 1] * b[:, 0]
    )
    area_xy = np.abs(cross_z) / 2.0

    return area_3d, area_xy


def main():
    root = Tk()
    root.withdraw()

    mesh_path = filedialog.askopenfilename(
        title="Select b4_floor_surface_mesh.npz",
        filetypes=[("NumPy archive", "*.npz")]
    )

    root.destroy()

    if not mesh_path:
        print("No file selected.")
        return

    mesh_path = Path(mesh_path)
    output_path = mesh_path.parent / "b4_mesh_element_inventory.csv"

    data = np.load(mesh_path, allow_pickle=False)

    required = [
        "triangles",
        "source_entity_ids",
        "source_global_ids",
        "source_names"
    ]

    for key in required:
        if key not in data.files:
            raise ValueError(f"Missing NPZ key: {key}")

    triangles = data["triangles"]
    entity_ids = data["source_entity_ids"]
    global_ids = data["source_global_ids"]
    names = data["source_names"]

    if not (
        len(triangles)
        == len(entity_ids)
        == len(global_ids)
        == len(names)
    ):
        raise ValueError("Mesh metadata arrays have inconsistent lengths.")

    area_3d, area_xy = triangle_areas(triangles)

    records = []

    # Group triangles by IFC GlobalId.
    for guid in np.unique(global_ids):
        indices = np.where(global_ids == guid)[0]

        element_triangles = triangles[indices]
        element_z = element_triangles[:, :, 2]

        element_name = str(names[indices[0]])
        entity_id = int(entity_ids[indices[0]])

        records.append({
            "entity_id": entity_id,
            "global_id": str(guid),
            "name": element_name,
            "triangle_count": len(indices),
            "mesh_area_3d_m2": float(np.sum(area_3d[indices])),
            "projected_area_xy_m2": float(np.sum(area_xy[indices])),
            "minimum_z_m": float(np.min(element_z)),
            "maximum_z_m": float(np.max(element_z)),
            "mean_vertex_z_m": float(np.mean(element_z)),
            "minimum_x_m": float(np.min(element_triangles[:, :, 0])),
            "maximum_x_m": float(np.max(element_triangles[:, :, 0])),
            "minimum_y_m": float(np.min(element_triangles[:, :, 1])),
            "maximum_y_m": float(np.max(element_triangles[:, :, 1])),
        })

    records.sort(
        key=lambda item: item["projected_area_xy_m2"],
        reverse=True
    )

    fieldnames = list(records[0].keys())

    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)

    print("\n========== IFC ELEMENT INVENTORY ==========")
    print(f"Mesh file: {mesh_path.name}")
    print(f"Total triangles: {len(triangles)}")
    print(f"Unique IFC elements: {len(records)}")
    print(f"Total 3D mesh area: {np.sum(area_3d):.3f} m²")
    print(f"Total projected XY area: {np.sum(area_xy):.3f} m²")

    print("\nLargest elements by projected area:")

    for record in records[:15]:
        print(
            f"\nEntity #{record['entity_id']}"
            f"\nName: {record['name']}"
            f"\nGUID: {record['global_id']}"
            f"\nTriangles: {record['triangle_count']}"
            f"\nProjected area: {record['projected_area_xy_m2']:.3f} m²"
            f"\nZ range: {record['minimum_z_m']:.3f}"
            f" to {record['maximum_z_m']:.3f} m"
        )

    print("\nCSV saved to:")
    print(output_path)
    print("============================================")


if __name__ == "__main__":
    main()
