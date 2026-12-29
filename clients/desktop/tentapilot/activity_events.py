"""Map worker and adapter evidence to Activity. Only allowlisted labels leave a normal session."""

from pathlib import Path
import json
import re
import time

VOCAB = json.loads(Path(__file__).with_name("vocabulary.json").read_bytes())
OPS = VOCAB["operations"]
TRACE = VOCAB["TraceTitles"]
SOURCES = {s.casefold(): s for s in VOCAB["sources"]}
ROUTES = {
    "open_website": "Website",
    "choose_account": "site account",
    "find_tab": "Tab",
    "open_folder": "Folder",
    "open_settings": "Settings",
    "open_app": "App",
    "launch_installed": "App",
    "focus_window": "Window",
    "run_tasks": "Task list",
    "window_step": "Window control",
    "edit_draft": "draft",
}
APPS = {
    "open_settings": "Settings",
    "change_wallpaper": "Settings",
    "open_folder": "File Explorer",
    "device_info": "Windows",
    "set_volume": "Windows",
    "show_surface": "Windows",
    "open_result": "Browser",
    "start_timer": "TentaPilot",
    "unshare": "TentaPilot",
    **dict.fromkeys(("edit_draft", "compose_message", "send_draft", "choose_account"), "Browser"),
    **dict.fromkeys(
        (
            "site_search",
            "cart_add",
            "open_website",
            "new_website",
            "new_tab",
            "find_tab",
            "choose_tab",
            "web_search",
            "new_search",
        ),
        "Browser",
    ),
}
OUTCOMES = {
    "completed": "Completed",
    "focused": "Completed",
    "checking": "Checking name",
    "observed": "Observed",
    "checking_effect": "Awaiting verification",
    "incomplete": "Incomplete",
    "fallback": "Trying website",
    "visual": "Checking visually",
    "launched": "Launch requested",
    "declined": "Declined",
    "blocked": "Blocked",
    "ambiguous": "Awaiting choice",
    "account_needed": "Awaiting choice",
    "no_account": "Name unconfirmed",
    "mail_unverified": "Account unverified",
    "sign_in": "Sign-in needed",
    "human_check": "Human check needed",
    "not_installed": "No matching launch target",
    "focus_held": "Windows is holding focus",
    "unmatched": "No match",
    "unavailable": "Unavailable",
    "unverified": "Unverified",
    "failed": "Failed",
    "cancel": "Stopped",
}
BARRIERS = {
    "permission": "Required control is disabled",
    "generation": "Session changed",
    "binding": "Window binding check failed",
    "writer": "Typing is still active",
    "disabled": "Window access stopped",
    "failed": "Previous action unresolved",
    "launch": "Launch validation failed",
    "target": "Target check failed",
    "validation": "Invalid action request",
}
END_REASONS = {
    "limit": "Session limit reached",
    "verified": "API balance verified",
    "balance_view": "API balance read · spending disabled",
    "paid_plan": "Auto-reload off unconfirmed",
    "exhausted": "API credits exhausted",
    "balance_only": "Credit eligibility unverified",
    "overview": "API balance unavailable",
    "billing_timeout": "Balance check timed out",
    "certificate": "Secure connection failed",
    "scope": "Billing project mismatch",
    "action": "Window action stopped",
    "key": "Check API access",
    "network": "Connection failed",
    "timeout": "Connection failed",
    "provider": "Provider declined request",
    "devices": "Device error",
    "audio_route": "Audio selection unavailable",
    "audio": "Device error",
    "accounting": "Unconfirmed usage held",
    "throttled": "Billing checks rate limited",
    "renew": "Balance refresh unavailable",
    "stale": "Balance refresh unavailable",
    "config": "Session limits not confirmed",
    "credits": "Balance check blocked session",
    "reserve": "Insufficient safe balance for the next reply",
    "grant": "Balance check blocked session",
    "plan": "Balance check blocked session",
    "unexpected": "Unexpected session event",
    "worker": "Local voice engine error",
    "disconnect": "Voice connection lost",
    "consent": "Approval timed out",
    "login": "Sign-in required",
    "verification": "Billing verification failed",
    "probe": "Initial project test missing",
    "startup_audio": "Local audio discarded",
}
RECOVERY = {
    "limit": "New connection after session limit",
    "renew": "Refreshing credit eligibility",
    "stale": "Refreshing credit eligibility",
    "devices": "Reopening audio devices",
    "timeout": "Connection timed out",
}
FONT_STAGES = (
    "Find editor",
    "Separate passages",
    "Read passage formatting",
    "Select exact text",
    "Locate font picker",
    "Open font picker",
    "Find font options",
    "Match distinct fonts",
    "Apply font choice",
    "Read back font changes",
    "Verified font changes",
)
FIELDS = {"recipient": "Recipient", "subject": "Subject", "body": "Message body"}
ACCESS = {
    "multiple": "Multiple recipients",
    "ambiguous": "No unique editable field",
    "hidden": "Contact address hidden",
    "missing": "Address field unavailable",
    "unreadable": "Field value unreadable",
    "expanded": "Address row expanded",
    "commit": "Address commit unverified",
}
EDITOR_STATES = {
    "missing_editor": "Editor missing",
    "multiple_editors": "Multiple editors",
    "existing_editor": "Existing editor · No input",
    "occupied": "Existing content",
    "recipients": "Multiple recipients",
    "recipient_unknown": "Recipient unreadable",
    "changed": "Target changed",
    "partial": "Unconfirmed",
    "ok": "Verified",
}
INPUT = {
    "Set": "Adjust control value",
    "Turn": "Set switch",
    "Choose": "Select option",
    "Expand": "Expand group",
    "Collapse": "Collapse group",
    "Drag": "Drag within window",
    "Invoke": "Activate control",
    "Type": "Type text",
    "Press": "Press shortcut",
    "Select": "Select text",
    "Move": "Move pointer",
    "Scroll": "Scroll",
    "Click": "Click control",
    "Right": "Right-click control",
}
EDIT = {
    "Vary fonts",
    "Select passage",
    "Replace text",
    "Change font",
    "Format text",
    "Insert entry",
    "Remove passage",
}
AUDIO_ERRORS = {
    -1: "Audio setup unavailable",
    -2: "Saved microphone unavailable",
    -3: "Saved speaker unavailable",
    -4: "Microphone could not open",
    -5: "Speaker could not open",
}
LABELS = (
    set(AUDIO_ERRORS.values())
    | set(VOCAB["labels"])
    | set(TRACE.values())
    | set(OPS.values())
    | set(VOCAB["WindowSteps"].values())
    | set(FONT_STAGES)
    | set(END_REASONS.values())
    | set(INPUT.values())
    | {"Press button sequence", "Verified link destination", "Balance check", "Refreshing credit eligibility"}
    | EDIT
    | {
        route + suffix
        for route in [*ROUTES.values(), "Windows action"]
        for suffix in (" skipped", " · Check destination")
    }
    | {
        "Session interrupted",
        "Voice worker exited",
        "Interrupted action · Not repeated",
        "Prepare form fields",
        "Check active editor",
        "Check draft fields",
        "Field lookup",
        "Checked open destinations",
        "Brought an existing destination forward",
        "Check visible editor",
        "Early edit held",
        "Open message editor",
        "Update open draft",
        "Inspect visible controls",
        "View active window",
        "Fill form fields",
        "Check existing content",
        "Prepare unsent draft",
        "Browser action",
        "Check window binding",
        "Approval requested",
        "Verified sender and editor",
        "Editor follow-up",
        "Action result",
        "Window binding",
        "Windows action",
    }
)
STATUS = (
    set(VOCAB["status"])
    | set(ACCESS.values())
    | set(VOCAB["WindowIssues"].values())
    | set(OUTCOMES.values())
    | set(EDITOR_STATES.values())
    | {
        "Resumed",
        "Not attempted",
        "Existing content kept",
        "Incomplete",
        "Use Windows controls",
        "Trying Windows",
        "Checking",
        "Trying another method",
        "Checking window",
        "Blocked",
        "Needs clarification",
        "Name not matched",
        "Held",
        "No input",
        "Local result",
        "Address row expanded",
        "Address field restored",
        "Address field unavailable",
        "No unique editable field",
        "Field value unreadable",
        "Contact address hidden",
        "Address commit unverified",
    }
)
PROGRESS_LABEL = re.compile(
    r"(?:Task [0-9]+ of [0-9]+|Planning · [0-9]+ tasks|Continuing at task [0-9]+ of [0-9]+|[0-9]+ unstarted operations saved|Draft · (?:check|write|verify) (?:recipient|subject|body))"
)


def source(name):
    return SOURCES.get(name.casefold()) if isinstance(name, str) else None


def display_app(name):
    """Local process aliases only. Diagnostic exports use the narrower source list."""
    known = source(name)
    if known:
        return known
    if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .&+()'_-]{0,39}", name):
        if not re.search(r"sk-|secret|password|access.token|api[ _-]?key", name, re.I):
            return name[0].upper() + name[1:]
    return None


def describe(action, value):
    """Use only known action names and fixed prefixes, never the argument as a row title."""
    title, app = OPS[action], APPS.get(action)
    if action in ("open_app", "launch_installed", "new_app", "new_installed", "focus_window"):
        app = source(value)
    if action in ("open_website", "new_website", "new_tab", "web_search", "new_search"):
        browser, _, url = value.partition("\n")
        app = source(browser) or app
    if action == "view_window":
        title = "Inspect visible controls" if value.startswith("Inspect") else "View active window"
    if action == "device_info":
        title = {
            "time": "Read local time",
            "battery": "Check battery",
            "storage": "Check disk space",
            "uptime": "Check system uptime",
            "inputs": "Count input devices",
        }.get(value, title)
    if action == "edit_range" and value.partition("\n")[0] in EDIT:
        title = value.partition("\n")[0]
    if action == "fill_fields" and value.startswith("Fill fields"):
        title = "Fill form fields"
    if action in ("named_control", "window_input"):
        title = INPUT.get(value.partition(" ")[0], title)
        if value.startswith("Press in order\n"):
            title = "Press button sequence"
    if action == "edit_draft":
        try:
            fields = json.loads(value)
            if fields.get("mode") == "update":
                title = "Update open draft"
            elif not FIELDS.keys() & fields.keys():
                title = "Open message editor"
        except (ValueError, AttributeError):
            pass
    return title, app


def field_mask(name, text):
    if name == "recipient":
        return "Recipient  •••@•••.•••"
    n = len(text)
    size = "1–16" if n <= 16 else "17–64" if n <= 64 else "65–256" if n <= 256 else "257+"
    return f"{FIELDS[name]}  ••••  ·  {size} characters"


def token_breakdown(data):
    """Whitelist aggregate measurements on both the journal and diagnostic boundaries."""
    if type(data) is not dict:
        return {}
    limits = {"audioIn":128000, "imageIn":128000, "audioOut":32000,
              "cachedIn":128000, "grossMicros":10000000}
    return {name:data[name] for name,limit in limits.items()
            if type(data.get(name)) is int and 0 <= data[name] <= limit}


class Events:
    """Journal event lifecycle. Never feed an observation back into action execution."""

    def reset_context(self):
        self.pending = None
        self.active_app = None
        self.connected = self.paused = False
        self.end_reason = ""
        self.window_numbers = {}
        self.editor_numbers = {}

    def event(self, ev):
        try:
            self.record(ev)
        except Exception:
            # A broken diagnostic must not stop a session or retry an input.
            self.missed = True

    def record(self, ev):
        k = ev.get("event")
        if k == "request":
            self.turn += 1
            self.asked = time.monotonic()
            self.add("Voice request", "Received", "Request")
        elif k == "audio_error":
            label = AUDIO_ERRORS.get(ev.get("code"), AUDIO_ERRORS[-1])
            self.add(label, "Failed", "Session", issue=True)
        elif k == "test_trace" and self.test and ev.get("category") in TRACE:
            text = ev.get("text", "")
            part = ev.get("part", 1)
            if not text or len(text) > 2200 or not 1 <= part <= 128:
                return
            if part > 1:
                text = f"Continued · {part}\r\n" + text
            invalid = ev["category"] == "validation"
            self.add(
                TRACE[ev["category"]],
                "Invalid request" if invalid else "Received",
                "Request",
                text=text,
                issue=invalid,
                turn=ev.get("turn") or self.turn + int(bool(ev.get("ahead"))),
            )
        elif k == "model_result":
            label = {
                "preview": "Early action check",
                "review": "Review request",
                "tool": "Plan an action",
            }.get(ev["purpose"], "Generate reply")
            self.add(
                f"{label} · {ev['used_in']:,} in / {ev['used_out']:,} out",
                "Tokens",
                "Request",
                turn=ev.get("turn"),
                meter=ev.get("meter"),
            )
        elif k == "answered":
            if ev.get("silent") and ev.get("resolution"):
                state = ev["resolution"]
                status = {"blocked": "Blocked", "declined": "Declined", "revoked": "Stopped",
                          "launched": "Launch requested"}.get(state, "Unverified")
                self.add("Task outcome unconfirmed" if state != "launched" else "Launch awaiting confirmation",
                         status, "Request", issue=state != "launched", turn=ev.get("turn"))
                return
            flags = ev.get("reply", 0)
            flags = flags if 0 < flags <= 31 and flags & 1 and not ev.get("silent") else 0
            label = (
                "Task finished silently"
                if ev.get("silent")
                else "Asked a question"
                if flags & 2
                else "Reported uncertainty"
                if flags & 4
                else "Suggested a manual step"
                if flags & 8
                else "Voice response"
            )
            self.add(
                label,
                "Completed" if ev.get("complete") else "Interrupted",
                "Request",
                flags=flags,
                turn=ev.get("turn"),
            )
        elif k == "proposal" and ev.get("action") in OPS:
            title, app = describe(ev["action"], ev.get("value", ""))
            if self.pending:
                self.outcome({"status": "unverified"})
            self.pending = dict(
                title=title, app=app, turn=self.turn, started=time.monotonic(), token=ev.get("token")
            )
            self.add(title, "Started", app=app, started=self.pending["started"])
        elif k == "approval_requested" and self.pending:
            self.add(
                "Approval requested",
                "Awaiting choice",
                app=self.pending["app"],
                started=self.pending["started"],
            )
        elif k == "outcome":
            self.outcome(ev)
        elif k == "typing":
            state = ev.get("state")
            if state in ("finished", "cancelled", "held"):
                self.add(
                    f"Typing · {ev['count']} of {ev['total']} verified",
                    {
                        "finished": "Completed",
                        "cancelled": "Cancelled",
                        "held": "Stopped at last verified character",
                    }[state],
                    issue=state == "held",
                    turn=ev["turn"],
                )
        elif k in ("routing", "skipped"):
            route = ROUTES.get(ev.get("tool"), "Windows action")
            if k == "routing":
                self.add(route + " · Check destination", "Replanning")
            else:
                status = {
                    "plan": "Invalid plan",
                    "incomplete": "Incomplete",
                    "destination": "Unclear destination",
                    "recipient": "Recipient not verified",
                    "arguments": "Invalid request",
                }.get(ev.get("reason"), "Unavailable")
                interrupted = bool(ev.get("interrupted"))
                self.add(route + " skipped", "Interrupted" if interrupted else status, issue=not interrupted)
        elif k == "recovering":
            if self.pending:
                self.outcome({"status": "cancel"})
            self.connected = False
            reason = ev.get("reason")
            self.add(
                RECOVERY.get(reason, "Connection lost"), "Reconnecting", "Session", issue=reason != "limit"
            )
        elif k == "planning":
            self.add(f"Planning · {int(ev['count'])} tasks", "In progress", "Request")
        elif k == "waiting_desktop":
            self.add(f"Waiting for typing · {int(ev['count'])} queued", "In progress", "Request")
        elif k == "planning_hint":
            label = {
                "list": "Planning tasks",
                "draft": "Preparing draft",
                "window": "Planning window action",
            }.get(ev.get("category"))
            if label:
                self.add(label, "In progress", "Request")
        elif k in ("task", "resumed_tasks"):
            resumed = k == "resumed_tasks"
            prefix = "Continuing at task" if resumed else "Task"
            self.add(
                f"{prefix} {int(ev['number'])} of {int(ev['total'])}",
                "Resumed" if resumed else "Started",
                "Request",
            )
        elif k == "checkpoint":
            blocked = bool(ev.get("blocked"))
            self.add(
                "Interrupted action · Not repeated"
                if blocked
                else f"{int(ev['remaining'])} unstarted operations saved",
                "Unverified" if blocked else "Reconnecting",
                "Request",
                issue=blocked,
            )
        elif k == "phase":
            phase = ev.get("name")
            if phase == "local":
                self.add("Mic ready · Audio held locally", "Ready", "Session")
            elif phase == "paused" and not self.paused:
                self.paused = True
                self.add("Microphone paused", "Paused", "Session")
            elif phase == "listen" and (not self.connected or self.paused):
                self.add("Microphone resumed" if self.paused else "Voice connected", "Ready", "Session")
                self.connected, self.paused = True, False
        elif k in ("draft_repair", "draft_join"):
            self.add("Correct draft plan", "Replanning", "Request")
        elif k == "editor_decision":
            status = {"answer": "Answer only", "clarify": "Clarification", "ignore": "Ignored"}.get(
                ev.get("reason"), "No decision"
            )
            self.add("Editor follow-up", status, "Request", issue=status == "No decision")
        elif k == "window_validation":
            title = VOCAB["WindowSteps"].get(ev.get("operation"), "Check window action")
            status = VOCAB["WindowIssues"].get(ev.get("issue"), "Invalid parameters")
            self.add(title, status, app=self.active_app, issue=not ev.get("retrying"))
            if ev.get("retrying"):
                self.add("Correct window action", "Replanning", app=self.active_app)
        elif k == "visual_check":
            self.add("Checked window image", "Completed", app=self.active_app)
        elif k == "browser_check":
            labels = {
                "target": ("Check window binding", "Target changed"),
                "offline": ("Chrome link unavailable", "Trying Windows"),
                "dispatch": ("Request Chrome action", "Started"),
            }
            if ev.get("reason") in labels:
                self.add(*labels[ev["reason"]], app="Chrome", issue=ev["reason"] == "target")
        elif k == "format_stage":
            stage = ev.get("stage", 0)
            if ev.get("pointer"):
                self.add("Font control pointer fallback", "In progress", app=self.active_app)
            if 1 <= stage <= len(FONT_STAGES):
                ok = stage == len(FONT_STAGES)
                self.add(
                    FONT_STAGES[stage - 1],
                    "Verified" if ok else "Unverified" if stage >= 9 else "No match",
                    verified=ok,
                    issue=not ok,
                    app=self.active_app,
                )
        elif k == "released" and ev.get("unfinished"):
            self.add(
                "Voice interrupted before final request",
                "Unconfirmed",
                "Request",
                issue=True,
                turn=self.turn + 1,
            )
        elif k == "tested":
            self.end_reason = "tested" if ev.get("blocks", 0) >= 20 and ev.get("played") == 24 else "devices"
        elif k in ("ended", "verified"):
            self.end_reason = ev.get("reason", k)

    def outcome(self, ev):
        pending, self.pending = self.pending or {}, None
        status = ev.get("status")
        if status == "completed" and ev.get("resolution") in ("observed","checking_effect","incomplete"):
            status = ev["resolution"]
        title = pending.get("title", "Action result")
        if status == "blocked" and ev.get("barrier") in BARRIERS:
            self.add(BARRIERS[ev["barrier"]], "Blocked", app=pending.get("app"),
                     turn=pending.get("turn"), started=pending.get("started"), issue=True)
        if status == "focused":
            title = (
                "Verified site account"
                if pending.get("identity_verified")
                else "Selected an existing tab"
                if "tab" in title or title == "Open website"
                else "Existing window brought forward"
            )
        self.add(
            title,
            OUTCOMES.get(status, "Unconfirmed"),
            app=pending.get("app"),
            turn=pending.get("turn"),
            started=pending.get("started"),
            fields=ev.get("fields", 0),
            controls=ev.get("controls", 0),
            picture=bool(ev.get("picture")),
            verified=bool(ev.get("checked")) or status == "focused",
            issue=status
            not in (
                "completed",
                "focused",
                "cancel",
                "checking",
                "observed",
                "checking_effect",
                "launched",
                "visual",
                "fallback",
                "ambiguous",
                "account_needed",
            ),
        )

    def finish(self, ok, stopped):
        if self.pending:
            self.event(dict(event="outcome", status="cancel" if stopped else "unverified"))
        title = (
            "Session ended"
            if stopped
            else END_REASONS.get(self.end_reason, "Session ended" if ok else "Voice worker exited")
        )
        self.add(title, "Stopped" if stopped else "Completed" if ok else "Failed", "Session", issue=not ok)
        self.pending = None

    def target(self, token, app):
        pending = self.pending
        label = display_app(app)
        if pending and pending["token"] == token and label:
            self.active_app = label
            if pending["app"] in (None, "Browser"):
                pending["app"] = self.active_app

    def decision(self, stage, detail, *, turn, window=None, editor=None, started=None, masks=None):
        """Only transient ordinals are recorded for native window and editor identities."""

        def ordinal(table, key):
            if key is None:
                return 0
            if key not in table and len(table) < 256:
                table[key] = len(table) + 1
            return table.get(key, 0)

        app = display_app(window.name) if window else None
        if self.test:
            number = ordinal(self.window_numbers, window.key if window else None)
            slot = ordinal(self.editor_numbers, (number, editor) if number and editor else None)
            text = json.dumps(
                dict(
                    stage=stage,
                    ms=round(1000 * (time.monotonic() - self.started)),
                    window=number,
                    editor=slot,
                    app=source(app),
                    detail=detail,
                ),
                separators=(",", ":"),
            )
            self.add(
                "Windows decision", "Received", "Request", text=text, app=app, turn=turn, started=started
            )
        if stage == "target lookup":
            windows = int(detail.get("windows", 0))
            accounts = int(detail["identities"])
            title = f"Checked {windows} browser window{'s' if windows != 1 else ''} · {accounts} account{'s' if accounts != 1 else ''}"
            self.add(
                title,
                "Address lookup" if detail.get("address") else "Name lookup",
                app="Browser",
                turn=turn,
                started=started,
            )
        elif stage in ("early editor result", "editor result"):
            state = detail["state"]
            early = stage == "early editor result"
            if detail.get("bound") and state != "changed":
                self.add(
                    "Verified sender and editor",
                    "Verified",
                    app=app,
                    verified=True,
                    turn=turn,
                    started=started,
                )
            access = detail.get("access")
            if access in ACCESS and (access == "expanded" or state != "ok"):
                self.add(
                    "Recipient input",
                    ACCESS[access],
                    app=app,
                    issue=access != "expanded",
                    turn=turn,
                    started=started,
                )
            for name in dict.fromkeys(detail["requested"] + detail["verified"]):
                if name not in FIELDS:
                    continue
                ok = name in detail["verified"]
                reason = {"occupied": "Existing content kept", "unreadable": ACCESS["unreadable"]}.get(
                    detail.get("fieldStates", {}).get(name)
                )
                held = not ok and (
                    reason
                    or detail.get("held")
                    or state in ("missing_editor", "existing_editor", "multiple_editors", "occupied")
                )
                self.add(
                    FIELDS[name],
                    "Verified" if ok else reason or ("Not attempted" if held else "Unconfirmed"),
                    verified=ok,
                    issue=not ok and (bool(reason) or not held),
                    app=app,
                    turn=turn,
                    started=started,
                    fields=int(ok),
                    mask=(masks or {}).get(name),
                )
            if early or state != "ok":
                self.add(
                    "Prepare draft fields"
                    if early and detail["requested"]
                    else "Prepare unsent draft"
                    if early
                    else "Check draft fields",
                    EDITOR_STATES.get(state, "Unconfirmed"),
                    app=app,
                    turn=turn,
                    started=started,
                    issue=state != "ok",
                    verified=state == "ok",
                    fields=len(detail["verified"]),
                )
        elif stage in ("browser result", "editor browser result"):
            status = detail.get("status")
            label = (
                "Verified link destination"
                if detail.get("linked") and status == "ok"
                else "WebMCP controls"
                if detail.get("via") == "webmcp"
                else "Try Windows controls"
                if status == "miss"
                else "TentaPilot for Chrome"
            )
            self.add(
                label,
                {"ok": "Local result", "miss": "No match", "blocked": "Protected"}.get(status, "Unverified"),
                app=app or "Chrome",
                turn=turn,
                started=started,
                issue=status not in ("ok", "miss"),
                controls=detail.get("controls", 0),
            )
        elif stage == "editor probe":
            state = {
                "draft": "Editor identified",
                "editor": "Editor identified",
                "multiple": "Multiple editors",
                "none": "No editor visible",
            }
            self.add(
                "Check visible editor",
                state.get(detail.get("state"), "Unconfirmed"),
                app=app,
                turn=turn,
                started=started,
            )
        elif stage == "early destination":
            self.add(
                "Brought an existing destination forward"
                if detail["focused"]
                else "Checked open destinations",
                "While listening",
                app=app,
                turn=turn,
                started=started,
            )
        elif stage == "early edit held":
            self.add("Early edit held", "Not attempted", app=app, turn=turn, started=started)
        elif stage == "early form":
            ok = detail["verified"]
            self.add(
                "Prepare form fields",
                "Verified" if ok else "Unconfirmed",
                verified=ok,
                issue=not ok,
                app=app,
                turn=turn,
                started=started,
                fields=detail["count"] if ok else 0,
            )
