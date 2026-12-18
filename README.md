# Radio Meteor Observatory

A desktop and OpenXR exhibit built in Unreal Engine 5.8. An RTL-SDR receiver supplies radio samples to a Python detector. When the detector logs a short burst, Unreal draws a trail and shows the signal measurements that produced it.

![A recorded Geminids 2026 candidate above the observatory horizon](Documentation/Observatory.png)

**What does the station measure?** A meteor entering the upper atmosphere leaves an ionized trail that can briefly reflect a distant commercial FM broadcast toward a local receiver. This station measures in-band radio power changes above the background floor while subtracting broadband interference. Interference and aircraft scatter can also trigger the detector, so recorded triggers should be treated as candidates unless verified by signal structure and multi-night controls. The sky, stars and flight paths in Unreal are illustrative.

## Try the Geminids 2026 replay

1. On Windows, install Unreal Engine 5.8 and Visual Studio 2022 with Game development with C++, the MSVC toolchain and a Windows SDK.
2. Open `MeteorDetection.uproject`. Build the project modules if prompted. For an IDE build, regenerate the project files for your checkout and build **MeteorDetectionEditor / Development / Win64**.
3. Play the default **L_Observatory** level. Use **VR Preview** with an active OpenXR headset or the regular desktop viewport. Click the game viewport for keyboard focus.
4. Press **R** to replay the 14 curated candidates recorded during the December 13–15, 2026 Geminids peak on `107.5 MHz` (`Content/Data/geminids_2026_replay.csv`). Each entry appears 3.5 seconds after the previous one. Press **R** again to return to live monitoring, or **H** to hide and restore the instrument panel.

The replay runs entirely in Unreal. It uses a fixed exhibit cadence and displays the recorded UTC timestamp of each candidate. Desktop viewers can look around with the mouse. In VR, the readout stays in place as you look around. Hide and restore it to place it in front of you again.

## Send a test meteor

Start **L_Observatory** in live monitor mode, open **Command Prompt** in the project root, and run the demonstration script (no SDR hardware required):

```bat
py Detector\meteor_detector.py --demo
```

Focus the detector console and press **M**. The readout should say **TEST / SYNTHETIC MARKER**. Press **M** again to cycle through different intensities and lengths. **E** toggles console icons, and **Q** quits. To inject one test marker and exit immediately:

```bat
py Detector\meteor_detector.py --test-once --no-emoji
```

When running the live `107.5 MHz` FM detector, you can also press **M** directly inside that console to write a `Test_*` marker into `Content/Data/meteor_test.csv`. Synthetic markers stay out of the candidate log and count. Start Unreal before testing so the file follower starts at the end of existing logs.

## Observe live with an RTL-SDR

Install NumPy, make `rtl_sdr.exe` available on `PATH` (or in your working directory), and scan the FM band to find your quietest local empty channel with zero ADC saturation:

```bat
py -m pip install -r Detector\requirements.txt
Detector\run_fm_scan.cmd
```

Launch the narrowband FM forward-scatter detector on your selected target channel (e.g., `107.5 MHz`, `36 dB` gain, `1.0 dB` net-rise threshold):

```bat
Detector\run_fm_detector.cmd 107.5 36 1.0
```

Live detections write to `Content/Data/meteor_data.csv`, raw `256 kS/s` I/Q clips are saved per event under the dated session folder, and Unreal automatically displays new arrivals whenever it is in live monitor mode (or resumes live updates after replay ends). Check the detector console for receiver activity and `StationOn` suppression status.

## Explore the project

- [Detector guide](Detector/README.md) covers the signal processing, command-line controls, timestamp conventions, and unit tests.
- [Observatory guide](Documentation/Observatory.md) explains the visualization, CSV reader schema, shader assets, and troubleshooting.
- [Curated Geminids 2026 replay archive](Content/Data/geminids_2026_replay.csv) contains the 14 Tier-1 and Tier-2 FM forward-scatter candidates replayed by `AMeteorSpawner`.
- [Archived August 2026 observations](Content/Data/meteor_data_backup/) preserve early `90.1 MHz` broadband logs for historical comparison.
- [Historical detectors](Detector/legacy/) preserve versions 2 through 6 for method comparisons.
- [Citation metadata](CITATION.cff) identifies the software's author. For reproducibility, include the exact commit or release and the observation file used in your work.
