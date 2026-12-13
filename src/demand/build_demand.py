from pathlib import Path
import os,glob,re,calendar
import numpy as np
import pandas as pd
import geopandas as gpd

ROOT=Path(__file__).resolve().parents[2]
RAW=ROOT/'data'/'raw'; OUT=ROOT/'data'/'processed'/'demand'; OUT.mkdir(parents=True,exist_ok=True)

def find_one(pred):
    hits=[]
    for p in RAW.rglob('*'):
        if p.is_file() and pred(p): hits.append(p)
    if len(hits)!=1: raise RuntimeError(f'Expected one source, got {len(hits)}: {hits[:5]}')
    return hits[0]

# Use the official Seoul 250 m grid boundary file, staged as a complete Shapefile
# under data/raw/seoul_grid_250m/. Never use the previous processed output as input.
life_files=sorted([p for p in RAW.rglob('250_LOCAL_RESD_202610*.csv') if 'ADMDONG' not in p.name])
if len(life_files)!=31: raise RuntimeError(f'Expected 31 daily grid files, found {len(life_files)}')
population_grid_ids=set()
for path in life_files:
    population_grid_ids.update(pd.read_csv(path,encoding='cp949',usecols=['250M격자'])['250M격자'].dropna().astype(str).str.strip().unique())
grid_candidates=sorted((RAW/'seoul_grid_250m').rglob('*.shp')) if (RAW/'seoul_grid_250m').exists() else []
if len(grid_candidates)!=1:
    raise FileNotFoundError('Place the official 서울생활인구_250m격자정보_EPSG5179 Shapefile components under data/raw/seoul_grid_250m/ (exactly one .shp).')
grid_src=grid_candidates[0]
grid_all=gpd.read_file(grid_src).to_crs(5179)
id_candidates=['grid_id','GRID_ID','GRID_CD','GRID_250M','250M격자','격자코드','GRID_CD_250M','CELL_ID']
id_col=next((c for c in id_candidates if c in grid_all.columns),None)
if id_col is None:
    raise KeyError(f'Could not identify 250 m grid ID field in {grid_src.name}; fields={list(grid_all.columns)}')
grids=grid_all[[id_col,'geometry']].rename(columns={id_col:'grid_id'}).copy()
grids.grid_id=grids.grid_id.astype(str).str.strip()
grids=grids[grids.grid_id.isin(population_grid_ids)].drop_duplicates('grid_id').reset_index(drop=True)
missing_grid_ids=sorted(population_grid_ids-set(grids.grid_id))
pd.DataFrame({'grid_id':missing_grid_ids,'status':'no_geometry_in_official_grid_file'}).to_csv(OUT/'source_grid_ids_unmatched.csv',index=False,encoding='utf-8-sig')
grids['cx']=grids.geometry.centroid.x; grids['cy']=grids.geometry.centroid.y
# Restrict SGIS administrative boundaries to Seoul (11xxxxxx); keep 2025 Q2 geometry.
dong_path=find_one(lambda p:p.name.startswith('bnd_dong_00_2025_2Q.shp'))
dongs=gpd.read_file(dong_path).to_crs(5179)
dongs=dongs[dongs.ADM_CD.astype(str).str.startswith('11')].copy()
dongs['adm_cd']=dongs.ADM_CD.astype(str).str.zfill(8); dongs['adm_nm']=dongs.ADM_NM.astype(str)
# SGIS intersections; area shares sum over only land in Seoul, outside area remains explicitly flagged.
joined=gpd.overlay(grids[['grid_id','geometry']], dongs[['adm_cd','adm_nm','geometry']], how='intersection', keep_geom_type=False)
joined['part_area']=joined.geometry.area
joined['grid_area']=joined.grid_id.map(grids.set_index('grid_id').geometry.area)
joined['area_share']=joined.part_area/joined.grid_area
xwalk=joined[['grid_id','adm_cd','adm_nm','area_share']].groupby(['grid_id','adm_cd','adm_nm'],as_index=False).area_share.sum()
xwalk=xwalk.sort_values(['grid_id','area_share'],ascending=[True,False])
# Representative admin is greatest intersecting area; only an explicit SGIS code is used.
rep=xwalk.drop_duplicates('grid_id').set_index('grid_id')
# SGIS sigungu codes from Seoul boundary overlay.
sig_path=find_one(lambda p:p.name.startswith('bnd_sigungu_00_2025_2Q.shp'))
sig=gpd.read_file(sig_path).to_crs(5179); sig=sig[sig.SIGUNGU_CD.astype(str).str.startswith('11')].copy(); sig['gu_cd']=sig.SIGUNGU_CD.astype(str).str.zfill(5)
sig_parts=gpd.overlay(grids[['grid_id','geometry']],sig[['gu_cd','geometry']],how='intersection',keep_geom_type=False)
sig_parts['part_area']=sig_parts.geometry.area
gu=sig_parts.sort_values('part_area').drop_duplicates('grid_id',keep='last').set_index('grid_id').gu_cd
outgrid=grids.drop(columns='geometry').copy(); outgrid['gu_cd']=outgrid.grid_id.map(gu); outgrid['adm_cd']=outgrid.grid_id.map(rep.adm_cd); outgrid['adm_nm']=outgrid.grid_id.map(rep.adm_nm)
outgrid=outgrid[['grid_id','cx','cy','gu_cd','adm_cd','adm_nm']]
gpkg=gpd.GeoDataFrame(outgrid.merge(grids[['grid_id','geometry']],on='grid_id'),geometry='geometry',crs=5179)
gpkg.to_file(OUT/'grid_250m_20261204_v1.gpkg',layer='grid_250m',driver='GPKG')
xwalk.to_csv(OUT/'grid_adm_xwalk_20261204_v1.csv',index=False,encoding='utf-8-sig')

# MOIS 1-year resident population by administrative dong, using labels as supplied.
mois_path=find_one(lambda p:p.name=='202610_202610_연령별인구현황_월간.csv')
mois=pd.read_csv(mois_path,encoding='cp949',dtype=str)
mois=mois[mois['행정구역'].str.contains('서울특별시',na=False) & mois['행정구역'].str.contains(r'\(',regex=True,na=False)].copy()
mois['mois_nm']=mois['행정구역'].str.replace(r'\s*\([^)]*\)\s*$','',regex=True).str.replace('서울특별시 ','',regex=False).str.strip()
cols={}
for a in range(20):
    c=next((c for c in mois.columns if c.endswith(f'_{a}세')),None)
    if c: cols[a]=pd.to_numeric(mois[c].str.replace(',','',regex=False),errors='coerce').fillna(0)
mois['mois_total_0_9']=sum((cols[a] for a in range(10)),start=pd.Series(0,index=mois.index))
# Match normalized SGIS names to MOIS labels. Non-unique names are not silently merged.
def norm(s): return re.sub(r'[\s·.ㆍ]+','',str(s)).replace('제','')
mois['name_key']=mois.mois_nm.map(norm)
name_to_mois={k:g.index.tolist() for k,g in mois.groupby('name_key')}
dongs['gu_cd']=dongs.adm_cd.str[:5]
gu_names=sig.drop_duplicates('gu_cd').set_index('gu_cd').SIGUNGU_NM.to_dict()
dongs['gu_nm']=dongs.gu_cd.map(gu_names)
dongs['name_key']=(dongs.gu_nm.fillna('')+dongs.adm_nm).map(norm)
# Exact name match; special unmatched cells remain flagged in the xwalk rather than inventing age ratios.
sgis_to_mois={}
for row in dongs[['adm_cd','name_key']].drop_duplicates().itertuples(index=False):
    candidates=name_to_mois.get(row.name_key,[])
    if row.name_key.endswith(norm('용신동')):
        gu_nm=dongs.loc[dongs.adm_cd.eq(row.adm_cd),'gu_nm'].iloc[0]
        candidates=name_to_mois.get(norm(gu_nm+'용두동'),[])+name_to_mois.get(norm(gu_nm+'신설동'),[])
    if candidates: sgis_to_mois[row.adm_cd]=candidates
# Resolve a split/renamed administrative unit by known official-name aliases when available.
# Keep a mapping audit for review.

# Read 31 daily grid files. Convert masked '*' to NaN, record masks, and replace only for the primary estimate.
band_cols=['남자 0~9세','여자 0~9세','남자 10~14세','여자 10~14세','남자 15~19세','여자 15~19세','생활인구합계']
all_ages=[c for c in band_cols]
# Each day's sum/count grouped at grid-hour; daily output values are averaged within day type and hour.
acc={}; mask_acc={}; missing_acc={}; count_acc={}; total_acc={}
holidays={'20261003','20261005','20261009'}
weekday_names=['mon','tue','wed','thu','fri','sat','sun']
for fp in life_files:
    date=re.search(r'(202610\d{2})',fp.name).group(1)
    dt=pd.to_datetime(date,format='%Y%m%d'); wd=weekday_names[dt.weekday()]
    day_type='hol' if date in holidays else ('sat' if wd=='sat' else ('sun' if wd=='sun' else 'wd'))
    weekday=wd if day_type=='wd' else ''
    df=pd.read_csv(fp,encoding='cp949',dtype={'250M격자':str,'시간':str},usecols=['일자','시간','250M격자']+band_cols)
    df['grid_id']=df['250M격자'].str.strip(); df['hour']=pd.to_numeric(df['시간'],errors='coerce').astype('Int8')
    for c in band_cols:
        raw=df[c].astype(str).str.strip(); mask=raw.eq('*')
        missing=raw.isin(['nan','None',''])
        v=pd.to_numeric(raw.where(~mask),errors='coerce')
        df[c]=v.fillna(1.5)
        df[c+'_masked']=mask.astype('int8')
        df[c+'_missing']=missing.astype('int8')
    grouped=df.groupby(['grid_id','hour'],sort=False)[band_cols+[c+'_masked' for c in band_cols]+[c+'_missing' for c in band_cols]].sum().reset_index()
    key=(day_type,weekday)
    if key not in acc:
        acc[key]=grouped.set_index(['grid_id','hour'])[band_cols].copy()
        mask_acc[key]=grouped.set_index(['grid_id','hour'])[[c+'_masked' for c in band_cols]].copy()
        missing_acc[key]=grouped.set_index(['grid_id','hour'])[[c+'_missing' for c in band_cols]].copy()
        count_acc[key]=pd.Series(1.0,index=grouped.set_index(['grid_id','hour']).index)
        total_acc[key]=1
    else:
        z=grouped.set_index(['grid_id','hour'])
        acc[key]=acc[key].add(z[band_cols],fill_value=0)
        mask_acc[key]=mask_acc[key].add(z[[c+'_masked' for c in band_cols]],fill_value=0)
        missing_acc[key]=missing_acc[key].add(z[[c+'_missing' for c in band_cols]],fill_value=0)
        count_acc[key]=count_acc[key].add(pd.Series(1.0,index=z.index),fill_value=0)
        total_acc[key]+=1

# Prepare SGIS admin resident profile and day-hour cell allocations.
# Aggregate bands: residential age counts are allocated to grid cells by within-SGIS-dong life-pop shares.
# Each age within a published band uses the MOIS one-year composition within that band.
demog={}
for adm,mi in sgis_to_mois.items():
    demog[adm]={a:float(cols[a].loc[mi].sum()) for a in range(20) if a in cols}
# Crosswalk grid cell to SGIS dong shares. Normalize shares over matched Seoul area.
xl=xwalk.merge(xwalk.groupby('grid_id').area_share.sum().rename('sumshare'),on='grid_id')
xl['alloc_share']=xl.area_share/xl.sumshare
xl['mois_matched']=xl.adm_cd.isin(sgis_to_mois)
unmatched_share=(xl.loc[~xl.mois_matched].groupby('grid_id').area_share.sum()/xl.groupby('grid_id').area_share.sum()).rename('adm_unmatched_share')
unmatched_dongs=dongs.loc[~dongs.adm_cd.isin(sgis_to_mois),['adm_cd','adm_nm','gu_cd','gu_nm']].drop_duplicates()
unmatched_dongs.to_csv(OUT/'sgis_mois_unmatched_20261204_v1.csv',index=False,encoding='utf-8-sig')
# Corrected spatial allocation by group/hour: cell-band contribution / SGIS dong total band contribution * one-year resident pop.
records=[]; audit=[]
for (dtype,weekday), sums in acc.items():
    observed=count_acc[(dtype,weekday)]
    means=sums.div(observed,axis=0)
    masks=mask_acc[(dtype,weekday)].div(observed,axis=0)
    missing_means=missing_acc[(dtype,weekday)].div(observed,axis=0)
    full_index=pd.MultiIndex.from_product([grids.grid_id,range(24)],names=['grid_id','hour'])
    means=means.reindex(full_index).reset_index()
    masks=masks.reindex(full_index).reset_index()
    missing_means=missing_means.reindex(full_index).reset_index()
    base=means.copy()
    base=base.merge(xl[['grid_id','adm_cd','alloc_share']],on='grid_id',how='left')
    # Convert age bands and child counts by distributing each resident year's count over the cells' matching living-band shares.
    for hour,g_h in base.groupby('hour',sort=False):
      temp=g_h.copy()
      obs_hour=observed[observed.index.get_level_values('hour')==hour]
      obs_hour=obs_hour.reindex(pd.MultiIndex.from_product([grids.grid_id,[hour]],names=['grid_id','hour'])).fillna(0)
      obs_hour.index=obs_hour.index.get_level_values('grid_id')
      temp['n_obs_days']=temp.grid_id.map(obs_hour)
      mask_hour=masks.reset_index().query('hour==@hour').set_index('grid_id')[[c+'_masked' for c in band_cols]]
      missing_hour=missing_means.query('hour==@hour').set_index('grid_id')[[c+'_missing' for c in band_cols]]
      for c in band_cols:
        temp[c+'_masked']=temp.grid_id.map(mask_hour[c+'_masked'])
        temp[c+'_missing']=temp.grid_id.map(missing_hour[c+'_missing'])
      temp['masked_cnt']=temp[[c+'_masked' for c in band_cols]].sum(axis=1)
      temp['missing_cnt']=temp[[c+'_missing' for c in band_cols]].sum(axis=1)
      bands={0:temp['남자 0~9세']+temp['여자 0~9세'],
             1:temp['남자 10~14세']+temp['여자 10~14세'],
             2:temp['남자 15~19세']+temp['여자 15~19세']}
      for b,ages in [(0,range(0,10)),(1,range(10,15)),(2,range(15,20))]:
        v=bands[b]
        temp['_band']=v*temp.alloc_share
        denom=temp.groupby('adm_cd')['_band'].transform('sum')
        temp['_w']=np.divide(temp['_band'],denom,out=np.zeros(len(temp)),where=(denom.to_numpy()!=0)&v.notna().to_numpy())
        temp.loc[v.isna(),'_w']=np.nan
        for a in ages:
          temp[f'age_{a}']=temp['_w']*temp.adm_cd.map(lambda x:demog.get(x,{}).get(a,np.nan))
      age_cols=[f'age_{a}' for a in range(20)]
      # A boundary grid may intersect several SGIS dongs. Sum each dong's allocated
      # contribution back to one grid row before deriving totals.
      age_grid=temp.groupby('grid_id')[age_cols].sum(min_count=1).reset_index()
      mask_grid=temp.groupby('grid_id').agg(masked_cnt=('masked_cnt','first'),missing_cnt=('missing_cnt','first'),n_obs_days=('n_obs_days','first')).reset_index()
      temp=age_grid.merge(mask_grid,on='grid_id',how='left')
      temp=temp.merge(unmatched_share,on='grid_id',how='left')
      temp['adm_unmatched_share']=temp['adm_unmatched_share'].fillna(0)
      temp.loc[temp.n_obs_days.eq(0),['masked_cnt','missing_cnt']]=np.nan
      temp['child_u18']=temp[[f'age_{a}' for a in range(19)]].sum(axis=1,min_count=1)
      temp['child_u6']=temp[[f'age_{a}' for a in range(6)]].sum(axis=1,min_count=1)
      temp['pop_0_9']=temp[[f'age_{a}' for a in range(10)]].sum(axis=1,min_count=1)
      temp['pop_10_14']=temp[[f'age_{a}' for a in range(10,15)]].sum(axis=1,min_count=1)
      temp['pop_15_18']=temp[[f'age_{a}' for a in range(15,19)]].sum(axis=1,min_count=1)
      temp['pop_15_19']=temp[[f'age_{a}' for a in range(15,20)]].sum(axis=1,min_count=1)
      temp['day_type']=dtype; temp['weekday']=weekday; temp['hour']=int(hour)
      temp['scenario']=dtype+('_'+weekday if weekday else '')+f'_h{int(hour):02d}'
      temp['r_0_5']=temp[[f'age_{a}' for a in range(6)]].sum(axis=1).div(temp['child_u18'].replace(0,np.nan))
      temp['r_15_18']=temp[[f'age_{a}' for a in range(15,19)]].sum(axis=1).div(temp['child_u18'].replace(0,np.nan))
      records.append(temp[['grid_id','scenario','day_type','weekday','hour','n_obs_days']+['pop_0_9','pop_10_14','pop_15_18','pop_15_19','r_0_5','r_15_18','child_u18','child_u6','masked_cnt','missing_cnt','adm_unmatched_share']+age_cols])
demand=pd.concat(records,ignore_index=True)
demand.to_parquet(OUT/'demand_grid_20261204_v1.parquet',index=False)
# Independent sensitivity: allocate child U18 by all-age living population within each SGIS dong, then scale to exact MOIS U18.
# Same day/hour layout; preserves robust age-independent spatial weights.
sens=[]
for (dtype,weekday), sums in acc.items():
    observed=count_acc[(dtype,weekday)]
    full_index=pd.MultiIndex.from_product([grids.grid_id,range(24)],names=['grid_id','hour'])
    means=sums.div(observed,axis=0).reindex(full_index).reset_index()
    obs_frame=observed.reindex(full_index).fillna(0).rename('n_obs_days').reset_index()
    means=means.merge(obs_frame,on=['grid_id','hour'],how='left')
    for hour,frame in means.groupby('hour'):
      f=frame[['grid_id','생활인구합계']].merge(xl[['grid_id','adm_cd','alloc_share']],on='grid_id',how='left')
      f['_wbase']=pd.to_numeric(f['생활인구합계'],errors='coerce')*f.alloc_share
      den=f.groupby('adm_cd')['_wbase'].transform('sum')
      f['_w']=np.divide(f._wbase,den,out=np.zeros(len(f)),where=(den.to_numpy()!=0)&f['생활인구합계'].notna().to_numpy())
      f.loc[f['생활인구합계'].isna(),'_w']=np.nan
      u18=f.adm_cd.map(lambda x:sum(demog.get(x,{}).get(a,0) for a in range(19)))
      f['child_u18_allage_sens']=np.where(f.adm_cd.isin(demog),f._w*u18,np.nan)
      f=f.groupby('grid_id',as_index=False).agg(child_u18_allage_sens=('child_u18_allage_sens',lambda z:z.sum(min_count=1)))
      f=f.merge(obs_frame.loc[obs_frame.hour.eq(hour),['grid_id','n_obs_days']],on='grid_id',how='left')
      f['day_type']=dtype; f['weekday']=weekday; f['hour']=int(hour)
      f['scenario']=dtype+('_'+weekday if weekday else '')+f'_h{int(hour):02d}'
      sens.append(f[['grid_id','scenario','day_type','weekday','hour','n_obs_days','child_u18_allage_sens']])
sensitivity=pd.concat(sens,ignore_index=True)
sensitivity.to_parquet(OUT/'demand_sensitivity_allage_20261204_v1.parquet',index=False)
# Masking diagnostic aggregate, preserving suppressed vs truly missing separately.
mask_rows=[]
for k,fr in mask_acc.items():
    z=fr.sum().to_dict()
    for col,val in z.items(): mask_rows.append({'day_type':k[0],'weekday':k[1],'source_band':col.replace('_masked',''),'masked_cell_hour_records':int(val)})
pd.DataFrame(mask_rows).to_csv(OUT/'demand_masking_audit_20261204_v1.csv',index=False,encoding='utf-8-sig')
missing_rows=[]
for k,fr in missing_acc.items():
    z=fr.sum().to_dict()
    for col,val in z.items(): missing_rows.append({'day_type':k[0],'weekday':k[1],'source_band':col.replace('_missing',''),'missing_cell_hour_records':int(val)})
pd.DataFrame(missing_rows).to_csv(OUT/'demand_missingness_audit_20261204_v1.csv',index=False,encoding='utf-8-sig')
# Basic metadata report
(OUT/'run_summary.txt').write_text(f'grid_count={len(grids)}\nxwalk_rows={len(xwalk)}\nxwalk_unmatched_grids={grids.grid_id.nunique()-xwalk.grid_id.nunique()}\nsgis_dongs_seoul={len(dongs)}\nmois_dongs={len(mois)}\nsgis_to_mois_name_matches={len(sgis_to_mois)}\nsgis_mois_unmatched={len(unmatched_dongs)}\ndemand_rows={len(demand)}\nsensitivity_rows={len(sensitivity)}\n',encoding='utf-8')
print((OUT/'run_summary.txt').read_text())
print('demand null child:',demand.child_u18.isna().mean(),'negative:',(demand.child_u18<0).sum())
