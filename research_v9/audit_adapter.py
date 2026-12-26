"""Offline audit of ALREADY-OBTAINED Apify exports against the frozen FonBet v7.3 reference.
NO network calls, NO live capture, NO registration. Actor output does not prove upstream
catalog version, full-market coverage, publication freshness, or source permission.
"""
import argparse,csv,hashlib,json,sys,math
from pathlib import Path
from datetime import datetime,timezone
from collections import Counter

def load(p):return json.loads(Path(p).read_bytes())
def utc(s):
 t=datetime.fromisoformat(s.replace('Z','+00:00'))
 if t.tzinfo is None:raise ValueError('timestamp missing timezone')
 return t.astimezone(timezone.utc)
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def audit(rows,reference,source,models,v8,cutoff):
 sys.path.insert(0,str(v8));sys.path.insert(0,str(models))
 from manual_catalog import rebuild
 from catalog_audit import parse
 from goal_markets import rates,matrix_from_rates,probabilities,asian_distribution,resolved_share,validate
 from predict import load_pair,dynamic_predict,boost_predict
 import numpy as np
 manifest=load(v8/'model_manifest.json')
 if len(manifest)!=23 or any(sha(models/p)!=h for p,h in manifest.items()):raise ValueError('model manifest mismatch')
 # Reference only, not a claim about the Actor's current source.
 view=load(source/'eventViewTables.json');tables=load(source/'tables.json')
 if reference.get('catalogEventViewVersion')!=view['version'] or reference.get('catalogTablesVersion')!=tables['version']:raise ValueError('reference catalog mismatch')
 mapping,general=rebuild(view,tables)
 approved={int(r['factor_id']):r for r in csv.DictReader((source/'factor_90_verified.csv').read_text(encoding='utf-8').splitlines()) if r['status']=='VERIFIED_FOR_FROZEN_SNAPSHOT'}
 if len(approved)!=90 or any(i not in general or mapping.get(i)!=tuple(r[k] for k in ('grid','market_family','side','parameter_template')) for i,r in approved.items()):raise ValueError('catalog proof failed')
 alias={};league_names={}
 for l,s,n,c in csv.reader((source/'aliases.tsv').read_text(encoding='utf-8').splitlines(),delimiter='\t'):
  if (l,n) in alias and alias[l,n]!=c:raise ValueError('ambiguous alias')
  alias[l,n]=c;league_names[s]=l
 extra={(r['league'],r['provider_name'],r['provider_team_id'],r['event_id']):r['canonical_name'] for r in load(source/'alias_additions.json')}
 pairs={l:load_pair(models/'models',l) for l in set(league_names.values())}
 events={e['id']:e for e in reference['events']}; sports={s['id']:s for s in reference['sports']};blocked={e['eventId'] for e in reference.get('eventBlocks',[]) if e.get('state')=='blocked'}
 def ancestors(i):
  q=[i];seen=set()
  while q:
   a=q.pop()
   if a is None or a in seen:continue
   seen.add(a);s=sports.get(a,{});q.extend([s.get('parentId'),*s.get('parentIds',[])])
  return seen
 event_ids=Counter(r.get('eventId') for r in rows if isinstance(r,dict));rejected=Counter();seen_ids=set();computed=[];matches=set();seen_leagues=set()
 for row in rows:
  if not isinstance(row,dict):rejected['invalid_row']+=1;continue
  eid=row.get('eventId');e=row.get('event');ref=events.get(eid)
  if type(eid) is not int or event_ids[eid]!=1 or not isinstance(e,dict) or not ref:rejected['unmatched_or_duplicate_event']+=1;continue
  if eid in blocked or row.get('recordType')!='event' or row.get('isLive') is not False or row.get('changeType')=='EXPIRED':rejected['non_prematch_or_blocked']+=1;continue
  if not (e.get('level')==e.get('kind')==e.get('rootKind')==1 and e.get('place')=='line' and not e.get('parentId')):rejected['not_root_match']+=1;continue
  for k in ('id','sportId','team1Id','team2Id','team1','team2','startTime','level','kind','rootKind','place'):
   if e.get(k)!=ref.get(k):break
  else:k=None
  if k:rejected['identity_conflict']+=1;continue
  league=league_names.get(sports.get(e['sportId'],{}).get('name'))
  if not league or 1 not in ancestors(e['sportId']):rejected['outside_11_football_leagues']+=1;continue
  if [c['id'] for c in view['configs'] if c['place']=='line' and any(str(i) in c.get('sports',[]) for i in ancestors(e['sportId']))]!=['3']:rejected['unsupported_context']+=1;continue
  try:
   observed=utc(row['scrapedAt']);kick=datetime.fromtimestamp(e['startTime'],timezone.utc)
   if not observed<=cutoff<kick or utc(row['startTimeIso'])!=kick:raise ValueError('timestamp')
  except (ValueError,TypeError,KeyError,OverflowError):rejected['invalid_or_started_timestamp']+=1;continue
  H,A=[alias.get((league,e[p]),extra.get((league,e[p],e[p+'Id'],eid))) for p in ('team1','team2')];d,b=pairs[league]
  if not H or not A or H==A or H not in d['team_index'] or A not in d['team_index']:rejected['unmatched_team']+=1;continue
  matrix,_=matrix_from_rates(*rates(d,H,A));validate(matrix);ps=probabilities(matrix);dyn=dynamic_predict(d,H,A);boost=boost_predict(b,H,A)
  if not np.allclose([ps[k] for k in ('H','D','A')],dyn,atol=1e-12,rtol=0):raise ValueError('model math mismatch')
  if not isinstance(row.get('odds'),list):rejected['missing_odds']+=1;continue
  parsed=[];keys=Counter()
  for o in row['odds']:
   if not isinstance(o,dict) or o.get('eventId')!=eid:rejected['subevent_or_invalid_odds']+=1;continue
   fid=o.get('factorId');t=mapping.get(fid) if type(fid) is int and fid in approved else None
   if t is None:rejected['unconfirmed_id']+=1;continue
   f={'f':fid,'v':o.get('value'),'p':o.get('param'),'pt':o.get('paramText'),'b':bool(o.get('blocked') or o.get('isBlocked') or o.get('b'))}
   try:
    key,line=parse(f,t)
    if line is not None and round(line*4)%2 and t[1] not in ('asian_handicap','asian_total'):raise ValueError('quarter without verified Asian grid')
   except (ValueError,TypeError):rejected['invalid_parameter_or_price']+=1;continue
   keys[key]+=1;parsed.append((fid,t,key,line,f))
  matches.add(eid);seen_leagues.add(league)
  for fid,t,key,line,f in parsed:
   if keys[key]!=1:rejected['duplicate_outcome']+=1;continue
   _,kind,side,_=t
   if line is None:win=ps[key];dist={'win':win,'half_win':0.0,'push':0.0,'half_loss':0.0,'loss':1-win}
   else:dist=asian_distribution(matrix,{'asian_total':'total','asian_handicap':'handicap'}.get(kind,kind),line,side)
   if not math.isclose(sum(dist.values()),1,abs_tol=1e-10):raise ValueError('probability mass')
   seen_ids.add(fid);computed.append({'event_id':eid,'league':league,'factor_id':fid,'outcome_key':key,'decimal_odds':f['v'],'settlement_probabilities':dist,'research_status':'AUDIT_ONLY_CATALOG_VERSION_UNPROVEN'})
 return {'status':'OFFLINE_AUDIT_ONLY_NO_REGISTRATION','reference_verified_ids':len(approved),'observed_ids':len(seen_ids),'observed_id_list':sorted(seen_ids),'matches':len(matches),'leagues':sorted(seen_leagues),'calculated_outcomes':len(computed),'excluded':dict(rejected),'provider_current_catalog_version_verified':False,'provider_publication_timestamp_verified':False,'full_line_confirmed':False,'new_forecasts':0,'real_stakes':0},computed

def main():
 p=argparse.ArgumentParser();p.add_argument('--actor-export',type=Path,required=True);p.add_argument('--reference',type=Path,required=True);p.add_argument('--source-dir',type=Path,required=True);p.add_argument('--models',type=Path,required=True);p.add_argument('--v8-code',type=Path,required=True);p.add_argument('--audit-cutoff',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
 rows=load(a.actor_export)
 if not isinstance(rows,list):raise ValueError('expected saved Actor dataset array')
 result,_=audit(rows,load(a.reference),a.source_dir,a.models,a.v8_code,utc(a.audit_cutoff));result['actor_export_sha256']=sha(a.actor_export);result['reference_sha256']=sha(a.reference)
 a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':main()
