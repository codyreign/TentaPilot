"""Window and tab discovery. Only local snapshots carry private identities."""

from dataclasses import dataclass
from pathlib import Path
import re
from _ctypes import COMError
import time
from urllib.parse import urlsplit

from . import local, platform_win as win
from .chrome import inspection, payload
from .transactions import (
    app_key,
    compact,
    stable_name,
    until,
    candidates,
    incomplete_target,
    active_prefix,
    observed_target,
)

ADDRESS = r"[a-z0-9][a-z0-9._%+\-]{0,63}@(?:[a-z0-9-]+\.)+[a-z]{2,63}"
# Tab titles are discovery hints, never permission to edit. Associate a
# service caption with an origin only from selected, address-checked tabs.
SEPARATOR = re.compile(r"\s+[-\u2013\u2014|\u00b7]\s+")


def title_parts(title):
    parts = SEPARATOR.split(title.strip())
    if parts and re.match(r"(?i)Memory (usage|saver)", parts[-1]):
        parts.pop()
    return parts


def account(title):
    parts = title_parts(title)
    if len(parts) < 2 or len(re.findall(ADDRESS, title, re.I)) != 1:
        return ""
    # An identity is a dedicated title segment, never part of a subject.
    slots = [v.casefold() for v in parts[-2:] if re.fullmatch(ADDRESS, v, re.I)]
    return win.unique(slots) or ""


def origin(url):
    try:
        u = urlsplit(url or "")
        if u.hostname and u.scheme == "https" and u.username is None and u.port in (None, 443):
            return "https://" + u.hostname + "/"
    except (ValueError, TypeError):
        pass
    return ""


def matches(url, requested):
    try:
        u = urlsplit(url if "://" in url else "https://" + url)
        t = urlsplit(requested)
        return (
            u.scheme == t.scheme == "https"
            and u.hostname == t.hostname
            and u.username is None
            and u.port in (443, None)
            and (t.path == "/" or t.path.rstrip("/") == u.path.rstrip("/"))
        )
    except (ValueError, TypeError):
        return False


def display_matches(location, site):
    # Some browsers omit www in a collapsed address bar. Only interpret
    # this as a discovery hint. The actual document URL must still match.
    if matches(location, site):
        return True
    return bool(
        location
        and "://" not in location
        and site.startswith("https://www.")
        and matches("www." + location, site)
    )


def caption_matches(title, site, aliases=()):
    host = urlsplit(site).hostname or ""
    label = title_parts(title)[-1].casefold() if title_parts(title) else ""
    return bool(
        label
        and re.sub(r"\s*\(\d+\)$", "", label) in {host, host.removeprefix("www.").split(".")[0], *aliases}
    )


@dataclass
class Tab:
    win: win.Window
    item: object
    label: str
    active: bool
    account: str = ""
    menu: bool = False


@dataclass(frozen=True, repr=False)
class Landing:
    """Local, read-only evidence. Never send a visited URL or tab identity to the planner."""

    owner: win.Window
    tab: tuple
    address: str
    account: str


class Navigator:
    def __init__(self, tree, valid, trace):
        self.tree = tree
        self.catalog = None
        self.valid = valid
        self.trace = trace
        self.pending = []
        self.inventory = []
        self.focus_hint = self.focused = None
        self.expires = 0
        self.site = self.scope = None
        self.browser = "default"
        self.mailbox = None
        self.landing = None
        self.pending_identity = None
        self.registered_windows = {}
        self.address_control = None

    def reset(self):
        self.pending = []
        self.inventory = []
        self.site = self.scope = self.mailbox = None
        self.browser = "default"
        self.focus_hint = self.focused = None
        self.landing = None
        self.pending_identity = None
        self.registered_windows.clear()
        self.address_control = None

    def surface_name(self, window):
        if not self.registered_windows:
            return window.name
        return self.registered_windows.get((window.key, getattr(window, "hosted", ())), window.name)

    def named_window(self, name):
        """Resolve one exact app identity without launching or matching document titles."""
        from freefall.live.desktop import app_name

        if not app_name(name) or not self.valid():
            return None
        key = name.casefold()
        matches = win.primary_windows([
            w for w in win.windows()
            if key in (self.surface_name(w).casefold(), w.name.casefold(), w.program.casefold())
        ])
        if len(matches) != 1 or matches[0].program in win.BROWSERS | win.SHELL or not self.valid():
            return None
        return matches[0]

    def inventory_list(self, query=""):
        rows = []
        self.inventory = []
        for w in win.windows():
            label = self.surface_name(w)
            if query and not any(app_key(query) in app_key(n) for n in (label, w.name, w.program)):
                continue
            if not re.fullmatch(r"[\w .&+()'-]{1,40}", label):
                continue
            screens = win.win32api.EnumDisplayMonitors()
            monitor = win.win32api.MonitorFromWindow(w.hwnd, 2)
            index = next((i + 1 for i, s in enumerate(screens) if int(s[0]) == int(monitor)), 1)
            self.inventory.append(w)
            rows.append(f"window {len(rows) + 1} - {label} - display {index}")
            if len(rows) == 32:
                break
        self.expires = time.monotonic() + 45
        return "apps " + payload(rows)

    def app(
        self, kind, name, early=False, reviewed=False, navigation_only=False, observe_only=False, launch=False
    ):
        name = name.strip().casefold()
        # A sound-alike or prefix may satisfy navigation, never a close request.
        self.focus_hint = self.focused = None
        if observe_only:
            if kind != "focus_window" or not (reviewed and navigation_only and self.valid()):
                return "name_miss"
            active = observed_target(
                name,
                win.windows(),
                win.windows,
                label=lambda w: w.name,
                active=lambda w: w.current(),
                key=lambda w: w.key,
            )
            if active and active.current() and self.valid():
                self.focus_hint = self.focused = active
                return "completed"
            return "name_miss"
        if kind == "focus_window" and re.fullmatch("window [0-9]+", name):
            i = int(name[7:]) - 1
            if (
                time.monotonic() < self.expires
                and 0 <= i < len(self.inventory)
                and self.focus(self.inventory[i])
                and self.inventory[i].reveal(self.valid)
            ):
                self.focused = self.inventory[i]
                return "completed"
            return "unavailable"
        key = app_key(name)
        if early and key:
            active = win.front()
            if active and any(
                app_key(label).startswith(key) and app_key(label) != key
                for label in (self.surface_name(active), active.program)
            ):
                # The user may still be saying a suffix, qualifier or version.
                # Leave the foreground intact until the full utterance arrives.
                return "name_miss"
        resolved = None
        if (
            kind in ("launch_installed", "new_installed", "open_app", "new_app")
            and name not in local.ROOTS
            and name not in {"start", "all_apps", "this_pc", "explorer"}
            and (not early or launch)
            and not reviewed
        ):
            warm = self.catalog is not None and self.catalog.ready()
            started = time.monotonic()
            resolved = local.registration(name, self.valid, exact_only=early, catalog=self.catalog)
            if self.catalog is not None:
                self.trace("app resolution", dict(indexReady=warm, matched=bool(resolved[0]),
                           ms=round(1000 * (time.monotonic() - started))))
            if not self.valid():
                return "blocked"
            if resolved[1] in ("blocked", "ambiguous"):
                return resolved[1]
        registration = resolved[0] if resolved else None
        if isinstance(registration, local.SystemLaunch):
            # These tools can have protected windows. Return only the launch
            # receipt; never attach to a different window by matching its title.
            if early or reviewed or kind=="focus_window":
                return "name_miss"
            return local.installed(name, self.valid, resolved)
        identities = {}
        executable = None
        if isinstance(registration, str) and "!" not in registration:
            # Classic AppsFolder IDs can differ from both display name and
            # executable. Resolve an independently registered App Path once.
            stem = registration.casefold()
            if re.fullmatch(r"[a-z0-9-]{2,50}", stem) and app_key(stem) in (key, app_key(name.split()[-1])):
                executable = local.program(stem)

        def matches_identity(w):
            if isinstance(registration, Path):
                return (local.belongs_to(w, registration, name)
                        or local.suite_window(w, registration, name))
            if isinstance(registration, str) and ("!" in registration or hasattr(w, "hosted")):
                identity = (w.key, w.hosted)
                if identity not in identities:
                    identities[identity] = win.application_id(w).casefold()
                if identities[identity] or "!" in registration:
                    return identities[identity] == registration.casefold()
                if executable:
                    return local.belongs_to(w, executable, name)
            return key in (app_key(self.surface_name(w)), app_key(w.name), app_key(w.program))

        def remember(target):
            self.focused = target
            if registration:
                self.registered_windows[(target.key, getattr(target, "hosted", ()))] = name

        # A request to reuse the already foreground product needs no
        # inventory. Verify a fresh registration and the live process, never
        # the window title. Speech previews still check for sibling windows.
        if self.catalog is not None and registration and not early and kind in ("open_app","launch_installed"):
            active = win.front()
            if active and matches_identity(active) and self.valid() and active.current():
                if not active.reveal(self.valid) or not self.valid() or not active.current():
                    return "unavailable"
                remember(active)
                self.trace("activation check", dict(foreground=True, inventory=False, confirmed=True), active)
                return "focused"

        started = time.monotonic()
        group = win.windows()
        if self.catalog is not None:
            self.trace("window inventory", dict(windows=len(group), ms=round(1000 * (time.monotonic()-started))))
        if self.registered_windows:
            present = {(w.key, getattr(w, "hosted", ())) for w in group}
            self.registered_windows = {k: v for k, v in self.registered_windows.items() if k in present}
        if kind not in ("new_app", "new_installed"):
            matches = win.primary_windows([w for w in group if matches_identity(w)])
            by_title = not matches
            if not matches and kind == "focus_window":
                matches = [
                    w for w in group if app_key(w.title) == key or w.title.casefold().endswith(" - " + name)
                ]
                if not matches and navigation_only and not early and not reviewed:
                    active = win.unique(w for w in group if w.current())
                    if (
                        active
                        and active_prefix(name, (w.name for w in group), active.name)
                        and self.valid()
                        and active.current()
                    ):
                        self.focus_hint = self.focused = active
                        self.trace("target satisfied", dict(evidence="active", identities=len(group)))
                        return "completed"
            if matches:
                if early and len(matches) != 1:
                    return "ambiguous"
                target = next((w for w in matches if w.current()), matches[0])
                target = self.activate_app(target, allow_title_change=not by_title)
                if not target or (not by_title and isinstance(registration, Path) and not matches_identity(target)):
                    return "unavailable"
                remember(target)
                # A focus_window operation already implies reuse. The worker
                # reserves the "focused" receipt for open-vs-launch decisions.
                return "completed" if kind == "focus_window" else "focused"
        if (early and (not launch or not registration)) or reviewed or kind == "focus_window":
            return "name_miss"
        before = {w.key for w in group}
        result = local.start(name, self.valid, resolved) if resolved else local.start(name, self.valid)
        if result != "completed" or name in local.ROOTS or name in {"start", "all_apps", "this_pc"}:
            return result

        # A successful spawn can leave the previous application in front.
        # Observe arrival, then focus only one new window with the requested
        # app identity. A document title alone must never identify a process.
        def arrived():
            # A single-instance app may fulfill an OS launch by foregrounding
            # an existing window. Reuse only an attested owner, never a title.
            live = win.windows()
            if registration and kind not in ("new_app", "new_installed"):
                active = win.unique(w for w in live if w.key in before and matches_identity(w) and w.current())
                if active:
                    return active
            candidates = [w for w in live if w.key not in before and matches_identity(w)]
            return next((w for w in candidates if w.current()), None) or win.unique(
                win.primary_windows(candidates)
            )

        target = until(self.valid, arrived, 10.0)
        if not target or not self.valid():
            self.trace("activation check", dict(reason="no matching window after launch"))
            return "unavailable"
        activated = self.activate_app(target)
        if not activated:
            # A startup window may hand off to a second window. Only an
            # observed arrival may replace it. Never launch or focus twice.
            def handed_off():
                rows = [w for w in win.windows() if w.key not in before and w.current() and matches_identity(w)]
                live = win.unique(rows)
                if live and self.valid() and live.reveal(self.valid) and live.current():
                    return live

            activated = until(self.valid, handed_off, 1.0)
            if not activated:
                self.trace("activation check", dict(reason="launched window did not gain focus"))
                return "unavailable"
        target = activated
        if isinstance(registration, Path) and not matches_identity(target):
            return "unavailable"
        remember(target)
        return "focused"

    def activate_app(self, target, *, allow_title_change=True):
        # A restoring tab or splash screen can change its title while the
        # app is gaining focus. Only activation may refresh the title.
        if self.focus(target) and target.current():
            return target if target.reveal(self.valid) else None
        if not allow_title_change or not self.valid():
            return None
        live = win.window(target.hwnd)
        if live and (live.key, live.hosted, live.program) == (target.key, target.hosted, target.program):
            if live.current() and self.valid() and live.reveal(self.valid):
                return live
            if live != target and self.focus(live) and live.current() and live.reveal(self.valid):
                return live
        return None

    def outside(self, element, root):
        walk = self.tree.api.ControlViewWalker
        for _ in range(48):
            element = walk.GetParentElement(element)
            if not element or element.CurrentControlType == 50030:
                return False
            if self.tree.api.CompareElements(element, root):
                return True
        return False

    def location(self, w):
        """Reuse one chrome locator, never an address or an origin decision."""
        tree = self.tree
        root = tree.root(w)

        def read(item):
            if (item.CurrentControlType != 50004 or item.CurrentIsPassword or item.CurrentHasKeyboardFocus
                    or not (item.CurrentClassName == "OmniboxViewViews"
                            or item.CurrentAutomationId in ("urlbar-input", "view_1012"))):
                return None
            # An ID or class can be imitated inside a web page. Re-prove
            # both toolbar ancestry and the exact window on every read.
            parent = item
            toolbar = False
            walk = tree.api.ControlViewWalker
            for _ in range(48):
                parent = walk.GetParentElement(parent)
                if not parent or parent.CurrentControlType == 50030:
                    break
                if tree.api.CompareElements(parent, root):
                    if toolbar and not item.CurrentHasKeyboardFocus:
                        return tree.value(item) or ""
                    break
                if parent.CurrentControlType == 50021:
                    toolbar = True
            return None

        cached = self.address_control
        if cached and cached[0] == w.key:
            try:
                value = read(cached[1])
                if value is not None:
                    return value
            except (COMError, OSError, ValueError, AttributeError):
                pass
        self.address_control = None
        for bar in win.browser_controls(tree, root, "ToolBar"):
            for item in tree.find(bar, "Edit"):
                value = read(item)
                if value is not None:
                    self.address_control = (w.key, item)
                    return value
        return ""

    def link_target(self, w, address, label, document=None):
        # Capture an independent, local postcondition before activation.
        # Never accept a model-provided URL as proof of where a link led.
        if not label or not origin(address):
            return None
        tree = self.tree
        try:
            doc = document if document is not None else tree.document(w)
            if not doc or tree.value(doc) != address:
                return None
            hits = tree.find(doc, "Hyperlink", label, limit=2)
            if len(hits) != 1 or not hits[0].CurrentIsEnabled:
                return None
            dest = tree.value(hits[0])
            if not dest or dest == address or origin(dest) != origin(address):
                return None
            return doc, dest
        except Exception:
            return None

    def active_tab_key(self, w):
        if callable(getattr(type(self.tree), "selected_tabs", None)) and w and w.current():
            root = self.tree.root(w)
            selected = []
            for item in self.tree.selected_tabs(root):
                state = self.tree.pattern(item, "SelectionItem")
                if state and state.CurrentIsSelected and self.outside(item, root):
                    label = item.CurrentName
                    if not label or win.PRIVATE_TITLE.search(label):
                        return None
                    selected.append(item)
            row = win.unique(selected)
            if row and self.valid() and w.current():
                return self.tree.key(row)
            return None
        tab = win.unique(row for row in self.tabs(hint="") if row.active and row.win == w)
        return self.tree.key(tab.item) if tab else None

    def tab_snapshot(self, w):
        """The selected browser tab at the start of speech. Keep identifiers and URL local."""
        if not w or w.program not in win.BROWSERS or not self.valid() or not w.current():
            return
        try:
            url = self.tree.address(w)
            if not origin(url) or not self.valid():
                return
            key = self.active_tab_key(w)
            if key and self.valid() and w.current():
                return w, key, url
        except (ValueError, OSError, AttributeError, COMError):
            return

    def close_tab(self, w, expected):
        """Invoke only a single observed browser tab's own close control."""
        if not expected or expected[0] != w or not self.valid() or not w.current():
            return "blocked"
        tree = self.tree
        before = expected[1]
        rows = self.tabs(hint="")
        target = win.unique(row for row in rows if row.win == w and row.active)
        if not target or tree.key(target.item) != before or re.search(r"(?i)\bpinned\s+tab\b", target.label):
            return "blocked"
        others = {tree.key(row.item) for row in rows if row.win == w and not row.active} - {before, None}
        if not others:
            return "blocked"
        # TabItem descendants of the document are excluded by tabs().
        # No global close shortcut and no window-level close fallback.
        close = win.unique(
            btn
            for btn in tree.find(target.item, "Button", limit=12)
            if re.fullmatch(r"close(?: tab)?", (btn.CurrentName or "").strip(), re.I)
            and btn.CurrentIsEnabled
            and not btn.CurrentIsOffscreen
            and not btn.CurrentIsPassword
        )
        if not close:
            return "blocked"

        def unchanged():
            if not self.valid() or not w.current() or not tree.inside(close, target.item):
                return False
            tabs = self.tabs(hint="")
            return (
                any(r.win == w and not r.active and tree.key(r.item) in others for r in tabs)
                and win.unique(tree.key(r.item) for r in tabs if r.win == w and r.active) == before
                and tree.address(w) == expected[2]
                and self.valid()
                and w.current()
            )

        if not tree.invoke(close, unchanged):
            return "blocked"

        def closed():
            now = win.front()
            if not now or now.key != w.key or now.program != w.program:
                return False
            tabs = [r for r in self.tabs(hint="") if r.win == now]
            return (
                all(tree.key(r.item) != before for r in tabs)
                and any(r.active and tree.key(r.item) in others for r in tabs)
                and now.current()
            )

        if not until(self.valid, closed, 1.5):
            return "unavailable"
        self.reset()
        return "completed"

    def watch_link(self, w, label):
        """Keep an expected destination local. The page title may change on arrival."""
        try:
            doc = self.tree.document(w)
            address = self.tree.address(w, doc) if doc else None
            link = self.link_target(w, address, label, doc) if address else None
            if link:
                tab = self.active_tab_key(w)
                if tab and self.valid() and w.current() and self.tree.value(doc) == address:
                    return w, tab, link[1]
        except Exception:
            pass
        return None

    def arrived_at_link(self, witness):
        # This is readback only. It never carries forward a document binding,
        # grants input permission, or accepts a redirected destination.
        w, tab, expected = witness

        def read():
            live = win.front()
            if not live or live.key != w.key or live.hosted != w.hosted:
                return "lost"
            if self.tree.address(live) != expected:
                return None
            return (
                "verified"
                if self.active_tab_key(live) == tab and live.current() and self.tree.address(live) == expected
                else "lost"
            )

        try:
            return until(self.valid, read, 0.65) == "verified"
        except Exception:
            return False

    def restore_page_focus(self, document, address, current):
        # Windows can regard a selected tab as focused while its page has
        # not received focus yet. Never blur a field, toolbar or dialog.
        try:
            tree = self.tree
            active = tree.api.GetFocusedElement()
            if (
                not active
                or not tree.api.CompareElements(document, active)
                or document.CurrentIsPassword
                or document.CurrentIsOffscreen
                or not document.CurrentIsKeyboardFocusable
                or not document.CurrentIsEnabled
                or tree.value(document) != address
                or not current()
            ):
                return False
            document.SetFocus()
            return (
                current()
                and tree.api.CompareElements(document, tree.api.GetFocusedElement())
                and (tree.value(document) == address)
            )
        except Exception:
            return False

    def web_action(self, link, w, address, data, label, current, *, document=None):
        proof = self.link_target(w, address, label, document)
        result = link.act(address, w.title, data, current)
        if (
            result.get("status") == "blocked"
            and document
            and current()
            and inspection(data)
            and self.restore_page_focus(document, address, current)
        ):
            return link.act(address, w.title, data, current)
        if not proof or result.get("status") != "uncertain":
            return result
        doc, expected = proof

        def arrived():
            active = self.tree.document(w)
            return (
                active
                and self.tree.api.CompareElements(doc, active)
                and self.tree.value(active) == expected
                and current()
            )

        try:
            if until(current, arrived, 0.35):
                return dict(status="ok", via="companion", code=1, rows=[], linked=True)
        except Exception:
            pass
        return result

    def site_document(self, w, site):
        """Bind both URL proofs to the document that will be queried."""
        if not (w and w.program in win.BROWSERS and w.current() and display_matches(self.location(w), site)):
            return
        doc = self.tree.document(w)
        url = self.tree.address(w, doc) if doc else None
        if url and matches(url, site) and w.current():
            return doc, url

    def active_site(self, w, site):
        if not (w and w.program in win.BROWSERS and w.current() and display_matches(self.location(w), site)):
            return False
        url = self.tree.address(w)
        return bool(url and matches(url, site) and w.current())

    def tabs(self, site=None, browser="default", hint=None, *, across=False):
        rows = []
        aliases = set()
        candidates_by_title = []
        for w in win.windows() if site or across else [win.front()]:
            if not self.valid():
                return []
            if (
                not w
                or (site or across)
                and (
                    w.program not in win.BROWSERS
                    or browser != "default"
                    and local.BROWSER_IMAGES.get(browser, browser) != w.program
                )
            ):
                continue
            root = self.tree.root(w)
            for item in win.browser_controls(self.tree, root, "TabItem", hidden=True, limit=800):
                if not self.outside(item, root):
                    continue
                label = item.CurrentName or ""
                if not label or win.PRIVATE_TITLE.search(label):
                    continue
                pattern = self.tree.pattern(item, "SelectionItem")
                if not pattern:
                    continue
                active = bool(pattern.CurrentIsSelected)
                row = Tab(w, item, label, active, account(label) if site else "")
                if not site:
                    if hint.casefold() in label.casefold() or compact(hint) == compact(label):
                        rows.append(row)
                elif active:
                    if display_matches(self.location(w), site):
                        rows.append(row)
                        parts = title_parts(label)
                        suffix = parts[-1] if parts else ""
                        if len(parts) > 1 and re.fullmatch(r"[\w .&'-]{2,50}", suffix):
                            aliases.add(suffix.casefold())
                    elif (
                        hint
                        and row.account
                        and caption_matches(label, site)
                        and (candidates(hint, [row.account], navigation=True)
                             or incomplete_target(hint, [row.account]))
                    ):
                        # Selected tabs in background windows can have a different
                        # signed-in host. Keep them for lookup and independent
                        # origin review. A clipped name alone must never focus.
                        rows.append(row)
                else:
                    candidates_by_title.append(row)
        rows.extend(r for r in candidates_by_title if caption_matches(r.label, site, aliases))
        rows.sort(key=lambda t: (not t.win.current(), not t.active))
        return rows

    def verified_owner(self, w, *, tab_key=None, site=None):
        if not w or w.program not in win.BROWSERS or not w.current():
            return ""
        site = site or self.scope or origin(self.tree.address(w))
        if not site or not self.active_site(w, site):
            return ""
        root = self.tree.root(w)
        owners = []
        for tab in win.browser_controls(self.tree, root, "TabItem", hidden=True, limit=800):
            if self.outside(tab, root):
                state = self.tree.pattern(tab, "SelectionItem")
                if state and state.CurrentIsSelected:
                    if tab_key is not None and self.tree.key(tab) != tab_key:
                        return ""
                    owners.append(account(tab.CurrentName or ""))
        if len(owners) != 1:
            return ""
        if owners[0]:
            return owners[0]
        # Never take document text alone as proof of a signed-in identity.
        # If the tab hides it, require the window title AND a single visible
        # profile control to agree on the exact address.
        parts = title_parts(w.title)
        if parts and app_key(parts[-1]).endswith(app_key(w.name)):
            parts.pop()
        caption = account(" | ".join(parts))
        if not caption:
            return ""
        doc = self.tree.document(w)
        if not doc:
            return ""
        choices = []
        for item in self.tree.find(doc, "Button", limit=1000):
            label = (item.CurrentName or "").casefold()
            if (
                item.CurrentIsPassword
                or not item.CurrentIsEnabled
                or item.CurrentIsOffscreen
                or not re.search(r"\b(?:account|profile|signed in as)\b", label)
                or re.search(r"\b(?:switch to|add|other|sign in|sign out|verify|expired)\b", label)
                or not self.tree.pattern(item, "ExpandCollapse")
            ):
                continue
            identity = win.unique(re.findall(ADDRESS, label))
            if identity:
                choices.append(identity)
        return (
            caption
            if (win.unique(choices) == caption and self.valid() and w.current() and self.active_site(w, site))
            else ""
        )

    def focus(self, window, row=None):
        if not self.valid():
            return False
        if window.current() or window.focus(self.valid):
            return window.reveal(self.valid) if window.hosted else self.valid()
        # SetForegroundWindow is advisory. Use the accessibility provider's
        # own focus operation on the same verified window, including hosted
        # apps. Require identity before and actual foreground after.
        if not self.valid() or window != win.window(window.hwnd):
            return False
        try:
            root = self.tree.root(window)
            if row and (
                row.menu or row.item.CurrentName != row.label or not self.tree.inside(row.item, root)
            ):
                return False
            if not self.valid():
                return False
            if window.hosted:
                child = self.tree.api.ElementFromHandle(window.hosted[0])
                if (
                    not child
                    or child.CurrentProcessId != window.hosted[1]
                    or not self.tree.inside(child, root)
                ):
                    return False
                root = child
            if window != win.window(window.hwnd) or not self.valid():
                return False
            root.SetFocus()
            if not window.current() and self.valid() and window == win.window(window.hwnd):
                win.user.BringWindowToTop(win.wt.HWND(window.hwnd))
            return bool(until(self.valid, window.current, 0.7)) and (
                not window.hosted or window.reveal(self.valid)
            )
        except Exception:
            return False

    def check_landing(self, landing, site):
        """Compare an independent public host prediction to the *same* live selection.

        There is deliberately no navigation fallback here. Even a correct
        prediction cannot authorize changing windows, tabs, URLs or accounts.
        """
        if not landing or site != origin(landing.address) or not self.valid():
            return "mail_unverified"

        def still_selected():
            try:
                w = win.front()
                # Only a transient read error merits another observation.
                # A changed target ends the comparison immediately.
                if (
                    not w
                    or w.key != landing.owner.key
                    or w.hosted != landing.owner.hosted
                    or w.program != landing.owner.program
                ):
                    return "changed"
                if (
                    self.tree.address(w) != landing.address
                    or self.verified_owner(w, tab_key=landing.tab, site=site) != landing.account
                    or self.tree.address(w) != landing.address
                    or not w.current()
                ):
                    return "changed"
                return w
            except COMError:
                return None

        live = until(self.valid, still_selected, 0.35)
        verified = bool(live and live != "changed" and self.valid())
        self.trace("navigation observation", dict(phase="site", verified=verified))
        if not verified:
            return "mail_unverified"
        self.scope, self.focused, self.mailbox = site, live, (live, landing.account)
        return "focused account"

    def pick(self, row, site, *, review_site=False):
        """Issue at most one selection. Settle from live state even if the provider detached."""
        tree = self.tree
        self.scope = site
        key = None
        phase = "current"
        recovered = False

        def verify():
            # Reacquire the foreground and the selected control. A caption
            # may change as the tab activates. A new process may not inherit it.
            nonlocal recovered
            try:
                w = row.win if phase == "current" and row.win.current() else win.front()
                if not w or not self.valid():
                    return
                if not row.menu and w is not row.win and (w.key != row.win.key or w.hosted != row.win.hosted):
                    return
                if not site:
                    if key is None or self.active_tab_key(w) != key:
                        return
                elif row.account:
                    owner = self.verified_owner(w, tab_key=key) if key is not None else self.verified_owner(w)
                    if owner != row.account:
                        # A named service may use a different host in its signed-in app.
                        # Neither a label nor an address discovered on the page is
                        # authority to accept that host. Offer only a local comparison.
                        if review_site and key and not owner and not row.menu:
                            address = self.tree.address(w)
                            actual = origin(address)
                            if (
                                actual
                                and actual != site
                                and self.valid()
                                and self.verified_owner(w, tab_key=key, site=actual) == row.account
                                and w.current()
                                and self.valid()
                                and self.tree.address(w) == address
                            ):
                                return Landing(w, key, address, row.account)
                        return
                elif not self.active_site(w, site) or key is not None and self.active_tab_key(w) != key:
                    return
                if not w.current() or not self.valid():
                    return
                return w
            except COMError:
                if not recovered:
                    self.trace("navigation observation", dict(phase="readback", provider="stale"))
                recovered = True

        try:
            if not self.valid():
                return "unavailable"
            if not row.menu and row.item is not None:
                key = tree.key(row.item)
                if not key:
                    return "unavailable"
            # An already selected destination needs no focus, click or picker.
            if row.menu or not row.active or not row.win.current():
                phase = "focus"
                if not self.focus(row.win, row):
                    return "unavailable"
                if row.menu:
                    if not self.active_site(row.win, site) or self.menu_identity(row.item) != row.account:
                        return "mail_unverified"
                    phase = "invoke"
                    if not tree.invoke(row.item, lambda: self.valid() and row.win.current()):
                        return "unavailable"
                elif not row.active:
                    phase = "selection"
                    if row.item.CurrentName != row.label or not tree.inside(row.item, tree.root(row.win)):
                        return "unavailable"
                    selected = tree.pattern(row.item, "SelectionItem")
                    if not selected or not self.valid() or not row.win.current() or tree.key(row.item) != key:
                        return "unavailable"
                    if not selected.CurrentIsSelected:
                        phase = "select"
                        selected.Select()
        except COMError:
            # A disappearing control is not a negative acknowledgement.
            # Never call focus, invoke or select a second time.
            recovered = True
            self.trace("navigation observation", dict(phase=phase, provider="stale"))
            if key is None and not row.active and not row.menu:
                return "mail_unverified" if row.account else "unavailable"

        observed = until(self.valid, verify, 8.5 if row.menu else 2.5 if site else 1.0)
        checking = isinstance(observed, Landing)
        self.trace(
            "navigation receipt",
            dict(
                verified=bool(observed) and not checking, recovered=recovered, phase=phase, siteCheck=checking
            ),
        )
        if not observed or not self.valid():
            return "mail_unverified" if row.account else "unavailable"
        if checking:
            self.landing = observed
            return "check_site"
        self.focused = observed
        if site and row.account:
            self.mailbox = observed, row.account
            return "focused account"
        return "focused"

    def menu_identity(self, node):
        name = node.CurrentName or ""
        if not self.scope or not matches(self.tree.value(node) or "", self.scope):
            return ""
        if re.search(
            r"sign(?:ed)?[ -]?(?:out|in)|log[ -]?in|expired|verify|add another|remove account|reauthenticate",
            name,
            re.I,
        ):
            return ""
        return win.unique(re.findall(ADDRESS, name.casefold())) or ""

    def picker(self, owner):
        w = owner.win
        tree = self.tree
        if not owner.account or self.verified_owner(w) != owner.account:
            return []

        def current():
            return self.valid() and w.current()

        doc = tree.document(w)

        # A popup is eligible only when its expandable trigger identifies
        # the verified owner. Never scan the ordinary content for addresses.
        def identity_controls(root):
            for control in tree.find(root, "Button", limit=1000):
                label = (control.CurrentName or "").casefold()
                state = tree.pattern(control, "ExpandCollapse") if owner.account in label else None
                if state and re.findall(ADDRESS, label) == [owner.account]:
                    yield control

        trigger = win.unique(identity_controls(doc))
        if not trigger or not current():
            return []
        state = tree.pattern(trigger, "ExpandCollapse")
        if state.CurrentExpandCollapseState != 1:
            state.Expand()

        def items():
            if not current() or not self.active_site(w, self.scope):
                return
            scopes = []
            for panel in (*tree.find(doc, "Document"), *tree.find(doc, "Menu"), *tree.find(doc, "Window")):
                if not panel.CurrentIsOffscreen and (
                    owner.account in (panel.CurrentName or "").casefold() or any(identity_controls(panel))
                ):
                    scopes.append(panel)
            if len(scopes) != 1:
                return
            panel = scopes[0]
            toggle = win.unique(identity_controls(panel))
            if toggle and not tree.api.CompareElements(toggle, trigger):
                disclosure = tree.pattern(toggle, "ExpandCollapse")
                if disclosure.CurrentExpandCollapseState == 0 and current():
                    disclosure.Expand()
                    return
            rows = []
            for link in tree.find(panel, "Hyperlink", limit=96):
                who = self.menu_identity(link)
                if who and who != owner.account:
                    rows.append(Tab(w, link, link.CurrentName, False, who, True))
            return rows or None

        return until(current, items, 1.6) or []

    def store(self, rows, site):
        self.pending = rows[:99]
        self.site = site
        self.expires = time.monotonic() + 45
        if site and any(r.account for r in rows):
            active = next((i + 1 for i, r in enumerate(self.pending) if r.active and r.win.current()), 0)
            return (
                ("accounts " if all(r.account for r in self.pending) else "mixed ")
                + str(len(self.pending))
                + (f" {active}" if active else "")
            )
        return "tabs " + str(len(self.pending))

    def navigation(self, kind, value, **flags):
        self.landing = self.focused = None
        pending, self.pending_identity = self.pending_identity, None
        hint = ""
        if kind in ("choose_tab", "choose_account"):
            if not self.pending or time.monotonic() > self.expires:
                return "unavailable"
            if kind == "choose_tab":
                index = int(value) - 1
                if not 0 <= index < len(self.pending):
                    return "unavailable"
                return self.pick(self.pending[index], self.site)
            if not self.site or not any(row.account for row in self.pending):
                return "unavailable"
            hint = value.split("\n")[0]
            browser, site = self.browser, self.site
        elif kind == "find_tab":
            rows = self.tabs(hint=value)
            if not rows and self.valid():
                rows = self.tabs(hint=value, across=True)
            return (
                "name_miss"
                if not rows
                else self.pick(rows[0], None)
                if len(rows) == 1
                else self.store(rows, None)
            )
        else:
            browser, site, *rest = value.split("\n")
            if rest:
                hint = rest[0]
        if not origin(site):
            return "blocked"
        self.scope = site
        self.browser = browser
        self.pending = []
        previous, self.mailbox = self.mailbox, None
        observe = flags.get("observe_only")
        if observe and not (
            kind == "open_website" and hint and flags.get("navigation_only") and flags.get("reviewed_name")
        ):
            return "blocked"
        if kind in ("new_tab", "new_website"):
            return (
                "completed"
                if local.launch(site, browser, self.valid, kind == "new_website")
                else "unavailable"
            )

        dependent = bool(kind == "open_website" and hint and flags.get("dependent_target") and not observe)
        if dependent and flags.get("reviewed_name") and (
            not pending or pending[:2] != (site, browser) or time.monotonic() > pending[3]
        ):
            return "no_account"
        review_site = bool(
            kind == "open_website"
            and hint
            and (dependent or flags.get("navigation_only")
                 and (flags.get("can_review_target") or flags.get("reviewed_name") and flags.get("can_review_site")))
            and not observe
            and site == origin(site)
        )

        def discover():
            # Rebuild the entire read once. A partial scan must never look
            # like an empty browser or justify opening a second destination.
            try:
                return snapshot()
            except COMError:
                self.trace("navigation observation", dict(phase="discovery", provider="stale"))
                if not self.valid():
                    raise
                return snapshot()

        def snapshot():
            rows = self.tabs(site, browser, hint) if review_site else self.tabs(site, browser)
            if not hint and not any(r.account for r in rows):
                return rows
            grouped = {}
            for r in rows:
                if hint and r.active and not r.account and r.win.current() and self.valid():
                    owner = self.verified_owner(r.win)
                    if owner:
                        r = Tab(r.win, r.item, r.label, True, owner)
                grouped.setdefault(r.account or (r.win.key, self.tree.key(r.item)), r)
            return list(grouped.values())

        rows = discover()
        self.trace("destination discovery", dict(candidates=len(rows), selected=sum(bool(r.active) for r in rows),
                                                 identified=sum(bool(r.account) for r in rows), review=review_site))
        # A background window may publish the identity only when activated.
        # This is allowed only for a final, requested navigation to a single
        # selected tab with an already matched origin. Never choose a tab here.
        if (
            hint
            and not observe
            and not flags.get("early")
            and not flags.get("reviewed_name")
            and len(rows) == 1
            and rows[0].active
            and not rows[0].account
            and not rows[0].win.current()
            and self.valid()
            and self.focus(rows[0].win, rows[0])
        ):
            rows = discover()
            if not rows:
                return "no_account"
        if not rows and not flags.get("early") and not flags.get("reviewed_name"):
            if not local.launch(site, browser, self.valid):
                return "unavailable"
            if not hint:
                return "completed"
            rows = until(self.valid, discover, 8.5) or []
        if not rows:
            return "no_account" if hint else "unavailable"
        if observe:
            # A divergent rereading can describe the existing selection.
            # It cannot focus a different window, choose a tab or open a picker.
            active = observed_target(
                hint,
                rows,
                discover,
                label=lambda r: r.account,
                active=lambda r: r.active and not r.menu and r.win.current(),
                key=lambda r: r.win.key,
            )
            if (
                active
                and self.valid()
                and self.verified_owner(active.win) == active.account
                and self.valid()
                and active.win.current()
            ):
                self.mailbox = active.win, active.account
                self.focused = active.win
                self.trace("target satisfied", dict(evidence="observed", identities=len(rows)))
                return "focused account"
            return "no_account"
        if flags.get("early") and len(rows) != 1:
            # Show the already-selected destination, if unambiguous, while
            # hearing the rest. Do not select another tab or an account.
            selected = win.unique(r for r in rows if r.active and not r.menu)
            if selected and self.valid() and (selected.win.current() or selected.win.focus(self.valid)):
                if selected.account and self.verified_owner(selected.win) == selected.account:
                    self.focused = selected.win
                    return "focused"
                if not selected.account and self.active_site(selected.win, site):
                    self.focused = selected.win
                    return "focused"
            return "ambiguous"
        if not hint:
            return self.pick(rows[0], site) if len(rows) == 1 else self.store(rows, site)
        nav = bool(flags.get("navigation_only") and not dependent)
        if dependent and not flags.get("reviewed_name"):
            # One unique prefix is evidence for an independent rereading
            # only. Do not move focus, choose a tab or open a menu yet.
            known=[r.account for r in rows]
            if incomplete_target(hint,known):
                hits=[name for name in known if name and incomplete_target(hint,[name])]
                self.trace("target refinement",dict(reason="prefix",identities=len(known),matches=len(hits)))
                if len(hits)==1 and all(known):
                    self.pending_identity = (site, browser, hits[0], time.monotonic()+15)
                    return "check_name"
                return "no_account"
        if (
            nav
            and flags.get("can_review_target")
            and not flags.get("reviewed_name")
            and incomplete_target(hint, (row.account for row in rows))
        ):
            # A prior successful focus and a fresh selection can prove a
            # no-op locally. Never change tabs or identities by prefix.
            if previous and self.valid():
                prior, identity = previous
                active = next(
                    (
                        r
                        for r in rows
                        if r.active
                        and not r.menu
                        and r.win.key == prior.key
                        and r.account == identity
                        and r.win.current()
                    ),
                    None,
                )
                if (
                    active
                    and active_prefix(hint, (row.account for row in rows), identity)
                    and self.verified_owner(active.win) == identity
                    and self.valid()
                ):
                    self.mailbox = active.win, identity
                    self.focused = active.win
                    self.trace("target satisfied", dict(evidence="active", identities=len(rows)))
                    return "focused account"
            # Leave the surface intact until the worker rereads this audio.
            self.trace("target refinement", dict(reason="prefix", identities=len(rows)))
            return "no_account"

        def identify(entries, again):
            earlier = [r.account for r in entries]
            hits = candidates(hint, earlier, navigation=nav)
            self.trace(
                "target lookup",
                dict(
                    identities=len(earlier),
                    unknown=earlier.count(""),
                    matches=len(hits),
                    windows=len({r.win.key for r in entries}),
                    address="@" in hint,
                ),
            )
            if len(hits) > 1:
                return self.store([r for r in entries if r.account in hits], site)
            if len(hits) == 1:
                fresh = again()
                key = stable_name(hint, earlier, [r.account for r in fresh], navigation=nav)
                if dependent and flags.get("reviewed_name") and key != pending[2]:
                    return "no_account"
                match = win.unique(r for r in fresh if key and key == r.account)
                if not match:
                    return "no_account"
                review = review_site and not match.menu and caption_matches(match.label, site)
                return self.pick(match, site, review_site=review)

        result = identify(rows, discover)
        if result:
            return result
        if dependent and flags.get("reviewed_name"):
            return "no_account"
        if nav and flags.get("can_review_target") and not flags.get("reviewed_name"):
            self.trace("target refinement", dict(reason="no_match", identities=len(rows)))
            return "no_account"
        owner = next((r for r in rows if r.active and r.account and not r.menu), None)
        # Do not leave a selected target to open an unrelated menu.
        if owner and owner.active and self.pick(owner, site) == "focused account":
            group = next((r for r in discover() if r.account == owner.account), None)
            if group:
                self.mailbox = None
                others = self.picker(group)
                if others:
                    return identify(others, lambda: self.picker(group)) or "no_account"
        return "no_account"
