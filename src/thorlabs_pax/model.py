"""Immutable device and measurement records. All angles from the PAX are radians."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum, IntFlag
from math import hypot, isclose, isfinite, isnan


class PaxError(RuntimeError):
    """A device, acquisition or quality check failed."""


# PAX1000 user guide, Table 1. Optical power at the input aperture.
POLARIZATION_MIN_W = 1e-7
POLARIZATION_MAX_W = 10 ** (-2.7)
DYNAMIC_MIN_W = 1e-9
DYNAMIC_MAX_W = 0.010


class Mode(IntEnum):
    IDLE = 0
    H512 = 1
    H1024 = 2
    H2048 = 3
    F512 = 4
    F1024 = 5
    F2048 = 6
    D512 = 7
    D1024 = 8
    D2048 = 9

    @property
    def half_turns(self):
        return (0, 1, 2, 4)[(int(self) + 2) // 3]


class Flag(IntFlag):
    SLOW = 1 << 0
    FAST = 1 << 1
    UNDERRUN = 1 << 2
    OVERFLOW = 1 << 3
    COLD = 1 << 4
    HOT = 1 << 5
    USB_LOW = 1 << 6
    USB_CURRENT = 1 << 7
    GAIN_SWITCH = 1 << 8
    AUTORANGE = 1 << 9
    RANGING = 1 << 10
    OUT_OF_SYNC = 1 << 11
    EXTERNAL_POWER = 1 << 12
    TRIMMED = 1 << 16
    MOTOR_LOCK = 1 << 20
    MOTOR_CURRENT = 1 << 21
    MOTOR_HOT = 1 << 23
    CURRENT_LIMIT = 1 << 24
    ABNORMAL_SPEED = 1 << 25
    ABNORMAL_KT = 1 << 26
    MOTOR_MISSING = 1 << 27
    STUCK_OPEN = 1 << 28
    STUCK_CLOSED = 1 << 29


@dataclass(frozen=True)
class Identity:
    manufacturer: str
    model: str
    serial: str
    firmware: str
    driver: str
    calibration: str


@dataclass(frozen=True)
class Settings:
    wavelength_nm: float
    limits_nm: tuple[float, float]
    mode: Mode
    basic_rate_hz: float
    autorange: bool
    power_range_w: float

    @property
    def sample_rate_hz(self):
        return self.basic_rate_hz / self.mode.half_turns if self.mode else 0.0


@dataclass(frozen=True)
class Reading:
    half_turns: int
    timestamp_ms: int
    flags: Flag
    misalignment_pct: float
    azimuth_rad: float
    ellipticity_rad: float
    dop: float
    dolp: float
    docp: float
    stokes_w: tuple[float, float, float, float]
    sop: tuple[float, float, float]
    warnings: tuple[int, ...] = ()
    input_min: float | None = None
    input_max: float | None = None
    total_power_w: float | None = None
    polarized_power_w: float | None = None
    unpolarized_power_w: float | None = None

    @property
    def power_w(self):
        """TLPAX optical power in W. Legacy records and simulations only have S0."""
        return self.stokes_w[0] if self.total_power_w is None else self.total_power_w


def power_alert(settings: Settings, reading: Reading) -> str:
    """Highest-priority high-power warning, independent of user-defined limits."""
    # Preserve high-power alarms from either channel if their values disagree.
    power = max(
        (p for p in (reading.power_w, reading.stokes_w[0]) if not isnan(p)), default=0.0
    )
    if power >= DYNAMIC_MAX_W:
        return "At or above 10 mW dynamic limit. Attenuate input immediately."
    if reading.flags & Flag.OVERFLOW:
        return "ADC overload. Attenuate input. The displayed power may be too low."
    if power > POLARIZATION_MAX_W:
        return "Above +3 dBm (1.995 mW). Attenuate for accurate polarization."
    if settings.power_range_w > 0 and power > settings.power_range_w:
        return "Above selected detector range. Check attenuation and autorange."
    return ""


@dataclass(frozen=True)
class Check:
    settings: Settings
    reading: Reading | None
    issues: tuple[str, ...]

    @property
    def ok(self):
        return self.reading is not None and not self.issues

    def require(self) -> Reading:
        if not self.ok:
            raise QualityError(self)
        return self.reading


class QualityError(PaxError):
    def __init__(self, check: Check):
        self.check = check
        super().__init__(", ".join(check.issues) or "no measurement")


@dataclass(frozen=True)
class Limits:
    expected_nm: float
    tolerance_nm: float = 0.1
    max_misalignment_pct: float = 2.0
    min_power_w: float = POLARIZATION_MIN_W
    max_power_w: float = POLARIZATION_MAX_W
    min_dop: float = 0.0
    max_dop: float = 1.02

    def __post_init__(self):
        if not all(isfinite(x) for x in vars(self).values()):
            raise ValueError("limits must be finite")
        if not (
            self.expected_nm > 0
            and self.tolerance_nm >= 0
            and 0 < self.max_misalignment_pct <= 100
            and 0 <= self.min_power_w < self.max_power_w
            and 0 <= self.min_dop <= 1
            and self.min_dop <= self.max_dop
        ):
            raise ValueError("invalid measurement limits")

    def settings_issues(self, s: Settings) -> list[str]:
        issues = []
        low, high = s.limits_nm
        if not low <= self.expected_nm <= high:
            issues.append(f"expected wavelength outside {low:g} to {high:g} nm")
        if not low <= s.wavelength_nm <= high or not isclose(
            s.wavelength_nm, self.expected_nm, abs_tol=self.tolerance_nm, rel_tol=0
        ):
            issues.append(
                f"wavelength {s.wavelength_nm:g} nm, expected {self.expected_nm:g} nm"
            )
        if not s.mode:
            issues.append("idle measurement mode")
        if not isfinite(s.basic_rate_hz) or s.basic_rate_hz <= 0:
            issues.append("invalid basic scan rate")
        if not isfinite(s.power_range_w) or s.power_range_w <= 0:
            issues.append("invalid power range")
        return issues

    def power_issues(self, settings: Settings, reading: Reading) -> list[str]:
        """Checks for alignment power, independent of the polarization fit."""
        issues = self.settings_issues(settings)
        r = reading
        alert = power_alert(settings, r)
        if alert:
            issues.append(alert)
        bad = int(r.flags) & ~int(Flag.AUTORANGE | Flag.EXTERNAL_POWER | Flag.TRIMMED)
        if bad:
            labels = [flag.name for flag in Flag if bad & flag]
            issues.append(f"scan flags {bad:#x} {' '.join(labels)}")
        if r.warnings:
            issues.append(f"driver warnings {r.warnings}")
        if not alert and (
            not self.min_power_w <= r.power_w <= self.max_power_w or r.power_w <= 0
        ):
            issues.append(f"power {r.power_w:g} W")
        return issues

    def evaluate(self, settings: Settings, reading: Reading) -> Check:
        issues = self.power_issues(settings, reading)
        r = reading
        if not all(
            isfinite(x)
            for x in (
                *r.stokes_w,
                r.power_w,
                *r.sop,
                r.azimuth_rad,
                r.ellipticity_rad,
                r.dop,
                r.dolp,
                r.docp,
                r.misalignment_pct,
            )
        ):
            issues.append("non-finite measurement")
        if not 0 <= r.misalignment_pct < self.max_misalignment_pct:
            issues.append(f"misalignment {r.misalignment_pct:g}%")
        if not self.min_dop <= r.dop <= self.max_dop or r.dop <= 0:
            issues.append(f"DoP {r.dop:g}")
        if not isclose(hypot(*r.sop), 1, abs_tol=1e-3):
            issues.append("invalid SOP unit vector")
        return Check(settings, r, tuple(issues))
