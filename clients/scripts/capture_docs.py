"""Capture the actual Qt widgets offscreen with a temporary, fictional session."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
import sys


def capture(folder):
    from PySide6.QtWidgets import QApplication
    from tentapilot import ui, session, panels, storage

    app = QApplication(["TentaPilot", "-platform", "offscreen"])
    if app.platformName() != "offscreen":
        raise RuntimeError("An offscreen platform is required")
    from PySide6.QtGui import QFontDatabase, QFontMetrics
    from tentapilot.surfaces import font

    for filename in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf", "seguisym.ttf"):
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / filename))
    if not QFontMetrics(font(16)).inFont("A"):
        raise RuntimeError("Offscreen Qt requires a working Segoe UI font")
    app.setStyleSheet(ui.STYLE)
    folder.mkdir(parents=True, exist_ok=True)

    def save(name, widget):
        pixmap = widget.grab()
        if pixmap.isNull() or not pixmap.save(str(folder / (name + ".png")), "PNG"):
            raise RuntimeError(f"Could not render {name}")

    journal = storage.Journal(session.STATE)
    try:
        session.STATE.mkdir(parents=True, exist_ok=True)
        # Fixture timestamps illustrate the layout. They are not benchmarks.
        import datetime
        import time
        base = int(datetime.datetime(2026, 6, 18, 10, 30).timestamp())
        with patch.object(storage, "time", wraps=time) as clock:
            def stamp(offset):
                clock.monotonic.return_value = offset
                clock.time_ns.return_value = int((base + offset) * 1_000_000_000)

            stamp(0)
            journal.begin("actions")
            stamp(4)
            journal.event({"event": "request"})
            stamp(6.5)
            journal.add("New document", "Completed", app="Editor", verified=True)
            stamp(9.1)
            journal.add("Insert text", "Completed", app="Editor", verified=True)
            stamp(14.4)
            journal.add("Save a copy", "Completed", app="Editor", verified=True)
            stamp(21)
            journal.event({"event": "request"})
            stamp(23.3)
            journal.add("Find a window", "Completed", app="Browser", verified=True)
            stamp(27.8)
            journal.add("Search this page", "Completed", app="Browser", verified=True, controls=6, started=23.3)
        s = session.Session("community", journal)
        s.profile = session.REALTIME
        s.personal = True
        s.options.update(actions=True, approval=True, feedback=True, reduced=False)
        bar = ui.Bar(s, "", "preview", fixture=True)
        bar.link = ui.chrome.Link(False)
        save("controls", panels.ControlCenter(bar))
        save("settings", ui.Settings(bar))
        save("providers", panels.Provider(bar))
        with patch("tentapilot.local.program", return_value=None):
            save("activity", panels.Activity(bar))
        s.mode, s.phase = "actions", "listen"
        s.active_audio = {"mic": "USB headset", "speaker": "Headphones"}
        s.mic, s.out = 55, 0
        bar.levels = [
            [1, 5, 12, 3, 17, 36, 6, 65, 28, 5, 11, 22, 40, 9, 4, 1, 15, 31, 49, 10, 3],
            [3, 18, 45, 7, 25, 15, 40, 8, 4, 13, 29, 7, 3, 1, 1, 0, 0, 0, 0, 0, 0],
        ]
        bar.sync()
        save("voice-bar", bar)
        bar.shape(True)
        save("compact", bar)
        s.mode = ""
        bar.close()
    finally:
        journal.close()


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        os.environ.update(LOCALAPPDATA=temp, APPDATA=temp, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1.5")
        import tentapilot

        tentapilot.windows_paths(Path(sys.executable).resolve().parents[1])
        if tentapilot.STATE.parent != Path(temp):
            raise RuntimeError("Expected an empty application profile")
        capture(Path(sys.argv[1]).resolve())
