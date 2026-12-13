"""2단계: 기관 점 v0. 계약 열 구조만 맞추고 못 채운 열은 빈 값.
범위는 (a)∪(b). policy_type·er_tier·gu_cd·gu_nm 은 빈 값, in_base 는 잠정(core 만, er_tier 반영 전).
v0 는 공유 전 v1 으로 대체되어 공개하지 않는다 → data/interim/A/ 에 만든다(processed 에 만들지 않음).
처음 만든 v0 는 data/interim/A/archive/ 에 보관.
출력: data/interim/A/supply_facilities_point_<REF>_v0.gpkg, data/interim/A/s02_point_issues.csv"""
import sys

import pandas as pd

from common import INTERIM, REF, rel
from point_io import seoul_boundary, to_point_gdf, write_point

FAC_TYPE = {"의원": "의원", "병원": "병원", "종합병원": "종합병원"}   # API dutyDivNam → 계약 값


def base_columns(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame({
        "hpid": df.hpid, "name": df.dutyName, "fac_type": df.dutyDivNam.map(FAC_TYPE),
        "peds_tier": df.peds_tier, "is_24h_er": (df.dutyEryn == "1").astype(int),
        "peds_sdr_cnt": df.peds_sdr_cnt, "dr_tot_cnt": df.dr_tot_cnt, "open_date": df.open_date,
        "lon": df.wgs84Lon, "lat": df.wgs84Lat,
        "in_sens": (df.peds_tier == "broad").astype(int),
    })
    return out


def main(out=None):
    """out: 저장 경로(기본 data/processed/...v0.gpkg). 검증용 사본을 만들 때만 다른 경로를 준다."""
    df = pd.read_parquet(INTERIM / "s01_facilities_all.parquet")
    sc = df[df.in_scope_ab].copy()
    p = base_columns(sc)
    p["in_base"] = (sc.peds_tier == "core").astype(int)             # 잠정: er_tier 는 4단계 후 반영
    if p.fac_type.isna().any():
        sys.exit(f"fac_type 대응 없는 분류: {sc.dutyDivNam[p.fac_type.isna()].unique()}")
    g = to_point_gdf(p)

    # 좌표 점검: 결측, 서울 경계 밖
    seoul = seoul_boundary().union_all()
    no_xy = g.lon.isna() | g.lat.isna()
    outside = ~no_xy & ~g.within(seoul)
    issues = g[no_xy | outside][["hpid", "name", "fac_type", "lon", "lat"]].assign(
        문제=["좌표없음" if a else "서울경계밖" for a in no_xy[no_xy | outside]])
    issues.to_csv(INTERIM / "s02_point_issues.csv", index=False, encoding="utf-8-sig")

    out = out or INTERIM / f"supply_facilities_point_{REF}_v0.gpkg"     # v0 는 공개하지 않음(공유 전 v1 으로 대체)
    write_point(g, out)
    print(f"[s02] v0 저장 {rel(out)}: {len(g)}곳, CRS {g.crs.to_string()}")
    print("  fac_type:", g.fac_type.value_counts().to_dict(), "| peds_tier:", g.peds_tier.value_counts(dropna=False).to_dict())
    print(f"  is_24h_er=1: {int(g.is_24h_er.sum())}, in_base(잠정)=1: {int(g.in_base.sum())}, in_sens=1: {int(g.in_sens.sum())}")
    print(f"  좌표 없음 {int(no_xy.sum())}곳, 서울 경계 밖 {int(outside.sum())}곳 → {rel(INTERIM / 's02_point_issues.csv')}")
    if len(issues):
        print(issues.to_string(index=False))
    print("  열:", list(g.columns))


if __name__ == "__main__":
    main()
