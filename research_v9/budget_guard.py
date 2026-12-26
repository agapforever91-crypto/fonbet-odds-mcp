"""Offline budget authorization guard. Does not launch an Actor or make network requests.
A local reservation is not a platform spending limit. Unknown actual spend, credit,
provider permission, all-inclusive cap or proxy fallback status blocks every run.
"""
from dataclasses import dataclass,field
from datetime import datetime,timedelta,timezone
from decimal import Decimal,ROUND_CEILING
LIMIT=5_000_000  # integer micro-USD
START=8_000;ROW=2_000;DETAIL=800

def usd(value):
 d=Decimal(str(value))
 if not d.is_finite() or d<0:raise ValueError('invalid USD')
 return int((d*1_000_000).to_integral_value(rounding=ROUND_CEILING))

def estimate(rows,details=True):
 if type(rows) is not int or rows<1:raise ValueError('bounded positive row count required')
 return START+rows*(ROW+(DETAIL if details else 0))

@dataclass
class Gate:
 start:datetime
 prior_charges:int|None=None
 credit_remaining:int|None=None
 provider_permission_ref:str=''
 no_access_fallback_verified:bool=False
 all_in_platform_cap_verified:bool=False
 pending:dict=field(default_factory=dict)
 final:dict=field(default_factory=dict)
 halted:bool=False
 def __post_init__(self):
  if self.start.tzinfo is None:raise ValueError('timezone required')
 def reserve(self,slot,cap,now):
  if self.halted or not self.start<=now<self.start+timedelta(days=4):raise RuntimeError('experiment stopped/outside four days')
  if not (self.provider_permission_ref.strip() and self.no_access_fallback_verified and self.all_in_platform_cap_verified):raise RuntimeError('permission, fallback and all-in platform cap must be verified')
  if type(self.prior_charges) is not int or self.prior_charges<0 or type(self.credit_remaining) is not int or self.credit_remaining<0:raise RuntimeError('exact prior charge and remaining credits required')
  if self.pending:raise RuntimeError('previous run unresolved; no retries until reconciled')
  if slot in self.final:raise RuntimeError('slot already completed')
  if type(cap) is not int or cap<START:raise ValueError('invalid all-in reservation')
  used=sum(self.final.values())
  if cap>min(LIMIT-self.prior_charges-used,self.credit_remaining-used):raise RuntimeError('budget exhausted; no start')
  self.pending[slot]=cap
  return cap
 def reconcile(self,slot,actual,*,settled=False):
  if slot not in self.pending:raise ValueError('unknown reservation')
  if not settled:return  # keep full reserve until billing settled, including failure/retry
  if type(actual) is not int or actual<0:raise ValueError('unknown charge')
  cap=self.pending.pop(slot);self.final[slot]=actual
  if actual>cap or self.prior_charges+sum(self.final.values())>=LIMIT: self.halted=True
  if actual>cap:raise RuntimeError('actual cost exceeded platform guarantee; halt')
