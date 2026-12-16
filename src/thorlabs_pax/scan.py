"""Generic, synchronous waveplate scans with append-as-you-go records."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from time import sleep
from typing import Protocol

from .model import Check, Identity, Limits


@dataclass(frozen=True)
class Angles:
    hwp_deg: float
    qwp_deg: float

    def __post_init__(self):
        if not all(isfinite(v) for v in (self.hwp_deg, self.qwp_deg)):
            raise ValueError("angles must be finite")


@dataclass(frozen=True)
class Point:
    index: int
    repeat: int
    target: Angles
    actual: Angles | None
    check: Check
    utc: str


class Instrument(Protocol):
    identity: Identity

    def check(self, limits: Limits) -> Check: ...


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _clean(obj):
    # Preserve a rejected row in strict JSON even when the sensor returned NaN.
    if isinstance(obj, float) and not isfinite(obj):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (tuple, list)):
        return [_clean(v) for v in obj]
    return obj


def scan(
    device: Instrument,
    targets: Iterable[Angles],
    move: Callable[[Angles], Angles | None],
    limits: Limits,
    *,
    settle_s: float = 0,
    repeats: int = 1,
    log: str | Path | None = None,
    stop_on_error: bool = True,
) -> Iterator[Point]:
    """Move must block until both mounts stop. Return encoder angles if available.

    Always enforce preflight. With stop_on_error=False, yield rejected readings
    too. Transport errors, failed moves and logging failures always stop the run.
    """
    if not isfinite(settle_s) or settle_s < 0 or type(repeats) is not int or repeats < 1:
        raise ValueError("invalid settling time or repeat count")
    with Path(log).open("x", encoding="utf8") if log is not None else nullcontext() as stream:

        def record(event, **data):
            if stream:
                row = {"event": event, "utc": _utc(), **data}
                stream.write(json.dumps(_clean(row), allow_nan=False) + "\n")
                stream.flush()

        record(
            "start",
            schema=1,
            identity=asdict(device.identity),
            limits=asdict(limits),
            repeats=repeats,
            settle_s=settle_s,
            stop_on_error=stop_on_error,
        )
        index = None
        try:
            initial = device.check(limits)
            record("preflight", check=asdict(initial), ok=initial.ok)
            initial.require()
            for index, target in enumerate(targets):
                if not isinstance(target, Angles):
                    raise TypeError("targets must contain Angles")
                record("move", index=index, target=asdict(target))
                actual = move(target)
                if actual is not None and not isinstance(actual, Angles):
                    raise TypeError("move must return Angles or None")
                sleep(settle_s)
                for repeat in range(repeats):
                    report = device.check(limits)
                    point = Point(index, repeat, target, actual, report, _utc())
                    record("sample", **asdict(point), ok=report.ok)
                    if stop_on_error:
                        report.require()
                    yield point
        except BaseException as error:
            record("aborted", index=index, reason=type(error).__name__, detail=str(error))
            raise
        record("complete")
