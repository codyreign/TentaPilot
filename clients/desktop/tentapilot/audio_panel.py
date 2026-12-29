"""Audio device preferences, with active routes separate from saved choices."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox

from . import audio
from .surfaces import Surface, tint, tile, PANEL, PAPER, DIM, CARD, CYAN, CORAL


class AudioSettings(Surface):
    def __init__(self, bar, back=False):
        super().__init__("TentaPilot · Audio devices", 516, 490)
        self.bar = bar
        self.back = back
        self.catalog = {}
        self.problem = ""
        self.label("Audio", 72, 15, 195, 42, PAPER, 22, True)
        self.refresh_button = self.button("Refresh", 329, 18, 112, 37, self.refresh)
        self.button("×", 451, 18, 42, 37, self.leave, name="Close audio settings")
        self.pickers = {}
        self.names = {}
        for side, title, y in (("mic", "Microphone", 75), ("speaker", "Speaker", 216)):
            self.label(title, 38, y + 9, 425, 26, PAPER, 16, True)
            box = QComboBox(self)
            box.setGeometry(37, y + 42, 441, 39)
            box.setAccessibleName(title)
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.currentIndexChanged.connect(self.changed)
            self.pickers[side] = box
            self.names[side] = self.label("", 39, y + 84, 437, 42, CYAN, 13)
        self.note = self.label("", 24, 354, 467, 61, DIM, 14)
        self.reset = self.button("Use defaults", 23, 424, 139, 42, self.restore)
        self.button("Cancel", 171, 424, 113, 42, self.leave)
        self.primary = self.button("Save devices", 293, 424, 200, 42, self.apply)
        try:
            choice = audio.selection()
        except (OSError, ValueError):
            choice = audio.defaults()
            self.problem = "Saved selections couldn’t be read. Choose your devices and save again."
        self.populate(choice)

    def content(self, p):
        self.logo(p, 21, 15, 43)
        for y in (75, 216):
            tile(p, 21, y, 473, 132, 17, CARD)

    def choices(self):
        return {k: box.currentData() for k, box in self.pickers.items()}

    def refresh(self):
        self.problem = ""
        self.populate(self.choices())

    def populate(self, choice):
        try:
            self.catalog = audio.catalog()
        except Exception:
            self.catalog = {}
            self.problem = "Couldn’t read the Windows device list. Reconnect the device and choose Refresh."
        for side, box in self.pickers.items():
            box.blockSignals(True)
            box.clear()
            box.addItem("Windows default", "")
            entries = self.catalog.get(side, [])
            names = [audio.clean_name(row["name"]) for row in entries]
            for i, row in enumerate(entries):
                if not row["id"]:
                    # An unstable device number must never become a saved selection.
                    continue
                label = names[i] or f"Device {i + 1}"
                if names.count(label) > 1:
                    label += f"  ·  Device {i + 1}"
                box.addItem(label, row["id"])
                box.setItemData(box.count() - 1, label, Qt.ItemDataRole.ToolTipRole)
            key = choice[side]
            index = box.findData(key)
            if index < 0:
                box.addItem("Saved device unavailable", key)
                index = box.count() - 1
            box.setCurrentIndex(index)
            box.blockSignals(False)
        self.sync()

    def restore(self):
        for box in self.pickers.values():
            box.setCurrentIndex(0)
        self.changed()

    def changed(self, *_):
        if self.catalog:
            self.problem = ""
        self.sync()

    def sync(self):
        s = self.bar.s
        missing = None
        for side, box in self.pickers.items():
            box.setEnabled(not s.busy)
            selected = box.currentData()
            rows = self.catalog.get(side, [])
            route = next((r for r in rows if (r["id"] == selected if selected else r["preferred"])), None)
            if selected and route is None:
                missing = "microphone" if side == "mic" else "speaker"
            if s.active_audio:
                info = "In use   ·   " + (s.active_audio.get(side) or "Name unavailable")
            elif s.busy:
                info = "Paused" if s.paused else "Currently off"
            elif route:
                info = "Next session   ·   " + (audio.clean_name(route["name"]) or "Name unavailable")
            elif selected:
                info = "Disconnected   ·   Reconnect or choose another device"
            elif rows:
                info = "Windows will choose the device when you start."
            else:
                info = "No device found. Connect one and choose Refresh."
            box.setToolTip(box.currentText() + "\n" + info)
            box.setAccessibleDescription(info)
            self.names[side].setText(info)
            self.names[side].setToolTip(info)
        self.reset.setEnabled(not s.busy)
        message = self.problem
        if s.busy:
            message = "Stop this session to change devices. Both choices apply only to TentaPilot."
        elif missing and not message:
            message = f"Your saved {missing} is unavailable. Choose another device or use Windows default."
        self.note.setText(
            message
            or "Windows default follows your system each time audio opens. A specific choice stays selected until you change it."
        )
        self.note.setStyleSheet(f"color:{CORAL if message and not s.busy else DIM};font-size:14px;")
        label = "Stopping…" if s.stopping else "Stop to change" if s.busy else "Save devices"
        self.primary.setText(label)
        self.primary.setAccessibleName(label)
        self.primary.setEnabled(not s.stopping and (s.busy or bool(self.catalog) and not missing))
        tint(self.primary, CORAL if s.busy else CYAN, PANEL)

    def apply(self):
        s = self.bar.s
        if s.busy:
            self.bar.on_stop()
            return
        try:
            audio.save(self.choices())
        except (OSError, ValueError):
            self.problem = "Couldn’t save these selections. Your previous choices are unchanged."
            self.sync()
            return
        s.audio_error = ""
        s.notice = "Audio devices saved. Applies the next time audio opens."
        self.leave()

    def leave(self):
        if self.back:
            from .surfaces import Settings

            self.bar.show_panel(Settings(self.bar))
        else:
            self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.leave()
        else:
            super().keyPressEvent(e)
