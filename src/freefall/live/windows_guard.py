"""Read an operator-signed observation of the official dashboard, once per turn.

The signature authenticates the observer, not OpenAI. The observer must check the
first-party grant, the absence of a billing plan and the project before each
observation. There is no local "approve" button, config or ambient credential.
"""
from __future__ import annotations

import ctypes as c
import json
import time
from ctypes import wintypes as w
from dataclasses import asdict, dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .credit_budget import Budget, Grant, Stop
from .credit_fixture import MODEL, RESERVE, RATES, MAX_OUTPUT
from .guarded_transport import BillingReadback, _dial, guarded_turn
from .gui_budget_status import gui_status
from .openai import OpenAIRealtimeBackend
from .pilot_readiness import ProjectVault

WINDOW = 60
FLOOR = 5_000_000
ROUNDING = 10_000  # one cent, the resolution of the live grant readback
DOMAIN = b"Freefall/Windows/ObservedGrant/v1\0"


@dataclass(frozen=True)
class ExistingCredits:
    """A scoped API balance with explicit auto-reload OFF. No free-plan claims."""
    org: str
    project: str
    model: str
    observed_balance_micros: int
    checked_at: int
    no_auto_recharge: bool

    @property
    def expires_at(self):
        # This is the observation lease, not the expiration of a credit lot.
        # The observer and wallet check the shorter of this minus 20s and WINDOW.
        return self.checked_at + WINDOW + 20


def eligible_balance(a):
    if type(a) is ExistingCredits:
        return (a.no_auto_recharge is True and type(a.observed_balance_micros) is int
                and a.observed_balance_micros > 0 and type(a.checked_at) is int)
    return type(a) is BillingReadback and all(flag is True for flag in
        (a.no_payment_method, a.no_purchased_credit, a.no_auto_recharge, a.no_postpaid_billing))


class Credential(c.Structure):
    _fields_ = [
        ("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR), ("Comment", w.LPWSTR),
        ("LastWritten", w.FILETIME), ("CredentialBlobSize", w.DWORD), ("CredentialBlob", c.c_void_p),
        ("Persist", w.DWORD), ("AttributeCount", w.DWORD), ("Attributes", c.c_void_p),
        ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR),
    ]


def vault_entry(target):
    """Only the matching current-user, local-machine generic entry. The bundled Win32 subset has no win32cred."""
    api = c.WinDLL("advapi32", use_last_error=True)
    api.CredReadW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(c.POINTER(Credential))]
    api.CredFree.argtypes = [c.c_void_p]
    obj = c.POINTER(Credential)()
    if not api.CredReadW(target, 1, 0, c.byref(obj)):
        raise Stop("Missing project credential")
    try:
        e = obj.contents
        if (e.Type, e.TargetName, e.Persist) != (1, target, 2) or not 16 <= e.CredentialBlobSize <= 1024:
            raise Stop("Invalid vault entry")
        return dict(Type=1, TargetName=target, CredentialBlob=c.string_at(e.CredentialBlob, e.CredentialBlobSize))
    finally:
        if obj.contents.CredentialBlob:
            c.memset(obj.contents.CredentialBlob, 0, obj.contents.CredentialBlobSize)
        api.CredFree(obj)


def encode(a):
    return json.dumps(asdict(a), sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


class Observer:
    def __init__(self, root, org, project, public, now=lambda: int(time.time())):
        self.org, self.project, self.now = org, project, now
        self.path = Path(root) / "observation.bin"
        self.public = Ed25519PublicKey.from_public_bytes(public)
        self.started = time.monotonic()
        self.utc = self.now()

    def read_verified(self):
        try:
            with self.path.open("rb") as file:
                raw = file.read(2049)
            if len(raw) > 2048 or len(raw) < 65:
                return None
            self.public.verify(raw[:64], DOMAIN + raw[64:])
            a = BillingReadback(**json.loads(raw[64:]))
            if encode(a) != raw[64:] or (a.org, a.project, a.model) != (self.org, self.project, MODEL):
                return None
            now = self.now()
            if any(type(x) is not int for x in (a.checked_at, a.expires_at, a.observed_balance_micros, now)):
                return None
            if abs((now-self.utc) - (time.monotonic()-self.started)) > 2:
                return None
            if not (0 < a.observed_balance_micros < 10**15 and
                    a.checked_at <= now < min(a.expires_at-20, a.checked_at+WINDOW)):
                return None
            if not all(x is True for x in (a.no_payment_method, a.no_purchased_credit,
                                            a.no_auto_recharge, a.no_postpaid_billing)):
                return None
            return a
        except Exception:
            return None


class Pilot:
    """One text probe first, then one explicit voice turn per fresh readback."""
    def __init__(self, root, observer, *, read=vault_entry, dial=_dial, live_grant=False):
        self.root = Path(root)
        self.observer = observer
        self.dial = dial
        self.vault = ProjectVault(org=observer.org, project=observer.project, read_generic=read)
        self.capped = self.code_match = False
        self.snapshot = a = observer.read_verified()
        self.budget = None
        if not a:
            return
        if type(a) is ExistingCredits and not live_grant:
            return
        if live_grant and (not eligible_balance(a) or (a.org,a.project,a.model)!=(observer.org,observer.project,MODEL)
                or not a.checked_at<=observer.now()<min(a.expires_at-20,a.checked_at+WINDOW)):
            return
        floor=0 if type(a) is ExistingCredits else ROUNDING if live_grant else FLOOR
        if a.observed_balance_micros<=floor:return
        g = Grant(a.org, a.project, MODEL, a.checked_at, a.expires_at,
                  a.observed_balance_micros, floor, WINDOW, "2026-12-16")
        self.budget = Budget(self.root / "reservations.sqlite", g, refresh=True,verified_refresh=live_grant,
                             existing_credits=type(a) is ExistingCredits)

    def close(self):
        if self.budget:
            self.budget.db.close()
            self.budget = None

    def _probe_processed(self):
        """Separate verified processing from a verified PONG. Neither authorizes spend."""
        db = self.budget.db
        if db.execute("SELECT 1 FROM settings s JOIN turns t ON s.value=t.id "
                      "WHERE s.key='probe' AND t.actual IS NOT NULL AND t.id LIKE 'probe-%'").fetchone():
            return True
        row = db.execute("SELECT value FROM settings WHERE key='probe_usage'").fetchone()
        if not row:
            return False
        try:
            record = json.loads(row[0])
            i, o = record["input_tokens"], record["output_tokens"]
            if (type(i) is not int or type(o) is not int or not (0<i<=128000 and 0<o<=MAX_OUTPUT)
                    or record["total_tokens"] != i+o or record["requests"] != 1 or record["model"] != MODEL
                    or record["unique_key_project_and_model"] is not True
                    or record["source"] != "https://platform.openai.com/analytics/usage"
                    or record["project"] != "Freefall Realtime Pilot" or record["reply_verified"] is not False):
                return False
            uid = record["turn"]
            maximum = sum(record[d+"_tokens"]*max(v for (k,_),v in RATES.items() if k==d)
                          for d in ("input","output"))
            turn = db.execute("SELECT reserved,actual,response FROM turns WHERE id=?",(uid,)).fetchone()
            return uid.startswith("probe-") and maximum == record["conservative_micros"] and (
                turn == (RESERVE,maximum,"dashboard/"+uid))
        except (ValueError, KeyError, TypeError, AttributeError):
            return False

    def _locked(self):
        # Historical estimates are presentation only. Never authorize from this data.
        locked = dict(state="locked", estimate=None, safe=0, ttl=0)
        path = self.root / "reservations.sqlite"
        if not path.is_file():
            return locked
        import sqlite3
        db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)
        try:
            grant = json.loads(db.execute("SELECT value FROM settings WHERE key='grant'").fetchone()[0])
            if (grant["org"],grant["project"],grant["model"]) != (self.observer.org,self.observer.project,MODEL):
                return locked
            total, pending = db.execute("SELECT coalesce(sum(coalesce(actual,reserved)),0),"
                                        "count(*)-count(actual) FROM turns").fetchone()
            if grant["checked_at"] <= self.observer.now() < grant["expires_at"]:
                locked["estimate"] = max(0,grant["balance"]-total)//10000
            if pending or db.execute("SELECT 1 FROM settings WHERE key='latch'").fetchone():
                locked["pending"] = True
        finally:
            db.close()
        return locked

    def status(self):
        a = self.snapshot
        locked = self._locked()
        if not a or self.observer.read_verified() != a or locked.get("pending"):
            return locked
        now = self.observer.now()
        ttl = min(a.checked_at+WINDOW, a.expires_at-20) - now
        if ttl < 21 or not self.budget:
            if not self.budget:
                locked["estimate"] = a.observed_balance_micros//10000
            return locked
        view = gui_status(self.budget, trusted_credential_ready=True, now=now)
        if view["state"] != "ready" or view["allowance_cents"]*10000 < RESERVE:
            return locked
        spent = self.budget.db.execute("SELECT id FROM turns").fetchall()
        if any(row[0].endswith(f"-{a.checked_at}") for row in spent):
            return locked
        probe = self._probe_processed()
        if not probe and spent:
            return locked
        return dict(state="voice" if probe else "probe", estimate=view["estimate_cents"],
                    safe=view["allowance_cents"], ttl=ttl)

    async def run(self, mode, *, pcm=b"", jpeg=b"", play=None, stopped=lambda:False):
        if mode not in ("probe", "voice") or self.status()["state"] != mode or stopped():
            raise Stop("Live locked")
        voice = mode=="voice"
        if (voice and (play is None or not pcm)) or (not voice and (pcm or jpeg or play)):
            raise Stop("Invalid payload")
        a = self.snapshot

        def verify():
            return None if stopped() else self.observer.read_verified()

        def credential():
            key = self.vault.read_for_project(a.org, a.project)
            if not key.startswith("sk-proj-"):
                raise Stop("Project credential required")
            return key

        backend = OpenAIRealtimeBackend(api_key="unused", model=MODEL, speak=voice, transcribe=None)
        turn = guarded_turn(backend, self.budget, self.observer.now, host_authority=verify,
                            credential_reader=credential, dial=self.dial, scope=(a.org, a.project))
        uid = f"{mode}-{a.checked_at}"
        try:
            cost = await turn.run(uid, text="" if voice else "Reply only with PONG.", pcm=pcm, jpeg=jpeg, play=play)
        finally:
            if turn.outcome is not None:
                # Keep only bounded counters and known states for reconciliation.
                usage = turn.final_usage if isinstance(turn.final_usage,dict) else {}
                record = {"state":turn.outcome,"reply_audio_bytes":turn.audio_bytes,
                          "input_audio_bytes":len(pcm),"images":len(jpeg) if isinstance(jpeg,tuple) else int(bool(jpeg)),
                          "code_match":turn.code_match}
                for name in ("input_tokens","output_tokens","total_tokens"):
                    if type(usage.get(name)) is int and 0 <= usage[name] <= 10**9:
                        record[name] = usage[name]
                for side in ("input_token_details","output_token_details"):
                    fields = usage.get(side)
                    if isinstance(fields,dict):
                        record[side] = {k:v for k,v in fields.items()
                           if k in ("audio_tokens","image_tokens","text_tokens","reasoning_tokens","cached_tokens")
                           and type(v) is int and 0 <= v <= 10**9}
                with self.budget.tx():
                    self.budget.db.execute("INSERT INTO settings VALUES (?,?)",
                                           ("receipt/"+uid,json.dumps(record,sort_keys=True)))
        self.capped = turn.outcome == "incomplete"
        self.code_match = turn.code_match
        if not voice:
            if (turn.completed_text or "").strip() != "PONG":
                raise Stop("Unexpected probe reply")
            with self.budget.tx():
                self.budget.db.execute("INSERT INTO settings VALUES ('probe',?)",(uid,))
        return cost
