"""No external network or real secrets. Exercise the same host used by the GUI."""
import asyncio
import base64
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from freefall.live.credit_budget import Stop
from freefall.live.credit_fixture import MODEL, RESERVE
from freefall.live.guarded_transport import BillingReadback, URL
from freefall.live.windows_guard import Observer, Pilot, DOMAIN, encode, FLOOR
from freefall.live.windows_host import HEADER, read_input
from test_boundary import DONE, CREATED


class Socket:
    def __init__(self):
        self.events = asyncio.Queue()
        self.sent = []
        self.closed = False
        self.stall = False
        self.bad = False
        self.disconnect = False
        self.responding = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def send(self, line):
        obj = json.loads(line)
        self.sent.append(obj)
        if obj["type"]=="session.update":
            self.session = obj["session"].copy()
            self.session["model"]=MODEL
            if self.bad:
                self.session["tools"]=[{"type":"function"}]
            await self.events.put(dict(type="session.updated",session=self.session))
        if obj["type"]=="response.create":
            self.responding.set()
            if self.stall or self.disconnect:
                return
            rid = "r-voice" if self.session["output_modalities"]==["audio"] else "r"
            await self.events.put(dict(type="response.created", response={"id":rid}))
            if self.session["output_modalities"]==["audio"]:
                await self.events.put(dict(type="response.output_audio.delta", response_id=rid,
                                           delta=base64.b64encode(bytes(1440)).decode()))
            await self.events.put(dict(type="response.done", response={**DONE["response"], "id":rid}))

    async def recv(self):
        if self.disconnect and self.responding.is_set():
            raise OSError("synthetic disconnect")
        return json.dumps(await self.events.get())


class WindowsGuardTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.signer=Ed25519PrivateKey.generate()
        self.now=100
        self.observer=Observer(self.root,"org","proj",self.signer.public_key().public_bytes_raw(),lambda:self.now)
        self.a=BillingReadback("org","proj",MODEL,39_000_000,100,800,True,True,True,True)
        self.calls=[]
        self.socket=Socket()

    def sign(self,a):
        body=encode(a)
        self.observer.path.write_bytes(self.signer.sign(DOMAIN+body)+body)

    def make(self):
        def read(target):
            self.calls.append("vault")
            pending = pilot.budget.db.execute("select reserved from turns where actual is null").fetchone()
            self.assertEqual(pending,(RESERVE,))
            return dict(Type=1,TargetName=target,CredentialBlob=("sk-"+"proj-"+"fixture"*5).encode())
        def dial(url,additional_headers):
            self.calls.append("dial")
            self.assertEqual(url,URL)
            self.assertEqual(additional_headers["OpenAI-Project"],"proj")
            self.assertEqual(additional_headers["OpenAI-Organization"],"org")
            return self.socket
        pilot=Pilot(self.root,self.observer,read=read,dial=dial)
        self.addCleanup(pilot.close)
        return pilot

    async def refuse(self):
        p=self.make()
        self.assertEqual(p.status()["safe"],0)
        with self.assertRaises(Stop):
            await p.run("probe")
        self.assertEqual(self.calls,[])

    async def test_unknown_forged_and_expired(self):
        await self.refuse()
        self.observer.path.write_bytes(encode(self.a))
        await self.refuse()
        for field in ("no_payment_method","no_auto_recharge","no_purchased_credit","no_postpaid_billing"):
            self.sign(replace(self.a,**{field:False}))
            await self.refuse()
        for a in (replace(self.a,project="other"),replace(self.a,checked_at=40),
                  replace(self.a,expires_at=90),replace(self.a,checked_at=105),
                  replace(self.a,observed_balance_micros=FLOOR+RESERVE-1)):
            self.sign(a)
            await self.refuse()

    async def test_probe_then_explicit_new_observation_and_voice(self):
        self.sign(self.a)
        p=self.make()
        self.assertEqual(p.status()["state"],"probe")
        self.assertEqual(await p.run("probe"),96)
        self.assertTrue(self.socket.closed)
        self.assertEqual(p.status()["safe"],0)
        with self.assertRaises(Stop):
            await p.run("voice",pcm=bytes(4800),play=lambda _:None)
        self.now+=1
        self.sign(replace(self.a,checked_at=self.now,observed_balance_micros=38_999_900))
        s=self.socket=Socket()
        new=self.make()
        self.assertEqual(new.status()["state"],"voice")
        out=[]
        await new.run("voice",pcm=bytes(4800),jpeg=b"\xff\xd8mock\xff\xd9",play=out.append)
        self.assertEqual(out,[bytes(1440)])
        self.assertTrue(s.closed)
        self.assertEqual([m["type"] for m in s.sent],["session.update","conversation.item.create",
                         "input_audio_buffer.append","input_audio_buffer.commit","response.create"])
        self.assertEqual(self.calls,["vault","dial"]*2)
        self.assertTrue(s.sent[1]["item"]["content"][0]["image_url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(self.make().status()["safe"],0)

    async def test_disconnect_holds_reserve_on_disk(self):
        self.sign(self.a)
        self.socket.disconnect=True
        with self.assertRaises(Stop):
            await self.make().run("probe")
        self.assertTrue(self.socket.closed)
        self.now+=1
        self.sign(replace(self.a,checked_at=self.now))
        self.assertEqual(self.make().status()["safe"],0)
        self.assertEqual(self.calls,["vault","dial"])

    async def test_stop_mid_reply_no_subsequent_writes(self):
        self.sign(self.a)
        self.socket.stall=True
        p=self.make()
        task=asyncio.create_task(p.run("probe"))
        await asyncio.wait_for(self.socket.responding.wait(),1)
        before=list(self.socket.sent)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.socket.events.put(CREATED)
        await self.socket.events.put(DONE)
        await asyncio.sleep(.01)
        self.assertEqual(self.socket.sent,before)
        self.assertTrue(self.socket.closed)
        self.assertEqual(self.make().status()["safe"],0)

    async def test_rejects_unsafe_ack_before_media(self):
        self.sign(self.a)
        self.socket.bad=True
        with self.assertRaises(Stop):
            await self.make().run("probe")
        self.assertEqual(len(self.socket.sent),1)
        self.assertTrue(self.socket.closed)

    async def test_stop_before_activation(self):
        self.sign(self.a)
        with self.assertRaises(Stop):
            await self.make().run("probe",stopped=lambda:True)
        self.assertFalse(self.calls)

    def test_oversize_and_short_ipc_rejected(self):
        for audio,screen in [(4800,0),(1,5),(4800,65537),(192960,0)]:
            with self.assertRaises(Stop):
                read_input(io.BytesIO(HEADER.pack(b"FF01",audio,screen)),"voice")
        with self.assertRaises(Stop):
            read_input(io.BytesIO(HEADER.pack(b"FF01",4800,0)+bytes(4800)),"probe")


    def test_billing_view_requires_exact_consistent_first_party_data(self):
        from freefall.live.windows_billing import parse_view
        import copy
        stamp = 1797475601
        receipt = [stamp,dict(project="p",trial=True,unpaid=True,credit="$39.00",wallet="$0.00",
                        expiry=["Next expiration: $39.00 on Dec 28, 2026. View credit grants"],recharge=False),
                   dict(project="p",noPlan=True),dict(project="p",available="$39.00 / $39.00",expires="Dec 28, 2026")]
        self.assertEqual(parse_view(receipt,"org","p",stamp+12).observed_balance_micros,39000000)
        for index, field, bad in ((1,"credit","$39"),(1,"credit","$0.00"),(1,"wallet","$10.00"),
                                   (1,"trial",False),(1,"unpaid",False),(1,"recharge",True),
                                   (1,"expiry",[]),(1,"project","wrong"),(2,"project","other"),
                                   (2,"noPlan",1),(2,"noPlan",False),(3,"available","$38.99 / $39.00"),
                                   (3,"available","$39.00 / $30.00"),(3,"expires","Jan 2, 2027"),
                                   (3,"project","unknown")):
            case = copy.deepcopy(receipt)
            case[index][field]=bad
            with self.assertRaises(Stop):
                parse_view(case,"org","p",stamp)
        for now in (stamp-1,stamp+35,stamp+365*86400):
            with self.assertRaises(Stop):
                parse_view(receipt,"org","p",now)

    async def test_interactive_recheck_enables_one_voice_turn_then_expires(self):
        from freefall.live import windows_billing as billing
        from types import SimpleNamespace
        from unittest.mock import patch
        import hashlib
        helper = self.root / "billing"
        helper.mkdir()
        (helper / "GrantView.exe").write_bytes(b"test view")
        digests = {"GrantView.exe": hashlib.sha256(b"test view").hexdigest()}
        stamp = self.now = 1797475601

        def check():
            data = [self.now, dict(project="proj",trial=True,unpaid=True,credit="$38.98",wallet="$0.00",
                       expiry=["Next expiration: $38.98 on Dec 28, 2026. View credit grants"],recharge=False),
                    dict(project="proj",noPlan=True),dict(project="proj",available="$38.98 / $39.00",expires="Dec 28, 2026")]
            result = SimpleNamespace(stdout=json.dumps(data).encode(),returncode=0)
            with patch.object(billing.subprocess,"Popen"), patch.object(billing.subprocess,"run",return_value=result):
                self.observer=billing.InteractiveObserver(self.root,"org","proj",digests)
            return self.make()

        clock=SimpleNamespace(time=lambda:self.now,monotonic=lambda:self.now-stamp)
        with patch.object(billing,"time",clock):
            probe=check()
            self.assertEqual(self.calls,[])
            await probe.run("probe")
            self.now+=1
            ready=check()
            self.assertEqual(ready.status()["state"],"voice")
            self.now+=40
            self.assertEqual(ready.status()["safe"],0)
            with self.assertRaises(Stop):
                await ready.run("voice",pcm=bytes(4800),play=lambda _:None)
            self.now+=21
            self.assertIsNone(self.observer.read_verified())
            self.assertEqual(self.calls,["vault","dial"])
            self.socket=Socket()
            voice=check()
            self.assertGreater(voice.status()["safe"],0)
            audio=[]
            await voice.run("voice",pcm=bytes(4800),play=audio.append)
            self.assertEqual(audio,[bytes(1440)])
            self.assertEqual(voice.status()["safe"],0)
            self.assertEqual(self.calls,["vault","dial"]*2)

    def test_check_cancel_and_unknown_diagnostics_never_unlock(self):
        from freefall.live import windows_billing, windows_host
        from types import SimpleNamespace
        from unittest.mock import patch
        import sys
        log = self.root / "FreefallLive/grant-status.txt"
        log.parent.mkdir()
        ident = SimpleNamespace(ORG="org",PROJECT="proj",PUBLIC=b"",VIEW={})
        for stage, issue in (("cancelled","cancelled"),("plan","plan"),("read","inconsistent"),
                             ("unsupported detail","unverified")):
            log.write_text(stage, encoding="ascii")
            out=io.BytesIO()
            with (patch.dict(sys.modules,{"freefall.live.windows_identity":ident}),
                  patch.dict(windows_host.os.environ,LOCALAPPDATA=str(self.root)),
                  patch.object(windows_billing,"InteractiveObserver",side_effect=Stop("unavailable")),
                  patch.object(windows_host,"Pilot") as pilot,
                  patch.object(sys,"stdout",SimpleNamespace(buffer=out))):
                windows_host.main("verify")
            pilot.assert_not_called()
            frame=out.getvalue()
            self.assertEqual(int.from_bytes(frame[:4],"big"),len(frame)-4)
            self.assertEqual(json.loads(frame[4:]),dict(state="locked",estimate=None,safe=0,ttl=0,issue=issue))

    def test_final_reasoning_costs_and_unknown_tokens(self):
        from freefall.live.credit_fixture import RATES
        from freefall.live.credit_budget import estimate_complete_usage
        usage=dict(input_tokens=23,output_tokens=19,total_tokens=42,input_token_details=dict(text_tokens=23),
                   output_token_details=dict(image_tokens=0,text_tokens=1,reasoning_tokens=18))
        self.assertEqual(estimate_complete_usage(usage,RATES),548)
        usage["output_token_details"].update(text_tokens=19)
        self.assertEqual(estimate_complete_usage(usage,RATES),548)
        for diff in (dict(reasoning_tokens=20),dict(video_tokens=1),dict(text_tokens=10),
                     dict(image_tokens=1),dict(reasoning_tokens=True),dict(text_tokens=-1)):
            with self.assertRaises(Stop):
                estimate_complete_usage(dict(usage,output_token_details={**usage["output_token_details"],**diff}),RATES)
        with self.assertRaises(Stop):
            estimate_complete_usage(dict(usage,total_tokens=43),RATES)

    async def test_status_after_cancel_cannot_spend_stale_grant(self):
        self.sign(self.a)
        p=self.make()
        p.budget.reserve("probe-100",RESERVE,100,MODEL)
        p.close()
        self.now=180
        status = self.make().status()
        self.assertTrue(status["pending"])
        self.assertEqual(status["safe"],0)
        self.assertIsNotNone(status["estimate"])
        self.assertEqual(status["state"],"locked")

    async def test_paired_window_and_interrupt_revokes_before_audio(self):
        self.sign(self.a)
        await self.make().run("probe")
        self.now+=1
        self.sign(replace(self.a,checked_at=self.now))
        sock=self.socket=Socket()
        original=sock.send
        halted=False
        async def cancel_after_image(line):
            nonlocal halted
            await original(line)
            if json.loads(line)["type"]=="conversation.item.create":
                halted=True
        sock.send=cancel_after_image
        with self.assertRaises(Stop):
            await self.make().run("voice",pcm=bytes(4800), jpeg=(b"\xff\xd8A\xff\xd9",b"\xff\xd8B\xff\xd9"),
                                  play=lambda _:None,stopped=lambda:halted)
        self.assertTrue(sock.closed)
        self.assertEqual([m["type"] for m in sock.sent],["session.update","conversation.item.create"])
        self.assertEqual(len(sock.sent[-1]["item"]["content"]),2)
        self.assertEqual(self.make().status()["safe"],0)

    async def test_dashboard_receipt_does_not_authorize_reuse_or_bypass_debit(self):
        self.sign(self.a)
        p=self.make()
        db=p.budget.db
        uid="probe-100"
        p.budget.reserve(uid,RESERVE,100,MODEL)
        record=dict(turn=uid,requests=1,input_tokens=23,output_tokens=19,total_tokens=42,
                    source="https://platform.openai.com/analytics/usage",model=MODEL,
                    project="Freefall Realtime Pilot",unique_key_project_and_model=True,
                    reply_verified=False,conservative_micros=1952)
        db.execute("INSERT INTO settings VALUES ('probe_usage',?)",(json.dumps(record),))
        self.now+=1
        self.sign(replace(self.a,checked_at=self.now))
        new=self.make()
        self.assertEqual(new.status()["safe"],0)
        new.budget.settle(uid,"dashboard/"+uid,1952)
        self.assertEqual(new.status()["state"],"voice")
        record.update(requests=2)
        db.execute("UPDATE settings SET value=? WHERE key='probe_usage'",(json.dumps(record),))
        self.assertEqual(new.status()["safe"],0)
        self.assertFalse(self.calls)

    async def test_capped_voice_settles_only_confirmed_usage(self):
        self.sign(self.a)
        await self.make().run("probe")
        self.now+=1
        self.sign(replace(self.a,checked_at=self.now))
        s=self.socket=Socket()
        orig=s.recv
        async def capped():
            event=json.loads(await orig())
            if event["type"]=="response.done":
                event["response"].update(status="incomplete",status_details={"reason":"max_output_tokens"},
                    output=[dict(type="message",role="assistant",content=[dict(type="output_audio",transcript="F forty-two")])],
                    usage=dict(input_tokens=477,output_tokens=128,total_tokens=605,
                      input_token_details=dict(audio_tokens=4,image_tokens=388,text_tokens=85,cached_tokens=0),
                      output_token_details=dict(audio_tokens=67,reasoning_tokens=38,text_tokens=61)))
            return json.dumps(event)
        s.recv=capped
        p=self.make()
        self.assertEqual(await p.run("voice",pcm=bytes(4800),jpeg=b"\xff\xd8A\xff\xd9",play=lambda _:None),8160)
        self.assertTrue(p.capped and p.code_match and s.closed)
        self.assertFalse(p.status().get("pending"))
        self.assertEqual(p.status()["safe"],0)
