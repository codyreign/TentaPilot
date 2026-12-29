"""Read-only verification held by a single, interactive Windows worker.

GrantView is a separate WebView2 with its own first-party sign-in. It receives
no API key and never opens a model connection. No file, CLI or UI budget input.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import time

from .credit_budget import Stop
from .credit_fixture import MODEL
from .guarded_transport import BillingReadback
from .windows_guard import ExistingCredits, WINDOW


def _micros(value):
    if not isinstance(value, str) or not re.fullmatch(r"\$\d{1,6}\.\d\d", value, re.ASCII):
        raise Stop("Billing amount unavailable")
    return int(value[1:].replace(".", ""))*10000


def parse_view(data, org, project, now):
    """One active benefit only. Conservative expiry at least a day early."""
    try:
        stamp, overview, payment, grants = data
        if type(stamp) is not int or type(now) is not int or not 0 <= now - stamp < 35:
            raise ValueError
        if any(p["project"] != project for p in (overview, payment, grants)):
            raise ValueError
        if (set(overview) != {"project","trial","unpaid","credit","wallet","expiry","recharge"}
                or set(payment) != {"project","noPlan"} or set(grants) != {"project","available","expires"}
                or payment["noPlan"] is not True or overview["trial"] is not True or overview["unpaid"] is not True
                or overview["recharge"] is not False or _micros(overview["wallet"]) != 0):
            raise ValueError
        balance = _micros(overview["credit"])
        left, original = map(_micros, grants["available"].split(" / "))
        date = grants["expires"]
        if not 0 < left == balance <= original or overview["expiry"] != [
                f"Next expiration: {overview['credit']} on {date}. View credit grants"]:
            raise ValueError
        month, day, year = date.replace(",", "").split()
        month_num = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(month)+1
        end = int(dt.datetime(int(year),month_num,int(day),tzinfo=dt.timezone.utc).timestamp()) - 86400
        if end <= now+90:
            raise ValueError
        return BillingReadback(org, project, MODEL, balance, stamp, end, True, True, True, True)
    except (TypeError, KeyError, ValueError, AttributeError, OverflowError, OSError):
        raise Stop("Billing verification failed") from None


class BalanceOnly(Stop):
    """Scoped, display-only API balance. Never exposes read_verified or grant facts."""
    def __init__(self, policy, cents, at):
        super().__init__(policy)
        self.cents, self.at = cents, at

    def display(self, emit):
        emit("balance_view", policy=str(self), api_cents=self.cents, observed_at=self.at)


def balance_view(data, project, started, now, *, prepaid_org=None):
    try:
        stamp, result = data
        if (type(stamp) is not int or not started <= stamp <= now or now-stamp >= 35
                or type(result) is not dict or set(result) != {"project", "credit", "policy"}
                or result["project"] != project or result["policy"] not in
                (("prepaid",) if prepaid_org else ("paid_plan", "balance_only"))):
            raise ValueError
        cents = _micros(result["credit"]) // 10000
    except (TypeError, ValueError, Stop):
        raise Stop("overview") from None
    if prepaid_org:
        if cents <= 0:
            raise BalanceOnly("exhausted", cents, stamp)
        return ExistingCredits(prepaid_org, project, MODEL, cents * 10000, stamp, True)
    return BalanceOnly(result["policy"], cents, stamp)


# The helper reserves exit 0 for a full three-page proof. Explicit failures
# finish promptly instead of starting another WebView for non-login errors.
VIEW_ERRORS = {28:"network", 29:"throttled", 31:"overview", 32:"plan", 33:"grant",
               34:"billing_timeout", 35:"certificate", 36:"scope", 37:"verification",
               38:"login", 39:"cancelled"}


class InteractiveObserver:
    """Only the process that opened the verified view can consume this check."""
    @staticmethod
    def warm(root, digests, *, desktop=True):
        """Start only the verified blank WebView2 controller. No billing access."""
        helper = root / ("desktop" if desktop else "billing")
        for name, sha in digests.items():
            file = helper / name
            if file.resolve().parent != helper.resolve() or hashlib.sha256(file.read_bytes()).hexdigest() != sha:
                raise Stop("Billing view failed integrity check")
        if "GrantView.exe" not in digests:
            raise Stop("Billing view missing")
        env = {k: v for k,v in os.environ.items() if k.upper() in ("SYSTEMROOT", "SYSTEMDRIVE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "USERPROFILE", "WINDIR", "TEMP", "TMP")}
        # The blank controller owns no page or credential. It shares only this
        # app's WebView2 profile and exits when the native window exits.
        executable = str(helper/"GrantView.exe")
        subprocess.Popen([executable,str(os.getppid()),"hold"],cwd=helper,env=env,
                         stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        return helper, executable, env

    def __init__(self, root, org, project, digests, *, desktop=False, quiet=False):
        self.org, self.project = org, project
        helper, executable, env = self.warm(root, digests, desktop=desktop)
        self.started, self.utc = time.monotonic(), self.now()
        args = [executable, str(os.getpid())]
        if quiet:
            args.append("refresh")
        try:
            result = subprocess.run(args, cwd=helper, env=env, timeout=32 if quiet else 600,
                                    input=(project+"\n").encode("ascii"), stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise Stop("billing_timeout") from None
        if result.returncode in VIEW_ERRORS:
            raise Stop(VIEW_ERRORS[result.returncode])
        if result.returncode not in (0, 30, 40) or len(result.stdout) > 2048:
            raise Stop("verification")
        try:
            data = json.loads(result.stdout)
        except (ValueError, UnicodeError):
            raise Stop("overview") from None
        if result.returncode == 30:
            raise balance_view(data, project, self.utc, self.now())
        if result.returncode == 40:
            self.view = balance_view(data, project, self.utc, self.now(), prepaid_org=org)
        else:
            self.view = parse_view(data, org, project, self.now())
        if self.view.checked_at < self.utc:
            raise Stop("Billing view superseded")

    @staticmethod
    def now():
        return int(time.time())

    def read_verified(self):
        elapsed = time.monotonic()-self.started
        now = self.now()
        if (abs((now-self.utc)-elapsed) > 2 or
                not self.view.checked_at <= now < min(self.view.checked_at+WINDOW, self.view.expires_at-20)):
            return None
        return self.view
