import unittest
from dataclasses import replace
from unittest.mock import patch
from freefall.live.openai import OpenAIRealtimeBackend
from freefall.live.credit_fixture import *
from freefall.live.credit_budget import Budget, Grant

DONE = {"type":"response.done","response":{"id":"r","status":"completed","output":[{"type":"message","role":"assistant","content":[{"type":"output_text","text":"PONG"}]}],"usage":{
    "input_tokens":1,"output_tokens":1,"input_token_details":{"audio_tokens":1},
    "output_token_details":{"audio_tokens":1}}}}
SETUP = {"type":"session.updated","session":{"max_output_tokens":32}}
CREATED = {"type":"response.created","response":{"id":"r"}}
class Test(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.g=Grant("o","p",MODEL,100,200,10_000_000,100_000,40,"2026-12-17")
        self.b=Budget(":memory:",self.g)
        self.v=GrantOnlyFixture("o","p",100,200,True,True,True,True)
        self.a=OpenAIRealtimeBackend(api_key="synthetic",speak=True)
    def tearDown(self): self.b.db.close()
    async def test_native_production_connect_denied(self):
        with patch("freefall.live.openai.connect") as leak:
            with self.assertRaisesRegex(Exception,"OpenAI Live disabled"):
                await self.a.connect("dummy",[])
            leak.assert_not_called()
    async def test_no_voucher_stale_or_paid(self):
        for v, now in [(None,101),(self.v,140),(replace(self.v,no_payment_method=False),101)]:
            s=OfflineSocket()
            with self.assertRaises(Stop): await FixtureTurn(self.a,self.b,v,lambda:now,s).run("a",text="fixture")
            self.assertEqual((s.open_count,s.messages),(0,[]))
    async def test_one_explicit_turn_and_post_stop(self):
        s=OfflineSocket([SETUP,CREATED,DONE])
        f=FixtureTurn(self.a,self.b,self.v,lambda:101,s)
        self.assertEqual(await f.run("a",pcm=bytes(4800)),96)
        self.assertEqual([x["type"] for x in s.messages],
                         ["session.update","input_audio_buffer.append","input_audio_buffer.commit","response.create"])
        self.assertIsNone(s.messages[0]["session"]["audio"]["input"]["turn_detection"])
        self.assertNotIn("transcription",s.messages[0]["session"]["audio"]["input"])
        self.assertEqual(s.messages[0]["session"]["tool_choice"],"none")
        with self.assertRaises(Stop): await f._send({"type":"response.create"})
        self.assertEqual(len(s.messages),4)
    async def test_pre_reserve_write_denied(self):
        s=OfflineSocket()
        with self.assertRaises(Stop): await FixtureTurn(self.a,self.b,self.v,lambda:101,s)._send({"type":"response.create"})
        self.assertEqual((s.open_count,s.messages),(0,[]))
    async def test_budget_error_latches(self):
        s=OfflineSocket([{"type":"error","error":{"code":"credit_balance_exhausted"}}])
        with self.assertRaises(Stop): await FixtureTurn(self.a,self.b,self.v,lambda:101,s).run("a",text="fixture")
        self.assertTrue(s.closed)
        s2=OfflineSocket([SETUP,CREATED,DONE])
        with self.assertRaises(Stop): await FixtureTurn(self.a,self.b,self.v,lambda:101,s2).run("b",text="fixture")
        self.assertEqual(s2.open_count,0)
    async def test_partial_missing_usage_reserve_retained(self):
        s=OfflineSocket([SETUP,CREATED,{"type":"response.done","response":{"id":"r","status":"cancelled"}}])
        with self.assertRaises(Stop): await FixtureTurn(self.a,self.b,self.v,lambda:101,s).run("a",text="fixture")
        self.assertIn("reconciliation",self.b.status(101)["stopped_reason"])
    async def test_stale_after_open_has_no_writes(self):
        s=OfflineSocket()
        now=iter((101,140))
        with self.assertRaises(Stop): await FixtureTurn(self.a,self.b,self.v,lambda:next(now),s).run("a",text="fixture")
        self.assertEqual((s.open_count,s.messages,s.closed),(1,[],True))
    async def test_insufficient_reserve_before_open(self):
        b=Budget(":memory:",replace(self.g,balance=4_000_000))
        try:
            s=OfflineSocket()
            with self.assertRaises(Stop): await FixtureTurn(self.a,b,self.v,lambda:101,s).run("a",text="fixture")
            self.assertEqual(s.open_count,0)
        finally: b.db.close()
    async def test_wrong_cap_writes_no_input(self):
        s = OfflineSocket([{"type":"session.updated","session":{"max_output_tokens":"inf"}}])
        with self.assertRaises(Stop): await FixtureTurn(self.a,self.b,self.v,lambda:101,s).run("a",text="dummy")
        self.assertEqual([x["type"] for x in s.messages],["session.update"])
    async def test_unmatched_response_cannot_settle(self):
        s = OfflineSocket([SETUP,{"type":"response.created","response":{"id":"different"}},DONE])
        with self.assertRaises(Stop): await FixtureTurn(self.a,self.b,self.v,lambda:101,s).run("a",text="dummy")
        self.assertIn("reconciliation",self.b.status(101)["stopped_reason"])
    async def test_image_ga_envelope(self):
        import base64
        png=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==")
        s=OfflineSocket([SETUP,CREATED,DONE])
        await FixtureTurn(self.a,self.b,self.v,lambda:101,s).run("a",text="dummy",png=png)
        item=s.messages[1]["item"]
        self.assertEqual(item["content"][1],{"type":"input_image","image_url":"data:image/png;base64,"+base64.b64encode(png).decode()})
if __name__ == "__main__": unittest.main()
