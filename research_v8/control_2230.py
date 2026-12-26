"""Frozen 26 Dec 22:30 Moscow sample: score only independent confirmed regulation results."""
import argparse,csv,json,hashlib
from pathlib import Path
from collections import Counter
from evaluate import read_ledger,compute,result_file,cat_metrics,dt
from capture_once import seed_check,CLEAR_ID_SHA
CUTOFF=dt('2026-12-26T17:15:00+00:00')
def check(goal,old,control):
 seed_check(goal);g=read_ledger(goal)
 if hashlib.sha256(old.read_bytes()).hexdigest()!=CLEAR_ID_SHA: raise ValueError('Original v6 ledger changed')
 v=[json.loads(l) for l in old.read_text().splitlines()]
 sub=[r for r in g[:4371] if dt(r['kickoff_utc'])<=CUTOFF]
 base=[r for r in v if dt(r['kickoff_utc'])<=CUTOFF]
 listed=list(csv.DictReader(control.open(encoding='utf-8-sig')))
 exact={r['group_id']:r for r in sub}
 assert len(sub)==len(exact)==len(listed)==676 and len(base)==24
 assert len({r['group_id'] for r in listed})==len(listed)
 for r in listed:
  x=exact[r['group_id']]
  for k in ('event_id','league','home','away','kickoff_utc','market','group_id','recorded_utc'):assert r[k]==x[k],k
  assert (r['group_line'] or None)==x['group_line']
 assert {r['event_id'] for r in sub}=={r['event_id'] for r in base}
 return sub,base

def main():
 p=argparse.ArgumentParser();p.add_argument('--goal',type=Path,required=True);p.add_argument('--old',type=Path,required=True);p.add_argument('--sample',type=Path,required=True);p.add_argument('--goal-results',type=Path,required=True);p.add_argument('--old-results',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
 g,b=check(a.goal,a.old,a.sample)
 goal_scores=result_file(a.goal_results,g);old_scores=result_file(a.old_results,b)
 for eid in set(goal_scores)&set(old_scores):
  if goal_scores[eid]!=old_scores[eid]:raise ValueError('Conflicting verified results')
 results={**goal_scores,**old_scores};report=compute(g,results)
 matched=[r for r in b if r['event_id'] in results];scores={}
 for field in ('dynamic','boosting','ensemble08','market'):
  vals=[]
  for r in matched:
   h,a_=results[r['event_id']];label='H' if h>a_ else 'A' if h<a_ else 'D';vals.append(cat_metrics(r[field],label,['H','D','A']))
  scores[field]=dict(zip(('accuracy','log_loss','brier'),[sum(x[i] for x in vals)/len(vals) for i in range(3)])) if vals else None
 report['control_cutoff_utc']=CUTOFF.isoformat();report['original_1x2']={'registered':len(b),'confirmed':len(matched),'metrics':scores};report['real_stakes']=0
 a.out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');print(json.dumps({'control_matches':24,'goal_groups':676,'confirmed_matches':len(results),'original_1x2':len(b),'real_stakes':0}))
if __name__=='__main__':main()
