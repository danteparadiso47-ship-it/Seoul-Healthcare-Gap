"""A 공급 공통 유틸: 루트·config 로드, 경로, 시각 정규화, 이름·주소 정규화."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]          # 프로젝트 루트 = 8. Github 업로드
CFG = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
S = CFG["supply"]
REF = S["ref_date"]
INTERIM = ROOT / S["interim_dir"]
PROCESSED = ROOT / S["processed_dir"]
INTERIM.mkdir(parents=True, exist_ok=True)
PROCESSED.mkdir(parents=True, exist_ok=True)


def inp(key: str) -> Path:
    return ROOT / S["input"][key]


def rel(p: Path) -> str:
    """보고용: 루트 기준 상대경로 문자열."""
    return Path(p).resolve().relative_to(ROOT).as_posix()


DAYS = list(range(1, 9))
TCOLS = [f"dutyTime{k}{x}" for k in DAYS for x in "sc"]


def norm_t(v) -> str:
    """시각 문자열 정규화: 빈 값 유지, 숫자 1~3자리는 앞에 0을 붙여 4자리."""
    if v is None:
        return ""
    s = str(v).strip()
    if s.lower() in ("", "nan", "none", "null", "<na>"):
        return ""
    if s.isdigit() and len(s) < 4:
        s = s.zfill(4)
    return s


# ---------------- 이름·주소 정규화 (API 검증 nmc_check.py 의 심평원 매칭과 같은 방식)
_CORP = re.compile(r"의료법인|재단법인|사단법인|사회복지법인|학교법인|\(의\)|\(재\)|\(사\)|\(복\)|\(학\)")
_ADDR = re.compile(r"서울(?:특별시|시)?\s*(\S+구)\s+(\S+?(?:로|길))\s*(\d+(?:-\d+)?)")
_GENERIC = sorted(["소아청소년과", "소아청소년", "소아과", "정신건강의학과", "신경정신과", "정신과", "마취통증의학과",
                   "통증의학과", "마취과", "성형외과", "신경외과", "정형외과", "흉부외과", "피부과", "안과", "비뇨의학과",
                   "비뇨기과", "이비인후과", "산부인과", "재활의학과", "가정의학과", "영상의학과", "내과", "외과", "신경과",
                   "클리닉", "의원", "병원"], key=len, reverse=True)


def name_key(s) -> str:
    s = _CORP.sub("", str(s))
    return re.sub(r"[\s()\[\]·.,\-&'\"]", "", s).lower()


def addr_key(s) -> str:
    """'서울특별시 광진구 긴고랑로13길 62, 1층' → '광진구|긴고랑로13길|62'."""
    m = _ADDR.search(str(s))
    return "|".join(m.groups()) if m else ""


def gu_of(s) -> str:
    m = re.search(r"서울(?:특별시|시)?\s*(\S+구)", str(s))
    return m.group(1) if m else ""


def core_key(nk: str) -> str:
    for g in _GENERIC:
        nk = nk.replace(g, "")
    return nk


def sim(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()
