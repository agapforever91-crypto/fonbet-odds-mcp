import asyncio
import copy
import os
import time
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import httpx
from fonbet_mcp.approved_feed import ApprovedFeed, FeedUnavailable, validate_payload

def now():return datetime.now(timezone.utc)
def raw():
    return {"packetVersion":1,"fromVersion":0,"events":[{"id":7,"sportId":1,"place":"line","level":1,"startTime":int((now()+timedelta(days=1)).timestamp()),"team1":"A","team2":"B"}],"sports":[{"id":1,"name":"Football","kind":"sport"}],"customFactors":[{"e":7,"factors":[{"f":921,"v":2.0}]}]}
def envelope(p=None,at=None):return {"as_of_utc":(at or now()).isoformat(),"payload":p or raw()}
def resp(p=None,status=200,headers=None):return httpx.Response(status,json=envelope() if p is None else p,headers=headers)
def html(txt="<html>Unknown</html>",status=200):
    return httpx.Response(status,text=txt,headers={"content-type":"text/html"})

class Tests(unittest.IsolatedAsyncioTestCase):
    def make(self,steps,**kw):
        calls=[]
        async def handler(request):
            calls.append(request)
            if not steps: self.fail("unexpected external request")
            x=steps.pop(0)
            if isinstance(x,BaseException):raise x
            if callable(x):return await x(request)
            return x
        opts={"url":"https://approved.example/feed","approval_ref":"test-only-mock","transport":httpx.MockTransport(handler)}
        opts.update(kw);return ApprovedFeed(**opts),calls
    async def unavailable(self,client):
        with self.assertRaises(FeedUnavailable):await client.current_line()
    async def test_unconfigured_never_requests(self):
        for kw in [{"url":"","approval_ref":""},{"approval_ref":""}]:
            c,calls=self.make([],**kw);await self.unavailable(c);self.assertEqual(c.health()["status"],"not_ready");self.assertFalse(calls)
    async def test_cache_and_real_readiness(self):
        c,calls=self.make([resp()]);self.assertEqual(c.health()["status"],"not_ready")
        responses=await asyncio.gather(*[c.current_line() for _ in range(10)])
        self.assertTrue(all(x["packetVersion"]==1 for x in responses));self.assertEqual(len(calls),1)
        self.assertEqual(c.health()["status"],"fresh");self.assertEqual(c.health()["event_count"],1)
        c._cache=(c._cache[0],now()-timedelta(minutes=20),c._cache[2],c._cache[3])
        self.assertEqual(c.health()["status"],"not_ready");await self.unavailable(c);self.assertEqual(len(calls),1)
    async def test_html_latches_forever_no_rotation(self):
        for x,kind in [(html(),"html_unknown"),(html("<html>verify you are human</html>"),"challenge_indicated"),
                       (html("<html>not available in your country</html>"),"regional_restriction_indicated"),(html("<html>Access denied</html>"),"access_denial_indicated")]:
            c,calls=self.make([x]);await self.unavailable(c);c._next_try=0;await self.unavailable(c)
            self.assertIn(kind,c.health()["reason"]);self.assertEqual(len(calls),1)
    async def test_http_restrictions_and_redirect(self):
        for code in (301,401,403,451):
            c,calls=self.make([resp({},status=code)]);await self.unavailable(c);c._next_try=0;await self.unavailable(c);self.assertEqual(len(calls),1)
    async def test_503_html_never_retries(self):
        c,calls=self.make([httpx.Response(503,text="<html>access denied</html>",headers={"content-type":"text/html","Retry-After":"60"})])
        await self.unavailable(c);c._next_try=0;await self.unavailable(c);self.assertEqual(len(calls),1)
    async def test_rate_limit_respects_retry_after(self):
        c,calls=self.make([resp({},status=429,headers={"Retry-After":"1200"})]);await self.unavailable(c);await self.unavailable(c)
        self.assertGreaterEqual(c.health()["next_retry_seconds"],1199);self.assertEqual(len(calls),1)
    async def test_transport_recovery_and_exponential_backoff(self):
        c,calls=self.make([httpx.ConnectTimeout("mock"),resp({},status=502),lambda_req_response])
        await self.unavailable(c);n=c.health()["next_retry_seconds"];await self.unavailable(c);self.assertEqual(len(calls),1)
        c._next_try=0;await self.unavailable(c);self.assertGreater(c.health()["next_retry_seconds"],n)
        c._next_try=0;self.assertEqual((await c.current_line())["packetVersion"],1)
        self.assertEqual(c.health()["status"],"fresh");self.assertEqual(len(calls),3)
    async def test_stale_untrusted_timestamp(self):
        for t in (now()-timedelta(minutes=10),now()+timedelta(minutes=10)):
            c,calls=self.make([resp(envelope(at=t))]);await self.unavailable(c);self.assertEqual(c.health()["status"],"not_ready")
    async def test_bad_payloads(self):
        bad=[]
        p=raw();p["fromVersion"]=1;bad.append(p)
        p=raw();p["events"]*=2;bad.append(p)
        p=raw();p["customFactors"]*=2;bad.append(p)
        p=raw();p["events"][0]["startTime"]=1;bad.append(p)
        p=raw();p["customFactors"][0]["e"]=999;bad.append(p)
        p=raw();p["customFactors"][0]["factors"][0]["v"]=1;bad.append(p)
        for p in bad:
            c,calls=self.make([resp(envelope(p))]);await self.unavailable(c)
            self.assertEqual(c.health()["status"],"not_ready")
    async def test_regression_and_inconsistency(self):
        t=now();p=raw();q=copy.deepcopy(p);q["packetVersion"]=2
        for second in (resp(envelope(q,at=t)),resp(envelope(q,at=t-timedelta(seconds=1)))):
            c,calls=self.make([resp(envelope(p,at=t)),second]);await c.current_line()
            c._next_try=0;c._cache=(c._cache[0],c._cache[1],c._cache[2],0)
            await self.unavailable(c);self.assertEqual(c.health()["status"],"not_ready")
    async def test_event_requires_separate_approval(self):
        c,calls=self.make([])
        with self.assertRaisesRegex(FeedUnavailable,"separately approved"):await c.event_view(7)
        self.assertFalse(calls)
    async def test_deadline(self):
        async def slow(_):await asyncio.sleep(2);return resp()
        c,calls=self.make([slow],timeout=1);start=time.monotonic();await self.unavailable(c)
        self.assertLess(time.monotonic()-start,1.5);self.assertEqual(c.health()["status"],"not_ready")
    async def test_server_readiness_and_entrypoint(self):
        from fonbet_mcp import server
        with patch.object(server,"client",self.make([],url="",approval_ref="")[0]):
            tr=httpx.ASGITransport(app=server.mcp.streamable_http_app())
            async with httpx.AsyncClient(transport=tr,base_url="http://testserver") as c:
                self.assertEqual((await c.get("/health")).status_code,200)
                ready=await c.get("/line-health");self.assertEqual(ready.status_code,503);self.assertEqual(ready.json()["source"],"not_configured")
            with self.assertRaises(FeedUnavailable):await server.fonbet_search_events("Football")
        client,calls=self.make([resp()])
        with patch.object(server,"client",client):
            self.assertEqual((await server.fonbet_search_events("Football"))[0]["event_id"],7)
            self.assertEqual((await server.fonbet_line_status())["status"],"fresh")

async def lambda_req_response(_):return resp()
if __name__=="__main__":unittest.main(verbosity=2)
