import json
from dataclasses import replace

import pytest

from thorlabs_pax import Angles, Limits, QualityError, scan
from thorlabs_pax.demo import Demo

limits = Limits(850)
targets = [Angles(10, 20), Angles(20, 30)]


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_bad_preflight_never_moves(tmp_path):
    path = tmp_path / "bad.jsonl"
    calls = []
    with pytest.raises(QualityError, match="wavelength"):
        list(scan(Demo(910), targets, calls.append, limits, log=path, stop_on_error=False))
    assert not calls
    assert [r["event"] for r in rows(path)] == ["start", "preflight", "aborted"]


def test_repeats_and_readback(tmp_path):
    path = tmp_path / "scan.jsonl"
    d = Demo()

    def move(a):
        return d.move(replace(a, hwp_deg=a.hwp_deg + 0.01))

    points = list(scan(d, targets, move, limits, repeats=2, log=path))
    assert [(p.index, p.repeat) for p in points] == [(0, 0), (0, 1), (1, 0), (1, 1)]
    assert len({p.check.reading.half_turns for p in points}) == 4
    assert rows(path)[3]["actual"]["hwp_deg"] == 10.01
    assert rows(path)[3]["target"]["hwp_deg"] == 10
    assert rows(path)[-1]["event"] == "complete"
    with pytest.raises(FileExistsError):
        list(scan(d, targets, move, limits, log=path))


def test_rejection_recorded_before_abort(tmp_path):
    path = tmp_path / "scan.jsonl"

    class BadAlignment(Demo):
        def check(self, limits):
            report = super().check(limits)
            if self.count == 2:
                return report
            return limits.evaluate(
                self.settings, replace(report.reading, misalignment_pct=float("nan"))
            )

    d = BadAlignment()
    with pytest.raises(QualityError, match="misalignment"):
        list(scan(d, targets, d.move, limits, log=path))
    assert d.angles == targets[0]
    assert rows(path)[-2]["check"]["reading"]["misalignment_pct"] == "nan"
    assert not rows(path)[-2]["ok"]
    assert rows(path)[-1]["event"] == "aborted"
    d = BadAlignment()
    assert [p.check.ok for p in scan(d, targets, d.move, limits, stop_on_error=False)] == [
        False,
        False,
    ]


def test_move_exception(tmp_path):
    path = tmp_path / "scan.jsonl"

    def fail(a):
        raise TimeoutError("motion")

    with pytest.raises(TimeoutError):
        list(scan(Demo(), targets, fail, limits, log=path))
    assert [r["event"] for r in rows(path)] == ["start", "preflight", "move", "aborted"]
