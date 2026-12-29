"""Private, single-use host. No URL, budget, credential or arbitrary text over IPC."""
import asyncio
import json
import logging
import os
import struct
import sys
import threading
from pathlib import Path

from .credit_budget import Stop
from .windows_guard import Observer, Pilot

MAX_MIC = 4 * 48000
MAX_WINDOW = 65536
HEADER = struct.Struct(">4sII")


def frame(stream, payload):
    stream.write(len(payload).to_bytes(4, "big") + payload)
    stream.flush()


def read_input(stream, mode):
    magic, audio_size, image_size = HEADER.unpack(stream.read(HEADER.size))
    second = int.from_bytes(stream.read(4),"big") if magic == b"FF02" else 0
    if (magic not in (b"FF01",b"FF02") or image_size > MAX_WINDOW or second > MAX_WINDOW or
            (magic==b"FF02" and (not second or not image_size or mode!="voice")) or
            (mode == "probe" and (audio_size or image_size)) or
            (mode == "voice" and (not 4800 <= audio_size <= MAX_MIC or audio_size % 960))):
        raise Stop("Invalid turn")
    pcm = stream.read(audio_size)
    if len(pcm) != audio_size:
        raise Stop("Incomplete turn")
    images = []
    for length in (image_size,second):
        if length == 0:
            continue
        image = stream.read(length)
        if len(image) != length:
            raise Stop("Incomplete turn")
        import io
        from PIL import Image
        with Image.open(io.BytesIO(image), formats=["JPEG"]) as opened:
            if not 1 <= opened.width <= 640 or not 1 <= opened.height <= 480:
                raise Stop("Image outside F-42 limits")
            opened.verify()
        images.append(image)
    return pcm, tuple(images)


async def exchange(pilot, mode, source, sink):
    if pilot.status()["state"] != mode:
        raise Stop("Session not authorized")
    frame(sink, b"ready")
    pcm, jpeg = read_input(source, mode)
    stopped = threading.Event()
    loop = asyncio.get_running_loop()

    def output(data):
        if stopped.is_set():
            raise Stop("Stopped")
        frame(sink, data)

    task = asyncio.create_task(pilot.run(mode, pcm=pcm, jpeg=jpeg,
                              play=output if mode=="voice" else None, stopped=stopped.is_set))

    def stop_on_eof():
        try:
            os.read(source.fileno(), 1)
        finally:
            stopped.set()
            if not loop.is_closed():
                loop.call_soon_threadsafe(task.cancel)

    threading.Thread(target=stop_on_eof, daemon=True).start()
    await task
    if not stopped.is_set():
        flags = int(pilot.capped) | (int(pilot.code_match)<<1)
        frame(sink, bytes([flags]) if flags else b"")


def report(stage):
    # Fixed public names only. No provider text, media, headers or exceptions.
    if stage not in {"complete","authorization","storage","setup","provider","usage",
                      "connection","timeout","probe","media","worker","response","accounting","protocol","reserve"}:
        stage = "worker"
    path = Path(__file__).resolve().parents[5] / "last-stage.txt"
    try:
        path.write_text(stage,encoding="ascii")
    except OSError:
        pass


def main(mode):
    # The distribution contains a public verification key and nonsecret account IDs only.
    from .windows_identity import ORG, PROJECT, PUBLIC
    root = Path(__file__).resolve().parents[5]
    if mode not in ("status", "probe", "voice", "verify"):
        raise Stop("Unknown command")
    interactive = mode == "verify"
    if interactive:
        from .windows_billing import InteractiveObserver
        from .windows_identity import VIEW
        try:
            observer = InteractiveObserver(root, ORG, PROJECT, VIEW)
        except Exception:
            # A failed login must not blank the historical estimate or retain
            # a previous authorization. Read only diagnostic names, never HTML.
            issue = "unverified"
            try:
                with (Path(os.environ["LOCALAPPDATA"])/"FreefallLive/grant-status.txt").open("r",encoding="ascii") as f:
                    value = f.read(32)
                if value in {"cancelled","login","view","certificate","network","scope","redirect",
                             "timeout","overview","plan","grant","popup","startup"}:
                    issue=value
                elif value=="read":
                    issue="inconsistent"
            except Exception:
                pass
            locked = dict(state="locked",estimate=None,safe=0,ttl=0,issue=issue)
            frame(sys.stdout.buffer,json.dumps(locked,separators=(",",":")).encode())
            return
    else:
        observer = Observer(root, ORG, PROJECT, PUBLIC)
    try:
        pilot = Pilot(root, observer)
    except Exception:
        if not interactive:
            raise
        frame(sys.stdout.buffer,b'{"state":"locked","estimate":null,"safe":0,"ttl":0,"issue":"ledger"}')
        return
    try:
        if interactive:
            status = pilot.status()
            if status["state"]=="locked" and not status.get("pending"):
                status["issue"]="insufficient"
            frame(sys.stdout.buffer,json.dumps(status,separators=(",",":")).encode())
            mode = status["state"]
            if mode not in ("probe","voice"):
                return
        if mode == "status":
            print(json.dumps(pilot.status(),separators=(",",":")), flush=True)
        else:
            try:
                asyncio.run(exchange(pilot, mode, sys.stdin.buffer, sys.stdout.buffer))
                report("complete")
            except Stop as exc:
                message = str(exc)
                categories = {"credential":"storage","vault":"storage","settings":"setup",
                              "acknowledged":"setup","provider":"provider","usage":"usage",
                              "Realtime":"connection","timed out":"timeout","probe":"probe",
                              "image":"media","audio":"media","PCM":"media","response":"response",
                              "tools":"protocol","accounting":"accounting","modality":"accounting",
                              "reserve":"reserve","turn":"protocol","socket":"connection"}
                report(next((v for k,v in categories.items() if k in message),"authorization"))
                raise
            except BaseException:
                report("worker")
                raise
    finally:
        pilot.close()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        if len(sys.argv) != 2:
            raise Stop("Bad arguments")
        main(sys.argv[1])
    except BaseException:
        # Transport errors, provider messages and secrets never cross the pipe.
        raise SystemExit(1) from None
