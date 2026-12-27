# Radio event detectors

Use Python 3.10 or newer from **Windows Command Prompt** in the repository root. All supported detectors locate `Content\Data` automatically relative to this folder (or follow `METEOR_DATA_DIR` / `--data-dir`) so live detections appear directly in Unreal Engine.

## Setup and overrides

Install the signal-processing dependencies:

```bat
py -m pip install -r Detector\requirements.txt
```

This installs `numpy>=1.23` and `scipy>=1.10`. The legacy broadband `--demo` and `--test-once` modes use only the Python standard library. For RTL-SDR Blog V4 driver and WinUSB installation on Windows, follow [https://www.rtl-sdr.com/V4/](https://www.rtl-sdr.com/V4/).

No personal paths are embedded in the scripts or launchers. You can override defaults with environment variables, CLI flags, or by uncommenting the placeholder lines at the top of any `Detector\run_*.cmd` file:

| Setting | Default | Override |
| --- | --- | --- |
| Python executable (`.cmd` launchers) | `py`, falling back to `python` | `PY_EXE=C:\path\to\python.exe` |
| `rtl_sdr` executable | `rtl_sdr` on `PATH` | `RTL_SDR_EXE=C:\path\to\rtl-sdr\rtl_sdr.exe` or `--rtl-sdr-exe` |
| Observation output folder | `<repo>\Content\Data` | `METEOR_DATA_DIR=C:\path\to\observations` or `--data-dir` / `--out-root` |

If you redirect detector output away from `Content\Data`, start Unreal with `-MeteorDataDir="C:\path\to\observations"` so both programs watch the same directory. Live CSVs (`meteor_data.csv`, `meteor_test.csv`) are created automatically on first use and ignored by Git.

## Primary pipeline: narrowband FM forward scatter

### 1. Survey your local FM band

`scan_fm_band.py` captures ten overlapping 2.048 MS/s chunks spanning 88.1–107.9 MHz (5 s per chunk by default), measures channel power, checks adjacent channels (`+-200 kHz`, `+-400 kHz`) using locked chunks only, evaluates the 19 kHz stereo pilot SNR at 256 kS/s, and excludes any chunk where the R82XX tuner reports `PLL not locked`. If every chunk unlocks, it prints no channel recommendation.

```bat
Detector\run_fm_scan.cmd
```

Pick a top-ranked channel with `Rail% = 0.00` and low `19kPilot_dB`. If ADC rail saturation appears, re-run with lower gain (for example `Detector\run_fm_scan.cmd --gain-db 16`).

### 2. Run the live FM detector

```bat
Detector\run_fm_detector.cmd <target_mhz> [gain_db] [threshold_db]
Detector\run_fm_detector.cmd 107.5 36 1.0
```

Current live defaults are `gain_db = 36` and `threshold_db = 1.0` with a `+-25 kHz` target passband. The December 2026 campaign used evolving gains, passbands, and thresholds before stabilizing, so current defaults do not identically reproduce every historical session.

The detector captures 1.024 MS/s unsigned 8-bit I/Q, tunes **100 kHz below** the target FM channel center to keep the RTL-SDR DC spike out of the passband, and processes `65,536`-sample blocks (`64.00 ms` each) using a 1024-point Hann-windowed Welch PSD (`1.0 kHz` bins).

- **Target band:** `+-25 kHz` around the empty channel center.
- **Broadband RFI subtraction:** computes the positive part of the median power rise across four inter-channel guard gaps (`-500`, `-300`, `+100`, `+300 kHz` from target) and subtracts it from the target rise before thresholding.
- **Adjacent-channel monitoring:** tracks `+-200 kHz` neighbors as diagnostic context.
- **Duration gate:** requires at least `2` consecutive high blocks (`>= 128 ms`), closes after `6` quiet hysteresis blocks (`384 ms`), and rejects events longer than `156` blocks (`~10 s`). Tracking past `468` blocks (`~30 s`) triggers a fresh 100-block (`6.4 s`) recalibration.
- **Stereo pilot check & `StationOn` suppression:** decimates each candidate clip to 256 kS/s, applies a 30 kHz pre-filter, and measures 19 kHz pilot SNR before, during, and after the burst. If the pre-event pilot already exceeds `15.0 dB` (consistent with a continuous local station rather than a quiet channel), the event is labeled `StationOn` and kept out of `meteor_data.csv` and `IQ_fm\`.
- **Stream interruptions and dropped blocks:** timestamps reflect host UTC block arrival time (not GPS-disciplined RF arrival time). If blocks drop under backlog or `rtl_sdr` stalls/exits, any in-progress event is discarded, DSP buffers and clip history are cleared, and baseline calibration restarts. Repeated receiver failures are capped at 5 restarts and exit with status `1`.

### Console hotkeys (Windows)

| Key | Effect |
| --- | --- |
| `+` / `=` | Raise threshold by `0.1 dB` (deferred until current event closes if active) |
| `-` / `_` | Lower threshold by `0.1 dB` (minimum `0.2 dB`; deferred if an event is active) |
| `M` | Append a synthetic `Test_*` marker to `meteor_test.csv` |
| `E` | Toggle console icons for subsequent lines |
| `Q` | Quit cleanly and flush session diagnostics |

### Output files

| File | Location | Contents |
| --- | --- | --- |
| `meteor_data.csv` | `Content\Data\` (shared with Unreal) | 6-column live candidate feed using `Meteor_<session>_<n>` IDs (`RowName, Timestamp, Duration_Blocks, PeakPower_dB, Delta_dB, NoiseFloor_dB`); timestamps are host UTC block arrival time at event start. |
| `meteor_test.csv` | `Content\Data\` (shared with Unreal) | Synthetic `Test_*` markers kept strictly separate from real candidates. |
| `meteor_events_fm.csv` | `Content\Data\FM_<MHz>_<stamp>\` | 20-column diagnostic log using `FM_<session>_<n>` IDs (distinct from the `Meteor_*` live feed IDs) for every `Meteor`, `StationOn`, `TooShort`, and `Long` event, including guard/adjacent rises, 19 kHz pilot pre/burst/post SNR, `Core5k_dB`, `Asym_dB`, and `PostDrop_dB`. |
| `meteor_diagnostics_fm.csv` | `Content\Data\FM_<MHz>_<stamp>\` | Session summary written on exit. |
| `IQ_fm\*.cu8` | `Content\Data\FM_<MHz>_<stamp>\` | Filtered, decimated `256 kS/s` complex unsigned 8-bit clips for `Meteor` events (up to `300` clips per run): `15` pre-event blocks (`960 ms`), the triggered event duration, and `6` post-event quiet blocks (`384 ms`). |
| `fm_session.log` | `Content\Data\FM_<MHz>_<stamp>\` | Timestamped console transcript. |

Treat every `Meteor` trigger as an unverified **meteor-scatter candidate**. A 19 kHz stereo pilot supports the presence of FM broadcast modulation structure, not conclusive proof of meteor-scatter propagation; aircraft scatter, tropospheric fading, nearby transmitters, and local electronics can still cause triggers.

## Hardware-free test modes

All synthetic modes write **only** `Test_*` rows to `meteor_test.csv` and never create or modify `meteor_data.csv`:

```bat
py Detector\meteor_detector_fm.py --demo --no-emoji
py Detector\meteor_detector_fm.py --test-once --no-emoji
py Detector\meteor_detector.py --demo
py Detector\meteor_detector.py --test-once --no-emoji
```

`meteor_detector_fm.py --demo` writes its diagnostic CSV and optional clip inside an isolated `FM_Demo_<MHz>_<stamp>\` folder. `meteor_detector_fm.py --test-once` emits one `Test_*` marker and exits without opening SDR hardware or creating a session folder.

## Optional ATSC DTV scripts and historical broadband detectors

- `scan_dtv_pilots.py` / `run_dtv_scan.cmd` and `meteor_detector_fft.py` / `run_dtv_detector.cmd` implement an earlier narrowband Low-VHF ATSC 1.0 TV pilot detector (channels 2–6, 4 kS/s baseband, 64 ms blocks). Included transmitter labels, distances, and dipole priority weights are US East Coast (Rochester, NY) examples. `meteor_detector_fft.py` writes `Meteor_*` / `Test_*` IDs so Unreal applies `64.00 ms` block timing. Because `run_dtv_detector.cmd` writes into a timestamped `DTV_Ch*` subfolder, launch Unreal with `-MeteorDataDir="<that folder>"` to view DTV events live.
- `meteor_detector.py` implements the v7.1 broadband `240 kS/s` (`68.27 ms`/block) detector used during initial `90.1 MHz` tests. All three active detectors accept mixed legacy (`Meteor1`/`Test1`) and underscore (`Meteor_*`/`FM_*`/`Test_*`) CSV rows so you can switch detectors without header/ID errors.
- `Detector\legacy\` preserves versions 2 through 6 and documents the historical backups.

## Verify offline

```bat
py -B -m unittest discover -s Detector -v
```

The test suite runs completely hardware-free in temporary directories and checks synthetic I/Q detection, demo/test isolation, deferred threshold changes, stream-gap resets, bounded receiver failure exits, PLL-unlocked scanner handling, mixed CSV compatibility, `METEOR_DATA_DIR` overrides, and 64 ms ID prefixes.
