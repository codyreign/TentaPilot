"""Offline Freefall accounting. No provider, network, or key integration.
Money is integer microdollars. Check reserve() before sending any billable
traffic and stop provider/actions on Stop; settle only complete usage.
"""
from dataclasses import dataclass
from contextlib import contextmanager
import sqlite3

class Stop(RuntimeError):
    """Do not transmit. Stop audio, cancel actions, disconnect."""

def uint(value):
    if type(value) is not int or not 0 <= value < 10**15:
        raise Stop("invalid accounting value")
    return value

@dataclass(frozen=True)
class Grant:
    org: str
    project: str
    model: str
    checked_at: int   # UTC epoch seconds of operator-observed provider balance
    expires_at: int   # UTC epoch seconds
    balance: int      # observed remaining, not advertised monthly grant
    buffer: int       # unspendable safety buffer
    max_age: int      # maximum allowed time since observed snapshot
    rates_date: str   # billing table verification date, not an auto-refresh

class Budget:
    def __init__(self, path, grant, *, refresh=False, verified_refresh=False, existing_credits=False):
        self.db = sqlite3.connect(path, timeout=3, isolation_level=None)
        self.grant = grant
        self.metered = bool(existing_credits and verified_refresh and refresh and grant.buffer==0)
        for x in (grant.checked_at, grant.expires_at, grant.balance, grant.buffer, grant.max_age):
            uint(x)
        if not all((grant.org, grant.project, grant.model, grant.rates_date)) or not (
            grant.balance > grant.buffer and (grant.buffer > 0 or self.metered)
            and grant.max_age > 0 and grant.expires_at > grant.checked_at
        ):
            raise Stop("invalid grant")
        self.db.execute("PRAGMA synchronous=FULL")
        with self.tx():
            self.db.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self.db.execute("CREATE TABLE IF NOT EXISTS turns(id TEXT PRIMARY KEY, reserved INTEGER NOT NULL, actual INTEGER, response TEXT UNIQUE)")
            import json
            from dataclasses import asdict
            expected = json.dumps(asdict(grant), sort_keys=True)
            self.db.execute("INSERT OR IGNORE INTO settings VALUES ('grant', ?)", (expected,))
            previous = self.db.execute("SELECT value FROM settings WHERE key='grant'").fetchone()[0]
            if previous != expected:
                old = Grant(**json.loads(previous))
                from dataclasses import replace
                # Migrate the old desktop-only fixed floor on a new, verified
                # grant-only observation. No identity, expiry or rate change.
                floor=old.buffer
                if verified_refresh and floor==5_000_000 and grant.buffer==10_000:
                    floor=grant.buffer
                # A freshly verified prepaid balance may include a top-up. Only
                # the balance and observation lease may change. Keep the same
                # project, model, rates, held requests, lag interval and latch.
                fresh_credit = (existing_credits and verified_refresh and
                                grant.expires_at == grant.checked_at + grant.max_age + 20)
                if fresh_credit and self.metered and floor in (10_000,5_000_000):
                    floor=0
                expiry = grant.expires_at if fresh_credit else old.expires_at
                if (not refresh or old.checked_at >= grant.checked_at
                        or (old.balance < grant.balance and not fresh_credit)
                        or replace(old, checked_at=grant.checked_at, expires_at=expiry,
                                   balance=grant.balance,buffer=floor) != grant):
                    raise Stop("grant identity or terms changed; reconcile before replacing ledger")
                if verified_refresh:
                    # The provider reports a remaining balance. Keep all local
                    # holds and one complete interval of settled use for lag.
                    # The first migration cannot count historic turns again.
                    settled=self.db.execute("SELECT coalesce(sum(actual),0) FROM turns").fetchone()[0]
                    row=self.db.execute("SELECT value FROM settings WHERE key='observed_spend'").fetchone()
                    covered=uint(int(row[0])) if row else settled
                    if covered>settled:raise Stop("invalid accounting value")
                    self.db.executemany("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)",
                        [("covered_spend",str(covered)),("observed_spend",str(settled))])
                self.db.execute("UPDATE settings SET value=? WHERE key='grant'", (expected,))

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    @staticmethod
    def costs(db):
        settled,held,pending,prior=db.execute(
            "SELECT coalesce(sum(actual),0),coalesce(sum(CASE WHEN actual IS NULL THEN reserved ELSE 0 END),0),"
            "count(*)-count(actual),coalesce((SELECT value FROM settings WHERE key='covered_spend'),'0') FROM turns"
        ).fetchone()
        covered=uint(int(prior))
        if covered>uint(settled):raise Stop("invalid accounting value")
        return settled,settled-covered+uint(held),pending

    def _reason_left(self, now):
        g = self.grant
        import json
        if Grant(**json.loads(self.db.execute("SELECT value FROM settings WHERE key='grant'").fetchone()[0])) != g:
            return "observation superseded", 0
        _,total,pending = self.costs(self.db)
        left = max(0, g.balance - g.buffer - total)
        blocked = self.db.execute("SELECT value FROM settings WHERE key='latch'").fetchone()
        if blocked:
            return blocked[0], left
        if uint(now) < g.checked_at or now >= g.expires_at or now - g.checked_at >= g.max_age:
            return "grant unknown, stale, or expired", left
        return ("awaiting usage reconciliation" if pending else "budget exhausted" if left == 0 else None), left

    def status(self, now):
        with self.tx():
            reason, left = self._reason_left(now)
            _,total,_=self.costs(self.db)
            return dict(label="Estimated API credits", verified_balance_micros=self.grant.balance,
                        estimated_remaining_micros=max(0,self.grant.balance-total),
                        as_of_utc=self.grant.checked_at, expires_utc=self.grant.expires_at,
                        available_for_new_work_micros=0 if reason else left, stopped_reason=reason)

    def reserve(self, turn, maximum_micros, now, model):
        """maximum_micros is a validated no-discount upper bound before sending."""
        if not turn or not uint(maximum_micros) or model != self.grant.model:
            raise Stop("missing reservation or wrong model")
        with self.tx():
            reason, left = self._reason_left(now)
            if reason or (not self.metered and maximum_micros > left):
                raise Stop(reason or "not enough credits for bounded turn")
            # A verified prepaid account uses an exclusive in-flight ticket.
            # Zero denotes no dollar hold. NULL actual still blocks all
            # concurrent requests and survives a crash until reconciled.
            hold=0 if self.metered else maximum_micros
            self.db.execute("INSERT INTO turns VALUES (?,?,NULL,NULL)", (turn, hold))
            return hold

    def settle(self, turn, response, actual_micros, *, metered_ceiling=0):
        """Only call with complete confirmed usage. None retains reservation."""
        if actual_micros is None:
            return
        amount = uint(actual_micros)
        violation = False
        with self.tx():
            row = self.db.execute("SELECT reserved,actual,response FROM turns WHERE id=?", (turn,)).fetchone()
            if row is not None and row[1] is not None and row[1:] == (amount, response):
                return
            maximum=uint(metered_ceiling) if self.metered and row and row[0]==0 else row[0] if row else 0
            if row is None or not response or row[1] is not None or amount > maximum or self.db.execute(
                "SELECT 1 FROM turns WHERE response=?", (response,)
            ).fetchone():
                self._latch("usage mismatch; reconcile")
                violation = True
            else:
                self.db.execute("UPDATE turns SET actual=?,response=? WHERE id=?", (amount,response,turn))
        if violation:
            raise Stop("usage mismatch; reconcile")

    def _latch(self, reason):
        self.db.execute("INSERT OR IGNORE INTO settings VALUES ('latch',?)", (reason,))

    def provider_error(self, status_code, code):
        blocked = {"credit_balance_exhausted", "insufficient_quota", "organization_usage_limit_exceeded",
                   "organization_spend_limit_exceeded", "project_spend_limit_exceeded", "api_key_spend_limit_exceeded"}
        if status_code == 429 or code in blocked:
            with self.tx():
                self._latch("provider refused usage; reconcile")
            raise Stop("provider refused usage; reconcile")

def estimate_complete_usage(usage, rates):
    """rates: exact integer microdollars/token, equal to USD/million tokens.
    Uses full undiscounted charges even if tokens were cached, conservatively.
    Reject unknown modalities or mismatched totals; caller keeps reservation.
    """
    total = 0
    try:
        if "total_tokens" in usage and uint(usage["total_tokens"]) != uint(usage["input_tokens"])+uint(usage["output_tokens"]):
            raise Stop("inconsistent usage total")
        for direction, modalities in (("input",("audio","image","text")),("output",("audio","text"))):
            details = usage[f"{direction}_token_details"]
            allowed = {f"{m}_tokens" for m in modalities}
            if direction == "input":
                allowed |= {"cached_tokens", "cached_tokens_details"}
            elif direction == "output":
                # Image generation is never enabled here. Reasoning, if broken
                # out by the provider, is billed at the uncached text rate.
                if uint(details.get("image_tokens",0)) != 0:
                    raise Stop("unknown token modality")
                allowed |= {"image_tokens", "reasoning_tokens"}
            if set(details) - allowed:
                raise Stop("unknown token modality")
            all_tokens = {m: uint(details.get(f"{m}_tokens", 0)) for m in modalities}
            if direction == "output":
                reasoning = uint(details.get("reasoning_tokens",0))
                if sum(all_tokens.values()) + reasoning == uint(usage["output_tokens"]):
                    all_tokens["text"] += reasoning
                elif reasoning > all_tokens["text"]:
                    raise Stop("inconsistent reasoning usage")
            if sum(all_tokens.values()) != uint(usage[f"{direction}_tokens"]):
                raise Stop("usage incomplete")
            total += sum(n * uint(rates[(direction,m)]) for m,n in all_tokens.items() if n)
    except (KeyError, TypeError, AttributeError):
        raise Stop("usage or rate missing") from None
    return uint(total)
