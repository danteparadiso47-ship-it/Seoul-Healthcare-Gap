"""4b단계: peds_tier 를 심평원 '전문과목별 전문의 수'(15001699 getSpcSbjtSdrInfo2.8) 기준으로 다시 판정(v2).
API 는 호출하지 않는다. data/raw/hira_api_spcsbjt/ 캐시(verify_spcsbjt.py 로 받은 정상 응답)만 읽는다.

판정(위에서부터 처음 맞는 것, v4 = 2026-12-03 규칙 ② 수정):
  ①  전문과목 소아청소년과(dgsbjtCd==11) dtlSdrCnt ≥ 1 → core,  src=spcsbjt
  ②  policy_type ∈ {달빛, 안심의원, 안심병원, 전문응급센터} → core, src=policy
      (진료과목·전문과목 결과와 무관. 사유: 정책 지정 = 소아 야간·휴일 진료기관 지정. v3 까지는 '진료과목 기준 core 였던 정책 기관'만)
  0  심평원 미매칭이라 원래 broad            → broad, src=unmatched
  ③  전문과목 응답에 다른 과목 행은 있으나 11 행 없음    → broad, src=spcsbjt
  ④  전문과목 응답 0행                               → 기존(진료과목 기준) 유지, src=dgsbjt_fallback
  ⑤  전문과목을 조회하지 않음(캐시 없음, broad)        → 기존 유지, src=not_queried
  peds_tier 가 원래 빈 값(응급실만으로 들어온 기관)은 빈 값 유지, src 빈 값.
er_tier(v3): basic = policy_type ∈ {안심병원, 전문응급센터} (4단계와 같음)
             extended = is_24h_er=1 이고 peds_tier=='core'(새 판정) 이며 basic 아님 — 진료과목 전문의 수는 쓰지 않음
in_base = peds_tier=='core' 또는 er_tier 있음, in_sens = peds_tier=='broad' (새 값으로 다시 계산).
출력: data/interim/A/s04b_facilities_tier.parquet, data/interim/A/s04b_tier_changes.csv
"""
import hashlib
import xml.etree.ElementTree as ET

import pandas as pd

from common import INTERIM, ROOT, S, rel

A = S["hira_api"]
RAW = ROOT / A["raw_dir"]
POLICY_CORE = {"달빛", "안심의원", "안심병원", "전문응급센터"}


def read_cache(ykiho):
    """→ None(캐시 없음) 또는 (items, total)."""
    if not isinstance(ykiho, str) or not ykiho:
        return None
    p = RAW / f"{A['op_spcsbjt']}__{hashlib.md5(ykiho.encode()).hexdigest()[:12]}.xml"
    if not p.exists():
        return None
    root = ET.fromstring(p.read_text(encoding="utf-8"))
    if (root.findtext(".//resultCode") or "").strip() != "00":
        return None
    items = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    total = int((root.findtext(".//totalCount") or "0").strip() or 0)
    return items, total


def is_peds(code) -> bool:
    try:
        return int(str(code).strip()) == 11
    except ValueError:
        return False


def main():
    sc = pd.read_parquet(INTERIM / "s04_facilities_scope.parquet")
    new_tier, src, spc, why = [], [], [], []
    for r in sc.itertuples(index=False):
        old = r.peds_tier
        c = read_cache(r.hira_ykiho)
        n = None
        if c is not None:
            items, total = c
            if total > len(items):                      # 한 페이지에 다 오지 않음 → 판정 근거로 쓰지 않음
                c = None
            else:
                peds = [i for i in items if is_peds(i.get("dgsbjtCd", ""))]
                n = sum(int(i.get("dtlSdrCnt") or 0) for i in peds) if items else None   # 0행이면 값 없음
        if old in ("core", "broad") and n is not None and n >= 1:
            t, s, w = "core", "spcsbjt", "①"
        elif r.policy_type in POLICY_CORE:             # ② v4: 정책 지정 = 소아 야간·휴일 진료기관 지정 → 진료과목·전문과목 결과와 무관하게 core
            t, s, w = "core", "policy", "②"
        elif old not in ("core", "broad"):
            t, s, w = old, "", "소아 진료기관 아님(응급실만)"
        elif old == "broad" and r.hira_match == "":
            t, s, w = "broad", "unmatched", "심평원 미매칭"
        elif c is not None and len(c[0]) > 0:
            t, s, w = "broad", "spcsbjt", "③"
        elif c is not None:
            t, s, w = old, "dgsbjt_fallback", "④ 전문과목 0행"
        else:
            t, s, w = old, "not_queried", "⑤ 전문과목 미조회(캐시 없음)"
        new_tier.append(t)
        src.append(s)
        spc.append(n)
        why.append(w)
    out = sc.copy()
    out["peds_tier_v1"] = sc.peds_tier
    out["peds_tier"] = new_tier
    out["peds_tier_src"] = src
    out["peds_sdr_cnt_spc"] = pd.array(spc, dtype="Int64")
    out["tier_rule"] = why
    out["er_tier_v2"] = sc.er_tier                              # 4단계 값(extended = 진료과목 전문의 수 기준)
    basic = out.policy_type.isin(["안심병원", "전문응급센터"])
    ext = (out.is_24h_er == 1) & (out.peds_tier == "core") & ~basic
    out["er_tier"] = None
    out.loc[basic, "er_tier"] = "basic"
    out.loc[ext, "er_tier"] = "extended"
    out["in_base"] = ((out.peds_tier == "core") | out.er_tier.notna()).astype(int)
    out["in_sens"] = (out.peds_tier == "broad").astype(int)
    out.to_parquet(INTERIM / "s04b_facilities_tier.parquet", index=False)

    ch = out[out.peds_tier.fillna("") != out.peds_tier_v1.fillna("")]
    ch[["hpid", "dutyName", "dutyDivNam", "policy_type", "peds_tier_v1", "peds_tier", "peds_tier_src", "peds_sdr_cnt",
        "peds_sdr_cnt_spc", "er_tier", "in_base", "in_sens"]].to_csv(INTERIM / "s04b_tier_changes.csv", index=False, encoding="utf-8-sig")
    print(f"[s04b] 전문과목 기준 peds_tier 판정 → {rel(INTERIM / 's04b_facilities_tier.parquet')} (API 호출 없음, 캐시만)")
    print("  peds_tier v1 → v2:", pd.crosstab(out.peds_tier_v1.fillna("(빈)"), out.peds_tier.fillna("(빈)")).to_dict())
    print("  peds_tier_src:", out.peds_tier_src.replace("", "(빈)").value_counts().to_dict())
    print("  적용 규칙:", out.tier_rule.value_counts().to_dict())
    nq = out[out.peds_tier_src == "not_queried"]
    print(f"  ⑤ not_queried {len(nq)}곳: peds_tier {nq.peds_tier.value_counts().to_dict()} (캐시 없는 기관 로그)")
    print(f"  바뀐 기관 {len(ch)}곳 → {rel(INTERIM / 's04b_tier_changes.csv')}")
    print("  er_tier 4단계(v2) → v3:", pd.crosstab(out.er_tier_v2.fillna("(빈)"), out.er_tier.fillna("(빈)")).to_dict())
    erch = out[out.er_tier.fillna("") != out.er_tier_v2.fillna("")]
    erch[["hpid", "dutyName", "dutyDivNam", "is_24h_er", "peds_tier", "peds_sdr_cnt", "peds_sdr_cnt_spc", "er_tier_v2", "er_tier"]] \
        .to_csv(INTERIM / "s04b_er_tier_changes.csv", index=False, encoding="utf-8-sig")
    print(f"  er_tier 바뀐 기관 {len(erch)}곳:", "; ".join(f"{a}({b}→{c})" for a, b, c in
                                                     zip(erch.dutyName, erch.er_tier_v2.fillna("빈"), erch.er_tier.fillna("빈"))))
    print(f"  in_base {int(out.in_base.sum())}, in_sens {int(out.in_sens.sum())}")


if __name__ == "__main__":
    main()
