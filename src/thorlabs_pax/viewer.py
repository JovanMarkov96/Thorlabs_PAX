"""Optional Tk live Poincaré display. The instrument stays on a single worker."""

from __future__ import annotations

import tkinter as tk
from collections import deque
from math import cos, degrees, pi, sin
from queue import Empty, Queue
from threading import Event, Thread

from .model import Check
from .scan import Angles


class Sphere(tk.Frame):
    """Embed in a Tk application and call display on the Tk thread."""

    def __init__(self, master, title="Polarization", history=650):
        super().__init__(master, bg="#101d2d")
        self.trail = deque(maxlen=history)
        self.yaw, self.pitch = 0.6, 0.34
        self.anchor = None
        self.current = None
        bar = tk.Frame(self, bg=self["bg"])
        bar.pack(fill="x", padx=20, pady=(14, 2))
        tk.Label(
            bar, text=title, bg=self["bg"], fg="#eef6ff", font=("TkDefaultFont", 15, "bold")
        ).pack(side="left")
        tk.Button(bar, text="Clear trace", command=self.clear).pack(side="right")
        self.canvas = tk.Canvas(
            self, width=600, height=470, bg=self["bg"], highlightthickness=0
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.draw)
        self.canvas.bind("<ButtonPress-1>", self.drag_start)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.values = tk.Label(
            self,
            text="Drag to rotate",
            font=("TkFixedFont", 11),
            fg="#edf4fc",
            bg=self["bg"],
            height=3,
        )
        self.values.pack(fill="x")
        self.status = tk.Label(
            self, text="Waiting for data", bg="#183850", fg="white", wraplength=560, pady=9
        )
        self.status.pack(fill="x", side="bottom")

    def drag_start(self, event):
        self.anchor = event.x, event.y

    def drag(self, event):
        if self.anchor:
            self.yaw -= (event.x - self.anchor[0]) * 0.009
            self.pitch = max(
                -pi / 2, min(pi / 2, self.pitch + (event.y - self.anchor[1]) * 0.009)
            )
            self.drag_start(event)
            self.draw()

    def clear(self):
        self.trail.clear()
        self.draw()

    def display(self, report: Check, angles: Angles | None = None):
        reading = report.reading
        self.current = None
        line = f"{report.settings.wavelength_nm:g} nm    {report.settings.mode.name}"
        if angles:
            line += f"    HWP {angles.hwp_deg:g}°    QWP {angles.qwp_deg:g}°"
        if reading:
            line += (
                f"\nSOP  {'  '.join(f'{x:+.4f}' for x in reading.sop)}    DoP {reading.dop:.2%}"
            )
            line += (
                f"\n{reading.power_w * 1e6:.3g} µW    Az {degrees(reading.azimuth_rad):.2f}°"
                f"    El {degrees(reading.ellipticity_rad):.2f}°    Misalignment {reading.misalignment_pct:.2f}%"
            )
        if report.ok:
            self.current = reading.sop
            self.trail.append(self.current)
        self.values.config(text=line)
        self.status.config(
            text="Passed  ·  Drag to rotate"
            if report.ok
            else "Rejected  ·  " + ", ".join(report.issues),
            bg="#116556" if report.ok else "#983f37",
        )
        self.draw()

    def draw(self, event=None):
        c = self.canvas
        c.delete("all")
        x, y = c.winfo_width() / 2, c.winfo_height() / 2
        r = max(1, min(x, y) - 34)
        ca, sa, cb, sb = cos(self.yaw), sin(self.yaw), cos(self.pitch), sin(self.pitch)

        def project(v):
            a, b, z = v
            depth = a * ca + b * sa
            return x + r * (b * ca - a * sa), y - r * (z * cb - depth * sb), depth * cb + z * sb

        c.create_oval(x - r, y - r, x + r, y + r, fill="#172c43", outline="#6688a4")
        for axis in range(3):
            for i in range(72):

                def ring(t, axis=axis):
                    v = [cos(t), sin(t)]
                    v.insert(axis, 0)
                    return project(v)

                u, v = ring(i * pi / 36), ring((i + 1) * pi / 36)
                c.create_line(*u[:2], *v[:2], fill="#486984" if u[2] >= 0 else "#263f57")
            for sign in [-1, 1]:
                vec = [0, 0, 0]
                vec[axis] = sign
                a, b, d = project(vec)
                c.create_line(x, y, a, b, fill="#789ab8", dash=() if d >= 0 else (2, 5))
                c.create_text(
                    x + (a - x) * 1.085,
                    y + (b - y) * 1.085,
                    text=("-" if sign < 0 else "+") + f"s{axis + 1}",
                    fill="#dfebf8" if d >= 0 else "#89a6bf",
                )
        for a, b, d in map(project, self.trail):
            c.create_oval(
                a - 2, b - 2, a + 2, b + 2, fill="#59dcca" if d >= 0 else "#357681", outline=""
            )
        if self.current:
            a, b, d = project(self.current)
            c.create_line(x, y, a, b, fill="#ffbd63", width=2, dash=() if d >= 0 else (4, 4))
            c.create_oval(
                a - 6, b - 6, a + 6, b + 6, fill="#ffbd63", outline="#fff4e2", width=2
            )


def monitor(source, title):
    """Consume a callable returning an iterator of (Check, Angles or None)."""
    root = tk.Tk()
    root.title("PAX1000 · " + title)
    root.minsize(580, 530)
    view = Sphere(root, title)
    view.pack(fill="both", expand=True)
    inbox = Queue()
    stop = Event()

    def acquire():
        try:
            for item in source():
                inbox.put(item)
                if stop.wait(0.06):
                    break
        except Exception as error:  # noqa: BLE001 - propagate worker failures to the UI
            inbox.put(str(error))
        finally:
            inbox.put(None)

    def refresh():
        try:
            while True:
                row = inbox.get_nowait()
                if row is None:
                    return
                if isinstance(row, str):
                    view.current = None
                    view.draw()
                    view.status.config(text=f"Stopped  ·  {row}", bg="#983f37")
                else:
                    view.display(*row)
        except Empty:
            root.after(35, refresh)

    worker = Thread(target=acquire)
    worker.start()
    refresh()
    try:
        root.mainloop()
    finally:
        stop.set()
        worker.join()
