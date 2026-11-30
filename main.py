
from pathlib import Path
import json
import tkinter as tk
from tkinter import filedialog, messagebox

from modules.project_setup import (
    create_project_workspace,
    inspect_ifc,
    inspect_e57,
    load_config,
    save_config,
)

APP_TITLE = "BIM Point Cloud Analyzer - Project Setup"


def choose_file(title, filetypes):
    root = tk.Tk()
    root.withdraw()
    path = filedialog.askopenfilename(title=title, filetypes=filetypes)
    root.destroy()
    return Path(path) if path else None


def choose_folder(title):
    root = tk.Tk()
    root.withdraw()
    path = filedialog.askdirectory(title=title)
    root.destroy()
    return Path(path) if path else None


def main():
    print("=" * 68)
    print(APP_TITLE)
    print("=" * 68)

    ifc_path = choose_file(
        "Select the project's IFC model",
        [("IFC files", "*.ifc"), ("All files", "*.*")]
    )
    if not ifc_path:
        print("Cancelled: no IFC file selected.")
        return

    e57_path = choose_file(
        "Select the project's E57 point cloud",
        [("E57 files", "*.e57"), ("All files", "*.*")]
    )
    if not e57_path:
        print("Cancelled: no E57 file selected.")
        return

    output_parent = choose_folder("Choose a folder where project workspaces will be stored")
    if not output_parent:
        print("Cancelled: no output folder selected.")
        return

    suggested_name = ifc_path.stem
    project_name = input(
        f"Project name [{suggested_name}]: "
    ).strip() or suggested_name

    project_root = create_project_workspace(
        output_parent=output_parent,
        project_name=project_name,
        ifc_path=ifc_path,
        e57_path=e57_path,
    )

    config_path = project_root / "project_config.json"
    config = load_config(config_path)
    config["project_name"] = project_name
    config["inputs"]["ifc_file"] = str(ifc_path.resolve())
    config["inputs"]["e57_file"] = str(e57_path.resolve())
    save_config(config_path, config)

    print("\n[1/2] Inspecting IFC...")
    try:
        ifc_report = inspect_ifc(ifc_path)
        (project_root / "ifc" / "ifc_inspection.json").write_text(
            json.dumps(ifc_report, indent=2), encoding="utf-8"
        )
        print(f"IFC schema: {ifc_report.get('schema')}")
        print(f"Storeys found: {len(ifc_report.get('storeys', []))}")
        for index, storey in enumerate(ifc_report.get("storeys", []), start=1):
            elevation = storey.get("elevation_m")
            elevation_text = f"{elevation:.3f} m" if elevation is not None else "unknown elevation"
            print(f"  {index:>2}. {storey['name']} ({elevation_text})")
    except Exception as exc:
        print(f"IFC inspection failed: {exc}")
        ifc_report = {"status": "FAILED", "error": str(exc)}

    print("\n[2/2] Inspecting E57...")
    try:
        e57_report = inspect_e57(e57_path)
        (project_root / "processed_scans" / "e57_inspection.json").write_text(
            json.dumps(e57_report, indent=2), encoding="utf-8"
        )
        print(f"Scan count: {e57_report.get('scan_count')}")
        print(f"Total points: {e57_report.get('total_points')}")
        print(f"Successful scan headers: {e57_report.get('successful_scans')}")
    except Exception as exc:
        print(f"E57 inspection failed: {exc}")
        e57_report = {"status": "FAILED", "error": str(exc)}

    config["inspection"] = {
        "ifc_status": ifc_report.get("status", "OK"),
        "e57_status": e57_report.get("status", "OK"),
        "ifc_report": "ifc/ifc_inspection.json",
        "e57_report": "processed_scans/e57_inspection.json",
    }
    save_config(config_path, config)

    print("\n" + "=" * 68)
    print("PROJECT SETUP FINISHED")
    print(f"Workspace: {project_root}")
    print(f"Configuration: {config_path}")
    print("=" * 68)

    root = tk.Tk()
    root.withdraw()
    messagebox.showinfo(
        APP_TITLE,
        "Project workspace created.\n\n"
        f"Project: {project_name}\n"
        f"Workspace: {project_root}\n\n"
        "IFC and E57 inspection reports have been saved.\n"
        "Check the reports before proceeding to geometry extraction."
    )
    root.destroy()


if __name__ == "__main__":
    main()
