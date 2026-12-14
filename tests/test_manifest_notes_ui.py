import gc
import json
import os
import unittest
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from recomp_qa_panel.manifest import ManifestError, check_work_root, launch_argv, load_manifest
from recomp_qa_panel.notes import AgentNotes
from tests.util import ROOT, TempDirCase, case, fake_game

EXAMPLE = os.path.join(ROOT, "examples", "manifest.json")


class ManifestTests(TempDirCase):
    def test_direct_launch_is_explicit_and_retains_profile_expansion(self):
        game = fake_game("g")
        game.update(system="Game Boy", launch_direct=["{python}", "./run.py", "--profile", "{profile_dir}"],
                    launch_direct_env={"START": "wait-ready;play"})
        m = load_manifest(self.write_manifest([game], [case("c", "g")]))
        self.assertEqual(m.games["g"].system, "Game Boy")
        self.assertEqual(m.games["g"].launch_direct_env, {"START": "wait-ready;play"})
        argv = launch_argv(m.games["g"], m.dir, {"profile_dir": "review-profile"}, direct=True)
        self.assertEqual(argv[-2:], ["--profile", "review-profile"])
        self.assertEqual(argv[1], os.path.join(m.dir, "run.py"))
        self.assertNotEqual(argv, launch_argv(m.games["g"], m.dir, {}))

    def test_example_manifest(self):
        m = load_manifest(EXAMPLE)
        keys = [c.key for c in m.cases]
        self.assertIn("hud-layout@4x3", keys)
        self.assertIn("hud-layout@16x9", keys)
        self.assertEqual({c.kind for c in m.cases}, {"gameplay", "launcher_only", "manual"})
        game = m.games["fake"]
        self.assertEqual(game.cwd, os.path.join(ROOT, "examples"))
        argv = launch_argv(game, m.dir, {})
        self.assertTrue(os.path.isfile(argv[1]), argv)
        self.assertTrue(m.events_file.endswith("manifest.events.jsonl"))

    def test_errors_reported_together(self):
        games = [fake_game("g"), fake_game("g"), {"id": "bad id", "launch": ["x"]}]
        cases = [case("c1", "g"), case("c1", "g"), case("c2", "nope"), case("c3", "g", kind="weird")]
        with self.assertRaises(ManifestError) as cm:
            load_manifest(self.write_manifest(games, cases))
        msg = str(cm.exception)
        for needle in ("duplicate id", "invalid id 'bad id'", "case 'c1': duplicate", "unknown game 'nope'",
                       "kind must be one of"):
            self.assertIn(needle, msg)

    def test_schema_version_and_empty(self):
        path = os.path.join(self.dir, "v.json")
        with open(path, "w") as f:
            json.dump({"schema_version": 2}, f)
        self.assertRaises(ManifestError, load_manifest, path)
        self.assertRaises(ManifestError, load_manifest, self.write_manifest([fake_game("g")], []))

    @unittest.skipUnless(os.name == "nt", "drive letters are Windows-only")
    def test_work_root_on_c_rejected(self):
        self.assertRaises(ManifestError, check_work_root, "C:\\qa-work")
        self.assertTrue(os.path.isdir(check_work_root(os.path.join(self.dir, "work"))))


class AgentNotesTests(TempDirCase):
    def test_reload_on_change_only(self):
        m = load_manifest(self.write_manifest([fake_game("g")], [case("c1", "g", mode="a")]))
        path = os.path.join(self.dir, "agent-notes.json")
        notes = AgentNotes(path)
        self.assertEqual(notes.for_case(m.cases[0]), "")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"notes": {"c1": "general", "c1@a": "mode a"}}, f)
        self.assertTrue(notes.maybe_reload())
        self.assertEqual(notes.for_case(m.cases[0]), "general\n\nmode a")
        self.assertFalse(notes.maybe_reload())
        with open(path, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertTrue(notes.maybe_reload())
        self.assertIsNotNone(notes.error)
        self.assertEqual(notes.for_case(m.cases[0]), "general\n\nmode a")   # last good kept


class UiSmokeTest(TempDirCase):
    def test_app_builds_and_closes(self):
        try:
            import tkinter as tk
            root = tk.Tk()
        except Exception as e:      # no display available
            self.skipTest(f"Tk unavailable: {e}")
        root.withdraw()
        from recomp_qa_panel.session import Controller
        from recomp_qa_panel.store import Store
        from recomp_qa_panel.ui import App
        m = load_manifest(EXAMPLE)
        m.events_file, m.drafts_file = os.path.join(self.dir, "e.jsonl"), os.path.join(self.dir, "d.json")
        store = Store(m.events_file, m.drafts_file).open()
        app = App(root, m, os.path.join(self.dir, "work"), store, AgentNotes(m.agent_notes_file),
                  Controller(m, os.path.join(self.dir, "work")))
        root.update()
        self.assertFalse(app.pause_on_open.get())
        self.assertFalse(app.skip_launcher.get())
        self.assertGreaterEqual(app.pause_toggle.winfo_reqheight(), 48)
        app.pause_toggle.invoke()
        self.assertTrue(app.pause_on_open.get())
        app.pause_toggle.invoke()
        self.assertFalse(app.pause_on_open.get())
        app.skip_checkbox.invoke()
        self.assertTrue(app.skip_launcher.get())  # the setting is global, even without a direct command
        self.assertTrue(app.skip_checkbox.instate(["!disabled"]))
        app.skip_checkbox.invoke()
        self.assertFalse(app.skip_launcher.get())
        self.assertFalse(app.session_details.winfo_manager())
        self.assertFalse(app.history_frame.winfo_manager())
        self.assertFalse(any(key.startswith("system:") for key in app.tree.get_children()))
        games = list(m.games.values())
        games[0].system = "First system"
        games[1].system = "Second system"
        app._fill_tree()
        self.assertTrue(all(key.startswith("system:") for key in app.tree.get_children()))
        self.assertTrue(app.tree.parent("game:" + games[0].id).startswith("system:"))
        app.tree.selection_set(app.tree.parent("game:" + games[0].id))
        app._on_select()  # selecting a group never attempts to load it as a scenario
        self.assertEqual(app.selected, m.cases[0].key)
        self.assertIn("Fixed the door trigger", app.agent_text.get("1.0", "end"))
        app.tree.selection_set("game:" + games[1].id)
        app._on_select()
        self.assertEqual(app.system_var.get(), "Second system")
        self.assertEqual(m.case(app.selected).game, games[1].id)
        app.tree.selection_set("hud-layout@16x9")
        root.update()
        self.assertIn("Widescreen HUD anchoring", app.agent_text.get("1.0", "end"))
        app.owner_text.insert("1.0", "draft text")
        app.record_verdict("Pass")
        self.assertEqual(store.latest_verdict("hud-layout@16x9"), "Pass")
        self.assertEqual(app.tree.set("hud-layout@16x9", "verdict"), "Pass")
        # Notes are recorded with the result and stay in the box.
        self.assertEqual(store.latest_notes("hud-layout@16x9"), "draft text")
        self.assertEqual(app.owner_text.get("1.0", "end-1c"), "draft text")
        self.assertEqual(len(app.verdict_btns), 3)           # Pass, Bug found, Deferred; no Note
        # Notes changed without a result are recorded on leaving the scenario.
        app.owner_text.insert("end", ", and more")
        other = next(c.key for c in m.cases if c.key != "hud-layout@16x9")
        app.tree.selection_set(other)
        app._on_select()
        self.assertEqual(app.selected, other)
        last = store.history("hud-layout@16x9")[-1]
        self.assertEqual((last["type"], last["notes_to_agent"]), ("note", "draft text, and more"))
        self.assertEqual(store.latest_verdict("hud-layout@16x9"), "Pass")
        count = len(store.events)
        app.tree.selection_set("hud-layout@16x9")
        app._on_select()
        self.assertEqual(app.owner_text.get("1.0", "end-1c"), "draft text, and more")
        self.assertEqual(len(store.events), count)       # unchanged notes are not recorded again
        self.assertFalse(app.btn["pause"].instate(["!disabled"]))
        app.owner_text.insert("end", "!")                # closing records them too
        app.on_close()
        reopened = Store(m.events_file, m.drafts_file).open()
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.latest_notes("hud-layout@16x9"), "draft text, and more!")
        del app, root
        gc.collect()        # release the closed window's Tk objects on this thread


class UiControlTests(TempDirCase):
    def app(self):
        import tkinter as tk
        from recomp_qa_panel.session import Controller
        from recomp_qa_panel.store import Store
        from recomp_qa_panel.ui import App
        root = tk.Tk()
        root.withdraw()
        direct = fake_game("direct")
        direct["launch_direct"] = direct["launch"]
        m = load_manifest(self.write_manifest([direct, fake_game("launcher")],
                                             [case("running", "direct"), case("other", "launcher", kind="launcher_only")]))
        store = Store(m.events_file, m.drafts_file).open()
        ctl = Controller(m, os.path.join(self.dir, "work"))
        app = App(root, m, ctl.work_root, store, AgentNotes(m.agent_notes_file), ctl)
        root.update()
        self.addCleanup(app.on_close)
        ctl._worker = SimpleNamespace(stop=threading.Event())
        ctl.state = {"case_key": "running", "phase": "starting", "manual": False, "caps": None,
                     "verified": False, "owned": False, "detail": "", "skip_launcher": True,
                     "skip_launcher_requested": True}
        return app, ctl

    def test_buttons_refresh_when_status_text_does_not_change(self):
        app, ctl = self.app()
        app._refresh_session()
        before = app.sess_var.get()
        self.assertFalse(app.btn["force"].instate(["!disabled"]))
        ctl.state["owned"] = True  # launched, still no endpoint; message remains Starting game...
        app._refresh_session()
        self.assertEqual(app.sess_var.get(), before)
        self.assertTrue(app.btn["force"].instate(["!disabled"]))
        ctl.state.update(phase="paused", verified=True, scene="failed", paused=True,
                         caps={"run_control": True, "capture": False, "restart": "reprepare"})
        app._refresh_session()
        before = app.sess_var.get()
        self.assertTrue(app.btn["resume"].instate(["!disabled"]))
        ctl.state.update(phase="running", paused=False)
        app._refresh_session()
        self.assertEqual(app.sess_var.get(), before)
        self.assertFalse(app.btn["resume"].instate(["!disabled"]))
        self.assertTrue(app.btn["pause"].instate(["!disabled"]))
        app._show("other")
        before = app.sess_var.get()
        ctl.state.update(phase="paused", paused=True)
        app._refresh_session()
        self.assertEqual(app.sess_var.get(), before)
        self.assertTrue(app.btn["resume"].instate(["!disabled"]))
        self.assertFalse(app.btn["pause"].instate(["!disabled"]))

    def test_skip_toggle_is_global_and_restart_uses_running_snapshot(self):
        app, ctl = self.app()
        ctl.state = None
        app.skip_checkbox.invoke()
        app._show("other")
        self.assertTrue(app.skip_launcher.get())
        self.assertTrue(app.skip_checkbox.instate(["!disabled"]))
        ctl.open_launcher = Mock()
        app.open_launcher()
        self.assertTrue(ctl.open_launcher.call_args.kwargs["skip_launcher"])
        ctl.state = {"case_key": "running", "phase": "paused", "manual": False, "verified": True,
                     "owned": True, "scene": "restored", "detail": "", "skip_launcher": True,
                     "skip_launcher_requested": True,
                     "caps": {"run_control": True, "capture": False, "restart": "relaunch_owner_play"}}
        app.skip_checkbox.invoke()  # changed global preference affects later opens, not this session
        self.assertFalse(app.skip_launcher.get())
        ctl.restart = Mock()
        app.restart()
        ctl.restart.assert_called_once_with(pause_on_open=False)
        self.assertTrue(ctl.state["skip_launcher_requested"])
