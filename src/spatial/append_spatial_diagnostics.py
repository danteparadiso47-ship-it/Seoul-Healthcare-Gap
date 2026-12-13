from pathlib import Path
import pandas as pd
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

ROOT=Path(__file__).resolve().parents[2]
RES=ROOT/'results'/'spatial'/'tables'; DOC=ROOT/'results'/'spatial'/'report_spatial_analysis_20261206_v2.docx'
global_df=pd.read_csv(RES/'spatial_global_lisa_20261206_v2.csv')
maup=pd.read_csv(RES/'spatial_maup_20261206_v2.csv')
desc=pd.read_csv(RES/'spatial_descriptives_20261206_v2.csv')
weights=pd.read_csv(RES/'spatial_weights_sensitivity_20261206_v2.csv')
joint=pd.read_csv(RES/'spatial_lisa_joint_fdr_20261206_v2.csv')

NAVY='1F4E79'; PALE='D9EAF7'; GRAY='44515D'
def font(run,size=8.2,bold=False,color=GRAY):
    run.font.name='Malgun Gothic'; run._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'),'Malgun Gothic')
    run.font.size=Pt(size); run.bold=bold; run.font.color.rgb=RGBColor.from_string(color)
def table(doc,headers,rows,widths=None,size=7.7):
    t=doc.add_table(rows=1,cols=len(headers)); t.style='Table Grid'; t.alignment=WD_TABLE_ALIGNMENT.CENTER
    for j,val in enumerate(headers):
        c=t.rows[0].cells[j]; c.text=''; sh=OxmlElement('w:shd'); sh.set(qn('w:fill'),PALE); c._tc.get_or_add_tcPr().append(sh)
        r=c.paragraphs[0].add_run(str(val)); font(r,size,True,NAVY); c.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
    for row in rows:
        cells=t.add_row().cells
        for j,val in enumerate(row):
            cells[j].text=''; r=cells[j].paragraphs[0].add_run(str(val)); font(r,size); cells[j].vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
    if widths:
        for rr in t.rows:
            for j,w in enumerate(widths): rr.cells[j].width=Cm(w)
    doc.add_paragraph()
    return t
def para(doc,text,size=9,boldlead=None):
    p=doc.add_paragraph(); p.paragraph_format.space_after=Pt(4)
    if boldlead and text.startswith(boldlead):
        font(p.add_run(boldlead),size,True,NAVY); font(p.add_run(text[len(boldlead):]),size)
    else: font(p.add_run(text),size)
    return p
def shortp(d,h): return ('평일' if d=='wd' else '일요일')+f' {int(h)}시'
def pshow(p): return '≤.001' if p<=.001 else f'{p:.3f}'

doc=Document(DOC); doc.add_page_break()
doc.add_heading('13. 논문 보고 관점의 추가 진단과 보완',level=1)
para(doc,'검토 결과, 기존 Queen 인접 가중치에서 고립 격자를 최근접 격자에 연결할 때 연결이 한쪽 방향으로만 추가될 수 있었습니다. 인접 그래프를 대칭으로 만드는 방식으로 수정해 전역 Moran, LISA, MAUP와 그림을 다시 계산했습니다. 이전 v1 결과표·그림 대신 이 보고서 v2와 2026-12-06 v2 결과 파일을 사용하세요.',9.2)
para(doc,'검정은 분석 변수의 기술통계, 전역 Moran의 기대값·순열 p값·다중검정 보정, LISA의 FDR 적용 범위, 공간가중치 민감도, MAUP 비교 전체의 p값과 보정 q값을 함께 확인하도록 보완했습니다.',9.2)

doc.add_heading('13.1 분석 변수의 분포',level=2)
para(doc,'네 시간단면 모두 격자 8,562개가 빠짐없이 있고 child_u18과 covered_15의 결측은 0개였습니다. 공백부담은 child_u18×(1−covered_15), 공백률은 공백부담/child_u18입니다. 값이 0인 격자 비율이 높아 분포가 0에 집중되어 있음을 기술통계로 함께 보고합니다.',8.8)
drows=[]
for d,h in [('wd',21),('wd',23),('sun',14),('sun',21)]:
    b=desc[(desc.day_type==d)&(desc.hour==h)&(desc.variable=='gap_child15')].iloc[0]
    r=desc[(desc.day_type==d)&(desc.hour==h)&(desc.variable=='gap_rate')].iloc[0]
    drows.append((shortp(d,h),'8,562 / 0',f"{b['mean']:.2f} ± {b['sd']:.2f}",f"{b['median']:.1f} / {b['p95']:.1f}",f"{r['mean']*100:.1f}% / {r['p95']*100:.1f}%",f"{b['zero_pct']:.1f}%"))
table(doc,['시간단면','격자수 / 결측','공백부담 평균±SD','부담 중앙값 / P95','공백률 평균 / P95','공백 0 격자'],drows,[2.5,2.0,3.0,2.7,2.8,2.4],7.4)
para(doc,'해석: 부담 평균보다 표준편차가 크고 중앙값이 0인 단면이 많습니다. 따라서 정규분포를 전제로 한 단순 근사보다 순열 기반 Moran 검정을 적용한 설정을 명시하고, 지도와 평균·표준편차만으로 공간 패턴을 설명하지 않습니다.',8.5)

doc.add_heading('13.2 전역 Moran 검정과 다중검정',level=2)
grows=[]
for _,r in global_df.iterrows():
    for var,col,pcol,qcol in [('공백부담','global_moran_i_burden','p_burden','q_bh_all8_burden'),('공백률','global_moran_i_gap_rate','p_gap_rate','q_bh_all8_gap_rate')]:
        grows.append((shortp(r.day_type,r.hour),var,f"{r[col]:.3f}",f"{r.expected_i:.5f}",pshow(r[pcol]),f"{r[qcol]:.3f}"))
table(doc,['시간단면','지표','Moran I','기대값 E[I]','순열 p','BH q (8검정)'],grows,[2.3,2.0,2.0,2.3,1.8,2.3],7.3)
para(doc,'공백부담·공백률과 네 시간단면을 합친 8개 격자 수준 전역 검정에 BH 보정을 적용했습니다. 모두 q=.001로 유의했고, 999회 순열검정의 최소 해상도가 .001이므로 본문에서는 p≤.001로 표기합니다. 이는 공간적으로 유사한 값이 모이는 경향을 말하며 원인이나 정책 효과를 뜻하지 않습니다.',8.5)
para(doc,'LISA의 기본 표시는 시간단면별 8,562개 국지 검정에 각각 BH q<.05를 적용한 결과입니다. 즉 시간별 군집 지도를 각각 해석하는 기준입니다. 추가로 네 시간단면의 34,248개 검정을 한 가족으로 묶어 BH 보정한 민감도도 계산했습니다.',8.5)

doc.add_heading('13.3 LISA 다중검정 범위 민감도',level=2)
jrows=[]
for _,r in joint.iterrows():
    old=global_df[(global_df.day_type==r.day_type)&(global_df.hour==r.hour)].iloc[0]
    jrows.append((shortp(r.day_type,r.hour),f"{int(old.n_lisa_fdr05)}",f"{int(old.n_HH_fdr05)}/{int(old.n_LL_fdr05)}/{int(old.n_HL_fdr05)}/{int(old.n_LH_fdr05)}",f"{int(r.n_lisa_fdr05_all4)}",f"{int(r.n_HH_fdr05_all4)}/{int(r.n_LL_fdr05_all4)}/{int(r.n_HL_fdr05_all4)}/{int(r.n_LH_fdr05_all4)}",f"{int(r.n_lisa_fdr05_by_all4)}"))
table(doc,['단면','단면별 BH 유의 수','단면별 HH/LL/HL/LH','4단면 통합 BH 유의 수','통합 BH HH/LL/HL/LH','통합 BY 유의 수'],jrows,[1.7,1.7,2.5,2.0,2.8,1.7],7.0)
para(doc,'통합 BH에서는 일요일 14시도 58개가 유의한 것으로 나타났습니다(단면별 BH에서는 0개). 이 차이는 “단면별 발견”과 “네 시점 전체 발견”이라는 검정 가족의 정의가 달라서 생깁니다. 네 시점의 공간 패턴은 서로 의존하므로 통합 BH 결과는 보조 민감도 결과로 제시하고, 단면별 결과와 혼합하지 않습니다. 임의 의존까지 통제하는 BY 보정에서는 4단면 전체 유의 격자가 0개였으므로, 국지 군집은 공간가중치·검정 범위에 대한 민감성을 함께 밝혀야 합니다.',8.4)

doc.add_page_break()
doc.add_heading('13.4 공간가중치 민감도와 MAUP 검정표',level=2)
para(doc,'주 분석의 Queen 인접 가중치는 11개 고립 격자를 최근접 격자에 양방향으로 연결한 뒤 행 표준화했습니다. 보완 후에도 그래프는 11개 연결요소를 가집니다. 민감도 분석은 대칭 kNN-8(일방 kNN 이웃을 합집합 방식으로 대칭화, 1개 연결요소)을 사용했습니다.',8.8)
wrows=[]
for d,h in [('wd',21),('wd',23),('sun',14),('sun',21)]:
    z=weights[(weights.day_type==d)&(weights.hour==h)]
    def val(metric,weight):
        x=z[(z.variable==metric)&(z.weights==weight)].iloc[0]
        return f"{x.moran_i:.3f} ({pshow(x.permutation_p)})"
    wrows.append((shortp(d,h),val('gap_child15','queen_island_knn1'),val('gap_child15','symmetric_knn8'),val('gap_rate','queen_island_knn1'),val('gap_rate','symmetric_knn8')))
table(doc,['단면','부담 Queen (p)','부담 대칭 kNN-8 (p)','공백률 Queen (p)','공백률 대칭 kNN-8 (p)'],wrows,[2.0,3.1,3.2,3.1,3.2],7.2)
para(doc,'네 시간단면 모두 대칭 kNN-8에서도 두 지표의 Moran I는 양수이고 순열 p≤.001이었습니다. 수치 크기는 다소 낮아졌지만 공간적 군집 경향은 유지되어, 전역 결과가 Queen 가중치 하나에만 의존하지 않는다는 근거를 제공합니다. 단, LISA의 개별 격자 분류까지 두 가중치에서 동일하다는 뜻은 아닙니다.',8.5)

mrows=[]
order={'250m_grid':'250m 격자','administrative_dong':'행정동','gu':'자치구'}
for d,h in [('wd',21),('wd',23),('sun',14),('sun',21)]:
    for unit in ['250m_grid','administrative_dong','gu']:
        r=maup[(maup.day_type==d)&(maup.hour==h)&(maup.unit==unit)].iloc[0]
        mrows.append((shortp(d,h),order[unit],str(int(r.n_units)),f"{r.expected_i_burden:.5f}",f"{r.moran_burden:.3f}; {pshow(r.p_burden)}; {r.q_bh_all24_burden:.3f}",f"{r.moran_gap_rate:.3f}; {pshow(r.p_gap_rate)}; {r.q_bh_all24_gap_rate:.3f}"))
table(doc,['단면','공간단위','N','E[I]','공백부담 I; p; q','공백률 I; p; q'],mrows,[1.7,2.2,0.8,1.5,4.1,4.1],6.9)
para(doc,'MAUP 24개 검정(4단면×3단위×2지표)에 걸쳐 BH 보정했습니다. 격자와 행정동은 모두 q≤.002로 유의한 양의 공간자기상관을 보였습니다. 자치구는 모두 q>.05이며, 일요일 21시 공백률의 원 p=.040도 보정 후 q=.056으로 유의 기준에 미달합니다. 서로 다른 공간단위의 Moran I 차이는 각기 다른 이웃그래프와 단위 수를 사용한 비교이지, I값 간 차이를 직접 검정한 결과가 아닙니다.',8.5)

doc.add_heading('13.5 논문 결과 제시 체크',level=2)
para(doc,'본문에는 분석단위·CRS(EPSG:5179)·공백 지표 정의·가중치 행렬(Queen, 행 표준화, 11개 고립격자 양방향 최근접 연결)·순열 횟수·기대 Moran I·원 p와 보정 q·LISA 군집 유형과 FDR 범위를 명시하세요. MAUP 표에는 단위별 N과 Moran I, p, q를 함께 싣고, 지도에는 HH/LL/HL/LH 및 비유의 범례·보정 기준을 표시합니다.',8.8)
para(doc,'한계에는 Queen 그래프의 11개 연결요소, 행정동 이웃을 SGIS 경계 직접접촉이 아니라 격자 교차표에서 추정한 점, 자치구 25개라는 작은 단위 수, 높은 0 비율과 추정된 공백 지표를 적습니다. 여러 시점의 LISA를 비교할 때는 단면별 FDR과 통합 FDR 중 어떤 검정 가족을 주 분석으로 삼았는지 미리 설명합니다.',8.8)

doc.add_page_break()
doc.add_heading('13.6 보완 결과 파일과 재현 순서',level=2)
table(doc,['파일','내용'],[
('results/spatial/tables/spatial_descriptives_20261206_v2.csv','시간단면별 격자 공백부담·공백률의 n, 평균, 표준편차, 중앙값, P90/P95, 최대값, 0 비율'),
('results/spatial/tables/spatial_global_lisa_20261206_v2.csv','전역 Moran 결과, 기대값, 원 p와 8검정 BH q, 시간단면별 LISA 수'),
('results/spatial/tables/spatial_lisa_joint_fdr_20261206_v2.csv','네 시간단면 전체 국지 검정의 통합 BH 결과 건수'),
('results/spatial/tables/spatial_lisa_grid_20261206_v2.gpkg','주 분석 per-slice p_fdr_bh·cluster와 통합 FDR 민감도 필드'),
('results/spatial/tables/spatial_maup_20261206_v2.csv','공간단위별 Moran I·기대값 E[I]·원 p, 다중검정 보정'),
('results/spatial/tables/spatial_weights_sensitivity_20261206_v2.csv','Queen+대칭 섬 보완과 대칭 kNN-8의 Moran 비교'),
('src/spatial/run_spatial_analysis_v2.py','주 분석을 재실행해 LISA 지도·전역 요약·MAUP 표·메타데이터 작성'),
('src/spatial/add_paper_diagnostics.py','기술통계·다중검정·가중치 민감도·통합 LISA FDR 생성')],[7.5,6.8],7.4)
para(doc,'재현은 저장소 루트에서 `python src/spatial/run_spatial_analysis_v2.py` 실행 후 `python src/spatial/add_paper_diagnostics.py`를 실행합니다. 보고서는 `python src/spatial/build_spatial_report_v2.py`를 실행한 뒤 `python src/spatial/append_spatial_diagnostics.py`로 보완합니다.',8.5)
doc.save(DOC)
print(DOC.resolve())
