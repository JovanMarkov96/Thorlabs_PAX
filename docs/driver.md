# Driver coverage and manual review

See [source documents](vendor_manuals/README.md). The 2026 user guide covers operation, the 2022 application guide covers programming and flags, and the installed TLPAX function help specifies units and handle ownership. The implementation uses Windows ctypes with explicit VISA types. No vendor binaries or source are bundled.

## Models

User guide §1.4.1 gives nominal limits. Device-reported wavelength limits govern the API.

| Model family | Range in nm |
| --- | --- |
| PAX1000VIS | 400–700 |
| PAX1000IR1 | 600–1080 |
| PAX1000IR2 | 900–1700 |

## Function coverage

| Python | TLPAX functions or behavior |
| --- | --- |
| `discover`, `PAX(resource)`, `close` | findRsrc, getRsrcName, init with ID query and reset disabled, close |
| `identity` | identificationQuery, revisionQuery, calibrationMessage |
| `settings()` | getWavelength, getWavelengthLimits at open, getMeasurementMode, getBasicScanRate, getPowerAutoRange, getPowerRange |
| `set_wavelength_nm` | setWavelength within discovered limits, read back in nm |
| `set_mode`, `set_basic_rate_hz` | setMeasurementMode, getBasicScanRateLimits, setBasicScanRate and readback |
| `set_autorange`, `set_power_range_w` | setPowerAutoRange, getPowerRangeLimits, setPowerRange and readback |
| `read()`, `check(limits)` | getLatestScan, getWaveplateCount, getTimeStamp, getFlags, getSaturation, getMisalignment, getPolarization, getDOP, getStokes, getStokesNormalized, releaseScan |
| Driver failures | Signed status and errorMessage. Scan warnings are preserved and rejected by checks. Other nonzero statuses raise an exception. |

Use a single owner per session. TLPAX 1.3 uses exclusive device access. Closing releases the session. No automatic reset, homing, settings restoration or explicit motor shutdown is requested. The vendor driver may send initialization commands.

## Decisions that affect data

- **Wavelength.** The TLPAX HTML help and the official Python example use metres. The C header describes nm. The 1.3.2124.167 virtual device returned limits of 1100 and 1700 and accepted 1550. The wrapper determines the scale from the pair of limits, rejects unfamiliar scales and verifies setter readback. All Python-facing wavelengths use nm.
- **Rate.** H, F and D modes use one, two and four half-turns per result. Suffixes 512, 1024 and 2048 select FFT resolution. The nominal output rate is the basic rate divided by half-turns per result. Mode and power supply can change available rates. Read settings again after changes.
- **Freshness.** A scan handle is temporary, and repeated calls can return identical data. After settling, the first completed result establishes a half-turn baseline. The reader waits for at least two measurement periods of advance, skipping the potentially overlapping period. It tolerates 32-bit wrap, rejects backwards counters and releases every acquired handle even on exceptions. A five-second default polling deadline excludes time inside blocking native calls. This strategy favors separated readings and can skip samples.
- **Stokes.** `stokes_w` holds S0 through S3 in watts. S0 is total power. `sop` is the driver's unit direction on the Poincaré sphere. The direction alone omits the degree of polarization. DoP, DoLP and DoCP are fractions. Angles are radians. Use a known input to verify the S3 sign and the GUI's point of view.
- **Alignment.** User guide §5.2 describes the fraction of desired harmonics in Alignment Assistance. TLPAX_getMisalignment documents percent misalignment and recommends a value strictly below 2%. The wrapper uses the DLL value directly, with lower values preferred. The vendor GUI shows a higher-is-better alignment value. Neither the virtual instrument nor software can verify actual beam centering. Cross-check these scales on the physical setup.
- **Limits.** The default power range of −40 to +3 dBm comes from the polarization specifications in Table 1. This is an accuracy criterion. The 0.1 nm tolerance and allowed DoP interval (0, 1.02] are package policy, adjustable via `Limits`. The upper margin accommodates small overshoot. Tighten the minimum for polarized inputs. Nonfinite readings and invalid unit vectors fail.
- **Flags.** The mask follows TLPAX.h and the application guide's PAX Flags table. Autorange enabled, external supply present and motor trimmed are informational. Reject all other bits, including unknown bits, motor errors, temperature and USB faults, clipping, underrun, gain transitions and synchronization errors.
- **Detector input.** The driver describes the extrema returned by getSaturation as fractions of full scale. The virtual device can report values outside that range. The dashboard preserves the raw fields without inferring optical power from them. The saturation flags are combined with the scan flags. Optical power comes from Stokes S0.

## Bench checks

An older PAX1000IR1 reported bit 27 (`MOTOR_MISSING`) even while its timestamp and rotation count advanced. The [Thorlabs firmware history](https://media.thorlabs.com/contentassets/797c9f7c0a5a447083683131415955e5/changelog-21.txt?v=1109052227) lists an AUX motor-missing flag correction in 1.2.2. Counter activity alone cannot rule out a real hardware fault. Check the firmware and contact Thorlabs if uncertain. The package retains the raw flag and blocks preflight.

1. Confirm serial number, calibration message and limits with `pax info`. Check the source wavelength independently and compare the setting with the vendor application in separate sessions.
2. After warm-up, compare power, misalignment, DoP and Stokes values with vendor readings on stable linear and circular reference states. Verify sign conventions and alignment scale before unattended use.
3. Run `pax check` with a deliberately wrong expected wavelength and confirm rejection without changing settings. Run again with the correct value and a stable beam. Inspect any fault bits.
4. Record repeated readings with fixed plates and verify advancing counters. Then test a small move with readback. Establish settling time from repeated measurements and verify the return to the initial state.

## Related code and scope

Reviewed [Thorlabs C++](https://github.com/Thorlabs/Light_Analysis_Examples/tree/main/C%2B%2B/PAX1000%20Polarimeter) and [Python examples](https://github.com/Thorlabs/Light_Analysis_Examples/tree/main/Python/Thorlabs%20PAX1000%20Polarimeters), [PAX1000-controller](https://github.com/UP-Smart-Soft-Matter/PAX1000-controller), [PAX1000-Polarimeter-Tool](https://github.com/Wallace-Chen/PAX1000-Polarimeter-Tool) and a [motorized polarization experiment](https://github.com/mikelehue/photonic-polarization-classifier). This package has an independent implementation.

The vendor application remains useful for alignment assistance, scope, extinction-ratio tools and firmware management. This release focuses on single-device sessions and step-and-settle acquisition. Continuous binary SCPI capture, factory service functions and firmware updates are outside the API.
