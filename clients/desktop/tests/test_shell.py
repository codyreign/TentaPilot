"""Run under the staged isolated interpreter. All effects use synthetic state."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if __name__ != "__main__":
    raise unittest.SkipTest("Run inside the packaged Windows runtime")

import tentapilot as tp

tp.BRAIN = Path(sys.executable).resolve().parents[1]
tp.HOME = tp.BRAIN.parent
tp.windows_paths(tp.BRAIN)

from tentapilot import session, storage, diagnostics, chrome, dispatch, editors, navigation
from tentapilot.transactions import Evidence, stable_name, self_test, incomplete_target
from freefall.live.desktop import draft_receipt


class FakeEditor:
    identity = 17
    direct = "fixture"

    def __init__(self):
        self.data = dict(subject="", recipient="", body="")
        self.writes = []
        self.lookups = []

    def current(self, identity):
        return self.identity == identity

    def read(self, k):
        return self.data[k]

    def write(self, values, replace):
        self.writes.append(values.copy())
        self.data.update(values)

    def resolve(self, key, value, suggested, early):
        assert suggested
        self.lookups.append(value)
        if value == "harborstone":
            self.data[key] = "harbor.stone@example.test"
            return "ok"
        return "miss"


class Decisions(unittest.TestCase):
    def traffic(self):
        state = SimpleNamespace(
            options={"approval": False},
            generation=4,
            valid=lambda g: g == 4,
            log=Mock(turn=6, masked=False),
            phase="hearing",
        )
        d = dispatch.Dispatcher(state, None)
        self.addCleanup(d.readers.shutdown)
        self.addCleanup(d.pool.shutdown)
        d.generation = 4
        d.request_number = 6
        d.nav = Mock()
        d.editor = Mock(evidence=None)
        d.valid = lambda: d.serial == d.permission
        d.speech = SimpleNamespace(key=(1, 2, 3), name="Editor")
        d.nav.tree.key.return_value = (41, 3)
        d.caret = (d.speech, (41, 3))
        return d

    def test_local_reads_while_speaking_are_one_use_and_bound_to_permissions(self):
        d=self.traffic()
        d.s.access={"events"}
        msg=dict(event="prepare",kind_hint="readings",target=["battery","battery","time"],token="e"*32)
        with patch.object(dispatch.win,"permitted",return_value=True),patch.object(
                dispatch.local,"info",side_effect=lambda key:"fact "+key) as read:
            d.s.options["approval"]=True
            d.submit(msg)
            self.assertFalse(d.warm_facts)
            d.s.options["approval"]=False
            d.submit(msg)
            d.submit(msg)
            self.assertEqual(set(d.warm_facts),{"battery"})
            d.warm_facts["battery"][-1].result(1)
            self.assertEqual(d.read_fact(dict(value="battery")),"fact battery")
            self.assertEqual(read.call_count,1)
            d.read_fact(dict(value="battery"))
            self.assertEqual(read.call_count,2)
            d.submit(msg)
            d.warm_facts["battery"][-1].result(1)
            d.hearing+=1
            d.read_fact(dict(value="battery"))
            self.assertEqual(read.call_count,4)
            d.s.access.clear()
            d.submit(msg)
            self.assertFalse(d.warm_facts)

    def test_durable_progress_roundtrip_omits_payload_and_does_not_mint_authority(self):
        from tentapilot import storage
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            record=storage.action_store(folder)
            record.issue(SimpleNamespace(turn=3),"private-request","write",2)
            raw=(folder/"action-progress-v1.dat").read_bytes()
            self.assertNotIn(b"private-request",raw)
            restored=storage.action_store(folder)
            self.assertIn("uncertain",restored.prior)
            self.assertIn("2 later",restored.prior)
            self.assertIsNone(restored.ticket)

    def test_inventory_preview_exposes_only_the_directory_and_obeys_revocation(self):
        import base64
        d=self.traffic()
        request=dict(event="prepare",kind_hint="inventory",target="desktop/Sample",token="a"*32)
        with TemporaryDirectory() as tmp, patch.object(dispatch.win,"permitted",return_value=True), \
                patch.object(dispatch.local,"folder",return_value=Path(tmp)):
            directory=Path(tmp)/"Sample"
            directory.mkdir()
            (directory/"private.txt").write_text("unrelated")
            d.s.access=set()
            d.submit(request)
            self.assertIsNone(d.preview_read)
            d.s.access={"read"}
            d.s.options["approval"]=True
            d.submit(request)
            self.assertIsNone(d.preview_read)
            d.s.options["approval"]=False
            d.submit(request)
            result=d.results.get(timeout=2)
            self.assertEqual(result.lines,("inventory "+"a"*32+" "+
                              base64.b64encode(b"desktop/Sample").decode("ascii"),))
            d.revoke()
            self.assertIsNone(d.preview_read)

    def test_capability_selection_groups_moves_and_never_an_edit(self):
        from tentapilot import rendered
        doc = Mock()
        doc.read.return_value = (2, 14)
        with patch.object(rendered,"chords",return_value=True) as moves:
            self.assertEqual(rendered.Document.select(doc,-1,14,lambda:True),(2,14))
            self.assertEqual(moves.call_args.args[0],[(17,35),(36,),(16,35)])
            self.assertEqual(rendered.Document.select(doc,2,14,lambda:True),(2,14))
            self.assertEqual(moves.call_args.args[0],[(17,36),(40,),(36,),(16,35)])
            self.assertFalse(rendered.Document.select(doc,15,14,lambda:True))
            self.assertEqual(moves.call_count,2)
        with patch.object(rendered,"deliver") as send:
            self.assertFalse(rendered.chords([(17,36),(17,66)],lambda:True))
            self.assertFalse(rendered.chords([(17,86)],lambda:True))
            send.assert_not_called()

    def test_capability_status_and_write_stop(self):
        from tentapilot import rendered
        self.assertEqual(rendered.counts("2 of 17 words"), (2, 17))
        self.assertEqual(rendered.counts("0 words"), (0, 0))
        for caption in ("4 of 3 words", "8 pages", "selection", ""):
            self.assertIsNone(rendered.counts(caption))
        self.assertGreater(rendered.point_size(18,"larger"),18)
        doc = Mock()
        doc.read.return_value = (0, 0)
        doc.current.side_effect = (True,False)
        with patch.object(rendered,"deliver",side_effect=lambda events,valid:valid()) as keyboard:
            self.assertFalse(rendered.Document.write(doc,"Test content over sixteen letters",lambda:True))
            self.assertEqual(keyboard.call_count,2)
            doc.read.return_value = (0,1)
            self.assertFalse(rendered.Document.write(doc,"Preserve",lambda:True))
            self.assertEqual(keyboard.call_count,2)

    def test_rendered_font_verification_does_not_trust_an_editable_combo(self):
        from tentapilot import rendered
        def names(dc, name, visit):
            visit(Mock(lfFaceName="Family One"))
        with patch.object(rendered.win.gui,"EnumFontFamilies",side_effect=names) as enum:
            self.assertTrue(rendered.known_families([dict(size=12)]))
            enum.assert_not_called()
            self.assertTrue(rendered.known_families([dict(font="FAMILY ONE")]))
            self.assertFalse(rendered.known_families([dict(font="Family One"),dict(font="Family Two")]))

    def test_capability_after_write_allows_only_same_page_identity(self):
        from tentapilot import rendered, platform_win as win
        d = self.traffic()
        w = win.Window(10,20,30,"editor","New")
        changed = win.Window(10,20,30,"editor","New *")
        page = Mock(window=w, key=(7,))
        page.read.return_value = (0, 25)
        observed = Mock(key=(8,))
        observed.read.return_value = (0, 25)
        with patch.object(win,"front",return_value=changed), patch.object(win.Window,"current",return_value=True), \
                patch.object(rendered.Document,"detect",return_value=observed):
            self.assertFalse(d.after_rendered_write(page))
            observed.key = page.key
            observed.read.return_value = (0, 27)
            self.assertFalse(d.after_rendered_write(page))
            observed.read.return_value = (0, 25)
            self.assertTrue(d.after_rendered_write(page))
            self.assertEqual(d.activated,changed)
            page.window = win.Window(10,20,31,"editor","New")
            self.assertFalse(d.after_rendered_write(page))

    def test_capability_style_choices_belong_to_one_page_probe(self):
        from tentapilot import rendered
        d = self.traffic()
        w = d.speech
        page = Mock(key=d.caret[1],controls={"style:chapter 2":True,"bold":True,"style:invalid!":True})
        page.read.return_value = (0, 4)
        with patch.object(dispatch,"probe",return_value=None), patch.object(rendered.Document,"detect",return_value=page):
            state = d.probe_surface(w, {"inspect","edit","interact"})
        self.assertEqual(state, "canvas 4")
        d.output=Mock()
        token="a"*32
        d.editor_result(token,w,state)
        prefix="editor "+token+" canvas 4"
        d.output.assert_called_once_with(prefix+" "+b"chapter 2".hex())
        d.editor_result(token,w,state)
        d.output.assert_called_with(prefix)

    def test_capability_style_binding_expires_and_is_single_use(self):
        from tentapilot import rendered
        from freefall.live.workflow import typography
        d = self.traffic()
        d.activated = d.bound = None
        doc = Mock(key=d.caret[1])
        doc.read.return_value = (0, 4)
        msg = dict(action="edit_range",value=typography(dict(ranges=[dict(line=1,italic=True)])),
                   token="b"*32,window_op="typography")
        with patch.object(rendered.Document, "detect",return_value=doc):
            def bind():
                d.rendered_scope=(d.hearing,d.permission,d.speech,doc.key,(0,4))
            bind()
            doc.read.return_value=(0,5)
            self.assertEqual(d.perform(msg,False),("blocked",))
            doc.read.return_value=(0,4)
            self.assertEqual(d.perform(msg,False),("blocked",))
            doc.format.assert_not_called()
            bind()
            with patch.object(d,"after_rendered_write",return_value=True) as bind_after:
                self.assertEqual(d.perform(msg,False),("completed",))
                bind_after.assert_called_once_with(doc)
            self.assertEqual(d.perform(msg,False),("blocked",))
            doc.format.assert_called_once()

    def test_recovery_monitor_is_owned_single_and_revocable(self):
        local = navigation.local
        d = self.traffic()
        msg = dict(action="network_echo", value="continuous\nexample.org", token="c"*32)
        child = Mock()
        child.poll.return_value = None
        with (
            patch.object(local.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))]) as dns,
            patch.object(local.subprocess, "Popen", return_value=child) as spawn,
            patch.object(dispatch.win, "revoke"),
        ):
            self.assertEqual(d.perform(msg, False), ("completed",))
            self.assertEqual(d.perform(msg, False), ("completed",))
            spawn.assert_called_once_with(
                [str(navigation.win.SYSTEM / "PING.EXE"), "/t", "/w", "2000", "93.184.216.34"],
                cwd=navigation.win.SYSTEM, creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True,
            )
            dns.return_value.append((0, 0, 0, "", ("::1", 0)))
            self.assertEqual(d.perform(msg, False), ("blocked",))
            self.assertEqual(d.perform(dict(msg, action="system_surface", value="stop_monitor"), False), ("completed",))
            child.terminate.assert_called_once()
            dns.return_value.pop()
            self.assertEqual(d.perform(msg, False), ("completed",))
            d.revoke()
            self.assertEqual(child.terminate.call_count, 2)
            self.assertIsNone(d.monitor.child)
            self.assertEqual(d.perform(msg, False), ("blocked",))
            self.assertEqual(spawn.call_count, 2)

    def test_recovery_network_snapshot_never_returns_endpoints(self):
        def owner(pid):
            if pid == 8:
                raise PermissionError
            return Path("Surface.exe"), 123
        rows = navigation.local.connection_rows(
            "TCP [::1]:100 [::1]:101 ESTABLISHED 17\n"
            "TCP 127.0.0.1:1 127.0.0.1:2 ESTABLISHED 17\n"
            "TCP 127.0.0.1:3 0.0.0.0:0 LISTENING 19\n"
            "UDP 0.0.0.0:9 *:* 8\nUDP [::]:17 *:* 17\nUDP fake", owner)
        self.assertEqual(rows, [("Surface.exe", 17, 2, 1), ("Unavailable", 8, 0, 1)])
        d = self.traffic()
        msg = dict(action="system_surface", value="network_activity", token="a"*32)
        with patch.object(dispatch.local, "connections", return_value=rows) as sample:
            d.output = Mock(side_effect=lambda **kw: kw["shown"].set())
            self.assertEqual(d.perform(msg, False), ("completed",))
            self.assertEqual(d.output.call_args.kwargs["data"], (d.permission, rows))
            d.s.access = dispatch.FULL_ACCESS - {"events"}
            self.assertEqual(d.perform(msg, False), ("blocked",))
            sample.assert_called_once()

    def test_recovery_visible_settings_dismissal_is_idempotent(self):
        from tentapilot import ui
        bar = Mock(dialog=None, s=SimpleNamespace(generation=4, busy=True, stopping=False))
        item = SimpleNamespace(display="dismiss_settings", shown=Mock(), generation=4)
        class Panel:
            visible = True
            def isVisible(self):
                return self.visible
            def close(self):
                self.visible = False
        with patch.object(ui, "Settings", Panel):
            ui.Bar.present(bar, item)
            bar.panel.close.assert_not_called()
            bar.panel = Panel()
            bar.dialog = Mock()
            ui.Bar.present(bar, item)
            item.shown.set.assert_not_called()
            bar.dialog = None
            ui.Bar.present(bar, item)
            ui.Bar.present(bar, item)
            self.assertFalse(bar.panel.visible)
            self.assertEqual(item.shown.set.call_count, 2)
            bar.on_stop.assert_not_called()

    def test_recovery_opaque_app_uses_proven_path_instead_of_waiting(self):
        win = dispatch.win
        owner = win.Window(19, 20, 21, "folio", "Board")
        nav = navigation.Navigator(None, lambda: True, Mock())
        with TemporaryDirectory() as tmp:
            product = Path(tmp).resolve() / "Folio.exe"
            with (
                patch.object(win, "windows", return_value=[owner]),
                patch.object(win.Window, "current", return_value=True),
                patch.object(win, "application_id", return_value="") as identifier,
                patch.object(navigation.local, "registration", return_value=("Folio", None)),
                patch.object(navigation.local, "program", return_value=product),
                patch.object(win, "process", return_value=(product, 21)) as image,
                patch.object(navigation.local, "start", return_value="unavailable") as start,
                patch.object(nav, "activate_app", return_value=owner),
            ):
                self.assertEqual(nav.app("open_app", "Bright Folio"), "focused")
                start.assert_not_called()
                image.return_value = (product, 42)
                self.assertEqual(nav.app("open_app", "Bright Folio"), "unavailable")
                image.return_value = (product, 21)
                identifier.return_value = "unrelated!App"
                self.assertEqual(nav.app("open_app", "Bright Folio"), "unavailable")

    def test_recovery_clipped_identity_keeps_selected_background_tab_for_site_review(self):
        d, state, choice, msg, _ = self.browser_arrival(same_site=False)
        del d.nav.tabs
        state.selected = True
        with (
            patch.object(navigation.win, "front", return_value=None) as front,
            patch.object(navigation.win, "windows", side_effect=lambda: [state.front]),
            patch.object(navigation.local, "launch", side_effect=AssertionError),
        ):
            self.assertEqual(d.nav.navigation("open_website", msg["value"].rsplit(" ",1)[0],
                                            navigation_only=1, can_review_target=1), "no_account")
            d.nav.focus.assert_not_called()
            d.nav.focus.side_effect = lambda w, row: setattr(front,"return_value",w) or True
            self.assertEqual(d.nav.navigation("open_website", msg["value"], reviewed_name=1,
                                            can_review_site=1, navigation_only=1), "check_site")
            self.assertIsNone(d.nav.mailbox)
            choice.Select.assert_not_called()
            d.nav.picker.assert_not_called()
            self.assertEqual(d.nav.check_landing(d.nav.landing, state.address), "focused account")

    def test_recovery_custom_blank_value_write_has_no_keys_or_retry(self):
        win = dispatch.win
        w = win.Window(17, 31, 99, "folio", "Page")
        d = self.traffic()
        d.bound = d.activated = w
        tree = d.nav.tree
        node = SimpleNamespace(CurrentIsPassword=False, CurrentName="Content", CurrentControlType=50025,
            CurrentProcessId=w.pid, CurrentIsEnabled=True, CurrentHasKeyboardFocus=True, CurrentIsOffscreen=False,
            CurrentAriaProperties="multiline=true", CurrentNativeWindowHandle=0)
        tree.api.GetFocusedElement.return_value = node
        tree.api.CompareElements.side_effect = lambda a,b: a is b
        tree.inside.return_value = True
        value = Mock(CurrentIsReadOnly=False, CurrentValue="")
        value.SetValue.side_effect = lambda text: setattr(value, "CurrentValue",text)
        tree.pattern.side_effect = lambda n,k: value if k=="Value" else None
        with patch.object(win, "front", return_value=w), patch.object(win, "native_edit", side_effect=AssertionError):
            probe = dict(action="document_action", value="new", verify_blank=1, token="a"*32)
            write = dict(action="insert_text", value="Blue\nSilver", empty_only=1, token="b"*32)
            self.assertEqual(d.perform(probe,False), ("completed",))
            self.assertEqual(d.perform(write,False), ("completed",))
            self.assertEqual(value.CurrentValue,"Blue\nSilver")
            self.assertEqual(d.perform(write,False), ("blocked",))
            value.SetValue.assert_called_once()
            node.CurrentIsPassword=True
            with self.assertRaises(PermissionError):
                win.InsertionPoint(tree,w)

    def test_insert_receipt_tracks_the_document_through_a_caption_change(self):
        win = dispatch.win
        text = "Field survey\n\nNorth ridge"
        for case in ("caption", "delayed", "value_only", "paragraph", "selected", "changed_view",
                     "other_editor", "other_process", "unverified", "revoked", "protected"):
            with self.subTest(case=case):
                d = self.traffic()
                old = win.Window(17, 31, 99, "folio", "Blank")
                d.speech = d.activated = old
                d.caret = (old, (41, 3))
                tree = d.nav.tree
                node = SimpleNamespace(CurrentIsPassword=False, CurrentName="Page", CurrentControlType=50030,
                    CurrentProcessId=old.pid, CurrentIsEnabled=True, CurrentHasKeyboardFocus=True,
                    CurrentIsOffscreen=False, CurrentNativeWindowHandle=0)
                tree.api.GetFocusedElement.return_value = node
                tree.api.CompareElements.side_effect = lambda a,b: a is b
                tree.inside.return_value = True
                value = Mock(CurrentIsReadOnly=False, CurrentValue="")
                pattern, caret = Mock(), Mock()
                selections = pattern.GetSelection.return_value
                selections.Length = 1
                selections.GetElement.return_value = caret
                caret.CompareEndpoints.return_value = 0
                tree.pattern.side_effect = lambda n,k: value if k=="Value" else (
                    pattern if k=="Text" and case!="value_only" else None)
                readout = [""]
                def page():
                    contents = readout.pop(0) if len(readout)>1 else readout[0]
                    document = Mock()
                    # A whole-value write may leave the caret at the start.
                    document.GetText.side_effect = (contents, "")
                    return document
                type(pattern).DocumentRange = property(lambda _: page())
                new = win.Window(17, 31, 100 if case=="other_process" else 99, "folio", "Modified")
                with (patch.object(win,"front",return_value=old) as active,
                      patch.object(win,"selected_views",return_value=((7,),)) as views,
                      patch.object(win,"native_edit",side_effect=AssertionError)):
                    def apply(words):
                        active.return_value = new
                        value.CurrentValue = words.replace("\n","\r\n")
                        readout[:] = [value.CurrentValue + "\r"]
                        if case=="paragraph":value.CurrentValue += "\r"
                        if case=="selected":
                            caret.CompareEndpoints.return_value = -1
                            caret.GetText.return_value = value.CurrentValue
                        if case=="delayed":readout.insert(0,"")
                        if case=="changed_view":views.return_value=((8,),)
                        if case=="other_editor":tree.api.GetFocusedElement.return_value=SimpleNamespace(**vars(node))
                        if case=="unverified":readout[:]=["something else"]
                        if case=="revoked":d.serial+=1
                        if case=="protected":node.CurrentIsPassword=True
                    value.SetValue.side_effect = apply
                    result = d.perform(dict(action="insert_text",value=text,empty_only=1,token="c"*32),False)
                    value.SetValue.assert_called_once_with(text)
                    self.assertNotIn("North ridge",repr(d.s.log.decision.call_args_list))
                    if case not in ("caption","delayed","value_only","paragraph","selected"):
                        self.assertEqual(result,("unavailable",))
                        self.assertIsNone(d.author)
                        continue
                    self.assertEqual(result,("completed",))
                    if case!="value_only":
                        identity=(new.key,(),(41,3))
                        self.assertEqual(d.author.resolve(identity,text+"\n"),("",text,"\n"))
                        self.assertIsNone(d.author.resolve(identity,text+"!"))
                        self.assertEqual(d.caret,(new,(41,3)))

    def test_recovery_noneditor_is_discoverable_but_an_uncertain_write_never_is(self):
        win = dispatch.win
        d = self.traffic()
        w = win.Window(17, 31, 99, "folio", "Page")
        d.speech = w
        d.caret = (w,(41,3))
        msg = dict(action="insert_text",value="Local draft",token="c"*32,allow_discovery=1)
        with patch.object(win, "front", return_value=w), patch.object(win, "InsertionPoint") as probe:
            probe.side_effect = win.MissingCaret
            self.assertEqual(d.perform(msg,False), ("name_miss",))
            probe.side_effect = PermissionError
            with self.assertRaises(PermissionError):
                d.perform(msg,False)
            probe.side_effect = None
            probe.return_value.expected = ("","")
            probe.return_value.insert.return_value = False
            self.assertEqual(d.perform(msg,False), ("unavailable",))
            probe.return_value.insert.assert_called_once()
            probe.side_effect = win.MissingCaret
            d.speech = dispatch.replace(w,born=333)
            self.assertEqual(d.perform(msg,False), ("blocked",))

    def test_recovery_browser_scroll_prefers_page_and_never_retries_a_possible_write(self):
        win = dispatch.win
        tree = Mock()
        w = Mock(program="chrome")
        w.current.return_value = True
        doc = SimpleNamespace(CurrentIsOffscreen=False, CurrentIsPassword=False, CurrentIsEnabled=True)
        tree.document.return_value = doc
        tree.api.GetFocusedElement.return_value = Mock(CurrentIsPassword=False)
        scroll = Mock(CurrentVerticalScrollPercent=5)
        tree.pattern.side_effect = lambda node,kind: scroll if node is doc else None
        with patch.object(win,"until",side_effect=lambda valid,read,limit:read()):
            self.assertEqual(win.Tree.scroll_view(tree,w,-1,lambda:True),"unavailable")
            scroll.Scroll.assert_called_once()
            tree.document.return_value=None
            self.assertEqual(win.Tree.scroll_view(tree,w,-1,lambda:True),"name_miss")
            scroll.Scroll.assert_called_once()
            tree.api.GetFocusedElement.return_value.CurrentIsPassword=True
            self.assertEqual(win.Tree.scroll_view(tree,w,-1,lambda:True),"blocked")

    def test_capability_launch_handoff_requires_the_registered_product_and_lifetime(self):
        with TemporaryDirectory() as tmp:
            product = Path(tmp).resolve() / "Studio"
            product.mkdir()
            launcher = product / "Start.exe"
            image = product / "Canvas.exe"
            launcher.touch()
            image.touch()
            w = navigation.win.Window(9, 12, 16, "canvas", "Page")
            with (
                patch.dict(os.environ, {"ProgramFiles": tmp}),
                patch.object(navigation.win, "process", return_value=(image, 16)) as proc,
            ):
                self.assertTrue(navigation.local.belongs_to(w, launcher, "Canvas"))
                self.assertFalse(navigation.local.belongs_to(w, launcher, "Page"))
                proc.return_value = image, 17
                self.assertFalse(navigation.local.belongs_to(w, launcher, "Canvas"))
                proc.return_value = product.parent / image.name, 16
                self.assertFalse(navigation.local.belongs_to(w, launcher, "Canvas"))

    def test_shared_component_requires_metadata_caption_installation_and_lifetime(self):
        with TemporaryDirectory() as tmp:
            product = Path(tmp).resolve() / "Studio"
            product.mkdir()
            launcher, image = product / "Sketch.exe", product / "Engine.bin"
            launcher.touch()
            image.touch()
            w = navigation.win.Window(9, 12, 16, "engine", "Sheet - Studio Shapes")
            versions = {launcher: ("vendor", "3.2", "sketch.exe", "studio shapes"),
                        image: ("vendor", "3.2", "engine.exe", "studio 3.2")}
            with (patch.dict(os.environ, {"ProgramFiles": tmp}),
                  patch.object(navigation.win, "process", return_value=(image,16)) as proc,
                  patch.object(navigation.local, "product_version", side_effect=versions.__getitem__)):
                match = navigation.local.suite_window
                self.assertTrue(match(w,launcher,"Studio Shapes"))
                self.assertFalse(match(w,launcher,"Studio View"))
                proc.return_value = image, 17
                self.assertFalse(match(w,launcher,"Studio Shapes"))
                proc.return_value = product.parent / image.name, 16
                self.assertFalse(match(w,launcher,"Studio Shapes"))
                proc.return_value = image, 16
                for index, mismatch in enumerate(("different","2.8","other.exe","unrelated")):
                    before = versions[image]
                    versions[image] = before[:index] + (mismatch,) + before[index+1:]
                    self.assertFalse(match(w,launcher,"Studio Shapes"))
                    versions[image] = before

    def test_native_popup_requires_same_item_lifetime_permissions_and_uncovered_hit(self):
        win = navigation.win
        for case in ("ok", "stale", "occluded", "denied", "stopped", "sensitive", "other", "focus"):
            with self.subTest(case=case):
                owner = Mock(hwnd=11, pid=31, key=(11,31,42))
                tree = Mock()
                focused = Mock(CurrentHasKeyboardFocus=True, CurrentName="Tools")
                popup = Mock(CurrentIsPassword=False, CurrentIsEnabled=True, CurrentProcessId=31,
                             CurrentNativeWindowHandle=89, CurrentIsOffscreen=False, CurrentName="Tools")
                item = Mock(CurrentIsPassword=False, CurrentIsEnabled=True, CurrentIsOffscreen=False,
                            CurrentProcessId=31, CurrentName="Emphasis\tCtrl+I",
                            CurrentBoundingRectangle=SimpleNamespace(left=5,top=5,right=22,bottom=20))
                keys = {focused:(1,),popup:(2,),item:(3,)}
                tree.key.side_effect = keys.get
                tree.find.side_effect = lambda node,role,**kw:[popup] if role=="Menu" else [item]
                invoke = Mock()
                tree.pattern.side_effect = lambda node,role:invoke if role=="Invoke" else None
                access = "inspect,interact,edit"
                with (patch.dict(os.environ,{"TENTAPILOT_ACCESS":access}),
                      patch.object(win,"permitted",return_value=True),
                      patch.object(win.gui,"GetAncestor",return_value=11) as root,
                      patch.object(win.gui,"WindowFromPoint",return_value=89) as hit,
                      patch.object(win.gui,"IsWindowVisible",return_value=True) as visible,
                      patch.object(win.win32process,"GetWindowThreadProcessId",return_value=(1,31))):
                    entries = win.editor_menu(tree,owner,focused,lambda:True,None)
                    self.assertEqual(len(entries),1)
                    intent = entries[0][:2]
                    if case=="stale": keys[item]=(4,)
                    if case=="occluded": hit.return_value=97
                    if case=="denied": os.environ["TENTAPILOT_ACCESS"]="inspect,interact"
                    if case=="other": root.return_value=22
                    if case=="sensitive": item.CurrentName="Submit\tCtrl+I"
                    if case=="focus": tree.api.CompareElements.return_value=False
                    invoke.Invoke.side_effect=lambda: setattr(visible,"return_value",False)
                    result=win.editor_menu(tree,owner,focused,lambda:case!="stopped",intent)
                    self.assertEqual(bool(result),case=="ok")
                    self.assertEqual(invoke.Invoke.call_count,int(case=="ok"))
        for label in ("Submit\tCtrl+I","New\tAlt+F4","Untitled","Export\tCtrl+S","New\nOther\tCtrl+N"):
            self.assertIsNone(win.editor_menu_label(label))

    def test_plain_buffer_needs_a_unique_empty_state_same_tab_and_exact_readback(self):
        from tentapilot import rendered
        surface = rendered.BlankBuffer
        self.assertEqual(surface.position(["Length: 0 Lines: 1","Ln: 1 Col: 1 Pos: 1"]), (0,1,1,1,1))
        self.assertIsNone(surface.position(["Length: 0 Lines: 1"]))
        self.assertIsNone(surface.position(["Length: 0 Lines: 1","Length: 0 Lines: 1","Ln: 1 Col: 1 Pos: 1"]))
        for case in ("ok", "occupied", "tab", "changed", "stopped", "echo"):
            with self.subTest(case=case):
                window = Mock(key=(3,5,8), program="workbench", title="Sheet - Test", hosted=(), pid=5)
                tree = Mock()
                tree.key.side_effect = lambda n:(id(n),)
                tree.pattern.return_value.CurrentIsSelected = True
                node, tab, status = [Mock(CurrentName="",CurrentIsPassword=False,CurrentIsOffscreen=False,
                                          CurrentProcessId=5,CurrentIsEnabled=True) for _ in range(3)]
                page = surface(tree,window,node,tab,status)
                page.state = lambda: (1,1,1,1,1) if case=="occupied" else (0,1,1,1,1)
                if case=="tab":
                    tree.pattern.return_value.CurrentIsSelected=False
                message="One draft, once."
                def batch(events, valid):
                    if not valid():return False
                    node.CurrentName = message if case!="echo" else "Other text"
                    if case=="changed":window.title="Document - Test"
                    return True
                live = SimpleNamespace(key=window.key, hosted=(), program=window.program, title=window.title)
                with (patch.object(rendered.win,"front",return_value=live),
                      patch.object(rendered,"deliver",side_effect=batch) as send,
                      patch.object(rendered,"until",side_effect=lambda valid,read,timeout: valid() and read())):
                    self.assertEqual(page.write(message,lambda:case!="stopped"),case=="ok")
                    self.assertEqual(send.call_count, int(case in ("ok","changed","echo")))

    def test_capability_named_close_requires_unique_stable_nonmodal_owner(self):
        win = dispatch.win
        target = win.Window(21, 22, 23, "lab", "Page")
        other = win.Window(31, 32, 33, "lab", "Page")
        desk = win.Window(41, 42, 43, "viewer", "Lab")
        for case in ("unique", "none", "multiple", "swapped", "private", "decline"):
            with (
                self.subTest(case=case),
                patch.object(win, "windows") as windows,
                patch.object(win, "primary_windows", side_effect=lambda rows: rows),
                patch.object(win, "front", return_value=desk) as front,
                patch.object(win.gui, "IsWindow", return_value=False),
            ):
                d = self.traffic()
                d.speech = desk
                d.nav = navigation.Navigator(Mock(), d.valid, Mock())
                d.nav.activate_app = Mock(side_effect=lambda w, **opts: setattr(front, "return_value", w) or w)
                windows.return_value = [desk, target]
                if case == "none":
                    windows.return_value = [desk]
                elif case == "multiple":
                    windows.return_value.append(other)
                elif case == "swapped":
                    windows.side_effect = [[desk, target], [desk, other]]
                elif case == "decline":
                    d.s.options["approval"] = True
                provider = d.nav.tree.pattern.return_value
                provider.CurrentIsModal = case == "private"
                result = d.perform(dict(action="close_window", value="Lab", token="a"*32), False)
                self.assertEqual(result == ("completed",), case == "unique")
                self.assertEqual(provider.Close.call_count, int(case == "unique"))
                if case == "unique":
                    d.nav.activate_app.assert_called_once_with(target, allow_title_change=False)

    def test_capability_assistant_preferences_show_once_and_require_visibility(self):
        from tentapilot import ui

        d = self.traffic()
        msg = dict(action="open_settings", value="assistant", token="b"*32)
        with patch.object(dispatch.local, "run") as run:
            d.output = Mock(side_effect=lambda **kw: kw["shown"].set())
            self.assertEqual(d.perform(msg, False), ("completed",))
            self.assertEqual(d.output.call_args.kwargs["display"], "settings")
            run.assert_not_called()
            d.s.access = dispatch.FULL_ACCESS - {"apps"}
            self.assertEqual(d.perform(msg, False), ("blocked",))
            d.output.assert_called_once()
        bar = Mock(panel=None, s=SimpleNamespace(generation=1, busy=True, stopping=False))
        bar.show_panel.side_effect = lambda panel: setattr(bar, "panel", panel)
        item = SimpleNamespace(display="settings", generation=1, shown=Mock())
        class Panel:
            def __init__(self, parent):
                self.raise_ = Mock()

            def isVisible(self):
                return True
        with patch.object(ui, "Settings", Panel):
            ui.Bar.present(bar, item)
            ui.Bar.present(bar, item)
            bar.s.stopping = True
            ui.Bar.present(bar, item)
        self.assertEqual(item.shown.set.call_count, 2)
        bar.show_panel.assert_called_once()
        bar.on_stop.assert_not_called()

    def test_capability_document_discovery_never_shortcuts_an_unconfirmed_editor(self):
        win = dispatch.win
        d = self.traffic()
        owner = win.Window(12, 22, 32, "studio", "Canvas")
        d.activated = owner
        tree = d.nav.tree
        node = Mock(CurrentIsPassword=False, CurrentName="Canvas", CurrentControlType=50025, CurrentProcessId=owner.pid)
        tree.api.GetFocusedElement.return_value = node
        tree.find.return_value = []
        msg = dict(action="document_action", value="new", allow_discovery=1, token="e"*32)
        with (
            patch.object(win, "front", return_value=owner) as front,
            patch.object(win, "shortcut") as shortcut,
            patch.object(dispatch, "until", side_effect=lambda valid, ready, limit: ready() if valid() else None),
            patch.object(win, "InsertionPoint") as point,
        ):
            self.assertEqual(d.perform(msg, False), ("name_miss",))
            d.bound = owner
            node.CurrentControlType = 50030
            point.return_value = SimpleNamespace(node=node, expected=("Occupied", ""))
            verify = dict(msg, verify_blank=1)
            self.assertEqual(d.perform(verify, False), ("blocked",))
            point.return_value.expected = ("", "")
            self.assertEqual(d.perform(verify, False), ("completed",))
            self.assertEqual(d.caret, (owner, tree.key(node)))
            front.return_value = win.Window(12, 22, 99, "studio", "Canvas")
            self.assertEqual(d.perform(verify, False), ("blocked",))
            shortcut.assert_not_called()

    def test_capability_public_search_rechecks_late_origin_without_relaunch(self):
        for verified in (True, False):
            nav = Mock(valid=lambda: True)
            nav.navigation.return_value = "unavailable"
            alias = "https://www.example.org/"
            first, second = Mock(), Mock()
            nav.active_site.side_effect = lambda w, site: verified and w is second and site == alias
            sites = dispatch.Sites(nav)
            with patch.object(navigation.win, "front", side_effect=[first, second]):
                result = sites.search_page("https://example.org/", "default")
            self.assertEqual(result, (second, alias) if verified else None)
            nav.navigation.assert_called_once()

    def test_capability_search_uses_one_verified_selection_and_never_guesses_an_account(self):
        for active, owner in ((0,False),(1,False),(2,False),(1,True)):
            nav = Mock(valid=lambda: True)
            before, after = Mock(), Mock()
            nav.active_site.side_effect = lambda w, site: w is after
            nav.pending = [Mock(account=owner,menu=False,active=i<active,win=after) for i in range(2)]
            nav.navigation.side_effect = ["tabs 2","completed"]
            nav.focus.return_value = True
            with patch.object(navigation.win,"front",side_effect=[before,after]):
                page = dispatch.Sites(nav).search_page("https://maps.example.org/","default")
            self.assertEqual(bool(page),active<=1 and not owner)
            self.assertEqual(nav.focus.call_count,int(active==1 and not owner))
            self.assertEqual(nav.navigation.call_count,1+int(active==0 and not owner))
            if not active:
                nav.navigation.assert_called_with("new_tab","default\nhttps://maps.example.org/")

    def test_capability_terminal_displays_one_actual_cli_result_and_no_shell(self):
        local = navigation.local
        display, measurement = Mock(), Mock()
        measurement.poll.return_value = measurement.returncode = 0
        raw = b"Reply: bytes=32 time=18ms TTL=48\n"
        measurement.stdout.read.return_value = raw
        with (
            patch.object(local.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))]),
            patch.object(local.subprocess, "Popen", side_effect=[display, measurement]) as spawn,
        ):
            self.assertEqual(local.network_echo("terminal\nservice.example.org", lambda: True), "fact latency 18")
            self.assertEqual(local.network_echo("terminal\nservice.example.org&exit", lambda: True), "blocked")
        self.assertEqual(spawn.call_count, 2)
        viewer, check = spawn.call_args_list
        self.assertEqual(viewer.args[0][-1], "tentapilot.terminal")
        self.assertEqual(viewer.kwargs["creationflags"], subprocess.CREATE_NEW_CONSOLE)
        self.assertEqual(check.args[0], [str(navigation.win.SYSTEM/"PING.EXE"), "/n", "1", "/w", "2000", "93.184.216.34"])
        self.assertFalse(any(call.kwargs.get("shell") for call in (viewer, check)))
        display.stdin.write.assert_called_with(raw)
        display.stdin.close.assert_called_once()

    def test_page_image_pipeline_select_save_and_set_from_verified_bytes(self):
        import base64
        from freefall.live import workspace,workflow
        from tentapilot import public_assets as assets
        from PIL import Image
        d=self.traffic()
        d.s.access=workflow.FULL_ACCESS
        ref="im_"+"2c"*12
        row=dict(ref=ref,label="Northern lights",width=720,height=560,x=110,y=34)
        w=Mock(program="chrome",title="Scene")
        d.link=Mock(registered=True)
        d.nav.tree.address.return_value="https://example.org/"
        buf=io.BytesIO()
        Image.effect_noise((720,560),32).convert("RGB").save(buf,format="JPEG")
        data=buf.getvalue()
        encoded=base64.b64encode(data).decode()
        self.assertGreater(len(encoded),44000)
        def reply(q):
            if q["op"]=="page_images":return dict(status="ok",images=[row])
            i=q["value"]
            self.assertEqual(q["text"],ref)
            return dict(status="ok",ref=ref,width=720,height=560,offset=i,total=len(encoded),chunk=encoded[i:i+44000])
        def action(addr,title,raw,valid):
            self.assertTrue(valid())
            return reply(json.loads(base64.b64decode(raw)))
        d.link.act.side_effect=action
        def perform(**fields):
            value=workspace.validate(fields)
            event=d.perform(dict(action="workspace",value=value,token="test"),False)
            return workspace.unpack(event[0].split()[1])
        self.assertIsNone(assets.page_jpeg(lambda q:dict(reply(q),offset=0),ref,lambda:True))
        self.assertIsNone(assets.page_jpeg(lambda q:dict(reply(q),height=900),ref,lambda:True))
        self.assertIsNone(assets.page_jpeg(lambda q:reply(q),ref,lambda:False))
        with TemporaryDirectory() as name, patch.object(dispatch.win,"front",return_value=w), \
                patch.object(dispatch.local,"folder",return_value=Path(name).resolve()), \
                patch.object(dispatch.local,"STATE",Path(name).resolve()), \
                patch.object(assets,"jpeg",side_effect=AssertionError("unexpected online decoder")), \
                patch.object(dispatch.win,"user") as user:
            root=Path(name).resolve()
            current=["previous.jpg"]
            def setting(code,count,target,flags):
                if code==115:target.value=current[-1]
                elif code==20:current.append(str(target))
                else:self.fail("unexpected operation")
                return True
            user.SystemParametersInfoW.side_effect=setting
            listing=perform(operation="page_images",path="@page")
            self.assertEqual(listing["details"]["images"],[row])
            file=dict(operation="save_image",path="pictures/Selected.jpg",image=ref)
            self.assertEqual(perform(**file)["status"],"ok")
            self.assertEqual((root/"Selected.jpg").read_bytes(),data)
            self.assertNotEqual(perform(**file)["status"],"ok")
            user.SystemParametersInfoW.assert_not_called()
            self.assertEqual(d.perform(dict(action="change_wallpaper",value="page\n"+ref,token="test"),False),("completed",))
            self.assertEqual(len(current),2)
            self.assertEqual(Path(current[-1]).read_bytes(),data)
            w.current.return_value=False
            self.assertIsNone(d.selected_image(ref,d.valid))
            self.assertEqual(len(current),2)

    def test_unfamiliar_headless_results_bind_only_observed_images_and_verified_destinations(self):
        from freefall.live import public_web,workspace,workflow
        from tentapilot import public_assets as assets
        from PIL import Image
        d=self.traffic()
        d.s.access=workflow.FULL_ACCESS
        template="https://index.example.org/find?q={query}"
        image="https://media.example.org/Sunset.jpg"
        buf=io.BytesIO()
        Image.new("RGB",(650,1450)).save(buf,format="JPEG")
        data=buf.getvalue()
        requests=[]
        def fetch(url,*args):
            requests.append(url)
            if url==image:return 200,"image/jpeg",data,None,None
            return 200,"text/html",('<img alt="Sunset" src="'+image+'">').encode(),None,None
        d.web_reader().fetch=fetch
        def perform(**fields):
            event=d.perform(dict(action="workspace",value=workspace.validate(fields),token="test"),False)
            if event==("blocked",):return {"status":"blocked"}
            return workspace.unpack(event[0].split()[1])
        with TemporaryDirectory() as name, patch.object(dispatch.local,"folder",return_value=Path(name).resolve()), \
                patch.object(dispatch.local,"wallpaper") as setting:
            listing=dict(operation="web_search",path=template,topic="Coastal cliffs")
            d.s.access={"read","write"}
            self.assertEqual(perform(**listing)["status"],"blocked")
            d.s.access=workflow.FULL_ACCESS
            self.assertEqual(requests,[])
            d.s.options["approval"]=True
            self.assertEqual(d.perform(dict(action="workspace",value=workspace.validate(listing),token="test"),False),("declined",))
            d.s.options["approval"]=False
            observed=perform(**listing)
            ref=observed["details"]["images"][0]["ref"]
            self.assertEqual(requests,["https://index.example.org/find?q=Coastal+cliffs"])
            self.assertNotIn("Sunset.jpg",json.dumps(observed))
            form=dict(operation="save_image",path="pictures/scene.jpg",image=ref)
            self.assertEqual(perform(**form)["status"],"ok")
            self.assertEqual((Path(name)/"scene.jpg").read_bytes(),data)
            self.assertEqual(perform(**form)["status"],"exists")
            self.assertEqual(requests[-1],image)
            self.assertEqual(len(requests),2)
            setting.assert_not_called()
            d.s.generation+=1
            self.assertIsNone(d.selected_image(ref,d.valid))
            self.assertEqual(len(requests),2)
            self.assertIsNone(assets.jpeg(b"broken",d.valid))
            self.assertIsNone(assets.jpeg(data,lambda:False))

    def test_outcome_coverage_relative_end_binds_the_new_line(self):
        from freefall.live import selected_window as selected
        step=selected.styled_edge(dict(position="end",text="New ending"),dict(size="smaller"))
        transition=dispatch.win.line_transition("Old\n\nEnd",step,0)
        self.assertEqual(transition,(3,8,(5,3),"after","\nNew ending"))
        self.assertEqual(selected.passage_step(step,transition[0])["line"],3)
        self.assertIsNone(dispatch.win.line_transition("Old\nNew ending",step,0))

    def test_goal_continuity_blank_transition_expires_and_never_confers_access(self):
        from tentapilot import platform_win as win
        d=self.traffic()
        w=d.bound=win.Window(10,20,30,"editor","Start")
        live=win.Window(10,20,30,"editor","Page")
        d.blank_transition=(w,d.hearing,d.permission,9)
        with patch.object(win,"front",return_value=live) as front,patch.object(
                win.Window,"current",lambda current:current==front.return_value),patch.object(
                dispatch.time,"monotonic",return_value=8) as clock:
            self.assertTrue(d.bound_current(w))
            self.assertFalse(d.bound_current(w,monitor=False))
            self.assertEqual(d.bound,w)
            front.return_value=win.Window(10,20,31,"editor","Page")
            self.assertFalse(d.bound_current(w))
            front.return_value=live
            clock.return_value=9
            self.assertFalse(d.bound_current(w))
            clock.return_value=8
            d.hearing+=1
            self.assertFalse(d.bound_current(w))

    def test_goal_continuity_container_is_only_a_discovery_hint(self):
        from tentapilot import platform_win as win
        d=self.traffic()
        w=win.Window(10,20,30,"editor","Start")
        tree=d.nav.tree
        focus=Mock(CurrentProcessId=w.pid,CurrentHasKeyboardFocus=True,CurrentControlType=50032,
                   CurrentIsPassword=False,CurrentIsOffscreen=False,CurrentIsEnabled=True)
        tree.api.GetFocusedElement.return_value=focus
        tree.find.return_value=[object()]
        d.caret=None
        with patch.object(win.Window,"current",return_value=True),patch.object(dispatch,"probe",return_value=""), \
             patch.object(dispatch.rendered.Document,"detect",return_value=None):
            self.assertEqual(d.probe_surface(w,dispatch.FULL_ACCESS),"controls")
            def recall(*args,**kw):
                kw["routes"].add("document_action")
                return False
            with patch.object(d,"study_scope",return_value=({},1,None,None)), \
                    patch("freefall.live.learning.Catalog.prefers_controls",side_effect=recall) as recalled:
                self.assertEqual(d.probe_surface(w,dispatch.FULL_ACCESS),"controls document")
                focus.CurrentIsPassword=True
                self.assertFalse(d.probe_surface(w,dispatch.FULL_ACCESS))
                recalled.assert_called_once()
            focus.CurrentIsPassword=True
            self.assertFalse(d.probe_surface(w,dispatch.FULL_ACCESS))
            self.assertFalse(d.caret)
            focus.SetFocus.assert_not_called()

    def test_public_transfer_follows_back_reference_and_proves_download_before_reuse(self):
        from freefall.live import public_web as web,workspace,workflow
        from tentapilot import public_assets
        from tempfile import TemporaryDirectory
        d=self.traffic()
        d.s.access=workflow.FULL_ACCESS
        data=b"Recorded local sample"
        def fetch(url,valid,deadline,limit,accept,*,sink=None):
            if sink:
                self.assertEqual(url,"https://books.example.org/samples/field.txt")
                sink(data[:3])
                sink(data[3:])
                return 200,"text/plain",b"",None,None
            if url.endswith("/wrong"):return 200,"text/plain",b"Other topic",None,None
            return 200,"text/html",b'<a href="/wrong">Other</a><a href="/samples/field.txt">Field notes</a>',None,None
        reader=d.web_reader()
        reader.fetch=Mock(side_effect=fetch)
        current=reader.browse("https://books.example.org/","Field",0,d.valid)
        wrong=reader.browse(current["links"][1]["ref"],None,0,d.valid)
        back=reader.browse(wrong["back"],"Field",0,d.valid)
        self.assertEqual(reader.fetch.call_count,2)
        ref=back["links"][0]["ref"]
        self.assertTrue(back["links"][0]["read"].startswith("pg_"))
        q=dict(operation="download",path="documents/Field notes.txt",resource=ref)
        value=workspace.validate(q)
        self.assertTrue(workflow.allowed(d.s.access,"workspace",value))
        self.assertFalse(workflow.allowed(d.s.access-{"write"},"workspace",value))
        def perform(value):
            event=d.perform(dict(action="workspace",value=value,token="T"),False)
            return workspace.unpack(event[0].split()[1])
        with TemporaryDirectory() as folder, patch.object(dispatch.local,"folder",return_value=Path(folder).resolve()), \
                patch.object(public_assets,"_attachment") as scanner:
            done=perform(value)
            self.assertEqual(done["verified"],"download")
            self.assertEqual(done["details"]["path"],q["path"])
            scanner.assert_called_once()
            self.assertEqual(perform(value)["status"],"exists")
            self.assertEqual(reader.fetch.call_count,3)
            read=perform(workspace.validate(dict(operation="read",path=q["path"])))
            self.assertEqual(read["text"],data.decode())
            self.assertEqual(perform(workspace.validate(dict(q,path="documents/other.exe")))["status"],"missing")
            self.assertEqual(len(list(Path(folder).iterdir())),1)

    def test_installer_is_bound_to_signed_bytes_explicit_review_and_a_single_launch(self):
        from freefall.live import public_web as web,workspace
        from tentapilot import public_assets
        from tentapilot.session import Session
        from tempfile import TemporaryDirectory
        data=b"MZ"+b"not executable"
        def fetch(*args,sink):
            sink(data)
            return 200,"application/octet-stream",b"",None,None
        reader=web.Reader(fetch)
        ref=reader.remember("https://tools.example.org/setup.exe",False,True)
        label="downloads/Sample.exe"
        q=dict(path=label,operation="download",resource=ref)
        launch=dict(operation="launch_download",path=label)
        msg=dict(action="workspace",value=workspace.validate(launch))
        self.assertEqual(Session.setup_path(msg),label)
        self.assertIsNone(Session.setup_path(dict(action="workspace",value=workspace.validate(q))))
        with TemporaryDirectory() as folder, patch.object(public_assets,"_attachment",return_value=45) as attach, \
                patch.object(public_assets,"_signed",return_value=False) as trust:
            roots=lambda base:Path(folder).resolve()
            save=lambda:public_assets.download(reader,q,roots,lambda:True)
            start=lambda approved:public_assets.launch_download(reader,label,roots,lambda:True,approved)
            self.assertEqual(save()["status"],"blocked")
            self.assertFalse(list(Path(folder).iterdir()))
            trust.return_value=True
            self.assertEqual(save()["status"],"ok")
            self.assertEqual(start(False)["status"],"blocked")
            file=Path(folder)/"Sample.exe"
            file.write_bytes(data+b"-changed")
            self.assertEqual(start(True)["status"],"blocked")
            file.unlink()
            self.assertEqual(save()["status"],"ok")
            self.assertEqual(start(True)["details"]["installed"],"unknown")
            self.assertEqual(start(True)["status"],"missing")
            self.assertEqual(sum(bool(c.kwargs.get("launch")) for c in attach.call_args_list),1)

    def test_measured_previews_expose_readiness_and_reuse_a_full_cache(self):
        from tentapilot import public_assets
        from freefall.live import public_web as web
        from PIL import Image
        def fetch(url,*args):
            buf=io.BytesIO()
            size=(340,240) if "compact" in url else (1120,720)
            Image.new("RGB",size,"navy").save(buf,format="JPEG")
            return 200,"image/jpeg",buf.getvalue(),None,None
        reader=web.Reader(Mock(side_effect=fetch))
        refs=[reader.remember("https://example.org/"+s+".jpg",True) for s in ("compact","two","three","four")]
        for n in (0,2,2,0):
            details=dict(images=[dict(ref=r) for r in refs[n:n+2]])
            public_assets.candidate_preview(reader,details,lambda:True)
            for row in details["images"]:
                self.assertEqual(row["wallpaper_size"],row["ref"]!=refs[0])
                self.assertEqual(row["wallpaper_size"],
                    bool(public_assets.background_image(reader,row["ref"],lambda:True)))
        self.assertEqual(reader.fetch.call_count,4)

    def test_public_picture_requires_actual_preview_with_sufficient_resolution(self):
        from tentapilot import public_assets
        from freefall.live import public_web as web
        from PIL import Image
        def fetch(url,*args):
            buf=io.BytesIO()
            size=(300,68) if "small" in url else (1280,800)
            Image.new("RGB",size,"purple").save(buf,format="JPEG")
            return 200,"image/jpeg",buf.getvalue(),None,None
        reader=web.Reader(Mock(side_effect=fetch))
        small,large=[reader.remember("https://test.example.org/"+s+".jpg",True) for s in ("small","large")]
        valid=lambda:True
        details=dict(images=[dict(ref=small),dict(ref=large)])
        self.assertIsNone(public_assets.background_image(reader,large,valid))
        public_assets.candidate_preview(reader,details,valid)
        self.assertIn("preview",details)
        self.assertLess(len(details["preview"]),14000)
        self.assertNotIn("preview",details["images"][0])
        self.assertEqual(details["images"][1]["preview"],1)
        self.assertTrue(details["images"][1]["wallpaper_size"])
        self.assertIsNone(public_assets.background_image(reader,small,valid))
        self.assertTrue(public_assets.background_image(reader,large,valid))
        self.assertEqual(reader.fetch.call_count,2)
        self.assertIsNone(public_assets.background_image(reader,large,lambda:False))
        reader.entries.clear()
        self.assertIsNone(public_assets.background_image(reader,large,valid))

    def test_transient_dialog_requires_a_new_related_window_and_read_only_rebind(self):
        win=dispatch.win
        d=self.traffic()
        d.s.access={"inspect","interact"}
        origin=win.Window(600,4,12,"sample","Draft")
        modal=win.Window(610,4,12,"sample","Options")
        d.bound=d.speech=origin
        d.output=lambda **kw:kw["shown"].set()
        msg=dict(action="named_control",window_op="invoke",token="t",value="Invoke Options")
        def snapshot(callback,arg):
            callback(origin.hwnd,arg)
        with patch.object(win,"front",return_value=modal),patch.object(win,"window",return_value=origin), \
                patch.object(win.Window,"current",return_value=True),patch.object(win.gui,"EnumWindows",side_effect=snapshot), \
                patch.object(win.gui,"GetWindow",return_value=0),patch.object(win.gui,"GetClassName",return_value="#32770") as cls, \
                patch.object(win.win32process,"GetWindowThreadProcessId",return_value=(88,4)) as tid:
            self.assertIsNone(d.modal_transition(origin))
            d.watch_dialog(origin,msg)
            d.dialog_watch[-1].add(610)
            self.assertIsNone(d.modal_transition(origin))
            d.watch_dialog(origin,msg)
            cls.return_value="unrelated"
            self.assertIsNone(d.modal_transition(origin))
            cls.return_value="#32770"
            tid.side_effect=lambda h:(h,4)
            with patch.object(win.gui,"GetWindowLong",return_value=0x80), \
                    patch.object(win.user,"GetDlgItem",return_value=0) as child:
                self.assertIsNone(d.modal_transition(origin))
                child.return_value=1
                self.assertEqual(d.modal_transition(origin)[0],modal)
            tid.side_effect=None
            d.hearing+=1
            self.assertIsNone(d.modal_transition(origin))
            d.watch_dialog(origin,msg)
            d.s.access.add("edit")
            self.assertEqual(d.bind(msg),("dialog_form 610 4 12",))
            self.assertIsNone(d.dialog_watch)
            self.assertIs(d.bound,modal)
            self.assertIsNone(d.caret)
            renamed=win.Window(600,4,12,"sample","Revision")
            with patch.object(win,"front",return_value=renamed),patch.object(win.user,"IsWindowEnabled",return_value=1), \
                    patch.object(win.gui,"IsWindowVisible",return_value=True) as visible:
                self.assertIsNone(d.modal_transition(modal))
                visible.return_value=False
                self.assertEqual(d.modal_transition(modal),(renamed,()))
                d.s.access.add("memory")
                d.study_ticket=object()
                with patch.object(d,"study_lease",side_effect=AssertionError("stale transition")):
                    self.assertEqual(d.bind(dict(action="view_window",window_op="inspect",token="r")),
                                     ("dialog 600 4 12",))
                self.assertIs(d.bound,renamed)
                self.assertIsNone(d.study_ticket)

    def test_offscreen_search_reveals_only_unique_semantic_writable_controls(self):
        class Tree:
            def find(self,root,kind,*,hidden=False):
                self.hidden=hidden
                return candidates if kind=="Edit" else []
            def pattern(self,item,name):
                return scroll if name=="ScrollItem" else SimpleNamespace(CurrentIsReadOnly=False)
            def inside(self,item,root):
                return root is page
        scroll=Mock()
        tree=Tree()
        page=object()
        site=dispatch.Sites(SimpleNamespace(tree=tree))
        props=dict(CurrentIsEnabled=True,CurrentIsPassword=False,CurrentHasKeyboardFocus=False,
                   CurrentAriaRole="searchbox",CurrentIsOffscreen=True)
        one=SimpleNamespace(**props)
        candidates=[one,SimpleNamespace(**props)]
        site.reveal_search(page,lambda:True)
        candidates.pop()
        site.reveal_search(page,lambda:False)
        site.reveal_search(object(),lambda:True)
        for name,value in [("CurrentIsEnabled",False),("CurrentAriaRole","textbox"),
                           ("CurrentIsOffscreen",False),("CurrentIsPassword",True)]:
            with patch.object(one,name,value):
                site.reveal_search(page,lambda:True)
        scroll.ScrollIntoView.assert_not_called()
        site.reveal_search(page,lambda:True)
        self.assertTrue(tree.hidden)
        scroll.ScrollIntoView.assert_called_once_with()

    def test_owned_wizard_modal_forces_read_and_returns_to_the_verified_owner(self):
        win=dispatch.win
        d=self.traffic()
        d.s.access={"inspect"}
        owner=win.Window(50,4,12,"sample","Manage")
        prompt=win.Window(55,4,12,"sample","Choose components")
        foreign=win.Window(56,5,13,"other","Available update")
        d.speech=d.bound=owner
        d.output=lambda **kw:kw["shown"].set()
        d.trace=Mock()
        msg=dict(action="named_control",window_op="invoke",token="t",value="Invoke Review")
        with patch.object(win,"front",return_value=prompt) as front, patch.object(win,"window",return_value=owner), \
                patch.object(win.gui,"GetWindow",return_value=owner.hwnd), patch.object(win.user,"IsWindowEnabled",return_value=0) as enabled:
            self.assertTrue(d.bound_current(owner))
            d.s.access.add("memory")
            with patch.object(d,"study_lease",return_value=("atlas t fresh",)) as lease:
                self.assertEqual(d.bind(msg),("atlas t fresh","dialog 55 4 12"))
                lease.assert_called_once_with("t",prompt)
            d.s.access.remove("memory")
            self.assertEqual(d.bound,prompt)
            self.assertIsNone(d.caret)
            front.return_value=foreign
            self.assertIsNone(d.modal_transition(prompt))
            front.return_value=owner
            enabled.return_value=1
            self.assertEqual(d.bind(msg),("dialog 50 4 12",))
            self.assertEqual(d.modal_chain,())
            front.return_value=prompt
            self.assertIsNone(d.modal_transition(owner))
            enabled.return_value=0
            d.s.access.clear()
            self.assertIsNone(d.modal_transition(owner))
            d.nav.activate_app.assert_not_called()

    def test_unconfigured_rotation_never_picks_a_directory(self):
        with patch.object(dispatch.win.user,"SystemParametersInfoW",return_value=1) as spi, \
                patch.object(dispatch.local,"advance_slideshow",return_value=False) as advance:
            self.assertFalse(dispatch.local.wallpaper(lambda:True))
            advance.assert_called_once()
            self.assertEqual([c.args[0] for c in spi.call_args_list],[115])

    def test_goal_continuity_obey_provider_retry_after_without_global_lockout(self):
        from freefall.live import public_web as web
        source=Mock(side_effect=[(429,"text/html",b"","40",None),
            (200,"text/plain",b"Other provider",None,None),(200,"text/plain",b"Recovered",None,None)])
        reader=web.Reader(source)
        with patch.dict(web.COOLDOWNS,{},clear=True),patch.object(web.time,"monotonic",return_value=12) as clock:
            for _ in range(3):
                result=reader.browse("https://index.example.org/",None,0,lambda:True)
                self.assertEqual(result,{"state":"cooldown","retry_after":40})
            self.assertEqual(source.call_count,1)
            self.assertEqual(reader.browse("https://other.example.org/",None,0,lambda:True)["excerpt"],"Other provider")
            clock.return_value=52
            self.assertEqual(reader.browse("https://index.example.org/",None,0,lambda:True)["excerpt"],"Recovered")
            with patch.object(web.time,"time",return_value=0):
                web.defer("index.example.org","Thu, 01 Jan 1970 00:00:10 GMT")
                self.assertEqual(web.cooldown("index.example.org"),10)
                clock.return_value=63
                self.assertEqual(web.cooldown("index.example.org"),0)

    def test_goal_continuity_rendered_caption_is_monitor_only(self):
        from tentapilot import platform_win as win
        d=self.traffic()
        w=d.bound=win.Window(10,20,30,"editor","New")
        live=win.Window(10,20,30,"editor","New (modified)")
        d.rendered_entry=(w,(4,),d.hearing,d.permission,dispatch.time.monotonic()+2)
        with patch.object(win,"front",return_value=live) as front,patch.object(
                win.Window,"current",lambda current:current==front.return_value):
            self.assertTrue(d.bound_current(w))
            self.assertFalse(d.bound_current(w,monitor=False))
            self.assertEqual(w,d.bound)
            front.return_value=win.Window(10,20,31,"editor",live.title)
            self.assertFalse(d.bound_current(w))
            front.return_value=live
            d.serial+=1
            self.assertFalse(d.bound_current(w))

    def test_goal_continuity_populated_chooser_is_not_a_blank_editor(self):
        w=dispatch.win.Window(10,20,30,"editor","Home")
        d=self.traffic()
        d.activated=d.speech=w
        node=Mock(CurrentName="Home",CurrentIsPassword=False,CurrentProcessId=w.pid,CurrentControlType=50032)
        tree=d.nav.tree
        tree.api.GetFocusedElement.return_value=node
        tree.find.side_effect=lambda root,role,**kw:[node] if role=="Button" else []
        with patch.object(dispatch.win,"front",return_value=w),patch.object(
                dispatch.win.Window,"current",return_value=True),patch.object(
                dispatch.rendered.Document,"detect",return_value=None),patch.object(
                dispatch.win,"shortcut") as send:
            self.assertEqual(d.new_document(dict(value="new",allow_discovery=1),False),("name_miss",))
            self.assertEqual(tree.api.GetFocusedElement.call_count,1)
            node.SetFocus.assert_not_called()
            send.assert_not_called()

    def test_capability_public_asset_origin_decode_and_setting_readback(self):
        from tentapilot import public_assets as assets
        from PIL import Image

        raw=io.BytesIO()
        Image.new("RGB",(1280,720)).save(raw,format="JPEG")
        data=raw.getvalue()
        with TemporaryDirectory() as scratch:
            path=Path(scratch).resolve()
            file=assets.store_image(data,path,lambda:True)
            self.assertEqual(file.read_bytes(),data)
            self.assertEqual(assets.store_image(data,path,lambda:True),file)
            self.assertIsNone(assets.store_image(data,path,lambda:False))
            for case in ("ok", "stale", "no_readback"):
                calls = []
                def spi(op, size, arg, flags):
                    calls.append(op)
                    if op == 115:
                        arg.value = str(file) if case == "ok" and 20 in calls else (
                            "new" if case == "stale" and len(calls) > 1 else "old")
                    return True
                with (
                    patch.object(assets, "store_image", return_value=file),
                    patch.object(navigation.win, "user", SimpleNamespace(SystemParametersInfoW=spi)),
                    patch.object(navigation.local.win32api, "GetSystemMetrics", return_value=1080),
                    patch.object(navigation.local.os, "startfile") as start,
                    patch.object(navigation.local, "until", side_effect=lambda valid, read, limit: read()),
                ):
                    self.assertEqual(navigation.local.wallpaper(lambda: True,selected=data), case == "ok")
                    self.assertEqual(calls.count(20), int(case != "stale"))
                    start.assert_not_called()

    def test_window_close_stays_on_observed_target_or_verified_focus(self):
        win = dispatch.win
        owner = win.Window(31, 42, 53, "studio", "Example")
        other = win.Window(61, 72, 83, "studio", "Example")
        for case in (
            "focus",
            "observed",
            "provider_gone",
            "released",
            "rebound",
            "changed",
            "expired",
            "modal",
            "declined",
            "limited",
            "hint",
            "interrupted",
        ):
            with (
                self.subTest(case=case),
                patch.object(win, "front", return_value=owner) as front,
                patch.object(win.gui, "IsWindow", return_value=False) as exists,
            ):
                d = self.traffic()
                d.speech = None
                d.activated = owner
                close = dict(action="close_window", value="current", token="a" * 32)
                self.assertTrue(dispatch.validate(close))
                if case != "focus":
                    d.bound = owner
                    close["observed_token"] = "b" * 32
                    view = dict(action="view_window", token="b" * 32, window_op="inspect", value="Controls")
                    self.assertEqual(d.perform(view, False), ("completed",))
                if case == "released":
                    d.bound = None
                elif case == "rebound":
                    front.return_value = d.bound = other
                elif case == "changed":
                    front.return_value = other
                elif case == "expired":
                    close["observed_token"] = "c" * 32
                elif case == "declined":
                    d.s.options["approval"] = True
                elif case == "limited":
                    d.s.access = dispatch.FULL_ACCESS - {"interact"}
                elif case == "hint":
                    d.nav.focus_hint = owner
                elif case == "interrupted":
                    d.hearing += 1
                provider = d.nav.tree.pattern.return_value
                provider.CurrentIsModal = case == "modal"
                if case == "provider_gone":
                    provider.Close.side_effect = dispatch.COMError(-2147220991, "Gone", None)
                result = d.perform(close, False)
                if case in ("focus", "observed", "provider_gone"):
                    self.assertEqual(result, ("completed",))
                    provider.Close.assert_called_once_with()
                    exists.assert_called_once_with(owner.hwnd)
                    if case == "observed":
                        self.assertEqual(d.perform(close, False), ("blocked",))
                        provider.Close.assert_called_once_with()
                else:
                    self.assertEqual(result, ("declined" if case == "declined" else "blocked",))
                    provider.Close.assert_not_called()

    def test_window_close_approval_is_pinned_to_the_displayed_target(self):
        from tentapilot import ui

        for current in (True, False):
            with (
                self.subTest(current=current),
                patch.object(ui, "Review") as review,
                patch.object(ui.win, "front") as front,
            ):
                target = front.return_value
                target.title = "Example"
                target.focus.return_value = current
                bar = Mock(choices=None)
                bar.s = Mock(options={"approval": True}, paused=False, stopping=False, generation=1)
                bar.s.reduce.return_value = "proposal"
                msg = dict(event="proposal", action="close_window", value="current", token="a" * 32)
                ui.Bar.worker_event(bar, msg)
                self.assertIn(target.title, review.call_args.args[1])
                review.call_args.args[2](True)
                target.focus.assert_called_once()
                if current:
                    bar.dispatch.submit.assert_called_once_with(msg, True)
                else:
                    bar.dispatch.submit.assert_not_called()
                    bar.s.write.assert_called_once_with(msg["token"] + " declined")

    def test_window_close_never_answers_save_prompt_or_retries(self):
        win = dispatch.win
        d = self.traffic()
        owner = d.speech = win.Window(12, 23, 34, "studio", "Example")
        provider = d.nav.tree.pattern.return_value
        provider.CurrentIsModal = False
        with (
            patch.object(win, "front", return_value=owner),
            patch.object(dispatch, "until", side_effect=lambda valid, check, timeout: valid() and check()),
            patch.object(win.gui, "IsWindow", return_value=True),
        ):
            self.assertEqual(
                d.perform(dict(action="close_window", value="current", token="a" * 32), False),
                ("unavailable",),
            )
        provider.Close.assert_called_once_with()
        self.assertEqual(len(provider.method_calls), 1)
        d.nav.tree.pattern.assert_called_once()

    def test_save_copy_reads_the_entire_document_without_touching_the_selection(self):
        from freefall.live import workspace

        win = dispatch.win
        for case in (
            "selected",
            "after_revision",
            "changed_selection",
            "not_multiline",
            "changed_document",
            "secret",
        ):
            with self.subTest(case=case), TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                d = self.traffic()
                owner = d.bound = d.speech = win.Window(31, 32, 33, "studio", "Working copy")
                d.trace = Mock()
                tree = d.nav.tree
                node = tree.api.GetFocusedElement.return_value
                node.CurrentHasKeyboardFocus = node.CurrentIsEnabled = True
                node.CurrentIsOffscreen = node.CurrentIsPassword = False
                node.CurrentName, node.CurrentControlType, node.CurrentNativeWindowHandle = (
                    "Notes",
                    50030,
                    773,
                )
                pattern = tree.pattern.return_value
                pattern.CurrentIsReadOnly = False
                selection = pattern.GetSelection.return_value
                selection.Length = 1
                caret = selection.GetElement.return_value
                caret.CompareEndpoints.return_value = 1
                caret.GetText.return_value = "Harbor"
                prefix = "Intro\n"
                contents = (
                    prefix + "Harbor\n\n" + ("api_key=example" if case == "secret" else "Bays and tides")
                )
                pattern.DocumentRange.GetText.side_effect = lambda _: next(reads)
                reads = iter([contents, prefix] * 12)
                identity = owner.key, (), tree.key(node)
                d.editor_stamp = dispatch.editor_evidence(
                    identity, (prefix, "Harbor", contents[len(prefix + "Harbor") :]), None
                )[1]

                d.caret = owner, tree.key(node)
                if case == "after_revision":
                    revised = d.editor_stamp[1]
                    d.editor_stamp = dispatch.editor_evidence(identity, ("Initial", ""), None)[1]
                    tree.find.return_value = []
                    d.edit_binding = dispatch.EditorBinding(
                        owner, identity, d.editor_stamp[1], (), (revised,)
                    )

                def probe(window, request, valid, edit=False):
                    self.assertEqual(window, owner)
                    self.assertEqual(request, dict(op="probe_document", child=773))
                    self.assertTrue(edit and valid())
                    if case == "changed_selection":
                        caret.CompareEndpoints.return_value = 0
                    if case == "changed_document":
                        pattern.DocumentRange.GetText.side_effect = iter([contents + " extra", prefix] * 4)
                    return int(case != "not_multiline")

                with (
                    patch.object(win, "front", return_value=owner),
                    patch.object(win, "native_edit", side_effect=probe) as observe,
                    patch.object(dispatch.local, "folder", return_value=root),
                ):
                    value = workspace.validate(dict(operation="save_copy", path="desktop/Report.txt"))
                    (reply,) = d.perform(dict(action="workspace", value=value, token="a" * 32), False)
                receipt = workspace.unpack(reply.split()[1])
                file = root / "Report.txt"
                success = case in ("selected", "after_revision")
                self.assertEqual(receipt.get("verified") == "save_copy", success, receipt)
                if case == "not_multiline":
                    self.assertEqual(receipt, dict(status="unsupported",
                        details=dict(no_write=True, capability="document_reader")))
                else:
                    self.assertNotIn("capability", receipt.get("details", {}))
                self.assertEqual(file.exists(), success)
                if file.exists():
                    self.assertEqual(file.read_bytes(), contents.encode())
                observe.assert_called_once()
                caret.Select.assert_not_called()
                pattern.DocumentRange.Select.assert_not_called()
                self.assertNotIn("Harbor", str(d.trace.call_args_list))

    def test_document_restore_needs_positive_shell_evidence(self):
        win = dispatch.win
        with (
            patch.object(win, "regular", return_value=True) as regular,
            patch.object(win, "user") as user,
            patch.object(win.gui, "GetClassName", return_value="WorkerW") as kind,
            patch.object(win.win32process, "GetWindowThreadProcessId", return_value=(1, 2)) as ids,
        ):
            user.GetShellWindow.return_value = 11
            user.GetForegroundWindow.return_value = 11
            self.assertTrue(win.desktop_active())
            user.GetForegroundWindow.return_value = 12
            self.assertTrue(win.desktop_active())
            ids.side_effect = [(2, 3), (1, 2)]
            self.assertFalse(win.desktop_active())
            kind.return_value = "Dialog"
            self.assertFalse(win.desktop_active())
            user.GetForegroundWindow.return_value = None
            self.assertFalse(win.desktop_active())
            user.GetForegroundWindow.return_value = 11
            regular.return_value = False
            self.assertFalse(win.desktop_active())

    def test_save_copy_reacquires_only_the_verified_document_after_focus_leaves(self):
        """Two utterances, a real exclusive file write, and synthetic foreground/UIA evidence."""
        from freefall.live import workspace

        win = dispatch.win
        for case in (
            "resume",
            "same_turn",
            "late_focus",
            "direct",
            "wrong_focus",
            "private",
            "changed_tab",
            "changed_text",
            "changed_control",
            "new_process",
            "stop",
            "lost_access",
            "occupied",
            "expired",
            "unrelated",
        ):
            with self.subTest(case=case), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                destination = root / "Field notes.txt"
                if case == "occupied":
                    destination.write_bytes(b"Original")
                owner = win.Window(14, 21, 31, "studio", "Draft")
                live = [owner]
                d = self.traffic()
                d.s.access = {"apps", "inspect", "read", "write"}
                d.output, d.trace = Mock(), Mock()
                tree = d.nav.tree
                node, tab = tree.api.GetFocusedElement.return_value, Mock()
                node.CurrentIsPassword, node.CurrentHasKeyboardFocus = False, True
                keys = {node: (8, 1), tab: (5, 2)}
                tree.key.side_effect = keys.get
                tree.find.return_value = [tab]
                tree.pattern.return_value.CurrentIsSelected = True
                document = ("North 🌿\n", "South\n")
                point = Mock(node=node, expected=document)
                point.multiline.return_value = True
                point.snapshot.side_effect = lambda **kw: point.expected
                token = "a" * 32

                def hear():
                    d.hearing += 1
                    for event in ("phase", "editor_probe"):
                        d._run(
                            4,
                            d.permission,
                            d.hearing,
                            dict(event=event, token=token, name="hearing"),
                            False,
                            d.hearing,
                            time.monotonic(),
                        )

                def leave(*args):
                    live[0] = None
                    return "completed"

                def restore(target, *, allow_title_change):
                    self.assertFalse(allow_title_change)
                    self.assertEqual(target, owner)
                    live[0] = owner
                    if case == "late_focus":
                        tree.api.GetFocusedElement.side_effect = [None, node]
                    if case == "changed_control":
                        keys[node] = (8, 7)
                    if case == "changed_tab":
                        keys[tab] = (5, 7)
                    if case == "changed_text":
                        point.expected = ("North 🌿\n", "Different\n")
                    if case == "stop":
                        d.revoke()
                    return owner

                d.nav.activate_app.side_effect = restore
                candidate = dispatch.replace(owner, born=32) if case == "new_process" else owner
                with (
                    patch.object(win, "front", side_effect=lambda: live[0]),
                    patch.object(win, "window", return_value=candidate),
                    patch.object(
                        win,
                        "desktop_active",
                        create=True,
                        side_effect=lambda: live[0] is None and case != "private",
                    ),
                    patch.object(win, "InsertionPoint", return_value=point),
                    patch.object(win, "revoke"),
                    patch.object(dispatch, "probe", return_value="editor"),
                    patch.object(dispatch.local, "run", side_effect=leave),
                    patch.object(dispatch.local, "folder", return_value=root),
                ):
                    hear()
                    self.assertTrue(d.editor_stamp)
                    if case != "direct":
                        show = dict(action="show_surface", value="desktop", token=token)
                        self.assertEqual(d.perform(show, False), ("completed",))
                        if case == "wrong_focus":
                            live[0] = dispatch.replace(owner, hwnd=84)
                        if case != "same_turn":
                            hear()
                        if case == "expired":
                            hear()
                        if case == "lost_access":
                            d.s.access.remove("apps")
                        if case == "unrelated":
                            d.perform(dict(action="start_timer", value="1", token=token), False)
                    value = workspace.validate(
                        dict(operation="save_copy", path="desktop/" + destination.name)
                    )
                    save = dict(action="workspace", value=value, token="b" * 32)
                    (result,) = d.perform(save, False)
                    if case in ("resume", "same_turn", "late_focus", "direct"):
                        self.assertTrue(result.startswith("files "), result)
                        proof = workspace.unpack(result.split()[1])
                        self.assertEqual(proof, dict(status="ok", verified="save_copy"))
                        self.assertEqual(destination.read_bytes(), "".join(document).encode())
                    elif case == "occupied":
                        self.assertEqual(destination.read_bytes(), b"Original")
                    else:
                        self.assertFalse(destination.exists(), result)
                    if case in (
                        "wrong_focus",
                        "private",
                        "new_process",
                        "lost_access",
                        "occupied",
                        "expired",
                        "unrelated",
                        "direct",
                    ):
                        d.nav.activate_app.assert_not_called()
                    if case in ("changed_control", "changed_tab", "occupied", "private", "stop"):
                        point.readable_document.assert_not_called()
                    self.assertNotIn("North", str(d.trace.call_args_list))
                    point.insert.assert_not_called()

    def test_prepared_app_handoff_refreshes_only_the_original_window(self):
        win = navigation.win
        for case in ("title", "focus", "replaced", "revoked"):
            with self.subTest(case=case):
                d = self.traffic()
                old = win.Window(81, 20, 61, "workbench", "Loading")
                live = win.Window(81, 20, 64 if case == "replaced" else 61, "workbench", "Draft")
                d.speech = old
                d.early_launch = (d.hearing, "workbench", old, None)
                if case == "focus":
                    live = old
                foreground = [live if case != "focus" else None]

                def activate(target):
                    self.assertEqual(target, live)
                    foreground[0] = target
                    return target

                d.nav.activate_app.side_effect = activate
                if case == "revoked":
                    d.serial += 1
                with (
                    patch.object(win, "front", side_effect=lambda: foreground[0]),
                    patch.object(win, "window", return_value=live),
                    patch.object(d, "remember_focus"),
                ):
                    result = d.perform(dict(action="open_app", value="Workbench", token="test"), False)
                d.nav.app.assert_not_called()
                self.assertIsNone(d.early_launch)
                if case in ("title", "focus"):
                    self.assertEqual(result, ("focused",))
                    self.assertEqual(d.activated, live)
                else:
                    self.assertNotEqual(result, ("focused",))
                    d.nav.activate_app.assert_not_called()
                    self.assertIsNone(d.activated)

    def test_standalone_work_checks_occupancy_and_binds_the_empty_target(self):
        win = dispatch.win
        for case in (
            "occupied",
            "blank",
            "selection",
            "changed",
            "field",
            "late_input",
            "wrong_focus",
            "denied",
        ):
            with self.subTest(case=case):
                d = self.traffic()
                w = win.Window(1, 2, 3, "workbench", "Journal")
                d.speech = w
                tree = d.nav.tree
                old = Mock(
                    CurrentControlType=50004 if case == "field" else 50030,
                    CurrentName="Text",
                    CurrentIsPassword=False,
                )
                new = Mock(CurrentControlType=50030, CurrentName="New", CurrentIsPassword=False)
                focus = tree.api.GetFocusedElement
                focus.return_value = old
                tree.key.side_effect = lambda node: (41, 3) if node is old else (41, 9)
                d.caret = (w, tree.key(old))
                source = ("existing", " notes")
                if case == "selection":
                    source = ("ex", "isti", "ng notes")
                if case == "blank":
                    source = ("", "\n")
                d.editor_stamp = dispatch.editor_evidence((w.key, (), tree.key(old)), source, None)[1]
                if case == "denied":
                    d.s.access = {"edit"}
                contents = {old: source, new: ("", "")}
                if case == "changed":
                    contents[old] = ("existing", " words")
                made, writes = [], []
                tree.find.side_effect = lambda root, role, **kw: [old, *made] if role == "TabItem" else []

                def shortcut(keys, valid):
                    if not valid():
                        return False
                    made.append(new)
                    focus.return_value = new
                    return True

                def point(tree, window, **kwargs):
                    node = focus.return_value
                    p = Mock(node=node, expected=contents[node])
                    p.snapshot.side_effect = lambda **kw: contents[node]
                    p.readable_document.return_value = case != "field"

                    def insert(text, valid, **kw):
                        if not valid():
                            return False
                        writes.append((node, text))
                        p.expected = contents[node] = (text, "")
                        return True

                    p.insert.side_effect = insert
                    return p

                with (
                    patch.object(win, "front", return_value=w),
                    patch.object(win, "shortcut", side_effect=shortcut),
                    patch.object(win, "InsertionPoint", side_effect=point),
                ):
                    result = d.perform(
                        dict(action="document_action", value="new", token="a" * 32, reuse_blank=1), False
                    )
                    if case in ("changed", "denied", "field"):
                        self.assertEqual(result, ("blocked",))
                        self.assertFalse(made or writes)
                        continue
                    self.assertEqual(result, ("completed",))
                    self.assertEqual(len(made), int(case != "blank"))
                    if case == "late_input":
                        contents[new] = ("somebody else", "")
                    if case == "wrong_focus":
                        contents[old] = ("", "")
                        focus.return_value = old
                    result = d.perform(
                        dict(action="insert_text", value="New work", token="b" * 32, empty_only=1),
                        case == "wrong_focus",
                    )
                    if case in ("late_input", "wrong_focus"):
                        self.assertEqual(result, ("blocked",))
                        self.assertFalse(writes)
                    else:
                        self.assertEqual(result, ("completed",))
                        self.assertEqual(writes, [(old if case == "blank" else new, "New work")])
                        if case != "blank":
                            self.assertEqual(contents[old], source)

    def test_capability_document_preparation_is_scoped_and_final_open_is_read_only(self):
        for case in ("matched", "interrupted", "switched", "approval", "denied", "late"):
            with self.subTest(case=case):
                d = self.traffic()
                w = navigation.win.Window(9, 10, 11, "workbench", "Sheet")
                d.speech, d.caret = w, (w, "start")
                d.rendered_scope = (d.hearing, d.permission, w, "start", (0, 3))
                page = Mock(key="start")
                page.read.return_value = (0, 3)
                d.s.options["approval"] = case == "approval"
                if case == "late":
                    d.s.phase = "thinking"
                if case == "switched":
                    page.key = "different"
                access = {"inspect","interact"} if case == "denied" else {"inspect","edit","interact"}
                msg = dict(target="new", token="a"*32, properties={})
                with (patch.object(navigation.win.Window,"current",return_value=True),
                      patch.object(dispatch.rendered.Document,"detect",return_value=page),
                      patch.object(navigation.win,"front",return_value=w),
                      patch.object(navigation.win,"shortcut") as keys):
                    if case == "interrupted":
                        d.document_lead = (d.hearing,d.permission,"new",None,None)
                    if case == "matched":
                        d.caret = (w,"blank")
                        d.document_lead = (d.hearing,d.permission,"new",d.caret,{})
                        page.key = "blank"
                        page.read.return_value = (0,0)
                    if case in ("interrupted","matched"):
                        result = d.new_document(dict(value="new",token=msg["token"]),False)
                        self.assertEqual(result, ("completed",) if case=="matched" else ("blocked",))
                    else:
                        d.prepare_document(msg,d.hearing,access)
                        self.assertIsNone(d.document_lead)
                    keys.assert_not_called()

    def test_discovered_blank_waits_for_live_rendered_surface_and_declines_changed_focus(self):
        for case in ("blank", "changed", "nonempty", "interrupted"):
            with self.subTest(case=case):
                d = self.traffic()
                w = navigation.win.Window(7, 13, 21, "workbench", "Page")
                d.bound = w
                tree = d.nav.tree
                tree.api.GetFocusedElement.return_value = Mock(
                    CurrentControlType=50025, CurrentName="Paper", CurrentIsPassword=False,
                    CurrentHasKeyboardFocus=True, CurrentIsEnabled=True, CurrentProcessId=w.pid)
                tree.pattern.return_value = None
                tree.key.return_value = "paper"
                page = Mock(key="other" if case=="changed" else "paper")
                page.read.return_value = (0,3) if case=="nonempty" else (0,0)
                page.current.return_value = case != "interrupted"
                with (patch.object(navigation.win.Window, "current", return_value=True),
                      patch.object(dispatch.rendered.Document, "detect", side_effect=[None, page]),
                      patch.object(navigation.win, "front", return_value=w),
                      patch.object(navigation.win, "shortcut") as shortcut):
                    result = d.new_document(dict(value="new", verify_blank=1, token="unit"), False)
                    self.assertEqual(result, ("completed",) if case=="blank" else ("blocked",))
                    if case=="blank":
                        self.assertEqual(d.caret, (w,"paper"))
                        self.assertEqual(d.rendered_scope[2:], (w,"paper",(0,0)))
                    else:
                        self.assertIsNone(d.caret)
                    shortcut.assert_not_called()

    def test_early_entry_targets_only_the_verified_new_native_document_once(self):
        for mode in ("ready","changed","stale","revoked","failed","denied","approval","late"):
            with self.subTest(mode=mode):
                d=self.traffic()
                d.trace=Mock()
                d.output=Mock()
                w=d.speech=d.activated=dispatch.win.Window(12,13,99,"folio","Untitled")
                d.caret=(w,(41,3))
                d.blank_token="a"*32
                d.document_lead=(d.hearing,d.permission,"new",d.caret,{})
                d.s.options["approval"]=mode=="approval"
                if mode=="late":d.s.phase="thinking"
                point=Mock(expected=("",""),value_only=False,verified_entry=None)
                d.editor_stamp=dispatch.editor_evidence((w.key,w.hosted,d.caret[1]),point.expected,None)[1]
                if mode=="changed":point.expected=("existing","")
                if mode=="revoked":d.serial+=1
                def insert(text,valid,*,bulk):
                    self.assertTrue(valid() and bulk)
                    point.expected=(text,"")
                    return mode!="failed"
                point.insert.side_effect=insert
                msg=dict(token="b"*32,target="entry",properties=dict(text="A\nB",
                    document="c"*32 if mode=="stale" else d.blank_token))
                access={"inspect","interact"} if mode=="denied" else {"inspect","edit","interact"}
                with (patch.object(dispatch.win,"front",return_value=w),
                      patch.object(dispatch.win.Window,"current",return_value=True),
                      patch.object(dispatch.win,"InsertionPoint",return_value=point)):
                    d.prepare_document(msg,d.hearing,access)
                    if mode in ("ready","failed"):
                        d.prepare_document(msg,d.hearing,access)
                        point.insert.assert_called_once()
                        d.output.assert_called_with("entry "+msg["token"]+(" ready" if mode=="ready" else " uncertain"))
                    else:
                        point.insert.assert_not_called()

    def test_destination_probe_observes_late_controls_and_stops_on_turn_change(self):
        for mode in ("ready", "late", "revoked", "denied"):
            with self.subTest(mode=mode):
                d=self.traffic()
                w=d.speech=Mock()
                w.current.return_value=True
                d.editor_result=Mock()
                d.remember_focus=Mock()
                d.trace=Mock()
                def changed(*args):
                    d.hearing+=1
                    return "editor"
                d.probe_surface=Mock(side_effect=changed if mode=="revoked" else
                    [None,"controls","editor"] if mode=="late" else ["editor"])
                d.destination_probe("a"*32,d.hearing,w,{"inspect"} if mode!="denied" else set())
                if mode in ("denied","revoked"):
                    d.editor_result.assert_not_called()
                else:
                    d.editor_result.assert_called_once_with("a"*32,w,"editor")
                self.assertEqual(d.probe_surface.call_count,dict(ready=1,late=3,denied=0,revoked=1)[mode])

    def test_new_document_waits_for_focus_and_never_replays_input(self):
        for case in ("delayed", "toolbar", "changed", "private"):
            with self.subTest(case=case):
                d = self.traffic()
                w = navigation.win.Window(9, 10, 11, "workbench", "Draft")
                d.activated = w
                tree = d.nav.tree
                tab = Mock(CurrentControlType=50019, CurrentName="Page", CurrentIsPassword=False, CurrentProcessId=w.pid)
                doc = Mock(
                    CurrentControlType=50030,
                    CurrentName="Draft",
                    CurrentIsPassword=False,
                    CurrentProcessId=w.pid,
                    CurrentIsOffscreen=False,
                )
                focus = tree.api.GetFocusedElement
                focus.return_value = tab
                if case == "delayed":
                    focus.side_effect = [None, doc, doc, doc, doc]
                elif case == "private":
                    tab.CurrentIsPassword = True
                doc.SetFocus.side_effect = lambda: setattr(focus, "return_value", doc)
                sent = []

                def find(root, role, **opts):
                    if role == "Document":
                        return [doc]
                    if role == "TabItem":
                        return [tab, Mock()] if sent else [tab]
                    return []

                tree.find.side_effect = find

                def shortcut(keys, valid):
                    if not valid():
                        return False
                    sent.append(keys)
                    return True

                with (
                    patch.object(navigation.win, "front", return_value=w),
                    patch.object(navigation.win.Window, "current", return_value=True) as current,
                    patch.object(navigation.win, "shortcut", side_effect=shortcut),
                    patch.object(
                        navigation.win, "InsertionPoint", return_value=SimpleNamespace(expected=("", ""))
                    ),
                ):
                    if case == "changed":
                        doc.SetFocus.side_effect = lambda: setattr(current, "return_value", False)
                    result = d.new_document(dict(value="new", token="unit"), False)
                success = case in ("delayed", "toolbar")
                self.assertEqual(result == ("completed",), success)
                self.assertEqual(sent, [(17, 78)] if success else [])
                self.assertEqual(doc.SetFocus.call_count, int(case in ("toolbar", "changed")))

    def test_permission_denial_is_enforced_even_for_approved_or_queued_operations(self):
        from freefall.live.workflow import OBSERVE_ACCESS, FULL_ACCESS

        d = self.traffic()
        d.s.access = OBSERVE_ACCESS
        token = "a" * 32
        d.library = Mock()
        for action, value in (
            ("personal_memory", "{}"),
            ("open_app", "Studio"),
            ("insert_text", "test"),
            ("start_timer", "1"),
            ("workspace", '{"operation":"create_folder"}'),
            ("window_input", "click"),
            ("close_tab", "current"),
            ("send_draft", "test"),
        ):
            for approved in (False, True):
                self.assertEqual(
                    d.perform(dict(action=action, value=value, token=token), approved), ("blocked",)
                )
        d.library.learn.assert_not_called()
        d.nav.app.assert_not_called()
        d.s.access = FULL_ACCESS - {"events"}
        with patch.object(dispatch.local, "info") as info:
            self.assertEqual(
                d.perform(dict(action="device_info", token=token, value="time"), True), ("blocked",)
            )
            info.assert_not_called()

    def test_independent_reads_overlap_and_keep_proposal_order(self):
        import threading

        d = self.traffic()
        gate = threading.Barrier(3, timeout=3)

        def measure(key):
            gate.wait()
            return "fact " + key

        keys = ["time", "storage", "uptime"]
        token = "a" * 32
        with patch.object(dispatch.local, "info", side_effect=measure) as read:
            for n, key in enumerate(keys):
                msg = dict(
                    token="abc"[n] * 32, action="device_info", value=key, read_group=token, read_keys=keys
                )
                self.assertEqual(d.perform(msg, False), ("fact " + key,))
            self.assertEqual(d.perform(msg, False), ("blocked",))
            self.assertEqual(read.call_count, 3)
        d.s.options["approval"] = True
        with patch.object(dispatch.local, "info", return_value="fact unknown") as read:
            self.assertEqual(d.perform(msg, False), ("declined",))
            self.assertEqual(d.perform(msg, True), ("fact unknown",))
            read.assert_called_once_with("uptime")

    def test_paced_writer_respects_speed_pause_conflicts_and_revoke(self):
        d = self.traffic()
        written = []
        point = Mock()
        point.insert.side_effect = lambda ch, valid: valid() and written.append(ch) is None

        def offer(name, value, token="a"):
            return d.perform(dict(token=token * 32, action=name, value=value), False)

        with (
            patch.object(dispatch.win, "front", return_value=d.speech),
            patch.object(dispatch.win, "InsertionPoint", return_value=point),
        ):
            self.assertEqual(offer("type_paced", "Private"), ("completed",))
            job = d.writer
            self.assertNotIn("Private", repr(job))
            d.advance(job)
            self.assertEqual(written, ["P"])
            self.assertEqual(offer("typing_control", "slower"), ("completed",))
            self.assertLess(job.speed, 1)
            self.assertEqual(offer("typing_control", "pause"), ("completed",))
            job.due = 0
            d.advance(job)
            self.assertEqual(offer("start_timer", "3"), ("completed",))
            self.assertEqual(offer("typing_control", "faster"), ("completed",))
            self.assertEqual(job.speed, 1)
            self.assertEqual(offer("typing_control", "resume"), ("completed",))
            d.advance(job)
            self.assertEqual(written, ["P", "r"])
            msg = dict(event="proposal", token="b" * 32, action="open_app", value="paint")
            d._run(4, 0, 1, msg, False, 6, time.monotonic())
            self.assertIsNotNone(d.waiting)
            d.nav.app.assert_not_called()
            d.revoke()
            job.due = 0
            d.advance(job)
            self.assertEqual(written, ["P", "r"])
            d.nav.app.assert_not_called()
            self.assertIsNone(d.waiting)

    def test_multiline_paced_checks_target_first_and_holds_on_change(self):
        d = self.traffic()
        point = Mock(expected=("existing", ""))
        point.multiline.return_value = True
        msg = dict(action="type_paced", value="a\n\nb", token="a" * 32, empty_only=1)
        with (
            patch.object(dispatch.win, "front", return_value=d.speech),
            patch.object(dispatch.win, "InsertionPoint", return_value=point),
        ):
            self.assertEqual(d.perform(msg, False), ("blocked",))
            point.multiline.assert_not_called()
            point.expected = ("", "")
            point.multiline.return_value = False
            self.assertEqual(d.perform(msg, False), ("blocked",))
            self.assertIsNone(d.writer)
            point.insert.assert_not_called()
            point.multiline.return_value = True
            self.assertEqual(d.perform(msg, False), ("completed",))
            job = d.writer
            point.insert.side_effect = [True, True, False]
            for _ in range(4):
                job.advance(d.valid, job.due)
            self.assertEqual([c.args[0] for c in point.insert.call_args_list], ["a", "\n", "\n"])
            self.assertEqual((job.state, job.position), ("held", 2))
            self.assertEqual(d.perform(msg, False), ("blocked",))

    def test_multiline_native_receipt_uses_text_only_and_preserves_neighbors(self):
        win = dispatch.win
        w = Mock(key=(1, 2, 3))
        node = Mock(CurrentNativeWindowHandle=5)
        point = object.__new__(win.InsertionPoint)
        point.window, point.node = w, node
        point.expected = ("before", "after")
        document = list(point.expected)
        point.snapshot = lambda: tuple(document)
        requests = []

        def native(window, request, valid, *, edit=False, character=False):
            self.assertIs(window, w)
            self.assertTrue(valid() and edit and not character)
            self.assertEqual((request["op"], request["child"]), ("insert_caret", 5))
            requests.append(request["text"])
            document[0] += request["text"] or ""
            return 1

        with patch.object(win, "front", return_value=w), patch.object(win, "native_edit", side_effect=native):
            self.assertTrue(point.multiline(lambda: True))
            self.assertTrue(point.insert("\n", lambda: True))
            self.assertTrue(point.insert("one\n\ntwo", lambda: True))
            self.assertEqual(point.expected, ("before\none\n\ntwo", "after"))
            document[1] = "changed"
            self.assertFalse(point.insert("\n", lambda: True))
            self.assertEqual(requests, [None, "\n", "one\n\ntwo"])

    def test_editor_size_survives_caption_refresh_only_for_same_document(self):
        """Run the shell's binding monitor while the action worker resolves its menu."""
        from freefall.live import selected_window as selected

        for change in (
            "caption",
            "tab",
            "editor",
            "silent_swap",
            "body",
            "process",
            "stop",
            "unknown_view",
            "revision",
            "revision_and_drift",
        ):
            with self.subTest(change=change):
                d = self.traffic()
                win = dispatch.win
                owner = win.Window(101, 201, 301, "workbench", "Loading")
                live = [owner]
                tree = d.nav.tree
                tab, node = Mock(), Mock()
                ids = {node: (6, 13), tab: (1, 9)}
                tree.key.side_effect = ids.get
                tree.find.return_value = [tab]
                tree.pattern.return_value.CurrentIsSelected = True
                original = ("Birch\n\n", "Pine")
                identity = owner.key, owner.hosted, ids[node]
                d.speech, d.caret = owner, (owner, ids[node])
                d.editor_stamp = dispatch.editor_evidence(identity, original, None)[1]
                d.output = lambda **kw: kw["shown"].set()
                d.trace = Mock()
                point = Mock(tree=tree, node=node, expected=original)
                point.snapshot.side_effect = lambda **kw: point.expected
                chosen = tree.pattern.return_value.GetSelection.return_value.GetElement.return_value
                chosen.GetAttributeValue.return_value = 11
                dll = Mock()
                dll.ff_current.return_value = dll.ff_control_bounds.return_value = 1
                window = selected.Window(dll)
                operations = []

                step = dict(op="edit", field="active editor", line=1, size="larger", role="display")
                if change in ("revision", "revision_and_drift"):
                    step["replacement"] = "Cedar"
                first = "rewrite" if "replacement" in step else "select"

                def select(target, raw, length):
                    self.assertEqual(json.loads(raw).get("select_result", False), first == "rewrite")
                    operations.append(first)
                    point.expected = ("", step.get("replacement", "Birch"), "\n\nPine")
                    return 1

                def scan(target, buf, capacity, query, length):
                    if query and operations == [first] and live[0] is owner and first == "select":
                        live[0] = dispatch.replace(owner, title="Working copy")
                        if change == "tab":
                            ids[tab] = (1, 21)
                        if change == "unknown_view":
                            tree.pattern.return_value.CurrentIsSelected = False
                        if change in ("editor", "silent_swap"):
                            ids[node] = (6, 22)
                            if change == "silent_swap":
                                live[0] = owner
                        if change == "body":
                            point.expected = ("", "Birch", "\n\nElm")
                        if change == "process":
                            live[0] = dispatch.replace(live[0], born=302)
                        if change == "stop":
                            d.revoke()
                        if d.bound is None or not d.bound_current(d.bound):
                            window.revoke()
                    items = [
                        dict(kind="group", label="Typography", _local=73, expanded="expand" in operations)
                    ]
                    data = json.dumps(items).encode()
                    buf[: len(data)] = data
                    return len(data)

                def expand(*args):
                    if first == "rewrite":
                        live[0] = dispatch.replace(owner, title="Updated")
                        if change == "revision_and_drift":
                            point.expected = ("", "Cedar", "\n\nElm")
                        if not d.bound_current(d.bound):
                            window.revoke()
                            return 0
                    operations.append("expand")
                    return 1

                def menu(target, choice=None):
                    if choice:
                        self.assertEqual(choice[0], "Display")
                        operations.append("choose")
                        chosen.GetAttributeValue.return_value = 18
                        return [dict(kind="option", label="Display", activated=True)]
                    window.refs = {"c2_1": ("Display", "option", (81, 3))}
                    return [dict(kind="option", label="Display", ref="c2_1")]

                dll.ff_edit.side_effect = select
                dll.ff_outline.side_effect = scan
                dll.ff_step_status.side_effect = expand
                window.transient_choices = menu
                with (
                    patch.object(win, "front", side_effect=lambda: live[0]),
                    patch.object(win, "InsertionPoint", return_value=point),
                    patch.object(win, "Tree", return_value=tree),
                    patch.object(win, "revoke"),
                ):
                    msg = dict(
                        action="edit_range", token="b" * 32, value="Format text", window_op="resize_text"
                    )
                    if first == "rewrite":
                        msg.update(value=selected.preview(step), edit_plan=step)
                    self.assertEqual(d.bind(msg), (owner.binding,))
                    window.bind(*owner.key)
                    result = window.perform(step)
                if change in ("caption", "revision"):
                    self.assertTrue(result, window.size_trace)
                    self.assertEqual(d.bound, live[0])
                    self.assertEqual(operations, [first, "expand", "choose"])
                    self.assertEqual(selected.size_evidence(window.controls, "larger"), (11, 18))
                else:
                    self.assertIsNone(result)
                    self.assertEqual(operations, [first])
                    expected = "different_editor" if change == "silent_swap" else "released"
                    self.assertEqual(window.size_trace["binding_exit"], expected)
                dll.ff_frame.assert_not_called()
                self.assertNotIn("Birch", str(window.size_trace))
                self.assertNotIn("Birch", repr(d.edit_binding))

    def test_observed_layout_label_is_checked_against_the_live_editor(self):
        from freefall.live import selected_window as selected

        win = dispatch.win
        owner = win.Window(91, 52, 63, "layout", "Sample")
        state = ("Draft: Blue Bay\n", "Elsewhere")
        plan = dict(
            op="edit", field="active editor", text="Draft: Blue Bay", replacement="Blue Bay", size="larger"
        )
        for case in (
            "match",
            "labelled_by",
            "renamed",
            "other_field",
            "lost_focus",
            "released",
            "changed",
            "secret",
            "stale",
        ):
            with self.subTest(case=case):
                d = self.traffic()
                d.caret = (owner, (41, 3))
                d.bound = d.speech = owner
                d.editor_stamp = dispatch.editor_evidence((owner.key, (), (41, 3)), state, None)[1]
                point = Mock(expected=state)
                node = point.node
                node.CurrentName = "Notes"
                node.CurrentIsPassword = False
                node.CurrentHasKeyboardFocus = True
                inspect = dict(action="view_window", token="a" * 32, value="Controls", window_op="inspect")
                edit = dict(
                    action="edit_range",
                    token="b" * 32,
                    value=selected.preview(plan),
                    window_op="resize_text",
                    edit_plan=plan,
                    editor_label="Notes",
                    observed_token=inspect["token"],
                )
                with (
                    patch.object(win, "front", return_value=owner),
                    patch.object(win, "InsertionPoint", return_value=point),
                    patch.object(win, "selected_views", return_value=()),
                ):
                    self.assertEqual(d.perform(inspect, False), ("completed",))
                    if case == "labelled_by":
                        node.CurrentName = ""
                        node.CurrentLabeledBy.CurrentName = "Notes"
                        node.CurrentLabeledBy.CurrentIsPassword = False
                    elif case == "renamed":
                        node.CurrentName = "Elsewhere"
                    elif case == "other_field":
                        d.nav.tree.key.return_value = (41, 4)
                    elif case == "lost_focus":
                        node.CurrentHasKeyboardFocus = False
                    elif case == "released":
                        d.bound = None
                    elif case == "changed":
                        point.expected = (state[0], "Revision")
                    elif case == "secret":
                        node.CurrentIsPassword = True
                    elif case == "stale":
                        edit["observed_token"] = "c" * 32
                    result = d.perform(edit, False)
                    if case in ("match", "labelled_by"):
                        self.assertEqual(result, ("completed",))
                        self.assertEqual(len(d.edit_binding.pending), 1)
                        self.assertEqual(d.perform(edit, False), ("blocked",))
                    else:
                        self.assertEqual(result, ("blocked",))
                    point.insert.assert_not_called()

    def test_editor_size_local_omission_binds_the_original_range_and_preserves_neighbors(self):
        from freefall.live import selected_window as selected

        win = dispatch.win
        owner = win.Window(14, 24, 34, "studio", "Draft")
        target = SimpleNamespace(hwnd=14, pid=24, started=34)
        step = dict(op="edit", field="active editor", line=2, omit="DRAFT", size="larger")
        original = ("First 🌿\n", "Draft: Blue Bay\nDraft: Blue Bay")
        result = ("First 🌿\n", "Blue Bay", "\nDraft: Blue Bay")
        predicted = win.expected_revisions(original, step, "resize_text", selected.preview(step))
        self.assertEqual(predicted, (dispatch.editor_evidence((), result, None)[1][1],))
        point = Mock(expected=original)
        point.snapshot.side_effect = lambda **kw: point.expected
        with (
            patch.object(win, "front", return_value=owner),
            patch.object(win, "InsertionPoint", return_value=point),
            patch.object(win, "Tree", return_value=point.tree),
        ):
            before, effect = win.editor_fingerprint(target, selected=False, prepare=step)
            self.assertNotIn("Blue Bay", repr(before))
            self.assertNotIn("Blue Bay", selected.preview(step))
            self.assertEqual(
                effect, dict(op="edit", field="active editor", line=2, size="larger", replacement="Blue Bay")
            )
            for changed in ("Draft: Draft", "Only Bay", "Draft"):
                point.expected = (original[0], changed + "\nDraft: Blue Bay")
                self.assertIsNone(win.editor_fingerprint(target, selected=False, prepare=step))
            point.insert.assert_not_called()

    def test_editor_size_revision_monitor_consumes_exact_states_in_order(self):
        from freefall.live import selected_window as selected

        owner = dispatch.win.Window(4, 8, 12, "workbench", "Draft")
        identity, views = (owner.key, (), (4, 5)), ((7, 9),)
        original = ("Rivière 🌿\n", "  Écho  \nÉcho")
        spaced = ("Rivière 🌿\n  Écho  \n\n", "Écho")
        revised = ("Rivière 🌿\n  ", "Chêne", "  \n\nÉcho")
        step = dict(
            op="edit", field="active editor", line=2, spacing="after", replacement="Chêne", size="larger"
        )
        preview = selected.preview(step)
        predict = dispatch.win.expected_revisions
        pending = predict(original, step, "resize_text", preview)
        self.assertEqual(len(pending), 2)
        stamp = dispatch.editor_evidence(identity, original, None)[1]
        start = dispatch.EditorBinding(owner, identity, stamp[1], views, pending)
        self.assertEqual(start.observe(identity, original, views), ("same_document", start))
        status, intermediate = start.observe(identity, spaced, views)
        self.assertEqual(status, "expected_edit")
        status, final = intermediate.observe(identity, revised, views)
        self.assertEqual(status, "expected_edit")
        self.assertEqual(start.observe(identity, revised, views), ("expected_edit", final))
        self.assertEqual(final.pending, ())
        self.assertEqual(final.observe(identity, revised, views), ("same_document", final))
        for wrong in (original, spaced, (*revised[:2], "  \n\nChêne")):
            self.assertEqual(final.observe(identity, wrong, views), ("different_document", None))
        # Correct words in a different place or a different tab cannot authorize the transfer.
        wrong = ("Rivière 🌿\n  Écho  \n\n", "Chêne")
        self.assertEqual(start.observe(identity, wrong, views), ("different_document", None))
        self.assertEqual(start.observe(identity, revised, ()), ("different_view", None))
        self.assertEqual(start.observe((), revised, views), ("different_editor", None))
        self.assertIsNone(predict(original, dict(step, line=3), "resize_text", preview))
        self.assertIsNone(predict(original, step, "layout_text", preview))
        self.assertIsNone(predict(original, dict(step, select_result=True), "resize_text", preview))
        ambiguous = dict(op="edit", field="active editor", text="Écho", replacement="Chêne", size="larger")
        self.assertIsNone(predict(original, ambiguous, "resize_text", selected.preview(ambiguous)))

    def test_document_revision_requires_the_observed_selection_and_document(self):
        from freefall.live import selected_window as selected

        d = self.traffic()
        win = dispatch.win
        owner = d.bound = d.speech = win.Window(81, 92, 73, "workbench", "Original")
        tree = d.nav.tree
        tree.find.return_value = []
        before = ("Atlas!\n", "Atlas!", "\nBody")
        point = Mock(node=Mock(), expected=before)
        ident = owner.key, owner.hosted, tree.key(point.node)
        d.caret = owner, ident[-1]
        d.editor_stamp = dispatch.editor_evidence(ident, before, None)[1]
        d.trace = Mock()
        step = dict(op="edit", field="active editor", line=2, replacement="Atlas")
        msg = dict(
            action="edit_range",
            token="d" * 32,
            value=selected.preview(step),
            window_op="edit",
            edit_plan=step,
        )
        with (
            patch.object(win, "front", return_value=owner),
            patch.object(win, "InsertionPoint", return_value=point) as read,
        ):
            self.assertEqual(d.perform(msg, False), ("completed",))
            self.assertIsNone(read.call_args.kwargs["selection"])
            binding = d.edit_binding
            self.assertIsNotNone(binding)
            expected = ("Atlas!\nAtlas", "\nBody")
            self.assertEqual(binding.observe(ident, expected, ())[0], "expected_edit")
            self.assertEqual(binding.observe(ident, expected, ((7,),))[0], "different_view")
            for wrong in (("Atlas\n", "Atlas!\nBody"), ("Atlas!\nAtlas", "\nUnexpected")):
                self.assertEqual(binding.observe(ident, wrong, ())[0], "different_document")
            fragment = dict(step, text="!", replacement="")
            self.assertEqual(
                win.expected_revisions(before, fragment, "edit", selected.preview(fragment)), binding.pending
            )
            self.assertEqual(d.perform(dict(msg, value="Other"), False), ("blocked",))
            for stale in (("", "Atlas!", "\nAtlas!\nBody"), ("Atlas!\n", "Atlas!", "\nEdited")):
                point.expected = stale
                self.assertEqual(d.perform(msg, False), ("blocked",))

    def test_editor_size_caption_poll_may_overlap_the_authorized_write(self):
        from freefall.live import selected_window as selected

        d = self.traffic()
        win = dispatch.win
        owner = win.Window(81, 92, 73, "workbench", "Original")
        revised = dispatch.replace(owner, title="Revised")
        tree, editor = d.nav.tree, Mock()
        tree.find.return_value = []
        ident = owner.key, owner.hosted, tree.key(editor)
        original = ("Quiet\n", "Open air")
        after = ("", "Still", "\nOpen air")
        point = Mock(node=editor, expected=original)
        d.speech, d.caret = owner, (owner, ident[-1])
        d.editor_stamp = dispatch.editor_evidence(ident, original, None)[1]
        d.output = lambda **kw: kw["shown"].set()
        step = dict(op="edit", field="active editor", word=1, replacement="Still", size="larger")
        msg = dict(
            action="edit_range",
            token="d" * 32,
            value=selected.preview(step),
            window_op="resize_text",
            edit_plan=step,
        )
        with (
            patch.object(win, "front", return_value=owner),
            patch.object(win, "InsertionPoint", return_value=point),
        ):
            self.assertEqual(d.bind(msg), (owner.binding,))
        with (
            patch.object(win, "front", return_value=revised),
            patch.object(win, "InsertionPoint", return_value=point),
        ):
            for unexpected in (("Still\n", "New text"), ("Other\n", "Open air")):
                point.snapshot.return_value = unexpected
                self.assertFalse(d.bound_current(owner))
                self.assertIs(d.bound, owner)
            point.snapshot.return_value = after
            self.assertTrue(d.bound_current(owner))
            self.assertEqual(d.edit_binding.pending, ())
            self.assertEqual(d.bound, revised)

    def test_editor_size_layout_safely_rebases_selected_document(self):
        from freefall.live import selected_window as selected

        win = dispatch.win
        owner = Mock(key=(1, 2, 3), program="journal", hosted=())
        document = ["Oak\n\nCedar\n", "Understory"]
        point = Mock()
        point.node.CurrentNativeWindowHandle = 71
        point.snapshot.side_effect = lambda **kw: tuple(document)
        point.unchanged.side_effect = lambda: point.expected == tuple(document)
        pattern = point.tree.pattern.return_value
        chosen = pattern.GetSelection.return_value.GetElement.return_value
        chosen.GetAttributeValue.return_value = 12
        nearby = pattern.DocumentRange.FindText.return_value
        nearby.GetText.return_value = "Understory"
        nearby.GetAttributeValue.return_value = 12

        def caret(*args, **kwargs):
            point.expected = tuple(document)
            return point

        writes = []

        def native(target, raw, length):
            request = json.loads(raw)
            writes.append(request["op"])
            if request["op"] == "insert_caret":
                self.assertEqual(request, dict(op="insert_caret", child=71, text="\n"))
                document[0] += "\n"
                return -2  # The readback, not a second write, resolves a lost receipt.
            self.assertEqual(request, dict(op="edit", field="active editor", line=2))
            self.assertEqual("".join(document), "Oak\n\nCedar\n\nUnderstory")
            document[:] = ["Oak\n\n", "Cedar", "\n\nUnderstory"]
            return 1

        dll = Mock()
        dll.ff_edit.side_effect = native
        dll.ff_current.return_value = dll.ff_control_bounds.return_value = 1
        window = selected.Window(dll)
        window.bind(*owner.key)
        step = dict(
            op="edit", field="active editor", text="Cedar", spacing="after", size="larger", role="section"
        )
        with (
            patch.object(win, "front", return_value=owner),
            patch.object(win, "InsertionPoint", side_effect=caret),
            patch.object(win, "Tree", return_value=point.tree),
        ):

            def rows(*args):
                window.refs = {"c1_1": ("Font size", "group", 72)}
                return [dict(kind="group", label="Font size", ref="c1_1", expanded=False)]

            def expanded(*args):
                options = ("14 pt", "16 pt", "24 pt")
                window.refs = {f"c2_{i}": (s, "option", (91, i)) for i, s in enumerate(options, 1)}
                window.controls = [dict(kind="option", label=o[0], ref=k) for k, o in window.refs.items()]
                return None, (0, 0)

            def popup(target, choice):
                self.assertEqual(choice[0], "16 pt")
                chosen.GetAttributeValue.return_value = 16
                return [dict(kind="option", label=choice[0], activated=True)]

            window.outline = rows
            window.expanded_choices = expanded
            window.transient_choices = popup
            dll.ff_step_status.return_value = 1
            self.assertTrue(window.perform(step))
            dll.ff_step_status.assert_called_once()
            self.assertEqual(json.loads(dll.ff_step_status.call_args.args[1]), dict(op="expand", text="Font size"))
            dll.ff_step_ref.assert_not_called()
            self.assertEqual(writes, ["insert_caret", "edit"])
            self.assertEqual(selected.size_evidence(window.controls, "larger"), (12, 16))
            self.assertTrue(window.size_trace["spacing_verified"])
            self.assertEqual(window.size_trace["nearby_points"], 12)
            self.assertEqual("".join(document), "Oak\n\nCedar\n\nUnderstory")
            nearby.Select.assert_not_called()
            dll.ff_step.assert_not_called()
            dll.ff_frame.assert_not_called()

    def test_editor_size_result_is_bound_to_position_and_content(self):
        win = dispatch.win
        owner = Mock(key=(4, 8, 12), program="journal", hosted=())
        target = SimpleNamespace(hwnd=4, pid=8, started=12)
        point = Mock(expected=("Juniper 🌿\n", "Juniper", "\nJuniper"))
        point.snapshot.side_effect = lambda **kw: point.expected
        selector = dict(field="active editor", offset=10, result="Juniper")
        pattern = point.tree.pattern.return_value
        pattern.GetSelection.return_value.GetElement.return_value.GetAttributeValue.return_value = 12
        with (
            patch.object(win, "front", return_value=owner),
            patch.object(win, "InsertionPoint", return_value=point),
            patch.object(win, "Tree", return_value=point.tree),
        ):
            proof = win.editor_fingerprint(target, selected=True, selector=selector)
            self.assertEqual(proof[2:4], ((10, 7), 12.0))
            self.assertNotIn("Juniper", repr(proof))
            for changed in (
                ("Juniper 🌿\nJuniper\n", "Juniper", ""),
                ("Juniper 🌿\n", "Cypress", "\nJuniper"),
            ):
                point.expected = changed
                self.assertIsNone(win.editor_fingerprint(target, selected=True, selector=selector))

    def test_shared_recovery_single_delta_preserves_unicode_and_resolves_new_range(self):
        from freefall.live import selected_window as selected
        from hashlib import sha256

        win = dispatch.win
        owner = Mock(key=(4, 8, 12), program="journal", hosted=())
        target = SimpleNamespace(hwnd=4, pid=8, started=12)
        for side, gap, pos, ordinal, delta in [
            ("before", "after", 3, 2, "Lumière\n\n"),
            ("after", "before", 7, 3, "\n\nLumière"),
        ]:
            source = "Ω\n\nLeaf\n石"
            step = dict(op="edit", field="active editor", line=2, insert_line="Lumière",
                        side=side, size="larger", spacing=gap)
            prior = source[:pos], source[pos:]
            point = Mock(expected=prior)
            point.node.CurrentNativeWindowHandle = 19
            point.snapshot.return_value = prior
            original = owner.key, sha256(source.encode()).digest(), None, None, False
            expected = sha256((prior[0] + delta + prior[1]).encode()).digest()
            self.assertEqual(win.expected_revisions(prior, step, "resize_text", selected.preview(step)),
                             (expected,))
            def insert(child, text):
                self.assertEqual((child, text), (19, delta))
                point.snapshot.return_value = prior[0] + text, prior[1]
                return 1
            with patch.object(win, "front", return_value=owner), patch.object(win, "Tree"), \
                    patch.object(win, "InsertionPoint", return_value=point):
                written, index, changed = win.ensure_spacing(target, step, original, lambda: True, insert)
                self.assertEqual((written[1], index, changed), (expected, ordinal, True))
                point.expected = point.snapshot.return_value
                self.assertIsNone(win.ensure_spacing(target, step, original, lambda: True, insert))
        self.assertIsNone(win.line_transition("Stone", dict(step, line=1, insert_line="Stone"), 0))
        self.assertIsNone(win.line_transition("Stone", step, 0))

    def test_shared_recovery_plain_revision_has_exact_native_range_and_no_retry(self):
        win = dispatch.win
        owner = Mock(key=(4, 8, 12), program="journal", hosted=())
        point = object.__new__(win.InsertionPoint)
        point.node = Mock(CurrentNativeWindowHandle=0)
        point.tree = Mock()
        point.tree.find.return_value = []
        point.window = owner
        state = ("Ω ", "blue", " leaf")
        point.snapshot = lambda **opts: state
        writes = []
        def write(current, step, ready, *, edit):
            nonlocal state
            self.assertTrue(ready() and edit)
            writes.append(step)
            state = ("Ω red", " leaf")
            return -2
        with patch.object(win, "front", return_value=owner), patch.object(win, "native_edit", side_effect=write):
            point.expected = state
            self.assertTrue(point.stage_revision("selection", (19,), None))
            self.assertFalse(point.replace_range("red\n", lambda: True))
            self.assertFalse(point.replace_range("red", lambda: False))
            self.assertTrue(point.replace_range("red", lambda: True))
            self.assertFalse(point.replace_range("red", lambda: True))
            point.expected = state = ("blue ", "blue", " leaf")
            self.assertTrue(point.stage_revision("selection", (19,), None))
            self.assertFalse(point.replace_range("red", lambda: True))
        self.assertEqual(writes, [dict(op="edit", field="active editor", text="blue", replacement="red")])

    def test_editor_size_spacing_never_duplicates_or_changes_neighbor(self):
        win = dispatch.win
        owner = Mock(key=(4, 8, 12), program="journal", hosted=())
        target = SimpleNamespace(hwnd=4, pid=8, started=12)
        step = dict(line=2, text="Cedar", spacing="before")
        point = Mock(expected=("Oak\n\nCedar", "\nRain"))
        point.unchanged.return_value = True
        insert = Mock()
        with (
            patch.object(win, "front", return_value=owner),
            patch.object(win, "InsertionPoint", return_value=point),
            patch.object(win, "Tree", return_value=point.tree),
        ):
            original = win.editor_fingerprint(target, selected=False)
            self.assertEqual(
                win.ensure_spacing(target, step, original, lambda: True, insert), (original, 2, False)
            )
            point.expected = ("Oak\nCedar", "\nRain")
            self.assertIsNone(win.ensure_spacing(target, step, original, lambda: True, insert))
            original = win.editor_fingerprint(target, selected=False)
            self.assertIsNone(win.ensure_spacing(target, step, original, lambda: False, insert))
            self.assertIsNone(
                win.ensure_spacing(target, dict(step, text="Pine"), original, lambda: True, insert)
            )
            self.assertIsNone(win.spacing_anchor("Oak\nOak", dict(text="Oak", spacing="before"), 0))
            insert.assert_not_called()
            point.node.CurrentNativeWindowHandle = 17
            point.snapshot.return_value = ("Oak\n", "Cedar\nRain")
            region = Mock()
            region.CompareEndpoints.return_value = 0
            with patch.object(win, "stored_text_range", return_value=region):

                def write(child):
                    self.assertEqual(child, 17)
                    point.snapshot.return_value = ("Oak\n\n", "Cedar\nChanged")
                    return 1

                insert.side_effect = write
                self.assertIsNone(win.ensure_spacing(target, step, original, lambda: True, insert))
                region.Select.assert_called_once()
                insert.assert_called_once()

    def test_editor_size_uses_fresh_snapshot_on_bound_followup(self):
        d = self.traffic()
        d.s.access = {"inspect", "edit", "interact"}
        w = d.bound = d.speech
        w.program, w.hosted, w.current = "journal", (), Mock(return_value=True)
        point = Mock(expected=("First\n\n", "Following text"))
        d.nav.tree.api.GetFocusedElement.return_value.CurrentIsPassword = False
        d.output = Mock()
        d.trace = Mock()
        token = "a" * 32

        def event(kind):
            d._run(
                d.generation,
                d.permission,
                d.hearing,
                dict(event=kind, name="hearing", token=token),
                False,
                1,
                time.monotonic(),
            )

        with (
            patch.object(dispatch.win, "front", return_value=w),
            patch.object(dispatch.win, "InsertionPoint", return_value=point),
            patch.object(dispatch, "probe", return_value="editor") as probe,
        ):
            event("phase")
            event("editor_probe")
            d.output.assert_called_with("editor " + token + " editor existing 3 3 1 14")
            msg = dict(action="edit_range", token=token, value="Format text", window_op="resize_text")
            self.assertEqual(d.perform(msg, False), ("completed",))
            point.expected = ("First\n\n", "Newer")
            self.assertEqual(d.perform(msg, False), ("blocked",))
            d.bound = Mock()
            event("editor_probe")
            probe.assert_called_once()

    def test_editor_size_measures_original_run_without_reselecting(self):
        win = dispatch.win
        doc = "Steps\n\nSteps\nBody"
        target = SimpleNamespace(hwnd=4, pid=8)
        owner = Mock(key=(4, 8, 12), program="journal", hosted=())
        point = Mock(expected=("Steps\n\n", "Steps", "\nBody"))
        point.snapshot.side_effect = lambda **opts: point.expected
        pattern = point.tree.pattern.return_value
        initial = pattern.GetSelection.return_value.GetElement.return_value
        initial.GetAttributeValue.return_value = 11
        with (
            patch.object(win, "front", return_value=owner),
            patch.object(win, "InsertionPoint", return_value=point),
            patch.object(win, "Tree", return_value=point.tree),
        ):
            self.assertTrue(win.selection_matches(point.expected, dict(field="active editor", line=2)))
            self.assertFalse(win.selection_matches(point.expected, dict(field="active editor", line=1)))
            self.assertFalse(win.selection_matches(point.expected, dict(field="active editor", text="Steps")))
            before = win.editor_fingerprint(target, selected=True)
            point.expected = (doc, "")
            first, second = Mock(), Mock()
            first.GetText.return_value = second.GetText.return_value = "Steps"
            second.GetAttributeValue.return_value = 16
            pattern.DocumentRange.FindText.side_effect = [first, second]
            pattern.DocumentRange.GetText.side_effect = ["", "Steps\r\n\r\n"]
            after = win.editor_fingerprint(target, selected=False, prior=before)
            self.assertEqual(after[:3], before[:3])
            self.assertEqual(after[3], 16)
            first.GetAttributeValue.assert_not_called()
            first.Select.assert_not_called()
            second.Select.assert_not_called()
            point.expected = (doc + "!", "")
            self.assertIsNone(win.editor_fingerprint(target, selected=False, prior=before)[3])
            self.assertEqual(pattern.DocumentRange.FindText.call_count, 2)

    def test_editor_size_handoff_checks_source_and_whole_line(self):
        d = self.traffic()
        w = d.speech
        w.hosted, w.program, w.current, w.binding = (), "journal", Mock(return_value=True), "bound 1 2 3"
        source = ("Juniper\n\n", "A record")
        key = (w.key, (), (41, 3))
        d.editor_stamp = dispatch.editor_evidence(key, source, None)[1]
        msg = dict(action="edit_range", token="a" * 32, value="Format text", window_op="resize_text")
        point = Mock(expected=source, tree=d.nav.tree)
        d.output = lambda **kwargs: kwargs["shown"].set()
        win = dispatch.win
        with (
            patch.object(win, "front", return_value=w),
            patch.object(win, "InsertionPoint", return_value=point),
            patch.object(win, "Tree", return_value=d.nav.tree),
        ):
            point.expected = ("Changed\n\n", source[1])
            self.assertEqual(d.perform(msg, False), ("blocked",))
            self.assertIsNone(d.bound)
            point.expected = source
            self.assertEqual(d.perform(msg, False), (w.binding,))
            self.assertIs(d.bound, w)
            target = SimpleNamespace(hwnd=1, pid=2)
            selected = d.nav.tree.pattern.return_value.GetSelection.return_value.GetElement.return_value
            selected.GetAttributeValue.return_value = 11.0
            for rest, whole in [("\n\nA record", True), (" and oak\n\nA record", False)]:
                point.expected = ("", "Juniper", rest)
                point.snapshot.return_value = point.expected
                witness = win.editor_fingerprint(target, selected=True)
                self.assertEqual(witness[2:], ((0, 7), 11.0, whole))

    def test_editor_edge_insertion_preserves_content_and_checks_target(self):
        win = dispatch.win
        body = "Day one \u2014 river\nDay two \u2014 mountain"
        for case in ("start", "end", "delayed", "changed", "moved", "lost_focus", "uncertain"):
            with self.subTest(case=case):
                d = self.traffic()
                w = d.speech
                w.hosted, w.current = (), Mock(return_value=True)
                w.program = "folio"
                key = (w.key, w.hosted, d.caret[1])
                point = object.__new__(win.InsertionPoint)
                point.window = w
                point.node = Mock(CurrentNativeWindowHandle=42)
                state = ("", body) if case == "end" else (body, "")
                d.editor_stamp = dispatch.editor_evidence(key, state, None)[1]
                if case == "changed":
                    state = ("X" + body[1:], "")
                point.expected = state
                point.snapshot = lambda **opts: state
                target = Mock()
                point.tree = Mock()
                point.tree.find.return_value = []
                point.tree.pattern.return_value.DocumentRange = target
                target.CompareEndpoints.return_value = 0
                position = "end" if case == "end" else "start"
                writes = []

                def select():
                    nonlocal state
                    if case == "lost_focus":
                        w.current.return_value = False
                    if case == "delayed":
                        old = [state]
                        point.snapshot = lambda **opts: old.pop() if old else state
                    if case == "moved":
                        state = (body[:3], body[3:])
                    else:
                        state = (body, "") if position == "end" else ("", body)

                def native(window, request, valid, *, edit=False):
                    nonlocal state
                    self.assertTrue(window is w and valid() and edit)
                    self.assertEqual(request["op"], "insert_caret")
                    self.assertNotIn("revision", request)
                    if request["text"] is not None:
                        writes.append(request["text"])
                        state = (state[0] + request["text"], state[1])
                        if case == "uncertain":
                            return -2
                    return 1

                target.Select.side_effect = select
                with (
                    patch.object(win, "front", return_value=w),
                    patch.object(win, "InsertionPoint", return_value=point),
                    patch.object(win, "native_edit", side_effect=native),
                ):
                    result = d.perform(
                        dict(action="insert_text", value="Field notes", position=position, token="a" * 32),
                        False,
                    )
                if case in ("changed", "moved", "lost_focus"):
                    self.assertEqual((result, writes), (("blocked",), []))
                    continue
                at_end = int(position == "end")
                target.MoveEndpointByRange.assert_called_once_with(1 - at_end, target, at_end)
                addition = "\nField notes" if at_end else "Field notes\n"
                self.assertEqual(writes, [addition])
                if case == "uncertain":
                    self.assertEqual(result, ("unavailable",))
                    self.assertIsNone(d.author)
                    continue
                self.assertEqual(result, ("completed",))
                left, right = (body, "") if at_end else ("", body)
                self.assertEqual("".join(state), left + addition + right)
                self.assertEqual(d.author.resolve(key, "".join(state)), (left, addition, right))

    def test_scoped_revision_uses_selection_or_document_without_any_authorship(self):
        win = dispatch.win
        w = Mock(key=(4, 8, 11))
        for scope, prior, target, expected in [
            ("selection", ("left ", "an old part", " right"), "an old part", ("left NEW", " right")),
            ("document", ("one\n", "two"), "one\ntwo", ("NEW", "")),
            ("document", ("one", " and ", "two"), "one and two", ("NEW", "")),
        ]:
            with self.subTest(scope=scope):
                point = object.__new__(win.InsertionPoint)
                point.node = Mock(CurrentNativeWindowHandle=71)
                point.tree = Mock()
                point.tree.find.return_value = []
                point.window = w
                state = point.expected = prior
                point.snapshot = lambda **opts: state
                self.assertTrue(point.stage_revision(scope, (12,), None))
                writes = []

                def send(window, request, valid, *, edit=False):
                    nonlocal state
                    self.assertTrue(valid() and edit)
                    self.assertEqual(request["revision"]["target"], target)
                    writes.append(request["text"])
                    state = expected
                    return 1

                with (
                    patch.object(win, "front", return_value=w),
                    patch.object(win, "native_edit", side_effect=send),
                ):
                    self.assertTrue(point.insert("NEW", lambda: True, bulk=True))
                self.assertEqual(point.expected, expected)
                self.assertEqual(writes, ["NEW"])
                self.assertIsNone(point.revision)

    def test_previous_is_a_checked_span_not_a_document_or_a_writing_requirement(self):
        identity = ((1, 2, 3), (), (9, 6))
        state = ("user note\ndelta", "\nuntouched")
        stamp = dispatch.AuthoredSpan.capture(identity, state, 5)
        self.assertNotIn("delta", repr(stamp))
        self.assertEqual(dispatch.editor_evidence(identity, state, stamp)[0], "partial")
        self.assertEqual(dispatch.editor_evidence(identity, ("delta", ""), None)[0], "existing")
        self.assertEqual(dispatch.editor_evidence(identity, ("", "delta", ""), None)[0], "selection")
        point = object.__new__(dispatch.win.InsertionPoint)
        point.expected = state
        self.assertFalse(point.stage_revision("previous", ((7,),), stamp))
        point.expected = ("user note\ndelta", "\nother")
        self.assertFalse(point.stage_revision("previous", identity, stamp))
        point.expected = state
        self.assertTrue(point.stage_revision("previous", identity, stamp))
        self.assertEqual(
            point.revision, dict(before="user note\n", target="delta", after="\nuntouched", selection=False)
        )

    def test_editor_probe_emits_only_structural_caret_information(self):
        d = self.traffic()
        w = d.speech
        w.program, w.hosted = "workbench", ()
        point = Mock(expected=("personal text\n", ""))
        with patch.object(dispatch.win, "InsertionPoint", return_value=point):
            d.editor_result("a" * 32, w, "editor")
        self.assertEqual(d.results.get_nowait().lines, ("editor " + "a" * 32 + " editor existing 2 2 1 0",))
        self.assertNotIn("personal text", repr(d.editor_stamp))
        self.assertEqual(dispatch.caret_geometry(("a", "bc\ndef")), "1 2 2 2")
        self.assertEqual(dispatch.caret_geometry(("a", "bc", "d")), "")

    def test_clear_declines_changed_document_even_when_focus_is_unchanged(self):
        d = self.traffic()
        key = (d.speech.key, (), (41, 3))
        d.editor_stamp = dispatch.editor_evidence(key, ("older", ""), None)[1]
        msg = dict(action="insert_text", token="f" * 32, value="", replace="document")
        self.assertTrue(dispatch.validate(msg))
        self.assertFalse(dispatch.validate(dict(msg, replace="unknown")))
        self.assertFalse(dispatch.validate(dict(msg, action="type_paced")))
        point = Mock(expected=("newer", ""))
        with (
            patch.object(dispatch.win, "front", return_value=d.speech),
            patch.object(dispatch.win, "InsertionPoint", return_value=point),
        ):
            self.assertEqual(d.perform(msg, False), ("blocked",))
            point.insert.assert_not_called()
            point.multiline.assert_not_called()
        d.revoke()
        self.assertIsNone(d.author)
        self.assertIsNone(d.editor_stamp)

    def test_multiline_direct_cannot_retarget_or_replay_uncertain_input(self):
        d = self.traffic()
        msg = dict(action="insert_text", token="a" * 32, value="new\ntext")
        point = Mock()
        point.multiline.return_value = True
        point.insert.return_value = False
        with (
            patch.object(dispatch.win, "front", return_value=d.speech),
            patch.object(dispatch.win, "InsertionPoint", return_value=point),
        ):
            d.nav.tree.key.return_value = (41, 4)
            self.assertEqual(d.perform(msg, False), ("blocked",))
            point.insert.assert_not_called()
            d.nav.tree.key.return_value = (41, 3)
            self.assertEqual(d.perform(msg, False), ("unavailable",))
            point.insert.assert_called_once_with(msg["value"], d.valid, bulk=True)
            self.assertIsNone(d.writer)

    def test_paced_release_depends_on_verified_last_key(self):
        for verified in (False, True):
            d = self.traffic()
            d.writer_token, d.writer_turn = "a" * 32, 4
            point = Mock()
            point.insert.return_value = verified
            job = d.writer = dispatch.PacedTyping(point, "X")
            d.nav.app.return_value = "completed"
            msg = dict(event="proposal", token="c" * 32, action="focus_window", value="Sheet")
            d._run(4, 0, 1, msg, False, 7, time.monotonic())
            d.nav.app.assert_not_called()
            with patch.object(dispatch.win, "front", return_value=None):
                d.advance(job)
                d.advance(job)
            point.insert.assert_called_once()
            self.assertEqual(d.nav.app.call_count, int(verified))
            self.assertIsNone(d.writer)
            self.assertEqual(job.state, "finished" if verified else "held")

    def test_joint_browser_read_prunes_content_and_rechecks_selection(self):
        win = navigation.win
        tree = object.__new__(win.Tree)
        tree.api = Mock()
        tree.typ = SimpleNamespace(UIA_DocumentControlTypeId=50030,UIA_SelectionItemIsSelectedPropertyId=30079)
        def element(role, label):
            return Mock(CurrentControlType=role, CurrentIsOffscreen=False, CurrentIsPassword=False, CurrentName=label)
        root, tab = element(50032,"Window"), element(50019,"Sheet")
        side, page = element(50030,"Side"), element(50030,"Sheet")
        tree.root = lambda w: root
        tree.key = id
        tree.api.CompareElements.side_effect = lambda a,b:a is b
        tree.api.GetFocusedElement.return_value = None
        tree.inside = lambda *args:False
        tree.pattern = Mock(return_value=SimpleNamespace(CurrentIsSelected=True))
        walk = tree.api.CreateTreeWalker.return_value
        walk.GetFirstChildElement.side_effect = {root:side, tab:page}.__getitem__
        walk.GetNextSiblingElement.side_effect = {side:tab,tab:None,page:None}.__getitem__
        walk.GetParentElement.side_effect = {side:root,tab:root,page:tab}.__getitem__
        window = SimpleNamespace(program="chrome", title="Sheet - Browser", current=lambda:True)
        self.assertIs(tree.document(window), page)
        self.assertEqual(tree.api.CreateTreeWalker.call_count, 1)
        tree.pattern.return_value.CurrentIsSelected = False
        self.assertIsNone(tree.document(window))
        self.assertEqual(tree.api.CreateTreeWalker.call_count, 2)

    def test_active_document_disambiguates_side_pane_without_assuming_order(self):
        win = navigation.win
        tree = Mock()
        page = SimpleNamespace(CurrentName="Worksheet")
        other = SimpleNamespace(CurrentName="Tools")
        tab = SimpleNamespace(CurrentName="Worksheet - Group: Examples")
        tree.pattern.return_value = SimpleNamespace(CurrentIsSelected=True)
        tree.inside.return_value = False
        tree.api.GetFocusedElement.return_value = None
        window = SimpleNamespace(program="chrome", title="Worksheet - Chrome", current=lambda: True)
        for docs in ([page, other], [other, page]):
            tree.find.side_effect = [docs, [tab]]
            self.assertIs(win.Tree.document(tree, window), page)
        other.CurrentName = "Worksheet"
        tree.find.side_effect = [[other, page], [tab]]
        self.assertIsNone(win.Tree.document(tree, window))
        self.assertTrue(navigation.display_matches("example.test/page", "https://www.example.test/page"))
        self.assertFalse(navigation.matches("https://example.test/page", "https://www.example.test/page"))
        self.assertFalse(
            navigation.display_matches("example.test.fake/page", "https://www.example.test/page")
        )

    def test_anonymous_editor_binds_fields_by_capability_not_order_or_text(self):
        tree = object.__new__(editors.win.Tree)

        def control(label, kind, props):
            return SimpleNamespace(
                CurrentName=label,
                CurrentAriaRole=kind,
                CurrentIsEnabled=True,
                CurrentIsKeyboardFocusable=True,
                CurrentAriaProperties=props,
            )

        group = control("Example", "dialog", "")
        title = control("A", "textbox", "multiline=false")
        body = control("B", "textbox", "multiline=true")
        entry = control("C", "combobox", "haspopup=listbox")
        trigger = control("Create new report", "button", "")
        rows = {"ComboBox": [entry], "Edit": [body, title], "Window": [group], "Button": [trigger]}
        tree.find = lambda root, kind, **kwargs: rows[kind]
        tree.pattern = lambda item, kind: SimpleNamespace(CurrentIsReadOnly=False)
        self.assertIs(tree.authoring_action(group, {"report"}), trigger)
        self.assertEqual(editors.editors(tree, object()), [group])
        self.assertEqual(tree.form_controls(group, "short"), [title])
        self.assertEqual(tree.form_controls(group, "long"), [body])
        self.assertEqual(tree.form_controls(group, "selector"), [entry])
        rows["Edit"].append(control("D", "textbox", "multiline=false"))
        rows["Button"].append(control("New report", "button", ""))
        self.assertEqual(editors.editors(tree, object()), [])
        self.assertIsNone(tree.authoring_action(group, {"report"}))

    def test_external_list_requires_link_and_focus_and_commit_requires_local_token(self):
        tree = object.__new__(editors.win.Tree)

        def elem(role):
            return SimpleNamespace(
                CurrentAriaRole=role,
                CurrentIsPassword=False,
                CurrentIsOffscreen=False,
                CurrentIsEnabled=True,
                CurrentControlType=50008,
                CurrentAriaProperties="",
            )

        root, box, wrapper, choices, entry, focus, outsider, token = map(
            elem, ("document", "listbox", "list", "listbox", "combobox", "option", "option", "option")
        )
        parents = {
            id(wrapper): root,
            id(choices): wrapper,
            id(focus): choices,
            id(outsider): root,
            id(entry): box,
            id(token): box,
            id(box): root,
        }
        api = tree.api = Mock()
        api.ControlViewWalker.GetParentElement.side_effect = lambda n: parents.get(id(n))
        api.CompareElements.side_effect = lambda a, b: a is b
        api.GetFocusedElement.return_value = focus
        entry.CurrentControllerFor = SimpleNamespace(Length=1, GetElement=lambda i: wrapper)
        contents = {id(wrapper): [choices], id(choices): [focus], id(box): [token]}
        tree.find = lambda n, *a, **kw: contents[id(n)]
        tree.value = lambda n: ""
        self.assertEqual(tree.linked_choices(entry, root), [focus])
        api.GetFocusedElement.return_value = outsider
        self.assertEqual(tree.linked_choices(entry, root), [])
        api.GetFocusedElement.return_value = focus
        entry.CurrentControllerFor = None
        self.assertEqual(tree.linked_choices(entry, root), [])
        entry.CurrentAriaProperties = "expanded=false"
        focus.CurrentAriaProperties = token.CurrentAriaProperties = "readonly=true"
        self.assertFalse(tree.selection_item(entry, focus))
        self.assertTrue(tree.selection_item(entry, token))
        contents[id(box)].append(elem("option"))
        self.assertFalse(tree.selection_item(entry, token))
        contents[id(box)].pop()
        entry.CurrentAriaProperties = "expanded=true"
        self.assertFalse(tree.selection_item(entry, token))

    def test_relisten_before_picker_and_only_accept_the_live_target(self):
        main, other = "harperwren42@example.test", "sample@other.test"
        window = SimpleNamespace(key=41, current=lambda: True, focus=Mock(side_effect=AssertionError))
        nav = navigation.Navigator(None, lambda: True, Mock())
        nav.picker = Mock(side_effect=AssertionError)
        path = "chrome\n" + "https://workspace.example.org/"
        for names, owner, expected in [
            ([main, other], main, "focused account"),
            ([other, main], other, "no_account"),
            ([main, "harperwren84@other.test"], main, "no_account"),
            ([main, other], other, "no_account"),
        ]:
            nav.tabs = lambda *args: [
                navigation.Tab(window, None, "", i == 0, n) for i, n in enumerate(names)
            ]
            nav.verified_owner = lambda w: owner
            self.assertEqual(
                nav.navigation("open_website", path + "\nHarbour", navigation_only=1, can_review_target=1),
                "no_account",
            )
            self.assertEqual(
                nav.navigation(
                    "open_website", path + "\nHarper Rain", navigation_only=1, reviewed_name=1, observe_only=1
                ),
                expected,
            )
            self.assertEqual(bool(nav.mailbox), expected == "focused account")
        self.assertFalse(window.focus.called or nav.picker.called)

    def test_relisten_is_read_only_for_unrelated_window_names_and_replaced_windows(self):
        active = SimpleNamespace(
            name="Maple Studio", key=11, current=lambda: True, focus=Mock(side_effect=AssertionError)
        )
        other = SimpleNamespace(name="Design", key=12, current=lambda: False)
        nav = navigation.Navigator(None, lambda: True, Mock())

        def check():
            return nav.app(
                "focus_window", "Maple Studio", reviewed=True, navigation_only=True, observe_only=True
            )

        with patch.object(navigation.win, "windows", return_value=[active, other]):
            self.assertEqual(check(), "completed")
        replacement = SimpleNamespace(name=active.name, key=21, current=lambda: True)
        with patch.object(navigation.win, "windows", side_effect=[[active, other], [replacement, other]]):
            self.assertEqual(check(), "name_miss")
        active.focus.assert_not_called()

    def test_stage_bound_edit_rechecks_a_late_selection_without_retyping(self):
        nav = SimpleNamespace(tree=None, valid=lambda: True, trace=Mock())
        adapter = editors.Editors(nav, None)
        editor = FakeEditor()
        adapter.find = Mock(return_value=(editor, False))
        adapter.stage = "2" * 32
        query = "harborstone@example.org"
        proof = adapter.evidence = Evidence(editor.identity, created=True)
        proof.unresolved.add("recipient")
        proof.held.add("recipient")
        proof.missing["recipient"] = query
        editor.data["recipient"] = "harbor.stone@example.org"
        editor.committed_selection = Mock(return_value=editor.data["recipient"])
        event = dict(
            action="edit_draft",
            prepared_stage="7" * 32,
            contact_check=query,
            contact_only=1,
            value=json.dumps(dict(mode="new", subject="Ideas", body="Notes")),
        )
        self.assertEqual(adapter.perform(event), "blocked")
        adapter.find.assert_not_called()
        event["prepared_stage"] = adapter.stage
        self.assertEqual(adapter.perform(event), "draft ok 7")
        self.assertEqual(adapter.find.call_args.kwargs["pinned"], editor.identity)
        self.assertTrue(adapter.find.call_args.kwargs["bound"])
        self.assertFalse(proof.missing or proof.held or editor.lookups)
        self.assertEqual(editor.writes, [dict(subject="Ideas", body="Notes")])

    def test_late_selection_cannot_transfer_to_changed_editor_or_wrong_identity(self):
        obj = FakeEditor()
        proof = Evidence(obj.identity)
        proof.unresolved.add("recipient")
        proof.missing["recipient"] = "harborstone@example.org"
        obj.committed_selection = Mock(return_value="harbor.stone@example.org")
        obj.data["recipient"] = "other@example.org"
        self.assertFalse(proof.reconcile(obj, "recipient", proof.missing["recipient"], lambda: True))
        obj.identity += 1
        obj.data["recipient"] = obj.committed_selection.return_value
        self.assertFalse(proof.reconcile(obj, "recipient", proof.missing["recipient"], lambda: True))
        self.assertFalse(proof.verified)
        self.assertIn("recipient", proof.unresolved)

    def test_acknowledgement_survives_replaced_picker_not_revocation(self):
        pipe = Mock()
        focus = True

        def read(timeout, valid):
            nonlocal focus
            if pipe.write.call_count == 1:
                return {"status": "ready", "contactMatch": 1}
            focus = False
            if not valid():
                raise TimeoutError
            return {"status": "ok", "code": 1, "rows": []}

        pipe.read.side_effect = read
        result = chrome.request(
            pipe,
            "https://example.org",
            "Example",
            chrome.payload(dict(op="contact")),
            lambda: focus,
            lambda: True,
        )
        self.assertEqual(result["status"], "ok")
        self.assertFalse(focus)
        self.assertEqual(pipe.write.call_count, 2)

    def browser_arrival(self, fault="", *, same_site=True):
        """A synthetic tab provider replaces its objects when the selection commits."""
        d = self.traffic()
        d.output, d.trace, d.s.log.pending = Mock(), Mock(), None
        tree = d.nav.tree
        d.nav = nav = navigation.Navigator(tree, d.valid, d.trace)
        w = navigation.win.Window(20, 22, 24, "firefox", "Earlier")
        after = dispatch.replace(w, title="Later")
        state = SimpleNamespace(
            front=w,
            selected=False,
            address="https://board.example.org/" if same_site else "https://app.example.org/",
            label="Updates | cedarcloud42@example.org | Board",
            key=(88,),
            scans=0,
            reads=0,
        )
        stale = navigation.COMError(-2147220991, "private provider detail", None)
        item = SimpleNamespace(CurrentName=state.label, key=state.key)
        choice = Mock(CurrentIsSelected=False)
        tree.key.side_effect = lambda e: e.key
        tree.inside.return_value = True
        nav.focus = Mock(return_value=True)
        nav.picker = Mock(side_effect=AssertionError)
        nav.outside = Mock(return_value=True)
        nav.location = lambda owner: state.address
        tree.address.side_effect = lambda owner: state.address

        def tab():
            return SimpleNamespace(CurrentName=state.label, key=state.key)

        def tabs(*args, **kw):
            state.scans += 1
            if fault == "scan" and state.scans == 2:
                raise stale
            node = tab() if state.selected else item
            return [
                navigation.Tab(
                    state.front, node, node.CurrentName, state.selected, navigation.account(node.CurrentName)
                )
            ]

        def select():
            state.selected, state.front = True, after
            if fault == "stop":
                d.serial += 1
            if fault == "window":
                state.front = dispatch.replace(after, born=999)
            if fault == "account":
                state.label = "Updates | other@example.org | Board"
            if fault == "tab":
                state.key = (101,)
            if fault in {"select", "stop", "window", "account", "tab"}:
                raise stale

        def rows(root, role, **kwargs):
            state.reads += 1
            if fault == "read" and state.reads == 1:
                raise stale
            return [tab()] if role == "TabItem" else []

        choice.Select.side_effect = select
        tree.pattern.side_effect = lambda node, kind: (
            choice if node is item else Mock(CurrentIsSelected=state.selected)
        )
        tree.find.side_effect = rows
        nav.tabs = tabs
        msg = dict(
            event="proposal",
            action="open_website",
            token="a" * 32,
            value="default\nhttps://board.example.org/\nCedar Cloud",
            navigation_only=1,
            can_review_target=1,
        )
        return d, state, choice, msg, stale

    def test_navigation_receipt_survives_stale_objects_without_reselecting(self):
        for fault in ("scan", "select", "read", "editor"):
            with self.subTest(fault=fault):
                d, state, choice, msg, stale = self.browser_arrival(fault)
                if fault == "editor":
                    msg.pop("navigation_only")
                    msg.pop("can_review_target")
                with (
                    patch.object(navigation.win, "front", side_effect=lambda: state.front),
                    patch.object(dispatch, "probe", side_effect=stale) as hint,
                    patch.object(navigation.local, "launch", side_effect=AssertionError),
                ):
                    d._run(d.generation, d.permission, d.hearing, msg, False, 1, time.monotonic())
                self.assertEqual(hint.call_count, int(fault == "editor"))
                d.output.assert_called_once_with(msg["token"] + " focused account")
                choice.Select.assert_called_once()
                d.nav.picker.assert_not_called()
                self.assertEqual(d.nav.mailbox, (state.front, "cedarcloud42@example.org"))
                self.assertNotIn("private provider detail", str(d.trace.call_args_list))

    def test_navigation_receipt_stays_unverified_when_target_changes(self):
        for fault in ("stop", "window", "account", "tab"):
            with self.subTest(fault=fault):
                d, state, choice, msg, _ = self.browser_arrival(fault)

                def poll(valid, read, *args):
                    return read() if valid() else None

                with (
                    patch.object(navigation.win, "front", side_effect=lambda: state.front),
                    patch.object(navigation, "until", side_effect=poll),
                    patch.object(navigation.local, "launch", side_effect=AssertionError),
                ):
                    d._run(d.generation, d.permission, d.hearing, msg, False, 1, time.monotonic())
                if fault == "stop":
                    d.output.assert_not_called()
                else:
                    d.output.assert_called_once_with(msg["token"] + " mail_unverified")
                choice.Select.assert_called_once()
                self.assertIsNone(d.nav.mailbox)

    def test_dependent_route_uses_exact_identity_and_checks_the_selected_origin_once(self):
        for change in (False,True):
            d,state,choice,msg,_=self.browser_arrival("select",same_site=False)
            msg.pop("navigation_only")
            msg.pop("can_review_target")
            msg["dependent_target"]=1
            with (patch.object(navigation.win,"front",side_effect=lambda:state.front),
                  patch.object(navigation.local,"launch",side_effect=AssertionError)):
                clipped=dict(msg,value=msg["value"].rsplit(" ",1)[0])
                self.assertEqual(d.perform(clipped,False),("check_name",))
                d.nav.focus.assert_not_called()
                choice.Select.assert_not_called()
                shaped=dict(msg,token="c"*32,reviewed_name=1)
                self.assertEqual(d.perform(shaped,False),("check_site",))
                if change:state.key=(77,)
                confirm=dict(msg,token="b"*32,verify_site=shaped["token"],reviewed_name=1,
                             navigation_only=1,observe_only=1,value="default\n"+state.address+"\nCedar Cloud")
                self.assertEqual(d.perform(confirm,False),("mail_unverified" if change else "focused account",))
                self.assertEqual(d.perform(confirm,False),("blocked",))
                choice.Select.assert_called_once()
                d.nav.picker.assert_not_called()

    def test_dependent_read_cannot_substitute_another_identity_during_speech_review(self):
        d,state,choice,msg,_=self.browser_arrival("select",same_site=False)
        msg.pop("navigation_only")
        msg.pop("can_review_target")
        msg["dependent_target"]=1
        with (patch.object(navigation.win,"front",side_effect=lambda:state.front),
              patch.object(navigation.local,"launch",side_effect=AssertionError)):
            self.assertEqual(d.perform(dict(msg,value=msg["value"].rsplit(" ",1)[0]),False),("check_name",))
            d.nav.tabs()[0].item.CurrentName=state.label.replace("42","56")
            self.assertEqual(d.perform(dict(msg,token="c"*32,reviewed_name=1),False),("no_account",))
            choice.Select.assert_not_called()
            d.nav.focus.assert_not_called()

    def test_navigation_host_review_never_visits_the_suggested_address(self):
        for case in ("match", "wrong", "tab", "url", "account", "token", "turn", "mode"):
            with self.subTest(case=case):
                d, state, choice, msg, _ = self.browser_arrival("select", same_site=False)
                with (
                    patch.object(navigation.win, "front", side_effect=lambda: state.front),
                    patch.object(navigation.local, "launch", side_effect=AssertionError),
                    patch.object(dispatch, "probe", side_effect=AssertionError),
                ):
                    self.assertEqual(d.perform(msg, False), ("check_site",))
                    self.assertIsNone(d.nav.mailbox)
                    site = state.address if case != "wrong" else "https://other.example.org/"
                    confirm = dict(
                        msg,
                        token="b" * 32,
                        reviewed_name=1,
                        observe_only=1,
                        verify_site=msg["token"],
                        value="default\n" + site + "\nCedar Cloud",
                    )
                    confirm.pop("can_review_target")
                    if case == "tab":
                        state.key = (500,)
                    if case == "url":
                        state.address += "different"
                    if case == "account":
                        state.label = "Updates | other@example.org | Board"
                    if case == "token":
                        confirm["verify_site"] = "f" * 32
                    if case == "turn":
                        d.hearing += 1
                    if case == "mode":
                        confirm.pop("observe_only")
                    answer = d.perform(confirm, False)
                    if case == "match":
                        self.assertEqual(answer, ("focused account",))
                        self.assertEqual(d.nav.mailbox, (state.front, "cedarcloud42@example.org"))
                    else:
                        self.assertIn(answer, [("mail_unverified",), ("blocked",)])
                        self.assertIsNone(d.nav.mailbox)
                    self.assertEqual(d.perform(confirm, False), ("blocked",))
                    choice.Select.assert_called_once()
                    d.nav.focus.assert_called_once()
                    d.nav.picker.assert_not_called()
                    self.assertNotIn("example.org", str(d.trace.call_args_list))

    def test_navigation_host_difference_cannot_transfer_an_edit(self):
        d, state, choice, msg, _ = self.browser_arrival(same_site=False)
        msg.pop("navigation_only")
        msg.pop("can_review_target")
        with (
            patch.object(navigation.win, "front", side_effect=lambda: state.front),
            patch.object(navigation, "until", side_effect=lambda valid, read, *args: read()),
        ):
            self.assertEqual(d.perform(msg, False), ("mail_unverified",))
        self.assertIsNone(d.nav.mailbox)
        choice.Select.assert_called_once()

    def test_navigation_visible_service_never_reopens_or_changes_the_tab(self):
        d, state, choice, msg, _ = self.browser_arrival(same_site=False)
        del d.nav.tabs
        state.selected = True
        with (
            patch.object(navigation.win, "front", side_effect=lambda: state.front),
            patch.object(navigation.win, "windows", side_effect=lambda: [state.front]),
            patch.object(navigation.local, "launch", side_effect=AssertionError),
        ):
            self.assertEqual(d.perform(msg, False), ("check_site",))
            self.assertIsNone(d.nav.mailbox)
            confirm = dict(
                msg,
                token="b" * 32,
                reviewed_name=1,
                observe_only=1,
                verify_site=msg["token"],
                value="default\n" + state.address + "\nCedar Cloud",
            )
            confirm.pop("can_review_target")
            self.assertEqual(d.perform(confirm, False), ("focused account",))
        choice.Select.assert_not_called()
        d.nav.focus.assert_not_called()
        d.nav.picker.assert_not_called()

    def test_navigation_tab_only_recovers_by_live_control_identity(self):
        d, state, choice, msg, _ = self.browser_arrival("select")
        msg = dict(event="proposal", action="find_tab", token=msg["token"], value="Updates")
        with (
            patch.object(navigation.win, "front", side_effect=lambda: state.front),
            patch.object(navigation.local, "launch", side_effect=AssertionError),
        ):
            self.assertEqual(d.perform(msg, False), ("focused",))
        choice.Select.assert_called_once()
        self.assertIsNone(d.nav.mailbox)

    def test_clipped_target_review_before_navigation(self):
        account = "harborwren42@example.test"
        w = SimpleNamespace(key=5, current=lambda: True, focus=Mock(side_effect=AssertionError))
        nav = navigation.Navigator(None, lambda: True, lambda *a: None)
        nav.tabs = lambda *a: [navigation.Tab(w, None, "", True, account)]
        nav.verified_owner = lambda window: account
        nav.picker = Mock(side_effect=AssertionError)
        prefix = "chrome\n" + "https://workspace.example.org/" + "\n"
        self.assertEqual(
            nav.navigation("open_website", prefix + "Harbor", navigation_only=1, can_review_target=1),
            "no_account",
        )
        self.assertEqual(
            nav.navigation("open_website", prefix + "Harbor Run", navigation_only=1, reviewed_name=1),
            "focused account",
        )
        self.assertEqual(nav.mailbox, (w, account))
        self.assertFalse(incomplete_target("harborwren", [account]))
        self.assertFalse(incomplete_target("harbor4", [account]))
        self.assertFalse(incomplete_target("harbor@example.test", [account]))
        self.assertFalse(incomplete_target("harbor", [account, "harbor@example.test"]))
        self.assertTrue(incomplete_target("Harbor", ["Harbor Archive", "Harbor Notes"]))

    def test_foreground_identity_needs_two_sources_and_never_switches_on_observation(self):
        tree = Mock()
        w = navigation.win.Window(5, 6, 7, "firefox", "Project | user@example.org | Gallery | Firefox")
        site = "https://gallery.example.org/"
        tree.address.return_value = site
        tab = SimpleNamespace(CurrentName="Project | Gallery")
        profile = SimpleNamespace(
            CurrentName="Profile user@example.org",
            CurrentIsEnabled=True,
            CurrentIsPassword=False,
            CurrentIsOffscreen=False,
        )
        tree.pattern.return_value.CurrentIsSelected = True
        tree.find.side_effect = lambda root, role, **kw: [tab] if role == "TabItem" else [profile]
        tree.key.return_value = (3,)
        nav = navigation.Navigator(tree, lambda: True, Mock())
        nav.outside = Mock(return_value=True)
        nav.active_site = Mock(return_value=True)
        nav.tabs = Mock(return_value=[navigation.Tab(w, tab, tab.CurrentName, True)])
        nav.picker = Mock(side_effect=AssertionError)
        nav.focus = Mock()
        req = "default\n" + site + "\nuser@example.org"
        with patch.object(navigation.win, "front", return_value=None) as front:
            self.assertEqual(
                nav.navigation(
                    "open_website", req, navigation_only=True, observe_only=True, reviewed_name=True
                ),
                "no_account",
            )
            nav.focus.assert_not_called()

            def activate(window, row):
                front.return_value = w
                return True

            nav.focus.side_effect = activate
            self.assertEqual(nav.navigation("open_website", req, navigation_only=True), "focused account")
            nav.focus.assert_called_once()
            profile.CurrentName = "Profile someone@example.org"
            self.assertEqual(nav.verified_owner(w), "")
            tab.CurrentName = "Notes | Gallery"
            other = navigation.win.Window(5, 6, 7, "firefox", "Notes | Gallery | Firefox")
            front.return_value = other
            self.assertEqual(nav.verified_owner(other), "")

    def test_confirmed_active_prefix_is_local_and_never_changes_the_selection(self):
        prior = "harborwren42@example.test"
        w = SimpleNamespace(key=5, current=lambda: True, focus=Mock(side_effect=AssertionError))
        nav = navigation.Navigator(None, lambda: True, Mock())
        nav.picker = Mock(side_effect=AssertionError)
        request = "chrome\n" + "https://workspace.example.org/" + "\nHarbor"
        for names, owner, result in [
            ([prior], prior, "focused account"),
            ([prior, "harborbay@other.test"], prior, "no_account"),
            ([prior], "other@example.test", "no_account"),
        ]:
            nav.mailbox = w, prior
            nav.tabs = lambda *args: [navigation.Tab(w, None, "", i == 0, n) for i, n in enumerate(names)]
            nav.verified_owner = lambda window: owner
            self.assertEqual(
                nav.navigation("open_website", request, navigation_only=1, can_review_target=1), result
            )
        self.assertFalse(nav.picker.called or w.focus.called)
        w.name, w.program, w.title = "Juniper Notes", "junipernotes", "Document"
        peer = SimpleNamespace(name="Juniper Board", program="board", title="Board", current=lambda: False)
        with patch.object(navigation.win, "windows", return_value=[w]):
            self.assertEqual(nav.app("focus_window", "Juniper"), "name_miss")
            self.assertEqual(nav.app("focus_window", "Juniper", navigation_only=True), "completed")
        with patch.object(navigation.win, "windows", return_value=[w, peer]):
            self.assertEqual(nav.app("focus_window", "Juniper", navigation_only=True), "name_miss")
        w.focus.assert_not_called()

    def test_open_proves_identity_without_probing_unrequested_fields(self):
        w = SimpleNamespace(key=2, program="chrome", current=lambda *a: True)
        tree = Mock()
        tree.address.return_value = "https://workspace.example.org/"
        tree.authoring_action.return_value.CurrentName = "Create message"
        tree.key.return_value = 4
        tree.invoke.return_value = True
        trace = Mock()
        nav = SimpleNamespace(
            tree=tree, valid=lambda: True, trace=trace, mailbox=None, verified_owner=lambda window: "owner"
        )
        adapter = editors.Editors(nav, None)
        doc = object()
        editor = FakeEditor()
        editor.read = Mock(side_effect=AssertionError)
        with (
            patch.object(editors.win, "front", return_value=w),
            patch.object(editors, "editors", side_effect=[[], [doc], [doc]]),
            patch.object(editors, "Editor", return_value=editor),
        ):
            result = adapter.perform(dict(value=json.dumps(dict(mode="new"))))
        self.assertEqual(result, "draft ok 0")
        tree.invoke.assert_called_once()
        self.assertTrue(trace.call_args.args[1]["bound"])
        self.assertTrue(trace.call_args.args[1]["opened"])

    def test_independent_fields_survive_preexisting_content_and_replay(self):
        for prior, expected in (("Local template", "occupied"), (None, "partial")):
            editor = FakeEditor()
            editor.data.update(summary=prior, title="\r\n", notes="\u200b")
            ev = Evidence(17)
            values = dict(summary="Replacement", title="Inspect", notes="Blue")
            for _ in range(2):
                state, matched = ev.edit(editor, values, lambda: True)
                self.assertEqual(state, expected)
                self.assertEqual(matched, dict(title="Inspect", notes="Blue"))
            self.assertEqual(editor.data["summary"], prior)
            self.assertEqual(editor.writes, [dict(title="Inspect", notes="Blue")])
            self.assertNotIn("Local template", str(ev.states))
            self.assertFalse(ev.uncertain)
        editor = FakeEditor()
        editor.data.update(summary="Original", title="", notes="")
        self.assertEqual(Evidence(17).edit(editor, values, lambda: True, atomic=True)[0], "occupied")
        self.assertEqual(editor.writes, [])

    def test_held_field_does_not_drop_other_verified_edits(self):
        trace = Mock()
        nav = SimpleNamespace(tree=None, valid=lambda: True, trace=trace)
        adapter = editors.Editors(nav, None)
        obj = FakeEditor()
        obj.data["body"] = "Local template"
        adapter.find = lambda *args, **kw: (obj, not kw.get("pinned"))
        fields = dict(recipient="harborstone", subject="Schedule", body="Blue")
        req = dict(checked=1, stage="2" * 32, contact_only=1, value=json.dumps(dict(mode="new", **fields)))
        self.assertEqual(adapter.perform(req, True), "draft occupied 3")
        self.assertEqual(adapter.send("current", "fixture", set()), "blocked")
        req["value"] = json.dumps(dict(mode="continue", **fields))
        self.assertEqual(adapter.perform(req), "draft occupied 3")
        self.assertEqual(obj.writes, [dict(subject="Schedule")])
        self.assertEqual(obj.lookups, ["harborstone"])
        self.assertEqual(trace.call_args.args[1]["fieldStates"]["body"], "occupied")
        self.assertNotIn("Local template", str(trace.call_args_list))

    def test_preserve_existing_selector_without_guessing_identity(self):
        obj = FakeEditor()
        obj.data["recipient"] = "harbor.stone@other.test"
        ev = Evidence(17)
        state, verified = ev.edit(
            obj,
            dict(recipient="harborstone", subject="Example"),
            lambda: True,
            selectors=("recipient",),
            suggested=True,
        )
        self.assertEqual((state, verified), ("occupied", dict(subject="Example")))
        self.assertEqual(obj.lookups, [])
        self.assertEqual(obj.data["recipient"], "harbor.stone@other.test")

    def test_projected_field_never_falls_back_to_replacing_a_template(self):
        for response in ("miss", "ok"):
            with self.subTest(response=response):
                nav = SimpleNamespace(tree=Mock(), valid=lambda: True, trace=Mock())
                w = SimpleNamespace(key=42, current=lambda *args: True, title="Fixture")
                link = Mock(ready=True)
                editor = editors.Editor(nav, w, object(), "owner", link, True)
                editor.field = lambda k: SimpleNamespace(CurrentName="Document")
                editor.current = lambda identity: identity == editor.identity
                editor.read = lambda k: "Template"
                editor.native = Mock(side_effect=AssertionError)
                link.act.side_effect = [
                    dict(status="ok", fieldState="decorated"),
                    dict(status="ok", fieldState="decorated"),
                    dict(status=response),
                    dict(status="ok", fieldState="matches" if response == "ok" else "decorated"),
                ]
                proof = Evidence(editor.identity)
                result, verified = proof.edit(editor, dict(body="Notes"), nav.valid)
                self.assertEqual(result, "ok" if response == "ok" else "partial")
                self.assertEqual(verified, dict(body="Notes") if response == "ok" else {})
                editor.native.assert_not_called()

    def test_replay_and_identity(self):
        self.assertTrue(self_test())
        for names in [["rose@example.test", "rose@work.test"], ["rose@example.test", ""]]:
            self.assertIsNone(stable_name("rose", names, names))
        self.assertIsNone(stable_name("rose", ["rose@example.test"], ["rose@work.test"]))

    def test_provisional_then_final(self):
        nav = SimpleNamespace(tree=None, valid=lambda: True, trace=lambda *a: None)
        adapter = editors.Editors(nav, None)
        editor = FakeEditor()
        adapter.find = lambda *a, **kw: (editor, not kw.get("pinned"))
        fields = dict(subject="Clouds", body="Blue")
        early = dict(
            event="draft_lead",
            stage="1" * 32,
            checked=1,
            contact_only=1,
            value=json.dumps(dict(mode="new", recipient="harborstona", **fields)),
        )
        self.assertEqual(adapter.perform(early, True), "draft recipient_unknown 6")
        self.assertEqual(editor.writes, [fields])
        final = dict(
            action="edit_draft",
            refined_lookup=1,
            contact_only=1,
            value=json.dumps(dict(mode="continue", recipient="harborstone", **fields)),
        )
        answer = adapter.perform(final)
        self.assertEqual(answer, "draft ok 7")
        self.assertEqual(draft_receipt(tuple(editor.data), ["sample", *answer.split()])["draft_state"], "ok")
        self.assertEqual(editor.lookups, ["harborstona", "harborstone"])
        self.assertEqual(editor.writes, [fields])

    def test_intervening_change(self):
        obj = FakeEditor()
        obj.data["body"] = "Before"
        evidence = Evidence(17, verified={"body": "Before"})

        def resolve(*a):
            obj.data.update(body="Another edit", recipient="rose@example.test")
            return "ok"

        obj.resolve = resolve
        result = evidence.edit(
            obj, dict(recipient="rose", subject="Meeting"), lambda: True, selectors=("recipient",)
        )
        self.assertEqual(result[0], "changed")
        self.assertFalse(obj.writes)

    def test_uncertain_no_replay(self):
        obj = FakeEditor()
        obj.write = lambda *args: obj.writes.append(1)
        ev = Evidence(17)
        for expected in ("partial", "changed"):
            self.assertEqual(ev.edit(obj, dict(body="Text"), lambda: True)[0], expected)
        self.assertEqual(obj.writes, [1])

    def test_picker_lost_reply_isolated_from_independent_fields(self):
        obj = FakeEditor()
        obj.independent_fields = True
        obj.resolve = Mock(return_value="uncertain")
        proof = Evidence(17)
        request = dict(recipient="fixture@example.org", subject="Notes", body="Items")
        for _ in range(2):
            state, verified = proof.edit(obj, request, lambda: True, selectors=("recipient",))
            self.assertEqual(state, "recipient_unknown")
            self.assertEqual(verified, dict(subject="Notes", body="Items"))
        self.assertFalse(proof.uncertain)
        self.assertIn("recipient", proof.held)
        self.assertEqual(obj.writes, [dict(subject="Notes", body="Items")])
        obj.resolve.assert_called_once()

    def test_rebind_picker_needs_selection_not_just_the_query(self):
        for confirmed in (True, False):
            nav = SimpleNamespace(tree=Mock(), valid=lambda: True, trace=Mock())
            window = SimpleNamespace(key=4, current=lambda *args: True)
            obj = editors.Editor(nav, window, object(), "owner", None, True)
            obj.current = lambda identity: identity == obj.identity
            node = SimpleNamespace(CurrentName="Attendee", CurrentHasKeyboardFocus=True)
            obj.field = lambda k: node
            obj.focus = Mock(return_value=True)
            obj.read = lambda k: ""
            obj.selector_option = "jadeflower@example.org"
            selected = "jade.flower@example.org"
            nav.tree.value.side_effect = ["", selected, selected]
            obj.direct_action = Mock(return_value="uncertain")

            def read_selected():
                obj.remove = object() if confirmed else None
                return selected

            obj.recipient = read_selected
            with patch.object(editors, "until", side_effect=lambda live, check, timeout: live() and check()):
                result = obj.resolve("recipient", "jadeflowar@example.org", True, True)
            self.assertEqual(result, "ok" if confirmed else "uncertain")
            self.assertEqual(obj.direct_action.call_count, 1)
            self.assertEqual(obj.direct_action.call_args.args[0]["alternative"], obj.selector_option)

    def test_progress_after_uncertain_picker_never_retypes_or_blurs_it(self):
        obj = FakeEditor()

        def query(*args):
            obj.data["recipient"] = None
            return "uncertain"

        obj.resolve = Mock(side_effect=query)
        obj.write_unfocused = Mock(side_effect=lambda d: obj.data.update(d))
        ev = Evidence(17)
        values = dict(recipient="sierra@example.org")
        self.assertEqual(ev.edit(obj, values, lambda: True, selectors=("recipient",))[0], "recipient_unknown")
        values.update(body="Text")
        self.assertEqual(
            ev.edit(obj, values, lambda: True, selectors=("recipient",)),
            ("recipient_unknown", dict(body="Text")),
        )
        obj.resolve.assert_called_once()
        obj.write_unfocused.assert_called_once_with(dict(body="Text"))
        self.assertFalse(obj.writes)

    def test_ambiguous_lookup_never_partially_populates_an_atomic_action(self):
        obj = FakeEditor()
        obj.independent_fields = True
        obj.resolve = Mock(return_value="uncertain")
        result = Evidence(17).edit(
            obj,
            dict(recipient="lee@example.org", body="Text"),
            lambda: True,
            selectors=("recipient",),
            atomic=True,
        )
        self.assertEqual(result, ("changed", {}))
        self.assertFalse(obj.writes)

    def test_hosted_window_accepts_one_visible_verified_owner_and_detects_a_swap(self):
        w = navigation.win
        frame = w.SYSTEM / "ApplicationFrameHost.exe"
        self.assertFalse(w.allowed_image(frame, "ApplicationFrameWindow"))
        self.assertFalse(w.allowed_image(frame, "Impostor", True))
        self.assertTrue(w.allowed_image(frame, "ApplicationFrameWindow", True))
        pool = [9]

        def enum(_, callback, data):
            for item in pool:
                callback(item, data)

        with (
            patch.object(w.gui, "EnumChildWindows", side_effect=enum),
            patch.object(w.gui, "IsWindowVisible", return_value=True),
            patch.object(w.gui, "GetClassName", return_value="Windows.UI.Core.CoreWindow"),
            patch.object(w.gui, "GetWindowText", return_value="Workspace") as title,
            patch.object(
                w.win32process, "GetWindowThreadProcessId", side_effect=lambda child: (0, child + 1)
            ),
            patch.object(w, "process", return_value=(Path("Studio.exe"), 123)) as proc,
        ):
            hosted = w.hosted_owner(1, 2)
            self.assertEqual(hosted, (9, 10, 123, "studio"))
            pool.append(12)
            self.assertFalse(w.hosted_owner(1, 2))
            pool.pop()
            title.return_value = "Sign in"
            self.assertFalse(w.hosted_owner(1, 2))
            title.return_value = "Workspace"
            proc.return_value = (Path("cmd.exe"), 456)
            self.assertFalse(w.hosted_owner(1, 2))
        frame = w.Window(1, 2, 3, "applicationframehost", "Work", hosted)
        other = w.Window(1, 2, 3, "applicationframehost", "Work", (9, 10, 456, "studio"))
        self.assertEqual(frame.name, "studio")
        self.assertTrue(frame.binding.startswith("controls "))
        with (
            patch.object(w.user, "GetForegroundWindow", return_value=1) as foreground,
            patch.object(w.gui, "GetClassName", return_value="ApplicationFrameWindow") as cls,
            patch.object(w.gui, "GetAncestor", return_value=1),
            patch.object(w.gui, "IsIconic", return_value=False),
            patch.object(w, "window", return_value=other) as resolve,
        ):
            self.assertFalse(frame.current(False))
            cls.return_value = "Windows.UI.Core.CoreWindow"
            foreground.return_value = 9
            self.assertFalse(frame.current(False))
            resolve.return_value = frame
            self.assertTrue(frame.current())
            self.assertEqual(w.front(), frame)
            foreground.return_value = 12
            self.assertIsNone(w.front())

    def test_hosted_focus_requires_an_exposed_frame(self):
        w = navigation.win
        frame = w.Window(1, 2, 3, "applicationframehost", "Work", (9, 10, 123, "studio"))
        nav = navigation.Navigator(None, lambda: True, lambda *a: None)
        with (
            patch.object(w, "front", return_value=frame) as current,
            patch.object(w.Window, "exposed", side_effect=[False, True, True]),
            patch.object(w.gui, "SetWindowPos") as raise_frame,
        ):
            self.assertTrue(nav.focus(frame))
            raise_frame.assert_called_once_with(1, 0, 0, 0, 0, 0, 0x13)
            self.assertTrue(nav.focus(frame))
            current.return_value = None
            self.assertFalse(frame.reveal(lambda: True))
            raise_frame.assert_called_once()

    def test_new_range_protocol_requires_an_explicit_capability(self):
        phrase = dict(op="edit", field="Notes", item=3, text="oak", replacement="pine")
        self.assertFalse(chrome.supported({"itemEdit": 1}, phrase))
        self.assertTrue(chrome.supported({"itemEdit": 1, "itemPhrase": 1}, phrase))
        for name in ("line", "paragraph", "word"):
            step = dict(op="edit", field="active editor", **{name: 2})
            self.assertFalse(chrome.supported({}, step))
            self.assertTrue(chrome.supported({"scopedEdit": 1}, step))

    def test_packaged_identity_survives_unrelated_image_name_and_hosted_window(self):
        nav = navigation.Navigator(None, lambda: True, Mock())
        program = "vendor.filter_editor_93a!Main"
        other = navigation.win.Window(10, 11, 12, "other", "Sample Catalog")
        app = navigation.win.Window(19, 20, 21, "frame", "Catalog", (99, 23, 24, "viewprocess"))
        with (
            patch.object(navigation.local, "registration", return_value=(program, None)),
            patch.object(navigation.win, "windows", side_effect=[[other], [other, app], [other, app]]),
            patch.object(
                navigation.win, "application_id", side_effect=lambda w: program if w == app else "other!App"
            ),
            patch.object(navigation.win.Window, "current", return_value=True),
            patch.object(nav, "activate_app", side_effect=lambda w, **flags: w),
            patch.object(navigation.local, "start", return_value="completed") as start,
        ):
            self.assertEqual(nav.app("launch_installed", "Sample Catalog"), "focused")
            self.assertIs(nav.focused, app)
            self.assertEqual(nav.surface_name(app), "sample catalog")
            self.assertEqual(nav.app("launch_installed", "Sample Catalog"), "focused")
            start.assert_called_once()
            changed = navigation.win.Window(19, 20, 21, "frame", "Catalog", (99, 23, 25, "replacement"))
            self.assertNotEqual(nav.surface_name(changed), "sample catalog")
            nav.reset()
            self.assertEqual(nav.surface_name(app), app.name)

    def test_bounded_network_measurement_never_accepts_commands_or_private_targets(self):
        local = navigation.local
        with (
            patch.object(local.socket, "getaddrinfo") as dns,
            patch.object(local.subprocess, "Popen") as start,
        ):
            for host in ("-w 10", "example.org&exit", "example.org/a", "127.0.0.1", "localhost"):
                self.assertEqual(local.network_echo(host, lambda: True), "blocked")
            dns.assert_not_called()
            dns.return_value = [(0, 0, 0, "", ("93.184.216.34", 0)), (0, 0, 0, "", ("::1", 0))]
            self.assertEqual(local.network_echo("service.example.org", lambda: True), "blocked")
            start.assert_not_called()
            dns.return_value.pop()
            process = start.return_value
            process.returncode = process.poll.return_value = 0
            self.assertEqual(local.run("network_echo", "service.example.org", lambda: True), "completed")
            self.assertEqual(
                start.call_args.args[0],
                [str(navigation.win.SYSTEM / "PING.EXE"), "/n", "1", "/w", "2000", "93.184.216.34"],
            )
            self.assertFalse(start.call_args.kwargs.get("shell"))
            process.poll.return_value = None
            with patch.object(local, "until", return_value=None):
                self.assertEqual(local.network_echo("service.example.org", lambda: True), "unavailable")
            process.terminate.assert_called_once()
            self.assertEqual(start.call_count, 2)
            dns.side_effect = lambda *a: dns.return_value
            permit = iter([True, False])
            self.assertEqual(local.network_echo("service.example.org", lambda: next(permit)), "blocked")
            self.assertEqual(start.call_count, 2)

    def test_opened_document_cannot_inherit_old_focus_or_authorize_a_different_file(self):
        win = navigation.win
        host = object.__new__(dispatch.Dispatcher)
        host.s = SimpleNamespace(access=dispatch.FULL_ACCESS)
        host.valid = lambda: True
        host.nav = Mock()
        host.nav.tree.key.return_value = (9,)
        host.pending_document = "desktop/story.txt"
        w = win.Window(10, 11, 12, "quill", "story.txt - Quill")
        other = win.Window(50, 51, 52, "leaf", "story.txt - Leaf")
        with (
            TemporaryDirectory() as tmp,
            patch.object(navigation.local, "folder", return_value=Path(tmp).resolve()),
            patch.object(win, "windows", return_value=[w]) as windows,
            patch.object(win, "front", return_value=w),
            patch.object(dispatch, "until", side_effect=lambda valid, read, *a: read() if valid() else None),
            patch.object(win, "InsertionPoint") as point,
        ):
            (Path(tmp) / "story.txt").write_text("Draft")
            editor = point.return_value
            editor.expected = ("Wrong", "")
            self.assertFalse(host.verify_document(host.pending_document))
            editor.expected = ("Draft", "")
            editor.snapshot.return_value = editor.expected
            windows.return_value = [w, other]
            self.assertFalse(host.verify_document(host.pending_document))
            windows.return_value = [w]
            self.assertTrue(host.verify_document(host.pending_document))
            self.assertEqual(host.caret, (w, (9,)))
            self.assertIsNone(host.pending_document)

    def test_index_rechecks_live_matches_and_bounds_disclosure(self):
        local = navigation.local
        labels = ["Sunstream", "Cairn Harp", "Harp 2.1", "Harp 3.2", "Fjord Setup"]
        rows = [SimpleNamespace(Name=n, Path="identity-" + str(i)) for i, n in enumerate(labels)]
        rows.extend(SimpleNamespace(Name="Horizon Artist " + str(i), Path="id" + str(i)) for i in range(61))
        items = SimpleNamespace(Count=len(rows), Item=Mock(side_effect=rows.__getitem__))
        valid = lambda: True
        catalog = local.AppCatalog()
        find = lambda text: local.registration(text, valid, catalog=catalog)
        with (
            patch.object(local, "_shell_items", return_value=items),
            patch.object(local, "registered_target", side_effect=lambda x: x.Path),
            patch.object(local, "program", return_value=None),
            patch.object(local, "start") as spawn,
        ):
            catalog.refresh(valid)
            items.Item.reset_mock()
            self.assertEqual(find("Sunstream"), ("identity-0", None))
            items.Item.assert_called_once_with(0)
            rows[0].Path = "fresh-id"
            self.assertEqual(find("Sunstream"), ("fresh-id", None))
            rows[0].Path = None
            self.assertEqual(find("Sunstream"), (None, "blocked"))
            self.assertEqual(find("Harp"), ("identity-1", None))
            self.assertEqual(local.registration("Harp", valid, exact_only=True, catalog=catalog),
                             (None, "not_installed"))
            rows[1].Name = "Cairn Reed"
            self.assertEqual(find("Harp"), ("identity-3", None))
            self.assertEqual(find("Reed"), ("identity-1", None))
            rows.append(SimpleNamespace(Name="Harp 3.2", Path="other"))
            items.Count += 1
            self.assertEqual(find("Harp"), (None, "ambiguous"))
            items.Item.reset_mock()
            names = local.installed_names("Artist", valid, catalog=catalog, limit=4)
            self.assertEqual(names, ["Horizon Artist " + str(i) for i in range(4)])
            self.assertEqual(items.Item.call_count, 4)
            self.assertEqual(local.installed_names("Fjord", valid, catalog=catalog), [])
            self.assertEqual(find("Horzien"), (None, "not_installed"))
            self.assertEqual(local.installed_names("Horzon", valid, catalog=catalog, limit=1), [names[0]])
            self.assertEqual(find("Horzon"), (None, "not_installed"))
            self.assertEqual(local.registration("Reed", lambda: False, catalog=catalog), (None, "blocked"))
            spawn.assert_not_called()

    def test_document_arrival_requires_live_program_and_unique_new_caption(self):
        app = navigation.local
        old = SimpleNamespace(key=(1,2,3),title="Map.png - Studio",current=Mock(return_value=False),focus=Mock())
        live = SimpleNamespace(key=(4,5,6),title="Map.png - Studio",current=Mock(return_value=True),focus=Mock(return_value=True))
        other = SimpleNamespace(key=(5,6,7),title="Map.png.old - Studio",focus=Mock())
        with patch.object(app, "belongs_to", return_value=True) as match, \
                patch.object(dispatch.win, "front", return_value=None), \
                patch.object(dispatch.win, "windows", return_value=[old,other,live]), \
                patch.object(dispatch, "until", side_effect=lambda valid,check,s: check()):
            observe = lambda prior: dispatch.observe_arrival(Path("Map.png"),Path("Studio.exe"),prior,lambda:True)
            self.assertIsNone(observe(set()))
            old.focus.assert_not_called()
            live.focus.assert_not_called()
            before={(old.key,old.title)}
            self.assertIs(observe(before),live)
            live.focus.assert_called_once()
            other.focus.assert_not_called()
            match.return_value=False
            self.assertIsNone(observe(before))
            live.focus.assert_called_once()

    def test_named_open_requires_approved_handler_and_unchanged_source(self):
        local = navigation.local
        with TemporaryDirectory() as root:
            doc=Path(root).resolve()/"Day one.png"
            doc.write_bytes(b"synthetic placeholder")
            app=doc.with_name("Studio.exe")
            app.write_bytes(b"synthetic placeholder")
            with patch.object(local,"matching_handler") as find, patch.object(local,"allowed_path",return_value=True), \
                    patch.object(local.subprocess,"Popen") as start:
                find.return_value=None
                self.assertFalse(local.open_with(doc,"Studio",lambda:True))
                find.return_value=(app,None,app)
                self.assertFalse(local.open_with(doc,"Studio",lambda:False))
                self.assertFalse(local.open_with(app,"Studio",lambda:True))
                start.assert_not_called()
                self.assertEqual(local.open_with(doc,"Studio",lambda:True),app)
                start.assert_called_once_with([str(app),str(doc)],shell=False)
                def altered(*args):
                    doc.write_bytes(b"new")
                    return app,None,app
                find.side_effect=altered
                self.assertFalse(local.open_with(doc,"Studio",lambda:True))
                start.assert_called_once()

    def test_direct_shell_lookup_rechecks_identity_and_rebuilds_without_launching_stale_items(self):
        local = navigation.local
        rows = [SimpleNamespace(Name="Violet Frame", Path="studio!frame")]
        class Source:
            reads = 0
            resolve = Mock(side_effect=lambda key: next((i for i in rows if i.Path == key), None))
            @property
            def Count(self):
                self.reads += 1
                return len(rows)
            def Item(self, i):
                return rows[i]

        items = Source()
        catalog = local.AppCatalog()
        valid = lambda: True
        with (
            patch.object(local, "_shell_items", return_value=items),
            patch.object(local, "program", return_value=None),
            patch.object(local, "start") as spawn,
        ):
            catalog.refresh(valid)
            items.reads = 0
            lookup = lambda: local.registration("Violet Frame", valid, catalog=catalog)
            self.assertEqual(lookup(), ("studio!frame", None))
            self.assertEqual(items.reads, 0)
            items.resolve.assert_called_once_with("studio!frame")
            self.assertEqual(local.registration("Violet Frme", valid, catalog=catalog), (None, "not_installed"))
            self.assertEqual(items.resolve.call_count, 1)
            # A namespace change invalidates the previous resolution. A
            # partial match after refresh cannot disambiguate two new rows.
            rows[:] = [SimpleNamespace(Name="Violet Frame", Path="studio!first"),
                       SimpleNamespace(Name="Violet Frame", Path="studio!second")]
            self.assertEqual(lookup(), (None, "ambiguous"))
            self.assertGreater(items.reads, 0)
            rows[0].Name = "Indigo Frame"
            self.assertEqual(lookup(), ("studio!second", None))
            items.resolve.side_effect = OSError
            self.assertEqual(lookup(), ("studio!second", None))
            spawn.assert_not_called()
        for raw in ("shell:Other", "shellKey.exe", "..", "start /flag", r"\\remote\item.exe",
                    r"D:\somewhere\item.exe", r"{00000000-0000-0000-0000-000000000000}\..\item.exe"):
            self.assertIsNone(local._shell_key(SimpleNamespace(Path=raw)))
        key = r"{11111111-2222-3333-4444-555555555555}\Studio\Chart.exe"
        self.assertEqual(local._shell_key(SimpleNamespace(Path=key)), key)

    def test_matching_foreground_identity_skips_inventory_but_never_uses_its_title(self):
        local, win = navigation.local, navigation.win
        nav = navigation.Navigator(None, lambda: True, Mock())
        nav.catalog = local.AppCatalog()
        owner = SimpleNamespace(key=(10, 11, 12), hosted=(), name="Engine", title="North Compass",
                                current=Mock(return_value=True), reveal=Mock(return_value=True))
        with (
            patch.object(local, "registration", return_value=("harbor!Product", None)),
            patch.object(win, "front", return_value=owner),
            patch.object(win, "windows", return_value=[]) as inventory,
            patch.object(win, "application_id", return_value="harbor!Product") as identity,
            patch.object(local, "start", return_value="unavailable") as launch,
        ):
            self.assertEqual(nav.app("open_app","North Compass"), "focused")
            self.assertIs(nav.focused, owner)
            inventory.assert_not_called()
            launch.assert_not_called()
            owner.current.side_effect = (True, False)
            self.assertEqual(nav.app("open_app","North Compass"), "unavailable")
            self.assertIsNone(nav.focused)
            launch.assert_not_called()
            owner.current.side_effect = None
            identity.return_value = "different!Product"
            self.assertEqual(nav.app("open_app","North Compass"), "unavailable")
            inventory.assert_called_once()
            launch.assert_called_once()
            self.assertIsNone(nav.focused)
            identity.return_value = "harbor!Product"
            self.assertEqual(nav.app("new_app","North Compass"), "unavailable")
            self.assertEqual(launch.call_count,2)

    def test_index_revocation_and_expiry_do_not_retain_registrations(self):
        local = navigation.local
        catalog = local.AppCatalog()
        rows = [SimpleNamespace(Name="North Ridge", Path="a")]
        def revoke(index):
            catalog.clear()
            return rows[index]
        items = SimpleNamespace(Count=1, Item=Mock(side_effect=revoke))
        with (
            patch.object(local, "_shell_items", return_value=items),
            patch.object(local, "registered_target", side_effect=lambda x: x.Path),
            patch.object(local, "program", return_value=None),
        ):
            self.assertIsNone(catalog.refresh(lambda: True))
            self.assertIsNone(catalog._snapshot)
            items.Item.side_effect = rows.__getitem__
            catalog.lifetime = 0
            catalog.refresh(lambda: True)
            rows[0] = SimpleNamespace(Name="South Bank", Path="b")
            self.assertEqual(local.registration("Bank", lambda: True, catalog=catalog), ("b", None))
            catalog.clear()
            self.assertIsNone(catalog._snapshot)

    def test_navigation_releases_frozen_input_without_bypassing_consent(self):
        d = self.traffic()
        d.output = Mock()
        d.bound = d.direct = d.speech
        d.edit_binding = d.editor_stamp = d.view_receipt = object()
        msg = dict(action="system_surface", token="new", value="command_prompt")
        with patch.object(dispatch.local, "system_surface", return_value="completed") as launch:
            d.s.options["approval"] = True
            self.assertEqual(d.perform(msg, False), ("declined",))
            d.s.access = frozenset()
            self.assertEqual(d.perform(msg, True), ("blocked",))
            d.s.access = frozenset(("apps",))
            d.disabled = True
            self.assertEqual(d.perform(msg, True), ("blocked",))
            self.assertIsNotNone(d.bound)
            launch.assert_not_called()
            d.disabled = False
            self.assertEqual(d.perform(msg, True), ("completed",))
            launch.assert_called_once_with("command_prompt", d.valid)
            d.output.assert_called_once_with(display="unshare")
            self.assertTrue(all(x is None for x in (d.bound, d.direct, d.edit_binding, d.view_receipt,
                                                   d.editor_stamp, d.speech, d.caret)))
            launch.return_value = "blocked"
            self.assertEqual(d.perform(msg, True), ("blocked",))
            self.assertEqual(d.barrier, "launch")

    def test_catalog_live_changes_restricted_and_ambiguous_identity(self):
        local, win = navigation.local, navigation.win
        entries = [("Harbor Weave", "harbor!launch")]
        with (
            patch.object(local, "start_entries", side_effect=lambda valid: list(entries)),
            patch.object(local, "program", return_value=None),
            patch.object(local, "registered_target", side_effect=lambda item: item),
            patch.object(win, "windows", return_value=[]),
            patch.object(local, "start") as spawn,
        ):
            find = lambda: local.registration("Weave", lambda: True)
            self.assertEqual(find(), ("harbor!launch", None))
            entries.append(("Lantern Weave", "lantern!launch"))
            self.assertEqual(find(), (None, "ambiguous"))
            entries.append(("Weave", None))
            self.assertEqual(find(), (None, "blocked"))
            nav = navigation.Navigator(Mock(), lambda: True, Mock())
            self.assertEqual(nav.app("open_app", "Weave"), "blocked")
            spawn.assert_not_called()
            entries[-1] = ("Weave", "lake!launch")
            self.assertEqual(find(), ("lake!launch", None))
            entries.clear()
            self.assertEqual(find(), (None, "not_installed"))

    def test_only_numeric_product_versions_compete_without_an_exact_registration(self):
        local = navigation.local
        entries = [
            ("Folio 1.9", "old"),
            ("Folio 1.11", "current"),
            ("Folio 7 Beta", "test"),
            ("Folio Viewer", "other"),
        ]
        with (
            patch.object(local, "start_entries", return_value=entries),
            patch.object(local, "registered_target", side_effect=lambda x: x),
            patch.object(local, "program", return_value=None),
        ):
            self.assertEqual(local.registration("Folio", lambda: True), ("current", None))
            self.assertEqual(local.registration("Folio", lambda: True, exact_only=True)[1], "not_installed")
            entries.append(("Folio 1.11", "duplicate"))
            self.assertEqual(local.registration("Folio", lambda: True)[1], "ambiguous")
            entries.append(("Folio", "exact"))
            self.assertEqual(local.registration("Folio", lambda: True), ("exact", None))

    def test_readback_uses_latency_not_command_status(self):
        parse = navigation.local.latency_receipt
        self.assertEqual(parse(b"Reply: bytes=32 time=24ms TTL=58"), "fact latency 24")
        self.assertEqual(parse(b"Reply: bytes=32 time<1ms TTL=58"), "fact latency lt1")
        self.assertIsNone(parse(b"Request timed out."))
        self.assertIsNone(parse(b"Minimum = 1ms, Maximum = 7ms, Average = 4ms"))

    def test_gateway_resolution_refuses_tunnels_and_conflicting_routes(self):
        local = navigation.local

        def row(ip, n=4):
            return SimpleNamespace(InterfaceIndex=n, NextHop=ip)

        route = row("192.168.83.1")
        self.assertEqual(local.local_gateway([route], {4}), route.NextHop)
        for entries in (
            [],
            [route, row("192.168.9.1")],
            [row("10.11.12.1", 3)],
            [row("127.0.0.1")],
            [row("8.8.8.8")],
        ):
            self.assertIsNone(local.local_gateway(entries, {4}))
        with (
            patch.object(local, "gateway_from_os", side_effect=["10.1.2.3", "10.1.2.4"]),
            patch.object(local.os, "startfile") as visit,
        ):
            self.assertEqual(local.system_surface("gateway", lambda: True), "unavailable")
            visit.assert_not_called()

    def test_system_product_requires_independent_metadata_and_recheck(self):
        local=navigation.local
        image=navigation.win.SYSTEM/"fixture.exe"
        shortcut=Mock(Path="Microsoft.AutoGenerated.{12345678-1234-1234-1234-123456789abc}",Name="Polar Suite")
        shortcut.ExtendedProperty.return_value=str(image)
        identity=("microsoft corporation","",image.name+".mui","polar suite")
        with patch.object(Path,"resolve",lambda p,**kw:p),patch.object(Path,"is_file",return_value=True), \
             patch.object(local,"product_version",return_value=identity) as meta,patch.object(local.subprocess,"Popen") as start:
            app=local.registered_target(shortcut)
            self.assertIsInstance(app,local.SystemLaunch)
            self.assertEqual(local.installed("Polar Suite",lambda:True,(app,None)),"completed")
            self.assertEqual(start.call_args.args[0],[str(image)])
            start.reset_mock()
            for changed in (("other",*identity[1:]),(*identity[:2],"another.exe",identity[-1]),(*identity[:3],"other")):
                meta.return_value=changed
                self.assertIsNone(local.registered_target(shortcut))
                self.assertEqual(local.installed("Polar Suite",lambda:True,(app,None)),"blocked")
            meta.return_value=identity
            shortcut.ExtendedProperty.return_value=str(image.parent.parent/image.name)
            self.assertIsNone(local.registered_target(shortcut))
            start.assert_not_called()

    def test_console_installed_product_has_no_free_form_command_or_shortcut_arguments(self):
        local=navigation.local
        image=Path(r"C:\Program Files\Atlas Suite\atlas.exe")
        valid=lambda:True
        with patch.object(local,"registration",return_value=(image,None)) as lookup, \
             patch.object(Path,"resolve",lambda p,**kw:p),patch.object(Path,"is_file",return_value=True), \
             patch.object(local,"allowed_path",return_value=True),patch.object(local.subprocess,"Popen") as start:
            for shell in ("command_prompt","powershell"):
                self.assertEqual(local.system_surface(shell+"\nAtlas Suite",valid),"completed")
                lookup.assert_called_with("Atlas Suite",valid,exact_only=True)
                self.assertIn(str(image)," ".join(start.call_args.args[0]))
                self.assertFalse(start.call_args.kwargs.get("shell"))
            start.reset_mock()
            lookup.return_value=(image.with_name("bad%name.exe"),None)
            self.assertEqual(local.system_surface("command_prompt\nAtlas Suite",valid),"blocked")
            lookup.return_value=("packaged.id",None)
            self.assertEqual(local.system_surface("powershell\nAtlas Suite",valid),"unavailable")
            for value in ("command_prompt\nA\nB","powershell\nA&B","gateway\nAtlas"):
                self.assertEqual(local.system_surface(value,valid),"blocked")
            start.assert_not_called()

    def test_console_opener_never_carries_user_arguments(self):
        local = navigation.local
        with patch.object(local.subprocess, "Popen") as start:
            for kind in ("powershell -command", "unknown", "command_prompt /c"):
                self.assertEqual(local.system_surface(kind, lambda: True), "blocked")
            start.assert_not_called()
            for kind in ("command_prompt", "powershell"):
                self.assertEqual(local.system_surface(kind, lambda: True), "completed")
                self.assertIn(start.call_args.args[0][1:], (["/D"], ["-NoLogo", "-NoProfile"]))
                self.assertFalse(start.call_args.kwargs.get("shell"))

    def test_continuous_scroll_is_local_and_cannot_cross_focus_or_speech(self):
        d = self.traffic()
        w = Mock()
        d.nav.tree.scroll_view.return_value = "completed"
        d.action_surface = Mock(return_value=w)
        self.assertEqual(d.scroll_request(w, "-4 normal continuous"), "completed")
        old = d.scrolling
        d.hearing += 1
        d.advance_scroll(old)
        self.assertEqual(d.nav.tree.scroll_view.call_count, 1)
        self.assertEqual(d.scroll_request(w, "faster"), "completed")
        self.assertEqual(d.scrolling[2], "fast")
        d.action_surface.return_value = Mock()
        d.advance_scroll(d.scrolling)
        self.assertIsNone(d.scrolling)
        self.assertEqual(d.nav.tree.scroll_view.call_count, 2)
        self.assertEqual(d.scroll_request(w, "stop"), "completed")

    def test_revert_requires_fresh_local_receipt_and_edit_rights(self):
        d = self.traffic()
        d.author = object()
        msg = dict(action="revert_last", value="last", token="a" * 32)
        d.pacing = Mock(return_value=("completed",))
        d.inverse = ("edit", time.monotonic() - 92, d.author, "prior")
        self.assertEqual(d.perform(msg, False), ("blocked",))
        d.inverse = ("edit", time.monotonic(), object(), "prior")
        self.assertEqual(d.perform(msg, False), ("blocked",))
        d.pacing.assert_not_called()
        d.inverse = ("edit", time.monotonic(), d.author, "prior")
        self.assertEqual(d.perform(msg, False), ("completed",))
        self.assertEqual(d.pacing.call_args.args[0]["replace"], "previous")
        self.assertEqual(d.pacing.call_args.args[0]["value"], "prior")
        self.assertEqual(d.perform(msg, False), ("blocked",))

    def test_scroll_checks_direction_and_rechecks_target_before_each_step(self):
        win = navigation.win
        tree = Mock()
        tree.api.GetFocusedElement.return_value = None
        tree.root.return_value = SimpleNamespace(
            CurrentIsOffscreen=False, CurrentIsPassword=False, CurrentIsEnabled=True
        )
        tree.typ = SimpleNamespace(
            ScrollAmount_NoAmount=2, ScrollAmount_SmallIncrement=4, ScrollAmount_SmallDecrement=1
        )
        scroll = tree.pattern.return_value
        scroll.CurrentVerticalScrollPercent = 50

        def move(horizontal, vertical):
            self.assertEqual(horizontal, 2)
            scroll.CurrentVerticalScrollPercent += 1 if vertical == 4 else -1

        scroll.Scroll.side_effect = move
        w = Mock(program="weave")
        w.current.return_value = True
        self.assertEqual(win.Tree.scroll_view(tree, w, -3, lambda: True), "completed")
        self.assertEqual(scroll.CurrentVerticalScrollPercent, 53)
        w.current.side_effect = [True, True, False]
        self.assertEqual(win.Tree.scroll_view(tree, w, 3, lambda: True), "blocked")
        self.assertEqual(scroll.CurrentVerticalScrollPercent, 52)
        scroll.Scroll.assert_called_with(2, 1)
        tree.api.GetFocusedElement.return_value = SimpleNamespace(CurrentIsPassword=True)
        w.current.side_effect = None
        self.assertEqual(win.Tree.scroll_view(tree, w, 2, lambda: True), "blocked")
        self.assertEqual(scroll.Scroll.call_count, 4)

    def test_ranked_result_requires_same_site_and_playback_evidence(self):
        win = navigation.win
        w = win.Window(11, 12, 13, "firefox", "Gallery")
        nav = Mock(valid=lambda: True)
        tree = nav.tree
        page = "https://gallery.example.org/search"
        tree.address.return_value = page

        def link(url):
            return SimpleNamespace(
                CurrentName="Film 01:23",
                url=url,
                CurrentIsEnabled=True,
                CurrentIsPassword=False,
                CurrentIsOffscreen=False,
            )

        a = link("https://gallery.example.org/item/a")
        b = link("https://gallery.example.org/item/b")
        links = [link("https://else.example.org/item/1"), a, a, b]
        buttons = []
        tree.find.side_effect = lambda root, role, **kw: links if role == "Hyperlink" else buttons
        tree.value.side_effect = lambda x: x.url

        def click(node, valid):
            self.assertIs(node, b)
            self.assertTrue(valid())
            tree.address.return_value = node.url
            return True

        tree.invoke.side_effect = click
        with (
            patch.object(win, "front", return_value=w),
            patch(
                "tentapilot.web_tasks.until", side_effect=lambda valid, read, *a: read() if valid() else None
            ),
        ):
            sites = dispatch.Sites(nav)
            self.assertFalse(sites.open_result(w, "2 video"))
            tree.address.return_value = page
            buttons.append(SimpleNamespace(CurrentName="Pause"))
            self.assertTrue(sites.open_result(w, "2 video"))
            self.assertIs(nav.focused, w)

    def test_conversation_binding_blocks_changed_context_and_repeated_delivery(self):
        win = navigation.win
        for direct in (False, True):
            select, send, route, label = (
                ("select_dm", "send_dm", "Dana", "@Dana")
                if direct
                else ("select_channel", "post_channel", "Lantern/studio", "#studio")
            )
            w = win.Window(10, 11, 12, "firefox", label + " | Lantern | Version")
            nav = Mock(valid=lambda: True)
            nav.active_site.return_value = True
            nav.verified_owner.return_value = "owner@example.org"
            tree = nav.tree
            sites = dispatch.Sites(nav)
            box = SimpleNamespace(
                CurrentName="Message " + label,
                CurrentIsEnabled=True,
                CurrentIsPassword=False,
                CurrentIsOffscreen=False,
                CurrentHasKeyboardFocus=True,
                CurrentBoundingRectangle=SimpleNamespace(left=0, top=0, right=100, bottom=40),
                SetFocus=Mock(),
                text="",
            )
            anchor = SimpleNamespace(
                CurrentName=label, CurrentIsEnabled=True, url="https://team.example.org/c/43"
            )
            doc = SimpleNamespace(url=anchor.url)
            tree.document.return_value = doc
            tree.key.return_value = (16,)
            tree.value.side_effect = lambda x: x.url
            rows = {"Hyperlink": [anchor], "Edit": [box], "ListItem": []}
            group = object()
            tree.api.ControlViewWalker.GetParentElement.return_value = group
            notices = []

            def lookup(root, role, **kw):
                if root is group:
                    return notices if role == "Button" else []
                return rows.get(role, [])

            tree.find.side_effect = lookup
            tree.inside.return_value = False
            tree.content.side_effect = lambda b: b.text
            tree.api.GetFocusedElement.return_value = box
            tree.api.CompareElements.side_effect = lambda a, b: a is b
            tree.named.side_effect = lambda node, text: node.text == text
            delivered = set()

            def insert(window, edit, valid):
                self.assertTrue(valid())
                box.text = edit["focused"]["text"]
                return 1

            def submit(keys, valid):
                self.assertTrue(valid())
                self.assertEqual(keys, (13,))
                rows["ListItem"].append(SimpleNamespace(text=box.text))
                box.text = ""
                return True

            def act(token):
                return sites.conversation(w, send, route + "\nTest note", token, delivered)

            with (
                patch.object(win, "front", return_value=w) as front,
                patch.object(win, "native_edit", side_effect=insert) as edit,
                patch.object(win, "shortcut", side_effect=submit) as enter,
                patch(
                    "tentapilot.web_tasks.until",
                    side_effect=lambda valid, read, *a: read() if valid() else None,
                ),
            ):
                self.assertTrue(sites.conversation(w, select, route, "select", delivered))
                nav.verified_owner.return_value = "other@example.org"
                self.assertFalse(act("changed"))
                nav.verified_owner.return_value = "owner@example.org"
                tree.key.return_value = (17,)
                self.assertFalse(act("document"))
                tree.key.return_value = (16,)
                front.return_value = win.Window(19, 11, 12, w.program, w.title)
                self.assertFalse(act("window"))
                front.return_value = w
                rows["Hyperlink"].append(
                    SimpleNamespace(
                        CurrentName=label, CurrentIsEnabled=True, url="https://team.example.org/c/55"
                    )
                )
                self.assertFalse(act("ambiguous"))
                rows["Hyperlink"].pop()
                for warning in ("Cancel reply", "Remove attachment"):
                    notices[:] = [SimpleNamespace(CurrentName=warning)]
                    self.assertFalse(act("blocked"))
                notices.clear()
                edit.assert_not_called()
                enter.assert_not_called()
                self.assertTrue(act("first"))
                self.assertFalse(act("first"))
                self.assertTrue(sites.conversation(w, select, route, "select-again", delivered))
                enter.side_effect = lambda keys, valid: False
                self.assertFalse(act("uncertain"))
                self.assertIn("uncertain", delivered)
                box.text = ""
                self.assertFalse(act("uncertain"))
                self.assertEqual(enter.call_count, 2)

    def test_new_window_honors_os_handler_without_secondary_browser(self):
        local = navigation.local
        site = "https://example.org/"
        with (
            patch.object(local, "default_browser", return_value="firefox") as default,
            patch.object(local, "program", return_value=Path("fixture.exe")) as resolve,
            patch.object(local.subprocess, "Popen") as run,
        ):
            self.assertTrue(local.launch(site, "default", lambda: True, True))
            resolve.assert_called_once_with("firefox")
            run.assert_called_once_with(["fixture.exe", "-new-window", site])
            default.return_value = None
            self.assertFalse(local.launch(site, "default", lambda: True, True))
            run.assert_called_once()

    def test_current_tab_only_and_verified_close(self):
        tree = Mock()
        nav = navigation.Navigator(tree, lambda: True, Mock())
        current = SimpleNamespace(program="firefox", current=lambda: True, key=(1, 2, 3))
        selected = navigation.Tab(current, 1, "Library", True)
        peer = navigation.Tab(current, 2, "Archive", False)
        rows = [selected]
        nav.tabs = lambda hint: list(rows)
        tree.key.side_effect = lambda n: n
        tree.address.return_value = "https://archive.example.org/"
        close = SimpleNamespace(
            CurrentName="Close tab", CurrentIsEnabled=True, CurrentIsOffscreen=False, CurrentIsPassword=False
        )
        tree.find.return_value = [close]
        tree.inside.return_value = True
        token = nav.tab_snapshot(current)
        self.assertEqual(nav.close_tab(current, token), "blocked")
        rows.append(peer)
        selected.item = 3
        self.assertEqual(nav.close_tab(current, token), "blocked")
        selected.item = 1
        tree.address.return_value = "https://archive.example.org/next"

        def invoke(node, check):
            if not check():
                return False
            self.assertIs(node, close)
            rows.remove(selected)
            peer.active = True
            return True

        tree.invoke.side_effect = invoke
        self.assertEqual(nav.close_tab(current, token), "blocked")
        self.assertEqual(len(rows), 2)
        tree.address.return_value = token[2]
        with patch.object(navigation.win, "front", return_value=current):
            self.assertEqual(nav.close_tab(current, token), "completed")
        self.assertEqual(rows, [peer])
        self.assertEqual(nav.close_tab(current, token), "blocked")

    def test_blank_interior_is_relative_to_actual_frame(self):
        from freefall.live.selected_window import open_region
        from PIL import Image, ImageDraw

        for w, h in ((720, 480), (620, 560)):
            image = Image.new("RGB", (w, h), "#333")
            rect = (w // 4, h // 3, 4 * w // 5, 5 * h // 6)
            ImageDraw.Draw(image).rectangle(rect, fill="#efe9cd")
            data = io.BytesIO()
            image.save(data, "JPEG")
            l, t, r, b = open_region(data.getvalue(), w, h)
            self.assertTrue(rect[0] < l < w // 2 < r < rect[2] and rect[1] < t < h // 2 < b < rect[3])
            self.assertIsNone(open_region(data.getvalue(), w + 1, h))
        self.assertIsNone(open_region(b"broken", 520, 480))

    def test_browser_address_locator_rechecks_live_value_owner_and_page_boundary(self):
        tree = Mock()
        nav = navigation.Navigator(tree, lambda: True, Mock())
        w = Mock(key=(7,9,10))
        root, bar, page = Mock(CurrentControlType=50032), Mock(CurrentControlType=50021), Mock(CurrentControlType=50030)
        item = Mock(CurrentControlType=50004, CurrentIsPassword=False, CurrentHasKeyboardFocus=False,
                    CurrentClassName="OmniboxViewViews")
        route = {item: bar, bar: root, page: root}
        tree.root.return_value = root
        tree.api.ControlViewWalker.GetParentElement.side_effect = route.get
        tree.api.CompareElements.side_effect = lambda a,b: a is b
        tree.find.return_value = [item]
        tree.value.side_effect = ["first", "next"]
        with patch.object(navigation.win, "browser_controls", return_value=[bar]) as scan:
            self.assertEqual(nav.location(w), "first")
            self.assertEqual(nav.location(w), "next")
            self.assertEqual(scan.call_count, 1)
            route[bar] = page
            self.assertEqual(nav.location(w), "")
            route[bar] = root
            item.CurrentHasKeyboardFocus = True
            self.assertEqual(nav.location(w), "")
            item.CurrentHasKeyboardFocus = False
            route[bar] = Mock(CurrentControlType=50032)
            self.assertEqual(nav.location(w), "")
            self.assertEqual(tree.value.call_count, 2)
            self.assertIsNone(nav.address_control)

    def test_capability_landing_requires_unique_selected_tab_and_unchanged_foreground(self):
        nav = Mock(valid=lambda: True)
        sites = dispatch.Sites(nav)
        prior = Mock(key=(1,2,3))
        prior.current.return_value = True
        row = Mock(active=True, menu=False, account=False, win=Mock(key=(2,3,4)))
        row.win.current.return_value = True
        nav.tabs.return_value = [row]
        def focus():
            return sites.foreground_landing(prior, "https://example.org/", "default")
        self.assertTrue(focus())
        nav.focus.assert_called_once_with(row.win, row)
        nav.focus.reset_mock()
        nav.tabs.return_value = [row, row]
        self.assertFalse(focus())
        nav.tabs.return_value = [row]
        row.active = False
        self.assertFalse(focus())
        row.active = True
        row.account = True
        self.assertFalse(focus())
        row.account = False
        prior.current.side_effect = [True, False]
        self.assertFalse(focus())
        nav.focus.assert_not_called()

    def test_observed_outcomes_suggestion_replaces_only_proven_token_pair(self):
        for scenario in ("stable", "competing", "changed", "unrelated", "atomic"):
            with self.subTest(scenario=scenario):
                nav = Mock(valid=lambda: True)
                w = SimpleNamespace(key=1, current=lambda *a: True)
                box = object()
                nav.tree.key.side_effect = lambda n: id(n)
                editor = editors.Editor(nav, w, box, "owner", Mock(), True)
                before, after = "threerivers@example.org", "three.rivers@example.org"
                values = [before]
                removals = []
                choices = []
                node = SimpleNamespace(CurrentHasKeyboardFocus=True, CurrentIsPassword=False, text="")
                old = SimpleNamespace(CurrentControlType=50000, CurrentName="Remove " + before)
                new = SimpleNamespace(CurrentControlType=50000, CurrentName="Remove " + after)
                option = SimpleNamespace(CurrentName=after)
                other = SimpleNamespace(CurrentName="three.ri.vers@example.org")
                editor.current = lambda identity: identity == editor.identity and not (scenario=="changed" and len(choices)>0)
                editor.field = lambda key: node
                editor.focus = lambda item: True
                editor.header = lambda: [old,new] if len(values)==2 else [new]
                def read(key):
                    editor.remove = (old if before in values else new) if len(values)==1 else None
                    return values[0] if len(values)==1 else None
                editor.read = read
                nav.tree.value.side_effect = lambda n:n.text
                pattern = nav.tree.pattern.return_value
                pattern.CurrentIsReadOnly = False
                pattern.SetValue.side_effect = lambda v:setattr(node,"text",v)
                nav.tree.linked_choices.return_value = ([option,other] if scenario=="competing" else
                    [SimpleNamespace(CurrentName="three@other.test")] if scenario=="unrelated" else [option])
                def invoke(item, valid):
                    self.assertTrue(valid())
                    if item is option:
                        choices.append(item)
                        node.text = ""
                        if scenario=="atomic":
                            values.clear()
                        values.append(after)
                    else:
                        self.assertIs(item,old)
                        self.assertEqual(values,[before,after])
                        removals.append(item)
                        values.remove(before)
                    return True
                nav.tree.invoke.side_effect = invoke
                ledger = Evidence(editor.identity)
                with patch.object(editors,"until",side_effect=lambda valid,read,*a: read() if valid() else None):
                    state, result = ledger.edit(editor, {"recipient":"three"}, lambda:True,
                                                selectors=("recipient",),replace=True)
                if scenario in ("stable","atomic"):
                    self.assertEqual((state,result,values),("ok",{"recipient":after},[after]))
                    self.assertEqual(len(removals),int(scenario=="stable"))
                elif scenario=="changed":
                    self.assertTrue(ledger.uncertain)
                    self.assertFalse(removals)
                else:
                    self.assertEqual((values,removals,choices,node.text),([before],[],[],""))
                    self.assertEqual(state,"occupied")
                    self.assertFalse(ledger.uncertain)

    def test_search_caption_settles_during_focus_without_transferring_input(self):
        for case in ("caption","tab","window","address","cancel"):
            with self.subTest(case=case):
                nav=Mock(valid=lambda:True)
                sites=dispatch.Sites(nav)
                tree=nav.tree
                page=object()
                site="https://lookup.example.org/"
                tree.address.return_value=site
                tree.document.return_value=page
                tree.find.return_value=[]
                nav.active_site.return_value=True
                tree.api.CompareElements.side_effect=lambda a,b:a is b
                field=Mock(CurrentName="Find",CurrentControlType=50004,CurrentHasKeyboardFocus=True,
                           CurrentIsPassword=False,CurrentIsEnabled=True)
                tree.api.GetFocusedElement.return_value=field
                tree.value.return_value=""
                tree.pattern.return_value.CurrentIsReadOnly=False
                write=tree.pattern.return_value.SetValue
                class InputSeen(Exception): pass
                write.side_effect=InputSeen
                w=SimpleNamespace(program="firefox",key=(3,4,5),hosted=(),title="Opening",current=lambda:True)
                live=SimpleNamespace(**dict(vars(w),title="Ready"))
                def activate():
                    w.current=lambda:False
                    if case=="address": tree.address.return_value=site+"other"
                    if case=="tab": tree.document.return_value=object()
                    if case=="window": live.key=(3,4,6)
                    if case=="cancel": nav.valid=lambda:False
                field.SetFocus.side_effect=activate
                with patch.object(navigation.win,"front",return_value=live),patch.object(sites,"search_field",return_value=field):
                    if case=="caption":
                        with self.assertRaises(InputSeen):
                            sites.search_surface(w,"dawn",site,observed=(page,site))
                        write.assert_called_once_with("dawn")
                    else:
                        self.assertEqual(sites.search_surface(w,"dawn",site,observed=(page,site)),"blocked")
                        write.assert_not_called()
                    field.SetFocus.assert_called_once()

    def test_goal_continuity_loading_search_rebinds_before_focus_only(self):
        for mode in ("transient","identity","document","url"):
            with self.subTest(mode=mode):
                nav=Mock(valid=lambda:True)
                sites=dispatch.Sites(nav)
                page=object()
                w=SimpleNamespace(program="firefox",key=(3,4,5),hosted=(),title="Catalog",current=lambda:True)
                url="https://search.example.org/"
                field=Mock(CurrentName="Search",CurrentControlType=50004)
                nav.tree.address.return_value=url
                nav.tree.document.return_value=page
                nav.active_site.return_value=True
                nav.tree.api.CompareElements.side_effect=lambda a,b:a is b
                def evidence(_):
                    nav.tree.address.side_effect=[url,None,None]+[url if mode!="url" else url+"other"]*20
                    if mode=="document":nav.tree.document.return_value=object()
                    return []
                nav.tree.find.return_value=[]
                # Force a transient loss of URL evidence after finding the
                # editor, immediately before the first possible focus call.
                def locate(*args):
                    if nav.tree.address.side_effect is None:
                        evidence(page)
                        return field
                    return Mock(CurrentName="Search") if mode=="identity" else field
                class FocusSeen(Exception):pass
                field.SetFocus.side_effect=FocusSeen
                with patch.object(navigation.win,"front",return_value=w),patch.object(sites,"search_field",side_effect=locate):
                    if mode=="transient":
                        with self.assertRaises(FocusSeen):
                            sites.search_surface(w,"iris",url,observed=(page,url))
                        self.assertEqual(field.SetFocus.call_count,1)
                    else:
                        self.assertEqual(sites.search_surface(w,"iris",url,observed=(page,url)),"blocked")
                        field.SetFocus.assert_not_called()
                nav.tree.invoke.assert_not_called()

    def test_observed_outcomes_settled_title_only_keeps_original_document(self):
        for same in (True,False):
            with self.subTest(same=same):
                nav = Mock(valid=lambda: True)
                sites = dispatch.Sites(nav)
                w = SimpleNamespace(program="firefox",key=(2,3,4),hosted=(),current=lambda:False)
                live = SimpleNamespace(program="firefox",key=w.key,hosted=(),current=lambda:True)
                root = object()
                site = "https://catalog.example.org/"
                nav.active_site.return_value=True
                nav.tree.address.return_value=site
                nav.tree.document.return_value=root if same else object()
                nav.tree.api.CompareElements.side_effect=lambda a,b:a is b
                with (patch.object(navigation.win,"front",return_value=live),
                      patch.object(sites,"search_field",return_value=None) as find,
                      patch("tentapilot.web_tasks.until",side_effect=lambda valid,read,*a:read() if valid() else None)):
                    state=sites.search_surface(w,"orchid",site,observed=(root,site))
                self.assertEqual(state,"miss" if same else "blocked")
                self.assertEqual(find.called,same)
                nav.tree.pattern.assert_not_called()

    def test_observed_outcomes_close_only_new_unchanged_single_views(self):
        local = dispatch.local
        for mode in ("prior", "renamed", "new_tab", "canceled", "ok", "unknown"):
            with self.subTest(mode=mode):
                views = local.OpenedViews()
                tree = Mock()
                pattern = tree.pattern.return_value
                pattern.CurrentIsModal = False
                path = Path("Documents/Project")
                window = SimpleNamespace(program="explorer", key=(10,20,30), hwnd=10, current=lambda:True)
                views.existing = lambda:{10} if mode=="prior" else set()
                views.snapshot = Mock(return_value=(path, (1,2,3)))
                with (patch.object(local,"folder",return_value=path),
                      patch.object(local,"run",return_value="completed"),
                      patch.object(local.win,"front",return_value=window),
                      patch.object(local.win,"window",return_value=window),
                      patch.object(local.win.gui,"IsWindow",return_value=mode=="unknown"),
                      patch.object(local,"until",side_effect=lambda valid,read,*a:read() if valid() else None)):
                    self.assertEqual(views.open_folder("documents/Project",tree,lambda:True),"completed")
                    if mode=="renamed":
                        views.snapshot.return_value=(Path("other"),(1,2,3))
                    if mode=="new_tab":
                        views.snapshot.return_value=(path,None)
                    result=views.close(tree,lambda:mode!="canceled")
                    self.assertEqual(result,{"ok":"completed","unknown":"unavailable"}.get(mode,"blocked"))
                    if mode in ("ok","unknown"):
                        self.assertEqual(views.close(tree,lambda:True),"blocked")
                        pattern.Close.assert_called_once()
                    else:
                        pattern.Close.assert_not_called()

    def test_catalog_isolated_action_worker_encrypts_and_next_worker_recalls(self):
        # Start a clean interpreter, without the desktop test harness's DLL bootstrap.
        program = """
from freefall.live.desktop import Commands
from tentapilot import STATE
from pathlib import Path
import sys
assert STATE == Path(sys.argv[1])/"TentaPilot"
cmd=Commands()
cmd.enable_recovery()
assert cmd.journal is not None
if sys.argv[2]=="disabled":
    assert cmd.experience is None
    raise SystemExit
book=cmd.experience.catalog
lib=book.library
profile=dict(app="Studio",binary="b"*24,version="f"*16,site="")
row=dict(kind="group",ref="c7_2",label="Layers")
if sys.argv[2]=="save":
    book.observe(profile,0,[row],[dict(kind="option",label="Sepia")],dict(op="expand",ref="c7_2"),
                 "win","accessibility",lambda:True)
    assert b"Studio" not in lib.path.read_bytes()
else:
    assert len(lib.gallery()[2])==1
    hints=book.observe(profile,0,[],[dict(row,ref="c11_9")],dict(op="inspect"),"read","accessibility",
                       lambda:True,query="Sepia")
    assert hints==[["c11_9","related group"]],hints
    assert not lib.snapshot()[2]
    assert lib.change(0,clear=True)
    assert not lib.gallery()[2]
"""
        with TemporaryDirectory() as folder:
            env={k:os.environ[k] for k in session.COMMON if k in os.environ}
            env["LOCALAPPDATA"]=folder
            for mode in ("save","load","disabled"):
                if mode=="disabled":
                    env["TENTAPILOT_ACCESS"]="apps,inspect"
                proc=subprocess.run([sys.executable,"-I","-B","-c",program,folder,mode],
                                    env=env,cwd=tp.BRAIN,capture_output=True,timeout=12)
                self.assertEqual(proc.returncode,0,proc.stderr.decode(errors="replace")[-450:])


    def test_catalog_dispatch_joins_window_and_site_and_rejects_changed_documents(self):
        from freefall.live import learning, recall
        d = self.traffic()
        d.s.access = {"inspect","memory","web","apps"}
        with TemporaryDirectory() as folder:
            image = Path(folder)/"fixture.bin"
            image.write_bytes(b"fixture")
            d.library = recall.Library(Path(folder)/"book.db", bytes, bytes)
            token = "a"*32
            target = SimpleNamespace(hwnd=77, pid=238, started=421)
            w = SimpleNamespace(key=(77,238,421), current=lambda:True, hosted=(), program="generic",title="not stored")
            d.bound = w
            with patch.object(dispatch.win,"process",return_value=(image,421)), \
                    patch.object(dispatch.win,"BROWSERS",{"synthetic"}):
                line, = d.study_lease(token,w)
                profile,stamp = learning.unpack(line.split()[-1],target)
                self.assertEqual((profile["app"],profile["site"],stamp),("generic","",0))
                self.assertNotIn("not stored",str(profile))
                d.record_focus(w)
                d.readers.shutdown(wait=True)
                self.assertEqual(d.library.gallery()[2][0]["app"],"generic")
                self.assertEqual(d.library.gallery()[2][0]["wins"],1)
                w.program="synthetic"
                tree=d.nav.tree
                tree.address.return_value="https://desk.orchid.org/record/name?private=yes"
                tree.api.CompareElements.return_value=True
                self.assertEqual(d.study_lease(token,w),("atlas "+token+" check",))
                data=d.verify_study(token)
                profile,_=learning.unpack(data,target)
                self.assertEqual(profile["site"],"desk.orchid.org")
                self.assertNotIn("private",str(profile))
                self.assertEqual(d.verify_study(token),"-")
                d.study_lease(token,w)
                tree.address.return_value="https://changed.orchid.org/"
                self.assertEqual(d.verify_study(token),"-")
                d.study_lease(token,w)
                tree.api.CompareElements.return_value=False
                self.assertEqual(d.verify_study(token),"-")
                w.program="unfamiliar"
                tree.api.CompareElements.return_value=True
                def document_roots(*args,tab_evidence,**kwargs):
                    tab_evidence.append(object())
                    return [tree.document(w)]
                tree.browser_items.side_effect=document_roots
                d.nav.location.return_value=None
                self.assertFalse(d.study_lease(token,w))
                d.nav.location.return_value="https://changed.orchid.org/"
                self.assertEqual(d.study_lease(token,w),("atlas "+token+" check",))
                self.assertEqual(learning.unpack(d.verify_study(token),target)[0]["site"],"changed.orchid.org")
                w.program="synthetic"
                d.s.access.remove("web")
                self.assertFalse(d.study_lease(token,w))
                w.program="generic"
                d.s.access.remove("memory")
                self.assertFalse(d.study_lease(token,w))
                d.s.access.add("memory")
                self.assertTrue(d.library.change(0,controls=False))
                self.assertFalse(d.study_lease(token,w))

    def test_catalog_memory_manager_default_controls_review_and_deletion(self):
        from freefall.live import learning, recall
        from tentapilot import panels
        from PySide6.QtWidgets import QApplication
        with TemporaryDirectory() as folder, patch.dict(os.environ,QT_QPA_PLATFORM="offscreen"):
            qt = QApplication.instance() or QApplication(["Test","-platform","offscreen"])
            self.assertEqual(qt.platformName(),"offscreen")
            lib=recall.Library(Path(folder)/"book.db",lambda b:b[::-1],lambda b:b[::-1])
            profile=dict(app="Miniature",binary="e"*24,version="0"*16,site="")
            learning.Catalog(lib).observe(profile,0,[],[dict(kind="button",label="New brush")],
                dict(op="inspect"),"read","accessibility",lambda:True)
            catalog=navigation.local.AppCatalog()
            items=[SimpleNamespace(Name="West Studio",Path="omitted"), SimpleNamespace(Name="Miniature",Path="hidden")]
            catalog.refresh(lambda:True, SimpleNamespace(Count=2,Item=lambda i:items[i]))
            bar=SimpleNamespace(s=SimpleNamespace(access={"inspect","memory","web","apps"}),
                                dispatch=SimpleNamespace(catalog=catalog))
            ui=panels.MemoryPanel(bar,lib)
            try:
                self.assertTrue(ui.learning)
                self.assertTrue(ui.research)
                ui.switch_public()
                self.assertFalse(ui.research)
                with patch.object(catalog,"warm"):
                    ui.filter_by.setCurrentIndex(6)
                self.assertEqual(ui.list.count(),2)
                self.assertFalse(ui.selected)
                self.assertTrue(ui.remove.isHidden())
                self.assertFalse(ui.wipe.isEnabled())
                self.assertEqual(len(lib.gallery()[2]),1)
                ui.filter_by.setCurrentIndex(5)
                ui.search.setText("miniature")
                self.assertEqual(ui.list.count(),1)
                self.assertIn("button",ui.graph.toPlainText())
                self.assertNotIn("New brush",ui.graph.toPlainText())
                self.assertFalse(ui.grab().isNull())
                ui.switch_public()
                self.assertFalse(lib.public_enabled())
                self.assertEqual(ui.confirming,"research")
                ui.cancel_delete()
                ui.switch_public()
                ui.delete()
                self.assertTrue(lib.public_enabled())
                ui.switch_public()
                self.assertFalse(lib.public_enabled())
                ui.switch_controls()
                self.assertFalse(lib.controls_enabled())
                ui.confirm(True)
                ui.delete()
                self.assertEqual(len(lib.gallery()[2]),1)
                ui.cancel_delete()
                ui.confirm(False)
                ui.delete()
                self.assertFalse(lib.gallery()[2])
            finally:
                ui.close()

    def test_observed_outcomes_control_hint_never_replaces_live_validation(self):
        nav = Mock(valid=lambda:True)
        sites = dispatch.Sites(nav)
        root = object()
        focused = SimpleNamespace(CurrentControlType=50003, CurrentHasKeyboardFocus=True,
            CurrentIsEnabled=True, CurrentIsOffscreen=False, CurrentIsPassword=False,
            CurrentAriaRole="searchbox")
        nav.tree.api.GetFocusedElement.return_value = focused
        nav.tree.pattern.return_value.CurrentIsReadOnly = False
        nav.tree.find.return_value = []
        nav.tree.inside.return_value = True
        self.assertIs(sites.search_field(root, "ComboBox"), focused)
        nav.tree.find.assert_not_called()
        for key, value in (("CurrentIsPassword",True), ("CurrentHasKeyboardFocus",False),
                           ("CurrentIsEnabled",False), ("CurrentAriaRole","textbox")):
            with patch.object(focused, key, value):
                self.assertIsNone(sites.search_field(root,"ComboBox"))
        nav.tree.inside.return_value = False
        self.assertIsNone(sites.search_field(root,"ComboBox"))
        self.assertGreater(nav.tree.find.call_count,0)

    def test_search_respects_the_requested_browser_and_reuses_verified_origin(self):
        nav = Mock(scope="https://www.example.org/", browser="firefox", valid=lambda: True)
        first = SimpleNamespace(program="firefox", key=(1, 2, 3))
        second = SimpleNamespace(program="msedge", key=(9, 10, 11))
        nav.active_site.side_effect = lambda w, site: site == nav.scope
        sites = dispatch.Sites(nav)
        with (
            patch.object(navigation.win, "front", return_value=first),
            patch.object(sites, "search_surface", return_value="completed") as search,
        ):
            self.assertTrue(sites.search("firefox\nhttps://example.org/\nmango", False))
            search.assert_called_once_with(first, "mango", nav.scope)
            nav.navigation.assert_not_called()
        nav.navigation.return_value = "focused"
        with patch.object(navigation.win, "front", side_effect=[second, first]):
            self.assertIs(sites.open_page(nav.scope, "firefox"), first)
            nav.navigation.assert_called_once_with("open_website", "firefox\n" + nav.scope)

    def test_search_rebinds_after_focus_but_never_submits_to_a_suggestion(self):
        for case in ("replaced", "virtual", "held", "different"):
            with self.subTest(case):
                agent = Mock(valid=lambda: True)
                tree = agent.tree
                app = SimpleNamespace(program="workbench", hosted=(), key=(4, 5, 6), current=lambda: True)
                field = SimpleNamespace(
                    CurrentName="Find",
                    CurrentControlType=50003,
                    CurrentHasKeyboardFocus=False,
                    CurrentIsPassword=False,
                    CurrentIsEnabled=True,
                    CurrentIsOffscreen=False,
                    SetFocus=Mock(),
                )
                later = SimpleNamespace(
                    **dict(
                        vars(field),
                        CurrentName="Other" if case == "different" else "Find",
                        CurrentHasKeyboardFocus=True,
                    )
                )
                item = SimpleNamespace(CurrentIsPassword=False, CurrentControlType=50007)
                result = SimpleNamespace(
                    CurrentName="Two pears", CurrentIsPassword=False, CurrentIsOffscreen=False
                )
                selected = case in ("virtual", "held")
                state = {"value": "", "sent": False}
                tree.api.CompareElements.side_effect = lambda a, b: a is b
                tree.api.GetFocusedElement.side_effect = lambda: (
                    (field if field.CurrentHasKeyboardFocus else item) if selected else later
                )
                tree.inside.return_value = True
                tree.linked_choices.return_value = [item]
                tree.value.side_effect = lambda node: state["value"]
                tree.find.side_effect = lambda root, kind, **kwargs: (
                    [result] if kind == "Text" and state["sent"] else []
                )

                def write(value):
                    state["value"] = value
                    if case == "virtual":
                        field.CurrentHasKeyboardFocus = True

                tree.pattern.return_value.CurrentIsReadOnly = False
                tree.pattern.return_value.SetValue.side_effect = write
                sites = dispatch.Sites(agent)
                sites.search_field = Mock(
                    side_effect=lambda root: field if selected or not field.SetFocus.called else later
                )

                def submit(keys, valid):
                    self.assertEqual(keys, (13,))
                    self.assertTrue(valid())
                    self.assertIn(case, ("virtual", "replaced"))
                    state["sent"] = True
                    return True

                with (
                    patch.object(navigation.win, "front", return_value=app),
                    patch.object(navigation.win, "shortcut", side_effect=submit),
                ):
                    status = sites.search_surface(app, "pears")
                self.assertEqual(status, {"held": "unavailable", "different": "miss"}.get(case, "completed"))
                self.assertEqual(
                    tree.pattern.return_value.SetValue.call_count, 0 if case == "different" else 1
                )

    def test_shared_search_checks_field_role_and_result_in_arbitrary_windows(self):
        for program in ("storybook", "firefox"):
            nav = Mock(valid=lambda: True)
            site = dispatch.Sites(nav)
            w = SimpleNamespace(program=program, hosted=(), key=(1, 2, 3), current=lambda: True)
            field = SimpleNamespace(
                CurrentIsPassword=False,
                CurrentIsEnabled=True,
                CurrentIsOffscreen=False,
                CurrentAriaRole="searchbox",
                CurrentName="Catalog",
                CurrentHasKeyboardFocus=True,
                SetFocus=Mock(),
            )
            other = SimpleNamespace(**dict(vars(field), CurrentAriaRole="textbox", CurrentName="Comments"))
            sent = []
            matches = SimpleNamespace(
                CurrentName="Blue pears", CurrentIsPassword=False, CurrentIsOffscreen=False
            )
            input_role = "ComboBox" if program == "firefox" else "Edit"
            nav.tree.find.side_effect = lambda root, role, **opts: (
                [field, other] if role == input_role else ([matches] if sent and role == "ListItem" else [])
            )
            nav.tree.pattern.return_value.CurrentIsReadOnly = False
            nav.tree.value.side_effect = ["", "", "pears", "pears", "pears"]
            nav.tree.address.return_value = "https://fruit.example.org/"
            nav.active_site.return_value = True
            nav.tree.api.GetFocusedElement.return_value = field
            nav.tree.api.CompareElements.side_effect = lambda a, b: a is b

            def submit(keys, check):
                if not check():
                    return False
                sent.append(keys)
                return True

            with (
                patch.object(navigation.win, "front", return_value=w),
                patch.object(navigation.win, "shortcut", side_effect=submit),
            ):
                self.assertEqual(site.search_surface(w, "pears"), "completed")
            self.assertEqual(sent, [(13,)])
            nav.tree.pattern.return_value.SetValue.assert_called_once_with("pears")
            other.CurrentAriaRole = "searchbox"
            self.assertIsNone(site.search_field(None))
            field.CurrentIsPassword = True
            other.CurrentIsEnabled = False
            self.assertIsNone(site.search_field(None))
            w.current = lambda: False
            self.assertEqual(site.search_surface(w, "more"), "blocked")

    def test_grouped_results_require_new_linked_rows_and_exact_query(self):
        from tentapilot.web_tasks import grouped_results
        url = "https://library.example/results?item=red+balls"
        earlier = {("ListItem","First row with a link"), ("Hyperlink","First row")}
        current = earlier | {("ListItem","Woven basket in different colors"), ("Hyperlink","Woven basket"),
                             ("ListItem","Sports supplies for teams"), ("Hyperlink","Sports supplies")}
        self.assertTrue(grouped_results(url, "red balls", earlier, current))
        self.assertFalse(grouped_results(url, "red", earlier, current))
        self.assertFalse(grouped_results(url, "red balls", current, current))
        self.assertFalse(grouped_results(url, "red balls", earlier, current - {("Hyperlink","Woven basket")}))
        self.assertFalse(grouped_results(url, "red balls", earlier, current - {("ListItem","Sports supplies for teams")}))

    def test_capability_portal_readback_needs_a_matching_host_path_and_title(self):
        from tentapilot.web_tasks import result_destination
        source = "https://www.library.example.org/"
        target = "https://de.library.example.org/topics/Pine_tree"
        label = "Pine tree - Library"
        self.assertTrue(result_destination(source,target,label,"Pine trees"))
        for url, title in ((target+"s",label),(target,"Other page"),
                           (target.replace("de.","evil"),label),
                           (target.replace(".org/",".org.invalid/"),label),
                           (target.replace("https","http"),label)):
            self.assertFalse(result_destination(source,url,title,"Pine trees"))

    def test_search_initialisms_require_context_in_title_and_path(self):
        from tentapilot.web_tasks import expanded_title

        query = "Northside AI to Lakeside AI"
        title = "Northside Ash Island to Lakeside Ash Island - Listing"
        url = "https://www.folio.org/index/Northside+Ash+Island/Lakeside+Ash+Island"
        self.assertTrue(expanded_title(query, title, url))
        self.assertFalse(expanded_title(query, title.replace("Ash", "Azul"), url))
        self.assertFalse(expanded_title(query, title, url.replace("Ash", "Other")))
        self.assertFalse(expanded_title(query.replace(" AI", " ai"), title, url))
        self.assertFalse(expanded_title("Lakeside AI to Northside AI", title, url))

    def test_observed_service_landing_requires_fresh_match_and_no_transferred_input(self):
        nav = Mock(valid=lambda: True)
        w = Mock(program="firefox", title="Folio Music")
        site = dispatch.Sites(nav)
        alias = "https://www.folio.org/music"
        address = alias + "/library"
        snap = (w, (1,), address)
        nav.tab_snapshot.return_value = snap
        nav.active_site.return_value = True
        self.assertEqual(site.public_landing(w, alias), snap)
        self.assertIsNone(site.public_landing(w, alias + "al"))
        nav.tab_snapshot.return_value = (w, (1,), address.replace("folio.org", "folio.org.attacker.net"))
        self.assertIsNone(site.public_landing(w, alias))
        value = "default\n" + alias + "\nstrings"
        site.search_redirect = (value, snap)
        with (
            patch.object(navigation.win, "front", return_value=w),
            patch.object(site, "search_surface") as action,
        ):
            self.assertEqual(site.public_search(value, rebound=True), "blocked")
            self.assertIsNone(site.search_redirect)
            action.assert_not_called()

    def test_search_suggestion_needs_a_unique_submit_in_the_same_landmark(self):
        site = dispatch.Sites(Mock())
        tree = site.tree
        active = Mock(CurrentControlType=50007, CurrentIsPassword=False)
        root, field = Mock(), Mock()
        group = Mock(CurrentAriaRole="search")
        tree.api.ControlViewWalker.GetParentElement.return_value = group
        tree.api.CompareElements.side_effect = lambda a, b: a is b
        tree.inside.return_value = True
        site.search_field = Mock(return_value=field)
        b = Mock(CurrentName="Search", CurrentIsEnabled=True, CurrentIsPassword=False)
        tree.find.return_value = [b]
        self.assertIs(site.search_submit(root, field, active), tree.pattern.return_value)
        tree.pattern.assert_called_once_with(b, "Invoke")
        tree.find.return_value = [b, b]
        self.assertIsNone(site.search_submit(root, field, active))
        tree.find.return_value = [b]
        tree.inside.return_value = False
        self.assertIsNone(site.search_submit(root, field, active))
        tree.inside.return_value = True
        active.CurrentIsPassword = True
        self.assertIsNone(site.search_submit(root, field, active))
        tree.pattern.return_value.Invoke.assert_not_called()

    def test_registered_display_name_binds_to_executable_and_process_lifetime(self):
        local = navigation.local
        with TemporaryDirectory() as d:
            target = Path(d).resolve() / "Arbor" / "arbr.exe"
            target.parent.mkdir()
            target.touch()
            item = SimpleNamespace(Path=r"{12345678-1234-1234-1234-123456789abc}\Arbor\arbr.exe")
            props = {"System.Link.TargetParsingPath": str(target), "System.Link.Arguments": None}
            item.ExtendedProperty = props.get
            with patch.dict(os.environ, ProgramFiles=d):
                self.assertEqual(local.registered_target(item), target)
                props["System.Link.Arguments"] = "-a"
                self.assertIsNone(local.registered_target(item))
                props["System.Link.Arguments"] = None
                props["System.Link.TargetParsingPath"] = str(target.with_name("other.exe"))
                self.assertIsNone(local.registered_target(item))
            w = SimpleNamespace(
                key=(1, 2, 3), pid=2, born=3, program="arbr", name="arbr", current=lambda: True
            )
            nav = navigation.Navigator(None, lambda: True, Mock())
            with (
                patch.object(local, "registration", return_value=(target, None)),
                patch.object(navigation.win, "windows", return_value=[w]),
                patch.object(navigation.win, "process", return_value=(target, 3)) as process,
                patch.object(nav, "activate_app", return_value=w),
                patch.object(local, "start") as start,
            ):
                self.assertEqual(nav.app("launch_installed", "Arbor Studio"), "focused")
                start.assert_not_called()
                process.return_value = (target, 42)
                self.assertFalse(local.belongs_to(w, target))
                process.return_value = (target.parent.parent / target.name, 3)
                self.assertFalse(local.belongs_to(w, target))

    def test_preview_keeps_longer_current_name_until_speech_is_complete(self):
        nav = navigation.Navigator(None, lambda: True, lambda *a: None)
        with patch.object(navigation.local, "registration") as reg:
            for label in ("Orchid++", "Orchid Studio", "Orchid 7.2"):
                current = SimpleNamespace(name=label,program="studio")
                with patch.object(navigation.win,"front",return_value=current):
                    self.assertEqual(nav.app("open_app", "Orchid", early=True, launch=True),"name_miss")
            reg.assert_not_called()

    @patch.object(navigation.local, "registration", return_value=(None, "not_installed"))
    def test_launch_requires_a_unique_matching_window_and_observed_focus(self, registered):
        nav = navigation.Navigator(None, lambda: True, lambda *a: None)
        old = SimpleNamespace(key=(1, 2, 3), name="Other", program="other", title="Studio")
        new = SimpleNamespace(
            key=(7, 8, 9),
            name="Studio",
            program="studio",
            current=Mock(return_value=False),
            reveal=Mock(return_value=True),
        )

        def focus(w):
            self.assertIs(w, new)
            new.current.return_value = True
            return True

        with (
            patch.object(navigation.win, "windows", side_effect=[[old], [old], [old, new]]),
            patch.object(navigation.local, "start", return_value="completed") as start,
            patch.object(nav, "focus", side_effect=focus),
        ):
            self.assertEqual(nav.app("launch_installed", "Studio"), "focused")
            start.assert_called_once()
            self.assertIs(nav.focused, new)
        with (
            patch.object(navigation.win, "windows", return_value=[old]),
            patch.object(navigation.local, "start", return_value="completed"),
            patch.object(navigation, "until", side_effect=lambda valid, check, timeout: check()),
        ):
            self.assertEqual(nav.app("launch_installed", "Studio"), "unavailable")
            self.assertIsNone(nav.focused)

    def test_secondary_toolbar_cannot_displace_document_or_hide_a_modal(self):
        w = navigation.win
        doc = w.Window(1, 2, 3, "studio", "Document")
        tools = w.Window(4, 2, 3, "studio", "Tools")
        peer = w.Window(5, 6, 7, "studio", "Document 2")
        with (
            patch.object(w.gui, "GetWindow", side_effect=lambda h, _: 1 if h == 4 else 0),
            patch.object(w.gui, "IsWindowEnabled", return_value=True) as enabled,
            patch.object(w, "front", return_value=None),
        ):
            self.assertEqual(w.primary_windows([tools, doc, peer]), [doc, peer])
            enabled.return_value = False
            self.assertIn(tools, w.primary_windows([tools, doc, peer]))

    def test_activation_requires_exposure_and_same_program_after_title_refresh(self):
        nav = navigation.Navigator(None, lambda: True, lambda *a: None)
        old = SimpleNamespace(hwnd=1, key=(1, 2, 3), hosted=(), program="editor", title="Restoring")
        new = SimpleNamespace(**vars(old))
        new.title = "Document"
        new.current = Mock(return_value=True)
        new.reveal = Mock(return_value=False)
        with (
            patch.object(navigation.win, "window", return_value=new),
            patch.object(nav, "focus", side_effect=lambda w: w is new),
        ):
            self.assertIsNone(nav.activate_app(old))
            new.reveal.return_value = True
            self.assertIs(nav.activate_app(old), new)
            self.assertIsNone(nav.activate_app(old, allow_title_change=False))
            new.key = (1, 2, 4)
            self.assertIsNone(nav.activate_app(old))

    def test_followup_cannot_bind_the_previous_app_after_focus_drift(self):
        agent = object.__new__(dispatch.Dispatcher)
        agent.bound = None
        agent.trace = Mock()
        agent.pending_page = None
        agent.disabled = False
        agent.activated = navigation.win.Window(1, 2, 3, "studio", "Studio")
        with patch.object(
            navigation.win, "front", return_value=navigation.win.Window(4, 5, 6, "text", "Other")
        ):
            self.assertEqual(agent.bind(dict(action="view_window", token="test")), ("blocked",))

    def test_selection_refresh_is_read_only_and_anchored_to_the_observed_tab(self):
        from dataclasses import replace
        agent = object.__new__(dispatch.Dispatcher)
        old = dispatch.win.Window(1,2,3,"writer","Page One")
        live = replace(old,title="Second")
        agent.bound = old
        agent.hearing = 3
        agent.valid = lambda:True
        agent.caret = (old,123)
        agent.tab_transition = old,"Second",(4,2),3,dispatch.time.monotonic()+5
        agent.tab_identity = Mock(return_value=(8,2))
        with patch.object(dispatch.win,"front",return_value=live) as front:
            self.assertFalse(agent.follow_selection(old,monitor=False))
            agent.tab_identity.return_value = (4,2)
            front.return_value = replace(live,born=13)
            self.assertFalse(agent.follow_selection(old,monitor=False))
            front.return_value = live
            self.assertTrue(agent.follow_selection(old,monitor=False))
            self.assertIsNone(agent.caret)
            self.assertIs(agent.bound,live)
            self.assertFalse(agent.follow_selection(old,monitor=False))

    def test_title_change_requires_both_original_tab_and_document(self):
        from dataclasses import replace

        agent = object.__new__(dispatch.Dispatcher)
        agent.trace = Mock()
        agent.nav = Mock()
        agent.bound = agent.pending_page = agent.activated = None
        heard = agent.speech = navigation.win.Window(8, 2, 3, "firefox", "Loading")
        current = replace(heard, title="Article")
        address = "https://archive.example.org/article"
        agent.spoken_tab = (heard, (4,), address)
        with patch.object(navigation.win, "front", return_value=current):
            agent.nav.tab_snapshot.return_value = (current, (4,), address)
            self.assertEqual(agent.action_surface(), current)
            for witness in ((current, (5,), address), (current, (4,), address + "2"), None):
                agent.nav.tab_snapshot.return_value = witness
                self.assertIsNone(agent.action_surface())
        with patch.object(navigation.win, "front", return_value=heard):
            agent.nav.tab_snapshot.return_value = (heard, (7,), address)
            self.assertIsNone(agent.action_surface())

    def test_first_read_tracks_the_spoken_window_until_verified_navigation(self):
        agent = object.__new__(dispatch.Dispatcher)
        agent.trace = agent.remember_focus = Mock()
        agent.valid = lambda: True
        agent.bound = agent.activated = agent.pending_page = None
        agent.disabled = False
        agent.speech = navigation.win.Window(1, 2, 3, "fixture", "Selected")
        with patch.object(navigation.win, "front", return_value=agent.speech) as front:
            self.assertEqual(agent.action_surface(), agent.speech)
            for change in (dict(title="Another"), dict(born=77), dict(hosted=(4, 5, 6, "other"))):
                front.return_value = dispatch.replace(agent.speech, **change)
                self.assertEqual(agent.bind(dict(action="view_window", token="test")), ("blocked",))
            agent.sites = Mock()
            agent.pending_page = ("https://example.org/", "firefox")
            agent.sites.wait_page.return_value = None
            self.assertIsNone(agent.action_surface())
            self.assertTrue(agent.pending_page)
            page = navigation.win.Window(7, 8, 9, "firefox", "New page")
            front.return_value = agent.sites.wait_page.return_value = page
            self.assertIs(agent.action_surface(), page)
            self.assertIs(agent.activated, page)
            front.return_value = agent.speech
            self.assertIsNone(agent.action_surface())

    def test_window_protocol(self):
        self.assertNotEqual(navigation.app_key("Studio"), navigation.app_key("Studio++"))
        self.assertEqual(navigation.app_key("Studio ++"), navigation.app_key("Studio++"))
        w = SimpleNamespace(
            program="fixture",
            hosted=(),
            name="Fixture",
            title="Example",
            current=lambda: True,
            focus=lambda valid: valid(),
            reveal=lambda valid: valid(),
        )
        nav = navigation.Navigator(None, lambda: True, lambda *a: None)
        with patch.object(navigation.win, "windows", return_value=[w]):
            self.assertEqual(nav.app("focus_window", "Fixture"), "completed")
            self.assertEqual(nav.app("open_app", "Fixture"), "focused")
            self.assertEqual(nav.app("focus_window", "Elsewhere"), "name_miss")

    def test_edit_retains_only_exact_modified_document(self):
        win = navigation.win
        w = win.Window(8, 12, 44, "sample", "Example document")
        agent = object.__new__(dispatch.Dispatcher)
        agent.edit_target = None
        modified = dispatch.replace(w, title="*" + w.title)
        with patch.object(win, "front", return_value=modified) as current:
            self.assertFalse(agent.bound_current(w))
            agent.edit_target = w
            self.assertTrue(agent.bound_current(w))
            for change in (dict(title="*Other"), dict(born=75), dict(hwnd=7), dict(pid=100)):
                current.return_value = dispatch.replace(modified, **change)
                self.assertFalse(agent.bound_current(w))
            agent.edit_target = dispatch.replace(w, program="chrome")
            current.return_value = dispatch.replace(modified, program="chrome")
            self.assertFalse(agent.bound_current(agent.edit_target))

    def test_transient_browser_gap_does_not_discard_registered_transport(self):
        agent = object.__new__(dispatch.Dispatcher)
        w = Mock(program="chrome", title="Example")
        agent.disabled = agent.form = False
        agent.s = Mock()
        agent.trace = Mock()
        agent.bound = w
        agent.link = SimpleNamespace(ready=False, registered=True)
        item = dict(action="view_window", token="a" * 32)
        self.assertEqual(agent.bind(item), ("browser " + item["token"] + " ready", "completed"))
        link = chrome.Link()
        link.lock = Mock()
        link.lock.acquire.return_value = False
        with patch.object(chrome.Link, "registered", True), patch.object(link, "open") as op:
            self.assertEqual(
                link.act("https://example.test/", "Example", "", lambda: True), {"status": "blocked"}
            )
            link.lock.acquire.assert_called_once_with(timeout=0.16)
            op.assert_not_called()

    def test_only_read_only_inspection_can_restore_document_focus(self):
        tree = Mock()
        nav = navigation.Navigator(tree, lambda: True, Mock())
        doc = Mock(
            CurrentIsOffscreen=False,
            CurrentIsPassword=False,
            CurrentIsEnabled=True,
            CurrentIsKeyboardFocusable=True,
        )
        tree.value.return_value = address = "https://example.test/"
        for same, step, calls in [
            (True, dict(op="inspect", text="Opacity"), 2),
            (True, dict(op="set_value", text="Opacity", value=30), 1),
            (False, dict(op="inspect"), 1),
        ]:
            doc.SetFocus.reset_mock()
            tree.api.CompareElements.return_value = same
            link = Mock()
            link.act.return_value = {"status": "blocked"}
            nav.web_action(link, Mock(), address, chrome.payload(step), None, lambda: True, document=doc)
            self.assertEqual(link.act.call_count, calls)
            self.assertEqual(doc.SetFocus.call_count, calls - 1)

    def test_link_receipt_needs_exact_preobserved_destination_and_document(self):
        tree = Mock()
        probe = navigation.Navigator(tree, lambda: True, Mock())
        start = "https://example.test/docs"
        end = start + "?page=2"
        window, doc, anchor = Mock(), Mock(), Mock()
        tree.document.return_value = doc
        tree.find.return_value = [anchor]
        for target, actual, same, verified in [
            (end, end, True, True),
            (end, end, False, False),
            (end, start + "?page=3", True, False),
            (start, start, True, False),
            ("https://other.test/", "https://other.test/", True, False),
        ]:
            link = Mock()
            state = [start]
            tree.value.side_effect = lambda node: target if node is anchor else state[0]
            tree.api.CompareElements.return_value = same

            def click(*args):
                state[0] = actual
                return dict(status="uncertain")

            link.act.side_effect = click
            with patch.object(navigation, "until", side_effect=lambda valid, read, _: valid() and read()):
                row = probe.web_action(link, window, start, "packet", "Next", lambda: True)
            self.assertEqual(bool(row.get("linked")), verified)
            link.act.assert_called_once()

    def test_link_arrival_requires_matching_window_tab_destination_and_permission(self):
        tree = Mock()
        w = navigation.win.Window(1, 2, 3, "chrome", "Index")
        loaded = dispatch.replace(w, title="Next page")
        end = "https://example.test/chapter"
        watch = (w, (8, 5), end)
        nav = navigation.Navigator(tree, lambda: True, Mock())
        for active, tab, location, valid, verified in [
            (loaded, (8, 5), end, True, True),
            (loaded, (8, 6), end, True, False),
            (loaded, (8, 5), end + "/other", True, False),
            (dispatch.replace(loaded, hwnd=7), (8, 5), end, True, False),
            (loaded, (8, 5), end, False, False),
        ]:
            tree.address.return_value = location
            nav.valid = Mock(return_value=valid)
            with (
                patch.object(navigation.win, "front", return_value=active),
                patch.object(nav, "active_tab_key", return_value=tab),
                patch.object(navigation, "until", side_effect=lambda allowed, read, _: allowed() and read()),
            ):
                self.assertEqual(nav.arrived_at_link(watch), verified)

    def test_changed_browser_target(self):
        pipe = Mock()
        allowed = True

        def ready(*args):
            nonlocal allowed
            allowed = False
            return {"status": "ready"}

        pipe.read.side_effect = ready
        result = chrome.request(
            pipe, "https://example.test/", "Test", chrome.payload({"op": "inspect"}), lambda: allowed
        )
        self.assertEqual(result, {"status": "blocked"})
        self.assertEqual([v.args[0]["kind"] for v in pipe.write.call_args_list], ["prepare"])

    def test_shell_action_boundary(self):
        msg = dict(action="start_timer", token="a" * 32, value="5")
        self.assertTrue(dispatch.validate(msg))
        self.assertFalse(dispatch.validate(dict(msg, value="x\0")))
        self.assertFalse(dispatch.validate(dict(msg, token="bad")))
        self.assertFalse(dispatch.validate(dict(msg, action="unknown")))


class SessionBoundary(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.log = storage.Journal(self.root)
        self.addCleanup(self.log.close)
        files = {k: self.root / p.name for k, p in session.FILES.items()}
        with patch.object(session, "STATE", self.root), patch.object(session, "FILES", files):
            self.s = session.Session("project", self.log)
        self.s.setup = "Saved"
        self.s.options.update(actions=True, mute=False)
        self.p = SimpleNamespace(stdin=io.BytesIO(), poll=lambda: None)
        self.s.worker = self.p

    def test_api_key_switch_is_explicit_and_never_carries_over_linked_billing(self):
        from PySide6.QtWidgets import QApplication, QLineEdit
        from tentapilot import panels
        from freefall.live.desktop import PERSONAL_TARGET
        import win32cred

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        fake = "sk-" + "synthetic" * 4
        files = {k: self.root / p.name for k, p in session.FILES.items()}
        with (
            patch.object(session, "STATE", self.root), patch.object(panels, "STATE", self.root),
            patch.object(session, "FILES", files), patch.object(diagnostics, "project", return_value="Saved"),
            patch.object(win32cred, "CredWrite") as write, patch.object(session.Session, "standby"),
        ):
            for edition in ("project", "community"):
                bar = Mock()
                bar.s = s = session.Session(edition, self.log)
                s.refresh()
                s.budget.update(safe=999, display=(999,0,"paid_plan"))
                ui = panels.Provider(bar)
                self.assertFalse(s.personal)
                self.assertEqual(ui.key.echoMode(), QLineEdit.EchoMode.Password)
                ui.choice.setCurrentIndex(ui.choice.findData("OpenAI"))
                ui.key.setText(fake)
                ui.choice.setCurrentIndex(0 if s.project else 1)
                self.assertEqual(ui.key.text(), "")
                ui.choice.setCurrentIndex(ui.choice.findData("OpenAI"))
                ui.key.setText(fake)
                ui.save()
                self.assertTrue(s.personal)
                self.assertFalse(s.budget)
                self.assertFalse(s.start("verify"))
                self.assertEqual(ui.key.text(), "")
                data, flags = write.call_args.args
                self.assertEqual((data["Type"], data["TargetName"], data["Persist"], flags),
                                 (1, PERSONAL_TARGET, 2, 0))
                self.assertTrue(data["CredentialBlob"] == fake.encode("utf-16-le"))
                self.assertTrue(all(fake.encode() not in f.read_bytes() for f in self.root.glob("*.txt")))
                bar.s = again = session.Session(edition, self.log)
                again.refresh()
                self.assertTrue(again.personal)
                self.assertEqual(again.setup, "Saved")
                with patch.object(session.subprocess, "Popen") as spawn, patch.object(session.threading, "Thread"):
                    again.launch("actions")
                    argv = spawn.call_args.args[0]
                    self.assertEqual(argv[-2:], ["freefall.live.desktop", "personal-actions"])
                    self.assertFalse(any(fake in arg for arg in argv))
                    again.worker = None
                if again.project:
                    ui = panels.Provider(bar)
                    ui.choice.setCurrentIndex(0)
                    ui.save()
                    self.assertFalse(again.personal)
                    self.assertEqual(again.setup, "Saved")
            self.assertEqual(write.call_count, 2)

    def test_display_only_balance_finishes_check_and_survives_historical_snapshot(self):
        s = self.s
        now = int(time.time())
        s.mode = "verify"
        s.log.begin("verify")
        s.reduce(dict(event="snapshot", estimate=153, checked=now, safe=93))
        s.reduce(dict(event="balance_view", api_cents=1743, observed_at=now, policy="paid_plan"))
        self.assertEqual(s.budget["display"], (1743,now,"paid_plan"))
        self.assertIn("Auto-reload",s.notice)
        self.assertEqual((s.expires,s.budget["safe"]),(0,0))
        self.assertEqual(s.reduce(dict(event="eof")),"closed")
        self.assertFalse(s.busy)
        self.assertEqual(s.phase,"idle")
        self.assertNotIn("1743",s.log.rows[0]["Title"])
        s.reduce(dict(event="snapshot", estimate=153, checked=now, safe=0))
        self.assertEqual(s.budget["display"][0],1743)
        s.mode="actions"
        s.worker=self.p
        self.assertFalse(s.valid(s.generation))
        s.reduce(dict(event="verified",estimate=1200,safe=1000,checked=now))
        self.assertNotIn("display",s.budget)

    def test_display_only_rejects_invalid_observations_and_ignores_post_stop(self):
        s = self.s
        now = int(time.time())
        view = dict(event="balance_view", api_cents=1743, observed_at=now, policy="paid_plan")
        for bad in (dict(observed_at=now-90),dict(observed_at=now+60),dict(api_cents=-1),
                    dict(api_cents=True),dict(policy="verified")):
            s.reduce(dict(view,**bad))
            self.assertNotIn("display",s.budget)
            self.assertEqual(s.expires,0)
        s.stopping=True
        s.reduce(view)
        self.assertNotIn("display",s.budget)

    def test_silent_unresolved_receipts_do_not_log_a_completed_task(self):
        self.log.begin("project")
        for resolution, title in (("observed", "Observed"), ("checking_effect", "Awaiting verification"),
                                  ("incomplete", "Incomplete")):
            self.log.event(dict(event="outcome", status="completed", resolution=resolution))
            self.assertEqual(self.log.rows[0]["Status"], title)
        for state, status in (("uncertain", "Unverified"), ("blocked", "Blocked"),
                              ("incomplete", "Unverified"), ("declined", "Declined"),
                              ("launched", "Launch requested")):
            self.log.event(dict(event="request"))
            self.log.event(dict(event="answered", silent=1, complete=1, resolution=state))
            self.assertEqual(self.log.rows[0]["Status"], status)
            self.assertNotEqual(self.log.rows[0]["Title"], "Task finished silently")
        self.log.event(dict(event="answered", silent=1, complete=1))
        self.assertEqual(self.log.rows[0]["Title"], "Task finished silently")

    def test_usage_diagnostics_only_keep_bounded_numbers_with_legacy_fallback(self):
        from tentapilot.activity import explain
        self.log.begin("project")
        event = dict(event="model_result", purpose="tool", used_in=350, used_out=10, turn=1)
        self.log.event(event)
        self.assertNotIn("meter", diagnostics.export(self.log.rows[0], False))
        data = dict(cachedIn=100, audioIn=20, imageIn=7, audioOut=5, grossMicros=1337)
        self.log.event(dict(event,meter=dict(data,untrusted="do not store")))
        row = self.log.rows[0]
        self.assertEqual(row["Meter"], data)
        self.assertEqual(diagnostics.export(row,False)["meter"],data)
        self.assertIn("0.001337",explain(row))
        self.assertEqual(diagnostics.export(row,False)["tokens"],[350,10])
        self.assertNotIn("do not store", str(row))
        unsafe = dict(row,Meter=dict(audioIn=-1,audioOut=True,cachedIn="bad",imageIn=10**12))
        self.assertNotIn("meter", diagnostics.export(unsafe,False))
        self.assertNotIn("bad",explain(unsafe))

    def test_recovery_stop_records_origin_once_after_revocation(self):
        s = self.s
        self.assertTrue(s.start("actions"))
        s.phase = "acting"
        old = s.generation
        with patch.object(self.log, "decision", wraps=self.log.decision) as record:
            s.stop("escape")
            s.stop("control")
            record.assert_called_once_with("session stop", {"source": "escape", "phase": "acting"}, turn=0)
        self.assertNotEqual(old, s.generation)
        self.assertTrue(s.stopping)
        self.assertEqual(self.p.stdin.getvalue(), b"actions\nstop\n")

    def test_ready_stop_and_resume(self):
        s = self.s
        self.assertTrue(s.start("actions"))
        self.assertFalse(s.valid(s.generation))
        s.reduce(dict(event="budget", checked=time.time() - 61))
        self.assertFalse(s.valid(s.generation))
        s.reduce(dict(event="budget", checked=time.time()))
        g = s.generation
        self.assertTrue(s.valid(g))
        self.assertEqual(s.reduce(dict(event="phase", name="local")), "tone")
        self.assertEqual(s.reduce(dict(event="phase", name="listen")), "phase")
        s.pause()
        self.assertFalse(s.valid(g))
        s.reduce(dict(event="phase", name="paused"))
        s.pause()
        s.reduce(dict(event="phase", name="listen"))
        self.assertFalse(s.valid(g))
        self.assertTrue(s.valid(s.generation))
        s.stop()
        self.assertFalse(s.write("old completion"))
        self.assertFalse(s.reduce(dict(event="proposal", token="a" * 32)))
        s.reduce(dict(event="released"))
        s.reduce(dict(event="standby"))
        self.assertFalse(s.busy)
        self.assertEqual(self.p.stdin.getvalue(), b"actions\npause\nresume\nstop\n")
        self.assertTrue(s.start("actions"))
        self.assertFalse(s.valid(s.generation))
        self.assertIs(s.worker, self.p)

    def test_duplicate_and_disconnect(self):
        s = self.s
        s.start("actions")
        s.reduce(dict(event="budget", checked=time.time()))
        past = s.generation
        s.reduce(dict(event="recovering"))
        self.assertFalse(s.valid(past))
        self.assertFalse(s.valid(s.generation))
        s.reduce(dict(event="budget", checked=time.time()))
        token = dict(event="proposal", token="b" * 32, action="open_app", value="fixture")
        self.assertEqual(s.reduce(token), "proposal")
        self.assertEqual(s.reduce(token), "closed")
        self.assertTrue(s.stopping)

    def test_audio_error_retains_category_only(self):
        self.s.mode = "actions"
        self.log.begin("actions")
        self.s.reduce(dict(event="audio_error", code=-3, target="Private endpoint"))
        self.log.close()
        saved = (self.root / storage.FILE).read_text()
        self.assertIn("Saved speaker unavailable", saved)
        self.assertNotIn("Private endpoint", saved)

    def test_audio_proof(self):
        s = self.s
        s.mode = "devices"
        s.reduce(dict(event="tested", blocks=149, played=0))
        self.assertFalse(s.finished)
        s.reduce(dict(event="tested", blocks=149, played=24))
        self.assertTrue(s.finished)
        self.assertEqual(len(session.cue()), 12044)

    def test_history_retains_complete_turns_across_sessions_and_reports_missing_start(self):
        self.log.close()
        storage.store(self.root / (storage.FILE + ".limit"), "500")
        data = storage.Journal(self.root)
        self.addCleanup(data.close)
        self.assertEqual(data.limit, 25000)
        data.begin("actions")
        for i in range(1120):
            data.add("Example", "Completed", turn=i // 20 + 1)
        data.begin("actions")
        data.close()

        def report():
            log = storage.Journal(self.root)
            self.addCleanup(log.close)
            self.assertFalse(log.error)
            stream = io.StringIO()
            with patch.object(diagnostics, "Journal", return_value=log), patch.object(sys, "stdout", stream):
                self.assertEqual(diagnostics.command(["--diagnostics", "1"], "project"), 0)
            return log, json.loads(stream.getvalue())

        again, result = report()
        self.assertFalse(result["truncated"])
        self.assertEqual([e["sequence"] for e in result["events"]], list(range(1, 1122)))
        self.assertTrue(again.set_limit(500, confirmed=622))
        again.close()
        smaller, partial = report()
        self.assertEqual(smaller.limit, 500)
        self.assertTrue(partial["truncated"])
        self.assertEqual(len(partial["events"]), 499)

    def test_private_activity(self):
        self.log.begin("actions")
        self.log.event({"event": "request"})
        self.log.event(dict(event="test_trace", text="ignore me", category="flow"))
        self.assertEqual(self.log.limit, storage.DEFAULT_HISTORY)
        self.log.settings("test", 500)
        self.log.event(dict(event="test_trace", text="synthetic only", category="flow"))
        self.log.event(dict(event="test_trace", text="password entry", category="flow"))
        self.log.close()
        self.assertFalse(self.log.error)
        text = (self.root / storage.FILE).read_text()
        self.assertNotIn("synthetic only", text)
        self.assertNotIn("ignore me", text)
        self.assertNotIn("password entry", text)
        reopened = storage.Journal(self.root)
        self.addCleanup(reopened.close)
        self.assertEqual(storage.excerpt(reopened.rows[0]), "[Sensitive entry withheld]")
        self.assertEqual(storage.excerpt(reopened.rows[1]), "synthetic only")
        self.assertIsNone(diagnostics.export(reopened.rows[1], False)["testText"])

    def test_memory_speech(self):
        helper = str(tp.BRAIN / "desktop/VoiceIO.exe")

        def call(mode, data):
            proc = subprocess.run(
                [helper, mode],
                input=data,
                capture_output=True,
                timeout=12,
                env={k: v for k, v in os.environ.items() if k.upper() in session.COMMON},
            )
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(proc.stderr)
            return proc.stdout

        pcm = call("speak", b"Tell me the time please.")
        self.assertGreater(len(pcm), 8000)
        self.assertTrue(call("hear", pcm).strip())


if __name__ == "__main__":
    unittest.main()
