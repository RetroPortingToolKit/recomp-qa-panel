import json
import os
import unittest

from recomp_qa_panel.manifest import ManifestError, check_work_root, launch_argv, load_manifest
from recomp_qa_panel.notes import AgentNotes
from tests.util import ROOT, TempDirCase, case, fake_game

EXAMPLE = os.path.join(ROOT, "examples", "manifest.json")


class ManifestTests(TempDirCase):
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
        self.assertIn("Fixed the door trigger", app.agent_text.get("1.0", "end"))
        app.tree.selection_set("hud-layout@16x9")
        root.update()
        self.assertIn("Widescreen HUD anchoring", app.agent_text.get("1.0", "end"))
        app.owner_text.insert("1.0", "draft text")
        app.record_verdict("Pass")
        self.assertEqual(store.latest_verdict("hud-layout@16x9"), "Pass")
        self.assertEqual(app.tree.set("hud-layout@16x9", "verdict"), "Pass")
        self.assertFalse(app.btn["pause"].instate(["!disabled"]))
        app.on_close()
