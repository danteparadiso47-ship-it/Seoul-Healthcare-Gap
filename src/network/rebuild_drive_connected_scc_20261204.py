#!/usr/bin/env python
"""Rebuild 250 m hourly vehicle OD with origins attached to routable OSM components."""
import csv
import json
import os
import platform
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from osgeo import gdal
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
OUTPUT_DIR = PROJECT_ROOT / 'data' / 'processed' / 'network'
WORK_DIR = PROJECT_ROOT / 'data' / 'interim' / 'network'
ENV_PREFIX = None
os.environ.setdefault('LINK_PROJECT_ROOT', str(PROJECT_ROOT))
os.environ.setdefault('LINK_INPUT_DIR', str(PROJECT_ROOT))
os.environ.setdefault('LINK_WORK_DIR', str(WORK_DIR))
os.environ.setdefault('LINK_OUTPUT_DIR', str(OUTPUT_DIR))
sys.path.insert(0, str(SCRIPT_DIR))
import build_link_outputs as build

TAG = '20261204_v1'
SNAP_SPEED_MPM = 500.0  # 30 km/h connector penalty
MAX_TIME_MIN = 45.0


def component_can_reach_main(es, ed, labels, main_label):
    """Return SCC labels with a directed path to the largest SCC."""
    ncomp = int(labels.max()) + 1
    src = labels[es]
    dst = labels[ed]
    keep = src != dst
    dag = coo_matrix((np.ones(int(keep.sum()), dtype=np.uint8),
                      (dst[keep], src[keep])), shape=(ncomp, ncomp)).tocsr()
    seen = np.zeros(ncomp, dtype=bool)
    stack = [int(main_label)]
    seen[main_label] = True
    while stack:
        node = stack.pop()
        for nxt in dag.indices[dag.indptr[node]:dag.indptr[node + 1]]:
            if not seen[nxt]:
                seen[nxt] = True
                stack.append(int(nxt))
    return seen


def write_snap_audit(path, ids, points, net_xy, chosen_nodes, nearest_nodes,
                     nearest_dist, chosen_dist, labels, main_label, kind):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['entity_type', 'entity_id', 'original_nearest_node_id',
                    'original_nearest_node_component_size', 'original_snap_m',
                    'routed_node_id', 'routed_component_size', 'routed_snap_m',
                    'node_relocation_m', 'snap_action'])
        for i, entity_id in enumerate(ids):
            old = int(nearest_nodes[i]); new = int(chosen_nodes[i])
            displacement = float(np.linalg.norm(net_xy[old] - net_xy[new]))
            action = 'nearest_road_node' if old == new else 'nearest_largest_strong_component'
            w.writerow([kind, entity_id, old, int(np.sum(labels == labels[old])),
                        round(float(nearest_dist[i]), 2), new,
                        int(np.sum(labels == labels[new])), round(float(chosen_dist[i]), 2),
                        round(displacement, 2), action])


def write_od_hourly(graphs, facility_items, grid_items, grid_nodes, grid_snap, facility_attrs):
    grid_count = len(grid_items)
    facility_count = len(facility_items)
    grid_any_hour_count = np.zeros(grid_count, dtype=np.uint8)
    facility_any_hour_count = np.zeros(facility_count, dtype=np.uint8)
    grid_hourly_counts = np.zeros((24, grid_count), dtype=np.uint16)
    facility_hourly_counts = np.zeros((24, facility_count), dtype=np.uint16)
    hourly_rows = []
    started = time.time()
    for hour in range(24):
        graph = graphs[f'h{hour:02d}']
        reverse_graph = graph.transpose().tocsr()
        path = OUTPUT_DIR / f'od_drive_grid_facility_hourly_{TAG}_h{hour:02d}.parquet'
        schema = pa.schema([
            ('grid_id', pa.string()), ('hpid', pa.string()), ('time_min', pa.float64()),
            ('snap_grid_m', pa.float64()), ('snap_fac_m', pa.float64()),
            ('hour', pa.int8())
        ])
        writer = pq.ParquetWriter(path, schema, compression='zstd')
        rows = []
        nrows = 0
        try:
            for fi, (hpid, facility_node, facility_snap) in enumerate(facility_items):
                distances = build.dijkstra(
                    reverse_graph, indices=int(facility_node), limit=MAX_TIME_MIN,
                    return_predecessors=False
                )
                vals = distances[grid_nodes] + facility_snap / SNAP_SPEED_MPM + grid_snap / SNAP_SPEED_MPM
                reached = np.flatnonzero(np.isfinite(vals) & (vals <= MAX_TIME_MIN))
                grid_hourly_counts[hour, reached] += 1
                facility_hourly_counts[hour, fi] = len(reached)
                for gi in reached:
                    rows.append((grid_items[gi][0], hpid, round(float(vals[gi]), 3),
                                 round(float(grid_snap[gi]), 2), round(float(facility_snap), 2), hour))
                    if len(rows) >= 32768:
                        writer.write_table(pa.Table.from_pylist(
                            [dict(zip(schema.names, row)) for row in rows], schema=schema
                        ))
                        nrows += len(rows)
                        rows.clear()
                if (fi + 1) % 200 == 0 or fi + 1 == facility_count:
                    print(f'OD hour={hour:02d} facility={fi+1}/{facility_count} '
                          f'rows_buffer={len(rows)} elapsed_min={(time.time()-started)/60:.1f}', flush=True)
            if rows:
                writer.write_table(pa.Table.from_pylist(
                    [dict(zip(schema.names, row)) for row in rows], schema=schema
                ))
                nrows += len(rows)
        finally:
            writer.close()
        grid_any_hour_count += (grid_hourly_counts[hour] > 0)
        facility_any_hour_count += (facility_hourly_counts[hour] > 0)
        hourly_rows.append(nrows)
        print(f'OD complete hour={hour:02d} rows={nrows} '
              f'grids_with_od={(grid_hourly_counts[hour] > 0).sum()} '
              f'facilities_with_od={(facility_hourly_counts[hour] > 0).sum()}', flush=True)

    grid_path = OUTPUT_DIR / f'od_drive_grid_coverage_{TAG}.csv'
    with grid_path.open('w', encoding='utf-8-sig', newline='') as f:
        fields = ['grid_id', 'snap_grid_m', 'hours_with_any_facility_within_45min']
        fields += [f'n_facilities_h{h:02d}_within_45min' for h in range(24)]
        w = csv.writer(f); w.writerow(fields)
        for i, (grid_id, _, _) in enumerate(grid_items):
            w.writerow([grid_id, round(float(grid_snap[i]), 2),
                        int(grid_any_hour_count[i]),
                        *[int(grid_hourly_counts[h, i]) for h in range(24)]])

    facility_path = OUTPUT_DIR / f'od_drive_facility_coverage_{TAG}.csv'
    with facility_path.open('w', encoding='utf-8-sig', newline='') as f:
        fields = ['hpid', 'peds_tier', 'facility_snap_m', 'hours_with_any_grid_within_45min']
        fields += [f'grids_h{h:02d}_within_45min' for h in range(24)]
        w = csv.writer(f); w.writerow(fields)
        for i, (hpid, _, snap_m) in enumerate(facility_items):
            w.writerow([hpid, facility_attrs[i].get('peds_tier', ''), round(float(snap_m), 2),
                        int(facility_any_hour_count[i]), *facility_hourly_counts[:, i].tolist()])

    return hourly_rows, grid_path, facility_path


def main():
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    grid_ids, grid_xy, _ = build.pointset(
        build.find('*grid_250m_20261204_v1.gpkg'), 'grid_250m', 'grid_id'
    )
    facility_ids, facility_xy, facility_attrs = build.pointset(
        build.find('*supply_facilities_point*gpkg'), 'supply_facilities_point',
        'hpid', ('peds_tier',)
    )
    print(f'INPUT grids={len(grid_ids)} facilities={len(facility_ids)}', flush=True)
    profile = PROJECT_ROOT / 'data' / 'interim' / 'network' / 'topis_speed_profile_hourly.json'
    dxy, es, ed, edge_len, edge_cls, speeds = build.build_drive_graph_allvertices(profile)
    adjacency = coo_matrix((np.ones(len(es), dtype=np.uint8), (es, ed)),
                           shape=(len(dxy), len(dxy))).tocsr()
    ncomp, labels = connected_components(adjacency, directed=True, connection='strong')
    component_sizes = np.bincount(labels, minlength=ncomp)
    main_label = int(component_sizes.argmax())
    main_nodes = np.flatnonzero(labels == main_label)
    reaches_main = component_can_reach_main(es, ed, labels, main_label)
    print(f'NETWORK nodes={len(dxy)} arcs={len(es)} scc_count={ncomp} '
          f'largest_scc_nodes={len(main_nodes)}', flush=True)

    all_tree = cKDTree(dxy)
    nearest_grid_dist, nearest_grid_nodes = all_tree.query(grid_xy, k=1)
    nearest_fac_dist, nearest_fac_nodes = all_tree.query(facility_xy, k=1)
    # Retain a nearby directed network node if it can reach the main strongly
    # connected component. Otherwise attach to the nearest node in that component.
    grid_nodes = nearest_grid_nodes.astype(np.int64).copy()
    bad_grid = ~reaches_main[labels[grid_nodes]]
    main_tree = cKDTree(dxy[main_nodes])
    relocated_grid_dist = nearest_grid_dist.copy()
    if bad_grid.any():
        relocated_grid_dist[bad_grid], main_ix = main_tree.query(grid_xy[bad_grid], k=1)
        grid_nodes[bad_grid] = main_nodes[main_ix]
    # All facility destinations share a single strongly connected road component.
    facility_dist, facility_ix = main_tree.query(facility_xy, k=1)
    facility_nodes = main_nodes[facility_ix]
    print(f'ATTACH grids_relocated_to_scc={int(bad_grid.sum())} '
          f'grids_snap_gt250={int((relocated_grid_dist > 250).sum())} '
          f'grids_snap_max={float(relocated_grid_dist.max()):.1f} '
          f'facilities_snap_max={float(facility_dist.max()):.1f}', flush=True)

    audit_path = OUTPUT_DIR / f'od_drive_network_snap_audit_{TAG}.csv'
    with audit_path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['entity_type', 'entity_id', 'original_nearest_node_id',
                    'original_nearest_component_size', 'original_snap_m', 'routed_node_id',
                    'routed_component_size', 'routed_snap_m', 'node_relocation_m', 'snap_action'])
        for kind, ids, xy, old_nodes, old_dist, new_nodes, new_dist in (
            ('grid', grid_ids, grid_xy, nearest_grid_nodes, nearest_grid_dist,
             grid_nodes, relocated_grid_dist),
            ('facility', facility_ids, facility_xy, nearest_fac_nodes, nearest_fac_dist,
             facility_nodes, facility_dist),
        ):
            for i, entity_id in enumerate(ids):
                old = int(old_nodes[i]); new = int(new_nodes[i])
                movement = float(np.linalg.norm(dxy[old] - dxy[new]))
                if old == new:
                    action = 'nearest_road_node'
                elif kind == 'grid' and bad_grid[i]:
                    action = 'nearest_largest_strong_component'
                elif kind == 'facility':
                    action = 'nearest_largest_strong_component'
                else:
                    action = 'directed_component_attach'
                w.writerow([kind, entity_id, old, int(component_sizes[labels[old]]),
                            round(float(old_dist[i]), 2), new,
                            int(component_sizes[labels[new]]), round(float(new_dist[i]), 2),
                            round(movement, 2), action])

    grid_snap = relocated_grid_dist.astype(float)
    facility_snap = facility_dist.astype(float)
    # Keep snapped locations in the graph before degree-two contraction.
    graphs, node_map = build.contract_drive_network(
        dxy, es, ed, edge_len, edge_cls, np.r_[grid_nodes, facility_nodes], speeds
    )
    grid_nodes = node_map[grid_nodes]
    facility_nodes = node_map[facility_nodes]
    grid_items = [(grid_ids[i], int(grid_nodes[i]), float(grid_snap[i]))
                  for i in range(len(grid_ids))]
    facility_items = [(facility_ids[i], int(facility_nodes[i]), float(facility_snap[i]))
                      for i in range(len(facility_ids))]
    hourly_rows, grid_coverage, facility_coverage = write_od_hourly(
        graphs, facility_items, grid_items, grid_nodes, grid_snap, facility_attrs
    )
    summary = {
        'generated_on': '2026-12-04', 'version': TAG,
        'python_version': platform.python_version(), 'gdal_version': gdal.VersionInfo('--version'),
        'hour_definition': 'h00=00:00-00:59 through h23=23:00-23:59; travel speeds vary by hour.',
        'grid_resolution_m': 250, 'grid_count': len(grid_ids), 'facility_count': len(facility_ids),
        'max_time_min': MAX_TIME_MIN, 'snap_connector_speed_kmh': 30,
        'road_source': 'OSM roadway layer extracted from South Korea PBF; access/private tags retained for filtering.',
        'network_rule': 'Facilities attach to nearest node of the largest strongly connected component. Grid origins retain their nearest directed road node when a directed path exists to that component; otherwise they attach to its nearest node. Connector distance is added at 30 km/h.',
        'scc_count': int(ncomp), 'largest_scc_nodes': int(len(main_nodes)),
        'grid_relocated_to_scc_count': int(bad_grid.sum()),
        'grid_snap_over_250m_count': int((grid_snap > 250).sum()),
        'grid_snap_over_354m_count': int((grid_snap > 354).sum()),
        'grid_snap_over_1000m_count': int((grid_snap > 1000).sum()),
        'max_grid_snap_m': round(float(grid_snap.max()), 2),
        'facility_snap_over_250m_count': int((facility_snap > 250).sum()),
        'max_facility_snap_m': round(float(facility_snap.max()), 2),
        'od_rows_by_hour_within_45min': {f'h{h:02d}': int(hourly_rows[h]) for h in range(24)},
        'outputs': [grid_coverage.name, facility_coverage.name, audit_path.name,
                    f'od_drive_grid_facility_hourly_{TAG}_h00-h23.parquet (24 files)'],
    }
    summary_path = OUTPUT_DIR / f'od_drive_hourly_summary_{TAG}.json'
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    main()
