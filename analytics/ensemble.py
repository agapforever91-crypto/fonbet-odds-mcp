import numpy as np
import pandas as pd
from pathlib import Path
from scipy.optimize import minimize_scalar
import json
from ensemble_dynamic import evaluate as dynamic
from ensemble_boosting import evaluate as boosting
P=['pH','pD','pA']
M=['marketH','marketD','marketA']
keys=['date','home','away','result']
def merge(a,b):
    return a.merge(b[keys+P],on=keys,suffixes=('','_b'),validate='one_to_one')
def arrays(d):
    return d[P].values,d[[p+'_b' for p in P]].values,d.result.map({'H':0,'D':1,'A':2}).values
def metrics(p,y):
    return dict(n=len(y),accuracy=float((p.argmax(1)==y).mean()),logloss=float(-np.log(np.clip(p[np.arange(len(y)),y],1e-15,1)).mean()),brier=float(((p-np.eye(3)[y])**2).sum(1).mean()))
def weight(d):
    a,b,y=arrays(d)
    return float(minimize_scalar(lambda w:metrics(w*a+(1-w)*b,y)['logloss'],bounds=(0,1),method='bounded').x)
if __name__=='__main__':
    Path('reports').mkdir(exist_ok=True)
    leagues='E0 E1 SP1 D1 I1 F1 N1 P1 B1 T1 SC0'.split()
    cal={}; test={}
    for c in leagues:
        cal[c]=merge(dynamic(c,'2025-08-01','2026-07-01'),boosting(c,'2025-08-01','2026-07-01'))
        test[c]=merge(dynamic(c),boosting(c))
    pooled=weight(pd.concat(list(cal.values()),ignore_index=True))
    results={}
    for c in leagues:
        w=weight(cal[c]); d=test[c]; a,b,y=arrays(d)
        q=d[M].values; mask=np.isfinite(q).all(1)
        p=pooled*a+(1-pooled)*b
        results[c]=dict(weight_local=w,weight_pooled=pooled,ensemble=metrics(p[mask],y[mask]),local=metrics((w*a+(1-w)*b)[mask],y[mask]),dynamic=metrics(a[mask],y[mask]),boosting=metrics(b[mask],y[mask]),market=metrics(q[mask],y[mask]))
        d[P]=p; d.to_csv('reports/'+c+'.csv',index=False)
        print(c,json.dumps(results[c]),flush=True)
    Path('reports/results.json').write_text(json.dumps(results,indent=2))
