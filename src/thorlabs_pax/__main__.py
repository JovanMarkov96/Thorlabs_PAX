"""Command-line access. A hardware write requires an explicit action."""

import argparse
import json
import sys
from dataclasses import asdict

from . import PAX, Limits, Mode, PaxError, discover
from .demo import Demo, grid
from .scan import _clean, scan


def _print(obj):
    print(json.dumps(_clean(asdict(obj)), indent=2, allow_nan=False))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pax")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list VISA resources")
    gui = sub.add_parser("gui", help="interactive device control and diagnostics")
    gui.add_argument("--resource", help="VISA resource or explicit VIRTUAL")
    gui.add_argument("--expected-nm", type=float)
    gui.add_argument("--connect", action="store_true", help="connect on launch")
    gui.add_argument(
        "--start-if-idle", action="store_true", help="temporarily use F1024 for idle sessions"
    )
    demo = sub.add_parser("demo", help="simulate ideal waveplates")
    demo.add_argument("--log")
    demo.add_argument("--headless", action="store_true")
    for name in ("info", "configure", "check", "live"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--resource", help="explicit VISA resource or VIRTUAL")
        if name in ("check", "live"):
            cmd.add_argument("--expected-nm", required=True, type=float)
            cmd.add_argument("--min-dop", type=float, default=0)
            cmd.add_argument("--tolerance-nm", type=float, default=0.1)
            cmd.add_argument("--max-misalignment-pct", type=float, default=2)
        if name == "configure":
            cmd.add_argument("--wavelength-nm", type=float)
            cmd.add_argument("--mode", choices=[m.name for m in Mode])
            cmd.add_argument("--basic-rate-hz", type=float)
            cmd.add_argument("--autorange", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "gui":
            from .gui import launch

            launch(args.resource, args.expected_nm, args.connect, args.start_if_idle)
            return 0
        if args.command == "list":
            for resource in discover():
                print(resource)
            return 0
        if args.command == "demo":

            def simulation():
                d = Demo()
                for p in scan(d, grid(), d.move, Limits(850), log=args.log):
                    yield p.check, p.actual

            if args.headless:
                print(f"{sum(1 for _ in simulation())} simulated points")
            else:
                from .viewer import monitor

                monitor(simulation, "Simulation  /  HWP + QWP")
            return 0
        if args.command in ("check", "live"):
            limits = Limits(
                args.expected_nm,
                tolerance_nm=args.tolerance_nm,
                max_misalignment_pct=args.max_misalignment_pct,
                min_dop=args.min_dop,
            )
        if args.command == "live":
            from .viewer import monitor

            def measurements():
                with PAX(args.resource) as pax:
                    while True:
                        yield pax.check(limits), None

            label = "Virtual PAX" if (args.resource or "").upper() == "VIRTUAL" else "PAX1000"
            monitor(measurements, f"{label}  /  Expected {limits.expected_nm:g} nm")
            return 0
        with PAX(args.resource) as pax:
            if args.command == "check":
                report = pax.check(limits)
                _print(report)
                return 0 if report.ok else 2
            if args.command == "configure":
                if args.wavelength_nm is not None:
                    pax.set_wavelength_nm(args.wavelength_nm)
                if args.mode:
                    pax.set_mode(Mode[args.mode])
                if args.basic_rate_hz is not None:
                    pax.set_basic_rate_hz(args.basic_rate_hz)
                if args.autorange:
                    pax.set_autorange(True)
            print(
                json.dumps(
                    _clean(
                        {"identity": asdict(pax.identity), "settings": asdict(pax.settings())}
                    ),
                    indent=2,
                    allow_nan=False,
                )
            )
        return 0
    except (PaxError, OSError, ValueError) as error:
        print(f"pax: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
