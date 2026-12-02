
from __future__ import annotations

import csv
import json
import math
import re
import traceback
from collections import defaultdict
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

import numpy as np

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap, BoundaryNorm
    from matplotlib.patches import Patch
except ImportError:
    raise SystemExit(
        "Matplotlib is required.\n"
        "Install it with: py -m pip install matplotlib"
    )


# ============================================================
# CONFIGURATION
# ============================================================

GRID_SIZE_M = 0.1
PRIMARY_THRESHOLD_MM = 50

STRONG_MINIMUM_POINTS = 5
WEAK_MINIMUM_POINTS = 1

AREA_TOLERANCE_M2 = 0.0001

DPI = 220

THRESHOLDS_MM = [30, 50, 100, 150]


# ============================================================
# FILE DIALOGS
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


def load_csv(path):
    with open(path, "r", newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def save_csv(path, rows, fieldnames):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fieldnames,
            extrasaction="ignore"
        )
        writer.writeheader()
        writer.writerows(rows)


def to_float(value, default=0.0):
    try:
        if value is None or str(value).strip() == "":
            return default
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def to_int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def safe_name(value):
    value = str(value or "unknown")
    value = re.sub(r"[^A-Za-z0-9_-]+", "_", value)
    return value.strip("_")[:70] or "unknown"


# ============================================================
# DATA LOADING AND VALIDATION
# ============================================================

def index_rows(rows, source_name):
    indexed = {}

    for row in rows:
        try:
            key = (
                int(row["grid_col"]),
                int(row["grid_row"])
            )
        except (KeyError, TypeError, ValueError):
            raise ValueError(
                f"{source_name} is missing valid grid_col/grid_row values."
            )

        if key in indexed:
            raise ValueError(
                f"Duplicate grid cell {key} found in {source_name}."
            )

        indexed[key] = row

    return indexed


def load_and_merge(calibration_path, mask_path):
    calibration_rows = load_csv(calibration_path)
    mask_rows = load_csv(mask_path)

    if not calibration_rows:
        raise ValueError("Calibration CSV contains no records.")

    if not mask_rows:
        raise ValueError("Target mask CSV contains no records.")

    calibration = index_rows(
        calibration_rows,
        "Calibration CSV"
    )

    mask = index_rows(
        mask_rows,
        "Target mask CSV"
    )

    if set(calibration) != set(mask):
        missing_calibration = len(set(mask) - set(calibration))
        missing_mask = len(set(calibration) - set(mask))

        raise ValueError(
            "The calibration and target mask grids do not match.\n"
            f"Cells missing from calibration: {missing_calibration}\n"
            f"Cells missing from mask: {missing_mask}"
        )

    merged = []

    for key, mask_row in mask.items():
        cal_row = calibration[key]

        x = to_float(mask_row.get("centroid_x_m"))
        y = to_float(mask_row.get("centroid_y_m"))

        mask_area = to_float(mask_row.get("target_area_m2"))
        cal_area = to_float(cal_row.get("target_area_m2"))

        if abs(mask_area - cal_area) > AREA_TOLERANCE_M2:
            raise ValueError(
                f"Target area mismatch at grid cell {key}: "
                f"mask={mask_area}, calibration={cal_area}"
            )

        item = {
            "grid_col": key[0],
            "grid_row": key[1],
            "x": x,
            "y": y,
            "target_area_m2": mask_area,
            "cell_area_m2": to_float(
                mask_row.get("cell_area_m2")
            ),
            "target_fraction": to_float(
                mask_row.get("target_fraction")
            ),
            "target_status": str(
                mask_row.get("target_status", "")
            ),
        }

        for threshold in THRESHOLDS_MM:
            item[f"points_{threshold}mm"] = to_int(
                cal_row.get(f"points_within_{threshold}mm")
            )

        item["scans_50mm"] = to_int(
            cal_row.get("contributing_scans_50mm")
        )

        item["coverage_status_50mm"] = str(
            cal_row.get("coverage_status_50mm", "")
        )

        # Some versions may store the coverage status using
        # a different label. The point counts remain authoritative.
        item["coverage_50mm"] = classify_points(
            item["points_50mm"]
        )

        merged.append(item)

    return merged


# ============================================================
# CLASSIFICATION
# ============================================================

def classify_points(point_count):
    if point_count >= STRONG_MINIMUM_POINTS:
        return "STRONG_OBSERVED_CANDIDATE"

    if point_count >= WEAK_MINIMUM_POINTS:
        return "WEAK_OBSERVATION"

    return "NO_OBSERVED_FLOOR_RETURN"


def classify_scan_redundancy(scan_count):
    if scan_count <= 0:
        return "ZERO_SCANS"

    if scan_count == 1:
        return "ONE_SCAN"

    if scan_count <= 4:
        return "TWO_TO_FOUR_SCANS"

    return "FIVE_OR_MORE_SCANS"


# ============================================================
# MAP UTILITIES
# ============================================================

def make_base_axes(ax, rows, title):
    xs = [r["x"] for r in rows]
    ys = [r["y"] for r in rows]

    ax.set_title(title, fontsize=13, fontweight="bold")
    ax.set_xlabel("Project X coordinate (m)")
    ax.set_ylabel("Project Y coordinate (m)")

    ax.set_aspect("equal", adjustable="box")
    ax.grid(True, alpha=0.18, linewidth=0.4)

    if xs and ys:
        margin = GRID_SIZE_M * 2
        ax.set_xlim(min(xs) - margin, max(xs) + margin)
        ax.set_ylim(min(ys) - margin, max(ys) + margin)


def save_categorical_map(
    rows,
    output_path,
    title,
    category_field,
    categories,
    colors,
    legend_labels
):
    fig, ax = plt.subplots(figsize=(13, 10))

    for category, color in zip(categories, colors):
        selected = [
            r for r in rows
            if r[category_field] == category
            and r["target_area_m2"] > 0
        ]

        if not selected:
            continue

        ax.scatter(
            [r["x"] for r in selected],
            [r["y"] for r in selected],
            s=7,
            marker="s",
            c=color,
            linewidths=0,
            rasterized=True
        )

    make_base_axes(ax, rows, title)

    legend_items = [
        Patch(facecolor=color, label=label)
        for color, label in zip(colors, legend_labels)
    ]

    ax.legend(
        handles=legend_items,
        loc="upper left",
        framealpha=0.95,
        fontsize=9
    )

    fig.tight_layout()
    fig.savefig(output_path, dpi=DPI, bbox_inches="tight")
    plt.close(fig)


# ============================================================
# COVERAGE MAPS
# ============================================================

def create_primary_coverage_map(rows, output_folder):
    categories = [
        "STRONG_OBSERVED_CANDIDATE",
        "WEAK_OBSERVATION",
        "NO_OBSERVED_FLOOR_RETURN"
    ]

    colors = [
        "#238b45",
        "#f0ad35",
        "#d84a4a"
    ]

    labels = [
        "Strong observed candidate (5+ points)",
        "Weak observation (1–4 points)",
        "No observed floor return"
    ]

    save_categorical_map(
        rows,
        output_folder / "01_primary_coverage_50mm.png",
        "B4 Target Floor — 50 mm Proximity Coverage",
        "coverage_50mm",
        categories,
        colors,
        labels
    )


def create_redundancy_map(rows, output_folder):
    """
    Creates the scan-redundancy map with an external area summary legend.

    The plotted grid cells, category colours, coordinates, and map limits
    are unchanged. The figure canvas is widened to place the legend beside
    the map rather than over the map.
    """
    categories = [
        "ZERO_SCANS",
        "ONE_SCAN",
        "TWO_TO_FOUR_SCANS",
        "FIVE_OR_MORE_SCANS"
    ]

    colors = [
        "#d84a4a",
        "#f0ad35",
        "#72a8d8",
        "#238b45"
    ]

    labels = [
        "0 contributing scans",
        "1 contributing scan",
        "2–4 contributing scans",
        "5+ contributing scans"
    ]

    target_rows = [
        row for row in rows
        if row["target_area_m2"] > 0
    ]

    target_floor_area = sum(
        row["target_area_m2"] for row in target_rows
    )

    category_areas = {
        category: sum(
            row["target_area_m2"]
            for row in target_rows
            if row["scan_redundancy"] == category
        )
        for category in categories
    }

    # Reserve a separate panel on the right. No legend or statistics are
    # drawn over the map itself.
    fig = plt.figure(figsize=(16, 10))
    ax = fig.add_axes([0.07, 0.10, 0.66, 0.82])

    for category, color in zip(categories, colors):
        selected = [
            row for row in rows
            if row["scan_redundancy"] == category
            and row["target_area_m2"] > 0
        ]

        if not selected:
            continue

        ax.scatter(
            [row["x"] for row in selected],
            [row["y"] for row in selected],
            s=7,
            marker="s",
            c=color,
            linewidths=0,
            rasterized=True
        )

    make_base_axes(
        ax,
        rows,
        "B4 Target Floor — Scan Redundancy at 50 mm"
    )

    legend_items = []
    for category, color, label in zip(categories, colors, labels):
        area = category_areas[category]
        percentage = (
            area / target_floor_area * 100
            if target_floor_area else 0.0
        )
        legend_items.append(
            Patch(
                facecolor=color,
                label=(
                    f"{label} — "
                    f"{area:,.2f} m²  ({percentage:.2f}%)"
                )
            )
        )

    legend = ax.legend(
        handles=legend_items,
        title=(
            "SCAN REDUNDANCY — 50 mm"
            f"Target floor area: {target_floor_area:,.2f} m²"
        ),
        loc="upper left",
        bbox_to_anchor=(1.035, 1.0),
        borderaxespad=0,
        framealpha=0.98,
        fontsize=9,
        title_fontsize=10,
        labelspacing=1.35,
        handlelength=1.5,
        handletextpad=0.8
    )
    legend.get_frame().set_linewidth(0.8)

    output_path = output_folder / "02_scan_redundancy_50mm.png"
    fig.savefig(output_path, dpi=DPI, facecolor="white")
    plt.close(fig)


def create_sensitivity_maps(rows, output_folder):
    for threshold in THRESHOLDS_MM:
        field = f"coverage_{threshold}mm"

        categories = [
            "STRONG_OBSERVED_CANDIDATE",
            "WEAK_OBSERVATION",
            "NO_OBSERVED_FLOOR_RETURN"
        ]

        colors = [
            "#238b45",
            "#f0ad35",
            "#d84a4a"
        ]

        labels = [
            "Strong (5+ points)",
            "Weak (1–4 points)",
            "No observed floor return"
        ]

        save_categorical_map(
            rows,
            output_folder / f"03_sensitivity_{threshold}mm.png",
            f"B4 Target Floor — {threshold} mm Proximity Threshold",
            field,
            categories,
            colors,
            labels
        )


# ============================================================
# LOW-CONFIDENCE AREA REPORT
# ============================================================

def create_low_confidence_report(rows, output_folder):
    low_confidence = []

    for row in rows:
        if row["target_area_m2"] <= 0:
            continue

        points = row["points_50mm"]
        scans = row["scans_50mm"]

        if points == 0:
            reason = "NO_OBSERVED_FLOOR_RETURN"
            priority = "HIGH"

        elif scans <= 1:
            reason = "SINGLE_SCAN_OR_NO_SCAN_REDUNDANCY"
            priority = "HIGH"

        elif scans <= 4:
            reason = "LIMITED_SCAN_REDUNDANCY"
            priority = "MEDIUM"

        else:
            continue

        low_confidence.append({
            "grid_col": row["grid_col"],
            "grid_row": row["grid_row"],
            "centroid_x_m": row["x"],
            "centroid_y_m": row["y"],
            "target_area_m2": row["target_area_m2"],
            "points_within_50mm": points,
            "contributing_scans_50mm": scans,
            "coverage_status": row["coverage_50mm"],
            "confidence_issue": reason,
            "review_priority": priority
        })

    low_confidence.sort(
        key=lambda r: (
            0 if r["review_priority"] == "HIGH" else 1,
            -r["target_area_m2"]
        )
    )

    fields = [
        "grid_col",
        "grid_row",
        "centroid_x_m",
        "centroid_y_m",
        "target_area_m2",
        "points_within_50mm",
        "contributing_scans_50mm",
        "coverage_status",
        "confidence_issue",
        "review_priority"
    ]

    save_csv(
        output_folder / "04_low_confidence_cells.csv",
        low_confidence,
        fields
    )

    return low_confidence


# ============================================================
# ELEMENT GEOMETRY INVENTORY
# ============================================================

def create_element_geometry_inventory(mesh_path, output_folder):
    """
    Reports IFC mesh geometry by element.

    This is a geometry inventory only. It does not claim
    point-cloud coverage per element because the current
    calibration CSV does not preserve cell-to-element ownership.
    """

    data = np.load(mesh_path, allow_pickle=False)

    required = [
        "triangles",
        "source_global_ids",
        "source_names"
    ]

    for key in required:
        if key not in data:
            raise ValueError(
                f"Mesh NPZ is missing required array: {key}"
            )

    triangles = data["triangles"]
    global_ids = data["source_global_ids"]
    names = data["source_names"]

    inventory = defaultdict(
        lambda: {
            "name": "",
            "triangle_count": 0,
            "mesh_area_3d_m2": 0.0,
            "projected_area_sum_m2": 0.0,
            "min_z_m": float("inf"),
            "max_z_m": float("-inf")
        }
    )

    for i, triangle in enumerate(triangles):
        guid = str(global_ids[i])
        name = str(names[i])

        p0, p1, p2 = triangle

        cross = np.cross(p1 - p0, p2 - p0)
        area_3d = float(np.linalg.norm(cross) / 2.0)
        projected_area = float(abs(cross[2]) / 2.0)

        item = inventory[guid]
        item["name"] = name
        item["triangle_count"] += 1
        item["mesh_area_3d_m2"] += area_3d
        item["projected_area_sum_m2"] += projected_area

        item["min_z_m"] = min(
            item["min_z_m"],
            float(np.min(triangle[:, 2]))
        )

        item["max_z_m"] = max(
            item["max_z_m"],
            float(np.max(triangle[:, 2]))
        )

    output_rows = []

    for guid, item in inventory.items():
        output_rows.append({
            "global_id": guid,
            "name": item["name"],
            "triangle_count": item["triangle_count"],
            "mesh_area_3d_m2": round(
                item["mesh_area_3d_m2"], 6
            ),
            "projected_area_sum_m2": round(
                item["projected_area_sum_m2"], 6
            ),
            "min_z_m": round(item["min_z_m"], 6),
            "max_z_m": round(item["max_z_m"], 6)
        })

    output_rows.sort(
        key=lambda r: r["projected_area_sum_m2"],
        reverse=True
    )

    fields = [
        "global_id",
        "name",
        "triangle_count",
        "mesh_area_3d_m2",
        "projected_area_sum_m2",
        "min_z_m",
        "max_z_m"
    ]

    save_csv(
        output_folder / "05_ifc_element_geometry_inventory.csv",
        output_rows,
        fields
    )

    return output_rows


# ============================================================
# SUMMARY AND QA
# ============================================================

def calculate_summary(rows, low_confidence, element_inventory):
    target_rows = [
        r for r in rows
        if r["target_area_m2"] > 0
    ]

    total_target_area = sum(
        r["target_area_m2"] for r in target_rows
    )

    summary = {
        "created_at": datetime.now().isoformat(
            timespec="seconds"
        ),
        "status": "PROVISIONAL_SPATIAL_QA",
        "grid_size_m": GRID_SIZE_M,
        "primary_threshold_mm": PRIMARY_THRESHOLD_MM,
        "strong_minimum_points": STRONG_MINIMUM_POINTS,
        "weak_minimum_points": WEAK_MINIMUM_POINTS,
        "grid_cell_count": len(rows),
        "target_grid_cell_count": len(target_rows),
        "target_floor_area_m2": total_target_area,
        "threshold_results": {},
        "scan_redundancy_50mm": {},
        "low_confidence": {
            "cell_count": len(low_confidence),
            "area_m2": sum(
                r["target_area_m2"]
                for r in low_confidence
            )
        },
        "ifc_element_geometry": {
            "element_count": len(element_inventory),
            "triangle_count": sum(
                r["triangle_count"]
                for r in element_inventory
            )
        },
        "limitations": [
            "Maps use grid-cell centroid symbols and do not draw exact clipped cell boundaries.",
            "Point proximity does not prove unobstructed floor visibility.",
            "Strong classification is based on total qualifying point count, not independent scan count.",
            "Scan redundancy is reported separately.",
            "IFC element inventory is geometric only; it is not an element-level point-cloud coverage report.",
            "Target surface classification remains provisional."
        ]
    }

    for threshold in THRESHOLDS_MM:
        point_field = f"points_{threshold}mm"

        strong_area = 0.0
        weak_area = 0.0
        no_return_area = 0.0

        for row in target_rows:
            points = row[point_field]
            area = row["target_area_m2"]

            if points >= STRONG_MINIMUM_POINTS:
                strong_area += area
            elif points >= WEAK_MINIMUM_POINTS:
                weak_area += area
            else:
                no_return_area += area

        observed_area = strong_area + weak_area

        summary["threshold_results"][str(threshold)] = {
            "strong_area_m2": strong_area,
            "weak_area_m2": weak_area,
            "observed_area_m2": observed_area,
            "no_observed_floor_return_area_m2": no_return_area,
            "observed_area_percentage": (
                observed_area / total_target_area * 100
                if total_target_area else 0
            ),
            "no_return_area_percentage": (
                no_return_area / total_target_area * 100
                if total_target_area else 0
            )
        }

    redundancy_groups = {
        "ZERO_SCANS": 0.0,
        "ONE_SCAN": 0.0,
        "TWO_TO_FOUR_SCANS": 0.0,
        "FIVE_OR_MORE_SCANS": 0.0
    }

    for row in target_rows:
        category = row["scan_redundancy"]
        redundancy_groups[category] += row["target_area_m2"]

    summary["scan_redundancy_50mm"] = {
        key: {
            "area_m2": area,
            "percentage": (
                area / total_target_area * 100
                if total_target_area else 0
            )
        }
        for key, area in redundancy_groups.items()
    }

    return summary


# ============================================================
# MAIN
# ============================================================

def main():
    root = tk.Tk()
    root.withdraw()

    messagebox.showinfo(
        "B4 Coverage Visualization",
        "Select the target-specific calibration CSV."
    )

    calibration_path = choose_file(
        "Select target surface calibration CSV",
        [("CSV files", "*.csv"), ("All files", "*.*")]
    )

    if not calibration_path:
        return

    mask_path = choose_file(
        "Select B4 target grid mask CSV",
        [("CSV files", "*.csv"), ("All files", "*.*")]
    )

    if not mask_path:
        return

    mesh_path = choose_file(
        "Select B4 floor surface mesh NPZ",
        [("NPZ files", "*.npz"), ("All files", "*.*")]
    )

    if not mesh_path:
        return

    output_folder = choose_folder(
        "Select output folder for visualization results"
    )

    if not output_folder:
        return

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    output_folder = (
        output_folder /
        f"b4_spatial_qa_{timestamp}"
    )

    output_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    try:
        print("Loading and validating CSV files...")

        rows = load_and_merge(
            calibration_path,
            mask_path
        )

        print(f"Loaded {len(rows):,} grid cells.")

        # Classify all distance thresholds.
        for row in rows:
            for threshold in THRESHOLDS_MM:
                row[f"coverage_{threshold}mm"] = classify_points(
                    row[f"points_{threshold}mm"]
                )

            row["scan_redundancy"] = classify_scan_redundancy(
                row["scans_50mm"]
            )

        print("Generating 50 mm coverage map...")
        create_primary_coverage_map(
            rows,
            output_folder
        )

        print("Generating scan redundancy map...")
        create_redundancy_map(
            rows,
            output_folder
        )

        print("Generating distance sensitivity maps...")
        create_sensitivity_maps(
            rows,
            output_folder
        )

        print("Generating low-confidence report...")
        low_confidence = create_low_confidence_report(
            rows,
            output_folder
        )

        print("Generating IFC element geometry inventory...")
        element_inventory = create_element_geometry_inventory(
            mesh_path,
            output_folder
        )

        print("Calculating QA summary...")
        summary = calculate_summary(
            rows,
            low_confidence,
            element_inventory
        )

        summary["input_files"] = {
            "calibration_csv": str(calibration_path),
            "target_mask_csv": str(mask_path),
            "mesh_npz": str(mesh_path)
        }

        summary_path = (
            output_folder /
            "06_spatial_qa_summary.json"
        )

        with open(
            summary_path,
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
        print(f"Output folder: {output_folder}")
        print(
            "Target floor area: "
            f"{summary['target_floor_area_m2']:,.3f} m²"
        )

        result_50 = summary["threshold_results"]["50"]

        print(
            "Observed candidate area at 50 mm: "
            f"{result_50['observed_area_m2']:,.3f} m²"
        )

        print(
            "Observed candidate percentage: "
            f"{result_50['observed_area_percentage']:.2f}%"
        )

        print(
            "Low-confidence cells: "
            f"{len(low_confidence):,}"
        )

        messagebox.showinfo(
            "Processing completed",
            "Spatial QA outputs generated successfully.\n\n"
            f"Output folder:\n{output_folder}\n\n"
            f"50 mm observed candidate: "
            f"{result_50['observed_area_percentage']:.2f}%"
        )

    except Exception as exc:
        traceback.print_exc()

        messagebox.showerror(
            "Processing failed",
            f"{exc}\n\n"
            "See the terminal for the full error."
        )


if __name__ == "__main__":
    main()
