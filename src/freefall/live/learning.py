"""Local, revocable application knowledge. No executable steps or reusable UI handles."""

from __future__ import annotations

import base64
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
import re
import threading
import time

from . import recall
from .selected_window import ROLE, semantic_path

DAY = 86400
KINDS = frozenset((*ROLE.values(), "field", "readout", "text"))
TECHNIQUES = frozenset((*ROLE, "fill", "edit", "press", "scroll", "inspect", "view", "select_text",
                        "click", "double_click", "right_click", "drag", "key", "type", "click_label",
                        "focus", "search_here"))
ACCESS = frozenset(("inspect", "memory"))


def program_id(program, path, stat):
    """The path stays with the OS adapter. Bind identity and version separately."""
    value = str(path).casefold().encode("utf-8")
    return dict(app=program, binary=hashlib.sha256(value).hexdigest()[:24],
                version=hashlib.sha256(f"{stat.st_size}/{stat.st_mtime_ns}".encode()).hexdigest()[:16])


def valid_profile(profile):
    if type(profile) is not dict or set(profile) != {"app", "binary", "version", "site"}:
        return False
    if not all(type(v) is str for v in profile.values()):
        return False
    name, host = profile["app"], profile["site"]
    if (not re.fullmatch(r"[\w][\w .()+-]{0,62}", name)
            or not re.fullmatch("[a-f0-9]{24}", profile["binary"])
            or not re.fullmatch("[a-f0-9]{16}", profile["version"])
            or recall.SENSITIVE.search(name) or recall.SECRET.search(name)):
        return False
    if not host:
        return True
    from .research import public_name
    return public_name(host)


def packet(identity, profile, revision, page=""):
    if not valid_profile(profile):
        return ""
    fields = [identity, profile, revision]
    if page:
        fields.append(page)
    return base64.b64encode(json.dumps(fields, separators=(",", ":")).encode()).decode()


def unpack(data, target, *, scoped=False):
    key, profile, stamp, *extra = json.loads(base64.b64decode(data, validate=True))
    if extra and (len(extra) != 1 or type(extra[0]) is not str or not re.fullmatch(r"[a-f0-9]{24}", extra[0])):
        return None
    if (not target or key != [target.hwnd, target.pid, target.started] or type(stamp) is not int
            or not valid_profile(profile)):
        return None
    return (profile, stamp, extra[0] if extra else "") if scoped else (profile, stamp)


def fingerprint(salt, *parts):
    return hashlib.blake2s(json.dumps(parts, separators=(",", ":")).encode(), key=salt, digest_size=12).hexdigest()


def words(text):
    return {w for w in recall.normalize(text).split() if 2 < len(w) <= 32 and not w.isdecimal()}


def materialize(row):
    if (type(row) is not dict or row.get("kind") not in KINDS or row.get("disabled")
            or row.get("protected") or row.get("password") or row.get("enabled") is False):
        return None
    parents = row.get("in", [])
    labels = [row.get("label"), row.get("group", ""), *(parents[:4] if isinstance(parents, list) else [])]
    if any(not isinstance(s, str) or len(s) > 150 or "@" in s or "://" in s or not s.isprintable()
           or recall.SECRET.search(s) or recall.SENSITIVE.search(s) for s in labels):
        return None
    label, *groups = map(recall.normalize, (*labels[:2], *semantic_path(labels[2:])))
    if not label or label.isdecimal() or row["kind"] in ("readout", "text"):
        return None
    trail = tuple(x for x in groups if x)
    return label, trail


@dataclass(frozen=True)
class Node:
    key: str
    role: str
    name: str
    trail: tuple
    ref: str
    state: str


def outline(salt, rows):
    """Keep only unambiguous structural identities. The live labels die with this observation."""
    nodes = []
    for row in rows[:48]:
        parts = materialize(row)
        if parts is None:
            continue
        name, trail = parts
        role = row["kind"]
        ref = row.get("ref") or ""
        state = "".join(k[0] + str(int(row[k])) for k in ("expanded", "selected", "on")
                        if type(row.get(k)) is bool)
        if row.get("state") in ("on", "off"):
            state += row["state"]
        key = fingerprint(salt, role, name, trail)
        nodes.append(Node(key, role, name, trail, ref if re.fullmatch(r"c\d+_\d+", ref) else "", state))
    count = Counter(n.key for n in nodes)
    refs = Counter(n.ref for n in nodes if n.ref)
    return {n.key: n for n in nodes if count[n.key] == 1 and (not n.ref or refs[n.ref] == 1)}


def targets(step, nodes):
    """A field value or a dictated string is never a control identifier."""
    op = step["op"]
    role = ROLE.get(op, "field" if op in ("edit", "fill") else None)
    if not role:
        return []
    items = step.get("fields", []) if op == "fill" else [step]
    found = []
    for item in items:
        if not isinstance(item, dict):
            return []
        ref = item.get("ref")
        text = item.get("label" if op == "fill" else "field" if role == "field" else "text")
        if not ref and not isinstance(text, str):
            return []
        candidates = [key for key, n in nodes.items() if n.role == role and
                      (n.ref == ref if ref else n.name == recall.normalize(text))]
        if len(candidates) != 1:
            return []
        found.extend(candidates)
    return found


def fresh(now, then, days=30):
    return 0 <= now - then < days * DAY


def trim(items, maximum):
    return dict(sorted(items.items(), key=lambda p: -p[1]["seen"])[:maximum])


def remember(graph, salt, current, now):
    for key, n in current.items():
        groups = [fingerprint(salt, "group", g) for g in n.trail]
        graph["nodes"][key] = dict(role=n.role, parent=groups, state=n.state, seen=now,
                                   parent_node=(fingerprint(salt, "group", n.trail[0], n.trail[1:]) if n.trail else ""),
                                   terms=sorted(fingerprint(salt, w) for w in words(n.name))[:8])
    graph["nodes"] = trim(graph["nodes"], 192)


def layout_signature(salt, nodes):
    """Bind broad-read experience to an identical local view, never to a saved handle."""
    if len(nodes) < 2:
        return ""
    return fingerprint(salt, "layout-v1", sorted((key, n.state) for key, n in nodes.items()))


def peer_signature(salt, nodes, key):
    """An unrelated sidebar can change while the exact group and its state stay intact."""
    focus = nodes.get(key)
    if not focus or not focus.trail:
        return ""
    return layout_signature(salt, {k: n for k, n in nodes.items()
                                   if n.role == focus.role and n.trail == focus.trail})


def update_graph(graph, salt, before, after, step, status, method, now, *, page="", route="", receipts=None):
    """Only an independently confirmed effect can connect an action to a resulting state."""
    op = step["op"]
    graph["observations"] += 1
    remember(graph, salt, before, now)
    remember(graph, salt, after, now)
    if status == "read":
        return
    if status == "miss":
        graph["misses"] += 1
        graph["streak"] = min(graph["streak"] + 1, 32)
    else:
        graph["wins"] += 1
        graph["streak"] = 0
    selected = targets(step, before)
    # Accessibility providers can expose a composite control as an editable
    # field while verifying expansion on its container. Associate the receipt
    # only when the same unique field is present on both sides. This never
    # changes the role or reference that can authorize a future operation.
    if (not selected and status == "win" and method == "accessibility"
            and op in ("expand", "collapse") and not step.get("ref") and step.get("text")):
        name = recall.normalize(step["text"])
        prior = [k for k, n in before.items() if n.name == name]
        current = [k for k, n in after.items() if n.name == name]
        if len(prior) == 1 and prior == current and before[prior[0]].role == "field":
            selected = prior
    changed = [k for k, n in after.items() if k not in before or before[k].state != n.state]
    for key in selected or [""]:
        state = before[key].state if key else ""
        ident = fingerprint(salt, op, method, key, state, page) if page else fingerprint(salt, op, method, key, state)
        old = graph["edges"].get(ident)
        if not old or not fresh(now, old["seen"]):
            old = dict(node=key, op=op, via=method, state=state, wins=0, misses=0, reveals=[])
        old.update(seen=now, last=status)
        if page:
            old["page"] = page
        old.pop("witness", None)
        old.pop("route", None)
        if status != "win":
            old.pop("lesson", None)
        if status == "win" and (route or len(selected) == 1):
            if route:
                old["route"] = route
            if receipts is not None:
                old["witness"] = os.urandom(12).hex()
                receipts.append((ident, old["witness"]))
        # Only a single verified action can attest a particular live layout.
        old["layout"] = layout_signature(salt, before) if status == "win" and len(selected) == 1 else ""
        old["peers"] = (peer_signature(salt, before, key) if old["layout"] and
                        op in ("set_toggle", "set_range", "set_value") else "")
        if status == "win":
            old["wins"] += 1
            # Changes after a composite action cannot be assigned to an individual control.
            old["reveals"] = [k for k in changed if k != key][:12] if len(selected) == 1 else []
        else:
            old["misses"] += 1
            old["reveals"] = []
        graph["edges"][ident] = old
    graph["edges"] = trim(graph["edges"], 192)


def observe_disclosure(graph, salt, before, after, step, page, now):
    """Record a control discovery, never a successful task or a reusable command."""
    if step.get("op") != "invoke" or not step.get("ref"):
        return
    selected = targets(step, before)
    layout = layout_signature(salt, before)
    if len(selected) != 1 or not layout:
        return
    key = selected[0]
    opened = [k for k, n in after.items() if k not in before and n.ref]
    if not opened:
        return
    discoveries = graph.setdefault("discoveries", {})
    ident = fingerprint(salt, "disclosure-v1", layout, key, page)
    discoveries[ident] = dict(node=key, layout=layout, page=page, seen=now, reveals=opened[:12],
                              witness=os.urandom(12).hex())
    graph["discoveries"] = trim(discoveries, 64)
    return ident, discoveries[ident]["witness"]


def suggestions(graph, salt, live, query, now, *, allow_docs, objective=""):
    """Walk confirmed incoming edges locally. Return only refs from this fresh read, never a plan."""
    sought = {fingerprint(salt, word) for word in words(query)}
    planning = not sought and bool(objective)
    if planning:
        sought = {fingerprint(salt, word) for word in words(objective)}
    # A voice-first inspection often has neither a search filter nor a
    # text goal. Never infer intent from an unmatched or private query.
    broad = not query and not objective
    if not sought and not broad:
        return []
    layout = layout_signature(salt, live) if broad or graph.get("discoveries") else ""
    if broad and not layout:
        return []
    known = {k: n for k, n in graph["nodes"].items() if fresh(now, n["seen"])}
    def matches(terms):
        return bool(terms) and (set(terms) <= sought if planning else sought <= set(terms))
    wanted = set() if broad else {k for k, n in known.items() if matches(n["terms"])}
    docs = graph.get("research", {})
    weighted = {}
    if not broad and allow_docs and fresh(now, docs.get("seen", 0), 7):
        for key, terms in docs.get("matches", {}).items():
            if key in known and (sought <= set(terms) or planning and len(sought.intersection(terms)) >= 2):
                wanted.add(key)
                weighted[key] = (1, "public reference")
    edges = [e for e in graph["edges"].values() if e["node"] in known and e["last"] == "win"
             and fresh(now, e["seen"]) and e["wins"] > e["misses"]]
    # A path suggests where to look next, never which command to run.
    frontier = wanted.difference(live)
    for distance in range(3):
        upstream = set()
        groups = {known[k]["parent_node"] for k in frontier if k in known}
        for key, node in live.items():
            if (node.role == "group" and "e1" not in node.state
                    and key in groups
                    and sum(n.role == "group" and n.name == node.name for n in live.values()) == 1):
                weighted[key] = max(weighted.get(key, (0, "")), (3, "observed parent"))
        for edge in edges:
            key = edge["node"]
            if key in live and edge["state"] != live[key].state:
                continue
            if broad:
                if edge.get("lesson") == layout and key in live:
                    weighted[key] = (edge["seen"], "verified after correction")
                elif edge.get("layout") == layout and key in live:
                    weighted[key] = (edge["seen"], "verified on this layout")
                continue
            if key in wanted and distance == 0:
                score = 10
            elif frontier.intersection(edge["reveals"]):
                upstream.add(key)
                score = 6 - distance
            else:
                continue
            weighted[key] = max(weighted.get(key, (0, "")), (score, "previously verified" if score == 10 else "related group"))
        frontier = upstream - wanted
        wanted = wanted | frontier
        if not frontier:
            break
    # A panel appearing after a click is useful for navigation. It proves
    # neither causation nor completion. Keep it below confirmed matches and
    # bind both ends to the original scope. Only today's live refs can leave.
    for item in graph.get("discoveries", {}).values():
        key = item["node"]
        if (key in live and key in known and key not in weighted and item["layout"] == layout
                and fresh(now, item["seen"], 7)):
            if broad:
                weighted[key] = (0, "previously revealed controls")
            elif any(k in known and k not in live and matches(known[k]["terms"]) for k in item["reveals"]):
                weighted[key] = (2, "related controls appeared")
    unreliable = {edge["node"] for edge in graph["edges"].values()
                  if edge["last"] in ("miss", "corrected") and edge["node"] in live
                  and edge["state"] == live[edge["node"]].state and fresh(now, edge["seen"])}
    ranked = sorted((v[0], live[k].ref, v[1]) for k, v in weighted.items()
                    if k in live and k not in unreliable and live[k].ref)
    return [[ref, evidence] for _, ref, evidence in reversed(ranked[-3:])]


def blank(profile):
    host = profile["site"]
    return dict(kind="application", topic=host or profile["app"], app=profile["app"],
                profile=profile, source="local", observations=0, wins=0, misses=0, streak=0,
                nodes={}, edges={})


def index(library, db, profile):
    db.execute("CREATE TABLE IF NOT EXISTS applications(id TEXT PRIMARY KEY, updated INTEGER, data BLOB NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS application_salt(id INTEGER PRIMARY KEY, data BLOB NOT NULL)")
    row = db.execute("SELECT data FROM application_salt WHERE id=1").fetchone()
    if row:
        salt = library.unseal(row[0])
    else:
        salt = os.urandom(32)
        db.execute("INSERT INTO application_salt VALUES(1,?)", (library.seal(salt),))
    key = fingerprint(salt, profile["binary"], profile["site"])
    return key, hashlib.blake2s(key.encode(), key=salt).digest()


def surface_id(library, profile, address):
    """Opaque per-page identifier. No URL, query, fragment or control data in the graph."""
    if not profile["site"]:
        return ""
    from urllib.parse import urlsplit
    parts = urlsplit(address or "")
    if (parts.scheme != "https" or parts.hostname != profile["site"] or parts.username is not None
            or parts.password is not None or len(address) > 4096):
        return None
    # Key the entire location locally. In particular two routes of a single-page
    # app must not borrow one another's higher-level tool preferences.
    with closing(library.connect()) as db, db:
        db.execute("PRAGMA busy_timeout=20")
        db.execute("BEGIN IMMEDIATE")
        _, salt = index(library, db, profile)
    return fingerprint(salt, "page-v1", address)


def route_packet(profile, revision, page):
    if (not valid_profile(profile) or type(revision) is not int or page is None
            or not re.fullmatch(r"[0-9a-f]{24}" if profile["site"] else "", page)):
        return ""
    return base64.b64encode(json.dumps(["route", profile, revision, page], separators=(",", ":")).encode()).decode()


def summarize(graph):
    roles = Counter(n["role"] for n in graph["nodes"].values())
    summary = ", ".join(f"{count} {kind}" for kind, count in sorted(roles.items()))
    graph["detail"] = (f"{graph['observations']} observations · {graph['wins']} verified · {graph['misses']} misses\n"
                       + (summary or "No labeled controls yet."))


def describe(graph):
    """A local, readable projection for Memory. No captured text, handles or full paths."""
    lines = [graph["detail"], "", "Control graph"]
    counts = Counter((n["role"], len(n["parent"])) for n in graph["nodes"].values())
    for (role, depth), count in sorted(counts.items()):
        lines.append(f"{role} × {count}" + (f" · inside {depth} groups" if depth else ""))
    lines += ["", "Experience"]
    for edge in sorted(graph["edges"].values(), key=lambda x: -x["seen"]):
        nodes = graph["nodes"]
        role = nodes.get(edge["node"], {}).get("role", "surface")
        children = sorted({nodes[k]["role"] for k in edge["reveals"] if k in nodes})
        result = " → " + ", ".join(children) if children else ""
        lines.append(f"{edge['op'].replace('_', ' ')} · {role} · {edge['via']}{result}")
        if edge.get("corrections"):
            lines.append(f"  {edge['corrections']} corrected by feedback")
        lines.append(f"  {edge['wins']} verified · {edge['misses']} misses · "
                     + time.strftime("%b %d, %H:%M", time.localtime(edge["seen"])))
    if not graph["edges"]:
        lines.append("No verified actions or misses yet.")
    discoveries = sum(fresh(int(time.time()), item["seen"], 7) for item in graph.get("discoveries", {}).values())
    if discoveries:
        lines.append(f"Navigation hints · {discoveries} observed control changes. No saved commands.")
    docs = graph.get("research")
    lines += ["", "Public references"]
    if docs:
        lines.append(time.strftime("%b %d, %Y · %H:%M", time.localtime(docs["seen"])))
        for item in docs["sources"]:
            lines.append(f"{item['host']} · {item['kind']} · {item['digest'][:10]}")
        lines.append(f"{len(docs['matches'])} related controls · advisory only")
    else:
        lines.append("No public references checked yet.")
    return "\n".join(lines)


def save(library, db, key, graph, valid):
    graph["updated"] = time.time_ns()
    summarize(graph)
    encoded = library.seal(json.dumps(graph, separators=(",", ":")).encode())
    if not valid():
        db.rollback()
        return False
    db.execute("INSERT OR REPLACE INTO applications VALUES(?,?,?)", (key, graph["updated"], encoded))
    db.execute("DELETE FROM applications WHERE id IN (SELECT id FROM applications ORDER BY updated DESC LIMIT -1 OFFSET 256)")
    return True


class Catalog:
    """One indexed record per application and site. Public I/O is never on the action path."""

    def __init__(self, library, *, researcher=None):
        self.library = library
        self.researcher = researcher
        self.busy = threading.Lock()
        self.cooldown = {}

    def reject(self, ticket, valid):
        """Withdraw only the exact positive observation the speaker corrected."""
        key, profile, revision, ident, witness = ticket
        lib = self.library
        if not valid() or not lib.path.is_file():
            return False
        with closing(lib.connect()) as db, db:
            db.execute("PRAGMA busy_timeout=100")
            db.execute("BEGIN IMMEDIATE")
            if lib.learning_revision(db) != revision:
                return False
            row = db.execute("SELECT data FROM applications WHERE id=?", (key,)).fetchone()
            if not row:
                return False
            graph = json.loads(lib.unseal(row[0]))
            item = graph.get("discoveries", {}).get(ident)
            if item and graph["profile"] == profile and witness and item["witness"] == witness:
                del graph["discoveries"][ident]
                return save(lib, db, key, graph, valid)
            edge = graph["edges"].get(ident)
            if (graph["profile"] != profile or not edge or edge.get("witness") != witness
                    or not witness or edge["last"] != "win" or not valid()):
                return False
            edge.pop("witness")
            edge["withdrawn_from"] = edge.pop("lesson", "") or edge.get("layout", "")
            edge["withdrawn_id"] = witness
            edge.update(last="corrected", corrections=edge.get("corrections", 0)+1,
                        layout="", peers="", reveals=[], wins=max(0, edge["wins"]-1))
            graph["wins"] = max(0, graph["wins"]-1)
            return save(lib, db, key, graph, valid)


    def prefers_controls(self, profile, revision, valid, *, address=None, routes=None):
        """Routing hint only. No labels, actions or durable identifiers leave this query."""
        if not valid_profile(profile) or type(revision) is not int or not valid():
            return False
        lib = self.library
        if not lib.path.is_file():
            return False
        now = int(time.time())
        with closing(lib.connect()) as db:
            db.execute("PRAGMA busy_timeout=20")
            db.execute("BEGIN")
            if lib.learning_revision(db) != revision:
                return False
            # Unlike recording an interaction, this probe never creates a graph or salt.
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='application_salt'").fetchone():
                return False
            salt = db.execute("SELECT data FROM application_salt WHERE id=1").fetchone()
            if not salt:
                return False
            master = lib.unseal(salt[0])
            key = fingerprint(master, profile["binary"], profile["site"])
            row = db.execute("SELECT data FROM applications WHERE id=?", (key,)).fetchone()
            if not row:
                return False
            graph = json.loads(lib.unseal(row[0]))
        if graph["profile"] != profile or not fresh(now, graph["updated"] // 10**9):
            return False
        page = ""
        if profile["site"] and address:
            page = fingerprint(hashlib.blake2s(key.encode(), key=master).digest(), "page-v1", address)
        recent = [e for e in graph["edges"].values() if fresh(now, e["seen"]) and e.get("page", "") == page]
        if routes is not None and valid() and lib.learning_revision() == revision:
            for e in recent:
                if (e.get("route") in ("search_here", "document_action") and e["last"] == "win"
                        and e["wins"] > e["misses"] and bool(page) == bool(profile["site"])):
                    routes.add(e["route"])
        edges = [e for e in recent if e["node"]]
        # Different verified controls or repeat evidence. A miss on the
        # matching capability or a recent failure streak cancels the hint.
        usable = [e for e in edges if e["via"] == "accessibility"
                  and e["op"] in ("set_toggle", "set_range", "set_value", "expand", "choose")
                  and e["last"] == "win" and e["wins"] > e["misses"]]
        return bool(not graph["streak"] and any(e.get("layout") for e in usable)
                    and sum(e["wins"] for e in usable) >= 2
                    and sum(e["wins"] for e in usable) * 2 >= sum(e["wins"] for e in edges)
                    and valid() and lib.learning_revision() == revision)

    def observe(self, profile, revision, before, after, step, status, method, valid,
                *, query="", objective="", public=False, process=None, strategies=None,
                page="", route="", receipts=None, correction=None):
        if (not valid_profile(profile) or type(revision) is not int or not valid()
                or status not in ("read", "win", "miss") or step.get("op") not in TECHNIQUES
                or method not in ("accessibility", "browser", "visual")
                or page and (not profile["site"] or not re.fullmatch(r"[a-f0-9]{24}", page))
                or route and (route not in ("search_here", "document_action")
                              or bool(profile["site"]) != bool(page))):
            return []
        lib = self.library
        now = int(time.time())
        with closing(lib.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if revision != lib.learning_revision(db):
                return []
            key, salt = index(lib, db, profile)
            record = db.execute("SELECT data FROM applications WHERE id=?", (key,)).fetchone()
            graph = json.loads(lib.unseal(record[0])) if record else blank(profile)
            if graph["profile"] != profile or record and not fresh(now, graph["updated"] // 10**9, 30):
                graph = blank(profile)
            first, last = outline(salt, before), outline(salt, after)
            online = public and lib.public_enabled(db)
            local_edges = {k: e for k, e in graph["edges"].items() if e.get("page", "") == page}
            discoveries = {k: e for k, e in graph.get("discoveries", {}).items() if e["page"] == page}
            hints = (suggestions(dict(graph, edges=local_edges, discoveries=discoveries), salt, last, query,
                                 now, allow_docs=online, objective=objective)
                     if status in ("read", "miss") and step["op"] != "invoke" else [])
            # A failed label filter can still return a complete layout.
            # Keep optimizer signals local and separate from intent hints.
            shared_read = False
            if strategies is not None and step.get("op") == "inspect" and method == "accessibility":
                layout = layout_signature(salt, last)
                if layout:
                    eligible = [e for e in local_edges.values()
                                if e["node"] in last and e["via"] == method
                                and e["state"] == last[e["node"]].state and fresh(now, e["seen"])]
                    misses = {e["node"] for e in eligible if e["last"] in ("miss", "corrected")}
                    shared_read = any(e["node"] not in misses
                                      and (e.get("layout") == layout or e.get("lesson") == layout or
                                           e.get("peers") and e["peers"] == peer_signature(salt, last, e["node"]))
                                      and e["last"] == "win" and e["wins"] > e["misses"]
                                      and e["op"] in ("set_toggle", "set_range", "set_value")
                                      for e in eligible)
            witnessed = [] if receipts is not None else None
            update_graph(graph, salt, first, last, step, status, method, now, page=page, route=route, receipts=witnessed)
            if (status == "read" and step["op"] == "invoke" and method in ("accessibility", "browser")
                    and bool(page) == bool(profile["site"])):
                record = observe_disclosure(graph, salt, first, last, step, page, now)
                if record and witnessed is not None:
                    witnessed.append(record)
            # A repair may start with an undo and end with a narrow control
            # read. Associate the independently verified replacement with the
            # original layout only. Never infer values, coordinates or replay.
            if (status == "win" and witnessed and len(witnessed)==1 and correction
                    and correction[:3]==(key,profile,revision)):
                rejected = graph["edges"].get(correction[3])
                replacement = graph["edges"].get(witnessed[0][0])
                if (rejected and replacement and rejected["last"]=="corrected"
                        and rejected.get("withdrawn_id")==correction[4] and rejected.get("withdrawn_from")
                        and rejected.get("page","")==page and rejected["node"] and replacement["node"]
                        and rejected["node"]!=replacement["node"]
                        and rejected["node"] in graph["nodes"] and replacement["node"] in graph["nodes"]
                        and graph["nodes"][rejected["node"]]["role"]==graph["nodes"][replacement["node"]]["role"]
                        and all(rejected[k]==replacement[k] for k in ("op","state","via"))):
                    replacement["lesson"] = rejected["withdrawn_from"]
                    # A later independent action in the turn is not a second replacement.
                    rejected.pop("withdrawn_id", None)
            if not save(lib, db, key, graph, valid):
                return []
            if witnessed:
                receipts.extend((key, profile, revision, ident, stamp) for ident, stamp in witnessed)
        previous = graph.get("research", {})
        # Learn from a recurring gap, never from a refusal, unconfirmed write or access barrier.
        if (online and graph["streak"] >= 2 and graph["nodes"] and not hints
                and not fresh(now, previous.get("seen", 0), 7 if previous.get("matches") else 1)):
            interests = {fingerprint(salt, term) for term in words(query or objective)}
            self.schedule(key, profile, process, salt, revision, graph["nodes"], valid, interests)
        if not valid() or lib.learning_revision(online=bool(online and hints)) != revision:
            return []
        if shared_read:
            strategies.add("verify_peers")
        return hints

    def schedule(self, key, profile, process, salt, revision, nodes, valid, interests):
        if not self.busy.acquire(blocking=False):
            return
        started = time.monotonic()
        self.cooldown = {k: t for k, t in self.cooldown.items() if t > started}
        if key in self.cooldown:
            self.busy.release()
            return
        self.cooldown[key] = started + 900
        def job():
            try:
                self.research(key, profile, process, salt, revision, nodes, valid, interests)
            except Exception:
                # A reference outage must have no effect on a task or its evidence.
                pass
            finally:
                self.busy.release()
        threading.Thread(target=job, name="public-reference", daemon=True).start()

    def research(self, key, profile, process, salt, revision, nodes, valid, interests):
        from . import research
        lib = self.library
        def active():
            return valid() and lib.learning_revision(online=True) == revision
        if not active():
            return
        def relevance(title):
            # Only compare a public link locally. Never put query terms in an outbound URL.
            return len(interests.intersection(fingerprint(salt, term) for term in words(title)))
        if self.researcher:
            pages = self.researcher(profile, process, active)
        else:
            pages = research.discover(profile, process, active, relevance=relevance)
        if not pages or not active():
            return
        matches, sources = {}, []
        for host, category, digest, fragments in pages:
            sources.append(dict(host=host, kind=category, digest=digest))
            for i, fragment in enumerate(fragments):
                if i % 80 == 0 and not active():
                    return
                keys = {fingerprint(salt, w) for w in sorted(words(fragment))[:24]}
                if not keys:
                    continue
                for ident, node in nodes.items():
                    if node["terms"] and set(node["terms"]) <= keys:
                        matches.setdefault(ident, set()).update(keys)
        evidence = dict(seen=int(time.time()), sources=sources,
                        matches={k: sorted(v)[:48] for k, v in matches.items()})
        with closing(lib.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if lib.learning_revision(db, online=True) != revision or not valid():
                return
            record = db.execute("SELECT data FROM applications WHERE id=?", (key,)).fetchone()
            if not record:
                return
            graph = json.loads(lib.unseal(record[0]))
            if profile == graph["profile"]:
                graph["research"] = evidence
                save(lib, db, key, graph, valid)


class Experience:
    """Join an authorized host lease, a current window and a settled action using its one-use token."""

    def __init__(self, library, access):
        self.catalog = Catalog(library)
        self.access = frozenset(access)
        self.last = self.pending = self.recent = self.repair = None
        self.lock = threading.Lock()
        self.event = threading.Event()

    def revoke(self):
        with self.lock:
            self.last = self.pending = self.recent = self.repair = None
            self.event.set()

    def accept(self, token, data):
        with self.lock:
            if not self.pending or token != self.pending[0]:
                return
            self.pending = (token, data)
            if data != "check":
                self.event.set()

    def issue(self, token):
        with self.lock:
            self.event.clear()
            self.pending = (token, None)

    def supersede(self):
        # Later writes, including unsupported or uncertain ones, must not
        # leave an older success eligible for a correction by association.
        with self.lock:
            self.recent = None

    def remember_action(self, cmd, epoch, tickets):
        self.recent = ((getattr(cmd, "turn", None), epoch, time.monotonic(), tickets[0])
                       if len(tickets) == 1 else None)

    def correction(self, cmd):
        with self.lock:
            recent = self.recent
        if (recent and type(recent[0]) is int and recent[0]+1 == cmd.turn
                and recent[1] == cmd.revocations and time.monotonic()-recent[2] <= 180
                and not cmd.stopped.is_set() and not cmd.paused.is_set()):
            return recent

    async def reject_previous(self, cmd, recent):
        import asyncio
        if not recent or self.correction(cmd) is not recent:
            return False
        def valid():
            return self.correction(cmd) is recent
        try:
            saved = await asyncio.to_thread(self.catalog.reject, recent[3], valid)
            with self.lock:
                if saved and self.recent is recent:
                    self.repair = (cmd.turn, cmd.revocations, recent[3])
            return saved
        finally:
            with self.lock:
                if self.recent is recent:
                    self.recent = None

    async def settle_route(self, cmd, token, epoch, receipt):
        """The host sends a page binding only after verifying results on that surface."""
        import asyncio
        with self.lock:
            if not self.pending or token != self.pending[0]:
                return
            data = self.pending[1]
            self.pending = None
        if not data or not receipt.committed or receipt.operation != "search_here" or not ACCESS <= self.access:
            return
        kind, profile, revision, page = json.loads(base64.b64decode(data, validate=True))
        if (kind != "route" or route_packet(profile, revision, page) != data
                or ("web" if profile["site"] else "apps") not in self.access):
            return
        turn, tickets = cmd.turn, []
        def valid():
            return (turn == cmd.turn and epoch == cmd.revocations and not cmd.stopped.is_set()
                    and not cmd.paused.is_set())
        await asyncio.to_thread(self.catalog.observe, profile, revision, [], [], {"op": receipt.operation},
                                "win", "accessibility", valid, page=page, route=receipt.operation, receipts=tickets)
        with self.lock:
            if valid():
                self.remember_action(cmd, epoch, tickets)


    async def settle(self, cmd, token, epoch, step, result, receipt, coverage, notify, *, web=False, objective="", route=""):
        import asyncio
        with self.lock:
            if not self.pending or token != self.pending[0]:
                return
            _, data = self.pending
        if (not data or not step or step.get("op") not in TECHNIQUES or not ACCESS <= self.access
                or receipt.state in ("blocked", "declined", "revoked", "incomplete")):
            return
        window = cmd.window
        target = window.target
        def current():
            return (target is not None and cmd.window is window and window.target is target
                    and cmd.revocations == epoch and not cmd.paused.is_set() and not cmd.stopped.is_set()
                    and window.current())
        if not current():
            return
        if data == "check":
            notify("check_surface", token=token)
            if not await asyncio.to_thread(self.event.wait, .30):
                return
        with self.lock:
            if not self.pending or token != self.pending[0]:
                return
            data = self.pending[1]
            self.pending = None
            last, self.last = self.last, None
        if not data or data in ("-", "check") or not current():
            return
        profile, revision, page = unpack(data, target, scoped=True) or (None, None, None)
        if not profile or (profile["site"] and "web" not in self.access):
            return
        op = step["op"]
        rows = result.get("controls", [])
        old = []
        prior_query = ""
        if (last and last[0] is target and last[1:4] == (profile, revision, epoch) and last[7] == page):
            old = last[4]
            if last[5] == getattr(cmd, "turn", None):
                prior_query = last[6]
        inspect = op == "inspect"
        query = step.get("text", "") if inspect else ""
        missing = bool(query and coverage and not coverage.get("candidates"))
        if receipt.proof == "verified" and receipt.committed:
            status = "win"
        elif receipt.proof == "unmatched" or missing and receipt.state == "observed":
            status = "miss"
        elif receipt.state == "observed" and op in ("view", "inspect"):
            status = "read"
        elif (op == "invoke" and step.get("ref") and old and rows and receipt.proof == "needs_check"
              and result.get("evidence") == "visible controls" and result.get("result") == "completed"
              and not result.get("interruption") and (web or getattr(window, "control_delta", False) is True)):
            # The trusted adapter compared the visible controls before and
            # after dispatch. Do not turn a pending check into a success.
            status = "read"
        else:
            return
        method = "browser" if web else "visual" if op in ("view", "click", "drag", "double_click") else "accessibility"
        fix = self.repair
        correction = fix[2] if fix and fix[:2] == (getattr(cmd,"turn",None),epoch) else None
        strategies, tickets = set(), []
        # Persistent controls returned with a refreshed dialog are current
        # targets, but are not evidence that navigation revealed them.
        observed = rows[:result["changed"]] if op == "invoke" and type(result.get("changed")) is int else rows
        hints = await asyncio.to_thread(self.catalog.observe, profile, revision, old, observed, step, status,
                                        method, current, query=query or prior_query, objective=objective,
                                        public="web" in self.access and bool(profile["site"] or "apps" in self.access),
                                        process=(target.pid, target.started), strategies=strategies, page=page, route=route, receipts=tickets,
            correction=correction)
        if not current():
            return
        trimmed = [{k: v for k, v in r.items() if k in ("kind", "label", "group", "in", "state", "ref",
                    "on", "selected", "expanded", "enabled", "disabled", "protected", "password")} for r in rows[:48]]
        with self.lock:
            if current():
                self.last = (target, profile, revision, epoch, trimmed, getattr(cmd, "turn", None),
                             query if missing else "", page)
                if status == "win" or tickets:
                    self.remember_action(cmd, epoch, tickets)
                if hints:
                    result["experience"] = {"relatedLiveControls": hints, "advisoryOnly": True}
                return "verify_peers" in strategies
