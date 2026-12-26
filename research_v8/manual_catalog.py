"""Rebuild candidate root-football mapping from user-exported catalog JSON.
Version equality is mandatory for current-catalog status. All processing offline.
"""
import argparse,json,re,csv,hashlib
from datetime import datetime,timezone
from pathlib import Path
from collections import defaultdict,Counter
from catalog_audit import GRID,BASE,parse

TITLES={
 'g6':{'Исход матча (основное время)'},
 'g8':{'Тотал голов','Тотал голов в матче'},
 'g80':{'Индивидуальные тоталы голов'},'g81':{'Индивидуальные тоталы голов'},
 'g2432':{'Исход с учетом форы','Исход матча с учетом форы'},'g2433':{'Исход с учетом форы','Исход матча с учетом форы'},
 'g45081':{'Исход с учетом азиатской форы'},'g45082':{'Исход с учетом азиатской форы'},
 'g45083':{'Азиатский тотал голов'},'g72':{'Забьют - не забьют'},
 **{g:{'Точный счет','Точный счёт'} for g in ('g4843','g4844','g4845','g41706','g41707','g41708')}}
def cap(cell):return ' '.join(cell.get('caption','').split())
def values(row):return [(i,c) for i,c in enumerate(row['cells']) if c.get('kind')=='value' and c.get('factor') is not None]
def templates(t):
    grid='g'+str(t['id']);kind=GRID[grid]; rows=t['rows'];header=[cap(c) for c in rows[0]['cells']]
    for row in rows:
        c0=cap(row['cells'][0]) if row['cells'] else ''
        for i,c in values(row):
            fid=int(c['factor'])
            if kind=='1x2_dc' and cap(c) in BASE: yield fid,(grid,kind,BASE[cap(c)],'')
            elif kind=='score' and re.fullmatch(r'\d+:\d+|%P',cap(c)):
                expect={'g4843':'Ничья','g4844':'Победа %1s','g4845':'Победа %2s','g41706':'Победа %1s','g41707':'Ничья','g41708':'Победа %2s'}[grid]
                if header==[expect]:yield fid,(grid,kind,'score',cap(c))
            elif kind=='BTTS' and c0=='Обе забьют' and i<len(header) and header[i] in ('Да','Нет'):
                yield fid,(grid,kind,'yes' if header[i]=='Да' else 'no','')
            elif kind in ('handicap','asian_handicap') and c0=='Фора (%P)' and i==1:
                if header[0] in ('%1s','%2s'):
                    yield fid,(grid,kind,'home' if header[0]=='%1s' else 'away','%P')
            elif 'total' in kind and c0=='Тотал %P' and i<len(header) and header[i] in ('Больше','Меньше'):
                if kind=='home_total' and header[0]!='%1s':continue
                if kind=='away_total' and header[0]!='%2s':continue
                yield fid,(grid,kind,'over' if header[i]=='Больше' else 'under','%P')

def rebuild(view,general,cfg_id='3'):
    if view.get('lang')!='ru' or general.get('lang')!='ru' or view.get('result')!='eventViewTables' or general.get('result')!='tables':raise ValueError('Wrong catalog type or language')
    configs=[c for c in view['configs'] if c['id']==cfg_id and c['place']=='line' and '1' in c['sports']]
    if len(configs)!=1:raise ValueError('Football prematch config missing or ambiguous')
    c=configs[0]
    root_titles=defaultdict(set)
    for tab in c['tabs']:
        for t in tab.get('tablesInTab',[]):
            if t.get('eventKind')=='1':root_titles['g'+str(t['grid'])].add(t['title'])
    general_ids={int(cell['factorId']) for g in general['groups'] for t in g['tables'] for r in t['rows'] for cell in r if 'factorId' in cell}
    entries=defaultdict(set); all_root_grids=defaultdict(set); summary_aliases={}
    for t in c['tables']:
        g='g'+str(t['id'])
        if g not in root_titles:continue
        for row in t['rows']:
            for _,cell in values(row):all_root_grids[int(cell['factor'])].add(g)
        if g=='g2453' and root_titles[g]=={'Основные'}:
            rows=t['rows']; header=[cap(cell) for cell in rows[0]['cells']]
            expected=['Фора 1','Фора 2','Тотал Б','Тотал М','Обе забьют','Обе забьют']
            aliases=[('handicap','home','%P'),('handicap','away','%P'),('total','over','%P'),('total','under','%P'),('BTTS','yes',''),('BTTS','no','')]
            if header==expected:
                for row in rows[1:]:
                    for i,cell in values(row):
                        if i<len(aliases) and cap(cell)==(['%P']*4+['Да','Нет'])[i]: summary_aliases[int(cell['factor'])]=aliases[i]
        if g in GRID and root_titles[g].issubset(TITLES[g]):
            for fid,entry in templates(t):entries[fid].add(entry)
    return {f:next(iter(ts)) for f,ts in entries.items() if len(ts)==1 and (all_root_grids[f]=={next(iter(ts))[0]} or (all_root_grids[f]=={next(iter(ts))[0],'g2453'} and summary_aliases.get(f)==next(iter(ts))[1:]))},general_ids

def event_bindings(raw,view,mapping,general_ids,versions,aliases,received):
    """Return audit counts only; no scoring or new forecast registration."""
    if raw.get('fromVersion')!=0:raise ValueError('Full snapshot required')
    def index(rows,k):
        d={r[k]:r for r in rows}
        if len(d)!=len(rows):raise ValueError('Duplicate '+k)
        return d
    ev=index(raw['events'],'id');sports=index(raw['sports'],'id');blocks=index(raw['customFactors'],'e')
    blocked={e['eventId'] for e in raw.get('eventBlocks',[]) if e.get('state')=='blocked'}
    with aliases.open(encoding='utf-8') as fp:league_names={r[1]:r[0] for r in csv.reader(fp,delimiter='\t')}
    obs=datetime.fromisoformat(received)
    def ancestors(sid):
        visited=set();queue=[sid]
        while queue:
            i=queue.pop(0)
            if i is None or i in visited:continue
            visited.add(i);s=sports.get(i,{})
            queue.extend([s.get('parentId'),*s.get('parentIds',[])])
        return visited
    counts=Counter();ids=Counter();roots=Counter();paired=Counter()
    for e in ev.values():
        le=league_names.get(sports.get(e.get('sportId'),{}).get('name'))
        if le is None or not(e.get('place')=='line' and e.get('level')==1 and e.get('kind')==1 and e.get('rootKind')==1 and not e.get('parentId') and e.get('team1Id',0)>0 and e.get('team2Id',0)>0 and e['team1Id']!=e['team2Id']):continue
        anc=ancestors(e['sportId'])
        if 1 not in anc:counts['non_football_same_league_name']+=1;continue
        if e['id'] in blocked or datetime.fromtimestamp(e['startTime'],timezone.utc)<=obs:counts['blocked_or_started']+=1;continue
        roots[le]+=1
        # Resolve same football config from provider metadata, refusing
        # other/more-specific configs. No fallback to generic grids.
        applicable=[c['id'] for c in view['configs'] if c['place']=='line' and any(str(i) in c.get('sports',[]) for i in anc)]
        if applicable!=['3']:counts['unsupported_config']+=1;continue
        seen=Counter();rows=[]
        for f in blocks.get(e['id'],{}).get('factors',[]):
            fid=f['f']
            if fid not in mapping or fid not in general_ids:counts['unsupported_id']+=1;continue
            entry=mapping[fid]
            try:key,line=parse(f,entry)
            except ValueError as ex:counts[str(ex)]+=1;continue
            if entry[1]=='score':
                h,a=map(int,key.split('_')[1:])
                allowed={'g4843':h==a,'g41707':h==a,'g4844':h>a,'g41706':h>a,'g4845':h<a,'g41708':h<a}
                if not allowed[entry[0]]:counts['score_side_mismatch']+=1;continue
            seen[key]+=1;rows.append((fid,entry,key,line))
        groups=defaultdict(set)
        for fid,entry,key,line in rows:
            if seen[key]!=1:counts['duplicate_outcome']+=1;continue
            ids[fid]+=1;counts['candidate_records']+=1
            kind,side=entry[1:3]
            if kind in ('total','home_total','away_total','asian_total'):groups[(kind,line)].add(side)
            elif kind in ('handicap','asian_handicap'):groups[(kind,line if side=='home' else -line)].add(side)
            elif kind=='BTTS':groups[(kind,None)].add(side)
            elif kind=='1x2_dc' and side in ('H','D','A'):groups[('1x2',None)].add(side)
        for (kind,line),sides in groups.items():
            required={'over','under'} if 'total' in kind else {'home','away'} if 'handicap' in kind else {'yes','no'} if kind=='BTTS' else {'H','D','A'}
            if sides==required:paired[kind]+=1
    return {'event_roots':dict(roots),'counts':dict(counts),'distinct_candidate_ids':len(ids),'complete_group_counts':dict(paired),'verified_records':0 if versions else counts['candidate_records'],'verified_complete_groups':{} if versions else dict(paired)}

def main():
    a=argparse.ArgumentParser();a.add_argument('--view',type=Path,required=True);a.add_argument('--tables',type=Path,required=True);a.add_argument('--snapshot',type=Path,required=True);a.add_argument('--out',type=Path,required=True);a.add_argument('--aliases',type=Path);a.add_argument('--received');args=a.parse_args()
    from catalog_audit import read_raw
    view=json.loads(args.view.read_bytes());general=json.loads(args.tables.read_bytes());raw,sha=read_raw(args.snapshot)
    m,gen=rebuild(view,general)
    # Scope: ordinary full-time eventView catalog. Special tables are not used.
    expected={'catalogEventViewVersion':view['version'],'catalogTablesVersion':general['version']}
    mismatches=[k for k,v in expected.items() if raw.get(k)!=v]
    args.out.mkdir(parents=True,exist_ok=True)
    with (args.out/'raw_catalog_templates.csv').open('w',encoding='utf-8',newline='') as h:
        w=csv.writer(h); w.writerow(['factor_id','grid','market_family','side','parameter_template','in_general_catalog','status'])
        for fid,entry in sorted(m.items()):
            w.writerow([fid,*entry,fid in gen,'CANDIDATE_VERSION_MISMATCH' if mismatches else 'MATCHING_CATALOG_TEMPLATE_ONLY' if fid in gen else 'NOT_IN_GENERAL_CATALOG'])
    report={'source_sha256':sha,'view_sha256':hashlib.sha256(args.view.read_bytes()).hexdigest(),'tables_sha256':hashlib.sha256(args.tables.read_bytes()).hexdigest(),'provided_versions':expected,'received':{k:raw.get(k) for k in expected},'mismatches':mismatches,'templates':len(m),'in_general':sum(f in gen for f in m),'current_version_verified':not bool(mismatches),'scope':'template audit only, not event-level validation or forecast'}
    if args.aliases and args.received:report['event_binding_audit']=event_bindings(raw,view,m,gen,mismatches,args.aliases,args.received)
    (args.out/'raw_catalog_check.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
if __name__=='__main__':main()
