"""Audit manually supplied exports only. No fetching, no live market inference.
Catalog version mismatch is a hard stop, not an overrideable suggestion.
"""
import argparse,csv,hashlib,json,re,sys,zipfile
from collections import Counter,defaultdict
from datetime import datetime,timezone
from pathlib import Path
from decimal import Decimal,InvalidOperation
from goal_markets import validate,probabilities,asian_distribution

GRID={'g6':'1x2_dc','g8':'total','g80':'home_total','g81':'away_total','g2432':'handicap','g2433':'handicap','g45081':'asian_handicap','g45082':'asian_handicap','g45083':'asian_total','g72':'BTTS','g4843':'score','g4844':'score','g4845':'score','g41706':'score','g41707':'score','g41708':'score'}
BASE={'%1s':'H','Ничья':'D','%2s':'A','%1s или ничья':'HD','%1s или %2s':'HA','Ничья или %2s':'DA'}

def template(grid,parts):
    sec,row,col,direct=parts; kind=GRID[grid]
    if kind=='1x2_dc': return (kind,BASE[direct],'') if direct in BASE else None
    if kind=='BTTS': return (kind,{'Да':'yes','Нет':'no'}[col],'') if row=='Обе забьют' and col in ('Да','Нет') else None
    if kind=='score': return (kind,'score',direct) if re.fullmatch(r'\d+:\d+|%P',direct) else None
    if kind in ('handicap','asian_handicap'):
        return (kind, 'home' if sec=='%1s' else 'away','%P') if sec in ('%1s','%2s') and row=='Фора (%P)' else None
    return (kind,'over' if col=='Больше' else 'under','%P') if row=='Тотал %P' and col in ('Больше','Меньше') else None

def catalog_templates(data,cfg):
    grouped=defaultdict(set)
    for ix,title,group,grid,priority in data['contexts'].get(cfg+'|1',[]):
        if grid not in GRID:continue
        for fid,parts_list in data['grids'][ix].items():
            for parts in parts_list:
                t=template(grid,parts)
                if t is not None:grouped[fid].add((grid,*t))
    return {f:next(iter(ts)) for f,ts in grouped.items() if len(ts)==1}

def parse(f,t):
    grid,kind,side,pat=t; pt=f.get('pt'); p=f.get('p')
    if f.get('b') or type(f.get('v')) not in (int,float) or not 1<float(f['v'])<float('inf'):raise ValueError('blocked_or_invalid')
    if kind=='score':
        val=str(pt) if pat=='%P' else pat
        if not re.fullmatch(r'\d+:\d+',val):raise ValueError('score_text_missing')
        if pat!='%P' and pt not in (None,'',pat):raise ValueError('conflicting_score_text')
        h,a=map(int,val.split(':'))
        expected={'g4843':h==a,'g41707':h==a,'g4844':h>a,'g41706':h>a,'g4845':h<a,'g41708':h<a}
        if grid not in expected or not expected[grid]:raise ValueError('score_side_mismatch')
        if max(h,a)>=20:raise ValueError('score_outside_grid')
        return f'score_{h}_{a}',None
    if pat=='%P':
        try: q=Decimal(str(pt).replace(',','.'))
        except InvalidOperation:raise ValueError('line_text_missing')
        if not q.is_finite() or q*4!=(q*4).to_integral_value():raise ValueError('invalid_quarter_line')
        # Numeric p is used only as corroboration of the supplied pt.
        if type(p) is not int or q*100!=p:raise ValueError('p_pt_disagreement')
        if 'total' in kind and q<0:raise ValueError('negative_total')
        return f'{kind}_{side}_{q.normalize():f}',float(q)
    if pt not in (None,'') or p is not None:raise ValueError('unexpected_parameter')
    return side if kind=='1x2_dc' else f'BTTS_{side}',None

def probability_for_factor(matrix,f,entry,versions):
    if versions['mismatches'] or versions['missing']:raise ValueError('Catalog version not verified; no inference')
    key,line=parse(f,entry)
    grid,kind,side,pat=entry
    if kind=='score':
        h,a=map(int,key.split('_')[1:]);m=validate(matrix)
        if h>=m.shape[0] or a>=m.shape[1]:raise ValueError('Score outside matrix')
        return float(m[h,a])
    if line is None:return probabilities(matrix)[key]
    return asian_distribution(matrix,{'asian_handicap':'handicap','asian_total':'total'}.get(kind,kind),line,side)

def read_raw(path):
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names=[n for n in z.namelist() if n.endswith('.json')]
            if len(names)!=1:raise ValueError('Expected one JSON member')
            raw=z.read(names[0])
    else:raw=path.read_bytes()
    return json.loads(raw),hashlib.sha256(raw).hexdigest()

def audit(path,aliases,catalog,received,out):
    x,sha=read_raw(path); assert x['fromVersion']==0
    data=catalog._catalog_v4();versions=catalog._versions_v4(x,data)
    def unique(rows,k):
        d={r[k]:r for r in rows};assert len(d)==len(rows);return d
    ev=unique(x['events'],'id'); blocks=unique(x['customFactors'],'e');sports=unique(x['sports'],'id')
    with aliases.open(encoding='utf-8') as fp:leagues={r[1]:r[0] for r in csv.reader(fp,delimiter='\t')}
    obs=datetime.fromisoformat(received); root_count=Counter(); reason=Counter(); evidence=Counter(); templates={}; configs=Counter()
    for e in ev.values():
        le=leagues.get(sports.get(e.get('sportId'),{}).get('name'))
        if le is None or not(e.get('place')=='line' and e.get('level')==1 and e.get('kind')==1 and e.get('rootKind')==1 and not e.get('parentId') and e.get('team1Id',0)>0 and e.get('team2Id',0)>0 and e['team1Id']!=e['team2Id']):continue
        if '1' not in set(catalog._ancestors_v4(sports,e.get('sportId'))):reason['non_football_same_league_name']+=1;continue
        if datetime.fromtimestamp(e['startTime'],timezone.utc)<=obs:reason['past_kickoff']+=1;continue
        root_count[le]+=1
        cs=catalog._configs_v4(data,sports,e,e)
        if len(cs)!=1:reason['ambiguous_config']+=1;continue
        cfg=cs[0]; configs[cfg]+=1; ts=templates.setdefault(cfg,catalog_templates(data,cfg))
        for f in blocks.get(e['id'],{}).get('factors',[]):
            fid=f['f']
            if fid not in ts:reason['unsupported_or_unknown_id']+=1;continue
            t=ts[fid]
            try:
                key,line=parse(f,t)
                # Full context check against all old-catalog grids, not just approved family subset.
                r=catalog._market_v4(f,e,e,sports,data,versions,cfg_ids=cs)
                candidates=r.get('catalog_candidates',[])
                if not candidates or any(c['grid']!=t[0] for c in candidates):raise ValueError('conflicting_catalog_context')
            except ValueError as ex:reason[str(ex)]+=1;continue
            evidence[(cfg,fid,*t,key)]+=1
    out.mkdir(parents=True,exist_ok=True)
    with (out/'factor_dictionary.csv').open('w',encoding='utf-8',newline='') as h:
        w=csv.writer(h);w.writerow(['config','factor_id','grid','market_family','side','parameter_template','observed_count','status'])
        for cfg,ts in sorted(templates.items()):
            for fid,t in sorted(ts.items()):
                n=sum(v for k,v in evidence.items() if k[:2]==(cfg,fid))
                w.writerow([cfg,fid,*t,n,'CANDIDATE_VERSION_MISMATCH' if versions['mismatches'] or versions['missing'] else 'MATCHING_CATALOG_CONTEXT'])
    with (out/'factor_observations.csv').open('w',encoding='utf-8',newline='') as h:
        w=csv.writer(h);w.writerow(['config','factor_id','grid','market_family','side','parameter_template','candidate_outcome','count'])
        for k,v in sorted(evidence.items()):w.writerow([*k,v])
    report={'source_sha256':sha,'packet_version':x['packetVersion'],'received_utc':received,'provider_timestamp_known':False,'events':len(ev),'factor_blocks':len(blocks),'roots_by_league':dict(root_count),'configs':dict(configs),'catalog_versions':versions,'candidate_ids':len({k[1] for k in evidence}),'candidate_templates':sum(len(v) for v in templates.values()),'candidate_records':sum(evidence.values()),'verified_records':0 if versions['mismatches'] or versions['missing'] else sum(evidence.values()),'excluded':dict(reason),'european_handicap':'no unambiguous three-outcome matching grid in prior catalog','forecasting_performed':False}
    (out/'catalog_audit.json').write_text(json.dumps(report,indent=2,ensure_ascii=False));print(json.dumps(report,indent=2,ensure_ascii=False))

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--snapshot',type=Path,required=True);a.add_argument('--aliases',type=Path,required=True);a.add_argument('--code-src',type=Path,required=True);a.add_argument('--received',required=True);a.add_argument('--out',type=Path,required=True);args=a.parse_args()
    sys.path.insert(0,str(args.code_src));from fonbet_mcp import fonbet as catalog
    audit(args.snapshot,args.aliases,catalog,args.received,args.out)
