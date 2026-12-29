"""Bounded Windows operations. No shell command parser or executable paths from the planner."""

import ctypes as ct
import ipaddress
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit
import uuid
import winreg
import win32api
import win32gui
from . import BRAIN, STATE, host_facts
from . import platform_win as win
from .transactions import app_key, until

PAGES = {
    "settings": "",
    "display": "display",
    "sound": "sound",
    "audio_devices": "sound-devices",
    "bluetooth": "bluetooth",
    "wifi": "network-wifi",
    "network": "network-status",
    "printers": "printers",
    "mouse": "mousetouchpad",
    "typing": "typing",
    "accessibility": "easeofaccess",
    "storage": "storagesense",
    "power": "powersleep",
    "notifications": "notifications",
    "personalization": "personalization",
    "apps": "appsfeatures",
    "about": "about",
    "date_time": "dateandtime",
    "update": "windowsupdate",
    "default_apps": "defaultapps",
}
ROOTS = {
    "documents": "Personal",
    "desktop": "Desktop",
    "pictures": "My Pictures",
    "videos": "My Video",
    "music": "My Music",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
}
# Only browser transport capabilities need to map a provider key to a process.
# Application availability and names come from the OS, never this mapping.
BROWSER_IMAGES = {win.LABELS.get(p, p).casefold(): p for p in win.BROWSERS}


def browser_for(window):
    if window and window.program in win.BROWSERS:
        return next((key for key, image in BROWSER_IMAGES.items() if image == window.program), window.program)
    return "default"


def allowed_path(path):
    roots = [Path(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(k)]
    roots.append(STATE.parent / "Programs")
    return (
        path.is_absolute()
        and path.suffix.lower() == ".exe"
        and path.is_file()
        and any(path.resolve().is_relative_to(r.resolve()) for r in roots)
    )


def program(name):
    stem = BROWSER_IMAGES.get(name, name)
    if not re.fullmatch("[a-z0-9-]{1,50}", stem):
        return
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = "Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + stem + ".exe"
            with winreg.OpenKey(root, key) as k:
                p = Path(os.path.expandvars(winreg.QueryValueEx(k, None)[0].strip('"')))
                if p.name.casefold() == stem + ".exe" and allowed_path(p):
                    return p
        except OSError:
            pass
    # App Paths may be absent. Resolve browser executables from registered
    # Start links by file identity, never from an assumed installation folder.
    if stem in win.BROWSERS:
        try:
            matches = set()
            for _, item in start_entries(lambda: True):
                raw = item.ExtendedProperty("System.Link.TargetParsingPath")
                if isinstance(raw, str) and Path(raw).name.casefold() == stem + ".exe":
                    path = Path(raw)
                    if allowed_path(path) and path.resolve() == path:
                        matches.add(path)
            if len(matches) == 1:
                return matches.pop()
        except Exception:
            return None


def default_browser():
    """Resolve the current user's HTTPS handler to a supported browser capability."""
    query = ct.WinDLL("shlwapi").AssocQueryStringW
    query.argtypes = (ct.c_uint, ct.c_uint, ct.c_wchar_p, ct.c_wchar_p, ct.c_wchar_p, ct.POINTER(ct.c_uint))
    query.restype = ct.c_long
    name = ct.create_unicode_buffer(32768)
    size = ct.c_uint(len(name))
    # ASSOCF_IS_PROTOCOL, ASSOCSTR_EXECUTABLE. Never execute the returned command.
    if query(0x1000, 2, "https", None, name, ct.byref(size)) == 0:
        image = Path(name.value).stem.casefold()
        if image in win.BROWSERS:
            return next((key for key, stem in BROWSER_IMAGES.items() if stem == image), image)


def launch(url, browser, valid, new=False):
    dest = urlsplit(url)
    if (
        dest.scheme != "https"
        or not dest.hostname
        or dest.username
        or dest.password
        or dest.port not in (None, 443)
    ):
        return False
    if not re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,24}", dest.hostname) or re.search(r'[\s"\\<>]', url):
        return False
    if browser == "default" and not new and valid():
        os.startfile(url)
        return True
    if browser == "default":
        browser = default_browser()
    if not browser or BROWSER_IMAGES.get(browser, browser) not in win.BROWSERS:
        return False
    target = program(browser)
    if target and valid():
        params = ["-new-window" if browser == "firefox" else "--new-window"] if new else []
        subprocess.Popen([str(target), *params, url])
        return True
    return False


def folder(value):
    root, *tail = value.replace("\\", "/").split("/")
    if root not in ROOTS or any(
        not re.fullmatch(r"[\w &()'.-]{1,80}", part) or part.endswith((" ", ".")) for part in tail
    ):
        return
    key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
        directory = Path(os.path.expandvars(winreg.QueryValueEx(k, ROOTS[root])[0]))
    chosen = directory.joinpath(*tail)
    if (
        not str(directory).startswith("\\\\")
        and chosen.is_dir()
        and chosen.resolve().is_relative_to(directory.resolve())
    ):
        return chosen


class OpenedViews:
    """Session-local proof of new, single-view windows. No prior window
    can be closed just because it came to the front or shares a caption."""

    def __init__(self):
        self.entries = {}

    @staticmethod
    def existing():
        handles = set()
        win.gui.EnumWindows(lambda hwnd, _: handles.add(hwnd) or True, None)
        return handles

    @staticmethod
    def snapshot(w, tree):
        if not w or w.hosted or w.program not in win.SHELL or win.window(w.hwnd) != w:
            return
        try:
            import comtypes.client

            views = comtypes.client.CreateObject("Shell.Application", dynamic=True).Windows()
            found = []
            for index in range(views.Count):
                view = views.Item(index)
                if not view or int(view.HWND) != w.hwnd:
                    continue
                item = view.Document.Folder.Self
                if not item.IsFileSystem:
                    return
                found.append(Path(item.Path))
            if len(found) != 1:
                return
            root = tree.root(w)
            tabs = tree.find(root, "TabItem", hidden=True, limit=2) if root else []
            # A tab must be independently identifiable. Neither folder paths
            # nor the Shell collection alone can exclude a second tab.
            return found[0], tree.key(tabs[0]) if len(tabs) == 1 else None
        except Exception:
            return

    def open_folder(self, value, tree, valid):
        path = folder(value)
        if not path or not valid():
            return "blocked"
        prior = self.existing()
        if not valid():
            return "blocked"
        status = run("open_folder", value, valid)
        if status != "completed":
            return status

        def observe():
            w = win.front()
            if not w or w.program not in win.SHELL:
                return
            snap = self.snapshot(w, tree)
            if snap and snap[0] == path and valid() and w.current():
                return w, snap

        match = until(valid, observe, 1.4)
        if not match:
            # The request was issued. Never launch it again in this call.
            return "unavailable"
        w, snap = match
        if w.hwnd not in prior and snap[1]:
            self.entries[w.key] = w, snap, time.monotonic()
        return "completed"

    def close(self, tree, valid):
        def unchanged(entry):
            w, snap, started = entry
            return (valid() and 0 <= time.monotonic()-started < 900 and win.window(w.hwnd) == w
                    and self.snapshot(w, tree) == snap and valid())

        batch = list(reversed(list(self.entries.items())))
        if not batch or not all(unchanged(entry) for _, entry in batch):
            return "blocked"
        for key, entry in batch:
            w = entry[0]
            pattern = tree.pattern(tree.root(w), "Window")
            if not pattern or pattern.CurrentIsModal or not unchanged(entry):
                return "blocked"
            # Consume the proof before the call. Never retry an uncertain close.
            if self.entries.pop(key, None) != entry or not valid():
                return "blocked"
            try:
                pattern.Close()
            except Exception:
                pass
            if not until(valid, lambda: not win.gui.IsWindow(w.hwnd), 1.2):
                return "unavailable"
        return "completed"

class SystemLaunch(tuple):
    """Exact Start entry. No shortcut arguments, input lease or control of its window."""
    __slots__ = ()


def system_launcher(path, label):
    # Auto-generated Windows shortcut IDs are not executable app IDs. Limit
    # this case to direct OS components whose embedded display identity agrees
    # with the complete, independently enumerated Start label.
    try:
        if (not path.is_absolute() or path.parent != win.SYSTEM or path.resolve(strict=True) != path
                or not re.fullmatch(r"[\w-]{1,64}\.exe", path.name, re.I) or not path.is_file()):
            return None
        company, _, filename, product = product_version(path)
        if (company == "microsoft corporation" and filename.removesuffix(".mui") == path.name.casefold()
                and product and label.casefold() == product):
            return SystemLaunch((path, product))
    except (ValueError, OSError, AttributeError, win32api.error):
        pass
    return None


def registered_target(item):
    """Resolve a shell identity, never a command line supplied by the caller."""
    from freefall.live.desktop import app_name

    identity = item.Path
    if not isinstance(identity, str):
        return None
    if re.fullmatch(r"Microsoft\.AutoGenerated\.\{[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}\}", identity):
        raw = item.ExtendedProperty("System.Link.TargetParsingPath")
        return system_launcher(Path(raw), item.Name) if isinstance(raw, str) else None
    # Classic desktop applications often use a Known Folder GUID and a
    # relative executable name. Ask Windows for the registered absolute path.
    if re.fullmatch(r"\{[\da-fA-F-]{36}\}\\[^:]+\.exe", identity, re.I):
        try:
            target = item.ExtendedProperty("System.Link.TargetParsingPath")
            if not isinstance(target, str) or item.ExtendedProperty("System.Link.Arguments"):
                return None
        except (OSError, AttributeError):
            return None
        if Path(target).name.casefold() != Path(identity).name.casefold():
            return None
    elif re.fullmatch(r"[a-zA-Z0-9_.!-]{3,220}", identity) and not identity.lower().endswith(
        (".cmd", ".exe", ".bat", ".ps1", ".lnk")
    ):
        if "!" in identity:
            return identity
        try:
            raw = item.ExtendedProperty("System.Link.TargetParsingPath")
        except (AttributeError, OSError):
            return None
        if not raw:
            return identity
        path = Path(raw)
        if win.PRIVATE.fullmatch(path.stem) or not app_name(path.stem):
            return None
        if (
            not item.ExtendedProperty("System.Link.Arguments")
            and allowed_path(path)
            and path.resolve() == path
        ):
            return path
        # AppsFolder owns this opaque ID. Never replay shortcut arguments.
        return identity
    else:
        target = identity
    path = Path(target)
    if (
        path.drive
        and len(path.drive) == 2
        and app_name(path.stem)
        and not win.PRIVATE.fullmatch(path.stem)
        and allowed_path(path)
        and path.resolve() == path
    ):
        return path
    return None


class _ShellItems:
    """Short-lived access to one shell namespace on the calling COM thread."""
    def __init__(self):
        import comtypes.client

        self.folder = comtypes.client.CreateObject("Shell.Application", dynamic=True).NameSpace("shell:AppsFolder")
        self.items = None
        self.resolve = getattr(self.folder, "ParseName", None)

    @property
    def Count(self):
        if self.items is None:
            self.items = self.folder.Items()
        return self.items.Count

    def Item(self, index):
        return self.items.Item(index)


def _shell_items():
    return _ShellItems()


def _shell_key(item):
    """Use only an ID obtained from AppsFolder itself. Never parse a query as a path."""
    try:
        raw = item.Path
        if (type(raw) is not str or len(raw) > 260 or not raw.isprintable()
                or ".." in raw or any(c in raw for c in '/%*?"<>|')):
            return None
        if re.fullmatch(r"[a-zA-Z0-9_.!-]{3,220}", raw) and not raw.lower().endswith(
                (".cmd", ".exe", ".bat", ".ps1", ".lnk")):
            return raw
        # Known-folder shell identifiers are namespace-relative. Absolute
        # paths, arbitrary schemes and arguments stay on the ordinal route.
        if re.fullmatch(r"\{[\da-fA-F-]{36}\}\\[^:\\]+(?:\\[^:\\]+)*\.exe", raw, re.I):
            return raw
    except Exception:
        pass
    return None


def _near_word(left, right):
    """One missed, added, exchanged or substituted letter. Suggestion only."""
    if min(len(left), len(right)) < 6 or abs(len(left) - len(right)) > 1:
        return False
    if any(c in "+#&" or c.isdigit() for c in left + right):
        return False
    if len(left) > len(right):
        left, right = right, left
    for i, (a, b) in enumerate(zip(left, right)):
        if a == b:
            continue
        if len(left) < len(right):
            return left[i:] == right[i+1:]
        return left[i+1:] == right[i+1:] or (
            left[i:i+2] == right[i:i+2][::-1] and left[i+2:] == right[i+2:])
    return True


class AppCatalog:
    """Short-lived names and shell lookup keys. No COM objects, commands or window titles.

    The index is built on a read-only thread. The action thread always resolves
    matching live shell items and applies the regular launch and focus checks.
    """
    lifetime = 5.0

    def __init__(self):
        self._snapshot = None
        self._lock = threading.Lock()
        self._generation = 0

    def clear(self):
        with self._lock:
            self._generation += 1
            self._snapshot = None

    def ready(self):
        snap = self._snapshot
        return bool(snap and time.monotonic() < snap[0])

    def warm(self, valid, *, hearing=False):
        if not valid():
            return
        with self._lock:
            remaining = self._snapshot[0] - time.monotonic() if self._snapshot else 0.0
            if remaining > (3.0 if hearing else 0.0):
                return
            if getattr(self, "_warming", False):
                return
            self._warming = True

        def build():
            initialized = False
            try:
                # Keep the short-lived shell reader in its own apartment,
                # including when it is the first thread importing comtypes.
                initialized = ct.windll.ole32.CoInitializeEx(None, 2) >= 0
                if initialized and valid():
                    self.refresh(valid)
            except Exception:
                # A late or failed warmup never blocks foreground resolution.
                pass
            finally:
                if initialized:
                    ct.windll.ole32.CoUninitialize()
                with self._lock:
                    self._warming = False

        threading.Thread(target=build, name="app-name-index", daemon=True).start()

    def refresh(self, valid, items=None):
        if not valid():
            return None
        with self._lock:
            generation = self._generation
        if items is None:
            items = _shell_items()
        count = items.Count
        names = {}
        lookup = {}
        keys = {}
        can_resolve = callable(getattr(items, "resolve", None))
        for i in range(count):
            if not valid():
                return None
            try:
                item = items.Item(i)
                title = item.Name
                if not isinstance(title, str) or not title.strip():
                    continue
            except Exception:
                continue
            title = title.strip()
            parts = title.split()
            key = app_key(title)
            words = tuple(app_key(p) for p in parts)
            names[i] = (title, key, words)
            if can_resolve and (shell_key := _shell_key(item)):
                keys[i] = shell_key
            variants = {key}
            variants.update("".join(words[j:]) for j in range(1, len(words)))
            if re.fullmatch(r"v?\d{1,4}(?:\.\d{1,4}){0,3}", parts[-1], re.I):
                variants.add("".join(words[:-1]))
            for variant in variants:
                lookup.setdefault(variant, []).append(i)
        if not valid() or items.Count != count:
            return None
        snapshot = (time.monotonic() + self.lifetime, count, names, lookup, keys)
        with self._lock:
            if generation != self._generation:
                return None
            self._snapshot = snapshot
        return snapshot

    @staticmethod
    def _rank(names, query):
        key = app_key(query)
        terms = tuple(filter(None, map(app_key, query.split())))
        if not key or not terms:
            return []
        ranked = []
        for i, (name, full, words) in names.items():
            if full == key:
                score = 0
            elif key in words:
                score = 1
            elif full.startswith(key):
                score = 2
            elif all(t in full for t in terms):
                score = 3
            elif len(key) >= 6 and (_near_word(key, full) or any(_near_word(key, w) for w in words)):
                score = 4
            else:
                continue
            ranked.append((score, len(name), name.casefold(), i))
        return [row[-1] for row in sorted(ranked)]

    def display_names(self):
        """For the local manager only. Do not publish keys, paths or live shell objects."""
        with self._lock:
            current = self._snapshot
        if not current or time.monotonic() >= current[0]:
            return None
        return tuple(sorted({entry[0] for entry in current[2].values()
                             if entry[0].isprintable() and len(entry[0]) <= 120}, key=str.casefold))

    def entries(self, query, valid, *, suggestions=False):
        if not valid():
            return
        items = _shell_items()
        snap = self._snapshot
        for _ in range(2):
            # Just reading Items.Count enumerates the entire namespace on
            # Windows. Re-open an indexed ID directly whenever possible.
            scanned = not snap or time.monotonic() >= snap[0]
            if scanned:
                snap = self.refresh(valid, items)
            if snap is None or not valid():
                raise RuntimeError("Application catalog changed")
            _, count, names, lookup, keys = snap
            indexes = self._rank(names, query) if suggestions else lookup.get(app_key(query), ())
            resolve = getattr(items, "resolve", None)
            # Revalidate the entire candidate set before granting a launch.
            # Display-only hints can stop after k safe names.
            current = []
            for i in indexes:
                if not valid():
                    return
                try:
                    if not scanned and i in keys and callable(resolve):
                        item = resolve(keys[i])
                        if item is None or item.Path != keys[i]:
                            break
                    else:
                        if not scanned:
                            if items.Count != count:
                                break
                            scanned = True
                        item = items.Item(i)
                    name = item.Name
                    if not isinstance(name, str) or name.strip() != names[i][0]:
                        break
                except Exception:
                    break
                if suggestions:
                    yield names[i][0], item
                else:
                    current.append((names[i][0], item))
            else:
                if (not scanned or items.Count == count) and valid():
                    yield from current
                    return
            if not valid():
                return
            self.clear()
            snap = None
            items = _shell_items()
        raise RuntimeError("Application catalog unstable")


def start_entries(valid):
    """Enumerate a fresh AppsFolder snapshot. COM handles stay on the caller's thread."""
    items = _shell_items()
    for index in range(items.Count):
        if not valid():
            return
        try:
            item = items.Item(index)
            name = item.Name
            if isinstance(name, str) and name.strip():
                yield name.strip(), item
        except Exception:
            # One stale/unregistered shell item must not hide the rest.
            continue


def installed_names(query, valid, *, catalog=None, limit=12):
    """Return a compact list of safe display labels, never paths or executable arguments."""
    from freefall.live.desktop import app_name

    if not app_key(query) or limit <= 0 or not valid():
        return []
    if catalog is None:
        words = [app_key(t) for t in query.split() if app_key(t)]
        rows = sorted(((n, i) for n,i in start_entries(valid)
                       if all(word in app_key(n) for word in words)),
                      key=lambda row: (app_key(row[0]) != app_key(query), len(row[0]), row[0].casefold()))
    else:
        rows = catalog.entries(query, valid, suggestions=True)
    names = []
    seen = set()
    for label, item in rows:
        if not valid():
            return []
        if len(label) > 48 or not app_name(label) or win.PRIVATE.fullmatch(label) or label.casefold() in seen:
            continue
        try:
            if registered_target(item):
                names.append(label)
                seen.add(label.casefold())
        except Exception:
            continue
        if len(names) >= limit:
            break
    return names if valid() else []


def registration(label, valid, *, exact_only=False, catalog=None):
    """Resolve a public display name, unique product suffix or executable alias."""
    from freefall.live.desktop import app_name

    if not app_name(label) or win.PRIVATE.fullmatch(label):
        return None, "blocked"
    key = app_key(label)
    matches = {}
    versions = {}
    restricted = set()
    try:
        rows = catalog.entries(label, valid) if catalog is not None else start_entries(valid)
        for title, item in rows:
            parts = title.split()
            exact = app_key(title) == key
            suffix = (
                len(key) >= 3
                and len(parts) > 1
                and any(app_key(" ".join(parts[i:])) == key for i in range(1, len(parts)))
            )
            # Group only plain numeric release labels of the same product.
            # Extra qualifiers (editions, helpers, installers) never compete.
            release = re.fullmatch(r"(.+?)\s+v?(\d{1,4}(?:\.\d{1,4}){0,3})", title, re.I)
            version = tuple(map(int, release[2].split("."))) if release and app_key(release[1]) == key else ()
            if not exact and (exact_only or not (suffix or version)):
                continue
            tier = 0 if exact else 1 if suffix else 2
            try:
                address = (
                    registered_target(item) if app_name(title) and not win.PRIVATE.fullmatch(title) else None
                )
            except Exception:
                address = None
            if isinstance(address, SystemLaunch) and (not exact or label.casefold()!=address[1]):
                address = None
            if address:
                if tier == 2:
                    versions.setdefault(version, set()).add(address)
                else:
                    matches.setdefault(tier, set()).add(address)
            else:
                restricted.add(tier)
    except Exception:
        return None, "unavailable"
    if not valid():
        return None, "blocked"
    for tier in (0, 1):
        found = matches.get(tier, set())
        if tier in restricted:
            return None, "ambiguous" if found else "blocked"
        if len(found) > 1:
            return None, "ambiguous"
        if found:
            return found.pop(), None
        # An exact executable alias outranks a partial name.
        if tier == 0:
            if exact_only:
                return None, "not_installed"
            path = program(label.casefold())
            if path and allowed_path(path) and app_name(path.stem) and not win.PRIVATE.fullmatch(path.stem):
                return path, None
    if versions and 2 not in restricted:
        latest = versions[max(versions)]
        if len(latest) == 1:
            return next(iter(latest)), None
        return None, "ambiguous"
    return None, "not_installed"


def belongs_to(window, path, requested=""):
    """Match a registration or its exactly named sibling in the same installed product."""
    if not isinstance(path, Path):
        return False
    direct = window.program.casefold() == path.stem.casefold()
    if not direct and (not requested or app_key(window.program) != app_key(requested)):
        return False
    try:
        image, born = win.process(window.pid)
        if born != window.born:
            return False
        if direct:
            return image == path
        # Some registrations point at a launcher. Require both verified
        # binaries in one product directory, never just a similar title.
        roots = [Path(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(k)]
        roots.append(STATE.parent / "Programs")
        return (
            image.stem.casefold() == window.program.casefold()
            and image.parent == path.parent and image.parent not in roots
            and allowed_path(image) and image.resolve() == image
            and allowed_path(path) and path.resolve() == path
        )
    except (OSError, win32api.error):
        return False


def product_version(file):
    """Read only local Win32 image metadata. No module loading or process launch."""
    read = win32api.GetFileVersionInfo
    lang, charset = read(str(file), r"\VarFileInfo\Translation")[0]
    block = "\\StringFileInfo\\%04x%04x\\" % (lang, charset)
    return tuple((read(str(file), block + key) or "").strip().casefold()
                 for key in ("CompanyName", "ProductVersion", "OriginalFilename", "FileDescription"))


def suite_window(window, launcher, requested):
    """Navigation only. Bind a named component hosted by a shared installed binary."""
    if not requested or not getattr(window, "title", "").casefold().endswith(" - " + requested.casefold()):
        return False
    try:
        image, born = win.process(window.pid)
        if (born != window.born or image.parent != launcher.parent or image == launcher
                or image.stem.casefold() != window.program.casefold() or window.hosted
                or image.suffix.lower() not in (".bin", ".exe") or not image.is_file()
                or not any(image.parent != Path(root) and image.is_relative_to(Path(root).resolve())
                           for key in ("ProgramFiles", "ProgramFiles(x86)") if (root := os.environ.get(key)))
                or not allowed_path(launcher) or launcher.resolve() != launcher or image.resolve() != image):
            return False
        company, version, original, label = product_version(launcher)
        publisher, build, filename, description = product_version(image)
        product = re.sub(r"\s+v?\d+(?:\.\d+)*$", "", description).strip()
        return bool(company and version and (publisher, build) == (company, version)
                    and original == launcher.name.casefold() and Path(filename).stem == image.stem.casefold()
                    and label == requested.casefold() and len(product) >= 3 and label.startswith(product + " "))
    except (OSError, ValueError, IndexError, TypeError, win32api.error):
        return False


def installed(label, valid, resolved=None):
    app, error = resolved or registration(label, valid)
    if error:
        return error
    if not valid():
        return "blocked"
    if isinstance(app, SystemLaunch):
        path, product = app
        if label.casefold() != product or system_launcher(path, label) != app or not valid():
            return "blocked"
        subprocess.Popen([str(path)], cwd=str(win.SYSTEM))
    elif isinstance(app, Path):
        if not allowed_path(app) or app.resolve() != app:
            return "blocked"
        subprocess.Popen([str(app)])
    else:
        subprocess.Popen([str(win.WIN / "explorer.exe"), "shell:AppsFolder\\" + app])
    return "completed"


def start(value, valid, resolved=None):
    if resolved is not None:
        return installed(value, valid, resolved)
    if value == "start":
        return "completed" if win.shortcut((91,), valid) else "blocked"
    if value in ROOTS:
        path = folder(value)
        if path and valid():
            os.startfile(str(path))
            return "completed"
        return "unavailable"
    if value in ("all_apps", "explorer", "this_pc"):
        args = {"all_apps": ["shell:AppsFolder"], "this_pc": ["shell:MyComputerFolder"], "explorer": []}
        if valid():
            subprocess.Popen([str(win.WIN / "explorer.exe"), *args[value]])
            return "completed"
        return "blocked"
    return installed(value, valid)


class Power(ct.Structure):
    _fields_ = [
        ("ac", ct.c_byte),
        ("flags", ct.c_ubyte),
        ("percent", ct.c_ubyte),
        ("mode", ct.c_ubyte),
        ("remaining", ct.c_int32),
        ("full", ct.c_int32),
    ]


def info(key):
    if key in host_facts.READINGS:
        return host_facts.measure(key)
    p = Power()
    if key != "battery" or not win.kernel.GetSystemPowerStatus(ct.byref(p)) or p.flags == 255:
        return "fact unknown"
    if p.flags & 128:
        return "fact absent"
    if p.percent > 100:
        return "fact unknown"
    mins = p.remaining // 60 if 0 <= p.remaining < 604800 else -1
    ac = str(p.ac) if p.ac in (0, 1) else "?"
    return f"fact battery {p.percent} {mins} {int(bool(p.flags & 8))} {ac}"


def volume(level, valid):
    # Explicit COM interfaces for the default render endpoint, not the capture endpoint.
    from comtypes import IUnknown, COMMETHOD, GUID, HRESULT, CoCreateInstance, CLSCTX_ALL

    P = ct.POINTER

    class Volume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [COMMETHOD([], HRESULT, f"_unused{i}") for i in range(4)] + [
            COMMETHOD(
                [],
                HRESULT,
                "SetMasterVolumeLevelScalar",
                (["in"], ct.c_float, "level"),
                (["in"], P(GUID), "ctx"),
            ),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], P(ct.c_float), "db")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], P(ct.c_float), "value")),
        ]

    class Device(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "Activate",
                (["in"], P(GUID), "id"),
                (["in"], ct.c_uint, "flags"),
                (["in"], ct.c_void_p, "params"),
                (["out"], P(P(Volume)), "result"),
            )
        ]

    class Devices(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "_enumerate"),
            COMMETHOD(
                [],
                HRESULT,
                "GetDefaultAudioEndpoint",
                (["in"], ct.c_int, "flow"),
                (["in"], ct.c_int, "role"),
                (["out"], P(P(Device)), "result"),
            ),
        ]

    enumerator = CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=Devices)
    endpoint = enumerator.GetDefaultAudioEndpoint(0, 1).Activate(ct.byref(Volume._iid_), CLSCTX_ALL, None)
    if 0 <= level <= 100 and valid():
        endpoint.SetMasterVolumeLevelScalar(level / 100, None)
        return valid() and round(endpoint.GetMasterVolumeLevelScalar() * 100) == level
    return False


def advance_slideshow(valid):
    """Request the next picture only when Windows reports a running slideshow."""
    from comtypes import CoCreateInstance, GUID, IUnknown, COMError

    class DesktopWallpaper(IUnknown):
        _iid_ = GUID("{B92B56A9-8B55-4E14-9A89-0199BBB6F93B}")
        _methods_ = []

    try:
        service = CoCreateInstance(GUID("{C2CF3110-460E-4FC1-B9D0-8A1C0C9CC4BD}"),
                                   interface=DesktopWallpaper, clsctx=5)
        # IDesktopWallpaper after IUnknown, as declared in ShObjIdl_core.h.
        status = ct.WINFUNCTYPE(ct.HRESULT, ct.POINTER(ct.c_uint))(17, "GetStatus")
        advance = ct.WINFUNCTYPE(ct.HRESULT, ct.c_wchar_p, ct.c_int)(16, "AdvanceSlideshow")
        state = ct.c_uint()
        status(service, ct.byref(state))
        if not state.value & 2 or not valid():  # DSS_SLIDESHOW
            return False
        advance(service, None, 0)  # DSD_FORWARD
        return True
    except (OSError, COMError, ValueError):
        return False



def wallpaper(valid, *, selected=None):
    """Acquire an image first. Never navigate to a settings screen as a substitute."""
    buf = ct.create_unicode_buffer(32768)

    def current():
        if valid() and win.user.SystemParametersInfoW(115, len(buf), buf, 0):
            return buf.value

    before = current()
    if before is None:
        return False
    if selected is not None:
        from .public_assets import store_image
        file=store_image(selected,STATE / "Images",valid)
        if file and Path(before)==file:return True
    else:
        # "Next" belongs to the user's current Windows slideshow. Do not
        # pick a stock folder or silently change the configured collection.
        if not advance_slideshow(valid):
            return False
        return bool(until(valid, lambda: bool(value := current()) and value != before, 1.5))
    if not file or not file.is_file() or current() != before or not valid():
        return False
    if not win.user.SystemParametersInfoW(20, 0, str(file), 3):
        return False
    return bool(until(valid, lambda: bool(value := current()) and Path(value) == file, 1.5))


def file_handlers(ext):
    """Windows registered Open With handlers, enumerated on the calling COM thread."""
    from comtypes import COMError, IUnknown, GUID, COMMETHOD, HRESULT
    ptr = ct.c_void_p
    out = ct.POINTER(ptr)

    class Handler(IUnknown):
        _iid_=GUID("{f04061ac-1659-4a3f-a954-775aa57fc083}")
        _methods_=[
            COMMETHOD([],HRESULT,"GetName",(["out"],out,"value")),
            COMMETHOD([],HRESULT,"GetUIName",(["out"],out,"value")),
            COMMETHOD([],HRESULT,"GetIconLocation",(["out"],out,"value"),(["out"],ct.POINTER(ct.c_int),"index")),
            COMMETHOD([],HRESULT,"IsRecommended"),
            COMMETHOD([],HRESULT,"MakeDefault",(["in"],ct.c_wchar_p,"label")),
            COMMETHOD([],HRESULT,"Invoke",(["in"],ptr,"data")),
        ]

    class Handlers(IUnknown):
        _iid_=GUID("{973810ae-9599-4b88-9e4d-6ee98c9552da}")
        _methods_=[COMMETHOD([],HRESULT,"Next",(["in"],ct.c_uint,"count"),
                    (["out"],ct.POINTER(ct.POINTER(Handler)),"handler"),
                    (["out"],ct.POINTER(ct.c_uint),"fetched"))]

    def name(get):
        address=get()
        if not address:return ""
        try:return ct.wstring_at(address)
        finally:ct.windll.ole32.CoTaskMemFree(ptr(address))

    start=ct.OleDLL("shell32").SHAssocEnumHandlers
    start.argtypes=[ct.c_wchar_p,ct.c_int,ct.POINTER(ct.POINTER(Handlers))]
    items=ct.POINTER(Handlers)()
    start(ext,1,ct.byref(items))
    for _ in range(64):
        entry,count=items.Next(1)
        if not count:return
        if entry:
            try: pair=name(entry.GetName),name(entry.GetUIName),entry
            except (OSError,COMError):continue
            yield pair


def matching_handler(label,ext,valid,catalog=None):
    """Match one recommended Windows handler to an independent app registration."""
    if not valid():return
    registration_id,reason=registration(label,valid,exact_only=True,catalog=catalog)
    if reason or not registration_id or not valid():return
    matches={}
    for location,display,handler in file_handlers(ext):
        if not valid():return
        binary=Path(location)
        if not allowed_path(binary) or binary.resolve()!=binary:continue
        if isinstance(registration_id,Path):
            if registration_id.resolve()!=binary:continue
        else:
            # Packaged applications have a family/publisher pair in their
            # registered ID and an independently returned package directory.
            if "!" not in registration_id or app_key(display)!=app_key(label):continue
            family,sep,publisher=registration_id.partition("!")[0].rpartition("_")
            if not family or not sep or not publisher:continue
            if not any(part.casefold().startswith(family.casefold()+"_") and
                       part.casefold().endswith("_"+publisher.casefold()) for part in binary.parts):
                continue
        matches[binary]=(binary,handler,registration_id)
    return next(iter(matches.values())) if valid() and len(matches)==1 else None


def open_with(path,label,valid,catalog=None):
    """Use one exact registered program and one fully resolved local data file."""
    from comtypes import COMError
    from freefall.live import workspace
    try:
        if (not valid() or not path.is_absolute() or path.resolve(strict=True)!=path
                or str(path).startswith(chr(92)*2)
                or path.suffix.lower() not in workspace.OPENABLE | set(workspace.documents.providers())):
            return False
        before=workspace.regular(path)
        match=matching_handler(label,path.suffix.lower(),valid,catalog)
        if not match:return False
        binary,_,_=match
        if not allowed_path(binary) or binary.resolve(strict=True)!=binary:return False
        now=workspace.regular(path)
        if (not os.path.samestat(now,before) or now.st_mtime_ns!=before.st_mtime_ns
                or now.st_size!=before.st_size or not valid()):
            return False
    except (COMError,OSError,ValueError):
        return False
    # File associations name real executables even for packaged desktop apps
    # without a file activation contract. Never parse registry commands, pass
    # switches or retry a process that might have accepted the file.
    subprocess.Popen([str(binary),str(path)],shell=False)
    return binary


def associated_program(suffix):
    """Identify the default opener for verification only. Never execute the returned string."""
    query=ct.WinDLL("shlwapi").AssocQueryStringW
    query.argtypes=(ct.c_uint,ct.c_uint,ct.c_wchar_p,ct.c_wchar_p,ct.c_wchar_p,ct.POINTER(ct.c_uint))
    query.restype=ct.c_long
    name=ct.create_unicode_buffer(32768)
    size=ct.c_uint(len(name))
    if query(0,2,suffix,"open",name,ct.byref(size))==0:
        image=Path(name.value)
        if allowed_path(image) and image.resolve()==image:return image


def open_document(path):
    """Hand off only an already resolved local document to its OS association."""
    os.startfile(str(path), "open")


def document(kind, value, valid):
    text = value
    if kind == "new_text_file":
        from freefall.live.desktop import proposal

        checked = proposal(
            dict(name=kind, call_id="document", arguments=__import__("json").dumps({"document": value}))
        )[1]
        rel, text = checked.split("\n", 1)
        path = Path("C:/") / rel
        if not valid():
            return False
        path.parent.mkdir(exist_ok=False)
    else:
        base = STATE / ("Notes" if kind == "save_note" else "Drafts")
        if not valid():
            return False
        base.mkdir(parents=True, exist_ok=True)
        path = base / ("TentaPilot " + uuid.uuid4().hex[:8] + (".html" if kind == "email_draft" else ".txt"))
        if kind == "email_draft":
            import html

            text = (
                "<!doctype html><meta charset=utf-8><meta http-equiv=Content-Security-Policy content=\"default-src 'none'\">"
                "<title>TentaPilot Â· Email draft</title><h2>Local draft</h2><pre contenteditable>"
                + html.escape(value)
                + "</pre>"
            )
    if not valid() or path.parent.resolve() != path.parent:
        return False
    with path.open("xb") as out:
        if not valid() or path.resolve() != path:
            return False
        out.write(text.encode())
        out.flush()
        os.fsync(out.fileno())
    if path.read_bytes() != text.encode() or not valid():
        return False
    os.startfile(str(path))
    return True


def local_gateway(routes, physical):
    """Use one directly configured private IPv4 gateway, never a guessed address."""
    defaults = {(r.InterfaceIndex, str(r.NextHop)) for r in routes}
    if len(defaults) != 1:
        return None
    index, host = next(iter(defaults))
    if index not in physical:
        return None
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        return None
    if not any(ip in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        return None
    return str(ip)


def gateway_from_os():
    import comtypes.client

    # Local, read-only WMI. VPN split-defaults are ambiguous as well.
    service = comtypes.client.CreateObject("WbemScripting.SWbemLocator", dynamic=True).ConnectServer(
        ".", "root\\cimv2"
    )
    rows = list(
        service.ExecQuery(
            "SELECT InterfaceIndex,NextHop,Mask FROM Win32_IP4RouteTable WHERE Mask='0.0.0.0' OR Mask='128.0.0.0'"
        )
    )

    # SWbemObject dynamic dispatch can hide CIM properties from the
    # generated COM type library. Resolve them through the property set.
    def read(row, name):
        return row.Properties_.Item(name).Value

    if any(read(r, "Mask") != "0.0.0.0" for r in rows):
        return None
    adapters = service.ExecQuery(
        "SELECT InterfaceIndex FROM Win32_NetworkAdapter WHERE PhysicalAdapter=True AND NetConnectionStatus=2"
    )
    from types import SimpleNamespace

    routes = (
        SimpleNamespace(InterfaceIndex=read(r, "InterfaceIndex"), NextHop=read(r, "NextHop")) for r in rows
    )
    return local_gateway(routes, {read(a, "InterfaceIndex") for a in adapters})


def system_surface(target, valid):
    """OS destinations and optional installed application launches without user command text."""
    if not valid():
        return "blocked"
    try:
        if target == "gateway":
            host = gateway_from_os()
            if not host or not valid() or gateway_from_os() != host or not valid():
                return "unavailable"
            os.startfile("https://" + host + "/")
            return "completed"
        from freefall.live.workflow import console_request
        if not console_request(target):
            return "blocked"
        target, _, label = target.partition("\n")
        if target == "command_prompt":
            binary = win.SYSTEM / "cmd.exe"
            flags = ["/D"]
        elif target == "powershell":
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\PowerShell\1\ShellIds\Microsoft.PowerShell"
            ) as key:
                binary = Path(os.path.expandvars(winreg.QueryValueEx(key, "Path")[0]))
            if binary.name.casefold() != "powershell.exe":
                return "blocked"
            flags = ["-NoLogo", "-NoProfile"]
        else:
            return "blocked"
        if not (
            binary.is_absolute()
            and binary.is_file()
            and binary.resolve() == binary
            and binary.is_relative_to(win.SYSTEM.resolve())
            and valid()
        ):
            return "blocked"
        if label:
            # The model can identify a product, never supply a command or
            # arguments. Re-resolve the exact local entry after approval.
            app, error = registration(label, valid, exact_only=True)
            if error or not valid():
                return error or "blocked"
            if isinstance(app, SystemLaunch):
                path = app[0]
                if system_launcher(path, label) != app:
                    return "blocked"
            elif isinstance(app, Path) and allowed_path(app):
                path = app
            else:
                return "unavailable"
            image = str(path)
            if (path.resolve(strict=True) != path or not re.fullmatch(
                    r"[a-zA-Z]:\\[\w .()\\-]+\.exe", image, re.I)
                    or (" " not in image and ("(" in image or ")" in image))):
                return "blocked"
            if target == "command_prompt":
                flags.extend(["/K", "start", "", image])
            else:
                flags.extend(["-NoExit", "-Command", "Start-Process -FilePath '" + image + "'"])
            if not valid():
                return "blocked"
        # Inherit neither the private worker pipe nor a selection. The
        # resulting window stays outside the automation boundary.
        subprocess.Popen(
            [str(binary), *flags],
            cwd=win.SYSTEM if label else Path.home(),
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            close_fds=True,
        )
        return "completed"
    except Exception:
        return "unavailable"


def connection_rows(output, owner):
    """Reduce network table rows locally. No addresses, ports, paths or command lines leave this function."""
    totals = {}
    for line in output.splitlines():
        parts = line.split()
        if not parts or not parts[-1].isascii() or not parts[-1].isdigit():
            continue
        tcp = parts[0] == "TCP" and len(parts) == 5 and parts[3] == "ESTABLISHED"
        udp = parts[0] == "UDP" and len(parts) == 4
        if not (tcp or udp) or len(parts[-1]) > 10:
            continue
        pid = int(parts[-1])
        if 0 < pid < 2**32:
            totals.setdefault(pid, [0, 0])[int(udp)] += 1
    rows = []
    for pid, (tcp, udp) in totals.items():
        try:
            name = owner(pid)[0].name
        except (OSError, win32api.error):
            name = "Unavailable"
        rows.append((name, pid, tcp, udp))
    return sorted(rows, key=lambda r: (-r[2], -r[3], r[0].casefold(), r[1]))


def connections(valid):
    """A local snapshot, never an assertion of live bandwidth."""
    if not valid():
        return None
    try:
        result = subprocess.run(
            [str(win.SYSTEM / "NETSTAT.EXE"), "-ano"], cwd=win.SYSTEM, check=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=3,
        )
        if not valid():
            return None
        data = result.stdout.decode("oem", errors="replace")
        if not re.search(r"(?m)^\s*(?:TCP|UDP)\s+", data):
            return None
        return connection_rows(data, win.process) if valid() else None
    except (OSError, subprocess.SubprocessError):
        return None


def latency_receipt(output):
    """Extract one reply latency. Never return the host, address or raw console output."""
    if not isinstance(output, bytes):
        return None
    for line in output.splitlines():
        # Reply line, not the minimum / maximum / average summary.
        if line.count(b"=") + line.count(b"<") > 3:
            continue
        matches = re.findall(rb"([=<])\s*([0-9]{1,4})\s*ms\b", line, re.I)
        if len(matches) != 1:
            continue
        op, ms = matches[0]
        if op == b"<" and ms != b"1":
            return None
        return "fact latency " + ("lt1" if op == b"<" else str(int(ms)))


class Monitor:
    """One owned child per dispatcher. Never target other consoles or a PID by name."""

    def __init__(self):
        import threading
        self.lock = threading.Lock()
        self.child = self.address = None

    def start(self, address, valid):
        with self.lock:
            ip = ipaddress.ip_address(address)
            if (not ip.is_global or ip.is_multicast or ip.is_reserved
                    or str(ip) != address or not re.fullmatch("[0-9a-fA-F:.]+", address) or not valid()):
                return "blocked"
            if self.child and self.child.poll() is None:
                return "completed" if self.address == address else "blocked"
            self.address = address
            self.child = subprocess.Popen(
                [str(win.SYSTEM / "PING.EXE"), "/t", "/w", "2000", address],
                cwd=win.SYSTEM, creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True,
            )
            if not valid():
                self._end()
                return "blocked"
            return "completed" if self.child.poll() is None else "unavailable"

    def _end(self):
        child = self.child
        if child and child.poll() is None:
            try:
                child.terminate()
            except OSError:
                if child.poll() is None:
                    return False
        self.child = self.address = None
        return True

    def stop(self):
        with self.lock:
            return self._end()


def network_echo(host, valid, monitor=None):
    """Resolve one host locally for either a measurement or an owned monitor."""
    from freefall.live.desktop import valid_public_host

    display = None
    visible = type(host) is str and host.startswith("terminal\n")
    continuous = type(host) is str and host.startswith("continuous\n")
    if visible or continuous:
        host = host.partition("\n")[2]
    if not valid_public_host(host) or not valid():
        return "blocked"
    try:
        # Resolve an absolute name once, reject mixed/private answers and pin the address.
        answers = socket.getaddrinfo(host + ".", None, socket.AF_UNSPEC, socket.SOCK_DGRAM)
        addresses = [ipaddress.ip_address(row[4][0]) for row in answers]
        if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
            return "blocked"
        if not valid():
            return "blocked"
        address = str(addresses[0])
        if not re.fullmatch("[0-9a-fA-F:.]+", address):
            return "blocked"
        if continuous:
            return monitor.start(address, valid) if monitor else "blocked"
        command = [str(win.SYSTEM / "PING.EXE"), "/n", "1", "/w", "2000", address]
        if visible:
            # Output-only terminal. Never pass system output, hostnames or
            # user-supplied strings to a shell or a command interpreter.
            display = subprocess.Popen(
                [str(BRAIN / "python/python.exe"), "-I", "-B", "-m", "tentapilot.terminal"],
                cwd=BRAIN, creationflags=subprocess.CREATE_NEW_CONSOLE,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            display.stdin.write((" ".join(command) + "\n").encode("oem", errors="replace"))
            display.stdin.flush()
            if not valid():
                return "blocked"
        process = subprocess.Popen(
            command,
            cwd=win.SYSTEM,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            if not until(valid, lambda: process.poll() is not None, 4):
                return "unavailable" if valid() else "blocked"
            if not valid():
                return "blocked"
            output = process.stdout.read(4096)
            if visible and valid():
                display.stdin.write(output)
            if process.returncode != 0:
                return "unavailable"
            return latency_receipt(output) or "completed"
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=1)
            if process.stdout:
                process.stdout.close()
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return "unavailable"
    finally:
        if display is not None:
            try:
                display.stdin.close()
            except OSError:
                pass


def run(kind, value, valid):
    if not valid():
        return "blocked"
    ok = False
    if kind == "device_info":
        return info(value)
    if kind == "network_echo":
        return network_echo(value, valid)
    if kind == "open_settings" and value in PAGES:
        os.startfile("ms-settings:" + PAGES[value])
        ok = True
    elif kind == "open_folder":
        p = folder(value)
        if p and valid():
            os.startfile(str(p))
            ok = True
    elif kind in ("new_text_file", "save_note", "email_draft"):
        ok = document(kind, value, valid)
    elif kind == "set_volume":
        ok = volume(int(value), valid)
    elif kind == "change_wallpaper" and value == "next":
        ok = wallpaper(valid)
    elif kind == "show_surface" and value == "desktop":
        ok = win.shortcut((91, 68), valid)
    elif kind == "arrange_window":
        w = win.front()
        if w and valid() and w.current():
            if value in ("left", "right"):
                left, top, right, bottom = win32api.GetMonitorInfo(win32api.MonitorFromWindow(w.hwnd, 2))[
                    "Work"
                ]
                half = (right - left) // 2
                win32gui.ShowWindow(w.hwnd, 9)
                win32gui.SetWindowPos(
                    w.hwnd, 0, left + (half if value == "right" else 0), top, half, bottom - top, 0x4014
                )
                ok = True
            else:
                win32gui.ShowWindow(w.hwnd, {"minimize": 6, "maximize": 3, "restore": 9}[value])
                ok = True
    return "completed" if ok else "unavailable"
