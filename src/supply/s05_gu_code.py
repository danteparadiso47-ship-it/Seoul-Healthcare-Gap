"""5단계: 자치구 코드.
gu_cd/gu_nm = 기관 좌표(EPSG:5179)를 SGIS 시군구 경계(2025 2Q, 통계청 5자리)에 공간 결합(within; 경계선 위 점은 nearest 보정)
gu_cd_mois = 주민등록 연령별인구현황 CSV 의 자치구 행(10자리 코드 뒤 5자리 00000)에서 이름으로 대응
출력: data/interim/A/s05_facilities_gu.parquet, data/interim/A/gu_code_xwalk_draft.csv (B 에게 넘길 제안, 계약 산출물 아님),
      data/interim/A/s05_gu_mismatch.csv (주소의 구 ≠ 공간 결합 구)"""
import re

import geopandas as gpd
import pandas as pd

from common import CFG, INTERIM, S, gu_of, inp, rel
from point_io import seoul_boundary


def mois_gu() -> pd.DataFrame:
    d = pd.read_csv(inp("mois_pop"), encoding=S["input"]["mois_encoding"], dtype=str, usecols=[0])
    s = d.iloc[:, 0].str.strip()
    m = s.str.extract(r"^서울특별시\s+(\S+구)\s*\((\d{10})\)$")
    m.columns = ["gu_nm", "code10"]
    m = m.dropna()
    m = m[m.code10.str[5:] == "00000"]
    m["gu_cd_mois"] = m.code10.str[:5]
    return m[["gu_nm", "gu_cd_mois"]].drop_duplicates()


def main():
    sc = pd.read_parquet(INTERIM / "s04_facilities_scope.parquet")
    pts = gpd.GeoDataFrame(sc[["hpid", "dutyName", "dutyAddr"]],
                           geometry=gpd.points_from_xy(pd.to_numeric(sc.wgs84Lon), pd.to_numeric(sc.wgs84Lat)),
                           crs=CFG["crs_web"]).to_crs(CFG["crs"])
    gu = seoul_boundary()[["SIGUNGU_CD", "SIGUNGU_NM", "geometry"]].rename(columns={"SIGUNGU_CD": "gu_cd", "SIGUNGU_NM": "gu_nm"})
    j = gpd.sjoin(pts, gu, how="left", predicate="within").drop(columns="index_right")
    miss = j.gu_cd.isna()
    if miss.any():                                   # 경계선 위·미세 틈: 가장 가까운 구
        nn = gpd.sjoin_nearest(pts[miss.values], gu, how="left", distance_col="nn_dist_m").drop(columns="index_right")
        j.loc[miss, ["gu_cd", "gu_nm"]] = nn[["gu_cd", "gu_nm"]].values
    j = j[~j.index.duplicated()]
    j["gu_addr"] = j.dutyAddr.map(gu_of)
    mm = j[j.gu_addr != j.gu_nm]
    mm[["hpid", "dutyName", "dutyAddr", "gu_addr", "gu_cd", "gu_nm"]].to_csv(INTERIM / "s05_gu_mismatch.csv", index=False, encoding="utf-8-sig")
    out = INTERIM / "s05_facilities_gu.parquet"
    j[["hpid", "gu_cd", "gu_nm", "gu_addr"]].to_parquet(out, index=False)

    xw = gu[["gu_cd", "gu_nm"]].drop_duplicates().merge(mois_gu(), on="gu_nm", how="outer").sort_values("gu_cd")
    xw.to_csv(INTERIM / "gu_code_xwalk_draft.csv", index=False, encoding="utf-8-sig")
    ok = xw.gu_cd.notna() & xw.gu_cd_mois.notna()

    print(f"[s05] 공간 결합 {len(j)}곳: within {int((~miss).sum())}, nearest 보정 {int(miss.sum())} → {rel(out)}")
    print(f"  자치구 대응표 {len(xw)}행, SGIS·주민등록 모두 대응 {int(ok.sum())}/25 → {rel(INTERIM / 'gu_code_xwalk_draft.csv')}")
    if (~ok).any():
        print(xw[~ok].to_string(index=False))
    print("  예:", "; ".join(f"{a} {b}↔{c}" for a, b, c in xw.head(3)[["gu_nm", "gu_cd", "gu_cd_mois"]].values))
    print(f"  주소의 구 ≠ 공간 결합 구: {len(mm)}곳 (주소에서 구를 못 읽은 곳 {int((j.gu_addr == '').sum())}) → {rel(INTERIM / 's05_gu_mismatch.csv')}")
    if len(mm):
        print(mm[["dutyName", "gu_addr", "gu_nm", "dutyAddr"]].to_string(index=False))
    print("  구별 기관 수 최소·최대:", j.gu_nm.value_counts().agg(["min", "max"]).to_dict(), "| 구 수", j.gu_nm.nunique())


if __name__ == "__main__":
    main()
