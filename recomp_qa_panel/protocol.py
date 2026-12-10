"""Review protocol v1 client (see PROTOCOL.md) and process helpers."""
import itertools
import json
import os
import socket

PROTOCOL_VERSION = 1
ENV_ENDPOINT_FILE = "RECOMP_REVIEW_ENDPOINT_FILE"
ENV_SESSION = "RECOMP_REVIEW_SESSION"
ENV_CASE = "RECOMP_REVIEW_CASE"
ENV_RELAUNCH = "RECOMP_REVIEW_RELAUNCH"
ENV_PROFILE_DIR = "RECOMP_REVIEW_PROFILE_DIR"
ENV_CAPTURE_DIR = "RECOMP_REVIEW_CAPTURE_DIR"

PREPARE_MODES = ("in_process", "at_launch", "none")
RESTART_MODES = ("reprepare", "relaunch", "relaunch_owner_play")


class ProtocolError(Exception):
    pass


def read_endpoint_file(path):
    """The runtime's endpoint record, or None while it is absent or not yet complete."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("port"), int):
        return None
    return data


def parse_capabilities(hello):
    caps = hello.get("capabilities") or {}
    prepare = caps.get("prepare") if caps.get("prepare") in PREPARE_MODES else "none"
    restart = caps.get("restart") if caps.get("restart") in RESTART_MODES else "relaunch_owner_play"
    if restart == "reprepare" and prepare != "in_process":
        restart = "relaunch_owner_play"     # cannot re-prepare without in-process prepare
    return {"run_control": bool(caps.get("run_control")), "capture": bool(caps.get("capture")),
            "prepare": prepare, "restart": restart}


class ReviewClient:
    """One persistent loopback connection; reconnects on the next request after any failure.
    The timeout only fails the request; it never affects the game process."""

    def __init__(self, port, host="127.0.0.1", timeout=2.0):
        self.addr, self.timeout = (host, port), timeout
        self._sock = self._rfile = None
        self._ids = itertools.count(1)

    def request(self, cmd, **args):
        rid = next(self._ids)
        try:
            if self._sock is None:
                self._sock = socket.create_connection(self.addr, timeout=self.timeout)
                self._rfile = self._sock.makefile("rb")
            self._sock.sendall((json.dumps({"id": rid, "cmd": cmd, "args": args}) + "\n").encode())
            line = self._rfile.readline()
            if not line:
                raise ProtocolError(f"{cmd}: connection closed by the game")
            reply = json.loads(line.decode("utf-8"))
        except (OSError, ValueError) as e:
            self.close()
            raise ProtocolError(f"{cmd}: {e}") from None
        except ProtocolError:
            self.close()
            raise
        if reply.get("id") != rid:
            self.close()
            raise ProtocolError(f"{cmd}: reply id {reply.get('id')!r} does not match request {rid}")
        if not reply.get("ok"):
            raise ProtocolError(f"{cmd}: {reply.get('error') or 'refused'}")
        return reply

    def close(self):
        for obj in (self._rfile, self._sock):
            try:
                if obj:
                    obj.close()
            except OSError:
                pass
        self._sock = self._rfile = None


def pid_alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5           # access denied: exists, not ours
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259              # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
