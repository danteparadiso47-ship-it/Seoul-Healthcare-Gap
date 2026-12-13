from pathlib import Path
from docx import Document
from docx.shared import Inches, Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import pandas as pd

ROOT=Path(__file__).resolve().parents[2]
SP=ROOT/'results'/'spatial'/'tables'; SPFIG=ROOT/'results'/'spatial'/'figures'
GLOBAL=pd.read_csv(SP/'spatial_global_lisa_20261206_v2.csv')
MAUP=pd.read_csv(SP/'spatial_maup_20261206_v2.csv')

def set_font(run, size=10, bold=None, color=None, name='Malgun Gothic'):
    run.font.name=name; run._element.rPr.rFonts.set(qn('w:eastAsia'),name); run.font.size=Pt(size)
    if bold is not None: run.bold=bold
    if color: run.font.color.rgb=RGBColor(*color)

def setup(doc):
    sec=doc.sections[0]; sec.page_width=Cm(21); sec.page_height=Cm(29.7)
    sec.top_margin=Cm(1.8); sec.bottom_margin=Cm(1.7); sec.left_margin=Cm(1.9); sec.right_margin=Cm(1.9)
    styles=doc.styles
    for sn,sz,col in [('Normal',10,(45,55,65)),('Title',24,(31,78,121)),('Heading 1',16,(31,78,121)),('Heading 2',12,(42,95,140)),('Heading 3',10,(60,75,90))]:
        st=styles[sn]; st.font.name='Malgun Gothic'; st._element.rPr.rFonts.set(qn('w:eastAsia'),'Malgun Gothic'); st.font.size=Pt(sz); st.font.color.rgb=RGBColor(*col)
        if sn!='Normal': st.font.bold=True
    styles['Normal'].paragraph_format.space_after=Pt(5)
    # Footer page number
    p=sec.footer.paragraphs[0]; p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run('서울 소아진료 접근성 추가 분석  |  '); set_font(r,8,color=(110,120,130))
    fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); p._p.append(fld)

def shade(cell, fill='D9EAF7'):
    tcPr=cell._tc.get_or_add_tcPr(); shd=OxmlElement('w:shd'); shd.set(qn('w:fill'),fill); tcPr.append(shd)

def add_table(doc, headers, rows, widths=None, font_size=8.5):
    t=doc.add_table(rows=1, cols=len(headers)); t.style='Table Grid'; t.alignment=WD_TABLE_ALIGNMENT.CENTER
    for j,h in enumerate(headers):
        c=t.rows[0].cells[j]; c.text=''; shade(c,'D9EAF7'); c.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
        r=c.paragraphs[0].add_run(str(h)); set_font(r,font_size,bold=True,color=(31,78,121))
    for row in rows:
        cells=t.add_row().cells
        for j,val in enumerate(row):
            cells[j].text=''; cells[j].vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
            r=cells[j].paragraphs[0].add_run(str(val)); set_font(r,font_size)
    if widths:
        for row in t.rows:
            for j,w in enumerate(widths): row.cells[j].width=Cm(w)
    doc.add_paragraph()
    return t

def para(doc, text='', boldlead=None):
    p=doc.add_paragraph()
    if boldlead and text.startswith(boldlead):
        r=p.add_run(boldlead); set_font(r,bold=True)
        r=p.add_run(text[len(boldlead):]); set_font(r)
    else:
        r=p.add_run(text); set_font(r)
    return p

def bullets(doc, items):
    for text in items:
        p=doc.add_paragraph(style='List Bullet'); r=p.add_run(text); set_font(r)

def codeblock(doc, code):
    for line in code.strip('\n').splitlines():
        p=doc.add_paragraph(); p.paragraph_format.left_indent=Cm(.35); p.paragraph_format.space_after=Pt(0)
        pPr=p._p.get_or_add_pPr(); shd=OxmlElement('w:shd'); shd.set(qn('w:fill'),'F2F4F7'); pPr.append(shd)
        r=p.add_run(line if line else ' '); set_font(r,8,name='Consolas',color=(40,45,50))

def image(doc, path, caption, width=5.8):
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    p.add_run().add_picture(str(path),width=Inches(width))
    cp=doc.add_paragraph(); cp.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=cp.add_run(caption); set_font(r,8.5,color=(75,85,95))

def image_pair(doc, pairs, width=3.05):
    t=doc.add_table(rows=1,cols=2); t.alignment=WD_TABLE_ALIGNMENT.CENTER
    for i,(path,caption) in enumerate(pairs):
        cell=t.rows[0].cells[i]; p=cell.paragraphs[0]; p.alignment=WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(str(path),width=Inches(width))
        q=cell.add_paragraph(); q.alignment=WD_ALIGN_PARAGRAPH.CENTER; r=q.add_run(caption); set_font(r,8)

def title(doc, main, sub):
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run(main); set_font(r,23,bold=True,color=(31,78,121))
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run(sub); set_font(r,10,color=(100,110,120))
    doc.add_paragraph()

def section(doc, name, level=1): doc.add_heading(name,level=level)

# ---------------- Machine learning report ----------------

# Spatial analysis report builder (spatial outputs only).

doc=Document(); setup(doc)
title(doc,'공간 자기상관·MAUP 분석 보고서','서울 소아진료 접근성 연구 | 2026-12-06 기준 | v2')
section(doc,'1. 분석 개요')
para(doc,'250m 격자별 소아진료 접근 공백을 아동 부담과 공백률 두 관점에서 측정하고 Moran’s I와 LISA로 공간 군집을 확인했다. 같은 수요·공백 총량을 격자, SGIS 행정동, 자치구 단위로 집계해 MAUP(공간 단위 선택에 따른 결과 변화)를 비교했다. EPSG:5179에서 거리·공간관계를 계산했다.')
section(doc,'2. 분석 목적')
para(doc,'야간·휴일 접근 공백이 서울 전역에 고르게 분포하는지, 인접 격자에 높은 공백부담이 모이는지를 확인한다. 또한 정책 진단을 격자·동·구 중 어느 단위로 제시하느냐에 따라 군집 강도와 유의성이 달라지는지를 살펴, 적절한 분석·보고 단위를 제안한다.')
section(doc,'3. 분석 자료')
add_table(doc,['자료','버전·기준','사용 정보'],[
('접근성 산출','접근성 및 공백 분석 v1.2 hourly, 2026-12-04','grid_id×요일유형×요일×시간의 child_u18, covered_15'),
('격자 기하','파트B grid_250m_20261204_v1.gpkg','8,562개 250m 격자, EPSG:5179'),
('행정동 교차표','파트B grid_adm_xwalk_20261204_v1.csv','grid_id, adm_cd, adm_nm, area_share'),
('시간단면','평일 21시·23시, 일요일 14시·21시','기존 접근성 결과의 대표 공백 시간')],[3.5,5.0,8.0])
para(doc,'공백부담은 gap_child15 = child_u18 × (1-covered_15)로 계산했다. covered_15가 0~1인 격자는 부분 접근을 비례 반영한다. 값은 시간단면별 추정 공백 아동 상당량이며, 고유 아동 수나 실제 미진료 건수는 아니다.')
section(doc,'4. 분석 방법')
bullets(doc,[
 'CRS EPSG:5179에서 격자 Queen contiguity를 구축하고 행 표준화했다. Queen 이웃이 없는 11개 격자는 최근접 격자에 양방향으로 연결해 비대칭 연결을 방지했다. 보완 후 그래프는 11개 연결요소를 가진다.',
 '전역 Moran’s I는 공백부담과 공백률(공백부담/child_u18)에 대해 양측 999회 순열검정했다. 표에 표시된 p=0.001은 가능한 최소값으로, 정확히 0.001이라는 뜻이 아니라 p≤0.001이다.',
 'LISA(Local Moran’s I)는 공백부담을 대상으로 4,999회 조건부 순열 p_sim(단측)을 산출하고, 시간단면별 8,562개 격자 검정에 Benjamini–Hochberg FDR q<0.05를 적용했다. 고-고(HH), 저-저(LL), 고-저(HL), 저-고(LH)와 비유의 격자를 구분했다.',
'MAUP 비교는 격자 8,562개, 행정동 426개, 자치구 25개에서 동일한 부담·공백률을 집계하고 단위별 이웃그래프를 사용했다. 행정동 값은 area_share를 격자별로 합 1이 되게 정규화해 총량을 보존했다.',
'행정동 이웃은 Queen 인접 격자와 SGIS xwalk에서 각 격자에 연결된 행정동 코드를 조합해 추정했다. 자치구 이웃은 grid의 gu_cd별 dissolve 후 Queen 기준으로 만들었다.'
])
section(doc,'5. 분석 결과')
fmtp=lambda p: 'p≤.001' if p<=.001 else f'p={p:.3f}'
grows=[]
for _,r in GLOBAL.iterrows():
    label=('평일' if r.day_type=='wd' else '일요일')+f" {int(r.hour)}시"
    grows.append((label,f"{r.gap_children_total:,.0f}",f"{r.global_moran_i_burden:.3f} ({fmtp(r.p_burden)})",f"{r.global_moran_i_gap_rate:.3f} ({fmtp(r.p_gap_rate)})",f"{int(r.n_lisa_fdr05)} ({int(r.n_HH_fdr05)}/{int(r.n_LL_fdr05)}/{int(r.n_HL_fdr05)}/{int(r.n_LH_fdr05)})"))
add_table(doc,['단면','공백부담','격자 Moran I 부담','격자 Moran I 공백률','LISA 유의 격자(HH/LL/HL/LH)'],grows,[2.3,2.4,3.4,3.6,4.9])
para(doc,'격자와 행정동에서는 네 시간단면 모두 공백부담·공백률 Moran’s I가 양(+)이고 순열 p≤0.001이었다. 다만 LISA FDR 결과는 모든 단면에 동일하게 나타나지 않았다. 일요일 14시는 전역 군집성은 유의하지만 보정 후 유의한 국지 격자가 없었다. 일요일 21시는 HH 29곳과 국지 이상값 15곳이 남았다.')
add_table(doc,['단면','격자 I 부담','동 I 부담','구 I 부담','격자 I 공백률','동 I 공백률','구 I 공백률'],[
tuple([('평일' if d=='wd' else '일요일')+f' {h}시']+
      [f"{MAUP[(MAUP.day_type==d)&(MAUP.hour==h)&(MAUP.unit==u)].iloc[0].moran_burden:.3f}" + (f" ({fmtp(MAUP[(MAUP.day_type==d)&(MAUP.hour==h)&(MAUP.unit==u)].iloc[0].p_burden)})" if u=='gu' else '') for u in ['250m_grid','administrative_dong','gu']]+ 
      [f"{MAUP[(MAUP.day_type==d)&(MAUP.hour==h)&(MAUP.unit==u)].iloc[0].moran_gap_rate:.3f}" + (f" ({fmtp(MAUP[(MAUP.day_type==d)&(MAUP.hour==h)&(MAUP.unit==u)].iloc[0].p_gap_rate)})" if u=='gu' else '') for u in ['250m_grid','administrative_dong','gu']])
 for d,h in zip(GLOBAL.day_type,GLOBAL.hour)],[2.4,2.4,2.2,2.4,2.4,2.2,2.4])
para(doc,'격자·동에서는 공간 자기상관이 강한 반면 자치구에서는 다중검정 보정 후 유의한 결과가 확인되지 않았다. 자치구 공백률은 일요일 21시에 원 p=.040이지만 전체 MAUP 24검정 BH 보정 후 q=.056으로 유의 기준을 넘지 못했다.')
section(doc,'접근성 및 공백 분석 결과 해석 및 함의')
para(doc,'평일 21·23시, 일요일 21시는 공백부담이 높은 이웃 격자들이 함께 나타났다. 정책적으로는 서울 평균이나 자치구 총량만으로 우선순위를 정하면 세부 공백지역을 놓칠 수 있다. 격자 지도는 정밀한 위치 파악, 동 단위는 행정 집행·보고, 자치구는 광역 요약에 적합하며 서로 대체 가능한 단위가 아니다.')
para(doc,'격자 Moran’s I 공백률이 부담보다 높은 것은 공백이 큰 아동수요 격자만 연결되는 것이 아니라, 격자별 미도달 비율도 주변과 유사하게 분포하기 때문이다. 단, 그 비율은 실제 진료 이용률이 아니라 모형의 15분 접근 지표로부터 계산한 공간 접근성 지표다.')
para(doc,'일요일 14시는 전역 Moran이 양수이지만 FDR 후 국지 군집을 확인하지 못했다. 따라서 특정 동·격자를 유의 군집으로 지정하기보다 전체적으로 약한 공간 자기상관이 나타난다는 수준에서 해석한다.')
section(doc,'7. 그림별 의미')
image_pair(doc,[(SPFIG/'lisa_wd21_20261206_v2.png','그림 1. 평일 21시 격자 LISA'),(SPFIG/'lisa_wd23_20261206_v2.png','그림 2. 평일 23시 격자 LISA')])
image_pair(doc,[(SPFIG/'lisa_sun14_20261206_v2.png','그림 3. 일요일 14시 격자 LISA'),(SPFIG/'lisa_sun21_20261206_v2.png','그림 4. 일요일 21시 격자 LISA')])
para(doc,'각 그림은 격자별 공백부담의 국지 군집분류다. HH는 높은 공백부담 격자 주변에 높은 부담이 함께 나타나는 공백 핫스팟 후보, LL은 낮은 부담의 군집, HL/LH는 주변과 다른 공간 이상값이다. 주황색 Not significant는 BH 보정 후 유의하지 않은 격자다. 색은 인구 수 자체의 크기나 행정구 경계를 나타내지 않는다.')
section(doc,'8. R4 기준 충족 여부')
add_table(doc,['R4 기준','판정','근거·범위'],[
('좌표계·거리 계산','충족','격자 공간관계와 거리 기반 계산은 투영좌표계 EPSG:5179에서 수행했다.'),
('최소: 2가지 이상 공간기법','충족 (전체 추가분석 기준)','공간분석에서 250m 격자·행정동·자치구 집계와 단위 비교를 수행했다. 연계 ML 분석에서는 시설 반경 1km 안 격자중심 아동수요 변수를 생성했다.'),
('우수: Moran’s I/LISA','충족','공백부담의 전역 Moran과 다중검정 보정 LISA로 군집·이상지역을 확인했다.'),
('우수: 예측 오차의 공간분포','충족 (ML 결과 연계)','홀드아웃 시설 잔차 지도와 잔차 Moran 검정을 기관 운영시간 분류 보고서에서 제공한다.'),
('우수: MAUP','충족','250m 격자, 426개 행정동, 25개 자치구에서 공백부담과 공백률 결과를 비교했다.')],[4.2,3.2,9.0])
section(doc,'9. 분석의 한계')
bullets(doc,[
'수요는 생활인구·주민등록 비율 기반 추정치이며, 1.5명 대체·관측 누락·공개 비식별 등에 따른 추정오차가 있다. Moran/LISA의 통계적 유의성은 이 측정오차를 제거하지 않는다.',
'15분 도달은 차량 OD 기반 접근성 산출물의 covered_15 지표를 이어받는다. 실제 이동·교통상황·환자 선택·진료 수용능력은 반영하지 않는다.',
'전역 Moran 순열은 999회라 p 최소 해상도가 0.001이다. LISA는 4,999회 순열과 BH 보정을 했지만, 개별 군집은 공간가중치와 경계·수요 추정에 민감할 수 있다.',
 '격자 Queen 관계의 11개 고립격자는 최근접 격자에 양방향으로 연결했다. 보완 후에도 Queen 가중치 그래프는 11개 연결요소로 나뉘므로 완전히 하나로 연결된 네트워크는 아니다. 대칭 kNN 민감도 결과와 함께 해석한다.',
'행정동 인접 그래프는 실제 SGIS 경계 폴리곤의 직접 접촉이 아니라 격자-동 xwalk에서 유도했다. 동별 해석·지도 제출 전에 SGIS 2025 2Q 행정동 경계로 재검증한다.',
 '자치구는 25개뿐이어서 Moran 검정력이 낮다. p>.05인 결과는 군집이 없다는 증거로 볼 수 없다. 일요일 21시 자치구 공백률은 원 p=.040이나 MAUP 24검정 보정 후 q=.056이다.',
'MAUP 비교는 집계단위 변경 효과를 보여주지만 격자·동·구의 면적·이웃 수·가중치 그래프가 달라 I값을 동일한 크기의 효과처럼 단순 비교할 수 없다.',
'공백부담은 고유 아동 수, 실제 피해 아동 수, 미진료 건수가 아니다. 시간단면 간 합산하면 같은 아동이 반복 포함될 수 있다.'
])
doc.add_page_break()
section(doc,'10. 다음 페이지: 결과 파일 읽기와 그림 재생성')
para(doc,'공간분석 결과는 results/spatial/tables/에 있다. GeoPackage는 격자별 LISA를 공간정보시스템에서 열 수 있고, CSV는 Moran·MAUP 통계 요약이다.')
add_table(doc,['결과 파일','담긴 정보','보는 법'],[
('spatial_global_lisa_20261206_v2.csv','대표 4단면의 n_grids, 공백부담·공백률 Moran I와 순열 p, HH/LL/HL/LH 개수, LISA 유의 셀 수','global_moran_i가 양수이고 p가 작으면 비슷한 값끼리 공간적으로 모이는 경향. p_burden과 p_gap_rate는 서로 다른 지표 검정.'),
('spatial_lisa_grid_20261206_v2.gpkg','grid_id별 4단면 geometry, gap_child15, local_i, p_sim, p_fdr_bh, cluster','day_type/hour로 단면을 고르고 cluster를 범주색으로 지도화한다. 국지 유의 여부는 BH 보정값 p_fdr_bh<.05 기준.'),
('spatial_maup_20261206_v2.csv','250m_grid·administrative_dong·gu 단위별 Moran I, p, 단위 수, 총 공백부담','unit별 I와 유의성을 비교한다. 관측단위 수와 인접그래프가 다르므로 I 차이를 집계단위 민감도 결과로 해석한다.'),
('analysis_metadata_20261206_v2.json','공통 CRS, 시간단면, Queen/KNN island 보정, LISA FDR 및 행정동 연결 설명','결과를 다시 만들거나 해석할 때 분석설정 기준으로 사용한다.')],[5.2,6.2,5.0],font_size=8)
section(doc,'11. 공간 그림 다시 그리기',2)
codeblock(doc,"""import geopandas as gpd, matplotlib.pyplot as plt
p=str(ROOT/'results'/'spatial'/'tables'/'spatial_lisa_grid_20261206_v2.gpkg')
g=gpd.read_file(p)
s=g[(g.day_type=='wd') & (g.hour==23)]
s.plot(column='cluster',categorical=True,legend=True,linewidth=0)
plt.title('weekday 23:00, LISA of uncovered-child burden'); plt.axis('off'); plt.show()

# MAUP 비교 그림: 같은 지표를 공간단위별로 그리기
import pandas as pd
m=pd.read_csv(ROOT/'results'/'spatial'/'tables'/'spatial_maup_20261206_v2.csv')
s=m[(m.day_type=='wd') & (m.hour==23)]
s.plot(x='unit',y='moran_burden',kind='bar',legend=False)
plt.ylabel("Moran's I (burden)"); plt.show()""")
para(doc,"LISA PNG는 위 코드처럼 GeoPackage를 시간단면별로 필터하고 cluster를 범주형으로 그린 것이다. 분석에서 적용한 동일한 결과는 저장소 루트에서 `python src/spatial/run_spatial_analysis_v2.py`를 실행해 재생성한다. 보완 기술통계와 민감도 파일은 `python src/spatial/add_paper_diagnostics.py`를 이어서 실행해 만든다. MAUP CSV는 burden뿐 아니라 gap_rate 값도 있으므로 지표 열을 바꾸어 비교할 수.")
section(doc,'12. 결과 사용 시 점검 순서',2)
bullets(doc,['먼저 global 표에서 전역 군집 유무를 확인한 뒤, 국지 위치는 LISA의 p_fdr_bh 및 cluster를 함께 본다.','격자 지도에서 HH 후보를 발견해도 경계지역 기관 범위, 격자 접속·수요 보정, 행정 경계를 확인한 뒤 정책 우선지역으로 해석한다.','동·구 결과는 단위 수와 인접그래프가 다르다. 비유의 자치구 결과로 격자 공백군집을 부정하지 않는다.','시나리오 효과나 실제 이용자 수로 바로 환산하지 않는다. 이 결과는 접근성 지표의 공간 분포 분석이다.'])
doc.save(ROOT/'results'/'spatial'/'report_spatial_analysis_20261206_v2.docx')
