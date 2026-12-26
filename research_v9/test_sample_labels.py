"""Read-only validation of a prior Actor sample (private fixture supplied separately)."""
import copy, os, unittest
from pathlib import Path
from audit_adapter import load, utc
from verify_actor_sample import check

class SampleTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.rows=load(os.environ['FONBET_ACTOR_SAMPLE']);cls.reference=load(os.environ['FONBET_REFERENCE']);cls.source=Path(os.environ['FONBET_SOURCE']);cls.models=Path(os.environ['FONBET_MODELS']);cls.v8=Path(os.environ['FONBET_V8_CODE']);cls.cutoff=utc('2026-12-26T12:30:26Z')
 def run_check(self,rows):return check(rows,self.reference,self.source,self.models,self.v8,self.cutoff)
 def test_actual_sample(self):
  r=self.run_check(self.rows);self.assertEqual((r['actor_odds_total'],r['observed_ids'],r['manual_reference_label_match'],r['manual_reference_param_match'],r['manual_reference_price_match']),(811,62,62,62,42));self.assertEqual(r['excluded'],{'unconfirmed_id':749});self.assertEqual(r['new_forecasts'],0);self.assertFalse(r['full_line_confirmed'])
 def test_wrong_side_label(self):
  x=copy.deepcopy(self.rows);next(o for o in x[0]['odds'] if o['factorId']==921)['outcome']='2';r=self.run_check(x);self.assertEqual(r['status'],'OFFLINE_AUDIT_REVIEW_REQUIRED_NO_REGISTRATION');self.assertEqual(len(r['label_conflicts']),1);self.assertEqual(r['new_forecasts'],0)

if __name__=='__main__':unittest.main()
