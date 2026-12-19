# Thorlabs PAX1000 polarimeters

Read polarization, check a setup before moving optics, and map waveplate angles to measured states on a live Poincaré sphere. This independent Python package targets the PAX1000VIS, PAX1000IR1 and PAX1000IR2 families, including metric variants.

**Validation status** — Tested on a physical PAX1000IR1 in darkness, the official TLPAX virtual device on 64-bit Windows and an ideal-waveplate simulation. The physical test verified USB communication, settings, fresh scans, rejection and live display. Illuminated measurements and other models still need the [bench checks](docs/driver.md#bench-checks).

## Try it without hardware

Use a maintained version of Python from the repository root. The package uses the standard library. The interactive display requires Tk.
The Python code also runs on CPython 3.8 for older instrument environments. Check OS and driver support separately before installing the vendor software.

```sh
python -m pip install .
pax demo
pax demo --headless --log simulated.jsonl
```

The demo sweeps an ideal half-wave plate (HWP) followed by a quarter-wave plate (QWP) over 648 angle pairs. Drag to rotate the sphere. The amber marker shows the current state. Dim points lie on the far hemisphere. The grid samples the sphere unevenly and includes repeated states.

## Connect a polarimeter

1. Follow the [Thorlabs installation guide](docs/vendor_manuals/README.md) with the device unplugged. Install PAX1000 software and its VISA and CVI prerequisites, then connect USB. Close other applications using the instrument. Use Python with the same architecture as the DLL. Set `TLPAX_DLL` to a trusted absolute DLL path for a nonstandard installation.
2. Run `pax list` and `pax info`. Automatic selection requires one resource. With multiple devices, pass `--resource` and a name returned by `pax list`. Match the model and serial to the intended device.
3. Allow 15 minutes for rated accuracy and check beam centering and normal incidence. Compare against Alignment Assistance in the vendor application before relying on unattended checks. Close that application before reconnecting.
4. Substitute your actual wavelength in nm for 850 below. The first command checks existing settings. It exits with 0 on success, 2 for rejected data or settings, and 1 for a device error. The second command shows readings continuously.

```sh
pax check --expected-nm 850 --min-dop 0.95
pax live --expected-nm 850
```

## Open the control panel

Run `pax gui` or `python -m thorlabs_pax gui`. Choose **Discover** and **Connect**, or run `pax gui --connect` to open the only available meter. Automatic connection never selects a simulated source as a fallback. To explicitly use the vendor simulator, run `pax gui --resource VIRTUAL --connect`.

For an idle meter, `pax gui --connect --start-if-idle` enables full-turn F1024 acquisition on connection. It requests IDLE again on normal disconnect or exit if it activated the instrument. An already active meter retains its mode. Other settings you change may persist.

- **Device → Settings** changes wavelength, mode, basic rate and power range. Read back the actual settings after changes. If the meter is idle, choose an active mode such as F1024, apply and start live monitoring. Pause stops polling. Selecting IDLE changes the instrument mode.
- **Measurement → Single reading** acquires one fresh scan. The power trace includes rejected scans for troubleshooting. Choose input minimum or maximum to view the driver's raw saturation fields. Inspect scan counters and flags even with a dark detector. Darkness cannot establish alignment or polarization. Only accepted readings appear on the sphere.
- **Measurement → Run preflight** checks an independently supplied wavelength and the displayed limits. A blank expected wavelength allows monitoring only. Entering an expected wavelength never writes to the device.
- **View → Latest scan details** displays the complete record. **File → Save readings** exports up to the last 5,000 readings from the current connection as JSON Lines, including instrument identity and rejected samples. Choose a new file. Reconnecting clears the buffer.

## Optical power at the PAX input

The dashboard and `Reading.power_w` use total optical power from `TLPAX_getPower` in watts. **View → Latest scan details** and JSON logs retain `total_power_w`, `polarized_power_w`, `unpolarized_power_w` and the same scan's `stokes_w` array. Its first component is S₀. Older logs and synthetic readings use S₀ alone. The [Thorlabs guide, p. 48](https://media.thorlabs.com/globalassets/items/p/pa/pax/pax1000ir2/doc-103569.pdf?v=0127060246) distinguishes total power from the Stokes intensity. Both channels come from the same instrument. Agreement checks software consistency only. Check absolute response with a calibrated reference meter at the same plane and wavelength. Raw numbers below 1 nW, values from flagged scans and broadband ambient readings cannot establish incident laser power.

Use **100 nW to 1.995 mW** (−40 to +3 dBm) for rated polarization measurements, including at 1064 nm on the IR1. The wider **1 nW to 10 mW** (−60 to +10 dBm) dynamic range describes the instrument's power span. Thorlabs gives these values in [User Guide §1.4.1, Table 1 and footnote a](https://media.thorlabs.com/globalassets/items/p/pa/pax/pax1000ir2/doc-103569.pdf?v=0127060246).

Measure and attenuate the sampled beam independently before exposing the PAX. The dynamic range ceiling does not establish a damage threshold or a pulsed peak-power rating. Software cannot prevent exposure or detect every transient. A saturated detector can under-report incident power.

The live panel displays a red warning above +3 dBm, at or above 10 mW, on ADC overflow, or above the selected gain range. The warning stays visible until a subsequent reading clears the condition and you acknowledge it. The gain range depends on wavelength and amplifier settings. It does not extend the specified optical range. These conditions reject checked samples even if custom power limits are more permissive.

## Configure the instrument

The alignment display shows current power, the highest eligible sampled power and the current percentage of that peak. **Reset peak** starts a fresh comparison on the next eligible reading. Reconnecting or applying settings also resets the peak. A dash holds the previous peak during overloads, gain changes, ranging, other scan faults or failed power checks. Alignment and DoP alone do not exclude a power reading. Polarization checks still apply separately. **Autorange ON/OFF** shows device readback and FS shows full scale. Choose Auto or Manual under Settings. The peak can miss transients between scans.

The dashboard shows total power in linear units and dBm for comparison with a second display. The dBm value is hidden for a power alarm, ADC underrun or sub-range reading. A timestamped previous warning records the last flagged scan. Acknowledge dismisses the history after the flag clears. It does not validate the current measurement.

The generic `--expected-nm` option compares the configured wavelength with an independent expectation. It never changes the wavelength. Integrations that need to apply settings can pass a `prepare_device` callback to `thorlabs_pax.gui.launch`. It receives the meter on the device worker at each connection and must return verified settings. A failure closes the session before streaming.

Only configure when you intend to write settings. The following example selects a full-turn measurement, 1024 FFT points and automatic gain. Settings can persist. Each write is checked independently and earlier changes remain if a later step fails.

```sh
pax configure --wavelength-nm 850 --mode F1024 --autorange
```

## Use in a control loop

```python
from thorlabs_pax import PAX, Limits

limits = Limits(expected_nm=850, tolerance_nm=0.1, min_dop=0.95)
with PAX() as meter:
    print(meter.identity, meter.settings())
    result = meter.check(limits)
    reading = result.require()  # raises QualityError with the full check on rejection
    print(reading.sop, reading.dop, reading.power_w, reading.misalignment_pct)
```

`check()` compares the **configured** wavelength with the expected value. A PAX cannot determine the laser wavelength from that setting. The misalignment field measures coupling quality. Physical centering still needs inspection.

Default acceptance requires misalignment below 2%, power within the manufacturer's polarization specification range, valid readings, active acquisition and no fault flags. Set a meaningful minimum degree of polarization for your source. See [units, defaults and driver coverage](docs/driver.md).

## Map waveplate angles

```python
from thorlabs_pax import Angles, Limits, scan
from thorlabs_pax.demo import Demo

meter = Demo()
targets = [Angles(0, 0), Angles(22.5, 0), Angles(45, 0)]
for point in scan(
    meter, targets, meter.move, Limits(850), settle_s=0.05, repeats=3, log="mapping.jsonl"
):
    print(point.actual, point.check.require().sop)
```

For hardware, pass an open `PAX` and your own blocking movement function. It must finish both moves, enforce travel limits and return measured `Angles` in degrees or `None` if unavailable. A failed preflight prevents the first move. A rejected sample is logged before the default stop. With `stop_on_error=False`, inspect `point.check.ok` before using each result. Motion, logging and communication errors always abort.

See [waveplate example](examples/waveplates.py), [live integration and record format](docs/scans.md) and [vendor references](docs/vendor_manuals/README.md).

## Development

```sh
python -m pip install -e ".[dev]"
python -m pytest -q
ruff check .
ruff format --check .
python -m build
```

Set `PAX_TEST_VIRTUAL=1` to include the optional Windows test that explicitly opens `VIRTUAL`. No test selects a physical device.
