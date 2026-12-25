import pandas as pd
import numpy as np
from pathlib import Path
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import log_loss
import json

def evaluate(code, start='2026-08-01', end='2026-12-26'):
    d=pd.concat([pd.read_csv(p,encoding='latin-1') for p in sorted(Path('football-data').glob('*/'+code+'.csv'))],ignore_index=True)
    d['date']=pd.to_datetime(d.Date,dayfirst=True,format='mixed',errors='coerce')
    d=d.dropna(subset=['date','HomeTeam','AwayTeam','FTHG','FTAG']).loc[lambda x:x.FTR.isin(['H','D','A'])].drop_duplicates(['date','HomeTeam','AwayTeam']).sort_values('date').reset_index(drop=True)
    d=d[d.date<pd.Timestamp('2026-12-26')].reset_index(drop=True)
    pairs=[('FTHG','FTAG'),('HS','AS'),('HST','AST'),('HC','AC')]
    state={}; rating={}; features={}
    def get(t,k): return state.get((t,k),np.full(16,np.nan))
    def update(t,k,v):
        old=get(t,k); state[t,k]=np.where(np.isfinite(v),np.where(np.isfinite(old),.85*old+.15*v,v),old)
    for day,g in d.groupby('date'):
        for i,r in g.iterrows():
            h,a=r.HomeTeam,r.AwayTeam
            features[i]=np.r_[get(h,'all'),get(a,'all'),get(h,'home'),get(a,'away'),rating.get(h,1450)-rating.get(a,1450)]
        for i,r in g.iterrows():
            h,a=r.HomeTeam,r.AwayTeam
            v=np.array([[pd.to_numeric(r.get(x,np.nan),errors='coerce'),pd.to_numeric(r.get(y,np.nan),errors='coerce')] for x,y in pairs]).ravel()
            u=v.reshape(-1,2)[:,::-1].ravel()
            for t,k,z in [(h,'home',v),(a,'away',u)]:
                z=np.r_[z,z]; update(t,'all',z); update(t,k,z)
            rh,ra=rating.get(h,1450),rating.get(a,1450)
            delta=20*({'H':1,'D':.5,'A':0}[r.FTR]-1/(1+10**(-(rh-ra+60)/400)))
            rating[h]=rh+delta; rating[a]=ra-delta
    X=np.array([features[i] for i in range(len(d))]); y=d.FTR.map({'H':0,'D':1,'A':2}).values; dates=d.date.values
    cols=np.r_[0:8,16:24,32:40,48:56,64]
    X=X[:,cols]
    def run(start,end,c):
        out=[]; last=None
        for i in np.where((dates>=np.datetime64(start))&(dates<np.datetime64(end)))[0]:
            day=dates[i]; month=day.astype('datetime64[M]')
            if last!=month:
                mask=dates<day
                model=HistGradientBoostingClassifier(max_iter=c[0],max_leaf_nodes=c[1],l2_regularization=c[2],learning_rate=.05,early_stopping=False,random_state=42)
                model.fit(X[mask],y[mask]); last=month
            out.append((i,model.predict_proba(X[i:i+1])[0]))
        return out
    def metrics(rows):
        idx=np.array([i for i,p in rows]); p=np.array([p for i,p in rows]); t=y[idx]
        return dict(n=len(t),accuracy=float((p.argmax(1)==t).mean()),logloss=float(log_loss(t,p,labels=[0,1,2])),brier=float(((p-np.eye(3)[t])**2).sum(1).mean()))
    configs=[(60,7,5),(100,7,10),(60,15,10)]
    val=[metrics(run('2024-08-01','2025-07-01',c)) for c in configs]
    best=min(range(len(val)),key=lambda i:val[i]['logloss'])
    rows=run(start,end,configs[best]); market=[]; paired=[]; records=[]
    for i,p in rows:
        r=d.iloc[i]; o=pd.to_numeric(r.reindex(['AvgH','AvgD','AvgA']),errors='coerce').values.astype(float)
        q=np.full(3,np.nan)
        if np.isfinite(o).all() and (o>1).all():
            q=1/o; q/=q.sum(); market.append((i,q)); paired.append((i,p))
        records.append(dict(date=str(r.date.date()),home=r.HomeTeam,away=r.AwayTeam,result=r.FTR,pH=p[0],pD=p[1],pA=p[2],marketH=q[0],marketD=q[1],marketA=q[2]))
    return pd.DataFrame(records)
    # original report omitted
    return dict(total=len(d),feature_coverage=np.isfinite(X).mean(axis=0).tolist(),configs=configs,validation=val,best=best,test=metrics(rows),paired=metrics(paired),market=metrics(market))
if __name__=='__main__':
    Path('reports').mkdir(exist_ok=True)
    results={}
    for code in 'E0 E1 SP1 D1 I1 F1 N1 P1 B1 T1 SC0'.split():
        results[code]=evaluate(code); print(code,json.dumps(results[code]),flush=True)
    Path('reports/results.json').write_text(json.dumps(results,indent=2))
