import glob
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

from recomp_qa_panel import protocol as P

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE = os.path.join(ROOT, "tools", "fake_runtime.py")
OBSERVATIONS = 600  # finite synthetic observation workload, no elapsed-time kill


def fake_game(gid, *flags, endpoint="review", autoplay=True):
    return {"id": gid, "launch": [sys.executable, FAKE] + (["--autoplay"] if autoplay else []) + list(flags),
            "endpoint": endpoint, "build": {"build_id": "test"}}


def case(cid, game, **kw):
    return {"id": cid, "game": game, "title": cid, "steps": ["do it"], "expected": "works", **kw}


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="qa-test-")
        self.procs, self.ctls = [], []

    def tearDown(self):
        for ctl in self.ctls:                   # stop observers first so nothing writes during cleanup
            w = ctl._worker
            ctl.detach()
            if w:
                w.join()
        # Test-only cleanup of processes the test started (the panel itself never does this).
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
        # Runtimes not started directly (separate-runtime children): ask the ones that still
        # answer on their endpoint to quit, rather than signalling a possibly recycled pid.
        for path in glob.glob(os.path.join(self.dir, "**", "endpoint-*.json"), recursive=True):
            info = P.read_endpoint_file(path)
            if not info or not P.pid_alive(info.get("pid")):
                continue
            client = P.ReviewClient(info["port"], timeout=1.0)
            try:
                if client.request("hello").get("session") == info.get("session"):
                    client.request("quit")
                    for _ in range(OBSERVATIONS):
                        if not P.pid_alive(info["pid"]):
                            break
                        time.sleep(0.02)
                    else:
                        self.fail(f"synthetic runtime did not exit after quit: {info}")
            except P.ProtocolError:
                pass
            client.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def write_manifest(self, games, cases, name="m.json"):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "games": games, "cases": cases}, f)
        return path

    def until(self, ctl, pred, allow=()):
        """Drain until pred(state, events). Fails on an unexpected terminal phase instead of a clock."""
        events = []
        if ctl not in self.ctls:
            self.ctls.append(ctl)
        for observation in range(OBSERVATIONS):
            events += ctl.drain()
            s = ctl.state or {}
            w = ctl._worker
            if w and w.proc and w.proc not in self.procs:
                self.procs.append(w.proc)
            if pred(s, events):
                return events
            if s.get("phase") == "error" or (s.get("phase") in ("exited",) and "exited" not in allow):
                self.fail(f"session reached {s.get('phase')}: {s.get('detail')}")
            time.sleep(0.05)
        self.fail(f"synthetic observation workload exhausted; state={s!r}; "
                  f"recent events={events[-5:]!r}; preserved profile={self.dir}")
