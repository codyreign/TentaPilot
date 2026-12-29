"""Optional, bounded reference reading. No browser session, external prompt or execution."""

from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import http.client
import ipaddress
import re
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit

MAX_BYTES = 192 * 1024
RESERVED = {"local", "lan", "localdomain", "internal", "invalid", "example", "test", "localhost",
            "home", "arpa", "onion", "corp", "private", "intranet"}
REFERENCE = frozenset(("guide", "guides", "help", "docs", "documentation", "manual", "support",
                       "reference", "shortcuts", "tutorial", "wiki"))
CODE = frozenset(("source", "code", "repository", "src", "readme", "code-repository"))
SOURCE_FILE = re.compile(r"(?i)\.(?:md|rst|txt|py|rs|ts|tsx|jsx|js|cpp|h|java|cs|go)$")


def public_name(name):
    if not name or len(name) > 190:
        return False
    labels = name.split(".")
    return (len(labels) >= 2 and labels[-1] not in RESERVED and re.fullmatch(r"[a-z]{2,24}", labels[-1]) is not None
            and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?", s)
                    and not re.fullmatch("[0-9a-f]{16,}", s) for s in labels))


def origin(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        return ""
    try:
        target = urlsplit(url)
        if (not public_name(target.hostname) or target.port not in (None, 443)
                or target.username is not None or "\\" in target.netloc or any(c.isspace() for c in url)):
            return ""
        return "https://" + target.hostname + "/"
    except ValueError:
        return ""


def publisher(profile, process):
    """Resolve a publisher only from an unambiguous local install for the running binary."""
    if not process:
        return ""
    import winreg
    from tentapilot import platform_win as win
    from .learning import program_id
    image, born = win.process(process[0])
    if born != process[1] or program_id(profile["app"], image, image.stat())["binary"] != profile["binary"]:
        return ""
    sites = set()
    folder = str(image.parent).rstrip("\\").casefold()
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view) as root:
                    for i in range(min(2048, winreg.QueryInfoKey(root)[0])):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                                location = winreg.QueryValueEx(key, "InstallLocation")[0]
                                if not isinstance(location, str) or location.strip('"').rstrip("\\").casefold() != folder:
                                    continue
                                for field in ("HelpLink", "URLInfoAbout"):
                                    try:
                                        url = origin(winreg.QueryValueEx(key, field)[0])
                                    except OSError:
                                        continue
                                    if url:
                                        sites.add(url)
                                        break
                        except OSError:
                            continue
            except OSError:
                continue
    return sites.pop() if len(sites) == 1 else ""


def address_allowed(address):
    ip = ipaddress.ip_address(address)
    return (ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_loopback
            and not ip.is_link_local and not ip.is_unspecified
            and (ip.version == 4 or not (ip.ipv4_mapped or ip.sixtofour or ip.teredo
                                        or ip in ipaddress.ip_network("64:ff9b::/96"))))


def get(url, active, deadline):
    # The automatic reference reader remains publisher-only and query-free.
    if not origin(url) or urlsplit(url).query:return None
    reply = public_get(url,active,deadline,MAX_BYTES,"text/html,text/plain,text/markdown")
    if reply and reply[0]==200 and reply[1] in ("text/plain","text/html","text/markdown","text/x-rst"):
        return reply[1],reply[2]


def public_get(url, active, deadline, limit, accept, *, sink=None):
    """One public TLS request to a checked address. No cookies, redirect following or subresources."""
    if (not origin(url) or not url.isascii() or any(ord(ch)<33 or ord(ch)>126 for ch in url)
            or "\r" in accept or "\n" in accept or not 1<=limit<=(256 if sink else 12)*1024*1024
            or not active() or time.monotonic() >= deadline):
        return None
    target = urlsplit(url)
    addresses = socket.getaddrinfo(target.hostname + ".", 443, type=socket.SOCK_STREAM)
    if not addresses or not all(address_allowed(a[4][0]) for a in addresses):
        return None
    family, kind, proto, _, addr = addresses[0]
    budget = min(2.5, deadline - time.monotonic())
    if budget <= 0 or not active():
        return None
    context = ssl.create_default_context()
    with socket.socket(family, kind, proto) as transport:
        transport.settimeout(budget)
        transport.connect(addr)
        with context.wrap_socket(transport, server_hostname=target.hostname) as stream:
            if not active() or time.monotonic() >= deadline:
                return None
            path=(target.path or "/")+("?"+target.query if target.query else "")
            stream.sendall((f"GET {path} HTTP/1.1\r\nHost: {target.hostname}\r\n"
                            f"User-Agent: TentaPilot-Reference/1\r\nAccept: {accept}\r\n"
                            "Accept-Encoding: identity\r\nConnection: close\r\n\r\n").encode("ascii"))
            with http.client.HTTPResponse(stream) as response:
                response.begin()
                mime = response.headers.get_content_type()
                if response.status != 200:
                    return response.status,mime,b"",response.getheader("Retry-After"),response.getheader("Location")
                if response.getheader("Content-Encoding","identity")!="identity":return None
                expected=response.getheader("Content-Length")
                if expected is not None and not 0<=int(expected)<=limit:return None
                data = bytearray()
                received=0
                while received <= limit and time.monotonic() < deadline and active():
                    stream.settimeout(max(.01, min(1.5, deadline - time.monotonic())))
                    chunk = response.read1(65536 if sink else 8192)
                    if not chunk:
                        if expected is not None and received!=int(expected):return None
                        return 200,mime,bytes(data),None,None
                    received+=len(chunk)
                    if received>limit or not active():return None
                    if sink is None:data.extend(chunk)
                    else:sink(chunk)
    return None


class Document(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hide = 0
        self.links, self.lines, self.partial = [], [], []
        self.anchor = None

    def flush(self):
        text = " ".join("".join(self.partial).split())
        if 3 < len(text) <= 300 and len(self.lines) < 400:
            self.lines.append(text)
        self.partial.clear()

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "form", "svg", "noscript", "template"):
            self.hide += 1
        if self.hide:
            return
        if tag in ("p", "li", "div", "br", "tr", "section", "h1", "h2", "h3", "pre"):
            self.flush()
        if tag in ("a", "link") and len(self.links) < 160:
            meta = dict(attrs)
            href = meta.get("href")
            if href and len(href) <= 240:
                rel = meta.get("rel") or ""
                if (meta.get("itemprop") or "").casefold() == "coderepository":
                    rel = "code-repository"
                link = [href, rel, ""]
                self.links.append(link)
                if tag == "a":
                    self.anchor = link

    def handle_endtag(self, tag):
        if tag in ("script", "style", "form", "svg", "noscript", "template"):
            self.hide = max(0, self.hide - 1)
        if tag == "a":
            self.anchor = None
        if tag in ("p", "li", "div", "tr", "section", "pre"):
            self.flush()

    def handle_data(self, text):
        if not self.hide:
            self.partial.append(text)
            if self.anchor:
                self.anchor[2] = (self.anchor[2] + text)[:80]


def reference(base, link):
    href, rel, label = link
    if not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,200}", href) or ".." in href or href.startswith("//"):
        return
    try:
        url = urljoin(base, href)
        target = urlsplit(url)
    except ValueError:
        return
    if not origin(url) or target.query or target.fragment or target.port or "@" in target.netloc:
        return
    parent = urlsplit(base).hostname
    pieces = target.path.strip("/").split("/")
    # Only the root publisher page may explicitly identify a public project
    # on a different source host. Never crawl from there or reuse browser state.
    repository = (base == origin(base) and "code-repository" in rel.casefold().split()
                  and len(pieces) == 2 and all(pieces))
    if target.hostname not in (parent, "docs." + parent, "help." + parent, "support." + parent) and not repository:
        return
    if len(pieces) > 7 or any(not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9._-]{0,47}", s) for s in pieces if s):
        return
    flags = {s.lower() for s in pieces} | set(rel.lower().split()) | {label.lower().strip()}
    if flags & {"admin", "auth", "logout", "login", "account", "delete", "remove", "install", "reset",
                "unsubscribe", "purchase", "checkout", "download", "api", "billing", "signout", "token"}:
        return
    if repository or flags & CODE or SOURCE_FILE.search(target.path):
        return url, "source"
    if flags & REFERENCE or target.hostname != parent:
        return url, "guide"


def discover(profile, process, active, *, reader=get, resolve=publisher, relevance=None):
    """Start from the public home page, never the user's document, query, label or spoken words."""
    if not active():
        return []
    root = origin("https://" + profile["site"] + "/") if profile["site"] else origin(resolve(profile, process))
    if not root:
        return []
    deadline = time.monotonic() + 8
    pending = [(root, "home")]
    visited, pages = set(), []
    while pending and len(visited) < 4 and time.monotonic() < deadline and active():
        url, kind = pending.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            item = reader(url, active, deadline)
            if not item or not active():
                continue
            mime, body = item
            if len(body) > MAX_BYTES:
                continue
            text = body.decode("utf-8", "replace")
            if mime == "text/html":
                doc = Document()
                doc.feed(text)
                doc.close()
                doc.flush()
                lines = doc.lines
                if kind != "source":
                    candidates = [(pair, link[2]) for link in doc.links if (pair := reference(url, link))]
                    if relevance:
                        candidates.sort(key=lambda item: -relevance(item[1] + " " + urlsplit(item[0][0]).path))
                    links = [pair for pair, _ in candidates]
                    # One guide and one source before exploring more distant references.
                    for typ in ("guide", "source"):
                        pending.extend([p for p in links if p[1] == typ and p[0] not in visited][:1])
            else:
                lines = [s for s in text.splitlines() if 3 < len(s) < 300][:400]
            pages.append((urlsplit(url).hostname, kind, hashlib.sha256(body).hexdigest(), lines))
        except (ValueError, OSError, http.client.HTTPException):
            continue
    return pages if active() else []
