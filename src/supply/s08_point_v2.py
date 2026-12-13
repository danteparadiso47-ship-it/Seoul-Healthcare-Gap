"""기관 점(현재 v3) — peds_tier 를 전문과목 기준(4b단계)으로 바꾸고 peds_tier_src·peds_sdr_cnt_spc 열 추가, er_tier 는 4b단계 값.
나머지 열은 v1 과 같은 방법(3~5단계)으로 채운다.
출력: data/processed/<config supply.point_file> (supply_facilities_point_20261126_v3.gpkg)"""
import pandas as pd

from common import INTERIM, PROCESSED, S, rel
from point_io import seoul_boundary, to_point_gdf, write_point
from s02_point_v0 import base_columns


def main():
    sc = pd.read_parquet(INTERIM / "s04b_facilities_tier.parquet")
    gu = pd.read_parquet(INTERIM / "s05_facilities_gu.parquet")
    p = base_columns(sc)                                    # peds_tier·in_sens 는 v2 판정 값
    p["policy_type"] = sc.policy_type.values
    p["er_tier"] = sc.er_tier.values
    p["in_base"] = sc.in_base.values
    p["peds_tier_src"] = sc.peds_tier_src.values
    p["peds_sdr_cnt_spc"] = sc.peds_sdr_cnt_spc.values
    p = p.merge(gu[["hpid", "gu_cd", "gu_nm"]], on="hpid", how="left", validate="one_to_one")
    g = to_point_gdf(p)
    seoul = seoul_boundary().union_all()
    out = PROCESSED / S["point_file"]
    write_point(g, out)
    print(f"[s08] 기관 점 {rel(out)}: {len(g)}곳, CRS {g.crs.to_string()}, 서울 경계 밖 {int((~g.within(seoul)).sum())}")
    print("  peds_tier:", g.peds_tier.value_counts(dropna=False).to_dict(),
          "| peds_tier_src:", g.peds_tier_src.value_counts(dropna=False).to_dict())
    print(f"  in_base=1 {int(g.in_base.sum())}, in_sens=1 {int(g.in_sens.sum())}, er_tier {g.er_tier.value_counts().to_dict()}")
    print("  열:", list(g.columns))


if __name__ == "__main__":
    main()
