"""
Reusable IFC 2D Element Footprint Review
----------------------------------------
Select a footprint GeoJSON exported by the generic IFC extraction workflow.
Creates:
  - element_overview_plan.png (numbered overview)
  - individual_element_atlas.pdf (four elements per page)
  - element_schedule.csv (number-to-IFC-ID cross-reference)
  - review_summary.json

Requirements:
    pip install matplotlib numpy

The input GeoJSON must be a FeatureCollection with Polygon/MultiPolygon features.
Expected optional properties: global_id, entity_id, name, ifc_type,
triangle_count, projected_area_xy_m2. Missing properties are left blank.
Coordinates are plotted as supplied; no CRS transformation is performed.
"""
import csv, json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon as MplPolygon
from matplotlib.collections import PatchCollection
from matplotlib.backends.backend_pdf import PdfPages

def polygons(geom):
    if not geom: return
    typ, coords = geom.get("type"), geom.get("coordinates", [])
    if typ == "Polygon": yield coords
    elif typ == "MultiPolygon":
        for poly in coords: yield poly

def xy_ring(ring):
    return [(float(p[0]), float(p[1])) for p in ring if len(p) >= 2]

def centroid(poly):
    pts=xy_ring(poly[0]) if poly else []
    if len(pts)<3: return (sum(x for x,y in pts)/max(len(pts),1),sum(y for x,y in pts)/max(len(pts),1))
    if pts[0]!=pts[-1]: pts.append(pts[0])
    a2=cx=cy=0.0
    for (x0,y0),(x1,y1) in zip(pts[:-1],pts[1:]):
        c=x0*y1-x1*y0; a2+=c; cx+=(x0+x1)*c; cy+=(y0+y1)*c
    if abs(a2)<1e-12: return (sum(x for x,y in pts)/len(pts),sum(y for x,y in pts)/len(pts))
    return cx/(3*a2),cy/(3*a2)

def bounds(geom):
    x=[]; y=[]
    for poly in polygons(geom):
        for ring in poly:
            for p in ring:
                if len(p)>=2: x.append(float(p[0])); y.append(float(p[1]))
    return (min(x),min(y),max(x),max(y)) if x else (0,0,0,0)

def build_records(data):
    rows=[]
    for number,feature in enumerate(data.get("features",[]),1):
        props=feature.get("properties") or {}; geom=feature.get("geometry") or {}
        polys=list(polygons(geom))
        if not polys: continue
        def ext_area(poly):
            pts=xy_ring(poly[0]) if poly else []
            if len(pts)<3: return 0
            return abs(sum(pts[i][0]*pts[(i+1)%len(pts)][1]-pts[(i+1)%len(pts)][0]*pts[i][1] for i in range(len(pts)))/2)
        anchor=centroid(max(polys,key=ext_area)); b=bounds(geom)
        rows.append({
            "map_id":number,"global_id":props.get("global_id",""),
            "entity_id":props.get("entity_id",""),"name":props.get("name","(unnamed IFC element)"),
            "ifc_type":props.get("ifc_type",""),"triangle_count":props.get("triangle_count",""),
            "projected_area_xy_m2":props.get("projected_area_xy_m2",""),
            "centroid_x":anchor[0],"centroid_y":anchor[1],
            "min_x":b[0],"min_y":b[1],"max_x":b[2],"max_y":b[3],"geometry":geom})
    return rows

def main():
    root=tk.Tk(); root.withdraw()
    source=filedialog.askopenfilename(title="Select IFC footprint GeoJSON",filetypes=[("GeoJSON","*.geojson *.json"),("All files","*.*")])
    if not source: return
    output=filedialog.askdirectory(title="Select output folder")
    if not output: return
    with open(source,encoding="utf-8") as f: data=json.load(f)
    if data.get("type")!="FeatureCollection": raise ValueError("Input must be a GeoJSON FeatureCollection.")
    rows=build_records(data)
    if not rows: raise ValueError("No Polygon or MultiPolygon features found.")
    out=Path(output); out.mkdir(parents=True,exist_ok=True)
    storey=(data.get("properties") or {}).get("storey_name","Storey not specified")
    columns=[k for k in rows[0] if k!="geometry"]
    with open(out/"element_schedule.csv","w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=columns); w.writeheader()
        for row in rows: w.writerow({k:row[k] for k in columns})
    fig,ax=plt.subplots(figsize=(16,12)); cmap=plt.get_cmap("turbo",max(2,len(rows)))
    for i,row in enumerate(rows):
        patches=[]
        for poly in polygons(row["geometry"]):
            for ring in poly:
                pts=xy_ring(ring)
                if len(pts)>=3: patches.append(MplPolygon(pts,closed=True))
        if patches:
            ax.add_collection(PatchCollection(patches,facecolor=[cmap(i)],edgecolor="#222222",linewidth=.65,alpha=.42))
        ax.text(row["centroid_x"],row["centroid_y"],str(row["map_id"]),ha="center",va="center",fontsize=6,
                bbox=dict(boxstyle="circle,pad=.18",fc="white",ec="#333",lw=.45,alpha=.92))
    x0=min(r["min_x"] for r in rows); x1=max(r["max_x"] for r in rows)
    y0=min(r["min_y"] for r in rows); y1=max(r["max_y"] for r in rows)
    px=max((x1-x0)*.035,.2); py=max((y1-y0)*.035,.2)
    ax.set_xlim(x0-px,x1+px); ax.set_ylim(y0-py,y1+py); ax.set_aspect("equal",adjustable="box")
    ax.set_xlabel("IFC project X (source units)"); ax.set_ylabel("IFC project Y (source units)")
    ax.set_title(f"IFC Element Footprint Review — {storey}\\n{len(rows)} elements | See element_schedule.csv")
    ax.grid(True,linewidth=.3,alpha=.35); fig.tight_layout()
    fig.savefig(out/"element_overview_plan.png",dpi=240,bbox_inches="tight"); plt.close(fig)
    with PdfPages(out/"individual_element_atlas.pdf") as pdf:
        for start in range(0,len(rows),4):
            batch=rows[start:start+4]; fig,axes=plt.subplots(2,2,figsize=(11.7,8.3))
            for ax,row in zip(axes.flat,batch):
                for poly in polygons(row["geometry"]):
                    for ri,ring in enumerate(poly):
                        pts=xy_ring(ring)
                        if len(pts)>=3: ax.add_patch(MplPolygon(pts,closed=True,facecolor="#9ecae1" if ri==0 else "white",edgecolor="#174a6e",linewidth=1))
                a,b,c,d=row["min_x"],row["min_y"],row["max_x"],row["max_y"]
                dx=max((c-a)*.12,.05); dy=max((d-b)*.12,.05)
                ax.set_xlim(a-dx,c+dx); ax.set_ylim(b-dy,d+dy); ax.set_aspect("equal",adjustable="box")
                try: area=f'{float(row["projected_area_xy_m2"]):,.3f} m²'
                except: area="Area not supplied"
                ax.set_title(f'ID {row["map_id"]} | {row["name"]}\\nGlobal ID: {row["global_id"]}\\n{row["ifc_type"]} | {area}',fontsize=8)
                ax.grid(True,linewidth=.25,alpha=.3); ax.tick_params(labelsize=6)
            for ax in axes.flat[len(batch):]: ax.axis("off")
            fig.suptitle(f"IFC Individual Element Atlas — {storey} | {start+1}–{start+len(batch)}",fontsize=12)
            fig.tight_layout(rect=[0,0,1,.95]); pdf.savefig(fig,bbox_inches="tight"); plt.close(fig) # type: ignore
    summary={"status":"REVIEW_MAP_GENERATED","source_geojson":str(Path(source).resolve()),
             "storey_name":storey,"elements_plotted":len(rows),
             "coordinate_note":(data.get("properties") or {}).get("coordinate_note","No CRS/coordinate transformation applied."),
             "outputs":["element_overview_plan.png","individual_element_atlas.pdf","element_schedule.csv"],
             "limitation":"Geometry is visualized as supplied; no classification, GFA, registration or point-cloud coverage validation is performed."}
    (out/"review_summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    messagebox.showinfo("Complete",f"Created review maps for {len(rows)} elements in:\\n{out}")

if __name__=="__main__":
    main()
