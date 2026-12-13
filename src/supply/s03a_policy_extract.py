"""3단계-a: 서울시 야간휴일 소아진료 의료기관 현황(20261008) pdf 에서 정책 지정 기관 목록 추출.
pdf 는 1쪽 표(행 = 유형, 열 = 권역). 칸 안의 기관은 원 번호(①~㊿, '◯38' 형식)로 시작한다.
출력: data/interim/A/s03a_policy_list_pdf.csv (no, policy_type, region, name_raw, name)"""
import re

import pandas as pd
import pdfplumber

from common import INTERIM, inp, rel

# 원 번호: ①~⑳(2460~2473), ㉑~㉟(3251~325F), ㊱~㊿(32B1~32BF), 그리고 '◯38' 처럼 큰 원+숫자
_CIRCLED = {**{chr(0x2460 + i): i + 1 for i in range(20)},
            **{chr(0x3251 + i): i + 21 for i in range(15)},
            **{chr(0x32B1 + i): i + 36 for i in range(15)}}
_MARK = re.compile("(" + "|".join(map(re.escape, _CIRCLED)) + r"|◯\s*\d{1,2})")

# 표 행 제목 → 계약 값
TYPE_MAP = [("안심의원", "안심의원"), ("안심병원", "안심병원"), ("응급센터", "전문응급센터"), ("달빛", "달빛")]


def mark_no(m: str) -> int:
    return _CIRCLED[m] if m in _CIRCLED else int(re.sub(r"\D", "", m))


def split_cell(cell: str):
    """'① 미래소아청소년과의원\n② 하늘별…' → [(1, '미래소아청소년과의원'), (2, '하늘별…')]"""
    s = (cell or "").replace("\n", " ")
    parts = _MARK.split(s)
    out = []
    for i in range(1, len(parts), 2):
        name = re.sub(r"\s+", " ", parts[i + 1]).strip()
        if name:
            out.append((mark_no(parts[i]), name))
    return out


def main():
    # pdfplumber 의 표 인식(extract_tables)은 이 pdf 에서 마지막 열(서남권역)과 행 제목을 빠뜨린다(칸 선 일부 없음).
    # 그래서 표가 잡은 행 범위(y)와 머리글 칸 범위(x)로 칸 영역을 만들고, 그 영역 안의 글자를 직접 읽는다.
    with pdfplumber.open(inp("seoul_night_pdf")) as pdf:
        if len(pdf.pages) != 1:
            raise SystemExit(f"쪽 수 {len(pdf.pages)} (1쪽 가정). 구조를 확인하세요.")
        pg = pdf.pages[0]
        found = pg.find_tables()
        if len(found) != 1:
            raise SystemExit(f"표가 {len(found)}개입니다(1개 가정). 표 구조를 확인하세요.")
        T = found[0]
        xcols = [(c[0], c[2]) for c in T.rows[0].cells]              # 머리글 칸: 구분, 동북, 동남, 서북, 서남
        ys = [(r.bbox[1], r.bbox[3]) for r in T.rows]
        grid = [[(pg.crop((x0, y0, x1, y1)).extract_text() or "") for (x0, x1) in xcols] for (y0, y1) in ys]
    tb = grid
    header = [re.sub(r"\s+", "", c or "") for c in tb[0]]          # 구분, 동북권역(12), …
    regions = [re.sub(r"\(.*", "", h) for h in header[1:]]
    declared_region = {re.sub(r"\(.*", "", h): int(re.search(r"\((\d+)\)", h).group(1)) for h in header[1:]}
    rows = []
    for r in tb[1:]:
        title = re.sub(r"\s+", "", r[0] or "")
        ptype = next((v for k, v in TYPE_MAP if k in title), None)
        if ptype is None:
            raise SystemExit(f"알 수 없는 행 제목: {title}")
        declared = re.search(r"\((\d+)개소\)", title)
        for reg, cell in zip(regions, r[1:]):
            for no, name in split_cell(cell):
                rows.append({"no": no, "policy_type": ptype, "region": reg, "name_raw": name,
                             "declared_cnt": int(declared.group(1)) if declared else None})
    df = pd.DataFrame(rows).sort_values("no")
    df["name"] = df.name_raw.str.replace(r"\s+", "", regex=True)
    out = INTERIM / "s03a_policy_list_pdf.csv"
    df.to_csv(out, index=False, encoding="utf-8-sig")

    cnt = df.groupby("policy_type").agg(추출=("no", "size"), 표제목_개소=("declared_cnt", "first"))
    print(f"[s03a] pdf 표에서 {len(df)}곳 추출 → {rel(out)}")
    print(cnt.to_string())
    region_cnt = df.groupby("region").size().to_dict()
    print("  권역별 추출:", region_cnt, "| 머리글 개소:", declared_region)
    nos = sorted(df.no)
    print(f"  번호 범위 {nos[0]}~{nos[-1]}, 중복 번호 {df.no.duplicated().sum()}, 빠진 번호 {sorted(set(range(1, nos[-1] + 1)) - set(nos))}")
    return df


if __name__ == "__main__":
    main()
