# BIM PointCloud Analyzer — Phase 5: Space Reconciliation

This is a reusable, separate validation stage for comparing IFC `IfcSpace` geometry and IFC area properties with an approved room-area schedule. It can optionally compare space footprints with the Phase 2 slab-footprint GeoJSON.

## Install

Use the same Python environment as the analyzer (Python 3.10+ recommended):

```bash
py -m pip install -r requirements.txt
```

If you use a virtual environment, activate it first.

## Run

```bash
py modules/space_reconciliation.py
```

The program asks you to:
1. Select an IFC file.
2. Select an output folder.
3. Select an approved area schedule CSV (Cancel if you only want the IFC space inventory).
4. Optionally select the Phase 2 `floor_element_footprints.geojson` (Cancel to skip the space/slab overlap report).
5. Select the building storey.

All outputs are written to a new timestamped subfolder. Input IFC, schedule and GeoJSON files are read-only.

## Approved schedule CSV format

Required exact column names:

```csv
room_number,room_name,approved_area_m2
N4.1-B4-08B,SURFACE ENGINEERING LAB,18.67
N4.1-B4-09B,DISCUSSION ROOM,14.07
```

Use numeric square metres without the `m²` suffix. The included template contains three sample rows from the supplied approved-plan screenshots; replace or extend these with the full schedule before using it for a complete comparison. Do not treat the sample as a complete approved schedule.

## Outputs

- `space_inventory.csv`: one row per extracted IfcSpace, with identity, geometry-derived projected footprint area, triangle counts and any discoverable IFC area properties.
- `space_footprints.geojson`: projected 2D footprint for each space, in the IFC project coordinate system.
- `schedule_reconciliation.csv`: schedule-to-IfcSpace matching, area differences and match status.
- `unmatched_ifc_spaces.csv`: IFC spaces not matched to the schedule.
- `space_slab_overlap.csv`: optional 2D overlap of each IfcSpace footprint with the union of Phase 2 slab footprints.
- `space_reconciliation_summary.json`: run metadata, counts, totals and limitations.
- `geometry_failures.csv`: created only if any geometry extraction fails.

## Matching rules

1. Normalized exact room number.
2. If a room number is duplicated, normalized exact room name is used to disambiguate.
3. If no room-number match exists, a unique normalized room-name match is allowed.
4. Ambiguous or missing matches are explicitly flagged. The tool does not silently choose one.

## Important interpretation notes

- `ifc_geometric_footprint_m2` is derived from near-horizontal mesh triangles projected onto XY and unioned. It is a geometric footprint, not automatically the approved net area, gross area or GFA.
- IFC area properties are listed separately. Their exact property names and semantics vary by authoring/export workflow.
- A difference between approved schedule area and projected footprint may arise from different measurement conventions, wall/finish boundaries, openings, room-bounding settings, geometry representation or model revision. This report does not decide which convention is correct.
- The optional space/slab report is 2D projected overlap only. It does not prove a slab belongs to a room or that the area is eligible for GFA.
- The script uses directly contained IfcSpace objects for the selected IfcBuildingStorey. Unusual IFC spatial containment may need an additional relationship traversal.
- No coordinate-system conversion, scan registration, point-cloud visibility or occlusion analysis is performed in this phase.

## Reuse on another project

Use the same script with any IFC that contains `IfcBuildingStorey` and `IfcSpace` entities. Provide that project's approved schedule in the required CSV format. The script does not contain hardcoded storey names, room IDs, project coordinates or project-specific paths.
