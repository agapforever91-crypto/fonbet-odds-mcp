"""Offline reproducibility checks. Never sends a provider request or publishes a forecast."""
import asyncio, json, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime,timezone
from capture_once import capture,read_raw,seed_check,read_ledger,fetch_approved,utc
from approved_feed import ApprovedFeed
from control_2230 import check
ROOT=Path(os.environ['FONBET_TEST_V73']).resolve()
SEED=ROOT/'output/goal_groups_ledger.jsonl'
S=ROOT/'source';M=ROOT/'frozen/FonBet_0.8'
RECEIPT=utc('2026-12-26T11:32:36.264672+00:00');T=utc('2026-12-26T11:37:36.563236+00:00')
class Tests(unittest.TestCase):
 @classmethod
 def setUpClass(cls): cls.raw,cls.sha=read_raw(S/'listBase (4).json');seed_check(SEED)
 def args(self,o,**kw): return dict(S=S,O=o,M=M,raw=self.raw,raw_sha=self.sha,RECEIVED=RECEIPT,prior_path=SEED,**kw)
 def test_no_provider_configuration(self):
  with self.assertRaisesRegex(RuntimeError,'zero upstream requests'):asyncio.run(fetch_approved(ApprovedFeed()))
 def test_replay_dedup(self):
  with tempfile.TemporaryDirectory() as td:
   out=Path(td);result=capture(**self.args(out,fixed_clock=T));self.assertEqual(result['matches'],169);self.assertEqual(result['duplicates'],4371);self.assertEqual(result['candidate_new_groups'],0);self.assertFalse((out/'goal_groups_ledger.jsonl').exists())
 def test_catalog_mismatch(self):
  with tempfile.TemporaryDirectory() as td:
   a=self.args(Path(td),fixed_clock=T);a['raw']={**self.raw,'catalogTablesVersion':999}
   with self.assertRaisesRegex(ValueError,'Catalog mismatch'):capture(**a)
 def test_stale_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   a=self.args(Path(td),fixed_clock=utc('2026-12-26T12:00:00Z'))
   with self.assertRaisesRegex(RuntimeError,'freshness'):capture(**a)
 def test_ledger_append_in_isolated_fixture(self):
  # Simulated historical clock ONLY inside disposable test fixture. It is not registration.
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);prior=d/'prior.jsonl';lines=SEED.read_bytes().splitlines(keepends=True);prior.write_bytes(b''.join(lines[:-1]));out=d/'out';out.mkdir();a=self.args(out);a['prior_path']=prior
   with patch('capture_once.now',return_value=T):r=capture(**a)
   self.assertEqual(r['new_group_count'],1);self.assertEqual(r['total_registered_groups'],4371);merged=out/'goal_groups_ledger.jsonl';self.assertTrue(merged.read_bytes().startswith(prior.read_bytes()));self.assertEqual(len(read_ledger(merged)),4371)
   self.assertEqual(read_ledger(merged)[-1]['group_id'],json.loads(lines[-1])['group_id'])
if __name__=='__main__':unittest.main()
