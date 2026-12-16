"""Single-owner, blocking acquisition API."""

from __future__ import annotations

from math import isclose, isfinite
from time import monotonic, sleep

from .driver import Driver
from .model import Check, Limits, Mode, PaxError, Reading, Settings


def discover(*, dll=None) -> list[str]:
    return Driver(dll).resources()


def _wavelength_scale(low, high):
    # The driver help uses metres, the header and some sessions use nm.
    if 1e-7 <= low < high <= 1e-5:
        return 1e9
    if 100 <= low < high <= 10000:
        return 1
    raise PaxError(f"Cannot determine units for wavelength limits {low}, {high}")


class PAX:
    """Open one instrument without requesting reset. Use as a context manager."""

    def __init__(self, resource: str | None = None, *, dll=None):
        self._driver = Driver(dll)
        self._handle = self._driver.open(resource)
        try:
            self.identity = self._driver.identify(self._handle)
            limits = self._call("getWavelengthLimits")
            self._scale = _wavelength_scale(*limits)
            self.limits_nm = tuple(round(x * self._scale, 6) for x in limits)
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self._handle:
            h, self._handle = self._handle, None
            self._driver.call("close", h)

    def _call(self, name, *args):
        if not self._handle:
            raise PaxError("Session closed")
        return self._driver.call(name, self._handle, *args)

    def settings(self) -> Settings:
        return Settings(
            round(self._call("getWavelength") * self._scale, 6),
            self.limits_nm,
            Mode(self._call("getMeasurementMode")),
            self._call("getBasicScanRate"),
            bool(self._call("getPowerAutoRange")),
            self._call("getPowerRange"),
        )

    def _set_checked(self, field, value, limits=None, scale=1):
        if limits and not limits[0] <= value <= limits[1]:
            raise ValueError(f"{field} must be in {limits}")
        self._call("set" + field, value / scale if limits else value)
        # Physical instruments can return the previous setting immediately after a write.
        deadline = monotonic() + 1.0
        while True:
            actual = self._call("get" + field) * scale
            if isclose(value, actual, rel_tol=1e-6):
                return
            if monotonic() >= deadline:
                raise PaxError(f"{field} readback {actual} differs from {value}")
            sleep(0.03)

    def set_wavelength_nm(self, value: float):
        self._set_checked("Wavelength", value, self.limits_nm, self._scale)

    def set_mode(self, mode: Mode):
        self._set_checked("MeasurementMode", Mode(mode))

    def set_basic_rate_hz(self, value: float):
        self._set_checked("BasicScanRate", value, self._call("getBasicScanRateLimits"))

    def set_autorange(self, enabled: bool):
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be bool")
        self._set_checked("PowerAutoRange", enabled)

    def set_power_range_w(self, value: float) -> float:
        """Select a discrete range (disables autorange). Return the actual range."""
        low, high = self._call("getPowerRangeLimits")
        if not low <= value <= high or value <= 0:
            raise ValueError(f"power range must be between {low} and {high} W")
        self.set_autorange(False)
        self._call("setPowerRange", value)
        actual = self._call("getPowerRange")
        if self._call("getPowerAutoRange") or not actual >= value * (1 - 1e-6):
            raise PaxError(f"Unexpected manual power range {actual} W")
        return actual

    def _fresh(self, mode: Mode, timeout_s: float) -> Reading:
        if not isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be finite and positive")
        if not mode:
            raise PaxError("Idle. Select an active measurement mode first.")
        deadline = monotonic() + timeout_s
        baseline = None
        while monotonic() < deadline:
            r = self._driver.latest(self._handle)
            if r is not None:
                if baseline is None:
                    baseline = r.half_turns
                # Skip the scan in progress at entry too. Allow 32-bit wrap, reject resets.
                delta = (r.half_turns - baseline) & 0xFFFFFFFF
                if delta >= 2**31:
                    raise PaxError("Device half-turn counter went backwards")
                if delta >= 2 * mode.half_turns:
                    return r
            sleep(0.003)
        raise TimeoutError("No fresh PAX scan. Check mode, motor and USB connection.")

    def read(self, *, timeout_s=5.0) -> Reading:
        """Return a fresh reading without applying experiment limits."""
        return self._fresh(Mode(self._call("getMeasurementMode")), timeout_s)

    def check(self, limits: Limits, *, timeout_s=5.0) -> Check:
        """Check settings before acquisition and again before accepting a sample."""
        before = self.settings()
        issues = limits.settings_issues(before)
        if issues:
            return Check(before, None, tuple(issues))
        reading = self._fresh(before.mode, timeout_s)
        after = self.settings()
        report = limits.evaluate(after, reading)
        if (before.wavelength_nm, before.mode, before.basic_rate_hz, before.autorange) != (
            after.wavelength_nm,
            after.mode,
            after.basic_rate_hz,
            after.autorange,
        ):
            return Check(
                after, reading, (*report.issues, "settings changed during acquisition")
            )
        return report
