"""Process identities and race-resistant explicit termination, without desktop APIs."""
import ctypes
import os
import signal
import subprocess


def _windows_handle(pid, terminate=False):
    from ctypes import wintypes as W
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = (W.DWORD, W.BOOL, W.DWORD)
    api.OpenProcess.restype = W.HANDLE
    api.GetProcessTimes.argtypes = (W.HANDLE,) + (ctypes.POINTER(W.FILETIME),) * 4
    api.GetProcessTimes.restype = W.BOOL
    api.GetExitCodeProcess.argtypes = (W.HANDLE, ctypes.POINTER(W.DWORD))
    api.CloseHandle.argtypes = (W.HANDLE,)
    api.TerminateProcess.argtypes = (W.HANDLE, W.UINT)
    handle = api.OpenProcess(0x1000 | (1 if terminate else 0), False, int(pid))
    return api, handle


def _windows_identity(api, handle):
    from ctypes import wintypes as W
    times = [W.FILETIME() for _ in range(4)]
    code = W.DWORD()
    if (not handle or not api.GetProcessTimes(handle, *(ctypes.byref(t) for t in times))
            or not api.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259):
        return None
    return f"windows:{times[0].dwHighDateTime:08x}{times[0].dwLowDateTime:08x}"


def identity(pid):
    if not pid:
        return None
    if os.name == "nt":
        api, handle = _windows_handle(pid)
        try:
            return _windows_identity(api, handle)
        finally:
            if handle:
                api.CloseHandle(handle)
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="ascii") as stream:
            fields = stream.read().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as stream:
            boot = stream.read().strip()
        return f"linux:{boot}:{fields[19]}"
    except (OSError, IndexError, ValueError):
        # Inspection fallback; unsafe force-close remains unavailable without pidfd.
        result = subprocess.run(["ps", "-p", str(int(pid)), "-o", "lstart="],
                                capture_output=True, text=True, check=False)
        value = result.stdout.strip()
        return "posix:" + value if result.returncode == 0 and value else None


def terminate_verified(pid, expected):
    """Signal a pinned process identity, never a freshly recycled numeric PID."""
    if not expected:
        raise RuntimeError("process creation identity was unavailable; close the game normally")
    if os.name == "nt":
        api, handle = _windows_handle(pid, terminate=True)
        try:
            if _windows_identity(api, handle) != expected:
                raise RuntimeError("process identity changed; force close refused")
            if not api.TerminateProcess(handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if handle:
                api.CloseHandle(handle)
        return
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise RuntimeError("this host has no race-safe process handle; close the game normally")
    fd = os.pidfd_open(int(pid))
    try:
        if identity(pid) != expected:
            raise RuntimeError("process identity changed; force close refused")
        signal.pidfd_send_signal(fd, signal.SIGTERM)
    finally:
        os.close(fd)
