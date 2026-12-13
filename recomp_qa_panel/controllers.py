"""Optional per-game controller discovery. The game owns the device IDs."""
import json
import os
import subprocess
import tempfile

from .manifest import command_argv, expand


def list_controllers(game, manifest_dir, work_root):
    # Discovery runs before a session exists. Never point it at the live profile.
    with tempfile.TemporaryDirectory(prefix="controllers-", dir=work_root) as temp:
        mapping = {"work_root": work_root, "session_dir": temp,
                   "capture_dir": os.path.join(temp, "captures"), "profile_dir": os.path.join(temp, "profile")}
        os.mkdir(mapping["capture_dir"])
        os.mkdir(mapping["profile_dir"])
        argv = command_argv(game.controllers, manifest_dir, mapping)
        env = dict(os.environ)
        env.update({k: expand(v, mapping) for k, v in game.env.items()})
        env = {k: v for k, v in env.items() if not k.startswith("RECOMP_REVIEW_")}
        env.update(TEMP=temp, TMP=temp, TMPDIR=temp, PYTHONDONTWRITEBYTECODE="1")
        raw = subprocess.check_output(argv, cwd=game.cwd, env=env, stdin=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    devices = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(devices, list):
        raise ValueError("Expected a list of controllers.")
    choices = {None: "Default"}
    used = {"Default"}
    for device in devices:
        if not isinstance(device, dict):
            raise ValueError("Expected a controller object.")
        key, name = device.get("id"), device.get("name")
        if not all(isinstance(s, str) and s.strip() and "\x00" not in s for s in (key, name)) or key in choices:
            raise ValueError("Each controller needs a unique ID and a name.")
        label, n = name.strip(), 1
        while label in used:
            n += 1
            label = f"{name.strip()} ({n})"
        used.add(label)
        choices[key] = label
    return choices
