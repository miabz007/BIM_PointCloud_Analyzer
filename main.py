from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog

APP_TITLE = "BIM PointCloud Analyzer"
BASE_DIR = Path(__file__).resolve().parent
MODULE_DIR = BASE_DIR / "modules"


def safe_name(value: str) -> str:
    import re
    value = re.sub(r'[<>:"/\\|?*]', "_", str(value)).strip().strip(".")
    value = re.sub(r"\s+", "_", value)
    return value or "New_Project"


def make_project_folders(project_root: Path) -> None:
    for folder in (
        "inputs", "ifc", "classification", "coverage/target_grid",
        "processed_scans", "results", "reports", "logs"
    ):
        (project_root / folder).mkdir(parents=True, exist_ok=True)


def load_config(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_config(path: Path, config: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(config, indent=2), encoding="utf-8")
    temp.replace(path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def select_stage() -> str | None:
    choice = {"value": None}
    root = tk.Tk()
    root.title(APP_TITLE)
    root.geometry("510x270")
    root.resizable(False, False)
    root.eval("tk::PlaceWindow . center")
    tk.Label(root, text=APP_TITLE, font=("Segoe UI", 17, "bold")).pack(pady=(22, 4))
    tk.Label(
        root,
        text="Choose the workflow stage to run",
        font=("Segoe UI", 10),
        fg="#555555"
    ).pack(pady=(0, 18))

    def choose(value: str):
        choice["value"] = value
        root.destroy()

    tk.Button(
        root, text="RUN 1  |  IFC preparation + surface classification",
        command=lambda: choose("stage1"), width=53, height=2,
        bg="#1f6aa5", fg="white", activebackground="#185783"
    ).pack(pady=6)
    tk.Button(
        root, text="RUN 2  |  E57 coverage analysis + visualizations",
        command=lambda: choose("stage2"), width=53, height=2,
        bg="#287a50", fg="white", activebackground="#1d603d"
    ).pack(pady=6)
    
    tk.Button(root, text="Exit", command=root.destroy, width=12).pack(pady=(10, 0))
    root.mainloop()
    return choice["value"]


def run_module(module_name: str, env_values: dict[str, str], log_file: Path) -> None:
    module_path = MODULE_DIR / module_name
    if not module_path.is_file():
        raise FileNotFoundError(f"Required module not found: {module_path}")

    env = os.environ.copy()
    env.update({k: str(v) for k, v in env_values.items()})
    env["PYTHONUNBUFFERED"] = "1"
    command = [sys.executable, str(module_path)]

    print(f"\n{'=' * 76}\nRUNNING: {module_name}\n{'=' * 76}", flush=True)
    with log_file.open("a", encoding="utf-8") as log:
        log.write(f"\n\n[{datetime.now().isoformat(timespec='seconds')}] RUN {module_name}\n")
        process = subprocess.Popen(
            command,
            cwd=str(BASE_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line)
        return_code = process.wait()
        log.write(f"\n[exit code: {return_code}]\n")

    if return_code != 0:
        raise RuntimeError(f"{module_name} failed with exit code {return_code}. See {log_file}")


def stage1() -> None:
    root = tk.Tk()
    root.withdraw()
    parent_text = filedialog.askdirectory(title="Choose where to create the BIM PointCloud Analyzer project")
    if not parent_text:
        return
    project_name = simpledialog.askstring("New project", "Project name:", initialvalue="New_BIM_Project")
    if not project_name:
        return
    ifc_text = filedialog.askopenfilename(
        title="Select the building IFC model",
        filetypes=[("IFC files", "*.ifc"), ("All files", "*.*")]
    )
    if not ifc_text:
        return
    e57_text = filedialog.askopenfilename(
        title="Select the original E57 point cloud",
        filetypes=[("E57 files", "*.e57"), ("All files", "*.*")]
    )
    if not e57_text:
        return
    root.destroy()

    parent = Path(parent_text)
    project_root = parent / safe_name(project_name)
    if project_root.exists() and any(project_root.iterdir()):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        project_root = parent / f"{safe_name(project_name)}_{stamp}"
    make_project_folders(project_root)

    ifc_path = Path(ifc_text).resolve()
    e57_path = Path(e57_text).resolve()
    config_path = project_root / "project_config.json"
    config = {
        "application": APP_TITLE,
        "project_name": project_name,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "project_root": str(project_root.resolve()),
        "inputs": {"ifc_file": str(ifc_path), "e57_file": str(e57_path)},
        "ifc": {"storey_index": None, "element_types": ["IfcSlab"], "minimum_upward_normal_z": 0.2},
        "analysis": {"grid_size_m": 0.1, "crop_buffer_m": 0.5, "distance_thresholds_mm": [30, 50, 100, 150]},
        "outputs": {},
        "workflow": {"stage1_status": "RUNNING", "stage2_status": "NOT_STARTED"},
    }
    save_config(config_path, config)

    log_file = project_root / "logs" / "pipeline.log"
    env1 = {
        "BPA_IFC_PATH": str(ifc_path),
        "BPA_IFC_OUTPUT_DIR": str(project_root / "ifc"),
    }
    run_module("1_ifc_processor.py", env1, log_file)

    expected_ifc = [
        project_root / "ifc" / "floor_surface_mesh.npz",
        project_root / "ifc" / "element_inventory.csv",
        project_root / "ifc" / "floor_element_footprints.geojson",
    ]
    missing = [str(p) for p in expected_ifc if not p.is_file()]
    if missing:
        raise RuntimeError("IFC extraction did not create all expected outputs:\n" + "\n".join(missing))

    inventory = project_root / "ifc" / "element_inventory.csv"
    run_module(
        "2_surface_classifier.py",
        {
            "BPA_INVENTORY_CSV": str(inventory),
            "BPA_CLASSIFICATION_OUTPUT_DIR": str(project_root / "classification"),
        },
        log_file,
    )
    classification = project_root / "classification" / "surface_classification.csv"
    if not classification.is_file():
        raise RuntimeError("Surface classification CSV was not generated.")

    # Open the interactive floor-plan review immediately after generating the CSV.
    review_dir = project_root / "classification" / "floorplan_review"
    run_module(
        "3_ifc_floorplan_review.py",
        {
            "BPA_REVIEW_CLASSIFICATION": str(classification),
            "BPA_REVIEW_FOOTPRINTS": str(project_root / "ifc" / "floor_element_footprints.geojson"),
            "BPA_REVIEW_OUTPUT_DIR": str(review_dir),
        },
        log_file,
    )
    review_summary_path = review_dir / "floorplan_review_summary.json"
    review_summary = json.loads(review_summary_path.read_text(encoding="utf-8")) if review_summary_path.is_file() else {"status": "REVIEW_INCOMPLETE"}

    # Save selected storey and extraction settings from the IFC extraction summary.
    summary_path = project_root / "ifc" / "ifc_extraction_summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        config["ifc"]["selected_storey"] = summary.get("selected_storey")
        config["ifc"]["element_types"] = summary.get("candidate_element_types", ["IfcSlab"])
        config["ifc"]["minimum_upward_normal_z"] = summary.get("minimum_upward_normal_z", 0.2)
    config["outputs"].update({
        "mesh": str(project_root / "ifc" / "floor_surface_mesh.npz"),
        "inventory": str(inventory),
        "footprints": str(project_root / "ifc" / "floor_element_footprints.geojson"),
        "classification": str(classification),
    })
    review_complete = review_summary.get("status") == "REVIEW_COMPLETE"
    config["workflow"]["stage1_status"] = "CLASSIFICATION_APPROVED" if review_complete else "CLASSIFICATION_REVIEW_REQUIRED"
    config["workflow"]["stage1_completed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    config["workflow"]["floorplan_review_summary"] = str(review_summary_path)
    save_config(config_path, config)

    next_step = (
        "Floor-plan review is complete. You can now choose RUN 2."
        if review_complete else
        "Some elements are still pending. Launch main.py and choose CONTINUE to resume floor-plan review."
    )
    messagebox.showinfo(
        APP_TITLE,
        "Run 1 IFC preparation finished.\n\n"
        f"Project: {project_root}\n\n"
        f"TRUE: {review_summary.get('approved_true', 0)} | FALSE: {review_summary.get('excluded_false', 0)} | Pending: {review_summary.get('pending', 0)}\n\n"
        f"{next_step}"
    )
    print(f"\nRUN 1 COMPLETE\nProject: {project_root}\nClassification: {classification}", flush=True)


def validate_classification(path: Path) -> tuple[int, int]:
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        fields = set(reader.fieldnames or [])
    required = {"global_id", "include_in_target"}
    if not required.issubset(fields):
        raise ValueError(f"Classification CSV is missing columns: {sorted(required - fields)}")
    if not rows:
        raise ValueError("Classification CSV has no elements.")

    true_values = {"true", "yes", "y", "1", "include", "included"}
    false_values = {"false", "no", "n", "0", "exclude", "excluded"}
    approved = excluded = 0
    unresolved = []
    bad_geometry = []
    seen = set()
    for row in rows:
        gid = str(row.get("global_id") or "").strip()
        value = str(row.get("include_in_target") or "").strip().casefold()
        if not gid or gid in seen:
            unresolved.append(gid or "(missing Global ID / duplicate)")
            continue
        seen.add(gid)
        if value in true_values:
            approved += 1
            status = str(row.get("geometry_status") or "").strip().upper()
            try:
                triangles = int(float(row.get("triangle_count") or 0))
            except (TypeError, ValueError):
                triangles = 0
            if status not in {"OK", "SUCCESS"} or triangles <= 0:
                bad_geometry.append(gid)
        elif value in false_values:
            excluded += 1
        else:
            unresolved.append(gid)

    if unresolved:
        raise ValueError(
            f"{len(unresolved)} rows have blank/invalid decisions or missing/duplicate Global IDs. "
            f"Examples: {', '.join(unresolved[:12])}"
        )
    if approved == 0:
        raise ValueError("No elements are marked TRUE.")
    if bad_geometry:
        raise ValueError(
            f"{len(bad_geometry)} TRUE elements do not have usable extracted upward triangles. "
            f"Set them FALSE or investigate the IFC geometry before proceeding. Examples: {', '.join(bad_geometry[:12])}"
        )
    return approved, excluded



def stage_review() -> None:
    root = tk.Tk(); root.withdraw()
    config_text = filedialog.askopenfilename(
        title="Select the project's project_config.json to continue floor-plan review",
        filetypes=[("Project configuration", "project_config.json"), ("JSON files", "*.json")]
    )
    root.destroy()
    if not config_text: return
    config_path = Path(config_text).resolve()
    config = load_config(config_path)
    project_root = Path(config.get("project_root") or config_path.parent).resolve()
    classification = project_root / "classification" / "surface_classification.csv"
    footprints = project_root / "ifc" / "floor_element_footprints.geojson"
    if not classification.is_file() or not footprints.is_file():
        raise FileNotFoundError("The project is missing its classification CSV or IFC footprint GeoJSON.")
    review_dir = project_root / "classification" / "floorplan_review"
    log_file = project_root / "logs" / "pipeline.log"
    run_module(
        "3_ifc_floorplan_review.py",
        {
            "BPA_REVIEW_CLASSIFICATION": str(classification),
            "BPA_REVIEW_FOOTPRINTS": str(footprints),
            "BPA_REVIEW_OUTPUT_DIR": str(review_dir),
        },
        log_file,
    )
    summary_path = review_dir / "floorplan_review_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {"status":"REVIEW_INCOMPLETE"}
    config.setdefault("workflow", {})["stage1_status"] = "CLASSIFICATION_APPROVED" if summary.get("status") == "REVIEW_COMPLETE" else "CLASSIFICATION_REVIEW_REQUIRED"
    config["workflow"]["floorplan_review_summary"] = str(summary_path)
    save_config(config_path, config)
    messagebox.showinfo(APP_TITLE, f"Floor-plan review status: {summary.get('status')}\\nTRUE: {summary.get('approved_true',0)} | FALSE: {summary.get('excluded_false',0)} | Pending: {summary.get('pending',0)}")

def stage2() -> None:
    root = tk.Tk()
    root.withdraw()
    config_text = filedialog.askopenfilename(
        title="Select this project's project_config.json",
        filetypes=[("Project configuration", "project_config.json"), ("JSON files", "*.json")]
    )
    root.destroy()
    if not config_text:
        return

    config_path = Path(config_text).resolve()
    config = load_config(config_path)
    project_root = Path(config.get("project_root") or config_path.parent).resolve()
    if not project_root.is_dir():
        raise FileNotFoundError(f"Project folder not found: {project_root}")

    inputs = config.get("inputs", {})
    ifc_path = Path(inputs.get("ifc_file", ""))
    e57_path = Path(inputs.get("e57_file", ""))
    if not ifc_path.is_file():
        raise FileNotFoundError(f"Original IFC file is missing: {ifc_path}")
    if not e57_path.is_file():
        raise FileNotFoundError(f"Original E57 file is missing: {e57_path}")

    paths = {
        "classification": project_root / "classification" / "surface_classification.csv",
        "mesh": project_root / "ifc" / "floor_surface_mesh.npz",
        "footprints": project_root / "ifc" / "floor_element_footprints.geojson",
        "grid_dir": project_root / "coverage" / "target_grid",
        "crop_root": project_root / "processed_scans",
        "crop_dir": project_root / "processed_scans" / "e57_cropped",
        "results_dir": project_root / "results",
    }
    for key in ("classification", "mesh", "footprints"):
        if not paths[key].is_file():
            raise FileNotFoundError(f"Required Run 1 output is missing ({key}): {paths[key]}")
    approved, excluded = validate_classification(paths["classification"])

    make_project_folders(project_root)

    grid_size = float(config.get("analysis", {}).get("grid_size_m", 0.1))
    if abs(grid_size - 0.1) > 1e-9:
        raise ValueError(
            "This integrated pipeline currently supports a 0.1 m grid only. "
            "The calibration and visualization modules use a fixed 100 mm grid."
        )
    crop_buffer = float(config.get("analysis", {}).get("crop_buffer_m", 0.5))
    log_file = project_root / "logs" / "pipeline.log"
    config.setdefault("workflow", {})["stage2_status"] = "RUNNING"
    config["workflow"]["stage2_started_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    save_config(config_path, config)

    print(f"\nProject: {project_root}", flush=True)
    print(f"Approved elements: {approved}; excluded elements: {excluded}", flush=True)
    print(f"Grid resolution: {grid_size:.3f} m; crop buffer: {crop_buffer:.2f} m", flush=True)

    run_module(
        "4_grid_processor.py",
        {
            "BPA_GRID_CLASSIFICATION": str(paths["classification"]),
            "BPA_GRID_FOOTPRINTS": str(paths["footprints"]),
            "BPA_GRID_OUTPUT_DIR": str(paths["grid_dir"]),
            "BPA_GRID_SIZE_M": str(grid_size),
        },
        log_file,
    )
    mask_path = paths["grid_dir"] / "target_grid_mask.csv"
    boundary_path = paths["grid_dir"] / "target_footprint.geojson"
    for required_path in (mask_path, boundary_path):
        if not required_path.is_file():
            raise RuntimeError(f"Grid processor did not create expected output: {required_path}")

    current_boundary_hash = sha256_file(boundary_path)
    e57_stat = e57_path.stat()
    current_e57_signature = {
        "path": str(e57_path.resolve()),
        "size_bytes": e57_stat.st_size,
        "modified_ns": e57_stat.st_mtime_ns,
    }
    previous_boundary_hash = config.get("workflow", {}).get("crop_boundary_sha256")
    previous_buffer = config.get("workflow", {}).get("crop_buffer_m")
    previous_e57_signature = config.get("workflow", {}).get("crop_e57_signature")
    crop_is_reusable = (
        paths["crop_dir"].is_dir()
        and (paths["crop_dir"] / "crop_summary.json").is_file()
        and bool(list(paths["crop_dir"].glob("scan_*_xyz.npy")))
        and previous_boundary_hash == current_boundary_hash
        and previous_buffer == crop_buffer
        and previous_e57_signature == current_e57_signature
    )

    if crop_is_reusable:
        print("\nExisting E57 crop matches the current approved boundary; reusing it.", flush=True)
    else:
        # Archive rather than mix old scan arrays with a changed target boundary.
        # Same-volume rename avoids copying the potentially large crop.
        if paths["crop_dir"].exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            archive = paths["crop_dir"].with_name(f"e57_cropped_previous_{stamp}")
            paths["crop_dir"].rename(archive)
            print(f"Previous crop retained at: {archive}", flush=True)

        run_module(
            "6_e57_crop.py",
            {
                "BPA_E57_PATH": str(e57_path),
                "BPA_CROP_BOUNDARY": str(boundary_path),
                "BPA_CROP_OUTPUT_ROOT": str(paths["crop_root"]),
                "BPA_CROP_BUFFER_M": str(crop_buffer),
            },
            log_file,
        )
        if not paths["crop_dir"].is_dir() or not list(paths["crop_dir"].glob("scan_*_xyz.npy")):
            raise RuntimeError("E57 crop did not create any scan_*_xyz.npy files.")
        config.setdefault("workflow", {})["crop_boundary_sha256"] = current_boundary_hash
        config["workflow"]["crop_buffer_m"] = crop_buffer
        config["workflow"]["crop_e57_signature"] = current_e57_signature
        save_config(config_path, config)

    run_module(
        "7_target_surface_calibration.py",
        {
            "BPA_CAL_CLASSIFICATION": str(paths["classification"]),
            "BPA_CAL_MESH": str(paths["mesh"]),
            "BPA_CAL_MASK": str(mask_path),
            "BPA_CAL_SCAN_FOLDER": str(paths["crop_dir"]),
        },
        log_file,
    )
    calibration_files = sorted(
        paths["crop_dir"].glob("target_surface_calibration_*.csv"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    calibration_files = [p for p in calibration_files if "_by_scan_" not in p.name]
    if not calibration_files:
        raise RuntimeError("Target surface calibration CSV was not created.")
    calibration_path = calibration_files[0]

    run_module(
        "8_coverage_visualization.py",
        {
            "BPA_VIS_CALIBRATION": str(calibration_path),
            "BPA_VIS_MASK": str(mask_path),
            "BPA_VIS_MESH": str(paths["mesh"]),
            "BPA_VIS_CLASSIFICATION": str(paths["classification"]),
            "BPA_VIS_FOOTPRINTS": str(paths["footprints"]),
            "BPA_VIS_OUTPUT_DIR": str(paths["results_dir"]),
        },
        log_file,
    )

    viz_dirs = sorted(
        [p for p in paths["results_dir"].glob("spatial_qa_*") if p.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    result_dir = viz_dirs[0] if viz_dirs else paths["results_dir"]
    config.setdefault("outputs", {}).update({
        "target_grid_mask": str(mask_path),
        "target_footprint": str(boundary_path),
        "cropped_scans": str(paths["crop_dir"]),
        "calibration_csv": str(calibration_path),
        "visualization_folder": str(result_dir),
    })
    config.setdefault("workflow", {})["stage2_status"] = "COMPLETED"
    config["workflow"]["stage2_completed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    save_config(config_path, config)

    messagebox.showinfo(
        APP_TITLE,
        "Run 2 completed successfully.\n\n"
        f"Target grid: {mask_path}\n"
        f"Calibration: {calibration_path}\n"
        f"Visualizations: {result_dir}\n\n"
        f"Processing log: {log_file}"
    )
    print(f"\nRUN 2 COMPLETE\nResults: {result_dir}\nLog: {log_file}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument("--stage1", action="store_true", help="Run IFC preparation and classification")
    parser.add_argument("--stage2", action="store_true", help="Run point-cloud coverage analysis")
    args = parser.parse_args()
    if args.stage1 and args.stage2:
        parser.error("Choose only one stage.")
    stage = "stage1" if args.stage1 else "stage2" if args.stage2 else select_stage()
    if not stage:
        return 0
    try:
        if stage == "stage1":
            stage1()
        elif stage == "review":
            stage_review()
        else:
            stage2()
        return 0
    except Exception as exc:
        print(f"\nPIPELINE FAILED: {exc}", file=sys.stderr, flush=True)
        try:
            root = tk.Tk(); root.withdraw()
            messagebox.showerror(APP_TITLE, f"Pipeline stopped.\n\n{exc}")
            root.destroy()
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
