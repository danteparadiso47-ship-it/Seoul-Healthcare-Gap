"""0단계: data/raw 의 원본을 data/raw/<출처>/ 로 복사한다 (원본은 건드리지 않음).
이미 같은 크기의 파일이 있으면 건너뛴다. 복사본은 읽기 전용으로 둔다."""
import os
import shutil
import stat
from pathlib import Path

from common import ROOT, S


def copy_file(src: Path, dst: Path) -> str:
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        return "skip"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        os.chmod(dst, stat.S_IWRITE)
    shutil.copy2(src, dst)
    os.chmod(dst, stat.S_IREAD)            # 읽기 전용
    return "copy"


def main():
    n = {"copy": 0, "skip": 0}
    for source, items in S["raw_copy"].items():
        for it in items:
            src = ROOT / it["from"]
            if not src.exists():
                raise SystemExit(f"원본 없음: {it['from']}")
            base = ROOT / "data" / "raw" / source
            if src.is_dir():
                dst_dir = base / it.get("to", src.name)
                for f in src.rglob("*"):
                    if f.is_file():
                        n[copy_file(f, dst_dir / f.relative_to(src))] += 1
            else:
                n[copy_file(src, base / it.get("to", src.name))] += 1
    print(f"[s00] data/raw 복사: 새로 복사 {n['copy']}개, 이미 있음 {n['skip']}개")


if __name__ == "__main__":
    main()
