"""The bar is an event consumer. Only the existing worker owns audio, billing and tools."""

import json
import math
import os
import queue
import struct
import subprocess
import threading
import time

from . import BRAIN, STATE, audio
from .storage import flag, load, store, OPS
from freefall.live.workflow import FULL_ACCESS

VOICES = ("Marin", "Cedar", "Alloy", "Ash", "Ballad", "Coral", "Echo", "Sage", "Shimmer", "Verse")
COMMON = (
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "LOCALAPPDATA",
    "APPDATA",
    "PROGRAMDATA",
    "USERPROFILE",
    "WINDIR",
    "TEMP",
    "TMP",
)
FILES = {
    "actions": STATE / "desktop-control.txt",
    "approval": STATE.parent / "FreefallLive/require-approval.txt",
    "reduced": STATE / "reduce-motion.txt",
    "feedback": STATE / "progress-messages.txt",
    "finish": STATE / "finish-replies.txt",
    "mute": STATE / "mute-ready.txt",
}
REALTIME = ("OpenAI", "gpt-realtime-2.1")
PHASES = {
    "idle": ("TentaPilot", "Microphone off"),
    "local": ("Listening", "Local · Balance check"),
    "linking": ("Listening", "Local · Connecting"),
    "checking": ("Checking balance", "Mic off · OpenAI"),
    "paused": ("Paused", "Microphone off"),
    "connecting": ("Connecting", "Connecting voice"),
    "signin": ("Sign in to OpenAI", "See billing window"),
    "recognition": ("Transcribing", "Windows speech"),
    "recovering": ("Reconnecting", "Mic off · Checking"),
    "listen": ("Listening", "Hands-free"),
    "hearing": ("Listening", "Hearing you"),
    "thinking": ("Thinking", "Mic on"),
    "reply": ("Speaking", "Talk to interrupt"),
    "acting": ("Working", "Checking result"),
    "proposal": ("Review action", "Choose window"),
    "devices": ("Device check", "Local audio only"),
    "ending": ("Stopping", "Releasing devices"),
    "released": ("Mic off", "Closing session"),
    "failed": ("Session ended", "See settings"),
    "verified": ("Balance verified", "Ready to listen"),
}
REASONS = {
    "credits": "Could not confirm spendable credits. Listening is off.",
    "reserve": "Available credits cannot cover another reply. Listening is off.",
    "stale": "The balance check expired. Listening is off.",
    "key": "Check the API key and its permissions.",
    "provider": "Request declined. Check provider access and available credits.",
    "renew": "Balance refresh failed. Listening stopped.",
    "probe": "The initial project test is missing.",
    "grant": "Could not confirm credit eligibility. Listen is off.",
    "plan": "Could not verify the billing plan. Listen is off.",
    "overview": "Could not read API credits. Try Check balance again.",
    "paid_plan": "Auto-reload is on or unverified. Spending is paused.",
    "balance_only": "Balance updated. Spending eligibility is unverified.",
    "exhausted": "No spendable API credits remain.",
    "billing_timeout": "Balance check timed out. Try Check balance again.",
    "scope": "The billing page belongs to a different OpenAI project.",
    "certificate": "Secure connection failed. Listen is off.",
    "verification": "Could not verify billing. Listen is off.",
    "login": "Sign in to OpenAI to check this balance.",
    "throttled": "OpenAI limited billing checks. Please wait before trying again.",
    "network": "Connection timed out. Check the network and try again.",
    "limit": "Session complete.",
    "accounting": "Unconfirmed usage. Credit reservation held.",
    "audio": "Check the microphone and speaker.",
    "devices": "Check your microphone and speaker in Settings → Audio.",
    "audio_route": "Check Settings → Audio and reconnect or choose your devices.",
    "startup_audio": "Connection took too long. Local audio discarded.",
}


def cue():
    def note(t, f, length):
        return (
            math.sin(math.tau * t * f) * min(1, t / 0.012) * (1 - t / length) ** 1.6 if 0 < t < length else 0
        )

    samples = [
        int(4300 * (note(i / 24000, 587.33, 0.138) + 0.86 * note(i / 24000 - 0.086, 880, 0.164)))
        for i in range(6000)
    ]
    return struct.pack(
        "<4sI8sIHHIIHH4sI6000h",
        b"RIFF",
        12036,
        b"WAVEfmt ",
        16,
        1,
        1,
        24000,
        48000,
        2,
        16,
        b"data",
        12000,
        *samples,
    )


# Project existing events into short, local-only descriptions. Never keep the
# proposal, model prose, control captions, queries, paths or document content.
class Progress:
    activities = {
        "open_app": "Opening the app", "new_app": "Opening a new window",
        "launch_installed": "Opening the app", "desktop_apps": "Finding an installed app",
        "focus_window": "Switching windows", "find_tab": "Looking through open tabs",
        "choose_tab": "Switching tabs", "open_folder": "Opening a folder",
        "open_website": "Opening a website", "open_url": "Opening the page",
        "open_result": "Opening a search result", "new_tab": "Opening a new tab",
        "web_search": "Searching the web", "new_search": "Searching the web",
        "site_search": "Searching the site", "search_here": "Searching this window",
        "scroll_view": "Moving through the page", "document_action": "Preparing the editor",
        "edit_range": "Editing the text", "insert_text": "Writing text",
        "type_paced": "Typing", "format_document": "Formatting text",
        "fill_fields": "Filling in the form", "event_log": "Checking system events",
        "change_wallpaper": "Setting the wallpaper", "view_window": "Checking the window",
        "window_input": "Using window controls", "named_control": "Using a control",
    }
    files = {
        "web_search": "Searching the web", "page_images": "Finding images on the page",
        "download": "Downloading a file", "save_image": "Saving an image",
        "save_copy": "Checking how to save a copy", "read": "Reading a file",
        "list": "Checking the folder", "search": "Looking for files",
        "create_folder": "Creating a folder", "create_file": "Creating a file",
        "inspect": "Checking the file", "run_script": "Running a script",
        "move": "Moving files", "copy": "Copying files", "archive": "Creating an archive",
    }
    controls = {
        "inspect": "Checking available controls", "view": "Checking the window",
        "invoke": "Using a control", "choose": "Selecting an option",
        "fill": "Filling in a field", "resize_text": "Resizing text",
        "layout_text": "Adjusting text layout", "click": "Clicking a control",
        "scroll": "Scrolling", "key": "Using the keyboard",
    }

    def __init__(self):
        self.reset()

    def reset(self):
        self.step = ""
        self.passes = {}

    def describe(self, kind, msg):
        if kind == "task":
            i, n = msg.get("number"), msg.get("total")
            self.step = f"Task {i} of {n}" if type(i) is type(n) is int and 1 <= i <= n and n > 1 else ""
            return
        if kind == "outcome":
            title = {"fallback": "Trying another approach", "checking": "Checking the result",
                     "visual": "Checking the window visually"}.get(msg.get("status"))
            if title:
                return title, self.step
        if kind != "proposal" or msg.get("action") == "unshare":
            return
        action = msg.get("action")
        if action == "workspace":
            try:
                fields = json.loads(msg["value"])
                if not isinstance(fields, dict) or not isinstance(fields.get("operation"), str):
                    return
            except (KeyError, ValueError, TypeError, RecursionError):
                return
            op = fields["operation"]
            title = ("Looking for images" if op == "web_search" and fields.get("pictures") is True
                     else self.files.get(op, "Working with files"))
        else:
            title = self.controls.get(msg.get("window_op")) or self.activities.get(action) or OPS.get(action)
        if title:
            count = self.passes[title] = self.passes.get(title, 0) + 1
            detail = "  ·  ".join(filter(None, (self.step, f"Pass {count}" if count > 1 else "")))
            return title, detail


class Session:
    def __init__(self, edition, journal):
        self.project = edition == "project"
        self.log = journal
        self.mail = queue.SimpleQueue()
        self.worker = None
        self.phase = "idle"
        self.mode = ""
        self.notice = self.task = self.action = ""
        self.paused = self.stopping = self.armed = False
        self.mic = self.out = 0
        self.active_audio = {}
        self.audio_error = ""
        self.start_time = self.timeout = self.timer = self.expires = 0
        self.budget = {}
        self.generation = 0
        self.typing = ""
        self.seen = set()
        self.options = {name: flag(path, name == "actions") for name, path in FILES.items()}
        for key in ("actions", "feedback"):
            if not FILES[key].exists():
                self.options[key] = True
        self.progress = Progress()
        self.access_file = STATE / "access-v1.txt"
        try:
            self.access = (
                FULL_ACCESS
                if not self.access_file.exists()
                else FULL_ACCESS.intersection(load(self.access_file).splitlines())
            )
        except (OSError, UnicodeError):
            self.access = frozenset()
        self.profile = REALTIME if self.project else self.community()
        self.personal = self.own_profile()
        self.voice_file = STATE / ("openai-voice.txt" if self.project or self.personal else "windows-voice.txt")
        self.voice = load(self.voice_file)
        self.setup = "Missing"
        self.finished = False

    def own_profile(self):
        if self.project:
            return load(STATE / "openai-source.txt") == "personal"
        return self.profile == REALTIME

    def community(self):
        import re

        parts = load(STATE / "provider.txt").splitlines()
        if tuple(parts) == REALTIME:
            return REALTIME
        if (
            len(parts) == 2
            and parts[0] in ("Claude", "Gemini")
            and re.fullmatch(parts[0].lower() + r"-[a-z0-9.-]{1,72}", parts[1])
        ):
            return tuple(parts)
        return "Claude", ""

    def refresh(self):
        self.profile = REALTIME if self.project else self.community()
        self.personal = self.own_profile()
        self.voice_file = STATE / ("openai-voice.txt" if self.project or self.personal else "windows-voice.txt")
        self.voice = load(self.voice_file)
        if self.personal:
            self.setup = "Saved" if load(STATE / "OpenAI-model.txt") == REALTIME[1] else "Missing"
        elif self.project:
            from .diagnostics import project

            self.setup = project()
        else:
            self.setup = "Saved" if self.profile[1] else "Missing"

    def set_access(self, access):
        if self.busy or not set(access) <= FULL_ACCESS:
            return False
        store(self.access_file, "\n".join(sorted(access)))
        self.access = frozenset(access)
        self.drop()
        return True

    def toggle(self, key):
        if self.busy and key in ("actions", "approval", "finish"):
            return
        new = not self.options[key]
        store(FILES[key], "on" if new else "off")
        self.options[key] = new
        if key in ("approval", "finish", "actions"):
            self.drop()

    @property
    def busy(self):
        return bool(self.mode)

    @property
    def warm(self):
        return self.phase in ("connecting", "checking") and self.mode in ("listen", "actions")

    @property
    def status(self):
        title, detail = PHASES.get(self.phase, PHASES["idle"])
        if self.warm:
            return (
                "Warming up",
                "Mic on · Connecting"
                if self.active_audio
                else "Checking balance"
                if self.phase == "checking"
                else "Connecting voice",
            )
        if self.phase in ("idle", "listen") and self.options["actions"]:
            sub = "Ask first" if self.options["approval"] else "Hands-free"
            detail = ("Mic off · " if self.phase == "idle" else "") + sub
            if self.phase == "listen" and self.typing:
                detail = self.typing
        if self.phase == "reply" and self.options["finish"]:
            detail = "Finishing reply"
        if self.phase in ("thinking", "acting", "proposal"):
            title = self.task or title
            detail = self.action or detail
        if self.phase == "idle" and self.timer:
            secs = max(0, math.ceil(self.timer - time.monotonic()))
            detail = f"Timer  {secs // 60}m {secs % 60:02}s"
        return title, detail

    def launch(self, mode):
        env = {k: os.environ.get(k, "") for k in COMMON}
        if self.access != FULL_ACCESS:
            env["TENTAPILOT_ACCESS"] = ",".join(sorted(self.access)) or "none"
        if self.log.test:
            env["TENTAPILOT_TEST_LOG"] = "1"
        if self.voice and (not (self.project or self.personal) or self.voice in VOICES):
            env["TENTAPILOT_VOICE"] = self.voice
        env["TENTAPILOT_FINISH_REPLIES"] = "1" if self.options["finish"] else "0"
        if (
            mode in ("actions", "standby")
            and not self.options["approval"]
            and (self.access & {"apps", "web"} or {"inspect", "interact", "edit"} <= self.access)
        ):
            env["TENTAPILOT_EARLY_FOCUS"] = "1"
        if self.personal and mode in ("actions", "listen"):
            argv = ["desktop", "personal-" + mode]
        else:
            argv = ["desktop", mode] if self.project or mode == "devices" else ["community", mode, *self.profile]
        p = subprocess.Popen(
            [str(BRAIN / "python/python.exe"), "-I", "-B", "-m", "freefall.live." + argv[0], *argv[1:]],
            cwd=BRAIN,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

        def reader():
            try:
                while line := p.stdout.readline(32769):
                    if len(line) > 32768 or not line.endswith(b"\n"):
                        raise ValueError
                    msg = json.loads(line)
                    if type(msg) is not dict:
                        raise ValueError
                    self.mail.put((p, msg))
            except Exception:
                p.kill()
            finally:
                p.wait()
                self.mail.put((p, {"event": "eof"}))

        self.worker = p
        threading.Thread(target=reader, daemon=True).start()

    def standby(self):
        if self.project and not self.personal and not self.busy and self.worker is None:
            self.launch("standby" if self.setup == "Saved" else "startup")

    def write(self, line):
        if not self.worker or self.stopping and line != "stop" or "\n" in line or "\r" in line:
            return False
        try:
            self.worker.stdin.write((line + "\n").encode("utf-8"))
            self.worker.stdin.flush()
            return True
        except (OSError, ValueError):
            self.timeout = time.monotonic()
            return False

    def drop(self):
        if self.worker and not self.busy:
            p, self.worker = self.worker, None
            try:
                p.stdin.close()
            except OSError:
                pass

    def start(self, mode):
        if self.busy or (mode == "verify" and self.personal) or (mode == "actions" and not self.options["actions"]):
            return False
        if mode in ("actions", "listen") and self.setup != "Saved":
            return False
        if mode not in ("actions", "listen") or (self.worker and self.worker.poll() is not None):
            self.drop()
        if mode in ("actions", "listen") and not self.worker:
            try:
                self.standby()
            except OSError:
                self.notice = "Could not start the voice process."
                return False
        self.generation += 1
        self.mode = mode
        self.seen.clear()
        self.armed = mode in ("actions", "listen")
        self.expires = 0
        self.budget.update(safe=0, reserved=0, checked=0)
        if self.armed:
            self.budget.update(current=0, replies=0)
        self.paused = self.stopping = self.finished = False
        self.active_audio = {}
        self.audio_error = ""
        self.notice = self.task = self.action = ""
        self.phase = "devices" if mode == "devices" else "checking" if self.project and not self.personal else "connecting"
        self.start_time = time.monotonic()
        self.log.begin(mode)
        if self.worker:
            if not self.write(mode):
                self.stop("worker startup")
        else:
            try:
                self.launch(mode)
            except OSError:
                self.finish(False)
                return False
        return True

    def revoke(self):
        self.generation += 1
        self.armed = False
        self.mic = self.out = 0
        self.active_audio = {}

    def stop(self, source="control"):
        if not self.busy or self.stopping:
            return
        phase = self.phase
        self.revoke()
        self.phase = "ending"
        self.stopping = True
        self.timeout = time.monotonic() + 4
        self.write("stop")
        try:
            # Record after revocation. No exception strings, paths or input.
            self.log.decision("session stop", dict(source=source, phase=phase), turn=self.log.turn)
        except Exception:
            pass

    def pause(self):
        if self.phase not in ("paused", "listen", "reply", "thinking", "hearing"):
            self.stop("pause during action")
            return
        self.revoke()
        self.paused = not self.paused
        self.write("pause" if self.paused else "resume")

    def finish(self, reuse):
        self.revoke()
        if not reuse:
            self.worker = None
        if self.busy:
            ok = self.stopping or self.finished
            self.log.finish(ok, self.stopping)
            if not ok and not self.notice:
                self.notice = "The voice session closed without a final status."
            self.phase = "idle" if ok else "failed"
        self.mode = self.task = self.action = ""
        self.stopping = self.paused = False
        self.timeout = 0
        if self.phase == "failed":
            self.expires = 0

    def valid(self, generation):
        return (
            self.generation == generation
            and self.mode == "actions"
            and self.options["actions"]
            and not self.paused
            and not self.stopping
            and self.worker is not None
            and self.worker.poll() is None
            and not self.budget.get("display")
            and (not self.project or self.personal or self.budget.get("checked", 0) <= time.time() < self.expires)
        )

    @staticmethod
    def setup_path(msg):
        if msg.get("action")=="workspace":
            try:
                q=json.loads(msg["value"])
                if q.get("operation")=="launch_download":return q["path"]
            except (KeyError,TypeError,ValueError,AttributeError):
                return None

    def needs_review(self, msg):
        return msg.get("action")!="unshare" and (self.options["approval"] or bool(self.setup_path(msg)))

    def reduce(self, msg):
        kind = msg.get("event")
        if self.stopping and kind not in ("ended", "released", "standby", "eof"):
            return
        if kind == "balance_view":
            # A display observation can only revoke, never authorize a session.
            self.expires = 0
            self.budget.update(safe=0, checked=0, reserved=0)
            amount, at, policy = msg.get("api_cents"), msg.get("observed_at"), msg.get("policy")
            valid = (type(amount) is int and 0 <= amount <= 99_999_999 and type(at) is int
                     and 0 <= time.time() - at < 60 and policy in ("paid_plan", "balance_only", "exhausted"))
            if not valid:
                self.notice = REASONS["overview"]
                return
            self.budget["display"] = (amount, at, policy)
            self.notice = REASONS[policy]
            if self.mode == "verify":
                self.finished = True
                self.log.event(dict(event="ended", reason="balance_view"))
            return kind
        if kind in ("snapshot", "summary", "budget", "verified"):
            if kind in ("verified", "budget") or (kind == "snapshot" and msg.get("validated") is True):
                self.budget.pop("display", None)
            self.budget.update(msg)
            self.expires = min(self.budget.get("checked", 0) + 60, time.time() + msg.get("ttl", 60))
            if kind == "verified":
                self.finished = True
                self.phase = "verified"
                self.notice = "API balance and spending eligibility verified."
        if kind in ("eof", "standby"):
            self.finish(kind == "standby")
            return "closed"
        if not self.busy:
            return
        # Endpoint names are strictly local, transient display state. Keep them
        # out of the model context, durable activity and diagnostic exports.
        if kind == "audio_devices":
            self.active_audio = {k: audio.clean_name(msg.get(k)) for k in audio.SIDES}
            if self.audio_error and self.notice == self.audio_error:
                self.notice = ""
            self.audio_error = ""
            return kind
        if kind == "audio_closed":
            self.active_audio = {}
            self.mic = self.out = 0
            return kind
        if kind == "audio_error":
            self.log.event(dict(event=kind, code=msg.get("code")))
            self.active_audio = {}
            self.audio_error = audio.ERRORS.get(msg.get("code"), audio.ERRORS[-1])
            self.notice = self.audio_error
            return kind
        if kind == "level":
            self.mic = max(self.mic, min(100, msg.get("mic", 0)))
            self.out = max(self.out, min(100, msg.get("out", 0)))
            return
        self.log.event(msg)
        if kind == "phase":
            self.phase = msg["name"]
            self.paused = self.phase == "paused"
            if self.phase in ("listen", "local") and self.armed:
                self.armed = False
                if not self.options["mute"]:
                    return "tone"
        elif kind == "usage":
            self.budget.update(msg)
        elif kind in ("request", "answered", "recovering"):
            self.action = self.task = ""
            if kind == "recovering":
                self.revoke()
                self.phase = "recovering"
                self.expires = 0
        elif kind == "planning":
            self.task = f"Planning · {msg.get('count', 0)} tasks"
        elif kind == "task":
            self.task = f"Task {msg['number']} of {msg['total']}"
        elif kind == "proposal":
            token = msg.get("token")
            if token in self.seen or self.mode != "actions" or self.paused:
                self.stop("duplicate proposal" if token in self.seen else "proposal outside action mode")
                return "closed"
            self.seen.add(token)
            self.action = OPS.get(msg.get("action"), "Checking control")
            if self.needs_review(msg):
                self.log.event({"event": "approval_requested"})
            self.phase = "acting"
        elif kind == "released":
            self.phase = "released"
        elif kind == "tested":
            self.finished = msg.get("blocks", 0) >= 20 and msg.get("played") == 24
            self.notice = "Devices ready." if self.finished else "Check the microphone and speaker."
        elif kind == "ended":
            reason = msg.get("reason")
            self.finished = reason in ("stopped", "cancelled", "complete", "limit")
            if not self.stopping and reason not in ("stopped", "cancelled", "complete"):
                self.notice = (
                    self.audio_error if reason in ("audio_route", "devices") else ""
                ) or REASONS.get(reason, "Session ended. Check Activity for details.")
        return kind
