"""Exercise the packaged Qt plugins, controllers and panels without a desktop or worker."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def check():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from . import ui, session, panels, storage
    from PySide6.QtWidgets import QApplication

    app = QApplication(["TentaPilot", "-platform", "offscreen"])
    if app.platformName() != "offscreen":
        return False
    app.setStyleSheet(ui.STYLE)
    with TemporaryDirectory() as temp:
        root = Path(temp)
        files = {name: root / path.name for name, path in session.FILES.items()}
        with (
            patch.object(session, "STATE", root),
            patch.object(session, "FILES", files),
            patch.object(panels, "STATE", root),
            patch.object(ui, "STATE", root),
        ):
            journal = storage.Journal(root)
            try:
                journal.begin("actions")
                journal.event({"event": "request"})
                s = session.Session("project", journal)
                s.setup = "Saved"
                s.options["actions"] = True
                bar = ui.Bar(s, "", "preview", fixture=True)
                bar.link = ui.chrome.Link(False)
                surfaces = [
                    bar,
                    ui.Settings(bar),
                    panels.Browser(bar),
                    panels.About(""),
                    panels.LogOptions(bar),
                    panels.Activity(bar),
                    panels.Provider(bar),
                    panels.Review("Example", "Sample only", None),
                ]
                if bar.icon.isNull() or any(p.grab().isNull() for p in surfaces):
                    return False
                if bar.primary.accessibleName() != "Listen" or bar.width() != 650:
                    return False
                s.mode = "actions"
                from PySide6.QtCore import Qt

                bar.show()
                bar.panel = settings = surfaces[1]
                settings.show()
                settings.sync()
                switch = settings.switches["feedback"]
                if switch.text() != "On" or not switch.isEnabled():
                    return False
                switch.click()
                if (switch.text() != "Off" or session.Session("project", journal).options["feedback"]
                        or s.options["reduced"]):
                    return False
                switch.click()
                settings.close()
                bar.panel = None
                card = bar.feedback
                card.receive("task", dict(number=2, total=4))
                event = dict(action="workspace", value='{"operation":"web_search","pictures":true,"query":"private"}')
                card.receive("proposal", event)
                card.receive("proposal", event)
                card.refresh.stop()
                card.present()
                if (not card.isVisible() or card.grab().isNull() or "private" in card.accessibleName()
                        or "Pass 2" not in card.accessibleName() or "Task 2 of 4" not in card.accessibleName()
                        or not card.windowFlags() & Qt.WindowType.WindowTransparentForInput
                        or not card.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus):
                    return False
                card.receive("proposal", event)
                card.receive("released", {})
                if card.isVisible() or card.refresh.isActive() or card.expire.isActive():
                    return False
                bar.hide()
                for phase, button in [
                    ("checking", "Cancel"),
                    ("listen", "Pause"),
                    ("reply", "Pause"),
                    ("paused", "Resume"),
                ]:
                    s.phase = phase
                    s.paused = phase == "paused"
                    bar.sync()
                    if bar.primary.accessibleName() != button or bar.grab().isNull():
                        return False
                bar.shape(True)
                if bar.width() != 108 or not bar.primary.isHidden() or bar.grab().isNull():
                    return False
                # An offscreen grab can include pixels clipped by the Windows
                # mask. Check the opacity just *inside* that mask before clipping.
                from PySide6.QtCore import QPoint

                center = bar.width() // 2
                edge = bar.mask().boundingRect().right()
                if not bar.mask().contains(QPoint(center, center)) or bar.mask().contains(QPoint(0, 0)):
                    return False

                def halo(level, reduced=False):
                    s.phase, s.paused, s.out = "reply", False, level
                    s.options["reduced"] = reduced
                    image = bar.grab().toImage()
                    scale = image.devicePixelRatio()
                    return [
                        image.pixelColor(round(x * scale), round(center * scale)).alpha()
                        for x in (center + 33, center + 36, center + 40, edge - 1)
                    ]

                quiet, talking = halo(0), halo(80)
                if not all(a > b > c > d and d < 15 for a, b, c, d in (quiet, talking)):
                    return False
                if talking[1] <= quiet[1] or halo(80, True) != halo(0, True):
                    return False
                bar.shape(False)
                if not bar.mask().isEmpty():
                    return False
                s.mode = ""
                bar.close()
                return True
            finally:
                journal.close()
