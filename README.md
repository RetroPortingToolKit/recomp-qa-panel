# recomp QA panel

A desktop review checklist that opens the right build, explains what to check,
and keeps each result, note and screenshot together.

Use it when a developer or coding agent has several changes ready for someone
to try. Instead of another list of commands and setup instructions, the reviewer
gets one window with a scenario for each fix or feature.

![A sample review library grouped by system, game and scenario](docs/images/review-overview.png)

*An example review with fictional games and sample data.*

## Why use it?

- **Less setup between checks.** Open a scenario, follow its instructions and,
  where supported, start from a prepared scene instead of finding it again.
- **Clear handoff in both directions.** The developer supplies instructions and
  notes. The reviewer writes back in a separate Notes to agent field.
- **Individual answers.** Pass one fix, report a bug in another and defer a third.
  A single overall verdict never hides unfinished checks.
- **Useful evidence.** Screenshots, notes, build identity and review history stay
  associated with the scenario. Closing the panel preserves drafts and results.
- **One familiar window across projects.** Group reviews by system, game and
  scenario. A single-system review starts directly at the game level.

## A review in a few steps

1. Select a scenario and read its instructions.
2. Double-click it or choose Open launcher, then press Play in the application.
3. Try the change. Use Pause, Resume game and Restart when the build supports them.
4. Write any notes and choose a result. Notes are saved with the result and stay
   in the box; notes left without a result are saved when you select another
   scenario or close the panel.

| Result | Meaning |
|---|---|
| Pass | This check meets its expected result. |
| Bug found | Something needs to be fixed; include what happened. |
| Deferred | This check still needs review. |

**Pause on Start** begins a newly opened or restarted scenario paused.
Pass `--pause-on-start` to start the panel with this option selected.
The reviewer can still change it before opening a scene.
**Skip Launcher** is one global setting for new openings. The running session
keeps its launch choice for Restart, even if you select another scenario or
change the toggle. Both options default off. A launcher-only check or an
application without a direct command uses its launcher and shows that fallback;
the global toggle stays on.

Opening another scenario closes the current game normally and starts the new
one automatically. If the first game is still connecting, the latest request
waits for it. For a manual application or a launcher waiting for Play, close
its window to continue. Selecting a row alone keeps the current game running.

When the game offers a **Controller** list, choose a keyboard or connected
device before opening the scenario. **Default** keeps the game's usual input.
Choose **Refresh** after connecting a controller. Restart keeps the input
selected when that session opened.

**Capture** saves a screenshot of the running application into that scenario's
review history. Recording a result for the running scenario also requests a
screenshot when supported.
Force close asks before terminating the test application. Technical details
and event history are available when needed.

## Start small; add controls later

The panel can launch an application and collect a human review without changing
that application. An optional local protocol adds pause, resume, prepared scenes,
screenshots and restart. Controls follow the build's advertised capabilities.

Although it began with game recompilations, a project does not need a recompiler,
recomp-ui or any particular engine to use it. Desktop applications can use the
same manifest and review protocol.

## Try the demo

Run from this checkout with Python 3.12 or newer and Tkinter. No additional Python
packages are needed. The demo uses a small stand-in application, not a game ROM.

Windows, using a writable work folder on a drive other than C:

```powershell
py -3 -m recomp_qa_panel --manifest examples/quickstart.json --work-root D:\qa-work\demo
```

Linux:

```sh
python3 -m recomp_qa_panel --manifest examples/quickstart.json --work-root /tmp/recomp-qa-demo
```

Open the sample launcher and press Play. The stand-in displays a frame counter
so you can try the review controls. Demo results are stored in the checkout's
ignored `qa-work/quickstart` folder; session files use the work folder above.

The panel runs locally. It uses files for results and loopback TCP for optional
runtime controls, with one application session open at a time. Closing the panel
leaves the application running; reopen the same review to reconnect where supported.

## Integrate your project

Start with [INTEGRATION.md](INTEGRATION.md) for a manual checklist, a controlled
application, or an existing recomp engine. It includes a real engine example,
manifest fields and how to read results back.

The [protocol reference](PROTOCOL.md) defines the application-side contract.
Runtime listeners belong in developer/review builds only; shipping/player builds
can still be reviewed manually. The reviewer decides each result.

## License

Licensed under the [MIT License](LICENSE).
