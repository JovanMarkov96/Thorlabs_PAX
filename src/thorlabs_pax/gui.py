"""Interactive PAX control. All driver calls run on a single worker thread."""

import json
import tkinter as tk
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from math import isfinite, log10
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import PAX, Check, Flag, Limits, Mode, discover
from .model import DYNAMIC_MIN_W, POLARIZATION_MIN_W, power_alert
from .scan import _clean
from .viewer import Sphere

BG = "#101d2d"
PANEL = "#182c43"
TEXT = "#f2f6fb"
MUTED = "#b3c8dc"
TEAL = "#5de1cf"
AMBER = "#ffbf71"


def power_text(watts):
    if not isfinite(watts):
        return "Unavailable"
    if abs(watts) >= 1e-3:
        return f"{watts * 1e3:.6g} mW"
    if abs(watts) >= 1e-6:
        return f"{watts * 1e6:.6g} µW"
    return f"{watts * 1e9:.6g} nW"


def dbm_text(watts):
    if not isfinite(watts) or watts < DYNAMIC_MIN_W:
        return ""
    return f"{10 * log10(watts / 1e-3):+.2f} dBm"


def label(parent, text="", color=TEXT, size=10, bold=False, **kwargs):
    return tk.Label(
        parent,
        text=text,
        fg=color,
        bg=parent["bg"],
        anchor="w",
        font=("Segoe UI", size, "bold" if bold else "normal"),
        **kwargs,
    )


def button(parent, text, command, primary=False):
    return tk.Button(
        parent,
        text=text,
        command=command,
        relief="flat",
        padx=12,
        pady=5,
        bg=TEAL if primary else "#2a4562",
        fg=BG if primary else TEXT,
        activebackground="#92ebdf",
        font=("Segoe UI", 10, "bold"),
    )


def trace(canvas, history, field):
    """Auto-scale the latest values, leaving gaps for invalid data."""
    canvas.delete("all")
    w, h = canvas.winfo_width(), canvas.winfo_height()
    if h < 38:
        return
    values = [getattr(r, field) for r in history]
    if field == "power_w":
        values = [v * 1e9 for v in values]
    valid = [v for v in values if v is not None and isfinite(v)]
    if not valid:
        canvas.create_text(w / 2, h / 2, text="Waiting for finite values", fill=MUTED)
        return
    lo, hi = min(valid), max(valid)
    span = hi - lo or 1
    for y, val in ((15, hi), (h - 15, lo)):
        canvas.create_text(8, y, text=f"{val:.5g}", anchor="w", fill=MUTED)
        canvas.create_line(84, y, w - 12, y, fill="#324f68")
    prev = None
    for i, val in enumerate(values):
        if val is None or not isfinite(val):
            prev = None
            continue
        x = 84 + max(1, w - 96) * (i + 120 - len(values)) / 119
        y = 15 + (hi - val) / span * (h - 30) if hi != lo else h / 2
        if prev:
            canvas.create_line(*prev, x, y, fill=TEAL, width=2)
        prev = x, y
    if prev:
        x, y = prev
        canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=TEAL, outline="")


def end_session(meter, restore_idle):
    try:
        if restore_idle:
            meter.set_mode(Mode.IDLE)
    finally:
        meter.close()


class Dashboard:
    def __init__(
        self, root, resource=None, expected_nm=None, start_if_idle=False, *, prepare_device=None
    ):
        self.root = root
        root.title("PAX1000  ·  Polarimeter")
        root.configure(bg=BG)
        root.minsize(1030, 720)
        root.geometry("1190x815")
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.closing = False
        self.running = False
        self.meter = None
        self.start_if_idle = start_if_idle
        self.prepare_device = prepare_device
        self.restore_idle = False
        self.identity = None
        self.settings = None
        self.history = deque(maxlen=120)
        self.rows = deque(maxlen=5000)
        self.count = 0
        self.resource = tk.StringVar(value=resource or "")
        self.expected = tk.StringVar(value="" if expected_nm is None else str(expected_nm))
        self.tolerance = tk.StringVar(value="0.1")
        self.alignment = tk.StringVar(value="2")
        self.min_dop = tk.StringVar(value="0")
        self.channel = tk.StringVar(value="Power (nW)")
        self.channels = {
            "Power (nW)": "power_w",
            "Input maximum": "input_max",
            "Input minimum": "input_min",
        }
        self._menus()
        bar = tk.Frame(root, bg=PANEL, padx=14, pady=10)
        bar.pack(fill="x")
        label(bar, "PAX1000", TEAL, 16, True).pack(side="left", padx=(0, 20))
        self.selection = ttk.Combobox(bar, textvariable=self.resource, width=36)
        self.selection.pack(side="left", padx=4, fill="x", expand=True)
        button(bar, "Discover", self.discover).pack(side="left", padx=4)
        self.connection = button(bar, "Connect", self.toggle_connection, True)
        self.connection.pack(side="left", padx=4)
        self.start = button(bar, "Start live", self.toggle)
        self.start.pack(side="left", padx=4)
        button(bar, "Settings", self.configure).pack(side="left", padx=4)
        self.alarm = tk.Frame(root, bg="#a52e28")
        self.alarm.pack(fill="x")
        self.alarm_text = label(self.alarm, "", TEXT, 11, True, padx=14, pady=7, wraplength=920)
        self.alarm_text.pack(side="left", fill="x", expand=True)
        self.dismiss = button(self.alarm, "Acknowledge", self.acknowledge)
        self.dismiss.pack(side="right", padx=8)
        self.active_alarm = ""
        self.saved_alarm = ""
        self.alarm.pack_forget()
        self.notice = label(
            root,
            "Select a resource or connect to the only available PAX.",
            MUTED,
            10,
            padx=16,
            pady=7,
            wraplength=990,
            justify="left",
        )
        self.notice.pack(side="bottom", fill="x")
        side = tk.Frame(root, bg=PANEL, width=416)
        side.pack(side="right", fill="y", padx=(4, 12), pady=(12, 0))
        side.pack_propagate(False)
        self.device = label(side, "Disconnected", TEAL, 13, True)
        self.device.pack(fill="x", padx=16, pady=(12, 0))
        self.info = label(side, "No instrument session", MUTED, 10, justify="left")
        self.info.pack(fill="x", padx=16, pady=(0, 8))
        power_row = tk.Frame(side, bg=PANEL)
        power_row.pack(fill="x", padx=16)
        self.power = label(power_row, "— nW", TEXT, 22, True)
        self.power.pack(side="left")
        self.dbm = label(power_row, "", MUTED, 12, True)
        self.dbm.pack(side="right")
        alignment = tk.Frame(side, bg=PANEL)
        alignment.pack(fill="x", padx=16)
        self.peak = label(alignment, "", TEAL, 11, True)
        self.peak.pack(side="left")
        button(alignment, "Reset peak", self.reset_peak).pack(side="right")
        self.reset_peak()
        label(side, "Polarization   100 nW – 1.995 mW  (−40 to +3 dBm)", TEXT, 10, True).pack(
            fill="x", padx=16
        )
        label(side, "Dynamic range   1 nW – 10 mW", MUTED).pack(fill="x", padx=16)
        self.power_state = label(side, "No current power check", MUTED, 10, True)
        self.power_state.pack(fill="x", padx=16, pady=(0, 5))
        self.counters = label(side, "No scans", MUTED)
        self.counters.pack(fill="x", padx=16)
        self.input_levels = label(side, "Input levels   —", MUTED)
        self.input_levels.pack(fill="x", padx=16)
        self.flags = label(side, "Flags   —", AMBER, wraplength=376, justify="left")
        self.flags.pack(fill="x", padx=16, pady=(2, 8))
        line = tk.Frame(side, bg=PANEL)
        line.pack(fill="x", padx=16)
        label(line, "LATEST 120 SCANS", MUTED, 9, True).pack(side="left")
        select = ttk.Combobox(
            line,
            textvariable=self.channel,
            values=list(self.channels),
            state="readonly",
            width=18,
        )
        select.pack(side="right")
        select.bind("<<ComboboxSelected>>", self.plot)
        checks = tk.Frame(side, bg=PANEL)
        checks.pack(side="bottom", fill="x", before=self.device)
        label(checks, "EXPERIMENT CHECKS", TEAL, 10, True).pack(fill="x", padx=16)
        for title, var in (
            ("Expected wavelength (nm)", self.expected),
            ("Wavelength tolerance (nm)", self.tolerance),
            ("Misalignment below (%)", self.alignment),
            ("Minimum DoP (0–1)", self.min_dop),
        ):
            row = tk.Frame(checks, bg=PANEL)
            row.pack(fill="x", padx=16, pady=1)
            label(row, title, MUTED).pack(side="left")
            ttk.Entry(row, textvariable=var, width=12).pack(side="right")
        actions = tk.Frame(checks, bg=PANEL)
        actions.pack(fill="x", padx=16, pady=6)
        button(actions, "Preflight", self.preflight, True).pack(side="left")
        button(actions, "Save readings", self.save).pack(side="right")
        self.chart = tk.Canvas(side, height=122, bg=BG, highlightthickness=0)
        self.chart.pack(fill="both", expand=True, padx=16, pady=4)
        self.chart.bind("<Configure>", self.plot)
        self.sphere = Sphere(root, "Poincaré sphere")
        self.sphere.pack(side="left", fill="both", expand=True)
        self.sphere.canvas.config(width=520, height=400)
        self.sphere.values.config(font=("Consolas", 10))
        self.sphere.status.config(wraplength=540)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(80, self.tick)

    def _menus(self):
        bar = tk.Menu(self.root)
        for title, entries in (
            ("File", [("Save readings…", self.save), ("Exit", self.close)]),
            (
                "Device",
                [
                    ("Discover", self.discover),
                    ("Connect / disconnect", self.toggle_connection),
                    ("Settings…", self.configure),
                    ("Identity and readback", self.details),
                ],
            ),
            (
                "Measurement",
                [
                    ("Start / pause live", self.toggle),
                    ("Single reading", self.manual_read),
                    ("Run preflight", self.preflight),
                ],
            ),
            (
                "View",
                [
                    ("Clear traces", self.clear),
                    ("Reset sphere view", self.reset),
                    ("Latest scan details", self.last_scan),
                ],
            ),
            ("Help", [("Reading the display", self.help)]),
        ):
            menu = tk.Menu(bar, tearoff=False)
            for text, cmd in entries:
                menu.add_command(label=text, command=cmd)
            bar.add_cascade(label=title, menu=menu)
        self.root.config(menu=bar)

    def help(self):
        messagebox.showinfo(
            "PAX1000",
            "Connect with an empty resource only when one meter is attached.\n"
            "Choose an active measurement mode in Settings if idle.\n"
            "Pause stops polling. It does not set the instrument to idle.\n\n"
            "The trace includes rejected scans. Input levels are raw driver values. "
            "Only accepted scans appear on the sphere. Drag the sphere to rotate.\n\n"
            "Check power independently before exposure. A software warning cannot protect the detector. "
            "10 mW is the dynamic range ceiling, not a damage threshold. "
            "Acknowledge a high-power warning after a fresh reading clears it.\n\n"
            "Enter the independently known wavelength before preflight. "
            "The meter reports its configured wavelength. A dark detector cannot establish alignment or polarization.",
        )

    def reset_peak(self):
        self.peak_w = None
        self.show_peak()

    def show_peak(self, watts=None):
        ratio = "—"
        if watts is not None:
            self.peak_w = max(self.peak_w or 0, watts)
            ratio = f"{100 * watts / self.peak_w:.1f}%"
        peak = power_text(self.peak_w) if self.peak_w else "—"
        self.peak.config(text=f"Peak {peak}   ·   {ratio}")

    def reset(self):
        self.sphere.yaw, self.sphere.pitch = 0.6, 0.34
        self.sphere.draw()

    def acknowledge(self):
        if not self.active_alarm:
            self.saved_alarm = ""
            self.alarm.pack_forget()

    def show_power(self, settings, reading, accepted=True):
        self.active_alarm = power_alert(settings, reading)
        if self.active_alarm:
            history = (
                "ADC overload. Discard that scan."
                if reading.flags & Flag.OVERFLOW
                else self.active_alarm
            )
            self.saved_alarm = f"{datetime.now():%H:%M:%S}   ·   {history}"
            self.alarm.pack(fill="x", before=self.notice)
            self.dismiss.config(state="disabled")
            self.alarm_text.config(text="POWER WARNING   ·   " + self.active_alarm)
            status, color = "High power or overload", AMBER
        else:
            if self.saved_alarm:
                self.dismiss.config(state="normal")
                self.alarm_text.config(
                    text="Previous power warning (flag cleared)   ·   " + self.saved_alarm
                )
            if not isfinite(reading.power_w):
                status, color = "Power unavailable", AMBER
            elif reading.power_w < DYNAMIC_MIN_W:
                status, color = "Below 1 nW · outside dynamic range", AMBER
            elif reading.power_w < POLARIZATION_MIN_W or reading.flags & Flag.UNDERRUN:
                status, color = "Below polarization range or ADC underrun", AMBER
            elif not accepted:
                status, color = "Rejected scan · diagnostic reading only", AMBER
            else:
                status, color = "Within polarization power range", TEAL
        self.power_state.config(text=status, fg=color)
        self.power.config(text=power_text(reading.power_w), fg=color)
        self.dbm.config(
            text=""
            if self.active_alarm or reading.flags & Flag.UNDERRUN
            else dbm_text(reading.power_w)
        )

    def plot(self, event=None):
        trace(self.chart, self.history, self.channels[self.channel.get()])

    def clear(self):
        self.history.clear()
        self.sphere.current = None
        self.sphere.clear()
        self.plot()

    def report(self, text, error=False):
        self.notice.config(text=text, fg=AMBER if error else MUTED)

    def streaming(self, value):
        self.running = value
        self.start.config(text="Pause" if value else "Start live")

    def submit(self, task, done):
        if self.busy or self.closing:
            self.report("Waiting for the current instrument operation.", True)
            return
        self.busy = True
        future = self.worker.submit(task)

        def collect():
            if not future.done():
                self.root.after(20, collect)
                return
            self.busy = False
            try:
                result = future.result()
                done(result)
            except Exception as exc:  # noqa: BLE001 - present worker errors on the Tk thread
                self.streaming(False)
                self.report(str(exc), True)
                self.sphere.status.config(text="Stopped  ·  No live data", bg="#853a33")
                self.power.config(text="No live reading", fg=AMBER)
                self.dbm.config(text="")
                self.power_state.config(text="Acquisition stopped", fg=AMBER)
                self.show_peak()
                self.info.config(text="Readback unavailable")
                self.sphere.current = None
                self.sphere.draw()
            if self.closing:
                self.close()

        self.root.after(20, collect)

    def discover(self):
        if self.meter:
            self.report("Disconnect before discovering devices.")
            return

        def found(names):
            self.selection.config(values=names)
            self.resource.set(names[0] if len(names) == 1 else "")
            self.report(f"Found {len(names)} resource(s). Select one and connect.")

        self.submit(discover, found)

    def toggle_connection(self):
        if self.meter:
            self.streaming(False)
            if self.busy:
                self.root.after(60, self.toggle_connection)
                return
            meter = self.meter
            self.meter = None
            self.connection.config(text="Connect")
            self.selection.config(state="normal")
            self.device.config(text="Disconnected")
            self.info.config(text="No instrument session")
            self.reset_peak()
            self.power.config(text="No live reading", fg=AMBER)
            self.dbm.config(text="")
            self.power_state.config(text="Disconnected · previous scans retained", fg=MUTED)
            self.sphere.status.config(
                text="Disconnected  ·  Last readings retained", bg="#344558"
            )
            self.submit(
                lambda: end_session(meter, self.restore_idle),
                lambda _: self.report("Session closed."),
            )
            return
        resource = self.resource.get().strip() or None

        def connect():
            meter = PAX(resource)
            temporary = False
            try:
                settings = (
                    self.prepare_device(meter) if self.prepare_device else meter.settings()
                )
                if not settings.mode and self.start_if_idle:
                    temporary = True
                    meter.set_mode(Mode.F1024)
                    settings = meter.settings()
                return meter, settings, temporary
            except BaseException:
                end_session(meter, temporary)
                raise

        def connected(pair):
            self.meter, settings, self.restore_idle = pair
            self.identity = self.meter.identity
            self.connection.config(text="Disconnect")
            self.selection.config(state="disabled")
            self.count = 0
            self.rows.clear()
            self.reset_peak()
            self.clear()
            self.device.config(text=f"{self.identity.model}   ·   {self.identity.serial}")
            self.update_settings(settings)
            self.sphere.values.config(text="Waiting for first reading")
            self.power.config(text="— nW")
            self.dbm.config(text="")
            self.power_state.config(text="Waiting for power", fg=MUTED)
            self.counters.config(text="No scans")
            self.input_levels.config(text="Input levels   —")
            self.flags.config(text="Flags   —")
            self.sphere.status.config(text="Connected  ·  Waiting for data", bg="#183850")
            self.report(
                "Connected. Choose a mode in Settings." if not settings.mode else "Connected."
            )
            self.streaming(bool(settings.mode))

        self.report("Opening instrument session…")
        self.submit(connect, connected)

    def update_settings(self, s):
        self.settings = s
        value = "ON" if s.autorange else "OFF"
        suffix = "   ·   Idle on close" if self.restore_idle else ""
        self.info.config(
            text=f"{s.wavelength_nm:g} nm   ·   {s.mode.name}   ·   {s.sample_rate_hz:g} samples/s\n"
            f"Autorange {value}  ·  {power_text(s.power_range_w)} FS  ·  FW {self.identity.firmware}{suffix}"
        )

    def details(self):
        if self.identity:
            self.inspect(
                "Session details",
                {"identity": asdict(self.identity), "settings": asdict(self.settings)},
            )
        else:
            self.report("Connect a device first.")

    def last_scan(self):
        if self.rows:
            self.inspect("Latest scan", self.rows[-1])
        else:
            self.report("No readings yet.")

    def inspect(self, title, data):
        window = tk.Toplevel(self.root)
        window.title(title)
        window.transient(self.root)
        text = ScrolledText(window, width=68, height=30, bg=BG, fg=TEXT, padx=14, pady=10)
        text.pack(fill="both", expand=True)
        text.insert("1.0", json.dumps(data, indent=2))
        text.config(state="disabled")
        window.bind("<Escape>", lambda _: window.destroy())

    def tick(self):
        if not self.closing:
            if self.running and not self.busy:
                self.single()
            self.root.after(110, self.tick)

    def toggle(self):
        if not self.meter:
            self.report("Connect a device first.")
        elif not self.settings.mode:
            self.configure()
        else:
            self.streaming(not self.running)
            self.report(
                "Reading device…" if self.running else "Paused. Display shows the last scan."
            )

    def limits(self):
        expected = self.expected.get().strip()
        return Limits(
            float(expected) if expected else self.settings.wavelength_nm,
            tolerance_nm=float(self.tolerance.get()),
            max_misalignment_pct=float(self.alignment.get()),
            min_dop=float(self.min_dop.get()),
        )

    def manual_read(self):
        self.streaming(False)
        if self.busy:
            self.root.after(60, self.manual_read)
            return
        self.single()

    def single(self, preflight=False):
        if not self.meter:
            self.report("Connect a device first.")
            return
        check_wavelength = bool(self.expected.get().strip())
        try:
            limits = self.limits()
        except ValueError as exc:
            self.streaming(False)
            self.report(f"Check the limits. {exc}", True)
            return
        meter = self.meter

        def acquire():
            if preflight:
                return meter.check(limits)
            s = meter.settings()
            if not s.mode:
                return Check(s, None, ("idle mode",))
            return limits.evaluate(s, meter.read())

        def received(report):
            self.update_settings(report.settings)
            self.sphere.display(report)
            if not report.settings.mode:
                self.streaming(False)
            if report.reading:
                self.append(report, limits, check_wavelength)
            else:
                self.power.config(text="No new reading", fg=AMBER)
                self.show_peak()
                self.dbm.config(text="")
                self.power_state.config(text="No current power check", fg=AMBER)
                self.counters.config(text="Check stopped before acquisition")
                self.input_levels.config(text="Input levels   —")
                self.flags.config(text="Flags   —")
            if preflight:
                self.report(
                    "Preflight passed."
                    if report.ok
                    else "Preflight failed. " + ", ".join(report.issues),
                    not report.ok,
                )
            elif not check_wavelength:
                self.report(
                    "Diagnostics only. Enter an independent expected wavelength to run preflight."
                )
                if report.ok:
                    self.sphere.status.config(
                        text="Signal accepted  ·  Wavelength unchecked", bg="#30526c"
                    )
            else:
                self.report("Live monitoring" if self.running else "Single reading complete")

        self.submit(acquire, received)

    def append(self, report, limits, checked):
        r = report.reading
        self.count += 1
        self.history.append(r)
        self.rows.append(
            _clean(
                dict(
                    utc=datetime.now(timezone.utc).isoformat(),
                    number=self.count,
                    wavelength_checked=checked,
                    limits=asdict(limits),
                    ok=report.ok,
                    **asdict(report),
                )
            )
        )
        self.show_power(report.settings, r, report.ok)
        self.show_peak(None if limits.power_issues(report.settings, r) else r.power_w)
        if not report.ok and (r.flags & Flag.UNDERRUN or r.power_w < limits.min_power_w):
            self.sphere.values.config(
                text="Low signal  ·  Polarization and alignment unreliable\n"
                "Raw values are available under View → Latest scan details."
            )
        self.counters.config(
            text=f"#{self.count}    ·    {r.timestamp_ms} ms    ·    {r.half_turns} half-turns"
        )
        if r.input_min is not None and r.input_max is not None:
            self.input_levels.config(
                text=f"S₀ {power_text(r.stokes_w[0])}  ·  Input {r.input_min:.4g} to {r.input_max:.4g}"
            )
        names = "  ".join(f.name for f in Flag if r.flags & f)
        self.flags.config(
            text=f"0x{int(r.flags):08X}   {names}", fg=MUTED if report.ok else AMBER
        )
        self.plot()

    def preflight(self):
        self.streaming(False)
        if not self.expected.get().strip():
            self.report("Preflight needs the independently known wavelength.", True)
            return
        if self.busy:
            self.root.after(60, self.preflight)
            return
        self.single(preflight=True)

    def save(self):
        if not self.rows:
            self.report("No readings to export.")
            return
        name = filedialog.asksaveasfilename(
            defaultextension=".jsonl", filetypes=[("JSON Lines", "*.jsonl")]
        )
        if name:
            try:
                export(name, self.identity, self.rows)
                self.report(f"Saved {len(self.rows)} readings.")
            except OSError as exc:
                self.report(str(exc), True)

    def configure(self):
        if not self.meter:
            self.report("Connect a device first.")
            return
        self.streaming(False)
        if self.busy:
            self.root.after(60, self.configure)
            return
        s = self.settings
        window = tk.Toplevel(self.root)
        window.title("Instrument settings")
        window.transient(self.root)
        window.grab_set()
        panel = ttk.Frame(window, padding=20)
        panel.pack()
        low, high = s.limits_nm
        fields = []
        for i, (name, initial, choices) in enumerate(
            (
                (f"Wavelength ({low:g}–{high:g} nm)", f"{s.wavelength_nm:g}", None),
                ("Mode", s.mode.name, [m.name for m in Mode]),
                ("Basic rate (Hz)", f"{s.basic_rate_hz:g}", None),
                ("Power range", "Auto" if s.autorange else "Manual", ["Auto", "Manual"]),
                ("Manual full scale (W)", str(s.power_range_w), None),
            )
        ):
            ttk.Label(panel, text=name).grid(row=i, column=0, sticky="w", pady=5, padx=5)
            value = tk.StringVar(value=initial)
            fields.append(value)
            control = (
                ttk.Combobox(
                    panel, textvariable=value, values=choices, state="readonly", width=18
                )
                if choices
                else ttk.Entry(panel, textvariable=value, width=21)
            )
            control.grid(row=i, column=1)
        ttk.Label(
            panel, text="H / F / D = half / full / double turn. Changes may persist."
        ).grid(row=5, columnspan=2, pady=12)

        def apply():
            try:
                values = validate_settings(s, *(v.get() for v in fields))
            except ValueError as exc:
                messagebox.showerror("Review settings", str(exc), parent=window)
                return
            window.destroy()

            def updated(result):
                current, error = result
                self.update_settings(current)
                self.reset_peak()
                self.clear()
                self.power.config(text="— nW", fg=TEXT)
                self.dbm.config(text="")
                self.power_state.config(text="Waiting for power", fg=MUTED)
                self.counters.config(text="Waiting for a new scan")
                self.input_levels.config(text="Input levels   —")
                self.flags.config(text="Flags   —")
                self.sphere.values.config(text="Settings changed  ·  Start live to refresh")
                self.sphere.status.config(text="Paused", bg="#183850")
                self.report(
                    error or "Settings read back. Start live or run preflight.", bool(error)
                )

            self.submit(lambda: apply_settings(self.meter, s, *values), updated)

        ttk.Button(panel, text="Cancel", command=window.destroy).grid(row=6, column=0)
        ttk.Button(panel, text="Apply and verify", command=apply).grid(row=6, column=1)

    def close(self):
        self.closing = True
        self.streaming(False)
        if self.busy:
            return
        if self.meter:
            try:
                self.worker.submit(end_session, self.meter, self.restore_idle).result()
            except (RuntimeError, OSError) as error:
                messagebox.showerror("Session close failed", str(error))
        self.worker.shutdown(wait=True)
        self.root.destroy()


def validate_settings(s, wavelength, mode, rate, range_mode, power):
    nm, hz = float(wavelength), float(rate)
    if not s.limits_nm[0] <= nm <= s.limits_nm[1] or not isfinite(hz) or hz <= 0:
        raise ValueError("Check wavelength and basic rate.")
    manual = None if range_mode == "Auto" else float(power)
    if manual is not None and (not isfinite(manual) or manual <= 0):
        raise ValueError("Manual range must be a positive power in watts.")
    return nm, Mode[mode], hz, manual


def apply_settings(meter, s, nm, mode, hz, manual):
    error = ""
    try:
        if nm != s.wavelength_nm:
            meter.set_wavelength_nm(nm)
        if mode != s.mode:
            meter.set_mode(mode)
        if hz != s.basic_rate_hz:
            meter.set_basic_rate_hz(hz)
        if manual is None and not s.autorange:
            meter.set_autorange(True)
        elif manual is not None and (s.autorange or manual != s.power_range_w):
            meter.set_power_range_w(manual)
    except (RuntimeError, ValueError, OSError) as exc:
        error = f"Some writes may have succeeded. {exc}"
    return meter.settings(), error


def export(path, identity, rows):
    with Path(path).open("x", encoding="utf8") as stream:
        stream.write(json.dumps({"identity": asdict(identity)}) + "\n")
        stream.writelines(json.dumps(row, allow_nan=False) + "\n" for row in rows)


def launch(
    resource=None, expected_nm=None, connect=False, start_if_idle=False, *, prepare_device=None
):
    """Optional prepare_device(meter) returns verified Settings on the worker
    before each connection starts streaming. An exception closes the session.
    The expected_nm comparison alone never changes the instrument.
    """
    root = tk.Tk()
    dashboard = Dashboard(
        root, resource, expected_nm, start_if_idle, prepare_device=prepare_device
    )
    if connect:
        dashboard.toggle_connection()
    root.mainloop()
