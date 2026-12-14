# Integrating the QA panel

The panel needs a command that opens your application and a list of checks a
person can perform. Optional runtime controls use a local JSON protocol. No
particular engine, launcher, UI framework or programming language is required.

The schema calls applications `games`. For a desktop tool, one entry simply
represents that application. `system` is an optional grouping label.

## Choose an integration level

| Approach | Application changes | What the reviewer gets |
|---|---|---|
| Manual | None | Launch, instructions, notes and individual results. |
| Runtime controls | A developer-only protocol endpoint | Supported pause/resume, restart and screenshots. |
| Prepared scenarios | Runtime controls plus your own setup hooks | A repeatable scene, document, fixture or other starting state. |

Start with manual review if you already have a runnable build. Add only the
capabilities your application can provide honestly.

## 1. Make a manual review

Save this as `review.json` beside your executable, changing the executable name
and the check to suit your application:

```json
{
  "schema_version": 1,
  "title": "Settings review",
  "games": [
    {
      "id": "my-app",
      "title": "My Application",
      "launch": ["./my-application.exe"],
      "endpoint": "none",
      "build": {"version": "review-1"}
    }
  ],
  "cases": [
    {
      "id": "settings-persist",
      "game": "my-app",
      "title": "Settings survive a restart",
      "kind": "manual",
      "steps": [
        "Open the application and change a setting.",
        "Close its window, reopen it and inspect the setting."
      ],
      "expected": "The setting retains the value you chose."
    }
  ]
}
```

On Linux, use your executable's name, such as `./my-application`. `launch` is an
argument array, not a shell command. Put every argument in its own element; do
not add shell quotes, pipes or command separators.

From the panel checkout, run:

```powershell
py -3 -m recomp_qa_panel --manifest D:\my-project\review.json --work-root D:\qa-work\my-app
```

Or on Linux:

```sh
python3 -m recomp_qa_panel --manifest /path/to/review.json --work-root /tmp/my-app-review
```

The reviewer can launch the application, follow the steps and record results.
Runtime Pause, Resume, Restart and Capture are unavailable without an endpoint.
The application keeps its normal window controls. Close the current application
before reopening it from the panel for a manual restart.

For a runnable example requiring no application build, try
[examples/quickstart.json](examples/quickstart.json). The larger
[examples/manifest.json](examples/manifest.json) demonstrates alternate modes,
manual cases, a separate launcher process and simulated failures.

## 2. Add runtime controls

Your application keeps responsibility for its own state. The panel asks it to
pause, prepare or capture; it does not inject keys, read its memory or automate
the desktop to achieve those operations.

Change the manifest entry to `"endpoint": "review"` and use a gameplay case
(the default `kind`). Implement [PROTOCOL.md](PROTOCOL.md) in a dedicated
developer/review build. Keep the listener out of shipping/player builds.
Build purpose and optimization are separate: a review build can be optimized
while including developer-only hooks.

The panel and controlled process run on the same computer. Endpoint ownership
uses the local process identity; this is not a remote-machine control service.

The lifecycle is:

1. **Launch.** The panel starts your command with session, profile, capture and
   endpoint-file environment variables. A separate launcher must pass them to
   the application process it starts.
2. **Discover.** After Play, the application binds `127.0.0.1` on port `0` and
   atomically writes the actual port, process ID and session token to the
   requested endpoint file. A direct-start application does this when ready
   to accept review commands.
3. **Identify.** The panel sends `hello`. Return the same process/session identity,
   build identity and the capabilities you support.
4. **Prepare and review.** Accept the case's setup request if supported, report
   its progress, and handle controls on the thread that owns application state.
5. **Detach or quit.** A panel disconnect leaves your application running.
   A `quit` request must be acknowledged before ordinary shutdown begins.

Requests and replies are UTF-8 JSON, one object per line, over one TCP connection.
For example, a handshake looks like this; replace the sample process and session
with the actual endpoint identity:

```json
{"id":1,"cmd":"hello","args":{}}
{"id":1,"ok":true,"protocol":1,"engine":"my-app","build":{"version":"review-1"},"pid":1234,"session":"example-session","capabilities":{"run_control":true,"capture":false,"prepare":"in_process","restart":"reprepare"}}
```

There is no application-specific command dialect in the panel. Setup data goes
in `prepare`; the application interprets it. Implement the standard commands
and return errors for unavailable or invalid operations.

### Reuse the shared listener in a C or C++ application

[recomp-diagnostics-core](https://github.com/mstan/recomp-diagnostics-core)
supplies transport, JSON handling, endpoint discovery and optional PNG encoding
behind a small C API. Existing recomp engines use this shared implementation
rather than copying a listener into every title.

Pin the dependency through your project's normal dependency mechanism. For a
developer build, its CMake configuration is:

```cmake
set(MY_APP_BUILD_PURPOSE player CACHE STRING "player or developer")
if(MY_APP_BUILD_PURPOSE STREQUAL "developer")
  set(RECOMP_DIAGNOSTICS_BUILD_PURPOSE developer CACHE STRING "" FORCE)
  set(RECOMP_DIAGNOSTICS_REVIEW ON CACHE BOOL "" FORCE)
else()
  set(RECOMP_DIAGNOSTICS_BUILD_PURPOSE player CACHE STRING "" FORCE)
  set(RECOMP_DIAGNOSTICS_REVIEW OFF CACHE BOOL "" FORCE)
endif()
add_subdirectory(external/recomp-diagnostics-core)
if(MY_APP_BUILD_PURPOSE STREQUAL "developer")
  target_link_libraries(my_application PRIVATE recomp-diagnostics-core::review)
  target_compile_definitions(my_application PRIVATE MY_APP_REVIEW=1)
endif()
```

The dependency rejects enabling review in a player-purpose build. Your shipping
configuration must also omit the review target and application-side callbacks
(guard them with the corresponding `MY_APP_REVIEW` definition).

Fill in `RecompReviewConfig` with callbacks for status, setup, pause, resume,
capture and ordinary shutdown. Create the server after Play with
`recomp_review_create_from_env`, call `recomp_review_poll` on the owner thread,
including while paused or preparing, and destroy it during normal cleanup.
No endpoint environment variable means no listener or review side effects.

Use the pinned [C API](https://github.com/mstan/recomp-diagnostics-core/blob/d68c0783fa2b0c262ef36323b6abb54ce6417211/include/recomp_diagnostics/review_server.h)
and [small runtime example](https://github.com/mstan/recomp-diagnostics-core/blob/d68c0783fa2b0c262ef36323b6abb54ce6417211/examples/review_runtime.cpp)
for exact signatures and callback lifetimes.

### Use another language or application architecture

The protocol does not require the shared C library. A Python, Rust, C#, Java or
other application can implement the same wire contract, or call the C API through
its usual foreign-function interface. The complete
[Python stand-in](tools/fake_runtime.py) demonstrates discovery, requests,
capabilities and separate launcher/runtime processes using only the standard
library. It is a runnable reference, not a production state-management design.

A socket thread should queue state changes to the application's owner thread.
Keep servicing the queue while paused. A paused application that stops accepting
Resume requests cannot be controlled by the panel. For a desktop editor, a
prepared scenario might open a sample document; the frame counter can stay at
zero when the application has no simulation frames.

### A real engine example

The Game Boy engine [gbcllr](https://github.com/mstan/gbcllr) already integrates
the shared listener. Its [developer review guide](https://github.com/mstan/gbcllr/blob/99db1788d2be497bd3183bb007509100b90f239a/docs/STANDARD_REVIEW.md)
explains build purpose, launcher Play, state restoration and restart. Its
[engine callbacks](https://github.com/mstan/gbcllr/blob/99db1788d2be497bd3183bb007509100b90f239a/src/standard_review.hpp)
show the application boundary: pause the machine, restore a requested state,
release input on resume, capture the presented image and request normal shutdown.
Protocol and socket machinery stay in the shared dependency.

## 3. Make scenarios repeatable

Add a `prepare` object to a case, for example:

```json
"prepare": {"state": "D:/qa-scenes/review-build/door-ready.state"}
```

The panel passes this object through unchanged; it does not interpret paths or
expand manifest placeholders inside it. Validate and resolve its contents in your
integration. A state file, scripted route, application fixture or direct setup
hook can all serve the same purpose.

Before acknowledging preparation, publish `preparing`/`pending` or complete
that new request. Never return the previous ready scene after acceptance.
Then report `preparing` until the intended scene is ready and actually
presented. Report `ready` while paused, with an accurate
scene outcome. With Pause on Start off, the panel resumes a successful prepared
scenario automatically. A failed preparation stays paused. Release all scripted
buttons, touch and pointer overrides before reporting live input on Resume.

Use `cold_start` for an intentional fresh start, `restored` for a restored scene
and `failed` for an unsuccessful requested setup. Do not silently show a different
scene when a requested restore fails. Prepared states belong to their build and
inputs; no cross-build save-state compatibility is assumed.

Declare only capabilities you can provide. Capture must show the application's
actual rendered content; a multi-screen application's default image must include
the full presented composition. Choose `reprepare`, `relaunch` or
`relaunch_owner_play` according to how a scenario genuinely resets. Reattachment
must not repeat preparation or unexpectedly resume the application.

## Manifest reference

| Field | Purpose |
|---|---|
| `schema_version` | `1`. |
| `title` | Name of this review bundle. |
| `games[].id`, `title` | Stable application ID and friendly name; keep system names out of the title. |
| `games[].system` | Optional friendly grouping label. A single system has no extra tree level. |
| `games[].launch` | Normal launch argument array. |
| `games[].controllers` | Optional argument array for listing supported input devices. |
| `games[].launch_direct` | Optional argument array for Skip Launcher, using the same profile. |
| `games[].launch_direct_env` | Optional environment entries used only with that direct command; same placeholders as `env`. |
| `games[].cwd` | Working directory, relative to the manifest directory; default `.`. |
| `games[].env` | Additional string-valued environment entries. |
| `games[].endpoint` | `review` (default) or `none` for manual review. |
| `games[].build` | String-valued identity fields, such as version, source commit and build purpose. |
| `games[].seed` | `once` (default) reuses the isolated profile; `reset` creates one per session. |
| `games[].seed_dir` | Optional template directory copied into a newly created profile. |
| `cases[].id`, `game` | Stable case ID and its application ID. |
| `cases[].title`, `steps`, `expected` | The reviewer's task and expected outcome. |
| `cases[].prerequisites` | Optional setup requirements shown with the instructions. |
| `cases[].mode` | Optional variant; the result key becomes `id@mode`. |
| `cases[].kind` | `gameplay` (default), `launcher_only` or `manual`. |
| `cases[].prepare` | Application-defined setup object. |
| `store` | Optional results directory, relative to the manifest; default its own directory. |
| `agent_notes` | Optional notes-file path; default `agent-notes.json` beside the manifest. |

Launch arguments and environment values support `{python}`, `{manifest_dir}`,
`{profile_dir}`, `{session_dir}`, `{capture_dir}` and `{work_root}`. In `launch`,
elements beginning with `./` or `../` resolve relative to the manifest. Use
`{manifest_dir}/...` when explicitly constructing other paths.

The panel supplies an isolated profile directory; your application must actually
use it for saves and settings. Map existing profile/config arguments or environment
variables to `{profile_dir}`, or consume `RECOMP_REVIEW_PROFILE_DIR`. Do not point
review cases at a user's everyday data.

### Optional controller selection

Set `controllers` to a command such as
`["./game", "--review-controllers"]`. Use only trusted manifests. The panel
runs the command when it first displays that game and on **Refresh**. It uses
the game's working directory, environment and launch argument placeholders.
The session, profile and capture paths are temporary discovery folders.
The command should exit after writing one UTF-8 JSON array to stdout.

```json
[{"id":"keyboard","name":"Keyboard"},{"id":"pad-1","name":"Xbox Wireless Controller"}]
```

Supply a unique string ID and a friendly name for each available choice.
Include Keyboard if the game supports it. The panel adds Default and
distinguishes duplicate names. It passes the selected ID in
`RECOMP_REVIEW_CONTROLLER` for both normal and direct launches, including
restarts. Default leaves the variable unset. Resolve the ID in the runtime
and apply it to this review session only. Leave player settings untouched.

### Case identity and launcher choice

Keep case IDs stable when revising instructions so existing results remain
associated with the same checks. Give materially different checks new IDs.
Skip Launcher is a panel-wide preference, snapshotted when a session opens and
retained by its restarts. Selection and subsequent toggle changes do not alter
the running session's launch choice. If there is no direct command, or the case
is launcher-only, the panel states that it is using the normal launcher and
keeps the global preference on.

For recomp-ui launchers providing scripted Play, declare the same executable
for both commands and automate its normal, validated Play handler:

```json
{
  "launch": ["./my-launcher.exe"],
  "launch_direct": ["./my-launcher.exe"],
  "launch_direct_env": {"LNG_SCRIPT": "wait-ready;play"}
}
```

This preserves the launcher's image/BIOS checks and saved settings. It needs no
engine-specific bypass flag. `launch_direct_env` is a generic environment map;
the panel does not interpret this script or know a launcher's command dialect.
Other launchers can expose their own validated startup path in the same way.

## Instructions, feedback and evidence

The author supplies case steps and optional read-only notes:

```json
{
  "schema_version": 1,
  "notes": {
    "settings-persist": "Use a disposable profile for this check.",
    "hud-layout@wide": "Check the outer edges as well as the center."
  }
}
```

Save this as the configured `agent_notes` file. The panel reloads it on focus or
Refresh and displays it with the instructions. Reviewers write in Notes to agent.

Results are append-only JSONL at `<store>/<manifest-stem>.events.jsonl`.
Read the latest **verdict** per `case_id` and `mode`. Notes to agent are recorded
with each verdict and stay with the scenario afterwards; notes written or changed
without a verdict are recorded as a `note` event when the reviewer selects another
scenario or closes the panel. A `note` event does not replace a verdict, and the
latest `verdict` or `note` event holds the scenario's current notes (empty when
the reviewer cleared them). Preserve individual Bug found and Deferred results when reporting the
review. A launch, screenshot or application exit is not a human Pass.

Events include an ID and UTC timestamp, type, case/mode, notes, build identity,
session snapshot and evidence. Capture events hold PNG paths and optional
multi-view paths; `ref` associates evidence with a result. A capture failure
does not undo a saved result.

The panel owns the event log and `<manifest-stem>.drafts.json`; integrations read
them, never rewrite them. Preserve `.recovered-*`, `.corrupt-*` and `.readonly-*`
recovery files until their content has been reviewed. One panel holds the writer
lock; another opens read-only and can take over after it closes.

Runtime data lives under the chosen work root: `sessions/`, `profiles/` and
`captures/`. Console logs rotate at 4 MiB with two backups; screenshots and review
history are retained. Keep manifests, notes and runtime data private when they
contain real feedback; repository examples should use synthetic data.

## Check the integration once

Use a disposable profile and one representative scenario. Open the application
through its normal start path, pressing Play if it has a launcher. Use any
declared preparation, try the supported controls and confirm that a result is
associated with the right case. When capture is supported, check its screenshot
too. Close and reopen the panel to check reattachment when supported, without
changing the running application. Check direct start only if you declare it.

The panel does not run an acceptance suite or decide whether a change works.
The person reviewing the scenario records that answer. Multiple applications or
multiplayer sessions needing independent simultaneous control remain manual
in protocol v1.
