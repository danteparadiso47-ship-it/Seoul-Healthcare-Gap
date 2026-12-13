"""접근성 지표 통합 실행. 입력이 바뀌면 config.yaml analysis_run 블록만 고치고 이 명령 하나로 모든 결과를 다시 만든다.
    python src/analysis/full_v1_2/run_all.py                    # 전체: check → indicators → link → sens → decompose → compare → report
    python src/analysis/full_v1_2/run_all.py --only indicators  # 한 단계만(쉼표로 여러 개: --only compare,report)
단계
  check       입력 점검: 파일 존재, 키·행 수, 수요 합계, OD 행 수(summary json), OD 누락 기관·격자, 고립 core
  indicators  168 단면(월~금·토·일 × 0~23시): E2SFCA, tmin, 공백 10/15/20/30분, 응급 basic 15/20/30분, 검산(Σ D·A/1000 = Σ S_j)
  link        진료→조제 연계(문 연 core 외래 → 같은 시각 문 연 약국 도보 10/20/30분), 공공심야약국 제외 비교
  sens        민감도(평일 21·23시 = 월~금 평균, 일요일 14·21시): S_j=소아 전문의 수, β×0.5·×2, 상한 45분, broad 포함, 공휴일,
              조제 연계 20분(진료→조제 도보 기준), 이동 도보 15·20분(격자→core 외래 도보), child_u6, 정책 예외 제외,
              접속 250m 초과 제외(snap_long), 대체값 수요(전체연령 배분), 보정 전 수요(v1, NaN 격자 제외)
  decompose   이전 버전 → 이번 버전 차이를 누적 분해(kind: inputs = OD·수요 교체 단계, 아니면 config decompose.steps 기관·운영표 단계)
  compare     이전 버전 대비 시간대별 공백 아동 수, 자치구 순위
  report      지도·곡선 PNG, analysis_<버전>.md
  export_service  서비스 데이터(JSON·GeoJSON, 서비스 데이터 형식 제안서 3절) → <결과>/service/. 기본 demand_mode 실행에서만.
                  시나리오 파일은 run_scenario.py 결과(grid_scenario parquet 등)를 읽으므로 run_scenario 뒤에 다시 돌린다.
외곽 공급(안 1, 2026-12-08, v1.3_outside): --outside-supply 면 서울 밖(경기·인천) core·basic 응급을 공백 지표(tmin_car·gap 10/15/20/30,
  tmin_er·gap_er 15/20/30)에만 더한다. E2SFCA A·조제 연계·도보 접근은 서울 공급만(outside_supply_scope = gap_only).
  python src/analysis/full_v1_2/run_all.py --outside-supply --demand-mode hourly   # check → indicators → compare, 결과 = data/processed/analysis/v1.3_outside/
  단계: check(외곽 OD 해시·행 수·hpid·격자·접속거리·이동시간 표본) → indicators(168 단면 + 평일 평균, 필수 검증 4종: 단조성·재현성·A 불변·수요 동일,
  하나라도 어긋나면 멈춤) → compare(192 단면 v1.2 대비). 경계 분석·그림·S3 재계산은 src/analysis/full_v1_2/boundary_v1_3.py.
시나리오 확장: 지표 계산(make_run → compute)은 운영표 DataFrame 을 인자로 받는다. 운영표를 바꾼 시나리오는
  make_run(ctx, "이름", hours_df, core_ids) 로 만들어 compute(ctx, [run], sections) 에 넘기면 된다.
수요(v1.2~): demand_mode 'hourly' = 단면(day_type·요일·시각)별 D_k, 'fixed_night' = 00~05시 평균 분포 고정.
  python src/analysis/full_v1_2/run_all.py --demand-mode fixed_night  (config analysis_run.demand_mode 를 덮어씀, 결과 폴더 = version + suffix)
입력은 읽기만 한다. 결과는 data/processed/analysis/<버전>/.
"""
import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyogrio
import yaml

ROOT = next((p for p in Path(__file__).resolve().parents if (p / "config.yaml").is_file()), Path(__file__).resolve().parents[3])
CFG = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
AN0 = CFG["analysis"]
RUN = CFG["analysis_run"]
P = {**{k: AN0[k] for k in ("beta", "tau0_min", "per_children", "tmin_cap_min", "gap_thresholds_min", "er_thresholds_min",
                            "gap_base_min", "map_gap_threshold_min", "map_A_breaks", "map_A_p999", "link_walk_min",
                            "link_walk_sens_min")}, **(RUN.get("params") or {})}
IN = RUN["inputs"]


def _argv_mode():
    for i, a in enumerate(sys.argv):
        if a.startswith("--demand-mode="):
            return a.split("=", 1)[1]
        if a == "--demand-mode" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


DEMAND_MODE = _argv_mode() or RUN.get("demand_mode", "hourly")
if DEMAND_MODE not in ("hourly", "fixed_night"):
    raise SystemExit(f"demand_mode 는 hourly | fixed_night: {DEMAND_MODE}")
VER = RUN["version"] + (RUN.get("version_suffix") or {}).get(DEMAND_MODE, "")
TAG = f"{RUN['ref_date']}_{VER}"
OUT = ROOT / RUN["results_root"] / VER
ODDIR = ROOT / IN["od_dir"]
OS = RUN.get("outside_supply") or {}
OUTSIDE = "--outside-supply" in sys.argv
if OUTSIDE:
    if DEMAND_MODE != "hourly":
        raise SystemExit("--outside-supply 는 기본 수요(hourly)에서만")
    VER = OS["version"]
    TAG = f"{OS['ref_date']}_{VER}"
    OUT = ROOT / RUN["results_root"] / VER
THR, ERT = P["gap_thresholds_min"], P["er_thresholds_min"]
WD = ["mon", "tue", "wed", "thu", "fri"]
SECTIONS = [("wd", w, h) for w in WD for h in range(24)] + [(d, d, h) for d in ("sat", "sun") for h in range(24)]
STAGES = ["check", "indicators", "link", "sens", "decompose", "compare", "report", "export_service"]
KEY = ["day_type", "weekday", "hour"]


def log(*a):
    print(*a, flush=True)


def save_csv(df, name):
    p = OUT / name
    df.to_csv(p, index=False, encoding="utf-8-sig")
    return p


# ================================================================== 입력
class Ctx:
    """입력 묶음. OD 는 시각별로 필요할 때 읽고 몇 개만 캐시한다."""

    def __init__(self):
        t0 = time.time()
        g = gpd.read_file(ROOT / IN["grid"])
        self.fac = gpd.read_file(ROOT / IN["facility"])
        if "gu_nm" not in g.columns:                                 # B 1204 격자: gu_cd(SGIS)만 있음 → 기관 점의 대응표
            gm = self.fac[["gu_cd", "gu_nm"]].drop_duplicates().astype(str).set_index("gu_cd").gu_nm
            g["gu_nm"] = g.gu_cd.astype(str).map(gm)
            if g.gu_nm.isna().any():
                raise SystemExit(f"gu_nm 대응 없는 gu_cd: {sorted(g[g.gu_nm.isna()].gu_cd.unique())}")
        self.grid = g[["grid_id", "gu_cd", "gu_nm", "geometry"]].copy()
        self.grid["gu_cd"] = self.grid.gu_cd.astype(str)
        self.gid = pa.array(self.grid.grid_id.tolist())
        self.nG = len(self.grid)
        # 수요: {종류: {(day_type, weekday, hour): ndarray} 또는 ndarray(단면 무관)}
        self._dem = {"u18_hourly": self.load_demand(IN["demand_file"], IN["demand_col"]),
                     "u6_hourly": self.load_demand(IN["demand_file"], IN["demand_u6_col"])}
        self._dem["u18_fixed"] = self.fixed(self._dem["u18_hourly"])
        self._dem["u6_fixed"] = self.fixed(self._dem["u6_hourly"])
        self.lazy = {"alt": IN.get("demand_alt"), "v1": {"file": IN["demand_v1_file"], "col": IN["demand_col"]} if IN.get("demand_v1_file") else None}
        self.D = self._dem["u18_fixed"] if isinstance(self._dem["u18_fixed"], np.ndarray) else None   # 단면 무관 참고 벡터(고정 야간)
        self.D6 = self._dem["u6_fixed"]
        self.grid[IN["demand_col"]] = self.D
        self.Dalt = None if not (self.lazy["alt"] and (ROOT / self.lazy["alt"]["file"]).exists()) else "alt"
        # 접속거리(격자 중심 → 연결 도로 정점)
        self.snap_m = np.full(self.nG, np.nan)
        if IN.get("grid_snap_file"):
            sm = pd.read_csv(ODDIR / IN["grid_snap_file"], dtype={"grid_id": str}, usecols=["grid_id", "snap_grid_m"])
            self.snap_m = self.grid[["grid_id"]].merge(sm, on="grid_id", how="left").snap_grid_m.to_numpy(float)
        self.snap_long = self.snap_m > IN.get("snap_long_m", 250)
        self.hours = pd.read_parquet(ROOT / IN["hours"])
        f = self.fac
        self.core = sorted(f[f.peds_tier == "core"].hpid)
        self.basic = sorted(f[f.er_tier == "basic"].hpid)
        self.broad = sorted(f[f.peds_tier == "broad"].hpid)
        self.core_nopolicy = sorted(f[(f.peds_tier == "core") & (f.peds_tier_src != "policy")].hpid)
        extra = set()
        dc = RUN.get("decompose")
        if dc and dc.get("kind") != "inputs":
            fb = pyogrio.read_dataframe(ROOT / dc["base"]["facility"], read_geometry=False, columns=["hpid", "peds_tier", "er_tier"])
            extra = set(fb[(fb.peds_tier == "core") | (fb.er_tier == "basic")].hpid)
        self.fids = sorted(set(self.core) | set(self.basic) | extra)          # 기본 OD 를 읽는 기관
        self.fids_wide = sorted(set(self.fids) | set(self.broad))             # broad 포함 민감도용
        self._cache = {}
        self.load_sec = round(time.time() - t0, 1)

    # ---------------- 수요
    def load_demand(self, file, col):
        """B 수요 → 단면별 {(day_type, weekday, hour): 격자 순 ndarray}. 시간 열이 없으면(옛 수요) 단면 무관 ndarray."""
        d = pd.read_parquet(ROOT / file)
        if "day_type" not in d.columns:
            return self.grid[["grid_id"]].merge(d[["grid_id", col]], on="grid_id", how="left", validate="one_to_one")[col].to_numpy(float)
        d = d[["grid_id", "day_type", "weekday", "hour", col]].copy()
        d["weekday"] = np.where(d.day_type == "wd", d.weekday.astype(object), d.day_type)
        gi = pd.Series(np.arange(self.nG), index=self.grid.grid_id.values)
        d["g"] = gi.reindex(d.grid_id).to_numpy()
        if d.g.isna().any():
            raise SystemExit(f"격자 목록에 없는 grid_id 가 수요에 있음: {file}")
        out = {}
        for k, x in d.groupby(["day_type", "weekday", "hour"], sort=False):
            v = np.full(self.nG, np.nan)
            v[x.g.astype(int).to_numpy()] = x[col].to_numpy(float)
            out[(k[0], k[1], int(k[2]))] = v
        return out

    @staticmethod
    def fixed(dem):
        """단면별 수요 → 고정 야간 분포: 월~일 7개 요일 × fixed_night_hours 시각 단순 평균(공휴일 제외). NaN 은 그대로 전파."""
        if isinstance(dem, np.ndarray):
            return dem
        a, b = RUN.get("fixed_night_hours", [0, 5])
        vs = [v for (dt, wd, hr), v in dem.items() if dt != "hol" and a <= hr <= b]
        return np.mean(np.vstack(vs), axis=0)

    def demand(self, kind, dt, wd, hr):
        """kind: None/'u18' = 기본(demand_mode), 'u6', 'alt', 'v1', 'u18_hourly', 'u18_fixed' … 또는 ndarray."""
        if isinstance(kind, np.ndarray):
            return kind
        kind = kind or "u18"
        if kind in ("u18", "u6", "alt", "v1"):
            kind = f"{kind}_{'hourly' if DEMAND_MODE == 'hourly' else 'fixed'}"
        if kind not in self._dem:
            base = kind.rsplit("_", 1)[0]
            src = self.lazy.get(base)
            if not src:
                raise SystemExit(f"수요 입력 없음: {base}")
            h = self.load_demand(src["file"], src["col"])
            self._dem[f"{base}_hourly"], self._dem[f"{base}_fixed"] = h, self.fixed(h)
        v = self._dem[kind]
        return v if isinstance(v, np.ndarray) else v[(dt, wd, hr)]

    def od_path(self, hour, key=None):
        key = key or IN["od_drive_base"]
        if key == "prev":
            pi = RUN["decompose"]["prev_inputs"]
            return ROOT / pi["od_dir"] / pi["od_drive"].format(hour=hour)
        return ODDIR / IN["od_drive"][key].format(hour=hour)

    def od(self, hour, key=None, wide=False):
        """→ (OD(g, h, t, fids), od_missing bool[nG]) 격자→시간 순 정렬. 캐시: 기본 4개, wide 1개."""
        ck = (hour, key or IN["od_drive_base"], wide)
        if ck in self._cache:
            return self._cache[ck]
        fids = self.fids_wide if wide else self.fids
        d = ds.dataset(self.od_path(hour, key))
        t = d.to_table(columns=["grid_id", "hpid", "time_min"], filter=pc.field("hpid").isin(fids))
        g = pc.index_in(t["grid_id"], value_set=self.gid).to_numpy(zero_copy_only=False)
        h = pc.index_in(t["hpid"], value_set=pa.array(fids)).to_numpy(zero_copy_only=False)
        if np.isnan(g.astype(float)).any():
            raise SystemExit(f"격자 목록에 없는 grid_id 가 OD 에 있음: {self.od_path(hour, key).name}")
        g, h = g.astype(np.int32), h.astype(np.int32)
        tm = t["time_min"].to_numpy().astype(np.float32)
        o = np.lexsort((tm, g))
        allg = pc.index_in(pc.unique(d.to_table(columns=["grid_id"])["grid_id"]), value_set=self.gid).to_numpy(zero_copy_only=False)
        ok = np.zeros(self.nG, bool)
        ok[allg[~np.isnan(allg.astype(float))].astype(int)] = True
        res = (OD(g[o], h[o], tm[o], fids), ~ok)
        same = [k for k in self._cache if k[2] == wide]
        if len(same) >= (1 if wide else 4):
            del self._cache[same[0]]
        self._cache[ck] = res
        return res


@dataclass
class OD:
    g: np.ndarray
    h: np.ndarray
    t: np.ndarray
    fids: list

    def __post_init__(self):
        self.fi = {x: i for i, x in enumerate(self.fids)}

    def mask(self, ids):
        m = np.zeros(len(self.fids), bool)
        m[[self.fi[x] for x in ids if x in self.fi]] = True
        return m


def open_sets(hours, ids, service="outpatient"):
    """운영표 DataFrame → {(day_type, weekday, hour): 문 연 hpid 집합} (ids 안의 기관만)."""
    h = hours[(hours.service == service) & (hours.open == 1) & hours.hpid.isin(set(ids))]
    return {k: set(v) for k, v in h.groupby(KEY).hpid}


@dataclass
class Run:
    """한 시나리오: 운영표에서 만든 문 연 기관 집합 + 수요·가중치·파라미터."""
    label: str
    open_core: dict
    open_er: dict
    D: object = None               # None = 기본 수요(demand_mode), 'u6'·'alt'·'v1'·'u18_fixed' 등 = ctx.demand 종류, ndarray = 단면 무관
    S: dict = None                 # hpid → 공급량(없으면 1)
    beta: float = None
    tau0: float = None
    od_key: str = None
    wide: bool = False
    keep_grid: bool = False
    exclude: np.ndarray = None     # True 격자는 계산에서 뺌(수요 0, 공백 판정 제외)
    meta: dict = field(default_factory=dict)


def make_run(ctx, label, hours, core_ids, er_ids=None, D=None, **kw):
    """운영표 DataFrame 을 받아 Run 을 만든다(시나리오 모듈의 진입점)."""
    return Run(label, open_sets(hours, core_ids, "outpatient"), open_sets(hours, ctx.basic if er_ids is None else er_ids, "er"),
               D, **kw)


# ================================================================== 지표 계산
def tmin_of(od, mask, nG, cap):
    m = mask[od.h] & (od.t <= cap)
    gm, tm = od.g[m], od.t[m]
    out = np.full(nG, np.nan)
    if len(gm):
        u, first = np.unique(gm, return_index=True)
        out[u] = tm[first]
    return out


def e2sfca(od, mask, D, nG, beta, tau0, Svec):
    """R_j = S_j / Σ_k D_k w(t_kj),  A_k = Σ_j R_j w(t_kj) × per_children,  w = exp(-β t), t ≤ tau0.
    → A, 검산 (Σ D·A / per_children, 수요가 닿는 연 기관의 Σ S_j)"""
    m = mask[od.h] & (od.t <= tau0)
    gm, hm = od.g[m], od.h[m]
    w = np.exp(-beta * od.t[m].astype(float))
    denom = np.bincount(hm, weights=D[gm] * w, minlength=len(mask))
    R = np.where(denom > 0, Svec / np.where(denom > 0, denom, 1), 0.0)
    A = np.bincount(gm, weights=R[hm] * w, minlength=nG) * P["per_children"]
    return A, (float(np.nansum(D * A) / P["per_children"]), float(Svec[denom > 0].sum()))


def section(ctx, run, od, miss, dt, wd, hr):
    oc = run.open_core.get((dt, wd, hr), set())
    mask = od.mask(oc)
    Svec = np.ones(len(od.fids)) if run.S is None else np.array([run.S.get(x, 1.0) for x in od.fids])
    tmin = tmin_of(od, mask, ctx.nG, P["tmin_cap_min"])
    tmin_er = tmin_of(od, od.mask(run.open_er.get((dt, wd, hr), set())), ctx.nG, P["tmin_cap_min"])
    D = ctx.demand(run.D, dt, wd, hr)
    excl = miss | np.isnan(D)
    if run.exclude is not None:
        excl = excl | run.exclude
    A, chk = e2sfca(od, mask, np.where(excl, 0.0, D), ctx.nG, run.beta or P["beta"], run.tau0 or P["tau0_min"], Svec)
    r = pd.DataFrame({"grid_id": ctx.grid.grid_id.values, "day_type": dt, "weekday": wd, "hour": hr,
                      "child_u18": D, "A_e2sfca": A, "tmin_car": tmin})
    for x in THR:
        r[f"covered_{x}"] = (tmin <= x).astype(float)
    r["tmin_er_car"] = tmin_er
    for x in ERT:
        r[f"covered_er_{x}"] = (tmin_er <= x).astype(float)
    r["od_missing"] = miss.astype(int)
    r["snap_long"] = ctx.snap_long.astype(int)
    r["excluded"] = excl.astype(int)
    cols = ["A_e2sfca", "tmin_car", "tmin_er_car"] + [f"covered_{x}" for x in THR] + [f"covered_er_{x}" for x in ERT]
    r.loc[excl, cols] = np.nan
    return r, len(oc), chk


def gaps(r):
    ex = r.excluded if "excluded" in r else r.od_missing
    v = r[ex == 0]
    out = {f"gap_{x}": float((v.child_u18 * (1 - v[f"covered_{x}"])).sum()) for x in THR}
    for x in ERT:
        out[f"gap_er_{x}"] = float((v.child_u18 * (1 - v[f"covered_er_{x}"])).sum())
    out["od_missing_children"] = float(r[r.od_missing == 1].child_u18.sum())
    out["excluded_grids"] = int((ex == 1).sum())
    out["excluded_children"] = float(r[ex == 1].child_u18.sum())          # NaN 수요는 0 으로 셈
    if "snap_long" in r:
        b = P["gap_base_min"]
        sl = v[v.snap_long == 1]
        out["snap_long_children"] = float(sl.child_u18.sum())
        out[f"gap_{b}_snap_long"] = float((sl.child_u18 * (1 - sl[f"covered_{b}"])).sum())
    tot = float(v.child_u18.sum())
    out["demand_valid"] = tot
    out["A_child_weighted"] = float(np.average(v.A_e2sfca, weights=v.child_u18)) if tot > 0 else np.nan
    return out


def compute(ctx, runs, sections):
    """runs × sections. 시각마다 OD 를 한 번 읽어 모든 run 에 쓴다.
    → {label: {"rows": [단면 요약 dict], "grid": [단면 격자 DataFrame](keep_grid 일 때), "check": 최대 검산 오차}}"""
    res = {r.label: {"rows": [], "grid": [], "check": 0.0} for r in runs}
    for hr in sorted({s[2] for s in sections}):
        secs = [s for s in sections if s[2] == hr]
        for run in runs:
            od, miss = ctx.od(hr, run.od_key, run.wide)
            for dt, wd, _ in secs:
                r, n, chk = section(ctx, run, od, miss, dt, wd, hr)
                g = gaps(r)
                g.update({"scenario": run.label, "day_type": dt, "weekday": wd, "hour": hr, "open_core": n,
                          "od_missing_grids": int(miss.sum()), "snap_long_grids": int(ctx.snap_long.sum())})
                res[run.label]["rows"].append(g)
                res[run.label]["check"] = max(res[run.label]["check"], abs(chk[0] - chk[1]))
                if run.keep_grid:
                    res[run.label]["grid"].append(r)
    return res


def spear(a, b):
    """스피어만 순위 상관(scipy 없이: 순위의 피어슨 상관)."""
    if len(a) < 3:
        return np.nan
    return float(pd.Series(a).rank().corr(pd.Series(b).rank()))


def wd_mean(df, by=("scenario",)):
    """단면 요약 행 → 평일(월~금) 평균 행(weekday='wd') 추가."""
    by = list(by)
    num = [c for c in df.columns if c not in by + KEY and pd.api.types.is_numeric_dtype(df[c])]
    w = df[df.day_type == "wd"].groupby(by + ["hour"], sort=False)[num].mean().reset_index()
    w["day_type"], w["weekday"] = "wd", "wd"
    return pd.concat([df, w[df.columns]], ignore_index=True)


def gu_table(acc, grid):
    a = acc.join(grid.set_index("grid_id")[["gu_cd", "gu_nm"]], on="grid_id")
    return a.groupby(["gu_cd", "gu_nm"] + KEY, sort=False).apply(lambda r: pd.Series({**gaps(r), "child_u18": float(r.child_u18.sum())}),
                                                               include_groups=False).reset_index()


def peds_S(fac):
    """S_j = 소아청소년과 전문의 수(전문과목 기준, 없으면 진료과목 기준). 0·결측은 1(문 연 기관은 진료의 1명 이상)."""
    s = pd.to_numeric(fac.peds_sdr_cnt_spc, errors="coerce").fillna(pd.to_numeric(fac.peds_sdr_cnt, errors="coerce")).fillna(0)
    return dict(zip(fac.hpid, np.maximum(s.to_numpy(float), 1.0))), int((s < 1).sum())


# ================================================================== 단계
def stage_check(ctx):
    rep, bad = {"created": time.strftime("%Y-%m-%d %H:%M"), "files": {}}, []
    files = {k: ROOT / IN[k] for k in ("grid", "facility", "hours", "demand_file", "pharmacy_point", "pharmacy_hours")}
    files.update({k: ODDIR / IN[k] for k in ("od_walk_pharmacy_10", "od_walk_pharmacy_30")})
    for k, p in files.items():
        rep["files"][k] = p.exists()
        if not p.exists():
            bad.append(f"파일 없음: {k}")
    for key in IN["od_drive"]:
        ex = [ctx.od_path(h, key).exists() for h in range(24)]
        rep["files"][f"od_{key}"] = f"{sum(ex)}/24"
        if key == IN["od_drive_base"] and not all(ex):
            bad.append(f"기본 OD 파일 부족: {key} {sum(ex)}/24")
    f, H = ctx.fac, ctx.hours
    rep["facility"] = {"rows": len(f), "hpid_dup": int(f.hpid.duplicated().sum()), "core": len(ctx.core), "basic": len(ctx.basic),
                       "broad": len(ctx.broad), "core_nopolicy": len(ctx.core_nopolicy),
                       "policy_type": f.policy_type.value_counts().to_dict()}
    k5 = ["hpid", "service"] + KEY
    rep["hours"] = {"rows": len(H), "key_dup": int(H.duplicated(k5).sum()), "hpid_not_in_facility": int((~H.hpid.isin(f.hpid)).sum()),
                    "source": H.source.value_counts().to_dict()}
    allsec = SECTIONS + [("hol", "hol", h) for h in range(24)]
    tu = np.array([np.nansum(ctx.demand("u18", *k)) for k in allsec])
    t6 = np.array([np.nansum(ctx.demand("u6", *k)) for k in allsec])
    nmiss = sum(int(np.isnan(ctx.demand("u18", *k)).sum()) for k in allsec)
    rep["demand"] = {"mode": DEMAND_MODE, "grid_rows": ctx.nG, "sections": len(allsec), "missing_cells": nmiss,
                     "child_u18": round(float(tu.mean()), 3), "child_u18_min_max": [round(float(tu.min()), 3), round(float(tu.max()), 3)],
                     "child_u6": round(float(t6.mean()), 3), "child_u6_min_max": [round(float(t6.min()), 3), round(float(t6.max()), 3)],
                     "alt": "입력 없음" if ctx.Dalt is None else round(float(np.mean([np.nansum(ctx.demand("alt", *k)) for k in allsec])), 3)}
    exp = IN.get("demand_expected") or {}
    for c, v in exp.items():
        mm = rep["demand"].get(f"{c}_min_max")
        if mm is None or max(abs(mm[0] - v), abs(mm[1] - v)) > 0.5:
            bad.append(f"수요 합계 {c} {mm} ≠ {v}")
    for c, n in (("hpid_dup", rep["facility"]["hpid_dup"]), ("hours key_dup", rep["hours"]["key_dup"]),
                 ("hours hpid 밖", rep["hours"]["hpid_not_in_facility"]), ("수요 결측", rep["demand"]["missing_cells"])):
        if n:
            bad.append(f"{c} {n}")
    # OD: 행 수(json), 누락 기관·격자
    js = ODDIR / IN["od_summary_json"] if IN.get("od_summary_json") else None
    jj = json.loads(js.read_text(encoding="utf-8")) if js and js.exists() else {}
    if "od_rows_by_hour_within_45min" in jj:                    # C 1204 형식: {"h00": n}
        exp_rows = {k: {f"{h:02d}": jj["od_rows_by_hour_within_45min"].get(f"h{h:02d}") for h in range(24)} for k in IN["od_drive"]}
    else:
        exp_rows = jj.get("od_rows_by_snap_limit_and_hour", {})
    need = set(ctx.core) | set(ctx.basic)
    miss_fac, miss_grid, rows = {}, {}, {}
    for key in IN["od_drive"]:
        for h in range(24):
            p = ctx.od_path(h, key)
            if not p.exists():
                continue
            d = ds.dataset(p)
            n = d.count_rows()
            lim = key if key in exp_rows else key.replace("snap", "")
            e = exp_rows.get(lim, {}).get(f"{h:02d}")
            rows[f"{key}_h{h:02d}"] = (n, e)
            if e is not None and n != e:
                bad.append(f"OD 행 수 {p.name}: {n} ≠ json {e}")
            if key == IN["od_drive_base"]:
                hp = set(pc.unique(d.to_table(columns=["hpid"])["hpid"]).to_pylist())
                for x in need - hp:
                    miss_fac.setdefault(x, []).append(h)
                od, miss = ctx.od(h)
                for gi in np.flatnonzero(miss):
                    miss_grid[gi] = miss_grid.get(gi, 0) + 1
    rep["od_rows"] = {k: {"rows": a, "json": b} for k, (a, b) in rows.items()}
    mf = f[f.hpid.isin(miss_fac)][["hpid", "name", "peds_tier", "er_tier", "policy_type", "gu_nm"]].assign(
        hours_missing=lambda x: x.hpid.map(lambda h: len(miss_fac[h])))
    mg = ctx.grid.iloc[sorted(miss_grid)][["grid_id", "gu_nm", IN["demand_col"]]].assign(hours_missing=[miss_grid[i] for i in sorted(miss_grid)])
    save_csv(mf, f"check_od_missing_facilities_{TAG}.csv")
    save_csv(mg, f"check_od_missing_grids_{TAG}.csv")
    # 고립 core: 21시 30분 권역 격자 수
    od, miss = ctx.od(21)
    m = (od.t <= P["tau0_min"])
    cnt = pd.Series(od.h[m]).map(dict(enumerate(od.fids))).value_counts()
    iso = [x for x in ctx.core if 0 < cnt.get(x, 0) < RUN["isolated_max_grids"]]
    isodf = f[f.hpid.isin(iso)][["hpid", "name", "gu_nm"]].assign(grids_30min_h21=lambda x: x.hpid.map(cnt))
    rep["od_missing_facilities"] = mf.to_dict("records")
    rep["od_missing_grids"] = {"n_grids": len(mg), "children": round(float(mg[IN["demand_col"]].sum()), 1),
                               "every_hour": int((mg.hours_missing == 24).sum())}
    rep["isolated_core"] = isodf.to_dict("records")
    sl = ctx.grid[ctx.snap_long][["grid_id", "gu_nm"]].assign(snap_grid_m=ctx.snap_m[ctx.snap_long], child_u18_ref=ctx.D[ctx.snap_long])
    save_csv(sl.sort_values("snap_grid_m", ascending=False), f"check_snap_long_grids_{TAG}.csv")
    rep["snap_long"] = {"threshold_m": IN.get("snap_long_m", 250), "n_grids": int(ctx.snap_long.sum()),
                        "children_fixed_night": round(float(np.nansum(sl.child_u18_ref)), 1),
                        "snap_missing": int(np.isnan(ctx.snap_m).sum()), "max_m": round(float(np.nanmax(ctx.snap_m)), 2)}
    rep["problems"] = bad
    (OUT / f"check_inputs_{TAG}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"[check] 시설 {len(f)}·core {len(ctx.core)}·basic {len(ctx.basic)}, 운영표 {len(H):,}행, 수요 u18 {rep['demand']['child_u18']:,} "
        f"u6 {rep['demand']['child_u6']:,}, OD 파일 {[(k, rep['files'][f'od_{k}']) for k in IN['od_drive']]}")
    log(f"  OD 누락 core·basic {len(mf)}곳: {mf[['hpid', 'name', 'hours_missing']].values.tolist()}")
    log(f"  OD 누락 격자 {len(mg)} (아동 {rep['od_missing_grids']['children']:,}), 고립 core {isodf.values.tolist()}")
    log(f"  수요 {DEMAND_MODE}: 단면 {len(allsec)}개 u18 합 {rep['demand']['child_u18_min_max']}, u6 {rep['demand']['child_u6_min_max']}, 결측 칸 {nmiss}")
    log(f"  snap_long {rep['snap_long']}")
    log("  문제:", bad or "없음")
    if bad:
        raise SystemExit("입력 점검 실패 — 멈춤")
    return rep


def stage_indicators(ctx):
    t0 = time.time()
    run = make_run(ctx, "base", ctx.hours, ctx.core, keep_grid=True)
    res = compute(ctx, [run], SECTIONS)["base"]
    acc = pd.concat(res["grid"], ignore_index=True)
    num = ["child_u18", "A_e2sfca", "tmin_car"] + [f"covered_{x}" for x in THR] + ["tmin_er_car"] + [f"covered_er_{x}" for x in ERT]
    wdm = acc[acc.day_type == "wd"].groupby(["grid_id", "hour"], sort=False).agg(
        {**{c: "mean" for c in num}, "od_missing": "max", "snap_long": "max", "excluded": "max"}).reset_index()
    wdm["day_type"], wdm["weekday"] = "wd", "wd"
    acc = pd.concat([acc, wdm[acc.columns]], ignore_index=True)
    for c in ("grid_id", "day_type", "weekday"):
        acc[c] = acc[c].astype("string")
    acc["hour"] = acc.hour.astype("int8")
    for c in ("od_missing", "snap_long", "excluded"):
        acc[c] = acc[c].astype("int8")
    acc.to_parquet(OUT / f"access_grid_time_{TAG}.parquet", index=False)
    seoul = wd_mean(pd.DataFrame(res["rows"])).drop(columns="scenario")
    save_csv(seoul, f"summary_seoul_time_{TAG}.csv")
    gu = gu_table(acc, ctx.grid)
    og = ctx.fac.set_index("hpid").gu_cd
    oc = pd.DataFrame([{"gu_cd": og[h], "day_type": dt, "weekday": wd, "hour": hr} for (dt, wd, hr), s in run.open_core.items() for h in s])
    oc = oc.groupby(["gu_cd"] + KEY).size().rename("open_core").reset_index()
    ocw = oc[oc.day_type == "wd"].groupby(["gu_cd", "hour"]).open_core.sum().div(5).reset_index().assign(day_type="wd", weekday="wd")
    gu = gu.merge(pd.concat([oc, ocw[oc.columns]]), on=["gu_cd"] + KEY, how="left")
    save_csv(gu, f"summary_gu_time_{TAG}.csv")
    pick = [("wd", "wd", h) for h in (9, 14, 19, 21, 23)] + [("sun", "sun", 14), ("sun", "sun", 21)]
    cmp = seoul.set_index(KEY).loc[pick][[f"gap_{x}" for x in THR] + [f"gap_er_{x}" for x in ERT] +
                                         ["snap_long_children", f"gap_{P['gap_base_min']}_snap_long", "open_core"]].round(0).reset_index()
    save_csv(cmp, f"threshold_compare_{TAG}.csv")
    meta = {"sections": len(SECTIONS), "rows": len(acc), "e2sfca_check_max_abs": res["check"], "sec": round(time.time() - t0, 1)}
    log(f"[indicators] {len(SECTIONS)} 단면, 격자 행 {len(acc):,}, 검산 최대 오차 {res['check']:.2e}, {meta['sec']}초")
    log(cmp.to_string(index=False))
    return meta


def link_pairs():
    p30 = pd.read_parquet(ODDIR / IN["od_walk_pharmacy_30"], columns=["hpid", "ph_id", "time_min"])
    night = set(pyogrio.read_dataframe(ROOT / IN["pharmacy_point"], read_geometry=False, columns=["ph_id", "is_public_night"])
                .query("is_public_night == 1").ph_id)
    return p30.assign(night=p30.ph_id.isin(night)), night


def link_table(open_core, ph_open, pairs, sections):
    """문 연 core × 단면 → 같은 시각 문 연 약국까지 최단 도보 시간(전체·공공심야 제외)."""
    rows = []
    for dt, wd, hr in sections:
        oc = open_core.get((dt, wd, hr), set())
        if not oc:
            continue
        po = ph_open.get((dt, wd, hr), set())
        x = pairs[pairs.hpid.isin(oc) & pairs.ph_id.isin(po)]
        t_all = x.groupby("hpid").time_min.min()
        t_non = x[~x.night].groupby("hpid").time_min.min()
        for h in sorted(oc):
            rows.append((h, dt, wd, hr, t_all.get(h, np.nan), t_non.get(h, np.nan)))
    L = pd.DataFrame(rows, columns=["hpid"] + KEY + ["walk_min", "walk_min_no_night"])
    for m in (P["link_walk_min"], RUN["sens"]["walk_link_alt_min"], P["link_walk_sens_min"]):
        L[f"link_{m}"] = (L.walk_min <= m).astype(float)
        L[f"link_{m}_no_night"] = (L.walk_min_no_night <= m).astype(float)
    return L


def stage_link(ctx):
    pairs, night = link_pairs()
    PH = pd.read_parquet(ROOT / IN["pharmacy_hours"])
    ph_open = {k: set(v) for k, v in PH[PH.open == 1].groupby(KEY).ph_id}
    oc = open_sets(ctx.hours, ctx.core)
    L = link_table(oc, ph_open, pairs, SECTIONS)
    lc = [c for c in L.columns if c.startswith("link_")]
    S = L.groupby(KEY)[lc].mean().add_prefix("rate_").reset_index()
    S["open_core"] = L.groupby(KEY).size().values
    Sw = L[L.day_type == "wd"].groupby("hour")[lc].mean().add_prefix("rate_").reset_index()   # 평일 = (기관, 요일) 칸 평균
    Sw["open_core"] = L[L.day_type == "wd"].groupby("hour").size().values / len(WD)
    S = pd.concat([S, Sw.assign(day_type="wd", weekday="wd")[S.columns]], ignore_index=True)
    w = L[L.day_type == "wd"].groupby(["hpid", "hour"])[lc].mean().reset_index().assign(day_type="wd", weekday="wd")
    L = pd.concat([L, w], ignore_index=True)
    L.to_parquet(OUT / f"link_facility_time_{TAG}.parquet", index=False)
    save_csv(S, f"summary_link_time_{TAG}.csv")
    no_ph = len(set(ctx.core) - set(pairs.hpid))
    x = S[(S.weekday.isin(["wd", "sun"])) & S.hour.isin([21, 23])]
    log(f"[link] 공공심야약국 {len(night)}곳, 30분 안 약국이 하나도 없는 core {no_ph}곳")
    log(x.round(3).to_string(index=False))
    return {"public_night": len(night), "core_without_pharmacy_30": no_ph}


def sens_sections():
    out = []
    for dt, hr in RUN["sens_sections"]:
        out += [("wd", w, hr) for w in WD] if dt == "wd" else [(dt, dt, hr)]
    return out


def walk_access(ctx, hours, core_ids, secs):
    """이동 도보 민감도: 격자에서 그 시각 문 연 core 외래까지 도보 X분(15·20) 안에 하나도 없으면 공백.
    입력 od_walk(격자→기관 도보, 30분 이내 저장본, 시각 무관). 도보 OD 에 한 행도 없는 격자는 판정에서 빼고 따로 센다.
    od_walk 에 없는 core(보행망 고립)가 그 시각 문을 열면, 그 기관에서 직선거리 (보행 속도 × X분) 안의 공백 격자 아동을
    '과대 추정 가능 상한'으로 센다(직선거리 ≤ 망 거리이므로 상한).
    → {"seoul", "gu", "missing_core"} DataFrame (평일 = 월~금 평균 행 포함) 또는 입력이 없으면 None"""
    f = ODDIR / IN.get("od_walk", "")
    if not IN.get("od_walk") or not f.exists():
        return None
    mins = RUN["sens"]["walk_access_min"]
    t = pd.read_parquet(f, columns=["grid_id", "hpid", "time_min"])
    gi = pd.Series(np.arange(ctx.nG), index=ctx.grid.grid_id.values)
    has = np.zeros(ctx.nG, bool)
    has[gi.reindex(t.grid_id.unique()).dropna().astype(int).to_numpy()] = True
    miss = ~has
    walk_h = set(t.hpid)
    core_missing = [h for h in core_ids if h not in walk_h]
    t = t[t.hpid.isin(set(core_ids))]
    t = t.assign(g=gi.reindex(t.grid_id).to_numpy()).dropna(subset=["g"])
    t["g"] = t.g.astype(int)
    oc = open_sets(hours, core_ids)
    # 누락 core 영향 상한용: 격자 중심 ↔ 누락 core 직선거리
    fac = ctx.fac.set_index("hpid")
    cen = ctx.grid.geometry.centroid
    fpt = gpd.GeoSeries(fac.loc[core_missing].geometry, crs=ctx.fac.crs).to_crs(ctx.grid.crs)
    dist = {h: cen.distance(p).to_numpy() for h, p in fpt.items()}
    v = IN.get("walk_speed_m_per_min", 80)
    gu = ctx.grid.gu_nm.to_numpy()
    rows, grows, mrows = [], [], []
    for dt, wd, hr in secs:
        D = ctx.demand(None, dt, wd, hr)
        o = oc.get((dt, wd, hr), set())
        x = t[t.hpid.isin(o)]
        tmin = np.full(ctx.nG, np.inf)
        if len(x):
            m = x.groupby("g").time_min.min()
            tmin[m.index.to_numpy()] = m.to_numpy()
        om = sorted(set(core_missing) & o)
        r = {"day_type": dt, "weekday": wd, "hour": hr, "open_core": len(o), "walk_open_core_missing": len(om),
             "walk_missing_grids": int(miss.sum()), "walk_missing_children": float(D[miss].sum()),
             "walk_demand_valid": float(D[~miss].sum())}
        for X in mins:
            gap = (~miss) & (tmin > X)
            r[f"walk_gap_{X}"] = float(D[gap].sum())
            r[f"walk_pct_{X}"] = 100 * r[f"walk_gap_{X}"] / r["walk_demand_valid"]
            r[f"walk_gap_{X}_incl_missing"] = r[f"walk_gap_{X}"] + r["walk_missing_children"]
            near = np.zeros(ctx.nG, bool)
            for h in om:
                near |= dist[h] <= v * X
                mrows.append({"day_type": dt, "weekday": wd, "hour": hr, "min": X, "hpid": h, "name": fac.at[h, "name"],
                              "gu_nm": fac.at[h, "gu_nm"], "open": 1,
                              "gap_children_within_euclid": float(D[gap & (dist[h] <= v * X)].sum())})
            r[f"walk_gap_{X}_missing_core_upper"] = float(D[gap & near].sum())
            g = pd.DataFrame({"gu_nm": gu, "D": D, "valid": ~miss, "gap": gap})
            gg = g.groupby("gu_nm").apply(lambda q: pd.Series({"child_u18": q.D.sum(), "valid_children": q.D[q.valid].sum(),
                                                               "walk_missing_children": q.D[~q.valid].sum(), "gap": q.D[q.gap].sum()}),
                                          include_groups=False).reset_index()
            grows.append(gg.assign(day_type=dt, weekday=wd, hour=hr, min=X))
        for h in sorted(set(core_missing) - o):
            mrows.append({"day_type": dt, "weekday": wd, "hour": hr, "min": np.nan, "hpid": h, "name": fac.at[h, "name"],
                          "gu_nm": fac.at[h, "gu_nm"], "open": 0, "gap_children_within_euclid": 0.0})
        rows.append(r)
    S = wd_mean(pd.DataFrame(rows).assign(scenario="walk"))
    S = S[S.weekday.isin(["wd", "sat", "sun", "hol"])].drop(columns="scenario")
    G = pd.concat(grows, ignore_index=True)
    G = wd_mean(G.assign(scenario="walk"), by=("scenario", "gu_nm", "min"))
    G = G[G.weekday.isin(["wd", "sat", "sun", "hol"])].drop(columns="scenario")
    G["pct"] = 100 * G.gap / G.valid_children
    G["rank"] = G.groupby(KEY + ["min"]).pct.rank(ascending=False, method="min").astype(int)
    M = pd.DataFrame(mrows)                                   # 요일별(월~금 따로) 기록
    return {"seoul": S, "gu": G.sort_values(KEY + ["min", "rank"]), "missing_core": M, "core_missing": core_missing}


def stage_sens(ctx):
    t0 = time.time()
    secs = sens_sections()
    sv = RUN["sens"]
    S, n0 = peds_S(ctx.fac)
    runs = [make_run(ctx, "base", ctx.hours, ctx.core, keep_grid=True),
            make_run(ctx, "S_j=소아 전문의 수", ctx.hours, ctx.core, S=S, keep_grid=True,
                     meta={"note": f"S_j = 소아청소년과 전문의 수(0·결측 {n0}곳은 1). A 단위 = 아동 1천 명당 전문의"})]
    runs += [make_run(ctx, f"β×{f}", ctx.hours, ctx.core, beta=P["beta"] * f, keep_grid=True) for f in sv["beta_factors"]]
    runs += [make_run(ctx, f"상한 {sv['tau0_alt_min']}분", ctx.hours, ctx.core, tau0=sv["tau0_alt_min"], keep_grid=True),
             make_run(ctx, "child_u6", ctx.hours, ctx.core, D="u6", keep_grid=True,
                      meta={"note": "수요·공백 아동 수 단위 = 0~5세"}),
             make_run(ctx, f"정책 예외 제외(core {len(ctx.core_nopolicy)})", ctx.hours, ctx.core_nopolicy, keep_grid=True,
                      meta={"note": "peds_tier_src='policy' 인 core 제외"})]
    skipped = []
    runs.append(make_run(ctx, f"접속 {IN.get('snap_long_m', 250)}m 초과 제외", ctx.hours, ctx.core, exclude=ctx.snap_long, keep_grid=True,
                         meta={"note": f"snap_grid_m > {IN.get('snap_long_m', 250)} 격자 {int(ctx.snap_long.sum())}개를 수요·공백에서 뺌(excluded_*)"}))
    if ctx.Dalt is not None:
        runs.append(make_run(ctx, "대체값 수요", ctx.hours, ctx.core, D="alt", keep_grid=True,
                             meta={"note": f"{Path(IN['demand_alt']['file']).name} {IN['demand_alt']['col']}(전체연령 생활인구 배분)"}))
    else:
        skipped.append(("대체값 수요", "입력 없음(analysis_run.inputs.demand_alt)"))
    if ctx.lazy.get("v1") and (ROOT / ctx.lazy["v1"]["file"]).exists():
        runs.append(make_run(ctx, "보정 전 수요(v1)", ctx.hours, ctx.core, D="v1", keep_grid=True,
                             meta={"note": f"{Path(IN['demand_v1_file']).name}: NaN 격자는 계산에서 뺌(excluded_grids)"}))
    else:
        skipped.append(("보정 전 수요(v1)", "입력 없음(analysis_run.inputs.demand_v1_file)"))
    res = compute(ctx, runs, secs)
    # 무거운 것은 따로(넓은 OD 1개 캐시)
    res.update(compute(ctx, [make_run(ctx, f"broad 포함(+{len(ctx.broad)})", ctx.hours, sorted(set(ctx.core) | set(ctx.broad)),
                                      wide=True, keep_grid=True)], secs))
    hol = [("hol", "hol", h) for h in sv["holiday_hours"]]
    res.update({"공휴일": compute(ctx, [make_run(ctx, "공휴일", ctx.hours, ctx.core, keep_grid=True)], hol)["공휴일"]})
    # 요약
    rows = []
    base_gu = None
    for lab, rr in res.items():
        df = pd.DataFrame(rr["rows"])
        if not len(df):
            continue
        for c in [c for c in df.columns if c.startswith("gap_")]:
            df[c.replace("gap_", "pct_")] = 100 * df[c] / df.demand_valid
        acc = pd.concat(rr["grid"], ignore_index=True)
        gu = gu_table(acc, ctx.grid)
        gu = gu.assign(pct15=100 * gu.gap_15 / gu.child_u18)
        gm = wd_mean(gu.drop(columns=["gu_nm"]).assign(scenario=lab), by=("scenario", "gu_cd"))
        gm = gm[gm.weekday.isin(["wd", "sun", "hol"])]
        if lab == "base":
            base_gu = gm
        d = wd_mean(df)
        d = d[d.weekday.isin(["wd", "sun", "hol"])].copy()
        rho = []
        for r in d.itertuples(index=False):
            ref_dt = "sun" if r.day_type == "hol" else r.day_type
            b = base_gu[(base_gu.day_type == ref_dt) & (base_gu.hour == r.hour)].set_index("gu_cd")
            s = gm[(gm.day_type == r.day_type) & (gm.hour == r.hour)].set_index("gu_cd")
            j = b[["A_child_weighted", "pct15"]].merge(s[["A_child_weighted", "pct15"]], left_index=True, right_index=True, suffixes=("", "_s"))
            rho.append((spear(j.A_child_weighted, j.A_child_weighted_s), spear(j.pct15, j.pct15_s)))
        d["rho_gu_A_vs_base"], d["rho_gu_gap15pct_vs_base"] = [x[0] for x in rho], [x[1] for x in rho]
        d["check_max_abs"] = rr["check"]
        d["note"] = next((r.meta.get("note", "") for r in runs if r.label == lab), "")
        rows.append(d)
    out = pd.concat(rows, ignore_index=True)
    # 이동 도보 15·20분(격자 → 문 연 core 외래 도보)
    wk = walk_access(ctx, ctx.hours, ctx.core, secs)
    if wk is not None:
        ws = wk["seoul"].merge(out[out.scenario == "base"][KEY + ["gap_15", "pct_15", "demand_valid", "excluded_children"]]
                               .rename(columns={"gap_15": "drive_gap_15", "pct_15": "drive_pct_15", "demand_valid": "drive_demand_valid",
                                                "excluded_children": "drive_excluded_children"}), on=KEY, how="left")
        save_csv(ws.round(4), f"sensitivity_walk_{TAG}.csv")
        save_csv(wk["gu"].round(4), f"sensitivity_walk_gu_{TAG}.csv")
        save_csv(wk["missing_core"].round(2), f"sensitivity_walk_missing_core_{TAG}.csv")
        log(f"[sens] 이동 도보: od_walk 에 없는 core {len(wk['core_missing'])}곳 {wk['core_missing']}")
        log(ws.round(1).to_string(index=False))
        out = pd.concat([out, ws.assign(scenario="이동 도보(격자→core)",
                                        note="도보 OD 한 행도 없는 격자는 판정에서 뺌(walk_missing_children)")
                         [["scenario"] + KEY + [c for c in ws.columns if c.startswith(("walk_", "open_core"))] + ["note"]]],
                        ignore_index=True)
    else:
        skipped.append(("이동 도보", "입력 없음(" + IN.get("od_walk", "analysis_run.inputs.od_walk") + ")"))
    # 조제 연계 20분 — 기본 운영표·시각 그대로, 진료→조제 연계 기준만 바꿈(값은 base 행의 base_link_* 열)
    pairs, _ = link_pairs()
    PH = pd.read_parquet(ROOT / IN["pharmacy_hours"])
    ph_open = {k: set(v) for k, v in PH[PH.open == 1].groupby(KEY).ph_id}
    L = link_table(open_sets(ctx.hours, ctx.core), ph_open, pairs, secs)
    lc = [c for c in L.columns if c.startswith("link_")]
    Lw = L.assign(weekday=L.day_type).groupby(["day_type", "weekday", "hour"])[lc].mean().reset_index()
    out = out.merge(Lw.rename(columns={c: f"base_{c}" for c in lc}), on=KEY, how="left")
    for lab, why in skipped:
        out = pd.concat([out, pd.DataFrame([{"scenario": lab, "note": why}])], ignore_index=True)
    first = ["scenario", "day_type", "weekday", "hour", "open_core", "gap_15", "pct_15", "gap_20", "pct_20", "gap_30", "gap_er_15",
             "A_child_weighted", "rho_gu_A_vs_base", "rho_gu_gap15pct_vs_base", "demand_valid", "excluded_grids", "excluded_children", "note"]
    out = out[[c for c in first if c in out] + [c for c in out.columns if c not in first]]
    save_csv(out, f"sensitivity_{TAG}.csv")
    log(f"[sens] 시나리오 {len(res)}개 + 건너뜀 {skipped}, {time.time() - t0:.0f}초")
    log(out[["scenario", "day_type", "hour", "open_core", "gap_15", "pct_15", "A_child_weighted", "rho_gu_A_vs_base"]].round(3).to_string(index=False))
    return {"skipped": skipped, "S_zero_to_one": n0}


def stage_decompose_inputs(ctx, dc):
    """v1.1 → v1.2 원인별(공급 같음): 0 이전 OD·이전 수요 → ① C OD 교체 → ② 격자·수요 교체(고정 야간) → ③ 시간별 수요."""
    pi = dc["prev_inputs"]
    old = ctx.load_demand(pi["demand_file"], pi["demand_col"])
    steps = [("0 v1.1 입력(이전 OD·이전 수요)", dict(D=old, od_key="prev")),
             ("1 +C OD 교체", dict(D=old)),
             ("2 +격자·수요 교체(고정 야간)", dict(D="u18_fixed")),
             ("3 +시간별 수요", dict(D="u18_hourly"))]
    runs = [make_run(ctx, lab, ctx.hours, ctx.core, **kw) for lab, kw in steps]
    secs = SECTIONS + [("hol", "hol", h) for h in range(24)]
    res = compute(ctx, runs, secs)
    D = wd_mean(pd.concat([pd.DataFrame(v["rows"]) for v in res.values()], ignore_index=True))
    D = D[D.weekday.isin(["wd", "sat", "sun", "hol"])]
    labs = [r.label for r in runs]
    out = {}
    for col in ("gap_15", "gap_20", "gap_30", "open_core", "A_child_weighted", "od_missing_children", "demand_valid"):
        W = D.pivot_table(index=["day_type", "hour"], columns="scenario", values=col).reset_index()[["day_type", "hour"] + labs]
        if col.startswith("gap"):
            for a, b in zip(labs, labs[1:]):
                W[f"Δ {b}"] = W[b] - W[a]
            W["누적 Δ"] = W[labs[-1]] - W[labs[0]]
        out[col] = W
        save_csv(W, f"decompose_{col}_{TAG}.csv")
    # 재현 대조: 0단계 = v1.1 결과, 마지막(이번 수요 방식) = 이번 버전 결과
    pv = RUN.get("prev") or {}
    chk = {}
    pf = ROOT / pv.get("dir", "") / f"summary_seoul_time_{pv.get('tag', '')}.csv"
    if pf.exists():
        s0 = pd.read_csv(pf)
        s0 = s0[s0.weekday.isin(["wd", "sat", "sun"])].set_index(["day_type", "hour"]).gap_15
        w0 = out["gap_15"].set_index(["day_type", "hour"])[labs[0]]
        chk["step0_vs_prev_max_abs"] = float((w0.reindex(s0.index) - s0).abs().max())
    me = labs[3] if DEMAND_MODE == "hourly" else labs[2]
    sf = OUT / f"summary_seoul_time_{TAG}.csv"
    if sf.exists():
        s1 = pd.read_csv(sf)
        s1 = s1[s1.weekday.isin(["wd", "sat", "sun"])].set_index(["day_type", "hour"]).gap_15
        chk["this_mode_step_vs_now_max_abs"] = float((out["gap_15"].set_index(["day_type", "hour"])[me].reindex(s1.index) - s1).abs().max())
    log(f"[decompose] 원인별 분해 {labs}, 대조 {chk}")
    W = out["gap_15"]
    log(W[(W.day_type == "wd") & W.hour.isin([21, 23]) | (W.day_type == "sun") & W.hour.isin([14, 21])].round(0).to_string(index=False))
    return chk


def stage_decompose(ctx):
    dc = RUN.get("decompose")
    if not dc:
        log("[decompose] 설정 없음 — 건너뜀")
        return {}
    if dc.get("kind") == "inputs":
        return stage_decompose_inputs(ctx, dc)
    fb = pyogrio.read_dataframe(ROOT / dc["base"]["facility"], read_geometry=False)
    hb = pd.read_parquet(ROOT / dc["base"]["hours"])
    core = set(fb[fb.peds_tier == "core"].hpid)
    basic = sorted(fb[fb.er_tier == "basic"].hpid)
    hours = hb
    runs = [make_run(ctx, "0 이전 버전 입력", hours, sorted(core), er_ids=basic)]
    for i, st in enumerate(dc["steps"], 1):
        if st.get("hours_from_new"):
            ids = set(st["hours_from_new"])
            hours = pd.concat([hours[~hours.hpid.isin(ids)], ctx.hours[ctx.hours.hpid.isin(ids)]], ignore_index=True)
        if st.get("facility_from_new"):
            nf = ctx.fac.set_index("hpid")
            core = core | {h for h in st["facility_from_new"] if nf.at[h, "peds_tier"] == "core"}
            ids = set(st["facility_from_new"])
            hours = pd.concat([hours[~hours.hpid.isin(ids)], ctx.hours[ctx.hours.hpid.isin(ids)]], ignore_index=True)
        runs.append(make_run(ctx, f"{i} +{st['label']}", hours, sorted(core), er_ids=basic))
    final = make_run(ctx, "= 이번 버전 입력", ctx.hours, ctx.core)
    secs = SECTIONS + [("hol", "hol", h) for h in range(24)]
    res = compute(ctx, runs + [final], secs)
    D = pd.concat([pd.DataFrame(v["rows"]) for v in res.values()], ignore_index=True)
    D = wd_mean(D)
    D = D[D.weekday.isin(["wd", "sat", "sun", "hol"])]
    W = D.pivot_table(index=["day_type", "hour"], columns="scenario", values="gap_15").reset_index()
    labs = [r.label for r in runs]
    for a, b in zip(labs, labs[1:]):
        W[f"Δ {b}"] = W[b] - W[a]
    W["누적 = 마지막 단계 − 이전"] = W[labs[-1]] - W[labs[0]]
    W["마지막 단계 = 이번 버전 차이"] = (W[labs[-1]] - W[final.label]).round(6)
    O = D.pivot_table(index=["day_type", "hour"], columns="scenario", values="open_core").reset_index()
    save_csv(W, f"decompose_gap15_{TAG}.csv")
    save_csv(O, f"decompose_open_core_{TAG}.csv")
    ok = float(W["마지막 단계 = 이번 버전 차이"].abs().max())
    log(f"[decompose] 단계 {len(runs) - 1}개, 마지막 단계와 이번 버전 입력 차이 최대 {ok}")
    x = W[W.hour.isin([19, 21, 22, 23]) | ((W.day_type.isin(["sun", "hol"])) & W.hour.isin([9, 14, 17]))]
    log(x.round(0).to_string(index=False))
    return {"max_diff_last_vs_final": ok}


def stage_compare(ctx):
    pv = RUN.get("prev")
    if not pv:
        return {}
    d0, t0 = ROOT / pv["dir"], pv["tag"]
    s0 = pd.read_csv(d0 / f"summary_seoul_time_{t0}.csv")
    s1 = pd.read_csv(OUT / f"summary_seoul_time_{TAG}.csv")
    g0 = pd.read_csv(d0 / f"summary_gu_time_{t0}.csv", dtype={"gu_cd": str})
    g1 = pd.read_csv(OUT / f"summary_gu_time_{TAG}.csv", dtype={"gu_cd": str})
    cols = ["gap_15", "gap_20", "gap_30", "gap_er_15", "open_core", "od_missing_children", "A_child_weighted"]
    m = s0[KEY + cols].merge(s1[KEY + cols], on=KEY, suffixes=("_prev", "_now"))
    m = m[m.weekday.isin(["wd", "sat", "sun"])]
    for c in ("gap_15", "gap_20", "open_core"):
        m[f"d_{c}"] = m[f"{c}_now"] - m[f"{c}_prev"]
    save_csv(m.round(1), f"compare_prev_seoul_hour_{TAG}.csv")
    out = []
    for dt, wd, hr in (("wd", "wd", 21), ("wd", "wd", 23), ("sun", "sun", 14), ("sun", "sun", 21)):
        a = g0[(g0.day_type == dt) & (g0.weekday == wd) & (g0.hour == hr)].set_index("gu_nm")
        b = g1[(g1.day_type == dt) & (g1.weekday == wd) & (g1.hour == hr)].set_index("gu_nm")
        r = pd.DataFrame({"pct_prev": 100 * a.gap_15 / a.child_u18, "pct_now": 100 * b.gap_15 / b.child_u18,
                          "gap_prev": a.gap_15, "gap_now": b.gap_15, "A_prev": a.A_child_weighted, "A_now": b.A_child_weighted,
                          "open_prev": a.open_core, "open_now": b.open_core})
        r["rank_prev"] = r.pct_prev.rank(ascending=False, method="min").astype(int)
        r["rank_now"] = r.pct_now.rank(ascending=False, method="min").astype(int)
        r["rho_pct"] = spear(r.pct_prev, r.pct_now)
        r = r.sort_values("rank_now").reset_index()
        r.insert(0, "section", f"{dt}{hr}")
        out.append(r)
    R = pd.concat(out)
    save_csv(R.round(4), f"compare_prev_gu_rank_{TAG}.csv")
    ch = m[m.d_gap_15.abs() >= 1]
    log(f"[compare] {pv['version']} → {VER}: 15분 공백이 1명 이상 바뀐 (요일, 시각) {len(ch)}개")
    log(ch[["day_type", "hour", "open_core_prev", "open_core_now", "gap_15_prev", "gap_15_now", "d_gap_15"]].round(0).to_string(index=False))
    for s, g in R.groupby("section", sort=False):
        mv = g[g.rank_prev != g.rank_now]
        log(f"  {s}: 스피어만 {g.rho_pct.iloc[0]:.4f}, 순위 바뀐 구 {len(mv)}: " +
            "; ".join(f"{x.gu_nm} {x.rank_prev}→{x.rank_now}" for x in mv.itertuples()))
    return {"changed_sections": len(ch)}


# ================================================================== 그림·문서
def _plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    for fn in ("Malgun Gothic", "맑은 고딕", "NanumGothic"):
        if any(fn == f.name for f in font_manager.fontManager.ttflist):
            plt.rcParams["font.family"] = fn
            break
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _save(fig, path, **kw):
    for i in range(5):
        try:
            fig.savefig(path, **kw)
            return
        except OSError:
            if i == 4:
                raise
            time.sleep(2)


def plot_maps(ctx, acc, iso_ids):
    plt = _plt()
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    grid, fac = ctx.grid, ctx.fac
    oc_all = open_sets(ctx.hours, ctx.core)
    thr, br, p999 = P["map_gap_threshold_min"], P["map_A_breaks"], P["map_A_p999"]
    edges = [0.0] + br + [np.inf]
    cm = plt.get_cmap("YlGnBu")
    cols = [cm(v) for v in np.linspace(0.12, 1.0, len(edges) - 1)]
    labels = [f"A {edges[i]:.4g} 초과 ~ {edges[i + 1]:.4g}" for i in range(len(edges) - 2)] + [f"A {edges[-2]:.4g} 초과 (v0.1 p99.9={p999:.3f} 초과 포함)"]
    gu = grid.dissolve("gu_cd")
    od21, _ = ctx.od(21)
    iso = set()
    m = np.isin(od21.h, [od21.fi[h] for h in iso_ids if h in od21.fi]) & (od21.t <= P["tau0_min"])
    iso = set(grid.grid_id.values[np.unique(od21.g[m])])
    for dt, wd, hr, label in (("wd", "wed", 21, "평일(수) 21시"), ("sun", "sun", 14, "일요일 14시"), ("sun", "sun", 21, "일요일 21시")):
        r = acc[(acc.day_type == dt) & (acc.weekday == wd) & (acc.hour == hr)]
        g = grid[["grid_id", "geometry"]].merge(r, on="grid_id")
        fig, ax = plt.subplots(figsize=(12.5, 8), dpi=150)
        miss, val = g[g.excluded == 1], g[g.excluded == 0]
        zero = val[val.A_e2sfca <= 0]
        if len(zero):
            zero.plot(ax=ax, facecolor="white", edgecolor="#b0b0b0", hatch="////", linewidth=0)
        cls = np.digitize(val.A_e2sfca, edges[1:-1], right=True)
        for k in range(len(cols)):
            sel = val[(val.A_e2sfca > 0) & (cls == k)]
            if len(sel):
                sel.plot(ax=ax, color=cols[k], linewidth=0)
        if len(miss):
            miss.plot(ax=ax, color="#bdbdbd", linewidth=0)
        gap = val[val[f"covered_{thr}"] == 0]
        if len(gap):
            gap.dissolve().boundary.plot(ax=ax, color="#d7301f", linewidth=1.8)
        isog = val[val.grid_id.isin(iso)]
        if len(isog):
            isog.boundary.plot(ax=ax, color="#e7298a", linewidth=1.6)
        slg = g[g.snap_long == 1] if "snap_long" in g else g.iloc[0:0]
        if len(slg):
            slg.boundary.plot(ax=ax, color="#6a3d9a", linewidth=0.7, linestyle=":")
        gu.boundary.plot(ax=ax, color="#555555", linewidth=0.4)
        oc = fac[fac.hpid.isin(oc_all.get((dt, wd, hr), set()))]
        oc.plot(ax=ax, color="black", markersize=9, marker="^")
        h = [Patch(facecolor="white", edgecolor="#b0b0b0", hatch="////", label="30분 안에 문 연 기관 없음 (A = 0, 색 단계 밖)")] + \
            [Patch(color=c, label=l) for c, l in zip(cols, labels)] + \
            [Patch(color="#bdbdbd", label=f"판정 제외(차량 OD 없음·수요 결측) {len(miss)}격자"),
             Line2D([0], [0], color="#6a3d9a", lw=0.8, ls=":", label=f"snap_long(접속거리 {IN.get('snap_long_m', 250)}m 초과, 기본 포함) {len(slg)}격자"),
             Line2D([0], [0], color="#d7301f", lw=1.8, label=f"{thr}분 안에 문 연 core 외래 없음(30분 안에 있으면 색은 칠해짐)"),
             Line2D([0], [0], color="#e7298a", lw=1.6, label=f"이상값(고립 기관 영향): 고립 core {len(iso_ids)}곳 권역 격자"),
             Line2D([0], [0], marker="^", color="black", lw=0, label=f"문 연 core 외래 {len(oc)}곳")]
        ax.legend(handles=h, loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=7, frameon=True,
                  title=f"색 구간: v0.1 과 같은 구간(이 지도 p99.9 초과 {int((val.A_e2sfca > p999).sum())}격자)", title_fontsize=6.5)
        ax.set_title(f"소아 진료 접근성 E2SFCA (아동 1천 명당 core 외래) — {label} [{VER}]\n"
                     f"차량(시각별 OD), β=ln2/10, 30분 상한, 수요 {IN['demand_col']}({DEMAND_MODE}), {Path(IN['facility']).stem}", fontsize=10)
        ax.set_axis_off()
        fig.tight_layout()
        _save(fig, OUT / f"map_{dt}_{wd}_{hr:02d}_{TAG}.png", bbox_inches="tight")
        plt.close(fig)


def plot_curve(seoul, prev, prev_ver):
    plt = _plt()
    b = P["gap_base_min"]
    fig, ax = plt.subplots(figsize=(9, 4.8), dpi=150)
    for (dt, wd), lab, st, c in ((("wd", "wd"), "평일(월~금 평균)", "-", "C0"), (("sat", "sat"), "토요일", "--", "C1"), (("sun", "sun"), "일요일", ":", "C2")):
        x = seoul[(seoul.day_type == dt) & (seoul.weekday == wd)].sort_values("hour")
        ax.plot(x.hour, x[f"gap_{b}"] / 1000, st, color=c, marker="o", ms=3, lw=1.6, label=f"{lab} {VER}")
        if prev is not None:
            y = prev[(prev.day_type == dt) & (prev.weekday == wd)].sort_values("hour")
            ax.plot(y.hour, y[f"gap_{b}"] / 1000, st, color=c, lw=0.8, alpha=0.45, label=f"{lab} {prev_ver}")
    ax.set_xticks(range(24))
    ax.set_xlabel("시각")
    ax.set_ylabel(f"공백 아동 수 (천 명, 차량 {b}분 안 연 core 외래 없음)")
    ax.set_title(f"서울 시간대별 소아 진료 공백 아동 수 ({b}분 기준, {VER} 실선·{prev_ver} 옅은 선)\n"
                 f"수요 {DEMAND_MODE}, OD 없는 격자 {int(seoul.od_missing_grids.max())}개 제외, snap_long {int(seoul.snap_long_grids.max()) if 'snap_long_grids' in seoul else 0}격자 포함", fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=7, ncol=2)
    fig.tight_layout()
    _save(fig, OUT / f"fig_gap{b}_curve_{TAG}.png")
    plt.close(fig)


def plot_gu_bar(gu):
    plt = _plt()
    b = P["gap_base_min"]
    x = gu[(gu.day_type == "wd") & (gu.weekday == "wd") & (gu.hour == 21)].copy()
    x["ratio"] = 100 * x[f"gap_{b}"] / x.child_u18
    x = x.sort_values("ratio", ascending=False).head(10).iloc[::-1]
    none = x.open_core.isna() | (x.open_core == 0)
    fig, ax = plt.subplots(figsize=(8, 5), dpi=150)
    ax.barh(x.gu_nm, x.ratio, color=np.where(none, "#d7301f", "#4c72b0"))
    for yy, (r, n, g) in enumerate(zip(x.ratio, none, x[f"gap_{b}"])):
        ax.text(r + 0.8, yy, f"{r:.1f}% ({g:,.0f}명)" + ("  · 구 안 연 core 외래 없음" if n else ""), va="center", fontsize=7.5)
    ax.set_xlim(0, max(x.ratio.max(), 1) * 1.55)
    ax.set_xlabel(f"자치구 아동 중 공백 아동 비율 (%, 차량 {b}분)")
    ax.set_title(f"평일(월~금 평균) 21시 자치구별 공백 아동 비율 상위 10 ({VER})\n빨강 = 그 시각 구 안에 문 연 core 외래가 없는 구", fontsize=10)
    fig.tight_layout()
    _save(fig, OUT / f"fig_gu_gap{b}_wd21_{TAG}.png")
    plt.close(fig)


def md_table(df, digits=0):
    return df.round(digits).to_markdown(index=False)


def stage_report(ctx, meta):
    acc = pd.read_parquet(OUT / f"access_grid_time_{TAG}.parquet")
    seoul = pd.read_csv(OUT / f"summary_seoul_time_{TAG}.csv")
    gu = pd.read_csv(OUT / f"summary_gu_time_{TAG}.csv", dtype={"gu_cd": str})
    chk = json.loads((OUT / f"check_inputs_{TAG}.json").read_text(encoding="utf-8"))
    iso = [r["hpid"] for r in chk["isolated_core"]]
    pv = RUN.get("prev") or {}
    prevf = ROOT / pv.get("dir", "") / f"summary_seoul_time_{pv.get('tag', '')}.csv"
    prev = pd.read_csv(prevf) if pv and prevf.exists() else None
    plot_maps(ctx, acc, iso)
    plot_curve(seoul, prev, pv.get("version", ""))
    plot_gu_bar(gu)
    L = []
    w = L.append
    w(f"# 접근성 지표 {VER} ({RUN['ref_date']})\n")
    if RUN.get("changelog"):
        w("## 변경 기록\n")
        w("\n".join(f"- {c}" for c in RUN["changelog"]) + "\n")
    w(f"{RUN.get('note', '')}\n")
    w(f"실행: `python src/analysis/full_v1_2/run_all.py` (config.yaml `analysis_run`). 결과 `{RUN['results_root']}/{VER}/` (파일명 `*_{TAG}.*`). "
      f"이 문서는 run_all.py 가 만든다.\n")
    w("## 0. 입력\n")
    w("| 항목 | 값 |\n|---|---|")
    for k in ("grid", "facility", "hours", "demand_file", "demand_col", "pharmacy_point", "pharmacy_hours"):
        w(f"| {k} | {IN[k]} |")
    w(f"| 수요 방식 | {DEMAND_MODE}" + (f" (월~일 × {RUN.get('fixed_night_hours')}시 평균 분포 고정)" if DEMAND_MODE == "fixed_night" else " (단면별 D_k)") + " |")
    w(f"| 차량 OD | {IN['od_dir']}/{IN['od_drive'][IN['od_drive_base']]} ({', '.join(f'{k[3:]} {v}' for k, v in chk['files'].items() if k.startswith('od_'))}) |")
    w(f"| 진료→조제 도보 OD | {IN['od_walk_pharmacy_10']}, {IN['od_walk_pharmacy_30']} |\n")
    f = chk["facility"]
    w(f"- 기관 {f['rows']:,}곳: core {f['core']}, 응급 basic {f['basic']}, broad {f['broad']}, 정책 예외 제외 core {f['core_nopolicy']}. 정책 유형 {f['policy_type']}")
    w(f"- 운영표 {chk['hours']['rows']:,}행, source {chk['hours']['source']}")
    w(f"- 수요 {IN['demand_col']} {chk['demand']['child_u18']:,} / u6 {chk['demand']['child_u6']:,} (단면 {chk['demand'].get('sections', 1)}개 합 범위 "
      f"{chk['demand'].get('child_u18_min_max')}), 대체값 {chk['demand']['alt']}")
    w(f"- 차량 OD 누락 core·basic {len(chk['od_missing_facilities'])}곳: " +
      ", ".join(f"{r['name']}({r['gu_nm']}, {r['hpid']})" for r in chk["od_missing_facilities"]))
    if chk.get("snap_long"):
        sl = chk["snap_long"]
        w(f"- snap_long(접속거리 {sl['threshold_m']}m 초과) {sl['n_grids']}격자·아동 {sl['children_fixed_night']:,}명(고정 야간 기준), 최대 {sl['max_m']}m. "
          f"기본 분석에 포함, 민감도 '접속 {sl['threshold_m']}m 초과 제외'.")
    w(f"- OD 없는 격자 {chk['od_missing_grids']['n_grids']}개·아동 {chk['od_missing_grids']['children']:,}명(지표 NaN). "
      f"고립 core(21시 30분 권역 < {RUN['isolated_max_grids']}격자): " + ", ".join(f"{r['name']}({r['grids_30min_h21']})" for r in chk["isolated_core"]))
    w(f"- 입력 점검 문제: {chk['problems'] or '없음'}\n")
    w("## 1. 기본 지표 (15분 공백 아동 수 등)\n")
    w(md_table(pd.read_csv(OUT / f"threshold_compare_{TAG}.csv")) + "\n")
    w(f"검산: 모든 단면 Σ D·A/1000 = Σ S_j(수요가 닿는 연 기관) 최대 오차 {meta.get('indicators', {}).get('e2sfca_check_max_abs', 'n/a')}.\n")
    sl = pd.read_csv(OUT / f"summary_link_time_{TAG}.csv")
    x = sl[sl.weekday.isin(["wd", "sun"]) & sl.hour.isin([19, 21, 23])][KEY + ["open_core", "rate_link_10", "rate_link_10_no_night",
                                                                            "rate_link_20", "rate_link_30", "rate_link_30_no_night"]]
    w("## 2. 진료→조제 연계 (문 연 core 중 같은 시각 문 연 약국이 도보 X분 안에 있는 비율)\n")
    w(md_table(x, 3) + "\n")
    w("## 3. 민감도 (평일 = 월~금 평균, 공휴일은 일요일과 비교)\n")
    se = pd.read_csv(OUT / f"sensitivity_{TAG}.csv")
    cols = ["scenario", "day_type", "hour", "open_core", "gap_15", "pct_15", "gap_er_15", "A_child_weighted", "rho_gu_A_vs_base", "rho_gu_gap15pct_vs_base", "note"]
    w(se[[c for c in cols if c in se]].round(3).to_markdown(index=False) + "\n")
    w("읽는 법: 아동 가중 평균 A 는 검산식(Σ D·A/1000 = Σ S_j)대로 '수요가 닿는 연 기관 수 ÷ 아동 수'라 β·상한을 바꿔도 거의 같다. "
      "β·상한·S_j 의 영향은 공간 분포에 나타나므로 자치구 A 순위 상관(rho_gu_A_vs_base)으로 본다. 공백 아동 수는 최단 시간 기준이라 β·상한·S_j 와 무관하다.\n")
    bl = [c for c in se.columns if c.startswith("base_link_")]
    if bl:
        w("조제 연계 20분(진료→조제 도보 기준, 기본 운영표. base_link_20 열; 10·30분 함께):\n\n" +
          se[se.scenario == "base"][["day_type", "hour"] + bl].round(3).to_markdown(index=False) + "\n")
    wf = OUT / f"sensitivity_walk_{TAG}.csv"
    if wf.exists():
        ws = pd.read_csv(wf)
        ws = ws[ws.weekday.isin(["wd", "sun"])]
        mn = RUN["sens"]["walk_access_min"]
        w("### 3-1. 이동 도보 (격자 → 그 시각 문 연 core 외래 도보 X분 안에 없으면 공백)\n")
        w(f"입력 {IN['od_walk']}(30분 이내 저장본, 시각 무관). 도보 OD 에 한 행도 없는 격자 {int(ws.walk_missing_grids.iloc[0])}개·"
          f"아동 {ws.walk_missing_children.iloc[0]:,.0f}명(첫 단면)은 판정에서 뺌(비율 분모 = 나머지). 차량은 판정 제외 {ws.drive_excluded_children.iloc[0]:,.0f}명을 뺀 값.\n")
        tc = ["day_type", "hour", "open_core", "drive_gap_15", "drive_pct_15"] + [c for X in mn for c in (f"walk_gap_{X}", f"walk_pct_{X}")] + \
             ["walk_open_core_missing"] + [f"walk_gap_{X}_missing_core_upper" for X in mn]
        w(md_table(ws[tc], 1) + "\n")
        G = pd.read_csv(OUT / f"sensitivity_walk_gu_{TAG}.csv")
        G = G[G.weekday.isin(["wd", "sun"]) & (G["min"] == max(mn)) & (G["rank"] <= 5)]
        w(f"도보 {max(mn)}분 공백 비율 상위 5 자치구:\n")
        for (dt, hr), g in G.groupby(["day_type", "hour"], sort=False):
            w(f"- {dt} {hr}시: " + ", ".join(f"{x.gu_nm} {x.pct:.1f}%({x.gap:,.0f}명)" for x in g.sort_values("rank").itertuples()))
        M = pd.read_csv(OUT / f"sensitivity_walk_missing_core_{TAG}.csv")
        op = M[M.open == 1].drop_duplicates(["day_type", "weekday", "hour", "hpid"])
        w(f"\nod_walk 에 없는 core {M.hpid.nunique()}곳: " + ", ".join(sorted(set(M.name))) +
          ". 이 단면들에서 문 연 곳: " + ("; ".join(f"{x.day_type}/{x.weekday} {x.hour}시 {x.name}" for x in op.itertuples()) or "없음") +
          ". *_missing_core_upper = 문 연 누락 core 에서 직선거리(80m/분 × X분) 안 공백 격자 아동(과대 추정 상한).\n")
    if (OUT / f"decompose_gap_15_{TAG}.csv").exists():
        W = pd.read_csv(OUT / f"decompose_gap_15_{TAG}.csv")
        w("## 4. v1.1 대비 원인별 분해 (15분 공백 아동 수, 누적 단계, 평일 = 월~금 평균)\n")
        dcols = [c for c in W.columns if c.startswith("Δ") or c == "누적 Δ"]
        sel = W[((W.day_type == "wd") & W.hour.isin([9, 14, 19, 21, 23])) | ((W.day_type == "sun") & W.hour.isin([14, 21])) |
                ((W.day_type == "sat") & W.hour.isin([14, 21]))]
        w(md_table(sel[["day_type", "hour", W.columns[2]] + dcols]) + "\n")
        w(f"대조: {meta.get('decompose')}\n")
    if (OUT / f"decompose_gap15_{TAG}.csv").exists():
        W = pd.read_csv(OUT / f"decompose_gap15_{TAG}.csv")
        w("## 4. 이전 버전 대비 차이 분해 (15분 공백 아동 수, 누적 단계)\n")
        dcols = [c for c in W.columns if c.startswith("Δ")] + ["누적 = 마지막 단계 − 이전"]
        sel = W[(W[dcols].abs() >= 1).any(axis=1)]
        w(md_table(sel[["day_type", "hour", W.columns[2]] + dcols]) + "\n")
        w(f"마지막 단계와 이번 버전 입력의 차이 최대 {W['마지막 단계 = 이번 버전 차이'].abs().max()}(0 이면 분해가 이번 버전을 재현).\n")
    if (OUT / f"compare_prev_seoul_hour_{TAG}.csv").exists():
        m = pd.read_csv(OUT / f"compare_prev_seoul_hour_{TAG}.csv")
        w(f"## 5. {pv.get('version')} 대비 (15분 공백 아동 수가 1명 이상 바뀐 시각)\n")
        mm = m[m.d_gap_15.abs() >= 1]
        if len(mm) > 40:
            mm = mm[mm.weekday.isin(["wd", "sun"])]
        w(md_table(mm[["day_type", "weekday", "hour", "open_core_prev", "open_core_now", "gap_15_prev", "gap_15_now", "d_gap_15"]]) + "\n")
        R = pd.read_csv(OUT / f"compare_prev_gu_rank_{TAG}.csv")
        w("자치구 순위(15분 공백 비율):\n")
        for s, g in R.groupby("section", sort=False):
            mv = g[g.rank_prev != g.rank_now]
            w(f"- {s}: 스피어만 {g.rho_pct.iloc[0]:.4f}, 순위 바뀐 구 {len(mv)}" + (": " + "; ".join(f"{x.gu_nm} {x.rank_prev}→{x.rank_now}" for x in mv.itertuples()) if len(mv) else ""))
        w("")
    w("## 6. 파일\n")
    w("\n".join(f"- {p.name}" for p in sorted(OUT.iterdir()) if p.is_file()))
    (OUT / f"analysis_{VER}.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    log(f"[report] 지도 3·곡선·막대 → {OUT.relative_to(ROOT)}, analysis_{VER}.md")


# ================================================================== 서비스 데이터
SV_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun", "hol"]


def _dt(d):
    return "wd" if d in WD else d


def _clean_json(o):
    """NaN·Infinity·pd.NA → None, numpy 수 → 파이썬 수(브라우저 JSON.parse 가 읽을 수 있게)."""
    if isinstance(o, dict):
        return {k: _clean_json(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean_json(v) for v in o]
    if isinstance(o, np.generic):
        o = o.item()
    if isinstance(o, float) and not np.isfinite(o):
        return None
    if o is pd.NA or o is pd.NaT:
        return None
    return o


def _jdump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_clean_json(obj), ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")


def _strict_json(path):
    """NaN·Infinity 를 허용하지 않고 읽는다(브라우저 JSON.parse 와 같은 기준)."""
    def no_const(c):
        raise ValueError(f"허용하지 않는 값 {c}")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=no_const)


def _r1(a):
    return [None if not np.isfinite(x) else round(float(x), 1) for x in a]


def _tmin_int(t, excl, cap):
    """최근접 시간 → 정수 분(올림: 정수 기준 X 에서 ceil(t) ≤ X ⇔ t ≤ X 라 브라우저 판정이 분석과 같다). 상한 밖(NaN) -1, 계산 불가(excl) -2."""
    out = np.where(np.isfinite(t), np.ceil(np.minimum(t, cap) - 1e-9), -1).astype(int)
    out[excl] = -2
    return out


def _a_dec(A, excl):
    """A → 공통 등급 0~9(map_A_breaks 9개 경계, 경계값 포함 아래 등급). A = 0 이면 -1, 판정 제외 -2."""
    out = np.digitize(np.nan_to_num(A), P["map_A_breaks"], right=True).astype(int)
    out[~(np.nan_to_num(A) > 0)] = -1
    out[excl] = -2
    return out


def _bits(df, key, val="open"):
    """긴 운영표 → {id: [mon..hol 8개 정수, h번째 비트 = h시 운영]}."""
    x = df[df[val] == 1]
    di = {d: i for i, d in enumerate(SV_DAYS)}
    out = {}
    for k, wd, h in zip(x[key], x.weekday, x.hour.astype(int)):
        b = out.setdefault(k, [0] * 8)
        b[di[wd]] |= 1 << h
    return out


def _walk_tmin(ctx, oc, secs):
    """격자 → 그 시각 문 연 core 외래 도보 최단 시간(30분 이내 저장본). 도보 OD 없는 격자 = -2."""
    t = pd.read_parquet(ODDIR / IN["od_walk"], columns=["grid_id", "hpid", "time_min"])
    gi = pd.Series(np.arange(ctx.nG), index=ctx.grid.grid_id.values)
    t["g"] = gi.reindex(t.grid_id).to_numpy()
    t = t.dropna(subset=["g"])
    has = np.zeros(ctx.nG, bool)
    has[t.g.astype(int).unique()] = True
    t = t[t.hpid.isin(set(ctx.core))]
    out = {}
    for s in secs:
        x = t[t.hpid.isin(oc.get(s, set()))]
        tm = np.full(ctx.nG, np.nan)
        if len(x):
            m = x.groupby("g").time_min.min()
            tm[m.index.astype(int).to_numpy()] = m.to_numpy()
        out[s] = tm
    return out, ~has


def stage_export_service(ctx):
    """서비스 데이터 형식 제안서 3절. 격자 배열 순서 = IN['grid'] 의 행 순서(i = 0~8,561)."""
    if DEMAND_MODE != RUN.get("demand_mode", "hourly"):
        log(f"[export_service] 기본 수요 방식({RUN.get('demand_mode')})이 아니라 건너뜀")
        return {"skipped": True}
    t0 = time.time()
    import shutil
    SV = OUT / "service"
    if SV.exists():
        shutil.rmtree(SV)                                         # 이 단계가 만든 폴더만 지운다(매번 새로 만들어 manifest 와 일치)
    SV.mkdir(parents=True)
    pv = Path(__file__).resolve().parent / "service_preview"      # 확인용 미리보기(manifest 목록 밖)
    if pv.exists():
        shutil.copytree(pv, SV / "preview")
    secs = [(_dt(d), d, h) for d in SV_DAYS for h in range(24)]
    f = ctx.fac
    pol = set(f[(f.peds_tier == "core") & (f.policy_type != "없음")].hpid)
    core_np = [h for h in ctx.core if h not in pol]
    runs = [make_run(ctx, "base", ctx.hours, ctx.core, keep_grid=True),
            make_run(ctx, "no_policy", ctx.hours, core_np, keep_grid=True)]
    res = compute(ctx, runs, secs)
    acc = pd.concat(res["base"]["grid"], ignore_index=True)
    accn = pd.concat(res["no_policy"]["grid"], ignore_index=True)
    oc = open_sets(ctx.hours, ctx.core)
    ocn = open_sets(ctx.hours, core_np)
    walk, wmiss = _walk_tmin(ctx, oc, secs)
    D = {s: ctx.demand("u18", *s) for s in secs}
    D6 = {s: ctx.demand("u6", *s) for s in secs}
    cap_car, cap_walk = P["tmin_cap_min"], 30
    gu = ctx.grid.gu_nm.to_numpy()
    gu_cat = pd.Categorical(gu)
    files = []

    # ---------------- slices/base
    rng = {"tmin_car": [9e9, -9e9], "tmin_walk": [9e9, -9e9], "tmin_er": [9e9, -9e9], "a_dec": [9e9, -9e9]}
    walk_rows, walk_gu = [], []
    for r in res["base"]["grid"]:                                  # compute 는 시각 순으로 돌려준다: 단면 키는 r 에서 읽는다
        dt, d, h = r.day_type.iat[0], r.weekday.iat[0], int(r.hour.iat[0])
        assert (r.grid_id.values == ctx.grid.grid_id.values).all()
        ex = r.excluded.to_numpy() == 1
        tw = _tmin_int(walk[(dt, d, h)], wmiss, cap_walk)
        obj = {"version": RUN["version"], "day": d, "hour": h,
               "child_u18": _r1(D[(dt, d, h)]), "child_u6": _r1(D6[(dt, d, h)]),
               "tmin_car": _tmin_int(r.tmin_car.to_numpy(), ex, cap_car).tolist(),
               "tmin_walk": tw.tolist(),
               "tmin_er": _tmin_int(r.tmin_er_car.to_numpy(), ex, cap_car).tolist(),
               "a_dec": _a_dec(r.A_e2sfca.to_numpy(), ex).tolist()}
        for k in rng:
            rng[k] = [min(rng[k][0], min(obj[k])), max(rng[k][1], max(obj[k]))]
        _jdump(SV / "slices" / "base" / f"{d}_{h:02d}.json", obj)
        # 도보 공백(도보 OD 없는 격자는 판정 제외)
        Dv = D[(dt, d, h)]
        w = {"day": d, "hour": h, "walk_missing_children": float(Dv[wmiss].sum())}
        wg = {}
        for X in RUN["sens"]["walk_access_min"]:
            gap = (~wmiss) & ~(walk[(dt, d, h)] <= X)
            w[f"gap_walk_{X}"] = float(Dv[gap].sum())
            wg[X] = np.bincount(gu_cat.codes, weights=np.where(gap, Dv, 0.0), minlength=len(gu_cat.categories))
        walk_rows.append(w)
        for i, g in enumerate(gu_cat.categories):
            walk_gu.append({"gu_nm": g, "day": d, "hour": h, **{f"gap_walk_{X}": float(wg[X][i]) for X in wg},
                            "walk_missing_children": float(Dv[wmiss & (gu == g)].sum())})

    # ---------------- 조제 연계율(문 연 core 중 같은 시각 문 연 약국이 도보 X분 안에 있는 비율)
    pairs, night = link_pairs()
    PH = pd.read_parquet(ROOT / IN["pharmacy_hours"])
    ph_open = {k: set(v) for k, v in PH[PH.open == 1].groupby(KEY).ph_id}
    L = link_table(oc, ph_open, pairs, secs).rename(columns={"weekday": "day"})
    L = L.merge(f[["hpid", "gu_nm"]], on="hpid", how="left")
    lk = {"link_10": "link_rate_10", "link_30": "link_rate_30"}

    # ---------------- summary/seoul_time
    def summ(rows_base, rows_np, extra):
        b = pd.DataFrame(rows_base)
        n = pd.DataFrame(rows_np)
        o = pd.DataFrame({"day": b.weekday, "hour": b.hour, "open_core": b.open_core, "demand": b.demand_valid,
                          **{f"gap_car_{x}": b[f"gap_{x}"] for x in THR}, "gap_er_15": b["gap_er_15"],
                          "open_core_no_policy": n.open_core, **{f"gap_car_{x}_no_policy": n[f"gap_{x}"] for x in THR}})
        return o.merge(extra, on=["day", "hour"], how="left")

    lr = L.groupby(["day", "hour"])[list(lk)].mean().rename(columns=lk).reset_index()
    seo = summ(res["base"]["rows"], res["no_policy"]["rows"], pd.DataFrame(walk_rows).merge(lr, on=["day", "hour"], how="left"))
    seo_w = seo[seo.day.isin(WD)].groupby("hour").mean(numeric_only=True).reset_index().assign(day="wd")
    seo = pd.concat([seo, seo_w[seo.columns]], ignore_index=True)
    rowsj = [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()} for r in seo.to_dict("records")]
    note = {"gap_*": "공백 아동 수(0~18세). 차량 = 그 시각 문 연 core 외래까지 X분 안에 없음, 응급 = basic 응급실, 도보 = 도보 OD 없는 격자 제외",
            "demand": "판정 대상 아동 수(차량 분모)", "*_no_policy": "정책 기관(policy_type ≠ 없음: 달빛·안심 등) core 를 뺀 공백",
            "link_rate_*": "문 연 core 중 같은 시각 문 연 약국이 도보 X분 안에 있는 비율", "day=wd": "월~금 평균(요약 차트용)"}
    _jdump(SV / "summary" / "seoul_time.json", {"version": RUN["version"], "note": note, "rows": rowsj})

    # ---------------- summary/gu_time
    def gu_rows(a, ocs):
        g = gu_table(a, ctx.grid)
        cnt = pd.DataFrame([{"gu_nm": f.set_index("hpid").at[h, "gu_nm"], "day": wd, "hour": hr} for (dt, wd, hr), s in ocs.items()
                            for h in s if (dt, wd, hr) in set(secs)])
        cnt = cnt.groupby(["gu_nm", "day", "hour"]).size().rename("open_core").reset_index()
        g = g.rename(columns={"weekday": "day"})[["gu_nm", "day", "hour", "child_u18"] + [f"gap_{x}" for x in THR] + ["gap_er_15"]]
        return g.merge(cnt, on=["gu_nm", "day", "hour"], how="left").fillna({"open_core": 0})
    gb = gu_rows(acc, oc)
    gn = gu_rows(accn, ocn)
    gt = gb.rename(columns={**{f"gap_{x}": f"gap_car_{x}" for x in THR}, "child_u18": "demand"})
    gt = gt.merge(gn[["gu_nm", "day", "hour", "open_core"] + [f"gap_{x}" for x in THR]].rename(
        columns={"open_core": "open_core_no_policy", **{f"gap_{x}": f"gap_car_{x}_no_policy" for x in THR}}), on=["gu_nm", "day", "hour"])
    gt = gt.merge(pd.DataFrame(walk_gu), on=["gu_nm", "day", "hour"], how="left")
    lg = L.groupby(["gu_nm", "day", "hour"])[list(lk)].mean().rename(columns=lk).reset_index()
    gt = gt.merge(lg, on=["gu_nm", "day", "hour"], how="left")
    gw = gt[gt.day.isin(WD)].groupby(["gu_nm", "hour"]).mean(numeric_only=True).reset_index().assign(day="wd")
    gt = pd.concat([gt, gw[gt.columns]], ignore_index=True)
    gt = gt.astype({"open_core": float})
    rowsg = [{k: (None if isinstance(v, float) and not np.isfinite(v) else (round(v, 4) if isinstance(v, float) else v)) for k, v in r.items()}
             for r in gt.to_dict("records")]
    _jdump(SV / "summary" / "gu_time.json", {"version": RUN["version"], "note": {**note, "link_rate_*": "그 구 안 문 연 core 기준(없으면 null)"},
                                             "rows": rowsg})

    # ---------------- facilities / pharmacies
    H = ctx.hours
    ob, eb = _bits(H[H.service == "outpatient"], "hpid"), _bits(H[H.service == "er"], "hpid")
    feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(float(r.lon), 6), round(float(r.lat), 6)]},
              "properties": {"hpid": r.hpid, "name": r.name, "fac_type": r.fac_type, "peds_tier": r.peds_tier, "policy_type": r.policy_type,
                             "er_tier": r.er_tier, "gu_nm": r.gu_nm, "open": ob.get(r.hpid, [0] * 8), "er_open": eb.get(r.hpid, [0] * 8)}}
             for r in f.itertuples(index=False)]
    _jdump(SV / "facilities.geojson", {"type": "FeatureCollection", "features": feats})
    ph = pyogrio.read_dataframe(ROOT / IN["pharmacy_point"], read_geometry=False, columns=["ph_id", "name", "is_public_night", "lon", "lat"])
    pb = _bits(PH, "ph_id")
    pf = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(float(r.lon), 6), round(float(r.lat), 6)]},
           "properties": {"ph_id": r.ph_id, "name": r.name, "is_public_night": int(pd.notna(r.is_public_night) and int(r.is_public_night) == 1), "open": pb.get(r.ph_id, [0] * 8)}}
          for r in ph.itertuples(index=False)]
    _jdump(SV / "pharmacies.geojson", {"type": "FeatureCollection", "features": pf})

    # ---------------- grid.geojson(시험용: 도형·코드 정식본은 grid 담당. 같은 i 순서)
    import shapely
    g = gpd.read_file(ROOT / IN["grid"])
    assert (g.grid_id.values == ctx.grid.grid_id.values).all()
    g4 = g.to_crs(4326)
    geoms = shapely.set_precision(g4.geometry.values, 1e-6)
    gf = [{"type": "Feature", "geometry": json.loads(shapely.to_geojson(geo)),
           "properties": {"i": i, "grid_id": r.grid_id, "gu_cd": str(r.gu_cd), "gu_nm": ctx.grid.gu_nm.iat[i], "adm_cd": str(r.adm_cd),
                          "adm_nm": r.adm_nm, "snap_long": int(ctx.snap_long[i]), "od_missing_walk": int(wmiss[i])}}
          for i, (r, geo) in enumerate(zip(g.itertuples(index=False), geoms))]
    _jdump(SV / "grid.geojson", {"type": "FeatureCollection", "features": gf})

    # ---------------- gu.geojson(서울 25구 경계, WGS84, 단순화) + 라벨 위치
    if IN.get("sgg_boundary") and (ROOT / IN["sgg_boundary"]).exists():
        sg = gpd.read_file(ROOT / IN["sgg_boundary"])
        sg = sg[sg.SIGUNGU_CD.astype(str).str[:2] == "11"].copy()
        assert len(sg) == 25, len(sg)
        sg["geometry"] = sg.geometry.simplify(IN.get("gu_simplify_m", 20), preserve_topology=True)
        lab_pt = sg.geometry.representative_point().to_crs(4326)
        sg4 = sg.to_crs(4326)
        gg = shapely.set_precision(sg4.geometry.values, 1e-6)
        guf = [{"type": "Feature", "geometry": json.loads(shapely.to_geojson(geo)),
                "properties": {"gu_cd": str(r.SIGUNGU_CD), "gu_nm": r.SIGUNGU_NM,
                               "label_lon": round(float(lp.x), 6), "label_lat": round(float(lp.y), 6)}}
               for r, geo, lp in zip(sg4.itertuples(index=False), gg, lab_pt)]
        _jdump(SV / "gu.geojson", {"type": "FeatureCollection", "features": guf})

    # ---------------- scenarios(run_scenario 결과)
    SD = OUT / "scenario"
    sc_n = 0
    if (SD / f"grid_scenario_{TAG}.parquet").exists():
        G = pd.read_parquet(SD / f"grid_scenario_{TAG}.parquet", columns=["scenario_id", "grid_id", "day_type", "weekday", "hour",
                                                                          "A_e2sfca", "tmin_car", "excluded"])
        gi = pd.Series(np.arange(ctx.nG), index=ctx.grid.grid_id.values)
        G["i"] = gi.reindex(G.grid_id).to_numpy()
        sect = {}
        for (sid, wd, hr), x in G.groupby(["scenario_id", "weekday", "hour"], sort=False):
            x = x.sort_values("i")
            assert len(x) == ctx.nG and (x.i.to_numpy() == np.arange(ctx.nG)).all()
            ex = x.excluded.to_numpy() == 1
            _jdump(SV / "scenarios" / sid / f"{wd}_{int(hr):02d}.json",
                   {"version": RUN["version"], "scenario": sid, "day": wd, "hour": int(hr),
                    "tmin_car": _tmin_int(x.tmin_car.to_numpy(), ex, cap_car).tolist(), "a_dec": _a_dec(x.A_e2sfca.to_numpy(), ex).tolist()})
            sect.setdefault(sid, []).append(f"{wd}_{int(hr):02d}")
            sc_n += 1
        SM = pd.read_csv(SD / f"scenario_summary_{TAG}.csv")
        BU = pd.read_csv(SD / f"scenario_burden_{TAG}.csv")
        C3 = pd.read_csv(SD / f"S3_greedy_curve_{TAG}.csv")
        C3p = pd.read_csv(SD / f"S3peds_greedy_curve_{TAG}.csv")
        fx = f.set_index("hpid")
        ev = [f"{d}{h}" for d, h in RUN["scenario"]["eval_sections"]]

        def clean(d):
            return {k: (None if isinstance(v, float) and not np.isfinite(v) else (round(v, 4) if isinstance(v, float) else v)) for k, v in d.items()}
        items = [{"id": "base", "kind": "기본", "name": "기본(현재 운영)", "target": "", "added": [], "sections": sect.get("base", [])}]
        for r in SM.itertuples(index=False):
            ids = [h for h in str(r.hpid).split(",") if h]
            items.append({"id": r.scenario_id, "kind": r.kind, "name": r.name, "target": r.target,
                          "added": [{"hpid": h, "name": fx.at[h, "name"], "gu_nm": fx.at[h, "gu_nm"],
                                     "lon": round(float(fx.at[h, "lon"]), 6), "lat": round(float(fx.at[h, "lat"]), 6)} for h in ids],
                          "sections": sect.get(r.scenario_id, []),
                          "gap_change": {k: round(float(getattr(r, f"d_gap_{k}")), 1) for k in ev},
                          "gap_base": {k: round(float(getattr(r, f"gap_{k}_base")), 1) for k in ev},
                          "dA": {k: round(float(getattr(r, f"dA_{k}")), 6) for k in ev},
                          "burden": [clean(b) for b in BU[BU.scenario_id == r.scenario_id][
                              ["hpid", "name", "day_type", "hour", "new", "assigned", "base_mean_per_open_core",
                               "ratio_new_vs_base_mean", "ratio_assigned_vs_base_mean"]].to_dict("records")]})
        cc = ["k", "hpid", "name", "gu_nm"] + [f"gap_{k}" for k in ev] + ["gap_sum4", "d_step_sum4"]
        _jdump(SV / "scenarios" / "index.json", {
            "version": RUN["version"], "gap_min": RUN["scenario"]["gap_min"], "eval_sections": ev,
            "note": "gap_change = 시나리오 − 기본 15분 공백 아동 수(평일 = 월~금 평균, 음수 = 감소). burden = 15분 안 최근접 배정 아동(수용 능력 미반영)",
            "scenarios": items,
            "s3_curve": [clean(x) for x in C3[cc].fillna({"hpid": "", "gu_nm": ""}).to_dict("records")],
            "s3_peds_curve": [clean(x) for x in C3p[cc].fillna({"hpid": "", "gu_nm": ""}).to_dict("records")]})
    else:
        log("[export_service] 시나리오 결과 없음 — scenarios/ 건너뜀(run_scenario 뒤 다시 실행)")

    # ---------------- manifest
    allf = sorted(p for p in SV.rglob("*") if p.is_file() and p.relative_to(SV).parts[0] != "preview")
    man = {"version": RUN["version"], "label": f"{RUN['version']} (수요 {DEMAND_MODE})", "ref_date": RUN["ref_date"],
           "created": time.strftime("%Y-%m-%d %H:%M"), "demand_mode": DEMAND_MODE,
           "days": SV_DAYS, "hours": list(range(24)), "grid_count": ctx.nG, "grid_order": f"{Path(IN['grid']).name} 행 순서(i)",
           "grid_file_note": "grid.geojson 은 시험용(같은 i 순서). 정식 도형·코드 파일은 grid 담당자가 만든다",
           "gap_thresholds": {"car": THR, "walk": RUN["sens"]["walk_access_min"], "er": [15]},
           "caps_min": {"car": cap_car, "walk": cap_walk, "er": cap_car},
           "a_breaks": P["map_A_breaks"],
           "values": {"tmin": "정수 분(올림: 정수 기준 판정이 분석과 같도록). 상한 밖 -1, 계산 불가(OD 없음) -2", "a_dec": "A 공통 등급 0~9(a_breaks, 경계 포함 아래 등급). A = 0 이면 -1",
                      "child": "그 단면 아동 수(소수 1자리). 월~금 = 각 요일(wd 수요), sat·sun·hol 각자",
                      "open": "[mon..sun,hol] 8개 정수, (open[d] >> h) & 1 = h시 운영"},
           "inputs": {k: IN[k] for k in ("grid", "facility", "hours", "demand_file", "pharmacy_point", "pharmacy_hours")} |
                     {"od_drive": f"{IN['od_dir']}/{IN['od_drive'][IN['od_drive_base']]}", "od_walk": f"{IN['od_dir']}/{IN['od_walk']}"},
           "files": [{"path": p.relative_to(SV).as_posix(), "bytes": p.stat().st_size} for p in allf]}
    _jdump(SV / "manifest.json", man)
    chk = check_service(SV, ctx.nG)
    chk["value_range_written"] = rng
    chk["sec"] = round(time.time() - t0, 1)
    (OUT / f"service_check_{TAG}.json").write_text(json.dumps(chk, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"[export_service] {json.dumps(chk, ensure_ascii=False)}")
    if chk["problems"]:
        raise SystemExit("서비스 데이터 점검 실패")
    return chk


def check_service(SV, nG):
    """배열 길이, 값 범위, manifest 목록 ↔ 실제 파일, 크기."""
    bad = []
    man = json.loads((SV / "manifest.json").read_text(encoding="utf-8"))
    listed = {x["path"] for x in man["files"]}
    actual = {p.relative_to(SV).as_posix() for p in SV.rglob("*") if p.is_file() and p.relative_to(SV).parts[0] != "preview"} - {"manifest.json"}
    if listed != actual:
        bad.append(f"manifest 불일치: 목록에만 {sorted(listed - actual)[:5]}, 실제에만 {sorted(actual - listed)[:5]}")
    lim = {"tmin_car": (-2, man["caps_min"]["car"]), "tmin_er": (-2, man["caps_min"]["er"]), "tmin_walk": (-2, man["caps_min"]["walk"]),
           "a_dec": (-1, 9)}
    n_arr = 0
    strict_bad = []
    for p in sorted(SV.rglob("*")):
        if p.suffix in (".json", ".geojson") and p.relative_to(SV).parts[0] != "preview":
            try:
                _strict_json(p)
            except Exception as e:                                    # noqa: BLE001
                strict_bad.append(f"{p.relative_to(SV).as_posix()}: {e}")
    n_json = sum(1 for p in SV.rglob("*") if p.suffix in (".json", ".geojson") and p.relative_to(SV).parts[0] != "preview")
    if strict_bad:
        bad.append(f"엄격한 JSON 읽기 실패 {len(strict_bad)}개: {strict_bad[:5]}")
    for p in sorted(SV.glob("slices/base/*.json")) + sorted(SV.glob("scenarios/*/*_*.json")):
        o = json.loads(p.read_text(encoding="utf-8"))
        for k, v in o.items():
            if isinstance(v, list):
                n_arr += 1
                if len(v) != nG:
                    bad.append(f"{p.name} {k} 길이 {len(v)}")
                if k in lim and (min(v) < lim[k][0] or max(v) > lim[k][1]):
                    bad.append(f"{p.name} {k} 범위 {min(v)}~{max(v)}")
                if k.startswith("child") and (None in v or min(v) < 0):
                    bad.append(f"{p.name} {k} 결측·음수")
    # 요약 파일 ↔ 단면 배열 합(브라우저 판정과 같은 규칙). 아동 수 소수 1자리 반올림 오차만 허용
    S = {(r["day"], r["hour"]): r for r in json.loads((SV / "summary" / "seoul_time.json").read_text(encoding="utf-8"))["rows"]}
    dmax = {}
    for p in sorted(SV.glob("slices/base/*.json")):
        o = json.loads(p.read_text(encoding="utf-8"))
        c = np.array(o["child_u18"])
        for m, ths in (("car", man["gap_thresholds"]["car"]), ("walk", man["gap_thresholds"]["walk"]), ("er", man["gap_thresholds"]["er"])):
            t = np.array(o[f"tmin_{m}"])
            for X in ths:
                g = float(c[(t != -2) & ((t == -1) | (t > X))].sum())
                k = f"gap_{m}_{X}"
                dmax[k] = max(dmax.get(k, 0.0), abs(g - S[(o["day"], o["hour"])][k]))
    if max(dmax.values()) > 0.05 * nG:
        bad.append(f"요약 ↔ 배열 합 차이 {dmax}")
    for name in ("facilities.geojson", "pharmacies.geojson", "grid.geojson"):
        o = json.loads((SV / name).read_text(encoding="utf-8"))
        for ft in o["features"]:
            x, y = ft["geometry"]["coordinates"][0][0] if ft["geometry"]["type"] == "Polygon" else ft["geometry"]["coordinates"]
            if not (126.5 < x < 127.5 and 37.3 < y < 37.8):
                bad.append(f"{name} 좌표 범위 밖 {x},{y}")
                break
            for b in ft["properties"].get("open", []) + ft["properties"].get("er_open", []):
                if not (0 <= b < 2 ** 24):
                    bad.append(f"{name} 운영 비트 범위 {b}")
                    break
    g = json.loads((SV / "grid.geojson").read_text(encoding="utf-8"))["features"]
    if [ft["properties"]["i"] for ft in g] != list(range(nG)):
        bad.append("grid.geojson i 순서")
    files = [p for p in SV.rglob("*") if p.is_file() and p.relative_to(SV).parts[0] != "preview"]
    big = max(files, key=lambda p: p.stat().st_size)
    return {"strict_json_files": n_json, "strict_json_failed": len(strict_bad), "files": len(files), "total_mb": round(sum(p.stat().st_size for p in files) / 2 ** 20, 2),
            "max_file": big.relative_to(SV).as_posix(), "max_file_kb": round(big.stat().st_size / 1024, 1),
            "slices_base": len(list(SV.glob("slices/base/*.json"))), "scenario_files": len(list(SV.glob("scenarios/*/*_*.json"))),
            "arrays_checked": n_arr, "summary_vs_array_max_abs": {k: round(v, 2) for k, v in dmax.items()}, "facilities": len(json.loads((SV / "facilities.geojson").read_text(encoding="utf-8"))["features"]),
            "pharmacies": len(json.loads((SV / "pharmacies.geojson").read_text(encoding="utf-8"))["features"]), "problems": bad}



# ================================================================== 외곽 공급(안 1, gap_only) — v1.3_outside
# 서울 밖(경기·인천) core·basic 응급을 공백 지표(tmin_car·gap 10/15/20/30, tmin_er·gap_er 15/20/30)에만 더한다.
# E2SFCA A·조제 연계·도보 접근은 서울 기관만(외곽 수요가 없어 경쟁 계산 불가). 단계 check → indicators → compare.
OUT_STAGES = ["check", "indicators", "compare"]
GAPC = [f"gap_{x}" for x in THR] + [f"gap_er_{x}" for x in ERT]
GKEY = ["grid_id"] + KEY


def sha256(p, chunk=1 << 22):
    import hashlib
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def outside_inputs(ctx):
    """외곽 기관 점·운영표 → (점, 운영표, core hpid, basic 응급 hpid). 서울 기관과 hpid 가 겹치면 멈춘다."""
    f = pyogrio.read_dataframe(ROOT / OS["facility"], read_geometry=False)
    h = pd.read_parquet(ROOT / OS["hours"])
    dup = sorted(set(f.hpid) & set(ctx.fac.hpid))
    if dup:
        raise SystemExit(f"외곽 기관 hpid 가 서울 기관과 겹침: {dup[:10]}")
    core = sorted(f[f.peds_tier == "core"].hpid)                               # 정책 후보는 core 로 올리지 않음 → 자체 판정 core 만
    er = sorted(f[f.er_tier == "basic"].hpid)
    return f, h, core, er


def outside_od_path(hour):
    d = ROOT / OS["od_dir"]
    fs = sorted(d.glob(OS["od_drive"].format(hour=hour)))
    if len(fs) != 1:
        raise SystemExit(f"외곽 OD h{hour:02d}: 파일 {len(fs)}개 ({d}/{OS['od_drive'].format(hour=hour)})")
    return fs[0]


def outside_od(ctx, hour, ofids):
    """외곽 OD(서울 격자 → 외곽 기관) 한 시각, 필요한 열만 → (OD 격자→시간 순, OD 에 있는 hpid 집합)."""
    t = ds.dataset(outside_od_path(hour)).to_table(columns=["grid_id", "hpid", "time_min"], filter=pc.field("hpid").isin(ofids))
    g = pc.index_in(t["grid_id"], value_set=ctx.gid).to_numpy(zero_copy_only=False)
    if np.isnan(g.astype(float)).any():
        raise SystemExit(f"격자 목록에 없는 grid_id 가 외곽 OD h{hour:02d} 에 있음")
    h = pc.index_in(t["hpid"], value_set=pa.array(ofids)).to_numpy(zero_copy_only=False)
    g, h = g.astype(np.int32), h.astype(np.int32)
    tm = t["time_min"].to_numpy().astype(np.float32)
    o = np.lexsort((tm, g))
    return OD(g[o], h[o], tm[o], list(ofids)), set(pc.unique(t["hpid"]).to_pylist())


def tmin_arg(od, mask, nG, cap):
    """tmin_of 와 같은 값 + 가장 가까운 기관의 OD 순번(없으면 -1)."""
    m = mask[od.h] & (od.t <= cap)
    gm, tm, hm = od.g[m], od.t[m], od.h[m]
    out, arg = np.full(nG, np.nan), np.full(nG, -1)
    if len(gm):
        u, first = np.unique(gm, return_index=True)
        out[u], arg[u] = tm[first], hm[first]
    return out, arg


def combine(ts, sa, sf, to, oa, of):
    """서울 최단·외곽 최단 → (최단, 출처 '서울'/'외곽', hpid). 같으면 서울."""
    use_o = (to < ts) | (np.isnan(ts) & ~np.isnan(to))
    t = np.where(use_o, to, ts)
    src = np.where(np.isnan(t), None, np.where(use_o, "외곽", "서울")).astype(object)
    hp = np.where(use_o, np.array(of, dtype=object)[np.maximum(oa, 0)], np.array(sf, dtype=object)[np.maximum(sa, 0)])
    hp = np.where(np.isnan(t), None, hp).astype(object)
    return t, src, hp


def cmp_paths():
    d = ROOT / RUN["results_root"] / OS["compare"]["version"]
    tg = OS["compare"]["tag"]
    return d / f"access_grid_time_{tg}.parquet", d / f"summary_seoul_time_{tg}.csv", d / f"summary_gu_time_{tg}.csv"


# ---------------------------------------------------------------- 3절 입력 점검(읽기만)
def time_sample(ctx, ocore, req, hour=21, n=10, seed=0):
    """경계 0~2km 표본 격자 n개: 같은 시각 서울 core·외곽 core 까지 이동시간 ÷ 직선거리(분/km) 비교(직선 2~10km 기관)."""
    gd = pd.read_parquet(ROOT / OS["grid_dist"], columns=["grid_id", "dist_boundary_m", "nearest_neighbor"])
    pick = gd[gd.dist_boundary_m < 2000].sample(n, random_state=seed)
    cen = ctx.grid.set_index("grid_id").geometry.centroid
    sxy = ctx.fac.set_index("hpid").geometry
    oxy = req.set_index("hpid")[["x_5179", "y_5179"]]
    od, _ = ctx.od(hour)
    oo, _ = outside_od(ctx, hour, ocore)
    gi = pd.Series(np.arange(ctx.nG), index=ctx.grid.grid_id.values)
    score = set(ctx.core)
    rows = []
    for r in pick.itertuples():
        k, c = gi[r.grid_id], cen[r.grid_id]
        out = {"grid_id": r.grid_id, "nearest_neighbor": r.nearest_neighbor, "dist_boundary_m": round(r.dist_boundary_m, 1)}
        for nm, o, xy in (("seoul", od, None), ("out", oo, oxy)):
            m = o.g == k
            fid = np.array(o.fids, dtype=object)[o.h[m]]
            tt = o.t[m].astype(float)
            keep = np.array([x in score for x in fid]) if nm == "seoul" else np.ones(len(fid), bool)
            fid, tt = fid[keep], tt[keep]
            if nm == "seoul":
                px = np.array([sxy[x].x for x in fid]); py = np.array([sxy[x].y for x in fid])
            else:
                px, py = xy.loc[fid, "x_5179"].to_numpy(float), xy.loc[fid, "y_5179"].to_numpy(float)
            dk = np.hypot(px - c.x, py - c.y) / 1000
            sel = (dk >= 2) & (dk <= 10)
            out[f"n_{nm}_2_10km"] = int(sel.sum())
            out[f"min_per_km_{nm}"] = round(float(np.median(tt[sel] / dk[sel])), 3) if sel.any() else None
            out[f"tmin_{nm}"] = round(float(tt.min()), 2) if len(tt) else None
        a, b = out["min_per_km_seoul"], out["min_per_km_out"]
        out["ratio_out_vs_seoul"] = round(b / a, 3) if a and b else None
        rows.append(out)
    return rows


def stage_outside_check(ctx):
    t0 = time.time()
    bad, warn = [], []
    f, oh, ocore, oer = outside_inputs(ctx)
    req = pd.read_csv(ROOT / OS["od_request"], dtype={"hpid": str})
    d = ROOT / OS["od_dir"]
    js = json.loads((d / OS["od_summary_json"]).read_text(encoding="utf-8"))
    exp_rows = js.get("od_rows_by_hour_within_45min", {})
    rep = {"created": time.strftime("%Y-%m-%d %H:%M"), "od_dir": OS["od_dir"], "od_drive": OS["od_drive"],
           "note_path": "C 전달 폴더·파일 이름이 요청서 문안(PartC_link_outside/, ..._outside_hourly_...)과 다름 → config 만 고침, 파일은 그대로"}
    # A 쪽 v3 해시, C summary 기록과 대조
    rep["a_v3_sha256"] = {k: {"file": OS[k], "sha256": sha256(ROOT / OS[k])} for k in ("facility", "hours", "od_request")}
    c_hash = {k: v for k, v in js.items() if "sha" in k.lower() or "hash" in k.lower()}
    nm = lambda s: str(s or "").replace("\\", "/").rsplit("/", 1)[-1]
    cva = {"c_version": js.get("version"), "c_request_source_name": nm(js.get("request_source")),
           "c_facility_source_name": nm(js.get("facility_source")), "c_facility_count": js.get("facility_count"),
           "c_grid_count": js.get("grid_count"), "c_hashes_in_json": c_hash,
           "od_request_name_match": nm(js.get("request_source")) == Path(OS["od_request"]).name,
           "facility_name_match": nm(js.get("facility_source")) == Path(OS["facility"]).name,
           "facility_count_match": js.get("facility_count") == len(req),
           "input_hash_in_c_json": any(("request" in k.lower() or "facility" in k.lower()) for k in c_hash)}
    rep["c_vs_a"] = cva
    if not cva["input_hash_in_c_json"]:
        warn.append("C summary JSON 에 od_request·기관 점 입력 해시가 없음(osm·속도 프로필 해시만) → 파일 이름·기관 수로만 대조")
    for k in ("od_request_name_match", "facility_name_match", "facility_count_match"):
        if not cva[k]:
            bad.append(f"C 입력 대조 실패: {k}")
    # OD 파일 24개: 해시·행 수·시각·hpid·격자·이동시간·접속거리
    snap_ref = pd.read_csv(ODDIR / IN["grid_snap_file"], dtype={"grid_id": str}, usecols=["grid_id", "snap_grid_m"]).set_index("grid_id").snap_grid_m
    gset = set(ctx.grid.grid_id)
    tol = OS.get("snap_tol_m", 0.01)
    hp_all, files = set(), {}
    for h in range(24):
        p = outside_od_path(h)
        t = ds.dataset(p).to_table(columns=["grid_id", "hpid", "time_min", "snap_grid_m", "hour"])
        n = t.num_rows
        hv = sorted(int(x) for x in pc.unique(t["hour"]).to_pylist())
        hp = set(pc.unique(t["hpid"]).to_pylist())
        mm = pc.min_max(t["time_min"]).as_py()
        agg = t.select(["grid_id", "snap_grid_m"]).group_by("grid_id").aggregate([("snap_grid_m", "min"), ("snap_grid_m", "max")]).to_pandas()
        del t
        ref = snap_ref.reindex(agg.grid_id).to_numpy(float)
        dif = np.abs(agg.snap_grid_m_min.to_numpy(float) - ref)
        e = exp_rows.get(f"h{h:02d}")
        x = {"file": p.name, "sha256": sha256(p), "rows": n, "json_rows": e, "hour_values": hv, "hpid": len(hp),
             "grids": len(agg), "grids_not_in_B": len(set(agg.grid_id) - gset), "time_min": [round(mm["min"], 3), round(mm["max"], 3)],
             "snap_within_file_max_m": round(float((agg.snap_grid_m_max - agg.snap_grid_m_min).max()), 4),
             "snap_vs_seoul_max_m": round(float(np.nanmax(dif)), 4), "snap_ref_missing": int(np.isnan(ref).sum()),
             "snap_over_tol": int((dif > tol).sum())}
        files[f"h{h:02d}"] = x
        if n != e:
            bad.append(f"OD 행 수 h{h:02d}: {n} ≠ C json {e}")
        if hv != [h]:
            bad.append(f"OD hour 값 h{h:02d}: {hv}")
        if x["grids_not_in_B"]:
            bad.append(f"B 격자에 없는 grid_id h{h:02d}: {x['grids_not_in_B']}")
        if x["snap_over_tol"] or x["snap_ref_missing"] or x["snap_within_file_max_m"] > tol:
            bad.append(f"접속거리 불일치 h{h:02d}: {x['snap_over_tol']}격자")
        if mm["min"] < 0 or mm["max"] > 45 + 1e-9:
            bad.append(f"time_min 범위 h{h:02d}: {mm}")
        hp_all |= hp
        log(f"  [check] h{h:02d} {n:,}행 (json {e:,}) hpid {len(hp)} 격자 {len(agg)} 시간 {x['time_min']} 접속 최대차 {x['snap_vs_seoul_max_m']}m")
    rep["od_files"] = files
    rep["od_rows_total"] = int(sum(v["rows"] for v in files.values()))
    req_set, seoul = set(req.hpid), set(ctx.fac.hpid)
    rep["hpid"] = {"od": len(hp_all), "od_request": len(req_set), "od_minus_request": sorted(hp_all - req_set)[:20],
                   "request_minus_od": sorted(req_set - hp_all)[:20], "outside_core": len(ocore), "outside_core_eq_request": set(ocore) == req_set,
                   "overlap_seoul": len(hp_all & seoul), "er_basic": oer, "er_basic_in_od": all(x in hp_all for x in oer)}
    if hp_all != req_set:
        bad.append(f"OD hpid ≠ od_request: OD {len(hp_all)}, 요청 {len(req_set)}")
    if set(ocore) != req_set:
        bad.append("외곽 core ≠ od_request")
    if rep["hpid"]["overlap_seoul"]:
        bad.append(f"서울 기관과 겹치는 hpid {rep['hpid']['overlap_seoul']}")
    if not rep["hpid"]["er_basic_in_od"]:
        bad.append("외곽 basic 응급이 OD 에 없음")
    # 이동시간 분포 표본(경계 0~2km 격자 10개, 21시)
    ts = time_sample(ctx, ocore, req)
    rep["time_sample_h21"] = ts
    rr = [x["ratio_out_vs_seoul"] for x in ts if x["ratio_out_vs_seoul"]]
    rep["time_sample_ratio"] = {"min": min(rr), "median": float(np.median(rr)), "max": max(rr), "rule": "0.67~1.5 밖이면 경고, 0.5~2 밖이면 멈춤"}
    if any(r < 0.5 or r > 2 for r in rr):
        bad.append(f"외곽/서울 분/km 비 비정상: {rr}")
    elif any(r < 0.67 or r > 1.5 for r in rr):
        warn.append(f"외곽/서울 분/km 비가 0.67~1.5 밖인 표본 있음: {rr}")
    rep["warnings"], rep["problems"], rep["sec"] = warn, bad, round(time.time() - t0, 1)
    (OUT / f"check_inputs_{TAG}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"[check] OD 24파일 {rep['od_rows_total']:,}행, hpid {len(hp_all)} (요청 {len(req_set)}, 서울과 겹침 {rep['hpid']['overlap_seoul']}), "
        f"분/km 비(외곽÷서울) {rep['time_sample_ratio']}")
    log("  경고:", warn or "없음")
    log("  문제:", bad or "없음")
    if bad:
        raise SystemExit("외곽 입력 점검 실패 — 멈춤")
    return {"od_rows_total": rep["od_rows_total"], "od_files": {k: {"sha256": v["sha256"], "rows": v["rows"]} for k, v in files.items()},
            "a_v3_sha256": rep["a_v3_sha256"], "c_vs_a": cva, "warnings": warn, "time_sample_ratio": rep["time_sample_ratio"]}


# ---------------------------------------------------------------- 4절 기본 계산 + 필수 검증
def stage_outside_indicators(ctx):
    t0 = time.time()
    f, oh, ocore, oer = outside_inputs(ctx)
    ofids = sorted(set(ocore) | set(oer))
    base = make_run(ctx, "v1.2", ctx.hours, ctx.core)                          # v1.2 기본과 같은 run(서울 공급)
    o_core, o_er = open_sets(oh, ocore, "outpatient"), open_sets(oh, oer, "er")
    cap = P["tmin_cap_min"]
    rows, rows_s, grids = [], [], []
    for hr in range(24):
        od, miss = ctx.od(hr)
        oo, _ = outside_od(ctx, hr, ofids)
        for dt, wd, _ in [s for s in SECTIONS if s[2] == hr]:
            k = (dt, wd, hr)
            r, n, _ = section(ctx, base, od, miss, dt, wd, hr)                 # v1.2 와 같은 계산(서울 공급만)
            ex = r.excluded.to_numpy() == 1
            ts, sa = tmin_arg(od, od.mask(base.open_core.get(k, set())), ctx.nG, cap)
            to, oa = tmin_arg(oo, oo.mask(o_core.get(k, set())), ctx.nG, cap)
            es, sea = tmin_arg(od, od.mask(base.open_er.get(k, set())), ctx.nG, cap)
            eo, oea = tmin_arg(oo, oo.mask(o_er.get(k, set())), ctx.nG, cap)
            for a in (ts, to, es, eo):
                a[ex] = np.nan
            t, src, hp = combine(ts, sa, od.fids, to, oa, oo.fids)
            e, esrc, ehp = combine(es, sea, od.fids, eo, oea, oo.fids)
            r2 = r.copy()
            r2["tmin_car"], r2["tmin_er_car"] = t, e
            for x in THR:
                r2[f"covered_{x}"] = np.where(ex, np.nan, (t <= x).astype(float))
            for x in ERT:
                r2[f"covered_er_{x}"] = np.where(ex, np.nan, (e <= x).astype(float))
            r2["tmin_car_seoul"], r2["tmin_car_out"], r2["nearest_src"], r2["nearest_hpid"] = ts, to, src, hp
            r2["tmin_er_seoul"], r2["tmin_er_out"], r2["nearest_er_src"], r2["nearest_er_hpid"] = es, eo, esrc, ehp
            g13, g12 = gaps(r2), gaps(r)
            meta_k = {"day_type": dt, "weekday": wd, "hour": hr, "open_core": n, "open_core_outside": len(o_core.get(k, set())),
                      "open_er_seoul": len(base.open_er.get(k, set())), "open_er_outside": len(o_er.get(k, set())),
                      "od_missing_grids": int(miss.sum()), "snap_long_grids": int(ctx.snap_long.sum())}
            rows.append({**g13, **meta_k})
            rows_s.append({**g12, **meta_k})
            grids.append(r2)
        log(f"  [indicators] h{hr:02d} 외곽 OD {len(oo.g):,}행, {time.time() - t0:.0f}초")
    acc = pd.concat(grids, ignore_index=True)
    del grids
    num = ["child_u18", "A_e2sfca", "tmin_car"] + [f"covered_{x}" for x in THR] + ["tmin_er_car"] + [f"covered_er_{x}" for x in ERT] + \
          ["tmin_car_seoul", "tmin_car_out", "tmin_er_seoul", "tmin_er_out"]
    wdm = acc[acc.day_type == "wd"].groupby(["grid_id", "hour"], sort=False).agg(
        {**{c: "mean" for c in num}, "od_missing": "max", "snap_long": "max", "excluded": "max"}).reset_index()
    wdm["day_type"], wdm["weekday"] = "wd", "wd"
    for c in ("nearest_src", "nearest_hpid", "nearest_er_src", "nearest_er_hpid"):
        wdm[c] = None                                                              # 평일 평균 행: 가장 가까운 기관은 요일마다 다름 → 비움
    acc = pd.concat([acc, wdm[acc.columns]], ignore_index=True)
    for c in ("grid_id", "day_type", "weekday", "nearest_src", "nearest_hpid", "nearest_er_src", "nearest_er_hpid"):
        acc[c] = acc[c].astype("string")
    acc["hour"] = acc.hour.astype("int8")
    for c in ("od_missing", "snap_long", "excluded"):
        acc[c] = acc[c].astype("int8")
    S = wd_mean(pd.DataFrame(rows), by=())
    S0 = wd_mean(pd.DataFrame(rows_s), by=())
    ver = verify_outside(ctx, acc, S, S0)
    acc.to_parquet(OUT / f"access_grid_time_{TAG}.parquet", index=False)
    # 서울 요약: v1.2 형식 + v1.2 저장값·차이
    _, vs, vg = cmp_paths()
    V = pd.read_csv(vs).set_index(KEY)
    X = S.set_index(KEY)
    for c in GAPC:
        X[f"{c}_v1.2"] = V.loc[X.index, c].to_numpy()
        X[f"{c}_diff"] = X[c] - X[f"{c}_v1.2"]
    b = P["gap_base_min"]
    X[f"pct_{b}"] = 100 * X[f"gap_{b}"] / X.demand_valid
    X[f"pct_{b}_v1.2"] = 100 * X[f"gap_{b}_v1.2"] / X.demand_valid
    X = X.reset_index()
    save_csv(X, f"summary_seoul_time_{TAG}.csv")
    gu = gu_table(acc[["grid_id"] + KEY + ["child_u18", "A_e2sfca"] + [f"covered_{x}" for x in THR] + [f"covered_er_{x}" for x in ERT] +
                      ["od_missing", "snap_long", "excluded"]], ctx.grid)
    save_csv(gu, f"summary_gu_time_{TAG}.csv")
    meta = {"sections": len(SECTIONS), "summary_rows": len(X), "grid_rows": len(acc), "outside_core": len(ocore), "outside_er_basic": len(oer),
            "verify": ver, "sec": round(time.time() - t0, 1)}
    pick = [("wd", "tue", 21), ("wd", "tue", 23), ("sat", "sat", 18), ("sun", "sun", 14), ("sun", "sun", 21), ("wd", "tue", 3), ("sun", "sun", 7)]
    log(f"[indicators] {len(SECTIONS)} 단면 + 평일 평균, 격자 행 {len(acc):,}, {meta['sec']}초")
    log(X.set_index(KEY).loc[pick][["open_core", "open_core_outside", "gap_15_v1.2", "gap_15", "gap_15_diff", "gap_er_15_v1.2", "gap_er_15"]].round(0).to_string())
    if ver["failed"]:
        raise SystemExit(f"필수 검증 실패 — 멈춤: {ver['failed']}")
    return meta


def verify_outside(ctx, acc, S, S0):
    """4.2 필수 검증: 단조성, 재현성(외곽 빼면 v1.2), A 불변, 수요 동일. 결과 check_verify_*.json."""
    vp, vs, _ = cmp_paths()
    cols = ["child_u18", "A_e2sfca", "tmin_car", "tmin_er_car", "excluded"]
    V = pd.read_parquet(vp, columns=GKEY + cols)
    V = V[V.weekday != "wd"]                                                       # 실제 단면(168)끼리 대조. 평일 평균 행은 평균이라 단조성 대상 아님
    real = acc[acc.weekday != "wd"]
    M = real[GKEY + cols + ["tmin_car_seoul", "tmin_er_seoul"]].merge(V, on=GKEY, how="outer", suffixes=("", "_v12"), indicator=True)
    rep = {"rows_v1.3_all": len(acc), "rows_v1.2_all": int(pd.read_parquet(vp, columns=["hour"]).shape[0]),
           "real_section_rows": len(real), "merge_unmatched": int((M._merge != "both").sum())}
    M = M[M._merge == "both"]
    ok = M.excluded == 0

    def worse(a, b):     # a(v1.3) 가 b(v1.2) 보다 나쁜 칸: 더 길거나, v1.2 는 있는데 v1.3 은 없음
        return int((ok & ((M[a] > M[b] + 1e-9) | (M[a].isna() & M[b].notna()))).sum())

    def same(a, b):
        x, y = M[a].to_numpy(float), M[b].to_numpy(float)
        nan_mis = int((np.isnan(x) != np.isnan(y)).sum())
        d = np.abs(x - y)
        return {"max_abs": float(np.nanmax(d)) if np.isfinite(d).any() else 0.0, "nan_mismatch": nan_mis}

    rep["monotone"] = {"tmin_car_violations": worse("tmin_car", "tmin_car_v12"), "tmin_er_violations": worse("tmin_er_car", "tmin_er_car_v12"),
                       "gap_sections_violations": {c: int((S[c] > S0[c] + 1e-6).sum()) for c in GAPC},
                       "tmin_car_improved_cells": int((ok & ((M.tmin_car < M.tmin_car_v12) | (M.tmin_car.notna() & M.tmin_car_v12.isna()))).sum()),
                       "tmin_er_improved_cells": int((ok & ((M.tmin_er_car < M.tmin_er_car_v12) | (M.tmin_er_car.notna() & M.tmin_er_car_v12.isna()))).sum())}
    Vs = pd.read_csv(vs).set_index(KEY)
    X0 = S0.set_index(KEY)
    rep["repro"] = {"tmin_car_seoul_vs_v1.2": same("tmin_car_seoul", "tmin_car_v12"), "tmin_er_seoul_vs_v1.2": same("tmin_er_seoul", "tmin_er_car_v12"),
                    "gap_summary_max_abs": {c: float((X0[c] - Vs.loc[X0.index, c]).abs().max()) for c in GAPC},
                    "excluded_mismatch": int((M.excluded != M.excluded_v12).sum())}
    X = S.set_index(KEY)
    rep["A_unchanged"] = {"A_e2sfca": same("A_e2sfca", "A_e2sfca_v12"),
                          "A_child_weighted_max_abs": float((X.A_child_weighted - Vs.loc[X.index, "A_child_weighted"]).abs().max())}
    cs = M.groupby(KEY)[["child_u18", "child_u18_v12"]].sum()
    rep["demand_same"] = {"section_child_sum_max_abs": float((cs.child_u18 - cs.child_u18_v12).abs().max()),
                          "child_u18_cell_max_abs": same("child_u18", "child_u18_v12")["max_abs"],
                          "demand_valid_max_abs": float((X.demand_valid - Vs.loc[X.index, "demand_valid"]).abs().max()),
                          "sections": int(len(cs))}
    f = []
    if rep["merge_unmatched"] or rep["rows_v1.3_all"] != rep["rows_v1.2_all"]:
        f.append("격자 행 대응")
    m = rep["monotone"]
    if m["tmin_car_violations"] or m["tmin_er_violations"] or any(m["gap_sections_violations"].values()):
        f.append("단조성")
    r = rep["repro"]
    if any(v["max_abs"] > 0 or v["nan_mismatch"] for v in (r["tmin_car_seoul_vs_v1.2"], r["tmin_er_seoul_vs_v1.2"])) or \
            max(r["gap_summary_max_abs"].values()) > 1e-6 or r["excluded_mismatch"]:
        f.append("재현성")
    a = rep["A_unchanged"]
    if a["A_e2sfca"]["max_abs"] > 0 or a["A_e2sfca"]["nan_mismatch"] or a["A_child_weighted_max_abs"] > 1e-12:
        f.append("A 불변")
    dd = rep["demand_same"]
    if dd["section_child_sum_max_abs"] > 1e-6 or dd["demand_valid_max_abs"] > 1e-6:
        f.append("수요 동일")
    rep["failed"] = f
    (OUT / f"check_verify_{TAG}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"[verify] 단조성 위반 tmin_car {m['tmin_car_violations']} · tmin_er {m['tmin_er_violations']} · 공백 단면 {sum(m['gap_sections_violations'].values())}, "
        f"재현 tmin {r['tmin_car_seoul_vs_v1.2']} 공백 최대차 {max(r['gap_summary_max_abs'].values()):.2e}, A {a}, 수요 {dd}")
    log("  실패:", f or "없음")
    return rep


# ---------------------------------------------------------------- 비교(192 단면 전체)
def stage_outside_compare(ctx):
    S = pd.read_csv(OUT / f"summary_seoul_time_{TAG}.csv")
    out = []
    for d in S.to_dict("records"):
        for c in GAPC:
            v12, v13 = d[f"{c}_v1.2"], d[c]
            out.append({"day_type": d["day_type"], "weekday": d["weekday"], "hour": d["hour"], "indicator": c,
                        "children": d["demand_valid"], "gap_v1.2": v12, "gap_v1.3": v13, "reduction": v12 - v13,
                        "reduction_pct": 100 * (v12 - v13) / v12 if v12 else np.nan,
                        "pct_v1.2": 100 * v12 / d["demand_valid"], "pct_v1.3": 100 * v13 / d["demand_valid"],
                        "open_core_seoul": d["open_core"], "open_core_outside": d["open_core_outside"],
                        "open_er_seoul": d["open_er_seoul"], "open_er_outside": d["open_er_outside"]})
    C = pd.DataFrame(out)
    save_csv(C.round(4), f"compare_v1.2_seoul_time_{TAG}.csv")
    _, _, vg = cmp_paths()
    g0 = pd.read_csv(vg, dtype={"gu_cd": str})
    g1 = pd.read_csv(OUT / f"summary_gu_time_{TAG}.csv", dtype={"gu_cd": str})
    G = g0[["gu_cd", "gu_nm"] + KEY + ["child_u18"] + GAPC].merge(g1[["gu_cd"] + KEY + GAPC], on=["gu_cd"] + KEY, suffixes=("_v1.2", "_v1.3"))
    for c in GAPC:
        G[f"{c}_reduction"] = G[f"{c}_v1.2"] - G[f"{c}_v1.3"]
    save_csv(G.round(3), f"compare_v1.2_gu_time_{TAG}.csv")
    b = C[(C.indicator == "gap_15") & C.weekday.isin(["tue", "sat", "sun"])]
    log(f"[compare] 192 단면 × {len(GAPC)} 지표 = {len(C)}행. 15분 공백 감소 최대 {b.reduction.max():,.0f}명, 감소율 중앙값 {b.reduction_pct.median():.1f}%")
    return {"rows": len(C), "gu_rows": len(G)}


# ================================================================== 실행
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="쉼표로 단계 지정: " + ",".join(STAGES) + " (--outside-supply 면 " + ",".join(OUT_STAGES) + ")")
    ap.add_argument("--demand-mode", default=None, help="hourly | fixed_night (config analysis_run.demand_mode 덮어씀)")
    ap.add_argument("--outside-supply", action="store_true", help="외곽 공급을 공백 지표에만 더함(결과 v1.3_outside, 단계 check·indicators·compare)")
    a = ap.parse_args()
    stages = OUT_STAGES if a.outside_supply else STAGES
    only = [s for s in a.only.split(",") if s] or list(stages)
    bad = [s for s in only if s not in stages]
    if bad:
        raise SystemExit(f"모르는 단계 {bad} (가능: {stages})")
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    ctx = Ctx()
    log(f"[{VER}] 수요 {DEMAND_MODE}, 입력 읽기 {ctx.load_sec}초, 단계 {only}")
    mp = OUT / f"meta_{TAG}.json"
    meta = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    if a.outside_supply:
        fns = {"check": stage_outside_check, "indicators": stage_outside_indicators, "compare": stage_outside_compare}
    else:
        fns = {"check": stage_check, "indicators": stage_indicators, "link": stage_link, "sens": stage_sens,
               "decompose": stage_decompose, "compare": stage_compare, "export_service": stage_export_service}
    for s in only:
        ts = time.time()
        if s == "report":
            stage_report(ctx, meta)
            continue
        r = fns[s](ctx)
        if s == "check" and not a.outside_supply:
            r = {k: v for k, v in (r or {}).items() if k not in ("od_missing_facilities", "isolated_core", "od_rows")}
        meta[s] = r
        meta[s + "_sec"] = round(time.time() - ts, 1)
    meta.update({"version": VER, "demand_mode": DEMAND_MODE, "updated": time.strftime("%Y-%m-%d %H:%M"), "params": P, "inputs": IN,
                 "last_run_sec": round(time.time() - t0, 1)})
    if a.outside_supply:
        meta.update({"outside_supply_scope": OS.get("scope", "gap_only"), "base_version": OS["compare"]["version"],
                     "outside_inputs": {k: OS[k] for k in ("facility", "hours", "od_request", "od_dir", "od_drive", "od_summary_json", "grid_dist")},
                     "recomputed": ["tmin_car", "gap_10/15/20/30", "tmin_er_car", "gap_er_15/20/30"],
                     "seoul_only": ["A_e2sfca", "A_child_weighted", "link(조제 연계)", "walk(도보 접근)"]})
    mp.write_text(json.dumps(meta, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"[{VER}] 끝 {time.time() - t0:.0f}초")


if __name__ == "__main__":
    main()
