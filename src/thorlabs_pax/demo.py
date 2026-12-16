"""Ideal linear input followed by an HWP and a QWP. No hardware access."""

from math import asin, atan2, cos, radians, sin

from .model import Flag, Identity, Limits, Mode, Reading, Settings
from .scan import Angles


def grid(step_deg: int = 5):
    """Serpentine grid over one period of each ideal waveplate."""
    if type(step_deg) is not int or step_deg <= 0:
        raise ValueError("step_deg must be a positive integer")
    angles = range(0, 90, step_deg)
    for i, q in enumerate(range(0, 180, step_deg)):
        for h in angles if i % 2 == 0 else reversed(angles):
            yield Angles(h, q)


class Demo:
    identity = Identity("Simulation", "Ideal HWP + QWP", "virtual", "-", "-", "-")

    def __init__(self, wavelength_nm=850.0):
        self.settings = Settings(wavelength_nm, (600, 1080), Mode.F1024, 100, True, 0.001)
        self.angles = Angles(0, 0)
        self.count = 0

    def move(self, target):
        self.angles = target
        return target

    def check(self, limits: Limits):
        self.count += 2
        q = 2 * radians(self.angles.qwp_deg)
        phase = 4 * radians(self.angles.hwp_deg) - q
        sop = (cos(phase) * cos(q), cos(phase) * sin(q), sin(phase))
        power = 0.0001
        reading = Reading(
            self.count,
            self.count * 10,
            Flag.AUTORANGE,
            0.4,
            atan2(sop[1], sop[0]) / 2,
            asin(sop[2]) / 2,
            1,
            abs(cos(phase)),
            abs(sop[2]),
            (power, *(power * x for x in sop)),
            sop,
        )
        return limits.evaluate(self.settings, reading)
