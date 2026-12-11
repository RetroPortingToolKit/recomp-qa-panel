import json
import os
import signal
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import patch

from recomp_qa_panel import protocol as P
from recomp_qa_panel.manifest import load_manifest
from recomp_qa_panel.session import Controller, SessionBusy
from recomp_qa_panel.store import Store
from tests.util import TempDirCase, case, fake_game, OBSERVATIONS, FAKE


def phase(*names):
    return lambda s, ev: s.get("phase") in names


def exited_event(s, ev):
    return any(k == "exited" for k, _ in ev)


def result(cmd):
    return lambda s, ev: any(k == "result" and p["cmd"] == cmd for k, p in ev)


class SessionTests(TempDirCase):
    def test_failed_preparation_never_auto_resumes(self):
        ctl = self.controller("--prepare-fail", "--prepare-seconds", "0.05")
        ctl.open_launcher(self.m.cases[0], pause_on_open=False)
        events = self.until(ctl, lambda s, ev: s.get("scene") == "failed")
        self.assertEqual((ctl.state["phase"], ctl.state["paused"]), ("paused", True))
        self.assertFalse(ctl._worker.auto_resume_pending)
        self.assertFalse(result("resume")(ctl.state, events))
        ctl.close_game()
        self.until(ctl, phase("exited"), allow=("exited",))

    def test_intentional_cold_start_auto_resumes(self):
        ctl = self.controller("--cold-start", "--prepare-seconds", "0.05")
        ctl.open_launcher(self.m.cases[0], pause_on_open=False)
        self.until(ctl, phase("running"))
        self.assertEqual((ctl.state["scene"], ctl.state["input"]), ("cold_start", "live"))
        ctl.close_game()
        self.until(ctl, phase("exited"), allow=("exited",))

    def test_prepare_rejection_keeps_worker_available_for_manual_control(self):
        ctl = self.controller("--prepare-reject")
        ctl.open_launcher(self.m.cases[0], pause_on_open=False)
        events = self.until(ctl, lambda s, ev: s.get("scene") == "failed" and s["phase"] == "paused"
                            and result("prepare")(s, ev))
        self.assertTrue(ctl._worker.is_alive())
        self.assertFalse(ctl._worker.auto_resume_pending)
        self.assertTrue(any(k == "result" and p["cmd"] == "prepare" and not p["ok"] for k, p in events))
        ctl.resume()
        self.until(ctl, phase("running"))
        self.assertEqual(ctl.state["scene"], "failed")  # keep the warning after an explicit override
        ctl.pause()
        self.until(ctl, phase("paused"))
        ctl.restart(pause_on_open=False)
        events = self.until(ctl, lambda s, ev: s.get("scene") == "failed" and result("restart")(s, ev))
        self.assertTrue(any(k == "result" and p["cmd"] == "restart" and not p["ok"] for k, p in events))
        with open(os.path.join(self.work, "sessions", ctl.state["session_id"], "session.json")) as stream:
            self.assertIn("simulated", json.load(stream)["prepare_error"])
        ctl.detach()
        ctl = Controller(self.m, self.work)
        self.assertEqual(ctl.reattach(), "c1")
        self.until(ctl, lambda s, ev: s.get("verified") and s.get("scene") == "failed")
        self.assertTrue(ctl._worker.is_alive())
        ctl.close_game()
        self.until(ctl, phase("exited"), allow=("exited",))

    def test_prepare_acknowledgement_replaces_previous_ready_scene(self):
        from tools.fake_runtime import Game
        args = SimpleNamespace(prepare="in_process", no_run_control=False, no_capture=False,
                               restart="reprepare", prepare_reject=False)
        game = Game(args)
        for previous in ("ready", "paused"):
            with self.subTest(previous=previous), patch("tools.fake_runtime.threading.Thread"):
                game.phase, game.scene, game.paused = previous, "restored", True
                self.assertTrue(game.handle("prepare", {})["accepted"])
                self.assertEqual((game.status()["phase"], game.status()["scene"]), ("preparing", "pending"))

    def test_global_skip_request_falls_back_and_survives_restart(self):
        actual_popen = subprocess.Popen
        launches = []

        def observe(argv, **kwargs):
            if FAKE in argv:
                launches.append((list(argv), dict(kwargs["env"])))
            return actual_popen(argv, **kwargs)

        with patch("recomp_qa_panel.session.subprocess.Popen", side_effect=observe):
            for index, (kind, available) in enumerate((("gameplay", True), ("gameplay", False),
                                                      ("launcher_only", True))):
                with self.subTest(kind=kind, direct=available):
                    game = fake_game("g", "--title", "Normal Path", "--restart", "relaunch")
                    game["env"] = {"RQP_TEST_START": "normal"}
                    game["launch_direct_env"] = {"RQP_TEST_START": "direct", "RQP_TEST_PROFILE": "{profile_dir}"}
                    if available:
                        game["launch_direct"] = fake_game("g", "--title", "Direct Path", "--restart", "relaunch")["launch"]
                    self.m = load_manifest(self.write_manifest([game], [case("c1", "g", kind=kind)]))
                    self.work = os.path.join(self.dir, "work-" + str(index))
                    ctl = Controller(self.m, self.work)
                    ctl.open_launcher(self.m.cases[0], pause_on_open=False, skip_launcher=True)
                    self.until(ctl, phase("running"))
                    direct = available and kind != "launcher_only"
                    self.assertEqual(ctl.state["skip_launcher"], direct)
                    self.assertTrue(ctl.state["skip_launcher_requested"])
                    self.assertEqual(bool(ctl.state["launcher_fallback"]), not direct)
                    ctl.detach()
                    ctl = Controller(self.m, self.work)
                    self.assertEqual(ctl.reattach(), "c1")
                    self.until(ctl, lambda s, ev: s.get("verified") and s["phase"] == "running")
                    self.assertTrue(ctl.state["skip_launcher_requested"])
                    self.assertEqual(ctl.state["skip_launcher"], direct)
                    pid, generation = ctl.state["runtime_pid"], ctl.generation
                    ctl.restart(pause_on_open=False)
                    self.until(ctl, lambda s, ev: s["phase"] == "running" and s["runtime_pid"] not in (None, pid),
                               allow=("exited",))
                    self.assertEqual(ctl.generation, generation + 1)
                    self.assertTrue(ctl.state["skip_launcher_requested"])
                    self.assertEqual(ctl.state["skip_launcher"], direct)
                    for argv, env in launches[-2:]:
                        self.assertIn("Direct Path" if direct else "Normal Path", argv)
                        self.assertEqual(env["RQP_TEST_START"], "direct" if direct else "normal")
                        self.assertEqual(env.get("RQP_TEST_PROFILE"),
                                         os.path.join(self.work, "profiles", "g", "shared") if direct else None)
                    ctl.close_game()
                    self.until(ctl, phase("exited"), allow=("exited",))

    def test_skip_launcher_uses_declared_direct_command(self):
        normal = fake_game("g", "--no-endpoint")
        normal["launch_direct"] = fake_game("g")["launch"]
        self.m = load_manifest(self.write_manifest([normal], [case("c1", "g")]))
        self.work = os.path.join(self.dir, "work")
        ctl = Controller(self.m, self.work)
        ctl.open_launcher(self.m.cases[0], pause_on_open=False, skip_launcher=True)
        self.until(ctl, phase("running"))
        self.assertTrue(ctl.state["skip_launcher"])
        self.assertEqual(ctl.state["input"], "live")
        ctl.close_game()
        self.until(ctl, phase("exited"), allow=("exited",))

    def controller(self, *flags, endpoint="review", kind="gameplay"):
        path = self.write_manifest([fake_game("g", *flags, endpoint=endpoint)],
                                   [case("c1", "g", kind=kind, prepare={"scene": "s1"})])
        self.m = load_manifest(path)
        self.work = os.path.join(self.dir, "work")
        return Controller(self.m, self.work)

    def test_prepared_case_full_cycle(self):
        ctl = self.controller("--prepare-seconds", "0.2")
        ctl.open_launcher(self.m.cases[0])
        self.assertRaises(SessionBusy, ctl.open_launcher, self.m.cases[0])
        self.until(ctl, phase("ready"))
        s = ctl.state
        self.assertEqual((s["scene"], s["input"], s["verified"]), ("restored", "scripted", True))
        self.assertEqual(s["runtime_pid"], s["launcher_pid"])
        self.assertTrue(ctl.can("resume") and ctl.can("capture") and ctl.can("close"))
        ctl.resume()
        self.until(ctl, lambda s, ev: s["phase"] == "running" and (s["frame"] or 0) > 0)
        self.assertEqual(ctl.state["input"], "live")
        ctl.pause()
        self.until(ctl, phase("paused"))
        shot = os.path.join(self.work, "captures", "x.png")
        ctl.capture(shot)
        ev = self.until(ctl, result("capture"))
        cap = [p for k, p in ev if k == "result" and p["cmd"] == "capture"][-1]
        self.assertTrue(cap["ok"], cap)
        with open(shot, "rb") as f:
            self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
        gen = ctl.generation
        ctl.restart()                                   # reprepare in place
        self.assertEqual(ctl.generation, gen + 1)
        self.until(ctl, lambda s, ev: result("restart")(s, ev) and s["phase"] == "ready")
        ctl.close_game()
        ev = self.until(ctl, exited_event, allow=("exited",))
        self.assertEqual((ctl.state["phase"], ctl.state["exit_code"]), ("exited", 0))
        self.assertFalse(ctl.busy())

    def test_exit_mid_case_still_saves_verdict(self):
        ctl = self.controller("--crash-after-frames", "20", "--prepare-seconds", "0.1")
        ctl.open_launcher(self.m.cases[0])
        self.until(ctl, phase("ready"))
        ctl.resume()
        ev = self.until(ctl, exited_event, allow=("exited",))
        exited = [p for k, p in ev if k == "exited"]
        self.assertEqual(exited[0]["exit_code"], 3)
        store = Store(os.path.join(self.dir, "e.jsonl"), os.path.join(self.dir, "d.json")).open()
        saved = store.append("c1", "verdict", verdict="Bug found", notes_to_agent="crashed",
                             session=ctl.snapshot())
        self.assertEqual(store.history("c1")[-1]["session"]["exit_code"], 3)
        self.assertEqual(saved["verdict"], "Bug found")
        store.close()

    def test_open_running_waits_for_preparation_and_restart_uses_new_choice(self):
        ctl = self.controller("--prepare-seconds", "0.2")
        ctl.open_launcher(self.m.cases[0], pause_on_open=False)
        self.until(ctl, phase("running"))
        self.assertEqual((ctl.state["scene"], ctl.state["input"]), ("restored", "live"))
        ctl.restart(pause_on_open=True)
        self.until(ctl, phase("ready"))
        self.assertEqual(ctl.state["input"], "scripted")
        ctl.restart(pause_on_open=False)
        self.until(ctl, phase("running"))
        self.assertEqual(ctl.state["input"], "live")
        ctl.pause()
        self.until(ctl, phase("paused"))
        pid = ctl.state["runtime_pid"]
        ctl.detach()
        ctl = Controller(self.m, self.work)
        self.assertEqual(ctl.reattach(), "c1")
        self.until(ctl, lambda s, ev: s.get("verified") and s["phase"] == "paused")
        self.assertEqual(ctl.state["runtime_pid"], pid)  # preference never resumes a reattached game

    def test_stale_generation_replies_discarded(self):
        ctl = self.controller("--capture-seconds", "1.0", "--prepare-seconds", "0.1")
        ctl.open_launcher(self.m.cases[0])
        self.until(ctl, phase("ready"))
        # Synthetic stale reply: same session, previous generation.
        before = ctl.discarded
        ctl.events.put((ctl.state["session_id"], ctl.generation - 1, "state", {"phase": "running"}))
        self.assertEqual(ctl.drain(), [])
        self.assertEqual((ctl.discarded, ctl.state["phase"]), (before + 1, "ready"))
        # Real stale reply: a slow capture still in flight when the owner restarts.
        shot = os.path.join(self.work, "slow.png")
        ctl.capture(shot)
        time.sleep(0.3)
        ctl.restart()
        ev = self.until(ctl, lambda s, ev: os.path.exists(shot) and result("restart")(s, ev) and s["phase"] == "ready")
        self.assertFalse(result("capture")(None, ev), "stale capture reply reached the UI")
        self.assertGreater(ctl.discarded, before + 1)

    def test_separate_runtime_then_relaunch(self):
        ctl = self.controller("--separate-runtime", "--prepare", "at_launch", "--restart", "relaunch",
                              "--prepare-seconds", "0.1")
        ctl.open_launcher(self.m.cases[0])
        self.until(ctl, phase("ready"), allow=("exited",))   # launcher exits before the game appears
        first = ctl.state["runtime_pid"]
        self.assertNotEqual(first, ctl.state["launcher_pid"])
        self.assertEqual(ctl.state["caps"]["restart"], "relaunch")
        ctl.detach()
        ctl = Controller(self.m, self.work)
        self.assertEqual(ctl.reattach(), "c1")
        self.until(ctl, lambda s, ev: s.get("verified") and s["phase"] == "ready")
        self.assertEqual(ctl.state["runtime_pid"], first)
        ctl.restart()
        ev = self.until(ctl, lambda s, ev: s["phase"] == "ready" and s["runtime_pid"] not in (None, first),
                        allow=("exited",))
        self.assertTrue(any(k == "exited" and p.get("restart") for k, p in ev))
        self.assertTrue(any(k == "result" and p["cmd"] == "launch" and p["relaunch"] for k, p in ev))
        ctl.close_game()
        self.until(ctl, lambda s, ev: s["phase"] == "exited" and not P.pid_alive(s["runtime_pid"]),
                   allow=("exited",))

    def test_reattach_after_panel_close_then_gone(self):
        ctl = self.controller("--prepare-seconds", "0.1")
        ctl.open_launcher(self.m.cases[0])
        self.until(ctl, phase("ready"))
        sid, pid = ctl.state["session_id"], ctl.state["runtime_pid"]
        ctl.detach()                                    # panel closed: game keeps running
        self.assertTrue(P.pid_alive(pid))
        ctl2 = Controller(self.m, self.work)
        self.assertEqual(ctl2.reattach(), "c1")
        ev = self.until(ctl2, lambda s, ev: s.get("verified") and s["phase"] == "ready")
        self.assertEqual(ctl2.state["session_id"], sid)
        self.assertTrue([p for k, p in ev if k == "attached"][0]["reattached"])
        ctl2.detach()
        os.kill(pid, signal.SIGTERM)                    # the game dies while no panel is open
        for _ in range(OBSERVATIONS):
            if not P.pid_alive(pid):
                break
            time.sleep(0.05)
        else:
            self.fail(f"synthetic runtime {pid} did not exit")
        ctl3 = Controller(self.m, self.work)
        ctl3.reattach()
        self.until(ctl3, phase("exited"), allow=("exited",))
        self.assertIn("gone", ctl3.state["detail"])
        ctl4 = Controller(self.m, self.work)
        ctl4.reattach()
        self.assertFalse(ctl4.busy())

    def test_capture_failure_reported(self):
        ctl = self.controller("--capture-fail", "--prepare-seconds", "0.1")
        ctl.open_launcher(self.m.cases[0])
        self.until(ctl, phase("ready"))
        ctl.capture(os.path.join(self.work, "c.png"), ref="verdict-1")
        ev = self.until(ctl, result("capture"))
        cap = [p for k, p in ev if k == "result"][-1]
        self.assertFalse(cap["ok"])
        self.assertEqual(cap["ref"], "verdict-1")
        self.assertIn("simulated", cap["error"])
        ctl.close_game()
        self.until(ctl, phase("exited"), allow=("exited",))

    def test_manual_session_never_claims_control(self):
        ctl = self.controller("--no-endpoint", endpoint="none")
        ctl.open_launcher(self.m.cases[0])
        self.until(ctl, phase("manual"))
        for action in ("resume", "pause", "capture", "restart", "close"):
            self.assertFalse(ctl.can(action), action)
        self.assertTrue(ctl.can("force"))
        ctl.force_close()                               # explicit owner action on an owned process
        self.until(ctl, phase("exited"), allow=("exited",))
