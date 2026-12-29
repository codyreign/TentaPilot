"""Qt desktop shell. All device, browser and UI Automation work stays off the UI thread."""

import ctypes as ct
from ctypes import wintypes
import queue
import threading
import time

from PySide6.QtCore import QEvent, QPoint, QTimer, Qt
from PySide6.QtGui import QIcon, QRegion
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QInputDialog, QMessageBox
import win32api
import win32event
from . import STATE, audio
from .audio_panel import AudioSettings
from . import chrome, diagnostics as diag, platform_win as win
from .storage import Journal, store, load, personal_store
from .session import Session, VOICES, cue
from .surfaces import VoiceBar, Surface, ProgressBubble, Settings, STYLE, LOGO, PAPER, CYAN
from .panels import Activity, Browser, Provider, About, Review, MemoryPanel, ControlCenter
from .dispatch import Dispatcher, BIND, OUTGOING


def tone():
    try:
        audio.play_cue(cue())
    except Exception:
        # Never redirect a headset cue to a different device on failure.
        pass


class Bar(VoiceBar):
    def __init__(self, s, profile, channel, *, fixture=False):
        super().__init__(s)
        self.profile, self.channel = profile, channel
        self.fixture = fixture
        self.panel = self.dialog = self.review = self.strip = self.choices = None
        self.shared_label = None
        self.closing = False
        self.feedback = ProgressBubble(self)
        self.ticks = 0
        self.hold = False
        self.layout_file = STATE / "bar-layout.txt"
        self.show_event = self.update_event = None
        self.tray = None
        self.dispatch = None
        self.link = None
        self.setToolTip("Drag to move · Click the octopus to collapse or expand · Right-click for controls")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pt: self.menu().popup(self.mapToGlobal(pt)))
        if fixture:
            return
        mode = load(STATE / "chrome-setup-v2.txt", "first")
        if mode == "first" and load(STATE / "browser-link.txt").startswith("windows|"):
            mode = "off"
        self.link = chrome.Link(mode in ("linked", "ready"))
        self.dispatch = Dispatcher(s, self.link)
        self.show_event = win32event.CreateEvent(None, False, False, diag.SHOW)
        self.update_event = win32event.CreateEvent(None, False, False, diag.update_event())
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("TentaPilot")
        self.tray.activated.connect(self.tray_action)
        self.tray.setContextMenu(self.menu())
        self.tray.show()
        self.restore()
        self.s.refresh()
        self.s.standby()
        self.tick = QTimer(self)
        self.tick.timeout.connect(self.frame)
        self.tick.start(42)
        if mode == "first":
            QTimer.singleShot(300, self.browser_settings)

    def tray_action(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.showNormal()

    def menu(self):
        if not hasattr(self, "context"):
            self.context = QMenu(self)
            self.context.aboutToShow.connect(self.populate)
        return self.context

    def populate(self):
        m = self.context
        m.clear()

        def item(label, fn, enabled=True, checked=None):
            a = m.addAction(label)
            a.triggered.connect(lambda _: fn())
            a.setEnabled(enabled)
            if checked is not None:
                a.setCheckable(True)
                a.setChecked(checked)

        s = self.s
        item("Show TentaPilot", self.showNormal)
        item("Resume" if s.paused else "Pause" if s.busy else "Listen", self.on_primary)
        item("Stop", self.on_stop, s.busy)
        m.addSeparator()
        item("Usage and settings", self.settings)
        item("Control Center", self.control_center)
        item("Audio devices", self.audio_settings)
        item("Activity log", self.activity)
        item("Memory", self.memories)
        item("TentaPilot for Chrome", self.browser_settings)
        item("Expand voice bar" if self.compact else "Collapse to octopus", self.collapse)
        item("Park octopus at edge", self.park)
        item("Center at bottom", self.center)
        item("Check devices", lambda: self.start("devices"), not s.busy)
        item("Ready tone", lambda: self.toggle("mute"), checked=not s.options["mute"])
        item("Windows actions", lambda: self.toggle("actions"), not s.busy, s.options["actions"])
        m.addSeparator()
        item("Hide bar", self.hide, not s.busy)
        item("About TentaPilot", self.about)
        item("Quit TentaPilot", self.close)

    def restore(self):
        try:
            x, y, kind = load(self.layout_file).splitlines()
            p = QPoint(int(x), int(y))
            self.shape(kind == "small")
            if QApplication.screenAt(p):
                self.inside(p, QApplication.screenAt(p))
                return
        except (OSError, ValueError, OverflowError):
            pass
        self.center(False)

    def center(self, save=True):
        a = self.screen().availableGeometry()
        self.inside(QPoint(a.center().x() - self.width() // 2, a.bottom() - self.height() - 15))
        if save:
            self.save_position()

    def save_position(self):
        if not self.fixture:
            try:
                store(self.layout_file, f"{self.x()}\n{self.y()}\n" + ("small" if self.compact else "bar"))
            except OSError:
                pass

    def shape(self, compact):
        self.compact = compact
        self.setFixedSize(108 if compact else 650, 108 if compact else 92)
        if compact:
            # Transparent corners should not swallow clicks intended for the app below.
            radius = self.COMPACT_RADIUS
            inset = self.width() // 2 - radius
            self.setMask(QRegion(inset, inset, 2 * radius, 2 * radius, QRegion.RegionType.Ellipse))
        else:
            self.clearMask()
        self.sync()

    def collapse(self):
        point = self.geometry().center()
        self.shape(not self.compact)
        self.inside(point - QPoint(self.width() // 2, self.height() // 2))
        self.save_position()

    def park(self):
        screen = self.screen()
        area = screen.availableGeometry()
        right = self.geometry().center().x() >= area.center().x()
        self.shape(True)
        x = area.right() - self.width() + 1 if right else area.left()
        self.inside(QPoint(x, area.bottom() - self.height() - 10), screen)
        self.save_position()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.MiddleButton:
            self.on_stop()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if self.drag and e.button() == Qt.MouseButton.LeftButton:
            if self.moved:
                self.save_position()
            elif self.compact or e.position().x() < 80:
                self.collapse()
        super().mouseReleaseEvent(e)

    def moveEvent(self, e):
        for p in (self.panel, self.dialog, self.review, self.strip, self.choices):
            if p and p.isVisible():
                p.place(self)
        if self.feedback.isVisible():
            self.feedback.place(self)
        super().moveEvent(e)

    def nativeEvent(self, typ, msg):
        if not self.fixture and msg:
            m = wintypes.MSG.from_address(int(msg))
            if m.message == 0x21:
                return True, 3
            if (m.message == 0x2B1 and m.wParam in (2, 4, 7)) or (m.message == 0x218 and m.wParam == 4):
                self.on_stop("session change")
                self.s.drop()
        return super().nativeEvent(typ, msg)

    def changeEvent(self, e):
        if e.type() == QEvent.Type.WindowStateChange and self.isMinimized() and self.s.busy:
            self.unshare()
            self.shape(True)
            QTimer.singleShot(0, self.showNormal)
        super().changeEvent(e)

    def clear_panels(self):
        for panel in (self.dialog, self.panel, self.choices):
            if panel:
                panel.close()

    def show_panel(self, panel):
        self.feedback.dismiss()
        self.clear_panels()
        self.panel = panel
        panel.place(self)
        panel.show()
        panel.raise_()

    def extra(self, panel, parent):
        if self.dialog:
            self.dialog.close()
        self.dialog = panel
        panel.place(parent)
        panel.show()
        panel.raise_()

    def settings(self):
        if self.panel and self.panel.isVisible():
            self.clear_panels()
        else:
            self.show_panel(Settings(self))

    def activity(self):
        if self.sharing:
            self.unshare()
        self.show_panel(Activity(self))

    def memories(self):
        if self.sharing:
            self.unshare()
        self.show_panel(MemoryPanel(self, personal_store()))

    def control_center(self):
        if self.sharing:
            self.unshare()
        self.show_panel(ControlCenter(self))

    def browser_settings(self):
        self.show_panel(Browser(self))

    def audio_settings(self):
        if self.sharing:
            self.unshare()
        back = isinstance(self.panel, Settings) and self.panel.isVisible()
        self.show_panel(AudioSettings(self, back))

    def about(self):
        self.show_panel(About(self.profile))

    def toggle(self, key):
        try:
            self.s.toggle(key)
            if key == "feedback":
                self.s.progress.reset()
                self.feedback.dismiss()
        except OSError:
            self.s.notice = "Could not save your preference."
        self.update_status()

    def voice(self):
        s = self.s
        if s.project or s.personal:
            names = VOICES
        else:
            from .speech import names as installed

            names = installed()
        labels = ["Default", *names]
        which = labels.index(s.voice) if s.voice in labels else 0
        name, ok = QInputDialog.getItem(
            self.panel, "TentaPilot · AI voice", "Choose a voice", labels, which, False
        )
        if ok:
            try:
                choice = "" if name == "Default" else name
                store(s.voice_file, choice)
                s.voice = choice
                s.notice = name + " voice selected." + (" Applies next session." if s.busy else "")
                if not s.busy:
                    s.drop()
                    s.standby()
            except OSError:
                s.notice = "Could not save your voice preference."
            self.update_status()

    def provider(self):
        if self.s.busy:
            return
        self.extra(Provider(self), self.panel or self)

    def project_key(self):
        if self.s.busy or self.s.personal or not self.s.project:
            return
        prior = self.s.setup
        self.s.refresh()
        if prior != self.s.setup or self.s.setup not in ("Missing", "Saved"):
            self.s.notice = (
                "Project setup refreshed."
                if self.s.setup == "Saved"
                else "Check the project installation and Credential Manager."
            )
        else:
            if (
                prior == "Saved"
                and QMessageBox.question(
                    self.panel,
                    "TentaPilot",
                    "Replace the saved OpenAI API key for this project?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            result = diag.project(int((self.panel or self).winId()))
            self.s.refresh()
            self.s.notice = (
                "Key saved to Windows Credential Manager."
                if result == 1 and self.s.setup == "Saved"
                else ("Key setup cancelled." if result == 0 else "Windows could not confirm project setup.")
            )
            if result == 1:
                self.s.drop()
                self.s.budget.clear()
                self.s.expires = 0
        self.s.standby()
        self.update_status()

    def cancel_timer(self):
        self.s.timer = 0
        self.update_status()

    def on_primary(self):
        if self.review and self.review.isVisible():
            self.review.raise_()
        elif self.s.busy:
            self.dispatch.revoke()
            self.unshare()
            self.s.pause()
        else:
            self.start("actions" if self.s.options["actions"] else "listen")
        self.update_status()

    def start(self, mode):
        if self.fixture or self.s.busy:
            return
        if mode in ("actions", "listen") and self.s.setup != "Saved":
            self.provider()
            return
        if mode in ("actions", "listen"):
            self.clear_panels()
        self.showNormal()
        if self.s.start(mode):
            self.hold = False
            self.dispatch.submit({"event": "reset"})
        self.update_status()

    def on_stop(self, source="control"):
        self.feedback.dismiss()
        self.s.progress.reset()
        self.s.stop(source if type(source) is str else "control")
        if self.dispatch:
            self.dispatch.revoke()
        self.unshare(False)
        if self.review:
            self.review.cb = None
            self.review.close()
        if self.choices:
            self.choices.close()
        self.update_status()

    def unshare(self, notify=True, disable=False):
        if self.strip:
            self.strip.close()
            self.strip = self.shared_label = None
        if self.dispatch:
            self.dispatch.direct = self.dispatch.bound = None
            self.dispatch.edit_binding = None
            if disable:
                self.dispatch.disabled = True
                self.dispatch.revoke()
        if notify and self.sharing and self.s.busy and not self.s.stopping:
            self.s.write("unshare")
        self.sharing = False

    def show_target(self, window):
        caption = window.name + " · " + window.title
        self.shared_label.setText(
            self.shared_label.fontMetrics().elidedText(caption, Qt.TextElideMode.ElideRight, 239)
        )
        self.shared_label.setAccessibleName(caption)

    def present(self, item):
        if item.generation != self.s.generation or not self.s.busy or self.s.stopping:
            return
        if item.display == "stop":
            self.on_stop("host guard")
            return
        if item.display == "connections":
            permission, rows = item.data
            if (permission != self.dispatch.serial or self.s.paused or self.review and self.review.isVisible()
                    or self.dialog and self.dialog.isVisible()):
                return
            from PySide6.QtWidgets import QTableWidget, QTableWidgetItem, QAbstractItemView
            panel = Surface("TentaPilot - Network activity", 580, 434)
            panel.label("Network connections", 24, 14, 395, 38, PAPER, 20, True)
            panel.button("Close", 468, 15, 88, 34, panel.close)
            panel.label(f"{len(rows)} processes at {time.strftime('%H:%M:%S')}   /   Local snapshot", 25, 53, 520, 24, CYAN, 13)
            grid = QTableWidget(len(rows), 4, panel)
            grid.setGeometry(24, 88, 532, 274)
            grid.setAccessibleName("Network connections by process")
            grid.setHorizontalHeaderLabels(["Application", "PID", "TCP open", "UDP bound"])
            grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            grid.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            grid.verticalHeader().hide()
            grid.setStyleSheet("QTableWidget{background:#191729;color:#f4efff;border:0;gridline-color:#363147;}"
                               "QHeaderView::section{background:#312944;color:#efe6ff;border:0;padding:6px;}")
            for col, width in enumerate((228, 76, 94, 108)):
                grid.setColumnWidth(col, width)
            for i, row in enumerate(rows):
                for j, val in enumerate(row):
                    cell = QTableWidgetItem()
                    cell.setData(Qt.ItemDataRole.DisplayRole, val)
                    grid.setItem(i, j, cell)
            grid.setSortingEnabled(True)
            grid.sortItems(2, Qt.SortOrder.DescendingOrder)
            panel.label("Open connections and bound ports can be idle. Counts include local traffic. "
                        "Windows may hide some application names.", 25, 369, 526, 49, PAPER, 13)
            self.show_panel(panel)
            if panel.isVisible():
                item.shown.set()
            return
        if item.display == "dismiss_settings":
            # Never toggle, accept a modal or close another panel.
            panel = self.panel
            if isinstance(panel, Settings) and not (self.dialog and self.dialog.isVisible()):
                if panel.isVisible():
                    panel.close()
                if not panel.isVisible():
                    item.shown.set()
            return
        if item.display == "settings":
            if not isinstance(self.panel, Settings) or not self.panel.isVisible():
                self.show_panel(Settings(self))
            else:
                self.panel.raise_()
            if self.panel.isVisible():
                item.shown.set()
            return
        if item.display == "share":
            w = item.data
            if not w.current():
                return
            self.strip = Surface("TentaPilot · Sharing", 346, 56, 16, True)
            self.strip.label(
                "Sharing with " + self.s.profile[0],
                15,
                5,
                244,
                19,
                CYAN,
                12,
                True,
            )
            self.shared_label = self.strip.label("", 15, 24, 244, 24, PAPER, 14, True)
            self.show_target(w)
            self.strip.button("Stop", 270, 9, 64, 38, lambda: self.unshare(True, True))
            self.strip.place(self)
            self.strip.show()
            if self.feedback.isVisible():
                self.feedback.place(self)
            if self.strip.isVisible() and w.current():
                self.sharing = True
                item.shown.set()
        elif item.display in ("hide", "unshare"):
            self.unshare(item.display == "unshare")
        elif item.display == "timer":
            self.s.timer = time.monotonic() + 60 * item.data
        elif item.display == "typing":
            state, count, total, turn = item.data
            self.s.typing = {
                "running": "Typing…",
                "paused": "Typing paused",
                "held": "Typing stopped · Check Activity",
            }.get(state, "")
            self.s.log.event(dict(event="typing", state=state, count=count, total=total, turn=turn))
            self.update_status()
        elif item.display == "choices":
            rows = item.data
            self.choices = Surface("TentaPilot · Choices", 412, 90 + min(12, len(rows)) * 32, 20, True)
            self.choices.label("Choose by name or number", 21, 15, 372, 30, PAPER, 17, True)
            self.choices.label(
                "\n".join(f"{i}.   {v[:41]}" for i, v in enumerate(rows[:12], 1)),
                22,
                49,
                368,
                32 * min(len(rows), 12),
            )
            self.choices.place(self)
            self.choices.show()
        for line in item.lines:
            if not self.s.write(line):
                self.on_stop("worker write")
                break

    def worker_event(self, msg):
        s = self.s
        kind = s.reduce(msg)
        if kind in ("task", "proposal", "request", "outcome", "answered", "ended", "closed", "released", "recovering") or s.paused:
            self.feedback.receive(kind, msg)
        if kind == "closed":
            self.dispatch.revoke()
            self.unshare(False)
            self.levels = [[0] * 21, [0] * 21]
            if self.closing:
                QTimer.singleShot(0, self.close)
            # Surface failures on the bar and in Activity. An unsolicited
            # Settings window would steal focus from the user's editor.
        if kind == "tone" and not self.fixture:
            threading.Thread(target=tone, daemon=True).start()
        if kind in ("recovering", "released") or s.paused:
            self.dispatch.revoke()
            self.unshare(False)
        if kind == "unshared":
            self.unshare(False)
        if kind == "proposal" and self.choices:
            self.choices.close()
        if kind == "proposal" and s.needs_review(msg):
            s.phase = "proposal"
            generation = s.generation
            target = win.front()
            group = msg["action"] == "close_window" and msg["value"] == "opened_folders"
            if msg["action"] == "close_window" and msg["value"] != "current" and not group:
                nav = self.dispatch.nav
                target = nav.named_window(msg["value"]) if nav else None
            needs = msg["action"] in BIND | OUTGOING | {
                "window_input",
                "type_paced",
                "insert_text",
                "document_action",
                "close_window",
                "close_tab",
                "scroll_view",
                "revert_last",
                "edit_draft",
                "compose_message",
                "arrange_window",
            }
            if group:
                needs = False  # The dispatcher revalidates each owned view. No ambient focus target.

            def decide(approved):
                if s.generation != generation or s.stopping:
                    return
                if not approved or needs and (not target or not target.focus(lambda: s.valid(generation))):
                    s.write(msg["token"] + " declined")
                else:
                    s.phase = "acting"
                    self.dispatch.submit(msg, True)
                self.update_status()

            title = target.title if needs and target else ""
            action = s.action
            if msg.get("replace") in ("previous", "selection", "document"):
                target_name = {
                    "previous": "last insertion",
                    "selection": "selection",
                    "document": "whole document",
                }
                action = ("Replace " if msg["value"] else "Clear ") + target_name[msg["replace"]]
            if group:
                action = "Close only folder windows opened by TentaPilot"
                title = "Only unchanged single-tab windows from this session"
            if setup:=Session.setup_path(msg):
                action="Open signed installer?"
                origin=self.dispatch.review_source(setup) or "Unavailable"
                detail=f"{setup}\nFrom {origin}\nContinue only if you requested this software and trust its source."
            else:
                detail=title if group else title + "\n\n" + msg["value"]
            self.feedback.dismiss()
            self.review = Review(action, detail, decide)
            self.review.place(self)
            self.review.show()
        elif s.mode == "actions" and kind in (
            "proposal",
            "editor_probe",
            "phase",
            "direct",
            "check_link",
            "check_surface",
            "prepare",
            "draft_lead",
            "form_lead",
            "draft_join",
            "hold_draft",
            "resumed_tasks",
        ):
            self.dispatch.submit(msg)
        if msg["event"] != "level":
            self.update_status()

    def update_status(self):
        self.sync()
        if isinstance(self.panel, (Settings, AudioSettings, ControlCenter)) and self.panel.isVisible():
            self.panel.sync()
        if self.tray:
            hint = "TentaPilot   ·   " + self.s.status[0]
            if self.s.active_audio:
                hint += "\n" + self.audio_description()
            self.tray.setToolTip(hint[:126])

    def frame(self):
        try:
            self.pump()
        except Exception:
            self.s.notice = "Couldn’t verify the voice session. Check Activity."
            self.on_stop("UI exception")

    def pump(self):
        self.ticks += 1
        s = self.s
        if self.ticks % 4 == 1:
            if win32event.WaitForSingleObject(self.show_event, 0) == 0:
                self.showNormal()
            if win32event.WaitForSingleObject(self.update_event, 0) == 0 and not (
                s.busy
                or self.closing
                or s.timer
                or QApplication.activeModalWidget()
                or any(x and x.isVisible() for x in (self.panel, self.review, self.dialog, self.choices))
            ):
                self.close()
                return
            if s.busy and s.mode == "actions" and not s.stopping:
                if not win.regular():
                    if not self.hold and not s.paused:
                        self.hold = True
                        self.dispatch.revoke()
                        self.unshare()
                        s.revoke()
                        s.write("pause")
                elif self.hold and s.phase == "paused":
                    self.hold = False
                    s.write("resume")
                if (
                    s.phase == "acting" or self.sharing or self.dispatch.writer
                ) and win.user.GetAsyncKeyState(27) & 0x8000:
                    self.on_stop("escape")
                if self.sharing and self.dispatch.bound and not (self.review and self.review.isVisible()):
                    watched = self.dispatch.bound
                    if not self.dispatch.bound_current(watched):
                        self.unshare()
                    elif self.strip and self.dispatch.bound and self.dispatch.bound is not watched:
                        self.show_target(self.dispatch.bound)
        for _ in range(100):
            try:
                process, message = s.mail.get_nowait()
            except queue.Empty:
                break
            if process is s.worker:
                self.worker_event(message)
        while not self.dispatch.results.empty():
            self.present(self.dispatch.results.get_nowait())
        if s.busy and not s.stopping and not s.paused:
            self.dispatch.pump_typing()
        if s.timeout and time.monotonic() >= s.timeout and s.worker:
            s.worker.kill()
            s.timeout = 0
        if s.timer and s.timer <= time.monotonic():
            self.cancel_timer()
            self.tray.showMessage("TentaPilot", "Your timer has finished.")
        if self.ticks % 12 == 1:
            if isinstance(self.panel, Activity) and self.panel.isVisible() and self.panel.stamp != s.log.rev:
                self.panel.reload()
            if isinstance(self.panel, Browser) and self.panel.isVisible():
                self.panel.sync()
            if isinstance(self.panel, Settings) and self.panel.isVisible():
                self.panel.update()
            if not s.busy and self.ticks % 240 == 1 and self.channel == "preview":
                threading.Thread(target=self.link.probe, daemon=True).start()
            if s.timer:
                self.update()
        if s.busy:
            self.advance()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.on_stop("escape") if self.s.busy else self.clear_panels()

    def closeEvent(self, e):
        self.feedback.dismiss()
        self.closing = True
        if self.s.busy:
            self.on_stop("quit")
            e.ignore()
            return
        self.clear_panels()
        self.s.drop()
        if not self.fixture:
            self.tick.stop()
            self.dispatch.revoke()
            self.dispatch.pool.shutdown(wait=False, cancel_futures=True)
            self.dispatch.readers.shutdown(wait=False, cancel_futures=True)
            self.s.log.close()
            self.tray.hide()
            QApplication.quit()
        e.accept()


def main(edition, profile, channel):
    import comtypes  # noqa: F401 - initialize the UI thread's COM apartment first

    mutex = win32event.CreateMutex(None, True, diag.INSTANCE)
    if win32api.GetLastError() == 183:
        try:
            win32event.SetEvent(win32event.OpenEvent(2, False, diag.SHOW))
        except win32api.error:
            pass
        return 0
    app = QApplication(["TentaPilot"])
    app.setApplicationName("TentaPilot")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(QIcon(str(LOGO)))
    app.setStyleSheet(STYLE)
    s = Session(edition, Journal())
    bar = Bar(s, profile, channel)
    bar.show()
    handle = int(bar.winId())
    ct.windll.wtsapi32.WTSRegisterSessionNotification(wintypes.HWND(handle), 0)
    try:
        return app.exec()
    finally:
        ct.windll.wtsapi32.WTSUnRegisterSessionNotification(wintypes.HWND(handle))
        if s.busy:
            bar.on_stop()
        mutex.Close()
