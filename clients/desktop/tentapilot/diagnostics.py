"""Headless support entry points. No desktop, devices or provider activation."""

import ctypes as ct
import datetime
import json
import re
import time
import win32api
import win32event as event
from . import BRAIN, VERSION
from .storage import Journal, TICKS, summary, excerpt
from .activity_events import LABELS, STATUS, PROGRESS_LABEL, source, token_breakdown
from .chrome import sid

INSTANCE = r"Local\TentaPilot.Desktop.Bar"
SHOW = r"Local\TentaPilot.Desktop.Show"
STATES = {-2: "Unavailable", -1: "Unbound", 0: "Missing", 1: "Saved"}


def update_event():
    return "Local\\TentaPilot.Desktop.IdleExit." + sid()


def running():
    try:
        event.OpenMutex(0x100000, False, INSTANCE).Close()
        return True
    except win32api.error as e:
        return e.winerror != 2


def project(parent=None):
    try:
        dll = ct.CDLL(str(BRAIN / "desktop/freefall_desktop.dll"))
        if parent is not None:
            return dll.ff_setup(ct.c_void_p(parent))
        return STATES.get(dll.ff_project_status(), "Unavailable")
    except (OSError, AttributeError):
        return "Component" if parent is None else -1


def export(row, test):
    title = row["Title"]
    status = row["Status"]
    label = title if title in LABELS or PROGRESS_LABEL.fullmatch(title) else "Other"
    tokens = counts = None
    if status == "Tokens":
        tok = re.fullmatch(
            r"(Plan an action|Early action check|Review request|Generate reply|Early navigation check) · ([0-9,.\s]+) in / ([0-9,.\s]+) out",
            title,
        )
        if tok:
            label = tok[1]
            tokens = [int(re.sub(r"\D", "", v)) for v in tok.groups()[1:]]
    if status in ("Name lookup", "Address lookup"):
        label = "Mailbox scan"
        match = re.fullmatch(r"(?:Rechecked|Checked) (\d+) \w+ windows? · (\d+) accounts?", title)
        if match:
            counts = {"windows": int(match[1]), "identities": int(match[2])}
    kind = row["Kind"] if row["Kind"] in ("Action", "Request") else "Session"
    name = row.get("App") or ("Windows" if kind == "Action" else "TentaPilot")
    flags = row.get("ReplyFlags", 0)
    stamp = datetime.datetime.fromtimestamp((row["When"] - TICKS) / 1e7, datetime.timezone.utc)
    return dict(
        turn=row["Turn"],
        sequence=row["Sequence"],
        ms=row.get("Millis", -1),
        utc=stamp.isoformat().replace("+00:00", "Z"),
        app=source(name) or "Other",
        tokens=tokens,
        **({"meter": meter} if tokens and (meter := token_breakdown(row.get("Meter"))) else {}),
        lookup=counts,
        kind=kind.lower(),
        action=label,
        status=status if status in STATUS else "Other",
        verified=bool(row.get("Verified")),
        issue=bool(row.get("Problem")),
        fields=row.get("Fields", 0),
        controls=row.get("Controls", 0),
        picture=bool(row.get("Picture")),
        reply=summary(flags) if 0 < flags <= 31 else None,
        testText=excerpt(row) if test and row.get("TestText") and not row.get("Masked") else None,
    )


def command(args, edition):
    if args[:1] == ["--device-info"]:
        from .host_facts import report

        return report(args[1:])
    if args == ["--project-status"] and edition == "project":
        state = project()
        print(json.dumps(dict(projectSetup=state)))
        return int(state not in ("Saved", "Missing"))
    if args == ["--self-test"]:
        from .transactions import self_test
        from .offscreen import check

        ok = self_test() and check()
        print(json.dumps(dict(selfTest=ok)))
        return int(not ok)
    if args == ["--prepare-update"]:
        if not running():
            return 0
        try:
            signal = event.OpenEvent(2, False, update_event())
            event.SetEvent(signal)
        except win32api.error:
            return 3
        for _ in range(60):
            if not running():
                return 0
            time.sleep(0.1)
        return 3
    if args[0] not in ("--diagnostics", "--test-diagnostics") or len(args) > 2:
        return 2
    if len(args) == 2 and not re.fullmatch("[1-9][0-9]{0,9}", args[1]):
        return 2
    log = Journal()
    test = args[0] == "--test-diagnostics"
    if test and not log.test:
        return 2
    selected = int(args[1]) if len(args) > 1 else log.session
    rows = [r for r in log.rows if r["Session"] == selected]
    started = any(r["Kind"] == "Session" and r["Status"] == "Started" for r in rows)
    print(
        json.dumps(
            dict(
                version=VERSION,
                running=running(),
                session=selected,
                masked=log.masked,
                detailed=log.test,
                traceVersion=2,
                readError=log.error,
                historyLimit=log.limit,
                retainedEvents=len(rows),
                oldestSession=log.rows[-1]["Session"] if log.rows else None,
                truncated=log.error or (not started and (bool(rows) or 0 < selected < log.session)),
                sessionStartRecorded=started,
                events=[export(r, test and log.test) for r in reversed(rows)],
            )
        )
    )
    return int(log.error)
