# Review protocol v1

What a game runtime (dev build) implements so `recomp_qa_panel` can drive a review session.
Builds without it are reviewed in manual mode.

In protocol v1, `cold_start` means an intentional fresh start and `failed`
means that a requested restore or preparation failed. These are the v1
definitions; the earlier description of `cold_start` as a restore fallback
was a documentation error. The wire version remains 1. The shared listener
passes the engine's scene outcome through unchanged.

## Rules for engines

- **Dev builds only.** The listener is never compiled into player/release builds.
- Listen on **loopback only** (`127.0.0.1`), port **0** (OS-assigned). No fixed ports.
- Only start the listener when `RECOMP_REVIEW_ENDPOINT_FILE` is set.
- Never exit, pause or change state on your own because the panel disconnected or was slow.
- Reply to `quit` before exiting.

## Discovery and ownership

The panel launches the build (often a launcher) with these environment variables; child
processes inherit them, so the runtime sees them even when launcher PID != runtime PID.

| Variable | Meaning |
|---|---|
| `RECOMP_REVIEW_ENDPOINT_FILE` | Path the runtime writes once it listens. Absent: do not listen. |
| `RECOMP_REVIEW_SESSION` | Opaque session id; echo it in the endpoint file and `hello`. |
| `RECOMP_REVIEW_CASE` | JSON `{case, mode, kind, args}`; used when `prepare` is `at_launch`. |
| `RECOMP_REVIEW_RELAUNCH` | `1` when the panel relaunches for a restart. Engines declaring `restart: relaunch` skip their launcher and start the game directly. |
| `RECOMP_REVIEW_CONTROLLER` | Optional opaque input ID from a game's `controllers` command. Unset for Default. Apply it to this session only. |
| `RECOMP_REVIEW_PROFILE_DIR`, `RECOMP_REVIEW_CAPTURE_DIR` | Isolated profile (saves/settings) and capture directories under the panel's work root. |

When the game starts (after the owner presses Play), the runtime binds port 0 and writes the
endpoint file **atomically** (write a temp file, then rename over the target):

```json
{"protocol": 1, "pid": 1234, "port": 50123, "session": "<RECOMP_REVIEW_SESSION>", "engine": "name"}
```

Before the file exists the panel shows "launcher open". The panel treats the session as owned
only when the file's `pid`/`session` match the `hello` reply; only then may the owner's
explicit Force close terminate that pid.

## Wire format

Line-delimited UTF-8 JSON over one TCP connection; one request, one reply, in order.

- Request: `{"id": <int>, "cmd": "<name>", "args": {...}}`
- Reply: `{"id": <same>, "ok": true, ...fields}` or `{"id": <same>, "ok": false, "error": "text"}`

Refuse unsupported or out-of-phase commands with `ok: false`; never crash on them.

## Commands

| cmd | args | reply fields |
|---|---|---|
| `hello` | — | `protocol` (1), `engine`, `build` (object of identity strings), `pid`, `session`, `capabilities` |
| `status` | — | `phase`, `scene`, `input`, `frame`, `paused` |
| `prepare` | `case`, `mode`, `args` (manifest `prepare` object, passed through) | publish pending or complete the new request before accepting; progress is reported by `status` |
| `pause` / `resume` | — | optional status fields. `resume` releases scripted input before returning. |
| `capture` | `path` (PNG to write) | `path` |
| `quit` | — | reply, then exit gracefully |

`capabilities`:

Before acknowledging an accepted `prepare`, replace the previous scene's status
with `phase: preparing`, `scene: pending`, or finish that new request completely.
A subsequent `status` must describe the new request, never the previous ready
scene. This ordering also applies to in-place Restart and permits preparation
that completes before the first status poll. A rejected prepare is reported as
failed by the panel, disables automatic resume, and requests Pause when supported.

Multi-screen engines may additionally declare `capture_views` (for example
`["presented", "top", "bottom"]`). `capture` accepts an optional `view`, default
`presented`. The engine writes a PNG of the requested view; `presented` is the
complete player-visible composition, not silently one screen. Replies may include
`captures`, a map of view names to PNG paths. Preserve that map as evidence.
Preparation may use touch/pointer input; `resume` releases all scripted buttons,
touch and pointer overrides before reporting `input: live`.

Ownership verification also pins the runtime's OS process creation identity.
The panel persists that identity and rechecks it on reattachment and explicit
Force close; a matching numeric pid/session alone never authorizes signalling
a recycled process. Windows uses a process handle for compare-and-terminate;
Linux uses pidfd. Other hosts without an equivalent handle refuse force close.

| field | values | panel behaviour |
|---|---|---|
| `run_control` | bool | enables Pause / Resume game |
| `capture` | bool | enables Capture (and the automatic capture after a verdict) |
| `prepare` | `in_process` / `at_launch` / `none` | `in_process`: panel sends `prepare` after `hello` for gameplay cases. `at_launch`: runtime prepares from `RECOMP_REVIEW_CASE` itself. `none`: no scene preparation. |
| `restart` | `reprepare` / `relaunch` / `relaunch_owner_play` | Restart scenario = send `prepare` again (requires `in_process`); or `quit`, wait for exit, relaunch (with `RECOMP_REVIEW_RELAUNCH=1`); the last also tells the owner to press Play again. |

`status` values:

- `phase`: `launcher`, `starting`, `preparing`, `ready` (scene prepared, paused, waiting for Resume), `running`, `paused`, `exited`
- `scene`: `none`, `pending`, `restored`, `cold_start` (intentional fresh start), `failed` (requested preparation failed), `route_done` (scripted route finished)
- `input`: `scripted` or `live`
- `frame`: integer frame counter; `paused`: bool

## Reference

`tools/fake_runtime.py` implements every command and capability variant.
Use `--prepare-fail` for a failed preparation that stays paused, `--cold-start`
for an intentional fresh start, and `--prepare-reject` for an error reply.
