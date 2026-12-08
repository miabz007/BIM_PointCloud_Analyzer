"""Generic IFC target-grid mask builder (Phase 4).
Requires Phase 2 floor_element_footprints.geojson and Phase 3 surface_classification.csv.
Only explicit TRUE/YES/1 inclusion decisions are accepted; blanks stop processing.
"""
from pathlib import Path
import csv, json, math, traceback, os
import tkinter as tk
from tkinter import filedialog, simpledialog, messagebox
from shapely.geometry import shape, box, mapping
from shapely.ops import unary_union
from shapely.validation import make_valid

TRUE = {'true','yes','y','1','include','included'}
FALSE = {'false','no','n','0','exclude','excluded'}

def read_classification(path):
    with open(path, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError('Classification CSV is empty.')
    missing = {'global_id','include_in_target'} - set(rows[0])
    if missing:
        raise ValueError('Missing required columns: ' + ', '.join(sorted(missing)))
    include, unresolved = set(), []
    for r in rows:
        gid = str(r.get('global_id') or '').strip()
        val = str(r.get('include_in_target') or '').strip().casefold()
        if not gid or val not in TRUE | FALSE:
            unresolved.append(gid or '(missing Global ID)')
        elif val in TRUE:
            include.add(gid)
    if unresolved:
        raise ValueError(f'{len(unresolved)} classification decisions are blank/unresolved. Set include_in_target to TRUE or FALSE for every element. Examples: {", ".join(unresolved[:15])}')
    if not include:
        raise ValueError('No elements are approved for target inclusion.')
    return include

def load_geometries(path):
    with open(path, encoding='utf-8-sig') as f:
        data = json.load(f)
    if data.get('type') != 'FeatureCollection':
        raise ValueError('Footprint input must be a GeoJSON FeatureCollection.')
    by_id, all_geoms = {}, []
    repaired = 0
    for feat in data.get('features', []):
        props = feat.get('properties') or {}
        gid = str(props.get('global_id') or '').strip()
        if not gid or not feat.get('geometry'):
            continue
        geom = shape(feat['geometry'])
        if geom.is_empty:
            continue
        if not geom.is_valid:
            geom = make_valid(geom); repaired += 1
        by_id[gid] = geom if gid not in by_id else by_id[gid].union(geom)
        all_geoms.append(geom)
    if not by_id:
        raise ValueError('No polygon footprints with Global IDs found.')
    boundary = unary_union(all_geoms)
    if not boundary.is_valid:
        boundary = make_valid(boundary)
    return data, by_id, boundary, repaired


def write_classification_layers(outdir, data, by_id, approved_ids, classification_path):
    """Write separate approved/excluded IFC footprint layers and an audit CSV."""
    rows = []
    with open(classification_path, newline='', encoding='utf-8-sig') as f:
        class_rows = list(csv.DictReader(f))
    features_by_id = {}
    for feat in data.get('features', []):
        props = feat.get('properties') or {}
        gid = str(props.get('global_id') or '').strip()
        if gid and feat.get('geometry'):
            features_by_id.setdefault(gid, []).append(feat)

    approved_features, excluded_features = [], []
    fields = ['global_id', 'name', 'ifc_type', 'include_in_target', 'geometry_present', 'geometry_status', 'classification_layer']
    for row in class_rows:
        gid = str(row.get('global_id') or '').strip()
        decision = str(row.get('include_in_target') or '').strip().casefold()
        is_approved = decision in TRUE
        source_features = features_by_id.get(gid, [])
        geometry_present = bool(source_features)
        status = str(row.get('geometry_status') or '')
        layer = 'APPROVED_TARGET' if is_approved else 'EXCLUDED'
        audit = {
            'global_id': gid,
            'name': row.get('name', ''),
            'ifc_type': row.get('ifc_type', ''),
            'include_in_target': row.get('include_in_target', ''),
            'geometry_present': 'YES' if geometry_present else 'NO',
            'geometry_status': status,
            'classification_layer': layer,
        }
        rows.append(audit)
        for source_feature in source_features:
            props = dict(source_feature.get('properties') or {})
            props.update({
                'global_id': gid,
                'classification_layer': layer,
                'include_in_target': 'TRUE' if is_approved else 'FALSE',
                'element_name': row.get('name', props.get('name', '')),
            })
            feature = {'type': 'Feature', 'properties': props, 'geometry': source_feature.get('geometry')}
            (approved_features if is_approved else excluded_features).append(feature)

    for filename, name, features in [
        ('approved_target_elements.geojson', 'approved_target_elements', approved_features),
        ('excluded_elements.geojson', 'excluded_elements', excluded_features),
    ]:
        payload = {'type': 'FeatureCollection', 'name': name, 'features': features}
        (outdir / filename).write_text(json.dumps(payload), encoding='utf-8')

    audit_fields = fields
    with (outdir / 'element_classification_geometry_audit.csv').open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=audit_fields)
        writer.writeheader()
        writer.writerows(rows)
    return len(approved_features), len(excluded_features), sum(1 for r in rows if r['geometry_present'] == 'NO')


def build_mask(boundary, target, size, outdir, class_path, geo_path, approved_count, repaired_count):
    minx,miny,maxx,maxy = boundary.bounds
    ox,oy = math.floor(minx/size)*size, math.floor(miny/size)*size
    ncols,nrows = math.ceil((maxx-ox)/size), math.ceil((maxy-oy)/size)
    out_csv = outdir/'target_grid_mask.csv'
    totals = dict(boundary=0.0,target=0.0,non_target=0.0)
    counts = dict(target=0,partial=0,non_target=0,cells=0)
    fields = ['grid_col','grid_row','centroid_x_m','centroid_y_m','cell_area_m2','target_area_m2','non_target_area_m2','target_fraction','target_status']
    with out_csv.open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader()
        for row in range(nrows):
            y0=oy+row*size
            for col in range(ncols):
                cell=box(ox+col*size,y0,ox+(col+1)*size,y0+size)
                if not boundary.intersects(cell): continue
                clipped=boundary.intersection(cell)
                area=float(clipped.area)
                if area<=1e-12: continue
                ta=min(max(float(target.intersection(clipped).area),0.0),area)
                na=max(area-ta,0.0); frac=ta/area
                if ta<=1e-10: status='NON_TARGET_SURFACE'; counts['non_target']+=1
                elif na<=1e-8: status='TARGET_FLOOR'; counts['target']+=1
                else: status='PARTIAL_TARGET_FLOOR'; counts['partial']+=1
                c=clipped.centroid
                writer.writerow(dict(grid_col=col,grid_row=row,centroid_x_m=f'{c.x:.9f}',centroid_y_m=f'{c.y:.9f}',cell_area_m2=f'{area:.9f}',target_area_m2=f'{ta:.9f}',non_target_area_m2=f'{na:.9f}',target_fraction=f'{frac:.9f}',target_status=status))
                totals['boundary']+=area; totals['target']+=ta; totals['non_target']+=na; counts['cells']+=1
    target_geo=outdir/'target_footprint.geojson'
    target_geo.write_text(json.dumps({'type':'FeatureCollection','name':'approved_target_footprint','features':[{'type':'Feature','properties':{'classification':'APPROVED_TARGET_UNION'},'geometry':mapping(target)}]}),encoding='utf-8')
    summary={'status':'PROVISIONAL_TARGET_GRID_MASK','source_classification_csv':str(class_path.resolve()),'source_footprint_geojson':str(geo_path.resolve()),'grid_size_m':size,'grid_origin_x_m':ox,'grid_origin_y_m':oy,'approved_target_element_count':approved_count,'repaired_invalid_geometry_count':repaired_count,'grid_cell_count':counts['cells'],'target_cell_count':counts['target'],'partial_target_cell_count':counts['partial'],'non_target_cell_count':counts['non_target'],'boundary_area_m2':totals['boundary'],'target_area_m2':totals['target'],'non_target_area_m2':totals['non_target'],'target_area_percentage_of_boundary':100*totals['target']/totals['boundary'] if totals['boundary'] else 0,'area_reconciliation_difference_m2':totals['boundary']-totals['target']-totals['non_target'],'outputs':{'grid_mask_csv':str(out_csv.resolve()),'target_footprint_geojson':str(target_geo.resolve())},'limitations':['2D projected XY mask only; not a GFA determination.','Classification decisions must be manually reviewed.','No point-cloud visibility, occlusion, registration or density assessment.','Coordinates are assumed to be metres; no CRS transformation is performed.']}
    (outdir/'grid_mask_summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    return summary

def main():
    root=tk.Tk(); root.withdraw()
    try:
        cp=os.environ.get('BPA_GRID_CLASSIFICATION') or filedialog.askopenfilename(title='Select reviewed surface_classification.csv',filetypes=[('CSV','*.csv')])
        if not cp: return
        gp=os.environ.get('BPA_GRID_FOOTPRINTS') or filedialog.askopenfilename(title='Select floor_element_footprints.geojson',filetypes=[('GeoJSON','*.geojson *.json')])
        if not gp: return
        od=os.environ.get('BPA_GRID_OUTPUT_DIR') or filedialog.askdirectory(title='Select output folder')
        if not od: return
        configured_size=os.environ.get('BPA_GRID_SIZE_M')
        size=float(configured_size) if configured_size else simpledialog.askfloat('Grid resolution','Grid size in metres:',initialvalue=0.1,minvalue=0.01,maxvalue=2.0)
        if size is None: return
        cp,gp,od=Path(cp),Path(gp),Path(od); od.mkdir(parents=True,exist_ok=True)
        approved=read_classification(cp)
        data,by_id,boundary,repaired=load_geometries(gp)
        missing=sorted(approved-set(by_id))
        if missing: raise ValueError(f'{len(missing)} approved Global IDs missing from GeoJSON. Examples: {", ".join(missing[:12])}')
        target=unary_union([by_id[g] for g in approved])
        if not target.is_valid: target=make_valid(target)
        approved_features, excluded_features, missing_geometry = write_classification_layers(od, data, by_id, approved, cp)
        result=build_mask(boundary,target,size,od,cp,gp,len(approved),repaired)
        result['classification_layers'] = {
            'approved_feature_count': approved_features,
            'excluded_feature_count': excluded_features,
            'classification_rows_without_geometry': missing_geometry,
            'approved_geojson': str((od/'approved_target_elements.geojson').resolve()),
            'excluded_geojson': str((od/'excluded_elements.geojson').resolve()),
            'audit_csv': str((od/'element_classification_geometry_audit.csv').resolve())
        }
        (od/'grid_mask_summary.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        messagebox.showinfo('Phase 4 complete',f"Target mask generated.\nApproved elements: {len(approved)}\nTarget area: {result['target_area_m2']:.3f} m²\nGrid cells: {result['grid_cell_count']:,}\n\nSeparate approved/excluded GeoJSON layers and audit CSV created.\n\n{od}")
    except Exception as e:
        messagebox.showerror('Phase 4 failed',f'{e}\n\n{traceback.format_exc()}')
        raise

if __name__=='__main__': main()
