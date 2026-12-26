"""Cross-check user-provided 1X2 CSV against original raw JSON, no network."""
import argparse,csv,json,math,hashlib
from pathlib import Path
from collections import Counter
from datetime import datetime,timezone
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def prepare(raw_path, csv_path, aliases_path, observed_utc, output, report):
    raw=json.loads(Path(raw_path).read_text()); assert raw['fromVersion']==0, "required full snapshot"
    def index(rows,k):
        d={x[k]:x for x in rows}
        if len(d)!=len(rows): raise ValueError(f'duplicate {k}')
        return d
    ev=index(raw['events'],'id'); factors=index(raw['customFactors'],'e');sports=index(raw['sports'],'id')
    aliases={}; leagues={}
    for l,name,rus,eng in csv.reader(open(aliases_path,encoding='utf-8'),delimiter='\t'):
        if (l,rus) in aliases or (name in leagues and leagues[name]!=l):raise ValueError("ambiguous alias")
        aliases[l,rus]=eng;leagues[name]=l
    eligible=[];counts=Counter();by_league=Counter();excluded=[];seen=set(); seen_fixtures=set()
    rows=list(csv.DictReader(open(csv_path,encoding='utf-8-sig')))
    for r in rows:
        try:
            event_id=int(r['event_id'])
            if event_id in seen:raise ValueError('duplicate event')
            seen.add(event_id);e=ev[event_id];s=sports[e['sportId']]
            kickoff=datetime.fromtimestamp(e['startTime'],timezone.utc).isoformat()
            if (r['league'],r['home'],r['away'],r['start_utc'])!=(s['name'],e['team1'],e['team2'],kickoff):raise ValueError('CSV identity mismatch')
            # Full 1X2: exactly one unblocked ordinary factor per outcome; ignore promotional alternatives.
            fs=factors[event_id]['factors'];odds=[]
            for fid in (921,922,923):
                matches=[f for f in fs if f.get('f')==fid and not f.get('b') and f.get('p') is None and f.get('pt') in (None,'')]
                if len(matches)!=1:raise ValueError('ambiguous factor')
                val=float(matches[0]['v'])
                if not math.isfinite(val) or val<=1:raise ValueError('invalid odds')
                odds.append(val)
            if odds!=[float(r[k]) for k in ('odds_home','odds_draw','odds_away')]:raise ValueError('CSV odds mismatch')
            counts['raw_csv_verified']+=1
            if r['league'] not in leagues:raise ValueError('league outside 11')
            if not (e.get('place')=='line' and e.get('level')==1 and e.get('kind')==1 and e.get('rootKind')==1 and not e.get('parentId') and e.get('team1Id',0)>0 and e.get('team2Id',0)>0 and e['team1Id']!=e['team2Id']):
                raise ValueError('not ordinary root prematch fixture')
            l=leagues[r['league']]
            if (l,r['home']) not in aliases or (l,r['away']) not in aliases:raise ValueError('unverified team alias')
            h,a=aliases[l,r['home']],aliases[l,r['away']]
            key=(l,h,a,kickoff)
            if key in seen_fixtures:raise ValueError('duplicate fixture')
            seen_fixtures.add(key)
            eligible.append(dict(event_id=str(event_id),league=l,home=h,away=a,kickoff_utc=kickoff,
              snapshot_utc=observed_utc,market_source='USER_EXPORT_OBSERVED_AT_RECEIPT_NO_PROVIDER_TIMESTAMP sha256='+sha(raw_path),
              odds_H=odds[0],odds_D=odds[1],odds_A=odds[2]))
            by_league[l]+=1
        except (ValueError,KeyError,TypeError) as exc:
            reason=str(exc);counts[reason]+=1;excluded.append(dict(event_id=r.get('event_id'),league=r.get('league'),home=r.get('home'),away=r.get('away'),reason=reason))
    fields='event_id league home away kickoff_utc snapshot_utc market_source odds_H odds_D odds_A'.split()
    with open(output,'w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(eligible)
    result={'input_csv_rows':len(rows),'raw_packet_version':raw['packetVersion'],'raw_sha256':sha(raw_path),'csv_sha256':sha(csv_path),
    'observed_utc':observed_utc,'source_timestamp_known':False,'prepared':len(eligible),'by_league':dict(by_league),'counts':dict(counts),'excluded':excluded}
    Path(report).write_text(json.dumps(result,ensure_ascii=False,indent=2)); return result
if __name__=='__main__':
    p=argparse.ArgumentParser()
    for arg in ('raw','csv','aliases','observed','output','report'):p.add_argument('--'+arg,required=True)
    a=p.parse_args();r=prepare(a.raw,a.csv,a.aliases,a.observed,a.output,a.report);print(json.dumps({k:v for k,v in r.items() if k!='excluded'},ensure_ascii=False,indent=2))
