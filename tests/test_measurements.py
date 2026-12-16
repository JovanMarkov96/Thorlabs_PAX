from dataclasses import replace
from math import hypot, nan

import pytest

from thorlabs_pax import Angles, Flag, Limits, Mode, QualityError
from thorlabs_pax.demo import Demo, grid

limits = Limits(850)
device = Demo()
sample = device.check(limits).require()


@pytest.mark.parametrize(
    "changes",
    [
        {"misalignment_pct": 2},
        {"misalignment_pct": -0.1},
        {"misalignment_pct": nan},
        {"dop": 0},
        {"dop": 1.2},
        {"azimuth_rad": nan},
        {"warnings": (123,)},
        {"stokes_w": (1e-9, 0, 0, 0)},
        {"stokes_w": (0.003, 0, 0, 0)},
        {"sop": (0, 0, 0)},
        {"flags": Flag.OVERFLOW | Flag.AUTORANGE},
        {"flags": Flag.OUT_OF_SYNC},
        {"flags": Flag.GAIN_SWITCH},
        {"flags": Flag(1 << 31)},
    ],
)
def test_reject(changes):
    report = limits.evaluate(device.settings, replace(sample, **changes))
    assert not report.ok and report.issues
    with pytest.raises(QualityError) as exc:
        report.require()
    assert exc.value.check is report


def test_informational_flags_and_tolerance():
    r = replace(
        sample, flags=Flag.AUTORANGE | Flag.TRIMMED | Flag.EXTERNAL_POWER, misalignment_pct=1.99
    )
    assert limits.evaluate(replace(device.settings, wavelength_nm=850.05), r).ok
    assert not limits.evaluate(replace(device.settings, wavelength_nm=850.5), r).ok
    assert not limits.evaluate(replace(device.settings, mode=Mode.IDLE), r).ok
    assert not Limits(850, min_dop=0.95).evaluate(device.settings, replace(r, dop=0.94)).ok


@pytest.mark.parametrize(
    "kwargs",
    [
        {"expected_nm": nan},
        {"tolerance_nm": -1},
        {"min_power_w": 1},
        {"min_dop": nan},
        {"max_misalignment_pct": 0},
    ],
)
def test_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        replace(limits, **kwargs)


def test_grid_and_convention():
    d = Demo()

    def sop(h, q):
        d.move(Angles(h, q))
        return d.check(limits).require().sop

    assert sop(0, 0) == pytest.approx((1, 0, 0))
    assert sop(45, 0) == pytest.approx((-1, 0, 0))
    assert sop(22.5, 0) == pytest.approx((0, 0, 1))
    assert sop(0, 45) == pytest.approx((0, 0, -1))
    assert sop(22.5, 45) == pytest.approx((0, 1, 0))
    points = list(grid())
    assert len(set(points)) == 648
    for point in points:
        assert hypot(*sop(point.hwp_deg, point.qwp_deg)) == pytest.approx(1)


@pytest.mark.parametrize(
    ("power", "flag", "expected"),
    [
        (1e-7, Flag.AUTORANGE, None),
        (10**-2.7, Flag.AUTORANGE, None),
        (0.002, Flag.AUTORANGE, "Above +3 dBm"),
        (0.010, Flag.AUTORANGE, "10 mW dynamic limit"),
        (0.012, Flag.AUTORANGE, "10 mW dynamic limit"),
        (1e-6, Flag.OVERFLOW, "ADC overload"),
        (nan, Flag.OVERFLOW, "ADC overload"),
    ],
)
def test_power_limits(power, flag, expected):
    settings = replace(device.settings, power_range_w=0.020)
    reading = replace(sample, stokes_w=(power, power, 0, 0), flags=flag)
    report = replace(limits, max_power_w=0.05).evaluate(settings, reading)
    if expected:
        assert not report.ok and expected in report.issues[0]
    else:
        assert report.ok


def test_above_selected_detector_range():
    report = limits.evaluate(replace(device.settings, power_range_w=1e-6), sample)
    assert not report.ok and "detector range" in report.issues[0]
