"""Manifest v1: games and review cases, validated up front."""
import json
import os
import re
import sys
from dataclasses import dataclass, field

SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
KINDS = ("gameplay", "launcher_only", "manual")
ENDPOINTS = ("review", "none")
SEEDS = ("once", "reset")


class ManifestError(ValueError):
    pass


@dataclass
class Game:
    id: str
    title: str
    launch: list
    cwd: str
    env: dict
    endpoint: str
    build: dict
    seed: str
    seed_dir: str = None
    system: str = ""
    launch_direct: list = None
    launch_direct_env: dict = field(default_factory=dict)
    controllers: list = None


@dataclass
class Case:
    id: str
    game: str
    title: str
    steps: list
    expected: str
    prerequisites: list
    kind: str = "gameplay"
    mode: str = None
    prepare: dict = field(default_factory=dict)

    @property
    def key(self):
        return f"{self.id}@{self.mode}" if self.mode else self.id

    @property
    def label(self):
        return f"{self.title} [{self.mode}]" if self.mode else self.title


@dataclass
class Manifest:
    path: str
    dir: str
    title: str
    games: dict
    cases: list
    events_file: str
    drafts_file: str
    agent_notes_file: str

    def case(self, key):
        return next((c for c in self.cases if c.key == key), None)


def _resolve(base, p):
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(base, p))


def _str_list(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def load_manifest(path):
    path = os.path.abspath(path)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ManifestError(f"cannot read manifest {path}: {e}") from None
    base = os.path.dirname(path)
    errs = []
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ManifestError(f"{path}: schema_version must be {SCHEMA_VERSION}")

    games = {}
    for i, g in enumerate(data.get("games") or []):
        where = f"games[{i}]"
        if not isinstance(g, dict):
            errs.append(f"{where}: must be an object"); continue
        gid = g.get("id")
        if not isinstance(gid, str) or not ID_RE.match(gid):
            errs.append(f"{where}: invalid id {gid!r}"); continue
        where = f"game '{gid}'"
        if gid in games:
            errs.append(f"{where}: duplicate id")
        if not _str_list(g.get("launch")) or not g.get("launch"):
            errs.append(f"{where}: 'launch' must be a non-empty list of strings")
        direct = g.get("launch_direct")
        if direct is not None and (not _str_list(direct) or not direct):
            errs.append(f"{where}: 'launch_direct' must be a non-empty list of strings")
        controllers = g.get("controllers")
        if controllers is not None and (not _str_list(controllers) or not controllers):
            errs.append(f"{where}: 'controllers' must be a non-empty list of strings")
        if not isinstance(g.get("system", ""), str):
            errs.append(f"{where}: 'system' must be a string")
        endpoint = g.get("endpoint", "review")
        if endpoint not in ENDPOINTS:
            errs.append(f"{where}: endpoint must be one of {ENDPOINTS}")
        seed = g.get("seed", "once")
        if seed not in SEEDS:
            errs.append(f"{where}: seed must be one of {SEEDS}")
        build = g.get("build", {})
        if not isinstance(build, dict) or not all(isinstance(v, str) for v in build.values()):
            errs.append(f"{where}: 'build' must map names to identity strings")
        env = g.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            errs.append(f"{where}: 'env' must map names to strings")
        direct_env = g.get("launch_direct_env", {})
        if not isinstance(direct_env, dict) or not all(isinstance(v, str) for v in direct_env.values()):
            errs.append(f"{where}: 'launch_direct_env' must map names to strings")
        seed_dir = _resolve(base, g["seed_dir"]) if g.get("seed_dir") else None
        if seed_dir and not os.path.isdir(seed_dir):
            errs.append(f"{where}: seed_dir {seed_dir} does not exist")
        games[gid] = Game(gid, g.get("title", gid), g.get("launch") or [],
                          _resolve(base, g.get("cwd", ".")), env, endpoint, build, seed, seed_dir,
                          g.get("system", ""), direct, direct_env, controllers)

    cases, keys = [], set()
    for i, c in enumerate(data.get("cases") or []):
        where = f"cases[{i}]"
        if not isinstance(c, dict):
            errs.append(f"{where}: must be an object"); continue
        cid, mode = c.get("id"), c.get("mode")
        if not isinstance(cid, str) or not ID_RE.match(cid):
            errs.append(f"{where}: invalid id {cid!r}"); continue
        if mode is not None and (not isinstance(mode, str) or not ID_RE.match(mode)):
            errs.append(f"case '{cid}': invalid mode {mode!r}"); continue
        case = Case(cid, c.get("game"), c.get("title", cid), c.get("steps", []),
                    c.get("expected", ""), c.get("prerequisites", []),
                    c.get("kind", "gameplay"), mode, c.get("prepare", {}))
        where = f"case '{case.key}'"
        if case.key in keys:
            errs.append(f"{where}: duplicate id/mode")
        keys.add(case.key)
        if case.game not in games:
            errs.append(f"{where}: unknown game {case.game!r}")
        if case.kind not in KINDS:
            errs.append(f"{where}: kind must be one of {KINDS}")
        if not _str_list(case.steps) or not _str_list(case.prerequisites):
            errs.append(f"{where}: steps and prerequisites must be lists of strings")
        if not isinstance(case.expected, str) or not isinstance(case.prepare, dict):
            errs.append(f"{where}: expected must be a string and prepare an object")
        cases.append(case)
    if not cases:
        errs.append("manifest has no cases")
    if errs:
        raise ManifestError(f"{path}:\n  " + "\n  ".join(errs))

    stem = os.path.splitext(os.path.basename(path))[0]
    store_dir = _resolve(base, data.get("store", "."))
    return Manifest(path, base, data.get("title", stem), games, cases,
                    os.path.join(store_dir, f"{stem}.events.jsonl"),
                    os.path.join(store_dir, f"{stem}.drafts.json"),
                    _resolve(base, data.get("agent_notes", "agent-notes.json")))


def expand(value, mapping):
    for k, v in mapping.items():
        value = value.replace("{" + k + "}", v)
    return value


def launch_argv(game, manifest_dir, mapping, direct=False):
    if direct and not game.launch_direct:
        raise ManifestError(f"{game.title} has no direct launch command")
    return command_argv(game.launch_direct if direct else game.launch, manifest_dir, mapping)


def command_argv(command, manifest_dir, mapping):
    """Expand placeholders and resolve ./ or ../ relative to the manifest."""
    mapping = {"python": sys.executable, "manifest_dir": manifest_dir, **mapping}
    out = []
    for el in command:
        el = expand(el, mapping)
        if el.startswith(("./", "../", ".\\", "..\\")):
            el = os.path.normpath(os.path.join(manifest_dir, el))
        out.append(el)
    return out


def check_work_root(path):
    root = os.path.abspath(path)
    if os.name == "nt" and os.path.splitdrive(root)[0].upper() == "C:":
        raise ManifestError(f"work root {root} is on C:; choose a work root on another drive")
    os.makedirs(root, exist_ok=True)
    return root
