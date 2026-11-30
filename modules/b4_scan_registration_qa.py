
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
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


# ============================================================
# CONFIGURATION
# ============================================================

GRID_BIN_M = 0.5

MAX_POINTS_PER_SCAN = 10_000
RANDOM_SEED = 20261125

CHUNK_SIZE = 250_000

DISTANCE_THRESHOLDS_MM = [30, 50, 100, 150]

# Minimum number of valid sampled residuals before
# a scan receives a meaningful statistical classification.
MIN_VALID_SAMPLES = 100

# Diagnostic thresholds, not acceptance criteria.
P95_WARNING_MM = 50
P95_REVIEW_MM = 100


# ============================================================
# FILE SELECTION
# ============================================================

def choose_file(title, filetypes):
    path = filedialog.askopenfilename(
        title=title,
        filetypes=filetypes
    )
    return Path(path) if path else None


def choose_folder(title):
    path = filedialog.askdirectory(title=title)
    return Path(path) if path else None


# ============================================================
# INPUT LOADING
# ============================================================

def load_classification(path):
    with open(
        path,
        "r",
        newline="",
        encoding="utf-8-sig"
    ) as f:
        rows = list(csv.DictReader(f))

    selected = {
        str(row["global_id"])
        for row in rows
        if str(row.get("include_in_target", "")).strip().upper()
        in ("TRUE", "1", "YES")
    }

    if not selected:
        raise ValueError(
            "No target elements were selected in the classification CSV."
        )

    return selected


def load_target_triangles(mesh_path, selected_guids):
    data = np.load(mesh_path, allow_pickle=False)

    triangles = data["triangles"]
    source_guids = data["source_global_ids"].astype(str)

    selected_triangles = []

    for i, triangle in enumerate(triangles):
        if source_guids[i] not in selected_guids:
            continue

        p0, p1, p2 = triangle

        # Plane equation: z = a*x + b*y + c
        matrix = np.array([
            [p0[0], p0[1], 1.0],
            [p1[0], p1[1], 1.0],
            [p2[0], p2[1], 1.0]
        ], dtype=np.float64)

        try:
            a, b, c = np.linalg.solve(
                matrix,
                np.array([p0[2], p1[2], p2[2]])
            )
        except np.linalg.LinAlgError:
            continue

        # Reject vertical or nearly vertical XY projections.
        v1 = p1[:2] - p0[:2]
        v2 = p2[:2] - p0[:2]

        # 2D cross product: calculate the Z component explicitly
        cross_z = v1[0] * v2[1] - v1[1] * v2[0]

        if abs(float(cross_z)) < 1e-10:
            continue

        # Keep upward-facing surfaces.
        normal = np.cross(p1 - p0, p2 - p0)
        normal_length = np.linalg.norm(normal)

        if normal_length <= 0:
            continue

        normal_z = normal[2] / normal_length

        if normal_z < 0.2:
            continue

        selected_triangles.append({
            "p0": p0[:2].astype(np.float64),
            "p1": p1[:2].astype(np.float64),
            "p2": p2[:2].astype(np.float64),
            "a": float(a),
            "b": float(b),
            "c": float(c),
            "xmin": float(np.min(triangle[:, 0])),
            "xmax": float(np.max(triangle[:, 0])),
            "ymin": float(np.min(triangle[:, 1])),
            "ymax": float(np.max(triangle[:, 1]))
        })

    if not selected_triangles:
        raise ValueError(
            "No valid upward-facing target triangles were found."
        )

    return selected_triangles


# ============================================================
# SPATIAL INDEX
# ============================================================

def build_triangle_bins(triangles):
    bins = defaultdict(list)

    for index, tri in enumerate(triangles):
        min_col = math.floor(tri["xmin"] / GRID_BIN_M)
        max_col = math.floor(tri["xmax"] / GRID_BIN_M)

        min_row = math.floor(tri["ymin"] / GRID_BIN_M)
        max_row = math.floor(tri["ymax"] / GRID_BIN_M)

        for col in range(min_col, max_col + 1):
            for row in range(min_row, max_row + 1):
                bins[(col, row)].append(index)

    return bins


# ============================================================
# POINT-TO-TRIANGLE XY MATCHING
# ============================================================

def point_inside_triangle_xy(point, tri):
    p = point
    a = tri["p0"]
    b = tri["p1"]
    c = tri["p2"]

    v0 = c - a
    v1 = b - a
    v2 = p - a

    dot00 = np.dot(v0, v0)
    dot01 = np.dot(v0, v1)
    dot02 = np.dot(v0, v2)
    dot11 = np.dot(v1, v1)
    dot12 = np.dot(v1, v2)

    denominator = dot00 * dot11 - dot01 * dot01

    if abs(denominator) < 1e-14:
        return False

    inv = 1.0 / denominator

    u = (
        dot11 * dot02 - dot01 * dot12
    ) * inv

    v = (
        dot00 * dot12 - dot01 * dot02
    ) * inv

    tolerance = 1e-9

    return (
        u >= -tolerance
        and v >= -tolerance
        and u + v <= 1.0 + tolerance
    )


def calculate_point_residual(point, triangles, bins):
    x, y, z = point

    key = (
        math.floor(x / GRID_BIN_M),
        math.floor(y / GRID_BIN_M)
    )

    candidates = bins.get(key)

    if not candidates:
        return None

    best_residual = None
    best_signed = None

    for index in candidates:
        tri = triangles[index]

        if (
            x < tri["xmin"] - 1e-9
            or x > tri["xmax"] + 1e-9
            or y < tri["ymin"] - 1e-9
            or y > tri["ymax"] + 1e-9
        ):
            continue

        if not point_inside_triangle_xy(
            np.array([x, y]),
            tri
        ):
            continue

        expected_z = (
            tri["a"] * x
            + tri["b"] * y
            + tri["c"]
        )

        signed = z - expected_z
        absolute = abs(signed)

        if (
            best_residual is None
            or absolute < best_residual
        ):
            best_residual = absolute
            best_signed = signed

    if best_residual is None:
        return None

    return best_signed


# ============================================================
# SCAN SAMPLING
# ============================================================

def get_sample_indices(point_count, maximum, rng):
    if point_count <= maximum:
        return np.arange(point_count, dtype=np.int64)

    indices = rng.choice(
        point_count,
        size=maximum,
        replace=False
    )

    return np.sort(indices)


def sample_npy_scan(path, rng):
    points = np.load(
        path,
        mmap_mode="r",
        allow_pickle=False
    )

    if points.ndim != 2 or points.shape[1] < 3:
        raise ValueError(
            f"Invalid XYZ array shape in {path.name}: {points.shape}"
        )

    point_count = len(points)

    indices = get_sample_indices(
        point_count,
        MAX_POINTS_PER_SCAN,
        rng
    )

    sampled = np.asarray(
        points[indices, :3],
        dtype=np.float64
    )

    finite = np.all(np.isfinite(sampled), axis=1)
    sampled = sampled[finite]

    return point_count, sampled


# ============================================================
# PROCESS ONE SCAN
# ============================================================

def process_scan(path, triangles, bins, rng):
    total_points, sampled = sample_npy_scan(path, rng)

    residuals = []

    for start in range(0, len(sampled), CHUNK_SIZE):
        chunk = sampled[
            start:start + CHUNK_SIZE
        ]

        for point in chunk:
            residual = calculate_point_residual(
                point,
                triangles,
                bins
            )

            if residual is not None:
                residuals.append(residual * 1000.0)

    values = np.asarray(
        residuals,
        dtype=np.float64
    )

    if len(values) == 0:
        return {
            "scan_file": path.name,
            "total_points": total_points,
            "sampled_points": len(sampled),
            "matched_points": 0,
            "match_rate_pct": 0.0,
            "median_signed_mm": None,
            "median_absolute_mm": None,
            "mean_absolute_mm": None,
            "p95_absolute_mm": None,
            "p99_absolute_mm": None,
            "rmse_mm": None,
            "classification": "NO_MATCHED_POINTS"
        }

    absolute = np.abs(values)

    p95 = float(np.percentile(absolute, 95))

    if len(values) < MIN_VALID_SAMPLES:
        classification = "INSUFFICIENT_MATCHES"
    elif p95 <= P95_WARNING_MM:
        classification = "LOW_RESIDUAL_DIAGNOSTIC"
    elif p95 <= P95_REVIEW_MM:
        classification = "REVIEW_RESIDUALS"
    else:
        classification = "HIGH_RESIDUAL_DIAGNOSTIC"

    result = {
        "scan_file": path.name,
        "total_points": int(total_points),
        "sampled_points": int(len(sampled)),
        "matched_points": int(len(values)),
        "match_rate_pct": (
            len(values) / len(sampled) * 100
            if len(sampled) else 0
        ),
        "median_signed_mm": float(np.median(values)),
        "median_absolute_mm": float(np.median(absolute)),
        "mean_absolute_mm": float(np.mean(absolute)),
        "p95_absolute_mm": p95,
        "p99_absolute_mm": float(np.percentile(absolute, 99)),
        "rmse_mm": float(np.sqrt(np.mean(values ** 2))),
        "classification": classification
    }

    for threshold in DISTANCE_THRESHOLDS_MM:
        result[f"within_{threshold}mm_pct"] = float(
            np.mean(absolute <= threshold) * 100
        )

    return result, values


# ============================================================
# OUTPUT
# ============================================================

def save_csv(path, rows):
    if not rows:
        return

    fields = list(rows[0].keys())

    with open(
        path,
        "w",
        newline="",
        encoding="utf-8-sig"
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fields
        )
        writer.writeheader()
        writer.writerows(rows)


def create_plots(results, residuals_by_scan, output_folder):
    # P95 residual by scan.
    valid = [
        r for r in results
        if r["p95_absolute_mm"] is not None
    ]

    fig, ax = plt.subplots(figsize=(15, 7))

    labels = [
        r["scan_file"].replace(".npy", "")
        for r in valid
    ]

    values = [
        r["p95_absolute_mm"]
        for r in valid
    ]

    ax.bar(
        range(len(values)),
        values
    )

    ax.axhline(
        P95_WARNING_MM,
        linestyle="--",
        label=f"{P95_WARNING_MM} mm diagnostic reference"
    )

    ax.axhline(
        P95_REVIEW_MM,
        linestyle=":",
        label=f"{P95_REVIEW_MM} mm diagnostic reference"
    )

    ax.set_title("Scan-to-IFC Residual — P95 by Scan")
    ax.set_ylabel("Absolute vertical residual (mm)")
    ax.set_xlabel("Scan")
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(
        labels,
        rotation=90,
        fontsize=6
    )
    ax.legend()
    ax.grid(axis="y", alpha=0.2)

    fig.tight_layout()
    fig.savefig(
        output_folder / "01_scan_p95_residuals.png",
        dpi=200
    )
    plt.close(fig)

    # Overall residual histogram.
    all_values = [
        values
        for values in residuals_by_scan.values()
        if len(values)
    ]

    if all_values:
        combined = np.concatenate(all_values)

        fig, ax = plt.subplots(figsize=(11, 6))

        ax.hist(
            combined,
            bins=100
        )

        ax.set_title(
            "Combined Signed Vertical Residual Distribution"
        )
        ax.set_xlabel("Signed vertical residual (mm)")
        ax.set_ylabel("Sample count")
        ax.grid(alpha=0.2)

        fig.tight_layout()
        fig.savefig(
            output_folder / "02_combined_residual_histogram.png",
            dpi=200
        )
        plt.close(fig)


# ============================================================
# MAIN
# ============================================================

def main():
    root = tk.Tk()
    root.withdraw()

    messagebox.showinfo(
        "Scan Registration QA",
        "Select the IFC classification CSV."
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

    scan_folder = choose_folder(
        "Select folder containing cropped XYZ NPY scans"
    )

    if not scan_folder:
        return

    output_folder = choose_folder(
        "Select output folder"
    )

    if not output_folder:
        return

    scan_files = sorted(
        scan_folder.glob("*.npy")
    )

    if not scan_files:
        messagebox.showerror(
            "No scan files",
            "No .npy files were found in the selected folder."
        )
        return

    timestamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    output_folder = (
        output_folder /
        f"b4_registration_qa_{timestamp}"
    )

    output_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    try:
        print("Loading IFC classification...")
        selected_guids = load_classification(
            classification_path
        )

        print(
            f"Selected IFC elements: {len(selected_guids)}"
        )

        print("Loading target surface triangles...")
        triangles = load_target_triangles(
            mesh_path,
            selected_guids
        )

        print(
            f"Target triangles: {len(triangles)}"
        )

        print("Building triangle spatial index...")
        bins = build_triangle_bins(triangles)

        rng = np.random.default_rng(
            RANDOM_SEED
        )

        results = []
        residuals_by_scan = {}

        for index, scan_path in enumerate(scan_files, start=1):
            print(
                f"[{index}/{len(scan_files)}] "
                f"Processing {scan_path.name}"
            )

            result = process_scan(
                scan_path,
                triangles,
                bins,
                rng
            )

            if isinstance(result, tuple):
                row, residuals = result
            else:
                row = result
                residuals = np.array([])

            results.append(row)
            residuals_by_scan[scan_path.name] = residuals

            print(
                f"    Matched: {row['matched_points']:,} "
                f"| P95: {row['p95_absolute_mm']}"
            )

        save_csv(
            output_folder / "03_scan_registration_results.csv",
            results
        )

        create_plots(
            results,
            residuals_by_scan,
            output_folder
        )

        valid_p95 = [
            r["p95_absolute_mm"]
            for r in results
            if r["p95_absolute_mm"] is not None
        ]

        summary = {
            "created_at": datetime.now().isoformat(
                timespec="seconds"
            ),
            "status": "SCAN_TO_IFC_RESIDUAL_DIAGNOSTIC",
            "scan_count": len(scan_files),
            "target_element_count": len(selected_guids),
            "target_triangle_count": len(triangles),
            "sample_limit_per_scan": MAX_POINTS_PER_SCAN,
            "random_seed": RANDOM_SEED,
            "residual_method": (
                "Absolute and signed vertical distance from sampled "
                "point to the closest upward-facing IFC target triangle "
                "whose XY projection contains the point."
            ),
            "valid_scan_count": len(valid_p95),
            "overall_scan_p95_median_mm": (
                float(np.median(valid_p95))
                if valid_p95 else None
            ),
            "overall_scan_p95_max_mm": (
                float(np.max(valid_p95))
                if valid_p95 else None
            ),
            "diagnostic_reference_mm": {
                "warning": P95_WARNING_MM,
                "review": P95_REVIEW_MM
            },
            "limitations": [
                "This is not independent survey-control registration validation.",
                "Only sampled points are analysed.",
                "Vertical residuals are not full 3D point-to-mesh distances.",
                "Points from furniture and obstructions may be included.",
                "The nearest target surface is selected where XY projections overlap.",
                "The method does not test line of sight or occlusion.",
                "IFC target classification remains provisional.",
                "Diagnostic reference values are not formal acceptance tolerances."
            ]
        }

        with open(
            output_folder / "04_registration_qa_summary.json",
            "w",
            encoding="utf-8"
        ) as f:
            json.dump(
                summary,
                f,
                indent=4
            )

        print("\nPROCESSING COMPLETED")
        print("====================")
        print(f"Output: {output_folder}")
        print(f"Scans: {len(scan_files)}")
        print(f"Valid scan statistics: {len(valid_p95)}")

        messagebox.showinfo(
            "Registration QA completed",
            f"Processed {len(scan_files)} scans.\n\n"
            f"Results:\n{output_folder}"
        )

    except Exception as exc:
        traceback.print_exc()

        messagebox.showerror(
            "Processing failed",
            str(exc)
        )


if __name__ == "__main__":
    main()
