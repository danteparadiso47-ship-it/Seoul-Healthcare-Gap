"""6단계: 기관 운영표(긴 형식) supply_hours_long.
한 행 = 기관 × service × day_type × weekday × hour. 키 = hpid+service+day_type+weekday+hour
  day_type: wd(평일, weekday=mon~fri) / sat / sun / hol (weekday = day_type 과 같은 값)
  open      : 국립중앙의료원 API 시간(dutyTime1~8). 태그 없던 요일 0. service=er 는 모두 1(er_assumption)
              v3~: 달빛·안심의원은 API ∪ 서울시 hwpx(2026-11-16) — hwpx 에서만 연 칸은 source=seoul_policy (s06b)
  open_hira : 심평원. 일·공휴일은 sun_open_hira/hol_open_hira(휴진=0, 진료=시각 있으면 그 시각, 없으면 빈 값),
              평일·토요일은 4.세부정보 요일별 진료시간. 정보 없으면 빈 값
판정: hour=h 는 h:00~h:59, 그 60분 중 min_open_minutes(30) 이상 운영하면 1.
시각 → 분: 4자리로 맞춘 뒤 HH*60+MM, 2400=1440.
이상값(API 검증 report.md 6-1절):
  0000~2400·0000~2359  → 24시간(0~1440)
  종료 2400           → 자정 마감(1440)
  종료 >2400          → 자정 넘김. 당일은 1440까지, 넘친 분(종료−2400)은 다음 요일 0시부터로 넘김
  시작>종료, 종료 0000 → 0000 을 2400 으로 읽음
  2359~2400           → 1분 진료: 규칙대로 계산(30분 미만이라 0). 의심값 목록에 남김
  한쪽만 있음·형식 오류 → 시간 미상: 그 요일 open 빈 값
6-1절에 없는 경우(decisions.md):
  시작>종료(종료≠0000), 종료+12시간이 시작보다 늦고 2400 이하 → 12시간제 표기로 보고 종료+1200 (심평원 '900~600' = 09:00~18:00)
  시작>종료, 위에 해당하지 않음 → 자정 넘김으로 보고 종료+1440 과 같이 처리(위 '종료 >2400' 과 같은 방식)
  0~0               → 휴진 표기(0). 심평원 세부정보에서 쓰는 방식
  시작=종료(≠0000)    → 0분(휴진)으로 계산, 의심값 목록
  다음 요일: 월→화 … 금→토, 토→일, 일→월. 공휴일(hol)에서 넘친 분은 버림(다음 날 요일 유형을 알 수 없음)
입력: data/interim/A/s04b_facilities_tier.parquet (er_tier 는 4b단계 값: extended = 응급실 + peds_tier core)
출력: data/processed/<config supply.hours_file>, data/interim/A/s06_time_flags.csv, s06_check_table.csv
"""
import re

import numpy as np
import pandas as pd

from common import INTERIM, PROCESSED, REF, S, inp, norm_t, rel
from point_io import write_parquet

MIN_OPEN = S["hours"]["min_open_minutes"]
H24_END = set(S["hours"]["h24_end_values"])
# API 요일 번호 k → (day_type, weekday)
SLOTS = [(1, "wd", "mon"), (2, "wd", "tue"), (3, "wd", "wed"), (4, "wd", "thu"), (5, "wd", "fri"),
         (6, "sat", "sat"), (7, "sun", "sun"), (8, "hol", "hol")]
NEXT = {1: 2, 2: 3, 3: 4, 4: 5, 5: 6, 6: 7, 7: 1, 8: None}
HIRA_DAY = {1: "월요일", 2: "화요일", 3: "수요일", 4: "목요일", 5: "금요일", 6: "토요일", 7: "일요일"}


def to_min(t: str) -> int:
    return int(t[:2]) * 60 + int(t[2:])


def interval(s: str, c: str, allow_12h: bool = True):
    """(start_min, end_min, flag). end_min 은 1440 을 넘을 수 있음(다음 요일로 넘김). None = 시간 미상.
    allow_12h: 시작>종료일 때 12시간제 표기 보정을 할지. 심평원(0 안 채운 '900~600')용이며,
    국립중앙의료원 API(4자리, 늦게 여는 약국 '1100~0300' 등)는 False → 자정 넘김으로 읽는다."""
    s, c = norm_t(s), norm_t(c)
    if not s and not c:
        return None, None, "값없음"
    if bool(s) != bool(c) or not (re.fullmatch(r"\d{4}", s) and re.fullmatch(r"\d{4}", c)):
        return None, None, "미상(한쪽만·형식오류)"
    if int(s[2:]) > 59 or int(c[2:]) > 59:
        return None, None, "미상(분>59)"
    a, b = to_min(s), to_min(c)
    if s == "0000" and c in H24_END:
        return 0, 1440, "24시간"
    if s == "2359" and c == "2400":
        return a, 1440, "의심(2359~2400)"
    if b > 1440:
        return a, b, "자정넘김(>2400)"
    if a > b:
        if c == "0000":
            return a, 1440, "종료0000→2400"
        if allow_12h and a < b + 720 <= 1440:       # 12시간제 표기(심평원 '900'~'600' = 09:00~18:00)
            return a, b + 720, "12시간표기→오후"
        return a, b + 1440, "시작>종료→자정넘김"
    if a == b:
        return a, a, ("0~0(휴진표기)" if a == 0 else "의심(시작=종료)")
    return a, b, ""


def hours_from(a: int, b: int) -> np.ndarray:
    """[a, b) 분 구간(b≤1440) → 24시각 0/1."""
    h0 = np.arange(24) * 60
    ov = np.clip(np.minimum(b, h0 + 60) - np.maximum(a, h0), 0, None)
    return (ov >= MIN_OPEN).astype(int)


def day_matrix(times: dict, flags_out: list, hpid: str, src: str):
    """times: {k: (s, c)} → {k: array(24) 또는 None(미상)}. 넘친 분은 다음 요일로."""
    res = {k: np.zeros(24, int) for k in times}
    unknown = set()
    spill = {}
    for k, (s, c) in times.items():
        a, b, fl = interval(s, c, allow_12h=(src == "hira"))     # 12시간 보정은 심평원 값에만
        if fl and fl != "값없음":
            flags_out.append({"hpid": hpid, "source": src, "k": k, "s": s, "c": c, "flag": fl})
        if a is None:
            if fl != "값없음":
                unknown.add(k)
            continue
        res[k] = np.maximum(res[k], hours_from(a, min(b, 1440)))
        if b > 1440 and NEXT.get(k):
            spill[NEXT[k]] = max(spill.get(NEXT[k], 0), b - 1440)
    for k2, m in spill.items():
        if k2 in res and k2 not in unknown:
            res[k2] = np.maximum(res[k2], hours_from(0, m))
    return {k: (None if k in unknown else v) for k, v in res.items()}


def main():
    sc = pd.read_parquet(INTERIM / "s04b_facilities_tier.parquet")     # er_tier·peds_tier 는 4b단계(v3) 값
    det = pd.read_csv(next(inp("hira_dir").glob("4.의료기관별상세정보서비스_02_세부정보*.csv")),
                      encoding=S["input"]["hira_encoding"], dtype=str, keep_default_na=False).set_index("암호화요양기호")
    flags, blocks = [], []
    hour = np.arange(24)
    for r in sc.itertuples(index=False):
        api = day_matrix({k: (getattr(r, f"dutyTime{k}s"), getattr(r, f"dutyTime{k}c")) for k, _, _ in SLOTS}, flags, r.hpid, "api")
        # 심평원
        hira = {k: None for k, _, _ in SLOTS}
        hy = r.hira_ykiho
        if hy and hy in det.index:
            d = det.loc[hy]
            hm = day_matrix({k: (d[f"진료시작시간_{HIRA_DAY[k]}"], d[f"진료종료시간_{HIRA_DAY[k]}"]) for k in range(1, 7)},
                            flags, r.hpid, "hira")
            for k in range(1, 7):
                s_, c_ = norm_t(d[f"진료시작시간_{HIRA_DAY[k]}"]), norm_t(d[f"진료종료시간_{HIRA_DAY[k]}"])
                if not s_ and not c_:
                    hira[k] = None                        # 값 없음 = 정보 없음
                elif s_ in ("", "0000") and c_ in ("", "0000"):
                    hira[k] = np.zeros(24, int)            # 0~0 표기 = 휴진
                else:
                    hira[k] = hm[k]
            # 일요일: sun_open_hira (0 휴진 / 1 진료 → 일요일 진료시간 있으면 그 시각, 없으면 빈 값)
            if r.sun_open_hira == "0":
                hira[7] = np.zeros(24, int)
            elif r.sun_open_hira == "1":
                a, b, _ = interval(d["진료시작시간_일요일"], d["진료종료시간_일요일"])
                hira[7] = hours_from(a, min(b, 1440)) if a is not None and b > a else None
        # 공휴일: 심평원에 시간 열이 없음 → 휴진(0)만 판정 가능, 진료(1)는 시각 미상이라 빈 값
        if r.hol_open_hira == "0":
            hira[8] = np.zeros(24, int)
        for k, dt, wd in SLOTS:
            blocks.append(pd.DataFrame({
                "hpid": r.hpid, "service": "outpatient", "day_type": dt, "weekday": wd, "hour": hour,
                "open": api[k] if api[k] is not None else np.full(24, np.nan),
                "source": "nmc_api",
                "open_hira": hira[k] if hira[k] is not None else np.full(24, np.nan)}))
        if r.er_tier in ("basic", "extended"):
            for k, dt, wd in SLOTS:
                blocks.append(pd.DataFrame({"hpid": r.hpid, "service": "er", "day_type": dt, "weekday": wd, "hour": hour,
                                            "open": 1, "source": "er_assumption", "open_hira": np.nan}))
    L = pd.concat(blocks, ignore_index=True)
    L["open"] = L.open.astype("Int8")
    L["open_hira"] = L.open_hira.astype("Int8")
    L["hour"] = L.hour.astype("int8")
    for c in ("hpid", "service", "day_type", "weekday", "source"):
        L[c] = L[c].astype("string")
    import s06b_policy_hours                    # v3~: 정책 기관(달빛·안심의원) = API ∪ 서울시 hwpx 운영시간
    L, _ = s06b_policy_hours.apply(L, sc)
    out = PROCESSED / S["hours_file"]
    write_parquet(L, out, key=["hpid", "service", "day_type", "weekday", "hour"])
    fl = pd.DataFrame(flags)
    fl.to_csv(INTERIM / "s06_time_flags.csv", index=False, encoding="utf-8-sig")

    key = ["hpid", "service", "day_type", "weekday", "hour"]
    print(f"[s06] {rel(out)}: {len(L):,}행, 기관 {L.hpid.nunique()} (outpatient {L[L.service == 'outpatient'].hpid.nunique()}, "
          f"er {L[L.service == 'er'].hpid.nunique()}), 키 중복 {int(L.duplicated(key).sum())}")
    print("  open 결측(API 시간 미상):", int(L.open.isna().sum()), "| open_hira 결측 비율(outpatient):",
          round(100 * L[L.service == "outpatient"].open_hira.isna().mean(), 1), "%")
    if len(fl):
        print("  이상값 처리 건수(기관×요일):", fl.groupby(["source", "flag"]).size().to_dict())

    # --- 확인 보고: core 의원, 평일 19~22시 / 일요일 9~18시
    core_cl = set(sc[(sc.peds_tier == "core") & (sc.dutyDivNam == "의원")].hpid)
    o = L[(L.service == "outpatient") & L.hpid.isin(core_cl)]
    rows = []
    for (dt, wd, hrs) in [("wd", w, range(19, 23)) for w in ("mon", "tue", "wed", "thu", "fri")] + [("sun", "sun", range(9, 19))]:
        for h in hrs:
            x = o[(o.day_type == dt) & (o.weekday == wd) & (o.hour == h)]
            hk = x.open_hira.notna()
            rows.append({"weekday": wd, "hour": h, "core의원": len(x), "open=1": int((x.open == 1).sum()),
                         "open_hira 정보있음": int(hk.sum()), "open_hira=1": int((x.open_hira == 1).sum()),
                         "정보있는 곳 중 open=1": int(((x.open == 1) & hk).sum()),
                         "정보있는 곳 중 불일치": int((hk & (x.open != x.open_hira)).sum())})
    ct = pd.DataFrame(rows)
    ct.to_csv(INTERIM / "s06_check_table.csv", index=False, encoding="utf-8-sig")
    print("  core 의원 시각별 운영 기관 수 →", rel(INTERIM / "s06_check_table.csv"))
    print(ct.to_string(index=False))


if __name__ == "__main__":
    main()
