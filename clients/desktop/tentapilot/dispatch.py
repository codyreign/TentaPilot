"""Single-writer coordinator between the voice transport and platform adapters."""

from _ctypes import COMError
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import ctypes as ct
import base64
import json
import queue
import re
import threading
import time
from . import chrome, platform_win as win, local, rendered
from .editors import Editors, probe
from .navigation import Landing, Navigator
from .activity_events import OPS, FIELDS, field_mask
from .web_tasks import Sites
from .transactions import AuthoredSpan, EditorBinding, PacedTyping, caret_geometry, editor_evidence, until
from freefall.live.workflow import FULL_ACCESS, allowed, edge_insertion, leaves_target

BIND = {"view_window", "fill_fields", "edit_range", "named_control"}
OUTGOING = {"send_draft", "send_dm", "post_channel"}
READINGS = frozenset((*local.host_facts.READINGS, "battery"))
INDEPENDENT = frozenset(("device_info", "start_timer", "typing_control", "unshare"))
TOKEN = re.compile("[a-f0-9]{32}")


@dataclass
class Reply:
    generation: int
    lines: tuple = ()
    display: str = ""
    data: object = None
    shown: object = None


@dataclass(frozen=True, repr=False)
class SiteObservation:
    token: str
    turn: int
    permission: int
    browser: str
    hint: str
    landing: Landing


def validate(event):
    name = event.get("action")
    text = event.get("value")
    return (
        name in OPS
        and TOKEN.fullmatch(event.get("token", ""))
        and type(text) is str
        and (
            text.strip()
            or (
                text == ""
                and name == "insert_text"
                and event.get("replace") in ("selection", "previous", "document")
            )
        )
        and len(text) <= (6500 if name in ("edit_draft", "compose_message") else 3200)
        and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", text)
    )


def observe_arrival(path,binary,prior,valid,requested="",focus=None):
    """Observe the requested program and filename. Focus one new match at most once."""
    pattern=re.compile(r"(?i)(?<![\w.-])"+re.escape(path.stem)+
                       "(?:"+re.escape(path.suffix)+r")?(?![\w.-])")
    def matches(w):
        return w and pattern.search(w.title) and local.belongs_to(w,binary,requested)
    attempted=False
    def check():
        nonlocal attempted
        if not valid():return
        live=win.front()
        if matches(live) and (live.key,live.title) not in prior and live.current():return live
        if attempted:return
        # Never switch to an unrelated old window with the same file name.
        candidates=[w for w in win.windows() if (w.key,w.title) not in prior and matches(w)]
        if len(candidates)!=1 or not valid():return
        attempted=True
        window=candidates[0]
        if (focus(window) if focus else window.focus(valid)) and valid() and window.current():return window
        # Windows may refuse foreground activation. A freshly observed document
        # still counts as opened, never as a keyboard or pointer target.
        if valid() and win.window(window.hwnd)==window and matches(window):return window
    return until(valid,check,3.5)


def init_mta():
    if ct.windll.ole32.CoInitializeEx(None, 0) < 0:
        raise RuntimeError("Windows automation unavailable")


class Dispatcher:
    def __init__(self, session, link):
        self.s = session
        self.link = link
        self.results = queue.SimpleQueue()
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="actions", initializer=init_mta)
        # Threads here have no COM apartment, browser link or input channel.
        # Only independent measurements can execute outside the desktop owner.
        self.readers = ThreadPoolExecutor(len(READINGS), thread_name_prefix="observations")
        self.read_group = self.writer = self.waiting = self.tick = None
        self.editor_stamp = self.author = self.writer_identity = None
        self.reads = {}
        self.projects = None
        from .storage import personal_store

        self.library = personal_store()
        self.generation = -1
        self.hearing = self.serial = 0
        self.warm_facts = {}
        self.preview_read = None
        self.permission = 0
        self.nav = None
        self.catalog = local.AppCatalog()
        self.opened_views = local.OpenedViews()
        self.bound = self.speech = self.direct = None
        self.view_receipt = self.rendered_scope = None
        self.spoken_tab = None
        self.early_launch = None
        self.document_lead = None
        self.blank_token = None
        self.entry_claimed = False
        self.scrolling = self.scroll_tick = None
        self.monitor = local.Monitor()
        self.inverse = None
        self.activated = None
        self.pending_page = self.pending_document = None
        self.file_revisions = None
        self.link_watch = None
        self.edit_target = self.edit_binding = None
        self.rendered_entry = self.blank_transition = None
        self.suspended_document = None
        self.caret = None
        self.delivered = set()
        self.stage = None
        self.form = {}
        self.failed = False
        self.disabled = False
        self.previous = None
        self.hold = False
        self.reconnect = False
        self.pending_site = None

    def trace(self, stage, detail, window=None):
        # Observations are passive. A log error can never fail an action,
        # change its receipt or authorize a second attempt.
        if self.s.generation != self.generation or self.serial != self.permission:
            return
        try:
            editor = None
            if stage in ("early editor result", "editor result", "editor browser result", "editor input"):
                if self.nav.mailbox:
                    window = self.nav.mailbox[0]
                if detail.get("bound") and self.editor.pin:
                    editor = self.editor.pin[2]
            self.s.log.decision(
                stage,
                detail,
                turn=self.request_number,
                window=window,
                editor=editor,
                started=self.action_start,
                masks=self.masks,
            )
        except Exception:
            self.s.log.missed = True

    def mask_fields(self, msg):
        if (
            not self.s.log.masked
            or msg.get("action") not in ("edit_draft", "compose_message")
            and msg["event"] != "draft_lead"
        ):
            return {}
        try:
            data = json.loads(msg["value"])
            if msg.get("action") == "compose_message":
                data = dict(zip(FIELDS, data["value"].split("\n", 2)))
            return {name: field_mask(name, data[name]) for name in FIELDS if data.get(name)}
        except (ValueError, KeyError, TypeError, AttributeError):
            return {}

    def valid(self):
        return self.s.valid(self.generation) and self.permission == self.serial and win.permitted()

    def revoke(self):
        self.modal_chain = ()
        self.dialog_watch = None
        self.study_ticket = None
        self.warm_facts = {}
        self.preview_read = None
        self.file_revisions = None
        if getattr(self, "sites", None):
            self.sites.search_redirect = None
        self.scrolling = self.early_launch = self.inverse = None
        self.activated = None
        self.pending_page = self.pending_document = None
        self.link_watch = None
        self.serial += 1
        if getattr(self, "catalog", None):
            self.catalog.clear()
        self.document_lead = None
        if getattr(self, "monitor", None):
            self.monitor.stop()
        self.view_receipt = self.rendered_scope = None
        self.suspended_document = self.rendered_entry = self.blank_transition = None
        self.edit_binding = self.pending_site = None
        self.editor_stamp = self.author = self.writer_identity = None
        self.writer = self.waiting = self.read_group = None
        self.reads = {}
        self.s.typing = ""
        self.bound = self.direct = None
        win.revoke()

    def warm_readings(self, keys):
        """Speculative work is local only. It cannot publish or satisfy a task."""
        if (type(keys) is not list or len(keys)>len(READINGS)
                or not all(type(k) is str and k in READINGS for k in keys)):
            return
        turn, serial, generation = self.hearing, self.serial, self.s.generation
        def current():
            return (self.serial == serial and self.hearing == turn and self.s.valid(generation)
                    and "events" in self.s.access and not self.s.options["approval"] and win.permitted())
        if self.s.phase != "hearing" or not current():return
        for key in keys:
            # Read time-sensitive values at the instant of the final command.
            if key in ("time","uptime") or key in self.warm_facts:continue
            job=self.readers.submit(lambda k=key:local.info(k) if current() else None)
            self.warm_facts[key]=(turn,serial,generation,time.monotonic(),job)

    def fact_job(self,key):
        previous=getattr(self,"warm_facts",{}).pop(key,None)
        if previous and previous[:3]==(self.hearing,self.serial,self.s.generation):
            _,_,_,when,job=previous
            if (time.monotonic()-when<6 and job.done() and not job.cancelled()
                    and not job.exception() and job.result() and "events" in self.s.access
                    and self.valid() and not self.s.options["approval"]):
                return job
        return self.readers.submit(local.info,key)

    def read_fact(self, msg):
        key, group = msg["value"], msg.get("read_group")
        if key not in READINGS:
            return "blocked"
        if self.s.options["approval"]:
            return local.info(key)
        if not group or not TOKEN.fullmatch(group):
            if key not in getattr(self,"warm_facts",{}):return local.info(key)
            return self.fact_job(key).result(timeout=3)
        if group == msg["token"]:
            keys = msg.get("read_keys")
            if (
                not isinstance(keys, list)
                or not 1 < len(keys) <= len(READINGS)
                or keys[0] != key
                or len(set(keys)) != len(keys)
                or not set(keys) <= READINGS
            ):
                return "blocked"
            self.read_group = group
            self.reads = {k: self.fact_job(k) for k in keys}
        if group != self.read_group or key not in self.reads:
            return "blocked"
        return self.reads.pop(key).result(timeout=3)

    def pump_typing(self):
        """At most one input tick queued. Controls run between characters."""
        rolling = getattr(self, "scrolling", None)
        if (
            rolling
            and rolling[3] == self.hearing
            and not self.writer
            and (self.scroll_tick is None or self.scroll_tick.done())
        ):
            self.scroll_tick = self.pool.submit(self.advance_scroll, rolling)
        job = self.writer
        if (
            job
            and job.state == "running"
            and time.monotonic() >= job.due
            and (self.tick is None or self.tick.done())
        ):
            self.tick = self.pool.submit(self.advance, job)

    def advance_scroll(self, job):
        """One local motion interval. Speech, revocation or focus loss interrupts it."""
        w, lines, speed, turn = job

        def current():
            return (
                job is self.scrolling
                and turn == self.hearing
                and self.valid()
                and not self.disabled
                and allowed(getattr(self.s, "access", FULL_ACCESS), "scroll_view")
                and w.current()
            )

        # Attest the browser tab once per short movement interval. Recheck
        # foreground, permission and speech interruption on every frame.
        if not current() or self.action_surface() != w:
            if job is self.scrolling and turn == self.hearing:
                self.scrolling = None
            return
        try:
            moved = self.nav.tree.scroll_view(w, lines, current, speed, rolling=True)
        except Exception:
            moved = "unavailable"
        if moved != "completed" and job is self.scrolling and turn == self.hearing:
            self.scrolling = None

    def scroll_request(self, w, value, *, discover=False):
        prior = self.scrolling
        self.scrolling = None
        if value == "stop":
            return "completed"
        if value in ("faster", "slower"):
            if not prior or prior[0] != w:
                return "unavailable"
            paces = ("slow", "normal", "fast")
            speed = paces[max(0, min(2, paces.index(prior[2]) + (1 if value == "faster" else -1)))]
            lines = prior[1]
            rolling = True
        else:
            spec = re.fullmatch(r"(-?[1-8])(?: (slow|normal|fast) (once|continuous))?", value)
            if not spec:
                return "blocked"
            lines, speed, rolling = int(spec[1]), spec[2] or "normal", spec[3] == "continuous"
        turn = self.hearing

        def current():
            return self.valid() and turn == self.hearing and not self.disabled

        result = self.nav.tree.scroll_view(w, lines, current, speed, rolling=rolling)
        if result == "name_miss" and not (discover and not rolling and current() and w.current()):
            return "unavailable"
        self.trace("scroll result", dict(result=result, rolling=rolling, speed=speed), w)
        if result == "completed" and rolling and current() and w.current():
            self.scrolling = (w, lines, speed, turn)
        return result

    def advance(self, job):
        if job is not self.writer:
            return
        try:
            job.advance(lambda: job is self.writer and self.valid(), time.monotonic())
        except Exception:
            job.state = "held"
        if job is self.writer and job.state in ("finished", "held"):
            self.typing_receipt(job)

    def typing_receipt(self, job):
        if job is not self.writer or self.serial != self.permission:
            return
        state = job.state
        self.output(
            f"typing {self.writer_token} {state} {job.position} {len(job.text)}",
            display="typing",
            data=(state, job.position, len(job.text), self.writer_turn),
        )
        if state in ("running", "paused"):
            return
        if state in ("finished", "cancelled") and job.position and self.writer_identity:
            self.author = AuthoredSpan.capture(self.writer_identity, job.target.expected, job.position)
        self.writer_identity = None
        self.writer = None
        waiting, self.waiting = self.waiting, None
        if waiting:
            if state == "finished" and self.valid() and time.monotonic() - waiting[-1] < 80:
                self._run(*waiting)
            else:
                self.output(waiting[3]["token"] + " blocked")

    @staticmethod
    def same_app_window(expected, live):
        return bool(
            expected
            and live
            and expected.key == live.key
            and expected.program == live.program
            and expected.hosted == live.hosted
        )

    def confirm_app_focus(self, target):
        """Complete an explicit activation without repeating a launch or choosing a sibling."""
        if not target or not self.valid():
            return None
        current = win.front()
        if current == target:
            return current
        # A preview can be several seconds old. The title is a document
        # attribute, not part of the process lifetime. Reacquire by HWND
        # only here, before any editor identity or write has been bound.
        live = win.window(target.hwnd)
        if not self.same_app_window(target, live) or not self.valid():
            self.trace("activation check", dict(reason="window changed or revoked"), target)
            return None
        focused = self.nav.activate_app(live)
        ok = self.same_app_window(target, focused) and self.valid() and focused.current()
        self.trace(
            "activation check",
            dict(
                titleChanged=target.title != live.title,
                focusChanged=not self.same_app_window(target, current),
                confirmed=ok,
            ),
            target,
        )
        return focused if ok else None

    def prepare_entry(self, msg, turn, access):
        """Consume only this utterance's verified empty document, at most once."""
        token, props = msg.get("token",""), msg.get("properties")
        if not TOKEN.fullmatch(token) or self.entry_claimed:
            return
        state = "skipped"
        w, lead = self.speech, self.document_lead
        try:
            if (not self.valid() or not w or not lead or lead[:3] != (turn,self.permission,"new")
                    or not lead[3] or self.caret != lead[3] or self.caret[0] != w or not self.editor_stamp
                    or not self.blank_token or type(props) is not dict or set(props) != {"document","text"}
                    or props["document"] != self.blank_token or token == self.blank_token
                    or self.disabled or self.failed or self.stage or self.bound or self.writer or self.rendered_scope
                    or self.s.options["approval"] or not {"inspect","edit","interact"} <= access
                    or w.hosted or w.program in win.BROWSERS | win.SHELL):
                return
            text = props["text"]
            if (type(text) is not str or not text.strip() or len(text)>600 or not text.replace("\n","").isprintable()
                    or turn != self.hearing or self.s.phase != "hearing" or not w.current()):
                return
            point = win.InsertionPoint(self.nav.tree,w,selection=None)
            if (point.expected not in (("",""),("","\n")) or self.nav.tree.key(point.node) != self.caret[1]
                    or not point.readable_document(self.valid) or not w.current() or not self.valid()
                    or turn != self.hearing or self.s.phase != "hearing"):
                return
            self.entry_claimed = True
            state = "uncertain"
            result = self.pacing(dict(token=token,action="insert_text",value=text,empty_only=1),False)
            if result==("completed",) and self.valid() and turn==self.hearing:
                state = "ready"
                self.document_lead = None
                self.blank_token = None
                self.editor_result(token,self.speech,"editor")
        finally:
            if self.valid() and turn==self.hearing:
                self.trace("early writing", dict(outcome=state), w)
                self.output("entry " + token + " " + state)

    def prepare_document(self, msg, turn, access):
        """Run on the one input owner. Tokens and observations never survive a new utterance."""
        from freefall.live.workflow import prefix_style, typography

        token, target = msg.get("token", ""), msg.get("target")
        if target == "entry":
            self.prepare_entry(msg, turn, access)
            return
        props = msg.get("properties", {})
        w = self.speech
        if (not TOKEN.fullmatch(token) or target not in ("new", "style") or self.document_lead
                or not {"inspect", "edit", "interact"} <= access or self.s.options["approval"]
                or self.disabled or self.bound or self.writer or self.stage or self.failed
                or not self.valid() or turn != self.hearing or self.s.phase != "hearing"
                or not w or w.hosted or w.program in win.BROWSERS | win.SHELL
                or not self.caret or self.caret[0] != w or not w.current()):
            return
        scope = self.rendered_scope
        if scope:
            if scope[:4] != (turn, self.permission, w, self.caret[1]):
                return
            page = rendered.Document.detect(self.nav.tree, w)
            if not page or (page.key, page.read()) != scope[3:]:
                return
        elif not self.editor_stamp or target != "new":
            return
        else:
            point = win.InsertionPoint(self.nav.tree, w, selection=None)
            key = self.nav.tree.key(point.node)
            if (not key or self.caret[1] != key
                    or editor_evidence((w.key, w.hosted, key), point.expected, self.author)[1] != self.editor_stamp
                    or not point.readable_document(self.valid)):
                return
        if target == "new" and props != {} or target == "style" and not prefix_style(props):
            return
        if self.s.phase != "hearing" or not self.valid() or turn != self.hearing or not w.current():
            return
        # Record dispatch before any possible input. If the provider disappears
        # mid-command, the final plan must never issue the same input again.
        self.document_lead = turn, self.permission, target, None, None
        ready = False
        try:
            if target == "new":
                ok = self.new_document(dict(value="new", token=token, preview_turn=turn), False)
                w = self.activated
            else:
                ok = self.perform(dict(action="edit_range", token=token, window_op="typography",
                                       value=typography(dict(ranges=[props]))), False)
            if (ok != ("completed",) or not self.valid() or turn != self.hearing or not w or not w.current()):
                return
            self.remember_focus(w)
            result = self.probe_surface(w, access)
            if (not result or not self.caret or not w.current() or not self.valid() or turn != self.hearing
                    or target == "new" and result not in ("canvas 0", "editor")
                    or target == "style" and (not self.rendered_scope or self.rendered_scope[3:] != scope[3:])):
                return
            self.speech = w
            self.editor_result(token, w, result)
            self.document_lead = turn, self.permission, target, self.caret, props
            self.blank_token = token if target=="new" else None
            ready = True
        finally:
            if turn == self.hearing and self.valid():
                if not ready:
                    self.caret = self.editor_stamp = self.rendered_scope = None
                self.trace("early document", dict(operation=target, verified=ready), w)
                self.output("document " + token + " " + target + (" ready" if ready else " uncertain"))

    def new_document(self, msg, approved):
        """One standard editor action. Observe a new blank surface before allowing a follow-up."""
        w = win.front()
        preview = msg.get("preview_turn")
        lead = self.document_lead
        if preview is None and lead and lead[:3] == (self.hearing, self.permission, "new"):
            # A final plan can echo the already-issued opening. Consume it
            # once, checking the exact blank. No second shortcut on a miss.
            if (not lead[3] or self.caret != lead[3] or w != lead[3][0] or msg.get("value") != "new"
                    or not w.current() or not self.valid() or self.disabled or self.failed or self.writer):
                return ("blocked",)
            page = rendered.Document.detect(self.nav.tree, w)
            if page:
                blank = page.key == self.caret[1] and page.read() == (0, 0)
            else:
                point = win.InsertionPoint(self.nav.tree, w, selection=None)
                blank = (self.nav.tree.key(point.node) == self.caret[1]
                         and point.expected in (("", ""), ("", "\n")))
            if not blank or not self.valid() or not w.current():
                return ("blocked",)
            self.document_lead = None
            return ("completed",)
        verify_only = msg.get("verify_blank") == 1
        field_only = verify_only and msg.get("verify_field") == 1
        conditional = verify_only or msg.get("reuse_blank") == 1
        # A control chosen from an inspection may change the caption. It may
        # never transfer a write to a different process, window or hosted app.
        if verify_only:
            if not self.same_app_window(self.bound, w) or not self.valid() or self.writer or self.failed:
                return ("blocked",)
            self.bound = self.activated = w
            self.editor_stamp = self.caret = None
        if conditional and "inspect" not in getattr(self.s, "access", FULL_ACCESS):
            return ("blocked",)
        # A just-activated app can finish updating its caption between
        # decisions. Only a new blank document may rebind here, never text.
        if (
            msg["value"] == "new"
            and not self.bound
            and self.activated != w
            and self.same_app_window(self.activated, w)
            and self.valid()
        ):
            self.activated = w
            self.caret = self.editor_stamp = None
        if (
            not w
            or self.writer
            or self.disabled
            or self.failed
            or not self.valid()
            or w.program in win.SHELL or (not field_only and w.program in win.BROWSERS)
            or msg["value"] != "new"
            or self.bound
            and w != self.bound
            or not approved
            and w != (self.activated or self.speech)
        ):
            return ("blocked",)
        tree = self.nav.tree

        def tabs(window):
            return len(tree.find(tree.root(window), "TabItem", hidden=True))

        def active():
            return (self.valid() and not self.disabled and not self.writer and not self.failed and w.current()
                    and (preview is None or preview == self.hearing and self.s.phase == "hearing"))

        allow_page = not field_only and {"inspect","edit","interact"} <= getattr(self.s,"access",FULL_ACCESS)
        if allow_page:
            page = rendered.Document.detect(tree, w)
            if not page and conditional:
                plain = rendered.BlankBuffer.detect(tree, w)
                if plain and active():
                    if self.editor_stamp or self.caret and self.caret not in ((w,plain.key),(w,plain.key[1])):
                        return ("blocked",)
                    self.caret, self.editor_stamp = (w, plain.key), None
                    return ("completed",)
            if page and active():
                if conditional and page.read() == (0, 0):
                    self.caret, self.editor_stamp = (w, page.key), None
                    self.rendered_scope = (self.hearing, self.permission, w, page.key, (0, 0))
                    return ("completed",)
                if verify_only:
                    return ("blocked",)
                baseline = page.read()
                if preview is not None and (not self.rendered_scope or
                        self.rendered_scope[2:] != (w, page.key, baseline)):
                    return ("blocked",)
                if not win.shortcut((17, 78), lambda: active() and page.current() and page.read() == baseline):
                    return ("unavailable",)
                def opened():
                    live = win.front()
                    if (not live or (live.pid,live.born,live.program)!=(w.pid,w.born,w.program)
                            or live.key==w.key and live.title==w.title):
                        return None
                    doc = rendered.Document.detect(tree, live)
                    if doc and doc.read() == (0, 0) and (live.key != w.key or doc.key != page.key):
                        return doc
                doc = until(self.valid, opened, 2.4)
                if not doc:
                    return ("unavailable",)
                self.direct = self.bound = None
                self.activated = doc.window
                self.remember_focus(doc.window)
                if self.caret != (doc.window, doc.key):
                    return ("blocked",)
                self.rendered_scope = (self.hearing, self.permission, doc.window, doc.key, (0, 0))
                return ("completed",)

        # Foreground activation can finish before UI Automation transfers
        # focus from the tab strip or toolbar into the document.
        attempted_focus = False
        previous_field = None
        reason = "focus pending"

        def ready():
            nonlocal attempted_focus, previous_field, reason
            node = tree.api.GetFocusedElement()
            if not node:
                return None
            if node.CurrentIsPassword or win.PRIVATE_TITLE.search(node.CurrentName or ""):
                reason = "private control"
                return ("blocked",)
            root = tree.root(w)
            if not node.CurrentHasKeyboardFocus or not node.CurrentIsEnabled or not tree.inside(node, root):
                reason = "focus pending"
                return None
            role = node.CurrentControlType
            if verify_only and allow_page and role in (50006, 50025, 50030, 50033):
                # A discovered control may have swapped a home view for a
                # canvas after the click receipt. Recheck inside the same
                # bounded wait, without selecting or invoking anything.
                if not tree.pattern(node, "Text") and not tree.pattern(node, "Value"):
                    late = rendered.Document.detect(tree, w)
                    if late:
                        if (not late.key or tree.key(node) != late.key or late.read() != (0, 0)
                                or not late.current() or not active()):
                            return ("blocked",)
                        return ("canvas", late.key, role)
                    return None
            if role in (50004, 50030) or (role == 50025 and conditional and win.InsertionPoint.value_document(node)):
                key = tree.key(node)
                if previous_field is not None and key != previous_field:
                    reason = "focus changed"
                    return ("blocked",)
                if key:
                    return ("ready", key, role)
                reason = "identity pending"
                return None
            reason = "editor not focused"
            if (
                attempted_focus or field_only
                or self.activated != w and self.speech != w
                or self.bound and not verify_only
                or self.editor_stamp
                or node.CurrentProcessId != w.pid
            ):
                return None
            # Only restore focus within a just-activated editor. Never pick
            # between documents, enter a dialog or touch a private field.
            docs = tree.find(root, "Document", limit=8)
            if len(docs) != 1:
                reason = "no unique visible document"
                if (not docs and msg.get("allow_discovery") and not verify_only and preview is None
                        and role in (50000, 50007, 50011, 50019, 50025, 50026, 50032, 50033)
                        and not tree.find(root, "Edit", limit=32, sample=True)
                        and tree.find(root, "Button", limit=16, sample=True) and active()):
                    # A populated chooser is actionable evidence. Discovery is
                    # read-only and never substitutes for verifying a new page.
                    return ("discover",)
                return None
            doc = docs[0]
            if (
                doc.CurrentProcessId != w.pid
                or not doc.CurrentIsEnabled
                or not doc.CurrentIsKeyboardFocusable
                or doc.CurrentIsPassword
                or doc.CurrentIsOffscreen
                or win.PRIVATE_TITLE.search(doc.CurrentName or "")
                or not tree.pattern(doc, "Text")
                or tree.find(root, "Window", limit=8)
            ):
                return None
            if active() and tree.api.CompareElements(node, tree.api.GetFocusedElement()):
                previous_field = tree.key(doc)
                if not previous_field:
                    return None
                attempted_focus = True
                doc.SetFocus()
            return None

        try:
            state = until(active, ready, 1.0)
            if state and state[0] == "discover" and active():
                self.trace("document target", dict(reason=reason, focusRequested=False), w)
                return ("name_miss",)
            if state and state[0] == "canvas" and active():
                self.caret, self.editor_stamp = (w, state[1]), None
                self.rendered_scope = (self.hearing, self.permission, w, state[1], (0, 0))
                return ("completed",)
            if not state or state[0] != "ready":
                self.trace("document target", dict(reason=reason, focusRequested=attempted_focus), w)
                if (not state and not verify_only and not attempted_focus and msg.get("allow_discovery")
                        and active() and not self.bound and not self.editor_stamp
                        and reason in ("no unique visible document", "editor not focused", "focus pending")):
                    return ("name_miss",)
                return ("blocked",) if state else ("unavailable",)
            _, key, role = state
            if attempted_focus and active():
                self.caret = (w, key)
            if conditional:
                # The planner knows the relationship to existing work. Only the
                # foreground host can prove whether this editor is actually empty.
                try:
                    point = win.InsertionPoint(tree, w, selection=None)
                except win.MissingCaret:
                    if (not verify_only and not attempted_focus and msg.get("allow_discovery")
                            and active() and not self.bound and not self.editor_stamp):
                        return ("name_miss",)
                    return ("blocked",)
                identity = (w.key, w.hosted, key)
                shape, stamp = editor_evidence(identity, point.expected, self.author)
                if (
                    tree.key(point.node) != key
                    or self.editor_stamp and self.editor_stamp != stamp
                    or self.caret and self.caret != (w, key)
                    or not active()
                ):
                    return ("blocked",)
                empty = point.expected in (("", ""), ("", "\n"))
                self.trace("document target", dict(shape=shape, reuse=empty), w)
                if verify_only and not empty:
                    return ("blocked",)
                if role == 50004 and not field_only and not point.readable_document(active):
                    # A blank filter or title box is not a blank document.
                    if (not verify_only and not attempted_focus and msg.get("allow_discovery")
                            and active() and not self.bound and not self.editor_stamp):
                        return ("name_miss",)
                    return ("blocked",)
                if empty:
                    self.caret, self.editor_stamp = (w, key), stamp
                    return ("completed",)
            if preview is not None:
                if self.rendered_scope or self.caret != (w, key) or not self.editor_stamp:
                    return ("blocked",)
                point = win.InsertionPoint(tree, w, selection=None)
                if editor_evidence((w.key, w.hosted, key), point.expected, self.author)[1] != self.editor_stamp:
                    return ("blocked",)
            count = tabs(w)
            if role == 50004 and not count:
                self.trace("document target", dict(reason="standalone field"), w)
                return ("blocked",)
            self.s.log.target(msg["token"], w.name)

            def current():
                if not active():
                    return False
                if (conditional or preview is not None) and point.snapshot(selection=None) != point.expected:
                    return False
                focused = tree.api.GetFocusedElement()
                return bool(
                    focused
                    and focused.CurrentHasKeyboardFocus
                    and not focused.CurrentIsPassword
                    and focused.CurrentIsEnabled
                    and tree.key(focused) == key
                )

            # A partially delivered shortcut must never be retried.
            if not win.shortcut((17, 78), current):
                self.trace("document target", dict(reason="shortcut not confirmed"), w)
                return ("blocked",)
        except Exception as exc:
            self.trace("document target", dict(error=type(exc).__name__), w)
            return ("unavailable",)
        self.caret = self.bound = self.direct = self.activated = None
        blank_key = None

        def arrived():
            nonlocal blank_key
            live = win.front()
            if not live or (live.pid, live.born, live.program) != (w.pid, w.born, w.program):
                return None
            try:
                point = win.InsertionPoint(tree, live)
                if point.expected not in (("", ""), ("", "\n")):
                    return None
                if (
                    live.key != w.key
                    or count < tabs(live)
                    or live.title != w.title
                    and tree.key(point.node) != key
                ):
                    if conditional:
                        blank_key = tree.key(point.node)
                        if not blank_key:
                            return None
                    return live
            except Exception:
                return None

        self.activated = until(self.valid, arrived, 1.6)
        if not self.activated:
            return ("unavailable",)
        self.remember_focus(self.activated)
        if conditional and self.caret != (self.activated, blank_key):
            return ("blocked",)
        return ("completed",)

    def pacing(self, msg, approved):
        if self.disabled or not self.valid():
            return ("blocked",)
        lead = self.document_lead
        if (msg["action"] != "typing_control" and lead and lead[:2] == (self.hearing, self.permission)
                and not lead[3]):
            return ("blocked",)
        value = msg["value"]
        job = self.writer
        if msg["action"] == "typing_control":
            if not job or not job.tune(value, time.monotonic()):
                return ("unavailable",)
        else:
            w = win.front()
            if job or not w or self.bound and self.bound != w:
                return ("blocked",)
            scope = msg.get("replace")
            position = msg.get("position")
            if "position" in msg and (
                msg["action"] != "insert_text"
                or "replace" in msg
                or msg.get("empty_only")
                or not self.editor_stamp
                or "inspect" not in getattr(self.s, "access", FULL_ACCESS)
                or position is None
            ):
                return ("blocked",)
            try:
                point = win.InsertionPoint(
                    self.nav.tree, w, selection=None if scope == "document" else scope == "selection"
                )
            except win.MissingCaret:
                if (msg["action"] == "insert_text" and not scope and not position and not self.editor_stamp
                        and not self.failed and w == (self.activated or self.speech)
                        and {"edit","inspect","interact"} <= getattr(self.s,"access",FULL_ACCESS)):
                    doc = rendered.Document.detect(self.nav.tree, w)
                    if doc:
                        if self.caret != (w, doc.key) or doc.read() != (0, 0):
                            return ("blocked",)
                        self.s.log.target(msg["token"], w.name)
                        self.author = self.caret = None
                        # A dirty caption can arrive before the last chunk.
                        # Monitor this page only, never a later write or a tab.
                        self.rendered_entry = (w, doc.key, self.hearing, self.permission, time.monotonic()+3)
                        try:
                            ok = doc.write(value, self.valid) and self.after_rendered_write(doc)
                        finally:
                            self.rendered_entry = None
                        self.trace("rendered entry", dict(countMatched=bool(ok)), w)
                        return ("completed" if ok else "unavailable",)
                    plain = rendered.BlankBuffer.detect(self.nav.tree, w)
                    if plain:
                        if self.caret != (w,plain.key) or self.bound and self.bound != w:
                            return ("blocked",)
                        self.s.log.target(msg["token"], w.name)
                        self.author = self.caret = None
                        ok = plain.write(value, self.valid)
                        if ok:
                            live = win.front()
                            ok = self.same_app_window(w, live) and self.valid()
                            if ok:
                                self.activated = live
                        self.trace("buffer entry", dict(textMatched=bool(ok)), w)
                        return ("completed" if ok else "unavailable",)
                # Only the initial probe can issue this receipt. Nothing has
                # moved, been focused, typed or submitted by this operation.
                if (msg.get("allow_discovery") and not self.editor_stamp and not self.bound
                        and not scope and position is None and not msg.get("empty_only")
                        and w == (self.activated or self.speech) and w.current() and self.valid()
                        and "inspect" in getattr(self.s, "access", FULL_ACCESS)):
                    self.trace("editor discovery", dict(reason="no caret", inputAttempted=False), w)
                    return ("name_miss",)
                return ("blocked",)
            key = self.nav.tree.key(point.node)
            if (scope or position is not None or msg.get("empty_only") or not approved) and (
                not key or self.caret != (w, key)
            ):
                return ("blocked",)
            identity = (w.key, getattr(w, "hosted", ()), key) if key else None
            if (
                self.editor_stamp
                and editor_evidence(identity, point.expected, self.author)[1] != self.editor_stamp
            ):
                return ("blocked",)
            if getattr(point, "value_only", False) is True and (
                scope or position is not None or msg["action"] != "insert_text" or not msg.get("empty_only")
            ):
                return ("blocked",)
            if scope is not None and (
                msg.get("empty_only")
                or scope not in ("selection", "previous", "document")
                or not point.stage_revision(scope, identity, self.author)
            ):
                return ("blocked",)
            job = PacedTyping(point, value) if msg["action"] == "type_paced" else None
            if msg.get("empty_only") and point.expected not in (("", ""), ("", "\n")):
                return ("blocked",)
            # Probe before the first character. Unsupported controls never
            # get a partial first line or an Enter keystroke.
            if position is not None:
                plan = edge_insertion(position, value, point.expected)
                if not plan:
                    return ("blocked",)
                anchor, value = plan
            use_range = False
            if (scope or "\n" in value) and not point.multiline(self.valid):
                # Only a capability probe has run. Use the range writer for
                # one plain revision, never retry after either writer runs.
                use_range = bool(scope and self.editor_stamp and msg["action"] == "insert_text"
                                 and value and value.isprintable() and identity
                                 and {"edit", "inspect", "interact"} <= getattr(self.s, "access", FULL_ACCESS))
                if not use_range:
                    self.trace("entry readback", dict(stage="no native range", confirmed=False), w)
                    return ("blocked",)
            if position is not None and not point.move_to_edge(anchor, self.valid):
                return ("blocked",)
            if not self.valid():
                return ("blocked",)
            self.s.log.target(msg["token"], w.name)
            self.editor_stamp = self.author = None
            if msg["action"] == "insert_text":
                old = (
                    point.revision["target"]
                    if scope and isinstance(getattr(point, "revision", None), dict)
                    else None
                    if scope
                    else ""
                )
                inserted = point.replace_range(value, self.valid) if use_range else point.insert(value, self.valid, bulk=True)
                self.trace("entry readback", dict(stage=point.readback, confirmed=bool(inserted)), w)
                if not inserted or not self.valid():
                    return ("unavailable",)
                # The editor may rename its window and place the caret away
                # from the verified insertion. Keep the actual written range.
                state = point.expected
                proof = getattr(point, "verified_entry", None)
                if isinstance(proof, tuple):
                    live, state = proof
                    if live != w:
                        if self.activated == w:
                            self.activated = live
                        if self.speech == w:
                            self.speech = live
                        if self.caret == (w, key):
                            self.caret = live, key
                if self.valid() and getattr(point, "value_only", False) is not True:
                    self.author = AuthoredSpan.capture(identity, state, len(value))
                    if self.author and old is not None and len(old) <= 800 and not msg.get("inverse"):
                        # Ephemeral and local. Only the displaced span, no
                        # document, clipboard or assistant-generated undo text.
                        self.inverse = ("edit", time.monotonic(), self.author, old)
                return ("completed",)
            self.writer_identity = identity
            self.writer_token, self.writer_turn = msg["token"], self.request_number
            self.writer = job
        self.typing_receipt(job)
        return ("completed",)

    def remember_focus(self, w):
        # Capture identity first. An authorized editor probe may then
        # attach a local document version to this utterance.
        self.editor_stamp = self.caret = None
        if w and not self.writer and w.current():
            try:
                tree = self.nav.tree
                node = tree.api.GetFocusedElement()
                key = tree.key(node)
                if key and not node.CurrentIsPassword and node.CurrentHasKeyboardFocus:
                    self.caret = w, key
            except Exception:
                pass

    def probe_surface(self, w, access):
        # Resolve the live surface before asking for a route. In particular,
        # launchers discovered by a focused container need the same lookup
        # as controls found by the initial probe.
        result = self.detect_surface(w, access)
        if ({"inspect","memory","interact"} <= access and getattr(w, "program", None)
                and (result in ("controls", "editor") or not result and w.program in win.BROWSERS)
                and ("web" if w.program in win.BROWSERS else "apps") in access
                and not self.s.options["approval"] and self.valid() and w.current()):
            try:
                from freefall.live.learning import Catalog
                scope = self.study_scope(w)
                if scope:
                    profile, revision, address, doc = scope
                    routes = set()
                    known = Catalog(self.library).prefers_controls(
                        profile, revision, self.valid, address=address, routes=routes)
                    if ((routes or known) and (not address or self.nav.tree.address(w,doc)==address)
                            and self.valid() and w.current()):
                        # Never replace a focused native editor or draft with a historical hint.
                        if "search_here" in routes and (result != "editor" or address):
                            return "controls search"
                        if result == "controls" and "document_action" in routes:
                            return "controls document"
                        if known and result != "editor":
                            return "controls known"
            except Exception:
                pass  # Optional local evidence must not block the regular probe.
        return result

    def detect_surface(self, w, access):
        result = probe(self.nav, w)
        if result or not {"inspect", "interact", "edit"} <= access:
            return result
        page = rendered.Document.detect(self.nav.tree, w)
        if page and page.key and self.caret == (w, page.key):
            observed = page.read()
            if observed is not None:
                self.rendered_scope = (self.hearing, self.permission, w, page.key, observed)
                # Project choices from this exact probe only. Labels stay out of routing logs.
                labels = [k[6:] for k in page.controls if k.startswith("style:")
                          and re.fullmatch(r"[\w][\w .-]{0,59}", k[6:])]
                self.probed_styles = (self.rendered_scope, labels[:20])
                return "canvas " + str(observed[1])
        elif not page and self.caret and self.caret[0] == w:
            plain = rendered.BlankBuffer.detect(self.nav.tree, w)
            if plain and self.caret[1] in (plain.key[1],plain.key):
                self.caret = (w, plain.key)
                return "editor"
        if not w.hosted and w.program not in win.BROWSERS | win.SHELL and w.current():
            # A launcher often focuses a window or pane, with no text
            # pattern. Describe live controls without inventing an editor.
            tree = self.nav.tree
            node = tree.api.GetFocusedElement()
            if (node and node.CurrentProcessId == w.pid and node.CurrentHasKeyboardFocus
                    and node.CurrentIsEnabled and not node.CurrentIsPassword and not node.CurrentIsOffscreen
                    and node.CurrentControlType in (50025,50032,50033)):
                root = tree.root(w)
                if ((tree.api.CompareElements(node,root) or tree.inside(node,root))
                        and tree.find(root, "Button", limit=8, sample=True) and w.current()):
                    return "controls"

    def destination_probe(self, token, turn, w, access):
        """Wait for the focused provider, never refocus or send another input."""
        if "inspect" not in access:
            return
        def current():
            return (self.valid() and turn == self.hearing and self.s.phase == "hearing"
                    and self.speech == w and not self.writer and not self.disabled and w.current())

        last = None
        attempts = 0
        def inspect():
            nonlocal last, attempts
            attempts += 1
            self.remember_focus(w)
            try:
                last = self.probe_surface(w, access)
                if last and last != "controls":
                    return last
                # A provider can have a readable document and no Value
                # pattern while its accessibility tree is being assembled.
                if (not last and self.caret and not w.hosted and w.program not in win.BROWSERS | win.SHELL
                        and {"interact","edit"} <= access and current()):
                    point = win.InsertionPoint(self.nav.tree, w, selection=None)
                    if (self.caret == (w,self.nav.tree.key(point.node))
                            and point.node.CurrentControlType in (50004,50030)
                            and point.readable_document(current)):
                        return "editor"
            except (win.MissingCaret, COMError):
                last = None
            return None

        result = until(current, inspect, 0.36) or last
        if current():
            self.trace("editor probe", dict(state=result or "unobserved", attempts=attempts), w)
            if result:
                self.editor_result(token, w, result)

    def after_rendered_write(self, doc):
        """Consume only the just-observed page, even if the write changed its caption."""
        live = win.front()
        if not self.same_app_window(doc.window, live) or not self.valid() or not doc.current():
            return False
        if live != doc.window:
            confirmed = rendered.Document.detect(self.nav.tree, live)
            if (not confirmed or confirmed.key != doc.key or confirmed.read() != doc.read()
                    or not self.valid() or not live.current()):
                return False
            if self.bound == doc.window:
                self.bound = live
                self.view_receipt = self.edit_binding = self.edit_target = None
            self.trace("title refreshed", dict(sameDocument=True), live)
        self.activated = live
        self.rendered_scope = None
        return True

    def editor_result(self, token, w, result):
        line = "editor " + token + " " + result
        scope, labels = getattr(self, "probed_styles", (None, ()))
        self.probed_styles = (None, ())
        if (result.startswith("canvas ") and scope and scope is self.rendered_scope
                and scope[:3] == (self.hearing, self.permission, w)):
            # A single ASCII record binds word count and observed style names to the turn.
            line += "".join(" " + label.encode("utf-8").hex() for label in labels)
        if (
            result == "editor"
            and self.caret
            and self.caret[0] == w
            and not self.writer
            and "inspect" in getattr(self.s, "access", FULL_ACCESS)
            and not self.s.options["approval"]
            and w.program not in win.BROWSERS
        ):
            try:
                point = win.InsertionPoint(self.nav.tree, w, selection=None)
                key = self.nav.tree.key(point.node)
                if key and key == self.caret[1] and self.valid():
                    identity = (w.key, w.hosted, key)
                    shape, self.editor_stamp = editor_evidence(identity, point.expected, self.author)
                    line += " " + (shape + " " + caret_geometry(point.expected)).rstrip()
            except Exception:
                # Some controls have ValuePattern but no readable TextPattern.
                pass
        self.output(line)

    def surface(self, token, turn, w):
        # A routing hint only. No title, document, address or handle crosses
        # this boundary and the normal target binding still gates all input.
        if w and turn == self.hearing and self.valid() and w.current():
            name = self.nav.surface_name(w) if isinstance(self.nav, Navigator) else w.name
            if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._()+-]{0,47}", name):
                self.output("surface " + token + " " + name)

    def submit(self, message, approved=False):
        if message["event"]=="prepare" and message.get("kind_hint")=="readings":
            if TOKEN.fullmatch(message.get("token","")):self.warm_readings(message.get("target"))
            return
        if message["event"] == "prepare" and message.get("kind_hint") == "inventory":
            from freefall.live import workspace

            label = message.get("target")
            turn, serial, generation = self.hearing, self.serial, self.s.generation
            self.preview_read = None
            def valid():
                return (self.hearing == turn and self.serial == serial and self.s.valid(generation)
                        and "read" in self.s.access and not self.s.options["approval"] and win.permitted())
            if self.s.phase == "hearing" and label and valid():
                try:
                    label = workspace.relative(label, root_ok=True)
                except (TypeError, ValueError, workspace.Stop):
                    return
                future = self.readers.submit(workspace.prepare_inventory, label, local.folder, valid)
                self.preview_read = (turn, serial, generation, future)
                token = message.get("token", "")
                def ready(job):
                    if (TOKEN.fullmatch(token) and not job.cancelled() and not job.exception() and job.result()
                            and valid() and self.preview_read == (turn, serial, generation, job)):
                        # The spoken directory's spelling only. Directory contents
                        # stay here until the final, fully authorized list operation.
                        try:
                            canonical = workspace.directory_label(label, job.result()[0])
                        except workspace.Stop:
                            return
                        match = base64.b64encode(canonical.encode("utf-8")).decode("ascii")
                        self.results.put(Reply(generation, ("inventory " + token + " " + match,)))
                future.add_done_callback(ready)
            return
        if message["event"] == "phase" and message.get("name") == "hearing":
            self.warm_facts = {}
            self.preview_read = None
            if getattr(self, "sites", None):
                self.sites.search_redirect = None
            if self.inverse and time.monotonic() - self.inverse[1] > 90:
                self.inverse = None
            self.hearing += 1
            if self.scrolling and self.hearing - self.scrolling[3] > 1:
                self.scrolling = None
        # Early work belongs to the upcoming request, even if the worker
        # commits speech while a queued operation is waiting for the UI.
        early = message["event"] in ("prepare", "editor_probe", "draft_lead", "form_lead") or (
            message["event"] == "phase" and message.get("name") == "hearing"
        )
        request = self.s.log.turn + int(early)
        self.pool.submit(
            self._run,
            self.s.generation,
            self.serial,
            self.hearing,
            message,
            approved,
            request,
            time.monotonic(),
        )

    def output(self, *lines, display="", data=None, shown=None):
        self.results.put(Reply(self.generation, lines, display, data, shown))

    def _run(self, generation, permission, turn, msg, approved, request, started):
        if self.s.generation != generation or permission != self.serial:
            return
        if self.generation != generation:
            self.opened_views = local.OpenedViews()
        self.generation = generation
        self.permission = permission
        self.request_number = request
        self.action_start = started
        self.masks = self.mask_fields(msg)
        kind = msg["event"]
        token = msg.get("token", "")
        access = getattr(self.s, "access", FULL_ACCESS)
        if (
            kind in ("draft_lead", "draft_join", "form_lead")
            and not {"inspect", "edit", "interact"} <= access
        ):
            return
        if (kind == "prepare" and msg.get("kind_hint") != "document"
                and ("web" if msg.get("kind_hint") == "site" else "apps") not in access):
            return
        try:
            if not self.nav:
                self.nav = Navigator(win.Tree(), self.valid, self.trace)
                self.nav.catalog = getattr(self, "catalog", None)
                self.editor = Editors(self.nav, self.link)
                self.sites = Sites(self.nav)
                self.sites.library = self.library
                self.sites.can_learn = lambda: "memory" in self.s.access and self.valid()
            if kind == "reset":
                self.opened_views = local.OpenedViews()
                self.writer = self.waiting = self.read_group = None
                self.scrolling = self.early_launch = self.inverse = None
                self.reads = {}
                self.editor_stamp = self.author = self.writer_identity = None
                self.nav.reset()
                self.pending_site = None
                self.sites.route = None
                self.clear_stage(True)
                self.suspended_document = None
                self.edit_binding = None
                self.previous = self.bound = self.direct = self.speech = None
                self.view_receipt = None
                self.spoken_tab = None
                self.activated = None
                self.pending_page = self.pending_document = None
                self.link_watch = None
                self.caret = None
                self.disabled = self.hold = False
                self.delivered.clear()
                return
            if kind == "hold_draft":
                self.hold = bool(self.editor.pin and self.nav.mailbox)
                return
            if kind == "resumed_tasks":
                if msg.get("first") in ("send_draft", "edit_draft", "compose_message") and not self.hold:
                    self.output(display="stop")
                self.hold = False
                return
            if kind == "phase":
                if (msg["name"] in ("listen", "hearing") and "apps" in access
                        and getattr(self, "catalog", None) and not self.disabled):
                    self.catalog.warm(lambda: self.s.generation == generation and self.serial == permission
                                      and self.s.valid(generation) and "apps" in self.s.access,
                                      hearing=msg["name"] == "hearing")
                if msg["name"] == "hearing":
                    self.view_receipt = self.pending_site = self.rendered_scope = self.tab_transition = None
                    self.document_lead = None
                    self.blank_token = None
                    self.entry_claimed = False
                    if self.suspended_document and turn > self.suspended_document[0] + 1:
                        self.suspended_document = None
                    self.edit_binding = None
                    self.spoken_tab = None
                    self.activated = None
                    self.pending_page = self.pending_document = None
                    self.link_watch = None
                    if self.stage:
                        self.previous = (
                            self.stage,
                            self.editor.evidence,
                            self.speech,
                            self.form,
                            self.failed,
                        )
                    self.clear_stage()
                    self.speech = (
                        win.front()
                        if "inspect" in access and self.valid() and not self.s.options["approval"]
                        else None
                    )
                    self.remember_focus(self.speech)
                    self.trace(
                        "speech target",
                        dict(
                            actions=True,
                            approval=self.s.options["approval"],
                            previousHeld=bool(self.previous),
                        ),
                        self.speech,
                    )
                elif msg["name"] == "listen":
                    self.clear_stage()
                    self.previous = self.speech = None
                    self.spoken_tab = None
                    self.caret = None
                return
            if kind == "draft_join":
                self.restore()
                return
            if kind == "editor_probe" and TOKEN.fullmatch(token) and not self.disabled:
                self.surface(token, turn, self.speech)
                if (
                    self.speech
                    and self.speech.program in win.BROWSERS
                    and turn == self.hearing
                    and allowed(access, "close_tab")
                    and isinstance(self.nav, Navigator)
                ):
                    self.spoken_tab = self.nav.tab_snapshot(self.speech)
                if (
                    "memory" in access
                    and self.valid()
                    and turn == self.hearing
                    and not self.s.options["approval"]
                ):
                    try:
                        hints = self.library.context(
                            self.speech.name if self.speech and self.speech.current() else ""
                        )
                        if hints and self.valid():
                            self.output(
                                "hints " + token + " " + base64.b64encode(json.dumps(hints).encode()).decode()
                            )
                    except Exception as exc:
                        self.trace("memory read", dict(error=type(exc).__name__))
            if kind == "proposal":
                if not TOKEN.fullmatch(token):
                    self.output(display="stop")
                    return
                if self.writer and msg["action"] not in INDEPENDENT:
                    # One pending decision already has a token and generation.
                    # Never enqueue a send, a second writer, or an unreviewed write.
                    if (
                        self.writer.state == "running"
                        and self.waiting is None
                        and validate(msg)
                        and msg["action"] not in OUTGOING | {"type_paced", "insert_text", "cart_add"}
                        and (approved or not self.s.options["approval"])
                    ):
                        self.waiting = (generation, permission, turn, msg, approved, request, started)
                    else:
                        self.output(token + " blocked writer")
                    return
                self.trace(
                    "proposal binding",
                    dict(
                        staged=bool(self.stage),
                        failed=self.failed,
                        needsPrepared=bool(msg.get("require_prepared")),
                        boundStage=bool(
                            msg.get("prepared_stage") and msg.get("prepared_stage") == self.stage
                        ),
                        fields=len(self.form),
                        hasSender=bool(self.nav.mailbox),
                        approved=approved,
                    ),
                    self.bound or self.activated or self.speech,
                )
                self.barrier = ""
                if not validate(msg):
                    lines = ("blocked validation",)
                elif not self.valid():
                    lines = ("blocked generation",)
                else:
                    lines = self.perform(msg, approved)
                    if lines and lines[-1] == "blocked":
                        code = self.barrier or ("disabled" if self.disabled else "failed" if self.failed
                                                else "writer" if self.writer else "binding" if self.bound else "target")
                        lines = (*lines[:-1], "blocked " + code)
                if self.serial != permission or self.s.generation != generation:
                    return
                self.output(*lines[:-1], token + " " + lines[-1])
                return
            if kind == "check_surface" and TOKEN.fullmatch(token):
                self.output("atlas " + token + " " + self.verify_study(token))
                return
            if kind == "check_link" and TOKEN.fullmatch(token):
                watch, self.link_watch = self.link_watch, None
                verified = bool(
                    watch
                    and watch[0] == token
                    and time.monotonic() - watch[1] < 10
                    and not self.disabled
                    and self.valid()
                    and self.nav.arrived_at_link(watch[2])
                )
                if self.valid():
                    self.output("arrival " + token + (" 1" if verified else " 0"))
                return
            if kind == "direct":
                result = {"status": "blocked"}
                w = self.bound
                if "inspect" in access and w and self.direct == token and self.valid() and w.current():
                    self.direct = None
                    doc = self.nav.tree.document(w)
                    addr = self.nav.tree.address(w, doc) if doc else None
                    result = self.nav.web_action(
                        self.link,
                        w,
                        addr,
                        msg["payload"],
                        msg.get("link_label"),
                        lambda: self.valid() and self.bound == w and w.current(),
                        document=doc,
                    )
                self.trace(
                    "browser result",
                    dict(
                        status=result.get("status"),
                        via=result.get("via"),
                        pendingChoice=bool(result.get("pendingChoice")),
                        linked=bool(result.get("linked")),
                        controls=len(result.get("rows", [])),
                    ),
                    w,
                )
                # Piggyback verified site identity on a successful direct reply.
                # A miss can still fall back to native controls, so check those after use.
                study = ()
                if result.get("status") == "ok" and getattr(self, "study_ticket", None):
                    study = ("atlas " + token + " " + self.verify_study(token),)
                self.output(*study, "browser " + token + " " + chrome.payload(result))
                return
            if not self.valid() or self.s.options["approval"] or self.disabled or self.writer:
                return
            # A completed range edit can keep its window attached across turns.
            # Re-observe the focused editor for this utterance, never reuse a
            # pre-edit document stamp or start speculative work on a bound window.
            if self.bound and not (
                kind == "editor_probe"
                and turn == self.hearing
                and "inspect" in access
                and self.speech == self.bound
                and self.caret
                and self.caret[0] == self.speech
                and not self.speech.hosted
                and self.speech.program not in win.SHELL | win.BROWSERS
                and self.speech.current()
            ):
                return
            if kind == "prepare" and turn == self.hearing and self.s.phase == "hearing":
                if msg["kind_hint"] == "document":
                    self.prepare_document(msg, turn, access)
                    return
                target = msg["target"]
                self.nav.focused = None
                if msg["kind_hint"] == "site":
                    browser = local.browser_for(self.speech)
                    state = self.nav.navigation("open_website", browser + "\n" + target, early=True)
                elif msg["kind_hint"] == "launch":
                    # Only a unique exact registration may start before speech ends.
                    # Remember uncertain launches so the final plan cannot start a second process.
                    state = self.nav.app("open_app", target, early=True, launch=True)
                    self.early_launch = (
                        (turn, target.casefold(), self.nav.focused, self.speech)
                        if state in ("focused", "unavailable")
                        else None
                    )
                else:
                    state = self.nav.app("focus_window", target, early=True)
                focused = state.startswith(("focused", "completed"))
                chosen = self.nav.focused if focused else None
                self.trace("early destination", dict(focused=focused), chosen)
                if not chosen and TOKEN.fullmatch(token):
                    self.surface(token, turn, self.speech)
                    if ("inspect" in access and self.speech and self.valid() and turn == self.hearing
                            and self.speech.current() and self.caret and self.caret[0] == self.speech):
                        result = self.probe_surface(self.speech, access)
                        if result and self.speech.current() and self.valid() and turn == self.hearing:
                            self.editor_result(token, self.speech, result)
                if (
                    chosen
                    and TOKEN.fullmatch(token)
                    and self.valid()
                    and turn == self.hearing
                    and chosen.current()
                ):
                    self.speech = chosen
                    self.surface(token, turn, chosen)
                    self.destination_probe(token, turn, chosen, access)
            elif kind == "editor_probe" and TOKEN.fullmatch(token) and self.speech:
                result = self.probe_surface(self.speech, access)
                self.trace("editor probe", dict(state=result), self.speech)
                if result and self.valid() and turn == self.hearing:
                    self.editor_result(token, self.speech, result)
            elif kind in ("draft_lead", "form_lead") and turn == self.hearing and self.speech:
                self.prepare(msg)
        except Exception as exc:
            if self.serial != permission or self.s.generation != generation:
                return
            self.trace("adapter failure", dict(category=kind, error=type(exc).__name__))
            if kind == "proposal" and TOKEN.fullmatch(token):
                self.output(token + " failed")
            if kind == "direct" and TOKEN.fullmatch(token):
                self.output("browser " + token + " " + chrome.payload(dict(status="uncertain")))
            if kind in ("form_lead", "draft_lead"):
                self.failed = True

    def clear_stage(self, full=False):
        self.stage = None
        self.form = {}
        self.failed = False
        self.editor.reset(full)

    def restore(self):
        if self.previous and not self.stage:
            stage, evidence, prior, form, failed = self.previous
            if self.speech and prior and prior.key == self.speech.key:
                self.stage = self.editor.stage = stage
                self.editor.evidence = evidence
                self.form, self.failed = form, failed
        self.previous = None

    def prepare(self, msg):
        stage = msg["stage"]
        if (
            not TOKEN.fullmatch(stage)
            or self.failed
            or self.stage not in (None, stage)
            or not self.speech.current(False)
        ):
            self.trace(
                "early edit held",
                dict(priorFailure=self.failed, stageChanged=self.stage not in (None, stage)),
                self.speech,
            )
            return
        self.stage = stage
        if msg["event"] == "form_lead":
            if self.editor.evidence or not msg.get("checked") or not self.speech.current():
                self.trace(
                    "early edit held",
                    dict(editorBound=bool(self.editor.evidence), checked=bool(msg.get("checked"))),
                    self.speech,
                )
                return
            from freefall.live.selected_window import parse_step

            rows = json.loads(msg["value"])
            parse_step(dict(op="fill", fields=rows))
            values = {r["label"]: r["text"] for r in rows}
            if not len(self.form) < len(values) <= 8 or not self.form.items() <= values.items():
                return
            result = win.native_edit(self.speech, dict(empty_only=rows, verified=list(self.form)), self.valid)
            self.trace("early form", dict(count=len(values), verified=result == 1, code=result), self.speech)
            if result == 1:
                self.form = values
                self.output(f"prepared {stage} 0 {len(values)} 0")
            elif result < 0 and result != -4:
                self.failed = True
            return
        if self.form:
            self.trace("early edit held", dict(formFields=len(self.form)), self.speech)
            return
        result = self.editor.perform(msg, True)
        proof = self.editor.evidence
        if (
            not proof
            or proof.uncertain
            or not result.startswith(
                ("draft ok ", "draft recipient_unknown ", "draft occupied ", "draft partial ")
            )
        ):
            self.failed = True
            return
        opener = " " + proof.opener if proof.created and proof.opener else ""
        self.output(
            f"prepared {stage} {int(proof.created)} {len(proof.verified)} {int(bool(proof.missing))}{opener}"
        )

    def check_editor(self, binding, live):
        """Read on the normal automation thread. Never move the selection or restore a window."""
        if (
            self.edit_binding is not binding
            or not self.valid()
            or self.bound is not binding.owner
            or not live.current()
        ):
            return "released", None
        tree = self.nav.tree
        point = win.InsertionPoint(tree, live, selection=None)
        identity = (live.key, live.hosted, tree.key(point.node))
        verdict, observed = binding.observe(identity, point.expected, win.selected_views(tree, live))
        if observed is None:
            return verdict, None
        settled = point.snapshot(selection=None)
        if settled != point.expected:
            # The write may land between reads. Advance from the first observation,
            # never from the original baseline (which would permit a rollback).
            change, observed = observed.observe(identity, settled, win.selected_views(tree, live))
            if observed is None:
                return change, None
            if "expected_edit" not in (verdict, change):
                return "unstable", None
            verdict = "expected_edit"
        if not self.valid() or not live.current():
            return "released", None
        return verdict, observed

    def tab_identity(self, owner, label, selected):
        """A selected title alone cannot attest a switch inside an editor."""
        try:
            tree = self.nav.tree
            tabs = tree.find(tree.root(owner), "TabItem", hidden=True, limit=65)
            if not 1 <= len(tabs) <= 64:
                return None
            match = [t for t in tabs if t.CurrentName == label]
            if len(match) != 1 or match[0].CurrentIsPassword:
                return None
            key = tree.key(match[0])
            pattern = tree.pattern(match[0], "SelectionItem")
            if not key or not pattern or bool(pattern.CurrentIsSelected) != selected:
                return None
            return key if self.valid() and owner.current() else None
        except Exception:
            return None

    def follow_selection(self, w, *, monitor):
        lease = getattr(self, "tab_transition", None)
        if not lease or lease[0] is not w:
            return False
        _, label, expected, turn, expires = lease
        live = win.front()
        if (not self.same_app_window(w, live) or turn != self.hearing or self.bound is not w
                or expires < time.monotonic() or not self.valid()):
            return False
        try:
            if monitor:
                seen = self.pool.submit(self.tab_identity, live, label, True).result(timeout=.12)
            else:
                seen = self.tab_identity(live, label, True)
        except Exception:
            return False
        if (seen != expected or self.tab_transition is not lease or self.bound is not w
                or not live.current() or not self.valid() or self.hearing != turn):
            return False
        # Monitoring can keep the indicator alive. Only a fresh read may
        # actually adopt the selected tab. No write inherits its prior caret.
        if not monitor:
            self.tab_transition = self.edit_binding = self.edit_target = None
            self.editor_stamp = self.caret = self.rendered_scope = self.view_receipt = None
            self.bound = self.activated = live
        return True

    def watch_dialog(self, w, msg):
        """Remember only pre-existing handles, and only for an immediate native activation."""
        self.dialog_watch = None
        if (w.hosted or w.program in win.BROWSERS | win.SHELL or self.disabled
                or not {"inspect", "interact"} <= getattr(self.s, "access", FULL_ACCESS)
                or (msg["action"], msg.get("window_op")) not in (
                    ("named_control", "invoke"), ("named_control", "choose"),
                    ("named_control", "set_toggle"), ("window_input", "key"), ("window_input", "click"))):
            return
        try:
            handles = set()
            win.gui.EnumWindows(lambda hwnd, _: handles.add(hwnd), None)
            if w.hwnd in handles and w.current() and self.valid():
                self.dialog_watch = (w, self.hearing, self.permission, time.monotonic()+2, handles)
        except (OSError, ValueError, win.win32api.error):
            pass

    def appeared_dialog(self, previous, live):
        # Some toolkits omit GW_OWNER and leave the owner enabled. A same-process
        # window alone is insufficient. Require a new foreground system dialog
        # during this action. Worker-thread dialogs must have the standard
        # Windows modal frame and paired accept/cancel controls.
        watch = getattr(self, "dialog_watch", None)
        return bool(watch and self.bound is previous and watch[0] is previous
                    and watch[1:3] == (self.hearing, self.permission) and time.monotonic() < watch[3]
                    and live.hwnd not in watch[4] and win.gui.GetClassName(live.hwnd) == "#32770"
                    and (win.win32process.GetWindowThreadProcessId(live.hwnd)
                         == win.win32process.GetWindowThreadProcessId(previous.hwnd)
                         or (win.gui.GetWindowLong(live.hwnd, -16) & 0x80  # GWL_STYLE, DS_MODALFRAME
                             and all(win.user.GetDlgItem(win.wt.HWND(live.hwnd), i) for i in (1, 2))))
                    and win.window(previous.hwnd) == previous and live.current())

    def modal_transition(self, previous):
        """Prove modal ownership or an exact return before requesting a new read."""
        if (not isinstance(previous, win.Window) or self.disabled or not self.valid() or
                "inspect" not in getattr(self.s, "access", FULL_ACCESS) or previous.hosted or getattr(self,"form",None)):
            return None
        live = win.front()
        if (not live or live.hwnd == previous.hwnd or live.hosted
                or (live.pid, live.born, live.program) != (previous.pid, previous.born, previous.program)):
            return None
        chain = getattr(self, "modal_chain", ())
        if chain and chain[-1][1] != previous:
            chain = ()
        try:
            if chain and win.user.IsWindowEnabled(win.wt.HWND(live.hwnd)):
                parent = chain[-1][0]
                # Closing a dialog can rename the original window. Reacquire
                # only its exact handle and process, only for a fresh read,
                # and only once the previous dialog has actually disappeared.
                if (live == parent or self.same_app_window(parent, live)
                        and not win.gui.IsWindowVisible(previous.hwnd)
                        and not win.PRIVATE_TITLE.search(live.title or "") and live.current()):
                    return live, chain[:-1]
            owner = win.gui.GetWindow(live.hwnd, 4)
            if ((owner == previous.hwnd and not win.user.IsWindowEnabled(win.wt.HWND(previous.hwnd))
                    and win.window(previous.hwnd) == previous) or (not owner and self.appeared_dialog(previous, live))):
                return live, (*chain, (previous, live))
        except (ValueError, OSError, win.win32api.error):
            pass
        return None

    def bind_transition(self, previous, transition):
        # A new foreground scope can grant a read only. Discard stale input,
        # editor and evidence leases, including those of a dismissed dialog.
        live, chain = transition
        shown = threading.Event()
        self.output(display="share", data=live, shown=shown)
        if (not shown.wait(1) or self.modal_transition(previous) != transition
                or not live.current() or not self.valid()):
            return ("blocked",)
        self.modal_chain = chain
        self.dialog_watch = None
        self.direct = self.edit_binding = self.edit_target = self.caret = self.editor_stamp = None
        self.view_receipt = self.rendered_scope = self.tab_transition = self.blank_transition = None
        self.bound = self.activated = live
        self.trace("surface transition", dict(depth=len(chain), readOnly=True), live)
        # Only a subsequent, separately authorized proposal may address
        # a freshly identified writable field in an ordinary app dialog.
        kind = "dialog"
        if (chain and chain[-1][1] == live and live.program not in win.SHELL | win.BROWSERS
                and {"inspect", "interact", "edit"} <= getattr(self.s, "access", ())
                and not win.PRIVATE_TITLE.search(live.title or "")):
            kind = "dialog_form"
        return (f"{kind} {live.hwnd} {live.pid} {live.born}",)

    def bound_current(self, w, *, monitor=True):
        # Only the bar can observe a changed caption on an already authorized
        # edit. A new proposal cannot use this to adopt another window.
        binding = getattr(self, "edit_binding", None)
        if monitor and binding and binding.owner is w and self.bound is w and self.edit_target is w:
            live = win.front()
            if live == w:
                return True
            observed = None
            reason = "different_window" if live else "no_foreground"
            if self.same_app_window(w, live):
                try:
                    # One bounded read on a caption change, never a UIA call
                    # from the GUI thread. A hung provider cannot keep access.
                    reason, observed = self.pool.submit(self.check_editor, binding, live).result(timeout=0.12)
                except TimeoutError:
                    reason = "read_timeout"
                except Exception:
                    reason = "unavailable"
                if observed is not None:
                    if (
                        self.edit_binding is not binding
                        or self.bound is not w
                        or not self.valid()
                        or not live.current()
                    ):
                        reason, observed = "released", None
                    else:
                        self.bound = self.edit_target = live
                        self.edit_binding = replace(observed, owner=live)
            self.trace("editor continuity", dict(result=reason), w)
            return observed is not None
        if w.current():
            return True
        entry = getattr(self, "rendered_entry", None)
        if monitor and entry and entry[0] == w and entry[2:4] == (self.hearing, self.permission):
            # The serialized writer already checks the live caret on each
            # chunk. Never queue a COM read behind that same writer. This
            # only keeps the indicator alive during readback. No proposal
            # may adopt the new caption until after_rendered_write verifies it.
            live = win.front()
            return bool(self.bound in (w, live) and self.bound is not None and self.valid()
                        and time.monotonic() < entry[4] and self.same_app_window(w, live)
                        and not win.PRIVATE_TITLE.search(live.title or "")
                        and live.current() and self.rendered_entry is entry)
        opening = getattr(self, "blank_transition", None)
        if monitor and opening and opening[0] is w and self.bound is w:
            # A chooser can disappear before the named-control response.
            # Keep the indicator during this single verification only.
            # No new binding, read or input can use this monitor exception.
            live = win.front()
            return bool(opening[1:3] == (self.hearing, self.permission)
                        and time.monotonic() < opening[3] and self.valid() and not self.disabled
                        and self.same_app_window(w, live) and live.current()
                        and not win.PRIVATE_TITLE.search(live.title or ""))
        if monitor and getattr(self, "bound", None) is w and self.modal_transition(w):
            # Keep the indicator while the host proposes the new scope.
            # The old HWND still fails the native foreground input check.
            return True
        if monitor and self.follow_selection(w, monitor=True):
            return True
        # A first edit can set a native document's modified marker before
        # readback. Only that edit's exact process, window and title qualify.
        # A tab change, different filename or new process still revokes it.
        return bool(
            self.edit_target is w
            and w.program not in win.BROWSERS | win.SHELL
            and not w.title.startswith("*")
            and win.front() == replace(w, title="*" + w.title)
        )

    def action_surface(self):
        """Resolve the first read against the spoken target or a verified navigation in this turn."""
        if self.bound:
            return self.bound
        if self.pending_page:
            arrived = self.sites.wait_page(*self.pending_page)
            if not arrived or not self.valid():
                return None
            self.activated = arrived
            self.pending_page = None
            self.remember_focus(arrived)
        expected = self.activated or self.speech
        current = win.front()
        # In-place navigation can publish the final title after the new
        # document URL. Resolve only the first operation of the next turn.
        # Never transfer a write, selection or bound frame across versions.
        tab = getattr(self, "spoken_tab", None)
        if expected and not self.activated and tab and tab[0] == expected:
            if (
                not current
                or current.key != expected.key
                or current.hosted != expected.hosted
                or current.program != expected.program
                or self.nav.tab_snapshot(current) != (current, *tab[1:])
            ):
                self.trace("target changed", dict(afterNavigation=False), current)
                return None
            if current != expected:
                self.trace("title refreshed", dict(sameTab=True, sameDocument=True), current)
            return current
        if expected and current != expected:
            self.trace("target changed", dict(afterNavigation=bool(self.activated)), current)
            return None
        return current

    def study_scope(self, w):
        """Resolve process and surface from this permitted interaction only."""
        from freefall.live import learning
        access = self.s.access
        if not learning.ACCESS <= access or not self.valid() or not w.current():
            return
        revision = self.library.learning_revision()
        if revision is None:
            return
        _, pid, born = w.hosted[:3] if w.hosted else w.key
        program = w.hosted[3] if w.hosted else w.program
        image, started = win.process(pid)
        if started != born or str(image).startswith("\\\\"):
            return
        profile = learning.program_id(program, image, image.stat())
        profile["site"] = ""
        doc = address = None
        tree = self.nav.tree
        # A known browser must never fall back to a shared, process-wide profile.
        browser = program in win.BROWSERS or w.program in win.BROWSERS
        if browser:
            if "web" not in access:
                return
            doc = tree.document(w)
            address = tree.address(w, doc) if doc else None
            if not address:
                return
        elif "web" in access:
            # An unfamiliar tabbed host can also expose a Web document. Inspect
            # the outermost roots only. Never use document body text as a URL.
            tabs = []
            try:
                roots = tree.browser_items(tree.root(w), "Document", limit=8, tab_evidence=tabs)
            except (AttributeError, ValueError, COMError, OSError, TypeError):
                roots = ()
            if tabs and roots:
                if len(roots) != 1:
                    return
                doc = roots[0]
                address = tree.address(w, doc)
        if address:
            from freefall.live.research import origin
            from urllib.parse import urlsplit
            root = origin(address)
            if not root:
                return
            if not browser:
                # A native tabbed editor could contain a URL as its entire value.
                # Require independent address-bar evidence outside the document.
                from .navigation import display_matches
                if not display_matches(self.nav.location(w), root):
                    return
            profile["site"] = urlsplit(root).hostname
        if learning.valid_profile(profile) and w.current() and self.valid():
            return profile, revision, address, doc

    def route_binding(self, w):
        """Capture the origin before navigation. Only confirmed outcomes can publish it."""
        try:
            from freefall.live.learning import route_packet, surface_id
            scope = self.study_scope(w)
            if scope:
                profile, revision, address, doc = scope
                page = surface_id(self.library, profile, address)
                if (self.valid() and w.current() and (not address or self.nav.tree.address(w, doc) == address)):
                    return route_packet(profile, revision, page)
        except Exception:
            return None

    def study_lease(self, token, w):
        """Send the worker no title, control values, document URL or installation path."""
        self.study_ticket = None
        try:
            from freefall.live.learning import packet, surface_id
            scope = self.study_scope(w)
            if scope:
                profile, revision, address, doc = scope
                page = surface_id(self.library, profile, address)
                if page is None:
                    return ()
                data = packet(w.key, profile, revision, page)
                if address:
                    self.study_ticket = token, w, address, doc, data
                    data = "check"
                return ("atlas " + token + " " + data,)
        except Exception:
            pass  # Optional evidence may never fail the underlying command.
        return ()

    def record_focus(self, w):
        """Catalog confirmed destinations. A launch acknowledgment alone is insufficient."""
        try:
            from freefall.live.learning import Catalog
            scope = self.study_scope(w)
            if not scope:
                return
            profile, revision, _, _ = scope
            access = {"inspect", "memory", "web" if profile["site"] else "apps"}
            generation, permission = self.generation, self.serial
            def valid():
                return (self.generation == generation and self.serial == permission and self.valid()
                        and access <= self.s.access and w.current())
            if valid():
                self.readers.submit(Catalog(self.library).observe, profile, revision, [], [],
                                    {"op": "focus"}, "win", "accessibility", valid)
        except Exception:
            pass

    def verify_study(self, token):
        ticket, self.study_ticket = getattr(self, "study_ticket", None), None
        try:
            if ticket and ticket[0] == token and {"memory", "inspect", "web"} <= self.s.access:
                _, w, address, doc, data = ticket
                if self.bound is w and self.valid() and w.current():
                    tree = self.nav.tree
                    active = tree.document(w)
                    if (active and tree.api.CompareElements(doc, active)
                            and tree.address(w, active) == address and w.current() and self.valid()):
                        return data
        except Exception:
            pass
        return "-"

    def bind(self, msg):
        kind, token = msg["action"], msg["token"]
        if self.disabled or kind == "window_input" and not self.bound:
            return ("blocked",)
        if (kind in BIND and not getattr(self,"pending_page",None) and not getattr(self,"writer",None)
                and getattr(self,"s",None)):
            previous = self.bound or getattr(self,"activated",None) or getattr(self,"speech",None)
            transition = self.modal_transition(previous)
            if transition:
                returning = len(transition[1]) < len(getattr(self, "modal_chain", ()))
                reply = self.bind_transition(previous, transition)
                if returning:
                    # The parent may update its caption while the dialog is
                    # closing. Do not delay this verified read to catalogue a
                    # transitional layout. The next proposal needs a new lease.
                    self.study_ticket = None
                    return reply
                # A new dialog invalidates the owner's controls. Give its
                # first read a separate, revocable learning scope as well.
                if reply != ("blocked",) and "memory" in self.s.access:
                    live = transition[0]
                    study = self.study_lease(token, live)
                    if not self.valid() or not live.current() or self.bound is not live:
                        return ("blocked",)
                    return (*study, *reply)
                return reply
        w = self.action_surface()
        if (w and self.bound is w and kind == "view_window" and msg.get("window_op") == "inspect"
                and not w.current() and self.follow_selection(w, monitor=False)):
            w = self.bound
        self.tab_transition = None
        if (
            not w
            or not self.bound_current(w, monitor=False)
            or msg.get("window_op") == "canvas_key" and w.program in win.BROWSERS | win.SHELL
            or kind in ("edit_range", "fill_fields")
            and w.program in win.SHELL
            or self.form
            and (w != self.speech or self.failed)
        ):
            return ("blocked",)
        binding = None
        revision = msg.get("window_op") == "edit" and "edit_plan" in msg
        if kind == "edit_range" and (revision or msg.get("window_op") in ("resize_text", "layout_text")):
            if not self.editor_stamp or not self.caret or w != self.caret[0]:
                return ("blocked",)
            # Formatting may have left a selection. Verify its exact endpoints
            # and the document version before resolving the new scoped request.
            point = win.InsertionPoint(self.nav.tree, w, selection=None if revision else False)
            key = self.nav.tree.key(point.node)
            identity = (w.key, w.hosted, key)
            if (
                key != self.caret[1]
                or self.editor_stamp != editor_evidence(identity, point.expected, self.author)[1]
                or not self.valid()
            ):
                return ("blocked",)
            if "editor_label" in msg:
                # Match the same accessible name source as the native outline.
                # A filtered field list alone is never proof of keyboard focus.
                node = point.node
                if (
                    not msg.get("observed_token")
                    or self.bound is not w
                    or not node.CurrentHasKeyboardFocus
                    or node.CurrentIsPassword
                ):
                    return ("blocked",)
                label = (node.CurrentName or "").strip()
                if not label:
                    source = node.CurrentLabeledBy
                    if not source or source.CurrentIsPassword:
                        return ("blocked",)
                    label = (source.CurrentName or "").strip()
                if not label or label != msg["editor_label"] or not self.valid() or not w.current():
                    return ("blocked",)
            if not w.hosted and w.program not in win.BROWSERS | win.SHELL:
                views = win.selected_views(self.nav.tree, w)
                if views is not None:
                    pending = ()
                    if "edit_plan" in msg:
                        pending = win.expected_revisions(
                            point.expected, msg["edit_plan"], msg["window_op"], msg["value"]
                        )
                        if pending is None or not self.valid() or not w.current():
                            return ("blocked",)
                    binding = EditorBinding(w, identity, self.editor_stamp[1], views, pending)
            if "insert_line" in (msg.get("edit_plan") or {}) and binding is None:
                # Adding text and changing its appearance must use the same
                # editor, active view and locally predicted document version.
                return ("blocked",)
        self.s.log.target(token, w.name)
        self.trace(
            "window binding",
            dict(
                reused=self.bound is not None, direct=w.program == "chrome", editorBound=binding is not None
            ),
            w,
        )
        result = "completed"
        if self.bound is None:
            shown = threading.Event()
            self.output(display="share", data=w, shown=shown)
            if not shown.wait(1) or not self.valid() or not w.current():
                return ("blocked",)
            self.bound = w
            result = w.binding
        self.edit_binding = binding
        self.watch_dialog(w, msg)
        self.blank_transition = None
        if (msg.get("blank_transition") == 1 and not w.hosted and w.program not in win.BROWSERS | win.SHELL
                and (kind, msg.get("window_op")) in (("named_control","invoke"),("named_control","choose"),
                                                   ("window_input","click"))):
            self.blank_transition = (w, self.hearing, self.permission, time.monotonic()+2)
        if kind in ("edit_range", "fill_fields"):
            self.edit_target = w
        self.link_watch = None
        watch = ()
        if (kind == "named_control" and msg.get("window_op") == "choose" and not w.hosted
                and w.program not in win.BROWSERS | win.SHELL and msg["value"].startswith("Choose ")):
            label = msg["value"][7:]
            expected = self.tab_identity(w, label, False)
            if expected:
                self.tab_transition = w, label, expected, self.hearing, time.monotonic() + 7
        if kind == "named_control" and w.program in win.BROWSERS and msg["value"].startswith("Invoke "):
            witness = self.nav.watch_link(w, msg["value"][7:])
            if not w.current() or not self.valid() or w != self.bound:
                return ("blocked",)
            if witness:
                self.link_watch = token, time.monotonic(), witness
                watch = ("watch " + token,)
        watch = (*watch, *self.study_lease(token, w))
        if self.form and kind == "fill_fields":
            self.clear_stage()
            return (*watch, "browser " + token + " staged", result)
        if kind == "view_window" and msg.get("window_op") in ("inspect", "view"):
            self.view_receipt = token, w, self.hearing
        if kind in BIND and self.has_companion(w):
            self.direct = token
            return (*watch, "browser " + token + " ready", result)
        return (*watch, result)

    def has_companion(self, w):
        return w.program == "chrome" and self.link is not None and self.link.registered

    def image_request(self):
        """Pin to the active document. The extension checks tab, document and element again."""
        if self.disabled or self.failed or not self.valid():return
        w=win.front()
        if not w or not self.has_companion(w) or not w.current():return
        tree=self.nav.tree
        doc=tree.document(w)
        address=tree.address(w,doc) if doc else None
        if not address:return
        generation=self.s.generation
        def current():
            return self.valid() and self.s.generation==generation and w.current()
        def request(step):
            if not current():return {}
            result=self.link.act(address,w.title,chrome.payload(step),current)
            return result if current() and isinstance(result,dict) else {}
        return request

    def review_source(self, label):
        from urllib.parse import urlsplit
        reader=self.web_reader()
        with reader.lock:receipt=reader.artifacts.get(label)
        if receipt:return urlsplit(receipt[1]).hostname

    def web_reader(self):
        from freefall.live.public_web import Reader
        # Retain only bounded, public observations in this session.
        if getattr(self,"_reader_epoch",None)!=(self.s.generation,self.permission):
            self._reader=Reader()
            self._reader_epoch=self.s.generation,self.permission
        return self._reader

    def selected_image(self, ref, valid):
        from .public_assets import page_jpeg,jpeg
        self.image_issue=None
        if ref.startswith("pic_"):
            state,raw=self.web_reader().picture(ref,valid)
            data=jpeg(raw,valid) if state=="ok" else None
            if not data:self.image_issue=state if state!="ok" else "undecodable"
            return data
        request=self.image_request() if valid() else None
        return page_jpeg(request,ref,valid) if request else None

    def verify_document(self, label):
        """A launch never transfers an old caret. Bind only an observed, unique text editor."""
        from freefall.live import workspace

        if not {"read", "inspect", "apps"} <= getattr(self.s, "access", FULL_ACCESS) or not self.valid():
            return False
        try:
            path = workspace.resolve(label, local.folder)
            stat = workspace.regular(path)

            def fingerprint(info):
                return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

            if path.suffix.casefold() not in workspace.TEXT or stat.st_size > 32768:
                return False
            expected = path.read_text(encoding="utf-8-sig")
            if workspace.SECRET.search(expected) or "\0" in expected:
                return False

            def observed():
                w = win.front()
                if not w or w.program in win.SHELL | win.BROWSERS:
                    return

                def matches(candidate):
                    return bool(
                        re.match(
                            re.escape(path.name) + r"(?:$|\s+[-|\u2013\u2014]\s+)", candidate.title, re.I
                        )
                    )

                if not matches(w) or win.unique(x for x in win.windows() if matches(x)) != w:
                    return
                try:
                    point = win.InsertionPoint(self.nav.tree, w)
                    if (
                        "".join(point.expected) != expected
                        or not w.current()
                        or not self.valid()
                        or fingerprint(workspace.regular(path)) != fingerprint(stat)
                        or point.snapshot() != point.expected
                    ):
                        return
                    key = self.nav.tree.key(point.node)
                    if key:
                        return w, key
                except (OSError, ValueError):
                    return

            proof = until(self.valid, observed, 2.5)
            if not proof or not self.valid() or not proof[0].current():
                return False
            self.editor_stamp = None
            self.activated, self.caret = proof[0], proof
            self.pending_document = None
            return True
        except (OSError, ValueError):
            return False

    def revert_last(self, msg, access, approved):
        receipt, self.inverse = getattr(self, "inverse", None), None
        if (
            not receipt
            or time.monotonic() - receipt[1] > 90
            or self.writer
            or self.failed
            or self.disabled
            or not self.valid()
        ):
            return ("blocked",)
        kind, _, witness, prior = receipt
        if kind == "edit" and "edit" in access and self.author is witness:
            # pacing rechecks the focused control, full digest and exact span
            # before it can issue one replacement. No ambient Ctrl+Z.
            return self.pacing(
                dict(msg, action="insert_text", replace="previous", value=prior, inverse=True), approved
            )
        if (
            kind == "focus"
            and "apps" in access
            and witness.current()
            and prior in win.windows()
            and self.valid()
            and self.nav.activate_app(prior, allow_title_change=False)
        ):
            return ("completed",)
        return ("blocked",)

    def checkpoint_document(self):
        """Keep only evidence from the verified editor that is about to lose focus."""
        access = getattr(self.s, "access", FULL_ACCESS)
        target = self.bound or self.activated or self.speech
        if (
            not target
            or not self.caret
            or self.caret[0] != target
            or self.disabled
            or self.writer
            or self.failed
            or not {"inspect", "apps", "read"} <= access
            or target.hosted
            or target.program in win.BROWSERS | win.SHELL
        ):
            return None
        identity = target.key, target.hosted, self.caret[1]
        if self.editor_stamp and self.editor_stamp[0] == identity:
            digest = self.editor_stamp[1]
        elif self.author and self.author.identity == identity:
            # A verified insertion can be followed by navigation in the same turn.
            digest = self.author.digest
        else:
            return None
        views = win.selected_views(self.nav.tree, target)
        if views is None or not self.valid() or not target.current():
            return None
        return EditorBinding(target, identity, digest, views)

    def resume_document(self, source):
        """Restore one exact source only from a positively identified neutral surface."""
        owner = source.owner
        if (
            "apps" not in getattr(self.s, "access", FULL_ACCESS)
            or self.pending_page
            or self.pending_document
            or not self.valid()
            or win.window(owner.hwnd) != owner
        ):
            return None
        if any(w and w != owner for w in (self.bound, self.activated, self.speech)):
            return None
        if not owner.current():
            if not win.desktop_active() or not self.valid():
                return None
            if self.nav.activate_app(owner, allow_title_change=False) != owner:
                return None

        # Restoration can publish the frame before its focused editor. Never
        # redirect focus to a guessed control or read a different document.
        tree = self.nav.tree

        def ready():
            node = tree.api.GetFocusedElement()
            if node and node.CurrentHasKeyboardFocus and tree.key(node) == source.identity[2]:
                return owner

        if not until(lambda: self.valid() and owner.current(), ready, 0.45):
            return None
        return owner if win.selected_views(tree, owner) == source.views else None

    def save_document(self, value, token, source):
        """The destination may change focus. Read the live source, never a cached draft."""
        from freefall.live import workspace

        if self.failed or self.writer:
            return ("blocked",)
        point = None
        reason = "destination"
        unsupported = False
        target = None
        # A verified style edit can leave a new document version and a
        # selection before the next step in the very same utterance.
        binding = source or (self.edit_binding if self.bound else None)

        def snapshot():
            nonlocal target, point, reason, unsupported
            if point is None:
                reason = "source_unavailable"
                target = self.resume_document(source) if source else self.action_surface()
                if (
                    not target
                    or target.program in win.BROWSERS | win.SHELL
                    or not self.valid()
                    or not target.current()
                ):
                    raise PermissionError
                self.s.log.target(token, target.name)
                reason = "editor_unavailable"
                try:
                    point = win.InsertionPoint(self.nav.tree, target, selection=None)
                except win.MissingCaret:
                    # Only a missing capability is recoverable. Never translate a
                    # privacy, focus, permission or document identity failure.
                    unsupported = True
                    raise
                if not binding and self.editor_stamp and self.caret and self.caret[0] == target:
                    identity = target.key, target.hosted, self.nav.tree.key(point.node)
                    if self.editor_stamp[:2] != editor_evidence(identity, point.expected, None)[1][:2]:
                        reason = "editor_changed"
                        raise PermissionError
                reason = "document_probe"
                if not point.readable_document(self.valid):
                    unsupported = point.snapshot(selection=None) == point.expected
                    raise PermissionError
            if binding:
                identity = target.key, target.hosted, self.nav.tree.key(point.node)
                reason, matched = binding.observe(
                    identity, point.expected, win.selected_views(self.nav.tree, target)
                )
                if matched is None:
                    raise PermissionError
            reason = "editor_changed"
            if not self.valid() or not target.current() or point.snapshot(selection=None) != point.expected:
                raise PermissionError
            reason = "verified_source"
            return "".join(point.expected)

        receipt = workspace.execute(value, local.folder, self.valid, editor=snapshot)
        if (unsupported and receipt == {"status": "blocked"} and not source
                and {"apps", "inspect", "interact"} <= getattr(self.s, "access", FULL_ACCESS)
                and target and self.valid() and target.current() and self.action_surface() == target):
            # The first read failed before workspace obtained any text. An
            # inspection must still go through normal binding and approval.
            receipt = dict(status="unsupported", details=dict(no_write=True, capability="document_reader"))
        self.trace(
            "document source",
            dict(resuming=bool(source), evidence=reason, result=receipt["status"]),
            target,
        )
        return (workspace.pack(receipt),)

    def release_destination(self):
        """Drop the previous window's input and observation leases as one transition."""
        if self.bound:
            self.bound = self.direct = self.edit_binding = None
            self.view_receipt = self.link_watch = self.editor_stamp = self.caret = None
            self.output(display="unshare")

    def perform(self, msg, approved):
        name, value, token = msg["action"], msg["value"], msg["token"]
        pending_site, self.pending_site = self.pending_site, None
        if "verify_site" in msg and (
            name != "open_website"
            or not pending_site
            or not msg.get("observe_only")
            or not msg.get("reviewed_name")
            or not msg.get("navigation_only")
            or self.disabled
            or self.failed
            or not self.valid()
            or pending_site.token != msg["verify_site"]
            or pending_site.turn != self.hearing
            or pending_site.permission != self.permission
        ):
            return ("blocked",)
        # A post-observation operation must consume the exact local read once.
        # Releasing a share must not fall back to the speech or activation target.
        view, self.view_receipt = getattr(self, "view_receipt", None), None
        if "observed_token" in msg:
            layout = name == "edit_range" and msg.get("window_op") in ("resize_text", "layout_text")
            if (
                (name != "close_window" and not layout)
                or not view
                or view[0] != msg["observed_token"]
                or view[1] is not self.bound
                or view[2] != self.hearing
            ):
                return ("blocked",)
        # Only the next operation may consume this ephemeral source. It never
        # grants write, selection, or input access to the original window.
        suspended, self.suspended_document = self.suspended_document, None
        if not allowed(getattr(self.s, "access", FULL_ACCESS), name, value, msg.get("window_op")):
            self.barrier = "permission"
            return ("blocked",)
        if self.s.options["approval"] and not approved and name != "unshare":
            return ("declined",)
        if name != "scroll_view":
            self.scrolling = None
        if name == "revert_last":
            return self.revert_last(msg, getattr(self.s, "access", FULL_ACCESS), approved)
        if name not in ("view_window", "device_info", "desktop_apps"):
            self.inverse = None
        if name == "open_settings" and value in ("assistant", "dismiss_assistant"):
            if self.disabled or self.failed or not self.valid():
                return ("blocked",)
            self.release_destination()
            shown = threading.Event()
            self.output(display="settings" if value == "assistant" else "dismiss_settings", shown=shown)
            return ("completed" if shown.wait(1) and self.valid() else "unavailable",)
        if name == "network_echo" and value.startswith("continuous\n"):
            if self.disabled or self.failed or not self.valid():
                return ("blocked",)
            return (local.network_echo(value, self.valid, self.monitor),)
        if name == "system_surface" and value == "stop_monitor":
            return ("completed" if self.monitor.stop() else "unavailable",)
        if name == "system_surface" and value == "network_activity":
            if self.disabled or self.failed or not self.valid():
                return ("blocked",)
            rows = local.connections(self.valid)
            if rows is None or not self.valid():
                return ("unavailable",)
            shown = threading.Event()
            self.output(display="connections", data=(self.permission, rows), shown=shown)
            return ("completed" if shown.wait(1) and self.valid() else "unavailable",)
        if name == "system_surface":
            if self.disabled or self.failed or self.writer or not self.valid() or not leaves_target(name, value):
                return ("blocked",)
            self.release_destination()
            self.speech = self.activated = self.caret = self.pending_page = None
            result = local.system_surface(value, self.valid)
            if result == "blocked":
                self.barrier = "launch" if self.valid() else "generation"
            return (result,)
        document = getattr(self, "pending_document", None)
        if document and name in BIND | {
            "window_input",
            "insert_text",
            "type_paced",
            "document_action",
            "close_window",
            "scroll_view",
        }:
            if self.disabled or not self.verify_document(document):
                return ("blocked",)
        if name == "personal_memory":
            from freefall.live import workspace, recall

            item = json.loads(value)
            if self.disabled or not self.valid() or recall.validate(item) != value:
                return ("blocked",)
            if item["mode"] == "learn":
                result = dict(state=self.library.learn(item, self.valid))
            else:
                result = self.library.select(item["topic"], item.get("app", ""))
            return (workspace.pack(dict(status="ok", memory=result)),) if self.valid() else ("blocked",)
        if name == "event_log":
            from freefall.live import workspace

            if self.disabled or not self.valid():
                return ("blocked",)
            events = local.host_facts.recent_events(json.loads(value), self.valid)
            return (workspace.pack(dict(status="ok", events=events)),)
        if name in ("workspace", "project"):
            from freefall.live import workspace

            if self.disabled or not self.valid():
                return ("blocked",)
            if name == "workspace" and not workspace.resumable(value):
                request = json.loads(value)
                op = request["operation"]
                if op in ("download","launch_download"):
                    from . import public_assets
                    workspace.validate(request)
                    reader=self.web_reader()
                    if op=="download":
                        report=public_assets.download(reader,request,local.folder,self.valid)
                    else:
                        if not approved:return ("declined",)
                        def observe(pid):
                            def foreground():
                                w=win.front()
                                if w and w.pid==pid and w.current() and self.valid():
                                    self.activated=w
                                    return True
                            return local.until(self.valid,foreground,2.5)
                        report=public_assets.launch_download(reader,request["path"],local.folder,self.valid,approved,observe)
                    return (workspace.pack(report),)
                if op == "web_search":
                    workspace.validate(request)
                    details=self.web_reader().browse(request["path"],request.get("topic"),request.get("offset",0),self.valid)
                    if request.get("pictures") and self.valid():
                        from .public_assets import candidate_preview
                        candidate_preview(self.web_reader(),details,self.valid)
                    if not self.valid():return ("blocked",)
                    record=dict(status="ok",verified=op,read_only=True,details=details)
                    while len(workspace.pack(record))>29000:
                        if details.get("links"):details["links"].pop()
                        elif "excerpt" in details:del details["excerpt"]
                        elif len(details.get("images",[]))>2:details["images"].pop()
                        else:return ("blocked",)
                    return (workspace.pack(record),)
                if op == "page_images":
                    from .public_assets import page_images
                    workspace.validate(request)
                    send=self.image_request()
                    rows=page_images(send,request.get("topic","")) if send else None
                    if rows is None or not self.valid():return (workspace.pack(dict(status="unsupported")),)
                    return (workspace.pack(dict(status="ok",verified=op,read_only=True,details={"images":rows})),)
                if op == "save_copy":
                    source = None
                    if suspended:
                        turn, started, source = suspended
                        if self.hearing not in (turn, turn + 1) or time.monotonic() - started > 90:
                            return ("blocked",)
                    if not (source or self.bound or self.speech or self.activated or approved):
                        self.trace("document source", dict(evidence="no_source", result="blocked"))
                        return ("blocked",)
                    return self.save_document(value, token, source)
                elif op == "open":
                    if self.writer or self.failed:
                        return ("blocked",)
                    request = json.loads(value)
                    self.caret = self.activated = self.pending_page = self.speech = None
                    if self.bound:
                        self.bound = self.direct = None
                        self.output(display="unshare")
                    self.pending_document = request["path"]
                    launched = []
                    observe="inspect" in getattr(self.s,"access",())
                    def named(path, label):
                        prior={(w.key,w.title) for w in win.windows()} if observe else set()
                        binary = local.open_with(path, label, self.valid, getattr(self, "catalog", None))
                        if binary:
                            launched.append((path,binary,prior,label))
                        return bool(binary)
                    def associated(path):
                        image=local.associated_program(path.suffix) if observe and path.suffix.lower() in workspace.TEXT else None
                        if image:launched.append((path,image,{(w.key,w.title) for w in win.windows()},""))
                        if not self.valid():raise OSError("Operation stopped")
                        return local.open_document(path)
                    receipt = workspace.execute(value, local.folder, self.valid, opener=associated,
                                                named_opener=named)
                    if receipt["status"]=="unsupported":
                        self.pending_document=None
                    if launched and receipt.get("verified")=="open" and observe:
                        path,binary,prior,label=launched[0]
                        target=observe_arrival(path,binary,prior,self.valid,label,getattr(self.nav,"focus",None))
                        if target and self.valid() and target.current():
                            receipt["details"]={"foreground":True}
                            if path.suffix.lower() not in workspace.TEXT:
                                self.activated=target
                                self.pending_document=None
                        elif target and self.valid() and win.window(target.hwnd)==target:
                            receipt["details"]={"appeared":True}
                else:
                    if getattr(self,"file_revisions",None) is None:
                        self.file_revisions = workspace.Revisions()
                    receipt = None
                    if op == "list" and (preview := getattr(self, "preview_read", None)):
                        self.preview_read = None
                        future = preview[3]
                        if (preview[:3] == (self.hearing, self.serial, self.s.generation)
                                and future.done() and not future.cancelled() and future.exception() is None
                                and "read" in self.s.access and not self.s.options["approval"]):
                            receipt = workspace.take_inventory(future.result(), value, local.folder, self.valid)
                        self.trace("early directory",dict(reused=receipt is not None))
                    if receipt is None:
                        self.image_issue=None
                        receipt = workspace.execute(value, local.folder, self.valid, revisions=self.file_revisions,
                                                    inspect_output="inspect" in getattr(self.s,"access",()),
                                                    image_source=self.selected_image if op=="save_image" else None)
                        if op=="save_image" and self.image_issue and receipt.get("status")=="blocked" and self.valid():
                            receipt=dict(status="missing",details={"acquisition":self.image_issue,"no_write":True})
                return (workspace.pack(receipt),)
            if self.projects is None:
                from .storage import project_store

                self.projects = project_store(local.folder)
            if name == "project":
                receipt = self.projects.review(value == "resume")
            else:
                receipt = self.projects.step(
                    value,
                    self.valid,
                    plan=msg.get("workspace_steps"),
                    ticket=msg.get("project_ticket", ""),
                    resume=msg.get("resuming", False),
                )
            return (workspace.pack(receipt),) if self.valid() else ("blocked",)
        if name == "unshare":
            if self.writer:
                self.writer.state = "cancelled"
                self.typing_receipt(self.writer)
            self.disabled = True
            self.editor_stamp = self.author = self.writer_identity = None
            self.bound = self.direct = None
            self.output(display="hide")
            return ("completed",)
        if msg.get("continued_stage") and self.stage is None:
            self.restore()
        if msg.get("continued_stage") and msg["continued_stage"] != self.stage:
            return ("blocked",)
        if msg.get("prepared_stage") and (msg["prepared_stage"] != self.stage or not self.editor.evidence):
            return ("blocked",)
        if msg.get("observe_only") and (
            name not in ("open_website", "focus_window")
            or not msg.get("reviewed_name")
            or not msg.get("navigation_only")
        ):
            return ("blocked",)
        if self.failed and name in BIND | OUTGOING | {
            "search_here",
            "edit_draft",
            "compose_message",
            "insert_text",
            "type_paced",
        }:
            return ("blocked",)
        if name == "close_tab":
            if (
                value != "current"
                or self.disabled
                or self.failed
                or self.writer
                or self.pending_page
                or self.pending_document
            ):
                return ("blocked",)
            current = win.front()
            witness, self.spoken_tab = self.spoken_tab, None
            if approved and not witness:
                witness = self.nav.tab_snapshot(current)
            if not current or not witness or current != witness[0] or not self.valid():
                return ("blocked",)
            self.s.log.target(token, current.name)
            result = self.nav.close_tab(current, witness)
            self.bound = self.direct = self.activated = self.speech = None
            self.output(display="unshare")
            return (result,)
        if name == "close_window" and value == "opened_folders":
            if (self.disabled or self.failed or self.writer or self.bound or document
                    or self.pending_page or "observed_token" in msg or not self.valid()):
                return ("blocked",)
            status = self.opened_views.close(self.nav.tree,self.valid)
            self.trace("window close", dict(scope="owned", result=status))
            return (status,)
        if name in ("scroll_view", "close_window"):
            if self.disabled or self.failed or not self.valid():
                return ("blocked",)
            named = name == "close_window" and value != "current"
            if named:
                if self.bound or self.writer or self.pending_page or document or "observed_token" in msg:
                    return ("blocked",)
                w = self.nav.named_window(value)
                if not w or (not w.current() and (approved or not self.nav.activate_app(w, allow_title_change=False))):
                    return ("blocked",)
            else:
                if not (self.bound or self.speech or self.activated or approved or self.pending_page):
                    return ("blocked",)
                w = self.action_surface()
            if not w or not self.valid() or not w.current():
                return ("blocked",)
            tree = self.nav.tree
            self.s.log.target(token, w.name)
            if name == "scroll_view":
                return (self.scroll_request(w, value, discover=msg.get("allow_discovery") == 1),)
            if (
                w.program in win.BROWSERS | win.SHELL
                or self.writer
                or self.activated == w and getattr(self.nav, "focus_hint", None) == w
            ):
                return ("blocked",)
            window = tree.pattern(tree.root(w), "Window")
            if not window or window.CurrentIsModal or not self.valid() or not w.current():
                return ("blocked",)
            if "observed_token" in msg and (w is not self.bound or w is not view[1] or self.hearing != view[2]):
                return ("blocked",)
            if named and (self.nav.named_window(value) != w or not self.valid() or not w.current()):
                return ("blocked",)
            try:
                window.Close()
            except COMError:
                # The provider can vanish with its window. Check the same handle
                # below, never issue a second close or infer success from the error.
                self.trace("window close", dict(provider="error"), w)
            # Closing a window can show a save prompt. Never answer that prompt.
            closed = until(self.valid, lambda: not win.gui.IsWindow(w.hwnd), 1.2)
            self.trace("window close", dict(observed="observed_token" in msg, disappeared=bool(closed)), w)
            return ("completed" if closed else "unavailable",)
        if name == "edit_range" and msg.get("window_op") == "typography":
            from freefall.live.workflow import typography
            scope = getattr(self, "rendered_scope", None)
            self.rendered_scope = None
            target = self.activated or self.speech
            if (not scope or self.bound or self.writer or self.failed or self.disabled or not self.valid()
                    or scope[:3] != (self.hearing, self.permission, target)
                    or self.caret != (target, scope[3])):
                return ("blocked",)
            fields = json.loads(value)
            if typography(fields) != value:
                return ("blocked",)
            doc = rendered.Document.detect(self.nav.tree, target)
            if not doc or (doc.key, doc.read()) != scope[3:] or not self.valid():
                return ("blocked",)
            self.s.log.target(msg["token"], target.name)
            # A fresh toolbar read is authoritative even if an early action
            # applied these properties. format() changes only differing values.
            if not doc.supports(fields["ranges"]) or not rendered.known_families(fields["ranges"]):
                # No selection, insertion or mutation has run. Rediscover the
                # live controls instead of trusting a combo's arbitrary echo.
                return ("name_miss",)
            if "placement" in fields:
                if not doc.extend(fields["text"], fields["placement"], self.valid):
                    return ("unavailable",)
            elif "text" in fields and not doc.write(fields["text"], self.valid):
                return ("unavailable",)
            ok = doc.format(fields["ranges"], self.valid,
                            lambda stage, detail: self.trace("rendered format", dict(step=stage, **detail), target),
                            text=fields.get("text"))
            self.trace("rendered format", dict(observed=bool(ok)), target)
            if ok and self.valid():
                # Style or text can set the dirty flag and change the caption.
                # Rebind only if the exact same process, root, page and readout
                # are still current. A lost binding cannot undo observed work.
                try:
                    self.after_rendered_write(doc)
                except (OSError,ValueError,RuntimeError):
                    self.activated=None
            return ("completed" if ok else "unavailable",)
        if name == "document_action":
            try:
                return self.new_document(msg, approved)
            finally:
                self.blank_transition = None
        if name in ("type_paced", "typing_control", "insert_text"):
            return self.pacing(msg, approved)
        if name == "device_info":
            result = self.read_fact(msg)
            return (result if self.valid() else "blocked",)
        if name == "start_timer":
            if not 1 <= int(value) <= 180:
                return ("blocked",)
            self.output(display="timer", data=int(value))
            return ("completed",)
        if name in BIND or name == "window_input":
            return self.bind(msg)
        if name == "search_here":
            if self.disabled or not (
                self.bound or self.activated or self.speech or self.pending_page or approved
            ):
                return ("blocked",)
            target = self.action_surface()
            if (
                not target
                or self.disabled
                or not target.current()
                or not self.valid()
                or target.program in win.BROWSERS
                and "web" not in getattr(self.s, "access", FULL_ACCESS)
            ):
                return ("blocked",)
            self.s.log.target(token, target.name)
            # Current and named searches use the same input / submission
            # proof. Only a zero-input miss can fall back to discovery.
            route = self.route_binding(target)
            outcome = self.sites.search_surface(target, value)
            self.trace("search result", dict(result=outcome, phase=getattr(self.sites,"search_phase","")), target)
            if outcome == "miss" and target.current() and self.valid():
                # No text or submission was attempted. Keep discovery on this surface.
                self.activated = target
                return ("name_miss",)
            if outcome == "completed":
                self.activated = self.nav.focused
                if (route and self.valid() and self.same_app_window(target, self.activated)
                        and self.activated.current() and self.sites.search_phase == "results"):
                    self.output("atlas " + token + " " + route)
                if self.bound and self.bound != self.activated:
                    self.bound = self.direct = None
                    self.output(display="unshare")
            return (outcome,) if self.valid() and outcome != "miss" else ("blocked",)
        navigation = name in (
            "open_website",
            "new_tab",
            "new_website",
            "find_tab",
            "choose_tab",
            "choose_account",
        )
        prior = self.speech
        departing = None
        if name == "show_surface" or (name == "arrange_window" and value == "minimize"):
            departing = self.checkpoint_document()
        if leaves_target(name, value):
            self.activated = self.pending_page = self.pending_document = None
            self.speech = None
        self.release_destination()
        if self.disabled and name in OUTGOING | {
            "edit_draft",
            "compose_message",
            "site_search",
            "network_echo",
            "cart_add",
            "desktop_apps",
        }:
            return ("blocked",)
        if self.editor.evidence and self.editor.evidence.missing and name in OUTGOING:
            return ("blocked",)
        if navigation:
            self.clear_stage(True)
            if "verify_site" in msg:
                parts = value.split("\n")
                if len(parts) != 3 or parts[0] != pending_site.browser or parts[2] != pending_site.hint:
                    return ("blocked",)
                result = self.nav.check_landing(pending_site.landing, parts[1])
            else:
                result = self.nav.navigation(
                    name,
                    value,
                    reviewed_name=msg.get("reviewed_name"),
                    can_review_target=msg.get("can_review_target"),
                    can_review_site=msg.get("can_review_site"),
                    dependent_target=msg.get("dependent_target"),
                    navigation_only=msg.get("navigation_only"),
                    observe_only=msg.get("observe_only"),
                )
                if result == "check_site":
                    browser, _, hint = value.split("\n")
                    landing, self.nav.landing = self.nav.landing, None
                    if not landing or not self.valid():
                        return ("mail_unverified",)
                    self.pending_site = SiteObservation(
                        token, self.hearing, self.permission, browser, hint, landing
                    )
            if result.startswith("focused"):
                self.activated = self.nav.focused
                if not self.activated or not self.activated.current():
                    return ("unavailable",)
                self.record_focus(self.activated)
            elif result == "completed" and name in ("open_website", "new_tab", "new_website"):
                browser, site, *_ = value.split("\n")
                self.pending_page = (site, browser)
            if result == "focused account":
                current = self.activated
                # Editor discovery is supplemental. It cannot turn a proven
                # navigation into a failure or claim that an unread editor is empty.
                if not msg.get("navigation_only") and "inspect" in getattr(self.s, "access", FULL_ACCESS):
                    try:
                        state = probe(self.nav, current)
                    except (COMError, OSError, ValueError, AttributeError):
                        state = ""
                    self.trace("editor probe", dict(state=state or "unavailable"), current)
                    if not self.valid() or not current.current():
                        self.nav.mailbox = self.activated = None
                        return ("mail_unverified",)
                    if state in ("draft", "multiple", "none"):
                        result += " " + {"draft": "ready", "multiple": "multiple"}.get(state, state)
                self.s.log.target(token, current.name)
                if self.s.log.pending and self.s.log.pending["token"] == token:
                    self.s.log.pending["identity_verified"] = True
            if result.startswith(("accounts ", "mixed ", "tabs ")):
                self.output(display="choices", data=[r.account or r.label for r in self.nav.pending])
        elif name == "desktop_apps":
            if value.startswith("installed\n"):
                names = local.installed_names(value.partition("\n")[2], self.valid, catalog=getattr(self, "catalog", None))
                result = "apps " + chrome.payload(["installed: " + n for n in names])
            else:
                result = self.nav.inventory_list(value.partition("\n")[2])
        elif name in ("open_app", "new_app", "launch_installed", "new_installed", "focus_window"):
            early = getattr(self, "early_launch", None)
            if (
                early
                and name in ("open_app", "launch_installed")
                and early[:2] == (self.hearing, value.casefold())
            ):
                self.early_launch = None
                target = early[2]
                if len(early) > 3:
                    prior = early[3]
                if not target and self.valid():
                    # A launch can settle between the speech preview and the
                    # final plan. Re-observe only. Never replay a launch.
                    observed = self.nav.named_window(value)
                    if observed and observed.current() and self.valid():
                        target = observed
                if not target or not self.valid():
                    self.trace("activation check", dict(reason="launch unconfirmed or revoked"))
                    return ("unavailable",)
                self.nav.focused = target
                result = "focused"
            else:
                result = self.nav.app(
                    name,
                    value,
                    reviewed=msg.get("reviewed_name"),
                    navigation_only=msg.get("navigation_only"),
                    observe_only=msg.get("observe_only"),
                )
            if result == "not_installed":
                if name not in ("open_app", "launch_installed"):
                    result = "unavailable"
                elif self.valid() and len(value.strip()) >= 3:
                    # A miss proves no process was started. Return a bounded
                    # read of related display names, never paths or arguments.
                    names = local.installed_names(value, self.valid, catalog=getattr(self, "catalog", None), limit=4)
                    if names:
                        result += " " + chrome.payload(names)
            if result in ("focused", "completed") and self.nav.focused:
                if name == "focus_window":
                    # A window requested by title must retain its exact title.
                    self.activated = self.nav.focused if self.nav.focused.current() else None
                else:
                    self.activated = self.confirm_app_focus(self.nav.focused)
                if not self.activated:
                    self.caret = self.editor_stamp = None
                    return ("unavailable",)
                self.nav.focused = self.activated
                self.remember_focus(self.activated)
                self.record_focus(self.activated)
                if (
                    prior
                    and prior != self.activated
                    and name in ("focus_window", "open_app", "launch_installed")
                ):
                    self.inverse = ("focus", time.monotonic(), self.activated, prior)
        elif name in ("edit_draft", "compose_message"):
            result = self.editor.perform(msg)
            self.clear_stage()
        elif name == "send_draft":
            result = self.editor.send(value, token, self.delivered)
        elif name in ("select_dm", "select_channel", "send_dm", "post_channel", "open_result"):
            if (
                self.disabled
                or self.failed
                or not (self.speech or self.activated or self.pending_page or approved)
            ):
                return ("blocked",)
            target = self.action_surface()
            if not target or not target.current() or not self.valid():
                return ("blocked",)
            self.s.log.target(token, target.name)
            if name == "open_result":
                ok = self.sites.open_result(target, value)
            else:
                if name == "select_dm" and msg.get("allow_discovery"):
                    # Native surfaces may not expose a browser document or
                    # conversation links. A proven miss can start UI discovery.
                    ok = self.sites.conversation(target, name, value, token, self.delivered, discover=True)
                    if ok is None and self.valid() and target.current():
                        return ("name_miss",)
                else:
                    ok = self.sites.conversation(target, name, value, token, self.delivered)
            if ok and name in ("select_dm", "select_channel", "open_result"):
                self.activated = self.nav.focused
            result = "completed" if ok else "unavailable"
        elif name == "site_search":
            result = self.sites.public_search(value, rebound=bool(msg.get("search_rebound")))
            if result == "name_miss" and not msg.get("allow_discovery"):
                result = "unavailable"
            if result in ("completed", "name_miss"):
                self.activated = self.nav.focused
            self.trace("search result", dict(result=result, phase=getattr(self.sites,"search_phase","")), self.activated)
        elif name == "cart_add":
            result = "completed" if self.sites.search(value, True) else "unavailable"
        elif name == "open_folder":
            result = self.opened_views.open_folder(value,self.nav.tree,self.valid)
        elif name=="change_wallpaper" and value.startswith("page\n"):
            ref=value.partition("\n")[2]
            if ref.startswith("pic_"):
                from .public_assets import background_image
                data=background_image(self.web_reader(),ref,self.valid)
                self.image_issue=None if data else "preview_needed"
            else:
                data=self.selected_image(ref,self.valid)
            if not data and self.valid() and self.image_issue:
                result="rate_limited" if self.image_issue=="cooldown" else "source_missing"
            else:result="completed" if data and local.wallpaper(self.valid,selected=data) else "unavailable"
        else:
            result = local.run(name, value, self.valid)
        if not self.valid():
            return ("blocked",)
        if departing and result == "completed":
            self.suspended_document = self.hearing, time.monotonic(), departing
            self.trace("document suspended", dict(sourceRetained=True), departing.owner)
        front = win.front()
        # The worker owns the final outcome. A successful launch or a
        # dispatched edit alone must never be rendered as verified.
        if front and (result.startswith("focused") or name in ("focus_window", "arrange_window")):
            self.s.log.target(token, front.name)
            if result.startswith("focused"):
                self.remember_focus(front)
        self.trace("action target", dict(result=result.partition(" ")[0]), front)
        return (result,)
