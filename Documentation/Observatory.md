# Observatory guide

## What the visitor sees

The brightest part of the trail represents an event moving through a stylized sky. The signal determines the visual emphasis. The renderer picks the direction from a repeatable random seed based on the event ID and timestamp, relative to where the visitor is looking.

| Instrument reading | Meaning | Display mapping |
| --- | --- | --- |
| Event ID and time | Identifier (`FM_*`, `Meteor_*`, or legacy `Meteor*`) and recorded timestamp | Displays `UTC` for FM/Geminids records and `local` for legacy v6 rows. |
| Duration | `Blocks * 64 ms` (`65,536 / 1,024,000 s`) for FM/Geminids, or `68.27 ms` for legacy rows | Drives a fast entry flash (`0.26–0.48 s`, `FlashFrac`) followed by a tapering wake (`0.25–1.35 s`) fading back-to-front. |
| Peak | Maximum in-band power during the event | Relative dBFS value shown on the readout. |
| Noise floor | Estimated background baseline at trigger | Relative dBFS value shown on the readout. |
| Above trigger | Peak minus baseline floor minus threshold margin | Higher margins increase streak brightness and intensity scaling. |

The monitor counts new candidates since the level opened. Different stations and antennas measure very different powers for the same meteor. Visual size, direction, speed, altitude and color are artistic choices. A positive margin measures the extent of a threshold crossing and does not independently confirm ionospheric scatter.

## Where the data goes

```text
RTL-SDR ── 1.024 MS/s I/Q ── meteor_detector_fm.py ── meteor_data.csv ───┐
                               M / --test-once ────── meteor_test.csv ───┤
                                                                         ├─ Unreal monitor
Geminids 2026 archive (geminids_2026_replay.csv) ──── R / -MeteorReplay ─┘
```

The live reader follows complete newline-terminated records, ignores comments and headers, and accepts the shared six-column schema across the FM detector (`FM_*`, `Test_*`), curated Geminids archive (`Meteor_*`), and legacy broadband logs (`Meteor<digits>`, `Test<digits>`) for events spanning `2` to `156` blocks (~`0.13–10.0 s`, matching `MAX_METEOR_BLOCKS = 156`). It keeps independent file positions for candidates and tests. Monitoring begins at the file ends so a restart cannot immediately fill the sky with past events. In replay the reader keeps advancing both live cursors without displaying incoming rows. The underlying logs retain those records.

For the `1.024 MS/s` Path-1 FM detector, each Welch PSD block spans `64.00 ms` (`65,536` samples). Unreal checks the CSV files at `250 ms` intervals by default. These timings exclude receiver buffering, rendering, and operating-system delays.

### Curated Geminids 2026 replay

Pressing **R** loads `Content/Data/geminids_2026_replay.csv`, containing `14` curated Tier-1 (`19.000 kHz` FM stereo pilot confirmed) and Tier-2 centered meteor-scatter candidates recorded at `107.500 MHz` during the December 13–15, 2026 Geminids peak. Earlier `90.1 MHz` broadband files remain under `Content/Data/meteor_data_backup/` for historical comparison.

The v6 timestamps mark event closure in local computer time. Both `meteor_detector.py` and `meteor_detector_fm.py` record event start in UTC. The display preserves logged durations and scales block width automatically by row prefix (`FM_*`/`Meteor_*`/`Test_*` at `64.00 ms` vs. legacy `Meteor<digits>` at `68.27 ms`). Consult the [schema and algorithm notes](../Detector/README.md) for detector details.

## Implementation

| Location | Responsibility |
| --- | --- |
| `Content/Observatory` | Default level, night sky and additive meteor shader (`M_RadioTrail`) |
| `Source/MeteorDetection/ObservatoryGameMode.cpp` | Stationary camera, desktop look and OpenXR tracking |
| `Source/MeteorDetection/MeteorFeed.cpp` | File following, multi-format ID parsing (`FM_*`, `Meteor_*`, `Test_*`), and row validation |
| `Source/MeteorDetection/MeteorSpawner.cpp` | Mode changes, fast flash vs. wake lifetime (`FlashFrac`), and sky placement |
| `Source/MeteorDetection/ObservationPanel.cpp` | World-space Slate readout |
| `Tools` | Editable HLSL shaders (`M_NightSky.hlsl`, `M_RadioTrail.hlsl`) and Unreal Python asset builder |

The observatory scene is independent of the interactive XR template; the earlier maps retain their Blueprint and Niagara references. Each active event renders on a narrow additive plane with a fast warm-white entry core and a persistent fading ionized wake (`MaxTrails = 24`).

`Tools/BuildObservatory.py` updates custom HLSL code in place on existing `M_NightSky` and `M_RadioTrail` assets whenever their input pins (`Tex, Strength, Age, FlashFrac`) match. If parameter pins change, delete the target `.uasset` on disk first and re-run `Tools/BuildObservatory.py` outside Play mode to rebuild the material graph cleanly from scratch.

## Verification and troubleshooting

- **Nothing appears.** Start Play before sending a test. Check that the console and Unreal point to the same data directory. The Output Log category `LogMeteor` reports the watched folder, replay count and events. Return from replay with R before testing the live feed.
- **Keys seem unresponsive.** Use the Unreal viewport for R and H. Give the Command Prompt window focus for M, E and Q. A second operator can trigger markers while someone is wearing the headset.
- **Launching from another directory.** Point Python at the script in this checkout, or use `--data-dir` with a copied script. The game accepts `-MeteorDataDir="C:\Observations"` for a writable external live folder. The replay always uses the bundled archive.
- **Testing the reader.** Run `MeteorDetection.CSV.Follow` in Unreal's editor automation tests. It covers partial writes, restart behavior, truncation and test isolation. The standalone game automation test `MeteorDetection.Observatory.Replay` checks the scene and the archive and captures a screenshot. Run it from monitor mode.
- **Starting a demonstration.** Add `-MeteorReplay` to the game command line for automatic replay on launch. A hardware-free session can also use the detector's demo mode.
- **After copying the project.** Generate local solution files before building. Exclude machine-specific build products and cached hot-reload metadata when transferring a checkout between machines or drives.
