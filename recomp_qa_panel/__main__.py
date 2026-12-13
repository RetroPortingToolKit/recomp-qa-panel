"""python -m recomp_qa_panel --manifest <path> --work-root <dir>"""
import argparse
import os
import sys

from .manifest import ManifestError, check_work_root, load_manifest
from .notes import AgentNotes
from .session import Controller
from .store import Store


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m recomp_qa_panel",
                                 description="Native QA review panel for recomp game builds.")
    ap.add_argument("--manifest", required=True, help="review manifest (JSON, schema_version 1)")
    ap.add_argument("--work-root", required=True, help="runtime profiles, logs, captures (not on C:)")
    ap.add_argument("--pause-on-start", action="store_true",
                    help="Open with Pause on Start selected. The reviewer can still change it.")
    ap.add_argument("--exit-after-ready", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    try:
        manifest = load_manifest(a.manifest)
        work_root = check_work_root(a.work_root)
    except ManifestError as e:
        print(f"recomp_qa_panel: {e}", file=sys.stderr)
        return 2

    import tkinter as tk
    from .ui import App

    store = Store(manifest.events_file, manifest.drafts_file).open()
    controller = Controller(manifest, work_root)
    key = controller.reattach()
    message = f"Re-attaching to the test game for {key}." if key else ""
    root = tk.Tk()
    app = App(root, manifest, work_root, store, AgentNotes(manifest.agent_notes_file), controller, message,
              pause_on_start=a.pause_on_start)
    if a.exit_after_ready or os.environ.get("RECOMP_QA_PANEL_EXIT_AFTER_READY") == "1":
        root.after_idle(app.on_close)       # developer check: main loop starts, then closes cleanly
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
