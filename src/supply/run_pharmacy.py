"""A 공급 — 계약 ③ 약국: pharmacy_point(.gpkg), pharmacy_hours_long(.parquet).
프로젝트 루트(8. Github 업로드)에서 .venv 로:
    python src/supply/run_pharmacy.py --probe     # p0 + p1 1페이지만(응답 구조 확인)
    python src/supply/run_pharmacy.py             # p0~p6
단계
  p0 입력 복사(data/raw → data/raw)
  p1 국립중앙의료원 약국 API(ErmctInsttInfoInqireService/getParmacyListInfoInqire, Q0=서울특별시) 전 페이지. raw 캐시, 재호출 없음
  p2 약국 점: ph_id=hpid, 좌표 없음·서울 밖·hpid 중복 제외, gu_cd(SGIS 5자리) 공간 결합
  p3 공공심야약국(서울시 2026-10-28, 39곳) ↔ API 약국 매칭(자치구+약국명+도로명주소). 못 찾은 곳은 붙이지 않고 보고
  p4 운영표: API dutyTime1~8(30분 규칙) ∪ 공공심야 운영일 22:00~01:00
  p5 심평원 약국정보서비스 대조(품질 점검용, 산출물에 넣지 않음)
  p6 산출·점검(check_outputs.py)
재사용: common.py(경로·시각·이름/주소 정규화), point_io.py(서울 경계·점 쓰기·parquet 쓰기),
        s06_hours.py(시각→분·30분 규칙·자정 넘김·12시간 표기 보정), verify_spcsbjt.py(키 읽기·마스킹·응답 코드)
"""
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import INTERIM, PROCESSED, ROOT, S, addr_key, core_key, gu_of, name_key, norm_t, rel, sim  # noqa: E402
from point_io import points_gdf, seoul_boundary, write_parquet, write_point  # noqa: E402
from s00_copy_raw import copy_file  # noqa: E402
from s06_hours import NEXT, SLOTS, day_matrix, hours_from, interval  # noqa: E402
from verify_spcsbjt import AUTH, code_of, key, redact  # noqa: E402

PH = S["pharmacy"]
RAW = ROOT / PH["api_raw_dir"]
RAW.mkdir(parents=True, exist_ok=True)
LOG = RAW / "_call_log.jsonl"
OUT = INTERIM / "pharmacy"
OUT.mkdir(parents=True, exist_ok=True)
DAY_KO = {"월": 1, "화": 2, "수": 3, "목": 4, "금": 5, "토": 6, "일": 7}
TCOLS = [f"dutyTime{k}{x}" for k in range(1, 9) for x in "sc"]


# ------------------------------------------------------------------ p0
def p0_copy():
    n = {"copy": 0, "skip": 0}
    for src_name, items in PH["raw_copy"].items():
        for it in items:
            src = ROOT / it["from"]
            if not src.exists():
                sys.exit(f"원본 없음: {it['from']}")
            n[copy_file(src, ROOT / "data" / "raw" / src_name / it.get("to", src.name))] += 1
    print(f"[p0] data/raw 복사: 새로 {n['copy']}개, 이미 있음 {n['skip']}개")


# ------------------------------------------------------------------ p1
def call_page(page: int) -> str:
    params = {"Q0": "서울특별시", "pageNo": page, "numOfRows": PH["num_rows"]}
    path = RAW / f"{PH['api_op']}__Q0-서울특별시_numOfRows-{PH['num_rows']}_pageNo-{page}.xml"
    if path.exists() and code_of(path.read_text(encoding="utf-8")) == "00":
        return path.read_text(encoding="utf-8")
    last = None
    for att in range(1, PH["attempts"] + 1):
        if att > 1:
            time.sleep(PH["retry_sleep_sec"])
        else:
            time.sleep(0.3)
        q = urllib.parse.urlencode({"serviceKey": key(), **params})
        try:
            try:
                with urllib.request.urlopen(f"{PH['api_base']}/{PH['api_op']}?{q}", timeout=60) as resp:
                    status, body = resp.status, resp.read()
            except urllib.error.HTTPError as e:
                status, body = e.code, e.read()
            txt = body.decode("utf-8", errors="replace")
            rc = code_of(txt)
            with LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "op": PH["api_op"],
                                    "params": params, "http": status, "resultCode": rc, "attempt": att},
                                   ensure_ascii=False) + "\n")
            if status == 200 and rc == "00":
                path.write_bytes(body)
                return txt
            last = f"HTTP {status}, resultCode={rc}, body={redact(txt[:400])}"
            if rc in AUTH or status in (401, 403, 404):
                sys.exit(f"[p1] 멈춤(재시도 안 함): {last}")
        except (urllib.error.URLError, TimeoutError) as e:
            last = redact(f"{type(e).__name__}: {e}")
        print(f"  [p1] 실패 {att}/{PH['attempts']}: {last[:160]}")
    sys.exit(f"[p1] {page}페이지 {PH['attempts']}회 실패: {last[:300]}")


def parse(txt):
    root = ET.fromstring(txt)
    total = int((root.findtext(".//totalCount") or "0").strip() or 0)
    return total, [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]


def p1_fetch(probe=False) -> pd.DataFrame:
    txt = call_page(1)
    total, items = parse(txt)
    if probe:
        root = ET.fromstring(txt)
        print("[p1] 1페이지 header:", {e.tag: (e.text or "").strip() for e in root.find("header")})
        print("     body:", {e.tag: (e.text or "").strip() for e in root.find("body") if e.tag != "items"})
        print(f"     totalCount={total}, 이번 페이지 {len(items)}건, 필요 페이지 {-(-total // PH['num_rows'])}")
        print("     item 필드(합집합):", sorted({k for i in items for k in i}))
        print("     첫 item:", json.dumps(items[0], ensure_ascii=False) if items else "-")
        return pd.DataFrame(items)
    if len(items) < min(PH["num_rows"], total):
        sys.exit(f"[p1] 1페이지 {len(items)}건 < 요청 {PH['num_rows']}: 서버 상한 → num_rows 조정 필요")
    page = 1
    while len(items) < total:
        page += 1
        items += parse(call_page(page))[1]
    df = pd.DataFrame(items)
    for c in TCOLS + ["hpid", "dutyName", "dutyAddr", "wgs84Lon", "wgs84Lat", "dutyTel1"]:
        if c not in df:
            df[c] = ""
    df = df.fillna("")
    df.to_parquet(OUT / "p1_api_pharmacy_raw.parquet", index=False)
    print(f"[p1] API 약국 {len(df)}건 (totalCount {total}, {page}페이지) → {rel(OUT / 'p1_api_pharmacy_raw.parquet')}")
    return df


# ------------------------------------------------------------------ p2
def gu_join(d1: pd.DataFrame) -> gpd.GeoDataFrame:
    """lon·lat(EPSG:4326) → SGIS 시군구(5179) 공간 결합. gu_cd·gu_nm 붙임(경계 밖은 결측)."""
    g = gpd.GeoDataFrame(d1, geometry=gpd.points_from_xy(d1.lon, d1.lat), crs="EPSG:4326").to_crs("EPSG:5179")
    gu = seoul_boundary()[["SIGUNGU_CD", "SIGUNGU_NM", "geometry"]].rename(columns={"SIGUNGU_CD": "gu_cd", "SIGUNGU_NM": "gu_nm"})
    j = gpd.sjoin(g, gu, how="left", predicate="within").drop(columns="index_right")
    return j[~j.index.duplicated()]


def p2_point(api: pd.DataFrame) -> pd.DataFrame:
    d = api.copy()
    d["lon"], d["lat"] = pd.to_numeric(d.wgs84Lon, errors="coerce"), pd.to_numeric(d.wgs84Lat, errors="coerce")
    dup = d[d.hpid.duplicated(keep=False)]
    noxy = d[d.lon.isna() | d.lat.isna()]
    d1 = d[~d.hpid.duplicated(keep=False) & d.lon.notna() & d.lat.notna()].copy()
    j = gu_join(d1)
    outside = j[j.gu_cd.isna()]
    keep = j[j.gu_cd.notna()].copy()
    excl = pd.concat([dup.assign(제외사유="hpid 중복"), noxy.assign(제외사유="좌표 없음"),
                      pd.DataFrame(outside.drop(columns="geometry")).assign(제외사유="서울 경계 밖")])
    excl[["hpid", "dutyName", "dutyAddr", "wgs84Lon", "wgs84Lat", "제외사유"]].to_csv(OUT / "p2_excluded.csv", index=False, encoding="utf-8-sig")
    keep["gu_addr"] = keep.dutyAddr.map(gu_of)
    mism = keep[keep.gu_addr != keep.gu_nm]
    mism[["hpid", "dutyName", "dutyAddr", "gu_addr", "gu_nm"]].to_csv(OUT / "p2_gu_mismatch.csv", index=False, encoding="utf-8-sig")
    print(f"[p2] {len(d)} → 제외: hpid 중복 {len(dup)}행, 좌표 없음 {len(noxy)}, 서울 경계 밖 {len(outside)} → 약국 {len(keep)}곳"
          f" (주소의 구 ≠ 공간 결합 구 {len(mism)}곳) → {rel(OUT / 'p2_excluded.csv')}")
    if len(excl):
        print(excl[["hpid", "dutyName", "dutyAddr", "제외사유"]].to_string(index=False))
    return pd.DataFrame(keep.drop(columns="geometry"))


# ------------------------------------------------------------------ p3
def parse_days(txt: str):
    """'365일' → 1~8 / '월-수' → 1,2,3 / '월-금,일' → 1~5,7 / '월,토,일' → 1,6,7. 공휴일(8)은 365일일 때만."""
    s = re.sub(r"\s", "", str(txt))
    if s in ("365일", "365"):
        return list(range(1, 9))
    out = set()
    for part in s.split(","):
        m = re.fullmatch(r"([월화수목금토일])[-~]([월화수목금토일])", part)
        if m:
            a, b = DAY_KO[m.group(1)], DAY_KO[m.group(2)]
            out.update(range(a, b + 1) if a <= b else list(range(a, 8)) + list(range(1, b + 1)))
        elif part in DAY_KO:
            out.add(DAY_KO[part])
        elif part:
            raise SystemExit(f"[p3] 운영일 해석 불가: '{txt}'")
    return sorted(out)


def p3_night(ph: pd.DataFrame) -> pd.DataFrame:
    nl = pd.read_csv(ROOT / PH["night_list"], dtype=str, keep_default_na=False, encoding="utf-8-sig")
    nl["addr_full"] = "서울특별시 " + nl.addr
    nl["nk"], nl["ak"] = nl.name.map(name_key), nl.addr_full.map(addr_key)
    nl["days"] = nl.op_days.map(parse_days)
    p = ph.copy()
    p["nk"], p["ak"] = p.dutyName.map(name_key), p.dutyAddr.map(addr_key)
    used, rows = set(), []
    for r in nl.itertuples(index=False):
        pool = p[(p.gu_nm == r.gu) & ~p.hpid.isin(used)]
        c, how = pool[(pool.nk == r.nk) & (pool.ak == r.ak)], "1_구+이름+주소"
        if len(c) != 1:
            c, how = pool[pool.nk == r.nk], "2_구+이름(구 안에 1곳)"
        if len(c) != 1:
            cc = pool[pool.ak == r.ak]
            c = cc[cc.nk.map(lambda x: core_key(x.replace("약국", "")) and (
                core_key(r.nk.replace("약국", "")) in x or x.replace("약국", "") in r.nk or sim(x, r.nk) >= 0.8))]
            how = "3_구+주소+이름유사"
        if len(c) == 1:
            used.add(c.hpid.iat[0])
            rows.append({"seq": r.seq, "hpid": c.hpid.iat[0], "api_name": c.dutyName.iat[0], "api_addr": c.dutyAddr.iat[0], "match": how})
        else:
            rows.append({"seq": r.seq, "hpid": None, "api_name": None, "api_addr": None, "match": f"실패(후보 {len(c)})"})
    m = nl.merge(pd.DataFrame(rows), on="seq")
    m["days_parsed"] = m.days.map(lambda ks: ",".join({1: "월", 2: "화", 3: "수", 4: "목", 5: "금", 6: "토", 7: "일", 8: "공휴일"}[k] for k in ks))
    m.drop(columns=["nk", "ak", "addr_full"]).to_csv(OUT / "p3_night_match.csv", index=False, encoding="utf-8-sig")
    ok = m.hpid.notna()
    print(f"[p3] 공공심야약국 {len(m)}곳 중 매칭 {int(ok.sum())} ({m.match.value_counts().to_dict()}) → {rel(OUT / 'p3_night_match.csv')}")
    if (~ok).any():
        print("  매칭 실패(붙이지 않음):")
        print(m[~ok][["seq", "gu", "name", "addr", "match"]].to_string(index=False))
    return m


# ------------------------------------------------------------------ p3b (v2)
def p3b_hira_add(nm: pd.DataFrame):
    """API 에 없는 공공심야약국을 심평원 약국정보서비스에서 찾아(자치구 + 이름 + 도로명주소) 점·운영표에 추가.
    ph_id = 'HIRA_' + 암호화요양기호, 좌표 = 심평원(좌표(X)=경도, 좌표(Y)=위도 → 5179), 운영 시간 없음(hours_missing=1).
    심평원에도 없으면 넣지 않고 보고. → (추가 행 DataFrame, nm 갱신)"""
    miss = nm[nm.hpid.isna() | (nm.hpid == "")]
    h = pd.read_csv(ROOT / PH["hira_pharmacy"], encoding="cp949", dtype=str, keep_default_na=False)
    h = h[h.시도코드명 == "서울"].copy()
    h["nk"], h["ak"] = h.요양기관명.map(name_key), h.주소.map(addr_key)
    rows, nm = [], nm.copy()
    for r in miss.itertuples(index=False):
        c = h[(h.시군구코드명 == r.gu) & (h.nk == name_key(r.name)) & (h.ak == addr_key("서울특별시 " + r.addr))]
        if len(c) == 1:
            x = c.iloc[0]
            pid = "HIRA_" + x.암호화요양기호
            rows.append({"hpid": pid, "dutyName": x.요양기관명, "dutyAddr": x.주소,
                         "lon": pd.to_numeric(x["좌표(X)"], errors="coerce"), "lat": pd.to_numeric(x["좌표(Y)"], errors="coerce"),
                         **{t: "" for t in TCOLS}})
            nm.loc[nm.seq == r.seq, ["hpid", "api_name", "api_addr", "match"]] = [pid, x.요양기관명, x.주소, "4_심평원(API에 없음)"]
            print(f"  [p3b] {r.name}({r.gu}) → 심평원 {x.요양기관명} | {x.주소}")
        else:
            print(f"  [p3b] {r.name}({r.gu}) 심평원에서도 찾지 못함(후보 {len(c)}) — 넣지 않음")
    add = pd.DataFrame(rows)
    if len(add):
        j = gu_join(add)
        if j.gu_cd.isna().any():
            sys.exit(f"[p3b] 심평원 좌표가 서울 경계 밖: {j[j.gu_cd.isna()].dutyName.tolist()}")
        add = pd.DataFrame(j.drop(columns="geometry"))
    nm.drop(columns=[c for c in ("nk", "ak", "addr_full") if c in nm]).to_csv(OUT / "p3_night_match.csv", index=False, encoding="utf-8-sig")
    print(f"[p3b] 심평원에서 추가 {len(add)}곳, 공공심야 반영 {int((nm.hpid.notna() & (nm.hpid != '')).sum())}/{len(nm)}")
    return add, nm


# ------------------------------------------------------------------ p4
def p4_hours(ph: pd.DataFrame, nm: pd.DataFrame):
    night = {r.hpid: r.days for r in nm[nm.hpid.notna()].itertuples(index=False)}
    a0, b0, _ = interval(PH["night_open"], PH["night_close"])          # 22:00 ~ 25:00(=다음 날 01:00)
    flags, blocks, hours_missing = [], [], {}
    for r in ph.itertuples(index=False):
        times = {k: (getattr(r, f"dutyTime{k}s"), getattr(r, f"dutyTime{k}c")) for k, _, _ in SLOTS}
        hours_missing[r.hpid] = int(all(not norm_t(s) and not norm_t(c) for s, c in times.values()))
        api = day_matrix(times, flags, r.hpid, "api")
        api = {k: (v if v is not None else np.zeros(24, int)) for k, v in api.items()}   # 시간 미상 요일 → 0(보고)
        pn = {k: np.zeros(24, int) for k, _, _ in SLOTS}
        for k in night.get(r.hpid, []):
            pn[k] = np.maximum(pn[k], hours_from(a0, min(b0, 1440)))
            nk = NEXT.get(k)                                               # 넘친 시간: 다음 요일 0시부터(공휴일은 버림 — 공급과 같음)
            if b0 > 1440 and nk:
                pn[nk] = np.maximum(pn[nk], hours_from(0, b0 - 1440))
        for k, dt, wd in SLOTS:
            o = np.maximum(api[k], pn[k])
            blocks.append(pd.DataFrame({"ph_id": r.hpid, "day_type": dt, "weekday": wd, "hour": np.arange(24, dtype="int8"),
                                        "open": o.astype("int8"), "source": np.where(pn[k] == 1, "public_night", "nmc_api")}))
    L = pd.concat(blocks, ignore_index=True)
    for c in ("ph_id", "day_type", "weekday", "source"):
        L[c] = L[c].astype("string")
    fl = pd.DataFrame(flags)
    fl.to_csv(OUT / "p4_time_flags.csv", index=False, encoding="utf-8-sig")
    n_unknown = int((fl.flag.str.startswith("미상")).sum()) if len(fl) else 0
    print(f"[p4] 운영표 {len(L):,}행 (약국 {L.ph_id.nunique()} × 8 × 24), 시간 태그 없는 약국(hours_missing) {sum(hours_missing.values())}곳, "
          f"시간 미상 요일(→0) {n_unknown}건, 이상값 {fl.groupby('flag').size().to_dict() if len(fl) else {}}")
    return L, hours_missing


# ------------------------------------------------------------------ p5
def p5_hira(ph: pd.DataFrame):
    h = pd.read_csv(ROOT / PH["hira_pharmacy"], encoding="cp949", dtype=str, keep_default_na=False)
    h = h[h.시도코드명 == "서울"].copy()
    hg = gpd.GeoDataFrame(h, geometry=gpd.points_from_xy(pd.to_numeric(h["좌표(X)"], errors="coerce"),
                                                         pd.to_numeric(h["좌표(Y)"], errors="coerce")), crs="EPSG:4326").to_crs("EPSG:5179")
    ag = gpd.GeoDataFrame(ph[["hpid", "dutyName"]], geometry=gpd.points_from_xy(ph.lon, ph.lat), crs="EPSG:4326").to_crs("EPSG:5179")
    ag["nk"], hg["nk"] = ag.dutyName.map(name_key), hg.요양기관명.map(name_key)
    j = gpd.sjoin(ag, hg[["암호화요양기호", "요양기관명", "nk", "geometry"]], how="left", predicate="dwithin", distance=50)
    j = j[j.nk_left == j.nk_right]
    j = j.drop_duplicates("hpid").drop_duplicates("암호화요양기호")
    n_api, n_hira, n_m = len(ag), len(hg), len(j)
    res = {"서울 약국 수 API(점 파일)": n_api, "서울 약국 수 심평원(2026.9)": n_hira, "매칭(50m+이름 일치, 1:1)": n_m,
           "매칭률(API 기준 %)": round(100 * n_m / n_api, 1), "매칭률(심평원 기준 %)": round(100 * n_m / n_hira, 1),
           "API에만": n_api - n_m, "심평원에만": n_hira - n_m}
    pd.DataFrame([res]).to_csv(OUT / "p5_hira_compare.csv", index=False, encoding="utf-8-sig")
    print("[p5] 심평원 대조:", res)
    return res


# ------------------------------------------------------------------ p6
def p6_write(ph, nm, L, hours_missing):
    nmap = nm[nm.hpid.notna()].set_index("hpid")
    d = pd.DataFrame({"ph_id": ph.hpid.values, "name": ph.dutyName.values,
                      "is_public_night": ph.hpid.isin(nmap.index).astype(int).values,
                      "public_night_days": ph.hpid.map(nmap.op_days).values,
                      "hours_missing": ph.hpid.map(hours_missing).values,
                      "gu_cd": ph.gu_cd.values, "addr": ph.dutyAddr.values, "lon": ph.lon.values, "lat": ph.lat.values})
    cols = ["ph_id", "name", "is_public_night", "public_night_days", "hours_missing", "gu_cd", "addr", "lon", "lat"]
    g = points_gdf(d, cols, str_cols=["ph_id", "name", "public_night_days", "gu_cd", "addr"], int_cols=["is_public_night", "hours_missing"])
    pp, hp = PROCESSED / PH["point_file"], PROCESSED / PH["hours_file"]
    write_point(g, pp, layer="pharmacy_point", key="ph_id")
    write_parquet(L[["ph_id", "day_type", "weekday", "hour", "open", "source"]], hp, key=["ph_id", "day_type", "weekday", "hour"])
    print(f"[p6] {rel(pp)}: {len(g)}곳 (공공심야 {int(g.is_public_night.sum())}, hours_missing {int(g.hours_missing.sum())})")
    print(f"[p6] {rel(hp)}: {len(L):,}행")
    bad = 0
    for f in (pp, hp):
        bad += subprocess.call([sys.executable, "-X", "utf8", str(ROOT / "src" / "supply" / "check_outputs.py"), str(f)])
    if bad:
        sys.exit("[p6] 점검 실패")
    # 시간대별 운영 약국 수
    t = []
    for label, m in [("평일(월~금 평균) 22시", (L.day_type == "wd") & (L.hour == 22)), ("평일(월~금 평균) 23시", (L.day_type == "wd") & (L.hour == 23)),
                     ("평일(월~금 평균) 0시", (L.day_type == "wd") & (L.hour == 0))]:
        x = L[m]
        t.append({"구분": label, "운영 약국": round(x.groupby("weekday").open.sum().mean(), 1),
                  "그중 공공심야 근거": round(x[x.source == "public_night"].groupby("weekday").open.sum().mean(), 1)})
    for dt in ("sun", "hol"):
        for h in (9, 13, 18, 22, 23, 0):
            x = L[(L.day_type == dt) & (L.hour == h)]
            t.append({"구분": f"{'일요일' if dt == 'sun' else '공휴일'} {h}시", "운영 약국": int(x.open.sum()),
                      "그중 공공심야 근거": int(x[x.source == "public_night"].open.sum())})
    tt = pd.DataFrame(t)
    tt.to_csv(OUT / "p6_open_by_hour.csv", index=False, encoding="utf-8-sig")
    wd = L[L.day_type == "wd"].pivot_table(index="weekday", columns="hour", values="open", aggfunc="sum")[[22, 23, 0]]
    print("[p6] 시간대별 운영 약국 수\n" + tt.to_string(index=False))
    print("  평일 요일별(22·23·0시):\n" + wd.reindex(["mon", "tue", "wed", "thu", "fri"]).to_string())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--until-p5", action="store_true", help="p5 까지만(공개 파일 쓰기 전 행 수 확인용)")
    a = ap.parse_args()
    p0_copy()
    if a.probe:
        p1_fetch(probe=True)
        return
    api = p1_fetch()
    ph = p2_point(api)
    nm = p3_night(ph)
    add, nm = p3b_hira_add(nm)                       # v2: API 에 없는 공공심야약국을 심평원에서 추가
    ph_all = pd.concat([ph, add], ignore_index=True)
    L, hm = p4_hours(ph_all, nm)
    p5_hira(ph)                                      # 심평원 대조는 API 약국만
    if a.until_p5:
        print(f"[--until-p5] 점 {len(ph_all)}곳, 운영표 {len(L):,}행 (공개 파일은 쓰지 않음)")
        return
    p6_write(ph_all, nm, L, hm)


if __name__ == "__main__":
    main()
