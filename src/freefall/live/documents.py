"""Scoped document tools from explicitly registered local MCP servers.

The registration and executable digest belong to the operator. Neither the
model, the document nor tools/list can extend this allowlist. Every invocation
is a new, offline document session working on a private copy. The caller owns
path validation and exclusive publication of the returned bytes.
"""
from __future__ import annotations

from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import zipfile

from .credit_budget import Stop

FORMATS = {".xlsx":"xl/workbook.xml",".docx":"word/document.xml",".pptx":"ppt/presentation.xml"}
CONFIG = Path(os.sys.executable).resolve().parent.parent / "document-servers.json"
MAX_BYTES = 8*1024*1024


def providers():
    """No implicit service discovery, remote connections, paths or secrets in model context."""
    if os.name!="nt" or CONFIG.parent.name!="brain" or not CONFIG.is_file():
        return {}
    try:
        if CONFIG.resolve()!=CONFIG or CONFIG.stat().st_size>65536:
            return {}
        entries=json.loads(CONFIG.read_text("utf-8"))
        return {ext:dict(p,extension=ext) for ext,p in entries.items() if ext in FORMATS and type(p) is dict
                and re.fullmatch(r"[\w .+-]{1,40}",p["label"])}
    except (ValueError,TypeError,KeyError,OSError,AttributeError):
        return {}


def guidance():
    entries=providers()
    if not entries:return ""
    labels=", ".join(p["label"]+" "+ext for ext,p in entries.items())
    return (" Installed file tools: "+labels+". For a saved document, slide or spreadsheet use workspace search "
            "with its file or folder name, then inspect the exact path, then export to a NEW file. "
            "Never guess contents, app names or overwrite. Use only path for a brand-new document. ")


def catalog():
    return [dict(format=ext,name=name,arguments=args,required=p["required"].get(name,[]))
            for ext,p in providers().items() if type(p.get("tools")) is dict and type(p.get("required")) is dict
            for name,args in p["tools"].items()]


def validate_calls(p,calls):
    if type(calls) is not list or not 1<=len(calls)<=12:
        raise Stop("action")
    normalized=[]
    for row in calls:
        if type(row) is not dict or set(row)!={"name","arguments"}:
            raise Stop("action")
        name,values=row["name"],row["arguments"]
        ext=p.get("extension")
        if type(name) is str and ext in FORMATS and name not in p["tools"]:
            # Some clients qualify a server operation with its format. Only
            # accept our selected format, exactly once, before allowlist lookup.
            name=name.removeprefix(ext+".")
        if (type(name) is not str or name not in p["tools"] or type(values) is not dict
                or set(values)-set(p["tools"][name]) or not set(p["required"].get(name,[]))<=set(values)):
            raise Stop("action")
        for key,value in values.items():
            if key in ("path","url","window","doc","port","template","file","command","password","script"):
                raise Stop("action")
            kind=p["tools"][name][key]
            if kind=="matrix":
                if (type(value) is not list or not value or len(value)>80
                        or any(type(line) is not list or not 1<=len(line)<=40 for line in value)):
                    raise Stop("action")
                for line in value:
                    for cell in line:
                        if cell is None or type(cell) in (bool,int,float) and abs(cell)<1e15:continue
                        if type(cell) is not str or len(cell)>220 or not cell.isprintable():
                            raise Stop("action")
                        if cell.lstrip().startswith(("=","+","-","@")) and not re.fullmatch(
                                r"=(?:[A-Z]{1,2}\d{1,4}(?:[+*/-][A-Z]{1,2}\d{1,4})+|"
                                r"(?:SUM|AVERAGE|MIN|MAX|COUNT)\([A-Z]{1,2}\d{1,4}:[A-Z]{1,2}\d{1,4}\))",
                                cell,re.I):
                            raise Stop("action")
            elif kind=="order_columns":
                if type(value) is not list or not 1<=len(value)<=8:
                    raise Stop("action")
                for key_spec in value:
                    if (type(key_spec) is not dict or set(key_spec)!={"column","order"}
                            or type(key_spec["column"]) is not str or not re.fullmatch("[A-Z]{1,2}",key_spec["column"])
                            or key_spec["order"] not in ("asc","desc")):
                        raise Stop("action")
            elif kind=="boolean":
                if type(value) is not bool:raise Stop("action")
            elif kind=="number":
                if type(value) not in (float,int) or not 0<=value<=4096:raise Stop("action")
            elif kind=="range":
                if type(value) is not str or not re.fullmatch(r"[a-zA-Z]{1,2}[1-9]\d{0,3}(?::[a-zA-Z]{1,2}[1-9]\d{0,3})?",value):
                    raise Stop("action")
            elif kind!="text" or type(value) is not str or len(value)>2000 or any(
                    not ch.isprintable() and ch not in "\n\t" for ch in value):
                raise Stop("action")
        normalized.append(dict(name=name,arguments=values))
    return normalized


def category_evidence(contents):
    """Ephemeral column associations for comparing small tables. Retain no cell text."""
    try:
        view=json.loads(contents)
        if type(view) is dict and type(view.get("active_view")) is str:
            view=json.loads(view["active_view"])
        rows=view.get("values") if type(view) is dict else None
        if (type(rows) is not list or not 3<=len(rows)<=81 or type(rows[0]) is not list
                or not 1<=len(rows[0])<=40 or any(type(r) is not list for r in rows)):return {}
        columns={}
        for index,label in enumerate(rows[0]):
            if type(label) is not str or not label.strip() or rows[0].count(label)!=1:continue
            values=[r[index] for r in rows[1:] if index<len(r) and r[index] not in (None,"")]
            if len(values)>=2 and all(type(x) is str and not x.startswith("=") for x in values):
                columns[hash(label.casefold())]=frozenset(hash(x.casefold()) for x in values)
        return columns
    except (TypeError,ValueError,RecursionError):
        return {}


def validate_columns(profile,calls,observed):
    """Refuse an apparent header swap. Never rearrange columns based on a guess."""
    if not observed:return
    cells={}
    for call in calls:
        fields=profile["tools"][call["name"]]
        args=call["arguments"]
        matrices=[v for k,v in args.items() if fields.get(k)=="matrix"]
        ranges=[v for k,v in args.items() if fields.get(k)=="range"]
        if len(matrices)!=1 or len(ranges)!=1:continue
        origin=re.match(r"([A-Z]{1,2})(\d+)",ranges[0].upper())
        if not origin:continue
        col=0
        for c in origin[1]:col=col*26+ord(c)-64
        for i,row in enumerate(matrices[0],int(origin[2])):
            for j,v in enumerate(row,col):cells.setdefault(j,{})[i]=v
    for col,series in cells.items():
        if not series:continue
        first=min(series)
        header=series[first]
        if type(header) is not str:continue
        values=observed.get(hash(header.casefold()))
        if not values:continue
        computed=[i for i,v in series.items() if i>first and type(v) is str and v.startswith("=")]
        if len(computed)<2:continue
        # Require positive evidence of displacement into a differently labelled
        # column. Renaming, sorting or merely omitting a column is legitimate.
        for other,entries in cells.items():
            if other==col or not entries.get(first) or entries[first]==header:continue
            if sum(type(entries.get(i)) is str and hash(entries[i].casefold()) in values for i in computed)>=2:
                raise Stop("action")


def proposed_formulas(profile,calls):
    """Only inspect validated matrix values. Expressions never become instructions."""
    return {cell[1:].upper() for call in calls for field,values in call["arguments"].items()
            if profile["tools"][call["name"]].get(field)=="matrix"
            for row in values for cell in row if type(cell) is str and cell.startswith("=")}


def check_formulas(data,expected):
    """Verify that calculations survived the document provider as live formulas."""
    if not expected:return
    from xml.etree import ElementTree
    checked(data,".xlsx")
    found=set()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for path in archive.namelist():
                if not re.fullmatch(r"xl/worksheets/[^/]+\.xml",path):continue
                sheet=ElementTree.fromstring(archive.read(path))
                for node in sheet.findall(".//{*}c/{*}f"):
                    if node.text:found.add(node.text.replace(" ","").upper())
    except ElementTree.ParseError as exc:
        raise Stop("action") from exc
    if not expected<=found:raise Stop("action")


def checked(data, ext):
    """Refuse encrypted packages, external links, embedded programs and unsafe XML."""
    if ext not in FORMATS or len(data)>MAX_BYTES:raise Stop("action")
    with zipfile.ZipFile(io.BytesIO(data)) as doc:
        entries=doc.infolist()
        if (len(entries)>300 or sum(f.file_size for f in entries)>16*1024*1024
                or len(set(doc.namelist()))!=len(entries) or FORMATS[ext] not in doc.namelist()):
            raise Stop("action")
        for f in entries:
            name=f.filename.lower()
            if (name.startswith("/") or "\\" in name or ".." in name or ":" in name or f.flag_bits&1
                    or name.endswith((".bin",".exe",".vbs",".js")) or "/embeddings/" in name):
                raise Stop("action")
            chunk=doc.read(f)
            if name.endswith((".xml",".rels")):
                raw=chunk.lower().replace(b"\0",b"")
                if re.search(rb"""<!doctype|<!entity|targetmode\s*=\s*['"]external|macroenabled|ddeauto|webservice\(|<[^>]*:altchunk\b""",raw):
                    raise Stop("action")
    return data


def slide_text(data):
    """Verify exported body text too, where the observer only lists titles."""
    from xml.etree import ElementTree
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as doc:
            slides=sorted(k for k in doc.namelist() if re.fullmatch(r"ppt/slides/slide[0-9]+\.xml",k))
            rows=[]
            for name in slides[:10]:
                root=ElementTree.fromstring(doc.read(name))
                rows.append(" ".join((p.text or "") for p in root.iterfind(".//{*}t"))[:1200])
            return dict(count=len(slides),sample=rows)
    except ElementTree.ParseError as exc:
        raise Stop("action") from exc


def sheet_names(data):
    """Workbook metadata only. Call after package and XML safety checks."""
    from xml.etree import ElementTree
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as doc:
            book=ElementTree.fromstring(doc.read("xl/workbook.xml"))
            names=[node.attrib["name"] for node in book.findall("./{*}sheets/{*}sheet")]
        if not names or any(not n.isprintable() or len(n)>31 for n in names):
            raise Stop("action")
        return names
    except ElementTree.ParseError as exc:
        raise Stop("action") from exc


class RejectedArgument(Stop):
    def __init__(self,field):
        super().__init__("action")
        self.field=field


def rejected_field(profile,requests,row):
    """Correlate a local failure to one optional schema key. Never return provider text."""
    index=row.get("id")
    if type(index) is not int or not 3<=index<len(requests)+3:return
    call=requests[index-3]
    name=call["name"]
    fields=profile["tools"].get(name,{})
    required=profile["required"].get(name,[])
    evidence=json.dumps(row.get("error",row.get("result",{})),ensure_ascii=False)[:800]
    found=[key for key,value in call.get("arguments",{}).items()
           if key in fields and key not in required and re.fullmatch(r"[a-zA-Z_]{1,36}",key)
           and type(value) is str and 1<len(value)<=64 and value in evidence
           and re.search(r"(?i)\b"+re.escape(key)+r"\b",evidence)]
    if len(found)==1:return found[0]


def rpc(profile, root, source, requests, valid):
    """Private stdio only. Return results by ID. Drop provider stderr and unrelated notifications."""
    binary=Path(profile["binary"])
    if (not binary.is_absolute() or str(binary).startswith("\\\\") or binary.suffix.lower()!=".exe"
            or binary.resolve()!=binary or not valid()
            or sha256(binary.read_bytes()).hexdigest()!=profile["sha256"]):
        raise Stop("action")
    options=profile["options"]+(profile.get("source_options",[]) if source else [])
    if any(arg not in ("--in","--headless","--automation-read-root","--automation-write-root","$dir","$src") for arg in options):
        raise Stop("action")
    argv=[str(binary),"mcp",*[{"$dir":str(root),"$src":str(source)}.get(arg,arg) for arg in options]]
    hello=dict(jsonrpc="2.0",id=1,method="initialize",params=dict(protocolVersion="2025-03-26",capabilities={},
                                                               clientInfo=dict(name="TentaPilot",version="1")))
    start=dict(jsonrpc="2.0",method="notifications/initialized")
    packets=[hello,start,dict(jsonrpc="2.0",id=2,method="tools/list",params={})]
    packets.extend(dict(jsonrpc="2.0",id=i,method="tools/call",params=r) for i,r in enumerate(requests,3))
    body=b"".join(json.dumps(x,allow_nan=False).encode()+b"\n" for x in packets)
    env={k:v for k,v in os.environ.items() if k.upper() in (
        "SYSTEMROOT","SYSTEMDRIVE","PROGRAMDATA","WINDIR","LOCALAPPDATA","APPDATA","USERPROFILE")}
    env.update(TEMP=str(root),TMP=str(root))
    if not valid():raise Stop("action")
    with subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          env=env,cwd=root,creationflags=subprocess.CREATE_NO_WINDOW) as process:
        until=time.monotonic()+8
        try:
            while True:
                if time.monotonic()>until or not valid():raise Stop("action")
                try:
                    output=process.communicate(body,timeout=.15)[0]
                    break
                except subprocess.TimeoutExpired:
                    body=None
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
    if process.returncode or len(output)>1_500_000 or not valid():raise Stop("action")
    results={}
    for line in output.splitlines():
        row=json.loads(line)
        if "id" not in row:continue
        if row["id"] in results:raise Stop("action")
        if "error" in row or row["result"].get("isError"):
            field=rejected_field(profile,requests,row)
            if field:raise RejectedArgument(field)
            raise Stop("action")
        results[row["id"]]=row["result"]
    available={x["name"] for x in results[2]["tools"]}
    if any(r["name"] not in available for r in requests):
        raise Stop("action")
    return [results[i]["content"] for i in range(3,3+len(requests))]


def check_observation(value):
    """Check the actual values, before JSON turns line breaks into literal backslashes."""
    if isinstance(value,dict):
        for k,v in value.items():
            check_observation(k)
            check_observation(v)
    elif isinstance(value,list):
        for item in value:
            check_observation(item)
    elif isinstance(value,str) and re.search(r"(?i)(?:[a-z]:[\\/]|\\\\|file://|https?://)",value):
        raise Stop("action")


def observed_text(text, fields):
    try:
        parsed=json.loads(text)
    except ValueError:
        check_observation(text)
        return text
    if type(parsed) is dict:
        parsed={k:v for k,v in parsed.items() if k in fields}
    check_observation(parsed)
    return json.dumps(parsed,ensure_ascii=False,separators=(",",":"))


def execute(ext, data, calls, valid):
    """An absent input is a blank document. No UI session, external path or existing output handle."""
    try:
        p=providers()[ext]
        with tempfile.TemporaryDirectory(prefix="tpdocs-") as tmp:
            root=Path(tmp).resolve()
            source=None
            output=root/("result"+ext)
            requests=[]
            if data is not None:
                source=root/("input"+ext)
                source.write_bytes(checked(data,ext))
                if "open" in p:
                    requests.append(dict(name=p["open"],arguments=dict(path=str(source))))
                elif not p.get("source_options"):
                    raise Stop("action")
            if calls is None:
                requests.append(dict(name=p["observe"],arguments={}))
                result=rpc(p,root,source,requests,valid)[-1]
                text="\n".join(part.get("text","") for part in result if part.get("type")=="text")
                if not text or len(text)>20000:raise Stop("action")
                text=observed_text(text,p["read"])
                if ext==".pptx" and data is not None:
                    slides=slide_text(data)
                    check_observation(slides)
                    text=json.dumps(dict(text=slides,summary=text[:600]),ensure_ascii=False)
                if ext==".xlsx" and data is not None:
                    names=sheet_names(data)
                    check_observation(names)
                    text=json.dumps(dict(sheets=names[:12],count=len(names),active_view=text[:1750]),
                                    ensure_ascii=False,separators=(",",":"))
                return dict(contents=text[:2400],truncated=len(text)>2400)
            requests.extend(validate_calls(p,calls))
            requests.append(dict(name=p["save"],arguments=dict(path=str(output))))
            rpc(p,root,source,requests,valid)
            if (not valid() or not output.is_file() or output.resolve()!=output
                    or output.stat().st_size>MAX_BYTES or output.stat().st_nlink!=1):
                raise Stop("action")
            result=checked(output.read_bytes(),ext)
            if ext==".xlsx" and data is not None and sheet_names(data)!=sheet_names(result):
                raise Stop("action")
            return result
    except RejectedArgument:
        raise
    except (KeyError,ValueError,AttributeError,TypeError,IndexError,OSError,RuntimeError,
            subprocess.SubprocessError,zipfile.BadZipFile) as exc:
        raise Stop("action") from exc
