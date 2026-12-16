"""A generic scan. Run directly to simulate, or pass a PAX and blocking motion callback."""

from thorlabs_pax import Limits, scan
from thorlabs_pax.demo import Demo, grid


def calibrate(polarimeter, move_both, expected_nm, output, display=None):
    limits = Limits(expected_nm, tolerance_nm=0.1, min_dop=0.95)
    for point in scan(
        polarimeter, grid(step_deg=15), move_both, limits, settle_s=0.05, repeats=3, log=output
    ):
        if display:
            display(point.check, point.actual or point.target)
        print(point.index, point.repeat, point.actual, point.check.require().sop)


if __name__ == "__main__":
    device = Demo()
    calibrate(device, device.move, 850, "simulated.jsonl")
