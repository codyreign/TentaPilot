"""One-way shadow comparison of already delivered, replayable tool observations.

No code path from the optimizer can select a tool, alter a provider event, or
supply an action result. The host retains each original until comparison ends.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

# Optional local distribution, built from context-optimizer a289e3a24748.
ENGINE_SHA256 = "7550bac1610f9bfe47a789c928194054259a3ff990cdde57cde418399ba86ff3"
LIMIT = 32768
MAX_ROWS = 6


def engine_path():
    return Path(__file__).resolve().parents[5] / "desktop" / "context-optimizer.exe"


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def run_local(program, mode, data):
    if (mode not in ("preview-delta", "restore") or program.is_symlink()
            or program.stat().st_size > 4_000_000
            or hashlib.sha256(program.read_bytes()).hexdigest() != ENGINE_SHA256):
        raise ValueError("unverified preview helper")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    response = subprocess.run([str(program), mode], input=encode(data), stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=2, env=env, check=True,
                              cwd=program.parent, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if len(response.stdout) > 2_000_000:
        raise ValueError("oversized preview")
    return json.loads(response.stdout)


def compare(messages, invoke, valid):
    """Require exact reconstruction, including source, order and call linkage."""
    original = {"messages": list(messages)}
    before = encode(original)
    ids = [m["id"] for m in messages]
    if len(ids) != len(set(ids)) or len(set(m["tool_call_id"] for m in messages)) != len(ids):
        raise ValueError("ambiguous linkage")
    if not valid():
        return
    result = invoke("preview-delta", {"request": original, "replayable_ids": ids})
    references = result["references"]
    candidate = result["request"]
    if references:
        if not valid():
            return
        restored = invoke("restore", {"request": candidate, "references": references})["request"]
        if encode(restored) != before:
            raise ValueError("inexact restore")
    elif encode(candidate) != before:
        raise ValueError("unlinked changes")
    after = encode(candidate)
    return dict(state="restored" if references else "unchanged", observations=len(ids),
                references=len(references), original_bytes=len(before), candidate_bytes=len(after),
                provider_changes=0)


class Shadow:
    """Bounded per-conversation window. Metrics are bytes, never billed tokens."""

    def __init__(self, invoke, valid, report):
        self.invoke, self.valid, self.report = invoke, valid, report
        self.rows = deque(maxlen=MAX_ROWS)
        self.sequence = 0
        self.busy = threading.Lock()
        self.closed = threading.Event()
        self.generation = 0
        self.scope = None

    @classmethod
    def packaged(cls, valid, report):
        if sys.platform != "win32":
            return None
        program = engine_path()
        if not program.is_file():
            return None
        return cls(lambda mode, data: run_local(program, mode, data), valid, report)

    def reset(self):
        self.generation += 1
        self.scope = None
        self.rows.clear()

    def close(self):
        self.closed.set()
        self.reset()

    def delivered(self, operation, call, payload, scope):
        # Record on the event-loop thread after send succeeds. Never observe
        # audio, images, user instructions, writes or their receipts.
        if self.closed.is_set() or not self.valid():
            self.reset()
            return
        if (operation not in ("inspect", "desktop_apps") or scope is None
                or not isinstance(call, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", call)
                or not isinstance(payload, str) or not 0 < len(payload) <= LIMIT):
            self.reset()
            return
        try:
            obj = json.loads(payload)
            if (type(obj) is not dict or obj.get("result") != "completed"
                    or set(obj) - {"result", "controls", "evidence", "coverage", "access", "allowed", "experience",
                                   "match", "help", "apps", "task", "total_tasks", "completed_tasks"}
                    or not (obj.get("controls") if operation == "inspect" else obj.get("apps"))
                    or any(not isinstance(row, dict) or set(row) - {"label", "kind", "ref", "in", "group",
                            "selected", "expanded", "on", "state", "focused", "empty", "picker", "min", "max"}
                            for row in obj.get("controls", ()))
                    or re.search(r"(?i)@|://|\\{2}|sk-|bearer |secret|password|passcode|token|credit card", payload)):
                self.reset()
                return
            if self.scope != (operation, scope) or any(m["tool_call_id"] == call for m in self.rows):
                self.reset()
            self.scope = operation, scope
            self.sequence += 1
            self.rows.append(dict(id="obs" + str(self.sequence), role="tool", tool_call_id=call,
                                  source=operation + str(self.generation), protected=False, content=payload))
            if len(self.rows) < 2 or not self.busy.acquire(blocking=False):
                return
            rows, generation = tuple(self.rows), self.generation
            def live():
                return not self.closed.is_set() and generation == self.generation and self.valid()
            def work():
                start = time.monotonic()
                try:
                    try:
                        stats = compare(rows, self.invoke, live)
                    except Exception:
                        stats = dict(state="unavailable", provider_changes=0)
                    if stats and live():
                        stats["elapsed_ms"] = round(1000 * (time.monotonic() - start))
                        self.report(stats)
                except Exception:
                    pass
                finally:
                    self.busy.release()
            try:
                threading.Thread(target=work, name="context-shadow", daemon=True).start()
            except Exception:
                self.busy.release()
        except Exception:
            self.reset()
