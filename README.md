# Radio Meteor Observatory

A desktop and OpenXR exhibit built in Unreal Engine 5.8 paired with Python RTL-SDR signal detectors. When the detector logs a brief narrowband radio burst on an empty commercial FM broadcast channel, Unreal renders an illustrative meteor trail and displays the underlying signal measurements.

![A recorded Geminids 2026 candidate above the observatory horizon](Documentation/Observatory.png)

**Accompanying dataset:** The full observational logs, frequency surveys, diagnostic figures, and raw I/Q recordings from the December 2026 Geminids campaign are published on Zenodo under CC BY 4.0: [`10.5281/zenodo.25618005`](https://doi.org/10.5281/zenodo.25618005).

**What the station measures:** A meteor entering the upper atmosphere leaves an ionized trail that can briefly reflect a distant commercial FM broadcast toward a local receiver. The detector monitors in-band power rises above a slowly adapting baseline while subtracting broadband interference measured in inter-channel guard gaps. Local appliances, nearby transmitters, and aircraft scatter can also trigger the detector, so logged events should be treated as meteor-scatter candidates unless supported by signal structure and post-peak comparison observations. Sky appearance, stars, and flight paths in Unreal are illustrative.

## Configure for your own station

No machine-specific paths are hardcoded in this repository. Before running live captures, check these setup steps:

1. **Unreal Engine (Windows):** Install Unreal Engine 5.8 and Visual Studio 2022 with *Game development with C++*, the MSVC toolchain, and a Windows SDK. Open `MeteorDetection.uproject` and let Unreal build `MeteorDetectionEditor` (or generate project files and build **MeteorDetectionEditor / Development / Win64**).
2. **Python dependencies:** Install Python 3.10 or newer, then install `numpy` and `scipy`:
   ```bat
   py -m pip install -r Detector\requirements.txt
   ```
   If your Python executable is not reachable via `py` or `python` on `PATH`, uncomment `set "PY_EXE=C:\path\to\python.exe"` at the top of the `.cmd` launchers in `Detector\`.
3. **RTL-SDR tools (live hardware only):** Install the `rtl-sdr` command-line utilities and make `rtl_sdr.exe` available using **one** of these options:
   - Add the folder containing `rtl_sdr.exe` to your Windows `PATH`, **or**
   - Set the environment variable `RTL_SDR_EXE` (for example `C:\path\to\rtl-sdr\rtl_sdr.exe`), **or**
   - Uncomment `set "RTL_SDR_EXE=C:\path\to\rtl-sdr\rtl_sdr.exe"` inside `Detector\run_fm_scan.cmd` / `Detector\run_fm_detector.cmd`, **or**
   - Pass `--rtl-sdr-exe "C:\path\to\rtl-sdr\rtl_sdr.exe"` directly to the Python script.
4. **Pick a quiet local FM channel:** Broadcast occupancy depends on where you live. Do not assume `107.5 MHz` is empty at your location. Run the FM band survey first and pick a top-ranked channel with `Rail% = 0.00` and low 19 kHz pilot SNR:
   ```bat
   Detector\run_fm_scan.cmd
   ```
5. **Output folder (optional override):** By default, both the detector and Unreal Engine use `Content\Data\` inside this repository (`meteor_data.csv` and `meteor_test.csv`). Live session folders under `Content\Data\` (`FM_*`, `FM_Band_Scan_*`, `DTV_*`) are ignored by Git. To store observations on another drive, set `METEOR_DATA_DIR` (or pass `--data-dir`) and launch Unreal with `-MeteorDataDir="C:\path\to\observations"`.

## Try the Geminids 2026 replay (no SDR required)

1. Open `MeteorDetection.uproject` and play the default **L_Observatory** level (desktop viewport or **VR Preview** with an active OpenXR headset). Click the game viewport for keyboard focus.
2. Press **R** to replay the 14 curated candidate records (13 distinct episodes: 6 high-priority Tier-1 and 7 additional Tier-2) collected on `107.5 MHz` during December 13–15, 2026 (`Content/Data/geminids_2026_replay.csv`).
3. Each entry appears 3.5 seconds after the previous one. Press **R** again to return to live monitoring, or **H** to hide and restore the readout panel.

Desktop viewers can look around with the mouse. In VR, the readout stays anchored lower-front while you look around; hide and restore it to re-center it in front of you.

## Send a test meteor (no SDR required)

Start **L_Observatory** in live monitor mode, open **Command Prompt** in the repository root, and run either detector in demo mode:

```bat
py Detector\meteor_detector_fm.py --demo
```

Or use the standard-library broadband test script (does not require NumPy, SciPy, or an SDR):

```bat
py Detector\meteor_detector.py --demo
```

Focus the detector console and press **M** to write a synthetic marker to `Content\Data\meteor_test.csv`. The Unreal readout switches to **TEST / SYNTHETIC MARKER** without affecting the candidate log or count. Press **E** to toggle console icons and **Q** to quit. For a single automated marker without keyboard input:

```bat
py Detector\meteor_detector.py --test-once --no-emoji
```

## Observe live with an RTL-SDR

After finding a quiet channel with `Detector\run_fm_scan.cmd`, launch the FM detector with your chosen frequency, tuner gain, and net-rise threshold:

```bat
Detector\run_fm_detector.cmd 107.5 36 1.0
```

Live detections append directly to `Content\Data\meteor_data.csv` and display automatically in Unreal when it is in live monitor mode. Per-event `256 kS/s` I/Q clips and detailed diagnostic logs are saved inside a timestamped `Content\Data\FM_<MHz>_<timestamp>\` session folder. Watch the console for `StationOn` suppression notices and verify `rail=0.000%` (reduce gain if ADC clipping appears).

## Explore the project

- [Detector guide](Detector/README.md) documents the narrowband FM pipeline, CLI flags, output schema, optional ATSC DTV pilot scripts, legacy versions, and unit tests.
- [Observatory guide](Documentation/Observatory.md) explains the Unreal visualization, CSV follower, custom HLSL shaders, and troubleshooting.
- [Curated Geminids 2026 replay archive](Content/Data/geminids_2026_replay.csv) contains the 14 Tier-1 and Tier-2 candidate rows replayed by `AMeteorSpawner`.
- [Archived August 2026 logs](Content/Data/meteor_data_backup/) preserve early `90.1 MHz` broadband observations for historical comparison.
- [Historical detectors](Detector/legacy/) preserve versions 2 through 6 for reproducibility.
- [Citation metadata](CITATION.cff) lists software and dataset citation details.

## License

Released under the [MIT License](LICENSE).
