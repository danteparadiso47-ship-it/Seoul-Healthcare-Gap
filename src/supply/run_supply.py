"""A 공급 전체 실행. 프로젝트 루트(8. Github 업로드)에서:
    python src/supply/run_supply.py              # 처음부터 끝까지
    python src/supply/run_supply.py --until 2    # 2단계까지
    python src/supply/run_supply.py --until 2 --v0-out data/interim/A/check/v0_rerun.gpkg
        # v0 를 다른 경로에 다시 만들어 기존 v0 와 비교할 때 (기존 v0 는 덮어쓰지 않음)
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import ROOT  # noqa: E402
import subprocess  # noqa: E402

import s00_copy_raw, s01_scope, s02_point_v0, s03a_policy_extract, s03b_policy_match  # noqa: E402
import s04_er_tier, s04b_spcsbjt_tier, s05_gu_code, s06_hours, s08_point_v2  # noqa: E402
# s07_point_v1.py 는 v1 이력용으로 남겨 두고 실행하지 않는다(v1 은 공유 전 v2 로 대체, data/interim/A/archive 보관)


def step_check(a):
    from common import PROCESSED, S
    files = [PROCESSED / S["point_file"], PROCESSED / S["hours_file"]]
    bad = 0
    for f in files:
        bad += subprocess.call([sys.executable, "-X", "utf8", str(ROOT / "src" / "supply" / "check_outputs.py"), str(f)])
    if bad:
        raise SystemExit("점검 실패")


def step2(a):
    """v0 는 공개하지 않는다(공유 전 v1 으로 대체). data/interim/A/ 에 만든다.
    같은 이름이 있으면 write_point 가 내용을 비교한다(같으면 유지, 다르면 멈춤). --v0-out 은 검증용 다른 경로."""
    s02_point_v0.main(out=(ROOT / a.v0_out) if a.v0_out else None)


STEPS = [
    (0, "원자료 복사(data/raw)", lambda a: s00_copy_raw.main()),
    (1, "대상 기관 범위", lambda a: s01_scope.main()),
    (2, "기관 점 v0", step2),
    (3, "정책 유형: pdf 추출", lambda a: s03a_policy_extract.main()),
    (3, "정책 유형: hpid 매칭·서울형 csv 비교", lambda a: s03b_policy_match.main()),
    (4, "응급실 계층·최종 범위", lambda a: s04_er_tier.main()),
    (4, "peds_tier 전문과목 기준 재판정(캐시만, API 호출 없음)", lambda a: s04b_spcsbjt_tier.main()),
    (5, "자치구 코드", lambda a: s05_gu_code.main()),
    (6, "기관 운영표(긴 형식) — v3: 정책 기관 API ∪ 서울시 운영시간(s06b)", lambda a: s06_hours.main()),
    (6, "기관 점(현재 v5)", lambda a: s08_point_v2.main()),
    (7, "산출물 점검(check_outputs.py)", step_check),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--until", type=int, default=99, help="이 단계까지 실행")
    ap.add_argument("--v0-out", default=None, help="2단계 v0 저장 경로(루트 기준 상대경로). 검증용")
    a = ap.parse_args()
    for n, name, fn in STEPS:
        if n > a.until:
            break
        print(f"\n=== {n}단계: {name}")
        fn(a)


if __name__ == "__main__":
    main()
