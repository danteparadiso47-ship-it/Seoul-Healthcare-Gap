"""Export fixed-layout weekday maps and animated GIFs from v3 OOF predictions.

Run from the project root. No model refit is performed; this uses saved OOF scores.
"""
from pathlib import Path
import pandas as pd
import geopandas as gpd
import matplotlib.pyplot as plt
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
RES, FIG = ROOT / 'results' / 'ml' / 'tables', ROOT / 'results' / 'ml' / 'figures'
TAG = '20261210_v3'
pred = pd.read_parquet(RES / f'ml_night_oof_predictions_{TAG}.parquet')
grid_path = ROOT / 'data' / 'processed' / 'demand' / 'grid_250m_20261204_v1.gpkg'
grid = gpd.read_file(grid_path).to_crs(5179)

# Keep plotting portable across operating systems.
plt.rcParams['font.family'] = 'DejaVu Sans'
plt.rcParams['axes.unicode_minus'] = False
day_names = {'wd': '평일', 'sat': '토요일', 'sun': '일요일', 'hol': '공휴일'}
model_names = {'logistic': '로지스틱', 'random_forest': '랜덤포레스트'}
days = ['wd', 'sat', 'sun', 'hol']

# Shared fixed bounds preserve the same spatial extent and map scale in every frame.
bounds = grid.total_bounds
cx, cy = (bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2
side = max(bounds[2] - bounds[0], bounds[3] - bounds[1]) * 1.08
xlim = (cx - side / 2, cx + side / 2)
ylim = (cy - side / 2, cy + side / 2)

for model in ['logistic', 'random_forest']:
    frames = []
    for day in days:
        q = pred[(pred.model == model) & (pred.day_type == day)].copy()
        if q.empty:
            raise ValueError(f'Missing OOF predictions for {model}/{day}')
        fig = plt.figure(figsize=(8, 7), dpi=180, facecolor='white')
        # Fixed axes placement across every PNG/GIF frame.
        ax = fig.add_axes([0.035, 0.055, 0.79, 0.84])
        grid.boundary.plot(ax=ax, color='#d6d6d6', linewidth=0.18)
        points = ax.scatter(q.x, q.ycoord, c=q.score, cmap='viridis', vmin=0, vmax=1,
                            s=9, linewidths=0, zorder=3)
        ax.set_xlim(xlim); ax.set_ylim(ylim); ax.set_aspect('equal'); ax.set_axis_off()
        fig.suptitle(f'{model_names[model]} | {day_names[day]}', x=0.43, y=0.965, fontsize=17)
        cax = fig.add_axes([0.865, 0.20, 0.027, 0.61])
        cb = fig.colorbar(points, cax=cax)
        cb.set_label('공간 그룹 OOF 예측 점수', fontsize=11, labelpad=9)
        cb.set_ticks([0, .2, .4, .6, .8, 1.0])
        path = FIG / f'ml_night_map_{model}_{day}_{TAG}.png'
        fig.savefig(path, dpi=180, facecolor='white')
        plt.close(fig)
        frames.append(Image.open(path).convert('RGB'))

    gif_path = FIG / f'ml_night_maps_{model}_{TAG}.gif'
    frames[0].save(gif_path, save_all=True, append_images=frames[1:], duration=1600,
                   loop=0, disposal=2, optimize=False)
    print(f'{model}: exported {len(frames)} PNGs and {gif_path.name}')
