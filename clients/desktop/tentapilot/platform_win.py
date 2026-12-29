"""The Windows boundary for identity, UI Automation and native control selection.

UIA references live on one MTA thread. Only immutable process/window identity
and local ordinals cross the thread boundary.
"""

import ctypes as ct
from _ctypes import COMError
from ctypes import wintypes as wt
from contextlib import closing
from dataclasses import dataclass
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

import win32api
import win32gui as gui
import win32process
import win32security
from . import BRAIN
from .storage import VOCAB
from .transactions import until

user = ct.WinDLL("user32", use_last_error=True)
kernel = ct.WinDLL("kernel32", use_last_error=True)
dwm = ct.WinDLL("dwmapi")
user.OpenInputDesktop.restype = wt.HANDLE
user.GetForegroundWindow.restype = wt.HWND
user.GetShellWindow.restype = wt.HWND
PRIVATE = re.compile(VOCAB["private_app"], re.I)
PRIVATE_TITLE = re.compile(VOCAB["private_title"], re.I)
WIN = Path(os.environ["SYSTEMROOT"])
SYSTEM = WIN / "System32"
BROWSERS = {"chrome", "msedge", "brave", "firefox"}
SHELL = {"explorer", "applicationframehost", "systemsettings"}
LABELS = {
    "msedge": "Edge",
    "chrome": "Chrome",
    "firefox": "Firefox",
    "brave": "Brave",
    "explorer": "File Explorer",
    "systemsettings": "Settings",
    "applicationframehost": "Hosted app",
}
DLL = None
EPOCHS = itertools.count(1)
active = 0
guard = threading.Lock()


def regular():
    handle = user.OpenInputDesktop(0, False, 1)
    if not handle:
        return False
    try:
        name = ct.create_unicode_buffer(128)
        n = wt.DWORD()
        return bool(
            user.GetUserObjectInformationW(wt.HANDLE(handle), 2, name, ct.sizeof(name), ct.byref(n))
            and name.value.casefold() == "default"
        )
    finally:
        user.CloseDesktop(wt.HANDLE(handle))


def permitted():
    return regular() and not user.GetAsyncKeyState(27) & 0x8000


def process(pid):
    with closing(win32api.OpenProcess(0x1000, False, pid)) as proc:
        with closing(win32security.OpenProcessToken(proc, 8)) as token:
            if win32security.GetTokenInformation(token, 20):
                raise PermissionError
            who = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
            with closing(win32security.OpenProcessToken(win32api.GetCurrentProcess(), 8)) as own:
                if who != win32security.GetTokenInformation(own, win32security.TokenUser)[0]:
                    raise PermissionError
        buf = ct.create_unicode_buffer(32768)
        size = wt.DWORD(len(buf))
        handle = wt.HANDLE(int(proc))
        if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ct.byref(size)):
            raise OSError
        times = (ct.c_uint64 * 4)()
        if not kernel.GetProcessTimes(handle, *[ct.byref(times, i * 8) for i in range(4)]):
            raise OSError
        return Path(buf.value), times[0]


def application_id(window):
    """Windows AppsFolder registration for this exact process, including hosted frames."""
    _, pid, born = window.hosted[:3] if window.hosted else window.key
    try:
        # Keep the handle alive while checking the creation time so a recycled
        # PID cannot supply another process's identity.
        with closing(win32api.OpenProcess(0x1000, False, pid)) as proc:
            if process(pid)[1] != born:
                return ""
            size = wt.UINT(256)
            buffer = ct.create_unicode_buffer(size.value)
            if kernel.GetApplicationUserModelId(wt.HANDLE(int(proc)), ct.byref(size), buffer) == 0:
                return buffer.value
    except (AttributeError, OSError, win32api.error):
        pass
    return ""


def allowed_image(file, cls, hosted=False):
    image = file.stem.lower()
    if image == "explorer":
        return cls == "CabinetWClass" and file == WIN / "explorer.exe"
    if image == "systemsettings":
        return file == WIN / "ImmersiveControlPanel/SystemSettings.exe"
    if image == "applicationframehost":
        return file == SYSTEM / "ApplicationFrameHost.exe" and cls == "ApplicationFrameWindow" and hosted
    return image and not PRIVATE.fullmatch(image)


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    born: int
    program: str
    title: str
    hosted: tuple = ()

    @property
    def key(self):
        return self.hwnd, self.pid, self.born

    @property
    def name(self):
        program = self.hosted[3] if self.hosted else self.program
        return LABELS.get(program, program)

    @property
    def binding(self):
        kind = "controls" if self.program in SHELL else "bound"
        return f"{kind} {self.hwnd} {self.pid} {self.born}"

    def current(self, strict=True):
        live = front()
        return bool(
            live
            and live.key == self.key
            and live.hosted == self.hosted
            and (not strict or self.title == live.title)
        )

    def exposed(self):
        # UI Automation can put keyboard focus inside a hosted surface
        # while its enclosing frame is still wholly behind a different app.
        try:
            left, top, right, bottom = gui.GetWindowRect(self.hwnd)
            for x, y in ((2, 2), (1, 1), (3, 3)):
                point = (left + (right - left) * x // 4, top + (bottom - top) * y // 4)
                hit = gui.WindowFromPoint(point)
                if hit and gui.GetAncestor(hit, 2) == self.hwnd:
                    return True
        except (ValueError, OSError, win32api.error):
            pass
        return False

    def reveal(self, valid):
        if not valid() or not self.current():
            return False
        if self.exposed():
            return True
        # Only raise the explicitly requested, already focused window.
        # HWND_TOP preserves normal topmost policy. Never resize or move it.
        if not valid() or not self.current():
            return False
        try:
            gui.SetWindowPos(self.hwnd, 0, 0, 0, 0, 0, 0x0013)  # NOACTIVATE | NOMOVE | NOSIZE
        except (ValueError, OSError, win32api.error):
            return False
        return bool(until(valid, lambda: self.current() and self.exposed(), 0.35))

    def focus(self, valid):
        if not valid() or window(self.hwnd) != self:
            return False
        if gui.IsIconic(self.hwnd):
            user.ShowWindowAsync(wt.HWND(self.hwnd), 9)
            if not until(valid, lambda: not gui.IsIconic(self.hwnd), 0.7):
                return False
        if not valid() or window(self.hwnd) != self:
            return False
        if not self.current():
            accepted = user.SetForegroundWindow(wt.HWND(self.hwnd))
            if not accepted and valid() and window(self.hwnd) == self:
                # Raise the requested normal window in its existing z-order
                # group. Never make it topmost, move it, or inject a key.
                user.SetWindowPos(wt.HWND(self.hwnd), wt.HWND(0), 0, 0, 0, 0, 0x4003)
                return bool(until(valid, self.current, 0.18))
        return bool(until(valid, self.current, 0.7))


def hosted_owner(frame, owner):
    # The top-level PID belongs to a shared frame. Authorize only one
    # visible, independently checked CoreWindow of a different process.
    # A suspended, private, elevated or ambiguous child is not a target.
    children = []

    def check(child, _):
        if gui.IsWindowVisible(child) and gui.GetClassName(child) == "Windows.UI.Core.CoreWindow":
            pid = win32process.GetWindowThreadProcessId(child)[1]
            if pid != owner:
                children.append((child, pid))
        return True

    gui.EnumChildWindows(frame, check, None)
    if len(children) != 1:
        return ()
    child, pid = children[0]
    image, started = process(pid)
    if PRIVATE_TITLE.search(gui.GetWindowText(child)) or not allowed_image(image, gui.GetClassName(child)):
        return ()
    return (child, pid, started, image.stem.lower())


def window(h):
    try:
        if not h or not gui.IsWindowVisible(h):
            return
        _, pid = win32process.GetWindowThreadProcessId(h)
        if pid == os.getpid():
            return
        title = gui.GetWindowText(h)
        if not title.strip() or title == "Program Manager" or PRIVATE_TITLE.search(title):
            return
        cloaked = wt.DWORD()
        flag = wt.DWORD()
        if dwm.DwmGetWindowAttribute(wt.HWND(h), 14, ct.byref(cloaked), 4) or cloaked.value:
            return
        if user.GetWindowDisplayAffinity(wt.HWND(h), ct.byref(flag)) and flag.value:
            return
        file, born = process(pid)
        hosted = hosted_owner(h, pid) if file == SYSTEM / "ApplicationFrameHost.exe" else ()
        if allowed_image(file, gui.GetClassName(h), bool(hosted)):
            return Window(h, pid, born, file.stem.lower(), title, hosted)
    except (ValueError, OSError, win32api.error):
        return None


def front():
    h = user.GetForegroundWindow()
    if not h:
        return None
    try:
        # A hosted app can give foreground focus to its CoreWindow. Keep
        # the checked frame, restricted permissions and exact child identity.
        # Never treat the inner process as a standalone input target.
        if gui.GetClassName(h) == "Windows.UI.Core.CoreWindow":
            root = gui.GetAncestor(h, 2)  # GA_ROOT
            if root and root != h:
                frame = window(root)
                if not frame or not frame.hosted or frame.hosted[0] != h or gui.IsIconic(root):
                    return None
                return frame
        return None if gui.IsIconic(h) else window(h)
    except (ValueError, OSError, win32api.error):
        return None


def desktop_active():
    """A missing eligible foreground window alone is never proof of the desktop."""
    try:
        foreground = user.GetForegroundWindow()
        shell = user.GetShellWindow()
        if not foreground or not shell or not regular():
            return False
        if foreground == shell:
            return True
        # The shell can put the desktop in a separate worker window.
        return (
            gui.GetClassName(foreground) in ("WorkerW", "Progman")
            and win32process.GetWindowThreadProcessId(foreground)[1]
            == win32process.GetWindowThreadProcessId(shell)[1]
        )
    except (ValueError, OSError, win32api.error):
        return False


def windows():
    rows = []

    def add(h, _):
        w = window(h)
        if w:
            rows.append(w)
        return True

    gui.EnumWindows(add, None)
    return rows[:256]


def primary_windows(group):
    """Keep independent documents and modal dialogs, omit their owned toolbars."""
    if len(group) <= 1:
        return group
    by_handle = {w.hwnd: w for w in group}
    result = []
    for w in group:
        try:
            owner = by_handle.get(gui.GetWindow(w.hwnd, 4))  # GW_OWNER
            if (
                owner
                and owner.pid == w.pid
                and owner.born == w.born
                and gui.IsWindowEnabled(owner.hwnd)
                and not w.current()
            ):
                continue
        except (OSError, win32api.error):
            continue
        result.append(w)
    return result


def unique(rows):
    a = list(itertools.islice(rows, 2))
    return a[0] if len(a) == 1 else None


def browser_controls(tree, root, role, **options):
    """Prune page data from browser chrome queries. Fall back to full resolution on unknown providers."""
    if isinstance(tree, Tree) and hasattr(type(tree), "browser_items"):
        try:
            result = tree.browser_items(root, role, **options)
            if result:
                return result
        except Exception:
            # No action has run. Resolve again using the original control tree.
            pass
    return None if role == "Document" else tree.find(root, role, **options)


class Tree:
    """A focused query layer. Never export arbitrary control content."""

    def __init__(self):
        import comtypes.client as client

        client.gen_dir = None
        self.typ = client.GetModule(str(SYSTEM / "UIAutomationCore.dll"))
        self.api = client.CreateObject(self.typ.CUIAutomation, interface=self.typ.IUIAutomation)

    def root(self, win):
        element = self.api.ElementFromHandle(win.hwnd)
        if element.CurrentProcessId != win.pid:
            raise PermissionError
        return element

    def pattern(self, node, name):
        try:
            if not node or node.CurrentIsPassword:
                return
            ptr = node.GetCurrentPattern(getattr(self.typ, "UIA_" + name + "PatternId"))
            if ptr:
                return ptr.QueryInterface(getattr(self.typ, "IUIAutomation" + name + "Pattern"))
        except Exception:
            return None

    @staticmethod
    def key(node):
        return tuple(node.GetRuntimeId()) if node else None

    def find(self, node, role=None, name=None, *, hidden=False, limit=256, sample=False):
        if not node:
            return []
        cond = None
        if role:
            cond = self.api.CreatePropertyCondition(30003, getattr(self.typ, "UIA_" + role + "ControlTypeId"))
        if name:
            exact = self.api.CreatePropertyCondition(30005, name)
            cond = self.api.CreateAndCondition(cond, exact) if cond else exact
        if not cond:
            raise ValueError
        result = node.FindAll(4, cond)
        rows = []
        for i in range(min(result.Length, limit)):
            obj = result.GetElement(i)
            if obj and not obj.CurrentIsPassword and (hidden or not obj.CurrentIsOffscreen):
                rows.append(obj)
        if result.Length > limit and not sample:
            raise ValueError("too many controls")
        return rows

    def result_labels(self, node, limit=160):
        """Take one local snapshot of possible result rows, with no live per-row COM calls."""
        if not node:
            return []
        names = {getattr(self.typ, "UIA_" + role + "ControlTypeId"): role
                 for role in ("Hyperlink", "ListItem", "Text")}
        cond = None
        for kind in names:
            match = self.api.CreatePropertyCondition(30003, kind)
            cond = self.api.CreateOrCondition(cond, match) if cond else match
        # Do not ask the provider for values, descendants or protected labels.
        for prop in (30019, 30022):
            cond = self.api.CreateAndCondition(cond, self.api.CreatePropertyCondition(prop, False))
        cache = self.api.CreateCacheRequest()
        cache.TreeScope = 1
        for prop in (30003, 30005, 30019, 30022):
            cache.AddProperty(prop)
        items = node.FindAllBuildCache(4, cond, cache)
        counts = dict.fromkeys(names, 0)
        rows = []
        for i in range(min(items.Length, limit * len(names))):
            item = items.GetElement(i)
            kind = item.CachedControlType
            if kind in counts and counts[kind] < limit and not item.CachedIsPassword and not item.CachedIsOffscreen:
                counts[kind] += 1
                rows.append((names[kind], item.CachedName or ""))
        return rows

    def inside(self, node, root):
        walker = self.api.ControlViewWalker
        for _ in range(60):
            if not node:
                break
            if self.api.CompareElements(node, root):
                return True
            node = walker.GetParentElement(node)
        return False

    def named(self, node, *labels):
        for label in labels:
            rows = [e for e in self.find(node, name=label) if e.CurrentIsEnabled]
            if rows:
                return unique(rows)

    def scroll_view(self, w, lines, valid, speed="normal", *, rolling=False):
        """Select one vertical scroll owner, preferring the focused element's nearest container."""
        if not 1 <= abs(lines) <= 8 or not valid() or not w.current():
            return "blocked"
        root = self.document(w) if w.program in BROWSERS else self.root(w)
        focused = self.api.GetFocusedElement()
        if focused and focused.CurrentIsPassword:
            return "blocked"
        if not root:
            return "name_miss"

        def scrollable(node):
            if not node or node.CurrentIsOffscreen or node.CurrentIsPassword or not node.CurrentIsEnabled:
                return None
            scroll = self.pattern(node, "Scroll")
            return scroll if scroll and scroll.CurrentVerticallyScrollable else None

        # A browser's search field can still own focus after navigation.
        # Prefer the page viewport over a nested autocomplete or sidebar.
        chosen = scrollable(root) if w.program in BROWSERS else None
        if not chosen and focused and self.inside(focused, root):
            node = focused
            for _ in range(60):
                if not node:
                    break
                chosen = scrollable(node)
                if chosen or self.api.CompareElements(node, root):
                    break
                node = self.api.ControlViewWalker.GetParentElement(node)
        if not chosen:
            chosen = scrollable(root)
        if not chosen:
            cond = self.api.CreatePropertyCondition(self.typ.UIA_IsScrollPatternAvailablePropertyId, True)
            items = root.FindAll(4, cond)
            if items.Length > 80:
                return "name_miss"
            chosen = unique(s for i in range(items.Length) if (s := scrollable(items.GetElement(i))))
        if not chosen:
            return "name_miss"
        start = chosen.CurrentVerticalScrollPercent
        if not 0 <= start <= 100:
            return "name_miss"
        down = lines < 0
        # Scale by the actual viewport, not the length of the document.
        # Interpolate only while the same foreground owner remains valid.
        view = getattr(chosen, "CurrentVerticalViewSize", None)
        # Browser documents may advertise absolute positioning but accept
        # SetScrollPercent without moving. Use provider-native increments
        # there from the start, never as a retry on an uncertain write.
        if w.program not in BROWSERS and type(view) in (int, float) and 0 < view < 100:
            distance = abs(lines) * 0.071 * 100 * view / (100 - view)
            end = max(0, min(100, start + (distance if down else -distance)))
            if end == start:
                return "unavailable"
            duration = {"slow": 0.085, "normal": 0.046, "fast": 0.023}[speed] * abs(lines)
            began = time.monotonic()
            position = start
            while True:
                if not valid() or not w.current():
                    return "blocked"
                u = min(1, (time.monotonic() - began + 0.012) / duration)
                next_pos = start + (end - start) * (u if rolling else u * u * (3 - 2 * u))
                if abs(next_pos - position) > 1e-9:
                    chosen.SetScrollPercent(-1.0, next_pos)
                    position = next_pos
                if u >= 1:
                    break
                time.sleep(min(0.016, max(0, began + duration - time.monotonic())))
            if not valid() or not w.current():
                return "blocked"

            def changed():
                value = chosen.CurrentVerticalScrollPercent
                return 0 <= value <= 100 and (value > start if down else value < start)

            # Never switch strategies after a possible write.
            return "completed" if until(lambda: valid() and w.current(), changed, 0.32) else "unavailable"
        amount = self.typ.ScrollAmount_SmallIncrement if down else self.typ.ScrollAmount_SmallDecrement
        for _ in range(abs(lines)):
            if not valid() or not w.current():
                return "blocked"
            pos = chosen.CurrentVerticalScrollPercent
            if pos == (100 if down else 0):
                break
            chosen.Scroll(self.typ.ScrollAmount_NoAmount, amount)
            if abs(lines) > 1:
                time.sleep({"slow": 0.075, "normal": 0.035, "fast": 0.015}[speed])

        def moved():
            pos = chosen.CurrentVerticalScrollPercent
            return 0 <= pos <= 100 and (pos > start if down else pos < start)

        return "completed" if until(lambda: valid() and w.current(), moved, 0.45) else "unavailable"

    def authoring_action(self, root, objects, standalone=()):
        """Resolve an intended action from the live button names."""

        def candidate(item):
            if not item.CurrentIsEnabled:
                return False
            label = " ".join((item.CurrentName or "").casefold().split()).rstrip(".…")
            verb, _, noun = label.partition(" ")
            return label in standalone or (
                verb in ("new", "write", "create", *standalone) and noun.removeprefix("new ") in objects
            )

        return unique(item for item in self.find(root, "Button", limit=1000) if candidate(item))

    def form_controls(self, root, role):
        """Project a local form into capabilities without reading any values.
        Never substitute the first of several possible fields."""
        kind = "ComboBox" if role == "selector" else "Edit"
        rows = []
        for item in self.find(root, kind, limit=64):
            if not item.CurrentIsEnabled or not item.CurrentIsKeyboardFocusable or not item.CurrentName:
                continue
            metadata = (item.CurrentAriaProperties or "").split(";")
            if (
                role != "selector"
                and ("multiline=true" if role == "long" else "multiline=false") not in metadata
            ):
                continue
            value = self.pattern(item, "Value")
            if value and not value.CurrentIsReadOnly:
                rows.append(item)
        return rows

    def linked_choices(self, control, root):
        """A popup can live outside its editor and hold virtual keyboard focus.
        Follow UIA ControllerFor, never a document-wide search for similar text.
        """
        if (
            not control
            or not root
            or control.CurrentIsPassword
            or control.CurrentIsOffscreen
            or not control.CurrentIsEnabled
            or not self.inside(control, root)
        ):
            return []
        related = control.CurrentControllerFor
        if not related or related.Length > 8:
            return []
        lists = [related.GetElement(i) for i in range(related.Length)]
        group = unique(
            n
            for n in lists
            if n
            and n.CurrentControlType == 50008
            and n.CurrentIsEnabled
            and not n.CurrentIsOffscreen
            and not n.CurrentIsPassword
            and (n.CurrentAriaRole or "") in ("", "listbox", "list")
        )
        if not group or not self.inside(group, root):
            return []
        if group.CurrentAriaRole == "list":
            # Some providers associate the containing list, whose summary
            # combines multiple options. Only its unique listbox owns choices.
            group = unique(
                n
                for n in self.find(group, "List", limit=8)
                if n.CurrentAriaRole == "listbox" and n.CurrentIsEnabled
            )
            if not group:
                return []
        focus = self.api.GetFocusedElement()
        if not focus or not (self.inside(focus, control) or self.inside(focus, group)):
            return []
        return [
            n
            for n in self.find(group, "ListItem", limit=64)
            if n.CurrentIsEnabled and (n.CurrentAriaRole or "") in ("", "option")
        ]

    def selection_item(self, control, item):
        """Some multi-value controls expose an accepted token as a read-only
        sibling of a blank input. Exclude popup highlights and multiple tokens."""
        if (
            not control
            or not item
            or control.CurrentIsPassword
            or item.CurrentIsPassword
            or control.CurrentAriaRole != "combobox"
            or item.CurrentAriaRole != "option"
            or "expanded=false" not in (control.CurrentAriaProperties or "").split(";")
            or "readonly=true" not in (item.CurrentAriaProperties or "").split(";")
            or self.value(control) != ""
        ):
            return False
        parent = self.api.ControlViewWalker.GetParentElement(control)
        if not parent or parent.CurrentAriaRole != "listbox" or not self.inside(item, parent):
            return False
        entries = self.find(parent, "ListItem", hidden=True)
        return len(entries) == 1 and self.api.CompareElements(entries[0], item)

    def value(self, node):
        pattern = self.pattern(node, "Value")
        return pattern.CurrentValue if pattern else None

    def content(self, node):
        value = self.value(node)
        if value is not None:
            return value.replace("\r\n", "\n").replace("\r", "\n")
        text = self.pattern(node, "Text")
        if text:
            return text.DocumentRange.GetText(10000).replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")

    def browser_items(self, root, role, *, hidden=False, limit=256, selected=False, tab_evidence=None):
        """Read chrome without enumerating controls inside each web page."""
        target = getattr(self.typ, "UIA_" + role + "ControlTypeId")
        if root.CurrentControlType != 50032:
            return None
        cond = self.api.CreatePropertyCondition(30003, 50030)
        if tab_evidence is not None:
            # One pruned walk collects the document roots and the browser's
            # selected tabs at the same time. Never visit page descendants.
            tab = self.api.CreateAndCondition(
                self.api.CreatePropertyCondition(30003, 50019),
                self.api.CreatePropertyCondition(self.typ.UIA_SelectionItemIsSelectedPropertyId, True))
            cond = self.api.CreateOrCondition(cond, tab)
        for kind in {50032, target} - {50030}:
            part = self.api.CreatePropertyCondition(30003, kind)
            if selected and kind == target:
                part = self.api.CreateAndCondition(
                    part, self.api.CreatePropertyCondition(self.typ.UIA_SelectionItemIsSelectedPropertyId, True)
                )
            cond = self.api.CreateOrCondition(cond, part)
        cond = self.api.CreateAndCondition(self.api.ControlViewCondition, cond)
        walk = self.api.CreateTreeWalker(cond)
        rows = []
        seen = set()

        def visit(node, depth):
            if depth > 8:
                raise ValueError("unexpected chrome depth")
            child = walk.GetFirstChildElement(node)
            while child:
                key = self.key(child)
                if not key or key in seen or len(seen) >= limit:
                    raise ValueError("ambiguous browser controls")
                seen.add(key)
                parent = walk.GetParentElement(child)
                if not parent or not self.api.CompareElements(parent, node):
                    raise ValueError("browser changed")
                kind = child.CurrentControlType
                if kind == target and not child.CurrentIsPassword and (hidden or not child.CurrentIsOffscreen):
                    rows.append(child)
                if tab_evidence is not None and kind == 50019:
                    if not child.CurrentIsPassword:
                        tab_evidence.append(child)
                    # Some providers put their page beneath the tab itself.
                    visit(child, depth + 1)
                elif kind == 50032 or kind == 50021:
                    visit(child, depth + 1)
                child = walk.GetNextSiblingElement(child)

        visit(root, 0)
        return rows

    def selected_tabs(self, root):
        """Read selected browser chrome without fetching every inactive tab or page."""
        try:
            items = self.browser_items(root, "TabItem", hidden=True, limit=800, selected=True)
            if items:
                return items
        except (AttributeError, ValueError, COMError, OSError, TypeError):
            pass
        return browser_controls(self, root, "TabItem", hidden=True, limit=800)

    def document(self, win):
        root = self.root(win)
        outer = None
        selected_items = []
        if win.program in BROWSERS:
            if isinstance(self, Tree):
                try:
                    outer = self.browser_items(root, "Document", tab_evidence=selected_items)
                except (AttributeError, ValueError, COMError, OSError, TypeError):
                    pass
            if not outer:
                selected_items.clear()
                outer = browser_controls(self, root, "Document")
        if outer is None:
            docs = self.find(root, "Document")
            outer = [d for d in docs if not any(self.inside(d, other) for other in docs if other is not d)]
        if len(outer) < 2 or win.program not in BROWSERS:
            return unique(outer)
        # A side panel or a split view exposes multiple top-level documents.
        # Require agreement between the browser chrome and the document.
        # Never resolve ambiguous titles by ordering or by body focus alone.
        selected = []
        tabs = selected_items or (self.selected_tabs(root) if callable(getattr(type(self), "selected_tabs", None))
                                  else browser_controls(self, root, "TabItem", hidden=True, limit=800))
        for tab in tabs:
            state = self.pattern(tab, "SelectionItem")
            if state and state.CurrentIsSelected and not any(self.inside(tab, doc) for doc in outer):
                selected.append(tab.CurrentName or "")
        label = unique(selected)
        if not label:
            return None

        def named(d):
            name = (d.CurrentName or "").strip()
            return bool(
                name
                and (
                    label == name or re.match(r"^" + re.escape(name) + r"\s+[-\u2013\u2014|\u00b7]\s+", label)
                )
                and (win.title == name or win.title.startswith(name + " - "))
            )

        doc = unique(d for d in outer if named(d))
        if not doc or not win.current():
            return None
        focused = self.api.GetFocusedElement()
        if focused and any(self.inside(focused, other) for other in outer if other is not doc):
            return None
        return doc

    def address(self, win, document=None):
        if not win.current():
            return
        doc = document if document is not None else self.document(win)
        url = self.value(doc) if doc else None
        if not url or len(url) > 4096:
            return
        parts = urlsplit(url)
        if parts.scheme in ("http", "https") and parts.hostname and not parts.username and not parts.password:
            return url

    def invoke(self, node, valid, *, select=False):
        if (
            not node
            or node.CurrentIsOffscreen
            or not node.CurrentIsEnabled
            or node.CurrentIsPassword
            or not valid()
        ):
            return False
        pattern = self.pattern(node, "SelectionItem") if select else None
        if pattern and valid():
            pattern.Select()
            return True
        pattern = self.pattern(node, "Invoke")
        if pattern and valid():
            pattern.Invoke()
            return True
        pattern = self.pattern(node, "LegacyIAccessible")
        if pattern and pattern.CurrentDefaultAction and valid():
            pattern.DoDefaultAction()
            return True
        return False


def revoke():
    global active
    with guard:
        if active and DLL:
            DLL.ff_revoke(ct.c_uint64(active))
        active = 0


def stored_text_range(pattern, content, span):
    """Read the same run after a provider collapses the selection. Never move the caret."""
    start, count = span
    phrase = content[start : start + count]
    if start < 0 or not 0 < count == len(phrase) or "\n" in phrase:
        return None
    rest = pattern.DocumentRange
    for _ in range(100):
        hit = rest.FindText(phrase, False, False)
        if not hit or hit.GetText(32769) != phrase:
            return None
        prefix = pattern.DocumentRange
        prefix.MoveEndpointByRange(1, hit, 0)
        left = prefix.GetText(32769).replace("\r\n", "\n").replace("\r", "\n")
        if left == content[:start]:
            return hit
        if len(left) >= start or not content.startswith(left + phrase):
            return None
        rest.MoveEndpointByRange(0, hit, 1)
    return None


def selection_matches(state, selector):
    """Prove a selection-only result independently when a native reply was lost."""
    if len(state) != 3 or not state[1] or selector.get("field", "").casefold() != "active editor":
        return False
    left, selected, right = state
    criteria = set(selector) - {"op", "field"}
    if criteria == {"offset", "result"}:
        # This position is issued by the native edit, never by the planner.
        return len(left) == selector["offset"] and selected == selector["result"]
    if criteria == {"text"}:
        return selector["text"] == selected and (left + selected + right).count(selected) == 1
    if criteria != {"line"} or "\n" in selected or selected != selected.strip():
        return False
    lines = left.split("\n")
    return (
        not lines[-1].strip()
        and not right.partition("\n")[0].strip()
        and 1 + sum(bool(line.strip()) for line in lines[:-1]) == selector["line"]
    )


def neighboring_points(pattern, attribute, state):
    """Measure a nearby run without selecting it or transferring text outside UIA."""
    left, _, right = state
    for reverse, side in ((False, right), (True, left)):
        # Search only on the desired side of the selection. A repeated word
        # elsewhere in the document is not evidence about this neighborhood.
        side = side[-512:] if reverse else side[:512]
        words = side.split()
        if not words:
            continue
        word = words[-1] if reverse else words[0]
        region = pattern.DocumentRange
        selected = pattern.GetSelection().GetElement(0)
        region.MoveEndpointByRange(int(reverse), selected, int(not reverse))
        run = region.FindText(word, reverse, False)
        if run and run.GetText(513) == word:
            points = run.GetAttributeValue(attribute)
            if type(points) in (int, float) and 0 < points < 10000:
                return float(points)


def spacing_anchor(content, step, caret):
    """Locate a whole nonblank line. Return its edge, or an already satisfied gap."""
    if "\u2028" in content or "\u2029" in content:
        return None
    lines = content.split("\n")
    matches = []
    ordinal = offset = 0
    for index, line in enumerate(lines):
        if line.strip():
            ordinal += 1
            if step.get("line", ordinal) == ordinal and step.get("text", line.strip()) == line.strip():
                matches.append((index, offset, ordinal))
        offset += len(line) + 1
    if len(matches) != 1:
        return None
    index, offset, ordinal = matches[0]
    after = step["spacing"] == "after"
    adjacent = index + (1 if after else -1)
    if 0 <= adjacent < len(lines) and not lines[adjacent].strip():
        return ordinal, None, None
    edge = offset + (len(lines[index]) if after else 0)
    # Either side of the same separator gives the identical document.
    if caret == edge + (1 if after else -1) and 0 <= adjacent < len(lines):
        edge = caret
    return ordinal, edge, (offset, len(lines[index]))


def line_transition(content, step, caret):
    """Predict the new nonblank ordinal and the sole allowed caret insertion."""
    if "insert_line" not in step:
        anchor = spacing_anchor(content, step, caret)
        return (*anchor, step["spacing"], "\n") if anchor else None
    if "\u2028" in content or "\u2029" in content:
        return None
    # Use the actual line edge, even beside a gap. A blank-line operation
    # may use either side of a separator, adding words cannot.
    ordinal = offset = 0
    lines = content.split("\n")
    anchor_line = step["line"]
    if anchor_line == -1 and step["side"] == "after":
        anchor_line = sum(bool(line.strip()) for line in lines)
    for line in lines:
        if line.strip():
            ordinal += 1
            if ordinal == anchor_line:
                side = step["side"]
                after = side == "after"
                edge = offset + (len(line) if after else 0)
                text = step["insert_line"]
                if text == line.strip():
                    return None
                if step.get("spacing") == "before":
                    text = "\n" + text
                if step.get("spacing") == "after":
                    text += "\n"
                delta = "\n" + text if after else text + "\n"
                result = ordinal + int(after)
                if result > 100 or len(content) + len(delta) > 32768:
                    return None
                return result, edge, (offset, len(line)), side, delta
        offset += len(line) + 1
    return None


def passage_change(content, step, ordinal=None):
    """Resolve the same UTF-8 range for the monitor and the writer. No text leaves the adapter."""
    from freefall.live import selected_window as selection

    query = selection.passage_step(step, ordinal)
    query.pop("omit", None)
    if query.get("replacement"):
        query["select_result"] = True
    raw = json.dumps(query, ensure_ascii=False, separators=(",", ":")).encode()
    source = content.encode()
    with guard:
        fn = native_library().ff_replacement_span
        fn.argtypes = (ct.c_char_p, ct.c_size_t, ct.c_char_p, ct.c_size_t)
        fn.restype = ct.c_uint64
    span = fn(source, len(source), raw, len(raw))
    left, right = span >> 32, span & 0xFFFFFFFF
    if not 0 <= left < right <= len(source):
        return None
    replacement = step.get("replacement")
    if "omit" in step:
        replacement = selection.without_fragment(source[left:right].decode(), step["omit"])
        if replacement is None:
            return None
    return left, right, replacement


def expected_revisions(state, plan, operation, preview):
    """Predict only the document hashes reachable by this validated local proposal."""
    from freefall.live import selected_window as selection

    try:
        step = selection.parse_step(plan)
    except (selection.Stop, KeyError, TypeError, ValueError):
        return None
    if (
        step != plan
        or step["op"] != "edit"
        or not (selection.document_revision(step) or "spacing" in step
                or "size" in step and ("replacement" in step or "omit" in step or "insert_line" in step))
        or operation != ("resize_text" if "size" in step else "layout_text" if "spacing" in step else "edit")
        or selection.preview(step) != preview
    ):
        return None
    content = "".join(state)
    pending = []
    ordinal = None
    if "spacing" in step or "insert_line" in step:
        if len(state) != 2:
            return None
        anchor = line_transition(content, step, len(state[0]))
        if not anchor:
            return None
        ordinal, edge, _, _, delta = anchor
        if edge is not None:
            content = content[:edge] + delta + content[edge:]
            pending.append(hashlib.sha256(content.encode()).digest())
    if "replacement" in step or "omit" in step:
        change = passage_change(content, step, ordinal)
        if not change:
            return None
        left, right, replacement = change
        source = content.encode()
        result = source[:left] + replacement.encode() + source[right:]
        if result != source:
            pending.append(hashlib.sha256(result).digest())
    return tuple(pending)


def ensure_spacing(target, step, original, valid, insert):
    """At most one native multiline insertion. Return a receipt for the new document and same logical line."""
    owner = front()
    if (
        not owner
        or owner.key != original[0]
        or owner.key != (target.hwnd, target.pid, target.started)
        or not valid()
    ):
        return None
    if owner.program in SHELL | BROWSERS or owner.hosted:
        return None
    point = InsertionPoint(Tree(), owner)
    content = "".join(point.expected)
    if hashlib.sha256(content.encode()).digest() != original[1]:
        return None
    if len(point.expected) != 2:
        return None
    anchor = line_transition(content, step, len(point.expected[0]))
    if not anchor:
        return None
    ordinal, edge, span, direction, delta = anchor
    if "size" in step and ordinal > 100:
        # Keep the range representable by the native selector before changing the document.
        return None
    if edge is None:
        return (original, ordinal, False) if valid() and point.unchanged() else None
    child = point.node.CurrentNativeWindowHandle
    if not child or len(content) >= 32768 or not valid():
        return None
    parts = content[:edge], content[edge:]
    if parts != point.expected:
        pattern = point.tree.pattern(point.node, "Text")
        region = stored_text_range(pattern, content, span)
        if not region:
            return None
        side = int(direction == "after")
        region.MoveEndpointByRange(1 - side, region, side)
        if region.CompareEndpoints(0, region, 1) or not point.unchanged() or not valid():
            return None
        region.Select()

        def located():
            current = point.snapshot()
            if current == parts:
                return "ready"
            return None if current == point.expected else "changed"

        if until(valid, located, 0.22) != "ready":
            return None
    if point.snapshot() != parts or not valid():
        return None
    status = insert(int(child), delta) if "insert_line" in step else insert(int(child))
    if status not in (1, -2):
        return None
    wanted = parts[0] + delta, parts[1]

    def confirmed():
        current = point.snapshot()
        if current == wanted:
            return "ready"
        return None if current == parts else "changed"

    if until(valid, confirmed, 0.35) != "ready" or not valid() or not owner.current(False):
        return None
    digest = hashlib.sha256("".join(wanted).encode()).digest()
    return (owner.key, digest, None, None, False), ordinal, True


def selected_views(tree, owner):
    """Opaque active view identities only. An incomplete tab observation cannot prove continuity."""
    try:
        tabs = tree.find(tree.root(owner), "TabItem", hidden=True, limit=64)
        active = []
        for tab in tabs:
            pattern = tree.pattern(tab, "SelectionItem")
            if not pattern:
                return None
            if pattern.CurrentIsSelected:
                key = tree.key(tab)
                if not key or key in active:
                    return None
                active.append(key)
        if tabs and not active:
            return None
        return tuple(sorted(active))
    except Exception:
        return None


def editor_fingerprint(
    target, *, selected, prior=None, selector=None, sample=False, accept=None, prepare=None
):
    """Read a local witness and optionally derive a one-use edit from that exact snapshot."""
    owner = front()
    if (
        not owner
        or owner.key[:2] != (target.hwnd, target.pid)
        or owner.program in SHELL | BROWSERS
        or owner.hosted
    ):
        return None
    point = InsertionPoint(Tree(), owner, selection=True if selected else None)
    key = point.tree.key(point.node)
    if not key or not owner.current() or (accept is not None and not accept(key)):
        return None
    content = "".join(point.expected)
    digest = hashlib.sha256(content.encode("utf-8")).digest()
    if selector is not None and not selection_matches(point.expected, selector):
        return None
    # A style may rebuild the control. Only re-read a range when the original
    # foreground window and complete text digest match. Never restore focus.
    span = size = nearby = None
    whole_lines = False
    pattern = point.tree.pattern(point.node, "Text")
    measured_range = None
    if len(point.expected) == 3:
        left, chosen, right = point.expected
        span = (len(left), len(chosen))
        whole_lines = not left.rpartition("\n")[2].strip() and not right.partition("\n")[0].strip()
        measured_range = pattern.GetSelection().GetElement(0)
    elif prior and prior[:2] == (owner.key, digest) and prior[2]:
        measured_range = stored_text_range(pattern, content, prior[2])
        if measured_range:
            span = prior[2]
    if measured_range:
        try:
            measured = measured_range.GetAttributeValue(point.tree.typ.UIA_FontSizeAttributeId)
            if type(measured) in (float, int) and 0 < measured < 10000:
                size = float(measured)
        except Exception:
            pass
        if sample and size and len(point.expected) == 3:
            try:
                nearby = neighboring_points(pattern, point.tree.typ.UIA_FontSizeAttributeId, point.expected)
            except Exception:
                pass  # Missing comparison data does not invalidate the selected range.
        if point.snapshot(selection=None) != point.expected:
            return None
    if not owner.current():
        return None
    witness = owner.key, digest, span, size, whole_lines
    if prepare is not None:
        if selected or prior or selector or span or "omit" not in prepare:
            return None
        change = passage_change(content, prepare)
        if not change or not owner.current() or point.snapshot(selection=None) != point.expected:
            return None
        # This private step lasts only through the existing verified write.
        # Never return document text in a receipt, a model request, or a log.
        from freefall.live import selected_window as selection

        resolved = dict(prepare, replacement=change[2])
        del resolved["omit"]
        return witness, selection.parse_step(resolved)
    return (*witness, nearby) if nearby else witness


def editor_menu_label(raw):
    """Only native editor accelerators already available to the input owner.
    The accelerator describes a capability. It is never sent as keystrokes.
    """
    from freefall.live.selected_window import KEYS
    label, _, shortcut = raw.strip().partition("\t")
    label = label.strip()
    key = shortcut.strip().casefold()
    if (not key.startswith("ctrl+") or (key != "ctrl+n" and key not in KEYS)
            or not re.fullmatch(r"[\w][\w ()-]{0,39}", label) or PRIVATE_TITLE.search(label)
            or re.search(r"(?i)pass|security|credential|account|terminal|command|billing|checkout|pay|purchase|order|"
                         r"wallet|bank|card|login|sign|auth|submit|send|publish|share|upload|install|start|open|"
                         r"close|delete|remove|disable|allow|create user|admin|permission|protect|reset|power|"
                         r"erase|execute|run|connect|device|access|save|print|factory|shut|token|key|verify|exit", label)):
        return None
    return label, key


def editor_menu(tree, owner, focused, valid, choice):
    """Expose live accelerator-labelled commands only inside the owned menu.
    Popup handles, runtime IDs, process lifetimes and the focused parent
    must all survive a second observation before one semantic invocation.
    """
    restricted = os.environ.get("TENTAPILOT_ACCESS")
    if restricted is not None and not {"inspect","edit","interact"} <= set(restricted.split(",")):
        return []
    if not focused.CurrentHasKeyboardFocus or not permitted() or not valid():
        return []
    focus_key = tree.key(focused)
    root = tree.root(owner)
    if not focus_key or not tree.inside(focused, root):
        return []
    popup = unique(m for m in tree.find(root, "Menu", limit=8)
                   if m.CurrentProcessId == owner.pid and m.CurrentNativeWindowHandle
                   and m.CurrentIsEnabled and not m.CurrentIsPassword and not m.CurrentIsOffscreen)
    if not popup or not tree.key(popup):
        return []
    handle = popup.CurrentNativeWindowHandle
    if (handle == owner.hwnd or gui.GetAncestor(handle, 3) != owner.hwnd
            or win32process.GetWindowThreadProcessId(handle)[1] != owner.pid
            or not gui.IsWindowVisible(handle) or not (popup.CurrentName or "").strip()
            or PRIVATE_TITLE.search(popup.CurrentName)
            or not (popup.CurrentName == focused.CurrentName or tree.inside(focused, popup))):
        return []

    def hit(item):
        r = item.CurrentBoundingRectangle
        return (r.right > r.left and r.bottom > r.top and
                gui.WindowFromPoint(((r.left + r.right)//2, (r.top + r.bottom)//2)) == handle)

    commands = []
    for item in tree.find(popup, "MenuItem", limit=96):
        if (not item.CurrentIsEnabled or item.CurrentIsPassword or item.CurrentIsOffscreen
                or item.CurrentProcessId != owner.pid or not tree.key(item)):
            continue
        command = editor_menu_label(item.CurrentName or "")
        if not command or not hit(item):
            continue
        pattern = tree.pattern(item, "Invoke")
        if pattern and not tree.pattern(item, "ExpandCollapse"):
            key = ("native_menu", owner.key, handle, tree.key(popup), focus_key, tree.key(item), command[1])
            commands.append((command[0],key,pattern,item))
    if not valid() or not owner.current() or not permitted():
        return []
    if choice is None:
        return [(label,key,False) for label,key,_,_ in commands[:24]]
    matches = [(p,e) for label,key,p,e in commands if (label,key) == choice]
    if len(matches) != 1:
        return []
    pattern, item = matches[0]
    if (not tree.api.CompareElements(focused, tree.api.GetFocusedElement())
            or not tree.inside(item,popup) or not hit(item) or not gui.IsWindowVisible(handle)
            or not item.CurrentIsEnabled or item.CurrentIsPassword or item.CurrentIsOffscreen
            or editor_menu_label(item.CurrentName or "") != (choice[0], choice[1][-1])
            or not valid() or not owner.current() or not permitted()):
        return []
    pattern.Invoke()
    # Dismissal proves activation only. The caller must observe the new
    # document or changed state before reporting a completed task.
    if until(valid, lambda: not gui.IsWindowVisible(handle), .4) and owner.current(False):
        return [(choice[0],choice[1],None)]
    return []


def focused_choices(target, valid, *, choice=None):
    """A transient list may live outside the main window's cached UIA subtree.

    Stay inside the focused list in a native, same-process, owned popup.
    Keep only runtime IDs between calls. Never invoke a button or use
    keyboard input when a list item is unavailable.
    """
    owner = front()
    if (
        not owner
        or owner.key[:2] != (target.hwnd, target.pid)
        or owner.program in SHELL | BROWSERS
        or owner.hosted
        or not valid()
    ):
        return []
    tree = Tree()
    focused = tree.api.GetFocusedElement()
    walker = tree.api.ControlViewWalker
    if not focused or focused.CurrentIsPassword or focused.CurrentProcessId != owner.pid:
        return []
    if focused.CurrentControlType in (50009,50011):
        return editor_menu(tree,owner,focused,valid,choice)
    node = focused
    listing = popup = None
    for _ in range(20):
        if not node or node.CurrentProcessId != owner.pid or node.CurrentIsPassword:
            break
        if node.CurrentControlType == 50008 and listing is None:
            listing = node
        h = node.CurrentNativeWindowHandle
        if h:
            if h != owner.hwnd and gui.GetAncestor(h, 3) == owner.hwnd:
                popup = h
            if h == owner.hwnd or popup:
                break
        node = walker.GetParentElement(node)
    if not listing or not popup or win32process.GetWindowThreadProcessId(popup)[1] != owner.pid:
        return []

    # A UIA list can be parented to an invisible input-site child.
    # Attest the actual list surface independently of that proxy.
    def visible_site(element):
        if element.CurrentIsOffscreen or not element.CurrentIsEnabled:
            return None
        r = element.CurrentBoundingRectangle
        if r.right <= r.left or r.bottom <= r.top:
            return None
        site = gui.WindowFromPoint(((r.left + r.right) // 2, (r.top + r.bottom) // 2))
        if (
            not site
            or not gui.IsWindowVisible(site)
            or gui.GetAncestor(site, 3) != owner.hwnd
            or win32process.GetWindowThreadProcessId(site)[1] != owner.pid
        ):
            return None
        return site

    popup = visible_site(listing)
    if not popup or not focused.CurrentHasKeyboardFocus or not valid():
        return []
    rows = []
    for item in tree.find(listing, "ListItem", limit=32):
        if item.CurrentProcessId != owner.pid or item.CurrentIsPassword or not item.CurrentIsEnabled:
            continue
        label = (item.CurrentName or "").strip()
        if (
            not re.fullmatch(r"[\w .+()-]{1,52}", label)
            or PRIVATE_TITLE.search(label)
            or re.search(
                r"(?i)\b(send|delete|close|open|install|execute|remove|save|run|upload|publish|login|sign|reset|account|security|password|admin|payment|share|confirm|allow|disable|exit|start|enable|connect|download|purchase|pay|token|key)\b",
                label,
            )
        ):
            continue
        if visible_site(item) != popup:
            continue
        selection = tree.pattern(item, "SelectionItem")
        if not selection:
            continue
        key = (owner.key, popup, tree.key(listing), tree.key(item))
        if not key[-1] or not key[-2]:
            continue
        rows.append((label, key, bool(selection.CurrentIsSelected), selection, item))
    if not valid() or not owner.current():
        return []
    if choice is None:
        return [(a, b, c) for a, b, c, _, _ in rows]
    label, key = choice
    found = [(s, item) for a, b, _, s, item in rows if (a, b) == choice]
    if len(found) != 1 or not tree.inside(tree.api.GetFocusedElement(), listing):
        return []
    pattern, item = found[0]
    invoke = tree.pattern(item, "Invoke")
    if not valid() or not owner.current() or visible_site(item) != popup:
        return []
    # Selection alone can be just a highlight. Use one semantic activation
    # when supported. A vanished popup proves dismissal, not a document edit.
    if invoke:
        invoke.Invoke()
        deadline = time.monotonic() + 0.4
        while valid() and owner.current():
            if not gui.IsWindowVisible(popup):
                return [(label, key, None)]
            if time.monotonic() >= deadline:
                break
            time.sleep(0.012)
    elif not pattern.CurrentIsSelected:
        pattern.Select()
    if not valid() or not owner.current() or not pattern.CurrentIsSelected:
        return []
    return [(label, key, True)]


class MissingCaret(PermissionError):
    """No focused editor. A protected or changed target never issues this signal."""


class InsertionPoint:
    """An in-memory, verified caret. Never re-focus or retry a partial key."""

    revision = None
    value_only = False
    verified_entry = None
    readback = "not started"

    @staticmethod
    def value_document(node):
        if node.CurrentControlType == 50030:
            return True
        aria = getattr(node, "CurrentAriaProperties", "") or ""
        return (node.CurrentControlType in (50004, 50025) and isinstance(aria, str)
                and bool(re.search(r"(?:^|;)\s*multiline=true\s*(?:;|$)", aria, re.I)))

    def __init__(self, tree, window, *, selection=False):
        self.tree, self.window = tree, window
        if window.program in SHELL or not window.current():
            raise PermissionError
        self.node = tree.api.GetFocusedElement()
        if not tree.inside(self.node, tree.root(window)):
            raise PermissionError
        self.expected = self.snapshot(selection=selection)

    def focused_editor(self):
        tree = self.tree
        node = tree.api.GetFocusedElement()
        if (
            not self.window.current(False)
            or not tree.api.CompareElements(self.node, node)
            or not node.CurrentHasKeyboardFocus
            or node.CurrentIsPassword
            or node.CurrentIsOffscreen
            or not node.CurrentIsEnabled
            or PRIVATE_TITLE.search(node.CurrentName or "")
            or re.search(
                "passcode|credit card|address (bar|and search)|verification code|card number",
                node.CurrentName or "",
                re.I,
            )
        ):
            raise PermissionError
        if node.CurrentControlType not in (50004, 50025, 50030):
            raise MissingCaret
        return node

    def snapshot(self, *, selection=False):
        tree = self.tree
        node = self.focused_editor()
        value = tree.pattern(node, "Value")
        pattern = tree.pattern(node, "Text")
        if (node.CurrentControlType == 50025 and not value) or (value and value.CurrentIsReadOnly):
            raise MissingCaret
        if not pattern:
            # A value-only editor has no caret. Only its proven empty state
            # can seed a single whole-value operation. Never synthesize keys.
            if value and selection is not True and self.value_document(node) and value.CurrentValue == "":
                self.value_only = True
                return "", ""
            raise MissingCaret
        selections = pattern.GetSelection()
        if selections.Length == 0:
            raise MissingCaret
        if selections.Length != 1:
            raise PermissionError
        caret = selections.GetElement(0)
        selected = bool(caret.CompareEndpoints(0, caret, 1))
        if (selection is not None and selection != selected) or caret.GetAttributeValue(40015) is True:
            raise PermissionError
        document = pattern.DocumentRange
        contents = document.GetText(32769)
        if len(contents) > 32768:
            raise PermissionError
        document.MoveEndpointByRange(1, caret, 0)
        prefix = document.GetText(32769)
        if not contents.startswith(prefix):
            raise PermissionError

        # TextPattern can expose CR, CRLF or LF for the same editor.
        def lines(text):
            return text.replace("\r\n", "\n").replace("\r", "\n")

        if selected:
            chosen = caret.GetText(32769)
            if not chosen or not contents.startswith(prefix + chosen):
                raise PermissionError
            return lines(prefix), lines(chosen), lines(contents[len(prefix + chosen) :])
        return lines(prefix), lines(contents[len(prefix) :])

    def move_to_edge(self, anchor, valid):
        # Collapse a live UIA range without replacing or retyping any neighbor.
        # Check both sides again before allowing the ordinary verified writer.
        if not valid() or not self.window.current() or not self.unchanged():
            return False
        document = "".join(self.expected)
        if len(self.expected) != 2 or anchor not in (("", document), (document, "")):
            return False
        if self.expected == anchor:
            return True
        pattern = self.tree.pattern(self.node, "Text")
        if not pattern:
            return False
        target = pattern.DocumentRange
        edge = 0 if not anchor[0] else 1
        target.MoveEndpointByRange(1 - edge, target, edge)
        if target.CompareEndpoints(0, target, 1) or not self.unchanged() or not valid():
            return False
        target.Select()

        def moved():
            if not self.window.current():
                return "changed"
            state = self.snapshot()
            if state == anchor:
                return "ready"
            return "changed" if state != self.expected else None

        # UIA may publish the caret asynchronously. Wait only while the
        # original state persists. Never issue a second selection or write.
        if until(valid, moved, 0.22) != "ready":
            return False
        self.expected = anchor
        return True

    def stage_revision(self, scope, identity, recent):
        document = "".join(self.expected)
        if scope == "selection" and len(self.expected) == 3:
            parts = self.expected
        elif scope == "document" and len(self.expected) in (2, 3):
            parts = ("", document, "")
        elif scope == "previous" and recent and len(self.expected) == 2:
            parts = recent.resolve(identity, document)
        else:
            return False
        if not parts or not parts[1]:
            return False
        left, target, right = parts
        self.revision = dict(before=left, target=target, after=right, selection=scope == "selection")
        return True

    def unchanged(self):
        if self.revision and len(self.expected) == 3:
            return self.snapshot(selection=True) == self.expected
        return self.snapshot() == self.expected

    def blank_provider(self, valid):
        """Writable UIA documents may expose no child HWND. Never replace existing text."""
        if self.revision or self.expected not in (("", ""), ("", "\n")) or not valid():
            return None
        if not self.value_document(self.node):
            return None
        value = self.tree.pattern(self.node, "Value")
        if (not value or value.CurrentIsReadOnly or value.CurrentValue not in ("", "\r", "\n", "\r\n")
                or not self.window.current() or not valid() or not self.unchanged()):
            return None
        return value

    def readable_document(self, valid):
        """Probe the same native multiline capability without requiring an insertion point."""
        child = self.node.CurrentNativeWindowHandle
        if not child or self.revision is not None:
            return self.blank_provider(valid) is not None
        request = dict(op="probe_document", child=int(child))
        return (
            native_edit(
                self.window,
                request,
                lambda: valid() and self.snapshot(selection=None) == self.expected,
                edit=True,
            )
            == 1 or self.blank_provider(valid) is not None
        )

    def multiline(self, valid, text=None):
        current = front()
        if not current or current.key != self.window.key:
            return False
        child = self.node.CurrentNativeWindowHandle
        if not child:
            return text is None and self.blank_provider(valid) is not None
        request = dict(op="insert_caret", child=int(child), text=text)
        if self.revision:
            request["revision"] = self.revision
        return (native_edit(current, request, lambda: valid() and self.unchanged(), edit=True) == 1
                or text is None and self.blank_provider(valid) is not None)

    def replace_range(self, text, valid):
        """Use a focused TextPattern range when the native multiline probe sent no input."""
        from freefall.live import selected_window as selection

        if not self.revision or not text or not text.isprintable() or not valid():
            return False
        left, old, right = (self.revision[k] for k in ("before", "target", "after"))
        if (not old.strip() or not old.isprintable() or len(old) > 800 or len(text) > 800
                or left + old + right != "".join(self.expected)):
            return False
        try:
            step = selection.parse_step(dict(op="edit", field="active editor", text=old, replacement=text))
        except selection.Stop:
            return False
        current = front()
        if current != self.window or not self.unchanged() or not valid():
            return False
        views = selected_views(self.tree, current)
        wanted = (left + text, right)
        if text != old:
            # Resolve the identical span with the writer's own range rules.
            # Duplicate phrases and narrower substring matches are not interchangeable.
            start = len(left.encode())
            if passage_change("".join(self.expected), step) != (start, start + len(old.encode()), text):
                return False

            def ready():
                return (valid() and current.current() and self.unchanged()
                        and (views is None or selected_views(self.tree, current) == views))

            if not ready():
                return False
            self.readback = "range"
            if native_edit(current, step, ready, edit=True) not in (1, -2):
                return False
        return self.confirm_entry(current, views, wanted, valid)

    def confirm_entry(self, owner, views, after, valid, *, whole_value=False):
        """Verify one bulk write by its complete effect, independent of the new caret."""
        expected = "".join(after)
        blank = self.expected in (("", ""), ("", "\n")) and (whole_value or "\n" in after[0])
        self.readback = "focus"

        def read():
            # A first edit can change the caption, move the caret or select
            # the new text. No title exception is allowed before the write.
            self.readback = "editor"
            if whole_value:
                node = self.focused_editor()
                value = self.tree.pattern(node, "Value")
                if not value or value.CurrentIsReadOnly or not self.value_document(node):
                    raise PermissionError
                text = value.CurrentValue.replace("\r\n", "\n").replace("\r", "\n")
                if text != after[0] and (self.value_only or text != after[0] + "\n"):
                    self.readback = "value"
                    return None
            state = (after[0], "") if self.value_only else self.snapshot(selection=None)
            content = "".join(state)
            # A blank document may expose a single terminal paragraph mark.
            # Never strip user text or accept a substring of the document.
            if content != expected and not (blank and content in (after[0], after[0] + "\n")):
                self.readback = "document"
                return None
            self.readback = "window"
            live = front()
            if (not live or live.key != owner.key or live.hosted != owner.hosted
                    or live.program != owner.program or not valid()):
                raise PermissionError
            self.readback = "view"
            if views is None:
                if live != owner:
                    raise PermissionError
            elif selected_views(self.tree, live) != views:
                raise PermissionError
            if not live.current():
                return None
            return live, state, (after[0], content[len(after[0]):])

        try:
            proof = until(lambda: valid() and owner.current(False), read, 0.35)
        except (COMError, PermissionError):
            return False
        if not proof:
            return False
        live, self.expected, span = proof
        self.verified_entry = live, span
        self.readback = "matched" if live == owner else "matched after caption change"
        self.revision = None
        return True

    def insert(self, character, valid, *, bulk=False):
        self.verified_entry = None
        self.readback = "not started"
        current = front()
        if not current or current.key != self.window.key or not valid() or not self.unchanged():
            return False
        if bulk and current != self.window:
            return False
        views = selected_views(self.tree, current) if bulk else None
        if self.revision:
            prefix, suffix = self.revision["before"], self.revision["after"]
        else:
            prefix, suffix = self.expected
        after = prefix + character, suffix

        def ready():
            return valid() and self.snapshot() == self.expected

        if self.value_only or self.revision or "\n" in character:
            provider = self.blank_provider(valid) if bulk and not self.revision else None
            if self.value_only and not provider:
                return False
            if provider is not None:
                # A single value operation avoids simulating Enter on a custom
                # control. Never fall through to keys after calling SetValue.
                if not ready() or not current.current() or provider.CurrentValue.strip("\r\n") or not valid():
                    return False
                provider.SetValue(character)
                return self.confirm_entry(current, views, after, valid, whole_value=True)
            if not self.multiline(valid, character):
                return False
        elif bulk:
            if native_edit(current, dict(op="type", text=character), ready, character=True, bulk=True) != 1:
                return False
        elif native_edit(current, dict(op="type", text=character), ready, character=True) != 1:
            return False

        if bulk:
            return self.confirm_entry(current, views, after, valid)

        def confirmed():
            state = self.snapshot()
            if state != self.expected and state != after:
                raise PermissionError
            return state == after

        if not until(valid, confirmed, 0.22):
            return False
        self.expected = after
        self.revision = None
        return True


def native_library():
    """Called under guard. Share the same packaged resolver with native input."""
    global DLL
    if DLL is None:
        DLL = ct.CDLL(str(BRAIN / "desktop/freefall_desktop.dll"))
    return DLL


def native_edit(win, request, valid, edit=False, *, character=False, bulk=False):
    from freefall.live.selected_window import Selection

    global active
    data = json.dumps(request, ensure_ascii=False).encode()
    if len(data) > 16384 or win.program in SHELL:
        return 0
    with guard:
        if active or not valid() or not win.current():
            return 0
        native_library()
        epoch = active = next(EPOCHS)
    try:
        sel = Selection(*win.key, epoch)
        fn = DLL.ff_edit if edit else DLL.ff_fill
        if character:
            text = request.get("text")
            if (
                request != dict(op="type", text=text)
                or not isinstance(text, str)
                or not 1 <= len(text) <= (800 if bulk else 1)
                or not text.isprintable()
                or DLL.ff_control_bounds(ct.byref(sel)) != 1
            ):
                return 0
            fn = DLL.ff_step_status
        return fn(ct.byref(sel), data, ct.c_size_t(len(data))) if valid() and win.current() else 0
    finally:
        with guard:
            if active == epoch:
                DLL.ff_revoke(ct.c_uint64(epoch))
                active = 0


def shortcut(keys, valid):
    """Only fixed local navigation keys. Abort when a modifier is held."""
    if keys not in ((0x5B,), (0x5B, 0x44), (0x0D,), (0x1B,), (0x09,), (16, 9), (17, 78)):
        return False
    if not valid() or any(user.GetAsyncKeyState(v) & 0x8000 for v in (16, 17, 18, 91, 92)):
        return False

    class Input(ct.Structure):
        _fields_ = [
            ("kind", wt.DWORD),
            ("align", wt.DWORD),
            ("key", wt.WORD),
            ("scan", wt.WORD),
            ("flags", wt.DWORD),
            ("rest", ct.c_byte * 24),
        ]

    rows = [Input(1, 0, k, 0, 0) for k in keys] + [Input(1, 0, k, 0, 2) for k in reversed(keys)]
    buf = (Input * len(rows))(*rows)
    return valid() and user.SendInput(len(rows), buf, ct.sizeof(Input)) == len(rows)
