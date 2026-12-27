# Radio Meteor Observatory

**Software (v1.0.0):** [![Software DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25675280.svg)](https://doi.org/10.5281/zenodo.25675280) &nbsp; **Dataset (v1.0.0):** [![Dataset DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25618005.svg)](https://doi.org/10.5281/zenodo.25618005)

Radio Meteor Observatory lets you listen for potential meteors using an affordable USB radio receiver (RTL-SDR) and watch them streak live across a night sky on desktop or in virtual reality (OpenXR VR). Built in Unreal Engine 5.8 and paired with Python signal detectors, the app draws an illustrative meteor trail whenever the receiver detects a brief narrowband radio burst on an empty FM broadcast channel, alongside the live signal measurements behind each event.

![A recorded Geminids 2026 candidate above the observatory horizon](Documentation/Observatory.png)

**Accompanying dataset:** The December 2026 Geminids observational logs, FM band surveys, diagnostic figures, and selected, filtered, and decimated (`256 kS/s`) I/Q recordings are published on Zenodo under CC BY 4.0: [`10.5281/zenodo.25618005`](https://doi.org/10.5281/zenodo.25618005). Two RF recordings containing intelligible commercial broadcast music were intentionally withheld from the public archive for third-party copyright reasons; their numeric measurements and diagnostic plots remain documented in the dataset.

**What the station measures:** A meteor entering the upper atmosphere leaves an ionized trail that can briefly reflect a distant commercial FM broadcast toward a local receiver. The detector tracks in-band power rises above a slowly adapting baseline after subtracting broadband interference measured in inter-channel guard gaps. Local appliances, nearby transmitters, aircraft scatter, and tropospheric fading can also trigger the detector, so every logged trigger is a **meteor-scatter candidate**, not a confirmed meteor. A 19 kHz stereo pilot supports the presence of FM broadcast modulation structure, and post-peak comparison observations can strengthen interpretation, though neither independently proves meteor-scatter propagation. Sky appearance, stars, and flight paths in Unreal are illustrative.

## First-time setup (Windows)

No machine-specific paths are hardcoded in this repository, and you do not need to edit source code to run it locally.

1. **Unreal Engine 5.8:** Install Unreal Engine 5.8 and Visual Studio 2022 with *Game development with C++*, the MSVC toolchain, and a Windows SDK. Open `MeteorDetection.uproject` and let Unreal build `MeteorDetectionEditor` (or generate project files and build **MeteorDetectionEditor / Development / Win64**).
2. **Python dependencies:** Install Python 3.10 or newer, then install `numpy` and `scipy`:
   ```bat
   py -m pip install -r Detector\requirements.txt
   ```
   If your Python executable is not reachable via `py` or `python` on `PATH`, uncomment `set "PY_EXE=C:\path\to\python.exe"` at the top of the `.cmd` launchers in `Detector\`.
3. **RTL-SDR Blog V4 drivers & WinUSB (live hardware only):** Install the RTL-SDR Blog V4-compatible driver and WinUSB setup following the official guide at [https://www.rtl-sdr.com/V4/](https://www.rtl-sdr.com/V4/).
4. **Install and locate `rtl_sdr.exe`:** Make the `rtl-sdr` command-line utilities reachable using **one** of these options:
   - Add the folder containing `rtl_sdr.exe` to your Windows `PATH`, **or**
   - Set the environment variable `RTL_SDR_EXE` (for example `C:\path\to\rtl-sdr\rtl_sdr.exe`), **or**
   - Uncomment `set "RTL_SDR_EXE=C:\path\to\rtl-sdr\rtl_sdr.exe"` inside `Detector\run_fm_scan.cmd` / `Detector\run_fm_detector.cmd`, **or**
   - Pass `--rtl-sdr-exe "C:\path\to\rtl-sdr\rtl_sdr.exe"` directly to the Python script.
5. **Find a quiet local FM channel:** Broadcast occupancy depends on your location—do not assume `107.5 MHz` is empty where you live. Run the 100-channel FM survey and select a top-ranked channel with `Rail% = 0.00` and low `19kPilot_dB`:
   ```bat
   Detector\run_fm_scan.cmd
   ```
6. **Output folder (optional override):** By default, all supported detectors and Unreal Engine share `Content\Data\` (`meteor_data.csv` and `meteor_test.csv`). Both files are created automatically on first run and ignored by Git along with live session folders (`FM_*`, `FM_Demo_*`, `FM_Band_Scan_*`, `DTV_*`). To save observations on another drive, set `METEOR_DATA_DIR` (or pass `--data-dir`) and launch Unreal with `-MeteorDataDir="C:\path\to\observations"`.

## Try the Geminids 2026 replay (no SDR required)

1. Open `MeteorDetection.uproject` and play the default **L_Observatory** level (desktop viewport or **VR Preview** with an active OpenXR headset). Click the game viewport for keyboard focus.
2. Press **R** to replay `Content/Data/geminids_2026_replay.csv`—a curated 14-row subset of the 15 Tier-1 and Tier-2 candidate records across all 13 peak episodes recorded on `107.5 MHz` during December 13–15, 2026. The replay omits `G26_N1_03` while retaining both halves (`G26_N2_02` and `G26_N2_03`) of the December 15 two-part transient.
3. Each entry appears 3.5 seconds after the previous one. Press **R** again to return to live monitoring, or **H** to hide and restore the readout panel.

Desktop viewers can look around with the mouse. In VR, the readout stays anchored lower-front while you look around; hide and restore it to re-center it.

## Hardware-free demonstrations and test markers

Start **L_Observatory** in live monitor mode, open **Command Prompt** in the repository root, and run any of the synthetic test modes. All three write **only** `Test_*` rows to `Content\Data\meteor_test.csv` and never modify `meteor_data.csv`:

- **FM synthetic burst demo** (requires `numpy` and `scipy`; logs to an isolated `FM_Demo_*` folder):
  ```bat
  py Detector\meteor_detector_fm.py --demo --no-emoji
  ```
- **FM single test marker** (writes one `Test_*` marker and exits without opening SDR hardware):
  ```bat
  py Detector\meteor_detector_fm.py --test-once --no-emoji
  ```
- **Interactive standard-library demo** (no SDR, NumPy, or SciPy required; press **M** to cycle synthetic markers, **E** to toggle icons, **Q** to quit):
  ```bat
  py Detector\meteor_detector.py --demo
  ```

Unreal switches the readout banner to **TEST / SYNTHETIC MARKER** without changing the live candidate count.

## Observe live with an RTL-SDR

After picking a quiet local channel with `Detector\run_fm_scan.cmd`, launch the FM detector:

```bat
Detector\run_fm_detector.cmd <target_mhz> [gain_db] [threshold_db]
Detector\run_fm_detector.cmd 107.5 36 1.0
```

Live detections append `Meteor_*` rows directly to `Content\Data\meteor_data.csv` and appear automatically in Unreal when it is in live monitor mode. Per-event `256 kS/s` I/Q clips and detailed diagnostic logs (`FM_*` event IDs) are stored inside a timestamped `Content\Data\FM_<MHz>_<timestamp>\` session folder. Watch the console for `StationOn` suppression notices and verify `rail=0.000%` (reduce gain if clipping appears).

## Run offline tests

```bat
py -B -m unittest discover -s Detector -v
```

## Explore the project

- [Detector guide](Detector/README.md) covers the FM pipeline, CLI flags, output schema, optional ATSC DTV scripts, legacy versions, and offline tests.
- [Observatory guide](Documentation/Observatory.md) explains the Unreal visualization, CSV follower, custom HLSL shaders, and troubleshooting.
- [Curated Geminids 2026 replay archive](Content/Data/geminids_2026_replay.csv) contains the 14 Tier-1 and Tier-2 candidate rows replayed by `AMeteorSpawner`.
- [Archived August 2026 logs](Content/Data/meteor_data_backup/) preserve early mock tests and `90.1 MHz` broadband observations.
- [Historical detectors](Detector/legacy/) preserve versions 2 through 6 for reproducibility.
- [Citation metadata](CITATION.cff) lists software and dataset citation details.

## Citation and community adoption

If you use Radio Meteor Observatory in research, education, public exhibitions, planetariums, museums, or citizen-science initiatives, please consider citing the software and accompanying dataset independently (see also [CITATION.cff](CITATION.cff)):

- **Software (v1.0.0):** Kulkarni, Shreevallabh Sunil (2026). *Radio Meteor Observatory* (v1.0.0). Zenodo. [`10.5281/zenodo.25675280`](https://doi.org/10.5281/zenodo.25675280) (all versions: [`10.5281/zenodo.25675279`](https://doi.org/10.5281/zenodo.25675279))
- **Dataset (v1.0.0):** Kulkarni, Shreevallabh Sunil (2026). *Radio Observations of Meteor-Scatter Candidates and Radio Frequency Interference During the 2026 Geminids Meteor Shower Using a Low-Cost Indoor RTL-SDR Receiver* (1.0.0). Zenodo. [`10.5281/zenodo.25618005`](https://doi.org/10.5281/zenodo.25618005)

I would also love to hear about your installation, classroom demo, or research application—feedback, collaborations, and stories about how the project is being used are always welcome. Citation and acknowledgment are completely voluntary and remain fully consistent with the MIT License.

## License

Original software and documentation in this repository are released under the [MIT License](LICENSE). Unreal Engine and Epic-provided content remain subject to their applicable license terms. The accompanying observational dataset ([`10.5281/zenodo.25618005`](https://doi.org/10.5281/zenodo.25618005)) and derived replay data are available under CC BY 4.0, subject to the exclusions described in the dataset license. Third-party dependencies retain their respective licenses.
