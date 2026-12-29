"""Local preferences and the existing v1 paged activity format."""

from concurrent.futures import ThreadPoolExecutor
import base64
import json
import re
import threading
import time
import uuid

from . import STATE

from .activity_events import Events, display_app, token_breakdown
from .activity_events import VOCAB as VOCAB, OPS as OPS, TRACE as TRACE


SENSITIVE = re.compile(
    r"sk-[a-z0-9_-]{8,}|bearer\s+\S+|password|passcode|private key|api[ _-]?key|authorization|access.token|client.secret|-----BEGIN",
    re.I,
)
TICKS = 621355968000000000
BLOCK = 500
DEFAULT_HISTORY = 25000
FILE = "activity-v1.json"
MAX = 50000


def load(path, default=""):
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return default


def store(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(value, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def personal_store(root=STATE):
    from freefall.live.recall import Library

    def seal(data):
        import win32crypt

        return win32crypt.CryptProtectData(data, "TentaPilot", b"personal memory v1", None, None, 1)

    def unseal(data):
        import win32crypt

        return win32crypt.CryptUnprotectData(data, b"personal memory v1", None, None, 1)[1]

    return Library(root / "memory-v1.sqlite", seal, unseal)


def action_store(root=STATE):
    """Small authenticated status record separate from log text and project files."""
    import win32crypt
    from freefall.live.planner import ActionJournal

    path=root / "action-progress-v1.dat"
    purpose=b"TentaPilot action progress v1"
    def read():
        if not path.exists():return None
        if path.stat().st_size>16384:raise ValueError("Invalid checkpoint")
        data=base64.b64decode(load(path),validate=True)
        return json.loads(win32crypt.CryptUnprotectData(data,purpose,None,None,1)[1])
    def write(record):
        raw=json.dumps(record,separators=(",",":")).encode()
        data=win32crypt.CryptProtectData(raw,"TentaPilot",purpose,None,None,1)
        store(path,base64.b64encode(data).decode("ascii"))
    return ActionJournal(read,write)


def project_store(roots, root=STATE):
    """Keep durable plans independent of the activity log and its detail level."""
    import win32crypt
    from freefall.live.workspace import Projects

    file = root / "projects-v1.dat"
    purpose = b"TentaPilot workspace v1"

    def read():
        if not file.exists():
            return []
        cipher = base64.b64decode(load(file), validate=True)
        return json.loads(win32crypt.CryptUnprotectData(cipher, purpose, None, None, 1)[1])

    def write(records):
        raw = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()
        cipher = win32crypt.CryptProtectData(raw, "TentaPilot", purpose, None, None, 1)
        store(file, base64.b64encode(cipher).decode())

    return Projects(roots, read, write)


def flag(path, opt_in=False):
    try:
        val = load(path, "off")
        return val == "on" if opt_in else val != "off"
    except (OSError, UnicodeError):
        return not opt_in


def summary(flags):
    choices = ("Question", "Uncertainty", "Manual step suggested", "Message or draft")
    return " · ".join(label for i, label in enumerate(choices, 1) if flags & (1 << i)) or "Voice response"


def entropy(test):
    return b"TentaPilot.Activity.Test.v1" if test else b"TentaPilot.Activity.Reply.v1"


def excerpt(row):
    if not row.get("TestText") and not row.get("Masked"):
        return ""
    try:
        pending = row.get("_seal")
        if pending:
            return pending
        if not row.get("ProtectedReply"):
            return ""
        import win32crypt

        cipher = base64.b64decode(row["ProtectedReply"], validate=True)
        return win32crypt.CryptUnprotectData(cipher, entropy(row.get("TestText")), None, None, 1)[1].decode()
    except Exception:
        return "Detail unavailable for this Windows user."


class Journal(Events):
    def __init__(self, root=STATE):
        self.root = root
        self.rows = []
        self.blocks = {}
        self.error = self.missed = self.purge = self.clearing = False
        self.reset_context()
        self.session = self.turn = self.sequence = self.rev = 0
        self.limit = DEFAULT_HISTORY
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="activity")
        self.queued = False
        self.gate = threading.Lock()
        self.started = self.asked = time.monotonic()
        self.test = flag(root / (FILE + ".test-text"), True)
        self.masked = not self.test and flag(root / (FILE + ".masked"), True)
        try:
            # The v1 writer persisted even the untouched 500-event default.
            # A v2 selection (including 500) always wins on subsequent starts.
            n = load(root / (FILE + ".limit-v2"))
            if not n:
                legacy = load(root / (FILE + ".limit"))
                n = legacy if legacy != str(BLOCK) else ""
            if n.isdecimal() and 1 <= int(n) <= MAX:
                self.limit = int(n)
            head = root / FILE
            if not head.exists():
                self.error = any(self._pages())
                return
            pages = sorted(self._pages(), reverse=True)
            for path in [head, *pages[: MAX // BLOCK + 1]]:
                if len(self.rows) >= self.limit:
                    self.blocks[path] = None
                    continue
                if path.stat().st_size > 5000000:
                    raise ValueError
                data = json.loads(path.read_bytes())
                for i, r in enumerate(data[:BLOCK]):
                    r["Sequence"] = r.get("Sequence") or len(data) - i
                    if not (
                        0 < r["Sequence"] < 10**15
                        and 1 <= r["Session"] <= 2147483647
                        and 0 <= r["Turn"] <= 10000
                        and 0 <= r["When"] <= 3155378975999999999
                        and len(r["Title"]) <= 72
                        and len(r["Status"]) <= 32
                        and len(r["Kind"]) <= 16
                    ):
                        raise ValueError
                    if len(self.rows) < self.limit and (
                        not self.rows or r["Sequence"] < self.rows[-1]["Sequence"]
                    ):
                        self.rows.append(r)
                        self.session = max(self.session, r["Session"])
                        self.sequence = max(self.sequence, r["Sequence"])
                self.blocks[path] = self.bounds(data)
        except Exception:
            # Leave damaged journals untouched.
            self.error = True

    @property
    def mode(self):
        return "test" if self.test else "masked" if self.masked else "actions"

    def visible_text(self, row):
        if row.get("TestText"):
            return excerpt(row) if self.test and not row.get("Masked") else ""
        return excerpt(row) if self.masked and row.get("Masked") else ""

    def snapshot(self):
        with self.gate:
            return self.rev, self.rows.copy()

    def _pages(self):
        for path in self.root.glob(FILE + ".*.page"):
            if re.fullmatch(re.escape(FILE) + r"\.\d{16}\.page", path.name):
                yield path

    @staticmethod
    def bounds(rows):
        return (rows[0]["Sequence"], rows[-1]["Sequence"]) if rows else None

    def _save(self):
        while True:
            with self.gate:
                rows = self.rows.copy()
                rev, limit = self.rev, self.limit
                purge, self.purge = self.purge, False
            try:
                if purge:
                    # Serialized behind any in-flight save. Remove ONLY this
                    # journal, including pages orphaned by a failed save.
                    for path in [*self._pages(), self.root / FILE]:
                        path.unlink(missing_ok=True)
                    self.blocks.clear()
                keep = {}
                end = len(rows)
                while end:
                    last = rows[end - 1]["Sequence"]
                    group = (last - 1) // BLOCK
                    # Skip whole immutable pages. A selective clear can leave gaps.
                    first = max(0, end - ((group + 1) * BLOCK - last + 1))
                    while first < end - 1 and rows[first]["Sequence"] > (group + 1) * BLOCK:
                        first += 1
                    part = rows[first:end]
                    where = self.root / (FILE + (f".{group:016}.page" if first else ""))
                    keep[where] = self.bounds(part)
                    if self.blocks.get(where) != keep[where]:
                        for row in part:
                            data = row.get("_seal")
                            if data:
                                import win32crypt

                                cipher = win32crypt.CryptProtectData(
                                    data.encode(), None, entropy(row["TestText"]), None, None, 1
                                )
                                row["ProtectedReply"] = base64.b64encode(cipher).decode("ascii")
                                row.pop("_seal", None)
                        store(where, json.dumps(part, ensure_ascii=False))
                    end = first
                for path in self.blocks.keys() - keep.keys():
                    path.unlink(missing_ok=True)
                self.blocks = keep
                if load(self.root / (FILE + ".limit-v2")) != str(limit):
                    store(self.root / (FILE + ".limit-v2"), str(limit))
            except Exception:
                with self.gate:
                    if self.purge:
                        continue
                    self.error = True
                    self.clearing = self.queued = False
                    self.rev += 1
                    return
            with self.gate:
                finished = self.rev == rev
                if purge and not self.purge:
                    self.clearing = False
                    self.rev += 1
                if finished:
                    self.queued = False
                    return

    def _changed(self):
        self.rev += 1
        if not self.queued and not self.error:
            self.queued = True
            self.pool.submit(self._save)

    def set_detail(self, detail):
        if detail not in ("actions", "masked", "test"):
            raise ValueError
        # Disable the old mode first. A write failure must not enable more detail.
        for enable in (False, True):
            for mode, extension in (("test", ".test-text"), ("masked", ".masked")):
                if (mode == detail) == enable:
                    store(self.root / (FILE + extension), "on" if enable else "off")
                    with self.gate:
                        setattr(self, mode, enable)
                        self.rev += 1

    def set_limit(self, limit, confirmed=0):
        if not 1 <= limit <= MAX:
            raise ValueError
        with self.gate:
            if self.error or max(0, len(self.rows) - limit) != confirmed:
                return False
            self.limit = limit
            del self.rows[limit:]
            self._changed()
            return True

    def settings(self, detail, limit):
        if not 1 <= limit <= MAX:
            raise ValueError
        self.set_detail(detail)
        return self.set_limit(limit)

    def clear(self, through=None):
        with self.gate:
            # The confirmation covers a snapshot. Keep anything recorded while
            # it was open, even in the middle of a live request.
            if through is None:
                self.rows.clear()
            else:
                self.rows[:] = [r for r in self.rows if r["Sequence"] > through]
            self.error = self.missed = False
            self.purge = self.clearing = True
            self._changed()

    def close(self):
        self.pool.shutdown()

    def begin(self, mode):
        self.reset_context()
        self.session += 1
        self.turn = 0
        self.started = self.asked = time.monotonic()
        self.add(
            {"actions": "Voice and desktop control", "verify": "Balance check", "devices": "Device check"}.get(
                mode, "Voice only"
            ),
            "Started",
            "Session",
        )

    def add(
        self,
        title,
        status,
        kind="Action",
        *,
        app=None,
        issue=False,
        verified=False,
        text=None,
        flags=0,
        turn=0,
        fields=0,
        controls=0,
        picture=False,
        started=None,
        mask=None,
        meter=None,
    ):
        detailed = bool(text and self.test)
        masked = bool((flags or mask) and self.masked and not detailed)
        if detailed:
            if SENSITIVE.search(text):
                text = "[Sensitive entry withheld]"
            text = text[:2200].encode()[:4500].decode(errors="ignore")
        elif masked:
            text = mask or summary(flags) + "\r\nReply  ••••"
        else:
            text = None
        with self.gate:
            if detailed and not self.test or masked and not self.masked:
                return
            self.sequence += 1
            now = time.monotonic()
            if started is None:
                started = (
                    self.started
                    if kind == "Session"
                    else self.asked
                    if not turn or turn == self.turn
                    else None
                )
            row = dict(
                When=TICKS + time.time_ns() // 100,
                Session=self.session,
                Sequence=self.sequence,
                Turn=0 if kind == "Session" else turn or self.turn,
                Kind=kind,
                Title=title[:72],
                Status=status[:32],
                App=display_app(app),
                Problem=issue,
                Millis=max(0, int((now - started) * 1000)) if started is not None else -1,
                Verified=verified,
                Fields=fields,
                Controls=controls,
                Picture=bool(picture),
                TestText=detailed,
                Masked=masked,
                ProtectedReply=None,
                ReplyFlags=flags,
            )
            if status == "Tokens" and (usage := token_breakdown(meter)):
                row["Meter"] = usage
            if text:
                row["_seal"] = text
            self.rows.insert(0, row)
            del self.rows[self.limit :]
            self._changed()
