"""Unregistered one-turn pilot readiness gate. No credential writing or key discovery."""
import asyncio
import hashlib
import hmac
import json
import re
import sys
from dataclasses import dataclass, fields

from .credit_budget import Stop
from .credit_fixture import MODEL
from .guarded_transport import BillingReadback

class ReadbackVerifier:
    """Trust only a host attestor provided over a separately secured channel.

    The binding key and signed-artifact reader are injected by trusted startup
    code, never supplied through the UI. This verifies provenance from that
    attestor, not directly from OpenAI. No real attestor is wired here.
    """
    def __init__(self, *, org, project, clock, read, binding_key):
        if type(binding_key) is not bytes or len(binding_key) != 32:
            raise Stop("invalid host binding")
        self._key = binding_key
        self._read = read
        self._clock = clock
        self._ids = (org,project,MODEL)

    def read_verified(self):
        try:
            raw, signature = self._read()
            if type(raw) is not bytes or len(raw) > 4096 or type(signature) is not bytes or len(signature) != 32:
                return None
            expected = hmac.digest(self._key,b"Freefall/PilotBilling/v1\0"+raw,"sha256")
            if not hmac.compare_digest(signature,expected):
                return None
            data = json.loads(raw)
            if json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii") != raw:
                return None
            if set(data) != {field.name for field in fields(BillingReadback)}:
                return None
            a = BillingReadback(**data)
            now = self._clock()
            if (a.org,a.project,a.model) != self._ids or not all(x is True for x in (
                a.no_payment_method,a.no_purchased_credit,a.no_auto_recharge,a.no_postpaid_billing
            )) or any(type(x) is not int for x in (now,a.observed_balance_micros,a.checked_at,a.expires_at)):
                return None
            if not 0 < a.observed_balance_micros < 10**15 or not a.checked_at <= now < min(a.checked_at+60,a.expires_at):
                return None
            return a
        except Exception:
            return None

def _wincred(target):
    if sys.platform != "win32":
        raise Stop("Windows Credential Manager unavailable")
    import win32cred
    return win32cred.CredRead(target,win32cred.CRED_TYPE_GENERIC,0)

class ProjectVault:
    """Read exactly one generic credential; no enumeration, writes or fallback."""
    def __init__(self, *, org, project, read_generic=_wincred):
        if not all(type(x) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,128}",x) for x in (org,project)):
            raise Stop("invalid project scope")
        self._id=(org,project)
        self._read=read_generic
        self.target="Freefall/OpenAI-Realtime/v1/"+hashlib.sha256((org+":"+project).encode("ascii")).hexdigest()

    def read_for_project(self, org, project):
        if (org,project) != self._id:
            raise Stop("wrong credential scope")
        try:
            entry=self._read(self.target)
            if entry.get("Type") != 1 or entry.get("TargetName") != self.target:
                raise ValueError
            blob=entry.get("CredentialBlob")
            if type(blob) is not bytes or not 2 <= len(blob) <= 1024:
                raise ValueError
            try:
                val=blob.decode("ascii")
                if "\0" in val:
                    raise ValueError
            except (UnicodeError,ValueError):
                val=blob.decode("utf-16-le")
            if not re.fullmatch(r"[!-~]{8,512}",val):
                raise ValueError
            return val
        except Exception:
            raise Stop("scoped Windows credential unavailable") from None

@dataclass(frozen=True)
class OwnerSession:
    """In-process identity capability; not an IPC permission check."""
    identity: object

class OwnerTextProbe:
    """One manually approved synthetic turn, no capture, clicks or other prompts."""
    def __init__(self, controller, owner: OwnerSession):
        self._controller=controller
        self._owner=owner
        self._task=None
        self._used=False
        self._stopped=False

    def _authorize(self, owner):
        if type(owner) is not OwnerSession or owner.identity is not self._owner.identity:
            raise Stop("owner session not authorized")

    def status(self, owner):
        self._authorize(owner)
        if self._stopped:
            from .credit_meter import meter
            return meter(disabled_reason="Pilot manually stopped")
        return self._controller.status_svg()

    async def run(self, owner):
        self._authorize(owner)
        if self._used or self._stopped:
            raise Stop("one-shot pilot already consumed or stopped")
        self._used=True
        self._task=asyncio.create_task(self._controller.run_manual_text("Synthetic1","Reply only with PONG.",expected_text="PONG"))
        try:
            return await self._task
        finally:
            self._task=None

    async def stop(self, owner):
        self._authorize(owner)
        self._stopped=True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (Stop,asyncio.CancelledError):
                pass
