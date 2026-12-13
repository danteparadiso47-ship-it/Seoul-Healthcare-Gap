"""Supplementary reporting diagnostics for the v2 spatial analysis.

Run from the project root after the base spatial outputs exist.
Creates descriptive statistics, multiple-testing adjustments, and a grid-weight
sensitivity table. It does not replace the prespecified Queen-weight results.
"""
from pathlib import Path
import numpy as np
import pandas as pd
import geopandas as gpd
from scipy.stats import false_discovery_control
from libpysal.weights import Queen, KNN
from esda.moran import Moran

ROOT=Path(__file__).resolve().parents[2]
AN=ROOT/'data'/'processed'/'analysis'/'v1.2_hourly'
RES=ROOT/'results'/'spatial'/'tables'; RES.mkdir(parents=True,exist_ok=True)
grid=gpd.read_file(ROOT/'data'/'processed'/'demand'/'grid_250m_20261204_v1.gpkg').to_crs(5179)
grid['grid_id']=grid.grid_id.astype(str)
acc=pd.read_parquet(AN/'access_grid_time_20261204_v1.2_hourly.parquet')
acc['grid_id']=acc.grid_id.astype(str)
slices=[('wd','wd',21),('wd','wd',23),('sun','sun',14),('sun','sun',21)]

# Summary statistics for both analysis variables, before spatial tests.
desc=[]
for day,weekday,hour in slices:
    a=acc[(acc.day_type==day)&(acc.weekday==weekday)&(acc.hour==hour)].set_index('grid_id').reindex(grid.grid_id)
    burden=(a.child_u18*(1-a.covered_15)).fillna(0).to_numpy(float)
    demand=a.child_u18.fillna(0).to_numpy(float)
    rate=np.divide(burden,demand,out=np.zeros_like(burden),where=demand>0)
    for name,v in [('gap_child15',burden),('gap_rate',rate)]:
        desc.append({'day_type':day,'hour':hour,'variable':name,'n':len(v),'mean':float(np.mean(v)),
          'sd':float(np.std(v,ddof=1)),'median':float(np.median(v)),'p90':float(np.quantile(v,.90)),
          'p95':float(np.quantile(v,.95)),'max':float(np.max(v)),'zero_pct':float(np.mean(v==0)*100)})
pd.DataFrame(desc).to_csv(RES/'spatial_descriptives_20261206_v2.csv',index=False,encoding='utf-8-sig')

# Family-wise BH corrections for the eight grid-level global tests and the 24 MAUP tests.
glob=RES/'spatial_global_lisa_20261206_v2.csv'
g=pd.read_csv(glob)
q_all=false_discovery_control(g['p_burden'].tolist()+g['p_gap_rate'].tolist(),method='bh')
g['q_bh_all8_burden']=q_all[:len(g)]
g['q_bh_all8_gap_rate']=q_all[len(g):]
# Also keep distinct named q columns, one for each variable family.
g['q_bh_burden_4slices']=false_discovery_control(g.p_burden.to_numpy(),method='bh')
g['q_bh_gap_rate_4slices']=false_discovery_control(g.p_gap_rate.to_numpy(),method='bh')
g.to_csv(RES/'spatial_global_lisa_20261206_v2.csv',index=False,encoding='utf-8-sig')

m=pd.read_csv(RES/'spatial_maup_20261206_v2.csv')
q_maup_all=false_discovery_control(m.p_burden.tolist()+m.p_gap_rate.tolist(),method='bh')
m['q_bh_all24_burden']=q_maup_all[:len(m)]
m['q_bh_all24_gap_rate']=q_maup_all[len(m):]
m['q_bh_burden_12tests']=false_discovery_control(m.p_burden.to_numpy(),method='bh')
m['q_bh_gap_rate_12tests']=false_discovery_control(m.p_gap_rate.to_numpy(),method='bh')
m.to_csv(RES/'spatial_maup_20261206_v2.csv',index=False,encoding='utf-8-sig')

# Spatial weights sensitivity: prespecified Queen contiguity + island fallback vs KNN-8.
qw=Queen.from_dataframe(grid,ids=grid.grid_id.tolist(),use_index=False)
islands=list(qw.islands)
if islands:
    fallback=KNN.from_dataframe(grid,k=1,ids=grid.grid_id.tolist())
    for i in islands:
        for j in fallback.neighbors[i]:
            if j not in qw.neighbors[i]:
                qw.neighbors[i].append(j); qw.weights[i].append(1.0)
            if i not in qw.neighbors[j]:
                qw.neighbors[j].append(i); qw.weights[j].append(1.0)
qw.transform='r'
kw=KNN.from_dataframe(grid,k=8,ids=grid.grid_id.tolist()).symmetrize(); kw.transform='r'
sens=[]
for day,weekday,hour in slices:
    a=acc[(acc.day_type==day)&(acc.weekday==weekday)&(acc.hour==hour)].set_index('grid_id').reindex(grid.grid_id)
    b=(a.child_u18*(1-a.covered_15)).fillna(0).to_numpy(float)
    d=a.child_u18.fillna(0).to_numpy(float)
    rate=np.divide(b,d,out=np.zeros_like(b),where=d>0)
    for metric,vals in [('gap_child15',b),('gap_rate',rate)]:
        for wname,w in [('queen_island_knn1',qw),('symmetric_knn8',kw)]:
            np.random.seed(20261206)
            mi=Moran(vals,w,permutations=999,two_tailed=True)
            sens.append({'day_type':day,'hour':hour,'variable':metric,'weights':wname,
              'n_units':len(vals),'n_islands_before_fallback':len(islands) if wname=='queen_island_knn1' else 0,
              'n_components':int(w.n_components),'mean_neighbors':float(np.mean(list(w.cardinalities.values()))),'moran_i':float(mi.I),
              'expected_i':float(mi.EI),'permutation_p':float(mi.p_sim),'permutations':999})
pd.DataFrame(sens).to_csv(RES/'spatial_weights_sensitivity_20261206_v2.csv',index=False,encoding='utf-8-sig')

# Conservative LISA sensitivity: control FDR across all four selected slices
# (34,248 local tests), in addition to the primary per-slice BH correction.
gpkg=RES/'spatial_lisa_grid_20261206_v2.gpkg'
lisa=gpd.read_file(gpkg)
lisa['p_fdr_bh_all4']=false_discovery_control(lisa.p_sim.to_numpy(),method='bh')
lisa['p_fdr_by_all4']=false_discovery_control(lisa.p_sim.to_numpy(),method='by')
all4=[]
for day,weekday,hour in slices:
    sel=lisa[(lisa.day_type==day)&(lisa.hour==hour)].copy()
    a=acc[(acc.day_type==day)&(acc.weekday==weekday)&(acc.hour==hour)].set_index('grid_id').reindex(grid.grid_id)
    vals=(a.child_u18*(1-a.covered_15)).fillna(0).to_numpy(float)
    z=(vals-vals.mean())/vals.std(ddof=0)
    lag=np.asarray(qw.sparse@z).ravel()
    quad=np.where((z>=0)&(lag>=0),'HH',np.where((z<0)&(lag<0),'LL',np.where((z>=0)&(lag<0),'HL','LH')))
    qmap=sel.set_index('grid_id').p_fdr_bh_all4
    qvals=np.array([qmap.loc[i] for i in grid.grid_id])
    cluster=np.where(qvals<.05,quad,'Not significant')
    lisa.loc[(lisa.day_type==day)&(lisa.hour==hour),'cluster_all4']=cluster
    all4.append({'day_type':day,'hour':hour,'n_grid_tests_all4':len(lisa),
      'n_lisa_fdr05_all4':int((qvals<.05).sum()),'n_HH_fdr05_all4':int((cluster=='HH').sum()),
      'n_LL_fdr05_all4':int((cluster=='LL').sum()),'n_HL_fdr05_all4':int((cluster=='HL').sum()),
      'n_LH_fdr05_all4':int((cluster=='LH').sum()),
      'n_lisa_fdr05_by_all4':int(((lisa.loc[(lisa.day_type==day)&(lisa.hour==hour),'p_fdr_by_all4'])<.05).sum())})
lisa.to_file(gpkg,driver='GPKG',mode='w')
pd.DataFrame(all4).to_csv(RES/'spatial_lisa_joint_fdr_20261206_v2.csv',index=False,encoding='utf-8-sig')
print('Created supplementary spatial diagnostics in',RES)
