"""6단계 끝: 기관 점 v1 — 3~5단계에서 채운 열(policy_type, er_tier, gu_cd, gu_nm, in_base 확정) 반영.
출력: data/processed/supply_facilities_point_<REF>_v1.gpkg"""
import pandas as pd

from common import INTERIM, PROCESSED, REF, rel
from point_io import seoul_boundary, to_point_gdf, write_point
from s02_point_v0 import FAC_TYPE, base_columns


def main():
    sc = pd.read_parquet(INTERIM / "s04_facilities_scope.parquet")
    gu = pd.read_parquet(INTERIM / "s05_facilities_gu.parquet")
    p = base_columns(sc)
    p["policy_type"] = sc.policy_type.values
    p["er_tier"] = sc.er_tier.values
    p["in_base"] = sc.in_base.values
    p = p.merge(gu[["hpid", "gu_cd", "gu_nm"]], on="hpid", how="left", validate="one_to_one")
    g = to_point_gdf(p)
    seoul = seoul_boundary().union_all()
    out = PROCESSED / f"supply_facilities_point_{REF}_v1.gpkg"
    write_point(g, out)
    print(f"[s07] v1 {rel(out)}: {len(g)}곳, CRS {g.crs.to_string()}, 서울 경계 밖 {int((~g.within(seoul)).sum())}")
    print("  fac_type:", g.fac_type.value_counts().to_dict(), "| peds_tier:", g.peds_tier.value_counts(dropna=False).to_dict())
    print("  policy_type:", g.policy_type.value_counts().to_dict(), "| er_tier:", g.er_tier.value_counts(dropna=False).to_dict())
    print(f"  is_24h_er=1 {int(g.is_24h_er.sum())}, in_base=1 {int(g.in_base.sum())}, in_sens=1 {int(g.in_sens.sum())}, "
          f"gu_cd 결측 {int(g.gu_cd.isna().sum())}, 구 {g.gu_cd.nunique()}개")
    print("  열 결측:", g.drop(columns="geometry").isna().sum()[lambda s: s > 0].to_dict())


if __name__ == "__main__":
    main()
