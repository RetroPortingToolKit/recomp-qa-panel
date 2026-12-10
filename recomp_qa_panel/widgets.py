"""Small native Tk controls shared by the review window."""
import tkinter as tk
from tkinter import font


class PillButton(tk.Canvas):
    """Colored rounded button with keyboard activation and visible focus."""

    def __init__(self, parent, text, background, foreground, activebackground, command):
        self._font = font.Font(font="TkDefaultFont")
        self._font.configure(size=10, weight="bold")
        self._text, self._fill, self._ink = text, background, foreground
        self._active, self._command, self._hover = activebackground, command, False
        self._enabled = True
        height = max(36, self._font.metrics("linespace") + 16)
        width = self._font.measure(text) + 36
        super().__init__(parent, width=width, height=height, borderwidth=0,
                         highlightthickness=0, background=parent.winfo_toplevel().cget("background"),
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
        result = super().configure(cnf, **kwargs)
        if hasattr(self, "_font"):
            self._draw()
        return result

    config = configure

    def _highlight(self, hover):
        self._hover = hover
        self._draw()

    def _capsule(self, x, y, width, height, color):
        radius = height / 2
        self.create_oval(x, y, x + height, y + height, fill=color, outline=color)
        self.create_rectangle(x + radius, y, x + width - radius, y + height,
                              fill=color, outline=color)
        self.create_oval(x + width - height, y, x + width, y + height,
                         fill=color, outline=color)

    def _draw(self):
        self.delete("all")
        width, height = int(self.cget("width")), int(self.cget("height"))
        fill = self._active if self._hover and self._enabled else self._fill
        ink = self._ink if self._enabled else "#74797f"
        if self._enabled and self.focus_get() == self:
            self._capsule(1, 1, width - 2, height - 2, self._ink)
            self._capsule(3, 3, width - 6, height - 6, fill)
        else:
            self._capsule(2, 2, width - 4, height - 4, fill)
        self.create_text(width / 2, height / 2, text=self._text, fill=ink, font=self._font)

    def _click(self, event):
        if self._enabled and 0 <= event.x < int(self.cget("width")) and 0 <= event.y < int(self.cget("height")):
            self.focus_set()
            self.invoke()

    def invoke(self):
        if self._enabled:
            self._command()
        return "break"
