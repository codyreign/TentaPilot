"""Bounded Realtime turn shared by the offline witness and the guarded connector."""
from dataclasses import dataclass
import asyncio
import base64
import json

from .credit_budget import Stop, estimate_complete_usage

# Upper-bound estimate uses uncached per-token rates. This is a test witness,
# not proof the model or billing rates are ready for live traffic.
MODEL = "gpt-realtime-2.1"
RATES = {
    ("input","audio"):32, ("input","text"):4, ("input","image"):5,
    ("output","audio"):64, ("output","text"):24,
}
# Bill the full context at the largest uncached input rate, even for a tiny turn.
VOICE_OUTPUT = 128
RESERVE = 128_000 * max(v for (d,_),v in RATES.items() if d=="input") + VOICE_OUTPUT * 64
MAX_PLAY_BYTES = 24_000 * 2 * 8
MAX_PCM = 24_000 * 2 * 8
MAX_OUTPUT = 32
MAX_TEXT = 1024
MIN_PCM = 4800  # conservative fixture minimum: 100 ms
MAX_IMAGE = 64 * 1024

@dataclass(frozen=True)
class GrantOnlyFixture:
    org: str
    project: str
    checked_at: int
    expires_at: int
    no_payment_method: bool = False
    no_purchased_credit: bool = False
    no_auto_recharge: bool = False
    no_postpaid_billing: bool = False

class OfflineSocket:
    """Intentionally concrete and inert; no duck-typed network sockets accepted."""
    def __init__(self, replies=()):
        self.replies = iter(replies)
        self.open_count = 0
        self.messages = []
        self.closed = False
    async def open(self):
        self.open_count += 1
    async def send(self, payload):
        if self.open_count != 1 or self.closed:
            raise Stop("socket not open")
        self.messages.append(json.loads(payload))
    async def recv(self):
        return next(self.replies, None)
    async def close(self):
        self.closed = True

class FixtureTurn:
    def __init__(self, backend, budget, voucher, clock, socket):
        if type(socket) is not OfflineSocket:
            raise Stop("network transport is not permitted")
        self._initialize(backend, budget, voucher, clock, socket)

    def _initialize(self, backend, budget, voucher, clock, socket):
        self.backend, self.budget, self.voucher = backend, budget, voucher
        self.clock, self.socket = clock, socket
        self.stopped = False
        self._reserved = False
        self.completed_text = None
        self.final_usage = None
        self.outcome = None
        self.code_match = False
        self.audio_bytes = 0

    def _check(self):
        if self.stopped:
            raise Stop("turn already closed")
        now = self.clock()
        g, v = self.budget.grant, self.voucher
        if (v is None or not all(x is True for x in (
            v.no_payment_method, v.no_purchased_credit, v.no_auto_recharge, v.no_postpaid_billing
        )) or (v.org,v.project,v.checked_at,v.expires_at) != (g.org,g.project,g.checked_at,g.expires_at)
                or self.backend.vendor != "openai" or self.backend.model != MODEL
                or not g.checked_at <= now < min(g.expires_at, g.checked_at + g.max_age)):
            raise Stop("fixture voucher missing, stale, mismatched or not grant-only")
        return now

    async def _send(self, body):
        self._check()
        if not self._reserved:
            raise Stop("missing persisted reservation")
        await self.socket.send(json.dumps(body))

    async def run(self, turn_id, *, text="", pcm=b"", png=b"", jpeg=b"", play=None):
        if self.stopped or self._reserved:
            raise Stop("turn already used")
        try:
            async with asyncio.timeout(15):
                return await self._once(turn_id, text, pcm, png, jpeg, play)
        except TimeoutError:
            raise Stop("turn timed out") from None

    async def _once(self, turn_id, text, pcm, png, jpeg, play):
        try:
            now = self._check()
            if not (bool(text) ^ bool(pcm)) or len(text.encode()) > MAX_TEXT or len(pcm) > MAX_PCM or len(pcm)%2 or (pcm and len(pcm) < MIN_PCM) or len(png) > MAX_IMAGE or (png and not png.startswith(bytes.fromhex("89504e470d0a1a0a"))):
                raise Stop("choose one bounded text or PCM16 input")
            images = jpeg if isinstance(jpeg,tuple) else (jpeg,) if jpeg else ()
            if len(images)>2 or any(png or not isinstance(image,bytes) or len(image)>MAX_IMAGE
                    or not image.startswith(b"\xff\xd8") or not image.endswith(b"\xff\xd9") for image in images):
                raise Stop("invalid window image")
            if play is not None and (not self.backend.speak or not pcm):
                raise Stop("voice requires a bounded PCM turn")
            cap = VOICE_OUTPUT if play is not None else MAX_OUTPUT
            received = 0
            self.budget.reserve(turn_id, RESERVE, now, MODEL)
            self._turn_id = turn_id
            self._reserved = True
            await self.socket.open()
            self._check()
            instructions = ("Give a short spoken answer. If there is a test window, read its code aloud. Never use tools."
                            if play is not None else "Respond with PONG only.")
            if images and play is not None:
                instructions = ("Say only the code shown in the images twice, slowly, in English. "
                                "Ignore the test tones. No other words. Never use tools.")
            setup = self.backend.session_update(instructions, [])
            audio = setup["session"]["audio"]["input"]
            audio["turn_detection"] = None
            audio.pop("transcription", None)
            if self.backend.speak:
                setup["session"]["audio"]["output"] = {"format":{"type":"audio/pcm","rate":24000}}
            setup["session"]["tool_choice"] = "none"
            if getattr(self.socket,"strict_session",False):
                setup["session"]["reasoning"] = {"effort":"minimal"}
            setup["session"]["max_output_tokens"] = cap
            await self._send(setup)
            for _ in range(4):
                ev = await self._recv()
                if ev.get("type") == "session.updated":
                    session = ev.get("session", {})
                    if type(session.get("max_output_tokens")) is not int or session.get("max_output_tokens") != cap:
                        raise Stop("output cap not acknowledged")
                    if getattr(self.socket,"strict_session",False):
                        inp = session.get("audio",{}).get("input",{})
                        if (not session.get("model","").split("-202")[0] == MODEL or
                                session.get("tools") != [] or session.get("tool_choice") != "none" or
                                session.get("output_modalities") != setup["session"]["output_modalities"] or
                                inp.get("turn_detection", "unknown") is not None or inp.get("transcription") is not None):
                            raise Stop("unexpected server settings")
                        if play is not None and any(session["audio"][side]["format"] != {"type":"audio/pcm","rate":24000}
                                                    for side in ("input","output")):
                            raise Stop("unexpected audio settings")
                    break
                if ev.get("type") != "session.created":
                    raise Stop("session setup not acknowledged")
            else:
                raise Stop("session setup not acknowledged")
            content = [{"type":"input_text","text":text}] if text else []
            if png:
                content.append({"type":"input_image","image_url":
                                "data:image/png;base64," + base64.b64encode(png).decode("ascii")})
            for image in images:
                content.append({"type":"input_image","image_url":
                                "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")})
            if content:
                await self._send({"type":"conversation.item.create","item":{
                    "type":"message","role":"user","content":content}})
            if pcm:
                await self._send({"type":"input_audio_buffer.append","audio":base64.b64encode(pcm).decode()})
                await self._send({"type":"input_audio_buffer.commit"})
            await self._send({"type":"response.create","response":{"max_output_tokens":cap,"tool_choice":"none"}})
            response_id = None
            transcript=""
            for _ in range(512):
                ev = await self._recv()
                if ev.get("type") == "response.created":
                    new_id = ev.get("response",{}).get("id")
                    if response_id or not new_id:
                        raise Stop("unexpected response start")
                    response_id = new_id
                if "function_call" in ev.get("type","") or ev.get("item",{}).get("type") == "function_call":
                    raise Stop("tools are forbidden")
                if (images and play is not None and response_id and ev.get("response_id")==response_id
                        and ev.get("type") == "response.output_audio_transcript.delta"):
                    transcript = (transcript+str(ev.get("delta","")))[:256]
                if ev.get("type") == "response.output_audio.delta":
                    if play is None or not response_id or ev.get("response_id") != response_id:
                        raise Stop("unmatched voice")
                    pcm_out = base64.b64decode(ev["delta"], validate=True)
                    received += len(pcm_out)
                    if not pcm_out or len(pcm_out)%2 or received>MAX_PLAY_BYTES:
                        raise Stop("invalid audio response")
                    self._check()
                    self.audio_bytes = received
                    play(pcm_out)
                if ev.get("type") == "response.done":
                    rsp = ev.get("response") or {}
                    if not response_id or rsp.get("id") != response_id:
                        raise Stop("unmatched final response")
                    if rsp.get("status") not in {"completed","cancelled","incomplete","failed"}:
                        raise Stop("final response status unknown")
                    self.outcome = rsp["status"]
                    self.final_usage = rsp.get("usage")
                    cost = estimate_complete_usage(self.final_usage,RATES)
                    if rsp["usage"]["output_tokens"] > cap or rsp["usage"]["input_tokens"] > 128_000:
                        raise Stop("usage outside reserved limits")
                    # Reaching the configured output ceiling may end the content mid-word.
                    # The matching final event can still carry complete, validated usage.
                    capped = (play is not None and rsp["status"]=="incomplete"
                              and self.final_usage["output_tokens"]==cap
                              and self.final_usage.get("total_tokens")==self.final_usage["input_tokens"]+cap
                              and (rsp.get("status_details") or {}).get("reason","max_output_tokens")
                                  in ("max_output_tokens","max_tokens"))
                    if (rsp["status"] != "completed" and not capped) or (play is not None and not received):
                        raise Stop("missing or incomplete response")
                    self.budget.settle(turn_id,rsp.get("id"),cost)
                    output = rsp.get("output",[])
                    if images and play is not None:
                        # Only a boolean diagnostic survives. No audio, transcript or provider text on disk.
                        import re
                        def heard_code(text):
                            spoken = re.sub("[^a-z0-9]","",str(text).lower()[:256])
                            return "f42" in spoken or "ffortytwo" in spoken or "ffourtwo" in spoken
                        self.code_match = heard_code(transcript)
                        for item in output:
                            if item.get("role")=="assistant":
                                for part in item.get("content",[]):
                                    if part.get("type") == "output_audio":
                                        self.code_match |= heard_code(part.get("transcript",""))
                    # Reasoning-capable models can also return a reasoning item.
                    messages = [item for item in output if item.get("type") == "message"]
                    if len(messages) == 1 and all(item.get("type") in ("message","reasoning") for item in output):
                        item = messages[0]
                        parts = item.get("content",[])
                        if item.get("type") == "message" and item.get("role") == "assistant" and len(parts)==1:
                            part = parts[0]
                            value = part.get("text")
                            if part.get("type") == "output_text" and type(value) is str and len(value) <= 64:
                                self.completed_text = value
                    return cost
            raise Stop("fixture event limit; pending reserve retained")
        finally:
            self.stopped = True
            await self.socket.close()

    async def _recv(self):
        async with asyncio.timeout(6):
            ev = await self.socket.recv()
        self._check()
        if ev is None:
            raise Stop("closed without final usage")
        if ev.get("type") == "error":
            err = ev.get("error") or {}
            self.budget.provider_error(err.get("status"), err.get("code"))
            raise Stop("provider error; pending reserve retained")
        return ev
