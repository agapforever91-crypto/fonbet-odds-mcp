import pandas as pd
import numpy as np
from pathlib import Path
from scipy.optimize import minimize
from scipy.stats import poisson
import json
from itertools import groupby

def evaluate(code, start='2026-08-01', end='2026-12-26'):
    d=pd.concat([pd.read_csv(p,encoding='latin-1') for p in sorted(Path('football-data').glob('*/'+code+'.csv'))],ignore_index=True)
    d['date']=pd.to_datetime(d.Date,dayfirst=True,format='mixed',errors='coerce')
    d=d.dropna(subset=['date','HomeTeam','AwayTeam','FTHG','FTAG']).loc[lambda x:x.FTR.isin(['H','D','A'])].drop_duplicates(['date','HomeTeam','AwayTeam']).sort_values('date').reset_index(drop=True)
    d=d[d.date<pd.Timestamp('2026-12-26')].reset_index(drop=True)
    ratings={}; features={}; form={}; dynamic={}
    def get(t,k): return form.get((t,k),np.zeros(2))
    def update(t,k,gf,ga): form[t,k]=.85*get(t,k)+.15*np.array([gf-1.3,ga-1.3])
    for day,g in d.groupby('date'):
        for i,r in g.iterrows():
            features[i]=ratings.get(r.HomeTeam,1450)-ratings.get(r.AwayTeam,1450)
            H,A=r.HomeTeam,r.AwayTeam
            dynamic[i]=[get(H,'all')[0]+get(A,'all')[1],get(A,'all')[0]+get(H,'all')[1],get(H,'home')[0]+get(A,'away')[1],get(A,'away')[0]+get(H,'home')[1]]
        for i,r in g.iterrows():
            h=ratings.get(r.HomeTeam,1450); a=ratings.get(r.AwayTeam,1450)
            delta=20*({'H':1,'D':.5,'A':0}[r.FTR]-1/(1+10**(-(h-a+60)/400)))
            ratings[r.HomeTeam]=h+delta; ratings[r.AwayTeam]=a-delta
            for k in ['all','home']: update(r.HomeTeam,k,r.FTHG,r.FTAG)
            for k in ['all','away']: update(r.AwayTeam,k,r.FTAG,r.FTHG)
    ix={t:i for i,t in enumerate(sorted(set(d.HomeTeam)|set(d.AwayTeam)))}
    n=len(ix); h=d.HomeTeam.map(ix).values; a=d.AwayTeam.map(ix).values
    y=d[['FTHG','FTAG']].values; actual=d.FTR.map({'H':0,'D':1,'A':2}).values
    dates=d.date.values; elo=pd.Series(features).sort_index().values/400
    X=np.array([dynamic[i] for i in range(len(d))])
    def fit(mask,half,reg,useelo,useform):
        H,A=h[mask],a[mask]; Y=y[mask]; E=elo[mask]*useelo; F=X[mask]*useform
        w=2**(-((dates[mask].max()-dates[mask])/np.timedelta64(1,'D'))/half)
        def obj(b):
            at=b[:n]; de=b[n:2*n]; z=b[2*n:]
            l=np.column_stack([z[0]+z[1]+at[H]+de[A]+z[2]*E,z[0]+at[A]+de[H]-z[2]*E])
            l+=np.column_stack([z[3]*F[:,0]+z[4]*F[:,2],z[3]*F[:,1]+z[4]*F[:,3]])
            mu=np.exp(l); err=(mu-Y)*w[:,None]; grad=np.zeros_like(b)
            np.add.at(grad[:n],H,err[:,0]); np.add.at(grad[:n],A,err[:,1]); np.add.at(grad[n:2*n],A,err[:,0]); np.add.at(grad[n:2*n],H,err[:,1])
            grad[2*n:]=[err.sum(),err[:,0].sum(),((err[:,0]-err[:,1])*E).sum(),(err[:,0]*F[:,0]+err[:,1]*F[:,1]).sum(),(err[:,0]*F[:,2]+err[:,1]*F[:,3]).sum()]
            grad[-2:]+=20*b[-2:]
            grad[:2*n]+=2*reg*b[:2*n]
            return ((mu-Y*l)*w[:,None]).sum()+reg*(b[:2*n]**2).sum()+10*(b[-2:]**2).sum(),grad
        result=minimize(obj,np.zeros(2*n+5),jac=True,method='L-BFGS-B')
        if not result.success: raise RuntimeError(result.message)
        return result.x
    def run(start,end,c):
        half,reg,useelo,rho,useform=c; out=[]; last=None
        for i in np.where((dates>=np.datetime64(start))&(dates<np.datetime64(end)))[0]:
            day=dates[i]; week=day.astype('datetime64[W]')
            if last!=week: b=fit(dates<day,half,reg,useelo,useform); last=week
            z=b[2*n:]; E=elo[i]*useelo; H=h[i]; A=a[i]
            lh=np.exp(z[0]+z[1]+b[H]+b[n+A]+z[2]*E+useform*(z[3]*X[i,0]+z[4]*X[i,2])); la=np.exp(z[0]+b[A]+b[n+H]-z[2]*E+useform*(z[3]*X[i,1]+z[4]*X[i,3]))
            m=np.outer(poisson.pmf(np.arange(20),lh),poisson.pmf(np.arange(20),la))
            m[0,0]*=1-lh*la*rho; m[0,1]*=1+lh*rho; m[1,0]*=1+la*rho; m[1,1]*=1-rho
            m=np.maximum(m,0); p=np.array([np.tril(m,-1).sum(),np.trace(m),np.triu(m,1).sum()]); out.append((i,p/p.sum()))
        return out
    def metrics(rows):
        if not rows:return None
        idx=np.array([i for i,p in rows]); p=np.array([p for i,p in rows]); t=actual[idx]
        return dict(n=len(t),accuracy=float((p.argmax(1)==t).mean()),logloss=float(-np.log(np.clip(p[np.arange(len(t)),t],1e-15,1)).mean()),brier=float(((p-np.eye(3)[t])**2).sum(1).mean()))
    configs=[(365,8,0,0),(365,8,1,-.08),(180,8,1,-.08),(730,12,1,-.08),(365,20,1,-.04),(365,8,1,0)]
    configs=[(*c,f) for c in configs for f in (0,1)]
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
    return dict(total=len(d),configs=configs,validation=val,best=best,test=metrics(rows),paired=metrics(paired),market=metrics(market))

if __name__=='__main__':
    Path('reports').mkdir(exist_ok=True)
    results={}
    for code in 'E0 E1 SP1 D1 I1 F1 N1 P1 B1 T1 SC0'.split():
        results[code]=evaluate(code)
        print(code,json.dumps(results[code]),flush=True)
    Path('reports/results.json').write_text(json.dumps(results,indent=2))
