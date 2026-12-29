"""Optional checkout launcher. A standalone, user-initiated install walkthrough."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import webbrowser

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "extension"


def check():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from chrome_companion import STATIC

    data = json.loads((FOLDER / "manifest.json").read_bytes())
    channel = (ROOT / "clients/desktop/chrome-distribution.txt").read_text("ascii").strip()
    if (
        data["name"] != "TentaPilot"
        or data["manifest_version"] != 3
        or not re.fullmatch("TentaPilotChrome/(preview|[a-p]{32})", channel)
    ):
        raise ValueError("Invalid extension distribution")
    for name in STATIC:
        file = FOLDER / name
        if file.resolve() != file or not file.is_file() or not file.stat().st_size:
            raise ValueError("Incomplete extension")
    return channel.split("/")[1]


def open_preview(folder, copy):
    for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if not os.environ.get(k):
            continue
        exe = Path(os.environ[k]) / "Google/Chrome/Application/chrome.exe"
        if exe.resolve() == exe and exe.is_file():
            copy(str(folder))
            subprocess.Popen([str(exe), "chrome://extensions/"])
            return True
    return False


def show(channel):
    import tkinter as tk

    window = tk.Tk()
    window.title("TentaPilot for Chrome")
    window.configure(bg="#171827")
    window.resizable(False, False)
    logo = tk.PhotoImage(file=str(FOLDER / "octopus64.png"))
    window.iconphoto(True, logo)
    tk.Label(
        window,
        text="  TentaPilot for Chrome",
        image=logo,
        compound="left",
        font=("Segoe UI", 16, "bold"),
        fg="#f5f7ff",
        bg="#171827",
    ).pack(pady=(22, 8))
    preview = channel == "preview"
    note = (
        "In Chrome, choose Load unpacked in Developer mode and select the extension folder. "
        "Chrome asks for access to read and change websites."
        if preview
        else "Choose Add to Chrome in the Chrome Web Store. Review access to websites before adding TentaPilot."
    )
    tk.Label(
        window,
        text=note,
        font=("Segoe UI", 11),
        wraplength=385,
        justify="left",
        fg="#f5f7ff",
        bg="#222336",
        padx=18,
        pady=18,
    ).pack(pady=10, padx=25, fill="x")
    message = tk.StringVar(
        value="For voice control, open TentaPilot for Windows and choose Settings → Chrome → Link only."
    )

    def copy(text):
        window.clipboard_clear()
        window.clipboard_append(text)
        message.set(
            "Path copied. Paste it in the Load unpacked folder box, then choose Link only in TentaPilot."
        )

    def primary():
        if preview:
            if not open_preview(FOLDER, copy):
                message.set("Open Chrome extensions and select this checkout’s extension folder.")
        else:
            webbrowser.open("https://chromewebstore.google.com/detail/" + channel)

    def button(label, callback, colour):
        tk.Button(
            window,
            text=label,
            command=callback,
            relief="flat",
            font=("Segoe UI", 11, "bold"),
            bg=colour,
            fg="#161726",
            pady=7,
        ).pack(fill="x", padx=25, pady=(4, 12))

    button("Open Chrome and copy folder path" if preview else "Add TentaPilot to Chrome", primary, "#b7a5ff")
    tk.Label(
        window,
        textvariable=message,
        font=("Segoe UI", 11),
        fg="#67e9d4",
        bg="#171827",
        wraplength=390,
        justify="left",
    ).pack(pady=(4, 14))
    button("Show extension folder", lambda: os.startfile(str(FOLDER)), "#d4d6e6")
    button("Close", window.destroy, "#67e9d4")
    window.mainloop()


if __name__ == "__main__":
    channel = check()
    if len(sys.argv) == 1:
        show(channel)
    elif sys.argv[1:] != ["--check"]:
        raise SystemExit(2)
