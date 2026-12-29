"""Bind validated form operations to a live editor and verify each field locally."""

import json
import re

from . import platform_win as win
from .chrome import payload
from .navigation import ADDRESS, origin
from .transactions import Evidence, contact_matches, field_value, until
from freefall.live.desktop import draft_fields, DRAFT_FIELDS
from freefall.live.workflow import Preparation, refined_selector, selector_pair

FIELD_ROLES = {"subject": "short", "body": "long", "recipient": "selector"}


def mask(values):
    return sum(1 << i for i, k in enumerate(DRAFT_FIELDS) if k in values)


def editors(tree, doc):
    return [
        e
        for e in tree.find(doc, "Window")
        if e.CurrentIsEnabled
        and e.CurrentAriaRole in ("dialog", "window", "")
        and len(tree.form_controls(e, "long")) == 1
        and len(tree.form_controls(e, "short")) == 1
    ]


def selected(tree, choices, identity=None):
    if identity:
        return win.unique(e for e in choices if tree.key(e) == identity)
    if len(choices) == 1:
        return choices[0]
    if choices:
        focus = tree.api.GetFocusedElement()
        return win.unique(e for e in choices if tree.inside(focus, e))


def probe(nav, w):
    if not w or not w.current():
        return ""
    tree = nav.tree
    if w.program in win.BROWSERS and nav.verified_owner(w):
        boxes = editors(tree, tree.document(w))
        if selected(tree, boxes):
            return "draft"
        if boxes:
            return "multiple"
        return "none"
    focus = tree.api.GetFocusedElement()
    if (
        focus
        and not focus.CurrentIsPassword
        and focus.CurrentIsEnabled
        and not focus.CurrentIsOffscreen
        and focus.CurrentHasKeyboardFocus
        and tree.inside(focus, tree.root(w))
    ):
        # Some providers expose writable ValuePattern on pressable widgets.
        # Role wins over a generic value hint, and never authorizes input.
        if focus.CurrentControlType in (50000, 50002, 50005, 50007, 50011, 50013, 50019, 50024):
            return "controls"
        value = tree.pattern(focus, "Value")
        if value and not value.CurrentIsReadOnly:
            return "editor"
        if not value and focus.CurrentControlType in (50004, 50030) and tree.pattern(focus, "Text"):
            # Document controls often expose only TextPattern. Use the
            # capability as a hint. The action rechecks writability and focus.
            return "editor"
    return ""


class Editor:
    def __init__(self, nav, w, box, owner, link, single):
        self.nav, self.tree, self.window, self.box = nav, nav.tree, w, box
        self.link, self.single = link, single
        self.owner = owner
        self.identity = (w.key, owner, self.tree.key(box))
        self.remove = None
        self.selection_item = None
        self.revealed = False
        self.direct = ""
        self.access = ""
        self.native_fill = {}
        self.browser_states = {}
        self.browser_only = set()
        self.independent_fields = single
        self.selector_option = ""
        self.resolved_choice = None
        self.lookup_phase = ""

    def live(self):
        return self.nav.valid() and self.window.current(False)

    def current(self, identity):
        if self.identity != identity or not self.live():
            return False
        w = win.front()
        if not w or w.key != self.window.key or self.nav.verified_owner(w) != self.owner:
            return False
        self.window = w
        return (
            self.tree.key(self.box) == identity[2]
            and self.tree.inside(self.box, self.tree.document(w))
            and self.live()
        )

    def field(self, key):
        hits = self.tree.form_controls(self.box, FIELD_ROLES[key])
        if len(hits) > 1:
            self.access = "ambiguous"
        return win.unique(hits)

    def focus(self, obj):
        if not obj or not self.live() or not self.tree.inside(obj, self.box):
            return False
        obj.SetFocus()
        return bool(until(self.live, lambda: obj.CurrentHasKeyboardFocus, 0.65))

    def header(self):
        tree = self.tree
        sub = self.field("subject")
        if not sub:
            return []
        bottom = sub.CurrentBoundingRectangle.top
        items = []
        for role in ("Button", "Text", "ListItem", "Hyperlink"):
            for node in tree.find(self.box, role):
                r = node.CurrentBoundingRectangle
                if r.top < bottom and r.bottom <= bottom + 4 and node.CurrentIsEnabled:
                    items.append(node)
        return items

    def recipient(self):
        self.remove = None
        self.selection_item = None
        node = self.field("recipient")
        items = self.header()
        chips = [
            e
            for e in items
            if e.CurrentControlType == 50000 and re.match(r"remove(?:\s|$)", e.CurrentName or "", re.I)
        ]
        if len(chips) > 1:
            self.access = "multiple"
            return None
        entries = [e for e in items if e.CurrentControlType == 50007]
        if len(entries) == 1 and not chips and self.tree.selection_item(node, entries[0]):
            self.selection_item = entries[0]
        elif entries and (len(chips) != 1 or len(entries) != 1 or not self.tree.inside(chips[0], entries[0])):
            self.access = "ambiguous"
            return None
        labels = set()
        for e in items:
            if e.CurrentControlType != 50007 or e is self.selection_item:
                labels.update(re.findall(ADDRESS, (e.CurrentName or "").casefold()))
        if len(labels) > 1:
            self.access = "multiple"
            return None
        if chips or self.selection_item is not None:
            self.remove = chips[0] if chips else None
            if not labels:
                self.access = "hidden"
            return win.unique(labels)
        if not node:
            if labels:
                return win.unique(labels)
            if self.revealed:
                self.access = "missing"
                return None
            self.revealed = True
            if self.reveal():
                self.access = "expanded"
                return self.recipient()
            self.access = self.access or "missing"
            return None
        value = self.tree.value(node)
        if value is None or labels:
            self.access = "unreadable"
            return None
        return value if not value or re.fullmatch(ADDRESS, value, re.I) else None

    def reveal(self):
        trigger = win.unique(
            e for e in self.header() if (e.CurrentName or "").casefold() in ("recipients", "to", "to recipients")
        )
        if not self.tree.invoke(trigger, self.live):
            subject = self.field("subject")
            if self.focus(subject) and not self.field("recipient") and subject.CurrentHasKeyboardFocus:
                win.shortcut((16, 9), self.live)
        return until(self.live, lambda: self.field("recipient"), 0.7)

    def read(self, key):
        if not self.live():
            return None
        if key == "recipient":
            return self.recipient()
        node = self.field(key)
        if node:
            return field_value(self.tree.content(node))

    def read_for_edit(self, key, wanted):
        """Reconcile an ambiguous accessibility value with a local DOM read.

        Only a unique field in the active document can supply evidence. The
        browser returns a classification, never the original field contents.
        A projected value must not authorize native select-all or replacement.
        """
        raw = self.read(key)
        if raw in ("", wanted) and key not in self.browser_only:
            return raw
        if not self.single or not self.link.registered or not self.live():
            return None if key in self.browser_only else raw
        node = self.field(key)
        if not node or not node.CurrentName:
            return None
        step = dict(op="field_state", field=node.CurrentName, text=wanted)
        response = self.link.act(self.tree.address(self.window), self.window.title, payload(step), self.live)
        state = response.get("fieldState") if response.get("status") == "ok" else None
        if not state:
            return None if key in self.browser_only else raw
        self.browser_states[key] = state
        if state == "occupied":
            return raw if raw and key not in self.browser_only else None
        self.browser_only.add(key)
        if state in ("blank", "decorated"):
            return ""
        return wanted if state == "matches" else None

    def direct_action(self, step, check=None):
        if not self.single or not self.link.registered:
            return "miss"
        address = self.tree.address(self.window)

        def valid():
            return self.live() and self.window.current() and (not check or check())

        raw = self.link.act(
            address,
            self.window.title,
            payload(step),
            valid,
            receipt_valid=self.live if check and step["op"] == "contact" else None,
        )
        self.direct = raw["status"]
        self.nav.trace(
            "editor browser result",
            dict(
                operation=step["op"],
                status=self.direct,
                via=raw.get("via"),
                code=raw.get("code"),
                phase=raw.get("phase"),
                pendingChoice=bool(raw.get("pendingChoice")),
                bound=True,
            ),
        )
        return self.direct

    def native(self, key, node, text):
        if not self.focus(node) or not self.current(self.identity):
            return False
        rect = node.CurrentBoundingRectangle
        step = dict(
            focused=dict(label=node.CurrentName, text=text),
            rect=[rect.left, rect.top, rect.right, rect.bottom],
        )
        result = win.native_edit(self.window, step, lambda: self.live() and node.CurrentHasKeyboardFocus)
        self.native_fill[key] = result
        return result in (1, -2)

    def selection_matches(self, key, query, actual):
        return self.resolved_choice == (query, actual) or contact_matches(query, actual) or bool(
            self.selector_option
            and selector_pair(query, self.selector_option)
            and contact_matches(self.selector_option, actual)
        )

    def committed_selection(self, key, query):
        if key != "recipient" or not self.live():
            return None
        actual = self.recipient()
        if self.selection_matches(key, query, actual) and (
            self.remove is not None or self.selection_item is not None or not self.field(key)
        ):
            return actual

    def choose_suggestion(self, key, query, node, expected):
        """Continue an in-flight lookup without replaying the query. A
        highlighted suggestion alone is not evidence of the intended choice."""
        if (
            not node
            or not expected
            or not (expected == query.partition("@")[0][:4] or self.selection_matches(key, query, expected))
            or not self.current(self.identity)
        ):
            return "uncertain"
        self.lookup_phase = "options"
        doc = self.tree.document(self.window)

        def resolve():
            if not self.live() or self.tree.value(node) != expected or not self.tree.inside(node, self.box):
                return
            matches = []
            for option in self.tree.linked_choices(node, doc):
                addresses = set(re.findall(ADDRESS, (option.CurrentName or "").casefold()))
                if len(addresses) == 1 and self.selection_matches(key, query, next(iter(addresses))):
                    matches.append(option)
            return win.unique(matches)

        candidate = until(self.live, resolve, 0.72)
        if not candidate:
            return "miss"
        identity = self.tree.key(candidate)
        if not identity or not self.current(self.identity):
            return "uncertain"
        again = resolve()
        if not again or self.tree.key(again) != identity:
            return "uncertain"
        self.lookup_phase = "choose"
        if not self.tree.invoke(again, lambda: self.live() and self.tree.value(node) == expected):
            return "uncertain"
        if until(self.live, lambda: self.committed_selection(key, query), 1.2) and self.current(
            self.identity
        ):
            self.lookup_phase = "committed"
            return "ok"
        return "uncertain"

    def refine_selection(self, key, query, before):
        """Resolve a correction without deleting a committed value to probe a picker.

        An abbreviated query can only discover a spelling of the previously
        selected identity. The choice must be unique, linked and stable.
        """
        if not self.current(self.identity) or not re.fullmatch(ADDRESS, before, re.I):
            return "blocked"
        old, domain = before.casefold().split("@")
        stem = old.replace(".", "")
        prefix = query.casefold().replace(".", "")
        if not (len(stem) >= 7 and len(prefix) >= 4 and stem.startswith(prefix)):
            return "occupied"
        node = self.field(key)
        if not node and not self.revealed:
            self.revealed = True
            # Expand a collapsed single-value field within the original box.
            self.reveal()
            node = self.field(key)
        if not node or not self.focus(node) or self.tree.value(node) != "":
            return "occupied"
        def attached():
            return (self.current(self.identity) and self.tree.inside(node, self.box)
                    and node.CurrentHasKeyboardFocus and not node.CurrentIsPassword)
        pattern = self.tree.pattern(node, "Value")
        if (not pattern or pattern.CurrentIsReadOnly or not attached()
                or self.read(key) != before or not self.remove or not attached()):
            return "occupied"
        self.lookup_phase = "discover"
        sample = query[:4]
        pattern.SetValue(sample)

        def pinned():
            return attached() and self.tree.value(node) == sample and self.read(key) == before

        def option():
            if not pinned():
                return
            rows = []
            for item in self.tree.linked_choices(node, self.tree.document(self.window)):
                addresses = set(re.findall(ADDRESS, (item.CurrentName or "").casefold()))
                if len(addresses) != 1:
                    continue
                address = next(iter(addresses))
                name, host = address.split("@")
                if host == domain and name.replace(".", "") == stem:
                    rows.append((self.tree.key(item), address, item))
            return win.unique(rows)

        choice = until(pinned, option, .72)
        again = option() if choice else None
        if not choice or not choice[0] or not again or choice[:2] != again[:2] or choice[1] == before:
            if not pinned():
                return "uncertain"
            pattern.SetValue("")
            if not until(attached, lambda: self.tree.value(node) == "" and self.read(key) == before):
                return "uncertain"
            if choice and again and choice[:2] == again[:2] and choice[1] == before and choice[0]:
                self.resolved_choice = (query, before)
                self.lookup_phase = "committed"
                return "ok"
            self.lookup_phase = "preserved"
            return "occupied"

        self.lookup_phase = "choose"
        if not self.tree.invoke(again[2], pinned):
            return "uncertain"
        # Some controls replace atomically. For token lists, wait for the
        # exact pair and identify the old token by its own accessible name.
        address = choice[1]
        def settled():
            if not self.current(self.identity):
                return
            if self.read(key) == address and self.remove:
                return ("done",)
            items = self.header()
            buttons = [b for b in items if b.CurrentControlType == 50000
                       and re.match(r"remove(?:\s|$)", b.CurrentName or "", re.I)]
            if len(buttons) != 2:
                return
            labels = [re.findall(ADDRESS, (b.CurrentName or "").casefold()) for b in buttons]
            all_names = {s for item in items for s in re.findall(ADDRESS, (item.CurrentName or "").casefold())}
            if all_names == {before, address} and [before] in labels and [address] in labels:
                old_button = buttons[labels.index([before])]
                if self.tree.key(old_button):
                    return ("pair", self.tree.key(old_button), old_button)
        state = until(self.live, settled, .85)
        if not state:
            return "uncertain"
        if state[0] == "pair":
            def bound_pair():
                row = settled()
                return bool(row and row[:2] == state[:2] and self.current(self.identity))
            if not bound_pair() or not self.tree.invoke(state[2], bound_pair):
                return "uncertain"
        if not until(self.live, lambda: self.current(self.identity) and self.read(key) == address and self.remove, .85):
            return "uncertain"
        self.resolved_choice = (query, address)
        self.lookup_phase = "committed"
        return "ok"

    def resolve(self, key, query, suggested, early):
        self.lookup_phase = "bind"
        before = self.read(key)
        if before is None or not self.current(self.identity):
            return "blocked"
        if before:
            if not suggested and not early and "@" not in query:
                return self.refine_selection(key, query, before)
            if suggested or early or not re.fullmatch(ADDRESS, query, re.I) or not self.remove:
                return "blocked"
            if not self.tree.invoke(self.remove, self.live) or not until(
                self.live, lambda: self.read(key) == ""
            ):
                return "uncertain"
        node = self.field(key)
        if not self.focus(node) or self.tree.value(node) != "" or not self.live():
            return "blocked"
        step = dict(
            op="contact", field=node.CurrentName, text=query, provisional=early, onlySuggested=suggested
        )
        if suggested and self.selector_option:
            step["alternative"] = self.selector_option
        self.lookup_phase = "query"
        # Prefer a writable native listbox relationship over a second
        # transport when the control advertises that capability. Choose
        # the backend before typing, never after a possible write.
        native_picker = None
        if (suggested or early or "@" not in query) and "haspopup=listbox" in (
            getattr(node, "CurrentAriaProperties", "") or ""
        ).split(";"):
            candidate = self.tree.pattern(node, "Value")
            if candidate and not candidate.CurrentIsReadOnly:
                native_picker = candidate
        if native_picker:
            result = "miss"
            self.direct = "accessibility"
        else:
            result = self.direct_action(step, lambda: node.CurrentHasKeyboardFocus)
        if result == "blocked":
            return "miss" if self.tree.value(node) == "" and self.read(key) == "" else "uncertain"
        if result == "miss":
            candidate = query
            if suggested or early or "@" not in query:
                pattern = native_picker or self.tree.pattern(node, "Value")
                if not pattern or pattern.CurrentIsReadOnly or not self.current(self.identity):
                    return "miss"
                prefix = query.partition("@")[0][:4]
                if not node.CurrentHasKeyboardFocus or self.tree.value(node) != "" or not self.live():
                    return "blocked"
                pattern.SetValue(prefix)

                selected = self.choose_suggestion(key, query, node, prefix)
                if selected != "miss":
                    return selected
                if not self.live() or self.tree.value(node) != prefix or not node.CurrentHasKeyboardFocus:
                    return "uncertain"
                pattern.SetValue("")
                return "miss"
            elif not self.native(key, node, candidate):
                return "uncertain"
        elif result != "ok" or not (node := self.field(key)) or not node.CurrentHasKeyboardFocus:
            # The control may have been replaced or committed during input.
            # Rebind and inspect the same editor. Never retype on a lost reply.
            self.lookup_phase = "reconcile"
            if not self.current(self.identity):
                return "uncertain"
            if self.committed_selection(key, query):
                self.lookup_phase = "committed"
                return "ok"
            node = self.field(key)
            if node and not node.CurrentHasKeyboardFocus:
                selected = self.choose_suggestion(key, query, node, self.tree.value(node))
                return "ok" if selected == "ok" else "uncertain"
            if (
                not node
                or not node.CurrentHasKeyboardFocus
                or not self.selection_matches(key, query, self.tree.value(node))
            ):
                return "uncertain"
        self.lookup_phase = "selection"
        if not until(self.live, lambda: self.selection_matches(key, query, self.tree.value(node)), 0.8):
            return "uncertain"
        self.lookup_phase = "commit"
        if not self.current(self.identity) or not self.focus(self.field("subject")):
            return "uncertain"

        if until(self.live, lambda: self.committed_selection(key, query), 1.4):
            self.lookup_phase = "committed"
            return "ok"
        self.access = "commit"
        return "uncertain"

    def write_unfocused(self, values):
        nodes = {k: self.field(k) for k in values}
        if not all(nodes.values()) or not self.current(self.identity):
            return
        fields = [dict(label=nodes[k].CurrentName, text=v) for k, v in values.items()]
        self.direct_action(dict(op="fill", emptyOnly=True, preserveFocus=True, fields=fields))

    def write(self, values, replace):
        nodes = {k: self.field(k) for k in values}
        if not all(nodes.values()):
            return
        fields = [dict(label=nodes[k].CurrentName, text=v) for k, v in values.items()]
        if not self.current(self.identity):
            return
        guarded = bool(self.browser_only.intersection(values))
        state = self.direct_action(dict(op="fill", emptyOnly=guarded or not replace, fields=fields))
        pending = {}
        if state == "miss":
            for k, v in values.items():
                if k in self.browser_only:
                    continue
                if (
                    not self.live()
                    or (not replace and self.read(k) != "")
                    or not self.native(k, self.field(k), v)
                ):
                    break
                pending[k] = v
        elif state == "ok" and not guarded:
            pending = values
        if pending:
            until(self.live, lambda: all(self.read(k) == v for k, v in pending.items()), 1.2)

    def format(self, span):
        step = dict(op="edit", field=self.field("body").CurrentName, **span)
        if "style" in span:
            step["state"] = "on"
        if not self.current(self.identity):
            return False
        state = self.direct_action(step)
        return state == "ok" or state == "miss" and win.native_edit(self.window, step, self.live, True) == 1


class Editors:
    def __init__(self, nav, link):
        self.nav = nav
        self.tree = nav.tree
        self.link = link
        self.pin = self.stage = self.evidence = None
        self.composed = None
        self.opener = ""
        self.lookup = {}

    def reset(self, full=False):
        self.stage = self.evidence = None
        if full:
            self.pin = self.composed = None
            self.opener = ""

    def find(self, mode, *, early=False, pinned=None, bound=False, explicit=False):
        nav = self.nav
        tree = self.tree
        w = win.front()
        self.lookup = dict(stage="window", visible=None, pinned=bool(pinned), openAttempted=False)
        if bound and not nav.mailbox:
            return None, "changed"
        if nav.mailbox and bound:
            old, expected = nav.mailbox
            if (not w or w.key != old.key) and not pinned and nav.focus(old):
                w = win.front()
            if not w or w.key != old.key:
                return None, "changed"
        self.lookup["stage"] = "owner"
        if not bound and not pinned and w and w.program in win.BROWSERS:
            nav.scope = origin(tree.address(w))
        owner = nav.verified_owner(w)
        if not owner or bound and owner != expected:
            return None, "changed"
        nav.mailbox = w, owner
        page = tree.document(w)
        choices = editors(tree, page)
        prev = pinned or (self.pin if mode != "new" else None)
        self.lookup.update(stage="find", visible=len(choices), pinned=bool(prev))
        if prev and prev[:2] != (w.key, owner):
            if pinned or bound:
                return None, "changed"
            prev = None
        box = selected(tree, choices, prev[2] if prev else None)
        if not box and prev and not pinned and len(choices) == 1:
            box = choices[0]
        if pinned and not box:
            return None, "changed"
        if choices and not box and not (mode == "new" and explicit and not early and not pinned):
            return None, "multiple_editors"
        if mode == "new" and box and not pinned:
            if not explicit or early:
                return None, "existing_editor"
            box = None
        created = False
        if not box:
            if mode not in ("auto", "new") or pinned:
                return None, "missing_editor"
            before = {tree.key(e) for e in choices}

            def valid():
                return nav.valid() and w.current(False)

            trigger = tree.authoring_action(page, {"message", "email", "mail", "draft"}, {"compose"})
            self.opener = Preparation.label_id(getattr(trigger, "CurrentName", ""))
            self.lookup.update(stage="open", openAttempted=True)
            if nav.verified_owner(w) != owner or not tree.invoke(trigger, valid):
                return None, "missing_editor"

            def opened():
                boxes = editors(tree, page)
                return win.unique(e for e in boxes if tree.key(e) not in before)

            self.lookup["stage"] = "wait"
            box = until(valid, opened, 5)
            if not box:
                return None, "changed"
            created = True
        self.lookup["stage"] = "identity"
        editor = Editor(nav, w, box, owner, self.link, len(editors(tree, page)) == 1)
        if not editor.current(editor.identity):
            return None, "changed"
        # A new editor is proven by its fresh identity. An existing default,
        # hidden control or footer is a field concern, not an opening failure.
        self.pin = editor.identity
        return editor, created

    def perform(self, event, early=False):
        data = json.loads(event["value"])
        compose = event.get("action") == "compose_message"
        if compose:
            recipient, subject, body = data["value"].split("\n", 2)
            values = dict(recipient=recipient, subject=subject, body=body)
            spans = data["formats"]
            mode = "new"
        else:
            values = json.loads(draft_fields(data))
            mode = values.pop("mode")
            spans = []
        if early and (not event.get("checked") and values or mode == "update"):
            return "blocked"
        if early and self.stage != event["stage"]:
            self.reset()
            self.stage = event["stage"]
        proof = self.evidence
        stage = event.get("prepared_stage")
        if stage and (stage != self.stage or not proof or not proof.created or proof.uncertain or compose):
            return "blocked"
        if (
            event.get("continued_stage")
            and self.stage != event["continued_stage"]
            or event.get("require_prepared")
            and (not proof or not proof.created or proof.uncertain)
        ):
            return "blocked"
        if proof and proof.uncertain:
            return "blocked"
        editor, created = self.find(
            mode,
            early=early,
            pinned=proof.identity if proof else None,
            bound=bool(event.get("bound_mail") or stage),
            explicit=bool(event.get("explicit_new")),
        )
        result_stage = "early editor result" if early else "editor result"
        if not editor:
            self.nav.trace(
                result_stage,
                dict(
                    **self.lookup,
                    state=created,
                    requested=list(values),
                    verified=[],
                    opened=False,
                    bound=False,
                    held=True,
                ),
            )
            return "failed" if compose else f"draft {created} 0"
        if not proof:
            proof = Evidence(editor.identity, created=created, opener=self.opener if created else "")
            if early:
                self.evidence = proof
        option = event.get("selector_option")
        if option:
            query = values.get("recipient") or event.get("contact_check")
            if compose or not event.get("contact_only") or not selector_pair(query, option):
                return "blocked"
            editor.selector_option = option
        previous = proof.missing.get("recipient")
        refine = bool(
            previous
            and event.get("refined_lookup")
            and event.get("contact_only")
            and refined_selector(previous, values.get("recipient", ""))
            and not compose
            and not early
        )
        if previous and compose:
            return "blocked"
        check = event.get("contact_check")
        if check and check == previous and "recipient" not in values and not early and not compose:
            if proof.reconcile(editor, "recipient", check, self.nav.valid):
                editor.lookup_phase = "observed"
        state, done = proof.edit(
            editor,
            values,
            self.nav.valid,
            replace=mode == "update",
            selectors=("recipient",),
            suggested=bool(event.get("contact_only")) or (early and not compose),
            early=early,
            refine=refine,
            atomic=compose,
        )
        if (
            check
            and "recipient" not in values
            and (
                contact_matches(check, proof.verified.get("recipient"))
                or (option and contact_matches(option, proof.verified.get("recipient")))
            )
            and editor.read("recipient") == proof.verified["recipient"]
            and editor.current(proof.identity)
        ):
            done["recipient"] = proof.verified["recipient"]
        self.lookup["stage"] = "readback" if values else "bound"
        self.nav.trace(
            result_stage,
            dict(
                **self.lookup,
                state=state,
                access=getattr(editor, "access", ""),
                fieldStates=dict(proof.states),
                browserStates=getattr(editor, "browser_states", {}),
                pickerPhase=getattr(editor, "lookup_phase", ""),
                alternatives=int(bool(option)),
                nativeFill=getattr(editor, "native_fill", {}),
                onlySuggested=bool(event.get("contact_only")) or (early and not compose),
                contact="recipient" in values,
                resolved="recipient" in done,
                uncertain=proof.uncertain,
                check=bool(check),
                requested=list(values),
                verified=list(done),
                direct=getattr(editor, "direct", ""),
                opened=created,
                bound=True,
                missing=bool(proof.missing),
                refined=refine,
            ),
        )
        if compose:
            if state != "ok" or not all(editor.format(span) for span in spans):
                return "failed"
            self.composed = (editor.identity, values)
            return "completed"
        return f"draft {state} {mask(done)}"

    def send(self, value, token, delivered):
        if (
            token in delivered
            or self.evidence
            and (self.evidence.uncertain or self.evidence.missing or self.evidence.held)
        ):
            return "blocked"
        editor, _ = self.find("continue", pinned=self.pin, bound=bool(self.nav.mailbox))
        if not editor or not editor.single:
            return "unavailable"
        actual = {k: editor.read(k) for k in DRAFT_FIELDS}
        if not all(actual.values()) or not re.fullmatch(ADDRESS, actual["recipient"], re.I):
            return "blocked"
        if value != "current" and value != "\n".join(actual.values()):
            return "blocked"
        if self.composed and self.composed != (editor.identity, actual):
            return "blocked"
        if any(self.tree.named(editor.box, k) for k in ("Cc recipients", "Bcc recipients")):
            return "blocked"
        send = win.unique(
            e
            for e in self.tree.find(editor.box, "Button")
            if re.fullmatch(
                r"Send(?: \(Ctrl[-+]Enter\))?", e.CurrentName.replace("\u202a", "").replace("\u202c", "")
            )
        )
        if (
            not send
            or not editor.current(editor.identity)
            or not all(editor.read(k) == v for k, v in actual.items())
        ):
            return "blocked"
        delivered.add(token)
        if not self.tree.invoke(send, editor.live):
            return "failed"

        def sent():
            doc = self.tree.document(editor.window)
            return self.tree.named(doc, "Message sent") and not editors(self.tree, doc)

        ok = until(editor.live, sent, 5)
        self.reset(True)
        return "completed" if ok else "failed"
