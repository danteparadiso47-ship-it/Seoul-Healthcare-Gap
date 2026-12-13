"""supply_facilities_point 쓰기 (v0·v1 공통). 계약 열 순서·타입을 한곳에서 정한다."""
import geopandas as gpd
import pandas as pd

from common import CFG, inp

CONTRACT_COLS = ["hpid", "name", "fac_type", "peds_tier", "policy_type", "is_24h_er", "er_tier",
                 "peds_sdr_cnt", "dr_tot_cnt", "open_date", "gu_cd", "lon", "lat"]
EXTRA_COLS = ["gu_nm", "in_base", "in_sens"]          # 추가 열(제안) — decisions.md
EXTRA_COLS_V2 = ["peds_tier_src", "peds_sdr_cnt_spc"]  # v2 추가 열(제안). 데이터에 있을 때만 쓴다(v0·v1 구조 유지)
STR_COLS = ["hpid", "name", "fac_type", "peds_tier", "policy_type", "er_tier", "open_date", "gu_cd", "gu_nm", "peds_tier_src"]
INT_COLS = ["is_24h_er", "peds_sdr_cnt", "dr_tot_cnt", "in_base", "in_sens", "peds_sdr_cnt_spc"]


def seoul_boundary() -> gpd.GeoDataFrame:
    g = gpd.read_file(inp("sgis_sigungu"))
    g = g[g.SIGUNGU_CD.astype(str).str.startswith("11")].to_crs(CFG["crs"])
    return g


def to_point_gdf(df: pd.DataFrame) -> gpd.GeoDataFrame:
    d = df.copy()
    cols = CONTRACT_COLS + EXTRA_COLS + [c for c in EXTRA_COLS_V2 if c in d]
    for c in CONTRACT_COLS + EXTRA_COLS:
        if c not in d:
            d[c] = None
    for c in STR_COLS:
        if c in d:
            d[c] = d[c].astype("string").replace("", pd.NA)      # 빈 문자열 → 결측
    for c in INT_COLS:
        if c in d:
            d[c] = pd.to_numeric(d[c], errors="coerce").astype("Int64")
    d["lon"] = pd.to_numeric(d.lon, errors="coerce")
    d["lat"] = pd.to_numeric(d.lat, errors="coerce")
    g = gpd.GeoDataFrame(d[cols],
                         geometry=gpd.points_from_xy(d.lon, d.lat), crs=CFG["crs_web"]).to_crs(CFG["crs"])
    return g


def points_gdf(df: pd.DataFrame, cols, str_cols=(), int_cols=()) -> gpd.GeoDataFrame:
    """범용 점 만들기(약국 등): cols 순서로, lon·lat(EPSG:4326) → EPSG:5179. 빈 문자열은 결측, 정수 열은 Int64."""
    d = df.copy()
    for c in str_cols:
        d[c] = d[c].astype("string").replace("", pd.NA)
    for c in int_cols:
        d[c] = pd.to_numeric(d[c], errors="coerce").astype("Int64")
    d["lon"] = pd.to_numeric(d.lon, errors="coerce")
    d["lat"] = pd.to_numeric(d.lat, errors="coerce")
    return gpd.GeoDataFrame(d[list(cols)], geometry=gpd.points_from_xy(d.lon, d.lat),
                            crs=CFG["crs_web"]).to_crs(CFG["crs"])


def _same_gdf(a: gpd.GeoDataFrame, b: gpd.GeoDataFrame, key="hpid") -> bool:
    if list(a.columns) != list(b.columns) or len(a) != len(b):
        return False
    a, b = a.sort_values(key).reset_index(drop=True), b.sort_values(key).reset_index(drop=True)
    return a.drop(columns="geometry").equals(b.drop(columns="geometry")) and bool(a.geometry.geom_equals(b.geometry).all())


def write_point(g: gpd.GeoDataFrame, path, layer="supply_facilities_point", key="hpid"):
    """공개 파일은 덮어쓰지 않는다(계획서 3-2절). 같은 이름이 있으면: 내용이 같으면 그대로 두고, 다르면 멈춘다."""
    tmp = path.with_suffix(".tmp.gpkg")
    if tmp.exists():
        tmp.unlink()
    g.to_file(tmp, layer=layer, driver="GPKG")
    if path.exists():
        same = _same_gdf(gpd.read_file(path), gpd.read_file(tmp), key=key)
        tmp.unlink()
        if not same:
            raise SystemExit(f"{path.name} 이 이미 있고 내용이 다릅니다. 덮어쓰지 않고 버전을 올리세요(계획서 3-2절).")
        print(f"  {path.name}: 기존 파일과 내용이 같아 그대로 둠")
        return
    tmp.rename(path)


def write_parquet(df: pd.DataFrame, path, key):
    """공개 parquet 도 같은 규칙: 없으면 저장, 있으면 내용 비교(같으면 유지, 다르면 멈춤)."""
    if path.exists():
        old = pd.read_parquet(path)
        same = list(old.columns) == list(df.columns) and old.sort_values(key).reset_index(drop=True).equals(
            df.sort_values(key).reset_index(drop=True))
        if not same:
            raise SystemExit(f"{path.name} 이 이미 있고 내용이 다릅니다. 덮어쓰지 않고 버전을 올리세요(계획서 3-2절).")
        print(f"  {path.name}: 기존 파일과 내용이 같아 그대로 둠")
        return
    df.to_parquet(path, index=False)
