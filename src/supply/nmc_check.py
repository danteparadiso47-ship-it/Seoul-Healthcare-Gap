"""
국립중앙의료원_전국 병·의원 찾기 서비스(API) vs 서울시 병의원 위치 정보(서울 열린데이터광장)
일요일·공휴일 진료시간 검증 스크립트.

사용법 (이 파일이 있는 폴더에서):
    python nmc_check.py probe     # 시험 호출: 의원 목록 1페이지 1회
    python nmc_check.py fetch     # 전 페이지 조회: 의원(QT 없음/7/8), 병원급 A·B(QT 없음)
    python nmc_check.py compare   # 비교·이상값 점검·report.md 작성 (raw 저장본 사용, 없으면 호출)

근거 문서: NIA-IFT-OpenAPI활용가이드-01.국립중앙의료원-병의원찾기서비스.hwp (서비스 버전 1.1)
  - 목록정보 조회: getHsptlMdcncListInfoInqire (REST GET, XML만 지원)
  - 요청변수: Q0(시도) Q1(시군구) QZ(기관구분, CODE_MST 'H000') QD(진료과목 D001~) QT(진료요일 1~7 월~일, 8 공휴일)
              QN(기관명) ORD(순서) pageNo numOfRows
  - 기관분류(dutyDiv) 코드표: A 상급종합병원·종합병원 / B 병원·군 병원 / C 의원·군 의원 / D 요양병원 / E 한방병원 /
              G 한의원 / M 치과병원 / N 치과의원 / R 보건소 등 …
  - 목록 응답에는 진료과목 필드가 없음 (dgidIdName 은 기본정보 조회에만 있음)
  - 페이지당 최대 건수: 문서에 없음 → probe 로 1000건 반환 확인 (2026-11-23)

- 응답 원문은 raw/ 에 그대로 저장하고, 다시 실행하면 저장본을 재사용한다 (resultCode 00 인 것만).
- 인증키는 저장소 루트/.env 의 DATA_GO_KR_MOLIT_APT_RENT_KEY(같은 계정 키)에서 읽으며 화면·로그·파일에 쓰지 않는다.
"""
import json
import re
import sys
import time
import hashlib
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

# ---------------------------------------------------------------- 경로
ROOT = next((p for p in Path(__file__).resolve().parents if (p / "config.yaml").is_file()), Path(__file__).resolve().parents[2])
HERE = ROOT / "data/interim/A/nmc_check"
HERE.mkdir(parents=True, exist_ok=True)
RAW = ROOT / "data/raw/nmc_hospitals/2026-11-23/raw"
RAW.mkdir(parents=True, exist_ok=True)
_SEOUL_NAME = "서울시 병의원 위치 정보(20261108).json"
# 폴더 이름이 바뀌어도(예: '..._폐기') 찾도록 접두어로 검색
SEOUL_JSON = ROOT / "data/raw/seoul_policy/seoul_hospitals" / _SEOUL_NAME
ENV_FILE = Path(__import__("os").environ.get("NMC_ENV_FILE", ROOT / ".env"))   # 최종 제출본: 프로젝트 루트 .env (환경변수 NMC_ENV_FILE 로 바꿀 수 있음)
ENV_NAME = "DATA_GO_KR_MOLIT_APT_RENT_KEY"             # 공공데이터포털 계정 일반 인증키(Decoding, 계정 공통)

# ---------------------------------------------------------------- API 설정 (활용가이드 근거)
BASE = "https://apis.data.go.kr/B552657/HsptlAsembySearchService"
OP_LIST = "getHsptlMdcncListInfoInqire"
SIDO = "서울특별시"
QZ_CLINIC = "C"                 # 의원
QZ_HOSP = ["A", "B"]            # 상급종합·종합병원, 병원 (D 요양병원 제외)
DIV_GROUP = {"A": "병원급", "B": "병원급", "C": "의원"}
PEDS_CODE = "D002"              # 활용가이드 진료과목 코드표: D002 소아청소년과
NUM_ROWS = 1000                 # probe 에서 1000건 반환 확인
SLEEP = 0.3                     # 호출 간격(초) ≥ 0.2
RETRIES = 3
# data.go.kr 공통 오류코드: 12 서비스없음, 20 접근거부, 22 한도초과, 30 미등록키, 31 기한만료, 32 미등록IP
AUTH_ERRORS = {"12", "20", "22", "30", "31", "32"}

DAYS = list(range(1, 9))
DAY_NAME = {1: "월", 2: "화", 3: "수", 4: "목", 5: "금", 6: "토", 7: "일", 8: "공휴일"}
TCOLS = [f"dutyTime{k}{x}" for k in DAYS for x in "sc"]
INFO = ["hpid", "dutyName", "dutyAddr", "dutyDiv", "dutyDivNam", "wgs84Lat", "wgs84Lon"]
CALL_LOG = RAW / "_call_log.jsonl"   # 실제 네트워크 호출 기록 (키 없음)


# ---------------------------------------------------------------- 인증키
_KEY = None


def key() -> str:
    global _KEY
    if _KEY is None:
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith(ENV_NAME + "="):
                _KEY = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
        if not _KEY:
            raise SystemExit(f"{ENV_FILE} 에서 {ENV_NAME}= 줄을 찾지 못했습니다.")
    return _KEY


def redact(s: str) -> str:
    return s.replace(_KEY, "***") if _KEY else s


# ---------------------------------------------------------------- 호출 + 캐시
def cache_name(op: str, params: dict) -> Path:
    tag = "_".join(f"{k}-{v}" for k, v in sorted(params.items()) if v not in (None, ""))
    safe = re.sub(r"[^0-9A-Za-z가-힣_\-]", "", tag)
    h = hashlib.md5(tag.encode()).hexdigest()[:6]
    return RAW / f"{op}__{safe}__{h}.xml"


def result_code(xml_text: str) -> str:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return "PARSE_ERROR"
    return (root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or "").strip()


def call(op: str, params: dict) -> str:
    """raw 저장본이 있고 정상(00)이면 재사용, 없으면 호출 후 원문 저장."""
    path = cache_name(op, params)
    if path.exists():
        txt = path.read_text(encoding="utf-8")
        if result_code(txt) == "00":
            return txt
    last_err = None
    for attempt in range(1, RETRIES + 1):
        time.sleep(SLEEP)
        try:
            r = requests.get(f"{BASE}/{op}", params={"serviceKey": key(), **params}, timeout=60)
            txt = r.content.decode("utf-8", errors="replace")
            rc = result_code(txt)
            with CALL_LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "op": op,
                                    "params": params, "http": r.status_code, "resultCode": rc,
                                    "attempt": attempt}, ensure_ascii=False) + "\n")
            if r.status_code == 200 and rc == "00":
                path.write_bytes(r.content)          # 원본 그대로
                return txt
            last_err = f"HTTP {r.status_code}, resultCode={rc}, body={redact(txt[:300])}"
            if rc in AUTH_ERRORS:   # 키·권한 오류는 재시도해도 같은 결과 → 즉시 중단
                break
        except Exception as e:  # 예외 메시지에 URL(키)이 섞일 수 있으므로 마스킹
            last_err = redact(f"{type(e).__name__}: {e}")
        print(f"  실패 {attempt}/{RETRIES}: {last_err}")
    raise SystemExit(f"{op} {params} 실패: {last_err}")


def parse_items(xml_text: str):
    root = ET.fromstring(xml_text)
    total = int(root.findtext(".//totalCount") or 0)
    items = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    return total, items


def fetch_all(qz: str, extra: dict | None = None) -> list:
    extra = extra or {}
    params = {"Q0": SIDO, "QZ": qz, **extra, "pageNo": 1, "numOfRows": NUM_ROWS}
    total, items = parse_items(call(OP_LIST, params))
    if len(items) < min(NUM_ROWS, total):
        raise SystemExit(f"1페이지 반환 {len(items)}건 < 요청 {NUM_ROWS}건: 서버 상한이 있음. "
                         f"NUM_ROWS 를 {len(items)} 로 바꾸고 다시 실행하세요.")
    page = 1
    while len(items) < total:
        page += 1
        _, more = parse_items(call(OP_LIST, {**params, "pageNo": page}))
        if not more:
            break
        items += more
    print(f"  QZ={qz} {extra or '(QT 없음)'}: totalCount={total}, 수집={len(items)}, 페이지={page}")
    if len(items) != total:
        print("  경고: 수집 건수와 totalCount 불일치")
    return items


def fetch_everything():
    return dict(
        clinic=fetch_all(QZ_CLINIC),
        sun=fetch_all(QZ_CLINIC, {"QT": 7}),
        hol=fetch_all(QZ_CLINIC, {"QT": 8}),
        hosp=sum((fetch_all(q) for q in QZ_HOSP), []),
        # 진료과목 D002(소아청소년과, 활용가이드 진료과목 코드표) — QT 없이
        peds_clinic=fetch_all(QZ_CLINIC, {"QD": PEDS_CODE}),
        peds_hosp=sum((fetch_all(q, {"QD": PEDS_CODE}) for q in QZ_HOSP), []),
    )


# ---------------------------------------------------------------- probe
def probe():
    params = {"Q0": SIDO, "QZ": QZ_CLINIC, "pageNo": 1, "numOfRows": NUM_ROWS}
    txt = call(OP_LIST, params)
    total, items = parse_items(txt)
    root = ET.fromstring(txt)
    print("요청:", params, "| 저장:", cache_name(OP_LIST, params).name)
    print("header:", {e.tag: (e.text or "").strip() for e in root.find("header")})
    print("body:", {e.tag: (e.text or "").strip() for e in root.find("body") if e.tag != "items"})
    print(f"totalCount={total}, 이번 페이지 item 수={len(items)}")
    if items:
        print("item 필드:", sorted({k for i in items for k in i}))
        print("첫 item:", json.dumps(items[0], ensure_ascii=False, indent=1))


# ---------------------------------------------------------------- 정규화
def norm_t(v):
    if v is None:
        return ""
    s = str(v).strip()
    if s.lower() in ("", "nan", "none", "null"):
        return ""
    if s.isdigit() and len(s) < 4:      # 문서 예제에도 '830' 같은 3자리 값이 있음
        s = s.zfill(4)
    return s


def load_seoul() -> pd.DataFrame:
    d = json.loads(SEOUL_JSON.read_text(encoding="utf-8"))["DATA"]
    df = pd.DataFrame(d).rename(columns={f"dutytime{k}{x}": f"t{k}{x}" for k in DAYS for x in "sc"})
    for k in DAYS:
        for x in "sc":
            df[f"t{k}{x}"] = df[f"t{k}{x}"].map(norm_t)
    df["work_dttm"] = pd.to_datetime(df["work_dttm"], unit="ms", errors="coerce")
    df["work_year"] = df.work_dttm.dt.year.astype("Int64")
    return df


def api_df(items, normalize=False) -> pd.DataFrame:
    df = pd.DataFrame(items)
    for col in INFO + TCOLS:
        if col not in df:
            df[col] = ""
    df = df.fillna("")
    if normalize:
        for col in TCOLS:
            df[col] = df[col].map(norm_t)
    return df


def tag_set(items, k):
    """해당 요일 태그(dutyTime{k}s)가 응답에 존재하는 hpid 집합."""
    return {i["hpid"] for i in items if f"dutyTime{k}s" in i}


# ---------------------------------------------------------------- 이상값
def anomalies(s, c):
    out = []
    if bool(s) != bool(c):
        out.append("한쪽만있음")
    if s and c:
        if not (re.fullmatch(r"\d{4}", s) and re.fullmatch(r"\d{4}", c)):
            return out + ["형식오류"]
        si, ci = int(s), int(c)
        if si > 2400 or ci > 2400:
            out.append("2400초과")
        if int(s[2:]) > 59 or int(c[2:]) > 59:
            out.append("분>59")
        if si == 0 and ci in (2359, 2400):
            out.append("0000~2400(24시간)")
        elif si == ci:
            out.append("시작=종료")
        elif si > ci:
            out.append("시작>종료(자정넘김추정)")
        if ci == 2400 and si != 0:
            out.append("종료2400")
    return out


def anomaly_table(df, sfmt, cfmt, label):
    rows = []
    for k in DAYS:
        cnt, n_val = {}, 0
        for s, c in zip(df[sfmt.format(k)], df[cfmt.format(k)]):
            n_val += bool(s or c)
            for a in anomalies(s, c):
                cnt[a] = cnt.get(a, 0) + 1
        rows.append({"source": label, "day": k, "day_name": DAY_NAME[k], "값있음": n_val, **cnt})
    return pd.DataFrame(rows)


def anomaly_examples(df, sfmt, cfmt, label, name_col):
    rows = []
    for k in DAYS:
        for _, r in df.iterrows():
            a = anomalies(r[sfmt.format(k)], r[cfmt.format(k)])
            if a:
                rows.append({"source": label, "hpid": r.hpid, "기관명": r[name_col], "day": DAY_NAME[k],
                             "s": r[sfmt.format(k)], "c": r[cfmt.format(k)], "이상유형": "|".join(a)})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 교차표
def presence(d, k):
    sp = (d[f"t{k}s"] != "") | (d[f"t{k}c"] != "")
    ap = (d[f"dutyTime{k}s"] != "") | (d[f"dutyTime{k}c"] != "")
    return sp, ap


def crosstab_by_day(m: pd.DataFrame, scope: str) -> pd.DataFrame:
    rows = []
    for k in DAYS:
        ss, sc, as_, ac = m[f"t{k}s"], m[f"t{k}c"], m[f"dutyTime{k}s"], m[f"dutyTime{k}c"]
        sp, ap = presence(m, k)
        both = sp & ap
        nb = int(both.sum())
        rows.append({
            "scope": scope, "day": k, "day_name": DAY_NAME[k],
            "group": "평일(대조군)" if k <= 5 else ("토" if k == 6 else "휴일"),
            "n_matched": len(m),
            "seoulY_apiY": nb, "seoulY_apiN": int((sp & ~ap).sum()),
            "seoulN_apiY": int((~sp & ap).sum()), "seoulN_apiN": int((~sp & ~ap).sum()),
            "seoulY_apiN_pct_of_seoulY": round(100 * (sp & ~ap).sum() / sp.sum(), 1) if sp.sum() else None,
            "start_match_pct": round(100 * (both & (ss == as_)).sum() / nb, 1) if nb else None,
            "end_match_pct": round(100 * (both & (sc == ac)).sum() / nb, 1) if nb else None,
            "both_match_pct": round(100 * (both & (ss == as_) & (sc == ac)).sum() / nb, 1) if nb else None,
        })
    return pd.DataFrame(rows)


# ================================================================ 심평원 병원정보서비스 매칭 / 공급 단계
HIRA_DIR = ROOT / "data/raw/hira_facilities/2026-09"
HIRA_CAND = {"의원", "병원", "종합병원", "상급종합", "정신병원", "요양병원"}   # API 의원·병원급과 짝이 될 수 있는 종별
HIRA_PEDS = "11"            # 진료과목코드 11 = 소아청소년과 (5.진료과목정보 파일)
_CORP = re.compile(r"의료법인|재단법인|사단법인|사회복지법인|학교법인|\(의\)|\(재\)|\(사\)|\(복\)|\(학\)")


def name_key(s: str) -> str:
    s = _CORP.sub("", str(s))
    return re.sub(r"[\s()\[\]·.,\-&'\"]", "", s).lower()


_ADDR = re.compile(r"서울특별시\s+(\S+구)\s+(\S+?(?:로|길))\s*(\d+(?:-\d+)?)")


def addr_key(s: str) -> str:
    """도로명주소에서 '구|도로명|건물번호'만: '서울특별시 광진구 긴고랑로13길 62, 1층 (중곡동)' → '광진구|긴고랑로13길|62'."""
    m = _ADDR.search(str(s))
    return "|".join(m.groups()) if m else ""


# 진료과목명·일반어: 길이가 긴 것부터 지워 고유 이름 부분만 남긴다 (예: '문화신경정신과의원' → '문화')
_GENERIC = sorted(["소아청소년과", "소아청소년", "소아과", "정신건강의학과", "신경정신과", "정신과", "마취통증의학과",
                   "통증의학과", "마취과", "성형외과", "신경외과", "정형외과", "흉부외과", "피부과", "안과", "비뇨의학과",
                   "비뇨기과", "이비인후과", "산부인과", "재활의학과", "가정의학과", "영상의학과", "내과", "외과", "신경과",
                   "클리닉", "의원", "병원"], key=len, reverse=True)


def core_key(nk: str) -> str:
    for g in _GENERIC:
        nk = nk.replace(g, "")
    return nk


_DEPT_SYN = {"소아과": "소아청소년과", "소아청소년": "소아청소년과", "신경정신과": "정신건강의학과", "정신과": "정신건강의학과",
             "비뇨기과": "비뇨의학과", "마취과": "마취통증의학과", "통증의학과": "마취통증의학과"}


def dept_of(nk: str) -> frozenset:
    """이름에 든 진료과목명(옛 이름은 현재 이름으로 통일). '의원'·'병원'·'클리닉'은 제외."""
    found = set()
    for g in _GENERIC:
        if g in nk and g not in ("의원", "병원", "클리닉"):
            found.add(_DEPT_SYN.get(g, g))
            nk = nk.replace(g, "")
    return frozenset(found)


def core_ok(a: str, b: str, strict=False) -> bool:
    """고유 이름 부분 비교. strict: 완전 일치만 / 기본: 한쪽이 다른 쪽을 포함하거나 유사도 ≥ 0.8.
    2글자 미만이면 고유 이름 완전 일치 + 진료과목(동의어 통일) 일치일 때만 인정 (예: 박소아과의원 = 박소아청소년과의원)."""
    ca, cb = core_key(a), core_key(b)
    if len(ca) < 2 or len(cb) < 2:
        return bool(ca) and ca == cb and dept_of(a) == dept_of(b) and bool(dept_of(a))
    if strict:
        return ca == cb
    return ca in cb or cb in ca or sim(ca, cb) >= 0.8


def gu_of(s: str) -> str:
    m = re.match(r"서울특별시\s+(\S+구)", str(s))
    return m.group(1) if m else ""


def haversine_m(lat1, lon1, lat2, lon2):
    import math
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def sim(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()


def load_hira():
    f = lambda pat: next(HIRA_DIR.glob(pat))
    base_file = f("1.병원정보서비스*.csv")
    h = pd.read_csv(base_file, encoding="cp949", dtype=str, keep_default_na=False)
    h = h[(h.시도코드명 == "서울") & h.종별코드명.isin(HIRA_CAND)].copy()
    j = pd.read_csv(f("5.의료기관별상세정보서비스_03_진료과목정보*.csv"), encoding="cp949", dtype=str, keep_default_na=False)
    pj = j[j.진료과목코드 == HIRA_PEDS].copy()
    pj["n"] = pd.to_numeric(pj["과목별 전문의수"], errors="coerce").fillna(0).astype(int)
    peds_cnt = pj.groupby("암호화요양기호").n.sum()
    h["peds_sdr_cnt"] = h.암호화요양기호.map(peds_cnt).fillna(0).astype(int)   # 과목 행이 없으면 0
    h["has_peds_dept"] = h.암호화요양기호.isin(pj.암호화요양기호)
    h["nk"], h["ak"], h["gu"] = h.요양기관명.map(name_key), h.주소.map(addr_key), h.주소.map(gu_of)
    h["lat"], h["lon"] = pd.to_numeric(h["좌표(Y)"], errors="coerce"), pd.to_numeric(h["좌표(X)"], errors="coerce")
    ref = re.search(r"\((\d{4})\.(\d{1,2})\.\)", base_file.name)
    ref_label = f"{ref.group(1)}년 {int(ref.group(2))}월" if ref else "?"
    return h, ref_label, base_file.name


def match_hira(fac: pd.DataFrame, h: pd.DataFrame) -> pd.DataFrame:
    """API 기관 → 심평원 기관 1:1 매칭. 반환: hpid, 암호화요양기호, method, dist_m, name_sim"""
    a = fac[["hpid", "dutyName", "dutyAddr", "wgs84Lat", "wgs84Lon"]].copy()
    a["nk"], a["ak"], a["gu"] = a.dutyName.map(name_key), a.dutyAddr.map(addr_key), a.dutyAddr.map(gu_of)
    a["lat"], a["lon"] = pd.to_numeric(a.wgs84Lat, errors="coerce"), pd.to_numeric(a.wgs84Lon, errors="coerce")
    hr = h.set_index("암호화요양기호")
    used, out = set(), {}

    def dist(ai, hid):
        r = hr.loc[hid]
        if pd.isna(ai.lat) or pd.isna(r.lat):
            return float("nan")
        return haversine_m(ai.lat, ai.lon, r.lat, r.lon)

    by_nk_ak = h.groupby(["nk", "ak"]).암호화요양기호.apply(list).to_dict()
    by_nk_gu = h.groupby(["nk", "gu"]).암호화요양기호.apply(list).to_dict()
    by_ak = h.groupby("ak").암호화요양기호.apply(list).to_dict()
    cell = lambda lat, lon: (int(lat // 0.002), int(lon // 0.002))
    grid = {}
    for hid, la, lo in zip(h.암호화요양기호, h.lat, h.lon):
        if pd.notna(la):
            grid.setdefault(cell(la, lo), []).append(hid)

    def best(ai, cands, method, max_d=None, core=None):
        scored = []
        for hid in cands:
            if hid in used:
                continue
            d, s = dist(ai, hid), sim(ai.nk, hr.loc[hid].nk)
            if max_d is not None and not (d <= max_d):
                continue
            if core is not None and not core_ok(ai.nk, hr.loc[hid].nk, strict=(core == "strict")):
                continue
            scored.append((-s, d if d == d else 1e9, hid, d, s))
        if scored:
            _, _, hid, d, s = min(scored)
            used.add(hid)
            out[ai.hpid] = (hid, method, d, s)
            return True
        return False

    rows = list(a.itertuples(index=False))
    for ai in rows:                                    # 1. 이름+도로명주소 일치
        best(ai, by_nk_ak.get((ai.nk, ai.ak), []), "1_이름+주소")
    for ai in rows:                                    # 2. 이름 일치 + 같은 구 + 300m 이내
        if ai.hpid not in out:
            best(ai, by_nk_gu.get((ai.nk, ai.gu), []), "2_이름+구+300m", max_d=300)
    for ai in rows:                                    # 2b. 이름 일치 + 같은 구에 그 이름이 1곳뿐 (이전 등으로 주소·좌표가 달라도)
        if ai.hpid not in out:
            c = by_nk_gu.get((ai.nk, ai.gu), [])
            if len(c) == 1:
                best(ai, c, "2b_이름+구(유일)")
    for ai in rows:                                    # 3. 도로명주소 일치 + 고유 이름 부분 포함/유사(≥0.8)
        if ai.hpid not in out and ai.ak:
            best(ai, by_ak.get(ai.ak, []), "3_주소+고유이름", core="loose")
    for ai in rows:                                    # 4. 150m 이내 + 고유 이름 부분 완전 일치
        if ai.hpid not in out and pd.notna(ai.lat):
            c = cell(ai.lat, ai.lon)
            cands = [hid for dx in (-1, 0, 1) for dy in (-1, 0, 1) for hid in grid.get((c[0] + dx, c[1] + dy), [])]
            best(ai, cands, "4_좌표150m+고유이름", max_d=150, core="strict")
    res = pd.DataFrame([(k, *v) for k, v in out.items()], columns=["hpid", "암호화요양기호", "hira_match", "hira_dist_m", "hira_name_sim"])
    res["hira_dist_m"] = res.hira_dist_m.round(0)
    res["hira_name_sim"] = res.hira_name_sim.round(2)
    return res


# ---------------------------------------------------------------- 심평원 세부정보: 휴진 안내 해석
_CLOSED_EXACT = {"휴진", "전부휴진", "종일휴진", "휴무", "진부휴진", "전부휴무", "종일휴무"}   # '진부휴진'은 '전부휴진' 오타
_TIME = re.compile(r"\d{1,2}\s*(시|:)")
HOLIDAY_RULES = [   # (규칙 이름, 판정) — report.md 에 그대로 싣는다. 위에서부터 처음 맞는 규칙 적용
    ("R0 빈칸", "정보없음 (일요일은 진료시간 열로 판단: 시작·종료 모두 있고 종료≠0 이면 진료, 아니면 정보없음)"),
    ("R1 소아청소년과(소아과)만 휴진이라고 적힘 (예: '소아청소년과 휴진', '소아과는 공휴일 휴진')", "휴진"),
    ("R2 격주·특정 주·'혹은'·'때때로'·대체공휴일만 언급 (예: '홀수 일요일 휴진', '2.4주 일요일 휴무', '오전진료 혹은 휴진', "
     "'대체공휴일 정상진료')", "불명확"),
    ("R3 휴진·휴무 단독 표기 (공백 제거 후 '휴진','전부휴진','종일휴진','휴무', 오타 '진부휴진') 또는 '휴진,'으로 시작", "휴진"),
    ("R4 명절 당일 등 특정일만 휴진 (예: '추석당일,설날당일만 휴진', '구정당일, 추석당일')", "진료"),
    ("R5 시각 표기(숫자+'시' 또는 ':') 또는 '진료'·'근무' 포함 (예: '9:00~13:00 진료', '오후 1시 이후 휴진')", "진료"),
    ("R6 그 밖의 문구 (전화번호 안내 등)", "불명확"),
]


def holiday_text_class(v: str):
    """휴진 안내 문구 → ('진료'|'휴진'|'불명확'|'', 규칙ID). ''는 빈칸."""
    s = re.sub(r"\s", "", str(v))
    if not s:
        return "", "R0"
    if "소아청소년과휴진" in s or re.search(r"소아(청소년)?과는.*휴진", s):
        return "휴진", "R1"
    if re.search(r"격주|짝수|홀수|\d\.\d주|둘째|넷째|혹은|때때로|대체공휴일", s):
        return "불명확", "R2"
    if s in _CLOSED_EXACT or s.startswith("휴진,"):
        return "휴진", "R3"
    if "당일" in s and not _TIME.search(s):
        return "진료", "R4"
    if _TIME.search(s) or "진료" in s or "근무" in s:
        return "진료", "R5"
    return "불명확", "R6"


def hira_holiday(det: pd.DataFrame) -> pd.DataFrame:
    """세부정보 → 기관별 일요일·공휴일 판정(진료/휴진/불명확/정보없음)과 근거."""
    d = det[["암호화요양기호", "휴진안내_일요일", "휴진안내_공휴일", "진료시작시간_일요일", "진료종료시간_일요일"]].copy()
    sun = d.휴진안내_일요일.map(holiday_text_class)
    hol = d.휴진안내_공휴일.map(holiday_text_class)
    d["sun_text_cls"], d["sun_rule"] = sun.str[0], sun.str[1]
    d["hol_text_cls"], d["hol_rule"] = hol.str[0], hol.str[1]
    st, en = d.진료시작시간_일요일.str.strip(), d.진료종료시간_일요일.str.strip()
    d["sun_time_open"] = (st != "") & (en != "") & (en != "0")
    d["sun_time_any"] = (st != "") | (en != "")
    # 일요일: 문구가 결정적이면 문구, 빈칸이면 진료시간 열
    d["sun_hira"] = d.sun_text_cls
    blank = d.sun_text_cls == ""
    d.loc[blank & d.sun_time_open, "sun_hira"] = "진료"
    d.loc[blank & ~d.sun_time_open, "sun_hira"] = "정보없음"
    d.loc[blank & d.sun_time_open, "sun_rule"] = "R0→진료시간"
    d["hol_hira"] = d.hol_text_cls.replace("", "정보없음")
    return d


def tier_stage(fac_p: pd.DataFrame, raw: dict, ymd: str) -> list:
    """심평원 매칭 → peds_tier 파일·전화 표본 저장, report.md 에 넣을 줄 반환."""
    if HIRA_DIR is None:
        return ["## 2-2. 공급 단계(peds_tier)", "- 심평원 폴더가 없어 생략\n"]
    h, ref_label, base_name = load_hira()
    mt = match_hira(fac_p, h)
    t = fac_p.merge(mt, on="hpid", how="left").merge(
        h[["암호화요양기호", "요양기관명", "종별코드명", "주소", "전화번호", "개설일자", "총의사수", "peds_sdr_cnt", "has_peds_dept"]],
        on="암호화요양기호", how="left")
    t["dr_tot_cnt"] = pd.to_numeric(t.총의사수, errors="coerce").astype("Int64")
    t["peds_sdr_cnt"] = t.peds_sdr_cnt.astype("Int64")
    t["open_date"] = t.개설일자.fillna("")
    core = t.peds_sdr_cnt.fillna(0) >= 1
    t["peds_tier"] = ""
    t.loc[(t.is_peds == 1) & ~core, "peds_tier"] = "broad"
    t.loc[core, "peds_tier"] = "core"
    t["hira_match"] = t.hira_match.fillna("")

    # --- 일요일·공휴일 운영: API vs 심평원 세부정보 (민감도 분석용 열)
    det = pd.read_csv(next(HIRA_DIR.glob("4.의료기관별상세정보서비스_02_세부정보*.csv")), encoding="cp949",
                      dtype=str, keep_default_na=False)
    hh = hira_holiday(det)
    t = t.merge(hh, on="암호화요양기호", how="left")
    t["sun"] = (t.dutyTime7s != "") | (t.dutyTime7c != "")
    t["hol"] = (t.dutyTime8s != "") | (t.dutyTime8c != "")
    t["sun_open_api"] = t.sun.astype(int)
    t["hol_open_api"] = t.hol.astype(int)
    to01 = {"진료": "1", "휴진": "0"}            # 불명확·정보없음·세부정보에 없음 → 빈칸
    t["sun_open_hira"] = t.sun_hira.map(to01).fillna("")
    t["hol_open_hira"] = t.hol_hira.map(to01).fillna("")
    t["in_hira_detail"] = t.sun_hira.notna()

    out_cols = INFO[:5] + ["group"] + INFO[5:] + TCOLS + ["is_peds", "peds_sdr_cnt", "dr_tot_cnt", "open_date",
                                                          "peds_tier", "sun_open_api", "sun_open_hira", "hol_open_api",
                                                          "hol_open_hira", "암호화요양기호", "hira_match", "hira_dist_m",
                                                          "hira_name_sim"]
    t[out_cols].rename(columns={"암호화요양기호": "hira_ykiho"}).to_csv(
        HERE / f"api_facilities_seoul_{ymd}_peds_tier.csv", index=False, encoding="utf-8-sig")

    # 매칭 실패 목록 (+ 같은 구에서 이름이 가장 비슷한 심평원 후보, 참고용)
    fail = t[t.hira_match == ""][["hpid", "dutyName", "group", "is_peds", "dutyAddr"]].copy()
    unused = h[~h.암호화요양기호.isin(mt.암호화요양기호)]
    hints = []
    for r in fail.itertuples(index=False):
        g = unused[unused.gu == gu_of(r.dutyAddr)]
        if len(g):
            sc = g.nk.map(lambda x: sim(name_key(r.dutyName), x))
            i = sc.idxmax()
            hints.append((g.loc[i, "요양기관명"], g.loc[i, "주소"], round(sc[i], 2)))
        else:
            hints.append(("", "", None))
    fail[["참고_가장비슷한_심평원기관", "참고_주소", "참고_이름유사도"]] = pd.DataFrame(hints, index=fail.index)
    fail.to_csv(HERE / "hira_unmatched.csv", index=False, encoding="utf-8-sig")
    unused[["암호화요양기호", "요양기관명", "종별코드명", "주소", "peds_sdr_cnt"]] \
        .to_csv(HERE / "hira_only_seoul.csv", index=False, encoding="utf-8-sig")

    # 집계
    rate = t.groupby("group").agg(기관수=("hpid", "size"), 매칭=("hira_match", lambda x: int((x != "").sum())))
    rate["매칭률(%)"] = (100 * rate.매칭 / rate.기관수).round(1)
    rate = rate.reset_index()
    by_method = t[t.hira_match != ""].groupby(["group", "hira_match"]).size().unstack(fill_value=0).reset_index()
    kind_x = t[t.hira_match != ""].groupby(["group", "종별코드명"]).size().reset_index(name="n")
    tiers = t[t.peds_tier != ""].groupby(["group", "peds_tier"]).agg(
        기관수=("hpid", "size"), 일요일진료=("sun", "sum"), 공휴일진료=("hol", "sum"),
        일또는공휴일=("sun", lambda x: int((x | t.loc[x.index, "hol"]).sum())),
        심평원미매칭=("hira_match", lambda x: int((x == "").sum()))).reset_index()
    tiers["일요일진료(%)"] = (100 * tiers.일요일진료 / tiers.기관수).round(1)
    tiers["공휴일진료(%)"] = (100 * tiers.공휴일진료 / tiers.기관수).round(1)
    m_ = t[t.hira_match != ""]
    cross = pd.crosstab(m_.group + "/is_peds=" + m_.is_peds.astype(str),
                        (m_.peds_sdr_cnt >= 1).map({True: "전문의≥1", False: "전문의 0"})).reset_index()
    cross.columns.name = None
    cross = cross.rename(columns={cross.columns[0]: "group/is_peds"})

    # --- core 의원: 두 출처 교차 검증
    cc = t[(t.group == "의원") & (t.peds_tier == "core")].copy()
    cd = cc[cc.in_hira_detail]
    api_lab = {True: "API 진료", False: "API 휴진"}
    xt_rows = []
    for day, a, hcol in (("일요일", "sun", "sun_hira"), ("공휴일", "hol", "hol_hira")):
        ct = pd.crosstab(cd[a].map(api_lab), cd[hcol]).reindex(columns=["진료", "휴진", "불명확", "정보없음"], fill_value=0)
        for idx, r in ct.iterrows():
            xt_rows.append({"day": day, "API": idx, **{f"심평원 {k}": int(v) for k, v in r.items()}})
    xt = pd.DataFrame(xt_rows)
    agree = []
    for day, a, hc in (("일요일", "sun", "sun_open_hira"), ("공휴일", "hol", "hol_open_hira")):
        dec = cd[cd[hc] != ""]
        same = (dec[a].astype(int).astype(str) == dec[hc])
        agree.append({"day": day, "세부정보 포함": len(cd), "심평원 판정 가능(진료/휴진)": len(dec),
                      "일치": int(same.sum()), "불일치": int((~same).sum()),
                      "일치율(%)": round(100 * same.mean(), 1) if len(dec) else None,
                      "API진료&심평원휴진": int(((dec[a]) & (dec[hc] == "0")).sum()),
                      "API휴진&심평원진료": int(((~dec[a]) & (dec[hc] == "1")).sum())})
    agree = pd.DataFrame(agree)
    # 규칙별 건수 (core 의원 세부정보 포함분)
    rule_cnt = pd.concat([cd.sun_rule.value_counts().rename("일요일"), cd.hol_rule.value_counts().rename("공휴일")],
                         axis=1).fillna(0).astype(int).sort_index().reset_index().rename(columns={"index": "규칙"})
    # 불일치 목록 (진료/휴진이 서로 반대인 경우만; 불명확·정보없음은 제외)
    conf = []
    for day, a, hc, txt, rule in (("일요일", "sun", "sun_open_hira", "휴진안내_일요일", "sun_rule"),
                                  ("공휴일", "hol", "hol_open_hira", "휴진안내_공휴일", "hol_rule")):
        k = 7 if day == "일요일" else 8
        x = cd[(cd[hc] != "") & (cd[a].astype(int).astype(str) != cd[hc])]
        conf.append(pd.DataFrame({
            "hpid": x.hpid, "기관명": x.dutyName, "자치구": x.dutyAddr.map(gu_of), "day": day,
            "API": x[a].map({True: "진료", False: "휴진"}),
            "API_시간": (x[f"dutyTime{k}s"] + "~" + x[f"dutyTime{k}c"]).where(x[a], ""),
            "심평원": x[hc].map({"1": "진료", "0": "휴진"}), "심평원_휴진안내": x[txt], "적용규칙": x[rule],
            "심평원_일요일진료시간": (x.진료시작시간_일요일 + "~" + x.진료종료시간_일요일) if day == "일요일" else "",
            "peds_sdr_cnt": x.peds_sdr_cnt}))
    conf = pd.concat(conf)
    conf.to_csv(HERE / "holiday_conflict.csv", index=False, encoding="utf-8-sig")
    # 민감도: core 의원 진료 기관 수 (API 기준 / 낙관 / 보수). 심평원 판정 없는 기관은 API 값 사용
    sens = []
    for day, a, hc in (("일요일", "sun", "sun_open_hira"), ("공휴일", "hol", "hol_open_hira")):
        api_ = cc[a]
        hira1, hira0 = cc[hc] == "1", cc[hc] == "0"
        sens.append({"day": day, "core 의원": len(cc), "기본(API)": int(api_.sum()),
                     "낙관(둘 중 하나라도 진료)": int((api_ | hira1).sum()),
                     "보수(둘 다 진료, 심평원 판정 없으면 API)": int((api_ & ~hira0).sum())})
    sens = pd.DataFrame(sens)
    # 평일 종료시각 비교 (core 의원, 세부정보 포함, 양쪽 값 있음)
    wd_name = {1: "월요일", 2: "화요일", 3: "수요일", 4: "목요일", 5: "금요일"}
    cdd = cd.merge(det[["암호화요양기호"] + [f"진료종료시간_{v}" for v in wd_name.values()]], on="암호화요양기호", how="left")
    wd = []
    for k, nm in wd_name.items():
        hv = cdd[f"진료종료시간_{nm}"].fillna("").str.strip().map(norm_t)
        av = cdd[f"dutyTime{k}c"]
        both = (hv != "") & (hv != "0000") & (av != "")
        wd.append({"요일": nm[0], "양쪽 값 있음": int(both.sum()), "종료시각 일치": int((both & (hv == av)).sum()),
                   "일치율(%)": round(100 * (both & (hv == av)).sum() / both.sum(), 1) if both.sum() else None})
    wd = pd.DataFrame(wd)
    # 심평원에만 있는 기관 중 소아청소년과 전문의 ≥1
    hp_only = unused[unused.peds_sdr_cnt >= 1][["요양기관명", "종별코드명", "주소", "peds_sdr_cnt"]]

    return [
        "## 2-2. 공급 단계(peds_tier): 심평원 병원정보서비스 매칭",
        f"- 심평원 자료: 건강보험심사평가원_전국 병의원 및 약국 현황(공공데이터포털 15051059), 파일 `{base_name}`, "
        f"**기준 {ref_label}** (폴더명 {HIRA_DIR.name})",
        f"- 비교 후보: 심평원 서울 {', '.join(sorted(HIRA_CAND))} {len(h)}곳. 연결 키 암호화요양기호(파일 1·5 공통)",
        "- 소아청소년과 전문의 수 = 5.진료과목정보의 진료과목코드 11(소아청소년과) 행의 '과목별 전문의수' (행 없으면 0)",
        "- 매칭 순서(1:1, 먼저 맺어진 심평원 기관은 다시 쓰지 않음). 이름은 공백·괄호·법인 표기를 지운 뒤 비교, "
        "도로명주소는 '구|도로명|건물번호'만 비교",
        "  1. 이름+도로명주소 일치 → 2. 이름 일치+같은 구+300m 이내 → 2b. 이름 일치+같은 구에 그 이름 1곳뿐(이전 추정, 거리 무관) → "
        "3. 도로명주소 일치+고유 이름 부분(과목명·'의원' 등 제거) 포함 또는 유사도≥0.8 → 4. 좌표 150m 이내+고유 이름 부분 완전 일치",
        "  - 고유 이름 부분이 2글자 미만이면 고유 이름 완전 일치 + 진료과목 일치(소아과=소아청소년과 등 옛 이름 통일)일 때만 인정. "
        "같은 건물의 다른 의원을 잘못 짝짓지 않기 위해 전체 이름 유사도만으로는 짝짓지 않음",
        "", "### 매칭률", md_table(rate), "", "### 매칭 방법별", md_table(by_method), "",
        "### 매칭된 심평원 종별", md_table(kind_x), "",
        f"- 매칭 실패 {int((t.hira_match == '').sum())}곳 → hira_unmatched.csv (참고용으로 같은 구의 가장 비슷한 이름 후보 함께 표시)",
        f"- 심평원 후보 중 API 어느 기관과도 짝이 없는 곳 {len(unused)}곳 → hira_only_seoul.csv",
        "", "### peds_tier 별 기관 수와 일요일·공휴일 진료 (API 기준)",
        "- core: 소아청소년과 전문의 1명 이상 / broad: is_peds=1(D002) 이지만 core 아님(심평원 미매칭 포함)",
        md_table(tiers), "",
        "### 매칭 기관: is_peds(D002) × 소아청소년과 전문의 유무", md_table(cross), "",
        f"- 심평원에만 있는 서울 기관(hira_only_seoul.csv) 중 소아청소년과 전문의 1명 이상: **{len(hp_only)}곳** "
        f"{hp_only.종별코드명.value_counts().to_dict()} — API 공급 기준 파일에 없어 운영시간을 알 수 없으므로 공급에서 빠짐",
        md_table(hp_only), "",
        f"- 결과 파일: api_facilities_seoul_{ymd}_peds_tier.csv\n",
        "## 2-3. core 의원 일요일·공휴일 운영: 두 공공 출처 교차 검증 (국립중앙의료원 API × 심평원 세부정보)",
        f"- 심평원 4.의료기관별상세정보서비스_02_세부정보({len(det)}곳, 전국)에 포함된 core 의원: "
        f"**{len(cd)}곳 / {len(cc)}곳 ({round(100 * len(cd) / len(cc), 1)}%)**. 나머지는 심평원 열을 빈칸으로 둠",
        "- 심평원 판정 근거: 휴진안내_일요일, 휴진안내_공휴일(자유 텍스트), 진료시작/종료시간_일요일(공휴일 시간 열은 없음)",
        "", "### 휴진 안내 해석 규칙 (위에서부터 처음 맞는 규칙 적용, 공백 제거 후 판정)",
        md_table(pd.DataFrame(HOLIDAY_RULES, columns=["규칙", "판정"])), "",
        "- 일요일은 문구가 결정적(진료/휴진/불명확)이면 문구를 따르고, 문구가 빈칸일 때만 진료시간 열을 씀",
        "- 판정이 '불명확'·'정보없음'이면 sun_open_hira / hol_open_hira 를 빈칸으로 둠",
        "", "### 규칙별 적용 건수 (core 의원, 세부정보 포함분)", md_table(rule_cnt), "",
        "### 교차표 (core 의원, 세부정보 포함분)", md_table(xt), "",
        "### 일치율 (심평원이 진료/휴진으로 판정된 기관만)", md_table(agree), "",
        f"- 서로 반대인 기관 {len(conf)}행 → holiday_conflict.csv",
        "", "### 민감도: core 의원 중 진료 기관 수", md_table(sens), "",
        "- 낙관: API 또는 심평원 중 하나라도 진료면 진료 / 보수: API 진료이면서 심평원이 휴진으로 판정하지 않은 경우만 진료"
        "(심평원 판정이 없으면 API 값을 그대로 씀)",
        "", "### 평일 종료시각 일치율 (core 의원, 세부정보 포함, 양쪽 값 있음)", md_table(wd), "",
        "- 심평원 진료시간은 '900'처럼 세 자리일 수 있어 네 자리로 맞춘 뒤 비교\n",
    ]


def year_dist(s: pd.Series) -> dict:
    return {("NA" if pd.isna(k) else int(k)): int(v) for k, v in s.value_counts(dropna=False).sort_index().items()}


# ---------------------------------------------------------------- compare
def compare():
    raw = fetch_everything()

    calls = [json.loads(l) for l in CALL_LOG.read_text(encoding="utf-8").splitlines()] if CALL_LOG.exists() else []
    ok_dates = sorted({c["time"][:10] for c in calls if c["resultCode"] == "00"})
    ymd = ok_dates[-1].replace("-", "") if ok_dates else datetime.now().strftime("%Y%m%d")

    # --- 산출물: API 원본(의원) / 전체 시설(정규화) / QT 목록
    api_df(raw["clinic"])[INFO + TCOLS].to_csv(HERE / f"api_clinic_seoul_{ymd}.csv", index=False, encoding="utf-8-sig")
    fac = api_df(raw["clinic"] + raw["hosp"], normalize=True)
    fac.insert(5, "group", fac.dutyDiv.map(DIV_GROUP))
    fac[INFO[:5] + ["group"] + INFO[5:] + TCOLS].to_csv(HERE / f"api_facilities_seoul_{ymd}.csv",
                                                         index=False, encoding="utf-8-sig")
    # --- 소아청소년과(D002) 표시
    peds_ids = {i["hpid"] for i in raw["peds_clinic"] + raw["peds_hosp"]}
    fac_p = fac.copy()
    fac_p["is_peds"] = fac_p.hpid.isin(peds_ids).astype(int)
    fac_p[INFO[:5] + ["group"] + INFO[5:] + TCOLS + ["is_peds"]].to_csv(
        HERE / f"api_facilities_seoul_{ymd}_peds.csv", index=False, encoding="utf-8-sig")
    peds_not_in_fac = peds_ids - set(fac.hpid)

    sun = api_df(raw["sun"])[["hpid", "dutyName", "dutyDivNam"]]
    hol = api_df(raw["hol"])[["hpid", "dutyName", "dutyDivNam"]]
    sun.to_csv(HERE / "api_open_sunday.csv", index=False, encoding="utf-8-sig")
    hol.to_csv(HERE / "api_open_holiday.csv", index=False, encoding="utf-8-sig")
    sun_ids, hol_ids = set(sun.hpid), set(hol.hpid)

    # --- 내부 일관성: QT 목록 vs 전체 조회의 태그 존재
    consist = []
    for k, ids in [(7, sun_ids), (8, hol_ids)]:
        tags = tag_set(raw["clinic"], k)
        consist.append({"day": DAY_NAME[k], "QT 조회 hpid 수": len(ids), "전체조회 태그 존재 hpid 수": len(tags),
                        "교집합": len(ids & tags), "QT에만": len(ids - tags), "태그에만": len(tags - ids),
                        "집합일치": ids == tags})
    consist = pd.DataFrame(consist)
    consist.to_csv(HERE / "consistency_qt_vs_tags.csv", index=False, encoding="utf-8-sig")

    # --- 서울 파일
    seoul = load_seoul()
    seoul_cmp = seoul[seoul.dutydiv.isin(DIV_GROUP)].copy()            # A/B/C 만 비교 대상
    seoul_cmp["group"] = seoul_cmp.dutydiv.map(DIV_GROUP)
    api_ids, seoul_all_ids, seoul_cmp_ids = set(fac.hpid), set(seoul.hpid), set(seoul_cmp.hpid)

    # --- 기관 수 차이
    s_only = seoul_cmp[~seoul_cmp.hpid.isin(api_ids)]
    s_only[["hpid", "dutyname", "dutydiv", "dutydivnam", "group", "dutyaddr", "work_dttm", "work_year"]] \
        .to_csv(HERE / "seoul_only_hpid.csv", index=False, encoding="utf-8-sig")
    a_only = fac[~fac.hpid.isin(seoul_cmp_ids)].copy()
    a_only["서울파일_다른분류로존재"] = a_only.hpid.map(seoul.drop_duplicates("hpid").set_index("hpid").dutydivnam)
    a_only[["hpid", "dutyName", "dutyDiv", "dutyDivNam", "group", "dutyAddr", "서울파일_다른분류로존재"]] \
        .to_csv(HERE / "api_only_hpid.csv", index=False, encoding="utf-8-sig")

    # --- 매칭
    m = fac.drop_duplicates("hpid").merge(seoul.drop_duplicates("hpid"), on="hpid", how="inner")
    m["peds_name"] = m.dutyName.str.contains("소아", na=False) | m.dutyname.str.contains("소아", na=False)
    m["api_qt7"] = m.hpid.isin(sun_ids)
    m["api_qt8"] = m.hpid.isin(hol_ids)
    m["div_same"] = m.dutyDiv == m.dutydiv
    m["is_peds"] = m.hpid.isin(peds_ids)
    cl = m[m.group == "의원"]
    hp = m[m.group == "병원급"]
    scopes = {"의원(a) 전체": cl, "의원(b) 기관명'소아'": cl[cl.peds_name], "의원(b') D002": cl[cl.is_peds],
              "병원급(A·B)": hp, "병원급 D002": hp[hp.is_peds]}

    # --- 기관명 '소아' vs D002 겹침 (API 전체 기준, 그룹별)
    fac_p["peds_name"] = fac_p.dutyName.str.contains("소아", na=False)
    ov_rows, ov_list = [], []
    for g in ("의원", "병원급"):
        d = fac_p[fac_p.group == g]
        n, p = d.peds_name, d.is_peds == 1
        ov_rows.append({"group": g, "기관수": len(d), "기관명'소아'": int(n.sum()), "D002": int(p.sum()),
                        "둘다": int((n & p).sum()), "이름에만": int((n & ~p).sum()), "D002에만": int((~n & p).sum()),
                        "D002 중 이름'소아' 비율(%)": round(100 * (n & p).sum() / p.sum(), 1) if p.sum() else None})
        for lab, sel in (("이름에만", n & ~p), ("D002에만", ~n & p)):
            ov_list.append(d[sel][["hpid", "dutyName", "group", "dutyAddr"]].assign(구분=lab))
    overlap = pd.DataFrame(ov_rows)
    overlap.to_csv(HERE / "peds_overlap.csv", index=False, encoding="utf-8-sig")
    ov_list = pd.concat(ov_list)
    ov_list.to_csv(HERE / "peds_overlap_list.csv", index=False, encoding="utf-8-sig")

    by_day = pd.concat([crosstab_by_day(d, s) for s, d in scopes.items()])
    by_day.to_csv(HERE / "compare_by_day.csv", index=False, encoding="utf-8-sig")

    # --- QT 목록 대조 (의원)
    qt_rows = []
    for scope in ("의원(a) 전체", "의원(b) 기관명'소아'", "의원(b') D002"):
        d = scopes[scope]
        for k, flag in [(7, "api_qt7"), (8, "api_qt8")]:
            sp, ap = presence(d, k)
            f = d[flag]
            qt_rows.append({"scope": scope, "day": DAY_NAME[k],
                            "API시간있음&QT포함": int((ap & f).sum()), "API시간있음&QT미포함": int((ap & ~f).sum()),
                            "API시간없음&QT포함": int((~ap & f).sum()),
                            "서울값있음&QT포함": int((sp & f).sum()), "서울값있음&QT미포함": int((sp & ~f).sum())})
    qt_tab = pd.DataFrame(qt_rows)
    qt_tab.to_csv(HERE / "compare_qt_list.csv", index=False, encoding="utf-8-sig")

    # --- 일·공휴일 불일치 목록
    mm = []
    for k in (7, 8):
        ss, sc, as_, ac = m[f"t{k}s"], m[f"t{k}c"], m[f"dutyTime{k}s"], m[f"dutyTime{k}c"]
        sp, ap = presence(m, k)
        kind = pd.Series("", index=m.index)
        kind[sp & ~ap] = "서울있음_API없음"
        kind[~sp & ap] = "서울없음_API있음"
        kind[sp & ap & ((ss != as_) | (sc != ac))] = "시각불일치"
        same_wd = sp.copy()
        for d in range(1, 6):
            same_wd &= (m[f"t{d}s"] == ss) & (m[f"t{d}c"] == sc)
        qt = m["api_qt7" if k == 7 else "api_qt8"].where(m.group == "의원")
        mm.append(pd.DataFrame({
            "hpid": m.hpid, "기관명": m.dutyName, "group": m.group, "소아(기관명)": m.peds_name,
            "day": DAY_NAME[k], "유형": kind, "서울_s": ss, "서울_c": sc, "API_s": as_, "API_c": ac,
            "API_QT목록포함(의원만)": qt, "서울_평일(월~금)과같은값": same_wd,
            "서울_토요일과같은값": sp & (m.t6s == ss) & (m.t6c == sc),
            "서울_work_dttm": m.work_dttm})[kind != ""])
    mis = pd.concat(mm)
    mis.to_csv(HERE / "mismatches_sun_holiday.csv", index=False, encoding="utf-8-sig")

    # --- 서울 파일 휴일 값 모양 (채움 패턴)
    pat = []
    for scope, d in scopes.items():
        for k in (7, 8):
            sp, ap = presence(d, k)
            same_wd = sp.copy()
            for dd in range(1, 6):
                same_wd &= (d[f"t{dd}s"] == d[f"t{k}s"]) & (d[f"t{dd}c"] == d[f"t{k}c"])
            same_sat = sp & (d.t6s == d[f"t{k}s"]) & (d.t6c == d[f"t{k}c"])
            pat.append({"scope": scope, "day": DAY_NAME[k], "서울값있음": int(sp.sum()),
                        "그중 평일(월~금)과 모두같음": int(same_wd.sum()), "그중 토요일과같음": int(same_sat.sum()),
                        "서울있음&API없음": int((sp & ~ap).sum()),
                        "서울있음&API없음 중 토요일과같음": int((sp & ~ap & same_sat).sum())})
    pat = pd.DataFrame(pat)
    pat.to_csv(HERE / "seoul_holiday_value_pattern.csv", index=False, encoding="utf-8-sig")

    # --- work_dttm 연도 vs 휴일 불일치 (의원)
    sp7, ap7 = presence(cl, 7)
    wy = pd.DataFrame({"work_year": cl.work_year, "seoulY": sp7, "seoulY_apiN": sp7 & ~ap7}) \
        .groupby("work_year", dropna=False).agg(n=("seoulY", "size"), 서울일요일값있음=("seoulY", "sum"),
                                                 서울있음_API없음=("seoulY_apiN", "sum")).reset_index()
    wy["비율(%)"] = (100 * wy["서울있음_API없음"] / wy["서울일요일값있음"]).round(1)

    # --- 이상값
    an = pd.concat([
        anomaly_table(fac, "dutyTime{}s", "dutyTime{}c", "API 의원+병원급"),
        anomaly_table(seoul_cmp, "t{}s", "t{}c", "서울파일 A·B·C 전체"),
    ]).fillna(0)
    num = [c for c in an.columns if c not in ("source", "day_name")]
    an[num] = an[num].astype(int)
    an.to_csv(HERE / "anomalies.csv", index=False, encoding="utf-8-sig")
    pd.concat([anomaly_examples(fac, "dutyTime{}s", "dutyTime{}c", "API", "dutyName"),
               anomaly_examples(seoul_cmp, "t{}s", "t{}c", "서울파일", "dutyname")]) \
        .to_csv(HERE / "anomalies_detail.csv", index=False, encoding="utf-8-sig")

    # --- 서울 파일 일·공휴일 24시간 표기 vs API
    h24 = []
    for scope, d in scopes.items():
        for k in (7, 8):
            is24 = (d[f"t{k}s"] == "0000") & d[f"t{k}c"].isin(["2359", "2400"])
            sp, ap = presence(d, k)
            h24.append({"scope": scope, "day": DAY_NAME[k], "서울 24시간 표기": int(is24.sum()),
                        "그중 API 시간 있음": int((is24 & ap).sum()), "그중 API 시간 없음": int((is24 & ~ap).sum()),
                        "그중 API도 24시간": int((is24 & (d[f"dutyTime{k}s"] == "0000")).sum())})
    h24 = pd.DataFrame(h24)

    latest = m.work_dttm.dt.normalize().max()
    stats = dict(
        latest_work=str(latest.date()) if pd.notna(latest) else None,
        matched_on_latest=int((m.work_dttm.dt.normalize() == latest).sum()),
        s_only_on_latest=int((s_only.work_dttm.dt.normalize() == latest).sum()),
        s_only_max=str(s_only.work_dttm.max()),
        calls=calls, ok_dates=ok_dates, ymd=ymd,
        n_peds_clinic=len(raw["peds_clinic"]), n_peds_hosp=len(raw["peds_hosp"]),
        peds_not_in_fac=len(peds_not_in_fac), overlap=overlap, ov_list=ov_list,
        n_clinic=len(raw["clinic"]), n_hosp=len(raw["hosp"]), n_fac=len(fac), dup_fac=int(fac.hpid.duplicated().sum()),
        fac_div=fac.dutyDivNam.value_counts().to_dict(),
        n_sun=len(sun_ids), n_hol=len(hol_ids),
        n_seoul=len(seoul), dup_seoul=int(seoul.hpid.duplicated().sum()),
        seoul_div=seoul_cmp.dutydivnam.value_counts().to_dict(), n_seoul_cmp=len(seoul_cmp),
        n_matched=len(m), matched_by_group=m.group.value_counts().to_dict(), n_peds=int(cl.peds_name.sum()),
        div_diff=int((~m.div_same).sum()),
        s_only=len(s_only), s_only_by_group=s_only.group.value_counts().to_dict(),
        s_only_year=year_dist(s_only.work_year), matched_year=year_dist(m.work_year),
        a_only=len(a_only), a_only_by_group=a_only.group.value_counts().to_dict(),
        a_only_other_div=int(a_only["서울파일_다른분류로존재"].notna().sum()),
        a_only_absent=int(a_only["서울파일_다른분류로존재"].isna().sum()),
    )
    json.dump({k: v for k, v in stats.items() if k not in ("calls", "overlap", "ov_list")} | {"n_calls": len(calls)},
              open(HERE / "summary.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
    stats["tier_md"] = tier_stage(fac_p, raw, ymd)
    write_report(by_day, qt_tab, consist, pat, h24, an, mis, stats)
    print("완료: report.md 및 CSV 저장")


# ---------------------------------------------------------------- report
def md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join("" if pd.isna(v) else str(v) for v in r.values) + " |")
    return "\n".join(lines)


NOTES = HERE / "report_notes.md"   # 판단·처리규칙·한계 서술(사람이 쓴 문장). 있으면 report.md 끝에 붙인다.


def write_report(by_day, qt_tab, consist, pat, h24, an, mis, s):
    calls = s["calls"]
    ok = [c for c in calls if c["resultCode"] == "00"]
    key_lines = []
    for scope in by_day.scope.unique():
        b = by_day[by_day.scope == scope].set_index("day")
        wd = b.loc[1:5, "seoulY_apiN_pct_of_seoulY"]
        for k in (7, 8):
            sy = b.loc[k, "seoulY_apiY"] + b.loc[k, "seoulY_apiN"]
            key_lines.append(f"- {scope} / {DAY_NAME[k]}: 서울 값 있음 {sy}곳 중 API 없음 {b.loc[k, 'seoulY_apiN']}곳 "
                             f"→ **{b.loc[k, 'seoulY_apiN_pct_of_seoulY']}%** (같은 지표 평일 월~금: {wd.min()}~{wd.max()}%)")
    show = ["scope", "day_name", "seoulY_apiY", "seoulY_apiN", "seoulN_apiY", "seoulN_apiN",
            "seoulY_apiN_pct_of_seoulY", "start_match_pct", "end_match_pct", "both_match_pct"]
    out = [
        "# 서울 파일 일요일·공휴일 진료시간 검증 (국립중앙의료원 API 대조)\n",
        f"nmc_check.py 자동 생성 ({datetime.now():%Y-%m-%d %H:%M}). 1~4·6절 수치는 모두 코드 계산값.\n",
        "## 1. 호출 수와 조회 기준일",
        f"- 네트워크 호출 기록(재시도·실패 포함) {len(calls)}회, 그중 성공(resultCode 00) {len(ok)}회",
        f"- 실패 호출: {[(c['time'], c['resultCode']) for c in calls if c['resultCode'] != '00']}",
        f"- 조회 기준일(성공 호출 날짜): {s['ok_dates']}",
        f"- 오퍼레이션 {OP_LIST}, Q0={SIDO}, numOfRows={NUM_ROWS}",
        f"  - 의원 QZ=C: QT 없음 / QT=7(일) / QT=8(공휴일)",
        f"  - 병원급 QZ=A(상급종합·종합병원), QZ=B(병원): QT 없음. 요양병원(D) 제외",
        f"  - 소아청소년과 QD={PEDS_CODE}: QZ=C, QZ=A, QZ=B 각각, QT 없음",
        f"- 서울 파일: {SEOUL_JSON.name}\n",
        "## 2. 기관 수",
        f"- API: 의원 {s['n_clinic']}건, 병원급 {s['n_hosp']}건, 합계 {s['n_fac']}건 (hpid 중복 {s['dup_fac']}), 분류명 {s['fac_div']}",
        f"- API QT=7(일요일) 의원 {s['n_sun']}곳, QT=8(공휴일) 의원 {s['n_hol']}곳",
        f"- 서울 파일: 전체 {s['n_seoul']}건(hpid 중복 {s['dup_seoul']}), 비교 대상 A·B·C {s['n_seoul_cmp']}건 {s['seoul_div']}",
        f"- hpid 매칭 {s['n_matched']}곳 {s['matched_by_group']} (분류 코드가 서로 다른 매칭 {s['div_diff']}곳), 의원 중 기관명 '소아' {s['n_peds']}곳",
        f"- 서울 파일에만 있는 hpid(A·B·C 중 API에 없음): **{s['s_only']}곳** {s['s_only_by_group']} → seoul_only_hpid.csv",
        f"  - 그 기관들의 work_dttm 연도 분포: {s['s_only_year']}",
        f"  - 비교용, 매칭 기관의 work_dttm 연도 분포: {s['matched_year']}",
        f"  - 매칭 기관의 최신 작업일 {s['latest_work']}: 매칭 {s['n_matched']}곳 중 {s['matched_on_latest']}곳이 이 날짜, "
        f"서울 파일에만 있는 {s['s_only']}곳 중 이 날짜인 곳 {s['s_only_on_latest']}곳 (최댓값 {s['s_only_max']})",
        f"- API에만 있는 hpid(서울 파일 A·B·C에 없음): **{s['a_only']}곳** {s['a_only_by_group']} → api_only_hpid.csv",
        f"  - 그중 서울 파일에 다른 분류로 있는 곳 {s['a_only_other_div']}곳, 서울 파일에 아예 없는 곳 {s['a_only_absent']}곳\n",
        f"## 2-1. 소아청소년과: 기관명 '소아' 기준 vs 진료과목 D002 기준",
        f"- D002 조회: 의원 {s['n_peds_clinic']}곳, 병원급 {s['n_peds_hosp']}곳. "
        f"D002 hpid 중 공급 기준 파일(QT 없음 전체 조회)에 없는 곳 {s['peds_not_in_fac']}곳",
        f"- 공급 기준 파일에 is_peds 열을 붙여 api_facilities_seoul_{s['ymd']}_peds.csv 로 저장",
        md_table(s["overlap"]), "",
        "- 이름에만: 기관명에 '소아'가 있으나 D002 조회에 없음 / D002에만: D002 조회에 있으나 기관명에 '소아' 없음 "
        "(전체 목록: peds_overlap_list.csv)",
        *[f"- 이름에만 기관({g}): " + (", ".join(x.dutyName.tolist()) if len(x) else "없음")
          for g in ("의원", "병원급")
          for x in [s["ov_list"][(s["ov_list"].구분 == "이름에만") & (s["ov_list"].group == g)]]], "",
        *s.get("tier_md", []),
        "## 3. 요일별 교차표 (값 있음 = 시작·종료 중 하나라도 있음)",
        md_table(by_day[show]), "",
        "- seoulY_apiN_pct_of_seoulY: 서울 파일에 값이 있는 기관 중 API에는 값이 없는 비율(%)",
        "- start/end/both_match_pct: 양쪽 모두 값이 있는 기관 중 시각 일치 비율(%)\n",
        "### 3-1. API 내부 일관성: QT 조회 결과 vs 전체 조회의 요일 태그 (의원)", md_table(consist), "",
        "### 3-2. 매칭 의원의 QT 목록 포함 여부", md_table(qt_tab), "",
        "### 3-3. 서울 파일 휴일 값의 모양", md_table(pat), "",
        "### 3-4. 서울 파일 일·공휴일 24시간 표기(0000~2359/2400) vs API", md_table(h24), "",
        "## 4. 핵심 지표 (일·공휴일, 서울 값 있음 & API 값 없음 비율)", *key_lines,
        f"- 일·공휴일 불일치 행(mismatches_sun_holiday.csv) {len(mis)}행, (group, day, 유형)별 "
        f"{mis.groupby(['group', 'day', '유형']).size().to_dict() if len(mis) else {}}\n",
        "## 6. 이상값 점검 (요일별 건수, 상세는 anomalies_detail.csv)", md_table(an), "",
    ]
    if NOTES.exists():
        out += ["---", NOTES.read_text(encoding="utf-8")]
    (HERE / "report.md").write_text("\n".join(out), encoding="utf-8")


# ---------------------------------------------------------------- main
if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "compare"
    if stage == "probe":
        probe()
    elif stage == "fetch":
        fetch_everything()
    elif stage == "compare":
        compare()
    else:
        raise SystemExit(__doc__)
