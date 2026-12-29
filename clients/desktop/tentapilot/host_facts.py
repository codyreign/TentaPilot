"""Read-only local observations shared by the desktop and command line.

The wire format contains measurements only. No executable, path or shell
expression is accepted from a planner. This module also runs by itself.
"""

import datetime
import json
import os
from pathlib import Path
import shutil
import sys

READINGS = ("time", "storage", "uptime", "inputs")


def _inputs():
    """Enumerate input endpoints only. No device names, IDs or input stream."""
    if sys.platform != "win32":
        raise OSError("Input inventory unavailable")
    import ctypes as ct

    class Endpoint(ct.Structure):
        _fields_ = [("handle", ct.c_void_p), ("kind", ct.c_uint)]

    enumerate_devices = ct.WinDLL("user32").GetRawInputDeviceList
    count = ct.c_uint()
    for _ in range(2):
        if enumerate_devices(None, ct.byref(count), ct.sizeof(Endpoint)) != 0 or count.value > 4096:
            break
        rows = (Endpoint * count.value)()
        n = enumerate_devices(rows, ct.byref(count), ct.sizeof(Endpoint))
        if 0 <= n <= len(rows):
            kinds = [item.kind for item in rows[:n]]
            return f"fact inputs {kinds.count(1)} {kinds.count(0)} {kinds.count(2)}"
    raise OSError("Input devices changed")


def _uptime():
    if sys.platform == "win32":
        import ctypes

        ticks = ctypes.WinDLL("kernel32").GetTickCount64
        ticks.restype = ctypes.c_uint64
        return ticks() // 1000
    if sys.platform.startswith("linux"):
        return int(float(Path("/proc/uptime").read_text("ascii").split()[0]))
    raise OSError("Unsupported clock")


def measure(key):
    if key == "time":
        return datetime.datetime.now().strftime("fact time %H%M%S")
    try:
        if key == "inputs":
            return _inputs()
        if key == "storage":
            root = os.environ.get("SystemRoot") if os.name == "nt" else "/"
            if root:
                disk = shutil.disk_usage(root)
                if 0 <= disk.free <= disk.total:
                    return f"fact storage {disk.free} {disk.total}"
        if key == "uptime":
            return f"fact uptime {_uptime()}"
    except (OSError, ValueError, IndexError, OverflowError):
        pass
    return "fact unknown"


def recent_events(request, valid):
    """Read aggregate event metadata only. No free-form XPath or message bodies."""
    import ctypes as ct
    from ctypes import wintypes as wt
    from collections import Counter
    import re
    from xml.etree import ElementTree as xml

    channel = request["channel"]
    hours = request["hours"]
    severity = request["severity"]
    event_id = request.get("event_id")
    if (
        sys.platform != "win32"
        or channel not in ("System", "Application")
        or type(hours) is not int
        or not 1 <= hours <= 168
        or severity not in ("error", "warning", "critical")
        or event_id is not None
        and (type(event_id) is not int or not 0 <= event_id <= 65535)
    ):
        raise ValueError
    level = {"critical": 1, "error": 2, "warning": 3}[severity]
    where = f"Level >= 1 and Level <= {level} and TimeCreated[timediff(@SystemTime) <= {hours * 3600000}]"
    if event_id is not None:
        where += f" and EventID={event_id}"
    api = ct.WinDLL("wevtapi.dll", use_last_error=True)
    handle = wt.HANDLE
    dword = wt.DWORD
    number = ct.POINTER(dword)
    api.EvtQuery.argtypes = [handle, wt.LPCWSTR, wt.LPCWSTR, dword]
    api.EvtQuery.restype = handle
    api.EvtNext.argtypes = [handle, dword, ct.POINTER(handle), dword, dword, number]
    api.EvtRender.argtypes = [handle, handle, dword, dword, wt.LPVOID, number, number]
    api.EvtClose.argtypes = [handle]
    stream = api.EvtQuery(None, channel, f"*[System[{where}]]", 0x201)
    if not stream:
        raise ct.WinError(ct.get_last_error())
    counts = Counter()
    latest = {}
    seen = 0
    try:
        while valid():
            event, returned = handle(), dword()
            if not api.EvtNext(stream, 1, ct.byref(event), 500, 0, ct.byref(returned)):
                if ct.get_last_error() == 259:
                    break
                raise ct.WinError(ct.get_last_error())
            try:
                if seen == 256:
                    seen += 1
                    break
                size, props = dword(), dword()
                api.EvtRender(None, event, 1, 0, None, ct.byref(size), ct.byref(props))
                if not 0 < size.value <= 1024 * 1024:
                    raise OSError
                buf = ct.create_unicode_buffer(size.value // 2 + 1)
                if not api.EvtRender(None, event, 1, ct.sizeof(buf), buf, ct.byref(size), ct.byref(props)):
                    raise ct.WinError(ct.get_last_error())
                fields = xml.fromstring(buf.value).find("{*}System")
                source = fields.find("{*}Provider").get("Name", "")
                if not re.fullmatch(r"[a-zA-Z0-9 ._()-]{1,80}", source):
                    source = "other"
                key = (source, int(fields.findtext("{*}EventID")), int(fields.findtext("{*}Level")))
                counts[key] += 1
                latest.setdefault(key, fields.find("{*}TimeCreated").get("SystemTime", "")[:19])
                seen += 1
            finally:
                api.EvtClose(event)
    finally:
        api.EvtClose(stream)
    if not valid():
        raise InterruptedError
    return dict(
        **request,
        including_higher=True,
        sampled=min(seen, 256),
        truncated=seen > 256,
        groups=len(counts),
        top=[
            dict(source=k[0], id=k[1], level=k[2], count=n, latest_utc=latest[k])
            for k, n in counts.most_common(8)
        ],
    )


def report(keys):
    if not keys or len(keys) != len(set(keys)) or not set(keys).issubset(READINGS):
        return 2
    observations = [measure(key) for key in keys]
    print(json.dumps(dict(zip(keys, observations)), separators=(",", ":")))
    return int("fact unknown" in observations)


if __name__ == "__main__":
    raise SystemExit(report(sys.argv[1:]))
