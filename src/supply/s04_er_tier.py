"""4단계: 응급실 계층 + 최종 대상 범위 (a)∪(b)∪(c).
is_24h_er = dutyEryn=1 이면 1, 아니면 0
er_tier: basic = policy_type ∈ {안심병원, 전문응급센터} / extended = is_24h_er=1 & peds_sdr_cnt≥1 & basic 아님 / 그 외 빈 값
in_base = core 또는 er_tier 있음 → 1 / in_sens = broad → 1
출력: data/interim/A/s04_facilities_scope.parquet"""
import pandas as pd

from common import INTERIM, S, rel


def main():
    f = pd.read_parquet(INTERIM / "s01_facilities_all.parquet")
    pol = pd.read_csv(INTERIM / "s03b_policy_by_hpid.csv", dtype=str)
    f = f.merge(pol[["hpid", "policy_type", "policy_types_all"]], on="hpid", how="left")
    f["in_c"] = f.policy_type.notna()
    f["policy_type"] = f.policy_type.fillna("없음")
    # 2026-10-08 목록 밖 정책 기관 추가(config supply.policy_add, 2026-11-16 hwpx 달빛 표시 기관)
    for ad in S.get("policy_add", []) or []:
        m = f.hpid == ad["hpid"]
        if m.sum() != 1 or f.loc[m, "policy_type"].iat[0] != "없음":
            raise SystemExit(f"policy_add 적용 불가: {ad}")
        f.loc[m, ["policy_type", "policy_types_all", "in_c"]] = [ad["policy_type"], ad["policy_type"], True]
        print(f"  policy_add: {ad['hpid']} {ad['name']} → {ad['policy_type']} ({ad['src']})")
    sc = f[f.in_scope_ab | f.in_c].copy()

    sc["is_24h_er"] = (sc.dutyEryn == "1").astype(int)
    psd = pd.to_numeric(sc.peds_sdr_cnt, errors="coerce")
    basic = sc.policy_type.isin(["안심병원", "전문응급센터"])
    ext = (sc.is_24h_er == 1) & (psd >= 1) & ~basic
    sc["er_tier"] = None
    sc.loc[basic, "er_tier"] = "basic"
    sc.loc[ext, "er_tier"] = "extended"
    sc["in_base"] = ((sc.peds_tier == "core") | sc.er_tier.notna()).astype(int)
    sc["in_sens"] = (sc.peds_tier == "broad").astype(int)
    out = INTERIM / "s04_facilities_scope.parquet"
    sc.to_parquet(out, index=False)

    print(f"[s04] 대상 기관 {len(sc)}곳 = (a)∪(b) {int(sc.in_scope_ab.sum())} + (c)만 {int((sc.in_c & ~sc.in_scope_ab).sum())} → {rel(out)}")
    print("  policy_type:", sc.policy_type.value_counts().to_dict())
    print("  er_tier:", sc.er_tier.value_counts(dropna=False).to_dict(),
          "| basic 중 is_24h_er=1:", int((basic & (sc.is_24h_er == 1)).sum()), "/", int(basic.sum()))
    print("  er_tier × fac_type(dutyDivNam):", sc[sc.er_tier.notna()].groupby(["er_tier", "dutyDivNam"]).size().to_dict())
    print("  is_24h_er=1 인데 er_tier 없음(소아 전문의 0 또는 미상):", int(((sc.is_24h_er == 1) & sc.er_tier.isna()).sum()),
          "(peds_sdr_cnt 결측:", int(((sc.is_24h_er == 1) & sc.er_tier.isna() & psd.isna()).sum()), ")")
    print(f"  in_base=1 {int(sc.in_base.sum())} (core {int((sc.peds_tier == 'core').sum())}, core 아닌 er_tier "
          f"{int(((sc.peds_tier != 'core') & sc.er_tier.notna()).sum())}), in_sens=1 {int(sc.in_sens.sum())}, "
          f"둘 다 0 {int(((sc.in_base == 0) & (sc.in_sens == 0)).sum())}")
    if (basic & (sc.is_24h_er == 0)).any():
        print("  주의: basic 인데 API 응급실 미운영:", sc[basic & (sc.is_24h_er == 0)].dutyName.tolist())


if __name__ == "__main__":
    main()
