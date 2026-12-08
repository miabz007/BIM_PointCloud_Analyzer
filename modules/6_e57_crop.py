#!/usr/bin/env python3
"""
BIM PointCloud Analyzer - E57 to spatial crop (Phase 1)

Reads an E57 one scan at a time, keeps points inside a buffered IFC
analysis boundary, and writes one float32 XYZ NumPy file per scan.

IMPORTANT
- pye57.read_scan() is called with its default transform behaviour.
  In the tested environment this returned world/project coordinates.
  Do NOT apply the scanner pose a second time.
- This script does NOT classify floor coverage. It only creates a spatially
  cropped working dataset for the next IFC surface comparison stage.
- Keep the original E57 and IFC files unchanged.

Install in the project's venv:
    py -m pip install pye57 numpy shapely

Run:
    py modules\\e57_crop.py
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

import numpy as np
import pye57
from shapely.geometry import shape
from shapely import contains_xy


# ---------------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------------

# First run: process only the five representative scans already inspected.
# After checking the outputs, change this to None to process all 236 scans.
SCAN_INDICES = None

# Retain a small buffer around the BIM boundary to avoid premature edge loss.
# The original unbuffered IFC boundary remains the final analysis boundary.
BOUNDARY_BUFFER_M = 0.50

# Output points are stored as float32 XYZ in project coordinates (metres).
OUTPUT_SUBFOLDER = "e57_cropped"

# ---------------------------------------------------------------------------


def choose_file(title: str, filetypes):
    env_key = "BPA_E57_PATH" if "E57" in title.upper() else "BPA_CROP_BOUNDARY"
    configured = os.environ.get(env_key)
    if configured:
        return Path(configured)
    path = filedialog.askopenfilename(title=title, filetypes=filetypes)
    if not path:
        raise RuntimeError(f"No file selected: {title}")
    return Path(path)


def choose_folder(title: str):
    configured = os.environ.get("BPA_CROP_OUTPUT_ROOT")
    if configured:
        return Path(configured)
    path = filedialog.askdirectory(title=title, mustexist=True)
    if not path:
        raise RuntimeError(f"No folder selected: {title}")
    return Path(path)


def load_analysis_boundary(path: Path):
    with path.open("r", encoding="utf-8") as f:
        gj = json.load(f)

    features = gj.get("features", [])
    if not features:
        raise ValueError("GeoJSON contains no features.")

    geometries = []
    for feature in features:
        geom_data = feature.get("geometry")
        if geom_data:
            geometries.append(shape(geom_data))

    if not geometries:
        raise ValueError("No valid geometries found in GeoJSON.")

    # The expected input is the approved target_footprint.geojson (one Polygon/MultiPolygon).
    # unary_union is used for safety if the file contains multiple features.
    from shapely.ops import unary_union
    boundary = unary_union(geometries)

    if boundary.is_empty or not boundary.is_valid:
        raise ValueError("The IFC analysis boundary is empty or invalid.")

    return boundary


def main():
    root = tk.Tk()
    root.withdraw()

    e57_path = choose_file(
        "Select the original E57 file",
        [("E57 point cloud", "*.e57"), ("All files", "*.*")]
    )
    boundary_path = choose_file(
        "Select floor_union.geojson",
        [("GeoJSON", "*.geojson"), ("All files", "*.*")]
    )
    output_root = choose_folder("Select the project working/output folder")

    boundary = load_analysis_boundary(boundary_path)
    buffer_m = float(os.environ.get("BPA_CROP_BUFFER_M", BOUNDARY_BUFFER_M))
    buffered_boundary = boundary.buffer(buffer_m)

    out_dir = output_root / OUTPUT_SUBFOLDER
    out_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 72)
    print("BIM POINTCLOUD ANALYZER - E57 SPATIAL CROP")
    print("=" * 72)
    print(f"E57:              {e57_path}")
    print(f"IFC boundary:     {boundary_path}")
    print(f"Output:           {out_dir}")
    print(f"Boundary area:    {boundary.area:,.3f} m2")
    print(f"Buffer:           {buffer_m:.2f} m")
    print(f"Buffered area:    {buffered_boundary.area:,.3f} m2")
    print(f"Scan selection:   {SCAN_INDICES if SCAN_INDICES is not None else 'ALL'}")
    print()
    print("Opening E57. Each scan will be read and released individually.")
    print("Do not open the E57 in another application during this process.")

    started = time.time()
    e57 = pye57.E57(str(e57_path))
    scan_count = e57.scan_count

    if SCAN_INDICES is None:
        indices = list(range(scan_count))
    else:
        indices = SCAN_INDICES
        invalid = [i for i in indices if i < 0 or i >= scan_count] # type: ignore
        if invalid:
            raise ValueError(f"Invalid scan indices {invalid}; E57 has {scan_count} scans.")

    records = []
    total_input_points = 0
    total_valid_points = 0
    total_kept_points = 0
    all_min = np.array([np.inf, np.inf, np.inf], dtype=np.float64)
    all_max = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float64)

    print(f"E57 scan count:   {scan_count}")
    print(f"Scans to process: {len(indices)}")
    print("-" * 72)

    for sequence, scan_index in enumerate(indices, start=1):
        scan_started = time.time()
        print(f"[{sequence}/{len(indices)}] Reading scan {scan_index} ...", flush=True)

        # In the tested pye57 environment this call returns transformed
        # project/world coordinates. Do not multiply by the pose again.
        data = e57.read_scan(scan_index, ignore_missing_fields=True)

        if not all(k in data for k in ("cartesianX", "cartesianY", "cartesianZ")):
            raise RuntimeError(
                f"Scan {scan_index} is missing one or more Cartesian coordinate arrays."
            )

        x = np.asarray(data["cartesianX"])
        y = np.asarray(data["cartesianY"])
        z = np.asarray(data["cartesianZ"])

        input_count = int(x.size)
        total_input_points += input_count

        finite = np.isfinite(x) & np.isfinite(y) & np.isfinite(z)
        valid_count = int(np.count_nonzero(finite))
        total_valid_points += valid_count

        if valid_count:
            # Use finite coordinates only for bounds and point-in-polygon.
            xf = x[finite]
            yf = y[finite]
            zf = z[finite]

            scan_min = np.array(
                [float(xf.min()), float(yf.min()), float(zf.min())],
                dtype=np.float64
            )
            scan_max = np.array(
                [float(xf.max()), float(yf.max()), float(zf.max())],
                dtype=np.float64
            )
            all_min = np.minimum(all_min, scan_min)
            all_max = np.maximum(all_max, scan_max)

            # Shapely 2 vectorized XY test; no Z threshold is applied here.
            inside = contains_xy(buffered_boundary, xf, yf)
            kept_count = int(np.count_nonzero(inside))

            if kept_count:
                xyz = np.empty((kept_count, 3), dtype=np.float32)
                xyz[:, 0] = xf[inside]
                xyz[:, 1] = yf[inside]
                xyz[:, 2] = zf[inside]

                output_file = out_dir / f"scan_{scan_index:03d}_xyz.npy"
                np.save(output_file, xyz, allow_pickle=False)
                output_bytes = output_file.stat().st_size
            else:
                output_file = None
                output_bytes = 0

            del xf, yf, zf, finite, inside
        else:
            scan_min = [None, None, None]
            scan_max = [None, None, None]
            kept_count = 0
            output_file = None
            output_bytes = 0

        total_kept_points += kept_count

        record = {
            "scan_index": int(scan_index),
            "input_points": input_count,
            "finite_points": valid_count,
            "points_inside_buffered_boundary": kept_count,
            "source_bounds_xyz": {
                "min": scan_min.tolist() if isinstance(scan_min, np.ndarray) else scan_min,
                "max": scan_max.tolist() if isinstance(scan_max, np.ndarray) else scan_max,
            },
            "output_file": output_file.name if output_file else None,
            "output_size_bytes": output_bytes,
            "elapsed_seconds": round(time.time() - scan_started, 2),
        }
        records.append(record)

        pct = (kept_count / valid_count * 100.0) if valid_count else 0.0
        print(
            f"    input={input_count:,} | finite={valid_count:,} | "
            f"kept={kept_count:,} ({pct:.2f}%) | "
            f"time={record['elapsed_seconds']:.1f}s",
            flush=True
        )

        # Release large arrays before loading the next scan.
        del data, x, y, z
        if "xyz" in locals():
            del xyz # type: ignore

    elapsed = time.time() - started

    if not math.isfinite(float(all_min[0])):
        bounds_min = None
        bounds_max = None
    else:
        bounds_min = all_min.tolist()
        bounds_max = all_max.tolist()

    summary = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "source_e57": str(e57_path),
        "source_e57_size_bytes": e57_path.stat().st_size,
        "source_scan_count": int(scan_count),
        "processed_scan_indices": indices,
        "processed_scan_count": len(indices),
        "boundary_geojson": str(boundary_path),
        "boundary_area_m2": float(boundary.area),
        "buffer_m": float(buffer_m),
        "buffered_boundary_area_m2": float(buffered_boundary.area),
        "coordinate_note": (
            "XYZ values are written as float32 in the coordinate system returned "
            "by pye57.read_scan(). The tested read_scan call returned project/world "
            "coordinates. No additional scanner pose transform was applied."
        ),
        "output_format": "NumPy .npy, float32, columns [X, Y, Z], metres",
        "total_input_points": total_input_points,
        "total_finite_points": total_valid_points,
        "total_points_inside_buffered_boundary": total_kept_points,
        "overall_source_bounds_xyz": {
            "min": bounds_min,
            "max": bounds_max,
        },
        "elapsed_seconds": round(elapsed, 2),
        "scans": records,
        "coverage_status": "SPATIAL_CROP_ONLY_NOT_FLOOR_CLASSIFIED",
    }

    summary_path = out_dir / "crop_summary.json"
    with summary_path.open("w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    print()
    print("=" * 72)
    print("CROP COMPLETE")
    print("=" * 72)
    print(f"Scans processed:  {len(indices)}")
    print(f"Input points:     {total_input_points:,}")
    print(f"Finite points:    {total_valid_points:,}")
    print(f"Points retained:  {total_kept_points:,}")
    print(f"Elapsed:          {elapsed / 60:.1f} minutes")
    print(f"Summary:          {summary_path}")
    print()
    if SCAN_INDICES is not None:
        print("This was the five-scan pilot. Inspect the .npy files and summary.")
        print("If the result looks correct, set SCAN_INDICES = None and run again.")
    else:
        print("All selected scans have been spatially cropped.")
    print()
    print("NEXT: build the IFC triangulated floor-surface reference and compare")
    print("cropped XYZ points against the local BIM surface height.")

    messagebox.showinfo(
        "E57 crop complete",
        f"Processed {len(indices)} scans.\n"
        f"Retained {total_kept_points:,} points.\n\n"
        f"Summary:\n{summary_path}"
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        traceback.print_exc()
        try:
            messagebox.showerror("E57 crop failed", str(exc))
        except Exception:
            pass
        sys.exit(1)
