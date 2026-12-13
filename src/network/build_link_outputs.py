#!/usr/bin/python3
import csv, json, math, re, sys, time, os, subprocess, fnmatch
from collections import defaultdict
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from osgeo import ogr
from pyproj import Transformer
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parents[1]
UP = ROOT / 'data' / 'raw'
WORK = ROOT / 'data' / 'interim' / 'network'
OUT = ROOT / 'data' / 'processed' / 'network'
SPEED_PROFILE = ROOT / 'data' / 'interim' / 'network' / 'topis_speed_profile_hourly.json'
OUT.mkdir(parents=True, exist_ok=True)
WORK.mkdir(parents=True, exist_ok=True)
TR = Transformer.from_crs(4326, 5179, always_xy=True)
LOG = open(WORK / 'build.log', 'w', buffering=1)

def log(s):
    print(s, flush=True); LOG.write(s + '\n')

class ParquetRowWriter:
    """Write route rows incrementally so large OD tables stay out of memory."""
    def __init__(self, path, columns, batch_size=65536):
        self.path = Path(path)
        self.columns = columns
        self.batch_size = batch_size
        self.rows = []
        self.schema = pa.schema([
            (name, pa.string() if name in {'grid_id', 'hpid', 'ph_id', 'time_band'}
            else pa.int64() if name in {'snap_relaxed', 'hour', 'snap_limit_m'}
             else pa.float64())
            for name in columns
        ])
        self.writer = pq.ParquetWriter(str(self.path), self.schema, compression='zstd')

    def write(self, row):
        self.rows.append(row)
        if len(self.rows) >= self.batch_size:
            self.flush()

    def flush(self):
        if not self.rows:
            return
        arrays = [pa.array([row[i] for row in self.rows], type=self.schema.field(i).type)
                  for i in range(len(self.columns))]
        self.writer.write_table(pa.Table.from_arrays(arrays, schema=self.schema))
        self.rows.clear()

    def close(self):
        self.flush()
        self.writer.close()

def find(pattern):
    roots = [ROOT / 'data' / 'processed' / 'supply', ROOT / 'data' / 'processed' / 'demand', UP]
    xs = sorted(p for base in roots if base.exists() for p in base.rglob('*')
                if p.is_file() and fnmatch.fnmatch(p.name.casefold(), pattern.casefold()))
    if not xs: raise FileNotFoundError(pattern)
    return xs[0]

def gpkg_rows(path, layer_name):
    ds = ogr.Open(str(path), 0)
    if ds is None: raise RuntimeError(f'Cannot open {path}')
    layer = ds.GetLayerByName(layer_name) or ds.GetLayer(0)
    for f in layer:
        yield f
    ds = None

def pointset(path, layer, id_field, extra_fields=()):
    ids, xy, attrs = [], [], []
    for f in gpkg_rows(path, layer):
        g = f.GetGeometryRef()
        ids.append(str(f.GetField(id_field)))
        if g.GetGeometryType() in (ogr.wkbPoint, ogr.wkbPoint25D):
            xy.append((g.GetX(), g.GetY()))
        else:
            # B's grid layer is polygonal; its stored cx/cy are the agreed center points.
            xy.append((float(f.GetField('cx')), float(f.GetField('cy'))))
        attrs.append({k: f.GetField(k) for k in extra_fields})
    return ids, np.asarray(xy, dtype=float), attrs

def parse_tags(s):
    if not s: return {}
    # OGR's OSM driver formats key/value tags as "key"=>"value".
    return dict(re.findall(r'"([^"\\]+)"\s*=>\s*"([^"\\]*)"', s))

def min_edge_csr(src, dst, weights, n):
    src = np.asarray(src, dtype=np.int64); dst = np.asarray(dst, dtype=np.int64)
    weights = np.asarray(weights, dtype=np.float64)
    if not len(src): raise RuntimeError('Network has no eligible edges')
    key = src * np.int64(n) + dst
    order = np.argsort(key, kind='stable')
    key = key[order]; weights = weights[order]
    starts = np.r_[0, np.flatnonzero(key[1:] != key[:-1]) + 1]
    vals = np.minimum.reduceat(weights, starts)
    keys = key[starts]
    rr = keys // n; cc = keys % n
    return coo_matrix((vals, (rr, cc)), shape=(n, n)).tocsr()

def get_demand():
    d = {}
    p = find('*demand_grid_20261204_v2.parquet')
    for batch in pq.ParquetFile(p).iter_batches(
        columns=['grid_id', 'pop_0_9', 'pop_10_14', 'pop_15_19'], batch_size=65536
    ):
        values = batch.to_pydict()
        for grid_id, p09, p1014, p1519 in zip(
            values['grid_id'], values['pop_0_9'], values['pop_10_14'], values['pop_15_19']
        ):
            vals = [float(x or 0) for x in (p09, p1014, p1519)]
            d[str(grid_id)] = vals[0] + vals[1] + .8 * vals[2]
    return d

def build_walk_graph():
    p = find('*도보 네트워크*.csv')
    nodes, links = {}, []
    with p.open(encoding='cp949', newline='') as f:
        r = csv.DictReader(f)
        for row in r:
            if row['노드링크 유형'] == 'NODE':
                m = re.search(r'POINT\(([-+0-9.eE]+)\s+([-+0-9.eE]+)\)', row['노드 WKT'])
                if m:
                    lon, lat = float(m.group(1)), float(m.group(2))
                    x,y = TR.transform(lon,lat)
                    nodes[str(row['노드 ID'])] = (x,y)
            elif row['노드링크 유형'] == 'LINK':
                try:
                    a,b = str(row['시작노드 ID']),str(row['종료노드 ID'])
                    length=float(row['링크 길이'])
                    if length>0: links.append((a,b,length))
                except (TypeError,ValueError): pass
    keys=list(nodes); idx={k:i for i,k in enumerate(keys)}
    xy=np.asarray([nodes[k] for k in keys],dtype=float)
    src=[];dst=[];w=[];missing=0
    for a,b,length in links:
        if a not in idx or b not in idx: missing+=1; continue
        u,v=idx[a],idx[b]
        # The supplied pedestrian network has no directionality field; assume both directions.
        src.extend((u,v));dst.extend((v,u));w.extend((length/80.0,length/80.0))
    graph=min_edge_csr(src,dst,w,len(keys))
    log(f'WALK_GRAPH nodes={len(keys)} links={len(links)} dangling_links={missing} directed_edges={graph.nnz}')
    return graph,xy

DRIVE_MAP = {
 'motorway':'도시고속도로','motorway_link':'도시고속도로','trunk':'도시고속도로','trunk_link':'도시고속도로',
 'primary':'주간선도로','primary_link':'주간선도로',
 'secondary':'보조간선도로','secondary_link':'보조간선도로','tertiary':'보조간선도로','tertiary_link':'보조간선도로',
 'residential':'기타도로','living_street':'기타도로','unclassified':'기타도로','service':'기타도로','road':'기타도로','busway':'기타도로'
}

def build_drive_graph():
    p=WORK/'osm_seoul.gpkg'; ds=ogr.Open(str(p),0)
    if ds is None: raise RuntimeError('Missing extracted OSM roadway layer')
    layer=ds.GetLayerByName('osm_roads')
    raw=[]; coords={}
    eligible=set(DRIVE_MAP)
    for f in layer:
        highway=f.GetField('highway')
        if highway not in eligible: continue
        tags=parse_tags(f.GetField('other_tags'))
        if tags.get('access') in ('no','private') or tags.get('motor_vehicle') in ('no','private') or tags.get('vehicle') in ('no','private'):
            continue
        geom=f.GetGeometryRef()
        if geom is None or geom.GetPointCount()<2: continue
        pts=geom.GetPoints()
        # OSM ways are split at mapped junction nodes. Keep full shape length but graph the way endpoints.
        length=0.0
        for i in range(1,len(pts)):
            length += math.hypot(pts[i][0]-pts[i-1][0],pts[i][1]-pts[i-1][1])
        if length<=0: continue
        a=(round(pts[0][0]*10),round(pts[0][1]*10));b=(round(pts[-1][0]*10),round(pts[-1][1]*10))
        coords[a]=(pts[0][0],pts[0][1]);coords[b]=(pts[-1][0],pts[-1][1])
        ow=tags.get('oneway','').lower();roundabout=tags.get('junction')=='roundabout'
        if ow in ('yes','true','1') or roundabout: dirs=[(a,b)]
        elif ow=='-1': dirs=[(b,a)]
        else: dirs=[(a,b),(b,a)]
        raw.append((a,b,length,DRIVE_MAP[highway],dirs))
    ds=None
    keys=list(coords);idx={k:i for i,k in enumerate(keys)}
    xy=np.asarray([coords[k] for k in keys],dtype=float)
    to_metric=Transformer.from_crs(5179,5179,always_xy=True)
    # Extracted OSM is projected in EPSG:5179.
    edge_src=[];edge_dst=[];edge_length=[];edge_class=[]
    class_names=['도시고속도로','주간선도로','보조간선도로','기타도로']; class_ix={x:i for i,x in enumerate(class_names)}
    for a,b,length,cl,dirs in raw:
        for u,v in dirs:
            edge_src.append(idx[u]);edge_dst.append(idx[v]);edge_length.append(length);edge_class.append(class_ix[cl])
    log(f'DRIVE_RAW nodes={len(keys)} ways={len(raw)} arcs={len(edge_src)}')
    prof=json.loads(SPEED_PROFILE.read_text(encoding='utf-8'))
    hourly=prof.get('speed_by_class',prof)
    groups={'night':range(0,6),'day':range(6,18),'evening':range(18,24)}
    speed={cl:{band:sum(float(hourly[cl][f'h{h:02d}']['mean_kmh'])*int(hourly[cl][f'h{h:02d}']['observations']) for h in hrs)/
                    sum(int(hourly[cl][f'h{h:02d}']['observations']) for h in hrs)
                    for band,hrs in groups.items()} for cl in class_names}
    out={}
    for band in ('day','evening','night'):
        kmh=np.asarray([speed[class_names[c]][band] for c in edge_class])
        # Stored OSM geometry is EPSG:5179, so segment lengths are already metres.
        minutes=np.asarray(edge_length)/(kmh*1000/60)
        out[band]=min_edge_csr(edge_src,edge_dst,minutes,len(keys))
        log(f'DRIVE_GRAPH band={band} edges={out[band].nnz}')
    return out,xy,speed

def snap(points, net_xy):
    tree=cKDTree(net_xy)
    dist,idx=tree.query(np.asarray(points,dtype=float),k=1)
    return idx.astype(np.int64),dist.astype(float)

def build_drive_graph_allvertices(speed_profile_path=SPEED_PROFILE):
    p=WORK/'osm_seoul.gpkg'; ds=ogr.Open(str(p),0)
    if ds is None: raise RuntimeError('Missing extracted OSM roadway layer')
    layer=ds.GetLayerByName('osm_roads')
    coords={}; edge_src=[];edge_dst=[];edge_length=[];edge_class=[]
    class_names=['도시고속도로','주간선도로','보조간선도로','기타도로'];class_ix={x:i for i,x in enumerate(class_names)}
    for f in layer:
        highway=f.GetField('highway')
        if highway not in DRIVE_MAP: continue
        tags=parse_tags(f.GetField('other_tags'))
        if tags.get('access') in ('no','private') or tags.get('motor_vehicle') in ('no','private') or tags.get('vehicle') in ('no','private'): continue
        geom=f.GetGeometryRef()
        if geom is None or geom.GetPointCount()<2: continue
        pts=geom.GetPoints();vkeys=[]
        for pt in pts:
            k=(round(pt[0]*10),round(pt[1]*10))
            if k not in coords: coords[k]=(pt[0],pt[1])
            vkeys.append(k)
        ow=tags.get('oneway','').lower();roundabout=tags.get('junction')=='roundabout'
        if ow=='-1': forward,reverse=False,True
        elif ow in ('yes','true','1') or roundabout: forward,reverse=True,False
        else: forward,reverse=True,True
        ci=class_ix[DRIVE_MAP[highway]]
        for j in range(1,len(pts)):
            seg=math.hypot(pts[j][0]-pts[j-1][0],pts[j][1]-pts[j-1][1])
            if seg<=0: continue
            if forward: edge_src.append(vkeys[j-1]);edge_dst.append(vkeys[j]);edge_length.append(seg);edge_class.append(ci)
            if reverse: edge_src.append(vkeys[j]);edge_dst.append(vkeys[j-1]);edge_length.append(seg);edge_class.append(ci)
    way_count=layer.GetFeatureCount();ds=None
    keys=list(coords);idx={k:i for i,k in enumerate(keys)};xy=np.asarray([coords[k] for k in keys],dtype=float)
    es=np.asarray([idx[k] for k in edge_src],dtype=np.int64);ed=np.asarray([idx[k] for k in edge_dst],dtype=np.int64)
    log(f'DRIVE_RAW_ALLVERT nodes={len(keys)} ways={way_count} arcs={len(es)}')
    prof=json.loads(speed_profile_path.read_text(encoding='utf-8'))
    prof=prof.get('speed_by_class',prof)
    speed={cl:{band:float(item['mean_kmh']) for band,item in prof[cl].items()} for cl in class_names}
    return xy,es,ed,np.asarray(edge_length,dtype=float),np.asarray(edge_class,dtype=np.int8),speed

def contract_drive_network(xy,es,ed,length,cls,special_nodes,speed):
    """Contract degree-two OSM shape vertices while preserving intersections and all snapped points."""
    n=len(xy)
    pair=np.minimum(es,ed)*np.int64(n)+np.maximum(es,ed)
    order=np.argsort(pair,kind='stable');sorted_pair=pair[order]
    starts=np.r_[0,np.flatnonzero(sorted_pair[1:]!=sorted_pair[:-1])+1]
    keys=sorted_pair[starts];m=len(keys)
    gid=np.empty(len(order),dtype=np.int64)
    gid[order]=np.repeat(np.arange(m,dtype=np.int64),np.diff(np.r_[starts,len(order)]))
    a=(keys//n).astype(np.int64);b=(keys%n).astype(np.int64)
    bands=tuple(next(iter(speed.values())).keys())
    wab=np.full((len(bands),m),np.inf);wba=np.full((len(bands),m),np.inf)
    forward=es<ed
    for bi,band in enumerate(bands):
        kmh=np.asarray([speed[['도시고속도로','주간선도로','보조간선도로','기타도로'][int(c)]][band] for c in cls])
        cost=length/(kmh*1000/60)
        np.minimum.at(wab[bi],gid[forward],cost[forward])
        np.minimum.at(wba[bi],gid[~forward],cost[~forward])
    adj_nodes=np.r_[a,b];adj_neigh=np.r_[b,a]
    adj=coo_matrix((np.ones(2*m,dtype=np.uint8),(adj_nodes,adj_neigh)),shape=(n,n)).tocsr()
    degree=np.diff(adj.indptr);keep=(degree!=2)
    special=np.asarray(sorted(set(int(x) for x in special_nodes if int(x)>=0)),dtype=np.int64)
    keep[special]=True
    keep_ids=np.flatnonzero(keep);newidx=np.full(n,-1,dtype=np.int64);newidx[keep_ids]=np.arange(len(keep_ids))
    visited=np.zeros(m,dtype=bool);out_src=[[] for _ in bands];out_dst=[[] for _ in bands];out_w=[[] for _ in bands]
    for start in keep_ids:
        lo,hi=adj.indptr[start],adj.indptr[start+1]
        for pos in range(lo,hi):
            neighbor=int(adj.indices[pos]);pkey=min(int(start),neighbor)*n+max(int(start),neighbor)
            first=int(np.searchsorted(keys,pkey))
            if visited[first]:continue
            chain_nodes=[int(start),neighbor];chain_gids=[first];visited[first]=True
            prev=int(start);cur=neighbor;guard=0
            while not keep[cur] and guard<n:
                lo2,hi2=adj.indptr[cur],adj.indptr[cur+1]
                nxtpos=-1
                for q in range(lo2,hi2):
                    if int(adj.indices[q])!=prev:
                        nxtpos=q;break
                if nxtpos<0:break
                nxt=int(adj.indices[nxtpos]);pkey=min(cur,nxt)*n+max(cur,nxt);ng=int(np.searchsorted(keys,pkey))
                if visited[ng]:break
                visited[ng]=True;chain_gids.append(ng);chain_nodes.append(nxt);prev,cur=cur,nxt;guard+=1
            end=chain_nodes[-1]
            if not keep[end] or end==start:continue
            u=int(newidx[start]);v=int(newidx[end])
            for bi in range(len(bands)):
                forward_cost=0.0;ok=True
                for g,x,y in zip(chain_gids,chain_nodes[:-1],chain_nodes[1:]):
                    z=wab[bi,g] if x==a[g] else wba[bi,g]
                    if not np.isfinite(z):ok=False;break
                    forward_cost+=float(z)
                if ok:out_src[bi].append(u);out_dst[bi].append(v);out_w[bi].append(forward_cost)
                reverse_cost=0.0;ok=True
                for g,x,y in zip(reversed(chain_gids),reversed(chain_nodes[1:]),reversed(chain_nodes[:-1])):
                    z=wab[bi,g] if x==a[g] else wba[bi,g]
                    if not np.isfinite(z):ok=False;break
                    reverse_cost+=float(z)
                if ok:out_src[bi].append(v);out_dst[bi].append(u);out_w[bi].append(reverse_cost)
    graphs={}
    for bi,band in enumerate(bands):
        graphs[band]=min_edge_csr(out_src[bi],out_dst[bi],out_w[bi],len(keep_ids))
        log(f'DRIVE_CONTRACT band={band} nodes={len(keep_ids)} edges={graphs[band].nnz}')
    return graphs,newidx

def make_route_writer(graph, source_items, target_items, limit, snap_limit, snap_speed_mpm, path, header, key_source, key_target, band=None):
    # source/target items are (external id, node index, snap distance).
    src_ids=np.asarray([x[1] for x in source_items],dtype=np.int64)
    src_snap=np.asarray([x[2] for x in source_items],dtype=float)
    tgt_ids=np.asarray([x[1] for x in target_items],dtype=np.int64)
    tgt_snap=np.asarray([x[2] for x in target_items],dtype=float)
    rows=0;t0=time.time()
    writer=ParquetRowWriter(path,header)
    try:
        for i,src in enumerate(src_ids):
            if src<0 or src_snap[i]>snap_limit: continue
            d=dijkstra(graph,indices=int(src),limit=limit,return_predecessors=False)
            vals=d[tgt_ids]+src_snap[i]/snap_speed_mpm+tgt_snap/snap_speed_mpm
            good=np.flatnonzero(np.isfinite(vals)&(vals<=limit)&(tgt_snap<=snap_limit))
            for j in good:
                row=[source_items[i][0],target_items[j][0],round(float(vals[j]),3),round(src_snap[i],2),round(tgt_snap[j],2)]
                if band is not None: row.append(band)
                writer.write(row)
            rows+=len(good)
            if (i+1)%250==0 or i+1==len(src_ids):
                log(f'ROUTE {path.name} {i+1}/{len(src_ids)} rows={rows} elapsed_min={(time.time()-t0)/60:.1f}')
    finally:
        writer.close()
    return rows

def make_drive_route_writer_reverse(graphs, facility_items, grid_items, limit=45, snap_limit=250, relaxed_snap_limit=354, snap_speed_mpm=500):
    """Route from each facility on reversed directed graphs; this reduces source count."""
    bands=('day','evening','night');counts={b:0 for b in bands};t0=time.time()
    grid_nodes=np.asarray([x[1] for x in grid_items],dtype=np.int64);grid_snap=np.asarray([x[2] for x in grid_items],dtype=float)
    grid_demand=np.asarray([x[3] for x in grid_items],dtype=float)
    grid_relaxed_limit=np.where(grid_demand>0,relaxed_snap_limit,snap_limit)
    grid_relaxed=grid_snap>snap_limit
    grid_has_route={band:np.zeros(len(grid_items),dtype=np.uint8) for band in bands}
    facility_has_route={band:np.zeros(len(facility_items),dtype=np.uint8) for band in bands}
    reverse_graphs={b:g.transpose().tocsr() for b,g in graphs.items()}
    writers={band:ParquetRowWriter(OUT/f'od_drive_20261130_v2_{band}.parquet',
              ['grid_id','hpid','time_min','snap_grid_m','snap_fac_m','time_band','snap_relaxed']) for band in bands}
    try:
        for i,(hpid,src,snap_m) in enumerate(facility_items):
            if src<0 or snap_m>snap_limit:continue
            vals={}
            for band in bands:
                d=dijkstra(reverse_graphs[band],indices=int(src),limit=limit,return_predecessors=False)
                vals[band]=d[grid_nodes]+snap_m/snap_speed_mpm+grid_snap/snap_speed_mpm
            for j,grid_id in enumerate([x[0] for x in grid_items]):
                for band in bands:
                    v=float(vals[band][j])
                    if math.isfinite(v) and v<=limit and grid_snap[j]<=grid_relaxed_limit[j]:
                        writers[band].write([grid_id,hpid,round(v,3),round(grid_snap[j],2),round(snap_m,2),band,int(grid_relaxed[j])]);counts[band]+=1
                        grid_has_route[band][j]=1
                        facility_has_route[band][i]=1
            if (i+1)%100==0 or i+1==len(facility_items):
                log(f'ROUTE od_drive reverse {i+1}/{len(facility_items)} rows={sum(counts.values())} band={counts} elapsed_min={(time.time()-t0)/60:.1f}')
    finally:
        for writer in writers.values():
            writer.close()
    coverage_path=OUT/'drive_grid_coverage_20261130_v2.csv'
    with coverage_path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['grid_id','child_u18_est_cnt','snap_grid_m','snap_relaxed','snap_allowed_m','od_drive_day_present','od_drive_evening_present','od_drive_night_present'])
        for j,(grid_id,node,snap_m,child_cnt) in enumerate(grid_items):
            w.writerow([grid_id,round(float(child_cnt),3),round(float(snap_m),2),int(grid_relaxed[j]),float(grid_relaxed_limit[j]),*[int(grid_has_route[b][j]) for b in bands]])
    facility_coverage_path=WORK/'drive_facility_coverage.csv'
    with facility_coverage_path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['hpid','snap_fac_m','snap_allowed_m','od_drive_day_present','od_drive_evening_present','od_drive_night_present'])
        for i,(hpid,node,snap_m) in enumerate(facility_items):
            w.writerow([hpid,round(float(snap_m),2),float(snap_limit),*[int(facility_has_route[b][i]) for b in bands]])
    log(f'DRIVE_GRID_COVERAGE path={coverage_path.name} grids={len(grid_items)} relaxed={int(grid_relaxed.sum())} no_route_day={int((grid_has_route["day"]==0).sum())} no_route_evening={int((grid_has_route["evening"]==0).sum())} no_route_night={int((grid_has_route["night"]==0).sum())}')
    log(f'DRIVE_FACILITY_COVERAGE path={facility_coverage_path.name} facilities={len(facility_items)} no_route_day={int((facility_has_route["day"]==0).sum())} no_route_evening={int((facility_has_route["evening"]==0).sum())} no_route_night={int((facility_has_route["night"]==0).sum())}')
    return counts

def make_drive_route_writer_hourly(graphs, facility_items, grid_items, limit=45, snap_limit=250, relaxed_snap_limit=354, snap_speed_mpm=500):
    """Write one vehicle OD partition for each clock hour using hourly TOPIS means."""
    hours=tuple(range(24));hour_keys=tuple(f'h{h:02d}' for h in hours)
    counts={h:0 for h in hours};relaxed_counts={h:0 for h in hours};t0=time.time()
    grid_nodes=np.asarray([x[1] for x in grid_items],dtype=np.int64)
    grid_snap=np.asarray([x[2] for x in grid_items],dtype=float)
    grid_demand=np.asarray([x[3] for x in grid_items],dtype=float)
    grid_allowed=np.where(grid_demand>0,relaxed_snap_limit,snap_limit)
    grid_relaxed=grid_snap>snap_limit
    grid_has_route={h:np.zeros(len(grid_items),dtype=np.uint8) for h in hours}
    facility_has_route={h:np.zeros(len(facility_items),dtype=np.uint8) for h in hours}
    for h,key in zip(hours,hour_keys):
        path=OUT/f'od_drive_20261130_v3_h{h:02d}.parquet'
        writer=ParquetRowWriter(
            path,['grid_id','hpid','time_min','snap_grid_m','snap_fac_m','hour','snap_relaxed'],
            batch_size=32768
        )
        reverse_graph=graphs[key].transpose().tocsr()
        hour_t0=time.time()
        try:
            for i,(hpid,src,snap_m) in enumerate(facility_items):
                if src<0 or snap_m>snap_limit:continue
                dist=dijkstra(reverse_graph,indices=int(src),limit=limit,return_predecessors=False)
                vals=dist[grid_nodes]+snap_m/snap_speed_mpm+grid_snap/snap_speed_mpm
                good=np.flatnonzero(np.isfinite(vals)&(vals<=limit)&(grid_snap<=grid_allowed))
                for j in good:
                    writer.write([grid_items[j][0],hpid,round(float(vals[j]),3),round(float(grid_snap[j]),2),round(float(snap_m),2),h,int(grid_relaxed[j])])
                counts[h]+=len(good)
                relaxed_counts[h]+=int(grid_relaxed[good].sum())
                if len(good):
                    grid_has_route[h][good]=1
                    facility_has_route[h][i]=1
                if (i+1)%100==0 or i+1==len(facility_items):
                    log(f'ROUTE hourly hour={h:02d} facility={i+1}/{len(facility_items)} hour_rows={counts[h]} total_rows={sum(counts.values())} elapsed_min={(time.time()-t0)/60:.1f}')
        finally:
            writer.close()
        del reverse_graph
        log(f'ROUTE hourly COMPLETE hour={h:02d} rows={counts[h]} elapsed_min={(time.time()-hour_t0)/60:.1f}')

    coverage_path=WORK/'drive_grid_coverage_hourly.csv'
    with coverage_path.open('w',encoding='utf-8-sig',newline='') as f:
        fields=['grid_id','child_u18_est_cnt','snap_grid_m','snap_relaxed','snap_allowed_m']+[f'od_h{h:02d}_present' for h in hours]
        w=csv.writer(f);w.writerow(fields)
        for j,(grid_id,node,snap_m,child_cnt) in enumerate(grid_items):
            w.writerow([grid_id,round(float(child_cnt),3),round(float(snap_m),2),int(grid_relaxed[j]),float(grid_allowed[j]),*[int(grid_has_route[h][j]) for h in hours]])
    facility_path=WORK/'drive_facility_coverage_hourly.csv'
    with facility_path.open('w',encoding='utf-8-sig',newline='') as f:
        fields=['hpid','snap_fac_m','snap_allowed_m']+[f'od_h{h:02d}_present' for h in hours]
        w=csv.writer(f);w.writerow(fields)
        for i,(hpid,node,snap_m) in enumerate(facility_items):
            w.writerow([hpid,round(float(snap_m),2),float(snap_limit),*[int(facility_has_route[h][i]) for h in hours]])
    return counts,relaxed_counts,coverage_path,facility_path

def make_drive_route_writer_hourly_dual_snap(graphs, facility_items, grid_items, limit=45, snap_limits=(250,354), snap_speed_mpm=500):
    """Write hourly OD for every origin grid under each snap limit."""
    hours=tuple(range(24)); limits=tuple(snap_limits)
    counts={lim:{h:0 for h in hours} for lim in limits}
    relaxed_counts={h:0 for h in hours}
    grid_has_route={lim:{h:np.zeros(len(grid_items),dtype=np.uint8) for h in hours} for lim in limits}
    facility_has_route={lim:{h:np.zeros(len(facility_items),dtype=np.uint8) for h in hours} for lim in limits}
    facility_any_route={lim:np.zeros(len(facility_items),dtype=np.uint8) for lim in limits}
    grid_nodes=np.asarray([x[1] for x in grid_items],dtype=np.int64)
    grid_snap=np.asarray([x[2] for x in grid_items],dtype=float)
    max_limit=max(limits)
    relaxed=grid_snap>min(limits)
    t0=time.time()
    for h in hours:
        key=f'h{h:02d}'
        writers={}
        for lim in limits:
            path=OUT/f'od_drive_grid_facility_hourly_20261130_v4_snap{lim}_h{h:02d}.parquet'
            writers[lim]=ParquetRowWriter(
                path,['grid_id','hpid','time_min','snap_grid_m','snap_fac_m','hour','snap_limit_m','snap_relaxed'],
                batch_size=32768
            )
        reverse_graph=graphs[key].transpose().tocsr()
        hour_t0=time.time()
        try:
            for i,(hpid,src,facility_snap) in enumerate(facility_items):
                if src<0 or facility_snap>min(limits):
                    continue
                dist=dijkstra(reverse_graph,indices=int(src),limit=limit,return_predecessors=False)
                vals=dist[grid_nodes]+facility_snap/snap_speed_mpm+grid_snap/snap_speed_mpm
                good_max=np.flatnonzero(np.isfinite(vals)&(vals<=limit)&(grid_snap<=max_limit))
                good_min=good_max[grid_snap[good_max]<=min(limits)]
                for lim,good in ((min(limits),good_min),(max_limit,good_max)):
                    writer=writers[lim]
                    for j in good:
                        writer.write([
                            grid_items[j][0],hpid,round(float(vals[j]),3),round(float(grid_snap[j]),2),
                            round(float(facility_snap),2),h,int(lim),int(lim==max_limit and relaxed[j])
                        ])
                    counts[lim][h]+=len(good)
                    if len(good):
                        grid_has_route[lim][h][good]=1
                        facility_has_route[lim][h][i]=1
                        facility_any_route[lim][i]=1
                    if lim==max_limit:
                        relaxed_counts[h]+=int(relaxed[good].sum())
                if (i+1)%100==0 or i+1==len(facility_items):
                    log(f'ROUTE dual_snap hour={h:02d} facility={i+1}/{len(facility_items)} rows250={counts[min(limits)][h]} rows354={counts[max_limit][h]} elapsed_min={(time.time()-t0)/60:.1f}')
        finally:
            for writer in writers.values():
                writer.close()
        del reverse_graph
        log(f'ROUTE dual_snap COMPLETE hour={h:02d} rows250={counts[min(limits)][h]} rows354={counts[max_limit][h]} elapsed_min={(time.time()-hour_t0)/60:.1f}')

    grid_path=WORK/'od_drive_grid_coverage_hourly_v4.csv'
    with grid_path.open('w',encoding='utf-8-sig',newline='') as f:
        fields=['grid_id','snap_grid_m','snap_ok_250','snap_ok_354','snap_relaxed_s354']
        fields += [f'od_h{h:02d}_s{lim}_present' for lim in limits for h in hours]
        w=csv.writer(f);w.writerow(fields)
        for j,(grid_id,node,snap_m) in enumerate(grid_items):
            flags=[int(grid_has_route[lim][h][j]) for lim in limits for h in hours]
            w.writerow([grid_id,round(float(snap_m),2),int(snap_m<=min(limits)),int(snap_m<=max_limit),int(relaxed[j]),*flags])

    facility_path=WORK/'od_drive_facility_coverage_hourly_v4.csv'
    with facility_path.open('w',encoding='utf-8-sig',newline='') as f:
        fields=['hpid','facility_snap_m','facility_snap_ok_250']
        fields += [f'od_h{h:02d}_s{lim}_present' for lim in limits for h in hours]
        fields += [f'od_any_s{lim}_present' for lim in limits]
        w=csv.writer(f);w.writerow(fields)
        for i,(hpid,node,snap_m) in enumerate(facility_items):
            flags=[int(facility_has_route[lim][h][i]) for lim in limits for h in hours]
            any_flags=[int(facility_any_route[lim][i]) for lim in limits]
            w.writerow([hpid,round(float(snap_m),2),int(snap_m<=min(limits)),*flags,*any_flags])
    return counts,relaxed_counts,grid_path,facility_path,facility_any_route

def read_stations():
    p=find('*역사마스터*.csv'); out=[]
    with p.open(encoding='cp949',newline='') as f:
        for r in csv.DictReader(f):
            try:
                lat=float(r['위도']);lon=float(r['경도']);x,y=TR.transform(lon,lat)
                out.append((r['역사_ID'],r['역사명'],x,y))
            except (KeyError,ValueError): pass
    return out

def read_commercial():
    p=find('*상가*서울_202609*.csv'); coords=[]; count=0; invalid=0
    with p.open(encoding='utf-8-sig',newline='') as f:
        for r in csv.DictReader(f):
            try:
                x,y=TR.transform(float(r['경도']),float(r['위도']))
                coords.append((x,y));count+=1
            except (KeyError,ValueError): invalid+=1
    log(f'COMMERCIAL valid={count} invalid={invalid}')
    return np.asarray(coords,dtype=float)

def main():
    log('Read output input points')
    grid_ids,grid_xy,_=pointset(find('*grid_250m*gpkg'),'grid_250m','grid_id')
    fac_ids,fac_xy,fac_attrs=pointset(find('*supply_facilities_point*gpkg'),'supply_facilities_point','hpid',('name','peds_tier','policy_type','in_base','in_sens','dr_tot_cnt','peds_sdr_cnt'))
    ph_ids,ph_xy,ph_attrs=pointset(find('*pharmacy_point*gpkg'),'pharmacy_point','ph_id',('name','is_public_night'))
    log(f'INPUTS grids={len(grid_ids)} facilities={len(fac_ids)} pharmacies={len(ph_ids)}')
    demand=get_demand(); log(f'DEMAND grids={len(demand)}')
    hours={}
    for batch in pq.ParquetFile(find('*supply_hours_long*.parquet')).iter_batches(
        columns=['hpid','service','day_type','hour','open'], batch_size=65536
    ):
        for r in batch.to_pylist():
            if r['service']!='outpatient' or int(r['open'] or 0)!=1 or r['day_type'] not in ('wd','sat','sun'): continue
            try:h=int(r['hour'])
            except:continue
            if h>=18: hours.setdefault(r['hpid'],set()).add(h)
    night_fac_idx=[i for i,x in enumerate(fac_ids) if x in hours and fac_attrs[i]['peds_tier']=='core']
    log(f'NIGHT_FACILITIES={len(night_fac_idx)}')

    # Walk OD and pharmacy OD from the supplied Seoul pedestrian network.
    wgraph,wxy=build_walk_graph()
    wgrid,wgrid_snap=snap(grid_xy,wxy);wfac,wfac_snap=snap(fac_xy,wxy);wph,wph_snap=snap(ph_xy,wxy)
    log(f'WALK_SNAP grid_p95={np.percentile(wgrid_snap,95):.1f} facility_p95={np.percentile(wfac_snap,95):.1f} pharmacy_p95={np.percentile(wph_snap,95):.1f}')
    walk_grid=[(grid_ids[i],int(wgrid[i]),float(wgrid_snap[i])) for i in range(len(grid_ids))]
    walk_fac=[(fac_ids[i],int(wfac[i]),float(wfac_snap[i])) for i in range(len(fac_ids))]
    walk_ph=[(ph_ids[i],int(wph[i]),float(wph_snap[i])) for i in range(len(ph_ids))]
    n_walk=make_route_writer(wgraph,walk_grid,walk_fac,30,250,80,OUT/'od_walk_20261128_v1.parquet', ['grid_id','hpid','time_min','snap_grid_m','snap_fac_m'],'grid_id','hpid')
    n_ph=make_route_writer(wgraph,walk_fac,walk_ph,10,250,80,OUT/'od_walk_pharmacy_20261128_v1_10min.parquet',['hpid','ph_id','time_min','snap_fac_m','snap_pharmacy_m'],'hpid','ph_id')
    n_ph_30=make_route_writer(wgraph,walk_fac,walk_ph,30,250,80,OUT/'od_walk_pharmacy_20261128_v1_30min.parquet',['hpid','ph_id','time_min','snap_fac_m','snap_pharmacy_m'],'hpid','ph_id')
    del wgraph,wxy

    # Drive OD: OSM South Korea extract, routed on local drivable OSM ways.
    osm_layer=WORK/'osm_seoul.gpkg'
    if not osm_layer.exists():
        pbf=find('*OSM*.pbf')
        subprocess.run(['ogr2ogr','-f','GPKG',str(osm_layer),str(pbf),'lines','-spat','126.55','37.10','127.40','38.15','-where','highway IS NOT NULL','-select','osm_id,highway,other_tags','-nln','osm_roads','-t_srs','EPSG:5179','-overwrite'],check=True)
    dxy,es,ed,edge_len,edge_cls,speeds=build_drive_graph_allvertices()
    dgrid,dgrid_snap=snap(grid_xy,dxy);dfac,dfac_snap=snap(fac_xy,dxy)
    dgraphs,dnode_map=contract_drive_network(dxy,es,ed,edge_len,edge_cls,np.r_[dgrid,dfac],speeds)
    dgrid=dnode_map[dgrid];dfac=dnode_map[dfac]
    log(f'DRIVE_SNAP grid_p95={np.percentile(dgrid_snap,95):.1f} facility_p95={np.percentile(dfac_snap,95):.1f}')
    n_drive_by_band=make_drive_route_writer_reverse(dgraphs,[(fac_ids[i],int(dfac[i]),float(dfac_snap[i])) for i in range(len(fac_ids))],[(grid_ids[i],int(dgrid[i]),float(dgrid_snap[i]),float(demand.get(grid_ids[i],0.0))) for i in range(len(grid_ids))],45,250,354,500)
    n_drive=sum(n_drive_by_band.values())

    # Facility-level model features from ancillary public files and the routed walk OD.
    stations=read_stations()
    st_xy=np.asarray([(x[2],x[3]) for x in stations],dtype=float)
    st_tree=cKDTree(st_xy); st_dist,_=st_tree.query(fac_xy,k=1)
    stores=read_commercial(); store_tree=cKDTree(stores)
    store_counts=np.asarray([len(v) for v in store_tree.query_ball_point(fac_xy,500)],dtype=int)
    density=store_counts/(math.pi*.5*.5)
    children=np.asarray([demand.get(g,0.0) for g in grid_ids],dtype=float)
    child_tree=cKDTree(grid_xy)
    near_child=[]
    for x in fac_xy:
        ix=child_tree.query_ball_point(x,1000)
        near_child.append(float(children[ix].sum()))
    night_xy=fac_xy[night_fac_idx]
    ntree=cKDTree(night_xy)
    nearest=[]
    for i,p in enumerate(fac_xy):
        k=2 if i in night_fac_idx and len(night_fac_idx)>1 else 1
        dist,ind=ntree.query(p,k=k)
        dist=np.atleast_1d(dist);ind=np.atleast_1d(ind)
        if i in night_fac_idx and len(dist)>1:
            nearest.append(float(dist[1]))
        else: nearest.append(float(dist[0]))
    pharmacy_count_10=defaultdict(int); pharmacy_count_30=defaultdict(int)
    for cap,counts in ((10,pharmacy_count_10),(30,pharmacy_count_30)):
        od_path=OUT/f'od_walk_pharmacy_20261128_v1_{cap}min.parquet'
        for batch in pq.ParquetFile(od_path).iter_batches(columns=['hpid'], batch_size=65536):
            for hpid in batch.column(0).to_pylist():
                counts[hpid]+=1
    feature_path=OUT/'ml_features_facility_20261128_v1.parquet'
    feature_columns=['hpid','child_u18_1km_cnt','nearest_night_facility_m','commercial_density_500m_cnt_km2','nearest_station_m','walk_pharmacy_10min_cnt','walk_pharmacy_30min_cnt','commercial_500m_cnt']
    features=[]
    for i,hpid in enumerate(fac_ids):
        features.append([hpid,round(near_child[i],3),round(nearest[i],2),round(density[i],3),round(float(st_dist[i]),2),pharmacy_count_10[hpid],pharmacy_count_30[hpid],int(store_counts[i])])
    feature_schema=pa.schema([
        ('hpid',pa.string()),('child_u18_1km_cnt',pa.float64()),
        ('nearest_night_facility_m',pa.float64()),('commercial_density_500m_cnt_km2',pa.float64()),
        ('nearest_station_m',pa.float64()),('walk_pharmacy_10min_cnt',pa.int64()),
        ('walk_pharmacy_30min_cnt',pa.int64()),('commercial_500m_cnt',pa.int64())
    ])
    feature_table=pa.Table.from_pylist([dict(zip(feature_columns,row)) for row in features],schema=feature_schema)
    pq.write_table(feature_table,feature_path,compression='zstd')
    log(f'OUTPUT_COUNTS od_walk={n_walk} od_walk_pharmacy_10min={n_ph} od_walk_pharmacy_30min={n_ph_30} od_drive={n_drive} drive_by_band={n_drive_by_band} features={len(fac_ids)}')
    log(f'SPEED_PROFILES={json.dumps(speeds,ensure_ascii=False)}')
    log('DONE')

if __name__=='__main__':
    main()
