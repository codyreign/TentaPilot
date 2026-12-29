"""Device-independent drawing for the 650×92 bar and its matching panels."""

import datetime as dt
import math
import time
from pathlib import Path
from PySide6.QtCore import Qt, QRectF, QPoint, QSize, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QLinearGradient, QRadialGradient, QIcon
from PySide6.QtWidgets import QWidget, QPushButton, QApplication, QLabel

from . import BRAIN, audio

PAPER = "#f5f7ff"
DIM = "#a9b1c9"
PANEL = "#151622"
CARD = "#212334"
HOVER = "#31364e"
LINE = "#393d54"
CYAN = "#67e9d4"
PURPLE = "#b7a5ff"
CORAL = "#ff8d99"
LOGO = BRAIN / "companion/extension/octopus128.png"
if not LOGO.exists():
    LOGO = Path(__file__).with_name("octopus128.png")
FONT = "Segoe UI"
CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
STYLE = """
QWidget{color:#f5f7ff;font-family:'Segoe UI';font-size:14px;}
QMenu,QMessageBox,QDialog,QInputDialog{background:#212334;}
QMenu::item{padding:8px 24px 8px 16px;} QMenu::item:selected{background:#363850;}
QLineEdit,QComboBox,QAbstractSpinBox,QTextEdit,QPlainTextEdit,QListWidget,QListView,QTreeView{
background:#151622;selection-background-color:#454263;border:1px solid #393d54;border-radius:10px;padding:6px;}
QListView::item{padding:6px;} QTreeView::item{height:32px;} QTreeView::item:selected{background:#453c6d;}
QHeaderView::section{background:#282b40;border:none;text-align:left;padding:6px;}
QToolTip{background:#242639;color:#fff;border:1px solid #424659;}
QScrollBar:vertical{background:#1d1e30;width:9px;} QScrollBar::handle:vertical{background:#50506d;border-radius:4px;}
QPushButton{border:none;border-radius:12px;background:#31364e;font-weight:600;}
QPushButton:hover{background:#454e68;} QPushButton:pressed{background:#444862;}
QPushButton:focus{border:1px solid #b7a5ff;} QPushButton:disabled{color:#858ba3;}
"""


def font(px, bold=False):
    f = QFont(FONT + " Semibold" if bold else FONT)
    f.setPixelSize(px)
    if bold:
        f.setWeight(QFont.Weight.DemiBold)
    return f


def text(p, s, x, y, w, h, size=14, colour=PAPER, bold=False, align=LEFT):
    p.setFont(font(size, bold))
    p.setPen(QColor(colour))
    value = p.fontMetrics().elidedText(str(s), Qt.TextElideMode.ElideRight, w)
    p.drawText(QRectF(x, y, w, h), align, value)


def tile(p, x, y, w, h, r, colour):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(colour))
    p.drawRoundedRect(QRectF(x, y, w, h), r, r)


def tint(button, bg=HOVER, fg=PAPER, r=12):
    colours = (bg, fg, r)
    if getattr(button, "colours", None) == colours:
        return
    button.colours = colours
    colour = QColor(bg)
    button.setStyleSheet(
        f"QPushButton{{background:{bg};color:{fg};border-radius:{r}px;}}"
        f"QPushButton:hover{{background:{colour.lighter(117).name()};}}"
        f"QPushButton:pressed{{background:{colour.darker(115).name()};}}"
        "QPushButton:disabled{color:#898ca0;}"
    )


class Surface(QWidget):
    def __init__(self, title, w, h, r=24, overlay=False):
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        if overlay:
            flags |= Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.Tool
        super().__init__(None, flags)
        self.setWindowTitle(title)
        self.setAccessibleName(title)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        if overlay:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(w, h)
        self.radius = r
        self.icon = QPixmap(str(LOGO))
        self.setWindowIcon(QIcon(self.icon))
        self.drag = None

    def button(self, label, x, y, w, h, fn, *, name=None):
        button = QPushButton(label, self)
        button.setGeometry(x, y, w, h)
        button.setAccessibleName(name or label)
        button.setCursor(Qt.CursorShape.ArrowCursor)
        button.clicked.connect(lambda checked=False: fn())
        if name:
            button.setToolTip(name)
        return button

    def label(self, val, x, y, w, h, colour=PAPER, px=14, bold=False):
        obj = QLabel(val, self)
        obj.setTextFormat(Qt.TextFormat.PlainText)
        obj.setGeometry(x, y, w, h)
        obj.setStyleSheet(f"color:{colour};font-size:{px}px;font-weight:{600 if bold else 400};")
        obj.setWordWrap(True)
        return obj

    def logo(self, p, x, y, size):
        p.drawPixmap(x, y, size, size, self.icon)

    def paintEvent(self, _):
        p = QPainter(self)
        try:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            if getattr(self, "compact", False):
                self.bubble(p)
                return
            gradient = QLinearGradient(0, 0, self.height() * 0.58, self.height())
            gradient.setColorAt(0, QColor("#1f2031"))
            gradient.setColorAt(1, QColor("#13141f"))
            p.setPen(QPen(QColor("#44465f"), 1))
            p.setBrush(gradient)
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), self.radius, self.radius)
            self.content(p)
        finally:
            p.end()

    def content(self, p):
        pass

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.drag = (e.globalPosition().toPoint(), self.pos())
            self.moved = False

    def mouseMoveEvent(self, e):
        if self.drag:
            at = e.globalPosition().toPoint()
            offset = at - self.drag[0]
            if self.moved or offset.manhattanLength() > 5:
                self.moved = True
                self.inside(self.drag[1] + offset, QApplication.screenAt(at))

    def mouseReleaseEvent(self, e):
        self.drag = None

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)

    def inside(self, point, screen=None):
        rect = (screen or self.screen()).availableGeometry()
        self.move(
            max(rect.left(), min(point.x(), rect.right() - self.width() + 1)),
            max(rect.top(), min(point.y(), rect.bottom() - self.height() + 1)),
        )

    def place(self, bar):
        a = bar.screen().availableGeometry()
        y = bar.y() - self.height() - 10
        if y < a.top():
            y = bar.y() + bar.height() + 10
            if y + self.height() > a.bottom():
                y = a.center().y() - self.height() // 2
        self.inside(QPoint(bar.geometry().center().x() - self.width() // 2, y), bar.screen())


class ProgressBubble(Surface):
    """One pass-through card. Fast bursts replace pending work instead of queuing notices."""

    def __init__(self, bar):
        super().__init__("TentaPilot progress", 316, 72, overlay=True)
        self.bar = bar
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pending = self.current = None
        self.next_change = 0.0
        self.refresh = QTimer(self, singleShot=True)
        self.refresh.timeout.connect(self.present)
        self.expire = QTimer(self, singleShot=True)
        self.expire.timeout.connect(self.dismiss)

    def dismiss(self):
        self.refresh.stop()
        self.expire.stop()
        self.current = self.pending = None
        self.next_change = 0.0
        self.hide()

    def place(self, bar):
        screen = bar.screen()
        area = screen.availableGeometry()
        anchor = bar.geometry()
        strip = bar.strip
        if strip and strip.isVisible():
            anchor = anchor.united(strip.geometry())
        y = anchor.top() - self.height() - 5
        if y < area.top():
            y = anchor.bottom() + 6
        self.inside(QPoint(bar.geometry().center().x() - self.width() // 2, y), screen)

    def available(self):
        bar = self.bar
        s = bar.s
        return (s.options["feedback"] and s.mode == "actions" and not s.stopping and not s.paused
                and bar.isVisible() and not bar.closing and not any(
                    p and p.isVisible() for p in (bar.dialog, bar.panel, bar.review, bar.choices)))

    def receive(self, kind, msg):
        state = self.bar.s.progress
        if kind in ("request", "released", "ended", "closed", "recovering") or not self.available():
            state.reset()
            self.dismiss()
        elif kind == "answered":
            state.reset()
            self.pending = None
            self.refresh.stop()
            if self.isVisible():
                self.expire.start(850)
        elif detail := state.describe(kind, msg):
            self.pending = detail
            self.expire.stop()
            if not self.refresh.isActive():
                # Skip transient proposals and leave each new line readable.
                self.refresh.start(max(100, round(1000 * (self.next_change - time.monotonic()))))

    def present(self):
        if not self.pending or not self.available():
            self.dismiss()
            return
        self.current, self.pending = self.pending, None
        self.next_change = time.monotonic() + 0.72
        self.setAccessibleName(" · ".join(filter(None, self.current)))
        self.place(self.bar)
        self.show()
        self.update()
        self.expire.start(4200)

    def paintEvent(self, _):
        if not self.current:
            return
        title, detail = self.current
        p = QPainter(self)
        try:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(4):
                p.setBrush(QColor(32, 16, 65, 12 + 5 * i))
                p.drawRoundedRect(QRectF(i, i + 2, 316 - i * 2, 70 - i * 2), 22 - i, 22 - i)
            gradient = QLinearGradient(4, 0, 286, 62)
            gradient.setColorAt(0, QColor(55, 45, 89, 234))
            gradient.setColorAt(1, QColor(24, 25, 42, 226))
            p.setBrush(gradient)
            p.setPen(QPen(QColor(199, 182, 255, 102), 1))
            p.drawRoundedRect(QRectF(4.5, 4.5, 307, 61), 18, 18)
            self.logo(p, 16, 16, 38)
            text(p, "TentaPilot" + ("   ·   " + detail if detail else ""), 64, 12, 234, 19, 12, PURPLE, True)
            text(p, title, 64, 31, 234, 24, 15, PAPER, True)
        finally:
            p.end()


class VoiceBar(Surface):
    COMPACT_RADIUS = 45

    def __init__(self, session):
        super().__init__("TentaPilot", 650, 92, 34, True)
        self.s = session
        self.compact = False
        self.sharing = False
        self.levels = [[0] * 21, [0] * 21]
        self.primary = self.button("Listen", 421, 22, 168, 48, self.on_primary)
        self.stop_button = self.button("■", 547, 24, 42, 44, self.on_stop, name="Stop and release microphone")
        self.gear = self.button("⚙", 593, 24, 42, 44, self.settings, name="Usage and settings")
        self.gear.setStyleSheet(
            "QPushButton{font-size:23px;background:transparent;}QPushButton:hover{background:#31364e;}"
        )
        tint(self.stop_button, "#492c40", CORAL, 14)
        self.sync()

    def audio_description(self):
        pair = self.s.active_audio
        if not pair:
            return ""
        return (
            "Microphone  ·  "
            + (pair.get("mic") or "Name unavailable")
            + "\nSpeaker  ·  "
            + (pair.get("speaker") or "Name unavailable")
        )

    def sync(self):
        s = self.s
        separate = s.busy and s.phase in ("paused", "listen", "hearing", "thinking", "reply")
        self.stop_button.setVisible(separate and not self.compact)
        self.primary.setVisible(not self.compact)
        self.primary.setGeometry(421, 22, 115 if separate else 168, 48)
        self.gear.setVisible(not self.compact)
        label = (
            "Listen"
            if not s.busy
            else "Ending"
            if s.stopping
            else "Resume"
            if s.paused
            else "Pause"
            if separate
            else "Review"
            if s.phase == "proposal"
            else "Cancel"
        )
        self.primary.setText("    " + label)
        self.primary.setAccessibleName(label)
        self.primary.setEnabled(not s.stopping)
        self.stop_button.setEnabled(not s.stopping)
        active = s.busy and not s.paused
        tint(self.primary, "#35364d" if active else CYAN, PAPER if active else "#11232b", 16)
        self.primary.setStyleSheet(
            self.primary.styleSheet().split("/*icon*/")[0] + "/*icon*/ QPushButton{font-size:16px;}"
        )
        self.primary.setIcon(self.glyph(label, active))
        self.primary.setIconSize(QSize(21, 22))
        hint = self.audio_description()
        help_text = "Drag to move · Click the octopus to collapse or expand · Right-click for controls"
        self.setToolTip("" if self.compact else (hint + "\n" if hint else "") + help_text)
        self.setAccessibleDescription(" · ".join(s.status) + ("\n" + hint if hint else ""))
        self.update()

    @staticmethod
    def glyph(label, active):
        pix = QPixmap(42, 44)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(2, 2)
        col = QColor(PAPER if active else "#11232b")
        p.setPen(QPen(col, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if label == "Listen":
            p.drawRoundedRect(QRectF(7, 1.5, 7, 12), 3.5, 3.5)
            p.drawArc(QRectF(3.5, 3, 14, 14), 180 * 16, 180 * 16)
            p.drawLine(10, 17, 10, 21)
            p.drawLine(7, 21, 13, 21)
        elif label == "Pause":
            for x in (7, 14):
                p.drawLine(x, 4, x, 18)
        elif label == "Resume":
            from PySide6.QtGui import QPolygon

            p.setBrush(col)
            p.drawPolygon(QPolygon([QPoint(5, 4), QPoint(17, 11), QPoint(5, 18)]))
        else:
            tile(p, 4, 4, 14, 14, 3, col)
        p.end()
        return QIcon(pix)

    def advance(self):
        for values, v in zip(self.levels, (self.s.mic, self.s.out)):
            values.append(v)
            values.pop(0)
        self.s.mic = int(self.s.mic * 0.68)
        self.s.out = int(self.s.out * 0.68)
        if self.s.busy:
            self.update()

    def ring(self, p, area):
        angle = 85 if self.s.options["reduced"] else 90 - int(time.monotonic() * 240) % 360
        p.setPen(QPen(QColor(PURPLE), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for offset, length in ((0, 108), (145, 28)):
            p.drawArc(area, (angle - offset) * 16, -length * 16)

    def bubble(self, p):
        s = self.s
        c = self.width() / 2
        pulse = min(1.0, s.out / 70) if s.busy and not s.paused and not s.options["reduced"] else 0
        # The circular window region clips drawing as well as pointer input.
        # Fade to zero before its pixel-aligned rim, even at peak volume.
        radius = self.COMPACT_RADIUS - 1
        glow = QRadialGradient(c, c, radius)
        for distance, rgb, alpha, gain in (
            (30, (205, 170, 255), 209, 46),
            (32, (171, 109, 255), 157, 70),
            (35, (147, 78, 255), 90, 82),
            (38, (135, 66, 255), 40, 58),
            (41, (127, 59, 252), 10, 22),
            (radius, (127, 59, 252), 0, 0),
        ):
            glow.setColorAt(distance / radius, QColor(*rgb, alpha + round(pulse * gain)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QRectF(c - radius, c - radius, 2 * radius, 2 * radius))
        p.translate(c - 34, c - 34)
        g = QRadialGradient(26, 15, 50)
        g.setColorAt(0, QColor("#4b3972"))
        g.setColorAt(0.74, QColor("#221b3e"))
        g.setColorAt(1, QColor("#18152f"))
        p.setBrush(g)
        rim = QRectF(4, 4, 60, 60)
        col = CORAL if self.sharing else PURPLE if s.paused else CYAN if s.busy else "#bd9dff"
        p.setPen(QPen(QColor(LINE if s.warm else col), 2.25 if s.busy else 1.5))
        p.drawEllipse(rim)
        if s.warm and not s.active_audio:
            self.ring(p, rim)
        elif s.busy and not s.paused and max(s.mic, s.out) > 0 and not s.options["reduced"]:
            p.setPen(
                QPen(
                    QColor(PURPLE if s.out > s.mic else PAPER),
                    2.5,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            p.drawArc(rim, 1440, -16 * min(355, 15 + max(s.mic, s.out) * 4))
        self.logo(p, 10, 10, 48)

    def content(self, p):
        s = self.s
        title, sub = s.status
        if s.busy and not s.paused and not s.options["reduced"]:
            r = 28 + min(5, max(s.mic, s.out) // 16)
            tile(p, 45 - r, 46 - r, 2 * r, 2 * r, r, "#235ceccd" if s.phase != "reply" else "#23b7a5ff")
        self.logo(p, 19, 20, 52)
        text(p, title, 83, 18, 136, 29, 15 if len(title) > 13 else 18, PAPER, True)
        text(
            p,
            sub,
            83,
            47,
            136,
            24,
            12 if len(sub) > 18 else 13,
            PURPLE if s.warm else CYAN if s.busy else DIM,
        )
        tile(p, 220, 23, 1, 46, 1, LINE)
        if s.warm and not s.active_audio:
            self.ring(p, QRectF(14, 15, 62, 62))
            elapsed = time.monotonic() - s.start_time
            text(p, "Mic off", 236, 17, 100, 26, 14, PAPER, True)
            text(p, f"{int(elapsed)}s", 353, 17, 58, 26, 13, PURPLE, True, CENTER)
            tile(p, 236, 53, 166, 6, 3, LINE)
            tile(
                p,
                236 + (58 if s.options["reduced"] else round(58 * (1 - math.cos(elapsed * 3.3)))),
                53,
                50,
                6,
                3,
                PURPLE,
            )
            return
        # Keep task status and both meters visible alongside the actual input.
        offset = 9 if s.active_audio else 0
        for x, label, col, values in (
            (232, "You", CYAN, self.levels[0]),
            (325, "TentaPilot", PURPLE, self.levels[1]),
        ):
            text(p, label, x, 15 - offset // 2, 85, 22, 12, col, True, CENTER)
            for i, level in enumerate(values):
                v = values[-1] if s.options["reduced"] else level
                h = 3 if v < 2 else min(26, 4 + int(2.8 * math.sqrt(v)))
                tile(p, x + 2 + i * 4, 55 - offset - h / 2, 3, h, 1.5, col if v >= 2 else "#78" + col[1:])
        if s.active_audio:
            mic = audio.short_mic(s.active_audio["mic"]) or "Name unavailable"
            label = mic if mic.casefold().startswith("mic ") else "Mic  ·  " + mic
            text(p, label, 227, 61, 188, 21, 12, CYAN, True, CENTER)


class Settings(Surface):
    def __init__(self, bar):
        super().__init__("TentaPilot · Usage and settings", 498, 766, 26)
        self.bar = bar
        self.s = bar.s
        self.button("×", 435, 16, 42, 40, self.close, name="Close settings")
        self.audio_button = self.button("Audio", 164, 17, 72, 38, bar.audio_settings, name="Audio devices")
        self.button("Chrome", 243, 17, 94, 38, bar.browser_settings)
        self.button("Activity", 344, 17, 84, 38, bar.activity)
        self.check = self.button("Check balance", 315, 160, 142, 38, lambda: bar.start("verify"))
        self.key = self.button("Set up key", 326, 301, 131, 36, bar.provider)
        self.button("Control Center", 242, 348, 124, 36, bar.control_center)
        self.switches = {}
        for key, title, y in [
            ("actions", "Windows actions", 349),
            ("approval", "Require approval", 395),
            ("finish", "Finish replies", 441),
            ("feedback", "Progress messages", 487),
            ("reduced", "Reduce motion", 533),
        ]:
            self.switches[key] = self.button("Off", 376, y, 81, 34, lambda k=key: bar.toggle(k), name=title)
        self.button("Choose", 346, 578, 111, 36, bar.voice)
        self.timer = self.button("Cancel timer", 310, 629, 147, 32, bar.cancel_timer)
        self.devices = self.button(
            "Check devices", 20, 704, 129, 42, lambda: bar.on_stop() if self.s.busy else bar.start("devices")
        )
        self.button("Memory", 157, 704, 91, 42, bar.memories)
        self.button("About", 256, 704, 77, 42, bar.about)
        tint(self.button("Quit TentaPilot", 341, 704, 137, 42, bar.close), "#392638", CORAL)
        self.sync()

    def sync(self):
        s = self.s
        self.check.setVisible(s.project and not s.personal)
        self.check.setText("Checking…" if s.mode == "verify" else "Check balance")
        tint(self.audio_button, HOVER, CYAN if s.active_audio else PAPER)
        self.audio_button.setToolTip(self.bar.audio_description() or "Choose microphone and speaker")
        self.key.setText(
            "API key" if s.project and s.setup == "Saved" else "Set up API key" if s.project else "Providers"
        )
        self.devices.setText("Stop" if s.busy else "Check devices")
        tint(self.devices, CORAL if s.busy else CYAN, PANEL)
        self.timer.setVisible(bool(s.timer))
        for key, button in self.switches.items():
            value = s.options[key]
            button.setText("On" if value else "Off")
            tint(button, CYAN if value else HOVER, PANEL if value else PAPER)
            button.setEnabled(not s.busy or key in ("reduced", "feedback"))
        self.key.setAccessibleName(self.key.text())
        self.key.setEnabled(not s.busy)
        self.check.setEnabled(not s.busy)
        self.update()

    def content(self, p):
        s = self.s
        b = s.budget
        self.logo(p, 22, 17, 40)
        text(p, "Settings", 69, 15, 92, 42, 20, PAPER, True)
        tile(p, 20, 73, 458, 181, 18, CARD)
        if s.project and not s.personal:
            checked = b.get("checked", 0)
            fresh = checked and checked <= time.time() < s.expires
            display = b.get("display")
            safe = b.get("safe", 0) if fresh and not b.get("pending") and not display else 0
            label = "Estimated credits" if fresh else "Last estimate"
            value = b.get("estimate", -1)
            if display:
                value, checked, policy = display
                label = "API credits" if 0 <= time.time() - checked < 60 else "Last API balance"

            def money(n):
                return "—" if n < 0 else f"\u0024{n / 100:.2f}"

            for x, label, value, col in (
                (39, label, value, PAPER),
                (270, "Safe to spend", safe, CYAN),
            ):
                text(p, label, x, 86, 193, 22, 14, DIM, True)
                text(p, money(value), x - 1, 105, 193, 41, 29, col, True)
            tile(p, 40, 148, 415, 4, 2, LINE)
            tile(p, 40, 148, 415 * min(1, safe / max(1, b.get("grant", 0))), 4, 2, CYAN)
            stamp = dt.datetime.fromtimestamp(checked).strftime("%b %d, %I:%M %p")
            text(
                p,
                "OpenAI   ·   " + stamp if display else
                "Last check  " + money(b.get("grant", -1)) + "   ·   " + stamp if checked else "No verified balance",
                40,
                160,
                268,
                36,
                13,
            )
            text(
                p,
                "Awaiting confirmed usage. Listening is locked."
                if b.get("pending")
                else f"Temporary hold for one reply   ·   {money((b['reserved'] + 9999) // 10000)}"
                if b.get("reserved")
                else "Auto-reload on or unverified   ·   Spending disabled"
                if display and policy == "paid_plan"
                else "Balance only   ·   Spending eligibility unverified"
                if display
                else "Existing API credits   ·   Auto-reload off" if b.get("prepaid")
                else "Listen checks available API credits before connecting",
                40,
                197,
                414,
                22,
                13,
                DIM,
            )
            text(
                p,
                f"Before discounts     \u0024{b.get('spent', 0) / 1e6:.4f}   ·   {b.get('requests', 0):,} responses",
                40,
                219,
                410,
                23,
                13,
                PURPLE,
                True,
            )
            text(
                p,
                f"Session estimate    \u0024{b.get('current', 0) / 1e6:.4f}   ·   {b.get('replies', 0):,} responses",
                28,
                256,
                444,
                32,
                14,
                DIM,
            )
        else:
            text(p, s.profile[0] + ("   ·   Personal API key" if s.personal else "   ·   Windows speech"), 40, 88, 400, 29, 17, PURPLE, True)
            text(p, s.profile[1] or "Set up a provider", 40, 121, 410, 36, 21, PAPER, True)
            cost = f"   ·   est. ${b.get('current', 0) / 1e6:.4f}" if s.personal else ""
            text(p, f"This session    {b.get('replies', 0)} requests" + cost, 40, 167, 410, 28, 15, CYAN)
            text(p, "Check your provider dashboard for billing and usage.", 40, 202, 420, 29, 14, DIM)
        tile(p, 20, 294, 458, 333, 18, CARD)
        rows = [
            (
                "Model and API access",
                "   ·   ".join(s.profile)
                if s.setup == "Saved"
                else "Set up your API key"
                if s.setup == "Missing"
                else "Project setup unavailable",
            ),
            ("Windows actions", "Choose allowed tools"),
            (
                "Require approval",
                "Review actions and messages before sending."
                if s.options["approval"]
                else "Act and send requested messages hands-free.",
            ),
            (
                "Finish replies",
                "Ignore mic input while TentaPilot speaks."
                if s.options["finish"]
                else "Noise filter on. Speak to interrupt.",
            ),
            ("Progress messages", "Show brief, silent updates near the bar."),
            ("Reduce motion", "Simplify the voice meters and stop pulsing."),
            ("AI voice", s.voice or "Default"),
        ]
        for i, (title, desc) in enumerate(rows):
            y = 299 + 46 * i
            if i:
                tile(p, 39, y - 3, 418, 1, 1, LINE)
            text(p, title, 39, y, 270, 23, 15, PAPER, True)
            text(p, desc, 39, y + 20, 279 if i == 0 else 331, 20, 13, DIM)
        text(p, s.status[1], 28, 630, 275, 30, 13, PURPLE)
        text(p, s.notice, 28, 661, 442, 37, 13, DIM)
