"""Interactive IFC floor-plan review.

Use the floor plan to select elements, then approve (TRUE) or exclude (FALSE).
Decisions are written directly into surface_classification.csv.

Environment variables used by the master launcher:
  BPA_REVIEW_CLASSIFICATION
  BPA_REVIEW_FOOTPRINTS
  BPA_REVIEW_OUTPUT_DIR
"""
from __future__ import annotations
import csv, json, os
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

from matplotlib.figure import Figure
from matplotlib.patches import Polygon as MplPolygon
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from shapely.geometry import shape, Point

TRUE = {"true", "yes", "y", "1", "include", "included"}
FALSE = {"false", "no", "n", "0", "exclude", "excluded"}


def read_inputs():
    cp = os.environ.get("BPA_REVIEW_CLASSIFICATION")
    gp = os.environ.get("BPA_REVIEW_FOOTPRINTS")
    od = os.environ.get("BPA_REVIEW_OUTPUT_DIR")
    if not cp or not gp:
        raise RuntimeError("The floor-plan review must be launched from main.py so the project files are supplied.")
    cp, gp = Path(cp), Path(gp)
    out = Path(od) if od else cp.parent / "floorplan_review"
    if not cp.is_file(): raise FileNotFoundError(cp)
    if not gp.is_file(): raise FileNotFoundError(gp)
    with cp.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f); rows = list(reader); fields = list(reader.fieldnames or [])
    required = {"global_id", "include_in_target"}
    if not required.issubset(fields): raise ValueError(f"Classification CSV missing columns: {sorted(required-set(fields))}")
    data = json.loads(gp.read_text(encoding="utf-8-sig"))
    if data.get("type") != "FeatureCollection": raise ValueError("Footprint input is not a GeoJSON FeatureCollection.")
    geom_by_id = {}
    for feat in data.get("features", []):
        props = feat.get("properties") or {}; gid = str(props.get("global_id") or "").strip()
        if not gid or not feat.get("geometry"): continue
        try:
            geom = shape(feat["geometry"])
            if geom.is_empty: continue
            geom_by_id[gid] = geom if gid not in geom_by_id else geom_by_id[gid].union(geom)
        except Exception:
            continue
    for r in rows:
        r["global_id"] = str(r.get("global_id") or "").strip()
        r["_geometry"] = geom_by_id.get(r["global_id"])
    return cp, out, rows, fields, data


class FloorplanReview:
    def __init__(self, root, classification_path, output_dir, rows, fields, geojson):
        self.root, self.cp, self.out = root, classification_path, output_dir
        self.rows, self.fields, self.geojson = rows, fields, geojson
        self.visible_indices = []
        self.selected_index = None
        self.dirty = False
        self.storey = (geojson.get("properties") or {}).get("storey_name", "Storey not specified")
        self.root.title("BIM PointCloud Analyzer — Floor-plan classification review")
        self.root.geometry("1500x900")
        self.root.minsize(1100, 700)
        self._build_ui()
        self._refresh_list()
        self._draw_map()
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=8); outer.pack(fill="both", expand=True)
        header = ttk.Frame(outer); header.pack(fill="x", pady=(0, 8))
        ttk.Label(header, text="FLOOR-PLAN REVIEW", font=("Segoe UI", 17, "bold")).pack(side="left")
        self.summary_var = tk.StringVar(); ttk.Label(header, textvariable=self.summary_var).pack(side="right")
        body = ttk.Panedwindow(outer, orient="horizontal"); body.pack(fill="both", expand=True)
        left = ttk.Frame(body, padding=(0, 0, 8, 0), width=390); right = ttk.Frame(body)
        body.add(left, weight=0); body.add(right, weight=1)
        ttk.Label(left, text="Find and filter IFC elements", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        searchrow = ttk.Frame(left); searchrow.pack(fill="x", pady=(6, 4))
        ttk.Label(searchrow, text="Search").pack(side="left")
        self.search_var = tk.StringVar(); ent = ttk.Entry(searchrow, textvariable=self.search_var); ent.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.search_var.trace_add("write", lambda *_: self._refresh_list())
        filterrow = ttk.Frame(left); filterrow.pack(fill="x", pady=(0, 6))
        ttk.Label(filterrow, text="Show").pack(side="left")
        self.filter_var = tk.StringVar(value="All elements")
        combo = ttk.Combobox(filterrow, textvariable=self.filter_var, state="readonly", values=["All elements", "Pending review", "Approved (TRUE)", "Excluded (FALSE)", "No footprint geometry"], width=24)
        combo.pack(side="left", padx=8); combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_list())
        self.listbox = tk.Listbox(left, exportselection=False, font=("Consolas", 9), activestyle="dotbox")
        self.listbox.pack(fill="both", expand=True)
        self.listbox.bind("<<ListboxSelect>>", self._on_list_select)
        ttk.Separator(left).pack(fill="x", pady=8)
        self.detail_var = tk.StringVar(value="Select an element from the list or click its footprint on the plan.")
        ttk.Label(left, textvariable=self.detail_var, wraplength=360, justify="left").pack(fill="x", pady=(0, 8))
        actions = ttk.Frame(left); actions.pack(fill="x")
        ttk.Button(actions, text="Approve TRUE", command=lambda: self._set_decision(True)).grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=3)
        ttk.Button(actions, text="Exclude FALSE", command=lambda: self._set_decision(False)).grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Button(actions, text="Previous", command=lambda: self._move(-1)).grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=3)
        ttk.Button(actions, text="Next", command=lambda: self._move(1)).grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=3)
        actions.columnconfigure(0, weight=1); actions.columnconfigure(1, weight=1)
        ttk.Button(left, text="Save progress", command=self._save).pack(fill="x", pady=(8, 3))
        ttk.Button(left, text="Finish review", command=self._finish).pack(fill="x")
        ttk.Label(left, text="Tip: click a footprint on the plan to select it. Use the mouse wheel or toolbar to zoom/pan.", wraplength=360, foreground="#555").pack(fill="x", pady=(8, 0))

        self.fig = Figure(figsize=(9, 7), dpi=100)
        self.ax = self.fig.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        toolbar = NavigationToolbar2Tk(self.canvas, right, pack_toolbar=False); toolbar.update(); toolbar.pack(fill="x")
        self.canvas.mpl_connect("button_press_event", self._on_map_click)

    def _decision(self, row):
        v = str(row.get("include_in_target") or "").strip().casefold()
        return "TRUE" if v in TRUE else "FALSE" if v in FALSE else "PENDING"

    def _refresh_list(self):
        term = self.search_var.get().casefold().strip()
        filt = self.filter_var.get()
        self.visible_indices = []
        self.listbox.delete(0, "end")
        for i, row in enumerate(self.rows):
            dec = self._decision(row); has_geom = row.get("_geometry") is not None
            if filt == "Pending review" and dec != "PENDING": continue
            if filt == "Approved (TRUE)" and dec != "TRUE": continue
            if filt == "Excluded (FALSE)" and dec != "FALSE": continue
            if filt == "No footprint geometry" and has_geom: continue
            hay = " ".join(str(row.get(k, "")) for k in ("name", "global_id", "ifc_type", "suggested_class")).casefold()
            if term and term not in hay: continue
            self.visible_indices.append(i)
            name = str(row.get("name") or "(unnamed)")[:42]
            geom_mark = "MAP" if has_geom else "NO MAP"
            self.listbox.insert("end", f"{dec:7} | {geom_mark:6} | {name} | {row['global_id'][:12]}")
            self.listbox.itemconfig("end", foreground={"TRUE":"#16803c", "FALSE":"#bb3030", "PENDING":"#a36b00"}[dec])
        if self.selected_index not in self.visible_indices:
            self.selected_index = self.visible_indices[0] if self.visible_indices else None
        if self.selected_index is not None:
            pos = self.visible_indices.index(self.selected_index); self.listbox.selection_set(pos); self.listbox.see(pos)
        self._update_detail(); self._update_summary(); self._draw_map()

    def _update_summary(self):
        counts = {k: sum(self._decision(r)==k for r in self.rows) for k in ("TRUE", "FALSE", "PENDING")}
        self.summary_var.set(f"{len(self.rows)} elements   |   TRUE {counts['TRUE']}   FALSE {counts['FALSE']}   Pending {counts['PENDING']}")

    def _update_detail(self):
        if self.selected_index is None:
            self.detail_var.set("No elements match this filter."); return
        r = self.rows[self.selected_index]
        geom = r.get("_geometry")
        area = f"\nFootprint area: {geom.area:,.3f} m²" if geom is not None else "\nFootprint geometry: unavailable"
        self.detail_var.set(
            f"Name: {r.get('name','')}\nGlobal ID: {r.get('global_id','')}\n"
            f"IFC type: {r.get('ifc_type','')}\nGeometry: {r.get('geometry_status','unknown')}\n"
            f"Suggested class: {r.get('suggested_class','')}\nDecision: {self._decision(r)}{area}"
        )

    def _draw_map(self):
        self.ax.clear(); self.ax.set_title(f"IFC Floor-plan element review — {self.storey}\nGreen = TRUE | Red = FALSE | Amber = pending | Blue = selected")
        self.ax.set_xlabel("IFC project X (m)"); self.ax.set_ylabel("IFC project Y (m)")
        any_geom = False
        for i, row in enumerate(self.rows):
            geom = row.get("_geometry")
            if geom is None: continue
            any_geom = True
            dec = self._decision(row)
            color = "#20a050" if dec == "TRUE" else "#d94a4a" if dec == "FALSE" else "#d69b22"
            edge = "#0866cc" if i == self.selected_index else color
            lw = 2.4 if i == self.selected_index else 0.85
            geoms = list(geom.geoms) if geom.geom_type == "MultiPolygon" else [geom]
            for poly in geoms:
                if poly.geom_type != "Polygon": continue
                x, y = poly.exterior.xy
                self.ax.fill(x, y, facecolor=color, edgecolor=edge, alpha=0.24 if i != self.selected_index else 0.48, linewidth=lw)
                for ring in poly.interiors:
                    hx, hy = ring.xy; self.ax.plot(hx, hy, color=edge, linewidth=0.5)
            c = geom.representative_point()
            self.ax.text(c.x, c.y, str(i+1), fontsize=5.5, ha="center", va="center", color="#111", clip_on=True)
        if any_geom:
            self.ax.set_aspect("equal", adjustable="datalim"); self.ax.autoscale_view(); self.ax.margins(0.03)
        else:
            self.ax.text(0.5, 0.5, "No footprint geometries available", transform=self.ax.transAxes, ha="center")
        self.ax.grid(True, linewidth=0.3, alpha=0.3)
        self.fig.tight_layout(); self.canvas.draw_idle()

    def _on_list_select(self, _event=None):
        sel = self.listbox.curselection()
        if not sel: return
        self.selected_index = self.visible_indices[sel[0]]
        self._update_detail(); self._draw_map()

    def _on_map_click(self, event):
        if event.inaxes != self.ax or event.xdata is None or event.ydata is None: return
        point = Point(float(event.xdata), float(event.ydata))
        hits = []
        for i, row in enumerate(self.rows):
            geom = row.get("_geometry")
            if geom is not None:
                try:
                    if geom.covers(point): hits.append((geom.area, i))
                except Exception: pass
        if not hits: return
        self.selected_index = min(hits)[1]
        # Reset filters so the clicked feature is visible in the list.
        self.filter_var.set("All elements"); self.search_var.set("")
        self._refresh_list()

    def _set_decision(self, include):
        if self.selected_index is None: return
        row = self.rows[self.selected_index]
        if include:
            geom = row.get("_geometry")
            try: triangles = int(float(row.get("triangle_count") or 0))
            except (TypeError, ValueError): triangles = 0
            status = str(row.get("geometry_status") or "").strip().upper()
            if geom is None or status not in {"OK", "SUCCESS"} or triangles <= 0:
                messagebox.showwarning("Cannot approve element", "This element has no usable extracted floor geometry. Investigate its IFC geometry or mark it FALSE.", parent=self.root)
                return
            row["include_in_target"] = "TRUE"
            row["decision_status"] = "USER_APPROVED"
            if "user_classification" in row and not str(row.get("user_classification") or "").strip(): row["user_classification"] = "TARGET_FLOOR"
            row["review_notes"] = "Approved via interactive floor-plan review"
        else:
            row["include_in_target"] = "FALSE"
            row["decision_status"] = "USER_EXCLUDED"
            if "user_classification" in row and not str(row.get("user_classification") or "").strip(): row["user_classification"] = "EXCLUDED"
            row["review_notes"] = "Excluded via interactive floor-plan review"
        self.dirty = True
        self._refresh_list()

    def _move(self, step):
        if not self.visible_indices: return
        if self.selected_index not in self.visible_indices: pos = 0
        else: pos = self.visible_indices.index(self.selected_index)
        pos = max(0, min(len(self.visible_indices)-1, pos+step))
        self.selected_index = self.visible_indices[pos]
        self.listbox.selection_clear(0, "end"); self.listbox.selection_set(pos); self.listbox.see(pos)
        self._update_detail(); self._draw_map()

    def _save(self):
        self.out.mkdir(parents=True, exist_ok=True)
        with self.cp.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=self.fields, extrasaction="ignore")
            writer.writeheader()
            for row in self.rows:
                writer.writerow({k: row.get(k, "") for k in self.fields})
        counts = {k: sum(self._decision(r)==k for r in self.rows) for k in ("TRUE", "FALSE", "PENDING")}
        invalid_true = []
        for row in self.rows:
            if self._decision(row) != "TRUE":
                continue
            try: triangles = int(float(row.get("triangle_count") or 0))
            except (TypeError, ValueError): triangles = 0
            status = str(row.get("geometry_status") or "").strip().upper()
            if row.get("_geometry") is None or status not in {"OK", "SUCCESS"} or triangles <= 0:
                invalid_true.append(row.get("global_id", ""))
        complete = counts["PENDING"] == 0 and counts["TRUE"] > 0 and not invalid_true
        summary = {
            "status": "REVIEW_COMPLETE" if complete else "REVIEW_INCOMPLETE",
            "classification_csv": str(self.cp.resolve()),
            "element_count": len(self.rows), "approved_true": counts["TRUE"],
            "excluded_false": counts["FALSE"], "pending": counts["PENDING"],
            "invalid_true_count": len(invalid_true), "invalid_true_global_ids": invalid_true[:25],
            "storey_name": self.storey,
            "note": "TRUE decisions require a valid extracted footprint, geometry status OK/SUCCESS, and at least one triangle."
        }
        (self.out / "floorplan_review_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        self.dirty = False
        self._update_summary()
        return summary

    def _finish(self):
        summary = self._save()
        if summary["pending"] or summary.get("invalid_true_count", 0):
            messagebox.showwarning(
                "Review not complete",
                f"Pending decisions: {summary['pending']}\nTRUE elements with unusable geometry: {summary.get('invalid_true_count', 0)}\n\n"
                "Progress has been saved. Resolve these items before finishing.", parent=self.root)
            return
        if summary["approved_true"] == 0:
            messagebox.showerror("No approved elements", "At least one valid element must be approved TRUE before Run 2.", parent=self.root)
            return
        messagebox.showinfo("Review complete", f"Classification saved.\n\nTRUE: {summary['approved_true']}\nFALSE: {summary['excluded_false']}\n\nYou can now proceed to Run 2.", parent=self.root)
        self.root.destroy()

    def _close(self):
        if self.dirty:
            if messagebox.askyesno("Save progress?", "Save your classification changes before closing?", parent=self.root): self._save()
        self.root.destroy()


def main():
    cp, out, rows, fields, geo = read_inputs()
    root = tk.Tk()
    FloorplanReview(root, cp, out, rows, fields, geo)
    root.mainloop()
    summary_path = out / "floorplan_review_summary.json"
    if summary_path.exists(): print(summary_path.read_text(encoding="utf-8"))

if __name__ == "__main__":
    main()
