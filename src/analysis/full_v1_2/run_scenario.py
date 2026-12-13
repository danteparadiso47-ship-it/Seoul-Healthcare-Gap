"""⑤ 시나리오: 기존 기관의 운영 연장·추가 지정 효과. run_all.py 의 make_run/compute 를 그대로 쓴다.
    python src/analysis/full_v1_2/run_scenario.py [--demand-mode hourly|fixed_night]
기본 입력 = config analysis_run(기관 점·운영표·수요·OD). 설정 = analysis_run.scenario. 수요는 run_all 과 같은 demand_mode(단면별 D_k 또는 고정 야간).
  S1 운영 연장   평일 21·23시 공백 비율 상위 구의 core 외래(정책 기관 제외) 평일 마감을 21·23시로 연장
  S2 추가 지정   평일 23시·일요일 21시 상위 구의 core 외래(정책 제외)에 달빛 표준 운영시간(기존과 합집합)
  S3 서울 최적   정책 제외 core 전체 단일 평가 상위 20 + 탐욕 누적 1~5곳
  S4 예약        candidates_file(예측 모형 후보) — 비어 있으면 '입력 없음'
후보 순위는 빠른 계산(기본 공백 격자 중 후보가 새로 연 단면에 15분 안에 닿는 격자의 아동 합)으로 매기고,
보고하는 시나리오는 make_run → compute 로 다시 계산해 두 값이 같은지 대조한다.
결과: data/processed/analysis/<버전>/scenario/ 안에 요약표·로그·scenario_analysis_<기준일_버전>.md를 쓴다. 입력·run_all 결과는 읽기만 한다.
"""
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_all as R  # noqa: E402

SC = R.RUN["scenario"]
OUT = R.OUT / "scenario"
TAG = R.TAG
GAP = SC["gap_min"]
KEY = R.KEY
WD = R.WD
EVAL = [tuple(x) for x in SC["eval_sections"]]                     # (day_type, hour)
EXCL = set(SC["exclude_candidates"])
DAYS = {"wd": [("wd", w) for w in WD], "sat": [("sat", "sat")], "sun": [("sun", "sun")], "hol": [("hol", "hol")]}
LOG = []


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    LOG.append(s)


def expand(secs):
    """[(dt, hr)] → [(dt, wd, hr)] (평일은 월~금)."""
    return [(dt, wd, hr) for dt, hr in secs for _, wd in DAYS[dt]]


def ext_label(c):
    """S1 표시 이름. extend_inclusive 면 c시 단면까지 진료 = (c+1)시까지 연장(24 = 자정)."""
    e = c + 1 if SC["s1"]["extend_inclusive"] else c
    return "자정까지 연장" if e >= 24 else f"{e}시까지 연장"


def greedy(F, cands, add_of, k_max, base_gap, fac):
    """탐욕 누적: 매번 앞서 고른 기관을 반영한 상태에서 평가 단면 감소 합이 가장 큰 후보를 더한다."""
    unc, chosen, cur = F.unc, [], dict(base_gap)
    curve = [{"k": 0, "hpid": "", "name": "(기본)", "gu_nm": "", **{f"gap_{d}{h}": base_gap[(d, h)] for d, h in EVAL},
              "gap_sum4": sum(base_gap.values()), "d_step_sum4": 0.0}]
    for k in range(1, k_max + 1):
        best, bg = None, None
        for h in cands:
            if h in chosen:
                continue
            g = F.gain({h: add_of}, unc)
            s = sum(g.values())
            if best is None or s > bg[0]:
                best, bg = h, (s, g)
        chosen.append(best)
        unc = F.update({best: add_of}, unc)
        for kk in EVAL:
            cur[kk] -= bg[1][kk]
        curve.append({"k": k, "hpid": best, "name": fac.at[best, "name"], "gu_nm": fac.at[best, "gu_nm"],
                      **{f"gap_{d}{h}": cur[(d, h)] for d, h in EVAL}, "gap_sum4": sum(cur.values()), "d_step_sum4": bg[0]})
    return chosen, pd.DataFrame(curve)


def burden(ctx, base_open, scen_adds, secs):
    """수용 부담: 단면마다 격자를 15분 안 가장 가까운 문 연 core 에 배정(od_missing 제외).
    추가 기관별 배정 아동 수, 새로 맡는 아동 수(기본에서 15분 공백이던 격자 중 그 기관에 배정된 아동),
    기본 같은 단면의 문 연 core 1곳당 평균 배정 아동 수와 비교. 평일 = 월~금 평균.
    scen_adds: [(scenario_id, add dict, 추가 기관 hpid 목록)]"""
    acc = {}
    for dt, wd, hr in secs:
        od, miss = ctx.od(hr)
        D = ctx.demand(None, dt, wd, hr)
        miss = miss | np.isnan(D)
        key = (dt, wd, hr)
        n_day = 5 if dt == "wd" else 1

        def assign(o):
            m = od.mask(o)[od.h] & (od.t <= GAP) & ~miss[od.g]
            g, h = od.g[m], od.h[m]                      # 격자 → 시간 순 정렬돼 있음
            u, first = np.unique(g, return_index=True)
            return u, h[first]

        o0 = base_open.get(key, set())
        u0, h0 = assign(o0)
        tot0 = float(D[u0].sum())
        n0 = len(o0)
        npos = len(np.unique(h0))
        cov0 = np.zeros(ctx.nG, bool)
        cov0[u0] = True
        for sid, add, ids in scen_adds:
            o1 = o0 | {p for p, sl in add.items() if key in sl}
            u1, h1 = assign(o1)
            for p in ids:
                if p not in od.fi:
                    continue
                sel = h1 == od.fi[p]
                gg = u1[sel]
                k = (sid, p, dt, hr)
                a = acc.setdefault(k, {"assigned": 0.0, "new": 0.0, "base_assigned_total": 0.0, "base_open_core": 0.0,
                                       "base_open_core_assigned_pos": 0.0, "open_in_section": 0.0})
                a["assigned"] += float(D[gg].sum()) / n_day
                a["new"] += float(D[gg[~cov0[gg]]].sum()) / n_day
                a["base_assigned_total"] += tot0 / n_day
                a["base_open_core"] += n0 / n_day
                a["base_open_core_assigned_pos"] += npos / n_day
                a["open_in_section"] += (key in add.get(p, set()) or p in o0) / n_day
    rows = [{"scenario_id": k[0], "hpid": k[1], "day_type": k[2], "hour": k[3], **v} for k, v in acc.items()]
    B = pd.DataFrame(rows)
    B["base_mean_per_open_core"] = B.base_assigned_total / B.base_open_core
    B["ratio_assigned_vs_base_mean"] = B.assigned / B.base_mean_per_open_core
    B["ratio_new_vs_base_mean"] = B.new / B.base_mean_per_open_core
    return B


def lab(dt, hr):
    return f"{'평일' if dt == 'wd' else {'sun': '일요일', 'sat': '토요일', 'hol': '공휴일'}[dt]} {hr}시"


# ================================================================== 운영시간 바꾸기
def std_slots():
    out = set()
    for dt, (a, b) in SC["std_hours"].items():
        for _, wd in DAYS[dt]:
            out |= {(dt, wd, h) for h in range(a, b)}
    return out


def extend_slots(base_open, close):
    """평일 중 외래를 여는 날마다, 마지막 연 단면 다음부터 마감 단면까지 연다(이미 늦게 열면 그대로)."""
    last = close if SC["s1"]["extend_inclusive"] else close - 1
    out = set()
    for wd in WD:
        hs = [h for dt, w, h in base_open if dt == "wd" and w == wd]
        if hs and max(hs) < last:
            out |= {("wd", wd, h) for h in range(max(hs) + 1, last + 1)}
    return out


def apply_slots(hours, add):
    """add: {hpid: {(dt, wd, hr)}} → 운영표 DataFrame(해당 외래 칸 open=1, source='scenario'). 합집합이라 닫는 칸은 없다."""
    m = hours.hpid.isin(set(add)) & (hours.service == "outpatient")
    sub = hours[m].copy()
    k = list(zip(sub.hpid, sub.day_type, sub.weekday, sub.hour.astype(int)))
    sel = np.array([(d, w, h) in add[p] for p, d, w, h in k])
    chg = sel & (sub.open.fillna(0).to_numpy() != 1)
    sub.loc[chg, "open"] = 1
    sub.loc[chg, "source"] = "scenario"
    return pd.concat([hours[~m], sub], ignore_index=True)


# ================================================================== 빠른 계산(후보 순위)
class Fast:
    """단면별 기본 미충족 격자(15분 안 문 연 core 없음, od_missing 제외) + 기관별 15분 안 격자."""

    def __init__(self, ctx, base_open, secs):
        self.ctx, self.secs = ctx, secs
        self.D = {s: ctx.demand(None, *s) for s in secs}          # 단면별 수요(fixed_night 면 모두 같은 벡터)
        self.gu = pd.Categorical(ctx.grid.gu_nm)
        self.unc, self.fg = {}, {}
        for hr in sorted({s[2] for s in secs}):
            od, miss = ctx.od(hr)
            sel = od.t <= GAP
            hs, gs = od.h[sel], od.g[sel]
            o = np.argsort(hs, kind="stable")
            hs, gs = hs[o], gs[o]
            b = np.searchsorted(hs, np.arange(len(od.fids) + 1))
            self.fg[hr] = {f: gs[b[i]:b[i + 1]] for f, i in od.fi.items()}
            for dt, wd, h in [s for s in secs if s[2] == hr]:
                tm = R.tmin_of(od, od.mask(base_open.get((dt, wd, h), set())), ctx.nG, P_CAP)
                self.unc[(dt, wd, h)] = ~(tm <= GAP) & ~miss & ~np.isnan(self.D[(dt, wd, h)])

    def gain(self, add, unc=None, by_gu=False):
        """add: {hpid: 새로 여는 단면 집합} → {(dt, hr): 감소 아동 수(평일 평균)} [, 자치구별]"""
        unc = unc or self.unc
        res, gres = {}, {}
        for s in self.secs:
            g = [self.fg[s[2]].get(p, np.empty(0, int)) for p, sl in add.items() if s in sl]
            if not g:
                v, gv = 0.0, np.zeros(len(self.gu.categories))
            else:
                m = np.zeros(self.ctx.nG, bool)
                m[np.concatenate(g)] = True
                m &= unc[s]
                D = self.D[s]
                v = float(D[m].sum())
                gv = np.bincount(self.gu.codes[m], weights=D[m], minlength=len(self.gu.categories)) if by_gu else None
            k = (s[0], s[2])
            n = 5 if s[0] == "wd" else 1
            res[k] = res.get(k, 0.0) + v / n
            if by_gu:
                gres[k] = gres.get(k, 0) + gv / n
        return (res, gres) if by_gu else res

    def update(self, add, unc):
        new = {}
        for s in self.secs:
            g = [self.fg[s[2]].get(p, np.empty(0, int)) for p, sl in add.items() if s in sl]
            u = unc[s].copy()
            if g:
                u[np.concatenate(g)] = False
            new[s] = u
        return new


P_CAP = R.P["tmin_cap_min"]


# ================================================================== 전체 계산(보고 시나리오)
def full(ctx, scen, secs):
    """scen: [(scenario_id, add dict)] (첫 항목 = base) → rows(평일 평균 포함), grid DataFrame"""
    runs = [R.make_run(ctx, sid, apply_slots(ctx.hours, add) if add else ctx.hours, ctx.core, keep_grid=True) for sid, add in scen]
    res = R.compute(ctx, runs, secs)
    rows = R.wd_mean(pd.DataFrame([r for v in res.values() for r in v["rows"]]))
    grid = pd.concat([pd.concat(v["grid"], ignore_index=True).assign(scenario_id=k) for k, v in res.items()], ignore_index=True)
    chk = max(v["check"] for v in res.values())
    return rows, grid, chk


def gu_gap(grid, ctx):
    g = grid.merge(ctx.grid[["grid_id", "gu_nm"]], on="grid_id")
    g = g[g.excluded == 0].assign(gap=lambda d: d.child_u18 * (1 - d[f"covered_{GAP}"]))
    x = g.groupby(["scenario_id", "gu_nm"] + KEY, sort=False).agg(gap=("gap", "sum"), child=("child_u18", "sum")).reset_index()
    w = x[x.day_type == "wd"].groupby(["scenario_id", "gu_nm", "hour"]).agg(gap=("gap", "mean"), child=("child", "mean")).reset_index()
    w["day_type"], w["weekday"] = "wd", "wd"
    return pd.concat([x, w[x.columns]], ignore_index=True)


# ================================================================== 실행
def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    ctx = R.Ctx()
    fac = ctx.fac.set_index("hpid")
    base_open = R.open_sets(ctx.hours, ctx.core)
    by_h = {}
    for k, v in base_open.items():
        for p in v:
            by_h.setdefault(p, set()).add(k)
    nonpol = [h for h in ctx.core if fac.at[h, "policy_type"] == "없음"]
    cand_all = [h for h in nonpol if h not in EXCL]
    log(f"[입력] {R.VER} 수요 {R.DEMAND_MODE}: core {len(ctx.core)}, 정책 제외 core {len(nonpol)}, 후보(제외 {sorted(EXCL & set(nonpol))} 뺌) {len(cand_all)}")
    ev = expand(EVAL)
    ts = time.time()
    F = Fast(ctx, base_open, ev)
    base_gap = {}
    for dt, wd, hr in ev:
        base_gap[(dt, hr)] = base_gap.get((dt, hr), 0) + float(F.D[(dt, wd, hr)][F.unc[(dt, wd, hr)]].sum()) / (5 if dt == "wd" else 1)
    log(f"[빠른 계산 준비] {time.time() - ts:.0f}초, 기본 15분 공백: " + ", ".join(f"{lab(*k)} {v:,.0f}" for k, v in base_gap.items()))
    gu_v = pd.read_csv(R.OUT / f"summary_gu_time_{TAG}.csv")
    gu_v = gu_v[gu_v.weekday.isin(["wd", "sun"])].assign(pct=lambda d: 100 * d[f"gap_{GAP}"] / d.child_u18)
    STD = std_slots()
    cats = list(F.gu.categories)

    def top_gu(dt, hr, n):
        x = gu_v[(gu_v.day_type == dt) & (gu_v.hour == hr)].sort_values("pct", ascending=False).head(n)
        return list(zip(x.gu_nm, x.pct.round(1)))

    def score(h, add, kind, extra):
        g, gg = F.gain({h: add}, by_gu=True)
        r = {"hpid": h, "name": fac.at[h, "name"], "gu_nm": fac.at[h, "gu_nm"], "kind": kind, **extra,
             "new_slots_eval": len(add & set(ev))}
        for k in EVAL:
            r[f"d_{k[0]}{k[1]}"] = g[k]
            r[f"d_{k[0]}{k[1]}_own_gu"] = gg[k][cats.index(r["gu_nm"])]
        r["d_sum4"] = sum(g[k] for k in EVAL)
        return r

    # ---------------- S1
    s1c = SC["s1"]
    t1 = {f"{dt}{hr}": top_gu(dt, hr, s1c["top_gu"]) for dt, hr in map(tuple, s1c["rank_sections"])}
    log("[S1] 대상 구:", t1)
    gus1 = sorted({g for v in t1.values() for g, _ in v})
    rows1 = []
    for h in [h for h in cand_all if fac.at[h, "gu_nm"] in gus1]:
        for c in s1c["extend_close"]:
            rows1.append(score(h, extend_slots(by_h.get(h, set()), c), ext_label(c), {"close": c}))
    S1 = pd.DataFrame(rows1)
    best1 = []
    for (dt, hr), c in zip(map(tuple, s1c["rank_sections"]), s1c["extend_close"]):
        for g, pct in t1[f"{dt}{hr}"]:
            x = S1[(S1.gu_nm == g) & (S1.close == c)].sort_values([f"d_{dt}{hr}", "d_sum4"], ascending=False)
            if len(x):
                b = x.iloc[0]
                best1.append({"scenario_id": f"S1_{dt}{hr}_{g}", "kind": f"S1 {ext_label(c)}", "target": f"{lab(dt, hr)} 상위 구 {g}({pct}%)",
                              "rank_by": f"d_{dt}{hr}", "hpid": b.hpid, "name": b["name"], "gu_nm": g,
                              "add": {b.hpid: extend_slots(by_h.get(b.hpid, set()), c)}, "n_candidates": len(x)})
    S1.sort_values(["gu_nm", "close", "d_sum4"], ascending=[True, True, False]).round(2).to_csv(OUT / f"S1_rank_{TAG}.csv", index=False, encoding="utf-8-sig")

    # ---------------- S2
    s2c = SC["s2"]
    t2 = {f"{dt}{hr}": top_gu(dt, hr, s2c["top_gu"]) for dt, hr in map(tuple, s2c["rank_sections"])}
    log("[S2] 대상 구:", t2)
    gus2 = list(dict.fromkeys(g for v in t2.values() for g, _ in v))
    S2 = pd.DataFrame([score(h, STD, "달빛 표준", {}) for h in cand_all if fac.at[h, "gu_nm"] in gus2])
    best2 = []
    for g in gus2:
        x = S2[S2.gu_nm == g].sort_values("d_sum4", ascending=False)
        if len(x):
            b = x.iloc[0]
            why = "; ".join(f"{lab(k[:-2], int(k[-2:]))} 상위" for k, v in t2.items() if g in [y for y, _ in v])
            best2.append({"scenario_id": f"S2_{g}", "kind": "S2 달빛 표준 지정", "target": f"{g} ({why})", "rank_by": "d_sum4",
                          "hpid": b.hpid, "name": b["name"], "gu_nm": g, "add": {b.hpid: STD}, "n_candidates": len(x)})
    S2.sort_values(["gu_nm", "d_sum4"], ascending=[True, False]).round(2).to_csv(OUT / f"S2_rank_{TAG}.csv", index=False, encoding="utf-8-sig")

    # ---------------- S3
    s3c = SC["s3"]
    ts = time.time()
    S3 = pd.DataFrame([score(h, STD, "달빛 표준", {}) for h in cand_all])
    sec_single = time.time() - ts
    reduced = sec_single > s3c["reduce_if_sec_over"]
    S3 = S3.sort_values("d_sum4", ascending=False).reset_index(drop=True)
    S3.insert(0, "rank", np.arange(1, len(S3) + 1))
    S3.round(2).to_csv(OUT / f"S3_rank_all_{TAG}.csv", index=False, encoding="utf-8-sig")
    S3.head(s3c["top_n"]).round(2).to_csv(OUT / f"S3_rank_top{s3c['top_n']}_{TAG}.csv", index=False, encoding="utf-8-sig")
    log(f"[S3] 단일 평가 {len(S3)}곳 {sec_single:.1f}초(후보 축소 {'함' if reduced else '안 함'}), 효과 0 초과 {int((S3.d_sum4 > 0).sum())}곳")
    chosen, C = greedy(F, cand_all, STD, s3c["greedy_k"], base_gap, fac)
    log("[S3] 탐욕 누적:\n" + C.round(0).to_string(index=False))
    # S3 변형: 기관명에 '소아'가 들어간 후보만
    cand_p = [h for h in cand_all if "소아" in str(fac.at[h, "name"])]
    chosen_p, Cp = greedy(F, cand_p, STD, s3c["greedy_k"], base_gap, fac)
    log(f"[S3 소아 이름] 후보 {len(cand_p)}곳, 탐욕 누적:\n" + Cp.round(0).to_string(index=False))

    # ---------------- S4 (예약)
    cf = SC.get("candidates_file")
    if cf and (R.ROOT / cf).exists():
        ids = [h for h in pd.read_csv(R.ROOT / cf, dtype=str).hpid if h in fac.index]
        S4 = pd.DataFrame([score(h, STD, "달빛 표준(S4 후보)", {}) for h in ids]).sort_values("d_sum4", ascending=False)
        S4.round(2).to_csv(OUT / f"S4_rank_{TAG}.csv", index=False, encoding="utf-8-sig")
        s4note = f"후보 {len(ids)}곳 평가"
    else:
        s4note = "입력 없음(analysis_run.scenario.candidates_file 비어 있음)"
    log("[S4]", s4note)

    # ---------------- 전체 계산(보고 시나리오)
    scen = [("base", None)] + [(b["scenario_id"], b["add"]) for b in best1 + best2]
    s3sets = []
    for k in range(1, len(chosen) + 1):
        add = {h: STD for h in chosen[:k]}
        scen.append((f"S3_k{k}", add))
        s3sets.append(add)
    orig_ids = [s for s, _ in scen]
    s3psets = []
    for k in range(1, len(chosen_p) + 1):
        add = {h: STD for h in chosen_p[:k]}
        scen.append((f"S3p_k{k}", add))
        s3psets.append(add)
    cv = SC["curve"]
    secs = sorted(set(expand(EVAL) + [("wd", w, h) for w in WD for h in range(cv["wd"][0], cv["wd"][1] + 1)] +
                      [("sun", "sun", h) for h in range(cv["sun"][0], cv["sun"][1] + 1)]), key=lambda s: (s[2], s[0], s[1]))
    ts = time.time()
    rows, grid, chk = full(ctx, scen, secs)
    log(f"[전체 계산] 시나리오 {len(scen)}개 × 단면 {len(secs)}개 {time.time() - ts:.0f}초, 검산 최대 오차 {chk:.2e}")
    rows = rows[rows.weekday.isin(["wd", "sun"])]
    b0 = rows[rows.scenario == "base"].set_index(["day_type", "hour"])
    # 요약
    meta = {b["scenario_id"]: b for b in best1 + best2}
    for k, add in enumerate(s3sets, 1):
        meta[f"S3_k{k}"] = {"kind": f"S3 탐욕 누적 {k}곳", "target": "서울 전체", "rank_by": "d_sum4(누적)",
                            "hpid": ",".join(add), "name": ",".join(fac.loc[list(add), "name"]), "gu_nm": ",".join(fac.loc[list(add), "gu_nm"]),
                            "add": add, "n_candidates": len(cand_all)}
    meta_p = {}
    for k, add in enumerate(s3psets, 1):
        meta_p[f"S3p_k{k}"] = {"kind": f"S3 변형(이름 '소아') 탐욕 누적 {k}곳", "target": "서울 전체", "rank_by": "d_sum4(누적)",
                               "hpid": ",".join(add), "name": ",".join(fac.loc[list(add), "name"]), "gu_nm": ",".join(fac.loc[list(add), "gu_nm"]),
                               "add": add, "n_candidates": len(cand_p)}
    gg = gu_gap(grid, ctx)
    gb = gg[(gg.scenario_id == "base") & (gg.weekday == gg.day_type)].set_index(["gu_nm", "day_type", "hour"]).gap
    summ, mism = [], 0.0
    for sid, m in {**meta, **meta_p}.items():
        x = rows[rows.scenario == sid].set_index(["day_type", "hour"])
        r = {"scenario_id": sid, "kind": m["kind"], "target": m["target"], "hpid": m["hpid"] if isinstance(m["hpid"], str) else m["hpid"],
             "name": m["name"], "gu_nm": m["gu_nm"], "n_candidates": m["n_candidates"]}
        fg = F.gain(m["add"])
        for d, h in EVAL:
            r[f"gap_{d}{h}_base"] = b0.at[(d, h), f"gap_{GAP}"]
            r[f"gap_{d}{h}"] = x.at[(d, h), f"gap_{GAP}"]
            r[f"d_gap_{d}{h}"] = r[f"gap_{d}{h}"] - r[f"gap_{d}{h}_base"]
            r[f"dA_{d}{h}"] = x.at[(d, h), "A_child_weighted"] - b0.at[(d, h), "A_child_weighted"]
            r[f"open_core_{d}{h}"] = x.at[(d, h), "open_core"]
            mism = max(mism, abs(-r[f"d_gap_{d}{h}"] - fg[(d, h)]))
            gus = [g for g in str(m["gu_nm"]).split(",") if g]
            r[f"d_gap_{d}{h}_own_gu"] = sum(gg[(gg.scenario_id == sid) & (gg.gu_nm == g) & (gg.day_type == d) & (gg.weekday == d) & (gg.hour == h)].gap.sum()
                                           - gb.get((g, d, h), 0) for g in dict.fromkeys(gus))
        r["d_gap_sum4"] = sum(r[f"d_gap_{d}{h}"] for d, h in EVAL)
        summ.append(r)
    SM_all = pd.DataFrame(summ)
    log(f"[대조] 빠른 계산 ↔ make_run/compute 감소량 최대 차이 {mism:.2e}")
    SM = SM_all[SM_all.scenario_id.isin(meta)].reset_index(drop=True)
    SMp = SM_all[SM_all.scenario_id.isin(meta_p)].reset_index(drop=True)
    SM.round(4).to_csv(OUT / f"scenario_summary_{TAG}.csv", index=False, encoding="utf-8-sig")
    SMp.round(4).to_csv(OUT / f"S3peds_summary_{TAG}.csv", index=False, encoding="utf-8-sig")
    dAc = [f"dA_{d}{h}" for d, h in EVAL]
    C = C.merge(SM[["scenario_id"] + dAc].assign(k=lambda d: d.scenario_id.str.extract(r"S3_k(\d)").astype(float)),
                on="k", how="left").drop(columns="scenario_id")
    C.round(4).to_csv(OUT / f"S3_greedy_curve_{TAG}.csv", index=False, encoding="utf-8-sig")
    Cp = Cp.merge(SMp[["scenario_id"] + dAc].assign(k=lambda d: d.scenario_id.str.extract(r"S3p_k(\d)").astype(float)),
                  on="k", how="left").drop(columns="scenario_id")
    Cp.round(4).to_csv(OUT / f"S3peds_greedy_curve_{TAG}.csv", index=False, encoding="utf-8-sig")
    # 수용 부담(S2 최선, S3 1~5곳 누적; 평일 23시·일요일 21시)
    s2best = max(best2, key=lambda b: -SM.set_index("scenario_id").at[b["scenario_id"], "d_gap_wd23"]) if best2 else None
    bsecs = expand([tuple(x) for x in SC.get("burden_sections", [["wd", 23], ["sun", 21]])])
    sa = [(b["scenario_id"], b["add"], list(b["add"])) for b in best2] + [(f"S3_k{k}", a, list(a)) for k, a in enumerate(s3sets, 1)]
    B = burden(ctx, base_open, sa, bsecs)
    B = B.merge(fac[["name", "gu_nm"]], left_on="hpid", right_index=True)
    B["s2_overall_best"] = B.scenario_id == (s2best["scenario_id"] if s2best else "")
    B = B[["scenario_id", "s2_overall_best", "hpid", "name", "gu_nm", "day_type", "hour", "open_in_section", "new", "assigned",
           "base_open_core", "base_open_core_assigned_pos", "base_assigned_total", "base_mean_per_open_core",
           "ratio_new_vs_base_mean", "ratio_assigned_vs_base_mean"]]
    B.round(3).to_csv(OUT / f"scenario_burden_{TAG}.csv", index=False, encoding="utf-8-sig")
    log("[수용 부담]\n" + B.drop(columns=["base_assigned_total"]).round(2).to_string(index=False))
    # 자치구
    gw = gg[(gg.weekday == gg.day_type) & gg.weekday.isin(["wd", "sun"])].merge(gb.rename("gap_base").reset_index(), on=["gu_nm", "day_type", "hour"])
    gw = gw.assign(d_gap=lambda d: d.gap - d.gap_base, pct=lambda d: 100 * d.gap / d.child, pct_base=lambda d: 100 * d.gap_base / d.child)
    gw[gw.scenario_id.isin(meta)].drop(columns="weekday").round(3).to_csv(OUT / f"scenario_gu_{TAG}.csv", index=False, encoding="utf-8-sig")
    gw[gw.scenario_id.isin(meta_p)].drop(columns="weekday").round(3).to_csv(OUT / f"S3peds_gu_{TAG}.csv", index=False, encoding="utf-8-sig")
    # 곡선(서울)
    rs = rows.drop(columns=[c for c in rows.columns if c.startswith("gap_er")])
    rs[rs.scenario.isin(orig_ids)].round(4).to_csv(OUT / f"scenario_seoul_time_{TAG}.csv", index=False, encoding="utf-8-sig")
    rs[rs.scenario.isin(["base"] + list(meta_p))].round(4).to_csv(OUT / f"S3peds_seoul_time_{TAG}.csv", index=False, encoding="utf-8-sig")
    # 새로 공백을 벗어난 격자
    base_g = grid[grid.scenario_id == "base"].set_index(["grid_id"] + KEY)
    newl = []
    for sid in meta:
        s = grid[grid.scenario_id == sid].set_index(["grid_id"] + KEY)
        j = s[[f"covered_{GAP}", "tmin_car", "child_u18"]].join(base_g[[f"covered_{GAP}", "tmin_car"]].add_suffix("_base"))
        j = j[(j[f"covered_{GAP}_base"] == 0) & (j[f"covered_{GAP}"] == 1)].reset_index()
        newl.append(j.assign(scenario_id=sid)[["scenario_id", "grid_id"] + KEY + ["child_u18", "tmin_car_base", "tmin_car"]])
    NL = pd.concat(newl, ignore_index=True).merge(ctx.grid[["grid_id", "gu_nm"]], on="grid_id")
    NL.round(3).to_csv(OUT / f"scenario_new_covered_grids_{TAG}.csv", index=False, encoding="utf-8-sig")
    # 서비스용 격자 파일(기본 access_grid_time 과 같은 열 + scenario_id)
    cols = list(pd.read_parquet(R.OUT / f"access_grid_time_{TAG}.parquet").columns)
    go = grid[grid.scenario_id.isin(orig_ids)]
    go[cols + ["scenario_id"]].astype({c: "int8" for c in ("od_missing", "snap_long", "excluded", "hour") if c in cols}).to_parquet(OUT / f"grid_scenario_{TAG}.parquet", index=False)
    log(f"[격자 파일] {len(go):,}행 ({len(orig_ids)} 시나리오 × {len(secs)} 단면; S3 변형은 넣지 않음)")
    # 그림
    plot_map(ctx, grid, base_open, s2best["scenario_id"], list(s2best["add"]), f"S2 최선 1곳: {s2best['name']}({s2best['gu_nm']})", "S2best")
    plot_map(ctx, grid, base_open, f"S3_k{len(chosen)}", chosen, f"S3 탐욕 누적 {len(chosen)}곳", f"S3k{len(chosen)}")
    plot_curves(rows, C, Cp, s2best["scenario_id"], len(chosen))
    write_md(ctx, t1, t2, S1, S2, S3, SM, C, gw, NL, best1, best2, chosen, s4note, reduced, sec_single, mism, chk, len(cand_all), len(nonpol), s2best,
             Cp, SMp, len(cand_p), B)
    (OUT / f"log_run_scenario_{TAG}.txt").write_text("\n".join(LOG) + "\n", encoding="utf-8")
    log(f"[끝] {time.time() - t0:.0f}초")


# ================================================================== 그림
def plot_map(ctx, grid, base_open, sid, new_ids, title, tag):
    plt = R._plt()
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    dt, wd, hr = "wd", "wed", 23
    sel = (grid.day_type == dt) & (grid.weekday == wd) & (grid.hour == hr)
    b = grid[sel & (grid.scenario_id == "base")].set_index("grid_id")
    s = grid[sel & (grid.scenario_id == sid)].set_index("grid_id")
    g = ctx.grid[["grid_id", "geometry"]].set_index("grid_id")
    c0, c1 = b[f"covered_{GAP}"], s[f"covered_{GAP}"]
    still = g[(c0 == 0) & (c1 == 0)]
    new = g[(c0 == 0) & (c1 == 1)]
    miss = g[b.excluded == 1]
    gu = ctx.grid.dissolve("gu_cd")
    fac = ctx.fac
    fig, ax = plt.subplots(figsize=(11, 8), dpi=150)
    g.plot(ax=ax, color="#f2f2f2", linewidth=0)
    if len(still):
        still.plot(ax=ax, color="#f4a582", linewidth=0)
    if len(new):
        new.plot(ax=ax, color="#1a9850", linewidth=0)
    if len(miss):
        miss.plot(ax=ax, color="#bdbdbd", linewidth=0)
    gu.boundary.plot(ax=ax, color="#555555", linewidth=0.4)
    fac[fac.hpid.isin(base_open.get((dt, wd, hr), set()))].plot(ax=ax, color="black", marker="^", markersize=14)
    fac[fac.hpid.isin(new_ids)].plot(ax=ax, color="#d73027", marker="*", markersize=160, edgecolor="black", linewidth=0.5)
    ch = float((b.child_u18 * ((c0 == 0) & (c1 == 1))).sum())
    h = [Patch(color="#1a9850", label=f"새로 {GAP}분 안에 들어온 격자 {len(new)}개 · 아동 {ch:,.0f}명"),
         Patch(color="#f4a582", label=f"여전히 {GAP}분 공백 {len(still)}개"),
         Patch(color="#bdbdbd", label=f"판정 제외(OD 없음·수요 결측) {len(miss)}격자"),
         Line2D([0], [0], marker="^", color="black", lw=0, label="기존 문 연 core 외래"),
         Line2D([0], [0], marker="*", color="#d73027", markeredgecolor="black", lw=0, markersize=12, label="시나리오 기관")]
    ax.legend(handles=h, loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=8)
    ax.set_title(f"{title} — 평일(수) 23시 전후 비교 [{R.VER}, 수요 {R.DEMAND_MODE}, 차량 {GAP}분]", fontsize=10)
    ax.set_axis_off()
    fig.tight_layout()
    R._save(fig, OUT / f"map_{tag}_wd_wed_23_{TAG}.png", bbox_inches="tight")
    plt.close(fig)


def plot_curves(rows, C, Cp, s2id, k):
    plt = R._plt()
    fig, axs = plt.subplots(2, 2, figsize=(13, 9), dpi=150)
    ax = axs[0, 0]
    cols = ["C0", "C1", "C2", "C3"]
    for (d, h), c in zip(EVAL, cols):
        ax.plot(C.k, C[f"gap_{d}{h}"] / 1000, "-", color=c, marker="o", label=f"{lab(d, h)} 기본 S3")
        ax.plot(Cp.k, Cp[f"gap_{d}{h}"] / 1000, "--", color=c, marker="s", ms=4, alpha=0.8, label=f"{lab(d, h)} 이름 '소아'")
    ax.set_xlabel("지정 기관 수(탐욕 누적)")
    ax.set_ylabel(f"{GAP}분 공백 아동 수(천 명)")
    ax.set_title("S3: 몇 곳을 지정하면 공백이 얼마나 줄어드나 (실선 기본 S3, 점선 이름에 '소아')", fontsize=9)
    ax.set_xticks(range(int(C.k.max()) + 1))
    ax.grid(alpha=0.3)
    ax.legend(fontsize=7, ncol=2)
    ax = axs[0, 1]
    ax.plot(C.k, C.gap_sum4 / 1000, "-o", label="기본 S3(정책 제외 core 전체)")
    ax.plot(Cp.k, Cp.gap_sum4 / 1000, "--s", label="S3 변형(이름에 '소아')")
    ax.set_xticks(range(int(C.k.max()) + 1))
    ax.set_xlabel("지정 기관 수(탐욕 누적)")
    ax.set_title("평가 단면 4개 공백 합(천 명)", fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    cv = SC["curve"]
    for ax, (dt, rng) in zip(axs[1], (("wd", "평일(월~금 평균)"), ("sun", "일요일"))):
        for sid, st, lb in (("base", "-", "기본"), (s2id, "--", "S2 최선 1곳"), (f"S3_k{k}", ":", f"S3 {k}곳"), (f"S3p_k{k}", "-.", f"S3 변형 {k}곳")):
            x = rows[(rows.scenario == sid) & (rows.day_type == dt)].sort_values("hour")
            ax.plot(x.hour, x[f"gap_{GAP}"] / 1000, st, marker="o", ms=3, label=lb)
        lo, hi = cv[dt]
        ax.set_xticks(range(lo, hi + 1))
        ax.set_xlim(lo - 0.5, hi + 0.5)
        ax.set_title(f"{rng} 시각별 {GAP}분 공백(천 명)", fontsize=10)
        ax.set_xlabel("시각")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
    fig.tight_layout()
    R._save(fig, OUT / f"fig_scenario_curves_{TAG}.png")
    plt.close(fig)


# ================================================================== 문서
def used_inputs():
    """이번 계산에 실제로 쓴 입력(경로·사용 여부)."""
    IN = R.IN
    od = (R.ODDIR / IN["od_drive"][IN["od_drive_base"]]).relative_to(R.ROOT).as_posix()
    return [("기관 점", IN["facility"], "사용"), ("운영표", IN["hours"], "사용"),
            ("수요", f"{IN['demand_file']} (열 {IN['demand_col']}, 방식 {R.DEMAND_MODE})", "사용"), ("격자", IN["grid"], "사용"),
            ("차량 OD", od.replace("{hour:02d}", "{09~23}"), "사용(평가·곡선 시각 파일)"),
            ("도보 OD", f"{IN['od_dir']}/{IN.get('od_walk')}", f"이번 시나리오 계산에는 안 씀({R.VER} 민감도 '이동 도보'에서 사용)"),
            ("약국", f"{IN['pharmacy_point']}, {IN['pharmacy_hours']}", f"이번 시나리오 계산에는 안 씀({R.VER} 진료→조제 연계에서 사용)"),
            (f"{R.VER} 자치구 표(대상 구 선정)", (R.OUT / f"summary_gu_time_{TAG}.csv").relative_to(R.ROOT).as_posix(), "사용")]


def write_md(ctx, t1, t2, S1, S2, S3, SM, C, gw, NL, best1, best2, chosen, s4note, reduced, sec_single, mism, chk, ncand, nnonpol, s2best,
             Cp, SMp, ncand_p, B):
    L = []
    w = L.append
    ev = ", ".join(lab(*k) for k in EVAL)
    w(f"# ⑤ 시나리오: 운영 연장·추가 지정 효과 ({R.VER}, {R.RUN['ref_date']})\n")
    w(f"실행: `python src/analysis/full_v1_2/run_scenario.py` (설정 config.yaml `analysis_run.scenario`). 결과 `{(OUT).relative_to(R.ROOT).as_posix()}/`. "
      "이 문서는 run_scenario.py 가 만든다(숫자는 모두 코드 출력).\n")
    w("## 0. 이번 계산에 쓴 입력\n")
    w("| 항목 | 경로 | 사용 |\n|---|---|---|")
    for a, b, c in used_inputs():
        w(f"| {a} | {b} | {c} |")
    w("")
    w("**결과 해석 원칙: 시나리오는 지리적 공백 해소 효과이며, 기관 수용 능력은 반영하지 않음. "
      "추가 기관 1곳의 배정 아동 수가 기존 평균의 몇 배인지 함께 제시(7절).**\n")
    w("## 1. 가정\n")
    w(f"- 기본 입력: {R.RUN['note']}")
    w(f"- 평가 단면: {ev} (평일 = 월~금 평균). 보조 곡선: 평일 {SC['curve']['wd'][0]}~{SC['curve']['wd'][1]}시, 일요일 {SC['curve']['sun'][0]}~{SC['curve']['sun'][1]}시.")
    w(f"- 수요: {R.DEMAND_MODE}" + (" (단면별 D_k: 평일은 월~금 각 요일, 일요일은 일요일 수요)" if R.DEMAND_MODE == "hourly" else
                                     f" (월~일 × {R.RUN.get('fixed_night_hours')}시 평균 분포 고정)") + ".")
    w(f"- 지표: 차량 {GAP}분 공백 아동 수(판정 제외 격자 = OD 없음·수요 결측 제외, snap_long 격자는 포함), E2SFCA A 아동 가중 평균 변화, 새로 공백을 벗어난 격자.")
    sh = SC["std_hours"]
    w(f"- 달빛 표준 운영시간: 평일 {sh['wd'][0]}~{sh['wd'][1]}시, 토·일·공휴일 {sh['sun'][0]}~{sh['sun'][1]}시. 기존 운영시간과 합집합(기존에 열던 칸은 닫지 않음).")
    inc = SC["s1"]["extend_inclusive"]
    w(f"- 운영 연장(S1): 평일 중 외래를 여는 날마다 마지막 진료 시각 다음부터 마감 시각까지 연다. "
      f"{'표시 이름 22시까지 연장 = 21시 단면(21:00~21:59)까지 진료, 자정까지 연장 = 23시 단면까지 진료(config extend_close 21·23, extend_inclusive: true). 평가 단면 21·23시에 효과가 나타나도록 이렇게 정했다.' if inc else '마감 21시 = 20시 단면까지.'}")
    w(f"- 후보: core 외래 중 정책 기관(policy_type ≠ '없음') 제외 {nnonpol}곳에서 제외 목록 {sorted(EXCL)} 를 뺀 {ncand}곳"
      "(A1116912 24시열린의원 양천은 달빛이라 이미 정책 기관으로 빠짐). 내과·이비인후과라도 소아청소년과 전문의가 있으면 core 라 후보에 든다. "
      + ("v1.1 에서 차량 OD 문제로 뺐던 A1122926·A1116364·A1102817 은 C 1204 수정으로 후보에 복귀했다." if R.RUN["version"] != "v1.1" else
         "제외 4곳은 C 수정 후 복귀한다. 기존 문 연 기관 집합(기본값)에는 4곳이 그대로 있다."))
    w(f"- 후보 순위는 빠른 계산(기본 공백 격자 중 후보가 새로 연 단면에 {GAP}분 안에 닿는 격자의 아동 합)으로 매겼다. "
      f"보고한 시나리오는 run_all 의 make_run → compute 로 다시 계산했고 두 값의 최대 차이는 {mism:.1e}명이다. E2SFCA 검산 최대 오차 {chk:.1e}.")
    w(f"- S3 후보 축소: {'함(공백 격자 15분 안 기관)' if reduced else f'안 함(단일 평가 전체 {sec_single:.1f}초)'}.\n")
    w("## 2. S1 운영 연장 (구마다 효과가 가장 큰 1곳)\n")
    w(f"대상 구({R.VER} 15분 공백 비율): " + "; ".join(f"{lab(k[:-2], int(k[-2:]))} " + ", ".join(f"{g} {p}%" for g, p in v) for k, v in t1.items()) + "\n")
    cols = ["scenario_id", "name", "gu_nm", "d_gap_wd21", "d_gap_wd23", "d_gap_sun14", "d_gap_sun21", "d_gap_sum4", "dA_wd21", "dA_wd23", "n_candidates"]
    s1 = SM[SM.scenario_id.str.startswith("S1")]
    w(R.md_table(s1[cols], 4) + "\n")
    w(f"d_gap = 시나리오 − 기본(서울 전체, 음수 = 감소). 후보별 값: S1_rank_{TAG}.csv. 연장 효과가 0 인 곳은 이미 그 시각까지 열거나 15분 안 공백 격자가 없는 경우.\n")
    w("## 3. S2 추가 지정 (달빛 표준 운영시간, 구마다 최선 1곳 = 평가 단면 4개 감소 합)\n")
    w("대상 구: " + "; ".join(f"{lab(k[:-2], int(k[-2:]))} " + ", ".join(f"{g} {p}%" for g, p in v) for k, v in t2.items()) + "\n")
    s2 = SM[SM.scenario_id.str.startswith("S2")]
    w(R.md_table(s2[cols + ["d_gap_wd23_own_gu", "d_gap_sun21_own_gu"]], 4) + "\n")
    w(f"지도: map_S2best_wd_wed_23_{TAG}.png ({s2best['name']}, {s2best['gu_nm']} — S2 최선 중 평일 23시 감소가 가장 큰 곳).\n")
    w(f"## 4. S3 서울 전체 (정책 제외 core {ncand}곳에 달빛 표준 운영시간 하나씩)\n")
    top = S3.head(SC["s3"]["top_n"])
    w(f"단일 평가 상위 {SC['s3']['top_n']} (감소량, 빠른 계산):\n")
    w(R.md_table(top[["rank", "hpid", "name", "gu_nm", "d_wd21", "d_wd23", "d_sun14", "d_sun21", "d_sum4"]], 0) + "\n")
    w("탐욕 누적(앞서 고른 기관을 반영한 상태에서 다음 최선):\n")
    w(R.md_table(C[["k", "name", "gu_nm"] + [f"gap_{d}{h}" for d, h in EVAL] + ["gap_sum4", "d_step_sum4"] + [f"dA_{d}{h}" for d, h in EVAL]], 4) + "\n")
    w(f"곡선 그림: fig_scenario_curves_{TAG}.png, 지도: map_S3k{len(chosen)}_wd_wed_23_{TAG}.png.\n")
    w(f"### 4-1. S3 변형: 후보를 기관명에 '소아'가 들어간 core 외래({ncand_p}곳)로 한정\n")
    w(R.md_table(Cp[["k", "name", "gu_nm"] + [f"gap_{d}{h}" for d, h in EVAL] + ["gap_sum4", "d_step_sum4"]], 0) + "\n")
    cmp_ = C[["k", "name", "gap_sum4"]].merge(Cp[["k", "name", "gap_sum4"]], on="k", suffixes=("_S3", "_소아"))
    cmp_["차이(소아 − 기본)"] = cmp_["gap_sum4_소아"] - cmp_["gap_sum4_S3"]
    w("평가 단면 4개 공백 합 비교:\n")
    w(R.md_table(cmp_, 0) + "\n")
    w(f"곡선: fig_scenario_curves_{TAG}.png 위 두 칸(실선 기본 S3, 점선 '소아' 변형). 표: S3peds_greedy_curve·S3peds_summary·S3peds_gu·S3peds_seoul_time.\n")
    w("## 5. S4 예약 (예측 모형 후보)\n")
    w(f"- {s4note}. 파일(hpid 열 csv)을 config `analysis_run.scenario.candidates_file` 에 넣으면 S3 와 같은 방식(달빛 표준 단일 평가)으로 S4_rank 를 만든다.\n")
    w("## 6. 새로 공백을 벗어난 격자\n")
    x = NL[[(d, h) in EVAL for d, h in zip(NL.day_type, NL.hour)]]
    n = x.groupby(["scenario_id", "day_type", "weekday", "hour"]).agg(grids=("grid_id", "size"), children=("child_u18", "sum")).reset_index()
    n = n.groupby(["scenario_id", "day_type", "hour"]).agg(grids=("grids", "sum"), children=("children", "sum")).reset_index()
    n.loc[n.day_type == "wd", ["grids", "children"]] /= 5          # 평일 = 월~금 평균(열지 않은 요일은 0)
    n["col"] = [lab(d, h) for d, h in zip(n.day_type, n.hour)]
    pv = n.pivot_table(index="scenario_id", columns="col", values=["grids", "children"], sort=False)
    pv.columns = [f"{c} {'격자' if v == 'grids' else '아동'}" for v, c in pv.columns]
    pv = pv[[f"{lab(d, h)} {u}" for d, h in EVAL for u in ("격자", "아동") if f"{lab(d, h)} {u}" in pv.columns]]
    w("평가 단면 4개(평일 = 월~금 평균). 보조 곡선 시각(평일 19~23시, 일요일 9~23시)까지 모든 격자 목록은 파일에 있다.\n")
    w(R.md_table(pv.fillna(0).reset_index(), 0) + "\n")
    w(f"목록: scenario_new_covered_grids_{TAG}.csv (scenario_id, grid_id, 단면, 아동 수, 기본·시나리오 최단 시간).\n")
    w("## 7. 수용 부담 (평일 23시·일요일 21시, 평일 = 월~금 평균)\n")
    w("격자마다 15분 안의 가장 가까운 문 연 core 외래에 배정한다(판정 제외 격자 빼고). "
      "새로 맡는 아동 = 기본에서 15분 공백이던 격자 중 그 기관에 배정된 아동, 배정 아동 = 그 기관에 배정된 전체 아동(기존 기관에서 옮겨 온 아동 포함). "
      "기본 평균 = 기본 같은 단면에서 배정된 아동 합 ÷ 문 연 core 수(OD 없는 기관 포함).\n")
    bb = B.copy()
    bb["단면"] = [lab(d, h) for d, h in zip(bb.day_type, bb.hour)]
    bb = bb[bb.scenario_id.isin([s2best["scenario_id"]] + [f"S3_k{len(chosen)}"])]
    w(f"S2 최선({s2best['name']})과 S3 {len(chosen)}곳 누적(마지막 단계, 앞 단계 값은 파일):\n")
    w(R.md_table(bb[["scenario_id", "name", "gu_nm", "단면", "new", "assigned", "base_open_core", "base_mean_per_open_core",
                     "ratio_new_vs_base_mean", "ratio_assigned_vs_base_mean"]].rename(columns={
        "new": "새로 맡는 아동", "assigned": "배정 아동", "base_open_core": "기본 문 연 core", "base_mean_per_open_core": "기본 1곳당 평균",
        "ratio_new_vs_base_mean": "새로 맡는 ÷ 평균", "ratio_assigned_vs_base_mean": "배정 ÷ 평균"}), 2) + "\n")
    w(f"S2 구별 최선 5곳과 S3 1~5곳 누적 단계별 값: scenario_burden_{TAG}.csv (s2_overall_best 열 = S2 최선).\n")
    w("## 8. 한계\n")
    w("- 운영 연장·지정에 따른 수요 이동, 대기 시간, 기관 수용 한계(진료 인력·시간당 환자 수)는 반영하지 않았다. 공백 감소는 '15분 안에 문 연 기관이 생겼는가'만 본다.")
    w("- E2SFCA A 는 S_j = 1(기관 수) 기준이다. 아동 가중 평균 A 는 '수요가 닿는 연 기관 수 ÷ 아동 수'에 가까워 기관 1곳이 늘면 거의 일정하게 오른다.")
    if R.RUN["version"] == "v1.1":
        w("- 차량 OD 없음·고립 core 4곳은 후보에서 뺐다. 차량 OD 없는 격자(아동 7,161명)는 판정하지 않는다.")
        w("- 이동시간은 요일 구분 없는 시간별 차량 속도(C v4 snap250)다. 도보 이동은 보지 않았다(민감도 '이동 도보' 참고).")
    else:
        w(f"- 차량 OD 는 모든 격자·기관에 있다(C 1204). 접속거리 {R.IN.get('snap_long_m', 250)}m 초과 격자 {int(ctx.snap_long.sum())}개는 포함했다"
          "(run_all 민감도 '접속 250m 초과 제외' 참고).")
        w("- 이동시간은 요일 구분 없는 시간별 차량 속도(C 1204, 강연결 성분 접속, 접속거리 30km/h 환산 포함)다. 도보 이동은 보지 않았다.")
    w("- 달빛 표준 운영시간은 가정값이다. 실제 지정 조건(인력·시설)이나 기관 의사는 보지 않았다.\n")
    w("## 9. 파일\n")
    w("\n".join(f"- {p.name}" for p in sorted(OUT.iterdir()) if p.is_file()))
    p = OUT / f"scenario_analysis_{R.TAG}.md"
    p.write_text("\n".join(L) + "\n", encoding="utf-8")
    log(f"[문서] {p.relative_to(R.ROOT)}")


if __name__ == "__main__":
    main()
