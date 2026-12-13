"""1단계: 대상 기관 범위.
입력: nmc_tier CSV(API 의원·병원급 + peds_tier 등), nmc_raw_dir XML(dutyEryn 등 CSV에 없는 열)
출력: data/interim/A/s01_facilities_all.parquet (API 전체, 범위 플래그 포함)
범위: (a) peds_tier ∈ {core, broad}  (b) 병원급이면서 dutyEryn=1  (c) 정책 지정 기관(3단계에서 추가)
"""
import xml.etree.ElementTree as ET

import pandas as pd

from common import INTERIM, inp, rel


def raw_items() -> pd.DataFrame:
    """QT·QD 조건 없는 전체 목록(QZ=A·B·C)만 읽는다. hpid 당 1행."""
    rows = []
    for f in sorted(inp("nmc_raw_dir").glob("getHsptlMdcncListInfoInqire__*.xml")):
        if "_QT-" in f.name or "_QD-" in f.name:
            continue
        root = ET.fromstring(f.read_text(encoding="utf-8"))
        if (root.findtext(".//resultCode") or "").strip() != "00":
            continue
        for it in root.iter("item"):
            rows.append({c.tag: (c.text or "").strip() for c in it})
    df = pd.DataFrame(rows)
    return df.drop_duplicates("hpid")[["hpid", "dutyEryn", "dutyTel1", "dutyEmcls", "dutyEmclsName"]]


def main():
    t = pd.read_csv(inp("nmc_tier"), dtype=str, keep_default_na=False)
    r = raw_items()
    df = t.merge(r, on="hpid", how="left", validate="one_to_one")
    miss = int(df.dutyEryn.isna().sum())
    df["dutyEryn"] = df.dutyEryn.fillna("")
    df["in_a"] = df.peds_tier.isin(["core", "broad"])
    df["in_b"] = (df.group == "병원급") & (df.dutyEryn == "1")
    df["in_scope_ab"] = df.in_a | df.in_b
    out = INTERIM / "s01_facilities_all.parquet"
    df.to_parquet(out, index=False)

    print(f"[s01] API 기관 {len(df)}곳 (raw XML 에서 dutyEryn 못 찾은 곳 {miss}) → {rel(out)}")
    print("  dutyEryn 분포(병원급):", df[df.group == "병원급"].dutyEryn.value_counts().to_dict(),
          "(의원):", df[df.group == "의원"].dutyEryn.value_counts().to_dict())
    print("  (a) core/broad:", df.groupby(["group", "peds_tier"]).size().loc[lambda s: s.index.get_level_values(1) != ""].to_dict())
    print(f"  (b) 병원급 응급실 운영: {int(df.in_b.sum())}곳, 그중 (a)에 없는 곳 {int((df.in_b & ~df.in_a).sum())}")
    print(f"  (a)∪(b): {int(df.in_scope_ab.sum())}곳 {df[df.in_scope_ab].group.value_counts().to_dict()}")


if __name__ == "__main__":
    main()
