"""Session controller: one live session, one serialized worker thread per session,
generation-tagged replies marshalled to the UI thread through a queue."""
import datetime
import json
import os
import queue
import shutil
import signal
import subprocess
import threading
import uuid
import sys

from . import protocol as P
from .process import identity, terminate_verified
from .manifest import expand, launch_argv
from .store import _atomic_write_json, utc_now

TICK = 0.2          # discovery/preparation; queued actions always wake the worker
IDLE_TICK = 2.0     # ready/paused/running/manual sessions need no frame-rate polling
CONNECTED = ("starting", "preparing", "ready", "running", "paused", "error")
RUNTIME_PHASES = {"launcher": "launcher open", "starting": "starting", "preparing": "preparing",
                  "ready": "ready", "running": "running", "paused": "paused", "exited": "exited"}


class SessionBusy(RuntimeError):
    pass


def launch_choice(case, game, requested):
    """Resolve a global request without changing it when a launcher is required."""
    if not requested:
        return False, ""
    if case.kind == "launcher_only":
        return False, "Skip Launcher is on; this scenario requires its launcher."
    if not game.launch_direct:
        return False, "Skip Launcher is on; this game requires its launcher."
    return True, ""


def new_session_id():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:6]


class Controller:
    """Main-thread facade. Never blocks: every game interaction runs on the session worker."""

    def __init__(self, manifest, work_root):
        self.m, self.work_root = manifest, work_root
        self.events = queue.Queue()
        self.state = None           # main-thread view of the live (or last) session
        self.generation = 0
        self.discarded = 0          # stale replies dropped (observability for tests/UI)
        self._worker = None

    # -- lifecycle -------------------------------------------------------
    def busy(self):
        return self.state is not None and self.state["phase"] != "exited"

    def open_launcher(self, case, pause_on_open=True, skip_launcher=False, controller=None):
        if self.busy():
            raise SessionBusy(f"a test game is still open for {self.state['case_key']}")
        game = self.m.games[case.game]
        manual = case.kind == "manual" or game.endpoint == "none"
        self._start(new_session_id(), case, game, manual)
        direct, fallback = launch_choice(case, game, bool(skip_launcher))
        self.state.update(skip_launcher_requested=bool(skip_launcher), skip_launcher=direct,
                          launcher_fallback=fallback)
        self._send("launch", relaunch=False, pause_on_open=bool(pause_on_open),
                   skip_launcher=bool(skip_launcher), controller=controller)

    def _start(self, sid, case, game, manual, record=None):
        self._stop_worker()
        self.generation += 1
        self.state = {"session_id": sid, "case_key": case.key, "game_id": game.id,
                      "generation": self.generation, "phase": "starting", "detail": "",
                      "manual": manual, "caps": None, "verified": False, "owned": False,
                      "frame": None, "scene": None, "input": None, "paused": None,
                      "runtime_pid": None, "launcher_pid": None, "exit_code": None,
                      "skip_launcher": record.get("skip_launcher", False) if record else False,
                      "skip_launcher_requested": record.get("skip_launcher_requested", record.get("skip_launcher", False)) if record else False,
                      "launcher_fallback": record.get("launcher_fallback", "") if record else ""}
        sdir = os.path.join(self.work_root, "sessions", sid)
        self._worker = _Worker(self, sid, case, game, sdir, manual, self.generation, record)
        self._worker.start()

    def reattach(self):
        """Re-attach to the session a previous panel launched, or show it as gone."""
        try:
            with open(os.path.join(self.work_root, "active-session.json"), encoding="utf-8") as f:
                sid = json.load(f)["session_id"]
            with open(os.path.join(self.work_root, "sessions", sid, "session.json"), encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError, KeyError, TypeError):
            return None
        case, game = self.m.case(rec.get("case_key")), self.m.games.get(rec.get("game_id"))
        if not case or not game:
            return None
        self.generation = max(self.generation, int(rec.get("generation", 0)) - 1)
        self._start(sid, case, game, bool(rec.get("manual")), rec)
        if rec.get("phase") == "exited" and rec.get("connected_once"):
            self._stop_worker()
            self.state.update(phase="exited", detail="previous session has ended")
        return case.key

    def detach(self):
        """Stop observing; leave the game running. The session record stays for re-attach."""
        self._stop_worker()

    def _stop_worker(self):
        if self._worker:
            self._worker.stop.set()
            self._worker = None

    # -- commands (all asynchronous) ---------------------------------------
    def _send(self, name, **args):
        if not self._worker:
            raise SessionBusy("no live session")
        self._worker.q.put((self.generation, name, args))

    def resume(self):
        self._send("resume")

    def pause(self):
        self._send("pause")

    def capture(self, path, ref=None):
        self._send("capture", path=path, ref=ref)

    def close_game(self):
        self._send("quit")

    def force_close(self):
        self._send("force_close")

    def restart(self, pause_on_open=None):
        self.generation += 1           # replies from before the restart are now stale
        self.state["generation"] = self.generation
        self._send("restart", pause_on_open=pause_on_open)

    def can(self, action):
        s = self.state
        if not s or not self._worker:
            return False
        caps = s.get("caps") or {}
        verified = s.get("verified") and not s["manual"]
        connected = s["phase"] in CONNECTED and verified
        return {"resume": connected and caps.get("run_control"), "pause": connected and caps.get("run_control"),
                "capture": connected and caps.get("capture"), "restart": connected,
                "close": verified and s["phase"] != "exited",
                "force": s["phase"] != "exited" and s.get("owned")}.get(action, False)

    def snapshot(self):
        s = self.state or {}
        keys = ("session_id", "generation", "phase", "frame", "scene", "input", "runtime_pid", "exit_code")
        return {k: s.get(k) for k in keys} if s else None

    def drain(self):
        """Main thread: apply queued worker messages; drop anything from another session/generation."""
        out = []
        while True:
            try:
                sid, gen, kind, payload = self.events.get_nowait()
            except queue.Empty:
                return out
            if not self.state or sid != self.state["session_id"] or gen != self.generation:
                self.discarded += 1
                continue
            if kind == "state":
                self.state.update(payload)
            out.append((kind, payload))


class _Worker(threading.Thread):
    def __init__(self, ctl, sid, case, game, sdir, manual, gen, record):
        super().__init__(daemon=True, name=f"session-{sid}")
        self.ctl, self.sid, self.case, self.game, self.sdir, self.manual = ctl, sid, case, game, sdir, manual
        self.gen, self.q, self.stop = gen, queue.Queue(), threading.Event()
        self.proc = self.client = self.caps = self.runtime_pid = None
        self.launcher_pid = record.get("launcher_pid") if record else None
        self.runtime_identity = record.get("runtime_identity") if record else None
        self.launcher_identity = record.get("launcher_identity") if record else None
        self.endpoint_file = record.get("endpoint_file") if record else None
        self.reattached = record is not None
        self.prepared = self.reattached        # never re-prepare a game we merely re-attach to
        self.connected_once = self.exit_posted = self.pending_relaunch = self.relaunched = False
        self.quitting = False
        self.controller = record.get("controller") if record else None
        self.pause_on_open = record.get("pause_on_open", True) if record else True
        self.skip_launcher = record.get("skip_launcher", False) if record else False
        self.skip_launcher_requested = record.get("skip_launcher_requested", self.skip_launcher) if record else False
        self.launcher_fallback = record.get("launcher_fallback", "") if record else ""
        self.prepare_error = record.get("prepare_error") if record else None
        self.auto_resume_pending = False    # reattachment never changes a live game's controls
        self.st, self.last = {}, None

    # -- plumbing ----------------------------------------------------------
    def post(self, kind, payload):
        self.ctl.events.put((self.sid, self.gen, kind, payload))

    def result(self, name, **payload):
        self.post("result", {"cmd": name, **payload})

    def set_state(self, **kw):
        self.st.update(kw)
        if self.st != self.last:
            phase_changed = not self.last or self.last.get("phase") != self.st.get("phase")
            self.last = dict(self.st)
            if phase_changed:
                self.persist()                  # record first, so a reader never sees a newer phase
            self.post("state", dict(self.st))

    def persist(self):
        os.makedirs(self.sdir, exist_ok=True)
        _atomic_write_json(os.path.join(self.sdir, "session.json"), {
            "session_id": self.sid, "case_key": self.case.key, "game_id": self.game.id,
            "generation": self.gen, "manual": self.manual, "launcher_pid": self.launcher_pid,
            "runtime_pid": self.runtime_pid, "endpoint_file": self.endpoint_file,
            "runtime_identity": self.runtime_identity, "launcher_identity": self.launcher_identity,
            "phase": self.st.get("phase"), "connected_once": self.connected_once,
            "controller": self.controller,
            "pause_on_open": self.pause_on_open, "skip_launcher": self.skip_launcher,
            "skip_launcher_requested": self.skip_launcher_requested, "launcher_fallback": self.launcher_fallback,
            "prepare_error": self.prepare_error, "updated": utc_now()})

    def run(self):
        while not self.stop.is_set():
            try:
                interval = IDLE_TICK if self.st.get("phase") in ("ready", "running", "paused", "manual") else TICK
                gen, name, args = self.q.get(timeout=interval)
            except queue.Empty:
                name = None
            if name:
                if gen < self.gen:
                    continue                    # command issued before a restart: drop it
                self.gen = gen
                try:
                    getattr(self, "cmd_" + name)(**args)
                except P.ProtocolError as e:
                    self.result(name, ok=False, error=str(e), **args)
                except Exception as e:          # report, never kill the worker
                    self.result(name, ok=False, error=f"{type(e).__name__}: {e}", **args)
            if not self.stop.is_set():
                self.tick()
        if self.client:
            self.client.close()

    def proc_alive(self):
        if self.proc:
            return self.proc.poll() is None
        return bool(self.launcher_identity and identity(self.launcher_pid) == self.launcher_identity)

    # -- discovery / status ------------------------------------------------
    def tick(self):
        if self.manual:
            alive = self.proc_alive()
            self.set_state(phase="manual" if alive else "exited", detail="" if alive else "game closed")
            if not alive:
                self.post_exit()
            return
        if self.pending_relaunch and self.client is None:
            if not self.proc_alive() and not P.pid_alive(self.runtime_pid):
                self.pending_relaunch, self.relaunched = False, True
                self.cmd_launch(relaunch=True)
            return
        if self.client is None:
            if self.connected_once:
                return                          # the runtime for this generation is gone
            info = P.read_endpoint_file(self.endpoint_file) if self.endpoint_file else None
            if info:
                self.attach(info)
            elif self.proc_alive():
                again = " again" if self.relaunched else ""
                self.set_state(phase="starting" if self.skip_launcher else "launcher open",
                               detail="Opening game..." if self.skip_launcher else f"Press Play in the launcher{again}.")
            elif self.reattached:
                self.connected_once = True
                self.set_state(phase="exited", detail="gone: the game this panel launched is no longer running")
                self.post_exit(gone=True)
            else:
                code = self.proc.poll() if self.proc else None
                self.set_state(phase="exited", exit_code=code,
                               detail=f"launcher exited (code {code}); still watching for the game's endpoint")
            return
        try:
            st = self.client.request("status")
        except P.ProtocolError as e:
            if (self.pending_relaunch or self.quitting) and P.pid_alive(self.runtime_pid):
                # Quit has been requested. The socket may close
                # before the process finishes its ordinary shutdown. Keep
                # observing ownership; never turn that transition into a
                # runtime error or kill an engine that is still closing.
                self.set_state(phase="starting", detail="waiting for the game to exit before relaunching"
                               if self.pending_relaunch else "waiting for the game to close")
                return
            if P.pid_alive(self.runtime_pid):
                self.set_state(phase="error", detail=f"game not answering: {e}")
            else:
                self.mark_exited()
            return
        self.set_state(phase=RUNTIME_PHASES.get(st.get("phase"), "error"), frame=st.get("frame"),
                       scene="failed" if self.prepare_error else st.get("scene"),
                       input=st.get("input"), paused=st.get("paused"), detail=self.prepare_error or "")
        if self.auto_resume_pending and st.get("phase") in ("ready", "paused"):
            if st.get("scene") == "failed":
                self.auto_resume_pending = False
            elif st.get("scene") in ("restored", "cold_start", "route_done", "none"):
                self.auto_resume_pending = False
                if self.caps.get("run_control"):
                    try:
                        self.cmd_resume()
                        self.set_state(phase="running", input="live", paused=False)
                    except P.ProtocolError as error:
                        self.result("resume", ok=False, automatic=True, error=str(error))

    def attach(self, info):
        pid = info.get("pid")
        if info.get("protocol") != P.PROTOCOL_VERSION or info.get("session") != self.sid:
            self.set_state(phase="error", detail=f"endpoint file is not protocol {P.PROTOCOL_VERSION} "
                                                  f"for session {self.sid}: {info}")
            return
        client = P.ReviewClient(info["port"])
        try:
            hello = client.request("hello")
        except P.ProtocolError as e:
            client.close()
            if not P.pid_alive(pid):
                self.connected_once = True
                self.set_state(phase="exited", detail="gone: the game is no longer running")
                self.post_exit(gone=True)
            else:
                self.set_state(phase="starting", detail=f"connecting: {e}")
            return
        if (hello.get("protocol") != P.PROTOCOL_VERSION or hello.get("pid") != pid
                or hello.get("session") != self.sid):
            client.close()
            self.set_state(phase="error", detail="ownership check failed: endpoint pid/session mismatch")
            return
        actual_identity = identity(pid)
        if self.runtime_identity and actual_identity != self.runtime_identity:
            client.close()
            self.set_state(phase="error", detail="runtime process creation identity changed; refusing reattachment")
            return
        self.runtime_identity = actual_identity
        self.client, self.runtime_pid, self.caps = client, pid, P.parse_capabilities(hello)
        self.connected_once = True
        self.set_state(phase="starting", runtime_pid=pid, caps=self.caps, verified=True, owned=True,
                       engine=hello.get("engine"), build_reported=hello.get("build"), detail="")
        self.post("attached", {"runtime_pid": pid, "caps": self.caps, "reattached": self.reattached})
        if not self.prepared and self.case.kind == "gameplay" and self.caps["prepare"] == "in_process":
            try:
                self.cmd_prepare()
            except P.ProtocolError as error:
                self.result("prepare", ok=False, error=str(error))
        self.prepared = True

    def mark_exited(self):
        self.client.close()
        self.client = None
        code = None
        if self.proc and self.proc.pid == self.runtime_pid:
            code = self.proc.wait()             # the pid is already dead; this only reaps it
        self.set_state(phase="exited", exit_code=code, caps=None, verified=False,
                       owned=bool(self.proc and self.proc.poll() is None),
                       detail="restarting" if self.pending_relaunch else f"game exited (code {code})")
        self.post_exit(restart=self.pending_relaunch)

    def post_exit(self, **extra):
        if not self.exit_posted:
            self.exit_posted = True
            self.post("exited", {"exit_code": self.st.get("exit_code"), "frame": self.st.get("frame"),
                                 "scene": self.st.get("scene"), **extra})

    # -- commands ------------------------------------------------------------
    def need(self, cap=None):
        if self.client is None:
            raise P.ProtocolError("no game endpoint is connected")
        if cap and not self.caps.get(cap):
            raise P.ProtocolError(f"the game does not declare '{cap}'")

    def cmd_launch(self, relaunch, pause_on_open=None, skip_launcher=None, controller=None):
        if not relaunch:
            self.controller = controller
        if pause_on_open is not None:
            self.pause_on_open = bool(pause_on_open)
        if skip_launcher is not None:
            self.skip_launcher_requested = bool(skip_launcher)
        self.skip_launcher, self.launcher_fallback = launch_choice(
            self.case, self.game, self.skip_launcher_requested)
        self.prepare_error = None
        self.auto_resume_pending = (not self.pause_on_open and not self.manual
                                    and self.case.kind == "gameplay")
        root = self.ctl.work_root
        os.makedirs(self.sdir, exist_ok=True)
        self.endpoint_file = os.path.join(self.sdir, f"endpoint-{self.gen}.json")
        profile = os.path.join(root, "profiles", self.game.id, "shared" if self.game.seed == "once" else self.sid)
        if not os.path.isdir(profile) and self.game.seed_dir:
            shutil.copytree(self.game.seed_dir, profile)
        captures, tmp = os.path.join(root, "captures", self.sid), os.path.join(self.sdir, "tmp")
        for d in (profile, captures, tmp):
            os.makedirs(d, exist_ok=True)
        mapping = {"profile_dir": profile, "session_dir": self.sdir, "work_root": root, "capture_dir": captures}
        env = dict(os.environ)
        for k in (P.ENV_ENDPOINT_FILE, P.ENV_RELAUNCH):
            env.pop(k, None)
        env.update({k: expand(v, mapping) for k, v in self.game.env.items()})
        if self.skip_launcher:
            env.update({k: expand(v, mapping) for k, v in self.game.launch_direct_env.items()})
        env.update({"TEMP": tmp, "TMP": tmp, P.ENV_SESSION: self.sid, P.ENV_PROFILE_DIR: profile,
                    P.ENV_CAPTURE_DIR: captures,
                    P.ENV_CASE: json.dumps({"case": self.case.id, "mode": self.case.mode,
                                            "kind": self.case.kind, "args": self.case.prepare})})
        if self.game.controllers:
            if self.controller is None:
                env.pop(P.ENV_CONTROLLER, None)
            else:
                env[P.ENV_CONTROLLER] = self.controller
        if not self.manual:
            env[P.ENV_ENDPOINT_FILE] = self.endpoint_file
        if relaunch:
            env[P.ENV_RELAUNCH] = "1"
        argv = launch_argv(self.game, self.ctl.m.dir, mapping, direct=self.skip_launcher)
        # A separate sink keeps draining and rotating after the panel detaches.
        sink_env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TEMP=tmp, TMP=tmp)
        package_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sink_env["PYTHONPATH"] = package_root + os.pathsep + sink_env.get("PYTHONPATH", "")
        sink = subprocess.Popen([sys.executable, "-B", "-m", "recomp_qa_panel.log_sink",
                                 os.path.join(self.sdir, f"launch-{self.gen}.log")],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=sink_env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.log_sink = sink
        threading.Thread(target=sink.wait, daemon=True, name=f"log-{self.sid}").start()
        try:
            try:
                self.proc = subprocess.Popen(
                    argv, cwd=self.game.cwd, env=env, stdin=subprocess.DEVNULL, stdout=sink.stdin,
                    stderr=subprocess.STDOUT, start_new_session=os.name != "nt",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as e:
                self.set_state(phase="error", detail=f"launch failed: {e}")
                raise
        finally:
            sink.stdin.close()
        self.launcher_pid, self.runtime_pid, self.caps = self.proc.pid, None, None
        self.launcher_identity, self.runtime_identity = identity(self.launcher_pid), None
        self.connected_once = self.exit_posted = self.prepared = self.quitting = False
        self.reattached = False      # this generation is a fresh launch, even after panel reattachment
        self.set_state(phase="manual" if self.manual else "starting" if self.skip_launcher else "launcher open",
                       skip_launcher=self.skip_launcher, skip_launcher_requested=self.skip_launcher_requested,
                       launcher_fallback=self.launcher_fallback, launcher_pid=self.proc.pid,
                       runtime_pid=None, caps=None, verified=False, owned=True, exit_code=None, frame=None,
                       scene=None, input=None, paused=None, detail="")
        self.persist()
        _atomic_write_json(os.path.join(root, "active-session.json"), {"session_id": self.sid})
        self.result("launch", ok=True, argv=argv, launcher_pid=self.proc.pid, relaunch=relaunch)

    def cmd_prepare(self):
        self.need()
        self.auto_resume_pending = False
        self.prepare_error = None
        try:
            self.client.request("prepare", case=self.case.id, mode=self.case.mode, args=self.case.prepare)
        except P.ProtocolError as error:
            self.prepare_error = str(error) or "Preparation failed."
            paused = None
            if self.caps.get("run_control"):
                try:
                    self.client.request("pause")
                    paused = True
                except P.ProtocolError:
                    pass
            self.prepared = True
            self.set_state(phase="paused" if paused else "error", scene="failed",
                           paused=paused, detail=self.prepare_error)
            self.persist()  # a rejected restart can leave the phase unchanged
            raise
        self.prepared = True
        self.auto_resume_pending = not self.pause_on_open and self.case.kind == "gameplay"
        self.set_state(phase="preparing")

    def cmd_resume(self):
        self.need("run_control")
        self.client.request("resume")
        self.auto_resume_pending = False
        self.result("resume", ok=True)

    def cmd_pause(self):
        self.need("run_control")
        self.client.request("pause")
        self.auto_resume_pending = False
        self.result("pause", ok=True)

    def cmd_capture(self, path, ref=None):
        self.need("capture")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        reply = self.client.request("capture", path=path)
        self.result("capture", ok=True, path=reply.get("path", path), ref=ref,
                    captures=reply.get("captures", {}))

    def cmd_quit(self):
        self.need()
        self.client.request("quit")
        self.auto_resume_pending = False
        self.quitting = True
        self.result("quit", ok=True)

    def cmd_restart(self, pause_on_open=None):
        self.need()
        self.auto_resume_pending = False
        if pause_on_open is not None:
            self.pause_on_open = bool(pause_on_open)
        self.skip_launcher, self.launcher_fallback = launch_choice(
            self.case, self.game, self.skip_launcher_requested)
        how = self.caps["restart"]
        if how == "reprepare":
            self.cmd_prepare()
        else:
            try:
                self.client.request("quit")
            except P.ProtocolError:
                pass                            # it may close before replying; exit is observed below
            self.pending_relaunch = True
            self.set_state(phase="starting", detail="waiting for the game to exit before relaunching")
        self.result("restart", ok=True, how=how)

    def cmd_force_close(self):
        killed = []
        info = P.read_endpoint_file(self.endpoint_file) if self.endpoint_file else None
        if (self.runtime_pid and info and info.get("pid") == self.runtime_pid
                and info.get("session") == self.sid and P.pid_alive(self.runtime_pid)):
            terminate_verified(self.runtime_pid, self.runtime_identity)
            killed.append(self.runtime_pid)
        if self.proc and self.proc.poll() is None and self.proc.pid not in killed:
            terminate_verified(self.proc.pid, self.launcher_identity)
            killed.append(self.proc.pid)
        if not killed:
            raise P.ProtocolError("no verified process owned by this session is running")
        self.result("force_close", ok=True, pids=killed)
