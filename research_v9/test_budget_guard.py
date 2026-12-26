import unittest
from datetime import datetime,timedelta,timezone
from budget_guard import Gate,estimate,usd,LIMIT
T=datetime(2026,12,27,4,tzinfo=timezone.utc)
def mock(**kw):
 d=dict(start=T,prior_charges=usd('.03'),credit_remaining=usd('4.97'),provider_permission_ref='SIMULATED ONLY',no_access_fallback_verified=True,all_in_platform_cap_verified=True);d.update(kw);return Gate(**d)
class Tests(unittest.TestCase):
 def test_no_access(self):
  for field,val in [('provider_permission_ref',''),('no_access_fallback_verified',False),('all_in_platform_cap_verified',False),('prior_charges',None),('credit_remaining',None)]:
   with self.assertRaises(RuntimeError):mock(**{field:val}).reserve('1',estimate(169),T)
 def test_cost(self):self.assertEqual(estimate(169),481200);self.assertEqual(estimate(169)*8,3849600)
 def test_pending(self):
  g=mock();g.reserve('1',estimate(169),T);g.reconcile('1',100,settled=False)
  with self.assertRaises(RuntimeError):g.reserve('2',estimate(169),T)
 def test_exact_limit(self):
  g=mock();g.reserve('1',usd('4.97'),T);g.reconcile('1',usd('4.97'),settled=True);self.assertTrue(g.halted)
  with self.assertRaises(RuntimeError):g.reserve('2',estimate(1),T)
 def test_cost_includes_previous(self):
  with self.assertRaises(RuntimeError):mock().reserve('1',usd('4.98'),T)
 def test_no_duplicate_slot(self):
  g=mock();g.reserve('1',estimate(1),T);g.reconcile('1',estimate(1),settled=True)
  with self.assertRaises(RuntimeError):g.reserve('1',estimate(1),T)
 def test_four_days(self):
  with self.assertRaises(RuntimeError):mock().reserve('1',estimate(1),T+timedelta(days=4))
 def test_overcharge_halt(self):
  g=mock();g.reserve('1',estimate(1),T)
  with self.assertRaises(RuntimeError):g.reconcile('1',estimate(1)+1,settled=True)
  self.assertTrue(g.halted)
if __name__=='__main__':unittest.main()
