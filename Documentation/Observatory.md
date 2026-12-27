# Observatory guide

## What the visitor sees

The brightest part of the trail represents an event moving through a stylized sky. The signal determines the visual emphasis. The renderer picks the direction from a repeatable random seed based on the event ID and timestamp, relative to where the visitor is looking.

| Instrument reading | Meaning | Display mapping |
| --- | --- | --- |
| Event ID and time | Live feed identifier (`Meteor_*`, or legacy `Meteor<digits>`), `Test_*` marker, and recorded timestamp. Note: `FM_*` IDs appear in the detector's detailed diagnostic CSV while Unreal's live feed receives `Meteor_*` rows. | Displays `UTC` for FM/FFT/Geminids records and `local` for legacy v6 rows. |
| Duration | `Blocks * 64 ms` (`65,536 / 1,024,000 s`) for FM/FFT/Geminids, or `68.27 ms` for legacy rows | Drives a fast entry flash (`0.26–0.48 s`, `FlashFrac`) followed by a tapering wake (`0.25–1.35 s`) fading back-to-front. |
| Peak | Maximum in-band power during the event | Relative dBFS value shown on the readout. |
| Noise floor | Estimated background baseline at trigger | Relative dBFS value shown on the readout. |
| Above trigger | Peak net in-band rise above the baseline after subtracting positive broadband guard-band interference, minus the active trigger threshold (`NetRise_dB - threshold_db`) | Higher margins increase streak brightness and intensity scaling. |

The monitor banner reads `LIVE MONITOR` without assuming a fixed receiver frequency; in replay mode it reads `GEMINIDS 2026 / 107.5 MHz ARCHIVE`. The monitor counts new candidates since the level opened. Different stations and antennas measure very different powers for the same event. Visual size, direction, speed, altitude, and color are artistic choices. A positive margin measures the extent of a threshold crossing and does not confirm ionospheric scatter.

## Where the data goes

```text
RTL-SDR ── 1.024 MS/s I/Q ── meteor_detector_fm.py ── meteor_data.csv ───┐
                        --demo / --test-once / M ──── meteor_test.csv ───┤
                                                                         ├─ Unreal monitor
Geminids 2026 archive (geminids_2026_replay.csv) ──── R / -MeteorReplay ─┘
```

The live reader follows complete newline-terminated records, ignores comments and headers, and accepts the shared six-column schema across the FM detector (`Meteor_*`, `FM_*`, `Test_*`), FFT DTV detector (`Meteor_*`, `Test_*`), curated Geminids archive (`Meteor_*`), and legacy broadband logs (`Meteor<digits>`, `Test<digits>`) for events spanning `2` to `156` blocks (~`0.13–10.0 s`, matching `MAX_METEOR_BLOCKS = 156`). It keeps independent file positions for candidates and tests. Monitoring begins at the file ends so a restart cannot immediately fill the sky with past events. In replay mode, the reader keeps advancing both live cursors without displaying incoming rows; the underlying logs retain those records. Both `meteor_data.csv` and `meteor_test.csv` are created automatically on first run and ignored by Git.

For the `1.024 MS/s` FM detector, each Welch PSD block spans `64.00 ms` (`65,536` samples). Unreal checks the CSV files at `250 ms` intervals by default. Timestamps reflect host UTC block arrival time, excluding receiver buffering, rendering, and operating-system delays.

### Curated Geminids 2026 replay

Pressing **R** loads `Content/Data/geminids_2026_replay.csv`, a curated `14`-row subset of the `15` Tier-1 and Tier-2 catalog records spanning all `13` peak episodes (`6` high-priority Tier-1 and `7` additional Tier-2) recorded on `107.500 MHz` during December 13–15, 2026. The replay omits `G26_N1_03` while retaining both halves (`G26_N2_02` and `G26_N2_03`) of the December 15 two-part transient. Several entries show transient `19.000 kHz` stereo pilot activity, which supports the presence of FM broadcast modulation structure without independently proving meteor-scatter propagation.

The full published dataset (logs, surveys, diagnostic figures, and selected, filtered, and decimated `256 kS/s` I/Q clips, with two commercial-broadcast recordings withheld for copyright reasons) is available on Zenodo: [`10.5281/zenodo.25618005`](https://doi.org/10.5281/zenodo.25618005). Earlier mock tests and `90.1 MHz` broadband logs remain under `Content/Data/meteor_data_backup/`.

The v6 timestamps mark event closure in local computer time. Both `meteor_detector.py` and `meteor_detector_fm.py` record event start in UTC. The display preserves logged durations and scales block width automatically by row prefix (`FM_*`/`Meteor_*`/`Test_*` at `64.00 ms` vs. legacy `Meteor<digits>` at `68.27 ms`). Consult the [detector guide](../Detector/README.md) for signal-processing details.

## Implementation

| Location | Responsibility |
| --- | --- |
| `Content/Observatory` | Default level, night sky, and additive meteor shader (`M_RadioTrail`) |
| `Source/MeteorDetection/ObservatoryGameMode.cpp` | Stationary camera, wide desktop sky FOV (`106 deg`), desktop mouse look, and OpenXR tracking |
| `Source/MeteorDetection/MeteorFeed.cpp` | File following, multi-format ID parsing (`FM_*`, `Meteor_*`, `Test_*`), and row validation |
| `Source/MeteorDetection/MeteorSpawner.cpp` | Mode switching, frustum-space placement, fast flash vs. wake lifetime (`FlashFrac`), and centered bottom readout |
| `Source/MeteorDetection/ObservationPanel.cpp` | World-space Slate readout |
| `Tools` | Editable HLSL shaders (`M_NightSky.hlsl`, `M_RadioTrail.hlsl`) and Unreal Python asset builder |

Each active event renders on a narrow additive plane with a fast warm-white entry core and a tapering wake (`MaxTrails = 24`).

`Tools/BuildObservatory.py` updates custom HLSL code in place on existing `M_NightSky` and `M_RadioTrail` assets whenever their input pins (`Tex, Strength, Age, FlashFrac`) match. If parameter pins change, delete the target `.uasset` on disk first and re-run `Tools/BuildObservatory.py` outside Play mode to rebuild the material graph cleanly from scratch.

## Verification and troubleshooting

- **Nothing appears.** Start Play before sending a test. Check that Python and Unreal point to the same data directory (both default to `Content\Data\`). The Output Log category `LogMeteor` reports the watched folder, replay count, and incoming events. Return from replay with **R** before testing the live feed.
- **Keys seem unresponsive.** Click the Unreal viewport for **R** and **H**. Focus the Command Prompt window for **M**, **E**, and **Q**. A second operator can trigger markers while someone is wearing the headset.
- **Launching from another directory.** Set `METEOR_DATA_DIR` or pass `--data-dir` to Python, and pass `-MeteorDataDir="C:\path\to\observations"` to Unreal. The replay always uses the bundled archive.
- **Testing the reader and scene.** Run `MeteorDetection.CSV.Follow` in Unreal editor automation tests (`-NullRHI`). It covers partial writes, restart behavior, truncation, and test isolation. Run `MeteorDetection.Observatory.Replay` in standalone game mode (`-game`) to verify the scene and replay archive and capture a screenshot.
- **Starting a demonstration.** Add `-MeteorReplay` to the game command line for automatic replay on launch, or run `py Detector\meteor_detector_fm.py --demo` / `--test-once`.
- **After cloning the repository.** Open `MeteorDetection.uproject` and build **MeteorDetectionEditor / Development / Win64**; Visual Studio solution files (`.sln`/`.slnx`) are generated locally and excluded from Git.
