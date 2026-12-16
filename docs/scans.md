# Scans and the live display

The demo assumes horizontal linear input, ideal retarders, and zero azimuth offsets. With HWP angle h and QWP angle q, it uses the unit direction

```text
(cos(4h − 2q) cos(2q), cos(4h − 2q) sin(2q), sin(4h − 2q))
```

This fixes the simulator's sign convention. Instrument readings come directly from TLPAX. Determine the physical axis offsets, order and handedness before comparing them. A grid may contain several settings for the same state. Keep all observations and their approach directions in scan order.

## Live acquisition

The following adapter takes a user-supplied blocking movement callback, an iterable of `Angles` and an explicit instrument resource. The worker opens the PAX, checks the beam and then calls the movement function. Construct any thread-affine motor objects on that worker too.

```python
from thorlabs_pax import Limits, PAX, scan
from thorlabs_pax.viewer import monitor


def show_scan(resource, move_both, targets, expected_nm, filename):
    def readings():
        with PAX(resource) as meter:
            for p in scan(
                meter,
                targets,
                move_both,
                Limits(expected_nm, min_dop=0.95),
                settle_s=0.1,
                repeats=3,
                log=filename,
            ):
                yield p.check, p.actual or p.target

    monitor(readings, "Waveplate calibration")
```

The viewer adds a short delay between points. Closing the window lets an in-progress call finish. Implement travel checks, timeouts, independent stop controls and readback tolerance inside your motion adapter. The package never infers the achieved position from a command. The GUI falls back to showing targets when readback is absent in the example above.

For another GUI, consume the iterator in its instrument worker and send each immutable `Point` to its UI thread. In Tk, `Sphere.display(report, angles)` updates the plot. Future display extensions could add recorded trace replay and multiple overlaid runs.

## JSON Lines schema 1

A new file is opened exclusively. Each event is flushed immediately. Preserve the original records for analysis.

| Event | Contents |
| --- | --- |
| start | Identity including serial and calibration text, limits, settling time, repeats and rejection policy |
| preflight | Settings, optional reading, issues and pass/fail before any motion |
| move | Zero-based point index and requested HWP/QWP angles in degrees |
| sample | Index, repeat number, target, actual angles or null, check, pass/fail and UTC host time |
| complete or aborted | Normal termination or last index and exception information |

The nested reading includes device time in ms since power-up, half-turn count, numerical flags and raw measurements. Nonfinite values in rejected records are represented by strings. A missing terminal event indicates an incomplete run. Logs may include device identifiers and local error details. Keep them outside version control.

For fitting, select samples with `ok` true. Group by point and inspect dispersion before averaging. Average Stokes components, since arithmetic means of wrapped angles can be misleading. Preserve power and DoP separately from sphere direction.
