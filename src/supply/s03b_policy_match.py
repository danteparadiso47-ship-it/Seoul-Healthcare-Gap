"""3단계-b: 정책 지정 기관 → hpid 매칭, 서울형 csv(20260617) 비교.
기준 목록 = s03a pdf(20261008) 41곳. pdf 에 주소가 없어 주소·좌표는 서울형 csv 에서 가져온다(비교·보조용).
매칭 방식은 심평원 매칭과 같다: 이름·도로명주소 정규화, 1:1.
출력(data/interim/A):
  s03b_seoul_csv_dedup.csv   서울형 csv 중복 제거본(기관 1행)
  s03b_list_diff.csv         pdf ↔ 서울형 csv 차이
  s03b_policy_match.csv      정책 기관별 매칭 결과(검토용: 후보 이름·주소·방법·거리)
  s03b_policy_by_hpid.csv    hpid 별 policy_type(우선순위 적용)과 원래 붙은 유형 전부
"""
import math

import pandas as pd

from common import INTERIM, addr_key, core_key, gu_of, inp, name_key, rel, sim

SCOPE_TYPE = {"경증소아환자일차진료": "안심의원", "경증소아환자외래진료": "달빛",
              "준응급소아환자진료": "안심병원", "중증?응급소아환자진료": "전문응급센터"}
PRIORITY = ["전문응급센터", "안심병원", "달빛", "안심의원"]      # 한 hpid 에 두 유형 이상이면 앞의 것


def haversine_m(lat1, lon1, lat2, lon2):
    if any(pd.isna(v) for v in (lat1, lon1, lat2, lon2)):
        return float("nan")
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def name_ok(a: str, b: str) -> bool:
    """고유 이름 부분 포함 또는 유사도≥0.8 (심평원 매칭 3단계와 같은 기준). 숫자 표기(24시/25시)는 무시."""
    ca, cb = core_key(name_key(a)), core_key(name_key(b))
    ca2, cb2 = ca.replace("24시", "").replace("25시", ""), cb.replace("24시", "").replace("25시", "")
    if min(len(ca2), len(cb2)) < 2:
        return ca2 == cb2 and bool(ca2)
    if len(ca2) >= 4 and sorted(ca2) == sorted(cb2):        # 어순만 다름: 삼육오서울 ↔ 서울삼육오
        return True
    return ca2 in cb2 or cb2 in ca2 or sim(ca2, cb2) >= 0.8


def load_seoul_csv() -> pd.DataFrame:
    d = pd.read_csv(inp("seoul_peds_system"), encoding="cp949", dtype=str, keep_default_na=False)
    d["scope"] = d.진료범위.str.replace(r"[\s\-]", "", regex=True)
    d["csv_type"] = d.scope.map(SCOPE_TYPE)
    d["nk"], d["ak"] = d.콘텐츠명.map(name_key), d.도로명주소.map(addr_key)
    d["gu"] = d.구명칭.str.strip().where(d.구명칭.str.strip() != "", d.도로명주소.map(gu_of))
    # 같은 기관이 여러 행(콘텐츠코드 중복·타임스탬프 코드)으로 들어 있음 → 이름+도로명주소 키로 1행
    d = d.sort_values("콘텐츠코드")
    u = d.drop_duplicates(["nk", "ak"]).copy()
    u["lon"], u["lat"] = pd.to_numeric(u.X좌표, errors="coerce"), pd.to_numeric(u.Y좌표, errors="coerce")
    return d, u


def match_pdf_to_csv(p: pd.DataFrame, u: pd.DataFrame) -> pd.DataFrame:
    """pdf 기관 ↔ 서울형 csv 기관: 유형이 같고 이름이 맞는 것. 이름이 같은 후보가 여럿이면 pdf 괄호 속 지역(구)으로."""
    used, rows = set(), []
    for r in p.itertuples(index=False):
        paren = r.name_raw[r.name_raw.find("(") + 1:r.name_raw.find(")")] if "(" in r.name_raw else ""
        base = r.name_raw.split("(")[0] if paren and not paren.upper().startswith("ON") else r.name_raw
        pool = u[(u.csv_type == r.policy_type) & ~u.index.isin(used)]
        region_tag = paren and not paren.upper().startswith("ON")      # '(광진)' 같은 지역 표기. '(ON)'은 이름 일부
        if region_tag:                                          # 지역 표기가 있으면 후보 수와 상관없이 그 구로 제한
            pool = pool[pool.gu.str.startswith(paren)]
        c = pool[pool.nk == name_key(base)]                     # 이름이 정확히 같은 후보 먼저
        if len(c) == 0:
            c = pool[pool.콘텐츠명.map(lambda x: name_ok(base, x))]
        if len(c) == 1:
            used.add(c.index[0])
            rows.append({"no": r.no, "csv_idx": c.index[0], "csv_name": c.콘텐츠명.iat[0], "csv_addr": c.도로명주소.iat[0],
                         "csv_gu": c.gu.iat[0], "csv_lon": c.lon.iat[0], "csv_lat": c.lat.iat[0],
                         "csv_match": "유형+이름" + ("+괄호지역" if region_tag else "")})
        else:
            rows.append({"no": r.no, "csv_match": f"실패(후보 {len(c)})"})
    return p.merge(pd.DataFrame(rows), on="no", how="left")


def match_to_hpid(pm: pd.DataFrame, fac: pd.DataFrame) -> pd.DataFrame:
    """정책 기관(이름 + 서울형 csv 주소·좌표) → API hpid. 1:1."""
    f = fac[["hpid", "dutyName", "dutyAddr", "dutyDivNam", "wgs84Lat", "wgs84Lon"]].copy()
    f["nk"], f["ak"], f["gu"] = f.dutyName.map(name_key), f.dutyAddr.map(addr_key), f.dutyAddr.map(gu_of)
    f["lat"], f["lon"] = pd.to_numeric(f.wgs84Lat, errors="coerce"), pd.to_numeric(f.wgs84Lon, errors="coerce")
    used, out = set(), {}

    def take(no, cands, method, r):
        cands = cands[~cands.hpid.isin(used)]
        if len(cands) == 0:
            return False
        d = cands.apply(lambda x: haversine_m(r.csv_lat, r.csv_lon, x.lat, x.lon), axis=1)
        i = d.fillna(1e12).idxmin()
        used.add(cands.at[i, "hpid"])
        out[no] = {"hpid": cands.at[i, "hpid"], "api_name": cands.at[i, "dutyName"], "api_addr": cands.at[i, "dutyAddr"],
                   "api_div": cands.at[i, "dutyDivNam"], "hpid_match": method, "dist_m": round(d[i]) if pd.notna(d[i]) else None,
                   "n_cand": len(cands)}
        return True

    names = {r.no: [r.name_raw.split("(")[0], r.csv_name] for r in pm.itertuples(index=False)}
    rows = list(pm.itertuples(index=False))
    for r in rows:                                   # 1. 이름(pdf 또는 csv 표기) 정확 일치 + 도로명주소 일치
        nks = {name_key(n) for n in names[r.no] if isinstance(n, str)}
        ak = addr_key(r.csv_addr) if isinstance(r.csv_addr, str) else ""
        if ak:
            take(r.no, f[f.nk.isin(nks) & (f.ak == ak)], "1_이름+주소", r)
    for r in rows:                                   # 2. 이름 정확 일치 + 같은 구 + 300m 이내
        if r.no in out:
            continue
        nks = {name_key(n) for n in names[r.no] if isinstance(n, str)}
        c = f[f.nk.isin(nks) & (f.gu == r.csv_gu)]
        c = c[c.apply(lambda x: haversine_m(r.csv_lat, r.csv_lon, x.lat, x.lon) <= 300, axis=1)] if len(c) else c
        take(r.no, c, "2_이름+구+300m", r)
    for r in rows:                                   # 3. 도로명주소 일치 + 고유 이름 부분 일치
        if r.no in out or not isinstance(r.csv_addr, str):
            continue
        c = f[(f.ak == addr_key(r.csv_addr)) & f.dutyName.map(lambda x: any(name_ok(n, x) for n in names[r.no] if isinstance(n, str)))]
        take(r.no, c, "3_주소+고유이름", r)
    for r in rows:                                   # 3b. 병원 이름 + 도로명주소 일치 + 그 주소의 API 병원급 기관이 1곳뿐
        if r.no in out or not isinstance(r.csv_addr, str) or not r.name_raw.endswith("병원"):
            continue                                 #     (정식 이름이 긴 대학병원: 이대서울병원 ↔ 이화여자대학교의과대학부속서울병원)
        c = f[(f.ak == addr_key(r.csv_addr)) & f.dutyDivNam.isin(["병원", "종합병원"])]
        if len(c) == 1:
            take(r.no, c, "3b_주소+병원급유일", r)
    for r in rows:                                   # 4. 같은 구 + 300m 이내 + 고유 이름 부분 일치 (병원 약칭: 한양대병원 등)
        if r.no in out or pd.isna(r.csv_lat):
            continue
        c = f[(f.gu == r.csv_gu) & f.dutyName.map(lambda x: any(name_ok(n, x) for n in names[r.no] if isinstance(n, str)))]
        c = c[c.apply(lambda x: haversine_m(r.csv_lat, r.csv_lon, x.lat, x.lon) <= 300, axis=1)] if len(c) else c
        take(r.no, c, "4_구+300m+고유이름", r)
    return pm.merge(pd.DataFrame.from_dict(out, orient="index").rename_axis("no").reset_index(), on="no", how="left")


def main():
    pdf = pd.read_csv(INTERIM / "s03a_policy_list_pdf.csv", dtype={"no": int})
    raw, u = load_seoul_csv()
    u.drop(columns=["nk", "ak"]).to_csv(INTERIM / "s03b_seoul_csv_dedup.csv", index=False, encoding="utf-8-sig")
    print(f"[s03b] 서울형 csv {len(raw)}행 → 중복 제거(이름+도로명주소) {len(u)}곳, 이름 기준 고유 {raw.콘텐츠명.nunique()}곳, "
          f"유형 {u.csv_type.value_counts().to_dict()} (대응 안 된 진료범위 {int(u.csv_type.isna().sum())})")

    # --- pdf ↔ 서울형 csv
    pm = match_pdf_to_csv(pdf, u)
    ok = pm.csv_idx.notna()
    csv_only = u[~u.index.isin(pm.csv_idx.dropna().astype(int))]
    diff = pd.concat([
        pm[~ok][["no", "policy_type", "name_raw"]].rename(columns={"name_raw": "기관명"}).assign(구분="pdf에만"),
        csv_only[["csv_type", "콘텐츠명", "도로명주소"]].rename(columns={"csv_type": "policy_type", "콘텐츠명": "기관명"}).assign(구분="서울형csv에만"),
    ])
    diff.to_csv(INTERIM / "s03b_list_diff.csv", index=False, encoding="utf-8-sig")
    print(f"  pdf ↔ 서울형 csv: 짝 {int(ok.sum())}/{len(pm)}, pdf에만 {int((~ok).sum())}, 서울형 csv에만 {len(csv_only)}")
    if len(csv_only):
        print("  서울형 csv에만 있는 기관(21번째 달빛 후보 포함 여부 확인, 목록에는 넣지 않음):")
        print(csv_only[["csv_type", "콘텐츠명"]].to_string(index=False))
    name_diff = pm[ok & (pm.name_raw.str.replace(r"\s", "", regex=True) != pm.csv_name.str.replace(r"\s", "", regex=True))]
    print(f"  이름 표기가 다른 짝 {len(name_diff)}곳:", "; ".join(f"{a} ↔ {b}" for a, b in zip(name_diff.name_raw, name_diff.csv_name)))

    # --- hpid 매칭
    fac = pd.read_parquet(INTERIM / "s01_facilities_all.parquet")
    hm = match_to_hpid(pm, fac)
    hm.to_csv(INTERIM / "s03b_policy_match.csv", index=False, encoding="utf-8-sig")
    got = hm.hpid.notna()
    print(f"  hpid 매칭 {int(got.sum())}/{len(hm)} ({round(100 * got.mean(), 1)}%), 방법 {hm.hpid_match.value_counts().to_dict()} → {rel(INTERIM / 's03b_policy_match.csv')}")
    print("  유형별 매칭:", hm.groupby("policy_type").hpid.apply(lambda s: f"{s.notna().sum()}/{len(s)}").to_dict())
    if (~got).any():
        print("  매칭 실패:")
        print(hm[~got][["no", "policy_type", "name_raw", "csv_addr"]].to_string(index=False))

    # --- hpid 별 유형(우선순위)
    g = hm[got].groupby("hpid").agg(policy_types_all=("policy_type", lambda s: "|".join(sorted(set(s), key=PRIORITY.index))),
                                     n_types=("policy_type", "nunique"), policy_nos=("no", lambda s: "|".join(map(str, s))))
    g["policy_type"] = g.policy_types_all.str.split("|").str[0]
    g = g.reset_index()
    g.to_csv(INTERIM / "s03b_policy_by_hpid.csv", index=False, encoding="utf-8-sig")
    multi = g[g.n_types > 1]
    print(f"  hpid {len(g)}곳, 두 유형 이상 {len(multi)}곳" + (":\n" + multi.to_string(index=False) if len(multi) else ""))
    print("  최종 policy_type:", g.policy_type.value_counts().to_dict())
    in_scope = fac.set_index("hpid").in_scope_ab
    extra = g[~g.hpid.map(in_scope).fillna(False).astype(bool)]
    print(f"  (a)∪(b) 밖이라 (c)로 새로 들어오는 기관 {len(extra)}곳" + (": " + ", ".join(extra.hpid.map(fac.set_index('hpid').dutyName)) if len(extra) else ""))


if __name__ == "__main__":
    main()
