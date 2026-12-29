"""A focused, rendered word-processing surface with independent accessibility evidence.

Some document providers publish formatting and selection state, but neither
TextPattern nor ValuePattern on the page. Keep this capability independent of
window names, registered applications, and the user's instruction vocabulary.
"""

import ctypes as ct
from ctypes import wintypes as wt
import re

from . import platform_win as win
from .transactions import until


def counts(label):
    """Return the selected and total word counts. Missing is different from zero."""
    m = re.fullmatch(r"(?i)\s*(?:(\d+)\s+(?:of|/)\s*)?(\d+)\s+words?\s*", label or "")
    if not m:
        return None
    selected, total = int(m[1] or 0), int(m[2])
    if 0 <= selected <= total < 1000000:
        return selected, total


def word_count(text):
    return len(re.findall(r"[^\W_]+(?:['’\-][^\W_]+)*", text))


def known_families(ranges):
    """A writable combo can echo arbitrary text even when the face is missing."""
    wanted = {row["font"].casefold() for row in ranges if "font" in row}
    if not wanted:
        return True
    try:
        dc = win.gui.CreateCompatibleDC(0)
        try:
            def visit(face, *_):
                wanted.discard(face.lfFaceName.casefold())
                return int(bool(wanted))
            win.gui.EnumFontFamilies(dc, None, visit)
        finally:
            win.gui.DeleteDC(dc)
    except (AttributeError, RuntimeError, OSError, win.gui.error):
        return False
    return not wanted


def point_size(current, change):
    if type(change) is int:
        return change
    # Round to an even point size and always move in the requested direction.
    return max(6, min(96, 2 * round(current * (0.75 if change == "smaller" else 1.33) / 2)))


def usable(node):
    return bool(node and node.CurrentIsEnabled and not node.CurrentIsOffscreen and not node.CurrentIsPassword)


def role(label):
    words = set(re.findall(r"[a-z]+", (label or "").casefold()))
    if {"font", "size"} <= words or words == {"size"}:
        return "size"
    if words in ({"font"}, {"font", "family"}, {"typeface"}, {"font", "name"}):
        return "font"
    for token in ("bold", "italic", "underline", "left", "right", "center", "justify",
                  "strikethrough", "subscript", "superscript", "bullets", "numbering"):
        if token in words and words <= {token, "align", "text", "paragraph", "toggle", "alignment"}:
            return token


def safe_focus(tree, window, node):
    if (not usable(node) or not node.CurrentHasKeyboardFocus or not node.CurrentIsKeyboardFocusable
            or node.CurrentProcessId != window.pid or win.PRIVATE_TITLE.search(node.CurrentName or "")):
        return False
    return bool(window.current(False) and tree.api.CompareElements(tree.api.GetFocusedElement(), node))


class _Input(ct.Structure):
    _fields_ = [("kind", wt.DWORD), ("align", wt.DWORD), ("key", wt.WORD),
                ("scan", wt.WORD), ("flags", wt.DWORD), ("rest", ct.c_byte * 24)]


def deliver(events, valid):
    if not events or not valid() or not win.permitted() or any(
            win.user.GetAsyncKeyState(v) & 0x8000 for v in (1, 2, 16, 17, 18, 91, 92)):
        return False
    buf = (_Input * len(events))(*events)
    return win.user.SendInput(len(events), buf, ct.sizeof(_Input)) == len(events)


# Conventional rich editor accelerators are eligible only with a matching
# visible TogglePattern, an observed selection and a postcondition.
TOGGLES = {"bold": 66, "italic": 73, "underline": 85,
           "left": 76, "right": 82, "center": 69, "justify": 74}


def chords(sequence, valid):
    """Queue a short navigation group as one input. Never batch a style with navigation."""
    def event(key, up):
        flags = (1 if key in (35, 36, 39, 40) else 0) | (2 if up else 0)
        return _Input(1, 0, key, win.user.MapVirtualKeyW(key, 0), flags)
    events = []
    for keys in sequence:
        if keys not in ((17, 36), (17, 35), (40,), (36,), (16, 35), (17, 65), (39,)):
            if len(sequence) != 1 or len(keys) != 2 or keys[0] != 17 or keys[1] not in TOGGLES.values():
                return False
        events.extend(event(k, False) for k in keys)
        events.extend(event(k, True) for k in reversed(keys))
    return len(sequence) <= 8 and deliver(events, valid)


def chord(keys, valid):
    return chords([keys], valid)


def text_events(fragment):
    for char in fragment:
        if char == "\n":
            yield _Input(1, 0, 13, 0, 0)
            yield _Input(1, 0, 13, 0, 2)
        else:
            encoded = char.encode("utf-16-le")
            for offset in range(0, len(encoded), 2):
                unit = int.from_bytes(encoded[offset:offset + 2], "little")
                yield _Input(1, 0, 0, unit, 4)
                yield _Input(1, 0, 0, unit, 6)


class BlankBuffer:
    """Plain-text panes with no Value/Text pattern. Only a verified empty tab
    may receive initial text. Neither the tab name nor the text leaves the host.
    """
    def __init__(self, tree, window, node, tab, status):
        self.tree, self.window, self.node = tree, window, node
        self.tab, self.status = tab, status
        self.key = ("buffer", tree.key(node), tree.key(tab), tree.key(status))

    @staticmethod
    def position(labels):
        spans, cursors = [], []
        for label in labels:
            size = re.fullmatch(r"(?:length|characters?)\s*:\s*(\d+)\s+lines?\s*:\s*(\d+)", label, re.I)
            where = re.fullmatch(r"(?:ln|line)\s*:\s*(\d+)\s+(?:col|column)\s*:\s*(\d+)\s+"
                                 r"(?:pos|position)\s*:\s*(\d+)", label, re.I)
            if size:
                spans.append(tuple(map(int, size.groups())))
            if where:
                cursors.append(tuple(map(int, where.groups())))
        if len(spans) == len(cursors) == 1:
            return spans[0] + cursors[0]

    @classmethod
    def detect(cls, tree, window):
        try:
            if (not window or window.hosted or window.program in win.BROWSERS | win.SHELL
                    or not window.current() or not win.permitted()):
                return
            node = tree.api.GetFocusedElement()
            if (not node or node.CurrentControlType not in (50025,50033)
                    or not safe_focus(tree,window,node) or node.CurrentName
                    or tree.pattern(node,"Value") or tree.pattern(node,"Text")):
                return
            root = tree.root(window)
            if not tree.inside(node,root) or tree.find(root,"Window",limit=4):
                return
            status = win.unique(tree.find(root,"StatusBar",limit=4))
            if not status or status.CurrentProcessId != window.pid or not usable(status):
                return
            tabs = []
            for item in tree.find(root,"TabItem",hidden=True,limit=120):
                pattern = tree.pattern(item,"SelectionItem")
                if pattern and pattern.CurrentIsSelected:
                    tabs.append(item)
            tab = win.unique(tabs)
            if (not tab or not usable(tab) or tab.CurrentProcessId != window.pid or not tab.CurrentName
                    or not window.title.startswith(tab.CurrentName + " - ")):
                return
            page = cls(tree,window,node,tab,status)
            if all(page.key) and page.empty():
                return page
        except Exception:
            return None

    def state(self):
        return self.position([(e.CurrentName or "").strip() for e in self.tree.find(self.status,"Text",limit=32)
                              if usable(e) and e.CurrentProcessId == self.window.pid])

    def current(self):
        live = win.front()
        if (not live or live.key != self.window.key or live.hosted or live.program != self.window.program
                or live.title.lstrip("*").strip() != self.window.title or not safe_focus(self.tree,self.window,self.node)
                or not usable(self.tab) or not usable(self.status)):
            return False
        tab = self.tree.pattern(self.tab,"SelectionItem")
        return bool(tab and tab.CurrentIsSelected and self.key[1:] ==
                    tuple(self.tree.key(e) for e in (self.node,self.tab,self.status)))

    def empty(self):
        return (self.window.current() and self.current() and not self.node.CurrentName
                and self.state() == (0,1,1,1,1))

    def write(self, text, valid):
        if not text or len(text)>800 or not text.replace("\n","").isprintable():
            return False
        # Stop on focus drift even for a long insertion. Never send a second
        # copy if the provider publishes the final text late.
        if not valid() or not self.empty():
            return False
        def current():
            return valid() and self.current()
        for start in range(0,len(text),16):
            if not deliver(list(text_events(text[start:start+16])), current):
                return False
        def readback():
            visible = (self.node.CurrentName or "").replace("\r\n","\n").replace("\r","\n")
            return visible == text and current()
        return bool(until(current,readback,.8))


class Document:
    def __init__(self, tree, window, node, root, tally, controls):
        self.tree, self.window, self.node = tree, window, node
        self.root, self.tally, self.controls = root, tally, controls
        self.key = tree.key(node)

    @classmethod
    def detect(cls, tree, window):
        """Require independent page, typography and status semantics on one foreground window."""
        try:
            if (not window or window.hosted or window.program in win.BROWSERS | win.SHELL
                    or not window.current() or not win.permitted()):
                return None
            node = tree.api.GetFocusedElement()
            if not node or node.CurrentControlType not in (50006, 50025, 50030, 50033):
                return None
            if (not safe_focus(tree, window, node) or not tree.key(node)
                    or tree.pattern(node, "Text") or tree.pattern(node, "Value")):
                return None
            root = tree.root(window)
            if not tree.inside(node, root) or tree.find(root, "Window", limit=6):
                return None
            return cls.from_page(tree, window, node, root)
        except Exception:
            return None

    @classmethod
    def from_page(cls, tree, window, node, root):
        candidates = []
        for bar in tree.find(root, "StatusBar", limit=8):
            for kind in ("Button", "Text"):
                for item in tree.find(bar, kind, limit=48):
                    if counts(item.CurrentName) is not None and item.CurrentProcessId == window.pid:
                        candidates.append(item)
        if len(candidates) != 1:
            return None
        controls = {}
        top = node.CurrentBoundingRectangle.top
        for kind, pattern in (("ComboBox", "Value"), ("Button", "Toggle")):
            for item in tree.find(root, kind):
                key = role(item.CurrentName)
                if (not key or not usable(item) or item.CurrentProcessId != window.pid
                        or item.CurrentBoundingRectangle.top >= top):
                    continue
                p = tree.pattern(item, pattern)
                if not p or (pattern == "Value" and p.CurrentIsReadOnly):
                    continue
                if key in controls:
                    controls[key] = None
                else:
                    controls[key] = (item, p)
        for item in tree.find(root, "RadioButton", limit=96):
            if (not usable(item) or item.CurrentProcessId != window.pid
                    or item.CurrentBoundingRectangle.top >= top):
                continue
            parent = tree.api.ControlViewWalker.GetParentElement(item)
            label = (item.CurrentName or "").strip()
            if (not parent or (parent.CurrentName or "").strip().casefold() not in ("style", "styles", "paragraph styles")
                    or not re.fullmatch(r"[\w][\w .-]{0,59}", label)):
                continue
            p = tree.pattern(item, "SelectionItem")
            key = "style:" + label.casefold()
            if p:
                controls[key] = None if key in controls else (item, p)
        controls = {k: v for k, v in controls.items() if v}
        if not {"size", "font"} <= controls.keys() or len(controls.keys() & {"bold", "italic", "underline"}) < 2:
            return None
        doc = cls(tree, window, node, root, candidates[0], controls)
        if doc.read() is not None and 1 <= doc.points() <= 999 and doc.current():
            return doc

    def current(self):
        return (self.tree.key(self.node) == self.key and safe_focus(self.tree, self.window, self.node)
                and self.tree.api.CompareElements(self.root, self.tree.root(self.window)))

    def read(self):
        if not usable(self.tally):
            return None
        return counts(self.tally.CurrentName)

    def points(self):
        raw = self.controls["size"][1].CurrentValue
        return float(raw.strip().casefold().removesuffix("pt").strip())

    def write(self, text, valid):
        """One bulk entry into a proved blank page. Do not retry an uncertain input."""
        count = word_count(text)
        if (not count or len(text) > 800 or not text.replace("\n", "").isprintable()
                or not valid() or self.read() != (0, 0)):
            return False
        def current():
            return valid() and self.current()
        for start in range(0, len(text), 16):
            if not deliver(list(text_events(text[start:start + 16])), current):
                return False
        return bool(until(current, lambda: self.read() == (0, count), .8))

    def extend(self, text, edge, valid):
        """Insert one standalone paragraph at a requested document boundary."""
        original = self.read()
        count = word_count(text)
        if (not original or original[0] or not original[1] or not count or edge not in ("before", "after")
                or len(text) > 800 or not text.isprintable()):
            return False
        def current():
            return valid() and self.current()
        # Move out of the existing paragraph. Reject a changed selection,
        # document, foreground target or typing state before the sole write.
        head = edge == "before"
        if (not current() or not chord((17, 36 if head else 35), current)
                or not current() or self.read() != original):
            return False
        content = text + "\n" if head else "\n" + text
        if not deliver(list(text_events(content)), current):
            return False
        return bool(until(current, lambda: self.read() == (0, original[1] + count), .85))

    def select(self, line, total, valid):
        if not -1 <= line <= min(80, total):
            return False
        if line == 0:
            moves = [(17, 65)]
        else:
            start = [(17, 35)] if line == -1 else [(17, 36)] + [(40,)] * (line - 1)
            moves = start + [(36,), (16, 35)]
        for offset in range(0, len(moves), 8):
            if not chords(moves[offset:offset + 8], valid):
                return False
        def selected():
            pair = self.read()
            if pair and pair[1] == total and pair[0] and (line or pair[0] == total):
                return pair
        return until(valid, selected, .42)

    @staticmethod
    def properties(spec):
        # Styles may reset explicit overrides. Select the base style first.
        if "style" in spec:
            yield "style:" + spec["style"].casefold(), True
        for name, value in spec.items():
            if name == "align":
                yield value, True
            elif name not in ("line", "style"):
                yield name, value

    def supports(self, ranges):
        return all(k in self.controls for spec in ranges for k, _ in self.properties(spec))

    def format(self, ranges, valid, trace=lambda *args: None, *, text=None):
        state = self.read()
        if not state or not state[1] or not valid():
            return False
        def current():
            return valid() and self.current()
        for spec in ranges:
            props = list(self.properties(spec))
            if not props or any(k not in self.controls for k, _ in props):
                return False
            expected = self.select(spec["line"], state[1], current)
            trace("selection", {"confirmed": bool(expected), "current": bool(current())})
            if not expected:
                return False
            if text is not None and spec["line"]:
                lines = text.split("\n")
                index = len(lines) if spec["line"] == -1 else spec["line"]
                if index > len(lines) or word_count(lines[index - 1]) != expected[0]:
                    return False
            def focused():
                return current() and self.read() == expected

            def returned(node):
                # SetValue can focus the combo. Only restore focus from that
                # same element if the selected word count is still intact.
                if focused():
                    return True
                if (not valid() or not self.window.current(False) or self.read() != expected
                        or not self.tree.api.CompareElements(self.tree.api.GetFocusedElement(), node)):
                    return False
                self.node.SetFocus()
                return until(valid, focused, .25)
            for key, value in props:
                node, pattern = self.controls[key]
                label = key.partition(":")[0]
                trace("applying", {"property": label, "selected": bool(focused())})
                if not focused() or not usable(node):
                    return False
                if key == "size":
                    desired = point_size(self.points(), value)
                    if self.points() != desired:
                        pattern.SetValue(str(desired))
                        if not returned(node) or not until(focused, lambda: self.points() == desired, .42):
                            return False
                elif key == "font":
                    if pattern.CurrentValue.casefold() != value.casefold():
                        pattern.SetValue(value)
                        if not returned(node) or not until(focused, lambda: pattern.CurrentValue.casefold() == value.casefold(), .42):
                            return False
                elif key.startswith("style:"):
                    if not pattern.CurrentIsSelected:
                        pattern.Select()
                        if not returned(node) or not until(focused, lambda: pattern.CurrentIsSelected, .42):
                            return False
                else:
                    if pattern.CurrentToggleState not in (0, 1):
                        return False
                    if pattern.CurrentToggleState != int(value):
                        if key in TOGGLES:
                            if not chord((17, TOGGLES[key]), focused):
                                return False
                        else:
                            pattern.Toggle()
                            if not returned(node):
                                return False
                        if not until(focused, lambda: pattern.CurrentToggleState == int(value), .42):
                            return False
                trace("observed", {"property": label, "selected": bool(focused())})
            if not focused() or not chord((39,), current):
                return False
        return bool(until(current, lambda: self.read() == (0, state[1]), .42))
