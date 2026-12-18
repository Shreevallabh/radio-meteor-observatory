# Historical detectors

These prototypes preserve the detector logic that preceded [the current implementation](../meteor_detector.py). The August 12–13, 2026 archive uses the v6 schema. Revision `b78bfc2` contains the original project and scripts.

For portability, each historical script writes to a separate local file named `meteor_data_vN.csv` in this directory. Older schemas, calibration methods, clock conventions and duration filters vary across versions. The current observatory watches only the live and test files in `Content/Data`.

Use [the active detector guide](../README.md) for setup and commands.
