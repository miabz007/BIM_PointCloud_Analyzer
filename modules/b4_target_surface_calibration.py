
from __future__ import annotations

import csv
import json
import math
import traceback
from collections import defaultdict
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

import numpy as np


# ============================================================
# SETTINGS
# ============================================================

GRID_SIZE_M = 0.1
SPATIAL_BIN_SIZE_M = 0.5

DISTANCE_THRESHOLDS_MM = (30, 50, 100, 150)

STRONG_MINIMUM_POINTS = 5
WEAK_MINIMUM_POINTS = 1

CHUNK_SIZE = 250_000

# A small numerical tolerance for XY point-in-triangle tests.
BARYCENTRIC_TOLERANCE = 1e-8


# ============================================================
# FILE SELECTION
# ============================================================

def choose_file(title, filetypes):
    return filedialog.askopenfilename(
        title=title,
        filetypes=filetypes
    )


def choose_folder(title):
    return filedialog.askdirectory(title=title)


# ============================================================
# CSV INPUT
# ============================================================

def read_csv_rows(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read_classification(path):
    rows = read_csv_rows(path)

    selected = set()

    for row in rows:
        include = str(
            row.get("include_in_target", "")
        ).strip().upper()

        if include in ("TRUE", "1", "YES"):
            guid = str(row.get("global_id", "")).strip()

            if guid:
                selected.add(guid)

    if not selected:
        raise ValueError(
            "No target elements were selected in the classification CSV."
        )

    return selected


def read_target_mask(path):
    rows = read_csv_rows(path)

    required = {
        "grid_col",
        "grid_row",
        "centroid_x_m",
        "centroid_y_m",
        "cell_area_m2",
        "target_area_m2",
        "target_status",
    }

    if not rows:
        raise ValueError("Target grid mask is empty.")

    missing = required - set(rows[0].keys())

    if missing:
        raise ValueError(
            f"Target grid mask is missing columns: {sorted(missing)}"
        )

    result = []

    for row in rows:
        target_area = float(row["target_area_m2"])

        if target_area < -1e-9:
            raise ValueError("Negative target area found.")

        result.append({
            "grid_col": int(row["grid_col"]),
            "grid_row": int(row["grid_row"]),
            "x": float(row["centroid_x_m"]),
            "y": float(row["centroid_y_m"]),
            "cell_area": float(row["cell_area_m2"]),
            "target_area": max(0.0, target_area),
            "status": row["target_status"],
        })

    return result


# ============================================================
# GRID COORDINATE TRANSFORM
# ============================================================

def fit_grid_axis(indices, coordinates, axis_name):
    indices = np.asarray(indices, dtype=np.float64)
    coordinates = np.asarray(coordinates, dtype=np.float64)

    slope, intercept = np.polyfit(
        indices,
        coordinates,
        1
    )

    residual = coordinates - (
        intercept + slope * indices
    )

    maximum_error = float(np.max(np.abs(residual)))

    if abs(abs(slope) - GRID_SIZE_M) > 0.0001:
        raise ValueError(
            f"{axis_name} grid spacing is not approximately 100 mm. "
            f"Detected: {slope}"
        )

    if maximum_error > 0.0001:
        raise ValueError(
            f"{axis_name} grid alignment error is too large: "
            f"{maximum_error} m"
        )

    return float(intercept), float(slope), maximum_error



def prepare_grid(mask_rows):
    # Only full 100 mm cells have regular grid-centre coordinates.
    # Partial boundary cells have shifted centroids and must not
    # be used to calculate the grid origin or spacing.

    full_cells = [
        item for item in mask_rows
        if abs(item["cell_area"] - (GRID_SIZE_M ** 2)) <= 1e-7
    ]

    if len(full_cells) < 100:
        raise ValueError(
            f"Insufficient full cells for grid alignment: "
            f"{len(full_cells)}"
        )

    cols = [r["grid_col"] for r in full_cells]
    rows = [r["grid_row"] for r in full_cells]

    xs = [r["x"] for r in full_cells]
    ys = [r["y"] for r in full_cells]

    x_intercept, x_spacing, x_error = fit_grid_axis(
        cols, xs, "X"
    )

    y_intercept, y_spacing, y_error = fit_grid_axis(
        rows, ys, "Y"
    )

    cell_lookup = {}

    for index, item in enumerate(mask_rows):
        key = (item["grid_col"], item["grid_row"])

        if key in cell_lookup:
            raise ValueError(f"Duplicate grid cell: {key}")

        cell_lookup[key] = index

    print("\nGRID ALIGNMENT VALIDATION")
    print(f"Total cells: {len(mask_rows):,}")
    print(f"Full cells used: {len(full_cells):,}")
    print(f"Partial cells excluded from alignment: "
          f"{len(mask_rows) - len(full_cells):,}")
    print(f"X spacing: {x_spacing:.12f} m")
    print(f"Y spacing: {y_spacing:.12f} m")
    print(f"Maximum X alignment error: {x_error:.12f} m")
    print(f"Maximum Y alignment error: {y_error:.12f} m")

    return {
        "x_intercept": x_intercept,
        "x_spacing": x_spacing,
        "y_intercept": y_intercept,
        "y_spacing": y_spacing,
        "x_error": x_error,
        "y_error": y_error,
        "cell_lookup": cell_lookup,
    }



def get_cell_indices(points, grid):
    cols = np.rint(
        (points[:, 0] - grid["x_intercept"])
        / grid["x_spacing"]
    ).astype(np.int64)

    rows = np.rint(
        (points[:, 1] - grid["y_intercept"])
        / grid["y_spacing"]
    ).astype(np.int64)

    return cols, rows


# ============================================================
# TARGET MESH
# ============================================================

def load_target_triangles(mesh_path, selected_guids):
    data = np.load(mesh_path, allow_pickle=False)

    triangles = data["triangles"]
    global_ids = data["source_global_ids"].astype(str)

    if triangles.ndim != 3 or triangles.shape[1:] != (3, 3):
        raise ValueError("Unexpected IFC triangle array shape.")

    selected_mask = np.isin(global_ids, list(selected_guids))

    selected_triangles = triangles[selected_mask]

    selected_ids = global_ids[selected_mask]

    if len(selected_triangles) == 0:
        raise ValueError(
            "No mesh triangles matched the selected target Global IDs."
        )

    # Validate upward-facing triangles.
    a = selected_triangles[:, 0]
    b = selected_triangles[:, 1]
    c = selected_triangles[:, 2]

    cross = np.cross(b - a, c - a)
    lengths = np.linalg.norm(cross, axis=1)

    valid = (
        (lengths > 1e-12)
        & ((cross[:, 2] / np.maximum(lengths, 1e-12)) >= 0.2)
    )

    selected_triangles = selected_triangles[valid]
    selected_ids = selected_ids[valid]

    if len(selected_triangles) == 0:
        raise ValueError("No valid upward-facing target triangles.")

    return selected_triangles, selected_ids


# ============================================================
# TRIANGLE SPATIAL INDEX
# ============================================================

def build_triangle_bins(triangles):
    bins = defaultdict(list)

    for triangle_index, triangle in enumerate(triangles):
        min_x = float(np.min(triangle[:, 0]))
        max_x = float(np.max(triangle[:, 0]))

        min_y = float(np.min(triangle[:, 1]))
        max_y = float(np.max(triangle[:, 1]))

        bx0 = math.floor(min_x / SPATIAL_BIN_SIZE_M)
        bx1 = math.floor(max_x / SPATIAL_BIN_SIZE_M)

        by0 = math.floor(min_y / SPATIAL_BIN_SIZE_M)
        by1 = math.floor(max_y / SPATIAL_BIN_SIZE_M)

        for bx in range(bx0, bx1 + 1):
            for by in range(by0, by1 + 1):
                bins[(bx, by)].append(triangle_index)

    return bins


# ============================================================
# POINT-TO-TRIANGLE VERTICAL DISTANCE
# ============================================================

def points_inside_triangle_xy(points_xy, triangle):
    """
    Returns:
        inside: boolean array
        z_surface: interpolated triangle plane elevation

    The test uses XY barycentric coordinates, then interpolates Z
    from the actual IFC triangle plane.
    """

    p0 = triangle[0]
    p1 = triangle[1]
    p2 = triangle[2]

    v0x = p1[0] - p0[0]
    v0y = p1[1] - p0[1]

    v1x = p2[0] - p0[0]
    v1y = p2[1] - p0[1]

    denominator = v0x * v1y - v1x * v0y

    if abs(denominator) < 1e-12:
        return (
            np.zeros(len(points_xy), dtype=bool),
            np.zeros(len(points_xy), dtype=np.float64)
        )

    px = points_xy[:, 0] - p0[0]
    py = points_xy[:, 1] - p0[1]

    u = (px * v1y - v1x * py) / denominator
    v = (v0x * py - px * v0y) / denominator

    inside = (
        (u >= -BARYCENTRIC_TOLERANCE)
        & (v >= -BARYCENTRIC_TOLERANCE)
        & (u + v <= 1.0 + BARYCENTRIC_TOLERANCE)
    )

    z_surface = (
        p0[2]
        + u * (p1[2] - p0[2])
        + v * (p2[2] - p0[2])
    )

    return inside, z_surface


def calculate_best_distances(points, triangles, triangle_bins):
    """
    For each point, find the smallest absolute vertical distance
    to a target triangle whose XY projection contains the point.

    Points are processed in spatial bins to avoid testing every
    point against every target triangle.
    """

    best_distance = np.full(
        len(points),
        np.inf,
        dtype=np.float32
    )

    bx = np.floor(
        points[:, 0] / SPATIAL_BIN_SIZE_M
    ).astype(np.int64)

    by = np.floor(
        points[:, 1] / SPATIAL_BIN_SIZE_M
    ).astype(np.int64)

    bin_keys = np.column_stack((bx, by))

    unique_bins, inverse = np.unique(
        bin_keys,
        axis=0,
        return_inverse=True
    )

    for group_index, bin_key in enumerate(unique_bins):
        candidates = triangle_bins.get(
            (int(bin_key[0]), int(bin_key[1])),
            []
        )

        if not candidates:
            continue

        point_indices = np.flatnonzero(inverse == group_index)

        group_points = points[point_indices]

        group_xy = group_points[:, :2]

        local_best = best_distance[point_indices]

        for triangle_index in candidates:
            triangle = triangles[triangle_index]

            inside, surface_z = points_inside_triangle_xy(
                group_xy,
                triangle
            )

            if not np.any(inside):
                continue

            vertical_distance = np.abs(
                group_points[:, 2] - surface_z
            )

            update = inside & (vertical_distance < local_best)

            local_best[update] = vertical_distance[update]

        best_distance[point_indices] = local_best

    return best_distance


# ============================================================
# SCAN PROCESSING
# ============================================================

def process_scan(
    scan_path,
    triangles,
    triangle_bins,
    grid,
    mask_rows,
    point_totals,
    scan_totals,
):
    scan_hit_cells = [set() for _ in DISTANCE_THRESHOLDS_MM]

    point_count = 0

    array = np.load(scan_path, mmap_mode="r")

    if array.ndim != 2 or array.shape[1] < 3:
        raise ValueError(
            f"Invalid XYZ array: {scan_path.name}"
        )

    for start in range(0, len(array), CHUNK_SIZE):
        end = min(start + CHUNK_SIZE, len(array))

        points = np.asarray(
            array[start:end, :3],
            dtype=np.float64
        )

        finite = np.all(np.isfinite(points), axis=1)
        points = points[finite]

        if len(points) == 0:
            continue

        point_count += len(points)

        best_distance = calculate_best_distances(
            points,
            triangles,
            triangle_bins
        )

        cols, rows = get_cell_indices(points, grid)

        cell_indices = np.fromiter(
            (
                grid["cell_lookup"].get((int(c), int(r)), -1)
                for c, r in zip(cols, rows)
            ),
            dtype=np.int64,
            count=len(points)
        )

        valid_cell = cell_indices >= 0

        if not np.any(valid_cell):
            continue

        for threshold_index, threshold_mm in enumerate(
            DISTANCE_THRESHOLDS_MM
        ):
            threshold_m = threshold_mm / 1000.0

            matched = (
                valid_cell
                & (best_distance <= threshold_m)
            )

            if not np.any(matched):
                continue

            matched_cells = cell_indices[matched]

            counts = np.bincount(
                matched_cells,
                minlength=len(mask_rows)
            )

            point_totals[threshold_index] += counts

            scan_hit_cells[threshold_index].update(
                np.unique(matched_cells).tolist()
            )

    for threshold_index in range(len(DISTANCE_THRESHOLDS_MM)):
        if scan_hit_cells[threshold_index]:
            indices = np.fromiter(
                scan_hit_cells[threshold_index],
                dtype=np.int64
            )

            scan_totals[threshold_index][indices] += 1

    del array

    return point_count


# ============================================================
# OUTPUT
# ============================================================

def write_outputs(
    output_folder,
    mask_rows,
    point_totals,
    scan_totals,
    metadata
):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    csv_path = output_folder / (
        f"b4_target_surface_calibration_{timestamp}.csv"
    )

    summary_path = output_folder / (
        f"b4_target_surface_calibration_summary_{timestamp}.json"
    )

    by_scan_path = output_folder / (
        f"b4_target_surface_calibration_by_scan_{timestamp}.csv"
    )

    target_area = np.array(
        [r["target_area"] for r in mask_rows],
        dtype=np.float64
    )

    output_rows = []

    threshold_summary = {}

    for threshold_index, threshold_mm in enumerate(
        DISTANCE_THRESHOLDS_MM
    ):
        counts = point_totals[threshold_index]
        scans = scan_totals[threshold_index]

        observed = (
            (counts >= WEAK_MINIMUM_POINTS)
            & (target_area > 0)
        )

        strong = (
            (counts >= STRONG_MINIMUM_POINTS)
            & (target_area > 0)
        )

        weak = (
            (counts >= WEAK_MINIMUM_POINTS)
            & (counts < STRONG_MINIMUM_POINTS)
            & (target_area > 0)
        )

        no_return = (
            (counts < WEAK_MINIMUM_POINTS)
            & (target_area > 0)
        )

        threshold_summary[str(threshold_mm)] = {
            "observed_area_m2": float(
                np.sum(target_area[observed])
            ),
            "strong_area_m2": float(
                np.sum(target_area[strong])
            ),
            "weak_area_m2": float(
                np.sum(target_area[weak])
            ),
            "no_observed_floor_return_area_m2": float(
                np.sum(target_area[no_return])
            ),
            "observed_area_percentage": float(
                100 * np.sum(target_area[observed])
                / max(np.sum(target_area), 1e-12)
            ),
            "no_return_area_percentage": float(
                100 * np.sum(target_area[no_return])
                / max(np.sum(target_area), 1e-12)
            ),
            "qualifying_point_count": int(np.sum(counts)),
        }

    # Use 50 mm as the primary reporting threshold.
    primary_index = DISTANCE_THRESHOLDS_MM.index(50)

    primary_counts = point_totals[primary_index]
    primary_scans = scan_totals[primary_index]

    for index, item in enumerate(mask_rows):
        count = int(primary_counts[index])
        scan_count = int(primary_scans[index])
        area = item["target_area"]

        if area <= 0:
            status = "NON_TARGET_SURFACE"
        elif count >= STRONG_MINIMUM_POINTS:
            status = "STRONG_OBSERVED_CANDIDATE"
        elif count >= WEAK_MINIMUM_POINTS:
            status = "WEAK_OBSERVATION"
        else:
            status = "NO_OBSERVED_FLOOR_RETURN"

        row = {
            "grid_col": item["grid_col"],
            "grid_row": item["grid_row"],
            "centroid_x_m": item["x"],
            "centroid_y_m": item["y"],
            "cell_area_m2": item["cell_area"],
            "target_area_m2": area,
            "target_status": item["status"],
            "points_within_30mm": int(
                point_totals[0][index]
            ),
            "points_within_50mm": count,
            "points_within_100mm": int(
                point_totals[2][index]
            ),
            "points_within_150mm": int(
                point_totals[3][index]
            ),
            "contributing_scans_50mm": scan_count,
            "coverage_status_50mm": status,
        }

        output_rows.append(row)

    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=list(output_rows[0].keys())
        )

        writer.writeheader()
        writer.writerows(output_rows)

    total_target_area = float(np.sum(target_area))

    summary = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "status": "PROVISIONAL_TARGET_SURFACE_CALIBRATION",
        "method": (
            "Vertical distance to interpolated IFC target triangle "
            "plane, restricted to the triangle XY projection"
        ),
        "grid_size_m": GRID_SIZE_M,
        "target_element_count": metadata["target_element_count"],
        "target_triangle_count": metadata["target_triangle_count"],
        "scan_count": metadata["scan_count"],
        "total_points_processed": metadata["total_points"],
        "grid_cell_count": len(mask_rows),
        "target_floor_area_m2": total_target_area,
        "distance_thresholds_mm": list(
            DISTANCE_THRESHOLDS_MM
        ),
        "primary_threshold_mm": 50,
        "strong_minimum_points": STRONG_MINIMUM_POINTS,
        "weak_minimum_points": WEAK_MINIMUM_POINTS,
        "threshold_results": threshold_summary,
        "scan_redundancy_50mm": {
            "zero_scans_area_m2": float(
                np.sum(target_area[primary_scans == 0])
            ),
            "one_scan_area_m2": float(
                np.sum(target_area[primary_scans == 1])
            ),
            "two_to_four_scans_area_m2": float(
                np.sum(
                    target_area[
                        (primary_scans >= 2)
                        & (primary_scans <= 4)
                    ]
                )
            ),
            "five_or_more_scans_area_m2": float(
                np.sum(target_area[primary_scans >= 5])
            ),
        },
        "important_limitations": [
            "This is target-surface proximity, not proof of unobstructed visibility.",
            "Vertical distance is used because the target surfaces are predominantly horizontal.",
            "Points outside the XY projection of a target triangle are not matched to that triangle.",
            "Point density, incidence angle, occlusion and scan registration quality are not normalized.",
            "Classification and target element selection remain provisional.",
        ],
    }

    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    with open(
        by_scan_path,
        "w",
        encoding="utf-8-sig",
        newline=""
    ) as f:
        writer = csv.writer(f)
        writer.writerow([
            "grid_col",
            "grid_row",
            "contributing_scans_30mm",
            "contributing_scans_50mm",
            "contributing_scans_100mm",
            "contributing_scans_150mm",
        ])

        for index, item in enumerate(mask_rows):
            writer.writerow([
                item["grid_col"],
                item["grid_row"],
                int(scan_totals[0][index]),
                int(scan_totals[1][index]),
                int(scan_totals[2][index]),
                int(scan_totals[3][index]),
            ])

    return csv_path, summary_path, by_scan_path, summary


# ============================================================
# MAIN
# ============================================================

def main():
    root = tk.Tk()
    root.withdraw()

    try:
        messagebox.showinfo(
            "B4 Target Surface Calibration",
            "Select the four inputs required for recalibration."
        )

        classification_path = choose_file(
            "Select b4_surface_classification.csv",
            [("CSV files", "*.csv")]
        )

        if not classification_path:
            return

        mesh_path = choose_file(
            "Select b4_floor_surface_mesh.npz",
            [("NPZ files", "*.npz")]
        )

        if not mesh_path:
            return

        mask_path = choose_file(
            "Select b4_target_grid_mask.csv",
            [("CSV files", "*.csv")]
        )

        if not mask_path:
            return

        scan_folder = choose_folder(
            "Select folder containing scan_*_xyz.npy files"
        )

        if not scan_folder:
            return

        output_folder = Path(scan_folder)

        classification_path = Path(classification_path)
        mesh_path = Path(mesh_path)
        mask_path = Path(mask_path)

        # ----------------------------------------------------
        # 1. Read target classification.
        # ----------------------------------------------------

        selected_guids = read_classification(
            classification_path
        )

        # ----------------------------------------------------
        # 2. Read target grid mask.
        # ----------------------------------------------------

        mask_rows = read_target_mask(mask_path)

        target_area = sum(
            r["target_area"] for r in mask_rows
        )

        if target_area <= 0:
            raise ValueError("Total target area is zero.")

        # ----------------------------------------------------
        # 3. Prepare grid mapping.
        # ----------------------------------------------------

        grid = prepare_grid(mask_rows)

        # ----------------------------------------------------
        # 4. Load selected target mesh.
        # ----------------------------------------------------

        triangles, triangle_ids = load_target_triangles(
            mesh_path,
            selected_guids
        )

        matched_elements = len(set(triangle_ids.tolist()))

        if matched_elements != len(selected_guids):
            missing_count = (
                len(selected_guids) - matched_elements
            )

            raise ValueError(
                f"{missing_count} selected target elements "
                "have no usable upward-facing mesh triangles."
            )

        triangle_bins = build_triangle_bins(triangles)

        # ----------------------------------------------------
        # 5. Find cropped scans.
        # ----------------------------------------------------

        scan_files = sorted(
            output_folder.glob("scan_*_xyz.npy")
        )

        if not scan_files:
            raise FileNotFoundError(
                "No scan_*_xyz.npy files found in selected folder."
            )

        # ----------------------------------------------------
        # 6. Initialize accumulators.
        # ----------------------------------------------------

        cell_count = len(mask_rows)

        point_totals = [
            np.zeros(cell_count, dtype=np.int64)
            for _ in DISTANCE_THRESHOLDS_MM
        ]

        scan_totals = [
            np.zeros(cell_count, dtype=np.int32)
            for _ in DISTANCE_THRESHOLDS_MM
        ]

        total_points = 0

        # ----------------------------------------------------
        # 7. Process scans one at a time.
        # ----------------------------------------------------

        for scan_number, scan_path in enumerate(
            scan_files,
            start=1
        ):
            print(
                f"[{scan_number}/{len(scan_files)}] "
                f"Processing {scan_path.name}"
            )

            processed = process_scan(
                scan_path,
                triangles,
                triangle_bins,
                grid,
                mask_rows,
                point_totals,
                scan_totals,
            )

            total_points += processed

            print(
                f"    Points processed: {processed:,}"
            )

        # ----------------------------------------------------
        # 8. Write outputs.
        # ----------------------------------------------------

        metadata = {
            "target_element_count": len(selected_guids),
            "target_triangle_count": len(triangles),
            "scan_count": len(scan_files),
            "total_points": total_points,
        }

        csv_path, summary_path, by_scan_path, summary = (
            write_outputs(
                output_folder,
                mask_rows,
                point_totals,
                scan_totals,
                metadata,
            )
        )

        print("\nPROCESSING COMPLETE")
        print(f"Target area: {target_area:,.3f} m²")
        print(f"Scans processed: {len(scan_files)}")
        print(f"Points processed: {total_points:,}")

        print("\n50 mm results:")

        print(
            json.dumps(
                summary["threshold_results"]["50"],
                indent=2
            )
        )

        print("\nOutput files:")
        print(csv_path)
        print(summary_path)
        print(by_scan_path)

        messagebox.showinfo(
            "Calibration Complete",
            "Target-specific calibration completed.\n\n"
            f"Scans: {len(scan_files)}\n"
            f"Points: {total_points:,}\n"
            f"Target area: {target_area:,.2f} m²\n\n"
            f"Summary:\n{summary_path}"
        )

    except Exception as exc:
        traceback.print_exc()

        messagebox.showerror(
            "B4 Target Surface Calibration Error",
            f"{exc}\n\nSee the console for the full traceback."
        )

    finally:
        root.destroy()


if __name__ == "__main__":
    main()
