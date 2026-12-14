import json
import os
from unittest.mock import patch

from recomp_qa_panel.store import Store, StoreReadOnly
from tests.util import TempDirCase


class StoreTests(TempDirCase):
    def test_corrupt_drafts_are_preserved_before_new_save(self):
        path = os.path.join(self.dir, "m.drafts.json")
        raw = b'{"drafts": {"c1": "unfinished'
        with open(path, "wb") as stream:
            stream.write(raw)
        s = self.store()
        import glob
        recovery, = glob.glob(path + ".corrupt-*.json")
        with open(recovery, "rb") as stream:
            self.assertEqual(stream.read(), raw)
        s.set_draft("c2", "new thought")
        self.assertTrue(s.draft_notice)
        s.close()

    def test_readonly_draft_and_failed_write_retry(self):
        writer, reader = self.store(), self.store()
        self.assertFalse(reader.writable)
        reader.set_draft("c1", "text in second window")
        self.assertIsNotNone(reader.recovery_path)
        with open(reader.recovery_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["drafts"]["c1"], "text in second window")
        with patch("recomp_qa_panel.store._atomic_write_json", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                writer.set_draft("c2", "retry me")
        self.assertNotIn("c2", writer.drafts)
        writer.set_draft("c2", "retry me")
        self.assertEqual(writer.drafts["c2"], "retry me")
        writer.close()
        self.assertTrue(reader.take_over())
        reader.set_draft("c1", "text in second window")
        self.assertEqual(reader.drafts["c2"], "retry me")
        self.assertEqual(reader.drafts["c1"], "text in second window")
        reader.close()

    def store(self):
        return Store(os.path.join(self.dir, "m.events.jsonl"), os.path.join(self.dir, "m.drafts.json")).open()

    def test_append_history_and_reopen(self):
        s = self.store()
        v = s.append("c1", "verdict", verdict="Pass", notes_to_agent="fine", build={"build_id": "b"})
        s.append("c1", "evidence", evidence={"capture": "x.png"}, ref=v["id"])
        s.append("c1", "verdict", mode="16x9", verdict="Bug found")
        s.append("c1", "note", verdict="Note", notes_to_agent="later thought")
        self.assertEqual([e["type"] for e in s.history("c1")], ["verdict", "evidence", "note"])
        self.assertEqual(s.latest_verdict("c1"), "Pass")         # a Note does not replace a verdict
        self.assertEqual(s.latest_verdict("c1@16x9"), "Bug found")
        self.assertEqual((s.latest_notes("c1"), s.latest_notes("c1@16x9"), s.latest_notes("c9")),
                         ("later thought", "", ""))
        s.close()
        s2 = self.store()
        self.assertEqual(len(s2.events), 4)
        self.assertEqual(s2.history("c1")[1]["ref"], v["id"])
        s2.close()

    def test_drafts_persist(self):
        s = self.store()
        s.set_draft("c1", "half a thought")
        s.set_draft("c2", "x")
        s.set_draft("c2", "")
        s.close()
        s2 = self.store()
        self.assertEqual(s2.drafts, {"c1": "half a thought"})
        s2.close()

    def test_second_instance_read_only_then_take_over(self):
        s1 = self.store()
        s2 = self.store()
        self.assertTrue(s1.writable)
        self.assertFalse(s2.writable)
        self.assertEqual(s2.holder()["pid"], os.getpid())
        with self.assertRaises(StoreReadOnly):
            s2.append("c1", "verdict", verdict="Pass")
        self.assertFalse(s2.take_over())                         # the writer is still alive
        s1.append("c1", "verdict", verdict="Deferred")
        s1.close()
        self.assertTrue(s2.take_over())
        s2.reload()
        s2.append("c1", "verdict", verdict="Pass")
        self.assertEqual([e["verdict"] for e in s2.history("c1")], ["Deferred", "Pass"])
        s2.close()

    def test_external_append_kept_and_rewrite_never_overwritten(self):
        s = self.store()
        s.append("c1", "verdict", verdict="Pass")
        with open(s.events_path, "ab") as f:                     # another writer appends cleanly
            f.write(json.dumps({"id": "ext", "case_id": "c1", "type": "note"}).encode() + b"\n")
        s.append("c1", "verdict", verdict="Deferred")
        self.assertEqual([e["id"] for e in s.history("c1")][1], "ext")
        with open(s.events_path, "wb") as f:                     # someone rewrites the log
            f.write(b'{"id": "only"}\n')
        ev = s.append("c1", "verdict", verdict="Bug found")
        self.assertIn("saved_to", ev)
        with open(s.events_path, "rb") as f:
            self.assertEqual(f.read(), b'{"id": "only"}\n')
        with open(ev["saved_to"], encoding="utf-8") as f:
            self.assertEqual(json.loads(f.readline())["verdict"], "Bug found")
        s.reload()
        self.assertIsNone(s.conflict)
        s.close()

    def test_corrupt_trailing_line_preserved(self):
        good = json.dumps({"id": "a", "case_id": "c1", "type": "verdict", "verdict": "Pass"})
        path = os.path.join(self.dir, "m.events.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            f.write(good + '\n{"id": "b", "case_')
        s = self.store()
        self.assertEqual((len(s.events), len(s.corrupt)), (1, 1))
        s.append("c1", "verdict", verdict="Deferred")
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
        self.assertEqual(lines[1], '{"id": "b", "case_')
        self.assertEqual(json.loads(lines[2])["verdict"], "Deferred")
        self.assertEqual((len(s.events), len(s.corrupt)), (2, 1))
        s.close()

    def test_verdict_saves_without_session_and_with_failed_capture(self):
        s = self.store()
        v = s.append("c1", "verdict", verdict="Bug found", notes_to_agent="", session=None)
        s.append("c1", "evidence", evidence={"capture_error": "capture failed"}, ref=v["id"])
        s.append("c2", "verdict", verdict="Pass", notes_to_agent="x" * 200000)
        s.close()
        s2 = self.store()
        self.assertEqual([e["type"] for e in s2.history("c1")], ["verdict", "evidence"])
        self.assertEqual(s2.latest_verdict("c2"), "Pass")
        s2.close()
