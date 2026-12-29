"""Optional local test transcript. No device, network, planner or audio files."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import sys

BASE_SHA = "ed3a0b6b1c0edf879ad9b11b1af5a0e6ab5db9205f891f668f8b0e6c6326e34e"
MAX_PCM = 90 * 48000
MAX_RESULT = 40000


def installed():
    # The trusted Windows provisioner may bind an existing interpreter.
    # Never discover executable code through PATH or load a model by name.
    try:
        from .windows_identity import TRACE_PYTHON, TRACE_HELPER
    except ImportError:
        return None
    root = Path(os.environ["LOCALAPPDATA"]) / "Programs/Python/Python310"
    helper = Path(__file__).resolve()
    files = [root / f for f in ("python.exe", "python310.dll",
             "Lib/site-packages/whisper/__init__.py", "Lib/site-packages/torch/__init__.py")]
    if len(TRACE_PYTHON) != len(files):
        return None
    for path, expected in zip(files + [helper], [*TRACE_PYTHON, TRACE_HELPER]):
        if path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            return None
    return files[0], helper


class Decoder:
    """One low-priority subprocess per detailed session, serialized in memory."""
    def __init__(self):
        self.lock = asyncio.Lock()
        self.child = None
        self.problem = ""
        self.closed = False

    def close(self):
        self.closed = True
        p, self.child = self.child, None
        if p and p.returncode is None:
            try:
                p.kill()
            except OSError:
                pass

    async def warm(self):
        async with self.lock:
            if self.closed or self.child or self.problem:
                return
            try:
                binding = await asyncio.to_thread(installed)
                if not binding:
                    self.problem = "not_provisioned"
                    return
                if self.closed:
                    return
                exe, helper = binding
                env = {k: os.environ[k] for k in ("SYSTEMROOT", "SYSTEMDRIVE", "USERPROFILE", "LOCALAPPDATA",
                       "APPDATA", "PROGRAMDATA", "WINDIR", "TEMP", "TMP") if k in os.environ}
                env.update(OMP_NUM_THREADS="2", MKL_NUM_THREADS="2", OPENBLAS_NUM_THREADS="1",
                           HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
                p = await asyncio.create_subprocess_exec(str(exe), "-I", "-S", "-B", str(helper),
                    env=env, cwd=str(exe.parent), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, creationflags=0x08000000 | 0x00004000)
                self.child = p
                if self.closed:
                    self.close()
                    return
                async with asyncio.timeout(22):
                    state = await p.stdout.readexactly(1)
                if state != b"+":
                    self.problem = "model_unavailable" if state == b"M" else "decoder_unavailable"
                    self.close()
            except asyncio.CancelledError:
                self.close()
                raise
            except Exception:
                self.problem = "startup_failed"
                self.close()

    async def read(self, data):
        await self.warm()
        async with self.lock:
            if self.closed or not self.child:
                return None
            p = self.child
            try:
                async with asyncio.timeout(8 + len(data) / 48000):
                    p.stdin.write(struct.pack("<I", len(data)))
                    p.stdin.write(data)
                    await p.stdin.drain()
                    size, = struct.unpack("<I", await p.stdout.readexactly(4))
                    if not 0 < size <= MAX_RESULT:
                        raise ValueError()
                    return json.loads(await p.stdout.readexactly(size))
            except asyncio.CancelledError:
                self.close()
                raise
            except Exception:
                self.problem = "decode_failed"
                self.close()
                return None


def run():
    # Executed with isolated Python and no site initialization. The helper
    # never receives credentials, a real-time session or an output path.
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    def offline(event, args):
        if event in ("socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"):
            raise PermissionError()
    sys.addaudithook(offline)
    try:
        path = Path.home() / ".cache/whisper/base.pt"
        weights = path.read_bytes()
        if hashlib.sha256(weights).hexdigest() != BASE_SHA:
            raise ValueError()
    except Exception:
        sink.write(b"M")
        return
    try:
        sys.path.append(str(Path(sys.prefix) / "Lib/site-packages"))
        import numpy as np
        import torch
        import whisper
        from scipy.signal import resample_poly
        torch.set_num_threads(2)
        torch.set_num_interop_threads(1)
        checkpoint = torch.load(io.BytesIO(weights), map_location="cpu", weights_only=True)
        model = whisper.Whisper(whisper.ModelDimensions(**checkpoint["dims"]))
        model.load_state_dict(checkpoint["model_state_dict"])
        model.eval()
        del checkpoint, weights
    except Exception:
        sink.write(b"E")
        return

    @torch.inference_mode()
    def recognize(pcm):
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        if not samples.size or np.max(np.abs(samples)) < 0.001:
            return dict(text="", spans=[])
        audio = resample_poly(samples, 2, 3)
        result = model.transcribe(audio, fp16=False, verbose=None, temperature=0.0,
                                  condition_on_previous_text=False, language="en")
        # These are estimates. Never present them as the provider's input.
        spans = [[round(s["start"]*1000), round(s["end"]*1000), round(s["avg_logprob"], 2),
                  round(s["no_speech_prob"], 2)] for s in result["segments"][:32]]
        return dict(text=result["text"].strip()[:6000], spans=spans)

    sink.write(b"+")
    sink.flush()
    while True:
        header = source.read(4)
        if len(header) != 4:
            return
        size, = struct.unpack("<I", header)
        if not 0 < size <= MAX_PCM or size % 2:
            return
        pcm = source.read(size)
        if len(pcm) != size:
            return
        payload = json.dumps(recognize(pcm), ensure_ascii=False).encode()
        del pcm
        sink.write(struct.pack("<I", len(payload)) + payload)
        sink.flush()
        del payload


if __name__ == "__main__":
    run()
