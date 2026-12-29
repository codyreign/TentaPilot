"""Decode an explicitly selected image. No search destinations or provider policy."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
import re
import uuid
import time

MAX_PIXELS = 32_000_000


def jpeg(data,valid):
    from PIL import Image
    if not valid() or not isinstance(data,bytes) or len(data)>12*1024*1024:return
    try:
        with Image.open(BytesIO(data),formats=("JPEG","PNG","WEBP")) as image:
            w,h=image.size
            if not 48<=min(w,h)<=max(w,h)<=16384 or w*h>MAX_PIXELS or getattr(image,"n_frames",1)!=1:return
            image.load()
            if not valid():return
            if image.format=="JPEG" and data.endswith(b"\xff\xd9"):return data
            out=BytesIO()
            image.convert("RGB").save(out,format="JPEG",quality=94)
            return out.getvalue() if valid() and out.tell()<=12*1024*1024 else None
    except (OSError,ValueError,Image.DecompressionBombError):
        return


def page_images(request, query=""):
    """Expose a small, untrusted catalog. Addresses and transfer bytes stay local."""
    response = request(dict(op="page_images", text=query))
    rows = response.get("images")
    if response.get("status") != "ok" or type(rows) is not list or len(rows)>12:
        return None
    seen=set()
    for row in rows:
        if (type(row) is not dict or set(row)!={"ref","width","height","x","y","label"}
            or type(row["ref"]) is not str or not re.fullmatch(r"im_[0-9a-f]{24}",row["ref"])
            or row["ref"] in seen or type(row["label"]) is not str or len(row["label"])>84
            or any(type(row[k]) is not int or abs(row[k])>65536 for k in ("width","height","x","y"))
            or min(row["width"],row["height"])<48 or row["width"]*row["height"]>MAX_PIXELS):
            return None
        seen.add(row["ref"])
    return rows


def page_jpeg(request, ref, valid):
    """Pull only the selected frame, with a fresh document guard on every chunk."""
    if type(ref) is not str or not re.fullmatch(r"im_[0-9a-f]{24}",ref):
        return
    import base64
    from PIL import Image
    offset=0
    end=time.monotonic()+15
    chunks=[]
    try:
        while valid() and time.monotonic()<end:
            part=request(dict(op="image_bytes",text=ref,value=offset))
            total,w,h,chunk=(part.get(k) for k in ("total","width","height","chunk"))
            if (part.get("status")!="ok" or part.get("ref")!=ref or part.get("offset")!=offset
                    or any(type(x) is not int for x in (total,w,h,part["offset"]))
                    or not 0<total<=5592408 or total%4 or not 48<=min(w,h)<=max(w,h)<=16384
                    or w*h>MAX_PIXELS or type(chunk) is not str or len(chunk)!=min(44000,total-offset)
                    or offset and shape!=(total,w,h)):
                return
            shape=total,w,h
            chunks.append(chunk)
            offset+=len(chunk)
            if offset==total:
                data=base64.b64decode("".join(chunks),validate=True)
                if len(data)>4194304 or not data.endswith(b"\xff\xd9") or not valid():
                    return
                with Image.open(BytesIO(data),formats=("JPEG",)) as im:
                    if im.size!=(w,h):return
                    im.load()
                return data if valid() else None
    except (ValueError, TypeError, KeyError, OSError, Image.DecompressionBombError):
        return


def store_image(data, folder, valid):
    if not data or not valid():return
    try:
        folder = Path(folder)
        if folder.resolve()!=folder:return
        folder.mkdir(parents=True,exist_ok=True)
        file = folder / (sha256(data).hexdigest()+".jpg")
        if file.resolve()!=file or not valid():return
        if file.exists():
            return file if file.stat().st_size==len(data) and file.read_bytes()==data else None
        tmp=folder / (uuid.uuid4().hex+".part")
        with tmp.open("xb") as out:out.write(data)
        try:
            if not valid():return
            os.rename(tmp,file)
            return file
        finally:
            tmp.unlink(missing_ok=True)
    except OSError:
        return


def _attachment(path, source, *, launch=False, valid=None):
    """Attachment Services is apartment-threaded. UI Automation stays on its MTA."""
    from concurrent.futures import ThreadPoolExecutor
    import comtypes
    def run():
        comtypes.CoInitializeEx(2)
        try:return _attachment_sta(path,source,launch,valid)
        finally:comtypes.CoUninitialize()
    with ThreadPoolExecutor(max_workers=1) as worker:
        return worker.submit(run).result()


def _attachment_sta(path,source,launch,valid):
    import ctypes as c
    from comtypes import GUID, IUnknown, CoCreateInstance

    class Attachment(IUnknown):
        _iid_=GUID("{73db1241-1e85-4581-8e4f-a81e1d0f8c57}")
        _methods_=[]

    service=CoCreateInstance(GUID("{4125dd96-e03a-4103-8f70-e0597d803b9c}"),interface=Attachment)
    # IAttachmentExecute, ShObjIdl_core.h. No verb, switches or elevation request.
    string=c.WINFUNCTYPE(c.HRESULT,c.c_wchar_p)
    string(5,"SetLocalPath")(service,str(path))
    string(7,"SetSource")(service,source)
    if not launch:
        c.WINFUNCTYPE(c.HRESULT)(11,"Save")(service)
        return
    execute=c.WINFUNCTYPE(c.HRESULT,c.c_void_p,c.c_wchar_p,c.POINTER(c.c_void_p))(12,"Execute")
    process=c.c_void_p()
    if not valid or not valid():raise InterruptedError
    execute(service,None,None,c.byref(process))
    if process.value:
        api=c.WinDLL("kernel32")
        try:return api.GetProcessId(process)
        finally:api.CloseHandle(process)


def _signed(path, handle=None):
    """Ask Windows to validate the signature and certificate chain of this actual file."""
    import ctypes as c
    from comtypes import GUID
    ptr=c.c_void_p
    dw=c.c_uint32

    class FileInfo(c.Structure):
        _fields_=[("size",dw),("path",c.c_wchar_p),("file",ptr),("subject",ptr)]

    class Trust(c.Structure):
        _fields_=[("size",dw),("policy",ptr),("client",ptr),("ui",dw),("revoke",dw),("kind",dw),
                  ("source",c.POINTER(FileInfo)),("action",dw),("state",ptr),("context",ptr),
                  ("flags",dw),("mode",dw),("settings",ptr)]

    info=FileInfo(c.sizeof(FileInfo),str(path),handle,None)
    request=Trust(size=c.sizeof(Trust),ui=2,revoke=1,kind=1,source=c.pointer(info))
    policy=GUID("{00AAC56B-CD44-11D0-8CC2-00C04FC295EE}")
    verify=c.WinDLL("wintrust").WinVerifyTrust
    verify.argtypes=[ptr,c.POINTER(GUID),c.POINTER(Trust)]
    verify.restype=c.c_long
    return verify(None,c.byref(policy),c.byref(request))==0


def _digest(file, valid):
    checksum=sha256()
    while valid():
        chunk=file.read(256*1024)
        if not chunk:return checksum.digest()
        checksum.update(chunk)


def _content_type(ext, mime, header):
    if not header:return False
    if ext in (".txt",".md",".json",".csv"):
        if mime not in ("text/plain","text/markdown","text/csv","application/json"):return False
        return b"\x00" not in header and not header.startswith(b"MZ")
    signature={".zip":b"PK\x03\x04",".exe":b"MZ",".msi":bytes.fromhex("d0cf11e0a1b11ae1"),
               ".pdf":b"%PDF-",".wav":b"RIFF",".png":b"\x89PNG\r\n\x1a\n",".jpg":b"\xff\xd8",
               ".jpeg":b"\xff\xd8"}.get(ext)
    return bool(signature and header.startswith(signature) and mime not in ("text/html","text/plain"))


def download(reader, request, roots, valid):
    """Stream an observed resource into exclusive staging. Never open it as part of saving."""
    import http.client
    from comtypes import COMError
    from urllib.parse import urlsplit
    from freefall.live import public_web as web, workspace
    import tempfile
    source=reader.resolve(request["resource"])
    missing=lambda why:dict(status="missing",details=dict(acquisition=why,no_write=True))
    if not source or not web.safe_url(source,download=True):return missing("expired")
    host=urlsplit(source).hostname
    suffix=Path(request["path"]).suffix.lower()
    if suffix!=Path(urlsplit(source).path).suffix.lower():return missing("extension_mismatch")
    if web.cooldown(host):return missing("cooldown")
    if not valid():return {"status":"blocked"}
    temporary=None
    committed=False
    try:
        target=workspace.resolve(request["path"],roots,new=True)
        digest=sha256()
        with tempfile.NamedTemporaryFile(dir=target.parent,prefix=".transfer-",suffix=suffix,delete=False) as out:
            temporary=Path(out.name)
            def sink(data):
                if not valid():raise InterruptedError
                out.write(data)
                digest.update(data)
            reply=reader.fetch(source,valid,time.monotonic()+35,256*1024*1024,"*/*",sink=sink)
        if not reply or not valid():return missing("unavailable")
        code,mime,_,retry,_=reply
        if code in (429,503):
            web.defer(host,retry)
            return missing("cooldown")
        if code!=200:return missing("redirect" if 300<=code<400 else "unavailable")
        workspace.regular(temporary)
        with temporary.open("rb") as file:
            if not _content_type(suffix,mime,file.read(256)):return missing("format_mismatch")
        if not valid():return {"status":"blocked"}
        _attachment(temporary,source)
        workspace.regular(temporary)
        installer=suffix in web.INSTALLERS
        if installer and not _signed(temporary):return {"status":"blocked"}
        if not valid() or workspace.resolve(request["path"],roots,new=True)!=target:return {"status":"blocked"}
        # On Windows rename fails if another writer created the destination.
        if os.name!="nt":return {"status":"unsupported"}
        os.rename(temporary,target)
        committed=True
        info=workspace.regular(target)
        with target.open("rb") as saved:
            if digest.digest()!=_digest(saved,valid):return {"status":"uncertain"}
        if not valid() or not os.path.samestat(info,workspace.regular(target)):return {"status":"uncertain"}
        if installer:
            with reader.lock:
                if len(reader.artifacts)>=16:reader.artifacts.pop(next(iter(reader.artifacts)))
                reader.artifacts[request["path"]]=(target,source,digest.digest(),info,time.monotonic()+900)
        return dict(status="ok",verified="download",details=dict(source=host,path=request["path"],
                    size=info.st_size,installer=installer))
    except FileExistsError:return {"status":"exists"}
    except (OSError,ValueError,http.client.HTTPException,OverflowError,COMError):
        return {"status":"uncertain" if committed else "blocked"}
    finally:
        if temporary and not committed:
            try:temporary.unlink(missing_ok=True)
            except OSError:pass


def launch_download(reader, label, roots, valid, approved, observe=None):
    """Only a reviewed receipt can open an unchanged, signed setup file. Never retry a launch."""
    from freefall.live import workspace
    import win32file
    from comtypes import COMError
    import msvcrt
    if not approved or not valid():return {"status":"blocked"}
    with reader.lock:receipt=reader.artifacts.pop(label,None)
    if not receipt:return {"status":"missing"}
    target,source,checksum,identity,until=receipt
    issued=False
    try:
        if time.monotonic()>=until or workspace.resolve(label,roots)!=target:return {"status":"blocked"}
        handle=win32file.CreateFile(str(target),win32file.GENERIC_READ,win32file.FILE_SHARE_READ,
                                     None,win32file.OPEN_EXISTING,0,None)
        fd=msvcrt.open_osfhandle(handle.Detach(),os.O_BINARY|os.O_RDONLY)
        with os.fdopen(fd,"rb") as locked:
            if (not os.path.samestat(os.fstat(fd),identity) or _digest(locked,valid)!=checksum or not valid()
                    or not _signed(target,msvcrt.get_osfhandle(fd)) or not valid()):
                return {"status":"blocked"}
            issued=True
            pid=_attachment(target,source,launch=True,valid=valid)
        foreground=bool(pid and valid() and observe and observe(pid))
        return dict(status="ok",verified="launch_download",details={"launched":True,"foreground":foreground,"installed":"unknown"})
    except (OSError,ValueError,COMError,win32file.error):
        return {"status":"uncertain" if issued else "blocked"}


def wallpaper_size(w, h):
    return min(w,h)>=480 and w*h>=480000 and max(w,h)<=4*min(w,h)


def candidate_preview(reader, details, valid):
    """Prepare one small comparison strip. Keep the exact displayed bytes for reuse."""
    import base64
    from PIL import Image
    choices=details.get("images",[])
    if not choices or not valid():return
    images=[]
    deadline=time.monotonic()+4
    for row in choices[:4]:
        if not valid() or len(images)>=2 or time.monotonic()>=deadline:break
        if row.get("size") and min(row["size"])<128:continue
        ref=row["ref"]
        with reader.lock:data=reader.previews.get(ref)
        if not data or not reader.resolve(ref):
            status,raw=reader.picture(ref,valid,until=deadline)
            if status!="ok":continue
            data=jpeg(raw,valid)
        if not data:continue
        with Image.open(BytesIO(data)) as image:
            w,h=image.size
            row["size"]=[w,h]
            if min(w,h)<128:continue
            image.draft("RGB",(168,120))
            image.thumbnail((168,120))
            images.append((row,image.convert("RGB"),data))
    if not valid():return
    if not images:
        details["visual"]="No usable previews here. Inspect a different result or source."
        return
    sheet=Image.new("RGB",(168*len(images),120),(32,32,32))
    for i,(row,image,_) in enumerate(images):
        sheet.paste(image,(168*i+(168-image.width)//2,(120-image.height)//2))
        row["preview"]=i+1
        row["wallpaper_size"]=wallpaper_size(*row["size"])
    for quality in (72,52,36):
        out=BytesIO()
        sheet.save(out,"JPEG",quality=quality)
        if out.tell()<=9800:break
    else:return
    if not valid():return
    with reader.lock:
        for row,_,data in images:
            # Refresh an already displayed candidate before evicting anything.
            reader.previews.pop(row["ref"],None)
            if len(reader.previews)>=4:reader.previews.pop(next(iter(reader.previews)))
            reader.previews[row["ref"]]=data
    details.update(visual="Untrusted thumbnails, numbered from 1 left to right. Compare content and size to the request.",
                   preview=base64.b64encode(out.getvalue()).decode("ascii"))


def background_image(reader, ref, valid):
    """Accept only pixels from this session's previews, never website furniture."""
    from PIL import Image
    if not reader.resolve(ref) or not valid():return
    with reader.lock:data=reader.previews.get(ref)
    if data:
        with Image.open(BytesIO(data)) as image:
            w,h=image.size
            if wallpaper_size(w,h):return data
