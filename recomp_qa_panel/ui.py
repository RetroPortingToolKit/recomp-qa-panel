"""Tk/ttk shell. All Tk access stays on the main thread; game work goes through the Controller."""
import os
import queue
import threading
import tkinter as tk
from tkinter import font, messagebox, ttk

from .controllers import list_controllers
from .session import SessionBusy, launch_choice
from .store import StoreReadOnly, utc_now
from .widgets import PillButton, ToggleButton

PUMP_MS = 100       # drain of the controller's result queue (in-memory, no I/O)
DRAFT_MS = 800      # debounce before a typed note is written to the drafts file
VERDICTS = ("Pass", "Bug found", "Deferred")
VERDICT_COLORS = {"Pass": ("#c6ebcf", "#164a2c", "#b2dfbd"),
                  "Bug found": ("#f5c6c9", "#6b1f28", "#ecadb4"),
                  "Deferred": ("#c9def6", "#183e68", "#b4ceed")}


class App:
    def __init__(self, root, manifest, work_root, store, notes, controller, message="", *, pause_on_start=False):
        self.root, self.m, self.work_root = root, manifest, work_root
        self.store, self.notes, self.ctl = store, notes, controller
        self.selected = self._pending_open = self._draft_job = None
        self._close_requested = False
        self._controller_choices = {}
        self._controller_selection = {}
        self._controller_busy = set()
        self._controller_results = queue.SimpleQueue()
        self._loading = False
        self._last_session_text = None
        self._last_controls = None
        root.title(f"QA panel - {manifest.title}")
        root.geometry("1240x880")
        root.minsize(1060, 720)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<FocusIn>", self._on_focus)
        self._build(pause_on_start)
        self._fill_tree()
        self._show(manifest.cases[0].key)
        self.tree.selection_set(manifest.cases[0].key)
        self._refresh_store_bar()
        self.status(message)
        self._pump_job = root.after(PUMP_MS, self._pump)

    # -- layout ------------------------------------------------------------
    def _text(self, parent, height, readonly=False):
        frame = tk.Frame(parent, background="#dce3ee", padx=1, pady=1)
        frame.pack(fill="both", expand=readonly)
        t = tk.Text(frame, height=height, wrap="word", relief="flat", borderwidth=0,
                    font=(self.font_family, 12), background="#f7f9fc" if readonly else "#ffffff",
                    foreground="#25282e", insertbackground="#25282e", padx=12, pady=10,
                    spacing1=3, spacing3=3, highlightthickness=1,
                    highlightbackground="#f7f9fc" if readonly else "#ffffff",
                    highlightcolor="#8caef7", selectbackground="#dce8ff")
        t.tag_configure("section", font=(self.font_family, 12, "bold"), foreground="#25282e",
                        spacing1=8, spacing3=4)
        if readonly:
            scroll = ttk.Scrollbar(frame, orient="vertical", command=t.yview)
            scroll.pack(side="right", fill="y")
            t.configure(yscrollcommand=scroll.set, state="disabled")
        t.pack(side="left", fill="both", expand=True)
        return t

    def _set_text(self, widget, text):
        state = widget.cget("state")
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state=state)

    def _button(self, parent, text, command, primary=False, small=False):
        return PillButton(parent, text=text, command=command,
                          background="#233d67" if primary else "#edf1f7",
                          foreground="#ffffff" if primary else "#3d506e",
                          activebackground="#31558b" if primary else "#dee6f1",
                          height=30 if small else 38, size=9 if small else 10, radius=10)

    def _build(self, pause_on_start):
        self.font_family = font.nametofont("TkDefaultFont").actual("family")
        self.root.configure(background="#f1f4f9")
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Review.TPanedwindow", background="#f1f4f9")
        style.configure("Review.Treeview", font=(self.font_family, 12), rowheight=36,
                        background="#ffffff", fieldbackground="#ffffff", foreground="#25282e",
                        borderwidth=0, relief="flat", indent=18)
        style.configure("Review.Treeview.Heading", font=(self.font_family, 10, "bold"),
                        background="#f7f9fc", foreground="#505965", padding=(8, 10), relief="flat")
        style.map("Review.Treeview", background=[("selected", "#e5edfc")],
                  foreground=[("selected", "#20242a")])
        style.map("Review.Treeview.Heading", background=[("active", "#edf1f7")])
        style.configure("Vertical.TScrollbar", arrowsize=12, width=12, troughcolor="#f7f9fc",
                        background="#d6dfea", borderwidth=0)
        opening = tk.Frame(self.root, background="#17263e", padx=24, pady=18)
        opening.pack(fill="x")
        title = tk.Frame(opening, background="#17263e")
        title.pack(side="left")
        tk.Label(title, text="QA Review", font=(self.font_family, 20, "bold"),
                 background="#17263e", foreground="#ffffff").pack(anchor="w")
        tk.Label(title, text=self.m.title, font=(self.font_family, 10),
                 background="#17263e", foreground="#aebdd3").pack(anchor="w", pady=(2, 0))
        options = tk.Frame(opening, background="#17263e")
        options.pack(side="right")
        self.pause_on_open = tk.BooleanVar(value=pause_on_start)
        self.skip_launcher = tk.BooleanVar(value=False)
        self.pause_toggle = ToggleButton(options, text="Pause on Start", variable=self.pause_on_open)
        self.pause_toggle.pack(side="left", padx=(0, 10))
        self.skip_checkbox = ToggleButton(options, text="Skip Launcher", variable=self.skip_launcher,
                                         command=lambda: self._refresh_session(force=True))
        self.skip_checkbox.pack(side="left")

        self.status_var = tk.StringVar()
        tk.Label(self.root, textvariable=self.status_var, anchor="w", font=(self.font_family, 9),
                 background="#f1f4f9", foreground="#61728c", padx=24, pady=7).pack(side="bottom", fill="x")
        pw = ttk.Panedwindow(self.root, orient="horizontal", style="Review.TPanedwindow")
        pw.pack(fill="both", expand=True, padx=20, pady=(18, 0))
        left = tk.Frame(pw, background="#ffffff", highlightthickness=1, highlightbackground="#dfe5ef")
        pw.add(left, weight=1)
        sidebar_header = tk.Frame(left, background="#ffffff", padx=16, pady=14)
        sidebar_header.pack(fill="x")
        tk.Label(sidebar_header, text="Scenarios", font=(self.font_family, 12, "bold"),
                 background="#ffffff", foreground="#263c5c").pack(anchor="w")
        tk.Label(sidebar_header, text="Select a check to review", font=(self.font_family, 10),
                 background="#ffffff", foreground="#5b6470").pack(anchor="w", pady=(3, 0))
        self.controller_row = tk.Frame(left, background="#ffffff", padx=14, pady=12)
        heading = tk.Frame(self.controller_row, background="#ffffff")
        heading.pack(fill="x")
        tk.Label(heading, text="Controller", font=(self.font_family, 11, "bold"),
                 background="#ffffff", foreground="#263c5c").pack(side="left")
        self.refresh_devices = self._button(heading, "Refresh", self._refresh_controllers, small=True)
        self.refresh_devices.pack(side="right")
        self.devices = ttk.Combobox(self.controller_row, state="readonly", width=20, font=(self.font_family, 11))
        self.devices.pack(fill="x", pady=(6, 0))
        self.devices.bind("<<ComboboxSelected>>", self._choose_controller)
        self.tree_frame = tree_frame = tk.Frame(left, background="#ffffff")
        tree_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_frame, columns=("verdict",), selectmode="browse", style="Review.Treeview")
        self.tree.heading("#0", text="LIBRARY", anchor="w")
        self.tree.heading("verdict", text="RESULT")
        self.tree.column("#0", width=250, minwidth=180)
        self.tree.column("verdict", width=85, stretch=False, anchor="center")
        self.tree.tag_configure("loaded", font=(self.font_family, 12, "bold"))
        self.tree.tag_configure("game", font=(self.font_family, 12, "bold"), foreground="#25282e")
        self.tree.tag_configure("system", font=(self.font_family, 10, "bold"), foreground="#555e6b")
        self.tree.pack(side="left", fill="both", expand=True)
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        tree_scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double_click)

        right = tk.Frame(pw, background="#f1f4f9", padx=12)
        pw.add(right, weight=3)
        self.game_section = tk.Frame(right, background="#ffffff", highlightthickness=1,
                                     highlightbackground="#dfe5ef")
        self.game_section.pack(fill="both", expand=True)
        game_header = tk.Frame(self.game_section, background="#ffffff", padx=22, pady=14)
        game_header.pack(fill="x")
        self.system_var, self.game_title, self.case_title = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.system_label = tk.Label(game_header, textvariable=self.system_var, font=(self.font_family, 10, "bold"),
                                     background="#ffffff", foreground="#555e6b")
        self.system_label.pack(anchor="w")
        self.game_title_label = tk.Label(game_header, textvariable=self.game_title,
                 font=(self.font_family, 20, "bold"), background="#ffffff", foreground="#1b2e4b")
        self.game_title_label.pack(anchor="w", pady=(2, 0))
        tk.Frame(self.game_section, background="#e8edf4", height=1).pack(fill="x")
        self.case_section = tk.Frame(self.game_section, background="#ffffff", padx=22, pady=12)
        self.case_section.pack(fill="both", expand=True)
        right = self.case_section
        tk.Label(right, textvariable=self.case_title, font=(self.font_family, 13, "bold"),
                 background="#ffffff", foreground="#2a3e5d").pack(anchor="w", pady=(0, 8))
        sess = tk.Frame(right, background="#ffffff")
        sess.pack(fill="x")
        self.sess_var = tk.StringVar()
        tk.Label(sess, textvariable=self.sess_var, font=(self.font_family, 11), wraplength=460,
                 background="#f0f4fa", foreground="#454e5b", padx=10, pady=6,
                 justify="left").pack(side="left", anchor="w")
        self._button(sess, "Details", self._toggle_details, small=True).pack(side="right")
        self.details_var = tk.StringVar()
        self.session_details = tk.Frame(right, background="#f7f9fc", padx=10, pady=8)
        tk.Label(self.session_details, textvariable=self.details_var, wraplength=650, justify="left",
                 font=(self.font_family, 9), background="#f7f9fc", foreground="#61728c").pack(anchor="w")
        row = self.runtime_row = tk.Frame(right, background="#ffffff")
        row.pack(fill="x", pady=(10, 0))
        self.session_tools = tk.Frame(right, background="#ffffff")
        self.btn = {}
        for key, text, cmd in (("open", "Open launcher", self.open_launcher), ("resume", "Resume game", self.ctl.resume),
                               ("pause", "Pause", self.ctl.pause), ("restart", "Restart", self.restart),
                               ("capture", "Capture", self.capture), ("force", "Force close", self.force_close)):
            self.btn[key] = self._button(row, text, cmd, primary=key == "open")
            self.btn[key].pack(side="left", padx=(0, 4))

        vrow = tk.Frame(right, background="#ffffff")
        vrow.pack(fill="x", pady=(4, 0))
        self.verdict_btns = []
        for verdict in VERDICTS:
            background, foreground, active = VERDICT_COLORS[verdict]
            self.verdict_btns.append(PillButton(vrow, text=verdict, background=background,
                foreground=foreground, activebackground=active,
                command=lambda v=verdict: self.record_verdict(v)))
        for b in self.verdict_btns:
            b.pack(side="left", padx=(0, 4))
        tk.Label(right, text="Notes to agent", font=(self.font_family, 11, "bold"),
                 background="#ffffff", foreground="#343b46").pack(anchor="w", pady=(10, 5))
        self.owner_text = self._text(right, 3)
        self.owner_text.bind("<<Modified>>", self._on_owner_modified)
        hdr = tk.Frame(right, background="#ffffff")
        hdr.pack(fill="x", pady=(8, 4))
        tk.Label(hdr, text="Instructions and agent notes", font=(self.font_family, 11, "bold"),
                 background="#ffffff", foreground="#343b46").pack(side="left")
        self._button(hdr, "Refresh", self.refresh_notes, small=True).pack(side="right")
        self.case_text = self._text(right, 5, readonly=True)
        self.agent_text = self.case_text
        self.history_frame = tk.Frame(right, background="#ffffff")
        self.hist = ttk.Treeview(self.history_frame, columns=("time", "type", "verdict", "detail"),
                                 show="headings", height=4, style="Review.Treeview")
        for col, width in (("time", 150), ("type", 70), ("verdict", 80), ("detail", 520)):
            self.hist.heading(col, text=col.capitalize())
            self.hist.column(col, width=width, stretch=col == "detail")
        self.hist.pack(fill="both", expand=True)
        tools = self.session_tools
        tools.pack(fill="x", pady=(8, 0))
        self._button(tools, "History", self._toggle_history, small=True).pack(side="right")
        bar = tk.Frame(right, background="#ffffff")
        bar.pack(fill="x", pady=(4, 0))
        self.store_var = tk.StringVar()
        tk.Label(bar, textvariable=self.store_var, wraplength=650, font=(self.font_family, 9),
                 background="#ffffff", foreground="#8290a4").pack(side="left")
        self.takeover_btn = self._button(bar, "Take over", self.take_over, small=True)
        self.reload_btn = self._button(bar, "Reload store", self.reload_store, small=True)

    def _fill_tree(self):
        self.tree.delete(*self.tree.get_children())
        systems = {game.system or "Other" for gid, game in self.m.games.items()
                   if any(case.game == gid for case in self.m.cases)}
        groups = {}
        for gid, game in self.m.games.items():
            cases = [c for c in self.m.cases if c.game == gid]
            if cases:
                parent = ""
                if len(systems) > 1:
                    system = game.system or "Other"
                    if system not in groups:
                        groups[system] = "system:" + str(len(groups))
                        self.tree.insert("", "end", iid=groups[system], text=system, open=True, tags=("system",))
                    parent = groups[system]
                self.tree.insert(parent, "end", iid="game:" + gid, text=game.title, open=True, tags=("game",))
            for c in cases:
                self.tree.insert("game:" + gid, "end", iid=c.key, text=c.label,
                                 values=(self.store.latest_verdict(c.key) or "-",))

    def _toggle_details(self):
        if self.session_details.winfo_manager():
            self.session_details.pack_forget()
        else:
            self.session_details.pack(before=self.runtime_row, fill="x")

    def _toggle_history(self):
        if self.history_frame.winfo_manager():
            self.history_frame.pack_forget()
        else:
            self.history_frame.pack(before=self.session_tools, fill="both", expand=True, pady=(8, 0))

    # -- selection / detail ------------------------------------------------
    def _on_select(self, _event=None):
        sel = self.tree.selection()
        key = sel[0] if sel else None
        if key and key.startswith("game:"):
            gid = key[5:]
            current = self.m.case(self.selected)
            key = current.key if current and current.game == gid else next(
                (case.key for case in self.m.cases if case.game == gid), None)
        if key and self.m.case(key) and key != self.selected:
            if not self.record_notes():
                self.tree.selection_set(self.selected)
                return
            self._show(key)

    def _on_double_click(self, event):
        key = self.tree.identify_row(event.y)
        if key and self.m.case(key):
            self.tree.selection_set(key)
            self._on_select()
            if self.selected == key:      # keep unsaved notes if selection was refused
                self.open_launcher()
            return "break"

    def _show(self, key):
        self.selected = key
        case = self.m.case(key)
        game = self.m.games[case.game]
        self._show_controllers(game)
        self.game_title.set(game.title)
        self.system_var.set(game.system)
        self.system_label.pack_forget()
        if game.system:
            self.system_label.pack(before=self.game_title_label, anchor="w")
        self.case_title.set(case.label)
        self._render_agent_notes()
        self._loading = True
        self.owner_text.configure(state="normal")
        # The notes stay with their scenario: text being typed, else what was last recorded.
        self._set_text(self.owner_text, self.store.drafts.get(key) or self.store.latest_notes(key))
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
        lines += ["", "How to check:"] + [f"  {i}. {s}" for i, s in enumerate(case.steps, 1)]
        lines += ["", "What to expect:", case.expected]
        if case.kind == "manual" or game.endpoint == "none":
            lines += ["", "Manual control: this build has no review endpoint. Open the launcher, press Play and "
                          "follow the steps yourself. The panel cannot pause, prepare or capture this game."]
        elif case.kind == "launcher_only":
            lines += ["", "Launcher-only: check the launcher itself. No scene is prepared."]
        additional = self.notes.for_case(case)
        if additional:
            lines += ["", additional]
        self._set_text(self.case_text, "\n".join(lines).strip())
        for heading in ("Prerequisites:", "How to check:", "What to expect:"):
            index = self.case_text.search(heading, "1.0", stopindex="end")
            if index:
                self.case_text.tag_add("section", index, f"{index} lineend")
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

    def record_notes(self):
        """Record the notes on their own when they differ from what the results file holds.

        Runs when the reviewer leaves a scenario or closes the panel, so notes
        never depend on a result being chosen."""
        if not self.save_draft():
            return False
        key = self.selected
        if key and self.store.writable:
            text = self.owner_text.get("1.0", "end-1c").strip()
            if text != self.store.latest_notes(key) and not self._append(key, "note", verdict="Note",
                                                                         notes_to_agent=text):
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
            self.store_var.set("Results saved locally.")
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
        ev = self._append(key, "verdict", verdict=verdict,
                          notes_to_agent=self.owner_text.get("1.0", "end-1c").strip(),
                          session=self.ctl.snapshot() if loaded else None)
        if not ev:
            return
        self.save_draft()       # the notes stay in the box and with the scenario
        msg = f"Saved {verdict} for {self.m.case(key).label}."
        if loaded and self.ctl.can("capture"):
            self.ctl.capture(self._capture_path(), ref=ev["id"])
            msg += " Capture requested."
        self.status(msg + (f" (written to {ev['saved_to']})" if ev.get("saved_to") else ""))

    # -- controller for the next launch --------------------------------------
    def _show_controllers(self, game):
        if not game.controllers:
            self.controller_row.pack_forget()
            return
        if not self.controller_row.winfo_manager():
            self.controller_row.pack(side="bottom", fill="x", before=self.tree_frame)
        if game.id not in self._controller_choices:
            self._controller_choices[game.id] = {None: "Default"}
            self._refresh_controllers()
        choices = self._controller_choices[game.id]
        self.devices.configure(values=list(choices.values()))
        self.devices.current(list(choices).index(self._controller_selection.get(game.id)))
        busy = game.id in self._controller_busy
        self.refresh_devices.configure(text="Searching..." if busy else "Refresh", state="disabled" if busy else "normal")

    def _choose_controller(self, _event):
        gid = self.m.case(self.selected).game
        self._controller_selection[gid] = list(self._controller_choices[gid])[self.devices.current()]

    def _refresh_controllers(self):
        game = self.m.games[self.m.case(self.selected).game]
        if game.id in self._controller_busy:
            return
        self._controller_busy.add(game.id)
        self.refresh_devices.configure(text="Searching...", state="disabled")

        def discover():
            try:
                choices = list_controllers(game, self.m.dir, self.work_root)
            except Exception:
                choices = None
            self._controller_results.put((game.id, choices))

        threading.Thread(target=discover, daemon=True, name="controllers").start()

    def _drain_controllers(self):
        while True:
            try:
                gid, choices = self._controller_results.get_nowait()
            except queue.Empty:
                return
            self._controller_busy.discard(gid)
            unavailable = choices is not None and self._controller_selection.get(gid) not in choices
            if choices is not None:
                self._controller_choices[gid] = choices
                if unavailable:
                    self._controller_selection.pop(gid, None)
            if gid == self.m.case(self.selected).game:
                if choices is None:
                    self.status("Could not list controllers. Choose Refresh to try again.")
                elif unavailable:
                    self.status("The selected controller is no longer available. Using Default.")
                self._show_controllers(self.m.games[gid])

    # -- game controls -------------------------------------------------------
    def _capture_path(self):
        s = self.ctl.state
        stamp = utc_now().replace(":", "").replace("-", "").replace(".", "")
        return os.path.join(self.work_root, "captures", s["session_id"], f"{s['case_key']}-{stamp}.png")

    def capture(self):
        self.ctl.capture(self._capture_path())

    def open_launcher(self):
        # Browsing a different row while the old game exits must not change
        # the requested scenario. A newer explicit Open replaces the request.
        case = self.m.case(self.selected)
        self._pending_open = (case, self.pause_on_open.get(), self.skip_launcher.get(),
                              self._controller_selection.get(case.game))
        self._advance_open()

    def _advance_open(self):
        if self.ctl.busy():
            # During startup the verified endpoint may not exist yet.
            if not self._close_requested and self.ctl.can("close"):
                self.ctl.close_game()
                self._close_requested = True
            return
        case, pause, skip, controller = self._pending_open
        self._pending_open = None
        self._close_requested = False
        try:
            self.ctl.open_launcher(case, pause_on_open=pause, skip_launcher=skip, controller=controller)
        except SessionBusy as e:
            self.status(str(e))
            return
        self._mark_loaded()
        direct, fallback = launch_choice(case, self.m.games[case.game], skip)
        self.status(fallback or ("Opening game..." if direct else "Opening launcher..."))

    def restart(self):
        caps = self.ctl.state.get("caps") or {}
        if caps.get("restart") == "relaunch_owner_play" and not self.ctl.state.get("skip_launcher"):
            self.status("The game will close and relaunch; press Play in the launcher again.")
        self.ctl.restart(pause_on_open=self.pause_on_open.get())

    def force_close(self):
        if messagebox.askyesno("Force close", "Force the test game to close? Unsaved progress will be lost.",
                               icon="warning", parent=self.root):
            self.ctl.force_close()

    def _mark_loaded(self):
        key = self.ctl.state["case_key"] if self.ctl.state else None
        for c in self.m.cases:
            self.tree.item(c.key, tags=("loaded",) if c.key == key else ())

    # -- worker results ---------------------------------------------------------
    def _pump(self):
        self._drain_controllers()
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
        if self._pending_open:
            self._advance_open()
        self._refresh_session()
        self._pump_job = self.root.after(PUMP_MS, self._pump)

    def _on_result(self, key, p):
        cmd = p["cmd"]
        if cmd == "quit" and not p["ok"] and self.ctl.busy():
            self._pending_open = None  # the failure stays visible until the next explicit Open
            self._close_requested = False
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
        if s["phase"] == "exited":
            return "Game closed."
        if s.get("launcher_fallback") and s["phase"] in ("starting", "launcher open", "manual"):
            return s["launcher_fallback"]
        if s["manual"]:
            return "Use the game window's own controls."
        if s.get("scene") == "failed":
            return "The scenario could not be prepared."
        return {"launcher open": "Choose Play in the launcher." if not s.get("skip_launcher") else "Starting game...",
                "starting": "Starting game...", "preparing": "Preparing scenario...",
                "ready": "Paused. Resume when you're ready.", "running": "Playing.",
                "paused": "Paused.", "exited": "Game closed.",
                "error": "Connection needs attention."}.get(s["phase"], "")

    def _refresh_session(self, force=False):
        s = self.ctl.state
        if not s:
            text = "Double-click a scenario to begin."
            details = "Results: " + self.store.events_path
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
            text = self._hint(s)
            if s["phase"] != "exited" and s["case_key"] != self.selected:
                text = "Another scenario is open: " + (case.label if case else "test game")
            if self._pending_open:
                target = self._pending_open[0].label
                if s["manual"] or (s["phase"] == "launcher open" and not s["verified"]):
                    text = f"Close the current window to open {target}."
                else:
                    text = f"Switching to {target}..."
            details = "\n".join(bits) + ("\n" + s["detail"] if s.get("detail") else "")
            details += "\nResults: " + self.store.events_path
        self.details_var.set(details)
        if text != self._last_session_text or force:
            self._last_session_text = text
            self.sess_var.set(text)
        selected_case = self.m.case(self.selected)
        direct = bool(selected_case and launch_choice(selected_case, self.m.games[selected_case.game],
                                                      self.skip_launcher.get())[0])
        controls = {"open": bool(self.selected)}
        for key in ("resume", "pause", "restart", "capture", "force"):
            enabled = self.ctl.can(key)
            if key == "restart" and self._pending_open:
                enabled = False
            elif key == "resume":
                enabled = enabled and s["phase"] in ("ready", "paused", "error")
            elif key == "pause":
                enabled = enabled and s["phase"] in ("running", "error")
            controls[key] = bool(enabled)
        label = "Open game" if direct else "Open launcher"
        signature = (label, tuple(controls.items()), s.get("case_key") if s else None)
        if force or signature != self._last_controls:
            self._last_controls = signature
            self.btn["open"].configure(text=label)
            for key, enabled in controls.items():
                self.btn[key].state(["!disabled"] if enabled else ["disabled"])
            self._mark_loaded()

    def status(self, msg):
        self.status_var.set(msg or "")

    def on_close(self):
        """Record notes, detach, leave any test game running."""
        if not self.record_notes():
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
