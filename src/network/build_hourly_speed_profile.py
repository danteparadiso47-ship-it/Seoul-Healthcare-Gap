#!/usr/bin/env python
"""Aggregate September and October TOPIS speeds into 24 hourly road-class means."""
import json
from pathlib import Path

from openpyxl import load_workbook

SCRIPT_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = SCRIPT_DIR.parents[1]
PROJECT_ROOT = SCRIPT_DIR.parents[1]
INPUT_DIR = PROJECT_ROOT / 'data' / 'raw' / 'topis' / '2026-09_10'
ROAD_CLASSES = ('도시고속도로', '주간선도로', '보조간선도로', '기타도로')


def load_month(path, totals):
    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet = workbook[workbook.sheetnames[0]]
    header = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True))
    columns = {str(value): index for index, value in enumerate(header) if value is not None}
    class_col = columns['기능유형구분']
    hour_cols = [columns[f'~{h + 1:02d}시'] for h in range(24)]
    rows = 0
    for row in sheet.iter_rows(min_row=2, values_only=True):
        road_class = row[class_col]
        if road_class not in ROAD_CLASSES:
            continue
        rows += 1
        for hour, col in enumerate(hour_cols):
            value = row[col]
            if value is None:
                continue
            speed = float(value)
            if speed <= 0:
                continue
            totals[road_class][hour][0] += speed
            totals[road_class][hour][1] += 1
    workbook.close()
    return rows


def main():
    totals = {name: [[0.0, 0] for _ in range(24)] for name in ROAD_CLASSES}
    sources = []
    class_rows = {}
    for month in (9, 10):
        path = INPUT_DIR / f'2026년 {month}월 서울시 차량통행속도.xlsx'
        if not path.exists():
            raise FileNotFoundError(path)
        class_rows[f'2026-{month:02d}'] = load_month(path, totals)
        sources.append(path.relative_to(PROJECT_ROOT).as_posix())

    hourly = {}
    for road_class in ROAD_CLASSES:
        hourly[road_class] = {
            f'h{hour:02d}': {
                'mean_kmh': totals[road_class][hour][0] / totals[road_class][hour][1],
                'observations': totals[road_class][hour][1],
            }
            for hour in range(24)
        }

    output = PROJECT_ROOT / 'data' / 'interim' / 'network' / 'topis_speed_profile_hourly.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        'source_files': sources,
        'months': ['2026-09', '2026-10'],
        'hour_definition': 'TOPIS ~01시 maps to 00:00-00:59; ~24시 maps to 23:00-23:59.',
        'aggregation': 'Mean of positive hourly speeds across all source rows and both months, grouped by TOPIS road functional class.',
        'rows_read_by_month': class_rows,
        'speed_by_class': hourly,
        'validation': 'Computed directly from the two source workbooks; no prior profile snapshot is read.',
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({
        'output': str(output), 'months': sources,
        'road_classes': len(hourly), 'hour_profiles': 24,
        'source_workbooks_read': len(sources),
    }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
