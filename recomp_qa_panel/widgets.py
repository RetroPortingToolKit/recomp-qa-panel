"""Small native Tk controls shared by the review window."""
import tkinter as tk
from tkinter import font


class PillButton(tk.Canvas):
    """Colored rounded button with keyboard activation and visible focus."""

    def __init__(self, parent, text, background, foreground, activebackground, command,
                 height=36, size=10, radius=None, extra_width=0):
        self._font = font.Font(font="TkDefaultFont")
        self._font.configure(size=size, weight="bold")
        self._text, self._fill, self._ink = text, background, foreground
        self._active, self._command, self._hover = activebackground, command, False
        self._enabled, self._radius, self._extra_width = True, radius, extra_width
        height = max(height, self._font.metrics("linespace") + 16)
        width = self._font.measure(text) + 36 + extra_width
        try:
            surface = parent.cget("background")
        except tk.TclError:
            surface = parent.winfo_toplevel().cget("background")
        super().__init__(parent, width=width, height=height, borderwidth=0,
                         highlightthickness=0, background=surface,
                         takefocus=True, cursor="hand2")
        self.bind("<Enter>", lambda event: self._highlight(True))
        self.bind("<Leave>", lambda event: self._highlight(False))
        self.bind("<FocusIn>", lambda event: self._draw())
        self.bind("<FocusOut>", lambda event: self._draw())
        self.bind("<ButtonRelease-1>", self._click)
        self.bind("<space>", lambda event: self.invoke())
        self.bind("<Return>", lambda event: self.invoke())
        self.bind("<Configure>", lambda event: self._draw())
        self._draw()

    def configure(self, cnf=None, **kwargs):
        if "state" in kwargs:
            self._enabled = kwargs["state"] != "disabled"
        if "text" in kwargs:
            self._text = kwargs.pop("text")
            kwargs["width"] = self._font.measure(self._text) + 36 + self._extra_width
        result = super().configure(cnf, **kwargs)
        if hasattr(self, "_font"):
            self._draw()
        return result

    config = configure

    def state(self, statespec=None):
        if statespec is not None:
            if "disabled" in statespec:
                self.configure(state="disabled")
            elif "!disabled" in statespec:
                self.configure(state="normal")
        return () if self._enabled else ("disabled",)

    def instate(self, statespec):
        return all((self._enabled if state == "!disabled" else not self._enabled)
                   for state in statespec)

    def _highlight(self, hover):
        self._hover = hover
        self._draw()

    def _capsule(self, x, y, width, height, color):
        radius = min(height / 2, self._radius) if self._radius else height / 2
        for cx in (x, x + width - 2 * radius):
            for cy in (y, y + height - 2 * radius):
                self.create_oval(cx, cy, cx + 2 * radius, cy + 2 * radius, fill=color, outline=color)
        self.create_rectangle(x + radius, y, x + width - radius, y + height, fill=color, outline=color)
        self.create_rectangle(x, y + radius, x + width, y + height - radius, fill=color, outline=color)

    def _draw(self):
        self.delete("all")
        width, height = int(self.cget("width")), int(self.cget("height"))
        fill = self._active if self._hover and self._enabled else self._fill
        if not self._enabled:
            fill = "#f0f2f5"
        ink = self._ink if self._enabled else "#8b95a5"
        if self._enabled and self.focus_get() == self:
            self._capsule(1, 1, width - 2, height - 2, self._ink)
            self._capsule(3, 3, width - 6, height - 6, fill)
        else:
            self._capsule(2, 2, width - 4, height - 4, fill)
        self.create_text(width / 2, height / 2, text=self._text, fill=ink, font=self._font, tags="label")

    def _click(self, event):
        if self._enabled and 0 <= event.x < int(self.cget("width")) and 0 <= event.y < int(self.cget("height")):
            self.focus_set()
            self.invoke()

    def invoke(self):
        if self._enabled:
            self._command()
        return "break"


class ToggleButton(PillButton):
    """A full-size toggle tile; the entire surface switches its BooleanVar."""

    def __init__(self, parent, text, variable, command=None):
        self.variable, self._on_change = variable, command
        super().__init__(parent, text, "#2c3b52", "#e5ecf8", "#3b4e6a",
                         self._toggle, height=48, size=11, radius=12, extra_width=52)
        self._trace = variable.trace_add("write", self._changed)
        self.bind("<Destroy>", self._destroy_trace, add=True)

    def _toggle(self):
        self.variable.set(not self.variable.get())
        if self._on_change:
            self._on_change()

    def _changed(self, *_args):
        self._draw()

    def _destroy_trace(self, event):
        if event.widget == self:
            self.variable.trace_remove("write", self._trace)

    def _draw(self):
        on = self.variable.get()
        self._fill, self._ink = ("#e5edff", "#1b4fb1") if on else ("#2c3b52", "#e5ecf8")
        self._active = "#d1dffc" if on else "#3b4e6a"
        super()._draw()
        self.delete("label")
        width, height = int(self.cget("width")), int(self.cget("height"))
        # Replace the centered label with left-aligned text and a large switch.
        ink = self._ink if self._enabled else "#8b95a5"
        self.create_text(18, height / 2, anchor="w", text=self._text, fill=ink, font=self._font)
        x, y = width - 62, (height - 24) / 2
        self._capsule(x, y, 44, 24, "#3672ed" if on and self._enabled else "#64738b")
        knob = x + (24 if on else 4)
        self.create_oval(knob, y + 4, knob + 16, y + 20, fill="white", outline="white")
