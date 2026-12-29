"""Operations over observed controls, with scoped navigation and delivery receipts."""

import re
from _ctypes import COMError
from urllib.parse import parse_qsl, unquote_plus, urlsplit
from freefall.live.workflow import public_app_path
from . import platform_win as win, local
from .navigation import origin, account
from .transactions import candidates, compact, until


def expanded_title(query, caption, url):
    """Match ordered search terms with independently corroborated initialisms.
    This proves only search navigation, never identity or permission to edit.
    """
    ask = re.findall(r"\w+", query)
    title = re.findall(r"\w+", caption.casefold())
    path = re.findall(r"\w+", unquote_plus(urlsplit(url).path).casefold())
    if not ask or len(ask) > 48 or len(title) > 128 or len(path) > 256:
        return False
    if len({x.casefold() for x in ask if len(x) >= 4 and x.casefold() in path}) < 2:
        return False
    for start in range(len(title)):
        j = start
        expanded = False
        for token in ask:
            if j >= len(title):
                break
            if token.casefold() == title[j]:
                j += 1
                continue
            if not re.fullmatch("[A-Z]{2,4}", token):
                break
            span = title[j : j + len(token)]
            if (
                "".join(s[0] for s in span) != token.lower()
                or any(len(s) < 2 for s in span)
                or not any(path[i : i + len(span)] == span for i in range(len(path)))
            ):
                break
            expanded = True
            j += len(token)
        else:
            if expanded:
                return True
    return False


def result_destination(source, address, caption, query):
    """Readback only for a public portal routing to a results subdomain.

    Match a whole slug and title prefix. Never use this test to authorize
    further input, change an account, or construct a destination.
    """
    base = urlsplit(source).hostname
    dest = urlsplit(address)
    if not base or not origin(address) or not dest.hostname or dest.username or dest.password:
        return False
    parent = base.removeprefix("www.")
    if (parent.count(".") < 1 or dest.hostname == base or not dest.hostname.endswith("." + parent)
            or dest.hostname.count(".") != parent.count(".") + 1):
        return False
    def words(text):
        return re.findall(r"[^\W_]+", text.casefold())
    wanted = words(query)
    slug = words(unquote_plus(dest.path.rstrip("/").rsplit("/", 1)[-1]))
    if not wanted or not slug or words(caption)[:len(slug)] != slug:
        return False
    return wanted == slug or (len(slug) > 1 and len(slug[-1]) >= 4
                               and wanted == [*slug[:-1], slug[-1] + "s"])


def grouped_results(address, query, before, after):
    """A reflowed site may split the search terms across many text nodes.
    Require the requested query in the URL and two new, distinct linked rows.
    Used only after submission with a rechecked origin, field and document.
    """
    if not query or [v for _, v in parse_qsl(urlsplit(address).query) if v == query] != [query]:
        return False
    fresh = after - before
    links = {text for kind, text in fresh if kind == "Hyperlink" and len(text) >= 5}
    items = {text for kind, text in fresh if kind == "ListItem" and len(text) >= 12}
    if len(items) < 2 or len(links) < 2:
        return False
    linked, titles = set(), set()
    for item in items:
        for label in links:
            if len(item) >= len(label) + 4 and label in item:
                linked.add(item)
                titles.add(label)
                if len(linked) > 1 and len(titles) > 1:
                    return True
    return False


class Sites:
    def __init__(self, nav):
        self.nav = nav
        self.tree = nav.tree
        self.route = None
        self.search_redirect = None
        self.search_phase = "idle"
        self.library = None
        self.can_learn = lambda: False

    def matches_page(self, target, site, browser):
        return bool(
            target
            and (browser == "default" or local.browser_for(target) == browser)
            and self.nav.active_site(target, site)
        )

    def wait_page(self, site, browser):
        """Observe a requested navigation without opening or activating another tab."""

        def find():
            w = win.front()
            if self.matches_page(w, site, browser):
                return w

        return until(self.nav.valid, find, 7)

    def open_page(self, site, browser="default"):
        if not self.nav.valid():
            return
        w = win.front()
        if browser == "default":
            browser = local.browser_for(w)
        if self.matches_page(w, site, browser):
            return w
        status = self.nav.navigation("open_website", browser + "\n" + site)
        if status in ("completed", "focused"):
            return self.wait_page(site, browser)

    def open_result(self, w, value):
        """Follow one ranked result in this document. The planner chooses the page and category."""
        raw, _, category = value.partition(" ")
        if not (raw.isdecimal() and 1 <= int(raw) <= 100 and category in ("link", "video", "article")):
            return False
        if not w or w.program not in win.BROWSERS or not self.nav.valid() or not w.current():
            return False
        tree = self.tree
        page = tree.address(w)
        site = origin(page)
        if not site or not self.nav.active_site(w, site):
            return False

        def current():
            return self.nav.valid() and w.current() and tree.address(w) == page

        def pick():
            if not current():
                return
            found = {}
            for item in tree.find(tree.document(w), "Hyperlink", hidden=True, limit=1500):
                address = tree.value(item) or ""
                label = (item.CurrentName or "").strip()
                if (
                    not label
                    or origin(address) != site
                    or address.partition("#")[0] == page.partition("#")[0]
                    or not item.CurrentIsEnabled
                    or item.CurrentIsPassword
                    or re.search(
                        r"(?i)\b(?:sponsored|advertisement|promoted|subscribe|download|pay|delete|remove|order|purchase|checkout|login|logout|send|submit|unsubscribe)\b",
                        label + " " + address,
                    )
                ):
                    continue
                if category == "video" and not re.search(
                    r"(?i)\b(?:video|play|minutes?|seconds?|\d{1,3}:\d\d)\b", label
                ):
                    continue
                if category == "article" and not re.search(r"(?i)\b(?:article|read|story)\b", label):
                    continue
                found.setdefault(address, item)
                if len(found) == int(raw):
                    return address, item

        result = until(current, pick, 2)
        if not result:
            return False
        link, node = result
        if node.CurrentIsOffscreen:
            scroll = tree.pattern(node, "ScrollItem")
            if not scroll or not current():
                return False
            scroll.ScrollIntoView()

        def ready():
            again = pick()
            return bool(again and again[0] == link and tree.api.CompareElements(node, again[1]) and current())

        if not tree.invoke(node, ready):
            return False

        def arrived():
            now = win.front()
            if not now or now.key != w.key or now.hosted != w.hosted or tree.address(now) != link:
                return False
            if category == "video" and not any(
                re.match(r"(?i)pause\b", b.CurrentName or "") for b in tree.find(tree.document(now), "Button")
            ):
                return False
            self.nav.focused = now
            return True

        return bool(until(self.nav.valid, arrived, 6))

    def search_field(self, root, hint=None):
        """A learned role can accelerate discovery, never confer authority."""
        tree = self.tree
        # Fast path for a semantically declared, currently focused search
        # box in the same root. A stale or ambiguous hint is disposable.
        if hint in ("Edit", "ComboBox"):
            try:
                node = tree.api.GetFocusedElement()
                kind = {"Edit":50004, "ComboBox":50003}[hint]
                if (node and node.CurrentControlType == kind and node.CurrentHasKeyboardFocus
                        and node.CurrentIsEnabled and not node.CurrentIsOffscreen and not node.CurrentIsPassword
                        and (node.CurrentAriaRole or "").casefold() == "searchbox" and tree.inside(node, root)):
                    pattern = tree.pattern(node, "Value")
                    if pattern and not pattern.CurrentIsReadOnly:
                        return node
            except (COMError, OSError, AttributeError, ValueError):
                pass
        choices = []
        for kind in ("Edit", "ComboBox"):
            for item in tree.find(root, kind):
                if item.CurrentIsPassword or not item.CurrentIsEnabled or item.CurrentIsOffscreen:
                    continue
                role = (item.CurrentAriaRole or "").lower()
                if role != "searchbox" and not re.search(r"\bsearch\b", item.CurrentName or "", re.I):
                    continue
                pattern = tree.pattern(item, "Value")
                if pattern and not pattern.CurrentIsReadOnly:
                    choices.append(item)
            # Compound controls can expose both the inner edit and its parent.
            if choices:
                break
        return win.unique(e for e in choices if e.CurrentHasKeyboardFocus) or win.unique(choices)

    def reveal_search(self, root, verified):
        """Scroll one unambiguous offscreen search box, then let normal discovery rebind it."""
        tree = self.tree
        if not callable(getattr(type(tree), "find", None)):
            return
        try:
            candidates = []
            for kind in ("Edit", "ComboBox"):
                for item in tree.find(root, kind, hidden=True):
                    if (item.CurrentIsPassword or not item.CurrentIsEnabled
                            or (item.CurrentAriaRole or "").casefold() != "searchbox"):
                        continue
                    pattern = tree.pattern(item, "Value")
                    if pattern and not pattern.CurrentIsReadOnly:
                        candidates.append(item)
            box = win.unique(i for i in candidates if i.CurrentHasKeyboardFocus) or win.unique(candidates)
            if not box or not box.CurrentIsOffscreen or not tree.inside(box, root):
                return
            scroll = tree.pattern(box, "ScrollItem")
            if scroll and verified() and not box.CurrentIsPassword and box.CurrentIsOffscreen:
                scroll.ScrollIntoView()
        except (COMError, OSError, AttributeError, ValueError, TypeError):
            pass  # Detached/hidden controls cannot authorize focus or input.

    def search_submit(self, root, search, active):
        """Virtual focus can belong to a suggestion. Never press Enter on it."""
        tree = self.tree
        if not active or active.CurrentIsPassword or active.CurrentControlType != 50007:
            return
        group = search
        for _ in range(8):
            group = tree.api.ControlViewWalker.GetParentElement(group)
            if not group or tree.api.CompareElements(group, root):
                return
            if (group.CurrentAriaRole or "").casefold() != "search":
                continue
            if not tree.inside(active, group) or not tree.inside(group, root):
                return
            exact = self.search_field(group)
            if not exact or not tree.api.CompareElements(search, exact):
                return
            button = win.unique(
                b
                for b in tree.find(group, "Button", limit=32)
                if b.CurrentIsEnabled
                and not b.CurrentIsPassword
                and (b.CurrentName or "").casefold().strip() in ("search", "submit search", "run search")
            )
            return tree.pattern(button, "Invoke") if button else None

    def search_surface(self, w, query, site="", *, observed=None):
        """One target, one input, at most one submission. Read results on a fresh surface."""
        self.search_phase = "foreground"
        if not w or not self.nav.valid():
            return "blocked"
        tree = self.tree
        web = w.program in win.BROWSERS
        # A newly loaded tab can change title between locating the page
        # and resolving its field. A title alone is never a binding.
        changed = not w.current()
        if changed:
            live = win.front()
            if not (web and observed and live and live.key == w.key and live.hosted == w.hosted
                    and live.program == w.program and live.current() and self.nav.valid()):
                return "blocked"
            w = live
        if web:
            site = site or origin(tree.address(w))
            if not site:
                return "blocked"
        elif site or w.program in win.SHELL and not w.hosted:
            return "blocked"

        def current():
            now = win.front() if self.nav.valid() else None
            if now and now.key == w.key and now.hosted == w.hosted:
                return now

        def bind(now):
            if not now or not self.nav.valid():
                return
            if not web:
                return tree.root(now), ""
            if callable(getattr(type(self.nav), "site_document", None)):
                return self.nav.site_document(now, site)
            if self.nav.active_site(now, site):
                return tree.document(now), tree.address(now)

        self.search_phase = "document"
        initial_page = observed or bind(w)
        if changed:
            check = bind(w)
            if not (check and check[1] == observed[1] and tree.api.CompareElements(check[0], observed[0])):
                return "blocked"
        if not initial_page:
            return "blocked"
        original, before = initial_page

        def same_document():
            if not self.nav.valid() or not w.current():
                return False
            # Poll only the pinned URL and focus. Before each mutation,
            # independently re-resolve the foreground document AND chrome.
            return bool((not web or tree.address(w, original) == before)
                        and self.nav.valid() and w.current())

        def verified():
            if not same_document():
                return False
            fresh = bind(w)
            return bool(fresh and fresh[1] == before and tree.api.CompareElements(fresh[0], original)
                        and self.nav.valid() and w.current())

        self.search_phase = "field"
        scope = w.program + (" " + (urlsplit(site).hostname or "") if web else "")
        hint = None
        try:
            if self.library and self.can_learn():
                hint = self.library.control_hint(scope, "search")
        except Exception:
            pass  # Optional local discovery index must never block an action.
        def locate():
            return self.search_field(original, hint[1]) if hint and hint[1] else self.search_field(original)
        search = locate() if web and same_document() else None
        if web and not search and same_document():
            self.reveal_search(original, verified)
        if not search:
            search = until(same_document, locate, 1.2)
        if not search or not w.current():
            # Loading can change the caption. A fresh origin check, identical
            # URL and the very same UIA document are required to rebind it.
            fresh = current()
            if not web or not fresh:
                return "miss" if verified() else "blocked"
            w = fresh
            if not verified():
                return "blocked"
            search = locate()
            if not search:
                return "miss" if verified() else "blocked"
        role = {50004:"Edit", 50003:"ComboBox"}.get(getattr(search, "CurrentControlType", None))
        terms = set(re.findall(r"\w+", query.casefold()))

        def evidence(surface):
            rows = None
            if callable(getattr(type(tree), "result_labels", None)):
                try:
                    rows = tree.result_labels(surface)
                except (COMError, AttributeError, ValueError, TypeError, OSError):
                    pass
            if rows is None:
                rows = [(role, e.CurrentName or "")
                        for role in ("Hyperlink", "ListItem", "Text")
                        for e in tree.find(surface, role, limit=160, sample=True)
                        if not e.CurrentIsPassword and not e.CurrentIsOffscreen]
            labels = {(role, name[:1024].casefold()) for role, name in rows if name}
            return ({(role, name.casefold()) for role, name in rows
                     if name and terms <= set(re.findall(r"\w+", name.casefold()))}, labels)

        initial, baseline_rows = evidence(original)
        self.search_phase = "before_focus"
        if not verified():
            refreshed = current() if web else None
            if not refreshed:
                return "blocked"
            # A loading surface can temporarily have no address or no
            # selected document. Retry only absent evidence, and only before
            # any focus/input. A different URL, document or window is final.
            w = refreshed
            def recover():
                nonlocal w
                live = current()
                if not live or live.program != w.program:
                    return ("changed",)
                w = live
                address = tree.address(w, original)
                if address and address != before:
                    return ("changed",)
                page = bind(w)
                if not page or not address:
                    return None
                if page[1] != before or not tree.api.CompareElements(page[0], original):
                    return ("changed",)
                fresh = locate()
                if fresh and fresh.CurrentName == search.CurrentName and tree.api.CompareElements(fresh, search):
                    return ("ready", fresh)
                return ("changed",) if fresh else None
            proof = until(self.nav.valid, recover, .40)
            if not proof or proof[0] != "ready" or not verified():
                self.search_phase = "changed" if proof and proof[0] == "changed" else "unsettled"
                return "blocked"
            search = proof[1]
        label = search.CurrentName
        # A repeated search can be complete without a navigation event.
        # Require independent URL, visible result, title and exact field
        # agreement. Never treat an input echo or a prior tab title as proof.
        if (web and initial and terms and terms <= set(re.findall(r"\w+", getattr(w, "title", "").casefold()))
                and any(value == query for _, value in parse_qsl(urlsplit(before).query))
                and tree.value(search) == query and verified()):
            self.nav.focused = w
            return "completed"

        # Focus can settle before the tab caption does. Tolerate missing
        # observations, never a different document, origin or process. No
        # refocus, input or submission is replayed during this read-only wait.
        changed_after_focus = False
        def input_alive():
            return not changed_after_focus and self.nav.valid() and (web or w.current())

        def input_bound():
            nonlocal w, changed_after_focus
            if not web:
                return same_document()
            live = w if w.current() else current()
            if not live or live.program != w.program:
                changed_after_focus = True
                return False
            address = tree.address(live, original)
            if address and address != before:
                changed_after_focus = True
                return False
            if live is not w:
                fresh = bind(live)
                if not fresh:
                    return False
                if fresh[1] != before or not tree.api.CompareElements(fresh[0], original):
                    changed_after_focus = True
                    return False
                w = live
            return address == before and self.nav.valid() and w.current()

        def refresh():
            # An editor can be rebuilt when it receives focus. Resolve the
            # unique role again within the same document, never across tabs.
            nonlocal search
            if not same_document():
                return False
            try:
                fresh = self.search_field(original)
                if not fresh or fresh.CurrentName != label or not fresh.CurrentHasKeyboardFocus:
                    return False
                if not tree.api.CompareElements(fresh, tree.api.GetFocusedElement()):
                    return False
            except COMError:
                return False
            search = fresh
            return True

        try:
            search.SetFocus()
        except COMError:
            if not until(input_alive, lambda: input_bound() and refresh(), .6):
                return "miss" if verified() else "blocked"

        def focused():
            try:
                return bool(
                    search.CurrentHasKeyboardFocus
                    and not search.CurrentIsPassword
                    and tree.api.CompareElements(search, tree.api.GetFocusedElement())
                    and same_document()
                )
            except COMError:
                return refresh()

        def writable():
            # A suggest box may transfer virtual focus to a list item. A
            # ValuePattern write is addressed to the original field, never
            # the popup. Keyboard submission still requires exact focus.
            if focused():
                return True
            active = tree.api.GetFocusedElement()
            if not active or active.CurrentIsPassword:
                return False
            if active.CurrentControlType in (50003, 50004):
                # A replaced but still readable placeholder can stay in
                # the UIA cache. Prefer its uniquely focused successor.
                return refresh()
            if (
                active.CurrentControlType != 50007
                or not same_document()
                or search.CurrentIsPassword
                or not search.CurrentIsEnabled
            ):
                return False
            if not tree.inside(active, original) or not tree.inside(search, original):
                return False
            linked = tree.linked_choices(search, original)
            if any(tree.api.CompareElements(active, item) for item in linked):
                return True
            # Without ControllerFor, only a unique, re-resolved field can
            # receive a directed write. No keys go to a suggestion.
            exact = self.search_field(original)
            return bool(
                exact
                and search.CurrentControlType == 50003
                and tree.api.CompareElements(exact, search)
                and same_document()
            )

        def ready_for_value():
            try:
                return input_bound() and writable()
            except COMError:
                return input_bound() and refresh()

        if not until(input_alive, ready_for_value, 1.2):
            return "miss" if input_alive() and verified() else "blocked"
        def input_target():
            try:
                if not input_bound() or not writable():
                    return
                if tree.value(search) == query:
                    return (True, None) if verified() else None
                # Resolve the directed ValuePattern only after the last
                # possible focus rebinding. Never write to a stale object.
                if not verified() or not writable():
                    return
                value = tree.pattern(search, "Value")
                if value and not value.CurrentIsReadOnly and same_document():
                    return False, value
            except COMError:
                refresh()

        self.search_phase = "before_input"
        target = until(input_alive, input_target, .8)
        if changed_after_focus or (target and not same_document()):
            self.search_phase = "changed"
            return "blocked"
        if not target:
            # Only a proven zero-input miss may offer another capability.
            return "miss" if verified() else "blocked"
        self.search_phase = "readback"
        if not target[0]:
            try:
                target[1].SetValue(query)
            except COMError:
                # Detached during SetValue. Only readback can settle it.
                # No repeat, including when the provider lost the reply.
                pass

        # A dynamic field can be rebuilt or publish its value late. Poll
        # only its readback. Never rewrite the field on a timeout.
        def entered():
            try:
                return writable() and tree.value(search) == query
            except COMError:
                return False

        if not until(lambda: self.nav.valid() and w.current(), entered, 2.25):
            return "unavailable"

        def results():
            now = current()
            if not now:
                return False
            # During a full navigation, avoid re-enumerating the departing
            # control tree. A replaced address is never permission for input.
            if web and now == w:
                try:
                    if tree.address(now, original) == before and not evidence(original)[0] - initial:
                        return False
                except (COMError, ValueError):
                    # A replacement page can retain the old window title.
                    # Resolve from fresh chrome instead of polling a dead handle.
                    pass
            page = bind(now)
            if not page:
                if (not web or not site or now == w or not self.nav.valid()
                        or not callable(getattr(type(self.nav), "site_document", None))):
                    return False
                address = tree.address(now)
                if (not address or not result_destination(site, address, now.title, query)
                        or not (proof := self.nav.site_document(now, origin(address)))
                        or proof[1] != address or current() != now):
                    return False
                self.nav.focused = now
                return True
            surface, url = page
            if current() != now:
                return False
            # Navigation often changes the URL and echoes the new field
            # long before the page leaves its old results. Wait for a
            # matching title or changed result content on that document.
            changed = web and url != before
            caption = getattr(now, "title", "")
            titled = (
                changed
                and caption != getattr(w, "title", "")
                and (
                    terms <= set(re.findall(r"\w+", caption.casefold()))
                    or expanded_title(query, caption, url)
                )
            )
            if not titled:
                # Don't walk every edit on the outgoing page just to see
                # whether it still echoes the query. Require new results first.
                hits, rows = evidence(surface)
                fresh = hits - initial
                if current() != now:
                    return False
                grouped = (changed and grouped_results(url, query, baseline_rows, rows)
                           and not any(value == query for _, value in parse_qsl(urlsplit(before).query)))
                if not fresh and not grouped:
                    return False
                new_field = self.search_field(surface)
                if (grouped and not new_field) or (new_field and tree.value(new_field) != query):
                    return False
                if (changed and not grouped and caption == getattr(w, "title", "")
                        and not any(role == "Hyperlink" for role, _ in fresh)):
                    return False
            if current() != now or (web and tree.address(now, surface) != url):
                return False
            if not titled and web:
                latest = bind(now)
                if not latest or latest[1] != url or not tree.api.CompareElements(surface, latest[0]):
                    return False
            self.nav.focused = now
            return True

        self.search_phase = "submit"
        if focused():
            if not verified() or not win.shortcut((13,), lambda: focused() and tree.value(search) == query):
                return "unavailable"
        else:
            active = tree.api.GetFocusedElement()
            submit = self.search_submit(original, search, active)
            if (
                not submit
                or not verified()
                or tree.value(search) != query
                or not tree.api.CompareElements(active, tree.api.GetFocusedElement())
            ):
                return "unavailable"
            submit.Invoke()

        # A path-scoped search can land on a different result path. Only
        # relax the path for readback after the last possible input.
        if web:
            site = origin(site)

        # A replaced document can temporarily expose no address. Wait only
        # for readback on the original foreground window, never re-submit.
        def arrived():
            try:
                return results()
            except (COMError, ValueError):
                return False

        def live():
            now = win.front()
            return self.nav.valid() and now and now.key == w.key and now.hosted == w.hosted

        self.search_phase = "results"
        if not until(live, arrived, 4):
            return "unavailable"
        try:
            if hint and role and self.can_learn() and live():
                self.library.control_hint(scope, "search", revision=hint[0], role=role,
                                          valid=lambda: self.can_learn() and live())
        except Exception:
            pass
        return "completed"

    def public_landing(self, w, alias):
        """Verify service name and path on both browser and document surfaces.
        Never pass a location, account parameter or page-derived URL to the planner.
        """
        if not alias or not w or not self.nav.valid() or w.program not in win.BROWSERS:
            return
        service = alias.rsplit("/", 1)[1]
        brand = urlsplit(alias).hostname.split(".")[1]
        if not {brand, service} <= set(re.findall("[a-z0-9-]+", w.title.casefold())):
            return
        snap = self.nav.tab_snapshot(w)
        if not snap or origin(snap[2]) != origin(alias):
            return
        path = urlsplit(snap[2]).path
        if path.split("/")[1:2] != [service] or not self.nav.active_site(w, snap[2]):
            return
        return snap

    def foreground_landing(self, previous, site, browser):
        """A URI launch can select a background tab without raising its window.

        Match one already selected tab in verified browser chrome. Never
        change the tab selection. The caller still verifies the actual URL
        and origin on the new foreground document before any input.
        """
        if not previous or not self.nav.valid() or not previous.current():
            return False
        rows = self.nav.tabs(site, browser)
        if not rows:
            return None  # The launched tab may not have published its address yet.
        if any(r.account or r.menu for r in rows):
            return False
        selected = [r for r in rows if r.active]
        if not selected:
            return None
        if len(selected) != 1:
            return False
        row = selected[0]
        if (row.win.key == previous.key or not self.nav.valid() or not previous.current()
                or not self.nav.focus(row.win, row)):
            return False
        return self.nav.valid() and row.win.current(False)

    def search_page(self, site, browser, *, binding=None):
        """Bind a requested public search to the full, locally verified origin."""

        candidate = public_app_path(site)

        def resolve(w, arrived=False):
            if not w or not self.nav.valid() or (browser != "default" and local.browser_for(w) != browser):
                return
            def confirmed(address):
                if binding is None or not callable(getattr(type(self.nav), "site_document", None)):
                    return self.nav.active_site(w, address)
                page = self.nav.site_document(w, address)
                if page:
                    binding[:] = [page]
                    return True
                return False
            if confirmed(site):
                return w, site
            # Only a root hostname may be displayed without its www prefix.
            # Both the chrome and document must attest the exact alternate.
            if site.count("/") == 3 and not site.startswith("https://www."):
                alias = "https://www." + site[len("https://") :]
                if confirmed(alias):
                    return w, alias

            if arrived and candidate and (snap := self.public_landing(w, candidate)):
                return w, candidate, snap

        previous = win.front()
        target = resolve(previous)
        if target:
            return target
        if not self.nav.valid():
            return
        status = self.nav.navigation("open_website", browser + "\n" + site)
        if (status.startswith("tabs ") and previous and previous.current() and self.nav.valid()
                and self.nav.pending and all(not r.account and not r.menu for r in self.nav.pending)):
            # Multiple caption hints do not identify a website. Prefer a
            # unique selected tab whose browser location matched. If none
            # matched, open the original public URL once in a fresh tab.
            # Never choose among accounts, select a title match or replay an input.
            selected = [r for r in self.nav.pending if r.active]
            if len(selected) == 1:
                if not self.nav.focus(selected[0].win, selected[0]):
                    return
                status = "focused"
            elif not selected:
                owners = {r.win.key: r.win for r in self.nav.pending}
                if len(owners) == 1 and isinstance(previous, win.Window) and previous.program not in win.BROWSERS:
                    owner = next(iter(owners.values()))
                    if not previous.current() or not self.nav.focus(owner):
                        return
                    previous = win.front()
                    if not previous or previous.key != owner.key:
                        return
                    if page := resolve(previous):
                        return page
                status = self.nav.navigation("new_tab", browser + "\n" + site)
        if status in ("completed", "focused"):
            attempted = False
            def landing():
                nonlocal attempted
                now = win.front()
                page = resolve(now, True)
                if (not page and not attempted and status == "completed" and previous and now == previous
                        and self.nav.valid() and isinstance(previous, win.Window)):
                    outcome = self.foreground_landing(previous, site, browser)
                    if outcome is not None:
                        attempted = True  # At most one focus attempt.
                    if outcome:
                        return resolve(win.front(), True)
                return page
            return until(self.nav.valid, landing, 7)
        if status == "unavailable" and self.nav.valid():
            # A late focus or canonical www landing can outlive the tab
            # selection receipt. Read once, requiring both origin proofs.
            # No retries, aliases from page content or account transfers.
            return resolve(win.front())

    def public_search(self, value, *, rebound=False):
        self.search_phase = "origin"
        browser, site, query = value.split("\n", 2)
        prior, self.search_redirect = self.search_redirect, None
        binding = []
        if rebound:
            # Only a fresh proposal, with its own authorization, may release
            # the exact original query. Never navigate if the tab changed.
            if not prior or prior[0] != value or self.public_landing(win.front(), site) != prior[1]:
                return "blocked"
            w, _, site = prior[1]
        else:
            page = self.search_page(site, browser, binding=binding)
            if not page:
                return "unavailable"
            if len(page) == 3:
                _, alias, snap = page
                self.search_redirect = ("\n".join((browser, alias, query)), snap)
                return "search_alias"
            w, site = page
        result = (self.search_surface(w, query, site, observed=binding[0]) if binding
                  else self.search_surface(w, query, site))
        if result == "miss" and self.nav.valid() and self.matches_page(w, site, browser):
            self.nav.focused = w
            return "name_miss"
        return result if result in ("completed", "blocked") else "unavailable"

    def search(self, value, cart):
        if not cart:
            return self.public_search(value) == "completed"
        browser, site, query = value.split("\n", 2)
        tree = self.tree
        w = self.open_page(site, browser)
        if not w or self.search_surface(w, query, site) != "completed":
            return False

        def active():
            now = win.front()
            return (
                self.nav.valid()
                and now
                and now.key == w.key
                and now.hosted == w.hosted
                and self.nav.active_site(now, site)
            )

        if not active():
            return False
        now = win.front()
        if not now or now.key != w.key or now.hosted != w.hosted:
            return False
        w = now
        terms = set(re.findall(r"[a-z0-9]+", query.lower()))
        # Only a unique exact product card and a single Add to cart control.
        # Never invoke checkout, buy, payment or confirmation controls.
        matches = []
        for row in tree.find(tree.document(w), "ListItem", limit=600):
            if not terms <= set(re.findall(r"[a-z0-9]+", (row.CurrentName or "").lower())):
                continue
            add = tree.named(row, "Add to Cart", "Add to cart")
            if add and add.CurrentControlType == 50000:
                matches.append(add)
        add = win.unique(matches)
        if not add or tree.named(tree.document(w), "Added to cart", "Added to Cart"):
            return False
        return bool(
            tree.invoke(add, active)
            and until(active, lambda: tree.named(tree.document(w), "Added to cart", "Added to Cart"), 3)
        )

    def conversation(self, w, kind, value, token, delivered, *, discover=False):
        """Select or deliver only within a verified conversation on the caller's live surface."""
        direct = kind in ("select_dm", "send_dm")
        route, _, body = value.partition("\n")
        group, _, room = route.partition("/")
        who = route if direct else room
        if not w or w.program in win.SHELL or not w.current() or not self.nav.valid():
            return False
        if bool(body) != (kind in ("send_dm", "post_channel")):
            return False
        if body and (
            not re.fullmatch(r"[^\W_][\w .,'!?-]{0,299}", body) or "_" in body or token in delivered
        ):
            return False
        tree = self.tree

        def document():
            return tree.document(w)

        def location():
            doc = document()
            return tree.value(doc) if doc else ""

        initial = location()
        site = origin(initial)
        if not site:
            return None if discover and kind == "select_dm" else False

        def current():
            if not self.nav.valid():
                return None
            now = win.front()
            if (
                not now
                or now.key != w.key
                or now.hosted != w.hosted
                or now.program != w.program
                or origin(location()) != site
                or not self.nav.valid()
            ):
                return None
            if now.program in win.BROWSERS and not self.nav.active_site(now, site):
                return None
            return now

        def exact(a, b):
            # Preserve digits and punctuation. Only spaces and dashes share a spelling.
            return bool(
                a
                and b
                and re.sub(r"[\s-]+", " ", a.strip().casefold())
                == re.sub(r"[\s-]+", " ", b.strip().casefold())
            )

        def context(now):
            labels = re.split(r"\s+[|\u00b7\u2013\u2014-]\s+", now.title)
            return direct or any(exact(part, group) for part in labels)

        def destination():
            now = current()
            if not now or not context(now):
                return None
            matches = []
            visible = []
            for a in tree.find(document(), "Hyperlink", limit=1200):
                label = (a.CurrentName or "").strip()
                url = tree.value(a)
                if not url or origin(url) != site or not a.CurrentIsEnabled:
                    continue
                if direct:
                    if label.startswith("#"):
                        continue
                    label = label.partition(",")[0].strip().removeprefix("@")
                else:
                    if label.startswith("@"):
                        continue
                    label = re.sub(r"(?i) \((?:text )?channel\)$", "", label.removeprefix("#"))
                if exact(label, who):
                    matches.append((a, url))
                if direct and not body and label:
                    visible.append((label, a, url))
            if not matches and visible and discover:
                # Navigation only. Keep collisions and never infer a message recipient.
                options = candidates(who, [row[0] for row in visible], navigation=True)
                if len(options) == 1:
                    matches = [(a, url) for text, a, url in visible if text.casefold() == options[0]]
            return win.unique(matches)

        match = destination()
        if not match:
            return None if discover and kind == "select_dm" else False
        item, selected = match

        def identity(now):
            doc = document()
            owner = self.nav.verified_owner(now) if now.program in win.BROWSERS else account(now.title)
            return (now.key, now.hosted, site, selected, direct, route, tree.key(doc), owner)

        binding = None

        def same():
            now = current()
            if not now or not context(now) or location() != selected or binding and identity(now) != binding:
                return False
            anchor = destination()
            return bool(anchor and anchor[1] == selected)

        if not body:
            if selected != initial:

                def ready():
                    fresh = destination()
                    return bool(
                        fresh
                        and fresh[1] == selected
                        and tree.api.CompareElements(fresh[0], item)
                        and location() == initial
                        and current()
                    )

                if not tree.invoke(item, ready, select=True):
                    return False
            if not until(self.nav.valid, same, 4):
                return False
            self.nav.focused = current()
            if not self.nav.focused:
                return False
            self.route = identity(self.nav.focused)
            return True
        # An untrusted link or document title alone can never authorize delivery.
        binding = identity(w)
        if not binding[-2]:
            return False
        if self.route and self.route != binding:
            return False
        if not same():
            return False

        def composer_clear(box):
            # Check the editor's own container. Never infer an attachment from
            # conversation history or treat a generic Attach button as a file.
            group = tree.api.ControlViewWalker.GetParentElement(box)
            if not group or tree.api.CompareElements(group, document()):
                return False
            for role in ("Button", "Text", "ListItem"):
                for node in tree.find(group, role, limit=128):
                    if re.search(
                        r"(?i)^(?:(?:cancel|remove|discard) (?:reply|upload|attachment|file)|replying to|pending upload|forwarding|editing message|cancel edit)\b",
                        (node.CurrentName or "").strip(),
                    ):
                        return False
            return True

        def editor():
            if not same():
                return None
            now = current()
            if not now:
                return None
            marker = "@" if direct else "#"
            if not direct and not any(
                exact(part, marker + who) for part in re.split(r"\s+[|\u00b7\u2013\u2014-]\s+", now.title)
            ):
                return None
            boxes = []
            for e in tree.find(document(), "Edit"):
                label = (e.CurrentName or "").strip()
                part = re.fullmatch(r"(?i)(?:message|send a message to|write to) ([@#])(.+)", label)
                if (
                    part
                    and part[1] == marker
                    and exact(part[2], who)
                    and e.CurrentIsEnabled
                    and not e.CurrentIsOffscreen
                    and not e.CurrentIsPassword
                ):
                    boxes.append(e)
            return win.unique(boxes)

        box = editor()
        if not box or tree.content(box) not in ("", "\ufeff") or not composer_clear(box):
            return False

        def posted():
            # A pre-existing match or a composer preview cannot confirm a send.
            rows = set()
            for row in tree.find(document(), "ListItem", limit=1200):
                if tree.named(row, body) and not tree.inside(box, row) and not tree.inside(row, box):
                    key = tree.key(row)
                    if key:
                        rows.add(key)
            return rows

        before = posted()

        def ready():
            now = editor()
            return bool(
                now
                and tree.api.CompareElements(now, box)
                and box.CurrentHasKeyboardFocus
                and tree.api.CompareElements(tree.api.GetFocusedElement(), box)
                and self.nav.valid()
            )

        if not same():
            return False
        box.SetFocus()
        if not ready() or tree.content(box) not in ("", "\ufeff"):
            return False
        rect = box.CurrentBoundingRectangle
        edit = dict(
            focused=dict(label=box.CurrentName, text=body),
            rect=[rect.left, rect.top, rect.right, rect.bottom],
        )
        if (
            win.native_edit(win.front(), edit, lambda: ready() and tree.content(box) in ("", "\ufeff")) != 1
            or not ready()
            or tree.content(box) != body
        ):
            return False
        delivered.add(token)
        self.route = None
        if not win.shortcut(
            (13,), lambda: ready() and composer_clear(box) and tree.content(box) == body and same()
        ):
            return False

        def confirmed():
            if not same() or tree.content(box) not in ("", "\ufeff"):
                return False
            after = posted()
            return len(after) > len(before) and bool(after - before) and same()

        return bool(until(same, confirmed, 5))
