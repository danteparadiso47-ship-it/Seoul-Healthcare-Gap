"""공통 점검 스크립트 (계획서 4절 '파일마다 올리기 전 확인할 것'). A·B·C 모두 사용.

사용법 (프로젝트 루트 8. Github 업로드 에서, `python -I` 없이):
    python src/supply/check_outputs.py data/processed/supply_facilities_point_20261123_v1.gpkg
    python src/supply/check_outputs.py data/processed/supply_hours_long_20261123_v1.parquet
    python src/supply/check_outputs.py data/processed/od_drive_20261201_v1.parquet \
        --key grid_id hpid --range time_min=0:45 --nonneg snap_grid_m snap_fac_m --rows 1234567
    python src/supply/check_outputs.py <파일> --values "scenario=wd_night,sun_day" --values-nullable "masked=0,1" \
        --pattern "gu_cd=^11\\d{3}$"

기대 행 수 설정 (점검 4번 '행 수가 README 에 적은 값과 같다')
    config.yaml 의 checks.expected_rows 에 '파일명: 행 수'를 적는다(경로 없이 파일명만, README 7절 표의 값).
        checks:
          expected_rows:
            demand_grid_20261201_v1.parquet: 123456
    --rows 를 주면 그 값이 우선. 둘 다 없으면 '행 수 대조 안 함'으로 FAIL(조용히 통과시키지 않음).

점검 항목과 옵션
  1. 키      --key 열…                 결측·중복(여러 열이면 조합 기준), ID 키(hpid·*_id·*_cd)가 문자열인지
  2. 공간    --crs (기본 EPSG:5179)     좌표계, 도형 결측, 서울 경계 안(--boundary, 기본 config.yaml 의 SGIS 시군구 11xxx)
  3. 값 범위 --range 열=최소:최대        결측도 FAIL
             --nonneg 열…              0 이상(빈 값 허용). 개수·거리 열
             --binary 열…              0/1, 빈 값 불허
             --binary-nullable 열…     0/1/빈 값
  4. 범주    --values "열=값1,값2,…"    허용 값 목록, 빈 값 불허
             --values-nullable "열=값1,…" 허용 값 목록 + 빈 값 허용
             --pattern "열=정규식"       문자열 형식(빈 값 불허), 예: "gu_cd=^11\\d{3}$"
  5. 행 수   --rows N 또는 config.yaml checks.expected_rows
  점검 대상 열이 파일에 없으면 FAIL.
파일 이름이 supply_facilities_point·supply_hours_long 으로 시작하면 아래 DEFAULTS 를 기본으로 쓴다.
옵션을 주면 그 옵션은 기본값 대신 준 값을 쓴다. 하나라도 실패하면 종료 코드 1.
"""
import argparse
import re
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]           # GitHub 업로드 루트

DEFAULTS = {
    "supply_facilities_point": dict(
        key=["hpid"],
        binary=["is_24h_er", "in_base", "in_sens"],
        nonneg=["peds_sdr_cnt", "dr_tot_cnt", "peds_sdr_cnt_spc"],
        values=["fac_type=의원,병원,종합병원", "policy_type=달빛,안심의원,안심병원,전문응급센터,없음"],
        values_nullable=["peds_tier=core,broad", "er_tier=basic,extended",
                         "peds_tier_src=spcsbjt,policy,dgsbjt_fallback,not_queried,unmatched"],   # v3 부터(빈 값 = 소아 진료기관 아님)
        pattern=[r"gu_cd=^11\d{3}$"]),
    "pharmacy_point": dict(
        key=["ph_id"], binary=["is_public_night", "hours_missing"],
        pattern=[r"gu_cd=^11\d{3}$", r"ph_id=^(C\d{7}|HIRA_\S+)$"]),   # ph_id: 국립중앙의료원 hpid 또는 HIRA_+요양기호
    "pharmacy_hours_long": dict(
        key=["ph_id", "day_type", "weekday", "hour"], range=["hour=0:23"], binary=["open"],
        values=["day_type=wd,sat,sun,hol", "weekday=mon,tue,wed,thu,fri,sat,sun,hol", "source=nmc_api,public_night"]),
    "supply_hours_long": dict(
        key=["hpid", "service", "day_type", "weekday", "hour"],
        range=["hour=0:23"],
        binary=["open"], binary_nullable=["open_hira"],
        values=["service=outpatient,er", "day_type=wd,sat,sun,hol",
                "weekday=mon,tue,wed,thu,fri,sat,sun,hol", "source=nmc_api,er_assumption,seoul_policy"]),   # seoul_policy: v3~
}


def load_cfg():
    try:
        import yaml
        return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    except Exception as e:                     # config 를 못 읽으면 기본 경계·기대 행 수 없음 → 해당 점검 FAIL
        print(f"  (config.yaml 읽기 실패: {type(e).__name__}: {e})")
        return {}


def blank(s: pd.Series) -> pd.Series:
    return s.isna() | (s.astype("string").str.strip() == "")


def parse_spec(spec: str):
    col, vals = spec.split("=", 1)
    return col.strip(), vals


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path")
    ap.add_argument("--key", nargs="*")
    ap.add_argument("--range", nargs="*", help="열=최소:최대")
    ap.add_argument("--nonneg", nargs="*", help="0 이상(빈 값 허용)")
    ap.add_argument("--binary", nargs="*")
    ap.add_argument("--binary-nullable", nargs="*")
    ap.add_argument("--values", nargs="*", help='"열=값1,값2,…" (빈 값 불허)')
    ap.add_argument("--values-nullable", nargs="*", help='"열=값1,값2,…" (빈 값 허용)')
    ap.add_argument("--pattern", nargs="*", help='"열=정규식" (빈 값 불허)')
    ap.add_argument("--rows", type=int)
    ap.add_argument("--boundary", help="서울 경계 파일(기본 config.yaml 의 SGIS 시군구, 코드 11 로 시작)")
    ap.add_argument("--crs", default="EPSG:5179")
    a = ap.parse_args()

    cfg = load_cfg()
    p = Path(a.path)
    p = p if p.is_absolute() else (Path.cwd() / p)
    d = next((v for k, v in DEFAULTS.items() if p.name.startswith(k)), {})
    pick = lambda name: getattr(a, name) if getattr(a, name) is not None else d.get(name, [])
    key, rng, nonneg = pick("key"), pick("range"), pick("nonneg")
    binary, binull = pick("binary"), pick("binary_nullable")
    values, values_null, pattern = pick("values"), pick("values_nullable"), pick("pattern")

    results = []

    def check(name, ok, detail=""):
        results.append((name, ok, detail))

    def has(col, what):
        if col not in df.columns:
            check(f"{what} {col}", False, "열 없음")
            return False
        return True

    spatial = p.suffix.lower() in (".gpkg", ".shp", ".geojson")
    if spatial:
        import geopandas as gpd
        df = gpd.read_file(p)
    elif p.suffix.lower() == ".parquet":
        df = pd.read_parquet(p)
    else:
        df = pd.read_csv(p, dtype=str, keep_default_na=False, encoding="utf-8-sig")

    # 행 수 대조
    expected = a.rows if a.rows is not None else (cfg.get("checks", {}).get("expected_rows", {}) or {}).get(p.name)
    if expected is None:
        check("행 수 대조", False, f"{len(df):,}행 — 행 수 대조 안 함(--rows 또는 config.yaml checks.expected_rows 에 '{p.name}' 없음)")
    else:
        src = "--rows" if a.rows is not None else "config.yaml"
        check("행 수 대조", len(df) == int(expected), f"{len(df):,}행 (기대 {int(expected):,}, {src})")

    # 1. 키
    if key:
        miss = [k for k in key if k not in df.columns]
        if miss:
            check("키 열 존재", False, f"없는 열 {miss}")
        else:
            nul = int(df[key].apply(blank).any(axis=1).sum())
            dup = int(df.duplicated(key).sum())
            check("키 결측", nul == 0, f"{nul}행")
            check("키 중복", dup == 0, f"{dup}행 (키 {'+'.join(key)})")
            id_like = [k for k in key if df[k].dtype.kind in "iuf" and (k.endswith(("_id", "_cd")) or k in ("hpid", "ph_id"))]
            check("ID 키 열 문자열", not id_like, f"숫자형 ID 열 {id_like}" if id_like else "")

    # 2. 공간
    if spatial:
        check("좌표계", df.crs is not None and df.crs.to_string() == a.crs, f"{df.crs.to_string() if df.crs else '없음'}")
        bpath = Path(a.boundary) if a.boundary else (
            ROOT / cfg["supply"]["input"]["sgis_sigungu"] if cfg.get("supply") else None)
        if bpath and Path(bpath).exists():
            import geopandas as gpd
            b = gpd.read_file(bpath)
            code = next((c for c in b.columns if c.upper() in ("SIGUNGU_CD", "SIG_CD", "GU_CD")), None)
            if code:
                b = b[b[code].astype(str).str.startswith("11")]
            seoul = b.to_crs(df.crs).union_all()
            n_empty = int(df.geometry.isna().sum() + df.geometry.is_empty.sum())
            outside = int((~df.geometry.within(seoul)).sum()) - n_empty
            check("도형 결측", n_empty == 0, f"{n_empty}개")
            check("서울 경계 안", outside == 0, f"경계 밖 {outside}개 (경계: {Path(bpath).name})")
        else:
            check("서울 경계 안", False, "경계 파일을 찾지 못함(--boundary 지정)")

    # 3. 값 범위
    for spec in rng:
        col, mm = parse_spec(spec)
        if has(col, "범위"):
            lo, hi = (float(x) for x in mm.split(":"))
            v = pd.to_numeric(df[col], errors="coerce")
            bad = int(((v < lo) | (v > hi) | v.isna()).sum())
            check(f"범위 {col}∈[{lo:g},{hi:g}]", bad == 0, f"벗어남·결측 {bad}행, 실제 {v.min()}~{v.max()}")
    for col in nonneg:
        if has(col, "0 이상"):
            v = pd.to_numeric(df[col], errors="coerce")
            not_num = int((v.isna() & ~blank(df[col])).sum())
            neg = int((v < 0).sum())
            check(f"0 이상 {col}", neg == 0 and not_num == 0,
                  f"음수 {neg}행, 숫자 아님 {not_num}행, 빈 값 {int(blank(df[col]).sum())}행(허용), 범위 {v.min()}~{v.max()}")
    for col in binary:
        if has(col, "0/1"):
            v = pd.to_numeric(df[col], errors="coerce")
            bad = int((~v.isin([0, 1])).sum())
            check(f"0/1 {col}", bad == 0, f"0/1 아님·결측 {bad}행, 값 {sorted(v.dropna().unique().tolist())}")
    for col in binull:
        if has(col, "0/1/빈값"):
            v = pd.to_numeric(df[col], errors="coerce")
            bad = int((v.notna() & ~v.isin([0, 1])).sum() + (v.isna() & ~blank(df[col])).sum())
            check(f"0/1/빈값 {col}", bad == 0, f"0/1 아닌 값 {bad}행, 빈 값 {int(v.isna().sum()):,}행(허용)")

    # 4. 범주 값
    for spec, nullable in [(s, False) for s in values] + [(s, True) for s in values_null]:
        col, vals = parse_spec(spec)
        if has(col, "범주"):
            allowed = {x.strip() for x in vals.split(",") if x.strip()}
            s = df[col]
            bl = blank(s)
            other = s[~bl].astype(str)
            bad_vals = sorted(set(other[~other.isin(allowed)]))
            n_bad = int((~other.isin(allowed)).sum()) + (0 if nullable else int(bl.sum()))
            seen = s[~bl].astype(str).value_counts().to_dict()
            check(f"범주 {col}∈{{{','.join(sorted(allowed))}{',빈 값' if nullable else ''}}}", n_bad == 0,
                  f"허용 밖 {n_bad}행{(' ' + str(bad_vals[:10])) if bad_vals else ''}, 빈 값 {int(bl.sum())}행"
                  f"{'(허용)' if nullable else ''}, 분포 {seen}")
    for spec in pattern:
        col, rx = parse_spec(spec)
        if has(col, "형식"):
            s = df[col]
            bl = blank(s)
            ok = s[~bl].astype(str).str.fullmatch(rx)
            n_bad = int((~ok).sum() + bl.sum())
            ex = sorted(set(s[~bl][~ok.values].astype(str)))[:10]
            check(f"형식 {col}~/{rx}/", n_bad == 0, f"형식 밖·빈 값 {n_bad}행{(' ' + str(ex)) if ex else ''}, "
                                                   f"고유 값 {s[~bl].nunique()}개, 타입 {df[col].dtype}")

    print(f"== {p.name}")
    for name, ok, detail in results:
        print(f"  [{'OK' if ok else 'FAIL'}] {name}: {detail}")
    n_fail = sum(not ok for _, ok, _ in results)
    print(f"  → {'통과' if n_fail == 0 else f'실패 {n_fail}건'}")
    sys.exit(1 if n_fail else 0)


if __name__ == "__main__":
    main()
