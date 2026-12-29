"""Portable evidence for controls, target resolution and short-lived edits.

Transactions depend only on reads and effects supplied by a platform adapter.
There is no page, process or voice vocabulary in the decision rules.
"""

from dataclasses import dataclass, field, replace
import re
import time
import random
from hashlib import sha256


@dataclass(frozen=True)
class AuthoredSpan:
    """Remember one verified range without retaining the editor's text."""

    identity: tuple = field(repr=False)
    start: int
    end: int
    digest: bytes = field(repr=False)

    @classmethod
    def capture(cls, identity, state, count):
        if not identity or type(state) is not tuple or len(state) != 2:
            return None
        left, right = state
        if not 0 < count <= len(left):
            return None
        return cls(identity, len(left) - count, len(left), sha256((left + right).encode()).digest())

    def resolve(self, identity, document):
        if identity == self.identity and sha256(document.encode()).digest() == self.digest:
            return document[: self.start], document[self.start : self.end], document[self.end :]
        return None


def caret_geometry(state):
    """One-based line and column with a count of characters left on that line."""
    if len(state) != 2:
        return ""
    left, right = state
    line = left.count("\n") + 1
    column = len(left.rpartition("\n")[2]) + 1
    return f"{line} {line + right.count(chr(10))} {column} {len(right.partition(chr(10))[0])}"


def editor_evidence(identity, state, author):
    """A non-text planning hint plus a local stamp bound to document and selection."""
    document = "".join(state)
    stamp = (identity, sha256(document.encode()).digest(), tuple(map(len, state)))
    if len(state) == 3:
        return "selection", stamp
    if not document.strip():
        return "blank", stamp
    parts = author.resolve(identity, document) if author else None
    if not parts:
        return "existing", stamp
    return ("partial" if parts[0] or parts[2] not in ("", "\n") else "whole"), stamp


@dataclass(frozen=True, repr=False)
class EditorBinding:
    """A local edit can change selection and labels while retaining the same document."""

    owner: object
    identity: tuple
    digest: bytes
    views: tuple
    pending: tuple = ()

    def observe(self, identity, state, views):
        """Advance only along the authorized sequence. A poll can miss intermediate states."""
        if identity != self.identity:
            return "different_editor", None
        if views is None or self.views != views:
            return "different_view", None
        digest = sha256("".join(state).encode()).digest()
        if digest == self.digest:
            return "same_document", self
        if digest not in self.pending:
            return "different_document", None
        remaining = self.pending[self.pending.index(digest) + 1 :]
        return "expected_edit", replace(self, digest=digest, pending=remaining)


@dataclass
class PacedTyping:
    """A resumable foreground writer. Each tick makes at most one mutation.

    A target is a checked insertion point, never a global keyboard. A failed
    receipt is terminal because that character may already have been inserted.
    """

    target: object = field(repr=False)
    text: str = field(repr=False)
    speed: float = 1.0
    position: int = 0
    due: float = 0
    state: str = "running"

    def __post_init__(self):
        if (
            not self.text.strip()
            or len(self.text) > 800
            or self.text.startswith("\n")
            or self.text.endswith("\n")
            or not self.text.replace("\n", "").isprintable()
        ):
            raise ValueError("Printable text with optional internal line breaks required")

    def tune(self, change, now):
        if self.state not in ("running", "paused"):
            return False
        if change == "pause":
            self.state = "paused"
        elif change == "resume":
            self.state, self.due = "running", now
        elif change == "cancel":
            self.state = "cancelled"
        elif change in ("faster", "slower"):
            previous = self.speed
            self.speed = min(3.0, max(0.25, previous * (1.6 if change == "faster" else 1 / 1.6)))
            self.due = now + max(0, self.due - now) * previous / self.speed
        else:
            return False
        return True

    def advance(self, valid, now):
        if self.state != "running" or now < self.due:
            return
        char = self.text[self.position]
        if not valid() or not self.target.insert(char, valid) or not valid():
            self.state = "held"
            return
        self.position += 1
        if self.position == len(self.text):
            self.state = "finished"
            return
        delay = 0.28 if char in ".!?" else 0.19 if char in ",;:" else 0.14 if char == " " else 0.096
        self.due = now + delay * random.uniform(0.83, 1.17) / self.speed


def until(valid, read, timeout=1.0):
    end = time.monotonic() + timeout
    delay = 0.008
    while valid():
        value = read()
        if value and valid():
            return value
        left = end - time.monotonic()
        if left <= 0:
            break
        time.sleep(min(delay, left))
        delay = min(0.065, delay * 1.5)
    return None


def compact(s):
    return "".join(c for c in s.casefold() if c.isalnum())


def app_key(label):
    """Keep meaningful punctuation that distinguishes sibling products."""
    return "".join(c for c in label.casefold() if c.isalnum() or c in "+#&")


def field_value(raw):
    """Use one definition of blank for planning, preconditions and readback."""
    if not isinstance(raw, str):
        return raw
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    return raw if raw.strip("\n\u200b\ufeff\u00a0") else ""


def sound(s):
    return re.sub("[aeiouy]+", "_", re.sub("r+", "r", s.replace("wr", "r")))


def candidates(query, names, *, navigation=False):
    """Keep all collisions. An address with a domain never matches loosely."""
    query = query.strip().casefold()
    if not query:
        return []
    names = list(dict.fromkeys(v.casefold() for v in names if v))
    if "@" in query:
        return [v for v in names if v == query]
    exact = []
    near = []
    q = compact(query)
    if not q:
        return []
    for name in names:
        local, _, domain = name.partition("@")
        target = compact(local)
        base = target.rstrip("0123456789")
        if (
            q == target
            or (q.isalpha() and len(q) >= 3 and q == base)
            or (domain and query in (domain, domain.split(".")[0]) and len(query) >= 3)
        ):
            exact.append(name)
        elif navigation and re.fullmatch("[a-z ]+", query) and len(q) >= 7 and base.isalpha():
            if (base[:4] == q[:4] and sound(q) == sound(base)) or (
                len(q) >= 7 and base.startswith(q) and 2 <= len(base) - len(q) <= 5
            ):
                near.append(name)
    return exact or near


def incomplete_target(query, names):
    """A possible clipped spoken label warrants another read, never a selection."""
    if not re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+)*", query):
        return False
    q = compact(query)
    names = tuple(n for n in names if n)
    if len(q) < 4 or candidates(query, names):
        return False
    for name in names:
        base = compact(name.partition("@")[0]).rstrip("0123456789")
        if base.startswith(q) and 1 <= len(base) - len(q) <= 16:
            return True
    return False


def active_prefix(query, names, active):
    """A short spoken label can describe a *current* selection only.

    This predicate cannot pick a destination. Require a substantial unique
    prefix of a known label and reject hidden alternatives and collisions.
    """
    names = list(names)
    if not active or not all(names) or not incomplete_target(query, names):
        return False
    q = compact(query)
    if len(q) < 6:
        return False
    bases = [(name, compact(name.partition("@")[0]).rstrip("0123456789")) for name in names]
    hits = [(name, base) for name, base in bases if base.startswith(q)]
    return (
        len(hits) == 1
        and hits[0][0] == active
        and hits[0][1].isalpha()
        and 0 < len(hits[0][1]) - len(q) <= min(5, len(q))
    )


def stable_name(query, first, second, *, navigation=False):
    a = candidates(query, first, navigation=navigation)
    b = candidates(query, second, navigation=navigation)
    if len(a) == 1 and a == b and (all(first) and all(second) or "@" in query):
        return a[0]


def observed_target(query, rows, refresh, *, label, active, key):
    """Return a current selection only when two independent views agree on
    its identity and the requested label is unique across both views."""
    selected = [r for r in rows if active(r)]
    if len(selected) != 1 or not label(selected[0]):
        return None
    fresh = refresh()
    current = [r for r in fresh if active(r)]
    if len(current) != 1 or key(selected[0]) != key(current[0]):
        return None
    found = stable_name(query, [label(r) for r in rows], [label(r) for r in fresh], navigation=True)
    if found and label(selected[0]).casefold() == found == label(current[0]).casefold():
        return current[0]


def contact_matches(query, actual):
    if not actual or "@" not in actual:
        return False
    a, _, scope = query.casefold().partition("@")
    b, _, domain = actual.casefold().partition("@")
    return (not scope or scope == domain) and a == (b if "." in a else b.replace(".", ""))


@dataclass
class Evidence:
    identity: object
    verified: dict = field(default_factory=dict)
    missing: dict = field(default_factory=dict)
    uncertain: bool = False
    created: bool = False
    opener: str = ""
    states: dict = field(default_factory=dict, init=False)
    held: set = field(default_factory=set, init=False)
    unresolved: set = field(default_factory=set, init=False)

    def reconcile(self, editor, key, query, valid):
        """Resolve a lost acknowledgment only from the original committed
        selection. Repeated instructions are not proof of an effect."""
        if (
            self.uncertain
            or key not in self.unresolved
            or self.missing.get(key) != query
            or not valid()
            or not editor.current(self.identity)
        ):
            return False
        read = getattr(editor, "committed_selection", None)
        observed = read(key, query) if read else None
        if (
            not observed
            or not valid()
            or not editor.current(self.identity)
            or editor.read(key) != observed
            or not valid()
            or not editor.current(self.identity)
        ):
            return False
        self.verified[key] = observed
        self.unresolved.discard(key)
        self.held.discard(key)
        del self.missing[key]
        return True

    def edit(
        self,
        editor,
        values,
        valid,
        *,
        replace=False,
        selectors=(),
        suggested=False,
        early=False,
        refine=False,
        atomic=False,
    ):
        """Skip verified fields, bind selectors locally and check independent edits.

        An adapter can return a clean miss before dispatch. Once an effect may
        have occurred only fresh readback can establish its outcome.
        """

        def current():
            return valid() and editor.current(self.identity)

        def selected(key, wanted, actual):
            matches = getattr(editor, "selection_matches", None)
            return matches(key, wanted, actual) if matches else contact_matches(wanted, actual)

        self.states.clear()
        if self.uncertain or not current():
            return "changed", {}

        def observe(key):
            read_for_edit = getattr(editor, "read_for_edit", None)
            wanted = values.get(key, self.verified.get(key))
            raw = read_for_edit(key, wanted) if read_for_edit and key not in selectors else editor.read(key)
            return raw if key in selectors else field_value(raw)

        before = {k: observe(k) for k in dict.fromkeys([*self.verified, *values])}
        if not current() or any(before[k] != v for k, v in self.verified.items()):
            return "changed", {}
        matched, todo, held = {}, {}, set()
        for k, wanted in values.items():
            actual = before[k]
            # A normalized selector is proof only if this transaction
            # already resolved it. Do not accept an unrelated prior chip.
            resolved = k in selectors and self.verified.get(k) == actual and selected(k, wanted, actual)
            if k in self.unresolved:
                held.add(k)
                self.states[k] = "unconfirmed"
            elif actual == wanted or resolved:
                matched[k] = actual
                self.states[k] = "matched"
            elif actual is None:
                held.add(k)
                self.states[k] = "unreadable"
            elif actual and (not replace or (k in selectors and suggested)):
                held.add(k)
                self.states[k] = "occupied"
            else:
                todo[k] = wanted
                self.states[k] = "replace" if actual else "blank"

        def held_state():
            if any(k in selectors and (before[k] is None or k in self.unresolved) for k in held):
                return "recipient_unknown"
            return "partial" if any(before[k] is None for k in held) else "occupied"

        # Only independent, unsent work may progress around a held field.
        self.held.update(held)
        if held and atomic:
            return held_state(), matched
        # Adapters opt in only for independent blank fields in the same
        # unsent editor. Confirm them before an asynchronous picker changes
        # focus. Never issue a second write after a failed acknowledgment.
        plain = {k: v for k, v in todo.items() if k not in selectors and before[k] == ""}
        if (
            plain
            and not atomic
            and not self.verified
            and getattr(editor, "independent_fields", False)
            and any(k in todo and before[k] == "" for k in selectors)
        ):
            if not current() or any(observe(k) != v for k, v in before.items()) or not current():
                return "changed", {}
            editor.write(plain, False)
            if not current():
                self.uncertain = True
                return "changed", {}
            for k, v in plain.items():
                todo.pop(k)
                if observe(k) == v:
                    matched[k] = v
            if not current():
                self.uncertain = True
                return "changed", {}
            if not plain.keys() <= matched.keys():
                self.uncertain = True
                return "partial", matched
        missing = False
        for k in selectors:
            if k not in todo:
                continue
            query = todo.pop(k)
            if not current() or editor.read(k) != before[k]:
                return "changed", {}
            if k in self.missing and (not refine or self.missing[k] == query or before[k]):
                missing = True
                continue
            result = editor.resolve(k, query, suggested or bool(self.missing), early)
            observed = editor.read(k) if current() else None
            if result == "occupied" and observed == before[k] and observed and current():
                # The picker proved it kept the committed token. A failed
                # refinement is not a document change or an uncertain write.
                self.states[k] = "occupied"
                held.add(k)
                self.held.add(k)
                continue
            if result == "miss" and observed == before[k] == "":
                missing = True
                self.missing[k] = query
                continue
            if result != "ok" or not selected(k, query, observed):
                if not current() or atomic or before[k]:
                    self.uncertain = True
                    return "changed", {}
                # An inconclusive picker is not evidence that the entire
                # editor changed. Quarantine it, including on later prefixes.
                self.unresolved.add(k)
                self.missing[k] = query
                self.states[k] = "unconfirmed"
                self.held.add(k)
                held.add(k)
                before[k] = observed
                missing = True
                continue
            matched[k] = observed
            self.missing.pop(k, None)
        if todo:
            # A selector can synchronously change a dependent control. Check
            # saved evidence and the new selection again before batch writing.
            expected = {**before, **matched}
            if not current() or any(observe(k) != v for k, v in expected.items()) or not current():
                return "changed", {}
            if self.unresolved and any(editor.read(k) != "" for k in self.unresolved):
                # Moving focus could commit a partial query. Only a guarded
                # adapter can write independent blanks without blurring it.
                preserve = getattr(editor, "write_unfocused", None)
                if not preserve or any(before[k] != "" for k in todo) or not current():
                    return "recipient_unknown", matched
                preserve(todo)
            else:
                editor.write(todo, replace)
        if not current() or any(observe(k) != v for k, v in self.verified.items() if k not in values):
            self.uncertain = True
            return "changed", {}
        for key, wanted in values.items():
            actual = observe(key)
            if key in held:
                if actual != before[key]:
                    self.uncertain = True
                    return "changed", {}
                continue
            if (
                actual == wanted
                or key in selectors
                and matched.get(key) == actual
                and selected(key, wanted, actual)
            ):
                matched[key] = actual
            else:
                matched.pop(key, None)
        if not current():
            return "changed", {}
        self.verified.update(matched)
        self.held.difference_update(matched)
        if len(matched) == len(values):
            return "ok", matched
        unresolved = set(values) - set(matched)
        if unresolved <= held | set(self.missing):
            return ("recipient_unknown" if missing else held_state()), matched
        self.uncertain = True
        return "partial", matched


def self_test():
    class Editor:
        def __init__(self):
            self.values = {"Title": "", "Details": ""}
            self.calls = 0

        def read(self, k):
            return self.values[k]

        def current(self, identity):
            return identity == 17

        def write(self, values, replace):
            self.calls += 1
            self.values.update(values)

    e = Editor()
    ev = Evidence(17)
    values = {"Title": "Morning", "Details": "Notebook"}
    for _ in range(2):
        if ev.edit(e, values, lambda: True) != ("ok", values):
            return False
    e.values["Title"] = "Another document"
    return (
        ev.edit(e, values, lambda: True)[0] == "changed"
        and e.calls == 1
        and stable_name("Harbor Run", ["harborwren42"], ["harborwren42"], navigation=True) == "harborwren42"
    )
