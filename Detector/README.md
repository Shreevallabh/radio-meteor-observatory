# Radio event detector

Use Python 3.10 or newer. Run the examples from the project root in **Windows Command Prompt**. The script locates `Content\Data` relative to its own location. You can leave the source in this repository and run it from a different working directory.

## Try the visualization

Start Play or VR Preview in Unreal, then run the following command.

```bat
py -3.13 Detector\meteor_detector.py --demo
```

Keep the detector console focused for keyboard shortcuts. With a headset on, a second operator can use the console. Test mode uses only the Python standard library.

| Key | Effect |
| --- | --- |
| M | Append one synthetic event. Repeated presses cycle through medium, weak and strong examples. |
| E | Toggle icons for subsequent console lines. Start with `--no-emoji` for clean screenshots. |
| Q | End the session. Ctrl+C also stops the process. |

For a repeatable one-shot check, use `py -3.13 Detector\meteor_detector.py --test-once --no-emoji`. This appends one marker and exits. Both modes exercise the CSV-to-Unreal path. Automated tests below exercise signal processing separately.

## Capture live candidates

Install NumPy in the Python environment used to run the script. Adjust the Python launcher version if needed.

```bat
py -3.13 -m pip install -r Detector\requirements.txt
rtl_sdr -f 90.1M -s 240000 -g 40 - | py -3.13 Detector\meteor_detector.py --frequency-mhz 90.1 --gain-db 40
```

Use Command Prompt for the binary pipe. If `rtl_sdr.exe` is outside PATH, quote its full path or run from the receiver tools directory and quote the script's full path. If the Python launcher fails, substitute the quoted path to your Python executable for `py -3.13`. For a standalone copy of the script, supply `--data-dir "C:\path\to\MeteorDetection\Content\Data"` or the equivalent directory on your computer.

The sample frequency and gain reproduce historical *declared* settings. Verify local reception conditions before selecting an observing channel. The receiver flags control the tuner. Python's frequency and gain options record operator-supplied metadata. Set both sides consistently. Use the fixed sample rate shown above. Adjust the power trigger with `--threshold-db` (default 1.0).

On Windows, **M**, **E** and **Q** also work during live capture, including calibration and pauses in the receiver stream. On other platforms use a second terminal with `--test-once` or run `--demo` and press Enter after each command. Use one writer per output file at a time.

## Measure sensitivity during an observing run

For a more sensitive trial, choose a new output directory and hold the antenna and gain fixed. The following example lowers the trigger margin from 1.0 to 0.7 dB. It also records the power of every monitored block and saves short raw clips for later review. Both extra recordings are optional.

```bat
rtl_sdr -f 90.1M -s 240000 -g 40 - | py -3.13 Detector\meteor_detector.py --frequency-mhz 90.1 --gain-db 40 --threshold-db 0.7 --log-blocks --save-iq --data-dir "%USERPROFILE%\Documents\MeteorObservations\90.1MHz-trial"
```

On Windows, use **-** to lower the threshold by 0.1 dB (more sensitive) and **+** or **=** to raise it by 0.1 dB. No Enter key is needed. The minimum for keyboard adjustments is 0.1 dB. A change waits for any active event to finish, closes the current reporting window and records the new setting in the observation log. Use **Q** to finish the run and save the last partial summary.

Watch a few full summaries before adjusting. For example, a maximum rise of +0.56 dB at a 0.7 dB threshold gives a best margin of −0.14 dB. No block crossed the trigger. When many bursts are already crossing the threshold, check the rejection counts before lowering it. Repeated recalibrations or a flood of candidates warrant a higher threshold and a check for interference. A lower threshold also admits more noise. Keep the setting fixed during any interval used to compare event rates.

### What gets recorded

- `meteor_diagnostics.csv` gets a row for every 879 monitored blocks (about 60 seconds of samples), including quiet intervals. Calibration is excluded. Shorter windows are labeled in `Reason`. The live status every 75 blocks shows session totals, while summary counts apply to one window. Timestamps are UTC. Compare sample duration with clock time to spot gaps.
- `--log-blocks` writes `meteor_blocks.csv` with each monitored block's timestamp, index, power, floor before the decision, threshold, rise, trigger result and rail percentage. Allow roughly 5–6 MB per hour. Calibration gaps in block numbers are expected.
- `--save-iq` writes `IQ/Meteor1.cu8`, etc., matched by event ID. Each file is unsigned 8-bit interleaved I,Q at 240,000 pairs/s. The first trigger is 15 blocks (1.024 s) into the file. Each clip includes another 15 blocks after the last high block. Up to 250 accepted events per run are saved (at most 615 MB total per run). When the limit is reached or a clip cannot be saved, CSV logging continues. Existing clips are never overwritten.
- Test markers stay separate. They do not pass through signal processing or produce raw clips.

| Summary field | Interpretation |
| --- | --- |
| MaxRise_dB | Largest block power minus that block's pre-update floor, in dB. |
| MaxMargin_dB | Maximum rise minus the trigger setting. The detector uses a strict greater-than comparison before rounding. |
| AboveBlocks / Crossings | Blocks over the threshold / transitions from below or equal to above. Several crossings can belong to one event. |
| Candidates / TooShort / TooLong | Event decisions made during this window. An event crossing the window boundary is counted when it closes. |
| RailPercent | Percentage of individual I or Q bytes equal to 0 or 255. Frequent hits may indicate clipping. Zero hits cannot rule out RF overload. |
| State / Reason | Detector state at the end of the window and why it closed. |

## Interpreting the CSV files

- `meteor_data.csv` contains candidate records named `Meteor1`, `Meteor2` and so on. Skip lines beginning with `#` when reading event rows. Those lines document session settings, calibration, threshold changes, input interruptions and shutdown.
- `meteor_test.csv` contains synthetic records named `Test1`, `Test2` and so on. Generating a test marker leaves the detector state and observation file untouched.
- Both files have a six-column header. If a file has an incompatible header, archive the file or select another output directory before starting.

| Column | Meaning in v7 |
| --- | --- |
| RowName | Sequential identifier within that file. |
| Timestamp | UTC computer time when the first above-threshold block finished arriving, or the test trigger time. Receiver buffering can delay it. |
| Duration_Blocks | Inclusive span from first to last above-threshold block, including short internal gaps. One block spans about 68.27 ms. |
| PeakPower_dB | Highest block statistic in the event, in relative digital power units. |
| Delta_dB | Peak minus the trigger level, where trigger level = noise floor + configured margin. |
| NoiseFloor_dB | Estimated background block power at event onset. |

**Historical data.** The v6 detector recorded local computer time when the event closed, without a time-zone offset. Its duration was the difference between endpoint indices. The v7 duration includes both endpoints. Keep that distinction when comparing old logs with a new session.

## Detection method and limits

Each block contains 16,384 unsigned 8-bit I/Q pairs. The detector centers and scales each channel, computes I² + Q², takes the 95th percentile, and converts it to decibels. The initial baseline is the median of 100 blocks (about 6.83 s). While idle, the detector tracks the baseline with an exponential moving average (weight 0.005).

A block above threshold starts an event. The baseline freezes until 30 consecutive quiet blocks have passed (about 2.05 s). Only spans of 2–45 blocks are logged. The post-event wait adds latency. At shutdown, partial events are discarded. In v7.1, tracking for 10 seconds without closing causes one overlength rejection and a fresh 100-block calibration. If no complete input block arrives for five seconds, the detector warns once. On resumption it discards any incomplete event and recalibrates to avoid joining separate observations across the gap. It cannot restart a stopped receiver.

This is a broadband burst detector. Other sources can trigger it, and the duration filter can reject genuine echoes. Treat each entry as an unverified candidate. The CSV alone cannot establish a meteor's direction, altitude or mass.

## Verify the detector offline

```bat
py -3.13 -m unittest discover -s Detector -v
```

The tests use temporary files, generated I/Q samples and simulated keypresses. They cover duration bounds, interrupted events, threshold changes, quiet windows, recalibration, clip contents and limits, resuming an older file, test isolation and console controls.
