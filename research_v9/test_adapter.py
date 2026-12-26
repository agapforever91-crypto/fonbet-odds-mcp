"""Synthetic translation of the user's prior manual JSON for schema/unit testing only.
This is not an Apify response or newly registered forecast."""
import os,json,unittest,copy
from datetime import datetime,timezone
from pathlib import Path
from audit_adapter import audit,utc
V73=Path(os.environ['FONBET_TEST_V73']).resolve(); V8=Path(os.environ['FONBET_TEST_V8_CODE']).resolve(); S=V73/'source'; M=V73/'frozen/FonBet_0.8'; T=utc('2026-12-26T11:37:36.563236+00:00')
def make_rows(raw):
 roots={int(r['event_id']) for r in __import__('csv').DictReader((V73/'output/fixtures.csv').read_text(encoding='utf-8').splitlines())};blocks={b['e']:b['factors'] for b in raw['customFactors']};out=[]
 for e in raw['events']:
  if e['id'] not in roots:continue
  eid=e['id'];out.append({'recordType':'event','eventId':eid,'event':e,'isLive':False,'scrapedAt':'2026-12-26T11:32:36.264672+00:00','startTimeIso':datetime.fromtimestamp(e['startTime'],timezone.utc).isoformat(),'odds':[{'eventId':eid,'factorId':f['f'],'value':f['v'],'param':f.get('p'),'paramText':f.get('pt'),'blocked':f.get('b',False)} for f in blocks[eid] if 'v' in f]})
 return out
class Tests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.raw=json.loads((S/'listBase (4).json').read_text());cls.rows=make_rows(cls.raw)
 def test_all_90_and_models(self):
  r,computed=audit(self.rows,self.raw,S,M,V8,T);self.assertEqual(r['matches'],169);self.assertEqual(r['reference_verified_ids'],90);self.assertEqual(r['observed_ids'],90);self.assertEqual(len(r['leagues']),11);self.assertEqual(r['calculated_outcomes'],9394);self.assertFalse(r['provider_current_catalog_version_verified']);self.assertEqual(r['new_forecasts'],0);self.assertTrue(all(x['research_status'].startswith('AUDIT_ONLY') for x in computed));print('SYNTHETIC SCHEMA REPLAY',json.dumps(r,ensure_ascii=False))
 def test_wrong_event_and_sub_event(self):
  row=copy.deepcopy(self.rows[0]);row['event']['team1Id']=-1  # isolate from reference dict
  r,_=audit([row],self.raw,S,M,V8,T);self.assertEqual(r['matches'],0);self.assertEqual(r['excluded']['identity_conflict'],1)
  row=copy.deepcopy(self.rows[0]);row['odds']=[{**row['odds'][0],'eventId':-1}];r,_=audit([row],self.raw,S,M,V8,T);self.assertEqual(r['calculated_outcomes'],0);self.assertEqual(r['excluded']['subevent_or_invalid_odds'],1)
 def test_bad_catalog(self):
  with self.assertRaisesRegex(ValueError,'reference catalog'):audit(self.rows,{**self.raw,'catalogTablesVersion':999},S,M,V8,T)
if __name__=='__main__':unittest.main()
