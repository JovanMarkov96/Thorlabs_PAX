"""The GUI never opens a physical meter in these tests."""

import gc
import json
import os
from dataclasses import replace
from time import monotonic, sleep
from unittest.mock import Mock

import pytest

from thorlabs_pax import Flag, Limits, Mode
from thorlabs_pax.demo import Demo

tk = pytest.importorskip("tkinter")
from thorlabs_pax.gui import (
    Dashboard,
    apply_settings,
    dbm_text,
    end_session,
    export,
    validate_settings,
)


def test_temporary_mode_cleanup():
    meter = Mock()
    end_session(meter, False)
    meter.set_mode.assert_not_called()
    meter.set_mode.side_effect = RuntimeError("unavailable")
    with pytest.raises(RuntimeError, match="unavailable"):
        end_session(meter, True)
    meter.set_mode.assert_called_once_with(Mode.IDLE)
    assert meter.close.call_count == 2


@pytest.mark.parametrize(
    ("watts", "value"),
    [
        (0.0012, "+0.79 dBm"),
        (0.0003, "-5.23 dBm"),
        (0, ""),
        (-1e-7, ""),
        (float("nan"), ""),
        (1e-10, ""),
    ],
)
def test_power_conversion(watts, value):
    assert dbm_text(watts) == value


def test_settings_and_partial_failure():
    d = Demo()
    s = d.settings
    meter = Mock()
    meter.settings.return_value = s
    args = validate_settings(s, "850", "F1024", "100", "Auto", "")
    current, error = apply_settings(meter, s, *args)
    assert current == s and not error
    assert len(meter.mock_calls) == 1
    meter.set_basic_rate_hz.side_effect = ValueError("unsupported")
    current, error = apply_settings(meter, s, 900, Mode.F512, 125, None)
    assert "unsupported" in error
    meter.set_wavelength_nm.assert_called_once_with(900)
    assert meter.settings.call_count == 2


@pytest.mark.parametrize(
    ("nm", "hz", "power"), [("300", "100", "1"), ("850", "nan", "2"), ("850", "90", "0")]
)
def test_validate(nm, hz, power):
    with pytest.raises(ValueError):
        validate_settings(Demo().settings, nm, "F512", hz, "Manual", power)


@pytest.fixture
def dashboard():
    # Finalize old Tcl interpreters on their owning thread before starting a worker.
    gc.collect()
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    d = Dashboard(root, "VIRTUAL")
    yield d
    d.close()


@pytest.mark.parametrize("fail", [False, True])
def test_prepare_before_starting_and_on_reconnect(dashboard, monkeypatch, fail):
    meter = Mock()
    state = replace(Demo().settings, mode=Mode.IDLE)
    calls = []

    def prepare(device):
        assert device is meter
        calls.append("verify")
        if fail:
            raise RuntimeError("readback failed")
        return state

    meter.set_mode.side_effect = lambda mode: calls.append(mode)
    meter.settings.return_value = replace(state, mode=Mode.F1024)
    meter.identity = Demo.identity
    monkeypatch.setattr("thorlabs_pax.gui.PAX", lambda resource: meter)
    monkeypatch.setattr(dashboard, "submit", lambda task, done: done(task()))
    dashboard.prepare_device = prepare
    dashboard.start_if_idle = True
    if fail:
        with pytest.raises(RuntimeError, match="readback failed"):
            dashboard.toggle_connection()
        meter.close.assert_called_once()
        assert calls == ["verify"] and dashboard.meter is None
    else:
        dashboard.toggle_connection()
        dashboard.toggle_connection()
        dashboard.toggle_connection()
        assert calls == ["verify", Mode.F1024, Mode.IDLE, "verify", Mode.F1024]


def test_dark_trace_is_not_accepted(dashboard, tmp_path):
    d = Demo()
    limits = Limits(850)
    r = replace(
        d.check(limits).require(),
        stokes_w=(2e-10, 0, 0, 0),
        input_min=0.0001,
        input_max=0.001,
        azimuth_rad=float("nan"),
    )
    report = limits.evaluate(d.settings, r)
    dashboard.sphere.display(report)
    dashboard.append(report, limits, True)
    assert dashboard.history[0] == r
    assert not dashboard.sphere.trail
    assert "0.2 nW" in dashboard.power["text"]
    assert dashboard.dbm["text"] == ""
    assert "outside dynamic range" in dashboard.power_state["text"]
    path = tmp_path / "dark.jsonl"
    export(path, d.identity, dashboard.rows)
    row = json.loads(path.read_text().splitlines()[1])
    assert row["reading"]["azimuth_rad"] == "nan"
    assert row["ok"] is False
    with pytest.raises(FileExistsError):
        export(path, d.identity, dashboard.rows)


def test_display_and_export_same_scan_power(dashboard):
    d = Demo()
    limits = Limits(850)
    r = replace(d.check(limits).require(), total_power_w=12e-6, input_min=0, input_max=1)
    dashboard.append(limits.evaluate(d.settings, r), limits, True)
    assert dashboard.power["text"] == "12 µW"
    assert "100 µW" in dashboard.input_levels["text"]
    assert dashboard.rows[-1]["reading"]["total_power_w"] == 12e-6
    for total, s0 in ((0.003, 1e-6), (1e-6, 0.003)):
        high = replace(r, total_power_w=total, stokes_w=(s0, 0, 0, 0))
        dashboard.show_power(d.settings, high)
        assert "1.995 mW" in dashboard.alarm_text["text"]


def test_alignment_peak(dashboard):
    meter = Demo()
    limits = Limits(850)
    settings = replace(meter.settings, power_range_w=2e-3)
    base = replace(meter.check(limits).require(), misalignment_pct=7)
    dashboard.identity = meter.identity
    for auto, state in [(True, "ON"), (False, "OFF")]:
        dashboard.update_settings(replace(settings, autorange=auto))
        assert f"Autorange {state}" in dashboard.info["text"]

    def sample(watts, flags=Flag.AUTORANGE):
        r = replace(base, total_power_w=watts, flags=flags)
        report = limits.evaluate(settings, r)
        assert not report.ok  # Still trying to align the beam
        dashboard.append(report, limits, True)

    sample(120e-6)
    for flag in (Flag.OVERFLOW, Flag.GAIN_SWITCH, Flag.RANGING, Flag.MOTOR_MISSING):
        sample(500e-6, Flag.AUTORANGE | flag)
        assert dashboard.peak_w == 120e-6 and "%" not in dashboard.peak["text"]
    sample(3e-3)
    sample(60e-6)
    assert "50.0%" in dashboard.peak["text"]
    dashboard.reset_peak()
    assert dashboard.saved_alarm and dashboard.peak_w is None
    sample(40e-6)
    assert "100.0%" in dashboard.peak["text"]


def test_high_power_warning_latches(dashboard):
    d = Demo()
    r = d.check(Limits(850)).require()
    high = replace(r, stokes_w=(0.012, 0.012, 0, 0))
    dashboard.show_power(d.settings, high)
    assert "10 mW" in dashboard.alarm_text["text"]
    assert dashboard.dbm["text"] == ""
    assert dashboard.alarm.winfo_manager() == "pack"
    dashboard.acknowledge()
    assert dashboard.saved_alarm
    dashboard.show_power(d.settings, r)
    assert "Previous" in dashboard.alarm_text["text"]
    assert "cleared" in dashboard.alarm_text["text"] and dashboard.dbm["text"] == "-10.00 dBm"
    dashboard.acknowledge()
    assert not dashboard.saved_alarm and not dashboard.alarm.winfo_manager()


@pytest.mark.skipif(not os.getenv("PAX_TEST_VIRTUAL"), reason="optional TLPAX integration")
def test_settings_dialog_and_live_measurements(dashboard):
    d = dashboard

    def pump():
        deadline = monotonic() + 8
        while d.busy:
            d.root.update()
            sleep(0.01)
            assert monotonic() < deadline

    d.toggle_connection()
    pump()
    assert "virtual" in d.identity.model.lower()
    d.configure()
    dialog = next(w for w in d.root.winfo_children() if isinstance(w, tk.Toplevel))
    dialog.withdraw()
    children = dialog.winfo_children()[0].winfo_children()
    fields = [w for w in children if w.winfo_class() in ("TEntry", "TCombobox")]
    fields[0].delete(0, "end")
    fields[0].insert(0, "1550")
    fields[1].set("F1024")
    fields[2].delete(0, "end")
    fields[2].insert(0, "80")
    next(
        w for w in children if w.winfo_class() == "TButton" and w["text"] == "Apply and verify"
    ).invoke()
    pump()
    assert d.settings.wavelength_nm == 1550 and d.settings.basic_rate_hz == 80
    d.single()
    pump()
    assert d.count == 1 and d.rows[-1]["wavelength_checked"] is False
    d.expected.set("1510")
    d.preflight()
    pump()
    assert "failed" in d.notice["text"]
    d.expected.set("1550")
    d.preflight()
    pump()
    assert "passed" in d.notice["text"]
    assert (
        d.count == 2 and d.rows[1]["reading"]["half_turns"] > d.rows[0]["reading"]["half_turns"]
    )
    d.toggle_connection()
    pump()
    assert d.meter is None
    assert d.power["text"] == "No live reading"
