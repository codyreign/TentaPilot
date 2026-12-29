"""Two-phase, foreground-only Chrome extension transport. No listening socket."""

import base64
from contextlib import closing
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import struct
import sys
import threading
import time
import uuid
import winreg
import win32api
import win32file
import win32pipe
import win32security as security
from . import BRAIN

HOST = "TentaPilot.ChromeHost.exe"
NAME = "com.tentapilot.chrome"
ORIGIN = "chrome-extension://oegfiocpljajpefagnkceefchgoilppj/"
REGISTRY = "Software\\Google\\Chrome\\NativeMessagingHosts\\" + NAME
FOLDER = BRAIN / "companion"
LIMIT = 65536
kernel = ct.WinDLL("kernel32", use_last_error=True)


def sid():
    with closing(security.OpenProcessToken(win32api.GetCurrentProcess(), 8)) as token:
        return security.ConvertSidToStringSid(security.GetTokenInformation(token, security.TokenUser)[0])


def session(pid):
    n = ct.c_ulong()
    if not kernel.ProcessIdToSessionId(pid, ct.byref(n)):
        raise OSError
    return n.value


def pipe_name(folder):
    key = f"{str(folder.resolve()).upper()}|{sid()}|{session(os.getpid())}"
    return r"\\.\pipe\TentaPilot.Chrome.v2." + hashlib.sha256(key.encode()).hexdigest()[:32].upper()


def peer(handle, expected, server):
    get_pid = kernel.GetNamedPipeClientProcessId if server else kernel.GetNamedPipeServerProcessId
    pid = ct.c_ulong()
    if not get_pid(ct.c_void_p(int(handle)), ct.byref(pid)):
        raise OSError
    if session(pid.value) != session(os.getpid()):
        raise OSError
    proc = win32api.OpenProcess(0x101000, False, pid.value)
    buf = ct.create_unicode_buffer(32768)
    size = ct.c_ulong(len(buf))
    h = ct.c_void_p(int(proc))
    if (
        not kernel.QueryFullProcessImageNameW(h, 0, buf, ct.byref(size))
        or Path(buf.value) != expected.resolve()
        or kernel.WaitForSingleObject(h, 0) != 258
    ):
        raise OSError
    return proc


def encode(obj):
    data = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if not 0 < len(data) <= LIMIT:
        raise ValueError
    return data


def payload(obj):
    return base64.b64encode(encode(obj)).decode("ascii")


def inspection(data):
    """Only an actual read can be retried after a failed page focus check."""
    try:
        step = json.loads(base64.b64decode(data, validate=True))
        return type(step) is dict and step.get("op") == "inspect" and not set(step) - {"op", "text"}
    except (ValueError, TypeError):
        return False


def read_packet(data):
    packet = json.loads(data.decode("utf-8"))
    if type(packet) is not dict or type(packet.get("v")) is not int or packet["v"] != 1:
        raise ValueError
    return packet


def read_host(stream):
    def read_exact(count):
        data = bytearray()
        while len(data) < count:
            chunk = stream.read(count - len(data))
            if not chunk:
                raise EOFError
            data.extend(chunk)
        return data

    (size,) = struct.unpack("<I", read_exact(4))
    if not 0 < size <= LIMIT:
        raise ValueError
    return read_packet(read_exact(size))


def send_host(packet):
    data = encode(packet)
    sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
    sys.stdout.buffer.flush()


class Pipe:
    def __init__(self, handle):
        self.handle = handle
        self.buffer = bytearray()

    def write(self, obj):
        data = encode(obj) + b"\n"
        if win32file.WriteFile(self.handle, data)[1] != len(data):
            raise OSError

    def read(self, timeout, valid=lambda: True):
        deadline = time.monotonic() + timeout
        while valid() and time.monotonic() < deadline:
            if b"\n" in self.buffer:
                raw, _, self.buffer = self.buffer.partition(b"\n")
                return json.loads(raw.decode("utf-8"))
            available = win32pipe.PeekNamedPipe(self.handle, 0)[1]
            if not available:
                time.sleep(0.004)
                continue
            self.buffer.extend(win32file.ReadFile(self.handle, min(available, LIMIT))[1])
            if len(self.buffer) > LIMIT:
                raise ValueError
        raise TimeoutError


def exchange(pipe, replies):
    request = pipe.read(2)
    if request.get("v") != 1:
        raise ValueError
    if request.get("kind") == "disable":
        send_host({"v": 1, "kind": "disabled"})
        pipe.write("disabled")
        return False
    token = request.get("id")
    if not re.fullmatch("[0-9a-f]{32}", token or ""):
        raise ValueError
    finished = False
    deadline = time.monotonic() + 6.3
    try:
        for stage in ("prepare", "act"):
            if request.get("v") != 1 or request.get("id") != token or request.get("kind") != stage:
                raise ValueError
            send_host(request)
            while time.monotonic() < deadline:
                if win32pipe.PeekNamedPipe(pipe.handle, 0)[1]:
                    raise OSError
                try:
                    message = replies.get(timeout=0.012)
                except queue.Empty:
                    continue
                if message.get("id") == token:
                    break
            else:
                raise TimeoutError
            if message.get("kind") != stage or type(message.get("result")) is not dict:
                raise ValueError
            result = message["result"]
            pipe.write(result)
            if stage == "act" or result.get("status") != "ready":
                finished = True
                break
            request = pipe.read(2.2)
        return True
    finally:
        if not finished:
            send_host(dict(v=1, kind="cancel", id=token))


def native(args, folder, distribution):
    origin = ORIGIN if distribution == "preview" else "chrome-extension://" + distribution + "/"
    if not args or args[0] != origin or not sys.stdin or not sys.stdout:
        return 2
    app = folder.parent.parent / "TentaPilot.exe"
    if not app.is_file():
        return 2
    replies = queue.Queue(8)

    def receive():
        try:
            # The native host can be disabled while Chrome still holds stdin.
            # Do not leave a BufferedReader lock held at interpreter shutdown.
            with os.fdopen(sys.stdin.fileno(), "rb", buffering=0, closefd=False) as stream:
                while True:
                    replies.put(read_host(stream), timeout=3)
        except Exception:
            os._exit(0)

    threading.Thread(target=receive, daemon=True).start()
    hello = replies.get(timeout=5)
    if hello.get("kind") != "hello" or hello.get("revision") != 2:
        return 2
    attrs = security.SECURITY_ATTRIBUTES()
    attrs.SECURITY_DESCRIPTOR = security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(D;;GA;;;NU)(A;;GA;;;{sid()})", 1
    )
    online = False
    while True:
        with closing(
            win32pipe.CreateNamedPipe(pipe_name(folder), 3 | 0x80000, 8, 1, LIMIT, LIMIT, 0, attrs)
        ) as h:
            if not online:
                send_host(dict(v=1, kind="online"))
                online = True
            try:
                try:
                    win32pipe.ConnectNamedPipe(h, None)
                except win32api.error as err:
                    if err.winerror != 535:
                        raise
                with closing(peer(h, app, True)):
                    if not exchange(Pipe(h), replies):
                        return 0
            except (win32api.error, OSError, ValueError, TypeError, KeyError):
                continue


def supported(probe, step):
    if step.get("op") in ("page_images","image_bytes"):
        return probe.get("pageImages")==1
    if "item" in step and "text" in step and probe.get("itemPhrase") != 1:
        return False
    needs = {"unit": "patternEdit", "insert_item": "insertItem", "item": "itemEdit", "binding": "fieldRef"}
    if {"line", "paragraph", "word"} & step.keys() and probe.get("scopedEdit") != 1:
        return False
    if step.get("op") == "contact" and probe.get("contactMatch") != 1:
        return False
    if "alternative" in step and probe.get("selectorOptions") != 1:
        return False
    if "preserveFocus" in step and probe.get("preserveFocus") != 1:
        return False
    if step.get("op") == "field_state" and probe.get("fieldState") != 1:
        return False
    if any("binding" in row for row in step.get("fields", [])) and probe.get("fieldRef") != 1:
        return False
    return all(key not in step or probe.get(cap) == 1 for key, cap in needs.items())


def receipt(result):
    status = result.get("status")
    if status == "uncertain" and result.get("phase") in ("document", "replaced", "focus", "hidden", "value"):
        return {"status": "uncertain", "phase": result["phase"]}
    if status in ("blocked", "miss"):
        return {"status": status}
    if (
        status != "ok"
        or type(result.get("code")) is not int
        or not 1 <= result["code"] <= 100
        or type(result.get("rows")) is not list
        or len(result["rows"]) > 24
    ):
        return {"status": "uncertain"}
    safe = dict(
        status="ok",
        code=result["code"],
        rows=result["rows"],
        via="webmcp" if result.get("via") == "webmcp" else "companion",
        pendingChoice=result.get("pendingChoice") is True,
    )
    if result.get("dialog") is True:
        safe["dialog"] = True
        context = result.get("context")
        if type(context) is str and 0 < len(context) <= 200 and context.isprintable():
            safe["context"] = context
        if result.get("noInput") is True:
            safe["noInput"] = True
    if "fieldState" in result:
        state = result["fieldState"]
        if state not in ("blank", "decorated", "matches", "occupied", "protected"):
            return {"status": "uncertain"}
        safe.update(fieldState=state, rows=[])
    return safe if len(payload(safe)) <= 30000 else {"status": "uncertain"}


def request(pipe, address, caption, body, valid, receipt_valid=None):
    issued = False
    try:
        step = json.loads(base64.b64decode(body, validate=True))
        if not valid() or len(body) > 20000:
            return {"status": "blocked"}
        token = uuid.uuid4().hex
        pipe.write(dict(v=1, kind="prepare", id=token, address=address, caption=caption))
        probe = pipe.read(1.6, valid)
        if probe.get("status") == "miss":
            return {"status": "miss"}
        if probe.get("status") != "ready" or not valid():
            return {"status": "blocked"}
        if not supported(probe, step):
            return {"status": "miss"}
        issued = True
        pipe.write(dict(v=1, kind="act", id=token, payload=body))
        # A successful selection may replace its input or move focus. Keep
        # cancellation and the foreground guard, not a stale control handle.
        current = receipt_valid or valid
        result = pipe.read(5.6, current)
        if current():
            if step.get("op") in ("page_images","image_bytes") and isinstance(result,dict):
                return result
            return receipt(result)
        if step.get("op") == "contact":
            return {"status": "uncertain", "phase": "binding"}
    except Exception:
        if issued and step.get("op") == "contact":
            return {"status": "uncertain", "phase": "transport"}
    # Losing the pipe after commit never authorizes another input path.
    return {"status": "uncertain" if issued else "blocked"}


class Link:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.name = pipe_name(FOLDER)
        self.lock = threading.Lock()
        self.update = ""

    @property
    def registered(self):
        if not self.enabled:
            return False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY) as k:
                if Path(winreg.QueryValueEx(k, None)[0]) != FOLDER / (NAME + ".json"):
                    return False
            return True
        except OSError:
            return False

    @property
    def ready(self):
        if not self.registered:
            return False
        try:
            win32pipe.WaitNamedPipe(self.name, 1)
            return True
        except (win32api.error, OSError):
            return False

    def open(self):
        # Between two adjacent field requests the host can be replacing
        # its sole pipe instance. Only retry a connection before any write.
        end = time.monotonic() + 0.16
        while True:
            try:
                win32pipe.WaitNamedPipe(self.name, max(1, int((end - time.monotonic()) * 1000)))
                return win32file.CreateFile(self.name, 0xC0000000, 0, None, 3, 0x110000, None)
            except win32api.error as err:
                if err.winerror not in (2, 231, 233) or time.monotonic() >= end:
                    raise
                time.sleep(0.004)

    def probe(self, disconnect=False):
        if not self.ready or not self.lock.acquire(False):
            return
        try:
            version = json.loads((FOLDER / "extension/manifest.json").read_bytes())["version"]
            with closing(self.open()) as h, closing(peer(h, FOLDER / HOST, False)):
                pipe = Pipe(h)
                if disconnect:
                    pipe.write(dict(v=1, kind="disable"))
                    pipe.read(0.5)
                else:
                    pipe.write(
                        dict(
                            v=1,
                            kind="prepare",
                            id=uuid.uuid4().hex,
                            address="about:blank",
                            caption="",
                            companionVersion=version,
                        )
                    )
                    answer = pipe.read(1.2)
                    if answer.get("status") == "version":
                        self.update = "current" if answer["version"] == version else "updating"
                    elif answer.get("status") == "miss":
                        self.update = "legacy"
        except Exception:
            self.update = ""
        finally:
            self.lock.release()

    def act(self, address, caption, body, valid, receipt_valid=None):
        if not address or not self.registered:
            return {"status": "miss"}
        # Link.ready is a UI snapshot. A probe or an earlier operation can
        # briefly occupy the only pipe. Re-check focus after acquiring it.
        if not self.lock.acquire(timeout=0.16):
            return {"status": "blocked"}
        try:
            try:
                handle = self.open()
            except win32api.error as exc:
                return {"status": "miss" if exc.winerror == 2 else "blocked"}
            with closing(handle) as h, closing(peer(h, FOLDER / HOST, False)):
                return request(
                    Pipe(h),
                    address,
                    caption,
                    body,
                    lambda: self.enabled and valid(),
                    (lambda: self.enabled and receipt_valid()) if receipt_valid else None,
                )
        except Exception:
            return {"status": "blocked"}
        finally:
            self.lock.release()
