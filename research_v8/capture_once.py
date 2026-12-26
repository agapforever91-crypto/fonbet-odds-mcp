"""Research-only manual snapshot: verify catalog, compute frozen probabilities, register
complete market groups once. No recommendations, wagering, or network calls."""
import argparse,asyncio,csv,hashlib,json,sys,math,os,logging,fcntl,tempfile,shutil
from pathlib import Path
from collections import Counter,defaultdict
from datetime import datetime,timezone,timedelta
from decimal import Decimal
import numpy as np
from goal_markets import rates,matrix_from_rates,probabilities,asian_distribution,resolved_share,validate
from catalog_audit import parse,read_raw
from manual_catalog import rebuild,event_bindings
from approved_feed import ApprovedFeed,validate_payload
from evaluate import read_ledger
ROOT=Path(__file__).resolve().parent
LOG=logging.getLogger(__name__)
MODEL_SHA='23e5b26d610a684ae8f5f141343a32762db65f2a76f07a2211173f97dc3b47ff'
CLEAR_ID_SHA='a3d9a6bd6a7a9891de10ec1a732c0c3b17ec778b6a17788cdc4940c7287d6563'
def now():return datetime.now(timezone.utc)
def enc(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def digest(x):return hashlib.sha256(enc(x)).hexdigest()
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def load(p):return json.loads(p.read_bytes())
def csv_rows(p):
 with p.open(encoding='utf-8',newline='') as f:return list(csv.DictReader(f))
def unique(rows,k):
 d={r[k]:r for r in rows}
 if len(d)!=len(rows):raise ValueError('Duplicate '+k)
 return d
def savetab(p,rows):
 if not rows:return
 with p.open('w',encoding='utf-8',newline='') as f:
  w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
def savejson(p,x):p.write_text(json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
def norm(q):
 if q is None:return None
 d=Decimal(str(q));return '0' if not d else format(d.normalize(),'f')
def group_key(family,side,line):
 if family=='1x2_dc':return ('1x2' if side in ('H','D','A') else 'double_chance',None)
 if family=='BTTS':return ('BTTS',None)
 if family in ('handicap','asian_handicap'):return (family,norm(line if side=='home' else -line))
 if 'total' in family:return (family,norm(line))
 raise ValueError('Unsupported family')
def expected(kind):
 return {'1x2':{'H','D','A'},'double_chance':{'HD','HA','DA'},'BTTS':{'yes','no'}}.get(kind,{'home','away'} if 'handicap' in kind else {'over','under'})
def capture(*, S,O,M,raw,raw_sha,RECEIVED,prior_path,provider_time=None,fixed_clock=None):
 # Historical replay is audit only: never produces a registered ledger.
 now = (lambda: fixed_clock) if fixed_clock is not None else globals()["now"]
 started=now()
 dry_run=fixed_clock is not None
 if provider_time is not None and not 0 <= (started-provider_time).total_seconds() <= 900:raise ValueError("provider source stale or future")
 manifest=load(ROOT/"model_manifest.json")
 if len(manifest)!=23 or any(sha(M/p)!=h for p,h in manifest.items()):raise ValueError("Frozen model manifest mismatch")
 sys.path.insert(0,str(M))
 from predict import load_pair,dynamic_predict,boost_predict
 prior=read_ledger(prior_path)
 prior_ids={r["group_id"] for r in prior}
 if not prior:raise ValueError("Missing original v7.3 ledger")
 prior_events={}
 for r in prior:
  ident=(r["league"],r["home"],r["away"],r["kickoff_utc"])
  if r["event_id"] in prior_events and prior_events[r["event_id"]]!=ident:raise ValueError("Conflicting prior identity")
  prior_events[r["event_id"]]=ident
 if not RECEIVED<=started<RECEIVED+timedelta(minutes=15):raise RuntimeError('Receipt freshness window exceeded; no prospective registration')
 O.mkdir(exist_ok=True)
 validate_payload(raw,now=started)
 if raw['fromVersion']!=0:raise ValueError('Expected full snapshot')
 view=load(S/'eventViewTables.json');tables=load(S/'tables.json')
 versions={'catalogEventViewVersion':view['version'],'catalogTablesVersion':tables['version']}
 if any(raw.get(k)!=v for k,v in versions.items()):raise ValueError('Catalog mismatch; stop')
 mapping,general=rebuild(view,tables)
 approved={int(r['factor_id']):r for r in csv_rows(S/'factor_90_verified.csv') if r['status']=='VERIFIED_FOR_FROZEN_SNAPSHOT'}
 assert len(approved)==90
 for fid,r in approved.items():assert fid in general and mapping[fid]==tuple(r[k] for k in ('grid','market_family','side','parameter_template'))
 if sha(S/'v6_forecasts.jsonl')!=CLEAR_ID_SHA:raise ValueError('Original ledger changed')
 old=[json.loads(line) for line in (S/'v6_forecasts.jsonl').read_text().splitlines()]
 assert len(old)==155
 old_by_id=unique(old,'event_id');old_by_pair=unique([{**r,'pair':(r['league'],r['home'],r['away'],r['kickoff_utc'])} for r in old],'pair')
 alias={};league_names={};a_evidence={}
 for l,s,n,c in csv.reader((S/'aliases.tsv').read_text(encoding='utf-8').splitlines(),delimiter='\t'):
  if (l,n) in alias and alias[l,n]!=c:raise ValueError('Ambiguous alias')
  alias[l,n]=c;league_names[s]=l
 for a in load(S/'alias_additions.json'):a_evidence[a['league'],a['provider_name']]=a
 pairs={l:load_pair(M/'models',l) for l in set(league_names.values())}
 ev=unique(raw['events'],'id');sports=unique(raw['sports'],'id');blocks=unique(raw['customFactors'],'e')
 blocked={e['eventId'] for e in raw.get('eventBlocks',[]) if e.get('state')=='blocked'}
 def ancestors(sid):
  seen=set();q=[sid]
  while q:
   i=q.pop()
   if i is None or i in seen:continue
   seen.add(i);s=sports.get(i,{});q.extend([s.get('parentId'),*s.get('parentIds',[])])
  return seen
 exclusions=Counter();audit=[];group_records=[];fixture_records=[];observed=Counter();unique_fixtures=set();roots=Counter();full_counts=Counter();partial_counts=Counter();model_diagnostics=[]
 for e in sorted(ev.values(),key=lambda x:(x.get('startTime',0),x['id'])):
  le=league_names.get(sports.get(e.get('sportId'),{}).get('name'))
  if le is None or not(e.get('place')=='line' and e.get('level')==e.get('kind')==e.get('rootKind')==1 and not e.get('parentId') and e.get('team1Id',0)>0 and e.get('team2Id',0)>0 and e['team1Id']!=e['team2Id']):continue
  if 1 not in ancestors(e['sportId']):exclusions['non_football_same_league_name']+=1;continue
  kick=datetime.fromtimestamp(e['startTime'],timezone.utc);eid=str(e['id'])
  if e['id'] in blocked or kick<=now():exclusions['blocked_or_started']+=1;continue
  roots[le]+=1
  applicable=[c['id'] for c in view['configs'] if c['place']=='line' and any(str(i) in c.get('sports',[]) for i in ancestors(e['sportId']))]
  if applicable!=['3']:exclusions['unsupported_catalog_context']+=1;continue
  teams=[]
  for prefix in ('team1','team2'):
   name=e[prefix];a=a_evidence.get((le,name))
   if (le,name) in alias:teams.append(alias[le,name])
   elif a and (a['provider_team_id'],a['event_id'])==(e[prefix+'Id'],e['id']):teams.append(a['canonical_name'])
   else:teams.append(None)
  H,A=teams;d,b=pairs[le]
  if not H or not A or H not in d['team_index'] or A not in d['team_index'] or H==A:
   exclusions['unknown_team_identity']+=1;continue
  identity=(le,H,A,kick.isoformat())
  if identity in unique_fixtures:exclusions['duplicate_fixture_identity']+=1;continue
  unique_fixtures.add(identity)
  if eid in prior_events and prior_events[eid]!=identity:
   exclusions['prior_identity_conflict']+=1;continue
  previous=old_by_id.get(eid) or old_by_pair.get(identity)
  if previous and (previous['league'],previous['home'],previous['away'],previous['kickoff_utc'])!=identity:
   exclusions['old_identity_conflict']+=1;continue
  m,diag=matrix_from_rates(*rates(d,H,A));validate(m);p=probabilities(m)
  original=dynamic_predict(d,H,A);boost=boost_predict(b,H,A)
  if not np.allclose([p[k] for k in ('H','D','A')],original,atol=1e-12,rtol=0):raise ValueError('Model math changed')
  ens=.8781355611303937*original+(1-.8781355611303937)*boost
  if previous and not np.allclose(previous['dynamic'],original,atol=1e-12,rtol=0):raise ValueError('Old model changed')
  if not np.isclose(ens.sum(),1,atol=1e-12):raise ValueError('Invalid ensemble')
  model_diagnostics.append(diag)
  seen=Counter();parsed=[]
  for f in blocks.get(e['id'],{}).get('factors',[]):
   fid=f['f']
   if fid not in approved:exclusions['unapproved_factor']+=1;continue
   t=mapping[fid]
   try:
    key,line=parse(f,t)
    if line is not None and (round(line*4)%2) and t[1] not in ('asian_handicap','asian_total'):raise ValueError('quarter_line_needs_explicit_asian_grid')
    g,gl=group_key(t[1],t[2],line)
   except ValueError as ex:exclusions[str(ex)]+=1;continue
   seen[key]+=1;parsed.append((f,t,key,line,g,gl))
  groups=defaultdict(list)
  for f,t,key,line,g,gl in parsed:
   if seen[key]!=1:exclusions['duplicate_outcome_in_event']+=1;continue
   grid,family,side,pat=t;observed[f['f']]+=1
   if line is None:
    probability=p[key];dist=None;resolved=probability
   else:
    dist=asian_distribution(m,{'asian_total':'total','asian_handicap':'handicap'}.get(family,family),line,side)
    if not math.isclose(sum(dist.values()),1,rel_tol=0,abs_tol=1e-10):raise ValueError('Settlement mass not one')
    probability=dist['win']+dist['half_win'];resolved=resolved_share(dist)
   item={'factor_id':f['f'],'grid':grid,'side':side,'line':norm(line),'outcome_key':key,'decimal_odds':float(f['v']),
    'p_win':probability if dist is None else dist['win'],'p_half_win':0.0 if dist is None else dist['half_win'],
    'p_push':0.0 if dist is None else dist['push'],'p_half_loss':0.0 if dist is None else dist['half_loss'],
    'p_loss':1-probability if dist is None else dist['loss'],'resolved_win_share':resolved}
   if g=='1x2':
    ix=('H','D','A').index(side);item['p_boosting_1x2']=float(boost[ix]);item['p_ensemble_1x2']=float(ens[ix])
   else:item['p_boosting_1x2']=item['p_ensemble_1x2']=None
   groups[g,gl].append(item)
  fixture={'event_id':eid,'league':le,'home':H,'away':A,'provider_home':e['team1'],'provider_away':e['team2'],'kickoff_utc':kick.isoformat(),'prior_1x2_registered':bool(previous)}
  fixture_records.append(fixture)
  all1=groups.get(('1x2',None),[]);base={r['side']:1/r['decimal_odds'] for r in all1}
  if set(base)=={'H','D','A'}:base={k:v/sum(base.values()) for k,v in base.items()}
  else:base={}
  for (g,gl),items in sorted(groups.items(),key=lambda k:(k[0][0],k[0][1] or '')):
   complete=len(items)==len(expected(g)) and {r['side'] for r in items}==expected(g)
   status='NEW_COMPLETE' if complete else 'INCOMPLETE_AUDIT_ONLY'
   if complete:
    full_counts[g]+=1
    if g=='1x2' and previous:status='PRIOR_1X2_DUPLICATE_EXCLUDED'
    # DC overlaps; direct prices aren't a mutually exclusive three-way market.
    if g=='double_chance':
     for r in items:r['market_normalized_or_conditional']=sum(base[k] for k in r['side']) if base and r['side']!='DA' else (base['D']+base['A'] if base and r['side']=='DA' else None)
    else:
     inv=[1/r['decimal_odds'] for r in items];den=sum(inv)
     for r,v in zip(items,inv):r['market_normalized_or_conditional']=v/den
   else:
    partial_counts[g]+=1
    for r in items:r['market_normalized_or_conditional']=None
   gid=digest([le,H,A,kick.isoformat(),g,gl])
   if gid in prior_ids and status=='NEW_COMPLETE':status='PRIOR_GROUP_DUPLICATE_EXCLUDED'
   for r in items:audit.append({**fixture,'market':g,'group_line':gl,'group_id':gid,'status':status,**r})
   if status=='NEW_COMPLETE':
    group_records.append({**fixture,'market':g,'group_line':gl,'group_id':gid,'outcomes':items,'source_sha256':raw_sha,
      'source_packet_version':raw['packetVersion'],'source_received_utc':RECEIVED.isoformat(),'provider_timestamp_proven':provider_time is not None,'provider_as_of_utc':provider_time.isoformat() if provider_time else None,
      'catalog_versions':versions,'model_archive_sha256':MODEL_SHA,'model':'dynamic_0.8; 1x2 also boosting+ensemble','research_only':True})
 ended=now()
 if ended>=RECEIVED+timedelta(minutes=15) or any(datetime.fromisoformat(r['kickoff_utc'])<=ended for r in group_records):
  raise RuntimeError('Prospective receipt/kickoff validation failed; no ledger written')
 if len({r['group_id'] for r in group_records})!=len(group_records):raise ValueError('Duplicate group ID')
 if provider_time and (ended-provider_time).total_seconds()>900:raise ValueError('Provider source expired during calculation')
 if dry_run:
  return {'status':'REPLAY_AUDIT_ONLY','matches':len(fixture_records),'audit_outcomes':len(audit),'candidate_new_groups':len(group_records),'duplicates':len({r['group_id'] for r in audit if r['status']=='PRIOR_GROUP_DUPLICATE_EXCLUDED'}),'prior_total':len(prior),'original_1x2':len(old),'real_stakes':0}
 prev=prior[-1]['record_sha256'];short=[];long=[]
 # Unique canonical registry; short-term deadline is a fixed view, not another wager or independent experiment.
 # Preserve every byte of prior research history.
 shutil.copyfile(prior_path,O/'goal_groups_ledger.jsonl')
 with (O/'goal_groups_ledger.jsonl').open('a',encoding='utf-8') as fp:
  for r in group_records:
   r['recorded_utc']=ended.isoformat();r['previous_sha256']=prev;r['record_sha256']=digest(r);prev=r['record_sha256']
   fp.write(json.dumps(r,ensure_ascii=False,allow_nan=False)+'\n')
   viewrow={k:r[k] for k in ('group_id','record_sha256','event_id','league','home','away','kickoff_utc','market','group_line','recorded_utc')}
   if datetime.fromisoformat(r['kickoff_utc'])<=ended+timedelta(hours=24):short.append(viewrow)
   else:long.append(viewrow)
 savetab(O/'all_confirmed_outcome_probabilities.csv',audit);savetab(O/'fixtures.csv',fixture_records)
 savetab(O/'short_term_next_24h.csv',short);savetab(O/'long_term_later_than_24h.csv',long)
 # No scores known at registration; append verified regulation scores separately.
 # Result journals are independent; never overwrite or reinitialize them.
 new1=[r for r in group_records if r['market']=='1x2']
 summary={'source_sha256':raw_sha,'packet_version':raw['packetVersion'],'source_received_utc':RECEIVED.isoformat(),'recorded_utc':ended.isoformat(),
  'catalog_versions':versions,'provider_timestamp_proven':provider_time is not None,'provider_as_of_utc':provider_time.isoformat() if provider_time else None,'roots_by_league':dict(roots),'modelled_matches':len(fixture_records),'modelled_by_league':dict(Counter(r['league'] for r in fixture_records)),
  'old_matches_in_current_line':sum(r['prior_1x2_registered'] for r in fixture_records),'old_original_ledger_count':len(old),
  'new_1x2_matches':len(new1),'new_1x2_by_league':dict(Counter(r['league'] for r in new1)),
  'verified_ids':len(observed),'calculated_outcomes':len(audit),'full_groups_all':dict(full_counts),'incomplete_groups':dict(partial_counts),
  'excluded_previous_1x2_groups':sum(r['status']=='PRIOR_1X2_DUPLICATE_EXCLUDED' for r in audit)//3,
  'prior_group_count':len(prior),'total_registered_groups':len(prior)+len(group_records),'new_group_count':len(group_records),'new_outcomes_in_complete_groups':sum(len(r['outcomes']) for r in group_records),
  'new_groups_by_market':dict(Counter(r['market'] for r in group_records)),
  'new_group_matches':len({r['event_id'] for r in group_records}),
  'short_term_groups':len(short),'short_term_matches':len({r['event_id'] for r in short}),
  'long_term_groups':len(long),'long_term_matches':len({r['event_id'] for r in long}),
  'short_term_cutoff_utc':(ended+timedelta(hours=24)).isoformat(),'exclusions':dict(exclusions),
  'model_tail_max':max((d['tail_bound'] for d in model_diagnostics),default=0),'model_clipped_mass_max':max((d['clipped_mass'] for d in model_diagnostics),default=0),
  'ledger_sha256':sha(O/'goal_groups_ledger.jsonl'),'chain_tip':prev,'new_results_confirmed':0,'virtual_stakes_registered':0,'real_stakes':0}
 savejson(O/'summary.json',summary)
 read_ledger(O/'goal_groups_ledger.jsonl')
 return summary

SEED_BYTES=8159790
SEED_SHA='78af37e33a59128aaec0dbd7a75470d3fb25f1e21a903e036e2f5e5dc39d02b0'
def seed_check(path):
 with path.open('rb') as f: prefix=f.read(SEED_BYTES)
 if hashlib.sha256(prefix).hexdigest()!=SEED_SHA:raise ValueError('Original v7.3 ledger prefix changed')

def utc(s):
 t=datetime.fromisoformat(s.replace('Z','+00:00'))
 if t.tzinfo is None:raise ValueError('Timezone required')
 return t.astimezone(timezone.utc)

async def fetch_approved(client):
 # Only a genuinely authorized, configured provider feed. Bounded retries on technical errors.
 if not client.enabled:raise RuntimeError('Provider-approved source not configured; zero upstream requests')
 deadline=asyncio.get_running_loop().time()+300
 for attempt in range(3):
  try:
   data=await client.current_line();received=now();status=client.health()
   if status['status']!='fresh' or not status['last_source_utc']:raise RuntimeError('Provider freshness not confirmed')
   source=utc(status['last_source_utc']);return data,received,source
  except Exception:
   status=client.health();reason=status['reason']; LOG.warning('approved_feed_attempt=%s status=%s reason=%s',attempt+1,status['status'],reason)
   delay=status['next_retry_seconds']
   # Latched denial/HTML and unknown errors are not retried. Never reset client to bypass a latch.
   if not (reason.startswith(('provider transport failure','provider technical HTTP','provider unavailable (503)','provider rate limited (429)','provider request deadline exhausted','invalid or stale provider payload','response exceeds configured size limit')) and delay>0 and attempt<2 and asyncio.get_running_loop().time()+delay<deadline):raise
   await asyncio.sleep(delay+0.1)
 raise RuntimeError('No fresh provider snapshot')

def main():
 p=argparse.ArgumentParser(description='Research-only snapshot capture; no wagering; no external access without provider-approved feed.')
 p.add_argument('--source-dir',type=Path,required=True);p.add_argument('--models',type=Path,required=True);p.add_argument('--seed-ledger',type=Path,required=True);p.add_argument('--state',type=Path,required=True)
 m=p.add_mutually_exclusive_group(required=True);m.add_argument('--approved',action='store_true');m.add_argument('--manual',type=Path);m.add_argument('--replay',type=Path)
 p.add_argument('--received-utc');p.add_argument('--replay-at-utc');a=p.parse_args()
 a.state.mkdir(parents=True,exist_ok=True)
 logging.getLogger('httpx').setLevel(logging.WARNING)
 logging.basicConfig(level=logging.INFO,format='%(asctime)sZ %(levelname)s %(message)s',handlers=[logging.FileHandler(a.state/'errors.log'),logging.StreamHandler()]);logging.Formatter.converter=__import__('time').gmtime
 lock=a.state/'capture.lock'
 with lock.open('a') as f:
  fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
  current=a.state/'ledger.jsonl';prior=current if current.exists() else a.seed_ledger
  seed_check(prior);read_ledger(prior)
  fixed=None;source=None;max_age=900
  if a.approved:
   if a.received_utc or a.replay_at_utc:raise ValueError('Approved receipt time is measured, not supplied')
   halt=a.state/'PROVIDER_HALT.json'
   if halt.exists():raise RuntimeError('Provider access halted; explicit documented clarification required before reset')
   client=ApprovedFeed.from_env()
   try:raw,receipt,source=asyncio.run(fetch_approved(client))
   except Exception:
    reason=client.health()['reason']
    if reason.startswith(('provider access not confirmed','provider HTML','provider response media/status unverified')):savejson(halt,{'reason':reason,'time_utc':now().isoformat()})
    raise
   max_age=client.max_age
   raw_bytes=enc(raw);raw_sha=hashlib.sha256(raw_bytes).hexdigest()
   since=a.state/'last_approved.json'
   if since.exists():
    last=load(since);last_time=utc(last['as_of_utc'])
    if source<last_time or raw['packetVersion']<last['packetVersion'] or ((source==last_time or raw['packetVersion']==last['packetVersion']) and raw_sha!=last['sha256']):raise ValueError('Provider source or packet regression')
  else:
   path=a.manual or a.replay
   if not a.received_utc:raise ValueError('Actual observed receipt time required')
   receipt=utc(a.received_utc)
   if path.stat().st_size>24*1024*1024 or path.suffix.lower()!='.json':raise ValueError('Expected JSON file within size limit')
   raw_bytes=path.read_bytes();raw=json.loads(raw_bytes);raw_sha=hashlib.sha256(raw_bytes).hexdigest()
   if a.replay:
    if not a.replay_at_utc:raise ValueError('Replay cutoff required')
    fixed=utc(a.replay_at_utc)
   elif a.replay_at_utc:raise ValueError('Cannot backdate a prospective capture')
  staging=Path(tempfile.mkdtemp(prefix='pending-',dir=a.state))
  try:
   summary=capture(S=a.source_dir,O=staging,M=a.models,raw=raw,raw_sha=raw_sha,RECEIVED=receipt,prior_path=prior,provider_time=source,fixed_clock=fixed)
   if fixed is not None:
    print(json.dumps(summary,ensure_ascii=False));return
   if source and (now()-source).total_seconds()>max_age:raise ValueError('Approved source aged past configured limit during inference')
   def persist_approved():
    if not source:return
    tmp=a.state/'last_approved.next';savejson(tmp,{'as_of_utc':source.isoformat(),'packetVersion':raw['packetVersion'],'sha256':raw_sha});os.replace(tmp,a.state/'last_approved.json')
   if summary['new_group_count']==0:
    persist_approved()
    LOG.info('No new groups; existing ledger unchanged')
    print(json.dumps(summary,ensure_ascii=False));return
   (staging/'listBase.json').write_bytes(raw_bytes)
   key=now().strftime('%Y%m%dT%H%M%S.%fZ')+'-'+raw_sha[:12]
   final=a.state/key;staging.rename(final)
   # Archive the complete candidate generation before publishing the latest ledger.
   temp=a.state/'ledger.next';shutil.copyfile(final/'goal_groups_ledger.jsonl',temp)
   with temp.open('rb') as g:os.fsync(g.fileno())
   os.replace(temp,current)
   persist_approved()
   LOG.info('Accepted %d new groups; %s',summary['new_group_count'],summary['ledger_sha256'])
   print(json.dumps(summary,ensure_ascii=False))
  finally:
   if staging.exists():shutil.rmtree(staging)
if __name__=='__main__':
 try:main()
 except Exception as exc:
  LOG.error('Capture stopped: %s (%s)',type(exc).__name__,str(exc) if isinstance(exc,(ValueError,RuntimeError)) else 'see local diagnostic')
  raise SystemExit(1)
