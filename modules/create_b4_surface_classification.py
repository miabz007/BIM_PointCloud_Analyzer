
from __future__ import annotations

import csv
import re
from pathlib import Path
from tkinter import Tk, filedialog, messagebox
from datetime import datetime


# ------------------------------------------------------------
# B4 IFC SURFACE CLASSIFICATION GENERATOR
#
# Reads the existing IFC mesh element inventory CSV.
# Creates a proposed classification CSV.
#
# Does NOT modify the IFC, NPZ, E57, grid or existing reports.
# ------------------------------------------------------------

EXPECTED_FLOOR_KEYWORDS = (
    "CSFH",
    "CT1",
    "CT3",
    "CPT",
)

BASE_FLOOR_MAX_Z_M = 35.35
ELEVATED_REVIEW_MIN_Z_M = 35.50


def normalize(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def find_column(headers, candidates):
    normalized = {normalize(h): h for h in headers}

    for candidate in candidates:
        key = normalize(candidate)
        if key in normalized:
            return normalized[key]

    return None


def get_float(row, column):
    if not column:
        return None

    value = row.get(column, "")

    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def classify_element(name, mean_z):
    text = str(name).upper()

    # Explicit non-target surfaces.
    if "PLANTER" in text:
        return (
            "PLANTER",
            False,
            "PROPOSED_EXCLUDE",
            "Planter surface; excluded from ordinary building floor target."
        )

    if "ASPHALT" in text or "ROAD" in text:
        return (
            "ROAD",
            False,
            "PROPOSED_EXCLUDE",
            "Road/asphalt surface; excluded from ordinary building floor target."
        )

    # Generic slabs are not automatically treated as floor.
    if "GENERIC SLAB" in text or "GENERIC" in text:
        return (
            "RAISED_OR_UNCLASSIFIED",
            False,
            "REVIEW_REQUIRED",
            "Generic slab description; verify its physical purpose and elevation."
        )

    # Known finish types at the expected B4 floor elevation.
    matched_finish = next(
        (keyword for keyword in EXPECTED_FLOOR_KEYWORDS
         if keyword in text),
        None
    )

    if matched_finish:
        if mean_z is None:
            return (
                "FLOOR",
                False,
                "REVIEW_REQUIRED",
                "Known floor finish, but mean elevation is unavailable."
            )

        if mean_z <= BASE_FLOOR_MAX_Z_M:
            return (
                "FLOOR",
                True,
                "PROPOSED_INCLUDE",
                f"Recognised {matched_finish} finish at expected B4 floor elevation."
            )

        if mean_z >= ELEVATED_REVIEW_MIN_Z_M:
            return (
                "RAISED",
                False,
                "REVIEW_REQUIRED",
                "Known finish type but substantially elevated; verify whether it is a platform or another floor level."
            )

        return (
            "FLOOR",
            False,
            "REVIEW_REQUIRED",
            "Known finish type, but elevation is between the automatic inclusion and elevated-review limits."
        )

    return (
        "OTHER",
        False,
        "REVIEW_REQUIRED",
        "No automatic classification rule matched this element."
    )


def main():
    root = Tk()
    root.withdraw()

    messagebox.showinfo(
        "B4 Surface Classification",
        "Select b4_mesh_element_inventory.csv"
    )

    input_path = filedialog.askopenfilename(
        title="Select IFC mesh element inventory",
        filetypes=[("CSV files", "*.csv"), ("All files", "*.*")]
    )

    if not input_path:
        return

    input_path = Path(input_path)

    with input_path.open(
        "r",
        newline="",
        encoding="utf-8-sig"
    ) as file:
        reader = csv.DictReader(file)
        rows = list(reader)
        headers = reader.fieldnames or []

    if not rows:
        messagebox.showerror("Error", "The selected CSV contains no data.")
        return

    # Flexible column detection.
    guid_col = find_column(
        headers,
        ["global_id", "guid", "ifc_global_id", "source_global_id"]
    )

    name_col = find_column(
        headers,
        ["name", "source_name", "element_name", "ifc_name"]
    )

    min_z_col = find_column(
        headers,
        ["min_z_m", "z_min_m", "minimum_z_m", "min_vertex_z_m"]
    )

    max_z_col = find_column(
        headers,
        ["max_z_m", "z_max_m", "maximum_z_m", "max_vertex_z_m"]
    )

    mean_z_col = find_column(
        headers,
        ["mean_z_m", "average_z_m", "avg_z_m"]
    )

    if not guid_col or not name_col:
        messagebox.showerror(
            "Missing columns",
            "Could not identify the Global ID and element Name columns.\n\n"
            f"Detected headers:\n{headers}"
        )
        return

    output_rows = []
    seen_guids = set()
    duplicate_guids = []

    for row in rows:
        guid = str(row.get(guid_col, "")).strip()
        name = str(row.get(name_col, "")).strip()

        if not guid:
            continue

        if guid in seen_guids:
            duplicate_guids.append(guid)
        seen_guids.add(guid)

        mean_z = get_float(row, mean_z_col)

        if mean_z is None:
            min_z = get_float(row, min_z_col)
            max_z = get_float(row, max_z_col)

            if min_z is not None and max_z is not None:
                mean_z = (min_z + max_z) / 2.0

        classification, include, status, reason = classify_element(
            name,
            mean_z
        )

        output_rows.append({
            "global_id": guid,
            "name": name,
            "classification": classification,
            "include_in_target": str(include).upper(),
            "review_status": status,
            "mean_z_m": (
                f"{mean_z:.6f}" if mean_z is not None else ""
            ),
            "notes": reason,
            "decision_status": "AUTO_PROPOSAL_NOT_USER_VERIFIED"
        })

    output_path = input_path.parent / "b4_surface_classification.csv"

    if output_path.exists():
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = input_path.parent / (
            f"b4_surface_classification_{timestamp}.csv"
        )

    fieldnames = [
        "global_id",
        "name",
        "classification",
        "include_in_target",
        "review_status",
        "mean_z_m",
        "notes",
        "decision_status"
    ]

    with output_path.open(
        "w",
        newline="",
        encoding="utf-8-sig"
    ) as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(output_rows)

    counts = {}

    for row in output_rows:
        key = row["review_status"]
        counts[key] = counts.get(key, 0) + 1

    summary = (
        f"Classification file created:\n\n{output_path}\n\n"
        f"Elements processed: {len(output_rows)}\n"
        f"Proposed include: {counts.get('PROPOSED_INCLUDE', 0)}\n"
        f"Proposed exclude: {counts.get('PROPOSED_EXCLUDE', 0)}\n"
        f"Require review: {counts.get('REVIEW_REQUIRED', 0)}\n"
    )

    if duplicate_guids:
        summary += (
            f"\nWARNING: {len(duplicate_guids)} duplicate Global IDs found."
        )

    messagebox.showinfo("Classification complete", summary)


if __name__ == "__main__":
    main()
