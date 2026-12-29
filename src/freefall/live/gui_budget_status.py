"""Project an authenticated in-process budget into a presentation-only line.

There is no environment/file/IPC billing import. The offline GUI invokes a
dedicated no-provider mode and must show unknown when no trusted host supplied a
ledger and independently confirmed a vault target. Never authorize API using
this line. The separately scoped live gate revalidates all billing conditions.
"""
import json

PREFIX = "FREEFALL_BUDGET_V1 "
UNKNOWN = {"estimate_cents":None,"allowance_cents":None,"state":"unknown"}

def _cents(value):
    if type(value) is not int or not 0 <= value < 10**15:
        raise ValueError("invalid money")
    return value // 10_000

def gui_status(budget=None, *, trusted_credential_ready=False, now=None):
    if budget is None or trusted_credential_ready is not True or type(now) is not int:
        return UNKNOWN.copy()
    try:
        status=budget.status(now)
        if now < status["as_of_utc"] or now >= status["expires_utc"]:
            return {"estimate_cents":None,"allowance_cents":None,"state":"stale"}
        reason=status["stopped_reason"]
        if reason == "grant unknown, stale, or expired":
            return {"estimate_cents":None,"allowance_cents":None,"state":"stale"}
        estimate=_cents(status["estimated_remaining_micros"])
        if reason:
            # A terminal refusal or unknown spend cannot imply a live allowance.
            return {"estimate_cents":estimate,"allowance_cents":None,"state":"blocked"}
        allowance=_cents(status["available_for_new_work_micros"])
        if allowance > estimate:
            return UNKNOWN.copy()
        if allowance == 0:
            return {"estimate_cents":estimate,"allowance_cents":None,"state":"blocked"}
        return {"estimate_cents":estimate,"allowance_cents":allowance,"state":"ready"}
    except Exception:
        return UNKNOWN.copy()

def status_line(budget=None, *, trusted_credential_ready=False, now=None):
    return PREFIX+json.dumps(gui_status(budget,trusted_credential_ready=trusted_credential_ready,now=now),
                             separators=(",",":"),allow_nan=False)
