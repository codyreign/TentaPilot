"""Stateless public HTTP reads and session-local references selected by the planner."""
from __future__ import annotations

from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import http.client
import json
import math
import re
import threading
import time
from urllib.parse import quote_plus, unquote, urljoin, urlsplit
import uuid

from . import research

HELP = ("Read the public web without opening a browser. Use path=HTTPS search URL containing literal {query}, topic=public search words, "
        "or path=public HTTPS page / observed pg_ ref to read. Choose the source from the request "
        "and results. Follow links, use offset to see more, or inspect the browser for interactive sites. "
        "Revisit a page with its page ref or back ref. Change the query when evidence is poor. "
        "Set pictures=true to inspect public image candidates before use. Choose a source with full-size assets. "
        "Use pic_ for an image, file_ for a download. Never send personal data. ")
DENY = re.compile(r"(?i)(?:^|[^a-z])(?:logout|logoff|login|signin|signup|unsubscribe|password|auth|"
                  r"oauth|account|secret|bearer|credentials?|token|session|billing|payments?|purchase|"
                  r"orders?|admin|delete|remove|checkout|reset|cart|submit|tracking|redirect|callback|"
                  r"sk-|send|install|execute|access_key|api[_-]?key|signed|signature)(?:[^a-z]|$)")
REF = re.compile(r"(?:pg|pic)_[a-f0-9]{24}")
IMAGE = re.compile(r"(?i)\.(?:jpe?g|png|webp)$")
DOWNLOAD = re.compile(r"(?i)\.(txt|md|csv|json|pdf|zip|wav|png|jpeg|jpg|exe|msi)$")
INSTALLERS = frozenset({".exe",".msi"})
COOLDOWNS = {}
LOCK = threading.Lock()


def safe_url(url,*,download=False):
    if (type(url) is not str or not url.isascii() or len(url)>1200 or not research.origin(url)
            or "\\" in url or "#" in url or any(ord(c)<33 or ord(c)>126 for c in url)):
        return False
    parsed=urlsplit(url)
    decoded=unquote(url,errors="replace")
    if (parsed.netloc!=parsed.hostname or re.search(r'[@\\\x00-\x1f\x7f]|%[0-9a-fA-F]{2}',decoded)
            or re.search(r'(?i)[?&=](?:https?:|//)|[a-z0-9_-]{48,}',decoded)
            or ".." in decoded or DENY.search(decoded) or len(parsed.query)>300):
        return False
    if download:return bool(DOWNLOAD.search(parsed.path))
    return not re.search(r"(?i)\.(?:exe|dll|ps1|bat|com|zip|msi|cmd|sh|vbs|jar|js|iso)$",parsed.path)


def address(path,topic=None):
    """A search term can never become the origin, a second parameter or a command."""
    if type(path) is not str:return
    if topic is not None and (type(topic) is not str or not re.fullmatch(r"[\w][\w .,'+\-]{0,126}",topic)
            or not topic.strip() or DENY.search(topic)):return
    # On a reference or concrete URL the topic can only influence local
    # ranking. Transmit it solely through the explicit search placeholder.
    if REF.fullmatch(path):return path
    if "{query}" in path:
        if not topic or path.count("{query}")!=1 or "{query}" not in path.partition("//")[2].partition("/")[2]:return
        path=path.replace("{query}",quote_plus(topic))
    if "{" in path or "}" in path or not safe_url(path):return
    return path


def cooldown(host):
    with LOCK:return max(0,math.ceil(COOLDOWNS.get(host,0)-time.monotonic()))


def defer(host, header):
    try:
        wait=int(header) if header and header.isdecimal() else parsedate_to_datetime(header or "").timestamp()-time.time()
        delay=max(1,float(wait))
    except (TypeError,ValueError,OverflowError,OSError):delay=60
    with LOCK:
        now=time.monotonic()
        for key in [key for key,until in COOLDOWNS.items() if until<=now]:del COOLDOWNS[key]
        COOLDOWNS[host]=max(COOLDOWNS.get(host,0),now+delay)


def clean(text,limit=90):
    text=" ".join(str(text or "").split())[:limit]
    if re.search(r"(?i)@|https?:|sk-|secret|bearer|password|token|[\x00-\x1f\u202a-\u202e\u2066-\u2069]",text):return ""
    return text


class Page(HTMLParser):
    """Extract evidence only. No forms, script evaluation, tracking pixels or nested fetches."""
    def __init__(self):
        super().__init__()
        self.hidden=0
        self.links=[]
        self.text=[]
        self.anchor=None
        self.dialog=False
        self.title=False
        self.name=""

    def handle_starttag(self,tag,attrs):
        if tag in ("script","style","noscript","template","svg"):self.hidden+=1
        if self.hidden:return
        a=dict(attrs)
        if tag=="title":self.title=True
        if a.get("aria-modal")=="true" or tag=="dialog" and "open" in a:self.dialog=True
        if tag=="a":
            self.anchor=[a.get("href"),a.get("aria-label") or "",False]
            self.links.append(self.anchor)
        if tag=="img" or tag=="meta" and a.get("property")=="og:image":
            src=a.get("src") if tag=="img" else a.get("content")
            label=a.get("alt") or a.get("title") or (self.name if tag=="meta" else "")
            if tag=="img":
                # A search result title is not an image label. Prefer the
                # largest real source exposed by the document, never a guess.
                choices=[]
                for item in (a.get("srcset") or "").split(",")[:16]:
                    part=item.strip().split()
                    if len(part)==2 and re.fullmatch(r"\d{1,5}w",part[1]):choices.append((int(part[1][:-1]),part[0]))
                if choices:src=max(choices)[1]
                elif not src or src.startswith("data:"):src=a.get("data-src")
                if a.get("aria-hidden")=="true" or a.get("role") in ("presentation","none"):return
            meta=[]
            for k in ("width","height"):
                n=a.get(k) or ""
                meta.append(int(n) if re.fullmatch("[0-9]{1,5}",n) else 0)
            if any(0<n<64 for n in meta):return
            if self.anchor and label and not self.anchor[1]:self.anchor[1]=label
            self.links.append([src,label,True,*meta])
        if tag=="meta" and a.get("name")=="description":self.text.append(a.get("content") or "")

    def handle_endtag(self,tag):
        if tag in ("script","style","noscript","template","svg"):self.hidden=max(0,self.hidden-1)
        if tag=="title":self.title=False
        if tag=="a":self.anchor=None

    def handle_data(self,text):
        if self.hidden:return
        if self.title:self.name=clean(text)
        if self.anchor:
            self.anchor[1]=(self.anchor[1]+" "+text).strip()[:160]
        elif text.strip():self.text.append(text.strip())

    def structured(self,node,level=0):
        if level>=7 or len(self.links)>320 or len(self.text)>400:return
        if type(node) is list:
            for row in node[:80]:self.structured(row,level+1)
        if type(node) is not dict:return
        label=next((clean(node.get(k)) for k in ("title","name","description","alt")
                    if type(node.get(k)) is str),"")
        for k,v in list(node.items())[:60]:
            if type(v) in (list,dict):self.structured(v,level+1)
            elif type(v) is str and v.startswith("https://"):
                self.links.append([v,label,False])
            elif k in ("title","name","description","snippet","text") and type(v) is str:
                self.text.append(clean(v,300))


class Reader:
    """Only observed refs can select bytes. Bind to a single access epoch, with no persisted browsing state."""
    def __init__(self,fetch=None):
        self.fetch=fetch or research.public_get
        self.entries={}
        self.pages={}
        self.rankings={}
        self.previous=None
        self.artifacts={}
        self.previews={}
        self.lock=threading.Lock()

    def remember(self,url,image,download=False,*,ranking=None):
        with self.lock:
            now=time.monotonic()
            if len(self.entries)>=384:
                self.entries={k:v for k,v in list(self.entries.items())[-256:] if v[1]>now}
                self.rankings={k:v for k,v in self.rankings.items() if k in self.entries}
            prefix="file_" if download else "pic_" if image else "pg_"
            for ref,(source,until) in reversed(self.entries.items()):
                if (source==url and until>now+30 and ref.startswith(prefix)
                        and self.rankings.get(ref)==(ranking or None)):return ref
            ref=prefix+uuid.uuid4().hex[:24]
            self.entries[ref]=(url,now+240)
            if ranking:self.rankings[ref]=ranking
        return ref

    def resolve(self,ref):
        with self.lock:
            url,end=self.entries.get(ref,(None,0))
            return url if time.monotonic()<end else None

    def read(self,url,valid,*,picture=False,until=None):
        deadline=time.monotonic()+(12 if picture else 7)
        if until is not None:deadline=min(deadline,until)
        for _ in range(4):
            if not valid() or not safe_url(url) or time.monotonic()>=deadline:return "unavailable",None
            host=urlsplit(url).hostname
            if delay:=cooldown(host):return "cooldown",delay
            try:
                result=self.fetch(url,valid,deadline,12*1024*1024 if picture else 768*1024,
                    "image/jpeg,image/png,image/webp" if picture else "text/html,application/json,text/plain")
                if not result or not valid():return "unavailable",None
                status,mime,body,retry,location=result
                if status in (429,503):
                    defer(host,retry)
                    return "cooldown",cooldown(host)
                if status in (301,302,303,307,308) and location:
                    url=urljoin(url,location)
                    if not safe_url(url):return "redirect",None
                    if urlsplit(url).hostname!=host:
                        # Never forward a search or follow another host implicitly.
                        # A public page may be proposed as a separate read.
                        if picture or urlsplit(url).query or DOWNLOAD.search(urlsplit(url).path):
                            return "redirect",None
                        return "redirect",url
                    continue
                if status!=200:return "restricted" if status in (401,403) else "unavailable",None
                return "ok",(url,mime,body)
            except (OSError,ValueError,http.client.HTTPException,OverflowError):
                return "unavailable",None
        return "redirect",None

    def picture(self,ref,valid,*,until=None):
        url=self.resolve(ref)
        if not url or not ref.startswith("pic_"):return "expired",None
        status,reply=self.read(url,valid,picture=True,until=until)
        if status!="ok":return status,reply
        _,mime,body=reply
        if mime not in ("image/jpeg","image/png","image/webp"):return "unavailable",None
        return "ok",body

    def browse(self,path,topic,offset,valid):
        key=address(path,topic)
        if not key or not valid() or type(offset) is not int or not 0<=offset<=300:
            return {"state":"invalid"}
        url=self.resolve(key) if REF.fullmatch(key) else key
        if not url:return {"state":"expired"}
        if key.startswith("pic_"):return {"state":"image","images":[{"ref":key}]}
        query=frozenset(re.findall(r"\w{3,}",(topic or "").casefold()))
        # Each reference retains its local ordering even when a later query
        # reuses the same page bytes. Never transmit the terms on a follow-up.
        with self.lock:
            if not topic:query=self.rankings.get(key,query)
            cached=self.pages.get(url)
        if cached and time.monotonic()<cached[0]:
            page=cached[1]
        else:
            state,reply=self.read(url,valid)
            if state!="ok":
                if state=="redirect" and reply and valid():
                    return dict(state=state,source=urlsplit(url).hostname,links=[
                        dict(source=urlsplit(reply).hostname,ref=self.remember(reply,False),
                             label="Different host. Follow only if permitted by the original request.")])
                return dict(state=state,**({"retry_after":reply} if state=="cooldown" else {}))
            final,mime,body=reply
            if mime in ("image/jpeg","image/png","image/webp"):
                return {"state":"image","images":[{"ref":self.remember(final,True)}]}
            parser=Page()
            try:
                text=body.decode("utf8",errors="replace")
                if mime=="text/html":parser.feed(text)
                elif mime=="application/json":parser.structured(json.loads(text))
                elif mime in ("text/plain","text/markdown","text/csv"):parser.text.append(text)
                else:return {"state":"unsupported"}
            except (ValueError,RecursionError,TypeError,OverflowError,AssertionError):return {"state":"unreadable"}
            if not valid():return {"state":"cancelled"}
            page=(final,parser)
            with self.lock:
                if len(self.pages)>=4:self.pages.pop(next(iter(self.pages)))
                self.pages[url]=(time.monotonic()+45,page)
        final,parser=page
        found={}
        for n,(raw,label,image,*size) in enumerate(parser.links[:1000]):
            if not raw or raw.startswith("#") or len(raw)>1200:continue
            try:target=urljoin(final,raw)
            except ValueError:continue
            if target==final:continue
            if not safe_url(target) and not safe_url(target,download=True):continue
            link=urlsplit(target)
            picture=bool(image or IMAGE.search(link.path))
            title=clean(label) or clean(unquote(link.path.rpartition("/")[2]))
            if not title and not picture:continue
            rank=len(query.intersection(re.findall(r"\w+",(title+" "+link.path).casefold())))
            if target not in found or picture:
                found[target]=(rank,n,title,picture,size)
        rows=sorted(found.items(),key=lambda kv:(-kv[1][0],kv[1][1]))
        ref=self.remember(url,False,ranking=query)
        info=dict(state="dialog" if parser.dialog else "read",source=urlsplit(final).hostname,page=ref)
        with self.lock:
            if self.previous and self.previous!=ref:info["back"]=self.previous
            self.previous=ref
        if parser.name:info["title"]=parser.name
        excerpt=clean(" ".join(parser.text)[:32000][offset*80:offset*80+800],800)
        if excerpt:info["excerpt"]=excerpt
        for picture,field in ((False,"links"),(True,"images")):
            choices=[row for row in rows if row[1][3]==picture]
            for target,(_,_,title,_,size) in choices[offset:offset+8]:
                attachment=not picture and DOWNLOAD.search(urlsplit(target).path)
                entry=dict(ref=self.remember(target,picture,bool(attachment)),label=title,source=urlsplit(target).hostname)
                if attachment:
                    entry["type"]=attachment.group(1).lower()
                    if entry["type"] in ("md","txt","json","csv"):
                        entry["read"]=self.remember(target,False)
                if size and all(size):entry["size"]=size
                info.setdefault(field,[]).append(entry)
            if len(choices)>offset+8 and offset+8<=300:info["next_offset"]=offset+8
        if sum(map(len,parser.text))>(offset+10)*80 and offset+10<=300:
            info.setdefault("next_offset",offset+10)
        if info["state"]=="read":
            if not (info.get("excerpt") or info.get("images") or info.get("links")):
                info["state"]="no_content"
            elif (topic or query) and not info.get("images") and not any(r["source"]!=info["source"] for r in info.get("links",())) and not any(v[0] for _,v in rows):
                info["state"]="no_matching_results"
        return info if valid() else {"state":"cancelled"}
