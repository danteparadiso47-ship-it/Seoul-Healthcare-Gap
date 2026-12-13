"""6b단계(운영표 v3~): 정책 기관(달빛·안심의원) outpatient open = API ∪ 서울시 운영시간.
서울시 운영시간 = 참고.서울시 야간휴일 진료가능 병의원 현황(2026-11-16, hwpx) 요일별(월~일·공휴일) 진료시간.
대상: policy_type ∈ config supply.policy_hours_union_types 이고 hwpx 와 이름(정규화)+자치구로 1:1 매칭된 기관.
API 가 닫았거나 미상인 칸을 hwpx 가 열면 open=1, source='seoul_policy'. API 가 연 칸은 그대로(nmc_api).
시각 규칙은 운영표와 같다(s06_hours.interval·hours_from, 30분 규칙, 자정 넘김은 다음 요일, 공휴일 넘침 버림, 12시간 보정 안 함).
hwpx 비고의 '2·4주 일요일 휴무' 같은 주 단위 휴무는 반영하지 않는다(목록은 s06b_biweekly_closures.csv).
사유(decisions): API 에서 달빛 지정 기관이 일요일 휴무로 나오는 등 지정 내용과 어긋나는 경우가 있음.
출력: data/interim/A/s06b_policy_hours_match.csv, s06b_union_cells.csv, s06b_biweekly_closures.csv
"""
import re
import zipfile
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd

from common import INTERIM, S, core_key, gu_of, inp, name_key, rel
from s06_hours import NEXT, SLOTS, hours_from, interval

HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
DAYCOL = {"월요일": 1, "화요일": 2, "수요일": 3, "목요일": 4, "금요일": 5, "토요일": 6, "일요일": 7, "공휴일": 8}
TIME = re.compile(r"(\d{1,2}):(\d{2})\s*~\s*(\d{1,2}):(\d{2})")


def _txt(el):
    return "\n".join("".join(t.text or "" for t in p.iter(HP + "t")) for p in el.iter(HP + "p")).strip()


def read_hwpx(path):
    """hwpx 표 → DataFrame(연번·구분·자치구·기관명·대표전화·특이사항·월요일~공휴일·진료과목·비고, src_table·src_row)."""
    root = ET.fromstring(zipfile.ZipFile(path).read("Contents/section0.xml"))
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
    d["자치구"] = d["자치구"].str.strip()
    d["기관명"] = d["기관명"].str.replace("\n", " ").str.strip()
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


def matrix(day_ivs):
    """{k: [(s,c)] 또는 None} → ({k: array24 또는 None}, flags). 넘친 분은 다음 요일, 공휴일 넘침 버림."""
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


def nopar(s):
    """괄호 안 글자까지 지운 이름 키: '365온(ON)가정의원' → '365온가정의원'."""
    return name_key(re.sub(r"\([^)]*\)", "", str(s)))


def match(pol, hx):
    """pol(hpid, name, gu 목록) ↔ hx. 이름 키 차례로(정규화 → 괄호 제거 → 고유 이름), 같은 자치구 안 1곳일 때만."""
    hx = hx.assign(nk=hx["기관명"].map(name_key), pk=hx["기관명"].map(nopar), ck=hx["기관명"].map(lambda s: core_key(name_key(s))))
    out = []
    for r in pol.itertuples(index=False):
        cand = hx[hx["자치구"].isin(r.gus)]
        idx, how = np.nan, "없음"
        for lab, key, col in (("이름+구", name_key(r.name), "nk"), ("괄호제거이름+구", nopar(r.name), "pk"),
                              ("고유이름+구", core_key(name_key(r.name)), "ck")):
            c = cand[cand[col] == key] if key else cand.iloc[0:0]
            if len(c) == 1:
                idx, how = c.index[0], lab
                break
            if len(c) > 1:
                how = f"후보 {len(c)}곳(붙이지 않음)"
                break
        out.append({"hpid": r.hpid, "hx_idx": idx, "hx_match": how})
    return pd.DataFrame(out)


def apply(L, sc):
    """L: 운영표(긴 형식), sc: s04b 기관 표. → (L, 요약 dict)."""
    types = set(S["policy_hours_union_types"])
    hx = read_hwpx(inp("seoul_night_hours"))
    g = pd.read_parquet(INTERIM / "s05_facilities_gu.parquet", columns=["hpid", "gu_nm"])
    pol = sc[sc.policy_type.isin(types)][["hpid", "dutyName", "dutyAddr", "policy_type"]].merge(g, on="hpid", how="left")
    pol["gus"] = [sorted({x for x in (gu_of(a), gn) if isinstance(x, str) and x}) for a, gn in zip(pol.dutyAddr, pol.gu_nm)]
    pol = pol.rename(columns={"dutyName": "name"})
    mt = pol.merge(match(pol, hx), on="hpid")
    slot = {k: (dt, wd) for k, dt, wd in SLOTS}
    rows, flags = [], []
    for r in mt[mt.hx_idx.notna()].itertuples(index=False):
        h = hx.loc[int(r.hx_idx)]
        m, fl = matrix({DAYCOL[c]: parse_cell(h[c]) for c in DAYCOL})
        flags += [f"{r.hpid}: {x}" for x in fl]
        for k, arr in m.items():
            if arr is None:
                continue
            for hr in np.flatnonzero(arr):
                rows.append((r.hpid, "outpatient", *slot[k], int(hr)))
    so = pd.DataFrame(rows, columns=["hpid", "service", "day_type", "weekday", "hour"]).assign(seoul=1)
    key = ["hpid", "service", "day_type", "weekday", "hour"]
    so["hour"] = so.hour.astype("int8")
    for c in ("hpid", "service", "day_type", "weekday"):
        so[c] = so[c].astype("string")
    L = L.merge(so, on=key, how="left")
    add = (L.seoul == 1) & (L.open.fillna(0) != 1)
    L.loc[add, "open"] = 1
    L.loc[add, "source"] = "seoul_policy"
    added = L[add][key]
    L = L.drop(columns="seoul")

    # 기록
    mcols = ["hpid", "name", "policy_type", "gu_nm", "hx_match"]
    mrec = mt.assign(hwpx_연번=[hx.loc[int(i), "연번"] if pd.notna(i) else "" for i in mt.hx_idx],
                     hwpx_name=[hx.loc[int(i), "기관명"] if pd.notna(i) else "" for i in mt.hx_idx],
                     hwpx_비고=[hx.loc[int(i), "비고"] if pd.notna(i) else "" for i in mt.hx_idx])
    mrec[mcols + ["hwpx_연번", "hwpx_name", "hwpx_비고"]].to_csv(INTERIM / "s06b_policy_hours_match.csv", index=False, encoding="utf-8-sig")
    added.to_csv(INTERIM / "s06b_union_cells.csv", index=False, encoding="utf-8-sig")
    bw = mrec[mrec.hwpx_비고.fillna("").str.contains(r"일요일|휴무|휴진")][mcols + ["hwpx_연번", "hwpx_비고"]]
    bw.to_csv(INTERIM / "s06b_biweekly_closures.csv", index=False, encoding="utf-8-sig")
    info = {"targets": len(mt), "matched": int(mt.hx_idx.notna().sum()),
            "unmatched": mt[mt.hx_idx.isna()][["hpid", "name", "hx_match"]].values.tolist(),
            "added_cells": int(add.sum()), "added_by_hpid": added.hpid.value_counts().to_dict(),
            "biweekly": bw[["hpid", "name", "hwpx_비고"]].values.tolist(), "flags": flags}
    print(f"[s06b] 정책 기관 운영시간 합집합({'·'.join(sorted(types))}): 대상 {info['targets']}곳, hwpx 매칭 {info['matched']}곳 "
          f"→ seoul_policy 칸 {info['added_cells']} ({rel(INTERIM / 's06b_union_cells.csv')})")
    nm = dict(zip(mt.hpid, mt.name))
    print("  기관별 추가 칸:", {f"{h} {nm[h]}": n for h, n in info["added_by_hpid"].items()})
    print("  매칭 안 됨:", info["unmatched"])
    print(f"  주 단위 휴무 안내(반영 안 함) {len(bw)}곳:", info["biweekly"])
    if flags:
        print("  시각 해석 기록:", flags)
    return L, info
