#!/usr/bin/env python3
"""Stand-in game speaking review protocol v1, for developing and trying recomp_qa_panel.

Without --autoplay it shows a tiny launcher window; pressing Play starts the "game":
it binds port 0, writes the endpoint file named by RECOMP_REVIEW_ENDPOINT_FILE and
serves the protocol while a frame counter ticks. --autoplay runs headless and plays at once.
"""
import argparse
import json
import os
import socketserver
import struct
import subprocess
import sys
import threading
import time
import zlib


def png_bytes(w=32, h=24, rgb=(40, 120, 200)):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    rows = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class Game:
    def __init__(self, a):
        self.a, self.lock, self.quit = a, threading.Lock(), threading.Event()
        self.phase, self.scene, self.input, self.frame, self.paused = "launcher", "none", "live", 0, False
        self.session = os.environ.get("RECOMP_REVIEW_SESSION")
        self.server = None

    def status(self):
        return {"phase": self.phase, "scene": self.scene, "input": self.input,
                "frame": self.frame, "paused": self.paused}

    def play(self):
        endpoint_file = os.environ.get("RECOMP_REVIEW_ENDPOINT_FILE")
        with self.lock:
            self.phase = "starting"
        threading.Thread(target=self._ticker, daemon=True).start()
        if endpoint_file and not self.a.no_endpoint:
            game = self

            class Handler(socketserver.StreamRequestHandler):
                def handle(self):
                    for line in self.rfile:
                        rid = None
                        try:
                            req = json.loads(line)
                            rid = req.get("id")
                            reply = {"id": rid, "ok": True, **game.handle(req["cmd"], req.get("args") or {})}
                        except Exception as e:      # malformed request or refused command
                            reply = {"id": rid, "ok": False, "error": str(e)}
                        self.wfile.write((json.dumps(reply) + "\n").encode())
                        self.wfile.flush()

            socketserver.ThreadingTCPServer.daemon_threads = True
            self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
            tmp = endpoint_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"protocol": 1, "pid": os.getpid(), "port": self.server.server_address[1],
                           "session": self.session, "engine": "fake_runtime"}, f)
            os.replace(tmp, endpoint_file)
        if self.a.prepare == "at_launch":
            case = json.loads(os.environ.get("RECOMP_REVIEW_CASE") or "{}")
            if case.get("kind", "gameplay") == "gameplay":
                self._prepare()
                return
        with self.lock:
            self.phase = "running"

    def _prepare(self):
        with self.lock:
            self.phase, self.scene, self.input, self.paused = "preparing", "pending", "scripted", True

        def done():
            time.sleep(self.a.prepare_seconds)
            with self.lock:
                self.phase = "paused" if self.a.prepare_fail else "ready"
                self.scene = "failed" if self.a.prepare_fail else "cold_start" if self.a.cold_start else "restored"
        threading.Thread(target=done, daemon=True).start()

    def _ticker(self):
        while not self.quit.is_set():
            time.sleep(1 / 60)
            with self.lock:
                if self.phase == "running" and not self.paused:
                    self.frame += 1
                    if self.a.crash_after_frames and self.frame >= self.a.crash_after_frames:
                        os._exit(3)

    def handle(self, cmd, args):
        caps = {"run_control": not self.a.no_run_control, "capture": not self.a.no_capture,
                "prepare": self.a.prepare, "restart": self.a.restart}
        if cmd == "hello":
            return {"protocol": 1, "engine": "fake_runtime", "build": {"build_id": self.a.build},
                    "pid": os.getpid(), "session": self.session, "capabilities": caps}
        if cmd == "status":
            with self.lock:
                return self.status()
        if cmd == "quit":
            self.quit.set()
            return {}
        if cmd == "prepare":
            if self.a.prepare != "in_process":
                raise ValueError("prepare is not available in-process")
            if self.a.prepare_reject:
                raise ValueError("preparation refused (simulated)")
            self._prepare()
            return {"accepted": True}
        if cmd in ("pause", "resume"):
            if not caps["run_control"]:
                raise ValueError("run control not available")
            with self.lock:
                if self.phase in ("preparing", "launcher"):
                    raise ValueError(f"cannot {cmd} while {self.phase}")
                self.paused = cmd == "pause"
                self.phase = "paused" if self.paused else "running"
                if cmd == "resume":
                    self.input = "live"         # scripted input released before control returns
            if cmd == "resume" and self.a.crash_on_resume:
                threading.Timer(0.3, os._exit, (3,)).start()
            return self.status()
        if cmd == "capture":
            time.sleep(self.a.capture_seconds)
            if self.a.capture_fail or not caps["capture"]:
                raise ValueError("capture failed (simulated)")
            with open(args["path"], "wb") as f:
                f.write(png_bytes())
            return {"path": args["path"]}
        raise ValueError(f"unknown command {cmd!r}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--title", default="Fake Game")
    ap.add_argument("--build", default="fake-build-1")
    ap.add_argument("--autoplay", action="store_true", help="headless; press Play immediately")
    ap.add_argument("--prepare", choices=("in_process", "at_launch", "none"), default="in_process")
    ap.add_argument("--restart", choices=("reprepare", "relaunch", "relaunch_owner_play"), default="reprepare")
    ap.add_argument("--prepare-seconds", type=float, default=0.3)
    outcome = ap.add_mutually_exclusive_group()
    outcome.add_argument("--prepare-fail", action="store_true", help="prepare fails and stays paused with scene=failed")
    outcome.add_argument("--cold-start", action="store_true", help="prepare an intentional fresh start with scene=cold_start")
    ap.add_argument("--prepare-reject", action="store_true", help="refuse the prepare request with an error reply")
    ap.add_argument("--capture-fail", action="store_true")
    ap.add_argument("--capture-seconds", type=float, default=0.0)
    ap.add_argument("--crash-after-frames", type=int, default=0)
    ap.add_argument("--crash-on-resume", action="store_true")
    ap.add_argument("--no-run-control", action="store_true")
    ap.add_argument("--no-capture", action="store_true")
    ap.add_argument("--no-endpoint", action="store_true", help="simulate a player build (no listener)")
    ap.add_argument("--separate-runtime", action="store_true", help="Play spawns the game as a child process")
    ap.add_argument("--runtime-child", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    def spawn_runtime():
        args = [x for x in sys.argv[1:] if x != "--separate-runtime"] + ["--runtime-child"]
        subprocess.Popen([sys.executable, os.path.abspath(__file__)] + args,
                         stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    game = Game(a)
    relaunch_skip = os.environ.get("RECOMP_REVIEW_RELAUNCH") == "1" and a.restart == "relaunch"
    playing = a.autoplay or a.runtime_child or relaunch_skip
    if a.separate_runtime and not a.runtime_child and playing:
        spawn_runtime()
        return 0
    if a.autoplay:
        game.play()
        game.quit.wait()
        return 0

    import tkinter as tk
    root = tk.Tk()
    root.title(f"{a.title} launcher")
    label = tk.Label(root, text=f"{a.title}\n(fake launcher)", width=36, height=4)
    label.pack(padx=12, pady=8)

    def press_play():
        if a.separate_runtime:
            spawn_runtime()
            root.destroy()
            return
        play_btn.destroy()
        root.title(a.title)
        game.play()

    play_btn = tk.Button(root, text="Play", width=12, command=press_play)
    play_btn.pack(pady=(0, 12))

    def refresh():
        if game.quit.is_set():
            root.destroy()
            return
        if game.phase != "launcher":
            with game.lock:
                s = game.status()
            label.config(text=f"{a.title}\nframe {s['frame']}  {s['phase']}\nscene {s['scene']}  input {s['input']}")
        root.after(100, refresh)

    if playing:
        press_play()
    root.after(100, refresh)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
