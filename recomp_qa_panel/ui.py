"""Tk/ttk shell. All Tk access stays on the main thread; game work goes through the Controller."""
import os
import tkinter as tk
from tkinter import messagebox, ttk

from .session import SessionBusy
from .store import StoreReadOnly, utc_now

PUMP_MS = 100       # drain of the controller's result queue (in-memory, no I/O)
DRAFT_MS = 800      # debounce before a typed note is written to the drafts file
VERDICTS = ("Pass", "Bug found", "Deferred", "Note")
VERDICT_COLORS = {"Pass": ("#c6ebcf", "#164a2c", "#b2dfbd"),
                  "Bug found": ("#f5c6c9", "#6b1f28", "#ecadb4"),
                  "Deferred": ("#c9def6", "#183e68", "#b4ceed"),
                  "Note": ("#e4e6e9", "#30343a", "#d3d6da")}


class App:
    def __init__(self, root, manifest, work_root, store, notes, controller, message=""):
        self.root, self.m, self.work_root = root, manifest, work_root
        self.store, self.notes, self.ctl = store, notes, controller
        self.selected = self._pending_case = self._draft_job = None
        self._loading = False
        self._last_session_text = None
        root.title(f"QA panel - {manifest.title}")
        root.geometry("1180x780")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<FocusIn>", self._on_focus)
        self._build()
        self._fill_tree()
        self._show(manifest.cases[0].key)
        self.tree.selection_set(manifest.cases[0].key)
        self._refresh_store_bar()
        self.status(message)
        self._pump_job = root.after(PUMP_MS, self._pump)

    # -- layout ------------------------------------------------------------
    def _text(self, parent, height, readonly=False):
        t = tk.Text(parent, height=height, wrap="word", relief="solid", borderwidth=1, padx=4, pady=3)
        t.pack(fill="both", expand=True)
        if readonly:
            t.configure(state="disabled", background=self.root.cget("background"))
        return t

    def _set_text(self, widget, text):
        state = widget.cget("state")
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state=state)

    def _build(self):
        self.status_var = tk.StringVar()
        ttk.Label(self.root, textvariable=self.status_var, anchor="w", padding=(6, 2)).pack(side="bottom", fill="x")
        opening = ttk.Frame(self.root, padding=(6, 6, 6, 0))
        opening.pack(fill="x")
        self.pause_on_open = tk.BooleanVar(value=True)
        ttk.Checkbutton(opening, text="Pause when opened", variable=self.pause_on_open).pack(side="left")
        ttk.Label(opening, text="Applies to new openings and restarts.").pack(side="left", padx=(12, 0))
        pw = ttk.Panedwindow(self.root, orient="horizontal")
        pw.pack(fill="both", expand=True)
        left = ttk.Frame(pw, padding=(6, 6, 0, 6))
        pw.add(left, weight=1)
        self.tree = ttk.Treeview(left, columns=("verdict",), selectmode="browse")
        self.tree.heading("#0", text="Case")
        self.tree.heading("verdict", text="Latest verdict")
        self.tree.column("verdict", width=100, stretch=False)
        self.tree.tag_configure("loaded", font=("TkDefaultFont", 9, "bold"))
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double_click)

        right = ttk.Frame(pw, padding=6)
        pw.add(right, weight=3)
        self.game_section = ttk.LabelFrame(right, text="Game", padding=8)
        self.game_section.pack(fill="both", expand=True)
        self.case_section = ttk.LabelFrame(self.game_section, text="Check", padding=8)
        self.case_section.pack(fill="both", expand=True)
        right = self.case_section
        sess = ttk.LabelFrame(right, text="Test game (loaded case)", padding=6)
        sess.pack(fill="x")
        self.sess_var = tk.StringVar()
        ttk.Label(sess, textvariable=self.sess_var, justify="left", wraplength=820).pack(anchor="w")
        row = ttk.Frame(sess)
        row.pack(fill="x", pady=(6, 0))
        self.session_tools = ttk.Frame(right)
        self.btn = {}
        for key, text, cmd in (("open", "Open launcher", self.open_launcher), ("resume", "Resume game", self.ctl.resume),
                               ("pause", "Pause", self.ctl.pause), ("restart", "Restart scenario", self.restart),
                               ("capture", "Capture", self.capture), ("close", "Close test game", self.ctl.close_game),
                               ("force", "Force close...", self.force_close), ("goto", "Show loaded case", self.goto_loaded)):
            parent = self.session_tools if key in ("close", "force", "goto") else row
            self.btn[key] = ttk.Button(parent, text=text, command=cmd)
            if key not in ("close", "force", "goto"):
                self.btn[key].pack(side="left", padx=(0, 4))

        vrow = ttk.Frame(right)
        vrow.pack(fill="x", pady=(6, 2))
        self.verdict_btns = []
        for verdict in VERDICTS:
            background, foreground, active = VERDICT_COLORS[verdict]
            self.verdict_btns.append(tk.Button(vrow, text=verdict, background=background,
                foreground=foreground, activebackground=active, activeforeground=foreground,
                disabledforeground="#6b7076", padx=12, pady=4, relief="raised", borderwidth=1,
                command=lambda v=verdict: self.record_verdict(v)))
        for b in self.verdict_btns:
            b.pack(side="left", padx=(0, 4))
        ttk.Label(right, text="Notes to agent (yours; saved with the verdict)").pack(anchor="w", pady=(4, 0))
        self.owner_text = self._text(right, 5)
        self.owner_text.bind("<<Modified>>", self._on_owner_modified)
        hdr = ttk.Frame(right)
        hdr.pack(fill="x", pady=(8, 0))
        ttk.Label(hdr, text="Instructions and notes from the agent (read-only)").pack(side="left")
        ttk.Button(hdr, text="Refresh", command=self.refresh_notes).pack(side="right")
        self.case_text = self._text(right, 12, readonly=True)
        self.agent_text = self.case_text  # one shared read-only surface
        ttk.Label(right, text="History").pack(anchor="w")
        self.hist = ttk.Treeview(right, columns=("time", "type", "verdict", "detail"), show="headings", height=7)
        for col, width in (("time", 150), ("type", 70), ("verdict", 80), ("detail", 520)):
            self.hist.heading(col, text=col.capitalize())
            self.hist.column(col, width=width, stretch=col == "detail")
        self.hist.pack(fill="both", expand=True)
        tools = self.session_tools
        tools.pack(fill="x", pady=(6, 0))
        for key in ("close", "force", "goto"):
            self.btn[key].pack(in_=tools, side="left", padx=(0, 4))
        bar = ttk.Frame(right)
        bar.pack(fill="x", pady=(6, 0))
        self.store_var = tk.StringVar()
        ttk.Label(bar, textvariable=self.store_var, wraplength=700).pack(side="left")
        self.takeover_btn = ttk.Button(bar, text="Take over", command=self.take_over)
        self.reload_btn = ttk.Button(bar, text="Reload store", command=self.reload_store)

    def _fill_tree(self):
        self.tree.delete(*self.tree.get_children())
        for gid, game in self.m.games.items():
            cases = [c for c in self.m.cases if c.game == gid]
            if cases:
                self.tree.insert("", "end", iid="game:" + gid, text=game.title, open=True)
            for c in cases:
                self.tree.insert("game:" + gid, "end", iid=c.key, text=c.label,
                                 values=(self.store.latest_verdict(c.key) or "-",))

    # -- selection / detail ------------------------------------------------
    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if sel and not sel[0].startswith("game:") and sel[0] != self.selected:
            if not self.save_draft():
                self.tree.selection_set(self.selected)
                return
            self._show(sel[0])

    def _on_double_click(self, event):
        key = self.tree.identify_row(event.y)
        if key and not key.startswith("game:"):
            self.tree.selection_set(key)
            self._on_select()
            if self.selected == key:      # keep unsaved notes if selection was refused
                self.open_launcher()
            return "break"

    def _show(self, key):
        self.selected = key
        case = self.m.case(key)
        game = self.m.games[case.game]
        self.game_section.configure(text=game.title)
        self.case_section.configure(text=case.label)
        self._render_agent_notes()
        self._loading = True
        self.owner_text.configure(state="normal")
        self._set_text(self.owner_text, self.store.drafts.get(key, ""))
        self.owner_text.edit_modified(False)
        self._loading = False
        self._render_history()
        self._refresh_session(force=True)

    def _render_agent_notes(self):
        case = self.m.case(self.selected)
        game = self.m.games[case.game]
        lines = []
        if case.prerequisites:
            lines += ["", "Prerequisites:"] + [f"  - {p}" for p in case.prerequisites]
        lines += ["", "Steps:"] + [f"  {i}. {s}" for i, s in enumerate(case.steps, 1)]
        lines += ["", "Expected:", f"  {case.expected}"]
        if case.kind == "manual" or game.endpoint == "none":
            lines += ["", "Manual control: this build has no review endpoint. Open the launcher, press Play and "
                          "follow the steps yourself. The panel cannot pause, prepare or capture this game."]
        elif case.kind == "launcher_only":
            lines += ["", "Launcher-only: check the launcher itself. No scene is prepared."]
        additional = self.notes.for_case(case)
        if additional:
            lines += ["", additional]
        self._set_text(self.case_text, "\n".join(lines).strip())
        if self.notes.error:
            self.status(self.notes.error)

    def _render_history(self):
        self.hist.delete(*self.hist.get_children())
        for e in reversed(self.store.history(self.selected)):
            ev = e.get("evidence") or {}
            detail = (e.get("notes_to_agent") or "").replace("\n", " ")
            extra = ", ".join(f"{k}={v}" for k, v in ev.items())
            detail = " | ".join(x for x in (detail, extra) if x)
            if e.get("saved_to"):
                detail = f"[saved to {e['saved_to']}] " + detail
            self.hist.insert("", "end", values=(e.get("ts", "")[:19].replace("T", " "), e.get("type"),
                                                e.get("verdict") or "", detail))

    def _update_tree_row(self, key):
        if self.tree.exists(key):
            self.tree.set(key, "verdict", self.store.latest_verdict(key) or "-")

    # -- notes ----------------------------------------------------------------
    def _on_owner_modified(self, _event=None):
        if self._loading or not self.owner_text.edit_modified():
            return
        self.owner_text.edit_modified(False)
        if self._draft_job:
            self.root.after_cancel(self._draft_job)
        self._draft_job = self.root.after(DRAFT_MS, self.save_draft)

    def save_draft(self):
        self._draft_job = None
        if self.selected:
            try:
                self.store.set_draft(self.selected, self.owner_text.get("1.0", "end-1c"))
                if self.store.recovery_path and not self.store.writable:
                    self.status(f"This window's notes are preserved in {self.store.recovery_path}.")
            except OSError as e:
                self.status(f"Draft not saved: {e}")
                return False
        return True

    def refresh_notes(self):
        self.notes.maybe_reload()
        self._render_agent_notes()

    def _on_focus(self, _event=None):
        if self.notes.maybe_reload():
            self._render_agent_notes()

    # -- store ----------------------------------------------------------------
    def _refresh_store_bar(self):
        self.takeover_btn.pack_forget()
        self.reload_btn.pack_forget()
        if not self.store.writable:
            h = self.store.holder()
            self.store_var.set(f"Read-only: another panel (pid {h.get('pid', '?')}, since {h.get('since', '?')}) "
                               "is recording results.")
            self.takeover_btn.pack(side="right")
        elif self.store.conflict:
            self.store_var.set(f"The results file changed outside this panel; new events go to "
                               f"{self.store.conflict}. Reload store to continue in the main file.")
            self.reload_btn.pack(side="right")
        else:
            self.store_var.set(f"Results: {self.store.events_path}")
        for b in self.verdict_btns:
            b.configure(state="normal" if self.store.writable else "disabled")
        if self.store.corrupt:
            self.status(f"{len(self.store.corrupt)} unreadable line(s) in the results file were kept as-is.")
        if self.store.draft_notice:
            self.status(self.store.draft_notice)

    def take_over(self):
        if not self.save_draft():
            return
        if self.store.take_over():
            self.store.reload()
            self._after_store_change()
            self.status("This panel now records results.")
        else:
            h = self.store.holder()
            messagebox.showinfo("Take over", f"The other panel (pid {h.get('pid', '?')}) is still open. "
                                             "Close it, then press Take over again.", parent=self.root)

    def reload_store(self):
        if not self.save_draft():
            return
        self.store.reload()
        self._after_store_change()

    def _after_store_change(self):
        self._fill_tree()
        if self.tree.exists(self.selected):
            self.tree.selection_set(self.selected)
        self._show(self.selected)
        self._refresh_store_bar()

    def _append(self, case_key, type, **kw):
        case = self.m.case(case_key)
        try:
            ev = self.store.append(case.id, type, mode=case.mode, build=self.m.games[case.game].build, **kw)
        except (StoreReadOnly, OSError) as e:
            messagebox.showerror("Not saved", str(e), parent=self.root)
            return None
        if self.store.conflict:
            self._refresh_store_bar()
        if case_key == self.selected:
            self._render_history()
        self._update_tree_row(case_key)
        return ev

    def record_verdict(self, verdict):
        key = self.selected
        loaded = self.ctl.state and self.ctl.state["case_key"] == key
        ev = self._append(key, "note" if verdict == "Note" else "verdict", verdict=verdict,
                          notes_to_agent=self.owner_text.get("1.0", "end-1c").strip(),
                          session=self.ctl.snapshot() if loaded else None)
        if not ev:
            return
        self._loading = True
        self._set_text(self.owner_text, "")
        self.owner_text.edit_modified(False)
        self._loading = False
        msg = f"Saved {verdict} for {self.m.case(key).label}."
        try:
            self.store.set_draft(key, "")
        except OSError as error:
            msg += f" Verdict is saved; earlier draft could not be cleared: {error}."
        if loaded and self.ctl.can("capture"):
            self.ctl.capture(self._capture_path(), ref=ev["id"])
            msg += " Capture requested."
        self.status(msg + (f" (written to {ev['saved_to']})" if ev.get("saved_to") else ""))

    # -- game controls -------------------------------------------------------
    def _capture_path(self):
        s = self.ctl.state
        stamp = utc_now().replace(":", "").replace("-", "").replace(".", "")
        return os.path.join(self.work_root, "captures", s["session_id"], f"{s['case_key']}-{stamp}.png")

    def capture(self):
        self.ctl.capture(self._capture_path())

    def open_launcher(self):
        case = self.m.case(self.selected)
        if self.ctl.busy():
            loaded = self.m.case(self.ctl.state["case_key"]).label
            if self.ctl.can("close"):
                if messagebox.askyesno("Close test game?", f"A test game is open for '{loaded}'. Close it "
                                       f"gracefully, then open the launcher for '{case.label}'?", parent=self.root):
                    self._pending_case = case.key
                    self.ctl.close_game()
                    self.status(f"Waiting for '{loaded}' to exit...")
            else:
                messagebox.showinfo("Test game still open", f"The test game for '{loaded}' is still open "
                                    f"({self.ctl.state['phase']}). Close its window yourself or use Force "
                                    "close, then press Open launcher again.", parent=self.root)
            return
        try:
            self.ctl.open_launcher(case, pause_on_open=self.pause_on_open.get())
        except SessionBusy as e:
            self.status(str(e))
            return
        self._mark_loaded()
        self.status(f"Opening the launcher for '{case.label}'.")

    def restart(self):
        caps = self.ctl.state.get("caps") or {}
        if caps.get("restart") == "relaunch_owner_play":
            self.status("The game will close and relaunch; press Play in the launcher again.")
        self.ctl.restart(pause_on_open=self.pause_on_open.get())

    def force_close(self):
        s = self.ctl.state
        pids = ", ".join(str(p) for p in {s.get("runtime_pid"), s.get("launcher_pid")} if p)
        if messagebox.askyesno("Force close", f"Terminate the test game process ({pids})? Unsaved game "
                               "state is lost. Use this only if Close test game does not work.",
                               icon="warning", parent=self.root):
            self.ctl.force_close()

    def goto_loaded(self):
        if self.ctl.state and self.tree.exists(self.ctl.state["case_key"]):
            self.tree.selection_set(self.ctl.state["case_key"])
            self.tree.see(self.ctl.state["case_key"])

    def _mark_loaded(self):
        key = self.ctl.state["case_key"] if self.ctl.state else None
        for c in self.m.cases:
            self.tree.item(c.key, tags=("loaded",) if c.key == key else ())

    # -- worker results ---------------------------------------------------------
    def _pump(self):
        for kind, p in self.ctl.drain():
            key = self.ctl.state["case_key"]
            if kind == "result":
                self._on_result(key, p)
            elif kind == "exited" and self.store.writable:
                self._append(key, "session", session=self.ctl.snapshot(),
                             evidence={"event": "gone" if p.get("gone") else "exited", **p})
            elif kind == "attached" and self.store.writable:
                self._append(key, "session", session=self.ctl.snapshot(),
                             evidence={"event": "reattached" if p["reattached"] else "connected",
                                       "runtime_pid": p["runtime_pid"]})
        if self._pending_case and not self.ctl.busy():
            self.tree.selection_set(self._pending_case)
            self._pending_case = None
            self.open_launcher()
        self._refresh_session()
        self._pump_job = self.root.after(PUMP_MS, self._pump)

    def _on_result(self, key, p):
        cmd = p["cmd"]
        if cmd == "capture":
            ev = {"capture": p["path"], "captures": p.get("captures", {})} if p["ok"] else {"capture_error": p.get("error"), "capture_path": p.get("path")}
            if self.store.writable:
                self._append(key, "evidence", session=self.ctl.snapshot(), evidence=ev, ref=p.get("ref"))
        if cmd == "launch" and p["ok"] and self.store.writable:
            self._append(key, "session", session=self.ctl.snapshot(),
                         evidence={"event": "relaunched" if p.get("relaunch") else "launched",
                                   "launcher_pid": p.get("launcher_pid")})
        names = {"launch": "Launch", "capture": "Capture", "resume": "Resume", "pause": "Pause",
                 "restart": "Restart", "quit": "Close test game", "force_close": "Force close"}
        self.status(f"{names.get(cmd, cmd)}: " + ("done" + (f" ({p['path']})" if cmd == "capture" else "")
                                                   if p["ok"] else f"failed - {p.get('error')}"))

    def _hint(self, s):
        if s["manual"]:
            return "Manual control: use the game window yourself; the panel cannot pause or capture this game."
        scene = s.get("scene")
        if s["phase"] == "preparing":
            return "Preparing the scene..."
        if s["phase"] == "ready":
            return {"cold_start": "The saved scene could not be restored; the game cold-started. "
                                  "Reach the scene by hand, then Resume game.",
                    "failed": "Preparation failed; reach the scene by hand."}.get(scene, "Scene ready: press Resume game.")
        return s.get("detail") or ""

    def _refresh_session(self, force=False):
        s = self.ctl.state
        if not s:
            text = "No test game open. Select a case and press Open launcher."
        else:
            case = self.m.case(s["case_key"])
            bits = [f"Loaded: {case.label if case else s['case_key']}", f"Phase: {s['phase']}"]
            for k in ("frame", "scene", "input"):
                if s.get(k) is not None:
                    bits.append(f"{k} {s[k]}")
            caps = s.get("caps")
            if caps:
                ctl = [n for n in ("run_control", "capture") if caps[n]] + [f"restart={caps['restart']}"]
                bits.append("game declares: " + ", ".join(ctl))
            hint, detail = self._hint(s), s.get("detail") or ""
            text = "   |   ".join(bits) + "\n" + hint + (f"\n{detail}" if detail and detail != hint else "")
        if text == self._last_session_text and not force:
            return
        self._last_session_text = text
        self.sess_var.set(text)
        self.btn["open"].state(["!disabled"] if self.selected else ["disabled"])
        self.btn["goto"].state(["!disabled"] if s else ["disabled"])
        for key in ("resume", "pause", "restart", "capture", "close", "force"):
            self.btn[key].state(["!disabled"] if self.ctl.can(key) else ["disabled"])
        self._mark_loaded()

    def status(self, msg):
        self.status_var.set(msg or "")

    def on_close(self):
        """Save drafts, detach, leave any test game running."""
        if not self.save_draft():
            # Keep the window/text available when storage is unavailable.
            return
        if self._pump_job:
            self.root.after_cancel(self._pump_job)
            self._pump_job = None
        if self._draft_job:
            self.root.after_cancel(self._draft_job)
        self.ctl.detach()
        self.store.close()
        self.root.destroy()
