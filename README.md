# BIM PointCloud Analyzer — Two-Run Workflow

This package adds a master launcher around the existing IFC and E57 processing modules. The processing algorithms remain separate modules; `main.py` runs them in the correct order and supplies their file paths automatically.

## Requirements

- Windows 10/11
- Python 3.10 or newer
- A working virtual environment at `.venv`
- Original IFC and E57 files accessible at their saved paths

Install the packages in the project's virtual environment:

```powershell
cd E:\BIM_PointCloud_Analyzer
.venv\Scripts\Activate.ps1
py -m pip install --upgrade pip
py -m pip install numpy ifcopenshell shapely pye57 matplotlib
```

The E57 crop uses Shapely 2 functionality (`contains_xy`).

## Start the application

Double-click `RUN_ANALYZER.bat`, or run:

```powershell
cd E:\BIM_PointCloud_Analyzer
.venv\Scripts\Activate.ps1
python main.py
```

The launcher offers two stages.

## Run 1 — IFC preparation and classification

1. Choose **RUN 1**.
2. Select the parent folder where the project workspace should be created.
3. Enter a project name.
4. Select the IFC file and original E57 file.
5. In the terminal, select the IFC storey number.
6. Accept the default element class (`IfcSlab`) and upward normal threshold (`0.2`) by pressing Enter, or enter other values if required.
7. The launcher runs:
   - `modules/1_ifc_processor.py`
   - `modules/2_surface_classifier.py`
8. Open `classification/surface_classification.csv` in Excel or another CSV editor.
9. Review every row and set `include_in_target` to `TRUE` or `FALSE`. Save the CSV.

The classification generator intentionally leaves all inclusion decisions blank. It does not automatically approve floor elements.

## Run 2 — E57 coverage analysis

1. Launch `main.py` again and choose **RUN 2**.
2. Select the project's `project_config.json`.
3. The launcher validates the classification decisions and checks that every TRUE element has usable extracted geometry.
4. It then runs:
   - `modules/4_grid_processor.py` — creates the current target mask and approved/excluded IFC geometry layers.
   - `modules/6_e57_crop.py` — crops the original E57 to the approved target footprint plus the configured buffer.
   - `modules/7_target_surface_calibration.py` — recalculates point-cloud results using the newly generated target mask and selected IFC mesh.
   - `modules/8_coverage_visualization.py` — validates that the calibration and target mask grids/areas match, then generates the maps and reports.

The launcher passes exact paths between modules. You do not need to select the same files repeatedly.

## Project folder layout

```text
Project_Name/
├── project_config.json
├── ifc/
│   ├── floor_surface_mesh.npz
│   ├── element_inventory.csv
│   ├── floor_element_footprints.geojson
│   └── ifc_extraction_summary.json
├── classification/
│   └── surface_classification.csv
├── coverage/
│   └── target_grid/
│       ├── target_grid_mask.csv
│       ├── target_footprint.geojson
│       ├── approved_target_elements.geojson
│       ├── excluded_elements.geojson
│       └── element_classification_geometry_audit.csv
├── processed_scans/
│   └── e57_cropped/
│       ├── scan_XXX_xyz.npy
│       ├── crop_summary.json
│       └── target_surface_calibration_*.csv
├── results/
│   └── spatial_qa_YYYYMMDD_HHMMSS/
└── logs/
    └── pipeline.log
```

The source IFC and E57 are not copied into the workspace. Their original absolute paths are stored in `project_config.json`; keep those source files available.

## Important safeguards

- Run 2 refuses blank or invalid TRUE/FALSE decisions.
- Run 2 refuses TRUE elements with failed/empty geometry.
- Run 2 rebuilds the target grid before recalibration. It does not reuse an old calibration CSV.
- The visualization module retains its strict cell-by-cell target-area validation.
- If the approved target boundary changes, the old E57 crop folder is renamed and retained; a fresh crop is generated. If the approved boundary hash, E57 file signature and crop buffer are unchanged, the existing crop is reused to avoid rereading a large E57 unnecessarily.
- A failed module stops the pipeline. Later modules are not run on incomplete outputs.
- Module output and error messages are written to `logs/pipeline.log` and shown in the terminal.

## Current pilot settings and limitations

- Grid resolution: 100 mm. The calibration and visualization modules currently use a fixed 0.1 m grid; do not change only the grid processor setting.
- E57 crop buffer: 0.5 m.
- Distance thresholds: 30, 50, 100 and 150 mm.
- Primary reporting threshold: 50 mm.
- Default IFC class: `IfcSlab`.
- Default upward-facing normal threshold: 0.2.
- The workflow does not automatically align or register IFC and E57 coordinates. Confirm that the coordinate systems and registration are compatible before interpreting coverage results.
- A missing floor return is not proof that the floor was never scanned; furniture and other obstructions can occlude the surface.
- The results are point-cloud floor-surface proximity/coverage indicators, not an approved GFA measurement.

## Other modules

The package retains additional standalone tools such as IFC floorplan review, crop-boundary rebuilding, point-cloud/IFC grid overlay, scan-registration QA and space reconciliation. They are not part of the default two-run coverage pipeline because they are supplementary QA workflows.


## Interactive floor-plan classification review

Run 1 now automatically opens `modules/3_ifc_floorplan_review.py` after IFC extraction and classification generation. The review window shows the IFC element footprints and lets you select an element from the list or click its footprint. Use **Approve TRUE** or **Exclude FALSE** to update `classification/surface_classification.csv`. The map uses green for TRUE, red for FALSE, and amber for pending. Elements without usable extracted geometry cannot be approved TRUE.

Use **Save progress** to save partial decisions. If review is incomplete when you close the window, launch `main.py` again and choose **CONTINUE | Floor-plan classification review**, then select the project's `project_config.json`. Run 2 will reject blank or invalid decisions.
