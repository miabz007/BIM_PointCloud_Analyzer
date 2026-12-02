"""Phase 5 (revised): robust IfcSpace extraction and schedule reconciliation.

Storey assignment priority:
1. IfcRelContainedInSpatialStructure
2. Spatial decomposition relationships
3. Placement-Z / geometry-Z proximity to storey elevations (explicitly flagged fallback)

Areas are projected XY geometry areas in project coordinates. This is not automatically
net/gross approved area. Source IFC is read-only.
"""
from __future__ import annotations
import csv, json, math, os, re, traceback
from pathlib import Path
from datetime import datetime
from collections import defaultdict
import numpy as np
import ifcopenshell, ifcopenshell.geom
from shapely.geometry import Polygon, mapping
from shapely.ops import unary_union
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog

NORMAL_Z_MIN=0.90
DEFAULT_Z_TOLERANCE_M=1.75

def norm(v): return re.sub(r'[^A-Z0-9]+','',str(v or '').upper())
def fnum(v):
    try: return float(v)
    except (TypeError,ValueError): return None

def length_scale(model):
    try:
        for u in model.by_type('IfcSIUnit'):
            if u.UnitType=='LENGTHUNIT':
                prefix=getattr(u,'Prefix',None)
                return {'MILLI':.001,'CENTI':.01,'DECI':.1,'KILO':1000}.get(prefix,1.0)
        for ua in model.by_type('IfcUnitAssignment'):
            for u in ua.Units:
                if u.is_a('IfcConversionBasedUnit') and u.UnitType=='LENGTHUNIT':
                    cf=u.ConversionFactor.ValueComponent.wrappedValue
                    return float(cf)
    except Exception: pass
    return 1.0

def get_storeys(model):
    out=[]
    for s in model.by_type('IfcBuildingStorey'):
        out.append({'obj':s,'entity_id':s.id(),'name':s.Name or f'Storey #{s.id()}','global_id':s.GlobalId or '',
                    'elevation_m':(fnum(s.Elevation)*length_scale(model) if fnum(s.Elevation) is not None else None)})
    return out

def spatial_descendants(storey):
    found=set(); stack=[storey]
    while stack:
        parent=stack.pop()
        for rel in getattr(parent,'IsDecomposedBy',[]) or []:
            for child in getattr(rel,'RelatedObjects',[]) or []:
                if child.is_a('IfcSpatialStructureElement') or child.is_a('IfcSpace'):
                    if child.id() not in found:
                        found.add(child.id()); stack.append(child)
    return found

def direct_containment_map(model):
    m=defaultdict(set)
    for rel in model.by_type('IfcRelContainedInSpatialStructure'):
        structure=getattr(rel,'RelatingStructure',None)
        if not structure: continue
        for obj in getattr(rel,'RelatedElements',[]) or []:
            m[obj.id()].add(structure.id())
    return m

def placement_z(obj, scale):
    try:
        p=obj.ObjectPlacement; z=0.0
        while p:
            rel=getattr(p,'RelativePlacement',None)
            loc=getattr(rel,'Location',None)
            coords=list(getattr(loc,'Coordinates',[]) or [])
            if len(coords)>=3: z += float(coords[2])*scale
            p=getattr(p,'PlacementRelTo',None)
        return z
    except Exception: return None

def geom_settings():
    s=ifcopenshell.geom.settings(); s.set(s.USE_WORLD_COORDS,True); return s

def extract_footprint(obj,settings):
    sh=ifcopenshell.geom.create_shape(settings,obj)
    verts=np.asarray(sh.geometry.verts,dtype=float).reshape(-1,3)
    faces=np.asarray(sh.geometry.faces,dtype=int).reshape(-1,3)
    polys=[]; zvals=[]; horiz=0
    for face in faces:
        tri=verts[face]; a,b,c=tri; cr=np.cross(b-a,c-a); ln=np.linalg.norm(cr)
        if ln<1e-12: continue
        nz=abs(float(cr[2]/ln))
        if nz<NORMAL_Z_MIN: continue
        horiz+=1
        poly=Polygon([(a[0],a[1]),(b[0],b[1]),(c[0],c[1])])
        if poly.is_valid and poly.area>1e-10: polys.append(poly)
        zvals.extend([float(a[2]),float(b[2]),float(c[2])])
    g=unary_union(polys) if polys else Polygon()
    if not g.is_valid: g=g.buffer(0)
    return g,len(faces),horiz,(min(zvals) if zvals else None),(max(zvals) if zvals else None)

def props_area(sp):
    out={}
    for rel in getattr(sp,'IsDefinedBy',[]) or []:
        d=getattr(rel,'RelatingPropertyDefinition',None)
        if not d: continue
        vals=list(getattr(d,'HasProperties',[]) or [])+list(getattr(d,'Quantities',[]) or [])
        for p in vals:
            n=str(getattr(p,'Name','') or '')
            if not any(k in norm(n) for k in ('AREA','FLOORAREA','GROSSAREA','NETAREA')): continue
            for a in ('AreaValue','NominalValue'):
                v=getattr(p,a,None)
                if v is not None:
                    v=getattr(v,'wrappedValue',v)
                    try: out[n]=float(v)
                    except (TypeError,ValueError): pass
                    break
    return out

def schedule_read(path):
    with open(path,encoding='utf-8-sig',newline='') as f:
        sample=f.read(4096); f.seek(0)
        try: d=csv.Sniffer().sniff(sample,delimiters=',;\t')
        except csv.Error: d=csv.excel
        r=csv.DictReader(f)
        required={'room_number','room_name','approved_area_m2'}
        if not r.fieldnames or not required.issubset(set(r.fieldnames)):
            raise ValueError('CSV headers must include room_number, room_name, approved_area_m2')
        return [{'schedule_row':i,'room_number':x.get('room_number','').strip(),'room_name':x.get('room_name','').strip(),'approved_area_m2':fnum(x.get('approved_area_m2'))} for i,x in enumerate(r,2)]

def match_rows(schedule,spaces):
    nums=defaultdict(list); names=defaultdict(list)
    for s in spaces:
        if norm(s['room_number']): nums[norm(s['room_number'])].append(s)
        if norm(s['room_name']): names[norm(s['room_name'])].append(s)
    out=[]; used=set()
    for r in schedule:
        cand=nums.get(norm(r['room_number']),[]) if norm(r['room_number']) else []
        method='ROOM_NUMBER'
        if len(cand)>1:
            same=[s for s in cand if norm(s['room_name'])==norm(r['room_name'])]
            cand=same if len(same)==1 else []
            method='ROOM_NUMBER_AND_NAME'
            status='MATCHED' if cand else 'AMBIGUOUS_ROOM_NUMBER'
        elif len(cand)==1: status='MATCHED'
        else:
            cand=names.get(norm(r['room_name']),[]) if norm(r['room_name']) else []
            status='MATCHED_NAME_ONLY' if len(cand)==1 else ('AMBIGUOUS_ROOM_NAME' if len(cand)>1 else 'NO_IFC_MATCH')
            method='ROOM_NAME'
        s=cand[0] if len(cand)==1 else None
        if s: used.add(s['global_id'])
        ga=s['footprint_area_m2'] if s else None
        ap=s['area_property_candidate_m2'] if s else None
        out.append({**r,'match_status':status,'match_method':method if s else '',
          'ifc_global_id':s['global_id'] if s else '', 'ifc_entity_id':s['entity_id'] if s else '',
          'ifc_room_number':s['room_number'] if s else '', 'ifc_room_name':s['room_name'] if s else '',
          'ifc_storey_assignment_method':s['storey_assignment_method'] if s else '',
          'ifc_geometric_footprint_m2':ga,'ifc_area_property_candidate_m2':ap,
          'area_difference_approved_minus_geometry_m2':r['approved_area_m2']-ga if ga is not None and r['approved_area_m2'] is not None else None,
          'area_difference_percent_of_approved':(r['approved_area_m2']-ga)/r['approved_area_m2']*100 if ga is not None and r['approved_area_m2'] not in (None,0) else None})
    return out,[s for s in spaces if s['global_id'] not in used]

def write_csv(path,rows,fields=None):
    fields=fields or (list(rows[0]) if rows else ['status'])
    with open(path,'w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore'); w.writeheader(); w.writerows(rows)

def main():
    root=tk.Tk(); root.withdraw()
    ifc=filedialog.askopenfilename(title='Select IFC',filetypes=[('IFC','*.ifc')])
    if not ifc:return
    outbase=filedialog.askdirectory(title='Select output folder')
    if not outbase:return
    schedule_path=filedialog.askopenfilename(title='Select approved area schedule CSV (Cancel to skip)',filetypes=[('CSV','*.csv')])
    slab_path=filedialog.askopenfilename(title='Optional: Phase 2 floor_element_footprints.geojson (Cancel to skip)',filetypes=[('GeoJSON','*.geojson *.json')])
    model=ifcopenshell.open(ifc); scale=length_scale(model); storeys=get_storeys(model)
    if not storeys: raise RuntimeError('No IfcBuildingStorey objects found.')
    labels='\n'.join(f"{i+1}. {s['name']} | #{s['entity_id']} | z={s['elevation_m']} m" for i,s in enumerate(storeys))
    idx=simpledialog.askinteger('Choose storey','Select storey number:\n\n'+labels,minvalue=1,maxvalue=len(storeys))
    if idx is None:return
    st=storeys[idx-1]; stobj=st['obj']; relmap=direct_containment_map(model); descendants=spatial_descendants(stobj)
    allspaces=model.by_type('IfcSpace'); settings=geom_settings(); candidates=[]; failures=[]
    for sp in allspaces:
        method=''; contained=relmap.get(sp.id(),set())
        if stobj.id() in contained: method='DIRECT_CONTAINMENT'
        elif sp.id() in descendants: method='SPATIAL_DECOMPOSITION'
        # Create geometry for spaces regardless; geometry Z can be used to assign spaces with missing spatial relations.
        try:
            footprint,ntri,nh,zmin,zmax=extract_footprint(sp,settings)
            pz=placement_z(sp,scale)
            zref=pz if pz is not None else ((zmin+zmax)/2 if zmin is not None and zmax is not None else None)
            if not method and st['elevation_m'] is not None and zref is not None:
                diffs=[(abs(zref-x['elevation_m']),x) for x in storeys if x['elevation_m'] is not None]
                nearest=min(diffs,key=lambda t:t[0]) if diffs else None
                if nearest and nearest[1]['entity_id']==stobj.id() and nearest[0][0]<=DEFAULT_Z_TOLERANCE_M:
                    method='ELEVATION_FALLBACK'
            if not method: continue
            nm=str(getattr(sp,'Name','') or '')
            long=str(getattr(sp,'LongName','') or '')
            desc=str(getattr(sp,'Description','') or '')
            # In this IFC export Name carries the room number; LongName/Description carries human-readable label.
            room_number=nm; room_name=long or desc
            area_props=props_area(sp)
            prop_area=next(iter(area_props.values()),None) if area_props else None
            candidates.append({'entity_id':sp.id(),'global_id':str(sp.GlobalId or ''),'room_number':room_number,'room_name':room_name,
              'object_type':str(getattr(sp,'ObjectType','') or ''),'predefined_type':str(getattr(sp,'PredefinedType','') or ''),
              'footprint':footprint,'footprint_area_m2':float(footprint.area),'triangle_count':ntri,'horizontal_triangle_count':nh,
              'z_min_m':zmin,'z_max_m':zmax,'placement_z_m':pz,'storey_assignment_method':method,
              'area_properties':area_props,'area_property_candidate_m2':prop_area})
        except Exception as e: failures.append({'entity_id':sp.id(),'global_id':str(sp.GlobalId or ''),'error':repr(e)})
    stamp=datetime.now().strftime('%Y%m%d_%H%M%S'); out=Path(outbase)/f'space_reconciliation_{stamp}'; out.mkdir(parents=True,exist_ok=True)
    inv=[]; feats=[]
    for s in candidates:
        inv.append({k:s[k] for k in ('entity_id','global_id','room_number','room_name','object_type','predefined_type','footprint_area_m2','triangle_count','horizontal_triangle_count','z_min_m','z_max_m','placement_z_m','storey_assignment_method') } | {'ifc_area_properties_json':json.dumps(s['area_properties'])})
        if not s['footprint'].is_empty: feats.append({'type':'Feature','properties':{k:s[k] for k in ('entity_id','global_id','room_number','room_name','footprint_area_m2','storey_assignment_method')},'geometry':mapping(s['footprint'])})
    write_csv(out/'space_inventory.csv',inv)
    with open(out/'space_footprints.geojson','w',encoding='utf-8') as f: json.dump({'type':'FeatureCollection','name':st['name'],'features':feats},f)
    rec=[]; unmatched=[]
    if schedule_path:
        rec,unmatched=match_rows(schedule_read(schedule_path),candidates); write_csv(out/'schedule_reconciliation.csv',rec)
        write_csv(out/'unmatched_ifc_spaces.csv',[{k:s[k] for k in ('entity_id','global_id','room_number','room_name','footprint_area_m2','storey_assignment_method')} for s in unmatched])
    overlap=None
    if slab_path:
        data=json.load(open(slab_path,encoding='utf-8')); geoms=[]
        from shapely.geometry import shape
        for ft in data.get('features',[]):
            if ft.get('geometry'): geoms.append(shape(ft['geometry']))
        su=unary_union(geoms) if geoms else Polygon(); rows=[]
        for s in candidates:
            inter=s['footprint'].intersection(su) if not s['footprint'].is_empty and not su.is_empty else Polygon()
            rows.append({'room_number':s['room_number'],'room_name':s['room_name'],'ifc_global_id':s['global_id'],'space_footprint_m2':s['footprint_area_m2'],'overlap_with_slab_footprints_m2':inter.area,'space_area_outside_slab_footprints_m2':max(0,s['footprint_area_m2']-inter.area),'space_area_covered_by_slab_footprints_percent':inter.area/s['footprint_area_m2']*100 if s['footprint_area_m2'] else None})
        write_csv(out/'space_slab_overlap.csv',rows); overlap={'slab_feature_count':len(geoms),'slab_union_area_m2':su.area,'note':'2D XY overlap only; not proof of room enclosure, GFA eligibility or scan visibility.'}
    summary={'created_at':datetime.now().isoformat(timespec='seconds'),'status':'SPACE_EXTRACTION_COMPLETE_REQUIRES_QA' if candidates else 'NO_SPACES_ASSIGNED_REVIEW_IFC_RELATIONSHIPS_AND_Z_TOLERANCE',
      'source_ifc':os.path.abspath(ifc),'ifc_schema':model.schema,'length_unit_scale_to_m':scale,
      'selected_storey':{k:st[k] for k in ('entity_id','name','global_id','elevation_m')},
      'ifcspace_count_in_model':len(allspaces),'directly_contained_count':sum(stobj.id() in relmap.get(x.id(),set()) for x in allspaces),
      'spatial_decomposition_descendant_count':sum(x.id() in descendants for x in allspaces),
      'assigned_space_count':len(candidates),'assignment_method_counts':{m:sum(x['storey_assignment_method']==m for x in candidates) for m in ('DIRECT_CONTAINMENT','SPATIAL_DECOMPOSITION','ELEVATION_FALLBACK')},
      'geometry_success_count':len(candidates),'geometry_failure_count':len(failures),'nonempty_footprint_count':sum(not x['footprint'].is_empty for x in candidates),
      'space_footprint_union_area_m2':unary_union([x['footprint'] for x in candidates if not x['footprint'].is_empty]).area if candidates else 0,
      'sum_individual_space_footprint_area_m2':sum(x['footprint_area_m2'] for x in candidates),
      'schedule_rows':len(rec),'schedule_matched_rows':sum(x['match_status'].startswith('MATCHED') for x in rec),
      'schedule_unmatched_or_ambiguous_rows':sum(not x['match_status'].startswith('MATCHED') for x in rec),
      'schedule_approved_area_total_m2':sum(x['approved_area_m2'] or 0 for x in schedule_read(schedule_path)) if schedule_path else None,
      'schedule_matched_approved_area_total_m2':sum(x['approved_area_m2'] or 0 for x in rec if x['match_status'].startswith('MATCHED')),
      'slab_overlap':overlap,'geometry_failures':failures,
      'limitations':['ELEVATION_FALLBACK assignments are heuristic; inspect room Z extents and assignment method before relying on them.','Geometry footprint area is a projected XY surface area, not automatically approved net/gross area.','IfcSpace area properties are reported separately; no automatic substitution is made.','Slab overlap is 2D projection only.','No scan registration or point-cloud visibility assessment is performed.'], 'output_directory':str(out)}
    json.dump(summary,open(out/'space_reconciliation_summary.json','w',encoding='utf-8'),indent=2,ensure_ascii=False)
    if failures: write_csv(out/'geometry_failures.csv',failures)
    messagebox.showinfo('Phase 5 revised',f'Assigned {len(candidates)} IfcSpace objects to {st["name"]}.\nReview assignment methods and summary in:\n{out}')

if __name__=='__main__':
    try: main()
    except Exception as e:
        try: messagebox.showerror('Phase 5 error',f'{e}\n\n{traceback.format_exc()}')
        except Exception: print(traceback.format_exc())
        raise
