"""Offline football score-distribution research. No network or wager execution."""
import numpy as np
from scipy.stats import poisson

def rates(snapshot,H,A):
    p=np.asarray(snapshot['params'],float); ix=snapshot['team_index']; n=len(ix)
    if H not in ix or A not in ix or H==A: raise ValueError('Unknown or identical teams')
    state=snapshot['form']; rating=snapshot['ratings']
    def get(t,k):return state.get((t,k),np.zeros(2))
    half,reg,useelo,rho,useform=snapshot['meta']['selected_config']; z=p[2*n:]
    E=(rating.get(H,1450)-rating.get(A,1450))/400*useelo
    X=[get(H,'all')[0]+get(A,'all')[1],get(A,'all')[0]+get(H,'all')[1],get(H,'home')[0]+get(A,'away')[1],get(A,'away')[0]+get(H,'home')[1]]
    h,a=ix[H],ix[A]
    lh=np.exp(z[0]+z[1]+p[h]+p[n+a]+z[2]*E+useform*(z[3]*X[0]+z[4]*X[2]))
    la=np.exp(z[0]+p[a]+p[n+h]-z[2]*E+useform*(z[3]*X[1]+z[4]*X[3]))
    return float(lh),float(la),rho

def matrix_from_rates(lh,la,rho):
    if not np.isfinite([lh,la,rho]).all() or min(lh,la)<=0: raise ValueError('Invalid rates')
    # Preserve original v0.8 convention, including clipping, with diagnostics.
    tail=float(poisson.sf(19,lh)+poisson.sf(19,la))
    if tail>1e-6: raise ValueError('Original grid truncation exceeds tolerance')
    m=np.outer(poisson.pmf(np.arange(20),lh),poisson.pmf(np.arange(20),la))
    m[0,0]*=1-lh*la*rho; m[0,1]*=1+lh*rho; m[1,0]*=1+la*rho; m[1,1]*=1-rho
    clipped=float(-np.minimum(m,0).sum()); m=np.maximum(m,0)
    if not np.isfinite(m).all() or m.sum()<=0: raise ValueError('Invalid matrix')
    return m/m.sum(),{'tail_bound':tail,'clipped_mass':clipped}

def score_matrix(snapshot,H,A):
    return matrix_from_rates(*rates(snapshot,H,A))[0]

def validate(m):
    m=np.asarray(m,dtype=float)
    if m.ndim!=2 or min(m.shape)==0 or not np.isfinite(m).all() or (m<0).any() or not np.isclose(m.sum(),1,rtol=0,atol=1e-10):
        raise ValueError('Invalid score distribution')
    return m

def probabilities(m):
    m=validate(m); h,a=np.indices(m.shape); t=h+a; d=h-a
    def prob(mask): return float(m[mask].sum())
    out={'H':prob(d>0),'D':prob(d==0),'A':prob(d<0),'HD':prob(d>=0),'HA':prob(d!=0),'DA':prob(d<=0),'BTTS_yes':prob((h>0)&(a>0)),'BTTS_no':prob((h==0)|(a==0))}
    for name,x in [('total',t),('home_total',h),('away_total',a)]:
        for k in range(7):
            line=k+.5
            out[f'{name}_over_{line}']=prob(x>line)
            out[f'{name}_under_{line}']=prob(x<line)
    for k in range(-3,4):
        out[f'european_home_{k}']=prob(d+k>0)
        out[f'european_draw_{k}']=prob(d+k==0)
        out[f'european_away_{k}']=prob(d+k<0)
    for i in range(6):
        for j in range(6): out[f'score_{i}_{j}']=prob((h==i)&(a==j))
    out['score_other']=prob((h>=6)|(a>=6))
    return out

LABELS=('win','half_win','push','half_loss','loss')
def settlement(h,a,market,line,side):
    if not np.isfinite(line): raise ValueError('Invalid line')
    q=round(line*4)
    if not np.isclose(line*4,q,rtol=0,atol=1e-9): raise ValueError('Expected quarter-goal line')
    if market=='handicap' and side in ('home','away'):
        x=h-a if side=='home' else a-h
    elif market in ('total','home_total','away_total') and side in ('over','under'):
        if line<0: raise ValueError('Negative total')
        x={'total':h+a,'home_total':h,'away_total':a}[market]
    else: raise ValueError('Invalid market or side')
    legs=[q] if q%2==0 else [q-1,q+1]
    scores=[np.sign(4*x+l) if market=='handicap' else np.sign((1 if side=='over' else -1)*(4*x-l)) for l in legs]
    return sum(scores)/len(scores)

def asian_distribution(m,market,line,side):
    m=validate(m); h,a=np.indices(m.shape)
    result=settlement(h,a,market,line,side)
    return {name:float(m[result==v].sum()) for name,v in zip(LABELS,(1,.5,0,-.5,-1))}

def resolved_share(dist):
    """Probability of a winning resolved unit, excluding returned fractions.
    A two-price market cannot identify five settlement-category probabilities."""
    w=dist['win']+.5*dist['half_win']; l=dist['loss']+.5*dist['half_loss']
    return w/(w+l) if w+l else None
