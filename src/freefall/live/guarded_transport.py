"""Opt-in single-response Realtime transport. Only the Windows host may dial.

Trusted host code must supply the authority callback, an exclusive ledger, and a
project-scoped credential reader. Configuration files and UI booleans do not
establish authority. No credential or network action occurs on import or create.
"""
from __future__ import annotations

import json
import ssl
from collections.abc import Callable
from dataclasses import dataclass

import certifi
from websockets.asyncio.client import connect

from .credit_budget import Stop
from .credit_fixture import FixtureTurn, GrantOnlyFixture, MODEL, RESERVE

URL = "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1"

@dataclass(frozen=True)
class BillingReadback:
    org: str
    project: str
    model: str
    observed_balance_micros: int
    checked_at: int
    expires_at: int
    no_payment_method: bool
    no_purchased_credit: bool
    no_auto_recharge: bool
    no_postpaid_billing: bool

class _NoRedirect(connect):
    def process_redirect(self, exc):
        # The websockets default follows some redirects. Never forward auth.
        return exc

def _dial(url, **options):
    """Official API endpoint only at the caller; do not inherit system proxy."""
    if url != URL or set(options) != {"additional_headers"}:
        raise Stop("Realtime route not allowlisted")
    return _NoRedirect(url, ssl=ssl.create_default_context(cafile=certifi.where()),
                   proxy=None, open_timeout=5, close_timeout=2,
                   max_size=1 << 20, **options)

class _ScopedSocket:
    def __init__(self, guard, credential_reader, dial, scope=None):
        self.strict_session = scope is not None
        self._scope = scope
        self._guard, self.reader, self._dial = guard, credential_reader, dial
        self._cm, self._ws = None, None

    async def open(self):
        self._guard()
        key = self.reader()
        if not isinstance(key,str) or not key or len(key)>512 or not all(33 <= ord(c) <= 126 for c in key):
            raise Stop("no usable project credential")
        try:
            self._guard()
            headers = {"Authorization":"Bearer "+key}
            if self._scope:
                headers.update({"OpenAI-Organization": self._scope[0], "OpenAI-Project":self._scope[1]})
            self._cm = self._dial(URL, additional_headers=headers)
            self._ws = await self._cm.__aenter__()
        except Exception as exc:
            # Rejected credentials or quota are not network outages. Retain
            # only a fixed reason, never headers, body or exception text.
            status=getattr(getattr(exc,"response",None),"status_code",None)
            if status in (401,403):
                raise Stop("key") from None
            if status in (402,429):
                raise Stop("provider") from None
            raise Stop("Realtime connection not opened") from None
        finally:
            key = None

    async def send(self, message):
        self._guard()
        if self._ws is None:
            raise Stop("transport not open")
        try:
            await self._ws.send(message)
        except Exception:
            raise Stop("Realtime write failed") from None

    async def recv(self):
        if self._ws is None:
            raise Stop("transport not open")
        try:
            return json.loads(await self._ws.recv())
        except Exception:
            raise Stop("Realtime reply unavailable") from None

    async def close(self):
        cm, self._cm, self._ws = self._cm, None, None
        if cm is not None:
            try:
                await cm.__aexit__(None,None,None)
            except Exception:
                pass

def guarded_turn(backend, budget, clock, *, host_authority: Callable[[], BillingReadback | None],
                 credential_reader: Callable[[], str], dial=_dial, scope=None):
    """Return a disabled-until-authorized one-turn adapter.

    The Windows pilot host performs the
    authenticated billing readback and secure key retrieval. Provide one
    coherent readback per invocation, and revoke by returning None. A caller
    cannot replace the fixed URL/model with config. This entry point is not
    wired to CLI, native UI, or any normal Freefall connect path.
    """
    if dial is _dial and scope is None:
        raise Stop("unscoped transport refused")
    if scope is not None and scope != (budget.grant.org,budget.grant.project):
        raise Stop("mismatched project")
    class Guarded(FixtureTurn):
        def __init__(self):
            self._initialize(backend, budget, None, clock,
                             _ScopedSocket(self._can_write, self._read_credential, dial, scope))

        def _verify_readback(self):
            try:
                a = host_authority()
            except Exception:
                raise Stop("authenticated billing readback unavailable") from None
            g = budget.grant
            if type(a) is not BillingReadback or (a.org,a.project,a.model,a.observed_balance_micros,
                    a.checked_at,a.expires_at) != (g.org,g.project,g.model,g.balance,g.checked_at,g.expires_at):
                raise Stop("authenticated grant readback missing or mismatched")
            self.voucher = GrantOnlyFixture(a.org,a.project,a.checked_at,a.expires_at,
                a.no_payment_method,a.no_purchased_credit,a.no_auto_recharge,a.no_postpaid_billing)

        def _check(self):
            self._verify_readback()
            return super()._check()

        def _can_write(self):
            if not self._reserved:
                raise Stop("missing persisted reserve")
            self._check()
            record = budget.db.execute("SELECT reserved,actual FROM turns WHERE id=?", (self._turn_id,)).fetchone()
            if record != (RESERVE,None) or budget.db.execute("SELECT 1 FROM settings WHERE key='latch'").fetchone():
                raise Stop("reserve no longer valid")

        def _read_credential(self):
            try:
                return credential_reader()
            except Exception:
                raise Stop("project credential unavailable") from None

    return Guarded()
