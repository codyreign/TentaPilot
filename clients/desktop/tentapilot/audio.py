"""Local audio routing shared by the voice worker and the desktop bar.

Empty selections follow the Windows defaults. Endpoint IDs are opaque and
stay on this PC. No credentials, provider configuration or audio in this file.
"""

import ctypes as ct
import json
import re

from . import BRAIN, STATE

SIDES = ("mic", "speaker")
FILE = "audio-devices-v1.json"
ERRORS = {
    -2: "Saved microphone unavailable. Reconnect it or choose another in Audio.",
    -3: "Saved speaker unavailable. Reconnect it or choose another in Audio.",
    -4: "Couldn’t open the microphone. Check Settings → Audio.",
    -5: "Couldn’t open the speaker. Check Settings → Audio.",
    -1: "Audio setup unavailable. Review Settings → Audio.",
}


def defaults():
    return dict.fromkeys(SIDES, "")


def clean_name(value):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c for c in value if c.isprintable()).split())[:180]


def short_mic(name):
    # Keep the differentiating part visible instead of truncating every
    # device after the word "Microphone". The tooltip always has the full name.
    m = re.fullmatch(r"(?:Microphone|Headset Microphone|Headset|Mic)\s*\((.+)\)", name, re.I)
    if m:
        return m[1]
    if name.casefold().startswith("microphone array ("):
        return "Mic array  ·  " + name.split("(", 1)[1].removesuffix(")").replace("(R)", "")
    return re.sub(r"^Microphone Array\b", "Mic array", name, flags=re.I)


def selection():
    try:
        data = (STATE / FILE).read_bytes()
    except FileNotFoundError:
        return defaults()
    if len(data) > 16384:
        raise ValueError("Audio preference size")
    value = json.loads(data)
    if not isinstance(value, dict) or set(value) != set(SIDES):
        raise ValueError("Audio preference fields")
    for key in SIDES:
        v = value[key]
        if not isinstance(v, str) or len(v) > 2048 or (v and not v.isprintable()):
            raise ValueError("Audio preference format")
    return value


def save(choice):
    from .storage import store

    store(STATE / FILE, json.dumps({k: choice[k] for k in SIDES}, ensure_ascii=False))


def library():
    from freefall.live.desktop import verify_binary
    from freefall.live.windows_identity import AUDIO_DLL

    path = BRAIN / "desktop/freefall_desktop.dll"
    verify_binary(path, AUDIO_DLL)
    return ct.CDLL(str(path))


def catalog():
    """Read endpoint properties without activating a stream."""
    fn = library().ff_audio_catalog
    fn.argtypes = [ct.c_void_p, ct.c_size_t]
    data = ct.create_string_buffer(256 * 1024)
    n = fn(data, len(data))
    if n <= 0:
        raise OSError("No audio catalog")
    return json.loads(data.raw[:n])


def open_pair(dll):
    """Called only by the media owner, which already verified the library."""
    try:
        request = json.dumps(selection(), ensure_ascii=False).encode("utf-8")
    except (OSError, ValueError):
        return -1, {}
    dest = ct.create_string_buffer(32768)
    fn = dll.ff_open_devices
    fn.argtypes = [ct.c_char_p, ct.c_size_t, ct.c_void_p, ct.c_size_t]
    result = fn(request, len(request), dest, len(dest))
    if result < 1:
        return result, {}
    try:
        opened = json.loads(dest.raw[:result])
        return result, {side: clean_name((opened.get(side) or {}).get("name")) for side in SIDES}
    except (ValueError, AttributeError):
        dll.ff_close()
        return -1, {}


def play_cue(wav):
    # The native speaker applies the same 1/4 gain as model speech.
    # Restore the original cue amplitude before passing it the PCM samples.
    from array import array

    target = selection()["speaker"].encode("utf-8")
    samples = array("h", wav[44:])
    pcm = array("h", (max(-32768, min(32767, n * 4)) for n in samples)).tobytes()
    fn = library().ff_ready_cue
    fn.argtypes = [ct.c_char_p, ct.c_size_t, ct.c_char_p, ct.c_size_t]
    return fn(target, len(target), pcm, len(pcm)) == 1
