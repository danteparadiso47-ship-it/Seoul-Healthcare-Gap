"""정책 기관 41곳 운영시간: 서울시 자료 ↔ API(운영표 v2, outpatient) 비교. 읽기 전용 점검(2026-12-03).
공개 파일·원본은 고치지 않는다. 출력은 data/interim/A/check/ 에만.

서울시 자료
  pdf  서울시 야간휴일 소아진료 의료기관 현황(20261008).pdf — 1쪽 표(유형 × 권역 × 기관명). 운영시간 열이 없다(확인만).
  hwpx 참고.서울시 야간휴일 진료가능 병의원 현황(20261116).hwpx — 156곳(안심의원 10·달빛 21 포함) 요일별(월~일·공휴일) 진료시간
  csv  서울특별시 서울형 소아의료체계 구축 현황(20260617).csv — 41곳 '운영시간'(지정 운영시간 문구, 예: '평일 19~21시')
시각 규칙은 운영표와 같다(s06_hours.interval·hours_from, 30분 규칙, 자정 넘김은 다음 요일, 공휴일 넘침은 버림, 12시간 보정 안 함).
실행: python src/supply/check_policy_hours.py
"""
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pdfplumber

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import INTERIM, ROOT, core_key, name_key, inp  # noqa: E402
from s06_hours import NEXT, SLOTS, hours_from, interval  # noqa: E402

SRC = ROOT / "data" / "raw"
PDF = inp("seoul_night_pdf")
HWPX = inp("seoul_night_hours")
CSV = inp("seoul_peds_system")
POINT = ROOT / "data/processed/supply/supply_facilities_point_20261203_v5.gpkg"
HOURS = ROOT / "data/processed/supply/supply_hours_long_20261203_v3.parquet"
OUT = INTERIM / "check"
OUT.mkdir(parents=True, exist_ok=True)
HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
DAYCOL = {"월요일": 1, "화요일": 2, "수요일": 3, "목요일": 4, "금요일": 5, "토요일": 6, "일요일": 7, "공휴일": 8}
SLOT = {k: (dt, wd) for k, dt, wd in SLOTS}
TIME = re.compile(r"(\d{1,2}):(\d{2})\s*~\s*(\d{1,2}):(\d{2})")
EXCLUDE_TYPES = {"안심병원", "전문응급센터"}


# ------------------------------------------------------------------ [1] 추출
def pdf_check():
    with pdfplumber.open(PDF) as pdf:
        txt = "\n".join((p.extract_text() or "") for p in pdf.pages)
        n = len(pdf.pages)
    times = re.findall(r"\d{1,2}:\d{2}|\d{1,2}\s*시", txt)
    lst = pd.read_csv(INTERIM / "s03a_policy_list_pdf.csv")
    return {"pages": n, "time_tokens": len(times), "by_type": lst.policy_type.value_counts().to_dict()}


def _txt(el):
    return "\n".join("".join(t.text or "" for t in p.iter(HP + "t")) for p in el.iter(HP + "p")).strip()


def read_hwpx():
    root = ET.fromstring(zipfile.ZipFile(HWPX).read("Contents/section0.xml"))
    rows = []
    for ti, tbl in enumerate(root.iter(HP + "tbl")):
        head = None
        for ri, tr in enumerate(tbl.findall(HP + "tr")):
            cells = {int(tc.find(HP + "cellAddr").get("colAddr")): _txt(tc) for tc in tr.findall(HP + "tc")}
            vals = [cells[c] for c in sorted(cells)]
            if "기관명" in vals:
                head = {c: v.replace("\n", "") for c, v in cells.items()}
                continue
            if head is None or not any(vals):
                continue
            r = {"src_table": ti, "src_row": ri}
            for c, v in cells.items():
                r[head.get(c, f"col{c}")] = v
            rows.append(r)
    d = pd.DataFrame(rows)
    sub = d["진료과목"].fillna("").str.split("\n", n=1)       # 진료과목 칸 둘째 줄부터는 휴진 안내 등 비고
    d["진료과목"], d["비고"] = sub.str[0], sub.str[1].fillna("").str.replace("\n", " ")
    return d


def parse_cell(v):
    """hwpx 칸 → [(시작 4자리, 종료 4자리)] / [] 휴진 / None 미상."""
    v = (v or "").strip()
    iv = [(f"{int(a):02d}{b}", f"{int(c):02d}{d}") for a, b, c, d in TIME.findall(v)]
    if iv:
        return iv
    if v in ("", "-", "휴진", "휴무", "x", "X"):
        return []
    return None


CSV_DAY = {"월": [1], "화": [2], "수": [3], "목": [4], "금": [5], "토": [6], "일": [7], "공": [8], "P": [1, 2, 3, 4, 5]}
CSV_TOK = re.compile(r"([월화수목금토일공P]+)\s*(\d{1,2})(?::(\d{2}))?\s*~\s*(\d{1,2})(?::(\d{2}))?\s*시?")


def parse_csv_text(s):
    """'평일 18:00~23:00, 토일공 9:00~18:00' → {k: [(s,c)]}. '24시간' → 'H24'. 해석 못 하면 None."""
    s = str(s).strip()
    if s == "24시간":
        return "H24"
    t = s.replace("?", "").replace("·", "").replace("공휴일", "공").replace("평일", "P")
    out, used = {}, 0
    for m in CSV_TOK.finditer(t):
        days, a, am, b, bm = m.groups()
        used += len(m.group(0))
        iv = (f"{int(a):02d}{am or '00'}", f"{int(b):02d}{bm or '00'}")
        for ch in days:
            for k in CSV_DAY[ch]:
                out.setdefault(k, []).append(iv)
    rest = re.sub(r"[\s,]", "", CSV_TOK.sub("", t))
    return out if out and not rest else None


def matrix(day_ivs):
    """{k: [(s,c)] 또는 None} → {k: array24 또는 None}. 운영표와 같은 규칙(넘친 분은 다음 요일, 공휴일 넘침 버림)."""
    res = {k: np.zeros(24, int) for k in range(1, 9)}
    unk, flags, spill = set(), [], {}
    for k, ivs in day_ivs.items():
        if ivs is None:
            unk.add(k)
            continue
        for s, c in ivs:
            a, b, fl = interval(s, c, allow_12h=False)
            if fl:
                flags.append(f"{k}:{s}~{c}:{fl}")
            if a is None:
                unk.add(k)
                continue
            res[k] = np.maximum(res[k], hours_from(a, min(b, 1440)))
            if b > 1440 and NEXT.get(k):
                spill[NEXT[k]] = max(spill.get(NEXT[k], 0), b - 1440)
    for k2, m in spill.items():
        if k2 not in unk:
            res[k2] = np.maximum(res[k2], hours_from(0, m))
    return {k: (None if k in unk else v) for k, v in res.items()}, flags


def fmt_open(arr):
    """array24 → '9-23' 식 구간 문자열."""
    if arr is None:
        return "미상"
    hs = [h for h in range(24) if arr[h]]
    if not hs:
        return "닫음"
    seg, st = [], hs[0]
    for p, q in zip(hs, hs[1:] + [None]):
        if q != p + 1:
            seg.append(f"{st}~{p + 1}시" if st != p else f"{st}시")
            if q is not None:
                st = q
    return ", ".join(seg)


def nopar(s):
    """괄호 안 글자까지 지운 이름 키: '365온(ON)가정의원' → '365온가정의원'."""
    return name_key(re.sub(r"\([^)]*\)", "", str(s)))


def flat(t):
    t = t.copy()
    t.columns = [" ".join(map(str, c)) if isinstance(c, tuple) else str(c) for c in t.columns]
    return t


# ------------------------------------------------------------------ 메인
def main():
    rep = {}
    # [1]
    rep["pdf"] = pdf_check()
    hx = read_hwpx()
    hx["자치구"] = hx["자치구"].str.strip()
    hx["기관명"] = hx["기관명"].str.replace("\n", " ").str.strip()
    hx.to_csv(OUT / "seoul_policy_hours_20261116_hwpx_all.csv", index=False, encoding="utf-8-sig")

    fac = gpd.read_file(POINT, ignore_geometry=True)
    pol = fac[fac.policy_type != "없음"][["hpid", "name", "policy_type", "gu_nm", "peds_tier", "peds_tier_src", "er_tier"]].copy()
    pm = pd.read_csv(INTERIM / "s03b_policy_match.csv", dtype=str)[["hpid", "name", "csv_name", "csv_addr", "region", "no"]]
    pol = pol.merge(pm.rename(columns={"name": "pdf_name"}), on="hpid", how="left")

    # [2] hwpx 매칭: 이름(정규화) + 자치구. 1) API 이름 2) pdf 이름 3) 고유 이름(core_key)
    hx["nk"], hx["ck"] = hx["기관명"].map(name_key), hx["기관명"].map(lambda s: core_key(name_key(s)))
    hx["pk"] = hx["기관명"].map(nopar)
    mt = []
    for r in pol.itertuples(index=False):
        cand = hx[hx["자치구"] == r.gu_nm]
        how = ""
        for lab, key, col in (("API이름+구", name_key(r.name), "nk"), ("pdf이름+구", name_key(r.pdf_name), "nk"),
                              ("괄호제거이름+구", nopar(r.name), "pk"),
                              ("고유이름+구", core_key(name_key(r.name)), "ck"), ("pdf고유이름+구", core_key(name_key(r.pdf_name)), "ck")):
            c = cand[cand[col] == key] if key else cand.iloc[0:0]
            if len(c) == 1:
                how = lab
                break
            if len(c) > 1:
                how = f"후보 {len(c)}곳(붙이지 않음)"
                c = cand.iloc[0:0]
                break
        mt.append({"hpid": r.hpid, "hx_idx": c.index[0] if len(c) == 1 else np.nan, "hx_match": how or "없음"})
    pol = pol.merge(pd.DataFrame(mt), on="hpid")
    used = set(pol.hx_idx.dropna().astype(int))
    hx_pol_unmatched = hx[(hx["특이사항"].fillna("").str.contains("달빛|안심")) & ~hx.index.isin(used)]

    # csv(서울형 20260617) 운영시간: s03b 매칭(csv_name+csv_addr)으로 hpid 에 붙임
    cv = pd.read_csv(CSV, encoding="cp949", dtype=str) if CSV.read_bytes()[:3] != b"\xef\xbb\xbf" else pd.read_csv(CSV, dtype=str)
    cv = cv.drop_duplicates(["콘텐츠명", "도로명주소"])
    pol = pol.merge(cv[["콘텐츠명", "도로명주소", "운영시간"]].rename(columns={"콘텐츠명": "csv_name", "도로명주소": "csv_addr", "운영시간": "csv_hours_raw"}),
                    on=["csv_name", "csv_addr"], how="left")

    # 추출 결과 파일: 41곳 × 서울시 자료
    ext = []
    for r in pol.itertuples(index=False):
        h = hx.loc[int(r.hx_idx)] if pd.notna(r.hx_idx) else None
        row = {"hpid": r.hpid, "policy_type": r.policy_type, "gu": r.gu_nm, "name_api": r.name, "name_pdf": r.pdf_name,
               "pdf_page": 1, "pdf_region": r.region, "pdf_no": r.no,
               "hwpx_match": r.hx_match, "hwpx_연번": h["연번"] if h is not None else "", "hwpx_name": h["기관명"] if h is not None else "",
               "hwpx_특이사항": h["특이사항"] if h is not None else ""}
        for col in DAYCOL:
            row[f"hwpx_{col}"] = h[col] if h is not None else ""
        row["hwpx_비고"] = h.get("비고", "") if h is not None else ""
        row["csv20260617_운영시간"] = r.csv_hours_raw
        ext.append(row)
    ext = pd.DataFrame(ext)
    ext.to_csv(OUT / "seoul_policy_hours_20261116.csv", index=False, encoding="utf-8-sig")

    # [3] 시각별 비교
    H = pd.read_parquet(HOURS)
    H = H[(H.service == "outpatient") & H.hpid.isin(pol.hpid)]
    api = {(r.hpid, r.day_type, r.weekday, r.hour): r.open for r in H.itertuples(index=False)}
    cells, excl, parse_log, seoul_open = [], [], [], {"hwpx": {}, "csv": {}}
    for r in pol.itertuples(index=False):
        srcs = {}
        if pd.notna(r.hx_idx):
            h = hx.loc[int(r.hx_idx)]
            srcs["hwpx"] = ({DAYCOL[c]: parse_cell(h[c]) for c in DAYCOL}, " | ".join(f"{c[:1]} {h[c]}" for c in DAYCOL))
        p = parse_csv_text(r.csv_hours_raw) if isinstance(r.csv_hours_raw, str) else None
        if p == "H24" or (r.policy_type in EXCLUDE_TYPES and r.hx_idx != r.hx_idx):
            excl.append({"hpid": r.hpid, "name": r.name, "policy_type": r.policy_type, "csv": r.csv_hours_raw,
                         "hwpx": "없음" if pd.isna(r.hx_idx) else "있음"})
        elif p is None and isinstance(r.csv_hours_raw, str):
            parse_log.append(f"csv 해석 못 함: {r.hpid} {r.csv_hours_raw}")
        elif p is not None:
            srcs["csv"] = ({k: p.get(k, []) for k in range(1, 9)}, r.csv_hours_raw)
        for s, (ivs, raw) in srcs.items():
            m, fl = matrix(ivs)
            if fl:
                parse_log.append(f"{s} {r.hpid} {r.name}: {'; '.join(fl)}")
            for k, arr in m.items():
                dt, wd = SLOT[k]
                for hr in range(24):
                    so = None if arr is None else int(arr[hr])
                    ao = api.get((r.hpid, dt, wd, hr))
                    seoul_open[s][(r.hpid, dt, wd, hr)] = so
                    st = ("서울시 미상" if so is None else "일치" if so == ao else "서울시만 열림" if so == 1 else "API만 열림")
                    cells.append((r.hpid, r.name, r.policy_type, r.gu_nm, s, dt, wd, hr, so, ao, st))
    cmp = pd.DataFrame(cells, columns=["hpid", "name", "policy_type", "gu", "source", "day_type", "weekday", "hour",
                                       "seoul_open", "api_open", "status"])
    cmp.to_csv(OUT / "policy_hours_vs_api.csv", index=False, encoding="utf-8-sig")
    excl = pd.DataFrame(excl)

    # ---- 요약
    def ct(df, by):
        t = df.pivot_table(index=by, columns="status", values="hour", aggfunc="size", fill_value=0)
        for c in ("일치", "서울시만 열림", "API만 열림"):
            if c not in t:
                t[c] = 0
        t["칸"] = t.sum(axis=1)
        return t[["칸", "일치", "서울시만 열림", "API만 열림"]]
    L = []
    w = L.append
    w("# 정책 기관 운영시간: 서울시 자료 ↔ API(운영표 v2) 비교 (2026-12-03, 읽기 전용 점검)\n")
    w("코드: src/supply/check_policy_hours.py. 칸 단위 결과: policy_hours_vs_api.csv, 추출: seoul_policy_hours_20261116.csv"
      "(hwpx 156행 전체는 seoul_policy_hours_20261116_hwpx_all.csv). 운영표 규칙(30분, 자정 넘김 → 다음 요일, 공휴일 넘침 버림, 12시간 보정 안 함).\n")
    w("## 1. 추출\n")
    pr = rep["pdf"]
    w(f"- **지정 목록 pdf(20261008)에는 운영시간이 없다.** {pr['pages']}쪽 표(유형 × 권역 × 기관명)뿐이고 시각 표기 {pr['time_tokens']}건. "
      f"hwp 도 같은 표(운영시간 없음). 유형별 기관 수(s03a 추출) {pr['by_type']}.")
    w(f"- 그래서 운영시간은 두 서울시 자료로 비교했다: **hwpx** = 참고.서울시 야간휴일 진료가능 병의원 현황(20261116), 표 {hx.src_table.nunique()}개·{len(hx)}행, "
      f"요일별(월~일·공휴일) 진료시간. hwpx 에는 쪽 정보가 없어 연번으로 원문과 대조한다. **csv** = 서울형 소아의료체계 구축 현황(20260617) '운영시간'(정책 지정 운영시간 문구).")
    w(f"- hwpx 특이사항 분포: {hx['특이사항'].fillna('').replace('', '(빈 값)').value_counts().to_dict()}\n")
    w("## 2. 매칭 (41곳 ↔ hwpx, 이름 정규화 + 자치구)\n")
    w(pol.groupby(["policy_type", "hx_match"]).size().unstack(fill_value=0).to_markdown() + "\n")
    um = pol[pol.hx_idx.isna()][["hpid", "name", "pdf_name", "policy_type", "gu_nm", "hx_match"]]
    w(f"- 41곳 중 hwpx 에 없는 기관 {len(um)}곳:\n")
    w(um.to_markdown(index=False) + "\n")
    w(f"- hwpx 에서 특이사항이 달빛·안심인데 41곳과 짝이 없는 행 {len(hx_pol_unmatched)}곳:\n")
    if len(hx_pol_unmatched):
        xx = hx_pol_unmatched[["연번", "자치구", "기관명", "특이사항", "월요일", "토요일", "일요일", "공휴일"]].copy()
        fk = fac.assign(nk=fac.name.map(name_key))[["nk", "gu_nm", "hpid", "peds_tier", "policy_type"]]
        xx = xx.assign(nk=xx["기관명"].map(name_key)).merge(fk, left_on=["nk", "자치구"], right_on=["nk", "gu_nm"], how="left").drop(columns=["nk", "gu_nm"])
        w(xx.to_markdown(index=False) + "\n")
        w("  (기관 점 v4 의 hpid·peds_tier·policy_type 을 붙임. 정책 목록 기준일 20261008 이후 지정 변경 가능성 — 판단 필요)\n")
    w(f"- csv 운영시간 있음 {pol.csv_hours_raw.notna().sum()}곳.\n")
    w("## 3. 비교 제외\n")
    w("서울시 자료에 외래 시간이 없고 '24시간'(응급)으로만 적힌 곳 또는 hwpx 에 없는 안심병원·전문응급센터:\n")
    w(excl.to_markdown(index=False) + "\n" if len(excl) else "(없음)\n")
    if parse_log:
        w("해석 기록:\n\n" + "\n".join(f"- {x}" for x in parse_log) + "\n")
    w("## 4. 불일치 요약\n")
    w("칸 = 기관 × day_type × weekday × hour(24). '서울시만 열림' = 서울시 자료는 열고 API(운영표 v2 open)는 닫음.\n")
    for s, lab in (("hwpx", "hwpx(20261116, 요일별 진료시간)"), ("csv", "csv(20260617, 지정 운영시간 — 지정 시간만 적혀 있어 'API만 열림'은 낮 진료 등 정상 차이가 많다)")):
        x = cmp[cmp.source == s]
        if not len(x):
            continue
        w(f"### {lab}\n")
        w("구분별:\n\n" + ct(x, "policy_type").to_markdown() + "\n")
        bad = ct(x, ["policy_type", "hpid", "name", "gu"])
        bad = bad[(bad["서울시만 열림"] + bad["API만 열림"]) > 0].sort_values("서울시만 열림", ascending=False)
        w(f"기관별(불일치 있는 {len(bad)}곳):\n\n" + bad.reset_index().to_markdown(index=False) + "\n")
        x2 = x.assign(band=pd.cut(x.hour, [-1, 5, 8, 18, 23], labels=["0~5시", "6~8시", "9~18시", "19~23시"]))
        x2 = x2[x2.status != "일치"].assign(bs=lambda d: d.band.astype(str) + " " + d.status)
        order = [f"{b} {s}" for b in ["0~5시", "6~8시", "9~18시", "19~23시"] for s in ("서울시만 열림", "API만 열림")]
        t = x2.pivot_table(index="day_type", columns="bs", values="hour", aggfunc="size", fill_value=0).reindex(columns=order, fill_value=0)
        w("요일 유형 × 시간대별 불일치 칸:\n\n" + flat(t).to_markdown() + "\n")
        x3 = x[x.status != "일치"].assign(ds=lambda d: d.day_type + " " + d.status)
        hh = x3.pivot_table(index="hour", columns="ds", values="hpid", aggfunc="size", fill_value=0)
        w("시각별 불일치 칸(0~5시, 19~23시; 없는 시각은 0):\n\n" + hh.reindex(list(range(0, 6)) + list(range(19, 24)), fill_value=0).to_markdown() + "\n")
        bb = x[(x.status != "일치")].groupby(["name", "day_type", "weekday", "status"]).hour.apply(lambda s: ",".join(map(str, s))).reset_index()
        w("불일치 칸 상세(기관 × 요일 × 상태 → 시각):\n\n" + bb.to_markdown(index=False) + "\n")

    # 24시열린의원 4곳
    w("## 5. 24시열린의원 4곳 (서울시 hwpx vs API 운영표)\n")
    rr = []
    for r in pol[pol.name.str.contains("24시열린의원")].itertuples(index=False):
        for k in range(1, 9):
            dt, wd = SLOT[k]
            s_arr = np.array([seoul_open["hwpx"].get((r.hpid, dt, wd, h)) for h in range(24)], dtype=object)
            a_arr = np.array([api.get((r.hpid, dt, wd, h), 0) for h in range(24)])
            ss = None if any(v is None for v in s_arr) else s_arr.astype(int)
            c_arr = np.array([seoul_open["csv"].get((r.hpid, dt, wd, h)) for h in range(24)], dtype=object)
            cc = None if any(v is None for v in c_arr) else c_arr.astype(int)
            rr.append({"기관": f"{r.name}({r.gu_nm})", "hpid": r.hpid, "요일": wd,
                       "서울시 hwpx": fmt_open(ss) if pd.notna(r.hx_idx) else "hwpx 없음",
                       "서울시 csv(지정)": fmt_open(cc) if (r.hpid, dt, wd, 0) in seoul_open["csv"] else "-",
                       "API": fmt_open(a_arr), "0~5시 서울시만": int(sum(ss[:6] > a_arr[:6])) if ss is not None else "",
                       "불일치 칸": int((ss != a_arr).sum()) if ss is not None else ""})
    w(pd.DataFrame(rr).to_markdown(index=False) + "\n")

    # [4] 영향 미리보기
    imp = impact(pol, seoul_open)
    w("## 6. 영향 미리보기 (계산만, 파일 저장 없음)\n")
    w("정책 기관(41곳, v4 에서 모두 core)의 운영표 open 에 서울시 시간을 합집합으로 더했다고 가정. 지표 엔진 = run_access_v1(v1 입력·기준 그대로). "
      "평일은 월~금 각각 계산 후 평균. 공휴일 시간은 지표 단면에 없어 반영 안 됨.\n")
    w(imp[0].to_markdown(index=False) + "\n")
    w(imp[1].to_markdown(index=False) + "\n")
    (OUT / "policy_hours_summary.md").write_text("\n".join(L), encoding="utf-8")
    print("\n".join(L))


def impact(pol, seoul_open):
    sys.path.insert(0, str(ROOT / "code" / "04_analysis"))
    import run_access_v1 as v1
    ctx, _ = v1.load()
    base = ctx["open_core"]
    core = set(ctx["core"])
    variants = {"현행(API)": {}}
    for lab, keys in (("+hwpx", ["hwpx"]), ("+csv", ["csv"]), ("+hwpx+csv", ["hwpx", "csv"])):
        add = {}
        for s in keys:
            for (hp, dt, wd, hr), v in seoul_open[s].items():
                if v == 1 and hp in core:
                    add.setdefault((dt, wd, hr), set()).add(hp)
        variants[lab] = add
    opens = {lab: {k: base.get(k, set()) | add.get(k, set()) for k in set(base) | set(add)} for lab, add in variants.items()}
    # 문 연 core 수
    rows = []
    for lab, oc in opens.items():
        r = {"가정": lab}
        for dt, wds in (("wd", v1.WD), ("sun", ["sun"])):
            for hr in list(range(6)) + [22, 23]:
                r[f"{dt}{hr:02d}"] = np.mean([len(oc.get((dt, w, hr), set())) for w in wds])
        rows.append(r)
    t1 = pd.DataFrame(rows).round(1)
    # 15분 공백
    rows = []
    od_cache = {}
    for lab, oc in opens.items():
        ctx["open_core"] = oc
        r = {"가정": lab}
        for dt, hr in (("wd", 21), ("wd", 23), ("sun", 21)):
            if hr not in od_cache:
                od_cache[hr] = v1.load_od(ctx, hr)
            od, miss = od_cache[hr]
            wds = v1.WD if dt == "wd" else ["sun"]
            r[f"gap15_{dt}{hr}"] = np.mean([v1.gaps(v1.section(dt, w, hr, ctx, od, miss, links=False)[0])["gap_15"] for w in wds])
        rows.append(r)
    ctx["open_core"] = base
    t2 = pd.DataFrame(rows)
    b = t2.iloc[0]
    for c in t2.columns[1:]:
        t2[c.replace("gap15", "차이")] = t2[c] - b[c]
    return t1, t2.round(0)


if __name__ == "__main__":
    main()
