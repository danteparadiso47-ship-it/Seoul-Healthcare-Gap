from pathlib import Path
import numpy as np
import pandas as pd
import geopandas as gpd

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'data'/'processed'/'demand'
raw_path=OUT/'demand_grid_20261204_v1.parquet'
sens_path=OUT/'demand_sensitivity_allage_20261204_v1.parquet'
grid_path=OUT/'grid_250m_20261204_v1.gpkg'
raw=pd.read_parquet(raw_path)
sens=pd.read_parquet(sens_path)
grid=gpd.read_file(grid_path)[['grid_id','cx','cy','gu_cd','adm_cd']]
keycols=['day_type','weekday','hour']
age_cols=[f'age_{a}' for a in range(20)]

# The raw v1 file keeps missing cells as NaN. The alternative fills only those cells.
def gapfill(frame, value_cols, raw_age=False):
    d=frame.merge(grid,on='grid_id',how='left',validate='many_to_one').sort_values(['day_type','weekday','grid_id','hour']).reset_index(drop=True)
    original_missing=d[value_cols].isna().any(axis=1)
    original_all_missing=d[value_cols].isna().all(axis=1)
    # First use the same cell's adjacent hours within the same day type and, for weekdays, same weekday.
    group_cols=['day_type','weekday','grid_id']
    interp_groups=d.groupby(group_cols,dropna=False,sort=False)
    needed=d.loc[original_missing].groupby(group_cols,dropna=False,sort=False).groups
    for group_key,missing_idx in needed.items():
        sub=interp_groups.get_group(group_key).set_index('hour')[value_cols].sort_index()
        interp=sub.interpolate(limit_direction='both')
        hours=d.loc[list(missing_idx),'hour'].to_numpy()
        estimate=interp.reindex(hours)
        for col in value_cols:
            use_idx=[i for i in missing_idx if pd.isna(d.at[i,col])]
            if use_idx:
                values=estimate.loc[d.loc[use_idx,'hour'].to_numpy(),col].to_numpy()
                valid=~pd.isna(values)
                d.loc[np.asarray(use_idx)[valid],col]=values[valid]
    methods=pd.Series('none',index=d.index,dtype='object')
    temporal=original_missing & d[value_cols].notna().all(axis=1)
    methods.loc[temporal]='same_grid_adjacent_hour'
    # Remaining gaps use inverse-distance weighted values from up to five observed cells
    # in the same representative SGIS dong and exact day-type/hour slice.
    remaining=d[value_cols].isna().any(axis=1)
    keys=['day_type','weekday','hour']
    donor_groups={k:g for k,g in d.loc[d[value_cols].notna().all(axis=1)].groupby(keys,dropna=False,sort=False)}
    for key,idx in d.loc[remaining].groupby(keys,dropna=False,sort=False).groups.items():
        dt,wd,hr=key
        donors=donor_groups.get(key,d.iloc[0:0])
        for target_idx in idx:
            target=d.loc[target_idx]
            same=donors.loc[donors.adm_cd.eq(target.adm_cd)]
            method='same_sgis_dong_nearest'
            if same.empty:
                same=donors.loc[donors.gu_cd.eq(target.gu_cd)]
                method='same_gu_nearest'
            if same.empty:
                same=donors
                method='same_time_city_nearest'
            if same.empty:
                continue
            dist=np.hypot(same.cx.to_numpy()-target.cx,same.cy.to_numpy()-target.cy)
            take=np.argsort(dist)[:min(5,len(same))]
            chosen=same.iloc[take]
            dd=np.maximum(dist[take],125.0)
            weights=1.0/(dd**2); weights=weights/weights.sum()
            for col in value_cols:
                if pd.isna(d.at[target_idx,col]):
                    d.at[target_idx,col]=float(np.dot(chosen[col].to_numpy(dtype=float),weights))
            methods.at[target_idx]=method
    # Last-resort fallback is an explicitly flagged same-time median, never zero.
    remaining=d[value_cols].isna().any(axis=1)
    for col in value_cols:
        if not d[col].isna().any(): continue
        med=d.groupby(keycols,dropna=False)[col].transform('median')
        use=d[col].isna()&med.notna()
        d.loc[use,col]=med.loc[use]
        methods.loc[use]='same_time_median_fallback'
    remaining=d[value_cols].isna().any(axis=1)
    if remaining.any():
        raise RuntimeError(f'Unresolved gaps after fallback: {int(remaining.sum())} rows')
    # Preserve the original citywide total for each age and each time slice.
    target=frame.groupby(keycols,dropna=False)[value_cols].sum(min_count=1)
    current=d.groupby(keycols,dropna=False)[value_cols].sum()
    factors=target/current
    scales=np.abs(factors.to_numpy()-1.0).ravel().tolist()
    row_keys=pd.MultiIndex.from_frame(d[keycols])
    for col in value_cols:
        d[col]=d[col].to_numpy()*factors[col].reindex(row_keys).to_numpy()
    # Return source grid rows only, with provenance fields.
    expected={('wd','mon'):4,('wd','tue'):4,('wd','wed'):4,('wd','thu'):5,('wd','fri'):4,('sat',''):4,('sun',''):4,('hol',''):3}
    d['expected_days']=[expected.get((a,b),np.nan) for a,b in zip(d.day_type,d.weekday)]
    d['partial_obs_flag']=(d.n_obs_days.gt(0)&d.n_obs_days.lt(d.expected_days)).astype('int8')
    source_default=d.get('masked_cnt',pd.Series(0,index=d.index)).fillna(0).gt(0) | d.get('missing_cnt',pd.Series(0,index=d.index)).fillna(0).gt(0)
    methods.loc[methods.eq('none')&source_default]='source_default_1_5'
    d['imputation_flag']=methods.ne('none').astype('int8')
    d['imputation_method']=methods
    # Original '*' / blank defaults are retained and identified in the existing counts.
    if raw_age:
        d['child_u18']=d[[f'age_{a}' for a in range(19)]].sum(axis=1)
        d['child_u6']=d[[f'age_{a}' for a in range(6)]].sum(axis=1)
        d['pop_0_9']=d[[f'age_{a}' for a in range(10)]].sum(axis=1)
        d['pop_10_14']=d[[f'age_{a}' for a in range(10,15)]].sum(axis=1)
        d['pop_15_18']=d[[f'age_{a}' for a in range(15,19)]].sum(axis=1)
        d['pop_15_19']=d[[f'age_{a}' for a in range(15,20)]].sum(axis=1)
        d['r_0_5']=d[[f'age_{a}' for a in range(6)]].sum(axis=1)/d.child_u18.replace(0,np.nan)
        d['r_15_18']=d[[f'age_{a}' for a in range(15,19)]].sum(axis=1)/d.child_u18.replace(0,np.nan)
    d=d.drop(columns=['cx','cy','gu_cd','adm_cd','expected_days'])
    return d,methods.value_counts().to_dict(),max(scales,default=0.0)

filled,methods,age_scale=gapfill(raw,age_cols,raw_age=True)
filled.to_parquet(OUT/'demand_grid_20261204_v2.parquet',index=False)
sens_filled,smethods,sens_scale=gapfill(sens,['child_u18_allage_sens'],raw_age=False)
sens_filled.to_parquet(OUT/'demand_sensitivity_allage_20261204_v2.parquet',index=False)

n_imputed=int(raw.n_obs_days.eq(0).sum())
report=(f'raw_rows={len(raw)}\nfilled_rows={len(filled)}\nraw_n_obs_zero={n_imputed}\nfilled_age_nulls={int(filled[age_cols].isna().sum().sum())}\nfilled_u18_nulls={int(filled.child_u18.isna().sum())}\nfilled_sensitivity_nulls={int(sens_filled.child_u18_allage_sens.isna().sum())}\nimputation_method_counts={methods}\nsensitivity_method_counts={smethods}\nmax_age_total_rescale_abs_fraction={age_scale:.12g}\nmax_sensitivity_total_rescale_abs_fraction={sens_scale:.12g}\n')
(OUT/'gapfill_summary.txt').write_text(report,encoding='utf-8')
print(report)
