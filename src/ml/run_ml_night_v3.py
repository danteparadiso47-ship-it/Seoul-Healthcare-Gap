from pathlib import Path
import json, warnings
import numpy as np
import pandas as pd
import geopandas as gpd
import matplotlib.pyplot as plt
from scipy.spatial import cKDTree
from sklearn.compose import ColumnTransformer
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import StratifiedGroupKFold, ParameterGrid
from sklearn.metrics import (roc_auc_score, average_precision_score, f1_score,
    precision_score, recall_score, brier_score_loss, log_loss, confusion_matrix)
from sklearn.inspection import permutation_importance
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT

warnings.filterwarnings('ignore')
ROOT=Path(__file__).resolve().parents[2]
DATA=ROOT/'data'/'processed'
A=DATA/'supply'; B=DATA/'demand'; C=DATA/'network'; AN=DATA/'analysis'
MD=ROOT/'results'/'ml'; RES=MD/'tables'; FIG=MD/'figures'
RES.mkdir(parents=True,exist_ok=True); FIG.mkdir(parents=True,exist_ok=True)
TAG='20261210_v3'

fac=gpd.read_file(A/'supply_facilities_point_20261203_v5.gpkg').to_crs(5179)
ops=pd.read_parquet(A/'supply_hours_long_20261203_v3.parquet')
feat=pd.read_parquet(C/'ml_features_facility_20261128_v1.parquet')
demand=pd.read_parquet(B/'demand_grid_20261204_v2.parquet')
grid=gpd.read_file(B/'grid_250m_20261204_v1.gpkg').to_crs(5179)
fac=fac[(fac.peds_tier=='core')&fac.hpid.notna()].copy()
fac['open_year']=pd.to_datetime(fac.open_date,errors='coerce').dt.year
fac['log_dr']=np.log1p(pd.to_numeric(fac.dr_tot_cnt,errors='coerce'))
fac['log_peds_sdr']=np.log1p(pd.to_numeric(fac.peds_sdr_cnt,errors='coerce'))
fac['x']=fac.geometry.x; fac['ycoord']=fac.geometry.y
base=fac[['hpid','name','fac_type','gu_cd','gu_nm','open_year','log_dr','log_peds_sdr','x','ycoord','geometry']].merge(
    feat.drop(columns=['nearest_night_facility_m','child_u18_1km_cnt'],errors='ignore'),on='hpid',how='left',validate='one_to_one')

# Build neighborhood demand summaries using the same 1 km circular catchment as v2.
grid['grid_id']=grid.grid_id.astype(str); demand['grid_id']=demand.grid_id.astype(str)
tree=cKDTree(np.c_[grid.geometry.centroid.x.to_numpy(),grid.geometry.centroid.y.to_numpy()])
links=[]
for r in base[['hpid','x','ycoord']].itertuples(index=False):
    for i in tree.query_ball_point([r.x,r.ycoord],1000): links.append((r.hpid,grid.grid_id.iloc[i]))
near=pd.DataFrame(links,columns=['hpid','grid_id'])
dloc=demand[['grid_id','day_type','weekday','hour','child_u18']].merge(near,on='grid_id',how='inner')

# Primary nighttime windows. Full Moonlight reference hours are a sensitivity definition.
primary={'wd':list(range(18,24)),'sat':list(range(18,22)),'sun':list(range(18,22)),'hol':list(range(18,22))}
policy={'wd':list(range(18,24)),'sat':list(range(9,22)),'sun':list(range(9,22)),'hol':list(range(9,22))}
day_name={'wd':'평일','sat':'토요일','sun':'일요일','hol':'공휴일'}
cat=['fac_type']
num=['log_dr','log_peds_sdr','open_year','child_u18_1km_window_mean',
     'commercial_density_500m_cnt_km2','nearest_station_m','walk_pharmacy_10min_cnt','walk_pharmacy_30min_cnt']
xcols=cat+num
models={'logistic':(LogisticRegression(max_iter=3000,solver='liblinear'),{'model__C':[.1,1,10]}),
        'random_forest':(RandomForestClassifier(n_estimators=120,min_samples_leaf=5,random_state=20261210,n_jobs=1),
         {'model__max_depth':[5,None],'model__max_features':['sqrt'],'model__min_samples_leaf':[5,15]})}
def prep():
    return ColumnTransformer([('cat',Pipeline([('imp',SimpleImputer(strategy='most_frequent')),
        ('ohe',OneHotEncoder(handle_unknown='ignore'))]),cat),('num',Pipeline([('imp',SimpleImputer(strategy='median')),
        ('scale',StandardScaler())]),num)])
def stratified_splits(df,n,seed):
    splitter=StratifiedGroupKFold(n_splits=n,shuffle=True,random_state=seed)
    out=[]
    for tr,te in splitter.split(df[xcols],df.y,groups=df.gu_cd.astype(str)):
        if df.iloc[tr].y.nunique()==2 and df.iloc[te].y.nunique()==2: out.append((tr,te))
    return out
def choose_splits(df,seed,max_folds=5):
    for n in [k for k in [5,4,3,2] if k<=max_folds]:
        if df.gu_cd.nunique()>=n:
            ss=stratified_splits(df,n,seed)
            if len(ss)==n:return ss
    return None

# y is the number of open hour bins (>=30 minutes marked open) inside window >= threshold.
# Missing source rows are never recoded as closed; only facilities with a complete target window enter.
thresholds=[1,2,3]
window_defs={'night':primary,'policy_full':policy}
all_metrics=[]; all_preds=[]; all_imps=[]; all_summ=[]; all_cv=[]; candidate_records=[]; desc_records=[]
for window_name,win in window_defs.items():
 for dt,hours in win.items():
  o=ops[(ops.service=='outpatient')&(ops.source=='nmc_api')&(ops.day_type==dt)&ops.hour.isin(hours)&ops.hpid.isin(fac.hpid)].copy()
  cnt=o.groupby('hpid').open.agg(lambda s:s.sum(min_count=1)).rename('open_bins')
  # Demand mean over the same period; weekday averages all five weekday labels.
  q=dloc[(dloc.day_type==dt)&dloc.hour.isin(hours)]
  # Sum child demand across all grid cells within 1 km for each time slice,
  # then average those per-slice totals across weekdays/hours in the window.
  q=q.groupby(['hpid','weekday','hour']).child_u18.sum(min_count=1).groupby('hpid').mean().rename('child_u18_1km_window_mean')
  z=base.merge(cnt,on='hpid',how='left',validate='one_to_one').merge(q,on='hpid',how='left',validate='one_to_one')
  z=z.dropna(subset=['open_bins','gu_cd']).copy()
  if window_name=='night':
   for feature in num:
    vals=pd.to_numeric(z[feature],errors='coerce')
    desc_records.append({'day_type':dt,'feature':feature,'n':int(vals.notna().sum()),'missing_n':int(vals.isna().sum()),
      'mean':vals.mean(),'sd':vals.std(),'median':vals.median(),'q1':vals.quantile(.25),'q3':vals.quantile(.75)})
  for threshold in thresholds:
   sub=z.copy(); sub['y']=(sub.open_bins>=threshold).astype(int)
   sid=f'{window_name}_{dt}_ge{threshold}h'
   summary={'scenario':sid,'window':window_name,'day_type':dt,'period_hours':f'{min(hours):02d}:00–{max(hours)+1:02d}:00',
       'minimum_open_hours':threshold,'n_facilities':len(sub),'positive_n':int(sub.y.sum()),'positive_rate':float(sub.y.mean()),
       'n_districts':int(sub.gu_cd.nunique()),'model_status':'pending'}
   all_summ.append(summary)
   # Main estimates are threshold=2 and nighttime windows only; other rows are outcome sensitivity summaries.
   if window_name!='night' or threshold!=2: continue
   folds=choose_splits(sub,20261210)
   if folds is None:
    summary['model_status']='not modeled: a grouped stratified split with both classes per fold was unavailable'; continue
   for model_name,(est,grid_params) in models.items():
    oof=[]; fold_auc=[]; fold_params=[]; fold_imps=[]
    for fold,(it,iv) in enumerate(folds,1):
     tr=sub.iloc[it].copy(); te=sub.iloc[iv].copy()
     inner=choose_splits(tr,20261210+fold,max_folds=3)
     if inner is None:
      raise RuntimeError(f'No valid inner grouped CV: {sid}/{model_name}/fold {fold}')
     best=None
     for params in ParameterGrid(grid_params):
      vals=[]
      for itr,iva in inner:
       pp=Pipeline([('prep',prep()),('model',est.__class__(**est.get_params()))])
       pp.set_params(**params); pp.fit(tr.iloc[itr][xcols],tr.iloc[itr].y)
       pr=pp.predict_proba(tr.iloc[iva][xcols])[:,1]
       vals.append(roc_auc_score(tr.iloc[iva].y,pr))
      key=(float(np.mean(vals)),params)
      if best is None or key[0]>best[0]: best=(key[0],params,float(np.std(vals)))
     pp=Pipeline([('prep',prep()),('model',est.__class__(**est.get_params()))]); pp.set_params(**best[1]); pp.fit(tr[xcols],tr.y)
     pr=pp.predict_proba(te[xcols])[:,1]; pred=(pr>=.5).astype(int)
     fold_auc.append(roc_auc_score(te.y,pr)); fold_params.append(json.dumps(best[1],ensure_ascii=False))
     oof.append(pd.DataFrame({'hpid':te.hpid.to_numpy(),'name':te.name.to_numpy(),'gu_cd':te.gu_cd.to_numpy(),
         'gu_nm':te.gu_nm.to_numpy(),'x':te.x.to_numpy(),'ycoord':te.ycoord.to_numpy(),'target':te.y.to_numpy(),
         'score':pr,'pred_05':pred,'window':window_name,'day_type':dt,'scenario':sid,'model':model_name,'fold':fold,
         'open_bins':te.open_bins.to_numpy(),'demand_window_mean':te.child_u18_1km_window_mean.to_numpy()}))
     # Feature importance is computed only on that fold's held-out districts.
     pi=permutation_importance(pp,te[xcols],te.y,n_repeats=12,random_state=20261210+fold,scoring='roc_auc',n_jobs=1)
     fold_imps.append(pd.DataFrame({'scenario':sid,'model':model_name,'fold':fold,'feature':xcols,
         'importance_auc_drop':pi.importances_mean,'importance_sd_within_fold':pi.importances_std}))
     all_cv.append({'scenario':sid,'model':model_name,'fold':fold,'inner_group_cv_auc':best[0],
        'inner_group_cv_auc_sd':best[2],'outer_test_auc':fold_auc[-1],'best_params':fold_params[-1],
        'n_train':len(tr),'n_test':len(te),'test_positive':int(te.y.sum()),'test_districts':','.join(sorted(te.gu_cd.astype(str).unique()))})
    p=pd.concat(oof,ignore_index=True); all_preds.append(p); all_imps.extend(fold_imps)
    yp=p.pred_05.to_numpy(); yy=p.target.to_numpy(); prob=p.score.to_numpy()
    tn,fp,fn,tp=confusion_matrix(yy,yp,labels=[0,1]).ravel()
    met={'scenario':sid,'model':model_name,'n':len(p),'positive_n':int(yy.sum()),'positive_rate':float(yy.mean()),
        'outer_folds':len(folds),'outer_auc_mean':float(np.mean(fold_auc)),'outer_auc_sd':float(np.std(fold_auc,ddof=1)),
        'oof_roc_auc':roc_auc_score(yy,prob),'oof_average_precision':average_precision_score(yy,prob),
        'oof_ap_baseline_prevalence':float(yy.mean()),'precision_at_0_5':precision_score(yy,yp,zero_division=0),
        'recall_at_0_5':recall_score(yy,yp,zero_division=0),'f1_at_0_5':f1_score(yy,yp,zero_division=0),
        'brier':brier_score_loss(yy,prob),'brier_prevalence_baseline':float(yy.mean()*(1-yy.mean())),
        'log_loss':log_loss(yy,prob,labels=[0,1]),'tn':int(tn),'fp':int(fp),'fn':int(fn),'tp':int(tp),
        'fold_best_params':'; '.join(fold_params)}
    all_metrics.append(met)
    summary['model_status']='modeled with 5-fold stratified district-grouped outer CV and 3-fold inner grouped tuning'

preds=pd.concat(all_preds,ignore_index=True); imps=pd.concat(all_imps,ignore_index=True)
metrics=pd.DataFrame(all_metrics); summaries=pd.DataFrame(all_summ); cv=pd.DataFrame(all_cv)
desc=pd.DataFrame(desc_records)
metrics.to_csv(RES/f'ml_night_metrics_{TAG}.csv',index=False,encoding='utf-8-sig')
summaries.to_csv(RES/f'ml_night_scenario_summary_{TAG}.csv',index=False,encoding='utf-8-sig')
cv.to_csv(RES/f'ml_night_cv_folds_{TAG}.csv',index=False,encoding='utf-8-sig')
preds.to_parquet(RES/f'ml_night_oof_predictions_{TAG}.parquet',index=False)
imps.to_csv(RES/f'ml_night_permutation_importance_{TAG}.csv',index=False,encoding='utf-8-sig')
desc.to_csv(RES/f'ml_night_feature_description_{TAG}.csv',index=False,encoding='utf-8-sig')

# Candidate facilities: out-of-fold predictions are used, so each target institution is scored by a model that excluded its gu.
names=['녹번삼성키즈소아청소년과의원','문미호소아과의원','이종수내과의원','강경훈소아과의원','원센트럴이비인후과의원']
scen=AN/'scenario'/'scenario_summary_20261204_v1.2_hourly.csv'
sc=pd.read_csv(scen,encoding='utf-8-sig')
last=sc[sc.scenario_id.astype(str).eq('S3_k5')].copy()
last=last.iloc[0] if len(last) else None
for row in preds[preds.name.isin(names)].itertuples(index=False):
    candidate_records.append({'name':row.name,'hpid':row.hpid,'gu_nm':row.gu_nm,'day_type':row.day_type,'model':row.model,
      'target_open_bins':row.open_bins,'target_y_2h':row.target,'oof_predicted_score':row.score,'oof_prediction_fold':row.fold})
cand=pd.DataFrame(candidate_records)

# Compare selected five OOF scores against the OOF score distribution of all other Seoul core facilities,
# separately for every model and day type. This is descriptive ranking, not a significance test.
candidate_comparisons=[]; comparison_summary=[]
for dt in ['wd','sat','sun','hol']:
 for mod in ['logistic','random_forest']:
  allg=preds[(preds.day_type==dt)&(preds.model==mod)]
  ref=allg[~allg.name.isin(names)].copy(); sel=allg[allg.name.isin(names)].copy()
  refscore=ref.score.to_numpy(); refscore=refscore[np.isfinite(refscore)]
  for row in sel.itertuples(index=False):
   s=float(row.score); n=len(refscore); eq=int(np.isclose(refscore,s,rtol=0,atol=1e-12).sum()); less=int((refscore<s-1e-12).sum()); greater=int((refscore>s+1e-12).sum())
   pct=100*(less+.5*eq)/n if n else np.nan
   rank=1+greater+.5*(eq-1) if eq else 1+greater
   candidate_comparisons.append({'name':row.name,'hpid':row.hpid,'gu_nm':row.gu_nm,'day_type':dt,'model':mod,
      'oof_predicted_score':s,'target_y_2h':int(row.target),'open_bins':int(row.open_bins),
      'reference_n_excluding_five':n,'reference_mean':float(np.mean(refscore)),'reference_sd':float(np.std(refscore,ddof=1)),
      'reference_median':float(np.median(refscore)),'reference_q1':float(np.quantile(refscore,.25)),'reference_q3':float(np.quantile(refscore,.75)),
      'score_minus_reference_mean':s-float(np.mean(refscore)),'score_percentile_vs_reference':pct,
      'rank_high_to_low_vs_reference':rank})
  comp=pd.DataFrame([x for x in candidate_comparisons if x['day_type']==dt and x['model']==mod])
  comparison_summary.append({'day_type':dt,'model':mod,'selected_n':len(sel),'reference_n':len(ref),
    'selected_mean':float(sel.score.mean()),'selected_median':float(sel.score.median()),'selected_min':float(sel.score.min()),'selected_max':float(sel.score.max()),
    'reference_mean':float(ref.score.mean()),'reference_sd':float(ref.score.std()),'reference_median':float(ref.score.median()),
    'reference_q1':float(ref.score.quantile(.25)),'reference_q3':float(ref.score.quantile(.75)),
    'selected_minus_reference_mean':float(sel.score.mean()-ref.score.mean()),
    'selected_standardized_mean_difference':float((sel.score.mean()-ref.score.mean())/ref.score.std()) if ref.score.std()>0 else np.nan,
    'selected_mean_percentile':float(comp.score_percentile_vs_reference.mean()),
    'selected_median_percentile':float(comp.score_percentile_vs_reference.median()),
    'selected_above_reference_median_n':int((sel.score>ref.score.median()).sum())})
cand_cmp=pd.DataFrame(candidate_comparisons); comp_sum=pd.DataFrame(comparison_summary)
cand_cmp.to_csv(RES/f'ml_night_five_priority_comparison_{TAG}.csv',index=False,encoding='utf-8-sig')
comp_sum.to_csv(RES/f'ml_night_five_priority_group_summary_{TAG}.csv',index=False,encoding='utf-8-sig')
cand=cand.merge(cand_cmp[['name','day_type','model','score_percentile_vs_reference','rank_high_to_low_vs_reference',
    'reference_mean','reference_median','reference_q1','reference_q3']],on=['name','day_type','model'],how='left',validate='one_to_one')
cand.to_csv(RES/f'ml_night_five_priority_facilities_{TAG}.csv',index=False,encoding='utf-8-sig')

percentile_order=[('wd','logistic'),('wd','random_forest'),('sat','logistic'),('sat','random_forest'),
                  ('sun','logistic'),('sun','random_forest'),('hol','logistic'),('hol','random_forest')]
hm=np.zeros((len(names),len(percentile_order)))
for i,nm in enumerate(names):
 for j,(dt,mod) in enumerate(percentile_order):
  row=cand_cmp[(cand_cmp.name==nm)&(cand_cmp.day_type==dt)&(cand_cmp.model==mod)]
  hm[i,j]=float(row.score_percentile_vs_reference.iloc[0]) if len(row) else np.nan
fig,ax=plt.subplots(figsize=(11,4.8)); im=ax.imshow(hm,aspect='auto',cmap='viridis',vmin=0,vmax=100)
ax.set_yticks(np.arange(len(names)),['A','B','C','D','E']); ax.set_xticks(np.arange(len(percentile_order)),
    ['WD-LR','WD-RF','Sat-LR','Sat-RF','Sun-LR','Sun-RF','Hol-LR','Hol-RF'],rotation=30,ha='right')
for i in range(len(names)):
 for j in range(len(percentile_order)):
  ax.text(j,i,f'P{hm[i,j]:.0f}',ha='center',va='center',color='white' if hm[i,j]<55 else 'black',fontsize=8)
cb=fig.colorbar(im,ax=ax); cb.set_label('Percentile among other providers (0–100)')
ax.set_title('Priority candidates: OOF score percentiles'); fig.tight_layout()
fig.savefig(FIG/f'ml_night_five_priority_percentile_{TAG}.png',dpi=180); plt.close(fig)

# Charts: prevalence and held-out probability diagnostics; model score maps for the five candidates.
plt.rcParams['font.family']='Malgun Gothic'; plt.rcParams['axes.unicode_minus']=False
fig,axs=plt.subplots(1,2,figsize=(12,5))
order=['night_wd_ge2h','night_sat_ge2h','night_sun_ge2h','night_hol_ge2h']
labels=['평일','토요일','일요일','공휴일']; xpos=np.arange(len(order))
for model,g in metrics.groupby('model'):
    g=g.set_index('scenario').reindex(order)
    label='로지스틱' if model=='logistic' else '랜덤포레스트'
    axs[0].plot(xpos,g.oof_roc_auc,marker='o',label=label)
    axs[1].plot(xpos,g.oof_average_precision,marker='o',label=label)
baseline=metrics.drop_duplicates('scenario').set_index('scenario').reindex(order).oof_ap_baseline_prevalence.to_numpy()
axs[0].axhline(.5,color='gray',ls='--'); axs[0].set_ylim(0,1); axs[0].set_title('공간 그룹 OOF ROC-AUC')
axs[1].scatter(xpos,baseline,marker='D',color='black',label='조건별 양성률 기준선'); axs[1].set_ylim(0,1); axs[1].set_title('공간 그룹 OOF Average Precision')
for ax in axs: ax.set_xticks(xpos,labels); ax.legend(fontsize=8)
fig.tight_layout(); fig.savefig(FIG/f'ml_night_performance_{TAG}.png',dpi=180); plt.close(fig)

imp=imps.groupby(['model','feature'],as_index=False).importance_auc_drop.mean()
imp.to_csv(RES/f'ml_night_feature_importance_summary_{TAG}.csv',index=False,encoding='utf-8-sig')
for mod in imp.model.unique():
    q=imp[imp.model.eq(mod)].sort_values('importance_auc_drop')
    fig,ax=plt.subplots(figsize=(8,5)); ax.barh(q.feature,q.importance_auc_drop,color='#276678'); ax.axvline(0,color='black',lw=.7)
    ax.set_xlabel('평균 홀드아웃 AUC 감소량'); ax.set_title(f'{mod}: 자치구 홀드아웃 permutation 중요도')
    fig.tight_layout(); fig.savefig(FIG/f'ml_night_importance_{mod}_{TAG}.png',dpi=180); plt.close(fig)

# OOF probability maps for every main day type and both models.
for mod in ['logistic','random_forest']:
    fig,axs=plt.subplots(2,2,figsize=(11,11)); axs=axs.ravel(); mappable=None
    for ax,dt in zip(axs,['wd','sat','sun','hol']):
        q=preds[(preds.model==mod)&(preds.day_type==dt)]
        grid.boundary.plot(ax=ax,color='#d6d6d6',linewidth=.18)
        mappable=ax.scatter(q.x,q.ycoord,c=q.score,cmap='viridis',vmin=0,vmax=1,s=9,linewidths=0)
        ax.set_title(day_name[dt]); ax.set_axis_off()
    fig.subplots_adjust(right=.90,wspace=.08,hspace=.12)
    cax=fig.add_axes([.92,.22,.018,.56]); fig.colorbar(mappable,cax=cax,label='공간 그룹 OOF 예측 점수')
    fig.suptitle(f'{mod}: 기관별 야간 운영 라벨 점수',y=.98); fig.tight_layout()
    fig.savefig(FIG/f'ml_night_maps_{mod}_{TAG}.png',dpi=180); plt.close(fig)

candidate_fig=preds[(preds.model=='logistic')&preds.name.isin(names)].copy()
if len(candidate_fig):
    order=names; fig,axs=plt.subplots(1,2,figsize=(13,5),sharey=True)
    for ax,dt in zip(axs,['wd','sun']):
        q=candidate_fig[candidate_fig.day_type.eq(dt)].set_index('name').reindex(order).reset_index()
        ax.barh(q.name,q.score,color='#4d908e'); ax.set_xlim(0,1); ax.set_title(f'{day_name[dt]} 2시간 이상 운영 라벨'); ax.set_xlabel('공간 홀드아웃 예측점수')
    fig.tight_layout(); fig.savefig(FIG/f'ml_night_priority_probabilities_{TAG}.png',dpi=180); plt.close(fig)

def f(v,d=3): return '—' if pd.isna(v) else f'{v:.{d}f}'
def add_table(doc,headers,rows,widths=None,font=8):
    t=doc.add_table(rows=1,cols=len(headers)); t.style='Table Grid'; t.alignment=WD_TABLE_ALIGNMENT.CENTER
    for j,h in enumerate(headers):
        c=t.rows[0].cells[j]; c.text=str(h); c.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
        for p in c.paragraphs:
            for r in p.runs:r.bold=True;r.font.size=Pt(font);r.font.color.rgb=RGBColor(255,255,255)
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        sh=OxmlElement('w:shd');sh.set(qn('w:fill'),'24546A');c._tc.get_or_add_tcPr().append(sh)
    for row in rows:
        cells=t.add_row().cells
        for j,val in enumerate(row):
            cells[j].text=str(val); cells[j].vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
            for p in cells[j].paragraphs:
                for r in p.runs:r.font.size=Pt(font)
    doc.add_paragraph('')
    return t

doc=Document(); sec=doc.sections[0]; sec.top_margin=Inches(.6);sec.bottom_margin=Inches(.6);sec.left_margin=Inches(.65);sec.right_margin=Inches(.65)
doc.styles['Normal'].font.name='Malgun Gothic';doc.styles['Normal'].font.size=Pt(9)
doc.add_heading('기관 운영시간 분류모형 분석 보고서',0)
p=doc.add_paragraph(f'서울 소아진료 접근성 연구 | {TAG} | 서울시 core 소아진료기관')
p.alignment=WD_ALIGN_PARAGRAPH.CENTER

doc.add_heading('1. 분석 개요와 질문',1)
doc.add_paragraph('기존 v2의 핵심 설계(시각·요일을 입력변수에서 제외하고, 기관·주변 수요·접근환경으로 운영시간표 라벨을 분류)를 유지하되, 한 시각의 운영 여부 대신 “정의한 저녁 진료 구간 안에서 보고된 운영시간이 최소 기준을 채우는가”를 예측대상으로 바꿨다. 주 분석은 평일 18–24시, 토·일·공휴일 18–22시 안에서 2시간 이상 운영으로 정의했다. 2시간 기준과 시간창의 임의성을 숨기지 않도록 1·3시간 및 공식 표준시간 전체를 민감도 표로 제공했다.')
doc.add_paragraph('예측값은 진료량이나 환자 수요의 예측이 아니다. 기관이 공개한 통상 외래 운영시간표가 해당 구간에서 최소 운영시간 기준을 충족하는 상태를 시설·주변 특성으로 분류하는 연구용 예측이다. 기관이 새 운영을 약속하거나 지정사업에 참여할 확률을 뜻하지 않는다.')

doc.add_heading('2. 시간 구간과 y 정의의 근거',1)
doc.add_paragraph('국회예산정책처 자료는 달빛어린이병원의 표준 운영시간을 평일 18–24시, 토·일·공휴일 09–22시로 제시한다. 이 기준은 야간·휴일 소아진료라는 정책 맥락을 고정하는 근거로 사용했다. 다만 주말 09–22시 전체는 주간에만 문을 여는 기관도 양성이 될 수 있어, “야간 제공기관의 특성”을 묻는 주 분석은 저녁 구간인 18–22시로 좁혔다. 공식 표준시간 전체(주말 09–22시)는 민감도 분석에 따로 포함해 결과가 시간창 선택에 따라 달라지는지 확인했다. 서울시의 현재 지정기관 목록은 실제 기관별 운영시간이 표준과 다를 수 있음을 보여주므로, 표준을 전 기관의 실제 의무시간으로 간주하지 않았다.')
add_table(doc,['구분','운영시간 창','주 분석 라벨','민감도'],[
 ['평일','18:00–24:00','창 안 open 시간 bin 2개 이상','1시간·3시간 이상'],
 ['토요일','18:00–22:00','창 안 open 시간 bin 2개 이상','1시간·3시간 이상; 표준창 09:00–22:00 별도'],
 ['일요일','18:00–22:00','창 안 open 시간 bin 2개 이상','1시간·3시간 이상; 표준창 09:00–22:00 별도'],
 ['공휴일','18:00–22:00','창 안 open 시간 bin 2개 이상','1시간·3시간 이상; 표준창 09:00–22:00 별도']])
doc.add_paragraph('open 시간 bin은 Part A의 NMC API 외래 운영표에서 해당 시간대가 open=1인 시간칸을 센 값이다. 원자료의 시간칸은 한 시간 중 30분 이상 운영으로 표시된 칸이다. 따라서 y는 연속된 120분을 뜻하지 않고, 해당 시간창 안 총 open 칸 수가 2개 이상이라는 뜻이다. 서로 떨어진 두 시간칸도 합산된다. 시간표 결측은 0으로 바꾸지 않고 제외했다.')

doc.add_heading('3. 자료, 분석대상과 변수 정의',1)
add_table(doc,['자료 묶음','버전·기간','사용 내용'],[
 ['파트A 시설·운영시간','시설 GPKG 2026-12-03; 운영표 v3','서울 core 기관 625곳, 시설 유형·의사수·개설일, NMC API 외래 요일별 시간표 y'],
 ['파트B 수요·격자','demand_grid v2 및 grid 2026-12-04','1km 안 격자의 child_u18를 시간칸별 합산한 뒤 해당 요일유형·저녁창에 평균'],
 ['파트C 접근환경','ml_features_facility 2026-11-28','상업밀도, 지하철역 거리, 도보 10·30분 약국 수'],
 ['접근성·공백 시나리오','scenario_summary 2026-12-04 v1.2','다섯 후보 기관의 접근성 공백 감소량과 관련 시간 구간 확인; y/모델입력에는 미사용']])
doc.add_paragraph('서울 밖 기관은 분석대상에서 제외했다. 서울 core로 분류된 기관 중 해당 구간 운영표 관측이 존재하는 시설만 포함했다. 운영표가 없는 기관을 미운영으로 간주하지 않았다. 구간별 유효 표본 수는 624~625개이며, 모두 25개 자치구를 포함한다.')
add_table(doc,['변수군','변수','정의·전처리','포함 이유'],[
 ['시설','fac_type','기관 유형, 범주형','기본 공급기관 차이'],
 ['시설','log_dr, log_peds_sdr','전체 의사수 및 소아청소년과 전문의 수에 log(1+x)','치우친 인력분포 완화'],
 ['시설','open_year','개설연도','기관의 운영 이력'],
 ['주변 수요','child_u18_1km_window_mean','시설 반경 1km 격자 child_u18 합계를 시간칸별로 계산한 뒤 창·요일유형 평균','해당 서비스 구간의 잠재 아동수요'],
 ['주변 환경','commercial_density_500m_cnt_km2','500m 상업시설 밀도','주변 활동·입지환경'],
 ['접근환경','nearest_station_m','최근접 역 거리(m)','교통 접근성'],
 ['약국','walk_pharmacy_10min_cnt, walk_pharmacy_30min_cnt','도보 10·30분 내 약국 수','연계 약료 접근성'],
 ['제외','시각·요일·요일유형, 운영표 파생값, 기관 ID·좌표, 야간기관 거리','시간표를 직접 재현하거나 식별·공간 누수를 일으킬 수 있음','기관 특성 중심 질문 유지']])

doc.add_heading('4. 분석 방법과 검증',1)
doc.add_paragraph('평일·토요일·일요일·공휴일별로 별도 분류기를 만들었다. 따라서 시간과 요일유형을 설명변수로 넣지 않았고, 해당 구간 조건은 라벨과 수요 요약을 구성하는 데만 사용했다. 기준모형은 정규화 로지스틱 회귀, 트리모형은 Random Forest다. 두 모형은 동일한 기관·변수·분할을 사용했다.')
doc.add_paragraph('외부 평가는 자치구 그룹 StratifiedKFold 5분할 공간 그룹 교차검증으로 수행했다. 각 시험 fold의 자치구는 해당 fold 학습에 포함하지 않았고, 후보 다섯 기관의 점수도 해당 기관이 속한 자치구를 제외한 모델의 out-of-fold(OOF) 예측만 사용했다. 각 외부 학습 fold 안에서 자치구 그룹 3-fold CV로 로지스틱 C와 RF의 깊이·특성수·최소 leaf 크기를 ROC-AUC 기준으로 선택했다. 즉 하이퍼파라미터 선택은 외부 시험 fold를 보지 않았다.')
doc.add_paragraph('연구방법의 선례는 결과변수가 같은 야간진료 운영 예측 연구가 아니라, 보건의료에서 이진/운영 결과를 로지스틱과 트리계열로 비교하거나 공간 접근성 분석에 예측을 연결한 응용연구다. 예컨대 보건소 진료일정 연구는 로지스틱 및 데이터마이닝으로 예약·일정 결과를 분석했고, 의료 접근성 입지 연구는 수요추정과 네트워크 접근성·입지 시나리오를 결합했다. 본 연구는 이 방법 구성을 기관보고 시간표 라벨에 적용한 것이며, 동일한 결과변수를 가진 기존 연구가 있는 것처럼 주장하지 않는다. 공간 그룹 검증은 공간자료에서 무작위 분할이 인접지역의 유사성으로 성능을 낙관할 수 있다는 교차검증 문헌의 권고를 따른다.')
doc.add_paragraph('분류의 주 지표는 ROC-AUC와 Average Precision(AP)이다. AP는 양성률 기준선과 함께 읽었다. 정밀도·재현율·F1은 0.5 점수 절단점의 보조 지표이며, Brier score와 log loss는 확률 점수의 전반적 오차를 보완한다. 회귀 지표 RMSE·MAE·R²는 y가 연속 수치가 아닌 이진 분류이므로 적용하지 않았다. R²나 회귀 오차를 억지로 제시하지 않았다.')

doc.add_heading('4-1. 모형식과 기호·변수 설명',1)
doc.add_paragraph('두 방법 모두 이진 분류기다. 아래 식은 평일·토요일·일요일·공휴일 각각의 라벨을 예측하는 일반식이다. 분석은 자치구 그룹 교차검증의 각 fold에서 별도로 학습했으므로, 모든 자료에 공통으로 적용되는 단 하나의 최종 계수 집합은 없다. 따라서 식은 모형의 형태를 나타내며, 특정 기관의 확정 운영확률이나 인과효과를 뜻하지 않는다.')
doc.add_heading('로지스틱 회귀',2)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('pᵢ = Pr(Yᵢ = 1 | xᵢ) = 1 / [1 + exp(−ηᵢ)]'); r.bold=True; r.font.name='Cambria Math'; r.font.size=Pt(12)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('ηᵢ = β₀ + Σₖ βₖ I(fac_typeᵢ = k) + Σⱼ γⱼ zᵢⱼ'); r.bold=True; r.font.name='Cambria Math'; r.font.size=Pt(12)
doc.add_paragraph('같은 식을 log[pᵢ/(1−pᵢ)] = ηᵢ로 쓸 수 있다. pᵢ는 해당 기관이 정의된 저녁 운영 라벨(Y=1)에 속한다고 모형이 산출한 점수다. C를 선택하는 L2 정규화 로지스틱 회귀를 사용했다. γⱼ는 해당 fold에서 다른 입력을 고정했을 때 표준화 수치변수 1 표준편차 증가에 대응하는 로그 오즈의 변화량이며, exp(γⱼ)는 그 fold 안의 오즈비 표현이다. 이 계수는 교차검증 fold와 요일유형에 따라 달라지고, 인과효과로 해석하지 않는다. 시설유형은 원핫 인코딩되어 기준 범주 대비 계수로 단순 해석하지 않도록 주의한다.')
doc.add_heading('랜덤포레스트',2)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('p̂ᵢ = (1 / B) Σᵦ p̂ᵦ(xᵢ),    p̂ᵦ(x) = Σℓ qᵦℓ I(x ∈ Rᵦℓ),    B = 120'); r.bold=True; r.font.name='Cambria Math'; r.font.size=Pt(11)
doc.add_paragraph('랜덤포레스트는 하나의 선형 회귀식이나 공통 계수 β를 갖지 않는다. 각 결정나무 b는 입력 x를 분기 규칙으로 말단 잎 ℓ에 보내고, qᵦℓ은 그 잎의 학습 표본 중 Y=1의 비율이다. Rᵦℓ은 해당 잎에 도달하는 입력 영역을 뜻한다. 최종 점수 p̂ᵢ는 120개 나무가 낸 양성 클래스 점수를 평균한 값이다. 따라서 개별 변수가 결과를 얼마나 바꾸는지는 계수 대신 홀드아웃 자료에서 측정한 permutation importance와 부분의존 관계 등으로 살피며, 본 보고서의 중요도는 AUC 감소량으로 제시한다.')
doc.add_paragraph('기호와 실제 입력변수는 다음과 같다. 수치변수는 각 학습 fold 안에서 중앙값으로 결측을 대체한 뒤 평균 0·표준편차 1로 표준화했고, 시설유형은 최빈값 대체 후 원핫 인코딩했다. 시험 fold의 정보로 전처리값을 계산하지 않아 누수를 막았다.')
add_table(doc,['기호·변수','정의 및 모형에서의 의미'],[
 ['Yᵢ','기관 i의 이진 결과. 해당 요일유형의 저녁 운영창에서 open 시간칸이 2개 이상이면 1, 아니면 0. 운영표 결측은 분석에서 제외.'],
 ['pᵢ 또는 p̂ᵢ','로지스틱 또는 랜덤포레스트가 산출한 Y=1 점수. 운영 약속의 확률이나 실제 매일 운영 확률은 아님.'],
 ['I(fac_typeᵢ=k)','기관유형이 k이면 1, 아니면 0인 원핫 변수. 의원·병원 등의 유형을 표시.'],
 ['z(log_dr)','log(1+전체 의사 수)를 계산한 뒤 학습 fold의 평균·표준편차로 표준화.'],
 ['z(log_peds_sdr)','log(1+소아청소년과 전문의 수)를 계산한 뒤 학습 fold에서 표준화.'],
 ['z(open_year)','기관 개설연도. 학습 fold에서 결측 대체 후 표준화.'],
 ['z(child_u18_1km_window_mean)','기관 주변 1km 격자의 child_u18 합계를 시간칸별 산출한 뒤, 해당 요일유형·운영창에서 평균하고 표준화.'],
 ['z(commercial_density_500m_cnt_km2)','기관 주변 500m 상업시설 밀도(km²당 개수), fold 내 표준화.'],
 ['z(nearest_station_m)','가장 가까운 역까지의 거리(m), fold 내 표준화.'],
 ['z(walk_pharmacy_10min_cnt), z(walk_pharmacy_30min_cnt)','도보 네트워크상 약국 10분·30분 접근 개수, 각각 fold 내 표준화.'],
 ['β₀, βₖ, γⱼ','해당 요일유형·학습 fold의 로지스틱 절편·시설유형 및 수치변수 계수. fold별 모델 계수이며 인과효과 추정치가 아님.'],
 ['B, qᵦℓ, Rᵦℓ','랜덤포레스트 나무 수(120), 나무 b의 잎 ℓ에서 양성 비율, 해당 잎에 속하는 입력영역.']],font=8)

doc.add_heading('5. 변수 영향·중요도 판별',1)
doc.add_paragraph('변수 중요도는 각 outer test 자치구에서 변수를 하나씩 무작위로 섞고 ROC-AUC가 얼마나 감소하는지(permutation importance)로 계산했다. 양의 AUC 감소가 클수록 해당 홀드아웃에서 예측에 도움이 된 변수다. 각 fold의 평균을 요약했으며, 분할별 결과도 CSV로 제공한다. 이는 예측 기여도이지 인과효과가 아니다. 연관된 의사 수·전문의 수, 10·30분 약국 수의 중요도는 서로 나뉠 수 있다. 로지스틱 계수는 설명적 추론을 위한 유의성 검정으로 쓰지 않았다.')

doc.add_heading('5-1. 설명변수 기술통계',1)
doc.add_paragraph('수치는 주 분석 core 기관의 설명변수 요약이다. 수요 변수는 먼저 시설 반경 1km 안 격자의 child_u18를 각 시간칸에 합산하고, 그 합계를 운영창의 요일·시간에 평균한 값이므로 요일유형마다 별도로 요약했다. 시설 유형은 core 625곳 중 의원 622개, 병원 3개다. 학습 pipeline 안에서 수치형 결측은 중앙값, 범주형 결측은 최빈값으로 대체했다.')
drows=[]
for r in desc.itertuples(index=False):
 if r.feature!='child_u18_1km_window_mean' and r.day_type!='wd': continue
 drows.append([day_name[r.day_type] if r.feature=='child_u18_1km_window_mean' else '공통',r.feature,str(r.n),f'{r.mean:,.2f} ± {r.sd:,.2f}',f'{r.median:,.2f} [{r.q1:,.2f}, {r.q3:,.2f}]',str(r.missing_n)])
add_table(doc,['요일','설명변수','유효 n','평균 ± 표준편차','중앙값 [Q1,Q3]','결측 n'],drows,font=8)
ir=[]
for mod in ['logistic','random_forest']:
 q=imp[imp.model.eq(mod)].sort_values('importance_auc_drop',ascending=False)
 for r in q.itertuples(index=False):
  ir.append(['로지스틱' if mod=='logistic' else '랜덤포레스트',r.feature,f'{r.importance_auc_drop:.4f}'])
add_table(doc,['모형','변수','평균 홀드아웃 AUC 감소'],ir,font=7)
doc.add_paragraph('표 캡션 — 모형별로 4개 요일유형과 외부 자치구 fold의 permutation importance를 평균했다. 평균 기여가 큰 변수는 로지스틱에서 개설연도와 전체 의사 수, 랜덤포레스트에서 전체 의사 수·개설연도·소아청소년과 전문의 수였다. 아동수요·역거리·약국 접근성 변수의 평균은 0에 가까웠다. 여러 조건을 합친 요약이므로 요일별 결과는 그림과 fold별 CSV에서 확인한다. 이 값은 모델 예측기여일 뿐 변수의 인과효과나 통계적 유의성을 의미하지 않는다.')

doc.add_heading('6. 핵심 결과',1)
rank_rows=[]; threshold_rows=[]
for r in metrics.itertuples(index=False):
 model_label='로지스틱' if r.model=='logistic' else '랜덤포레스트'
 rank_rows.append([day_name[r.scenario.split('_')[1]],model_label,str(r.n),f'{r.positive_n} ({r.positive_rate:.1%})',f'{r.oof_roc_auc:.3f}',f'{r.outer_auc_mean:.3f} ± {r.outer_auc_sd:.3f}',f'{r.oof_average_precision:.3f} (기준 {r.oof_ap_baseline_prevalence:.3f})'])
 threshold_rows.append([day_name[r.scenario.split('_')[1]],model_label,f'{r.precision_at_0_5:.3f}',f'{r.recall_at_0_5:.3f}',f'{r.f1_at_0_5:.3f}',f'{r.brier:.3f}',f'{r.brier_prevalence_baseline:.3f}'])
add_table(doc,['요일','모형','N','양성 n(%)','전체 OOF AUC','외부 fold AUC 평균±SD','전체 OOF AP (양성률 기준)'],rank_rows,font=7)
doc.add_paragraph('표 1 캡션 — ROC-AUC는 임의의 양성·음성 한 쌍에서 양성에 더 높은 점수를 줄 순위 구분력(0.5가 무작위 기준)이다. 전체 OOF AUC는 각 기관이 홀드아웃된 예측을 모아 계산했고, fold 평균±표준편차는 공간분할에 따른 변동을 보여준다. AP는 양성을 높은 순위에 모으는 정밀도-재현율 요약이며 괄호의 양성률이 무작위 순위 기준선이다. 희귀 양성 조건의 AP는 기준선 대비 함께 판단한다.')
add_table(doc,['요일','모형','정밀도*','재현율*','F1*','Brier','양성률 기준 Brier'],threshold_rows,font=7)
doc.add_paragraph('표 2 캡션 — 정밀도는 양성 판정의 맞은 비율, 재현율은 전체 양성 중 찾아낸 비율, F1은 둘의 조화평균이다. 별표 지표는 0.5 절단점에서 계산했으므로 운영정책의 판정 임계값이 아니다. Brier는 확률과 0/1 관측값의 평균제곱오차로 낮을수록 낫고, 오른쪽 기준선(전체 양성률만 모든 기관에 예측)의 점수와 비교한다. 보편적으로 “높다/낮다”고 자를 절대 기준은 없으며, 공간 OOF·양성률·표본 수·기준모형을 함께 보고 해석한다.')

doc.add_heading('7. 시간 정의 민감도',1)
sens=[]
for dt in ['wd','sat','sun','hol']:
 ss=summaries[(summaries.day_type==dt)]
 for window_name in ['night','policy_full']:
  for th in [1,2,3]:
   if window_name=='policy_full' and th!=2: continue
   r=ss[(ss.window==window_name)&(ss.minimum_open_hours==th)]
   if len(r):
    rr=r.iloc[0]; wlabel='주 분석 저녁창' if window_name=='night' else '달빛 표준 전체창'
    sens.append([day_name[dt],wlabel,rr['period_hours'],f"{int(rr['positive_n'])}/{int(rr['n_facilities'])}",f"{rr['positive_rate']:.1%}"])
add_table(doc,['요일','창 정의','시간','양성/유효 N','양성률'],sens,font=7)
doc.add_paragraph('민감도 결과 — 2시간 이상 기준에서 주말·공휴일의 표준창 09–22시는 주간 운영이 섞여 저녁 운영기관과 다른 분류 문제가 된다. 따라서 밤 구간 18–22시를 주 분석으로 두었다. 1·2·3시간 라벨의 양성률이 비슷한지, 운영기관 순위와 성능이 시간창에 민감한지를 함께 살펴야 한다. 모델은 2시간 주 분석만 수행했으며, 1·3시간 및 전체 표준창은 양성 수와 양성률을 통해 라벨 민감도를 확인했다. 이는 가능한 양성 수를 늘리는 것을 목표로 시간을 고른 것이 아니라 질문에 부합하는 구간을 정책 근거로 먼저 고정한 것이다.')

doc.add_heading('8. 다섯 후보 기관: 접근성 공백 시나리오와 모델 결과',1)
doc.add_paragraph('접근성 및 공백 시나리오는 특정 격자·시각에 기관을 추가 지정/운영한다고 놓았을 때의 접근성 공백 감소량을 산출한다. 여기서 ML OOF 점수는 그 기관이 정한 저녁 구간 2시간 이상을 운영시간표에 보고할 특성과의 부합 정도다. 두 결과는 질문이 다르므로 곱하거나 결합해 “실제 공백 감소 확률”로 읽을 수 없다. 특히 OOF 점수는 특정 21시/23시의 운영 가능성 자체가 아니다.')
cr=[]
for nm in names:
 q=cand[cand.name.eq(nm)]
 if q.empty: continue
 rlog=q[q.model.eq('logistic')]; rrf=q[q.model.eq('random_forest')]
 inst=fac[fac.name.eq(nm)].iloc[0]
 vals=[]
 for dt in ['wd','sat','sun','hol']:
  a=rlog[rlog.day_type.eq(dt)]; b=rrf[rrf.day_type.eq(dt)]
  for part,model_frame in [('LR',a),('RF',b)]:
   if len(model_frame):
    score=model_frame.oof_predicted_score.iloc[0]
    pct=model_frame.score_percentile_vs_reference.iloc[0]
    rank=model_frame.rank_high_to_low_vs_reference.iloc[0]
    vals.append(f'{score:.4f} (P{pct:.0f}; {rank:.0f}/619)')
   else: vals.append('—')
 cr.append([nm,inst.gu_nm,*vals])
add_table(doc,['기관','자치구','평일 LR','평일 RF','토 LR','토 RF','일 LR','일 RF','공휴일 LR','공휴일 RF'],cr,font=6)
doc.add_paragraph('표 캡션 — 셀 형식은 OOF 점수 (P백분위; 비교기관 중 높은 순위/619)이다. 비교집단은 해당 요일·모형에서 후보 다섯 곳을 제외한 나머지 서울 core 619개 기관이다. P80이면 비교기관의 약 80%보다 점수가 높다는 상대적 위치이며, 운영 확률 80%라는 뜻이 아니다. 비교는 요일과 모형별로 따로 했고, 점수 확률 보정이 확정됐다고 해석하지 않는다.')
sumrows=[]
for r in comp_sum.itertuples(index=False):
 sumrows.append([day_name[r.day_type],'로지스틱' if r.model=='logistic' else '랜덤포레스트',
   f'{r.selected_mean:.3f} ({r.selected_median:.3f})',
   f'{r.reference_mean:.3f} ({r.reference_median:.3f}; {r.reference_q1:.3f}–{r.reference_q3:.3f})',
   f'P{r.selected_mean_percentile:.0f} (P{r.selected_median_percentile:.0f})',
   f'{r.selected_above_reference_median_n}/5'])
add_table(doc,['요일','모형','후보 5곳 평균 (중앙값)','나머지 619 평균 (중앙값; IQR)','후보 평균 백분위 (중앙)','비교집단 중앙값 초과'],sumrows,font=7)
doc.add_paragraph('비교 해석 — 평균은 다섯 후보의 점수 위치를 나머지 619개 기관의 분포와 요일·모형별로 대조한다. 평균 백분위가 50보다 크면 다섯 기관 점수가 비교집단 중앙보다 전반적으로 위쪽에 놓였다는 뜻이다. 이는 다섯 기관이 접근성 공백 시나리오로 먼저 선정된 목적표본이고 n=5이므로 유의확률 검정보다는 기술적 순위 비교로 보고한다. OOF 점수의 백분위는 확률 보정과 별개의 상대순위다.')
name_pct=cand_cmp.groupby('name').score_percentile_vs_reference.mean().sort_values(ascending=False)
top_names='; '.join([f'{nm} P{val:.0f}' for nm,val in name_pct.items()])
doc.add_paragraph(f'기관별 패턴 — 여덟 개 요일·모형 비교의 평균 백분위는 {top_names} 순이다. 원센트럴과 녹번삼성키즈가 상대적으로 높고 나머지 세 기관은 평균적으로 중앙 부근 또는 그 아래에 위치한다. 다섯 기관이 모두 전반적으로 높은 것이 아니라 일부 기관이 높은 순위에 집중된 결과다. 요일·모형별 편차가 있으므로 최종 해석은 평균 백분위 하나보다 각 기관 행과 열지도를 우선한다.')
high=comp_sum.sort_values('selected_mean_percentile',ascending=False).iloc[0]
low=comp_sum.sort_values('selected_mean_percentile',ascending=True).iloc[0]
doc.add_paragraph(f"상대위치 요약 — 다섯 기관 평균 백분위가 가장 높았던 조건은 {day_name[high.day_type]} {('로지스틱' if high.model=='logistic' else '랜덤포레스트')} P{high.selected_mean_percentile:.0f}, 가장 낮았던 조건은 {day_name[low.day_type]} {('로지스틱' if low.model=='logistic' else '랜덤포레스트')} P{low.selected_mean_percentile:.0f}였다. 조건별 결과와 기관별 백분위는 아래 열지도와 비교 CSV에서 확인한다.")
doc.add_heading('다섯 기관의 상대순위 열지도',2)
doc.add_paragraph('열지도 A–E의 기관 순서는 바로 위 후보 기관 표의 순서와 같다. WD=평일, Sat=토요일, Sun=일요일, Hol=공휴일이며 LR=로지스틱, RF=랜덤포레스트다. 각 칸은 같은 요일유형·모형의 나머지 기관 619곳 중 해당 점수의 백분위다. 색과 P값이 클수록 비교기관보다 상대 점수가 높은 것이며, 점수 크기 자체나 운영 확률을 표시한 그림이 아니다.')
doc.add_picture(str(FIG/f'ml_night_five_priority_percentile_{TAG}.png'),width=Inches(6.3))
doc.add_paragraph('후보 다섯 곳의 현재 시간표상 평일 2시간 라벨은 녹번삼성키즈·문미호·원센트럴이 양성이고 이종수·강경훈은 음성이다. 주말·공휴일 저녁은 다섯 곳 모두 현재 시간표상 음성이다. 따라서 OOF 점수는 관측된 시간표 라벨을 시설 특성으로 분류하는 예측이며, 해당 기관이 새로 야간운영을 맡을 때 참여하거나 실제 운영할 확률이 아니다. 신규 지정 뒤의 반사실적 운영확률은 참여의향·인력·비용 자료나 실제 지정 전후 자료 없이는 추정할 수 없다.')
if last is not None:
 doc.add_paragraph(f"다섯 기관 누적 지정 시나리오(S3_k5)에서 기준 대비 공백 감소량은 평일 21시 {abs(last.get('d_gap_wd21',np.nan)):,.0f}명, 평일 23시 {abs(last.get('d_gap_wd23',np.nan)):,.0f}명, 일요일 14시 {abs(last.get('d_gap_sun14',np.nan)):,.0f}명, 일요일 21시 {abs(last.get('d_gap_sun21',np.nan)):,.0f}명으로 제시된다. 이 값은 시간별 접근성 배분 시나리오의 산출이며 시각 간 중복이 있어 고유 아동 수 합계가 아니다. 다섯 기관이 실제 해당 시간에 운영할 확률이나 실제 이용 아동 수를 뜻하지 않는다.")

doc.add_heading('9. 결과 해석과 함의',1)
doc.add_paragraph('모형 성능은 요일과 양성률에 따라 다르게 읽어야 한다. 평일 야간은 운영 보고 양성률이 대략 절반 안팎이라 정밀도-재현율 지표가 비교적 정보량이 있지만, 주말 저녁은 드문 양성(약 3% 수준)이므로 AUC/AP와 후보 점수가 소수 기관에 민감할 수 있다. AP가 양성률 기준선을 얼마나 넘는지, Brier가 prevalence-only 기준을 개선하는지를 우선 확인한다. 점수가 높게 보이더라도 625개 정도의 단면·단일 기준일·기관보고 시간표에 대한 내부 공간검증일 뿐 외부 연도 검증은 아니다.')
doc.add_paragraph('수치 판독 — 평일 OOF AUC는 로지스틱 0.684, RF 0.668로 무작위보다 나은 정도의 구분이며 매우 강한 분류라고 보기는 어렵다. 주말·공휴일 AUC 0.855–0.934와 AP 0.208–0.638은 순위 성능이 높아 보이지만 양성은 각 21/624건이다. 더구나 0.5 기준 RF는 양성 21개 중 1개만 잡아 재현율 4.8%이고, 로지스틱은 양성 판정을 하나도 내지 못했다. 따라서 “모형이 희귀 야간기관을 잘 찾아낸다”고 결론내리면 안 된다. Brier는 주말 prevalence-only 기준 0.0325보다 RF 0.023–0.025, 로지스틱 0.030–0.031로 낮아 확률오차가 기준보다 개선됐지만, 이는 전체 평균 점수의 개선일 뿐 다섯 개 후보의 개별 예측확률이 잘 보정됐다는 보장은 아니다. 평일 Brier도 기준 0.250보다 0.220–0.224로 낮아 제한적 개선이다. 절대 성능 등급의 보편 기준은 없고 이 기준선·양성 수·재현율을 함께 고려했다.')
doc.add_paragraph('기준 시간표상 운영시간이 긴 시설의 특성과 인력규모·입지·주변수요는 함께 변할 수 있다. permutation importance는 모델이 활용한 분류 신호를 보여줄 뿐, 의사 수를 늘리면 야간 운영을 시작한다거나 아동 수요가 운영을 유발한다는 주장을 뒷받침하지 않는다. 운영시간표는 기관이 통상 운영한다고 보고한 자료라는 연구 정의 아래 y로 활용했다.')
doc.add_paragraph('접근성 및 공백 분석과 머신러닝을 함께 볼 때는 ① 지정 시설·시간 시나리오의 공간효과를 먼저 보고, ② OOF 점수를 해당 시설이 운영시간표 기준 저녁 진료형 프로필과 얼마나 닮았는지에 관한 보조 정보로 활용하며, ③ 실제 지정 가능성·현장 협의·비용은 별도로 판단한다. 모델 점수를 공백 감소량에 곱하는 방식은 운영 여부와 접근성 효과를 연결하는 인과근거가 없으므로 사용하지 않았다.')

doc.add_heading('10. 그림 설명',1)
for title,desc,filename in [
 ('그림 1. 공간 OOF 성능','평일·토요일·일요일·공휴일 각각의 ROC-AUC와 AP를 비교한다. 점선/양성률 기준선과 AP를 같이 봐야 한다. 요일별로 별도 라벨이므로 추세선처럼 연결해 시간변화로 해석하지 않는다.',f'ml_night_performance_{TAG}.png'),
 ('그림 2. 로지스틱 변수 중요도','자치구 홀드아웃 자료를 섞었을 때 AUC가 얼마나 낮아졌는지 보여준다. 양수는 도움, 0 부근은 뚜렷한 기여가 없음, 음수는 해당 시험셋에서 섞은 후 점수가 오히려 나아짐을 의미한다.',f'ml_night_importance_logistic_{TAG}.png'),
 ('그림 3. Random Forest 변수 중요도','그림 2와 동일한 permutation 방식으로 RF에서 계산한다. 표본이 적은 주말·공휴일에서는 fold 간 차이도 함께 CSV에서 확인한다.',f'ml_night_importance_random_forest_{TAG}.png'),
 ('그림 4. 다섯 후보 기관 점수','평일 및 일요일 저녁 2시간 라벨의 기관별 OOF 점수다. 운영기관 순위나 시간별 운영확률로 보지 말고, 보고서의 y 정의를 함께 읽는다.',f'ml_night_priority_probabilities_{TAG}.png')]:
 doc.add_heading(title,2);doc.add_paragraph(desc)
 if (FIG/filename).exists(): doc.add_picture(str(FIG/filename),width=Inches(6.2))
for mod in ['logistic','random_forest']:
 doc.add_heading(f'그림 6. 서울 core 기관 전체 OOF 점수 지도 ({mod})',2)
 doc.add_paragraph('네 패널은 평일·토요일·일요일·공휴일별 서울 core 기관 점수를 같은 0–1 색상 범위로 표시한다. 각 시설은 자신이 속한 자치구를 학습에서 제외한 fold의 점수다. 지도상의 공간 집중을 실제 야간 운영이나 접근성 공백의 군집으로 단정하지 않으며, 모델 점수의 위치 분포로 읽는다.')
 doc.add_picture(str(FIG/f'ml_night_maps_{mod}_{TAG}.png'),width=Inches(6.3))

doc.add_heading('11. 지표별 해석 수준',1)
add_table(doc,['지표','의미·판독','이 분석에 적절한 이유'],[
 ['ROC-AUC','0.5는 무작위 순위, 1은 완전 구분','임계값 하나를 정하지 않고 양성/음성 점수 순위를 평가'],
 ['Average Precision','양성률 기준선과 비교; 희귀 양성을 상위 점수로 찾는 정도','주말 양성률 약 3%인 불균형 상황을 직접 반영'],
 ['정밀도·재현율·F1','0.5 절단점에서 양성 판정의 정확도·탐지율·균형','R5 요구 충족; 절단점에 의존하므로 보조 결과'],
 ['Brier score','확률과 0/1 결과 간 평균제곱오차, 낮을수록 좋음','후보기관 점수를 확률로 읽고 싶다는 요구에 확률품질 진단 추가'],
 ['Log loss','틀린 확률에 더 큰 벌점을 주는 확률 점수 오차','과도하게 자신 있는 오류를 보완 진단'],
 ['RMSE·MAE·R²','연속형 결과의 회귀 오차·설명력 지표','현재 y가 이진 분류라 부적절; 보고하지 않음']])

doc.add_heading('12. R5 기준 충족 여부',1)
add_table(doc,['R5 항목','판정','근거와 범위'],[
 ['예측대상 y 정의','충족','요일유형별 저녁창 내 보고 open 시간칸 2개 이상 여부'],
 ['로지스틱+트리 비교','충족','동일 자료·변수·공간 fold의 Logistic Regression과 Random Forest'],
 ['학습/검증/시험 및 K-fold 튜닝','충족','외부 5-fold 자치구 그룹 OOF, 내부 3-fold 그룹 CV 튜닝'],
 ['분류 지표','충족','ROC-AUC, AP, 정밀도, 재현율, F1, Brier, log loss'],
 ['변수 영향/중요도','충족','fold별 홀드아웃 permutation importance; 인과효과 아님'],
 ['예측지도 및 서비스 반영','부분 충족','서울 core 기관 OOF 예측 CSV·후보 비교그림 제공; 서비스페이지 탑재는 별도 구현'],
 ['공간 누수 고려','충족','자치구 단위로 외부·내부 분할, 같은 자치구를 학습·시험에 분할하지 않음'],
 ['접근성·공백 시나리오','부분 충족','후보 다섯 기관의 운영 프로필 점수를 접근성 및 공백 시나리오와 병렬 비교; 점수와 접근성 효과를 인과적으로 결합하지 않음']])

doc.add_heading('13. 한계와 다음 단계',1)
for t in [
 '표준 운영시간은 참고 기준이지 서울의 모든 기관이 반드시 지켜야 하는 동일한 지정조건이 아니다. 주말 저녁 18–22시는 사용 목적에 맞춘 분석용 분절이며 정책 기준 전체와 구분해야 한다.',
 '시간칸 합계는 30분 이상 표기를 한 시간 단위로 센 근사치다. 연속 운영시간이나 분 단위 길이를 재현하지 않는다.',
 '주말 저녁 양성은 약 21개로 희귀하다. 자치구 홀드아웃 fold별 양성 수와 지표 변동이 크고, 점수 정밀도·일반화에 한계가 있다.',
 '각 시설의 제공 시간은 단일 기준일 운영표이며, 날짜별 임시휴진·변경을 반영하지 않는다. 다만 연구상 y는 기관이 보고한 통상 운영시간표 상태로 정의한다.',
 '모형은 서울 내부의 공간 교차검증이며 타 지역·다른 시점 외부검증을 하지 않았다. OOF 점수는 확률의 개인별 보증치가 아니므로 표시 자릿수보다 순위·범주를 중심으로 해석한다.',
 '운영 여부의 결정요인을 인과적으로 설명하려면 표본 확대, 기관 유형별 사전 정의, 교란통제·회귀계수 불확실성 분석, 시간표 갱신 자료가 추가로 필요하다.'
]: doc.add_paragraph(t,style='List Bullet')

doc.add_heading('14. 결과 파일과 재현 방법',1)
add_table(doc,['파일','내용'],[
 [f'results/ml_night_metrics_{TAG}.csv','주 분석 4개 요일유형×모형별 OOF 분류·확률 지표'],
 [f'results/ml_night_scenario_summary_{TAG}.csv','1·2·3시간 및 주말 표준창 민감도별 표본·양성률'],
 [f'results/ml_night_cv_folds_{TAG}.csv','외부 fold별 시험 AUC, inner CV 점수, 선택 파라미터, 자치구'],
 [f'results/ml_night_oof_predictions_{TAG}.parquet','기관별 OOF 라벨·점수·좌표·fold; 지도 자료'],
 [f'results/ml_night_five_priority_facilities_{TAG}.csv','다섯 후보 기관의 요일유형별 로지스틱/RF 점수와 공백 시나리오 연계정보'],
 [f'results/ml_night_five_priority_comparison_{TAG}.csv','후보기관별 비교집단 평균·분위수·백분위·순위'],
 [f'results/ml_night_five_priority_group_summary_{TAG}.csv','요일유형·모형별 후보 다섯 곳과 나머지 기관 점수 분포 요약'],
 [f'results/ml_night_permutation_importance_{TAG}.csv','모형·요일유형·fold별 변수 중요도'],
 [f'results/ml_night_feature_importance_summary_{TAG}.csv','모형별 fold 평균 중요도'],
 [f'results/ml_night_feature_description_{TAG}.csv','요일유형별 설명변수 기술통계'],
 ['figures/ml_night_*_20261210_v3.png','성능·변수 중요도·기관별 점수 그림'],
 ['code/run_ml_night_v3.py','자료 결합·라벨·검증·모형·그림·보고서 생성 코드']])
doc.add_paragraph('지도는 OOF 예측파일에서 `model`, `day_type`, `score`, `x`, `ycoord`를 선택하고 EPSG:5179의 서울 격자 경계 위에 점 색으로 표시하면 된다. 색상은 예측점수이고 실제 공백량이 아니다. 한 점은 기관이다. 저장소 루트에서 `python src/ml/run_ml_night_v3.py`로 실행한다.')

doc.add_heading('참고자료',1)
refs=[
 '서울특별시. 야간, 휴일에도 진료하는 우리아이 안심의료기관. https://news.seoul.go.kr/welfare/archives/557457',
 '국회예산정책처. 2025년도 예산안 위원회별 분석(보건복지위원회·여성가족위원회), 달빛어린이병원 표준운영시간(평일 18–24시, 토·일·공휴일 09–22시). https://www.nabo.go.kr/board/file/down.do?fid=33318249',
 'Roberts DR, et al. Cross-validation strategies for data with temporal, spatial, hierarchical, or phylogenetic structure. Ecography. 2017;40:913–929. https://doi.org/10.1111/ecog.02881',
 'Valavi R, et al. blockCV: an R package for generating spatially or environmentally separated folds for k-fold cross-validation of species distribution models. Methods Ecol Evol. 2019;10:225–232. https://doi.org/10.1111/2041-210X.13107',
 'Large-Scale Data Mining to Optimize Patient-Centered Scheduling at Health Centers. J Med Internet Res. 2022. 예측·분류기법을 진료일정 개선에 적용한 사례이며, 본 연구의 기관 시간표 야간창 y와 동일한 질문은 아니다. https://pmc.ncbi.nlm.nih.gov/articles/PMC8982679/',
 'Leitch S, Wei Z. Improving spatial access to healthcare facilities: an integrated approach with spatial analysis and optimization modeling. Ann Oper Res. 2024. ML 수요추정과 네트워크 접근성·입지 시나리오를 연결한 방법론 사례이며, 기관 운영시간 분류와는 결과변수가 다르다. https://doi.org/10.1007/s10479-024-06028-y',
 'scikit-learn developers. Probability calibration. https://scikit-learn.org/stable/modules/calibration.html']
for ref in refs: doc.add_paragraph(ref,style='List Bullet')
report=MD/f'report_machine_learning_{TAG}.docx';doc.save(report)
print(str(report).encode('ascii','backslashreplace').decode('ascii'))
