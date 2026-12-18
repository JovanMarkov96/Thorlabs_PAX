import os
from dataclasses import replace
from unittest.mock import Mock, call

import pytest

from thorlabs_pax import PAX, DriverError, Limits, Mode, PaxError
from thorlabs_pax.__main__ import main
from thorlabs_pax.demo import Demo
from thorlabs_pax.device import _wavelength_scale
from thorlabs_pax.driver import Driver


@pytest.fixture
def instrument(monkeypatch):
    driver = Mock()
    driver.open.return_value = 12
    driver.call.return_value = (600e-9, 1080e-9)
    monkeypatch.setattr("thorlabs_pax.device.Driver", lambda dll: driver)
    return PAX(), driver


def test_units_and_readback(instrument):
    pax, d = instrument
    assert pax.limits_nm == (600, 1080)
    assert _wavelength_scale(600, 1080) == 1
    with pytest.raises(PaxError):
        _wavelength_scale(0.6, 1.08)
    with pytest.raises(ValueError):
        pax.set_wavelength_nm(1090)
    d.call.return_value = 850e-9
    pax.set_wavelength_nm(850)
    d.call.assert_any_call("setWavelength", 12, 850e-9)
    with pytest.raises(PaxError, match="readback"):
        pax.set_wavelength_nm(870)
    pax.close()
    pax.close()
    assert d.call.call_args_list.count(call("close", 12)) == 1
    with pytest.raises(PaxError, match="closed"):
        pax.settings()


def test_no_ambiguous_selection():
    d = Driver.__new__(Driver)
    for resources in ([], ["one", "two"]):
        d.resources = Mock(return_value=resources)
        with pytest.raises(PaxError):
            d.open(None)


def test_delayed_mode_readback_only_writes_once(instrument):
    pax, driver = instrument
    driver.call.side_effect = [(), Mode.IDLE, Mode.F1024]
    pax.set_mode(Mode.F1024)
    assert driver.call.call_args_list[-3:] == [
        call("setMeasurementMode", 12, Mode.F1024),
        call("getMeasurementMode", 12),
        call("getMeasurementMode", 12),
    ]


def test_total_and_stokes_use_the_same_scan():
    driver = Driver.__new__(Driver)
    replies = {
        "getLatestScan": 37,
        "getWaveplateCount": 8,
        "getTimeStamp": 202,
        "getFlags": 0,
        "getSaturation": (0.1, 0.2, 0),
        "getPower": (6e-6, 5e-6, 1e-6),
        "getMisalignment": 0.2,
        "getPolarization": (0, 0),
        "getDOP": (5 / 6, 5 / 6, 0),
        "getStokes": (7e-6, 5e-6, 0, 0),
        "getStokesNormalized": (1, 0, 0),
        "releaseScan": (),
    }

    def query(name, handle, *args, **kwargs):
        assert handle == 12 and args == (() if name == "getLatestScan" else (37,))
        return replies.pop(name)

    driver.call = query
    r = driver.latest(12)
    assert not replies and r.power_w == 6e-6 and r.stokes_w[0] == 7e-6
    assert r.polarized_power_w == 5e-6 and r.unpolarized_power_w == 1e-6


def test_release_after_failure():
    d = Driver.__new__(Driver)
    d.call = Mock(side_effect=[37, 8, 202, RuntimeError("sensor"), ()])
    with pytest.raises(RuntimeError, match="sensor"):
        d.latest(12)
    d.call.assert_called_with("releaseScan", 12, 37)
    d.call = Mock(side_effect=DriverError("getLatestScan", 0xBFFC0905, "no scan"))
    assert d.latest(12) is None
    d.call = Mock(return_value=0)
    with pytest.raises(PaxError, match="Empty"):
        d.latest(12)


@pytest.mark.parametrize(
    "mode,counts",
    [(Mode.H512, [5, 5, 6, 7]), (Mode.D2048, [8, 12, 16]), (Mode.F512, [0xFFFFFFFE, 0, 2])],
)
def test_skip_stale_and_in_flight(instrument, mode, counts):
    p, d = instrument
    d.call.return_value = mode
    sample = Demo().check(Limits(850)).require()
    d.latest.side_effect = [None] + [replace(sample, half_turns=i) for i in counts]
    assert p.read().half_turns == counts[-1]


def test_timeout_and_reset(instrument):
    p, d = instrument
    d.call.return_value = Mode.H512
    r = Demo().check(Limits(850)).require()
    d.latest.return_value = r
    with pytest.raises(TimeoutError):
        p.read(timeout_s=0.02)
    d.latest.side_effect = [r, replace(r, half_turns=0)]
    with pytest.raises(PaxError, match="backwards"):
        p.read()


def test_settings_change(instrument):
    p, _ = instrument
    s = Demo().settings
    p.settings = Mock(side_effect=[s, replace(s, mode=Mode.D512)])
    p._fresh = Mock(return_value=Demo().check(Limits(850)).require())
    assert not p.check(Limits(850)).ok
    p.settings = Mock(return_value=s)
    assert p.check(Limits(900)).reading is None
    assert p._fresh.call_count == 1


def test_cli(monkeypatch, capsys):
    monkeypatch.setattr("thorlabs_pax.__main__.PAX", lambda r: MockContext())
    assert main(["check", "--expected-nm", "850"]) == 0
    assert main(["check", "--expected-nm", "900"]) == 2
    assert "wavelength" in capsys.readouterr().out


class MockContext:
    def __enter__(self):
        return Demo()

    def __exit__(self, *args):
        pass


@pytest.mark.skipif(not os.getenv("PAX_TEST_VIRTUAL"), reason="optional TLPAX integration")
def test_official_virtual_session():
    with PAX("VIRTUAL") as pax:
        assert "virtual" in pax.identity.model.lower()
        pax.set_mode(Mode.D2048)
        pax.set_basic_rate_hz(80)
        pax.set_wavelength_nm(1550)
        assert pax.set_power_range_w(0.001) >= 0.001
        pax.set_autorange(True)
        assert pax.check(Limits(850)).reading is None
        first = pax.check(Limits(1550)).require()
        second = pax.check(Limits(1550)).require()
        assert second.half_turns > first.half_turns
        assert first.power_w > 0
        assert first.total_power_w == first.power_w
        assert first.power_w == pytest.approx(
            first.polarized_power_w + first.unpolarized_power_w
        )
