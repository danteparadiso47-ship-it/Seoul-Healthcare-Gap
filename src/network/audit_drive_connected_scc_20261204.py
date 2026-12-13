"""Validate the rebuilt OD partitions and write exact grid/facility coverage counts."""
import csv
import json
import os
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pyarrow.compute as pc
from osgeo import ogr

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
OUTPUT_DIR = PROJECT_ROOT / 'data' / 'processed' / 'network'
TAG = '20261204_v1'


def main():
    coverage_path = OUTPUT_DIR / f'od_drive_grid_coverage_{TAG}.csv'
    audit_path = OUTPUT_DIR / f'od_drive_network_snap_audit_{TAG}.csv'
    with audit_path.open(encoding='utf-8-sig', newline='') as f:
        snap_rows = list(csv.DictReader(f))
    if coverage_path.exists():
        with coverage_path.open(encoding='utf-8-sig', newline='') as f:
            grid_rows = list(csv.DictReader(f))
    else:
        grid_rows = [{'grid_id': r['entity_id'], 'snap_grid_m': r['routed_snap_m']}
                     for r in snap_rows if r['entity_type'] == 'grid']
    grid_ids = [r['grid_id'] for r in grid_rows]
    grid_index = {x: i for i, x in enumerate(grid_ids)}
    facility_path = OUTPUT_DIR / f'od_drive_facility_coverage_{TAG}.csv'
    facility_rows = []
    if facility_path.exists():
        with facility_path.open(encoding='utf-8-sig', newline='') as f:
            facility_rows = list(csv.DictReader(f))
    if not facility_rows:
        facility_gpkg = next((PROJECT_ROOT / 'data' / 'processed' / 'supply').glob('*supply_facilities_point*gpkg'))
        ds = ogr.Open(str(facility_gpkg), 0)
        layer = ds.GetLayerByName('supply_facilities_point')
        attrs = {str(feat.GetField('hpid')): str(feat.GetField('peds_tier') or '')
                 for feat in layer}
        ds = None
        facility_rows = [{'hpid': r['entity_id'], 'peds_tier': attrs.get(r['entity_id'], ''),
                          'facility_snap_m': r['routed_snap_m']}
                         for r in snap_rows if r['entity_type'] == 'facility']
    facility_ids = [r['hpid'] for r in facility_rows]
    facility_index = {x: i for i, x in enumerate(facility_ids)}
    grid_hour_counts = np.zeros((24, len(grid_ids)), dtype=np.uint16)
    facility_hour_counts = np.zeros((24, len(facility_ids)), dtype=np.uint16)
    hour_rows = []

    for hour in range(24):
        path = OUTPUT_DIR / f'od_drive_grid_facility_hourly_{TAG}_h{hour:02d}.parquet'
        pf = pq.ParquetFile(path)
        row_count = pf.metadata.num_rows
        seen_grids = set()
        seen_facilities = set()
        for batch in pf.iter_batches(columns=['grid_id', 'hpid'], batch_size=500_000):
            gencoded = pc.dictionary_encode(batch.column(0))
            gvals = gencoded.dictionary.to_pylist()
            glookup = np.asarray([grid_index[x] for x in gvals], dtype=np.int32)
            gidx = gencoded.indices.to_numpy(zero_copy_only=False)
            grid_hour_counts[hour] += np.bincount(
                glookup[gidx], minlength=len(grid_ids)
            ).astype(np.uint16)
            seen_grids.update(gvals)

            fencoded = pc.dictionary_encode(batch.column(1))
            fvals = fencoded.dictionary.to_pylist()
            flookup = np.asarray([facility_index[x] for x in fvals], dtype=np.int32)
            fidx = fencoded.indices.to_numpy(zero_copy_only=False)
            facility_hour_counts[hour] += np.bincount(
                flookup[fidx], minlength=len(facility_ids)
            ).astype(np.uint16)
            seen_facilities.update(fvals)
        hour_rows.append({
            'hour': hour, 'row_count': int(row_count),
            'grid_count_with_od': len(seen_grids),
            'facility_count_with_od': len(seen_facilities),
            'missing_grid_count': len(grid_ids) - len(seen_grids),
            'missing_facility_count': len(facility_ids) - len(seen_facilities),
            'min_facilities_per_grid': int(grid_hour_counts[hour].min()),
            'max_facilities_per_grid': int(grid_hour_counts[hour].max()),
            'min_grids_per_facility': int(facility_hour_counts[hour].min()),
            'max_grids_per_facility': int(facility_hour_counts[hour].max()),
        })
        print(f'QA hour={hour:02d} rows={row_count} grids={len(seen_grids)} '
              f'facilities={len(seen_facilities)}', flush=True)

    with coverage_path.open('w', encoding='utf-8-sig', newline='') as f:
        fields = ['grid_id', 'snap_grid_m', 'hours_with_any_facility_within_45min']
        fields += [f'n_facilities_h{h:02d}_within_45min' for h in range(24)]
        w = csv.writer(f); w.writerow(fields)
        for i, row in enumerate(grid_rows):
            w.writerow([row['grid_id'], row['snap_grid_m'],
                        int(np.sum(grid_hour_counts[:, i] > 0)),
                        *grid_hour_counts[:, i].tolist()])

    # Refresh the hourly facility counts from source OD and preserve the peds tier
    # attached during generation.
    with facility_path.open('w', encoding='utf-8-sig', newline='') as f:
        fields = ['hpid', 'peds_tier', 'facility_snap_m', 'hours_with_any_grid_within_45min']
        fields += [f'grids_h{h:02d}_within_45min' for h in range(24)]
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader()
        for i, row in enumerate(facility_rows):
            out = {k: row.get(k, '') for k in fields[:3]}
            out['hours_with_any_grid_within_45min'] = int(np.sum(facility_hour_counts[:, i] > 0))
            for h in range(24):
                out[f'grids_h{h:02d}_within_45min'] = int(facility_hour_counts[h, i])
            w.writerow(out)

    issue_ids = ['A1116912', 'A1122926', 'A1116364', 'A1102817']
    counts_by_facility = {}
    for hpid in issue_ids:
        i = facility_index[hpid]
        counts_by_facility[hpid] = {
            f'h{h:02d}': int(facility_hour_counts[h, i]) for h in range(24)
        }
    summary = {
        'version': TAG, 'grid_count': len(grid_ids), 'facility_count': len(facility_ids),
        'all_hours_all_grids_have_od': all(x['missing_grid_count'] == 0 for x in hour_rows),
        'all_hours_all_facilities_have_od': all(x['missing_facility_count'] == 0 for x in hour_rows),
        'hours': hour_rows,
        'dec3_facility_reachable_grid_counts': counts_by_facility,
    }
    path = OUTPUT_DIR / f'qa_report_link_{TAG}.json'
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    summary_path = OUTPUT_DIR / f'od_drive_hourly_summary_{TAG}.json'
    existing = json.loads(summary_path.read_text(encoding='utf-8')) if summary_path.exists() else {}
    existing.update({
        'generated_on': '2026-12-04', 'version': TAG, 'grid_resolution_m': 250,
        'grid_count': len(grid_ids), 'facility_count': len(facility_ids),
        'max_time_min': 45.0, 'snap_connector_speed_kmh': 30,
        'hour_definition': 'h00=00:00-00:59 through h23=23:00-23:59; travel speeds vary by hour.',
        'hourly_speed_profile': 'TOPIS hourly speeds pooled from September and October 2026.',
        'network_source': 'OSM South Korea PBF extract; private/no-access motor roads filtered using OSM tags.',
        'network_nodes': 1594387, 'network_directed_arcs': 3153846,
        'strongly_connected_component_count': 5923,
        'largest_strongly_connected_component_nodes': 1572895,
        'network_rule': 'Facility points attach to the largest strongly connected road component. Grid origins retain the nearest road node if it can reach that component; other origins attach to its nearest node. Connector distance is included at 30 km/h.',
        'grid_relocated_to_strong_component_count': 99,
        'grid_snap_over_250m_count': 248, 'grid_snap_over_354m_count': 139,
        'grid_snap_over_1000m_count': 5, 'max_grid_snap_m': 2010.3,
        'facility_snap_over_250m_count': 0, 'max_facility_snap_m': 114.9,
        'grid_snap_resolution_note': '250m identifies the grid resolution; connectors are not clipped to 250m. Use snap audit for long offsets.',
        'od_rows_by_hour_within_45min': {f'h{x["hour"]:02d}': x['row_count'] for x in hour_rows},
        'qa_report': path.name,
        'qa_all_hours_all_grids_have_od': summary['all_hours_all_grids_have_od'],
        'qa_all_hours_all_facilities_have_od': summary['all_hours_all_facilities_have_od'],
        'outputs': [coverage_path.name, facility_path.name, audit_path.name,
                    f'od_drive_grid_facility_hourly_{TAG}_h00-h23.parquet (24 files)'],
    })
    summary_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: summary[k] for k in (
        'grid_count', 'facility_count', 'all_hours_all_grids_have_od',
        'all_hours_all_facilities_have_od', 'dec3_facility_reachable_grid_counts'
    )}, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    main()
