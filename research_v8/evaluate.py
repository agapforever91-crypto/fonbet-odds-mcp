"""Research metrics for frozen groups, given independently confirmed regular-time scores.
No network, no wagers, no ROI. Report paired market probabilities on the same groups.
For 1X2 compare the full probability vector; double chance compare each binary event
against the probabilities derived from normalized 1X2; two-way settlement use
weighted resolved units, not fictitious five-class market probabilities.
"""
import argparse,json,csv,math,hashlib
from collections import defaultdict,Counter
from pathlib import Path
from datetime import datetime,timezone
EPS=1e-15
def dt(s):return datetime.fromisoformat(s.replace('Z','+00:00'))
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def digest(r):return hashlib.sha256(json.dumps(r,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def read_ledger(p):
 rows=[];prev='0'*64;ids=set()
 for line in Path(p).read_text().splitlines():
  r=json.loads(line);h=r.pop('record_sha256')
  if r['previous_sha256']!=prev or digest(r)!=h or r['group_id'] in ids:raise ValueError('Ledger integrity failure')
  if not dt(r['source_received_utc'])<=dt(r['recorded_utc'])<dt(r['kickoff_utc']):raise ValueError('Not prospective')
  prev=h;ids.add(r['group_id']);r['record_sha256']=h;rows.append(r)
 return rows
def event_result(r,h,a):
 g=r['market'];line=r['group_line']
 if g=='1x2':return ('H' if h>a else 'D' if h==a else 'A')
 if g=='BTTS':return ('yes' if h>0 and a>0 else 'no')
 if g=='double_chance':return ('H' if h>a else 'D' if h==a else 'A')
 if line is None:raise ValueError('Missing total/handicap line')
 q=round(float(line)*4)
 if 'handicap' in g:delta=4*(h-a);legs=[delta+k for k in ([q] if q%2==0 else [q-1,q+1])]
 else:
  value={'total':h+a,'asian_total':h+a,'home_total':h,'away_total':a}[g];legs=[4*value-k for k in ([q] if q%2==0 else [q-1,q+1])]
 return sum((x>0)-(x<0) for x in legs)/len(legs)
def bin_metrics(p,y):
 return (float((p>=.5)==bool(y)),-(y*math.log(max(EPS,p))+(1-y)*math.log(max(EPS,1-p))),2*(p-y)**2)
def cat_metrics(ps,correct,labels):
 p=ps[labels.index(correct)];return (float(labels[max(range(len(ps)),key=lambda i:ps[i])]==correct),-math.log(max(EPS,p)),sum((q-(l==correct))**2 for q,l in zip(ps,labels)))
def compute(rows,results):
 groups=defaultdict(list);used=set();status=Counter()
 def add(r,key,metric_model,metric_market,weight=1):
  if weight<=0:return
  for horizon in ('ALL', 'SHORT_24H' if (dt(r['kickoff_utc'])-dt(r['recorded_utc'])).total_seconds()<=86400 else 'LONG_AFTER_24H'):
   for league in ('ALL',r['league']):
    groups[horizon,league,key].append((r['event_id'],metric_model,metric_market,weight))
 for r in rows:
  if r['event_id'] not in results:continue
  h,a=results[r['event_id']];used.add(r['event_id']);g=r['market'];out=r['outcomes'];y=event_result(r,h,a)
  status[g]+=1
  if g=='1x2':
   by={x['side']:x for x in out};labs=['H','D','A'];market=[by[k]['market_normalized_or_conditional'] for k in labs]
   for model,field in [('dynamic','p_win'),('boosting','p_boosting_1x2'),('ensemble','p_ensemble_1x2')]:
    add(r,'1x2_'+model,cat_metrics([by[k][field] for k in labs],y,labs),cat_metrics(market,y,labs))
  elif g=='double_chance':
   for x in out:
    if x['market_normalized_or_conditional'] is None:continue
    k=x['side'];add(r,'double_chance_'+k,bin_metrics(x['p_win'],y in k),bin_metrics(x['market_normalized_or_conditional'],y in k))
  elif g=='BTTS':
   x=next(x for x in out if x['side']=='yes');add(r,g,bin_metrics(x['p_win'],y=='yes'),bin_metrics(x['market_normalized_or_conditional'],y=='yes'))
  else:
   x=next(x for x in out if x['side']==('home' if 'handicap' in g else 'over'))
   weight=abs(y)
   if weight==0:continue
   p=x['resolved_win_share'];q=x['market_normalized_or_conditional']
   if p is None or q is None:continue
   # Compare market and model using resolved-unit conditional share. Return if push.
   add(r,g+'_resolved',bin_metrics(p,y>0),bin_metrics(q,y>0),weight)
 stats=[]
 for (horizon,league,key),data in sorted(groups.items()):
  w=sum(x[3] for x in data)
  def score(i):return dict(zip(('accuracy','log_loss','brier'),[sum(x[i][j]*x[3] for x in data)/w for j in range(3)]))
  stats.append(dict(horizon=horizon,league=league,market=key,groups=len(data),unique_fixtures=len({x[0] for x in data}),resolved_weight=w,model=score(1),market_baseline=score(2)))
 return {'registered_groups':len(rows),'registered_fixtures':len({r['event_id'] for r in rows}),'confirmed_fixtures':len(used),'pending_fixtures':len({r['event_id'] for r in rows}-used),'confirmed_groups':sum(status.values()),'confirmed_groups_by_market':dict(status),'metrics':stats,
 'limitations':'Groups within a fixture are correlated. Do not pool as independent observations. DC baseline derives from 1X2; two-way Asian/ordinary totals and handicap compare resolved-unit shares. Exact closing timestamps unproven. No monetary results.'}
def result_file(path,rows):
 events={r['event_id']:dt(r['kickoff_utc']) for r in rows};out={}
 for r in csv.DictReader(open(path,encoding='utf-8-sig')):
  eid=r['event_id']
  if eid not in events:continue
  if eid in out or not r['result_source'].strip():raise ValueError('Duplicate/unsourced confirmed result')
  h,a=int(r['home_goals']),int(r['away_goals']);t=dt(r['confirmed_utc'])
  if min(h,a)<0 or not events[eid]<t<=datetime.now(timezone.utc):raise ValueError('Invalid confirmed score timestamp')
  out[eid]=(h,a)
 return out
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--ledger',required=True);p.add_argument('--results',required=True);p.add_argument('--out',required=True)
 a=p.parse_args();rows=read_ledger(a.ledger);result=compute(rows,result_file(a.results,rows));result['ledger_sha256']=sha(a.ledger);result['result_csv_sha256']=sha(a.results)
 Path(a.out).write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');print(json.dumps(result,ensure_ascii=False,indent=2))
