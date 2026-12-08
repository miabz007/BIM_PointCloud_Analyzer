"""
Generic IFC surface-classification template generator.

Reads element_inventory.csv from Phase 2 and creates a reviewable
surface_classification.csv. It deliberately does NOT decide which elements
belong in target floor coverage: include_in_target is left blank until reviewed.
"""

from pathlib import Path
import csv
import json
import os
import tkinter as tk
from tkinter import filedialog, messagebox
from collections import Counter


def choose_file():
    configured = os.environ.get("BPA_INVENTORY_CSV")
    if configured:
        return Path(configured)
    root = tk.Tk()
    root.withdraw()
    value = filedialog.askopenfilename(
        title="Select Phase 2 element_inventory.csv",
        filetypes=[("CSV files", "*.csv"), ("All files", "*.*")]
    )
    root.destroy()
    return Path(value) if value else None


def choose_folder():
    configured = os.environ.get("BPA_CLASSIFICATION_OUTPUT_DIR")
    if configured:
        return Path(configured)
    root = tk.Tk()
    root.withdraw()
    value = filedialog.askdirectory(title="Select output folder for classification")
    root.destroy()
    return Path(value) if value else None


def suggest_class(row):
    name = (row.get("name") or "").casefold()
    if "planter" in name:
        return "PLANTER", "Name contains planter; verify whether this is in scope."
    if "asphalt" in name or "road" in name or "carriageway" in name:
        return "ROAD_OR_PAVEMENT", "Name suggests road or pavement; verify project scope."
    if "generic" in name:
        return "GENERIC_OR_UNSPECIFIED_SLAB", "Generic naming does not establish floor purpose."
    if any(token in name for token in (
        "cement finish", "tile finish", "tiles finish", "carpet finish",
        "floor finish", "raised access floor"
    )):
        return "FLOOR_FINISH_CANDIDATE", "Name suggests a floor finish; confirm physical purpose and scope."
    if "slab" in name:
        return "OTHER_SLAB", "Slab candidate; review purpose and whether it is a target floor."
    return "UNCLASSIFIED", "No reliable classification keyword found; manual review required."


def main():
    print("=" * 70)
    print("BIM Point Cloud Analyzer | Phase 3 - Surface Classification")
    print("=" * 70)

    source = choose_file()
    if not source:
        print("Cancelled: no inventory CSV selected.")
        return

    output_dir = choose_folder()
    if not output_dir:
        print("Cancelled: no output folder selected.")
        return
    output_dir.mkdir(parents=True, exist_ok=True)

    with source.open("r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        source_rows = list(reader)
        source_fields = reader.fieldnames or []

    required = {"global_id", "name", "ifc_type", "geometry_status", "projected_area_xy_m2"}
    missing = required - set(source_fields)
    if missing:
        raise ValueError(
            "The selected CSV is not a compatible Phase 2 inventory. "
            f"Missing columns: {', '.join(sorted(missing))}"
        )

    output_rows = []
    suggestions = Counter()

    for row in source_rows:
        suggested, reason = suggest_class(row)
        suggestions[suggested] += 1

        output_rows.append({
            "entity_id": row.get("entity_id", ""),
            "global_id": row.get("global_id", ""),
            "name": row.get("name", ""),
            "ifc_type": row.get("ifc_type", ""),
            "geometry_status": row.get("geometry_status", ""),
            "triangle_count": row.get("triangle_count", ""),
            "projected_area_xy_m2": row.get("projected_area_xy_m2", ""),
            "min_z_m": row.get("min_z_m", ""),
            "max_z_m": row.get("max_z_m", ""),
            "mean_z_m": row.get("mean_z_m", ""),
            "suggested_class": suggested,
            "suggestion_reason": reason,
            "user_classification": "",
            "include_in_target": "",
            "decision_status": "REVIEW_REQUIRED",
            "review_notes": ""
        })

    fields = [
        "entity_id", "global_id", "name", "ifc_type", "geometry_status",
        "triangle_count", "projected_area_xy_m2", "min_z_m", "max_z_m",
        "mean_z_m", "suggested_class", "suggestion_reason",
        "user_classification", "include_in_target", "decision_status",
        "review_notes"
    ]

    output_csv = output_dir / "surface_classification.csv"
    with output_csv.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(output_rows)

    summary = {
        "status": "CLASSIFICATION_TEMPLATE_CREATED_REQUIRES_USER_REVIEW",
        "source_inventory": str(source.resolve()),
        "element_count": len(output_rows),
        "suggested_class_counts": dict(suggestions),
        "automatic_target_inclusions": 0,
        "note": (
            "No element has been automatically included in target coverage. "
            "Review each row, fill user_classification, set include_in_target "
            "to TRUE or FALSE, and change decision_status to USER_APPROVED "
            "or USER_EXCLUDED as appropriate."
        ),
        "output_csv": output_csv.name
    }

    output_json = output_dir / "surface_classification_summary.json"
    output_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"\nElements: {len(output_rows)}")
    print("Suggested classes:")
    for label, count in sorted(suggestions.items()):
        print(f"  {label}: {count}")
    print("\nNo target inclusions have been preselected.")
    print(f"Classification: {output_csv}")
    print(f"Summary: {output_json}")

    root = tk.Tk()
    root.withdraw()
    messagebox.showinfo(
        "Classification Template Created",
        f"Elements: {len(output_rows)}\n\n"
        "The CSV contains suggestions only.\n"
        "Review each element and explicitly set include_in_target to TRUE or FALSE.\n\n"
        f"Output:\n{output_csv}"
    )
    root.destroy()


if __name__ == "__main__":
    main()
