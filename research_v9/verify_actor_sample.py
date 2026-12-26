"""Compare a *saved* Actor export against the frozen approved ID catalog and manual line.
No network calls, new forecasts, registration, or mathematical changes.
This verifies sample semantics only, not current source permissions or completeness.
"""
import argparse, csv, json
from pathlib import Path
from audit_adapter import audit, load, utc, sha

LABELS = {
 '1x2_dc': {'H':('Исходы','1'), 'D':('Исходы','X'), 'A':('Исходы','2'),
            'HD':('Исходы','1X'), 'HA':('Исходы','12'), 'DA':('Исходы','X2')},
 'handicap': {'home':('Фора','1'), 'away':('Фора','2')},
 'total': {'over':('Тотал','Б'), 'under':('Тотал','М')},
 'home_total': {'over':('Инд. тоталы-1','Б'), 'under':('Инд. тоталы-1','М')},
 'away_total': {'over':('Инд. тоталы-2','Б'), 'under':('Инд. тоталы-2','М')},
 'BTTS': {'yes':('Забьют - не забьют','Обе забьют: Да'), 'no':('Забьют - не забьют','Обе забьют: нет')},
}

def check(rows, reference, source, models, v8, cutoff):
    report, computed = audit(rows,reference,source,models,v8,cutoff)
    approved = {int(r['factor_id']):r for r in csv.DictReader((source/'factor_90_verified.csv').read_text(encoding='utf-8').splitlines()) if r['status']=='VERIFIED_FOR_FROZEN_SNAPSHOT'}
    blocks = {b['e']:b['factors'] for b in reference['customFactors']}
    accepted = {(r['event_id'],r['factor_id']) for r in computed}
    label_conflicts=[]; label_match=0; parameter_match=0; price_match=0; missing_ref=0; ref_conflicts=[]; catalog_label_missing=0
    for row in rows:
        event_id=row.get('eventId'); ref = {f['f']:f for f in blocks.get(event_id,[])}
        for o in row.get('odds',[]):
            fid=o.get('factorId')
            if o.get('eventId')!=event_id or (event_id,fid) not in accepted: continue
            c=approved[fid]; expect=LABELS.get(c['market_family'],{}).get(c['side'])
            got=(o.get('marketName'),o.get('outcome'))
            if expect is None: catalog_label_missing+=1
            elif got==expect: label_match+=1
            else: label_conflicts.append({'event_id':event_id,'factor_id':fid,'expected':expect,'actual':got})
            f=ref.get(fid)
            if f is None:missing_ref+=1;continue
            if (f.get('p'),f.get('pt'))==(o.get('param'),o.get('paramText')):parameter_match+=1
            else:ref_conflicts.append({'event_id':event_id,'factor_id':fid})
            if f.get('v')==o.get('value'):price_match+=1
    report.update({'manual_reference_label_match':label_match,'manual_reference_param_match':parameter_match,'manual_reference_price_match':price_match,'manual_reference_id_missing':missing_ref,'label_conflicts':label_conflicts,'reference_param_conflicts':ref_conflicts,'label_mapping_not_covered':catalog_label_missing,
       'actor_rows':len(rows),'actor_odds_total':sum(len(r.get('odds',[])) for r in rows),'actor_subevents_total':sum(len(r.get('subEvents',[])) for r in rows),'actor_nested_odds_total':sum(len(s.get('odds',[])) for r in rows for s in r.get('subEvents',[])),
       'price_changes_not_model_errors':True})
    if label_conflicts or ref_conflicts or catalog_label_missing:
        report['status']='OFFLINE_AUDIT_REVIEW_REQUIRED_NO_REGISTRATION'
    return report

def main():
    p=argparse.ArgumentParser(); p.add_argument('--actor-export',type=Path,required=True);p.add_argument('--reference',type=Path,required=True);p.add_argument('--source-dir',type=Path,required=True);p.add_argument('--models',type=Path,required=True);p.add_argument('--v8-code',type=Path,required=True);p.add_argument('--audit-cutoff', required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    r=check(load(a.actor_export),load(a.reference),a.source_dir,a.models,a.v8_code,utc(a.audit_cutoff));r['actor_export_sha256']=sha(a.actor_export);r['reference_sha256']=sha(a.reference)
    a.output.write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n');print(json.dumps(r,ensure_ascii=False))
    if r['status'].endswith('REVIEW_REQUIRED_NO_REGISTRATION'):raise SystemExit(2)
if __name__=='__main__':main()
