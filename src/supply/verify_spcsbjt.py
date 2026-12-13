"""core 검증(읽기·조회만): 이름에 '소아' 없는 core 의원 중 야간·휴일 운영 기관(정책 3곳 제외)에 대해
심평원 의료기관별상세정보서비스(15001699) '전문과목별 전문의 수'를 조회해 소아청소년과 전문의 수를 확인한다.
- 키: config.yaml supply.hira_api.env_file / env_name. 값은 출력하지 않는다.
- 응답 원문: data/raw/hira_api_spcsbjt/<ykiho 해시>.xml (정상 응답만 재사용, 같은 기관 재호출 없음)
- 인증·권한 오류(12·20·22·30·31·32) 또는 오퍼레이션 없음(HTTP 404 등)이면 즉시 멈춘다.
실행: python src/supply/verify_spcsbjt.py --probe   # 1곳만 시험 호출
      python src/supply/verify_spcsbjt.py           # 대상 전체
출력: data/interim/A/check/verify_spcsbjt_result.csv
"""
import argparse
import hashlib
import json
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime

import urllib.error
import urllib.parse
import urllib.request

import geopandas as gpd
import pandas as pd

from common import INTERIM, PROCESSED, REF, ROOT, S, rel

A = S["hira_api"]
RAW = ROOT / A["raw_dir"]
RAW.mkdir(parents=True, exist_ok=True)
LOG = RAW / "_call_log.jsonl"
AUTH = {"12", "20", "22", "30", "31", "32"}
_KEY = None


def key():
    global _KEY
    if _KEY is None:
        for line in (ROOT / A["env_file"]).read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith(A["env_name"] + "="):
                _KEY = line.split("=", 1)[1].strip().strip('"').strip("'")
        if not _KEY:
            sys.exit(f"{A['env_file']} 에 {A['env_name']} 가 없습니다.")
    return _KEY


def redact(s):
    return s.replace(_KEY, "***") if _KEY else s


def code_of(txt):
    try:
        r = ET.fromstring(txt)
    except ET.ParseError:
        return "PARSE_ERROR"
    return (r.findtext(".//resultCode") or r.findtext(".//returnReasonCode") or "").strip()


def cache_path(ykiho):
    return RAW / f"{A['op_spcsbjt']}__{hashlib.md5(ykiho.encode()).hexdigest()[:12]}.xml"


def fetch(ykiho, attempts=None, sleep=None):
    """attempts: 총 시도 횟수(기본 config retries). --allcore 는 2(일시 오류 1회만 재시도). sleep: 시도 전 대기(초)."""
    attempts = attempts or A["retries"]
    sleep = A["sleep_sec"] if sleep is None else sleep
    path = cache_path(ykiho)
    if path.exists() and code_of(path.read_text(encoding="utf-8")) == "00":
        return path.read_text(encoding="utf-8"), "cache"
    last = None
    for att in range(1, attempts + 1):
        time.sleep(sleep)
        q = urllib.parse.urlencode({"serviceKey": key(), "ykiho": ykiho, "pageNo": 1, "numOfRows": 100})
        try:
            try:
                with urllib.request.urlopen(f"{A['base']}/{A['op_spcsbjt']}?{q}", timeout=30) as resp:
                    status, body = resp.status, resp.read()
            except urllib.error.HTTPError as e:              # 4xx/5xx 도 본문을 읽어 오류 코드 확인
                status, body = e.code, e.read()
            txt = body.decode("utf-8", errors="replace")
            rc = code_of(txt)
            with LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "op": A["op_spcsbjt"],
                                    "ykiho_md5": path.stem.split("__")[1], "http": status, "resultCode": rc,
                                    "attempt": att}, ensure_ascii=False) + "\n")
            if status == 200 and rc == "00":
                path.write_bytes(body)
                return txt, "api"
            last = f"HTTP {status}, resultCode={rc}, body={redact(txt[:400])}"
            if rc in AUTH or status in (401, 403, 404):
                sys.exit(f"멈춤(재시도 안 함): {last}")
        except (urllib.error.URLError, TimeoutError) as e:
            last = redact(f"{type(e).__name__}: {e}")
        print(f"  실패 {att}/{attempts}: {last[:160]}")
    return None, last


def parse(txt):
    root = ET.fromstring(txt)
    total = int((root.findtext(".//totalCount") or "0").strip() or 0)
    return [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")], total


def is_peds(code: str) -> bool:
    """dgsbjtCd == 11 (문자열 '11'·'011'·정수 11 모두 같게 비교)."""
    try:
        return int(str(code).strip()) == 11
    except ValueError:
        return False


def targets():
    P = pd.DataFrame(gpd.read_file(PROCESSED / f"supply_facilities_point_{REF}_v1.gpkg").drop(columns="geometry"))
    L = pd.read_parquet(PROCESSED / f"supply_hours_long_{REF}_v1.parquet")
    sc = pd.read_parquet(INTERIM / "s04_facilities_scope.parquet")[["hpid", "hira_ykiho"]]
    core = P[(P.peds_tier == "core") & (P.fac_type == "의원") & ~P.name.str.contains("소아")]
    o = L[(L.service == "outpatient") & (L.open == 1) & L.hpid.isin(core.hpid)]
    night = ((o.day_type == "wd") & (o.hour.between(19, 23) | o.hour.between(0, 7))) | o.day_type.isin(["sun", "hol"])
    t = core[core.hpid.isin(set(o[night].hpid)) & (core.policy_type == "없음")]
    return t.merge(sc, on="hpid", how="left")[["hpid", "name", "peds_sdr_cnt", "hira_ykiho"]]


EXTRA_HPID = ["A1100277"]     # --allcore: 진료과목 전문의 0명인 broad(이름 '소아청소년과의원')도 함께 확인


def targets_allcore():
    P = pd.DataFrame(gpd.read_file(PROCESSED / f"supply_facilities_point_{REF}_v1.gpkg").drop(columns="geometry"))
    L = pd.read_parquet(PROCESSED / f"supply_hours_long_{REF}_v1.parquet")
    sc = pd.read_parquet(INTERIM / "s04_facilities_scope.parquet")[["hpid", "hira_ykiho"]]
    t = P[(P.peds_tier == "core") | P.hpid.isin(EXTRA_HPID)]
    o = L[(L.service == "outpatient") & (L.open == 1) & L.hpid.isin(t.hpid)]
    t = t.assign(sun_open=t.hpid.isin(set(o[o.day_type == "sun"].hpid)).astype(int),
                 hol_open=t.hpid.isin(set(o[o.day_type == "hol"].hpid)).astype(int))
    return t.merge(sc, on="hpid", how="left")[["hpid", "name", "fac_type", "peds_tier", "policy_type",
                                                "peds_sdr_cnt", "sun_open", "hol_open", "hira_ykiho"]]


def judge(txt, how):
    """→ (새 값, 판정, 다른 전문과목 구성, 비고)"""
    items, total = parse(txt)
    if total > len(items):
        return None, "조회 실패", "", f"{how}, totalCount {total} > 받은 {len(items)}행(페이지 더 있음)"
    peds = [i for i in items if is_peds(i.get("dgsbjtCd", ""))]
    n = sum(int(i.get("dtlSdrCnt") or 0) for i in peds)          # 소아청소년과 행 없으면 0명
    others = "; ".join(f"{i.get('dgsbjtCdNm')} {i.get('dtlSdrCnt')}" for i in items if not is_peds(i.get("dgsbjtCd", "")))
    note = f"{how}, 전문과목 {len(items)}행" + ("" if peds else ", 소아청소년과 행 없음→0명")
    return n, ("core 유지" if n >= 1 else "broad 하향"), others, note


def main_allcore():
    t = targets_allcore()
    print(f"[verify --allcore] 대상 {len(t)}곳 = core {int((t.peds_tier == 'core').sum())} + 추가 {EXTRA_HPID}, "
          f"ykiho 없음 {int(t.hira_ykiho.isna().sum())}")
    rows = []
    for i, r in enumerate(t.itertuples(index=False), 1):
        if not isinstance(r.hira_ykiho, str) or not r.hira_ykiho:
            rows.append({**r._asdict(), "new": None, "판정": "조회 실패", "others": "", "비고": "심평원 ykiho 없음"})
            continue
        txt, how = fetch(r.hira_ykiho, attempts=2)                  # 일시 오류는 1회만 재시도
        if txt is None:
            rows.append({**r._asdict(), "new": None, "판정": "조회 실패", "others": "", "비고": str(how)[:200]})
        else:
            n, j, others, note = judge(txt, how)
            if r.hpid in EXTRA_HPID:                               # broad 기관: 판정 표현을 '승격 대상' 기준으로
                j = "core 승격 후보" if (n or 0) >= 1 else ("broad 유지" if n == 0 else j)
            rows.append({**r._asdict(), "new": n, "판정": j, "others": others, "비고": note})
        if i % 100 == 0:
            print(f"  {i}/{len(t)}")
    res = pd.DataFrame(rows).drop(columns="hira_ykiho").rename(columns={
        "name": "기관명", "peds_sdr_cnt": "dgsbjt_peds_sdr_cnt(기존)", "new": "spcsbjt_peds_sdr_cnt(새 값)",
        "others": "다른 전문과목(전문의 수)", "sun_open": "일요일 운영(API)", "hol_open": "공휴일 운영(API)"})
    out = INTERIM / "check" / "verify_spcsbjt_allcore_result.csv"
    res.to_csv(out, index=False, encoding="utf-8-sig")
    core = res[res.hpid.isin(t[t.peds_tier == "core"].hpid)]
    tab = pd.crosstab(core.fac_type, core.판정, margins=True, margins_name="합계")
    print("\n종별 × 판정 (core):\n" + tab.to_string())
    down = res[res.판정 == "broad 하향"]
    cols = ["hpid", "기관명", "fac_type", "dgsbjt_peds_sdr_cnt(기존)", "spcsbjt_peds_sdr_cnt(새 값)",
            "다른 전문과목(전문의 수)", "policy_type", "일요일 운영(API)", "공휴일 운영(API)"]
    print(f"\n하향 {len(down)}곳:\n" + down[cols].to_string(index=False))
    pol = down[down.policy_type != "없음"]
    print(f"\n하향 중 정책 기관(policy_type≠없음): {len(pol)}곳" + ("\n" + pol[cols].to_string(index=False) if len(pol) else ""))
    print("\nA1100277:\n" + res[res.hpid.isin(EXTRA_HPID)][cols + ["판정", "비고"]].to_string(index=False))
    fail = res[res.판정 == "조회 실패"]
    print(f"\n조회 실패 {len(fail)}곳" + ("\n" + fail[["hpid", "기관명", "비고"]].to_string(index=False) if len(fail) else ""))
    print("→", rel(out))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--allcore", action="store_true", help="core 전체 + A1100277")
    ap.add_argument("--hpids", nargs="*", help="이 기관만 (재)조회. 캐시 있으면 호출 안 함")
    ap.add_argument("--attempts", type=int, default=3)
    ap.add_argument("--sleep", type=float, default=10.0, help="--hpids: 시도 전 대기(초)")
    a = ap.parse_args()
    if a.hpids:
        sc = pd.read_parquet(INTERIM / "s04_facilities_scope.parquet").set_index("hpid")
        for h in a.hpids:
            txt, how = fetch(sc.at[h, "hira_ykiho"], attempts=a.attempts, sleep=a.sleep)
            res = judge(txt, how) if txt else (None, "조회 실패", "", str(how)[:160])
            print(f"  {h} {sc.at[h, 'dutyName']}: 새 값 {res[0]}, {res[1]}, {res[3]}" + (f" | 다른 과목 {res[2]}" if res[2] else ""))
        return
    if a.allcore:
        return main_allcore()
    t = targets()
    print(f"[verify] 대상 {len(t)}곳(이름 '소아' 없는 core 의원 중 야간·휴일 운영, 정책 기관 제외)")
    rows = []
    for r in (t.head(1) if a.probe else t).itertuples(index=False):
        txt, how = fetch(r.hira_ykiho)
        if txt is None:
            rows.append({**r._asdict(), "spc_peds_sdr_cnt": None, "판정": "조회 실패", "비고": how})
            continue
        items, total = parse(txt)
        if a.probe:
            print("  응답 앞부분:", redact(txt[:800]))
            print("  item 필드:", sorted({k for i in items for k in i}))
        if total > len(items):                          # numOfRows=100 으로 한 페이지에 다 오지 않은 경우
            rows.append({**r._asdict(), "spc_peds_sdr_cnt": None, "판정": "조회 실패",
                         "비고": f"{how}, totalCount {total} > 받은 {len(items)}행(페이지 더 있음)"})
            continue
        peds = [i for i in items if is_peds(i.get("dgsbjtCd", ""))]
        n = sum(int(i.get("dtlSdrCnt") or 0) for i in peds)     # 소아청소년과 행이 없으면 0명
        note = f"{how}, 전문과목 {len(items)}행" + ("" if peds else ", 소아청소년과 행 없음→0명")
        rows.append({**r._asdict(), "spc_peds_sdr_cnt": n, "판정": "core 유지" if n >= 1 else "broad 하향",
                     "비고": note})
    res = pd.DataFrame(rows).rename(columns={"name": "기관명", "peds_sdr_cnt": "dgsbjt_peds_sdr_cnt(기존)",
                                             "spc_peds_sdr_cnt": "spcsbjt_peds_sdr_cnt(새 값)"})
    out = INTERIM / "check" / "verify_spcsbjt_result.csv"
    res.drop(columns=["hira_ykiho"]).to_csv(out, index=False, encoding="utf-8-sig")
    print(res.drop(columns=["hira_ykiho"]).to_string(index=False))
    print("판정:", res.판정.value_counts().to_dict(), "→", rel(out))


if __name__ == "__main__":
    main()
