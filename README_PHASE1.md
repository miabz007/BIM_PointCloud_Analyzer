
# BIM Point Cloud Analyzer - Phase 1

This is the reusable project setup layer. It does not yet run IFC surface
extraction, point-cloud cropping, registration QA, or coverage calculations.

## Requirements

- Windows 10/11
- Python 3.10+
- A virtual environment is recommended

## Install

```powershell
cd E:\BIM_PointCloud_Analyzer
py -m venv .venv
.\.venv\Scripts\activate
py -m pip install --upgrade pip
py -m pip install -r requirements.txt
```

If the E57 reader is not found, install/upgrade it separately:

```powershell
py -m pip install --upgrade pye57
```

## Run

```powershell
py main.py
```

Select:
1. IFC file
2. E57 file
3. Parent folder for project workspaces

The launcher creates a new project folder and writes:
- `project_config.json`
- `ifc/ifc_inspection.json`
- `processed_scans/e57_inspection.json`

## Important

- The selected IFC and E57 files are referenced by absolute path; they are not
  copied or modified.
- If the project folder name already exists and contains files, a timestamp is
  appended to avoid overwriting the existing project.
- E57 scan-header point counts depend on the pye57 version. Check the generated
  inspection report if the total is missing or zero.
- IFC storey elevation is not a substitute for extracting actual floor geometry.
- This phase does not establish IFC/E57 coordinate alignment.
- Keep the existing B4 scripts and outputs unchanged as the regression baseline.
