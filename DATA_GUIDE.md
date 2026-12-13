# 원자료 취득·배치와 재현 안내

이 문서는 GitHub에서 저장소만 내려받은 사용자를 위한 자료 준비 설명서입니다. 모든 경로는 저장소 루트(`8. Github 업로드`) 기준입니다. 원자료를 다른 프로젝트 폴더에서 자동으로 찾거나 복사하는 코드는 없습니다. 원본은 `data/raw/`에 두고, 중간·최종 자료는 저장소 코드가 `data/interim/`, `data/processed/`, `results/`에 만듭니다.

## 1. 준비할 자료와 저장 위치

| 원자료의 자료명 | 취득기관/검색어 및 방식 | 저장 경로 | 필수 사용 |
|---|---|---|---|
| 서울 생활인구(내국인, 250m 격자) 2026년 10월 일별 CSV 31개 | 서울 열린데이터광장 `data.seoul.go.kr`에서 자료명·기준월 검색, 10월 1–31일 원본 내려받기 | `data/raw/seoul_living_population/2026-10/` | B 수요 |
| 서울 생활인구 250m 격자정보(EPSG:5179) Shapefile | 같은 자료의 공간정보/격자 다운로드에서 250m EPSG:5179 SHP 압축파일 취득 | `data/raw/seoul_grid_250m/` | B 격자 geometry |
| 행정구역별 격자코드 및 SGIS 행정동·시군구 경계(2025년 2분기) | 국가데이터처 SGIS 자료제공에서 해당 자료명·분기 검색 후 서울시 포함 전국 또는 서울 파일 내려받기 | `data/raw/sgis/2025Q2/dong/`, `data/raw/sgis/2025Q2/sigungu/` | B 격자 연결, A 자치구 코드 |
| 주민등록 인구 연령별 현황 2026년 10월 | 행정안전부 주민등록 인구통계 `jumin.mois.go.kr`, 연령별 인구현황 월간 자료 다운로드 | `data/raw/resident_population/2026-10/` | B 연령별 수요 보정 |
| 전국 병·의원 및 약국 현황(2026년 9월), 의료기관별 상세정보서비스 01–10 중 03 진료과목정보 | HIRA 보건의료빅데이터개방시스템 `opendata.hira.or.kr`에서 자료명·기준월로 파일 다운로드 | `data/raw/hira_facilities/2026-09/` | A 병원·진료과·약국 속성 |
| 전국 병의원 찾기 서비스, 서울 지역 병·의원 전체 API 응답 | 공공데이터포털 `data.go.kr`에서 국립중앙의료원 병의원 찾기 서비스 활용신청 후 서울 전체 페이지 조회. 원 응답 CSV와 XML을 보존 | `data/raw/nmc_hospitals/2026-11-23/` | A 위치·운영시간·기관대상 목록 |
| 전국 약국 찾기 서비스, 서울 지역 전체 API 응답 | 공공데이터포털에서 국립중앙의료원 약국 찾기 서비스 활용신청 후 모든 페이지 조회, 원 XML 보존 | `data/raw/nmc_pharmacies/2026-11-26/` | A 약국 점·운영시간 |
| 의료기관별 전문과목별 전문의 수 API(공공데이터포털 서비스 15001699) 응답 | HIRA API 활용신청·승인 후 기관별 `ykiho`/요양기관기호 조회. CSV/XML 원 응답을 저장 | `data/raw/hira_api_spcsbjt/` | A 소아진료 core tier 검증 |
| 서울시 병의원 위치 정보(2026-11-08) JSON | 서울 열린데이터광장에서 정확한 자료명 검색·JSON 원본 다운로드 | `data/raw/seoul_policy/seoul_hospitals/` | A NMC 기관 대조 |
| 서울형 소아의료체계 구축 현황(2026-06-17) CSV, 서울시 야간·휴일 소아진료기관 현황(2026-10-08) PDF/HWP 및 야간휴일 진료가능 기관(2026-11-16) HWPX | 서울시 열린데이터광장 또는 서울시 원 게시물에서 자료명·기준일로 검색, 게시된 원문과 첨부자료를 모두 저장 | `data/raw/seoul_policy/pediatric_system_2026-06/`, `data/raw/seoul_policy/night_holiday/` | A 정책기관·운영시간 보완 |
| 서울 공공심야약국 지정현황(2026년 기준) | 서울 열린데이터광장 또는 공공데이터포털에서 자료명 검색, CSV 원문 취득 | `data/raw/seoul_policy/night_pharmacy/` | A 약국 보조 산출 |
| 도로명주소 전자지도 도로망(TL_SPRD_MANAGE 등 도로 구간 레이어) | 주소정보누리집 `juso.go.kr` 자료제공에서 서울시 도로명주소 전자지도 압축파일 다운로드 | `data/raw/roads_walk/address_network/` | C 보행망 |
| 대한민국 OSM 도로망 PBF | Geofabrik `download.geofabrik.de/asia/south-korea.html`에서 Korea `.osm.pbf` 다운로드. 파일명을 임의 변경하지 말고 manifest/노트에 실제 파일명 기재 | `data/raw/osm/2026-11-26/` | C 차량망 |
| TOPIS 도로유형 매핑 및 2026년 9·10월 시간대별 통행속도 | 서울 TOPIS/서울 열린데이터광장에서 도로유형별 평균속도·링크 매핑 자료 검색 및 내려받기 | `data/raw/topis/2026-09_10/` | C 차량 통행시간 |
| 지하철 역사마스터·소상공인 상가정보 | 공공데이터포털 또는 서울 열린데이터광장에서 각각 자료명 검색 및 전국/서울 자료 취득 | `data/raw/subway/`, `data/raw/commercial/` | 기관 특성 보조변수 및 머신러닝 |

원본 파일명은 제공기관 파일명을 유지합니다. ZIP은 압축 해제 후 내부 파일을 해당 위치에 둡니다. Shapefile은 `.shp`뿐 아니라 같은 basename의 `.shx`, `.dbf`, `.prj`, `.cpg`를 함께 보관합니다. CP949 원문은 원 인코딩을 보존합니다. `data/raw/`에는 가공본이나 타 프로젝트의 중간·최종 산출물을 넣지 않습니다.

### 자료 취득 시 주의할 점

1. 서비스 API는 계정 활용신청, 승인, 트래픽 제한이 있을 수 있습니다. 공개 저장소에 API 키나 인증정보를 올리지 않습니다.
2. HIRA 전문의 수 API와 NMC API는 기준일 응답을 보관해야 같은 시점의 tier·운영표를 복원할 수 있습니다. 과거 응답이 제공되지 않는 경우 API에서 현재 응답을 다시 취득하고 기준일을 새로 표시해야 합니다.
3. HIRA `의료기관별상세정보서비스_03_진료과목정보`는 진료과 존재/속성을 확인하는 자료입니다. `dgsbjtCd=11` 전문의 수 검증 API와 의미가 같지 않으므로 원 tier를 대신하지 않습니다.
4. 서울시 정책 PDF는 공급 파서의 기준 입력입니다. HWP만 내려받을 수 있으면 PDF를 같은 게시물에서 별도로 취득하거나 공식 PDF 변환본을 함께 보관합니다. 변환 시 문서의 표 내용이 바뀌지 않았는지 확인합니다.
5. 서울 생활인구 파일은 월별 일자 31개가 모두 필요합니다. 누락 날짜가 있으면 B 출력에 날짜 구성 차이가 생기므로 먼저 보완합니다.
6. 현재 처리 기준일의 기록과 API 응답 원문은 함께 보존합니다. 다운로드 날짜와 파일명을 `data/raw/README.md` 또는 별도 수집 로그에 적습니다.

## 2. 인증정보 설정

```powershell
Copy-Item .env.example .env
```

`.env`의 `DATA_GO_KR_MOLIT_APT_RENT_KEY` 값에 공공데이터포털에서 발급받은 일반(Decoding) 인증키를 넣습니다. 이 변수명은 기존 소스 코드와의 호환을 위해 유지합니다. `.env`는 `.gitignore`에 포함되어 있습니다. HIRA 전문의 API 또는 NMC 서비스별 승인이 별도로 필요하면 각 API 신청 후 해당 키로 조회하고, 원 응답을 위 폴더에 저장합니다.

## 3. 생성 단계와 산출물

### A. 소아진료기관 공급 및 운영시간

순서:

```powershell
python src/supply/nmc_check.py fetch
python src/supply/nmc_check.py compare
python src/supply/run_supply.py --until 4
python src/supply/verify_spcsbjt.py
python src/supply/run_supply.py
python src/supply/run_pharmacy.py
```

NMC API 응답을 조회·캐시하고, 서울시 병의원 위치 정보 및 HIRA 2026년 9월 기본·상세자료와 기관 식별자를 결합합니다. 정책기관 목록 및 정책 운영시간을 주소/기관명으로 대조하고, HIRA 전문의 API 응답으로 소아과(`dgsbjtCd=11`) 전문의 근거를 확인합니다. `config.yaml`의 `supply.ref_date`, 파일명, 정책 기준일은 사용하는 원문에 맞춰 함께 갱신합니다. `run_supply.py`는 중간 테이블을 만든 뒤 기관 point 및 시간별 운영 parquet을 작성합니다. 약국은 HIRA 약국·NMC 약국·공공심야약국 목록을 결합합니다.

주요 출력: `data/processed/supply/supply_facilities_point_*.gpkg`, `supply_hours_long_*.parquet`, `pharmacy_point_*.gpkg`, `pharmacy_hours_long_*.parquet`. 기준 tier 목록·원 API XML·정책 PDF가 빠져 있으면 A 단계는 해당 파일/API를 요구하며 임의로 과거 산출물을 대신 읽지 않습니다.

### B. 시간별 아동 수요 및 행정구역 연결

```powershell
python src/demand/build_demand.py
python src/demand/gapfill_demand.py
```

공식 EPSG:5179 250m 격자와 31개 생활인구 일별 파일을 `CELL_ID`/격자 ID로 결합합니다. SGIS 행정동·시군구 경계를 사용해 격자-행정구역 교차·면적비중을 작성합니다. 주민등록 연령별 인구를 이용해 아동 수요를 보정·검증하고 생활인구 결측 및 억제값을 표시합니다. 같은 날짜·격자 인접시간 보간 및 같은 행정동·요일·시간 격자의 거리 역가중치 보정은 `gapfill_demand.py`가 수행합니다. 처리 전후 결측·제외 현황은 감사표에 남습니다.

주요 출력은 `data/processed/demand/`의 250m 격자 GeoPackage, 격자-행정동 교차 CSV, `demand_grid_*.parquet`, all-age 민감도 parquet, unmatched ID 및 결측 보정 감사 CSV입니다. 공식 격자 Shapefile이 geometry 원천이며 다른 결과에서 geometry를 복사하지 않습니다.

### C. 보행·차량 연결

```powershell
python src/network/build_hourly_speed_profile.py
python src/network/build_link_outputs.py
python src/network/rebuild_drive_connected_scc_20261204.py
python src/network/audit_drive_connected_scc_20261204.py
```

TOPIS 9·10월 자료를 도로 유형·시간대별 차량 속도 프로파일로 변환합니다. 공식 도로명주소 도보망에서 격자·기관·약국 접근점을 연결하고 도보 최단시간 OD를 만듭니다. OSM PBF는 GDAL/OGR 도구로 서울·인접권 도로를 추출해 방향·통행제한 속성 및 TOPIS 속도를 반영한 차량 그래프로 변환합니다. 24시간별 격자→기관 차량 최단시간 OD, 연결성 요약 및 snap/누락 감사를 출력합니다.

주요 결과는 `data/interim/network/`, `data/processed/network/`입니다. OSM 변환과 24시간 OD는 큰 RAM·디스크와 장시간 계산이 필요합니다. 차량 입력 OD는 시간별 파일명 패턴과 `grid_id`, `hpid`, `time_min` 열을 유지해야 하며, 검증 코드는 `src/analysis/full_v1_2/check_inputs_v1_2.py`와 `check_bc_v2.py`에 있습니다.

### 접근성 및 공백 지표·민감도·기관 운영 시나리오

```powershell
python src/analysis/full_v1_2/run_all.py --demand-mode hourly
python src/analysis/full_v1_2/run_scenario.py --demand-mode hourly
```

통합 분석은 B 격자·시간별 수요, A 기관·운영표, C 차량·보행 OD를 읽습니다. `check`에서 입력과 연결성을 확인하고, 시간별 E2SFCA, 공백 임계값 비교, 진료→조제 연계, 운영시간·β·τ·이동수단 민감도, 지도·요약 보고서 및 서비스용 데이터 포맷을 생성합니다. `run_scenario.py`는 운영 연장·기관 지정·greedy 조합 시나리오를 계산합니다. 산출물은 `data/processed/analysis/v1.2_hourly/`와 하위 `scenario/`에 저장됩니다.

이전 버전과의 비교·원인 분해는 과거 버전의 입력 스냅샷 없이는 재현 불가능하므로 기본 실행에서 제외했습니다. 당해 기준 자료만으로 계산되는 본 지표·민감도·시나리오 산출에는 과거 처리결과가 필요하지 않습니다.

### 머신러닝과 공간 자기 상관 분석

```powershell
python src/ml/run_ml_night_v3.py
python src/ml/export_weekday_maps_and_gifs.py
python src/spatial/run_spatial_analysis_v2.py
python src/spatial/add_paper_diagnostics.py
python src/spatial/build_spatial_report_v2.py
python src/spatial/append_spatial_diagnostics.py
```

머신러닝은 A의 core 기관·운영표, B 수요 및 C 기관 특성으로 운영시간표상 저녁 운영 프로필을 분류합니다. 자치구 그룹 5-fold 외부 OOF 검증, fold 내부 튜닝, 로지스틱/Random Forest, permutation importance 및 후보 5곳 비교를 생성합니다. 시나리오 요약 입력은 접근성 및 공백 분석에서 생성한 `data/processed/analysis/v1.2_hourly/scenario/scenario_summary_20261204_v1.2_hourly.csv`입니다. CSV 표·OOF parquet·보고서·그림은 `results/ml/tables/`, `results/ml/figures/`, `results/ml/`에 씁니다.

공간 자기상관 분석은 접근성 및 공백 분석에서 생성한 결과 중 평일 21·23시와 일요일 14·21시의 15분 공백부담·공백률을 사용합니다. Queen 행렬 및 섬 최근접 보완으로 global Moran’s I, 999회 순열검정, local Moran/LISA 4,999회, BH 다중검정, 행정동·구 집계단위(MAUP), 가중치 민감도와 기술통계 표를 생성합니다. `results/spatial/tables/`, `figures/`, 보고서에 기록합니다.

## 4. 핵심 지표·검증

| 지표 | 산출 정의 | 해석 제한 |
|---|---|---|
| E2SFCA | 기관별 `S_j / Σ_i(D_i × exp(-βt_ij))`, 격자별 기관 기여량 합산; `β=ln(2)/10`, `t≤30분` | 실제 대기·진료확률 아님 |
| 공백 인구 | 선택 시간·이동수단·임계값 안에 운영 core 외래가 없는 격자의 추정 아동 수요 합 | 고유 미진료 아동 수 아님; 시간대별 합산 금지 |
| 진료→조제 연결 | 운영 중 core 외래 중 동일 시간에 문 연 약국이 도보 10/20/30분 안에 있는 기관 비율 | 처방·조제 이용 실적이 아님 |
| ML ROC-AUC / PR-AUC | OOF 분류 점수의 순위 성능; PR-AUC는 양성률 기준선과 함께 비교 | 클래스 불균형과 작은 양성 수에 민감 |
| LISA | 국지 Moran 통계와 순열 p값, BH 보정 q<0.05 군집 분류 | 탐색적 공간 군집, 인과·정책효과 아님 |

기존 ML v3 성능 및 모델 한계는 README의 「모델 성능 및 해석」 표를 기준으로 보고합니다. 실행 후 새 결과는 `results/ml/tables/ml_night_metrics_*.csv`에서 확인하세요.

## 5. 빠른 입력 확인

실행 전 아래 파일·폴더가 있는지 확인합니다. 실제 파일명은 원문 다운로드 파일명에 맞춰 `config.yaml`에서 일관되게 바꿉니다.

```text
data/raw/seoul_living_population/2026-10/        # 31 daily CSV
data/raw/seoul_grid_250m/                        # official EPSG:5179 SHP set
data/raw/sgis/2025Q2/{dong,sigungu}/             # SGIS boundaries + sidecars
data/raw/resident_population/2026-10/            # MOIS age population
data/raw/hira_facilities/2026-09/                # HIRA CSV set
data/raw/nmc_hospitals/2026-11-23/               # NMC API responses
data/raw/hira_api_spcsbjt/                       # specialist API responses
data/raw/seoul_policy/                           # policy source files
data/raw/roads_walk/address_network/             # road address walk network
data/raw/osm/2026-11-26/                         # Korea OSM PBF
data/raw/topis/2026-09_10/                       # TOPIS speed and link tables
```

파일 미발견 오류가 나면 출력된 `config.yaml` 상대 경로와 실제 원문 경로를 맞춥니다. API의 최신 응답을 쓰면 결과 기준일과 README의 실행 기록도 최신 날짜로 갱신합니다. 내려받은 원자료·실행 결과를 GitHub에 커밋하지 않습니다.
