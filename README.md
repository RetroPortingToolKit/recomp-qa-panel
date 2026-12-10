# recomp QA panel

A native review panel (Python 3.12, Tkinter, stdlib only) for recomp game builds. An agent
writes a manifest of cases; the owner opens the game's launcher from the panel, presses Play
there, uses Resume / Pause / Restart scenario / Capture, writes notes and records a verdict per
case. Games are driven through one standard protocol ([PROTOCOL.md](PROTOCOL.md)); builds
without it run in manual mode.

Double-click a scenario to open it. Large **Pause on Start** and **Skip Launcher** toggle
buttons sit at the top right and both default off. When Pause on Start is off, a prepared
scenario continues automatically. Reattached games are left alone; a failed
preparation stays paused. Skip launcher uses the manifest's optional direct
launch command and is unavailable for launcher-only checks or unsupported games.

The sidebar groups systems, games and scenarios; a panel containing just one
system starts at the game level. The preview identifies the system separately
from the game name. Status is a short description, with technical information
and event history behind Details and History. Verdict buttons keep rounded
shapes, soft green/red/blue/gray colors and contrasting text. A dark header,
white content cards, clear title hierarchy and rounded runtime controls keep
the rest of the window consistent with those buttons.

Capture saves a PNG screenshot of the running game into that scenario's review
history. Force close sits beside Capture and asks for confirmation before
terminating the test game.

## Run

```
py -3 -m recomp_qa_panel --manifest <manifest.json> --work-root <dir not on C:>
```

Try it with the stand-in game: `py -3 -m recomp_qa_panel --manifest examples/manifest.json --work-root F:\qa-work`.
Tests: `py -3 -m unittest discover -s tests -t .` (set `TEMP`/`TMP` off C: first).

The work root holds per-session logs, endpoint files and the session record
(`sessions/<id>/`), isolated game profiles (`profiles/<game>/`) and captures (`captures/<id>/`).
Closing the panel leaves the game running; reopening it re-attaches to that game or shows it as gone.

## Setting up a panel (agent)

1. Write a private manifest (see `examples/manifest.json`):
   - `games[]`: `id`, `title`, `launch` (argv; placeholders `{python}`, `{manifest_dir}`,
     `{profile_dir}`, `{session_dir}`, `{capture_dir}`, `{work_root}`; elements starting with `./`
     or `../` resolve from the manifest directory), optional `cwd` (default: manifest directory),
     `env`, `endpoint` (`review` | `none`), `build` (identity strings), `seed` (`once`: one profile
     reused across sessions; `reset`: fresh profile per session), optional `seed_dir` copied into
     a new profile. `system` supplies the friendly platform name; keep `title`
     as the game name alone. Optional `launch_direct` is another argv template
     using the engine's existing direct-start interface and the same profile.
   - `cases[]`: `id`, `game`, `title`, `steps[]`, `expected`, `prerequisites[]`, optional `mode`
     (same `id` may appear once per mode), `kind` (`gameplay` | `launcher_only` | `manual`),
     `prepare` (object passed to the game's `prepare` unchanged).
   - Optional `store` (results directory) and `agent_notes` (path) override the defaults below.
2. Write notes for the owner in `agent-notes.json` beside the manifest:
   `{"schema_version": 1, "notes": {"<case id>": "text", "<case id>@<mode>": "text"}}`.
   The panel only reads this file and reloads it on window focus or Refresh. Update it any time.

## Reading results back (agent)

Results land beside the manifest as `<manifest stem>.events.jsonl`: one JSON event per line,
never edited. Fields: `id`, `ts` (UTC), `case_id`, `mode`, `type` (`verdict` | `note` |
`evidence` | `session`), `verdict` (`Pass` | `Bug found` | `Deferred` | `Note`), `notes_to_agent`
(the owner's text to you), `build`, `session` (snapshot: session id, phase, frame, scene, exit
code) or null, `evidence` (open map, e.g. `capture`, `capture_error`, `exit_code`), `ref` (the
event an evidence event belongs to). The latest `verdict` event per case/mode is the current
result; a Note does not replace it. Skip lines that do not parse. If the log was rewritten
while a panel was open, new events go to `<events>.recovered-*.jsonl` beside it; read those too.
Unsent text lives in `<stem>.drafts.json`; never write either file.
Unreadable drafts are preserved as `.corrupt-*.json` before recovery. A read-only
window preserves its own edits in `.readonly-*.json`, leaving the active writer's
drafts untouched. Keep those recovery files until their notes have been reviewed.

Only one panel writes a results file at a time (OS lock on `<events>.lock`); a second one opens
read-only and offers Take over once the first has closed.

The right pane groups the selected check under its game. Verdict buttons sit
below the game controls, followed by the owner's Notes to agent. Instructions
and agent-authored notes share one read-only box, reloaded on focus or Refresh.
Closing the panel saves drafts and leaves the game running. Console output uses
an independent sink (4 MiB plus two rotated files per launch), which keeps draining
after detach; recordings and capture/evidence files are not rotated by the panel.

## Engines

Implement [PROTOCOL.md](PROTOCOL.md) in dev builds only. `tools/fake_runtime.py` is the reference.
