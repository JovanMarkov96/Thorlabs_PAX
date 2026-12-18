"""Small typed binding to the Windows TLPAX VXIplug&play driver."""

import ctypes as ct
import os
from pathlib import Path

from .model import Flag, Identity, PaxError, Reading

U, I, B, D = ct.c_uint32, ct.c_int32, ct.c_uint16, ct.c_double
P = ct.POINTER
STR = ct.c_char_p
BUFFER = ct.c_char * 1024

# Input types followed by output types. Every status is a signed ViStatus.
_SIGNATURES = {
    "findRsrc": ((U,), (U,)),
    "getRsrcName": ((U, U), (BUFFER,)),
    "init": ((STR, B, B), (U,)),
    "close": ((U,), ()),
    "identificationQuery": ((U,), (BUFFER,) * 4),
    "revisionQuery": ((U,), (BUFFER,) * 2),
    "calibrationMessage": ((U,), (BUFFER,)),
    "errorMessage": ((U, I), (BUFFER,)),
    "getLatestScan": ((U,), (U,)),
    "releaseScan": ((U, U), ()),
    "getWaveplateCount": ((U, U), (U,)),
    "getTimeStamp": ((U, U), (U,)),
    "getFlags": ((U, U), (U,)),
    "getSaturation": ((U, U), (D, D, U)),
    "getMisalignment": ((U, U), (D,)),
    "getPolarization": ((U, U), (D, D)),
    "getDOP": ((U, U), (D,) * 3),
    "getStokes": ((U, U), (D,) * 4),
    "getPower": ((U, U), (D,) * 3),
    "getStokesNormalized": ((U, U), (D,) * 3),
}
for name, kind in (
    ("Wavelength", D),
    ("PowerRange", D),
    ("BasicScanRate", D),
    ("PowerAutoRange", B),
    ("MeasurementMode", I),
):
    _SIGNATURES["get" + name] = ((U,), (kind,))
    _SIGNATURES["set" + name] = ((U, kind), ())
    if kind is D:
        _SIGNATURES["get" + name + "Limits"] = ((U,), (D, D))


class DriverError(PaxError):
    def __init__(self, name, status, message):
        self.code = status & 0xFFFFFFFF
        super().__init__(f"TLPAX_{name} ({self.code:#010x}) {message}")


class Driver:
    def __init__(self, dll=None):
        if os.name != "nt":
            raise PaxError("TLPAX requires Windows. Use the offline demo on other systems.")
        bits = ct.sizeof(ct.c_void_p) * 8
        root = Path(os.environ["ProgramFiles"]) / "IVI Foundation" / "VISA"
        default = root / ("Win64" if bits == 64 else "WinNT") / "Bin" / f"TLPAX_{bits}.dll"
        path = Path(dll or os.environ.get("TLPAX_DLL") or default).resolve()
        try:
            self.lib = ct.WinDLL(str(path))
            for key, (inputs, outputs) in _SIGNATURES.items():
                fn = getattr(self.lib, "TLPAX_" + key)
                fn.argtypes = [*inputs, *(STR if t is BUFFER else P(t) for t in outputs)]
                fn.restype = I
        except (OSError, AttributeError) as exc:
            raise PaxError(
                f"Cannot load {path}. Install matching PAX1000 and VISA runtimes. {exc}"
            ) from exc

    def call(self, name, *args, warnings=None):
        out = [t() for t in _SIGNATURES[name][1]]
        status = getattr(self.lib, "TLPAX_" + name)(*args, *out)
        if status > 0 and warnings is not None:
            warnings.append(status)
        elif status:
            msg = BUFFER()
            self.lib.TLPAX_errorMessage(0, status, msg)
            raise DriverError(name, status, msg.value.decode(errors="replace"))
        values = tuple(
            x.value.decode(errors="replace") if isinstance(x, BUFFER) else x.value for x in out
        )
        return values[0] if len(values) == 1 else values

    def resources(self):
        names = [self.call("getRsrcName", 0, i) for i in range(self.call("findRsrc", 0))]
        if any("::::" in name for name in names):
            raise PaxError("Incomplete resource from TLPAX. Check USB drivers and NI-VISA.")
        return names

    def open(self, resource):
        if resource is None:
            choices = self.resources()
            if len(choices) != 1:
                raise PaxError(f"Found {len(choices)} polarimeters. Specify one resource.")
            resource = choices[0]
        warnings = []
        handle = self.call("init", resource.encode("ascii"), True, False, warnings=warnings)
        if not handle:
            raise PaxError("TLPAX returned an empty session")
        if warnings:
            self.call("close", handle)
            raise PaxError(f"init warnings {warnings}")
        return handle

    def identify(self, handle):
        fields = self.call("identificationQuery", handle)
        driver, _ = self.call("revisionQuery", handle)
        return Identity(*fields, driver, self.call("calibrationMessage", handle))

    def latest(self, handle):
        warnings = []
        try:
            scan = self.call("getLatestScan", handle, warnings=warnings)
        except DriverError as exc:
            if exc.code == 0xBFFC0905:  # no completed scan at startup
                return None
            raise
        if not scan:  # zero would let each getter read a different scan
            raise PaxError("Empty scan handle")

        def read(field):
            return self.call("get" + field, handle, scan, warnings=warnings)

        try:
            count = read("WaveplateCount")
            timestamp = read("TimeStamp")
            flags = read("Flags")
            low, high, saturation = read("Saturation")
            total, polarized, unpolarized = read("Power")
            return Reading(
                count,
                timestamp,
                Flag(flags | saturation),
                read("Misalignment"),
                *read("Polarization"),
                *read("DOP"),
                read("Stokes"),
                read("StokesNormalized"),
                tuple(dict.fromkeys(warnings)),
                low,
                high,
                total_power_w=total,
                polarized_power_w=polarized,
                unpolarized_power_w=unpolarized,
            )
        finally:
            self.call("releaseScan", handle, scan)
