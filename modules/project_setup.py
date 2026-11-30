
from pathlib import Path
import json
import re
from datetime import datetime, timezone


DEFAULT_CONFIG = {
    "project_name": "New_Project",
    "created_at": None,
    "inputs": {
        "ifc_file": "",
        "e57_file": ""
    },
    "ifc": {
        "target_storey": None,
        "geometry_mode": "world_coordinates",
        "minimum_upward_normal_z": 0.2
    },
    "point_cloud": {
        "scan_selection": "all",
        "crop_buffer_m": 0.5,
        "processing_mode": "sequential",
        "chunk_size": 250000
    },
    "analysis": {
        "grid_size_m": 0.1,
        "distance_thresholds_mm": [30, 50, 100, 150],
        "primary_threshold_mm": 50,
        "strong_minimum_points": 5,
        "weak_minimum_points": 1
    },
    "registration_qa": {
        "enabled": True,
        "sample_points_per_scan": 10000,
        "random_seed": 20261125
    },
    "inspection": {}
}

PROJECT_SUBFOLDERS = [
    "inputs",
    "ifc",
    "classification",
    "processed_scans",
    "coverage",
    "reports",
    "logs",
]


def safe_project_name(name: str) -> str:
    """Convert a user-entered name to a Windows-safe folder name."""
    cleaned = re.sub(r'[<>:"/\\\\|?*]', "_", str(name)).strip().strip(".")
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "New_Project"


def create_project_workspace(output_parent, project_name, ifc_path, e57_path):
    output_parent = Path(output_parent)
    project_dir_name = safe_project_name(project_name)
    project_root = output_parent / project_dir_name

    # Avoid silently mixing two projects with the same folder name.
    if project_root.exists() and any(project_root.iterdir()):
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        project_root = output_parent / f"{project_dir_name}_{timestamp}"

    project_root.mkdir(parents=True, exist_ok=True)
    for folder in PROJECT_SUBFOLDERS:
        (project_root / folder).mkdir(parents=True, exist_ok=True)

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["project_name"] = project_name
    config["created_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    config["inputs"]["ifc_file"] = str(Path(ifc_path).resolve())
    config["inputs"]["e57_file"] = str(Path(e57_path).resolve())

    save_config(project_root / "project_config.json", config)
    return project_root


def load_config(config_path):
    config_path = Path(config_path)
    with config_path.open("r", encoding="utf-8") as file:
        return json.load(file)


def save_config(config_path, config):
    config_path = Path(config_path)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = config_path.with_suffix(".json.tmp")
    with temporary_path.open("w", encoding="utf-8") as file:
        json.dump(config, file, indent=2)
    temporary_path.replace(config_path)


def _length_unit_to_m(ifc_file):
    """Return conversion factor from IFC project length units to metres."""
    try:
        import ifcopenshell.util.unit
        return float(ifcopenshell.util.unit.calculate_unit_scale(ifc_file))
    except Exception:
        return None


def inspect_ifc(ifc_path):
    try:
        import ifcopenshell
        import ifcopenshell.util.element
    except ImportError as exc:
        raise RuntimeError(
            "IfcOpenShell is not installed. Install it with: "
            "py -m pip install ifcopenshell"
        ) from exc

    ifc_path = Path(ifc_path)
    model = ifcopenshell.open(str(ifc_path))
    unit_scale = _length_unit_to_m(model)

    storeys = []
    for storey in model.by_type("IfcBuildingStorey"):
        elevation_raw = getattr(storey, "Elevation", None)
        elevation_m = None
        if elevation_raw is not None and unit_scale is not None:
            elevation_m = float(elevation_raw) * unit_scale

        storeys.append({
            "entity_id": int(storey.id()),
            "global_id": getattr(storey, "GlobalId", None),
            "name": getattr(storey, "Name", None) or getattr(storey, "LongName", None) or f"IfcBuildingStorey #{storey.id()}",
            "long_name": getattr(storey, "LongName", None),
            "elevation_ifc_units": float(elevation_raw) if elevation_raw is not None else None,
            "elevation_m": elevation_m,
        })

    storeys.sort(key=lambda item: (
        item["elevation_m"] is None,
        item["elevation_m"] if item["elevation_m"] is not None else 0,
        item["name"].casefold()
    ))

    type_counts = {}
    for ifc_type in ("IfcSlab", "IfcSpace", "IfcCovering", "IfcWall", "IfcColumn", "IfcBeam"):
        try:
            type_counts[ifc_type] = len(model.by_type(ifc_type))
        except Exception:
            type_counts[ifc_type] = None

    return {
        "status": "OK",
        "source_file": str(ifc_path.resolve()),
        "schema": getattr(model, "schema", None),
        "length_unit_scale_to_m": unit_scale,
        "storey_count": len(storeys),
        "storeys": storeys,
        "element_type_counts": type_counts,
        "inspection_note": (
            "Storey elevations are metadata values. Geometry extraction and "
            "coordinate validation are separate stages."
        )
    }


def inspect_e57(e57_path):
    try:
        import pye57
    except ImportError as exc:
        raise RuntimeError(
            "pye57 is not installed. Install it with: py -m pip install pye57"
        ) from exc

    e57_path = Path(e57_path)
    e57 = pye57.E57(str(e57_path))

    scan_count = int(e57.scan_count)
    successful = 0
    failed = 0
    total_points = 0
    scans = []

    for index in range(scan_count):
        scan_info = {
            "scan_index": index,
            "name": f"Scan {index}",
            "point_count": None,
            "status": "UNKNOWN"
        }
        try:
            header = e57.get_header(index)
            point_count = None

            # pye57 header properties vary slightly by release.
            for attribute in ("point_count", "points"):
                value = getattr(header, attribute, None)
                if value is not None:
                    try:
                        point_count = int(value)
                        break
                    except (TypeError, ValueError):
                        pass

            scan_info["point_count"] = point_count
            if point_count is not None:
                total_points += point_count

            try:
                pretty = header.pretty_print()
                if isinstance(pretty, str):
                    for line in pretty.splitlines():
                        stripped = line.strip()
                        if stripped.lower().startswith("name:"):
                            scan_info["name"] = stripped.split(":", 1)[1].strip()
                            break
            except Exception:
                pass

            scan_info["status"] = "HEADER_OK"
            successful += 1
        except Exception as exc:
            scan_info["status"] = "HEADER_FAILED"
            scan_info["error"] = str(exc)
            failed += 1

        scans.append(scan_info)

    return {
        "status": "OK" if failed == 0 else "PARTIAL",
        "source_file": str(e57_path.resolve()),
        "file_size_gb": round(e57_path.stat().st_size / (1024 ** 3), 3),
        "scan_count": scan_count,
        "successful_scans": successful,
        "failed_scans": failed,
        "total_points": total_points if successful else None,
        "scans": scans,
        "inspection_note": (
            "Point totals are summed from scan headers where exposed by pye57. "
            "A zero or missing total should be checked against the E57 metadata."
        )
    }
