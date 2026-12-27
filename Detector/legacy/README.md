# Historical detectors

These prototypes preserve the detector logic that preceded [the current detectors](../README.md).

For portability, each historical script writes to a separate local file named `meteor_data_vN.csv` in this directory. Older schemas, calibration methods, clock conventions, and duration filters vary across versions. The Unreal observatory watches only the live and test CSV files in `Content/Data`.

## Archived logs in `Content/Data/meteor_data_backup/`

- `meteor_data_backed_up_on_Aug_12_2026.csv` uses the **5-column** pre-v6 schema (`RowName,Timestamp,Duration_Blocks,PeakPower_dB,Delta_dB`, no `NoiseFloor_dB`). Its first five rows (`Meteor1`–`Meteor5`, `2026-07-07 01:35:12`–`02:32:18`) are **synthetic mock test rows** originally used to test Unreal Engine visualization; rows beginning at `Meteor6` (`2026-07-07 20:09:49`) are historical broadband observations.
- `meteor_data_backed_up_on_Aug_13_2026.csv` uses the **6-column** v6 schema (with `NoiseFloor_dB`) from early `90.1 MHz` broadband sessions.

Use [the active detector guide](../README.md) for current setup and commands.
