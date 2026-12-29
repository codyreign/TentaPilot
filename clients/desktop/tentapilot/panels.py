"""Usage, log filters, choices and opt-in setup. No private values in window titles."""

import os
import re
import winreg
from PySide6.QtCore import QUrl, Qt, QTimer
from datetime import datetime
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QComboBox, QLineEdit, QPlainTextEdit, QListWidget, QListWidgetItem
from . import STATE, VERSION
from .surfaces import (
    Settings,
    Surface,
    text,
    tile,
    tint,
    PANEL,
    PAPER,
    DIM,
    CARD,
    PURPLE,
    CYAN,
    CORAL,
    CENTER,
)
from .storage import store, load
from .activity import Activity as Activity, LogOptions as LogOptions
from . import chrome


class ControlCenter(Surface):
    def __init__(self, bar):
        from freefall.live.workflow import ACCESS, FULL_ACCESS, OBSERVE_ACCESS

        super().__init__("TentaPilot · Control Center", 790, 644)
        self.bar = bar
        self.s = bar.s
        self.keys = list(ACCESS)
        self.allow = set(self.s.access)
        self.all = FULL_ACCESS
        self.view = OBSERVE_ACCESS
        self.label("Control Center", 77, 12, 302, 48, PAPER, 24, True)
        self.button("Settings", 600, 16, 102, 40, lambda: bar.show_panel(Settings(bar)))
        self.button("×", 714, 16, 47, 40, self.close, name="Close Control Center")
        self.full = self.button("Full control", 24, 77, 137, 40, lambda: self.preset(self.all))
        self.observe = self.button("Read only", 171, 77, 128, 40, lambda: self.preset(self.view))
        self.mode = self.label("", 318, 76, 430, 42, PURPLE, 14, True)
        self.switches = {}
        for i, (name, (title, help_text)) in enumerate(ACCESS.items()):
            x, y = 24 + 378 * (i % 2), 135 + 64 * (i // 2)
            self.label(title, x + 15, y + 5, 250, 24, PAPER, 15, True)
            self.label(help_text, x + 15, y + 28, 268, 22, DIM, 13)
            self.switches[name] = self.button(
                "", x + 284, y + 10, 66, 36, lambda k=name: self.flip(k), name=title
            )
            self.switches[name].setToolTip(help_text)
        self.label(
            "These switches limit tools. Clicks and keys can still change apps or send messages. "
            "Choose Read only to prevent input. Windows protections stay on.",
            28,
            523,
            730,
            51,
            DIM,
            14,
        )
        self.notice = self.label("", 28, 578, 460, 50, PURPLE, 13)
        self.button("Cancel", 500, 582, 102, 41, self.close)
        self.apply = self.button("Save controls", 612, 582, 152, 41, self.save)
        tint(self.apply, "#503e8b", PAPER)
        self.sync()

    def content(self, p):
        self.logo(p, 25, 15, 42)
        for i in range(len(self.keys)):
            tile(p, 24 + 378 * (i % 2), 135 + 64 * (i // 2), 363, 56, 13, CARD)

    def flip(self, key):
        self.allow.symmetric_difference_update({key})
        if key == "inspect" and key not in self.allow:
            self.allow.difference_update(("images", "interact", "edit", "send"))
        if key in ("edit", "interact") and key not in self.allow:
            self.allow.discard("send")
        if key in ("images", "interact", "edit") and key in self.allow:
            self.allow.add("inspect")
        if key == "send" and key in self.allow:
            self.allow.update(("inspect", "interact", "edit"))
        self.sync()

    def preset(self, access):
        self.allow = set(access)
        self.sync()

    def sync(self):
        enabled = not self.s.busy
        for key, button in self.switches.items():
            on = key in self.allow
            button.setText("On" if on else "Off")
            button.setAccessibleDescription("On" if on else "Off")
            button.setEnabled(enabled)
            tint(button, "#33475a" if on else "#30334a", CYAN if on else DIM)
        for button, group in ((self.full, self.all), (self.observe, self.view)):
            button.setEnabled(enabled)
            tint(button, "#503e8b" if self.allow == group else CARD)
        label = (
            "Full control" if self.allow == self.all else "Read only" if self.allow == self.view else "Custom"
        )
        self.mode.setText(f"{label}   ·   {len(self.allow)} of {len(self.keys)} enabled")
        self.apply.setEnabled(enabled and self.allow != self.s.access)
        self.notice.setText(
            "Stop listening to change controls."
            if not enabled
            else "Windows actions are off in Settings."
            if not self.s.options["actions"]
            else "Approval is on. Changes take effect after saving."
            if self.s.options["approval"]
            else "Hands-free mode. Changes take effect after saving."
        )

    def save(self):
        try:
            if self.s.set_access(self.allow):
                self.bar.show_panel(Settings(self.bar))
            else:
                self.sync()
        except OSError:
            self.notice.setText("Could not save controls. Your previous settings still apply.")


class MemoryPanel(Surface):
    def __init__(self, bar, library):
        super().__init__("TentaPilot · Memory", 778, 528)
        self.bar = bar
        self.library = library
        self.rows = self.matches = ()
        self.selected = None
        self.confirming = None
        self.label("Memory", 78, 12, 200, 44, PAPER, 24, True)
        self.access = "memory" in bar.s.access
        self.online_access = {"inspect", "memory", "web"} <= bar.s.access
        self.label(
            "Local learning. Research can visit public help and code sites. Your AI may see notes and hints."
            if self.access
            else "Voice access is off in Control Center. You can still review and delete notes.",
            26,
            65,
            722,
            24,
            DIM,
            14,
        )
        self.controls = self.button("Learn controls", 264, 16, 178, 40, self.switch_controls)
        self.controls.setToolTip("Learn local control graphs and verified outcomes for apps and sites you use with TentaPilot.")
        self.public = self.button("Web research", 505, 105, 163, 42, self.switch_public)
        self.public.setToolTip("After repeated misses, look for public references. The publisher sees your IP and requested pages. Click to change.")
        self.toggle = self.button("Memory on", 451, 16, 134, 40, self.switch)
        self.button("Settings", 594, 16, 109, 40, lambda: bar.show_panel(Settings(bar)))
        self.button("×", 712, 16, 42, 40, self.close, name="Close memory")
        self.search = QLineEdit(self)
        self.search.setGeometry(24, 105, 281, 42)
        self.search.setPlaceholderText("Search topics, details or apps")
        self.search.setAccessibleName("Search memories")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        self.filter_by = QComboBox(self)
        self.filter_by.addItems(["All memories", "Preferences", "Terms", "Facts", "Controls", "Apps and sites"])
        self.installed = None
        self.inventory = QTimer(self)
        self.inventory.setInterval(90)
        self.inventory.timeout.connect(self.inventory_ready)
        if "apps" in bar.s.access and getattr(getattr(bar, "dispatch", None), "catalog", None):
            self.filter_by.addItem("Installed apps")
        self.filter_by.setGeometry(315, 105, 180, 42)
        self.filter_by.setAccessibleName("Memory category")
        self.filter_by.currentIndexChanged.connect(self.filter)
        self.button("Refresh", 678, 105, 76, 42, self.reload)
        self.list = QListWidget(self)
        self.list.setAccessibleName("Saved memories")
        self.list.setGeometry(24, 165, 291, 285)
        self.list.setStyleSheet(
            "QListWidget::item{padding:10px 8px;border-radius:7px;} QListWidget::item:selected{background:#433867;color:white;}"
        )
        self.list.currentRowChanged.connect(self.choose)
        self.category = self.label("", 352, 180, 377, 25, PURPLE, 13, True)
        self.heading = self.label("", 352, 207, 379, 59, PAPER, 18, True)
        self.body = self.label("", 352, 265, 378, 115, PAPER, 14)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.graph = QPlainTextEdit(self)
        self.graph.setAccessibleName("Control graph, experience and research")
        self.graph.setReadOnly(True)
        self.graph.setGeometry(348, 247, 388, 135)
        self.graph.hide()
        self.when = self.label("", 352, 391, 207, 42, DIM, 13)
        self.remove = self.button("Delete memory", 574, 392, 157, 39, lambda: self.confirm(False))
        tint(self.remove, "#402939", CORAL)
        self.info = self.label("", 26, 464, 517, 41, DIM, 13)
        self.wipe = self.button("Clear all memories…", 563, 466, 190, 40, lambda: self.confirm(True))
        self.wipe.setToolTip("Review before deleting all saved memories")
        self.phrase = QLineEdit(self)
        self.phrase.setAccessibleName("Type DELETE ALL to confirm")
        self.phrase.setPlaceholderText("Type DELETE ALL")
        self.phrase.setGeometry(351, 336, 380, 40)
        self.cancel = self.button("Cancel", 352, 391, 126, 41, self.cancel_delete)
        self.commit = self.button("Delete", 490, 391, 241, 41, self.delete)
        tint(self.commit, "#682d48", PAPER)
        self.phrase.textChanged.connect(self.check_phrase)
        self.reload()
        self.search.setFocus()

    def content(self, p):
        self.logo(p, 25, 15, 42)
        tile(p, 330, 165, 424, 285, 18, CARD)

    def inventory_ready(self):
        catalog = self.bar.dispatch.catalog
        self.attempts -= 1
        entries = catalog.display_names() if "apps" in self.bar.s.access else ()
        if entries is None and self.attempts > 0:
            return
        self.inventory.stop()
        self.installed = tuple(dict(kind="installed", topic=name, app=name, detail="", updated=0)
                               for name in entries or ())
        if self.filter_by.currentIndex() == 6:
            self.filter()

    def reload(self, message=""):
        self.inventory.stop()
        self.installed = None
        self.confirming = None
        self.ready = False
        self.learning = self.research = False
        try:
            self.revision, self.enabled, self.rows = self.library.gallery()
            self.learning = self.library.controls_enabled()
            self.research = self.library.public_enabled()
            self.ready = True
        except Exception:
            self.enabled = False
            self.rows = ()
            message = "Could not open memory. Refresh to try again."
        self.toggle.setText(
            ("Memory on" if self.enabled else "Memory paused") if self.access else "Access off"
        )
        self.toggle.setToolTip("Pause saving and recall" if self.enabled else "Resume saving and recall")
        active = self.enabled and self.access
        self.controls.setText("App learning on" if self.learning else "App learning off")
        self.public.setText("Research on" if self.research else "Research off")
        for button in (self.public, self.controls, self.toggle):
            button.setAccessibleName(button.text())
        live = active and self.online_access and self.learning and self.research
        tint(self.public, "#27394a" if live else CARD, CYAN if live else DIM)
        tint(self.controls, "#27394a" if self.learning and active else CARD, CYAN if self.learning and active else DIM)
        tint(self.toggle, "#27394a" if active else CARD, CYAN if active else DIM)
        self.filter()
        if message:
            self.info.setText(message)

    def filter(self, *_):
        from freefall.live.recall import rank

        kind = ("", "preference", "term", "fact", "control", "application", "installed")[self.filter_by.currentIndex()]
        if kind == "installed":
            if self.installed is None and not self.inventory.isActive() and "apps" in self.bar.s.access:
                session = self.bar.s
                self.bar.dispatch.catalog.warm(lambda: "apps" in session.access)
                self.attempts = 45
                self.inventory.start()
                self.inventory_ready()
                if self.installed is not None:
                    return
            pool = self.installed or ()
        else:
            pool = [r for r in self.rows if not kind or r["kind"] == kind]
        self.matches = rank(pool, self.search.text().strip(), local=True)
        self.list.blockSignals(True)
        self.list.clear()
        for row in self.matches:
            item = QListWidgetItem(row["topic"])
            item.setToolTip(row["topic"])
            self.list.addItem(item)
        index = 0 if self.matches else -1
        self.list.setCurrentRow(index)
        self.list.blockSignals(False)
        self.choose(index)
        if kind == "installed":
            self.info.setText(f"{len(self.matches)} matching apps   ·   From Windows, never saved as memories.")
            return
        self.info.setText(
            f"{len(self.matches)} of {len(self.rows)} memories   ·   Activity and saved projects are separate."
        )

    def choose(self, index):
        self.confirming = None
        self.phrase.clear()
        self.cancel.hide()
        self.phrase.hide()
        self.commit.hide()
        for obj in (self.search, self.filter_by, self.list, self.toggle):
            obj.setEnabled(self.ready)
        self.toggle.setEnabled(self.ready and self.access)
        self.controls.setEnabled(self.ready and self.access and self.enabled)
        self.public.setEnabled(self.ready and (self.research or self.online_access and self.learning and self.enabled))
        self.graph.hide()
        self.graph.clear()
        self.heading.setGeometry(352, 207, 379, 59)
        self.body.show()
        self.selected = row = self.matches[index] if 0 <= index < len(self.matches) else None
        self.when.setVisible(bool(row))
        self.remove.setVisible(bool(row))
        self.wipe.setEnabled(bool(self.rows))
        self.body.setGeometry(352, 265, 378, 115)
        if self.filter_by.currentIndex() == 6:
            self.selected = None
            self.wipe.setEnabled(False)
            self.remove.hide()
            self.when.hide()
            self.category.setText("WINDOWS APP CATALOG")
            self.heading.setText(row["topic"] if row else "Reading app names…" if self.installed is None else "No matches")
            self.heading.setToolTip(row["topic"] if row else "")
            self.body.setText("Windows provides this entry. After you use the app with TentaPilot, "
                              "look under Apps and sites for learned controls and outcomes."
                              if row else "Refresh to scan again or try a different search.")
            return
        if not row:
            self.category.setText("MEMORY")
            self.heading.setText("No matches" if self.rows else "No memories yet")
            self.body.setText(
                "Try another search or category."
                if self.rows
                else "Teach TentaPilot a preference while listening. Try “I prefer short answers.”"
            )
            return
        self.heading.setText(row["topic"])
        self.category.setText(row["kind"].upper() + "   ·   " + row.get("app", "All apps"))
        self.body.setText(row["detail"])
        if row["kind"] == "application":
            from freefall.live.learning import describe
            self.heading.setGeometry(352, 205, 379, 37)
            self.heading.setToolTip(row["topic"])
            self.body.hide()
            self.graph.setPlainText(describe(row))
            self.graph.show()
        else:
            self.heading.setToolTip("")
        self.when.setText(
            ("Observed locally\n" if row["kind"] in ("control", "application") else "Learned by voice\n")
            + datetime.fromtimestamp(row["updated"] / 1e9).strftime("%b %d, %Y  ·  %H:%M")
        )

    def switch_public(self):
        if self.research:
            self.change(public=False)
        elif self.online_access and self.learning and self.enabled and not self.confirming:
            self.confirm(False, research=True)

    def switch_controls(self):
        if self.access and self.enabled and not self.confirming:
            self.change(controls=not self.learning)

    def switch(self):
        self.change(enabled=not self.enabled)

    def change(self, **options):
        try:
            if options.get("clear") or options.get("remove"):
                options["expected_apps"] = {r["id"]: r["updated"] for r in self.rows if r["kind"] == "application"}
            changed = self.library.change(self.revision, **options)
            message = "Changes apply to future requests. Current conversations may retain context."
            if not changed:
                message = "Memory changed. Review the refreshed list before trying again."
        except Exception:
            message = "Could not save that change. Nothing else was requested."
        self.reload(message)

    def confirm(self, all_rows, research=False):
        if not research and (not self.rows or not all_rows and not self.selected):
            return
        self.confirming = "research" if research else "all" if all_rows else self.selected["id"]
        self.graph.hide()
        self.heading.setGeometry(352, 207, 379, 59)
        self.heading.setToolTip("")
        self.body.show()
        for obj in (self.search, self.filter_by, self.list, self.toggle, self.controls, self.public, self.wipe):
            obj.setEnabled(False)
        self.remove.hide()
        self.when.hide()
        self.cancel.show()
        self.commit.show()
        if research:
            self.category.setText("OPTIONAL WEB ACCESS")
            self.heading.setText("Look up public guides after repeated misses?")
            self.body.setGeometry(352, 263, 378, 116)
            self.body.setText("TentaPilot can visit the site, app publisher and linked public code hosts. "
                              "They see your IP and requested pages. Voice, screen content and browser cookies stay out of these requests.")
            self.commit.setText("Enable research")
            tint(self.commit, "#27394a", CYAN)
            self.commit.setEnabled(True)
            self.cancel.setFocus()
            return
        tint(self.commit, "#682d48", PAPER)
        self.category.setText("PERMANENT DELETION")
        self.heading.setText(
            f"Delete all {len(self.rows)} saved memories?" if all_rows else self.selected["topic"]
        )
        self.body.setGeometry(352, 264, 378, 69 if all_rows else 111)
        self.body.setText(
            "This includes memories hidden by filters. It cannot be undone. Type DELETE ALL to continue."
            if all_rows
            else "Delete this memory permanently? Other memories, project progress and activity history will be kept."
        )
        self.commit.setText("Delete all memories" if all_rows else "Delete this memory")
        self.phrase.clear()
        self.phrase.setVisible(all_rows)
        self.check_phrase()
        (self.phrase if all_rows else self.cancel).setFocus()

    def check_phrase(self, *_):
        self.commit.setEnabled(
            self.confirming is not None and (self.confirming != "all" or self.phrase.text() == "DELETE ALL")
        )

    def cancel_delete(self):
        self.choose(self.list.currentRow())

    def delete(self):
        if self.confirming == "research":
            if self.online_access and self.learning and self.enabled:
                self.change(public=True)
        elif self.confirming == "all":
            if self.phrase.text() == "DELETE ALL":
                self.change(clear=True)
        elif self.confirming and self.selected and self.confirming == self.selected["id"]:
            self.change(remove=self.confirming)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.confirming:
            self.cancel_delete()
            return
        super().keyPressEvent(event)


class About(Surface):
    def __init__(self, profile):
        super().__init__("About TentaPilot", 456, 393, 28)
        self.button("×", 394, 14, 42, 40, self.close, name="Close About")
        self.label(
            "We build desktop apps and business software that automate everyday work.", 44, 263, 365, 44, DIM
        )
        if re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,38}", profile):
            self.button(
                "GitHub",
                25,
                325,
                406,
                44,
                lambda: QDesktopServices.openUrl(QUrl("https://github.com/" + profile)),
            )
        else:
            self.label("TentaPilot contributors   ·   MIT", 72, 327, 350, 38, DIM)

    def content(self, p):
        self.logo(p, 180, 17, 96)
        text(p, "TentaPilot", 18, 113, 420, 43, 32, PAPER, True, CENTER)
        text(p, "Windows   ·   Version " + VERSION + "   ·   MIT", 18, 157, 420, 26, 14, PURPLE, True, CENTER)
        tile(p, 25, 199, 406, 112, 18, CARD)
        text(p, "Vectoration", 44, 210, 355, 31, 19, PAPER, True)
        text(p, "Independent software studio", 44, 241, 365, 22, 14, CYAN, True)


class Review(Surface):
    def __init__(self, title, description, callback):
        super().__init__("TentaPilot · Review", 462, 300)
        self.cb = callback
        self.label(title, 24, 16, 410, 42, PAPER, 19, True)
        body = QPlainTextEdit(self)
        body.setGeometry(24, 65, 414, 150)
        body.setReadOnly(True)
        body.setPlainText(description)
        self.button("Decline", 24, 234, 185, 44, self.close)
        tint(self.button("Approve", 222, 234, 215, 44, self.accept), CYAN, PANEL)

    def accept(self):
        cb, self.cb = self.cb, None
        self.close()
        if cb:
            cb(True)

    def closeEvent(self, e):
        cb, self.cb = self.cb, None
        if cb:
            cb(False)
        super().closeEvent(e)


class Provider(Surface):
    def __init__(self, bar):
        super().__init__("TentaPilot · Model and API access", 466, 397)
        self.bar = bar
        self.label("Model and API access", 25, 16, 356, 42, PAPER, 20, True)
        self.button("×", 399, 18, 40, 36, self.close)
        self.description = self.label(
            "",
            25,
            68,
            411,
            58,
            DIM,
        )
        self.choice = QComboBox(self)
        self.choice.setAccessibleName("API access")
        choices = ("Linked OpenAI project", "OpenAI") if bar.s.project else ("OpenAI", "Claude", "Gemini")
        for name in choices:
            self.choice.addItem("OpenAI · Personal API key" if name == "OpenAI" else name, name)
        self.choice.setGeometry(25, 135, 415, 42)
        self.model = QLineEdit(self)
        self.model.setGeometry(25, 187, 415, 42)
        self.model.setAccessibleName("Model")
        self.key = QLineEdit(self)
        self.key.setGeometry(25, 239, 415, 42)
        self.key.setPlaceholderText("API key")
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setMaxLength(512)
        self.key.setAccessibleName("API key")
        self.replace = self.button("Set up or replace linked key", 25, 239, 415, 42, self.replace_linked)
        self.message = self.label("", 26, 282, 420, 45, CORAL, 13)
        self.save_button = self.button("Save", 25, 331, 415, 42, self.save)
        tint(self.save_button, CYAN, PANEL)
        self.choice.currentTextChanged.connect(self.change)
        current = "Linked OpenAI project" if bar.s.project and not bar.s.personal else bar.s.profile[0]
        self.choice.setCurrentIndex(self.choice.findData(current))
        self.change()

    def change(self):
        from .session import REALTIME

        name = self.choice.currentData()
        self.key.clear()
        linked = name == "Linked OpenAI project"
        self.key.setVisible(not linked)
        self.replace.setVisible(linked and not self.bar.s.personal)
        self.model.setReadOnly(linked or name == "OpenAI")
        self.message.setText("")
        if linked:
            self.model.setText(REALTIME[1])
            self.description.setText("Use the saved project key and available API credits. A paid plan requires auto-reload to be off.")
            self.save_button.setText("Use linked project")
            return
        self.description.setText(
            "Windows Credential Manager stores your key. Your provider may charge for usage. "
            "Check your balance with your provider."
        )
        self.save_button.setText("Save and use this key")
        saved = load(STATE / (name + "-model.txt"))
        self.model.setText(REALTIME[1] if name == "OpenAI" else saved or (
            "claude-sonnet-5-5" if name == "Claude" else "gemini-4-hydrogen"))
        self.key.setPlaceholderText("Leave blank to keep the saved key" if saved else "API key")

    def replace_linked(self):
        if not self.bar.s.busy and self.bar.s.project and not self.bar.s.personal:
            self.close()
            self.bar.project_key()

    def save(self):
        import win32cred
        from freefall.live.desktop import valid_personal_key, PERSONAL_TARGET
        from .session import REALTIME

        name = self.choice.currentData()
        model = self.model.text()
        key = self.key.text().strip()
        self.key.clear()
        s = self.bar.s
        try:
            if s.busy:
                return
            if name == "Linked OpenAI project" and s.project:
                store(STATE / "openai-source.txt", "linked")
            else:
                if name == "OpenAI":
                    if model != REALTIME[1] or (key and not valid_personal_key(key)):
                        raise ValueError
                elif (s.project or name not in ("Claude", "Gemini")
                      or not re.fullmatch(name.lower() + "-[a-z0-9.-]{1,72}", model)
                      or "sk-" in model or "bearer" in model):
                    raise ValueError
                if key:
                    if not re.fullmatch("[a-zA-Z0-9_-]{16,512}", key):
                        raise ValueError
                    win32cred.CredWrite(dict(
                        Type=1, TargetName=PERSONAL_TARGET if name == "OpenAI" else "TentaPilot/v1/" + name,
                        UserName=name, CredentialBlob=key.encode("utf-16-le"), Persist=2), 0)
                elif not load(STATE / (name + "-model.txt")):
                    raise ValueError
                store(STATE / (name + "-model.txt"), model)
                if s.project:
                    store(STATE / "openai-source.txt", "personal")
                else:
                    store(STATE / "provider.txt", name + "\n" + model)
            s.drop()
            s.budget.clear()
            s.expires = 0
            s.refresh()
            s.notice = "Using " + name + "." if s.setup == "Saved" else "Set up your API key."
            s.standby()
            self.close()
            self.bar.update_status()
        except Exception:
            self.message.setText("Check the model, key and Windows Credential Manager.")


class Browser(Surface):
    def __init__(self, bar):
        super().__init__("TentaPilot for Chrome", 490, 417)
        self.bar = bar
        self.label("TentaPilot for Chrome", 26, 18, 352, 42, PAPER, 20, True)
        self.button("×", 425, 17, 40, 38, self.close)
        self.label(
            "Connect the extension once for direct web controls, precise editing and fewer screenshots.",
            27,
            68,
            435,
            56,
            DIM,
            15,
        )
        self.status = self.label("", 27, 128, 435, 60, CYAN, 14, True)
        self.hint = self.label(
            "For a local build, open Chrome extensions, choose Load unpacked and select the extension folder. Chrome asks you to approve installation.",
            27,
            190,
            431,
            86,
            DIM,
        )
        tint(self.button("Connect Chrome", 26, 290, 209, 43, self.connect_host), PURPLE, PANEL)
        self.button("Link only", 245, 290, 215, 43, lambda: self.connect_host(False))
        self.button("Use Windows controls", 26, 347, 209, 43, lambda: self.choose("off"))
        self.button("Done", 245, 347, 215, 43, self.close)
        self.sync()

    def sync(self):
        link = self.bar.link
        self.status.setText(
            "Connected   ·   " + (link.update or "Ready")
            if link.ready
            else "Windows controls only"
            if not link.enabled
            else "Waiting for the extension"
        )

    def choose(self, mode):
        try:
            store(STATE / "chrome-setup-v2.txt", mode)
            self.bar.link.enabled = mode in ("ready", "linked")
            self.sync()
        except OSError:
            self.status.setText("Couldn’t save your Chrome preference.")

    def connect_host(self, open_browser=True):
        if self.bar.s.busy:
            self.status.setText("Stop listening before changing Chrome setup.")
            return
        try:
            target = chrome.FOLDER / (chrome.NAME + ".json")
            if not target.is_file() or not (chrome.FOLDER / chrome.HOST).is_file():
                raise OSError
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, chrome.REGISTRY) as k:
                try:
                    previous = winreg.QueryValueEx(k, None)[0]
                except FileNotFoundError:
                    previous = None
                if previous and previous.casefold() != str(target).casefold():
                    self.status.setText("Chrome is linked to another installation.")
                    return
                if not previous:
                    winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(target))
            self.choose("linked")
            if not open_browser:
                return
            if self.bar.channel != "preview":
                QDesktopServices.openUrl(QUrl("https://chromewebstore.google.com/detail/" + self.bar.channel))
            else:
                from .local import program
                import subprocess

                browser = program("chrome")
                if browser:
                    from PySide6.QtWidgets import QApplication

                    QApplication.clipboard().setText(str(chrome.FOLDER / "extension"))
                    self.hint.setText(
                        "Path copied. Choose Load unpacked in Chrome, paste the path and select the folder."
                    )
                    subprocess.Popen([str(browser), "chrome://extensions/"])
                else:
                    os.startfile(str(chrome.FOLDER / "extension"))
        except OSError:
            self.status.setText("Couldn’t connect Chrome to this installation.")

    def closeEvent(self, e):
        if not (STATE / "chrome-setup-v2.txt").exists():
            self.choose("later")
        super().closeEvent(e)
