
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



def load_classification_overlay(classification_path, footprint_path):
    """Load element boundaries and classify each feature as approved/excluded."""
    if not classification_path or not footprint_path:
        return None
    with open(classification_path, newline='', encoding='utf-8-sig') as f:
        class_rows = list(csv.DictReader(f))
    if not class_rows:
        raise ValueError('Classification CSV contains no records.')
    if not {'global_id', 'include_in_target'}.issubset(class_rows[0]):
        raise ValueError('Classification CSV must contain global_id and include_in_target.')
    decisions = {}
    for row in class_rows:
        gid = str(row.get('global_id') or '').strip()
        val = str(row.get('include_in_target') or '').strip().casefold()
        if not gid:
            continue
        if val in {'true', 'yes', 'y', '1', 'include', 'included'}:
            decisions[gid] = 'APPROVED'
        elif val in {'false', 'no', 'n', '0', 'exclude', 'excluded'}:
            decisions[gid] = 'EXCLUDED'
        else:
            decisions[gid] = 'UNRESOLVED'
    with open(footprint_path, encoding='utf-8-sig') as f:
        geo = json.load(f)
    if geo.get('type') != 'FeatureCollection':
        raise ValueError('Footprint file must be a GeoJSON FeatureCollection.')
    overlays = {'APPROVED': [], 'EXCLUDED': [], 'UNRESOLVED': []}
    seen = set()
    for feature in geo.get('features', []):
        props = feature.get('properties') or {}
        gid = str(props.get('global_id') or '').strip()
        geom = feature.get('geometry') or {}
        if not gid or not geom:
            continue
        category = decisions.get(gid)
        if category is None:
            # Do not silently show unclassified geometry as approved/excluded.
            category = 'UNRESOLVED'
        overlays[category].append(geom)
        seen.add(gid)
    missing_approved = sorted(g for g, d in decisions.items() if d == 'APPROVED' and g not in seen)
    if missing_approved:
        raise ValueError(
            f'{len(missing_approved)} TRUE elements have no geometry in the selected GeoJSON. '
            f'Examples: {", ".join(missing_approved[:8])}'
        )
    return overlays


def _plot_ring(ax, ring, color, linewidth, linestyle, zorder):
    if not ring or len(ring) < 2:
        return
    ax.plot([p[0] for p in ring], [p[1] for p in ring], color=color,
            linewidth=linewidth, linestyle=linestyle, zorder=zorder)


def _plot_geometry_outline(ax, geometry, color, linewidth, linestyle, zorder):
    kind = geometry.get('type')
    coords = geometry.get('coordinates', [])
    if kind == 'Polygon':
        polygons = [coords]
    elif kind == 'MultiPolygon':
        polygons = coords
    elif kind == 'GeometryCollection':
        for child in geometry.get('geometries', []):
            _plot_geometry_outline(ax, child, color, linewidth, linestyle, zorder)
        return
    else:
        return
    for polygon in polygons:
        for ring in polygon:
            _plot_ring(ax, ring, color, linewidth, linestyle, zorder)


def draw_classification_overlay(ax, overlays):
    if not overlays:
        return
    styles = {
        'APPROVED': ('#00e5ff', 0.65, 'solid', 20),
        'EXCLUDED': ('#777777', 0.45, 'dashed', 18),
        'UNRESOLVED': ('#b000ff', 0.55, 'dotted', 19),
    }
    for category, geometries in overlays.items():
        color, width, style, zorder = styles[category]
        for geometry in geometries:
            _plot_geometry_outline(ax, geometry, color, width, style, zorder)


def save_categorical_map(
    rows,
    output_path,
    title,
    category_field,
    categories,
    colors,
    legend_labels,
    classification_overlay=None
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

    draw_classification_overlay(ax, classification_overlay)
    make_base_axes(ax, rows, title)

    legend_items = [
        Patch(facecolor=color, label=label)
        for color, label in zip(colors, legend_labels)
    ]
    if classification_overlay:
        from matplotlib.lines import Line2D
        legend_items.extend([
            Line2D([0], [0], color="#00e5ff", linewidth=1.2, label="TRUE — approved IFC element boundary"),
            Line2D([0], [0], color="#777777", linewidth=1.0, linestyle="--", label="FALSE — excluded IFC element boundary"),
        ]) # type: ignore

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

def create_primary_coverage_map(rows, output_folder, classification_overlay=None):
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
        labels,
        classification_overlay
    )


def create_redundancy_map(rows, output_folder, classification_overlay=None):
    """Create the redundancy map with the IFC target-floor outline."""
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

    fig, ax = plt.subplots(figsize=(16, 10))

    target_rows = [r for r in rows if r["target_area_m2"] > 0]
    total_target_area = sum(r["target_area_m2"] for r in target_rows)

    # Keep the original redundancy cell colouring.
    for category, color in zip(categories, colors):
        selected = [r for r in target_rows if r["scan_redundancy"] == category]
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

    # Build a binary raster from the same target-grid mask used by the analysis.
    # The red contour therefore outlines the IFC target-floor mask at grid
    # resolution; it is not an exact vector/CAD boundary.
    if target_rows:
        min_col = min(r["grid_col"] for r in rows)
        max_col = max(r["grid_col"] for r in rows)
        min_row = min(r["grid_row"] for r in rows)
        max_row = max(r["grid_row"] for r in rows)
        target_mask = np.zeros(
            (max_row - min_row + 1, max_col - min_col + 1),
            dtype=np.uint8
        )
        for r in target_rows:
            target_mask[r["grid_row"] - min_row, r["grid_col"] - min_col] = 1

        # Grid centroids are regularly spaced at GRID_SIZE_M.
        x0 = min(r["x"] - (r["grid_col"] - min_col) * GRID_SIZE_M for r in rows)
        y0 = min(r["y"] - (r["grid_row"] - min_row) * GRID_SIZE_M for r in rows)
        x_centres = x0 + np.arange(target_mask.shape[1]) * GRID_SIZE_M
        y_centres = y0 + np.arange(target_mask.shape[0]) * GRID_SIZE_M

        if target_mask.shape[0] > 1 and target_mask.shape[1] > 1:
            ax.contour(
                x_centres,
                y_centres,
                target_mask,
                levels=[0.5],
                colors=["black"],
                linewidths=0.3,
                zorder=10
            )

    draw_classification_overlay(ax, classification_overlay)
    make_base_axes(ax, rows, "Target Floor — Scan Redundancy at 50 mm")

    from matplotlib.lines import Line2D
    # Put the complete legend outside the map so no map cells are covered.
    # Each redundancy category includes its area and percentage.
    area_by_category = {category: 0.0 for category in categories}
    for r in target_rows:
        area_by_category[r["scan_redundancy"]] += r["target_area_m2"]

    legend_items = []
    for category, color, label in zip(categories, colors, labels):
        area = area_by_category[category]
        pct = area / total_target_area * 100 if total_target_area else 0.0
        legend_items.append(
            Patch(facecolor=color,
                  label=f"{label}: {area:,.2f} m² ({pct:.2f}%)")
        )
    legend_items.append(
        Line2D([0], [0], color="black", linewidth=1.0,
               label="IFC target-floor boundary (grid-mask outline)")
    )
    if classification_overlay:
        legend_items.extend([
            Line2D([0], [0], color="#00e5ff", linewidth=1.2, label="TRUE — approved element"),
            Line2D([0], [0], color="#777777", linewidth=1.0, linestyle="--", label="FALSE — excluded element"),
        ])

    fig.legend(
        handles=legend_items,
        loc="upper left",
        bbox_to_anchor=(0.755, 0.88),
        frameon=True,
        framealpha=0.95,
        fontsize=8.5,
        title=f"Target floor area: {total_target_area:,.2f} m²"
    )

    fig.subplots_adjust(right=0.73)
    fig.savefig(
        output_folder / "02_scan_redundancy_50mm.png",
        dpi=DPI,
        bbox_inches="tight"
    )
    plt.close(fig)


def create_sensitivity_maps(rows, output_folder, classification_overlay=None):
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
            labels,
            classification_overlay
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



def create_classification_overlay_audit(classification_path, footprint_path, output_folder):
    """Create a row-level audit of classification decisions vs footprint availability."""
    with open(classification_path, newline='', encoding='utf-8-sig') as f:
        class_rows = list(csv.DictReader(f))
    with open(footprint_path, encoding='utf-8-sig') as f:
        geo = json.load(f)
    available = defaultdict(int)
    for feature in geo.get('features', []):
        props = feature.get('properties') or {}
        gid = str(props.get('global_id') or '').strip()
        if gid and feature.get('geometry'):
            available[gid] += 1
    fields = ['global_id','name','ifc_type','include_in_target','decision_status','geometry_status','geojson_feature_count','visualization_layer']
    output=[]
    for row in class_rows:
        gid=str(row.get('global_id') or '').strip()
        val=str(row.get('include_in_target') or '').strip().casefold()
        layer = 'TRUE_APPROVED' if val in {'true','yes','y','1','include','included'} else ('FALSE_EXCLUDED' if val in {'false','no','n','0','exclude','excluded'} else 'UNRESOLVED')
        output.append({
            'global_id':gid,'name':row.get('name',''),'ifc_type':row.get('ifc_type',''),
            'include_in_target':row.get('include_in_target',''),'decision_status':row.get('decision_status',''),
            'geometry_status':row.get('geometry_status',''),'geojson_feature_count':available.get(gid,0),
            'visualization_layer':layer if available.get(gid,0) else layer+'_NO_GEOMETRY'
        })
    save_csv(output_folder/'07_classification_geometry_audit.csv',output,fields)
    return output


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

    classification_path = choose_file(
        "Select reviewed surface_classification.csv (Cancel to skip IFC element outlines)",
        [("CSV files", "*.csv"), ("All files", "*.*")]
    )
    footprint_path = None
    if classification_path:
        footprint_path = choose_file(
            "Select floor_element_footprints.geojson (or approved/excluded footprint GeoJSON)",
            [("GeoJSON files", "*.geojson *.json"), ("All files", "*.*")]
        )
        if not footprint_path:
            classification_path = None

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

        classification_overlay = None
        if classification_path and footprint_path:
            print("Loading TRUE/FALSE IFC element outlines...")
            classification_overlay = load_classification_overlay(classification_path, footprint_path)
            create_classification_overlay_audit(classification_path, footprint_path, output_folder)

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
            output_folder,
            classification_overlay
        )

        print("Generating scan redundancy map...")
        create_redundancy_map(
            rows,
            output_folder,
            classification_overlay
        )

        print("Generating distance sensitivity maps...")
        create_sensitivity_maps(
            rows,
            output_folder,
            classification_overlay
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
            "mesh_npz": str(mesh_path),
            "classification_csv": str(classification_path) if classification_path else None,
            "footprint_geojson": str(footprint_path) if footprint_path else None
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
