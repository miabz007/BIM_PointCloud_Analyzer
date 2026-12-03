from __future__ import annotations
import csv, json, traceback
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
import numpy as np

try:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
except ImportError:
    raise SystemExit('Matplotlib is required. Install with: py -m pip install matplotlib')

# Match the grid used in the B4 target-floor workflow.
GRID_SIZE_M = 0.1
POINT_CHUNK_SIZE = 1_000_000
DPI = 220
LOG_DENSITY = True


def choose_folder(title):
    value = filedialog.askdirectory(title=title)
    return Path(value) if value else None


def choose_file(title, filetypes):
    value = filedialog.askopenfilename(title=title, filetypes=filetypes)
    return Path(value) if value else None


def load_mask(path):
    with path.open('r', newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError('The IFC target grid mask CSV is empty.')
    required = {'grid_col', 'grid_row', 'centroid_x_m', 'centroid_y_m', 'target_area_m2'}
    missing = required - set(rows[0])
    if missing:
        raise ValueError('Mask CSV missing columns: ' + ', '.join(sorted(missing)))
    result = []
    for row in rows:
        result.append({
            'grid_col': int(float(row['grid_col'])),
            'grid_row': int(float(row['grid_row'])),
            'x': float(row['centroid_x_m']),
            'y': float(row['centroid_y_m']),
            'target_area_m2': float(row['target_area_m2']),
            'target_fraction': float(row.get('target_fraction') or 0),
            'target_status': row.get('target_status', '')
        })
    return result


def infer_grid_origin(rows):
    # Full cells have true cell-centre centroids; clipped boundary cells may not.
    full = [r for r in rows if r['target_fraction'] >= 0.999]
    source = full if len(full) >= 10 else rows
    x_values = [r['x'] - (r['grid_col'] + 0.5) * GRID_SIZE_M for r in source]
    y_values = [r['y'] - (r['grid_row'] + 0.5) * GRID_SIZE_M for r in source]
    x0, y0 = float(np.median(x_values)), float(np.median(y_values))
    x_err = float(np.median(np.abs(np.asarray(x_values) - x0)))
    y_err = float(np.median(np.abs(np.asarray(y_values) - y0)))
    if max(x_err, y_err) > GRID_SIZE_M * 0.20:
        raise ValueError(
            f'Grid origin inference failed (median errors X={x_err:.4f}m, Y={y_err:.4f}m). '
            'Check GRID_SIZE_M and confirm this is the matching IFC grid-mask CSV.'
        )
    return x0, y0, ('full target cells' if source is full else 'all mask cells')


def find_point_files(folder):
    files = sorted(folder.glob('*.npy'))
    if not files:
        raise FileNotFoundError('No .npy files found. Select the folder containing cropped XYZ arrays from e57_b4_crop.py.')
    return files


def rasterise_points(files, cmin, cmax, rmin, rmax, x0, y0):
    # Counts every finite point without loading all scans into RAM at once.
    counts = np.zeros((rmax-rmin+1, cmax-cmin+1), dtype=np.uint32)
    finite_total = inside_total = outside_total = 0
    for i, path in enumerate(files, 1):
        print(f'[{i}/{len(files)}] Processing {path.name}')
        arr = np.load(path, mmap_mode='r', allow_pickle=False)
        if arr.ndim != 2 or arr.shape[1] < 3:
            raise ValueError(f'{path.name} must be an N x 3 (or wider) XYZ array; got {arr.shape}')
        for start in range(0, arr.shape[0], POINT_CHUNK_SIZE):
            pts = np.asarray(arr[start:start+POINT_CHUNK_SIZE, :3], dtype=np.float64)
            pts = pts[np.isfinite(pts).all(axis=1)]
            finite_total += len(pts)
            if not len(pts):
                continue
            cols = np.floor((pts[:, 0]-x0)/GRID_SIZE_M).astype(np.int64)
            rows = np.floor((pts[:, 1]-y0)/GRID_SIZE_M).astype(np.int64)
            inside = (cols >= cmin) & (cols <= cmax) & (rows >= rmin) & (rows <= rmax)
            inside_total += int(inside.sum())
            outside_total += int(len(pts)-inside.sum())
            if inside.any():
                np.add.at(counts, (rows[inside]-rmin, cols[inside]-cmin), 1)
        del arr
    return counts, finite_total, inside_total, outside_total


def create_plot(counts, mask_rows, x0, y0, cmin, rmin, output_path, inside_points, target_area):
    height, width = counts.shape
    left, right = x0+cmin*GRID_SIZE_M, x0+(cmin+width)*GRID_SIZE_M
    bottom, top = y0+rmin*GRID_SIZE_M, y0+(rmin+height)*GRID_SIZE_M
    fig, ax = plt.subplots(figsize=(15, 11))
    values = np.log10(counts.astype(np.float64)+1) if LOG_DENSITY else counts
    im = ax.imshow(values, origin='lower', extent=(left,right,bottom,top),
                   interpolation='nearest', aspect='equal', cmap='viridis')
    cb = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02)
    cb.set_label('log10(point count per 100 mm cell + 1)' if LOG_DENSITY else 'Point count per 100 mm cell')

    # IFC grid lines are drawn over the density raster, not overlaid on a point sample.
    vertical = [[(left+i*GRID_SIZE_M,bottom),(left+i*GRID_SIZE_M,top)] for i in range(width+1)]
    horizontal = [[(left,bottom+j*GRID_SIZE_M),(right,bottom+j*GRID_SIZE_M)] for j in range(height+1)]
    ax.add_collection(LineCollection(vertical+horizontal, colors='white', linewidths=0.22, alpha=0.42, zorder=3))

    target = np.zeros((height,width), dtype=np.uint8)
    for r in mask_rows:
        if r['target_area_m2'] <= 0:
            continue
        c, rr = r['grid_col']-cmin, r['grid_row']-rmin
        if 0 <= c < width and 0 <= rr < height:
            target[rr,c] = 1
    xc = left+(np.arange(width)+0.5)*GRID_SIZE_M
    yc = bottom+(np.arange(height)+0.5)*GRID_SIZE_M
    if target.any():
        ax.contour(xc, yc, target, levels=[0.5], colors=['red'], linewidths=0.9, zorder=5)

    ax.set_title('Point Cloud Density Overlaid with IFC Target-Floor Grid', fontsize=14, fontweight='bold')
    ax.set_xlabel('Project X coordinate (m)')
    ax.set_ylabel('Project Y coordinate (m)')
    ax.set_xlim(left,right); ax.set_ylim(bottom,top)
    ax.set_aspect('equal', adjustable='box'); ax.grid(False)
    fig.text(0.12,0.025,
             f'Grid: {GRID_SIZE_M*1000:.0f} mm | Points within grid extent: {inside_points:,} | IFC target-floor area: {target_area:,.2f} m²',
             fontsize=9)
    fig.text(0.12,0.008,
             'White lines = 100 mm IFC analysis grid | Red outline = IFC target-floor mask | Colour = point density',
             fontsize=8)
    fig.savefig(output_path, dpi=DPI, bbox_inches='tight', facecolor='white')
    plt.close(fig)


def save_density_csv(counts, mask_rows, cmin, rmin, path):
    lookup = {(r['grid_col'],r['grid_row']):r for r in mask_rows}
    fields = ['grid_col','grid_row','point_count','target_area_m2','target_fraction','target_status']
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields); writer.writeheader()
        for rr in range(counts.shape[0]):
            for cc in range(counts.shape[1]):
                col,row = cmin+cc,rmin+rr
                m = lookup.get((col,row), {})
                writer.writerow({
                    'grid_col':col,'grid_row':row,'point_count':int(counts[rr,cc]),
                    'target_area_m2':m.get('target_area_m2',0),
                    'target_fraction':m.get('target_fraction',0),
                    'target_status':m.get('target_status','OUTSIDE_IFC_TARGET_MASK')
                })


def main():
    root = tk.Tk(); root.withdraw()
    messagebox.showinfo('Point Cloud–IFC Grid Overlay', 'Select the folder containing cropped XYZ .npy files.')
    point_folder = choose_folder('Select cropped E57 XYZ .npy folder')
    if not point_folder: return
    mask_path = choose_file('Select IFC target grid mask CSV', [('CSV files','*.csv'),('All files','*.*')])
    if not mask_path: return
    output_parent = choose_folder('Select output folder')
    if not output_parent: return
    try:
        print('Loading IFC target grid mask...')
        mask = load_mask(mask_path)
        x0,y0,origin_source = infer_grid_origin(mask)
        cmin,cmax = min(r['grid_col'] for r in mask),max(r['grid_col'] for r in mask)
        rmin,rmax = min(r['grid_row'] for r in mask),max(r['grid_row'] for r in mask)
        target_area = sum(r['target_area_m2'] for r in mask if r['target_area_m2'] > 0)
        files = find_point_files(point_folder)
        print(f'Found {len(files)} XYZ arrays. Grid origin: X={x0:.4f}, Y={y0:.4f} m ({origin_source})')
        counts,finite,inside,outside = rasterise_points(files,cmin,cmax,rmin,rmax,x0,y0)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        out = output_parent/f'pointcloud_ifc_overlay_{stamp}'; out.mkdir(parents=True,exist_ok=True)
        png = out/'01_pointcloud_ifc_grid_overlay.png'
        csv_path = out/'02_point_count_per_ifc_grid_cell.csv'
        json_path = out/'03_overlay_summary.json'
        print('Creating density overlay image...')
        create_plot(counts,mask,x0,y0,cmin,rmin,png,inside,target_area)
        print('Writing grid-cell point counts...')
        save_density_csv(counts,mask,cmin,rmin,csv_path)
        summary = {
            'created_at':datetime.now().isoformat(timespec='seconds'),
            'status':'POINT_CLOUD_IFC_GRID_OVERLAY_COMPLETE_REQUIRES_VISUAL_QA',
            'grid_size_m':GRID_SIZE_M,'point_chunk_size':POINT_CHUNK_SIZE,
            'point_cloud_array_count':len(files),'point_cloud_files':[p.name for p in files],
            'finite_points_processed':finite,'points_inside_ifc_grid_extent':inside,
            'points_outside_ifc_grid_extent':outside,'ifc_target_grid_cell_count':len(mask),
            'target_floor_area_m2':target_area,'grid_origin_x_m':x0,'grid_origin_y_m':y0,
            'grid_origin_inference_source':origin_source,'grid_col_range':[cmin,cmax],
            'grid_row_range':[rmin,rmax],'occupied_grid_cells':int(np.count_nonzero(counts)),
            'zero_point_cells_in_extent':int(counts.size-np.count_nonzero(counts)),
            'limitations':[
                'Top-down XY density overlay only; it is not a 3D registration or vertical-accuracy test.',
                'Every finite point in the selected cropped NPY arrays is counted; points are aggregated per grid cell rather than individually drawn.',
                'Point density includes all object returns in the cropped cloud, not only floor returns.',
                'Red outline is the IFC target-floor mask boundary, not every individual IFC element boundary.',
                'Grid origin is inferred from the mask centroids and should be visually checked.',
                'Visual XY alignment does not prove Z alignment or scan registration accuracy.'
            ]
        }
        json_path.write_text(json.dumps(summary,indent=4),encoding='utf-8')
        print('\nCOMPLETED')
        print(f'Finite points processed: {finite:,}; within extent: {inside:,}; outside: {outside:,}')
        print(f'Occupied grid cells: {np.count_nonzero(counts):,}')
        print(f'Output: {out}')
        messagebox.showinfo('Overlay completed',
            f'Point cloud–IFC grid overlay generated.\n\nFinite points: {finite:,}\nPoints within grid: {inside:,}\nOccupied cells: {np.count_nonzero(counts):,}\n\nOutput:\n{out}')
    except Exception as exc:
        traceback.print_exc()
        messagebox.showerror('Overlay failed',f'{exc}\n\nSee the terminal for details.')

if __name__ == '__main__':
    main()
