"""Research-only probability inference for fixed-cutoff 0.8 component snapshots."""
import argparse,json
from pathlib import Path
import numpy as np
from scipy.stats import poisson
import joblib

def dynamic_predict(snapshot,H,A):
    p=snapshot['params']; ix=snapshot['team_index']; n=len(ix)
    if H not in ix or A not in ix: raise ValueError('Unseen team: dynamic model requires trained team index')
    state=snapshot['form']; rating=snapshot['ratings']
    def get(t,k):return state.get((t,k),np.zeros(2))
    half,reg,useelo,rho,useform=snapshot['meta']['selected_config']; z=p[2*n:]
    E=(rating.get(H,1450)-rating.get(A,1450))/400*useelo
    X=[get(H,'all')[0]+get(A,'all')[1],get(A,'all')[0]+get(H,'all')[1],get(H,'home')[0]+get(A,'away')[1],get(A,'away')[0]+get(H,'home')[1]]
    h,a=ix[H],ix[A]
    lh=np.exp(z[0]+z[1]+p[h]+p[n+a]+z[2]*E+useform*(z[3]*X[0]+z[4]*X[2])); la=np.exp(z[0]+p[a]+p[n+h]-z[2]*E+useform*(z[3]*X[1]+z[4]*X[3]))
    m=np.outer(poisson.pmf(np.arange(20),lh),poisson.pmf(np.arange(20),la))
    m[0,0]*=1-lh*la*rho; m[0,1]*=1+lh*rho; m[1,0]*=1+la*rho; m[1,1]*=1-rho
    m=np.maximum(m,0); p=np.array([np.tril(m,-1).sum(),np.trace(m),np.triu(m,1).sum()])
    return p/p.sum()
def boost_predict(snapshot,H,A):
    state=snapshot['state']; rating=snapshot['rating']; model=snapshot['model']
    def get(t,k):return state.get((t,k),np.full(16,np.nan))
    x=np.r_[get(H,'all'),get(A,'all'),get(H,'home'),get(A,'away'),rating.get(H,1450)-rating.get(A,1450)][snapshot['cols']]
    assert list(model.classes_)==[0,1,2]
    return model.predict_proba(x[None,:])[0]

def load_pair(folder,league):
    return [joblib.load(Path(folder)/f'{league}_{c}.joblib') for c in ('dynamic','boosting')]
def predict(folder,league,home,away):
    d,b=load_pair(folder,league)
    a=dynamic_predict(d,home,away); z=boost_predict(b,home,away)
    w=.8781355611303937
    return {'dynamic':a.tolist(),'boosting':z.tolist(),'ensemble08':(w*a+(1-w)*z).tolist()}
def smoke(folder,league):
    d,b=load_pair(folder,league)
    assert d['meta']['n_training']==b['meta']['n_training']
    teams=sorted(set(d['team_index'])&set(b['rating']))
    H,A=teams[-2:]
    result=predict(folder,league,H,A)
    for p in result.values():
        assert len(p)==3 and np.isfinite(p).all() and (np.array(p)>=0).all() and np.isclose(sum(p),1,atol=1e-12)
    return dict(league=league,test_pair=[H,A],label='Synthetic smoke test only, not a forecast of a scheduled match',metadata=[d['meta'],b['meta']],probabilities=result)
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--models',default='models');ap.add_argument('league');ap.add_argument('--smoke',action='store_true');ap.add_argument('--home');ap.add_argument('--away');args=ap.parse_args()
    print(json.dumps(smoke(args.models,args.league) if args.smoke else predict(args.models,args.league,args.home,args.away),indent=2))
