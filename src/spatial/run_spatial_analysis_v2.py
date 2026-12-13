from pathlib import Path
import json
import numpy as np, pandas as pd, geopandas as gpd, matplotlib.pyplot as plt
from matplotlib import font_manager
from libpysal.weights import Queen, KNN, W
from esda.moran import Moran, Moran_Local
from scipy.stats import false_discovery_control

ROOT=Path(__file__).resolve().parents[2]
# Use portable defaults so the pipeline also runs outside Windows.
plt.rcParams['font.family']='DejaVu Sans'
plt.rcParams['axes.unicode_minus']=False
AN=ROOT/'data'/'processed'/'analysis'/'v1.2_hourly'
RES=ROOT/'results'/'spatial'/'tables'; FIG=ROOT/'results'/'spatial'/'figures'
RES.mkdir(parents=True,exist_ok=True); FIG.mkdir(parents=True,exist_ok=True)
def one(folder,pattern): return next(folder.glob(pattern))

grid=gpd.read_file(ROOT/'data'/'processed'/'demand'/'grid_250m_20261204_v1.gpkg').to_crs(5179)
grid['grid_id']=grid.grid_id.astype(str)
acc=pd.read_parquet(AN/'access_grid_time_20261204_v1.2_hourly.parquet')
acc['grid_id']=acc.grid_id.astype(str);acc['gap_child15']=acc.child_u18*(1-acc.covered_15)
key_slices=[('wd','wd',21),('wd','wd',23),('sun','sun',14),('sun','sun',21)]
w=Queen.from_dataframe(grid,ids=grid.grid_id.tolist(),use_index=False);n_islands=len(w.islands)
if w.islands:
    fallback=KNN.from_dataframe(grid,k=1,ids=grid.grid_id.tolist())
    # Add nearest-neighbour fallback edges in both directions so the
    # contiguity graph remains symmetric instead of creating one-way links.
    for i in list(w.islands):
        for j in fallback.neighbors[i]:
            if j not in w.neighbors[i]:
                w.neighbors[i].append(j); w.weights[i].append(1.0)
            if i not in w.neighbors[j]:
                w.neighbors[j].append(i); w.weights[j].append(1.0)
w.transform='r'
weights_components_after_fallback=int(w.n_components)
spatial_rows=[];lisa_frames=[]
for day,weekday,hour in key_slices:
    s=acc[(acc.day_type==day)&(acc.weekday==weekday)&(acc.hour==hour)].set_index('grid_id').reindex(grid.grid_id)
    burden=s.gap_child15.fillna(0).to_numpy(float);demand=s.child_u18.fillna(0).to_numpy(float)
    rate=np.divide(burden,demand,out=np.zeros_like(burden),where=demand>0)
    np.random.seed(20261205);mi=Moran(burden,w,permutations=999,two_tailed=True)
    np.random.seed(20261205);mr=Moran(rate,w,permutations=999,two_tailed=True)
    li=Moran_Local(burden,w,permutations=4999,seed=20261205,n_jobs=-1)
    q=false_discovery_control(li.p_sim,method='bh');z=(burden-burden.mean())/burden.std(ddof=0);lag=np.asarray(w.sparse@z).ravel()
    quad=np.where((z>=0)&(lag>=0),'HH',np.where((z<0)&(lag<0),'LL',np.where((z>=0)&(lag<0),'HL','LH')))
    cluster=np.where(q<.05,quad,'Not significant')
    spatial_rows.append({'day_type':day,'weekday':weekday,'hour':hour,'n_grids':len(burden),'global_moran_i_burden':float(mi.I),'p_burden':float(mi.p_sim),'global_moran_i_gap_rate':float(mr.I),'p_gap_rate':float(mr.p_sim),'expected_i':float(mi.EI),'mean_gap_children_grid':float(burden.mean()),'gap_children_total':float(burden.sum()),'n_lisa_fdr05':int((q<.05).sum()),'n_HH_fdr05':int((cluster=='HH').sum()),'n_LL_fdr05':int((cluster=='LL').sum()),'n_HL_fdr05':int((cluster=='HL').sum()),'n_LH_fdr05':int((cluster=='LH').sum()),'islands_knn_fallback':n_islands,'weights_components_after_fallback':weights_components_after_fallback})
    frame=grid[['grid_id','geometry']].copy();frame['gap_child15']=burden;frame['local_i']=li.Is;frame['p_sim']=li.p_sim;frame['p_fdr_bh']=q;frame['cluster']=cluster;frame['day_type']=day;frame['hour']=hour;lisa_frames.append(frame)
    fig,ax=plt.subplots(figsize=(8,8));frame.plot(column='cluster',categorical=True,legend=True,ax=ax,linewidth=0,cmap='Set1');ax.set_title(f'LISA 아동 공백 15분, {day} {hour:02d}시 (BH q<.05)');ax.set_axis_off();fig.tight_layout();fig.savefig(FIG/f'lisa_{day}{hour:02d}_20261206_v2.png',dpi=180);plt.close(fig)
pd.DataFrame(spatial_rows).to_csv(RES/'spatial_global_lisa_20261206_v2.csv',index=False,encoding='utf-8-sig')
gpd.GeoDataFrame(pd.concat(lisa_frames,ignore_index=True),geometry='geometry',crs=grid.crs).to_file(RES/'spatial_lisa_grid_20261206_v2.gpkg',driver='GPKG')

xw=pd.read_csv(ROOT/'data'/'processed'/'demand'/'grid_adm_xwalk_20261204_v1.csv',dtype={'grid_id':str,'adm_cd':str,'adm_nm':str});xw['grid_id']=xw.grid_id.astype(str)
maup=[]
for day,weekday,hour in key_slices:
    s=acc[(acc.day_type==day)&(acc.weekday==weekday)&(acc.hour==hour)][['grid_id','child_u18','covered_15']].copy();s['grid_id']=s.grid_id.astype(str);s['gap_child15']=s.child_u18*(1-s.covered_15)
    g=grid.merge(s[['grid_id','gap_child15','child_u18']],on='grid_id',how='left').fillna({'gap_child15':0,'child_u18':0})
    g['gap_rate']=np.divide(g.gap_child15,g.child_u18,out=np.zeros(len(g)),where=g.child_u18.to_numpy()>0)
    np.random.seed(20261205);mi=Moran(g.gap_child15.to_numpy(),w,permutations=999,two_tailed=True)
    np.random.seed(20261205);mr=Moran(g.gap_rate.to_numpy(),w,permutations=999,two_tailed=True)
    maup.append({'day_type':day,'hour':hour,'unit':'250m_grid','n_units':len(g),'moran_burden':mi.I,'expected_i_burden':mi.EI,'p_burden':mi.p_sim,'moran_gap_rate':mr.I,'expected_i_gap_rate':mr.EI,'p_gap_rate':mr.p_sim,'total_gap_child_equiv':g.gap_child15.sum()})
    gx=xw.merge(s[['grid_id','gap_child15','child_u18']],on='grid_id',how='left')
    gx['share_norm']=gx.area_share/gx.groupby('grid_id').area_share.transform('sum')
    gx['gap_alloc']=gx.gap_child15.fillna(0)*gx.share_norm;gx['demand_alloc']=gx.child_u18.fillna(0)*gx.share_norm
    adm=gx.groupby(['adm_cd','adm_nm'],as_index=False).agg(gap_alloc=('gap_alloc','sum'),demand_alloc=('demand_alloc','sum'))
    adm['gap_rate']=np.divide(adm.gap_alloc,adm.demand_alloc,out=np.zeros(len(adm)),where=adm.demand_alloc.to_numpy()>0)
    grid_to_adm=gx.groupby('grid_id').adm_cd.apply(set).to_dict();adm_ids=sorted(adm.adm_cd.astype(str));neighbors={a:set() for a in adm_ids}
    for gid,adj in w.neighbors.items():
        for ngid in adj:
            for aa in grid_to_adm.get(str(gid),set()):
                for bb in grid_to_adm.get(str(ngid),set()):
                    if aa!=bb: neighbors[str(aa)].add(str(bb));neighbors[str(bb)].add(str(aa))
    wa=W({a:sorted(v) for a,v in neighbors.items()},id_order=adm_ids);wa.transform='r';adm=adm.set_index('adm_cd').reindex(adm_ids)
    np.random.seed(20261205);mia=Moran(adm.gap_alloc.to_numpy(),wa,permutations=999,two_tailed=True)
    np.random.seed(20261205);mir=Moran(adm.gap_rate.to_numpy(),wa,permutations=999,two_tailed=True)
    maup.append({'day_type':day,'hour':hour,'unit':'administrative_dong','n_units':len(adm),'moran_burden':mia.I,'expected_i_burden':mia.EI,'p_burden':mia.p_sim,'moran_gap_rate':mir.I,'expected_i_gap_rate':mir.EI,'p_gap_rate':mir.p_sim,'total_gap_child_equiv':adm.gap_alloc.sum()})
    gg=g.copy();gg['gu_gap']=gg.gap_child15;gu=gg.dissolve(by='gu_cd',as_index=False,aggfunc={'gu_gap':'sum','child_u18':'sum'})
    gu['gu_rate']=np.divide(gu.gu_gap,gu.child_u18,out=np.zeros(len(gu)),where=gu.child_u18.to_numpy()>0)
    wg=Queen.from_dataframe(gu,ids=gu.gu_cd.tolist(),use_index=False);wg.transform='r'
    np.random.seed(20261205);mig=Moran(gu.gu_gap.to_numpy(),wg,permutations=999,two_tailed=True)
    np.random.seed(20261205);migr=Moran(gu.gu_rate.to_numpy(),wg,permutations=999,two_tailed=True)
    maup.append({'day_type':day,'hour':hour,'unit':'gu','n_units':len(gu),'moran_burden':mig.I,'expected_i_burden':mig.EI,'p_burden':mig.p_sim,'moran_gap_rate':migr.I,'expected_i_gap_rate':migr.EI,'p_gap_rate':migr.p_sim,'total_gap_child_equiv':gu.gu_gap.sum()})
pd.DataFrame(maup).to_csv(RES/'spatial_maup_20261206_v2.csv',index=False,encoding='utf-8-sig')
metadata={'grid_crs':str(grid.crs),'key_slices':[{'day_type':d,'weekday':wd,'hour':h} for d,wd,h in key_slices],'weights':'Queen contiguity, row standardized; island grids connect to nearest grid in both directions','island_count_before_fallback':n_islands,'components_after_fallback':weights_components_after_fallback,'global_permutations':999,'lisa_permutations':4999,'lisa_correction':'Benjamini-Hochberg FDR q<0.05 within each time slice across 8,562 grids','maup_units':['250m_grid','administrative_dong','gu'],'note':'Dong adjacency inferred from queen-adjacent grids linked by SGIS xwalk; area shares normalized within each grid.'}
(RES/'spatial_analysis_metadata_20261206_v2.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2),encoding='utf-8')
print('Spatial analysis outputs written to',RES)
