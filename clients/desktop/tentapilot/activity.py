"""Local activity browser. Search uses event metadata only. Text is opened on selection."""

import datetime as dt
import os
from pathlib import Path

from PySide6.QtCore import QFileInfo, QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileIconProvider,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
)

from .activity_events import display_app, token_breakdown
from .storage import DEFAULT_HISTORY, MAX, TICKS, summary
from .surfaces import (
    Surface,
    text,
    tile,
    tint,
    PANEL,
    PAPER,
    HOVER,
    DIM,
    CARD,
    LINE,
    PURPLE,
    CYAN,
    CORAL,
    CENTER,
)


class LogOptions(Surface):
    def __init__(self, bar):
        super().__init__("TentaPilot · Activity log detail", 536, 453)
        self.bar = bar
        self.label("Log detail", 25, 14, 480, 40, PAPER, 21, True)
        self.label("Choose what future events will record on this PC.", 26, 53, 475, 27, DIM)
        self.modes = {}
        choices = (
            (
                "actions",
                "Actions only",
                "App, action, timing and outcome. Hides earlier text. This is the default.",
            ),
            ("masked", "Masked data", "Adds placeholders and approximate lengths for field edits."),
            (
                "test",
                "Detailed test log",
                "Adds speech estimates, assistant text, proposed actions and verification details.",
            ),
        )
        for i, (key, label, description) in enumerate(choices):
            y = 94 + i * 65
            button = self.button(label, 25, y, 170, 48, lambda k=key: self.choose(k))
            button.setCheckable(True)
            button.setAccessibleDescription(description)
            self.modes[key] = button
            self.label(description, 211, y - 4, 299, 56, PAPER, 13)
        self.note = self.label("", 26, 278, 478, 75, DIM, 13)
        self.error = self.label("", 26, 350, 480, 28, CORAL, 13)
        self.button("Cancel", 25, 385, 222, 43, self.close)
        self.save = self.button("Save changes", 259, 385, 252, 43, self.apply)
        self.choose(bar.s.log.mode)

    def choose(self, mode):
        self.selected = mode
        self.error.clear()
        for key, button in self.modes.items():
            button.setChecked(key == mode)
            tint(button, PURPLE if key == mode else HOVER, PANEL if key == mode else PAPER)
        self.note.setText(
            "Use test data only. Test text may include addresses and messages. Filtering can miss secrets. "
            "Windows encrypts this text for your account. Switch to Actions only to stop recording text."
            if mode == "test"
            else "Your choice stays in effect when you reopen TentaPilot. Windows encrypts saved details for "
            "your account. Use Clear history to delete earlier entries."
        )
        label = "Enable test log" if mode == "test" and not self.bar.s.log.test else "Save changes"
        self.save.setText(label)
        self.save.setAccessibleName(label)
        tint(self.save, PURPLE if mode == "test" else CYAN, PANEL)

    def apply(self):
        s = self.bar.s
        if self.selected == s.log.mode:
            self.close()
            return
        was_test = s.log.test
        try:
            s.log.set_detail(self.selected)
        except OSError:
            self.choose(s.log.mode)
            self.error.setText("Couldn’t save this choice. The current mode is shown.")
            return
        finally:
            if was_test != s.log.test:
                if s.busy:
                    s.write(f"test-log {int(s.log.test)}")
                elif s.worker is not None:
                    s.drop()
                    try:
                        s.standby()
                    except OSError:
                        s.notice = "Log detail saved. The voice engine will restart on Listen."
            if isinstance(self.bar.panel, Activity) and self.bar.panel.isVisible():
                self.bar.panel.reload()
        self.close()


class HistoryLimit(Surface):
    def __init__(self, bar):
        super().__init__("TentaPilot · Activity history size", 456, 325)
        self.log = bar.s.log
        self.label("History size", 25, 14, 398, 42, PAPER, 21, True)
        self.label("Events to keep", 26, 69, 180, 43, PAPER, 15, True)
        self.limit = QSpinBox(self)
        self.limit.setGeometry(206, 69, 223, 43)
        self.limit.setAccessibleName("Events to keep")
        self.limit.setRange(1, MAX)
        self.limit.setGroupSeparatorShown(True)
        self.limit.setValue(self.log.limit)
        self.label(f"Keep 1 to {MAX:,} events. The default is {DEFAULT_HISTORY:,}.", 26, 120, 404, 32, DIM)
        self.note = self.label("", 26, 154, 405, 83, PAPER)
        self.button("Cancel", 25, 258, 176, 42, self.close)
        self.save = self.button("Save size", 212, 258, 218, 42, self.apply)
        self.limit.valueChanged.connect(self.preview)
        self.preview()

    def preview(self, *_):
        self.warned = None
        n = max(0, len(self.log.rows) - self.limit.value())
        removed = f"{n:,} event" + ("s" if n != 1 else "")
        self.note.setText(
            "Saving is unavailable. The current history size is unchanged."
            if self.log.error
            else f"Reducing the limit will delete the oldest {removed}. You’ll be asked to confirm."
            if n
            else "One request may include several events. When history is full, new events replace the oldest."
        )
        self.save.setEnabled(not self.log.error)
        self.save.setText("Review change" if n else "Save size")
        self.save.setAccessibleName(self.save.text())
        tint(self.save, CYAN, PANEL)

    def apply(self):
        limit = self.limit.value()
        n = max(0, len(self.log.rows) - limit)
        if n and self.warned != (limit, n):
            self.warned = limit, n
            removed = f"{n:,} event" + ("s" if n != 1 else "")
            self.note.setText(f"Delete the oldest {removed} and keep {limit:,}? This can’t be undone.")
            self.save.setText("Confirm deletion")
            self.save.setAccessibleName(self.save.text())
            tint(self.save, CORAL, PANEL)
            return
        if self.log.set_limit(limit, confirmed=n):
            self.close()
        else:
            self.preview()


def app_name(row):
    return display_app(row.get("App")) or ("Windows" if row["Kind"] == "Action" else "TentaPilot")


def ref(row):
    return f"S{row['Session']}" + (f" · R{row['Turn']}" if row["Turn"] else "")


def timestamp(row):
    try:
        return dt.datetime.fromtimestamp((row["When"] - TICKS) / 1e7).strftime("%b %d, %Y  ·  %H:%M:%S.%f")[
            :-3
        ]
    except (ValueError, OverflowError, OSError):
        return "Time unavailable"


def elapsed(row):
    ms = row.get("Millis", -1)
    if not isinstance(ms, (int, float)) or ms < 0:
        return ""
    return f"{ms} ms" if ms < 1000 else f"{ms / 1000:.2f} s"


def hue(row):
    return CORAL if row.get("Problem") else CYAN if row.get("Verified") else PURPLE


def explain(row):
    status, title = row["Status"], row["Title"]
    if status == "Tokens" and (meter := token_breakdown(row.get("Meter"))):
        lines = ["Included in input"]
        if "cachedIn" in meter:
            lines.append(f"Cached  {meter['cachedIn']:,}")
        else:
            lines.append("Cache count unavailable")
        if "audioIn" in meter and "imageIn" in meter:
            lines.append(f"Audio  {meter['audioIn']:,}    Images  {meter['imageIn']:,}")
        if "audioOut" in meter:
            lines.append(f"\nAudio output  {meter['audioOut']:,}")
        if "grossMicros" in meter:
            lines.append(f"\nBefore discounts  ${meter['grossMicros'] / 1_000_000:.6f}")
            lines.append("Estimated at full rates. Cached input can cost less.")
        return "\n".join(lines)
    if row.get("ReplyFlags"):
        return (
            "Estimated reply type\n"
            + summary(row["ReplyFlags"])
            + "\n\nCheck the action rows for what changed."
        )
    if title == "Model proposal":
        return "The model proposed an action. Follow the trace to see whether it ran."
    if title == "Voice request":
        return "This marks a new voice request. Trace it to follow the actions and reply."
    if title == "Approval requested":
        return "This action is subject to approval. Trace the request to see how it was resolved."
    if title == "Early edit held":
        return "The early edit couldn’t run safely. Trace the final request to see what ran after you finished speaking."
    if row["Kind"] == "Session":
        return "Choose Latest session to see the most recent session and its requests."
    return {
        "Started": "This step was requested. Look for its result in the trace.",
        "Unconfirmed": "The result couldn’t be confirmed. The change may already be visible.",
        "Unverified": "The expected result couldn’t be verified. Check the preceding steps.",
        "Not attempted": "The target was unavailable or already occupied. No input was sent to this field.",
        "Protected": "Access was blocked, or sharing stopped before the action.",
        "Awaiting choice": "More than one option may match the request.",
        "Incomplete": "The model stopped before completing its action request.",
        "Invalid request": "The proposed action failed validation.",
        "Tokens": "Input and output tokens used by this model response.",
        "Local result": "The browser returned a result. See the next steps for any separate verification.",
        "Replanning": "TentaPilot is revising the proposed action.",
    }.get(
        status,
        "The local check confirmed the result."
        if row.get("Verified")
        else "Trace this request to see the surrounding steps and the final response.",
    )


class EventRow(QStyledItemDelegate):
    def __init__(self, panel):
        super().__init__(panel.table)
        self.panel = panel

    def sizeHint(self, option, index):
        return QSize(430, 56)

    def paint(self, p, option, index):
        i = index.row()
        if not 0 <= i < len(self.panel.visible_rows):
            return
        row = self.panel.visible_rows[i]
        w = option.rect.width()
        selected = option.state & QStyle.StateFlag.State_Selected
        p.save()
        try:
            p.translate(option.rect.topLeft())
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            if selected or option.state & QStyle.StateFlag.State_MouseOver:
                tile(p, 2, 2, w - 4, 52, 11, "#393657" if selected else HOVER)
            if selected:
                tile(p, 3, 14, 3, 28, 1.5, PURPLE)
            self.panel.app_icon(p, app_name(row), 15, 13, 30)
            text(p, row["Title"], 56, 6, w - 208, 23, 14, PAPER, True)
            text(p, app_name(row) + "   ·   " + ref(row), 56, 29, w - 209, 20, 12, DIM)
            right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            text(p, row["Status"], w - 148, 6, 135, 23, 13, hue(row), True, right)
            text(p, timestamp(row)[-12:-4], w - 145, 29, 132, 20, 12, DIM, False, right)
        finally:
            p.restore()


class Activity(Surface):
    PAGE = 100

    def __init__(self, bar):
        super().__init__("TentaPilot · Activity log", 870, 612)
        self.bar = bar
        self.log = bar.s.log
        self.stamp = -1
        self.page = self.total = self.count = 0
        self.choice = "All"
        self.trace = self.saved = self.confirming = None
        self.visible_rows = []
        self.icons = {}
        self.icon_provider = QFileIconProvider()
        self.label("Activity", 75, 11, 122, 48, PAPER, 24, True)
        self.info = self.label("", 192, 12, 264, 48, PURPLE, 13, True)
        self.detail_mode = self.button("Log detail", 465, 16, 169, 41, lambda: self.options(LogOptions))
        self.detail_mode.setToolTip("Choose which details future activity will record")
        self.button("History size", 645, 16, 146, 41, lambda: self.options(HistoryLimit))
        self.button("×", 802, 16, 44, 41, self.close, name="Close activity")
        self.query = QLineEdit(self)
        self.query.setAccessibleName("Search activity")
        self.query.setPlaceholderText("Search by app, action, status, time or request number")
        self.query.setClearButtonEnabled(True)
        self.query.setGeometry(24, 75, 544, 42)
        self.paused_label = self.label("Filters paused", 449, 76, 113, 40, PURPLE, 13, True)
        self.latest = self.button("Latest session", 580, 75, 154, 42, self.reset_page)
        self.latest.setCheckable(True)
        self.reset = self.button("Reset", 744, 75, 102, 42, self.clear_filters)
        self.filters = {}
        x = 24
        for key, width in (
            ("All", 64),
            ("Requests", 112),
            ("Actions", 102),
            ("Sessions", 110),
            ("Issues", 91),
            ("Verified", 111),
        ):
            self.filters[key] = self.button(key, x, 131, width, 34, lambda k=key: self.choose(k))
            self.filters[key].setCheckable(True)
            x += width + 8
        self.trace_button = self.button("Trace request", 674, 131, 172, 34, self.request)
        self.table = QListWidget(self)
        self.table.setGeometry(24, 183, 507, 350)
        self.table.setStyleSheet(
            "QListWidget{background:#212334;border:0;border-radius:16px;padding:6px;}"
            "QListWidget::item{padding:0;}"
        )
        self.table.setUniformItemSizes(True)
        self.table.setMouseTracking(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.delegate = EventRow(self)
        self.table.setItemDelegate(self.delegate)
        self.table.currentRowChanged.connect(self.selection)
        self.table.itemActivated.connect(lambda *_: self.request())
        self.empty = self.label("", 44, 295, 463, 110, DIM, 15)
        self.empty.setAlignment(CENTER)
        self.body = QPlainTextEdit(self)
        self.body.setAccessibleName("Event details")
        self.body.setReadOnly(True)
        self.body.setGeometry(556, 257, 279, 264)
        self.body.setStyleSheet(
            "QPlainTextEdit{background:#212334;border:none;padding:7px;font-size:14px;}"
            "QPlainTextEdit:focus{border:1px solid #575474;}"
        )
        self.newer = self.button("Newer", 24, 552, 83, 37, lambda: self.move_page(-1))
        self.older = self.button("Older", 115, 552, 83, 37, lambda: self.move_page(1))
        self.footer = self.label("", 211, 547, 474, 46, DIM, 13)
        self.clear_button = self.button("Clear history", 692, 552, 154, 37, self.ask_clear)
        self.warning = self.label("", 25, 544, 481, 50, CORAL, 14, True)
        self.confirm = self.button("Confirm clear", 515, 552, 166, 37, self.clear_history)
        self.cancel = self.button("Cancel", 692, 552, 154, 37, self.cancel_clear)
        tint(self.confirm, CORAL, PANEL)
        self.query.textChanged.connect(self.reset_page)
        self.reload(False)
        self.table.setFocus()

    def options(self, panel):
        self.cancel_clear()
        self.bar.extra(panel(self.bar), self)

    def current(self):
        index = self.table.currentRow()
        if 0 <= index < len(self.visible_rows):
            return self.visible_rows[index]

    def app_icon(self, p, name, x, y, size):
        if name == "TentaPilot":
            self.logo(p, x, y, size)
            return
        # Resolve only locally installed, known programs. Never interpret journal
        # text as a path, request favicons or launch an application.
        if name not in self.icons:
            self.icons[name] = None
            try:
                from .local import program

                path = program(name.casefold()) if name else None
                if path and path.is_file():
                    icon = self.icon_provider.icon(QFileInfo(str(path)))
                    if not icon.isNull():
                        self.icons[name] = icon.pixmap(48, 48)
            except (OSError, RuntimeError, ValueError):
                pass
        icon = self.icons[name]
        if icon and not icon.isNull():
            p.drawPixmap(x, y, size, size, icon)
        else:
            tile(p, x, y, size, size, 10, "#484262")
            text(p, name[:1], x, y, size, size, 16, PAPER, True, CENTER)

    def content(self, p):
        self.logo(p, 23, 16, 40)
        tile(p, 545, 183, 301, 350, 17, CARD)
        row = self.current()
        if not row:
            text(p, "Select an event to see details.", 550, 300, 291, 100, 15, DIM, False, CENTER)
            return
        name = app_name(row)
        self.app_icon(p, name, 565, 202, 34)
        text(p, name, 612, 193, 214, 30, 17, PAPER, True)
        label = ref(row)
        if self.trace:
            step = self.PAGE * self.page + self.table.currentRow() + 1
            label += f"    ·    Step {step:,} of {self.total:,}"
        text(p, label, 612, 222, 220, 22, 13, PURPLE, True)
        tile(p, 565, 251, 260, 1, 0, LINE)

    def selection(self, *_):
        row = self.current()
        self.trace_button.setEnabled(bool(self.trace or row and row["Turn"]))
        self.body.setVisible(bool(row))
        description = ""
        if row:
            metadata = [row["Status"], elapsed(row)]
            if row.get("Verified") and row["Status"] != "Verified":
                metadata.append("Verified")
            lines = [row["Title"], "   ·   ".join(filter(None, metadata)), timestamp(row)]
            counts = []
            if row.get("Fields"):
                counts.append(f"Fields verified  {row['Fields']}")
            if row.get("Controls"):
                counts.append(f"Controls  {row['Controls']}")
            if row.get("Picture"):
                counts.append("Window image used")
            if counts:
                lines.append("   ·   ".join(counts))
            detail = self.log.visible_text(row)
            lines.extend(["", detail or explain(row)])
            description = "\n".join(lines)
        if description != self.body.toPlainText():
            self.body.setPlainText(description)
        self.update()

    def position(self):
        row = self.current()
        return self.page, row["Sequence"] if row else None, self.table.verticalScrollBar().value()

    def request(self):
        self.confirming = None
        if self.trace:
            self.trace = None
            self.reload(False, self.saved)
            self.saved = None
        elif (row := self.current()) and row["Turn"]:
            self.saved = self.position()
            self.trace = row["Session"], row["Turn"]
            self.page = 0
            self.reload(False, (0, row["Sequence"], None))
        self.table.setFocus()

    def choose(self, key):
        self.choice = key
        self.reset_page()

    def clear_filters(self):
        self.trace = self.saved = None
        self.latest.setChecked(False)
        self.query.blockSignals(True)
        self.query.clear()
        self.query.blockSignals(False)
        self.choose("All")

    def move_page(self, d):
        self.page = max(0, self.page + d)
        self.reload(False)

    def reset_page(self, *_):
        self.confirming = None
        self.page = 0
        self.reload(False)

    def ask_clear(self):
        # Bind consent to the whole history, including events outside the filter.
        _, rows = self.log.snapshot()
        self.confirming = (rows[0]["Sequence"] if rows else 0, len(rows))
        self.show_footer()
        self.cancel.setFocus()

    def cancel_clear(self):
        self.confirming = None
        self.show_footer()

    def clear_history(self):
        if self.confirming is None:
            return
        self.log.clear(through=self.confirming[0])
        self.body.clear()
        self.clear_filters()

    def show_footer(self):
        confirming = self.confirming is not None
        for widget in (self.warning, self.confirm, self.cancel):
            widget.setVisible(confirming)
        for widget in (self.footer, self.newer, self.older, self.clear_button):
            widget.setVisible(not confirming)
        if confirming:
            n = self.confirming[1]
            target = "all saved events" if self.log.error else "1 event" if n == 1 else f"all {n:,} events"
            self.warning.setText(
                f"Delete {target} across all sessions?\nThis can’t be undone. New activity and usage records stay."
            )
            return
        self.clear_button.setEnabled(bool(self.count or self.log.error) and not self.log.clearing)
        start = self.PAGE * self.page
        amount = (
            f"{start + 1:,}–{start + len(self.visible_rows):,} of {self.total:,}"
            if self.total
            else "0 events"
        )
        note = {
            "actions": "Actions and outcomes only",
            "masked": "Masked details encrypted locally",
            "test": "Test text encrypted locally",
        }[self.log.mode]
        self.footer.setStyleSheet(
            "font-size:13px;color:" + (CORAL if self.log.error or self.log.missed else DIM)
        )
        self.footer.setText(
            "History storage error. Some events may remain on disk or in memory only."
            if self.log.error
            else "Clearing saved history…"
            if self.log.clearing
            else "Some activity could not be recorded."
            if self.log.missed
            else f"{amount}    ·    {note}"
        )

    def matches(self, rows):
        if self.trace:
            return [r for r in reversed(rows) if (r["Session"], r["Turn"]) == self.trace]
        if self.latest.isChecked() and rows:
            rows = [r for r in rows if r["Session"] == rows[0]["Session"]]
        if self.choice in ("Requests", "Actions", "Sessions"):
            rows = [r for r in rows if r["Kind"] == self.choice[:-1]]
        elif self.choice in ("Issues", "Verified"):
            key = "Problem" if self.choice == "Issues" else "Verified"
            rows = [r for r in rows if r.get(key)]
        query = self.query.text().strip().casefold()
        if query:
            temporal = (
                ":" in query
                or query.endswith((" ms", " s"))
                or query[:3]
                in ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
            )
            rows = [
                r
                for r in rows
                if query in f"{app_name(r)} {r['Kind']} {r['Title']} {r['Status']} {ref(r)}".casefold()
                or temporal
                and query in f"{timestamp(r)} {elapsed(r)}".casefold()
            ]
        return rows

    def reload(self, preserve=True, position=None):
        self.stamp, data = self.log.snapshot()
        self.count = len(data)
        if position is None:
            position = self.position() if preserve else (self.page, None, 0)
        page, sequence, scroll = position
        rows = self.matches(data)
        self.total = len(rows)
        if self.trace:
            session, turn = self.trace
            self.info.setText(f"Tracing S{session} · R{turn}   ·   First to last")
        else:
            self.info.setText(f"{self.count:,} of {self.log.limit:,} events on this PC")
        mode = self.log.mode
        self.detail_mode.setText(
            {"actions": "Log detail", "masked": "Masked data · On", "test": "Test log · On"}[mode]
        )
        self.detail_mode.setAccessibleName(
            "Log detail" if mode == "actions" else "Log detail, " + self.detail_mode.text()
        )
        tint(self.detail_mode, HOVER, PURPLE if self.log.test else CYAN if self.log.masked else PAPER)
        self.paused_label.setVisible(bool(self.trace))
        self.query.setFixedWidth(413 if self.trace else 544)
        for widget in (self.query, self.latest, self.reset, *self.filters.values()):
            widget.setEnabled(not self.trace)
        for key, button in self.filters.items():
            selected = key == self.choice and not self.trace
            button.setChecked(bool(selected))
            tint(
                button, CYAN if selected else CARD, PANEL if selected else CORAL if key == "Issues" else PAPER
            )
        tint(
            self.latest,
            PURPLE if self.latest.isChecked() and not self.trace else CARD,
            PANEL if self.latest.isChecked() and not self.trace else PAPER,
        )
        self.trace_button.setText("Exit trace" if self.trace else "Trace request")
        self.trace_button.setAccessibleName(self.trace_button.text())
        tint(self.trace_button, PURPLE if self.trace else HOVER, PANEL if self.trace else PAPER)
        self.table.setAccessibleName(
            "Request events, first to last" if self.trace else "Activity, newest first"
        )
        self.newer.setText("Previous" if self.trace else "Newer")
        self.older.setText("Next" if self.trace else "Older")
        for button in (self.newer, self.older):
            button.setAccessibleName(button.text())

        selected = None
        if sequence is not None:
            selected = next((i for i, r in enumerate(rows) if r["Sequence"] == sequence), None)
        if selected is not None:
            page, index = divmod(selected, self.PAGE)
            if preserve and scroll is not None and (scroll or index >= 6):
                scroll += index - self.table.currentRow()
        else:
            index, scroll = 0, 0
        self.page = min(page, max(0, (len(rows) - 1) // self.PAGE))
        start = self.page * self.PAGE
        self.older.setEnabled(start + self.PAGE < len(rows))
        self.newer.setEnabled(start > 0)
        self.table.blockSignals(True)
        try:
            self.table.clear()
            self.visible_rows = rows[start : start + self.PAGE]
            for row in self.visible_rows:
                # Keep sealed data and test text out of the item model.
                self.table.addItem(
                    QListWidgetItem(
                        f"{timestamp(row)}  {ref(row)}  {app_name(row)}  {row['Title']}  {row['Status']}"
                    )
                )
            if rows:
                self.table.setCurrentRow(index)
                if scroll is None:
                    self.table.scrollToItem(
                        self.table.currentItem(), QAbstractItemView.ScrollHint.PositionAtCenter
                    )
                else:
                    self.table.verticalScrollBar().setValue(max(0, scroll))
        finally:
            self.table.blockSignals(False)
        self.empty.setText(
            "This request has left history.\nUse Exit trace to see current activity."
            if self.trace
            else "No matching events\nUse Reset to show all activity."
            if data
            else "No activity yet\nYour next session will appear here."
        )
        self.empty.setVisible(not rows)
        self.show_footer()
        self.selection()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if self.confirming is not None:
                self.cancel_clear()
                return
            if self.trace:
                self.request()
                return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        if isinstance(self.bar.dialog, (LogOptions, HistoryLimit)):
            self.bar.dialog.close()
        self.body.clear()
        self.visible_rows = []
        super().closeEvent(event)
