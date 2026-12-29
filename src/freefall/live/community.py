"""Opt-in community build only. No key fallback, default credentials or redirects.

Windows speech, selected windows and decisions are local. Only the chosen
provider receives a transcribed utterance, tool result or approved window frame.
This module and the speech codec are excluded from the grant-only package.
"""
from __future__ import annotations

import asyncio
import base64
import http.client
import json
import logging
import os
import re
import ssl
import sys
import threading
import time
import uuid
from collections import deque

import certifi

from . import desktop as d
from .credit_budget import Stop

HOSTS = {"Claude": "api.anthropic.com", "Gemini": "generativelanguage.googleapis.com"}


def route(name, model):
    if (name not in HOSTS or not re.fullmatch("[a-z0-9][a-z0-9.-]{1,79}", model)
            or not model.startswith(name.lower()+"-")):
        raise Stop("model")
    return HOSTS[name], ("/v1/messages" if name == "Claude" else "/v1beta/models/"+model+":generateContent")


def body(name, model, actions, history, *, account_recheck=False, checking_list=False, matching_text=False, planning=False,
         route_tool=None, window_op=None, recovery=None, goal_tools=None, app_match=None,visual_check=None,
         work_plan=None):
    route(name, model)
    if actions and goal_tools:
        system=d.workflow.ACTIVE
        tools=goal_tools
    else:
        system = d.configuration(actions)["session"]["instructions"]
        tools=[t for t in d.tool_specs(repair_route=route_tool) if not account_recheck or t.name=="choose_account"] if actions else []
    if actions and checking_list:tools=[d.CHECK_LIST]
    if actions and matching_text:tools=[d.MATCH_TEXT]
    if actions and planning:tools=[t for t in tools if t.name=="run_tasks"]
    if actions and route_tool:tools=[t for t in tools if t.name==route_tool]
    if actions and window_op:
        tools=[d.selection.correction_tool(window_op)]+[t for t in tools if t.name=="stop_listening"]
    if actions and recovery:
        tools=recovery
        system+=" "+d.selection.FORMAT_RECOVERY
    if actions and app_match:
        tools=[app_match]
        system=d.workflow.BOUNDARIES+" Use possible_names only for this request. Ask if uncertain."
    if actions and visual_check and any(t.name=="finish_task" for t in tools):
        if visual_check.visual_review:
            tools=[d.ActionFlow.visual_finish_tool(visual_check) if t.name=="finish_task" else t for t in tools]
        else:
            tools=[t for t in tools if t.name!="finish_task"]
            system+=" No visible result yet. If available, use view to check for a delayed effect. Never repeat input."
    if actions and work_plan and work_plan.active:
        keep=work_plan.project(t.name for t in tools)
        if work_plan.witness and visual_check and visual_check.visual_review:keep.add("finish_task")
        tools=[d.ToolSpec(t.name,t.description,d.planner.parameters(t.parameters,work_plan.explicit))
               if t.name not in ("finish_task","stop_listening") else t for t in tools if t.name in keep]
        if work_plan.expandable:
            tools.append(d.ToolSpec("expand_tools",d.planner.EXPAND,
                                    dict(type="object",additionalProperties=False,properties={})))
        if work_plan.explicit:system+=d.planner.GUIDE
    if name == "Claude":
        req = dict(model=model, max_tokens=d.CAP, system=system, messages=history)
        if actions:
            req["tools"] = [dict(name=t.name, description=t.description, input_schema=t.parameters)
                            for t in tools]
            req["tool_choice"] = dict(type="auto", disable_parallel_tool_use=True)
    else:
        req = dict(systemInstruction=dict(parts=[dict(text=system)]), contents=history,
                   generationConfig=dict(maxOutputTokens=d.CAP))
        if actions:
            req["tools"] = [dict(functionDeclarations=[
                dict(name=t.name, description=t.description, parametersJsonSchema=t.parameters)
                for t in tools])]
    return req


def decode(name, payload):
    """Keep thought signatures and provider call IDs intact across a tool turn."""
    if name == "Claude":
        parts = payload["content"]
        message = dict(role="assistant", content=parts)
        calls = [(p["id"], p["name"], p["input"]) for p in parts if p["type"] == "tool_use"]
        if payload["stop_reason"] != ("tool_use" if calls else "end_turn"):
            raise Stop("provider")
    else:
        candidates = payload["candidates"]
        if len(candidates) != 1 or candidates[0].get("finishReason") != "STOP":
            raise Stop("provider")
        message = candidates[0]["content"]
        parts = message["parts"]
        calls = [(p.get("id"), p["name"], p.get("args",{}))
                 for p in (block["functionCall"] for block in parts if "functionCall" in block)]
    text = " ".join(p["text"] for p in parts if "text" in p and not p.get("thought")).strip()
    if len(calls) > 1 or (not calls and not text):
        raise Stop("provider")
    return message, text, calls[0] if calls else None


def result_message(name, call, result, frame):
    identifier, tool, _ = call
    if name == "Claude":
        parts = [dict(type="tool_result", tool_use_id=identifier, content=json.dumps(result))]
    else:
        response = dict(name=tool, response=result)
        if identifier:
            response["id"] = identifier
        parts = [dict(functionResponse=response)]
    if frame and frame[0] is not None:
        data = base64.b64encode(frame[0]).decode("ascii")
        if name == "Claude":
            parts.append(dict(type="image", source=dict(type="base64", media_type="image/jpeg", data=data)))
        else:
            parts.append(dict(inlineData=dict(mimeType="image/jpeg", data=data)))
    return dict(role="user", **({"content":parts} if name == "Claude" else {"parts":parts}))


class Community(d.ActionFlow):
    def __init__(self, name, model, actions, media, command, emit=d.publish):
        self.host, self.path = route(name,model)
        self.name, self.model, self.actions = name, model, actions
        self.media, self.command, self.notify_bar = media, command, emit
        self.start = time.monotonic()
        self.pending = self.step = None
        self.called = set()
        self.history = []
        self.requests = 0
        self.previous_requests = 0
        self.steps = 0
        self.no_more_actions = self.visual_turn = self.view_only = False
        self.inflight = None
        # Turn-based providers have no streaming audio preview or pending
        # preview edits. The shared coordinator sees an empty preparation.
        self.focus_requested=self.lead_open=self.paused=self.speaking=self.queued=False
        self.lead_values={}
        self.lead_form=self.editor_token=self.preparation_token=self.input_item=self.link_fault=None
        self.editor_revision=-1
        self.editor_hint=self.editor_shape=""
        if actions:
            command.window = d.selection.Window(media.dll)

    def check(self):
        if self.command.stopped.is_set():
            raise Stop("stopped")

    def new_segment(self):
        """A local boundary discards old context, never retries paid requests."""
        self.discard_tasks()
        self.command.unshare()
        self.notify_bar("unshared")
        self.called.clear()
        self.history.clear()
        self.pending=self.step=None
        self.previous_requests+=self.requests
        self.requests=0
        self.start=time.monotonic()

    def authorize(self):
        self.check()
        if self.command.paused.is_set():
            raise Stop("cancelled")

    def post(self, data, revision):
        self.authorize()
        key = d.vault_entry("TentaPilot/v1/"+self.name)["CredentialBlob"].decode("utf-16-le")
        if not re.fullmatch(r"[\w-]{16,512}",key,re.ASCII):
            raise Stop("model")
        headers = {"Content-Type": "application/json"}
        if self.name == "Claude":
            headers.update({"x-api-key":key,"anthropic-version":"2023-06-01"})
        else:
            headers["x-goog-api-key"] = key
        tls = ssl.create_default_context(cafile=certifi.where())
        with http.client.HTTPSConnection(self.host,timeout=18,context=tls) as conn:
            self.inflight = conn
            try:
                conn.connect()
                self.authorize()
                if revision is not None and (revision != self.command.revocations or not self.command.window.current()):
                    raise d.SharingEnded
                conn.request("POST",self.path,data,headers)
                resp = conn.getresponse()
                if resp.status != 200:
                    raise Stop("model" if resp.status in (400,401,403,404) else "provider")
                return json.loads(resp.read(1_048_576))
            finally:
                self.inflight = None

    async def speech(self, mode, data):
        return await d.local_speech(mode,data,self.authorize)

    async def turn(self, voice):
        if d.needs_new_session(self.requests,time.monotonic()-self.start):
            self.new_segment()
        self.notify_bar("phase",name="recognition")
        began=time.monotonic()
        utterance = (await self.speech("hear",voice)).decode("utf-8").strip()
        self.diagnostic("speech","local_recognition",turn=self.command.turn+1,
            clip_ms=len(voice)//48,recognized=bool(utterance),elapsed_ms=round((time.monotonic()-began)*1000))
        if not utterance:
            return b""
        self.new_request()
        self.response_turn=self.command.turn
        self.trace_text("heard",utterance)
        # Store only completed text pairs across turns. Discard images immediately
        # after one request and never carry them across selection revocation.
        user = (dict(role="user",content=utterance) if self.name=="Claude"
                else dict(role="user",parts=[dict(text=utterance)]))
        work = self.history[-12:] + [user]
        revision = None
        while True:
            self.authorize()
            if self.requests >= d.MAX_REPLIES:
                raise Stop("limit")
            self.requests += 1
            self.notify_bar("usage",replies=self.previous_requests+self.requests)
            self.notify_bar("phase",name="thinking")
            request=body(self.name,self.model,self.actions and not self.no_more_actions,work,
                                   account_recheck=self.account_recheck,checking_list=bool(self.checking_list),
                                   matching_text=bool(self.unmatched_span),planning=self.planning,
                                   route_tool=self.route_repair[0] if self.route_repair else None,
                                   window_op=self.window_repair[0] if self.window_repair else None,
                                   recovery=self.format_recovery_tools(),goal_tools=self.goal_tools(),
                                   visual_check=self.pending_image_check(),work_plan=self.agent.work,
                                   app_match=self.app_match_tool() if self.app_candidate else None)
            if self.actions:
                context=self.command.memory.summary()+self.command.typing_context()
                if not self.steps:context+=self.agent.guidance()
                if self.name=="Claude":request["system"]+=context
                else:request["systemInstruction"]["parts"][0]["text"]+=context
            data=json.dumps(request).encode()
            if len(data)>2_000_000:
                raise Stop("limit")
            began=time.monotonic()
            self.diagnostic("planner","started",request=self.previous_requests+self.requests,
                provider=self.name,history=len(work)-1,step=self.steps,planning=self.planning,
                checking=bool(self.checking_list),actions=self.actions and not self.no_more_actions)
            try:
                raw = await asyncio.to_thread(self.post,data,revision)
                self.diagnostic("planner","finished",request=self.previous_requests+self.requests,
                    elapsed_ms=round((time.monotonic()-began)*1000))
            except d.SharingEnded:
                self.authorize()
                self.command.unshare()
                self.notify_bar("unshared")
                self.notify_bar("skipped",interrupted=1)
                return await self.speech("speak",b"The window changed. I couldn't verify the result.")
            self.authorize()
            if revision is not None:
                part = work[-1]["content" if self.name=="Claude" else "parts"]
                del part[1:]
                revision = None
            if (raw.get("stop_reason")=="max_tokens" or
                    any(c.get("finishReason")=="MAX_TOKENS" for c in raw.get("candidates",[]))):
                # Never append partial tool arguments to the conversation.
                # Ask for a smaller page only if a plan was being produced.
                plan_started=(any(p.get("type")=="tool_use" and p.get("name")=="run_tasks"
                                  for p in raw.get("content",[])) if self.name=="Claude" else
                              any(p.get("functionCall",{}).get("name")=="run_tasks"
                                  for c in raw.get("candidates",[]) for p in c.get("content",{}).get("parts",[])))
                if self.planning or plan_started:
                    retry=self.smaller_page()
                    if retry:
                        work.append(dict(role="user",content=retry["help"]) if self.name=="Claude"
                                    else dict(role="user",parts=[dict(text=retry["help"])]))
                        continue
            reply,text,call = decode(self.name,raw)
            if call is None:
                if self.agent.work.active and not self.no_more_actions and not self.agent.work.corrections:
                    reminder=json.dumps(self.agent.work.correction(),separators=(",",":"))
                    work.extend([reply,dict(role="user",content=reminder) if self.name=="Claude" else
                                 dict(role="user",parts=[dict(text=reminder)])])
                    continue
                correction=self.reconsider_goal("text")
                if correction:
                    help_text=correction["help"]
                    work.extend([reply,dict(role="user",content=help_text) if self.name=="Claude" else
                                 dict(role="user",parts=[dict(text=help_text)])])
                    continue
                self.show_choices()
                self.trace_text("reply",text)
                self.notify_bar("answered",complete=1,reply=d.reply_profile(text[:1300]))
                self.history.extend([user, (dict(role="assistant",content=text) if self.name=="Claude"
                                             else dict(role="model",parts=[dict(text=text)]))])
                return await self.speech("speak",text[:1300].encode("utf-8"))
            if self.requests >= d.MAX_REPLIES:
                raise Stop("limit")
            try:
                proposal=dict(name=call[1],call_id=call[0] or uuid.uuid4().hex,arguments=json.dumps(call[2]))
                self.trace_call(proposal)
                if self.app_candidate and proposal["name"]!="open_app":raise Stop("action")
                continuation=self.plan_call(proposal)
                if continuation:
                    self.called.add(proposal["call_id"])
                    work.extend([reply,result_message(self.name,call,continuation,None)])
                    continue
                if self.finish_call(proposal):
                    if self.final_answer:
                        work.extend([reply,result_message(self.name,call,self.final_answer,None)])
                        self.final_answer=None
                        continue
                    return self.silent_result(user)
                proposal=self.resolved_call(proposal)
                proposal,continuation=self.collect_page(proposal)
                if continuation:
                    work.extend([reply,result_message(self.name,call,continuation,None)])
                    continue
                review=self.check_long_list(proposal)
                if review:
                    work.extend([reply,result_message(self.name,call,review,None)])
                    continue
                self.offer_action(self.checked_call(proposal))
            except (Stop,ValueError,KeyError,TypeError) as exc:
                if self.command.stopped.is_set() or self.pending or (isinstance(exc,Stop) and str(exc)!="action"):
                    raise
                self.trace_text("validation",d.validation_reason([proposal],exc))
                correction=self.repair_form(proposal)
                if correction:
                    work.extend([reply,result_message(self.name,call,correction,None)])
                    continue
                self.show_choices()
                self.command.unshare()
                self.notify_bar("unshared")
                self.notify_bar("skipped",interrupted=0,**self.skipped_details("arguments",[proposal]))
                return await self.speech("speak",b"I couldn't verify that action. I'm still listening.")
            while True:
                self.authorize()
                decision = await self.take_decision()
                if decision is not None:
                    break
                await asyncio.sleep(.025)
            _,result,frame = decision
            if self.quiet:
                return self.silent_result(user)
            if frame:
                revision = self.screen_revision
            work.extend([reply,result_message(self.name,call,result,frame)])

    def silent_result(self,user):
        # Keep the next utterance in context. No extra model call or local TTS.
        state=self.agent.closing_state()
        text=("Task completed silently." if state in ("completed","confirmed","reviewed") else
              "Launch requested. Check the destination." if state=="launched" else
              "No confirmed outcome. Inspect before any further action.")
        reply=(dict(role="assistant",content=text) if self.name=="Claude"
               else dict(role="model",parts=[dict(text=text)]))
        self.history.extend([user,reply])
        detail={} if state in ("completed","confirmed","reviewed","idle") else {"resolution":state}
        self.notify_bar("answered",complete=1,silent=1,**detail)
        return b""

    async def run(self):
        task = None
        paused = False
        lead = deque(maxlen=15)
        recording = bytearray()
        quiet = voiced = 0
        beat = 0
        try:
            self.media.open()
            self.notify_bar("phase",name="listen")
            while True:
                self.check()
                await asyncio.sleep(.004)
                if self.command.paused.is_set():
                    if not paused:
                        paused=True
                        self.command.unshare()
                        self.media.close()
                        if task:
                            task.cancel()
                            await asyncio.gather(task,return_exceptions=True)
                            task=None
                        if self.inflight:
                            self.inflight.close()
                        lead.clear()
                        recording.clear()
                        quiet=voiced=0
                        self.notify_bar("phase",name="paused")
                    continue
                if paused or (task and task.done()):
                    try:
                        pcm = task.result() if task else b""
                    except Stop as exc:
                        if str(exc)!="limit":raise
                        self.new_segment()
                        pcm=b""
                    task=None
                    paused=False
                    if not self.media.running:
                        self.media.open()
                    self.media.queue.extend(pcm + bytes(-len(pcm)%d.BLOCK))
                    self.notify_bar("phase",name="reply" if pcm else "listen")
                now=time.monotonic()
                if now>=beat:
                    beat=now+.08
                    self.notify_bar("level",mic=int(self.media.volume) if self.media.running else 0,
                              out=int(self.media.sound) if self.media.running else 0,seconds=int(now-self.start))
                if task:
                    continue
                playing=bool(self.media.queue or self.media.pending)
                block=self.media.listen()
                if playing and not (self.media.queue or self.media.pending):
                    self.notify_bar("phase",name="listen")
                if not block:
                    continue
                loud=d.level(block)>2
                if not recording:
                    lead.append(block)
                    voiced=voiced+1 if loud else 0
                    if voiced<5:
                        continue
                    if playing:
                        self.media.cut()
                    self.notify_bar("phase",name="hearing")
                    recording.extend(b"".join(lead))
                    lead.clear()
                    quiet=voiced=0
                else:
                    recording.extend(block)
                    quiet=0 if loud else quiet+1
                if len(recording)>d.MAX_SECONDS*48000:
                    # The microphone must not turn a partial utterance into
                    # a command because a recording buffer was full.
                    self.notify_bar("skipped",interrupted=0,reason="incomplete")
                    raise Stop("limit")
                if quiet>=48:
                    self.media.close()
                    task=asyncio.create_task(self.turn(bytes(recording)))
                    recording.clear()
        finally:
            self.command.stopped.set()
            self.command.unshare()
            self.media.close()
            if self.inflight:
                self.inflight.close()
            if task:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
            self.notify_bar("released")


def main(mode,name,model):
    from . import windows_identity
    if (mode not in ("listen","actions") or getattr(windows_identity,"COMMUNITY",None) is not True
            or hasattr(windows_identity,"PROJECT") or (d.ROOT/"reservations.sqlite").exists()):
        raise Stop("config")
    cmd=d.Commands()
    if mode=="actions":cmd.enable_recovery()
    threading.Thread(target=cmd.read,daemon=True).start()
    asyncio.run(Community(name,model,mode=="actions",d.Devices(),cmd).run())


if __name__=="__main__":
    logging.disable(logging.CRITICAL)
    try:
        main(*sys.argv[1:])
    except BaseException as exc:
        reason=str(exc) if isinstance(exc,Stop) else "provider"
        if reason not in {"key","model","cancelled","limit","stopped","config","devices","audio_route","action","speech","consent"}:
            reason="provider"
        d.publish("ended",reason=reason)
    finally:
        os._exit(0)
