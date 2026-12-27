"""Run from the repository root with python -m unittest discover -s Detector."""

import csv
import io
import os
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import meteor_detector as meteor


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.detector = meteor.Detector(threshold_db=1.0)
        for _ in range(meteor.CALIBRATION_BLOCKS):
            self.detector.process(-15.0, "startup")

    def send(self, count, power):
        for _ in range(count):
            event = self.detector.process(power, "now")
        return event

    def test_bounds_and_inclusive_duration(self):
        for size in (1, 2, 45, 46):
            with self.subTest(size=size):
                self.send(size, -13.5)
                event = self.send(meteor.QUIET_BLOCKS, -15.0)
                if size in (2, 45):
                    self.assertEqual(event.blocks, size)
                else:
                    self.assertIsNone(event)
        self.assertEqual(self.detector.rejected, 2)

    def test_gap_and_quiet_window(self):
        self.detector.process(-13.8, "onset")
        self.assertIsNone(self.send(meteor.QUIET_BLOCKS - 1, -18.0))
        self.send(1, -13.0)
        self.assertIsNone(self.send(meteor.QUIET_BLOCKS - 1, -18.0))
        event = self.send(1, -18.0)
        self.assertEqual(event, meteor.Event("onset", meteor.QUIET_BLOCKS + 1, -13, 1, -15))


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.live = self.directory / "meteor_data.csv"
        self.test = self.directory / "meteor_test.csv"

    def run_cli(self, *args, data=b""):
        command = [sys.executable, "-B", meteor.__file__, "--data-dir", str(self.directory),
                   "--no-emoji", *args]
        return subprocess.run(command, input=data, capture_output=True, timeout=15)

    def test_test_once_cannot_append_to_science_log(self):
        self.live.write_bytes(b"existing science data")
        result = self.run_cli("--test-once")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"TEST  Test1", result.stdout)
        self.assertTrue(result.stdout.startswith(b"TEST  "))
        self.assertEqual(self.live.read_bytes(), b"existing science data")
        self.assertIn("Test1,", self.test.read_text())
        self.assertFalse((self.directory / "meteor_diagnostics.csv").exists())
        self.assertFalse((self.directory / "meteor_blocks.csv").exists())
        self.assertFalse(list(self.directory.rglob("*.cu8")))

    def test_key_bindings(self):
        console = meteor.Console(emoji=True)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertTrue(meteor.handle_key("e", self.directory, console))
            self.assertFalse(console.emoji)
            self.assertTrue(meteor.handle_key("m", self.directory, console))
            self.assertFalse(meteor.handle_key("q", self.directory, console))
        self.assertIn("TEST  Test1", output.getvalue())
        self.assertFalse(self.live.exists())

    @unittest.skipUnless(sys.platform == "win32", "live hotkeys use the Windows console")
    def test_live_keys_while_pipe_stalls(self):
        # Simulate an idle receiver and a console keypress on the main thread.
        args = SimpleNamespace(data_dir=self.directory, threshold_db=1.0,
                               frequency_mhz=None, gain_db=None, save_iq=False, log_blocks=False)
        with open(__file__, "rb") as fake_pipe, patch.object(sys, "stdin", fake_pipe), \
                patch.object(meteor, "read_blocks"), patch.object(meteor, "read_key", side_effect=["m", "q"]), \
                redirect_stdout(io.StringIO()):
            meteor.run_live(args, meteor.Console(emoji=False))
        self.assertIn("Test1,", self.test.read_text())
        self.assertNotIn("Test1,", self.live.read_text())

    def test_live_iq_pipeline_and_resume(self):
        # Single-tone constant envelope blocks make calibration and burst power reproducible.
        quiet = bytes([144, 128]) * meteor.BLOCK_SIZE
        loud = bytes([160, 128]) * meteor.BLOCK_SIZE
        samples = quiet * meteor.CALIBRATION_BLOCKS + loud * 3 + quiet * meteor.QUIET_BLOCKS
        self.live.write_text(",".join(meteor.HEADER) + "\nMeteor9,legacy,15,-11,1,-13")
        result = self.run_cli(data=samples)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.test.exists())
        rows = list(csv.reader(line for line in self.live.read_text().splitlines() if not line.startswith("#")))
        self.assertEqual(len(rows), 3)
        name, timestamp, blocks, peak, margin, floor = rows[-1]
        self.assertEqual((name, blocks), ("Meteor10", "3"))
        self.assertTrue(timestamp.endswith("Z"))
        self.assertAlmostEqual(float(peak) - float(floor) - 1.0, float(margin), delta=0.02)

    def csv_records(self, filename):
        with (self.directory / filename).open(encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(line for line in source if not line.startswith("#")))

    def test_threshold_changes_candidate_decision_for_same_input(self):
        quiet = bytes([192, 128]) * meteor.BLOCK_SIZE
        burst = bytes([197, 128]) * meteor.BLOCK_SIZE
        samples = quiet * meteor.CALIBRATION_BLOCKS + burst * 3 + quiet * meteor.QUIET_BLOCKS
        for index, (threshold, count) in enumerate(((1.0, 0), (0.5, 1)), start=1):
            with self.subTest(threshold=threshold):
                result = self.run_cli("--threshold-db", str(threshold), data=samples)
                self.assertEqual(result.returncode, 0, result.stderr)
                # Each short run appends one partial summary, excluding calibration.
                summaries = self.csv_records("meteor_diagnostics.csv")
                self.assertEqual(len(summaries), index)
                row = summaries[-1]
                self.assertEqual(int(row["Blocks"]), 3 + meteor.QUIET_BLOCKS)
                self.assertEqual(float(row["Threshold_dB"]), threshold)
                self.assertAlmostEqual(float(row["MaxRise_dB"]), 0.65, delta=0.02)
                self.assertEqual(int(row["AboveBlocks"]), 3 * count)
                self.assertEqual(int(row["Crossings"]), count)
                self.assertEqual(int(row["Candidates"]), count)
                self.assertEqual(int(row["TooShort"]), 0)
                self.assertEqual(int(row["TooLong"]), 0)
                self.assertEqual(float(row["RailPercent"]), 0.0)
                self.assertEqual(len(self.csv_records("meteor_data.csv")), count)
        self.assertFalse((self.directory / "meteor_blocks.csv").exists())
        self.assertFalse(list(self.directory.rglob("*.cu8")))

    def test_diagnostics_separate_threshold_crossings_and_duration_rejections(self):
        quiet = bytes([192, 128]) * meteor.BLOCK_SIZE
        loud = bytes([220, 128]) * meteor.BLOCK_SIZE
        silence = quiet * meteor.QUIET_BLOCKS
        # The two bursts in the middle merge into one candidate with a short gap.
        samples = (quiet * meteor.CALIBRATION_BLOCKS + loud + silence
                   + loud * 2 + quiet * 3 + loud * 2 + silence
                   + loud * (meteor.MAX_BLOCKS + 1) + silence)
        result = self.run_cli(data=samples)
        self.assertEqual(result.returncode, 0, result.stderr)
        row, = self.csv_records("meteor_diagnostics.csv")
        self.assertEqual(int(row["Crossings"]), 4)
        self.assertEqual(int(row["AboveBlocks"]), 1 + 4 + meteor.MAX_BLOCKS + 1)
        self.assertEqual(int(row["Candidates"]), 1)
        self.assertEqual(int(row["TooShort"]), 1)
        self.assertEqual(int(row["TooLong"]), 1)

    def test_minute_boundary_and_byte_rail_percentage(self):
        quiet = bytes([192, 128]) * meteor.BLOCK_SIZE
        # Exactly two of every eight I/Q bytes touch a rail, one at each extreme.
        mixed = bytes([0, 128, 192, 255, 192, 128, 192, 128]) * (meteor.BLOCK_SIZE // 4)
        samples = quiet * (meteor.CALIBRATION_BLOCKS + 879) + mixed
        result = self.run_cli(data=samples)
        self.assertEqual(result.returncode, 0, result.stderr)
        full, partial = self.csv_records("meteor_diagnostics.csv")
        self.assertEqual([int(full["Blocks"]), int(partial["Blocks"])], [879, 1])
        self.assertEqual(float(full["RailPercent"]), 0.0)
        self.assertAlmostEqual(float(partial["RailPercent"]), 25.0)
        self.assertEqual([int(full["AboveBlocks"]), int(partial["AboveBlocks"])], [0, 1])
        self.assertEqual(int(partial["Candidates"]), 0)

    def test_raw_clip_and_block_log(self):
        quiet = bytes([192, 128]) * meteor.BLOCK_SIZE
        loud = bytes([220, 128]) * meteor.BLOCK_SIZE
        tail = bytes([190, 128]) * meteor.BLOCK_SIZE
        before = quiet * 20
        event = loud * 3
        after = tail * meteor.QUIET_BLOCKS
        samples = quiet * meteor.CALIBRATION_BLOCKS + before + event + after
        result = self.run_cli("--save-iq", "--log-blocks", data=samples)
        self.assertEqual(result.returncode, 0, result.stderr)
        clip = self.directory / "IQ" / "Meteor1.cu8"
        self.assertEqual(list(self.directory.rglob("*.cu8")), [clip])
        self.assertEqual(clip.read_bytes(), quiet * 15 + event + tail * 15)
        blocks = self.csv_records("meteor_blocks.csv")
        self.assertEqual(len(blocks), 20 + 3 + meteor.QUIET_BLOCKS)

    def test_sustained_signal_recalibrates_once_and_recovers(self):
        quiet = bytes([160, 128]) * meteor.BLOCK_SIZE
        raised = bytes([180, 128]) * meteor.BLOCK_SIZE
        loud = bytes([205, 128]) * meteor.BLOCK_SIZE
        samples = (quiet * meteor.CALIBRATION_BLOCKS
                   + raised * (meteor.MAX_TRACKING_BLOCKS + meteor.CALIBRATION_BLOCKS + 10)
                   + loud * 4 + raised * meteor.QUIET_BLOCKS)
        result = self.run_cli(data=samples)
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second = self.csv_records("meteor_diagnostics.csv")
        self.assertEqual(int(first["TooLong"]), 1)
        self.assertEqual(int(first["AboveBlocks"]), meteor.MAX_TRACKING_BLOCKS)
        self.assertEqual(int(second["Candidates"]), 1)
        self.assertEqual(int(second["Blocks"]), 44)
        self.assertEqual(self.live.read_text().count("CALIBRATION COMPLETE"), 2)
        self.assertIn("Recalibrations: 1", self.live.read_text())

    def live_session(self):
        args = SimpleNamespace(data_dir=self.directory, threshold_db=0.7,
                               frequency_mhz=90.1, gain_db=40, save_iq=True, log_blocks=True)
        files = ExitStack()
        self.addCleanup(files.close)
        return meteor.LiveSession(args, meteor.Console(False), files)

    def test_threshold_change_waits_for_event_and_logs_old_and_new_values(self):
        import numpy as np
        quiet = bytes([192, 128]) * meteor.BLOCK_SIZE
        burst = bytes([198, 128]) * meteor.BLOCK_SIZE
        with redirect_stdout(io.StringIO()):
            session = self.live_session()
            for _ in range(meteor.CALIBRATION_BLOCKS):
                session.process(quiet, "calibration", np)
            session.process(burst, "start", np)
            session.adjust("+")
            self.assertEqual(session.detector.threshold_db, 0.7)
            session.process(burst, "end", np)
            for _ in range(meteor.QUIET_BLOCKS):
                session.process(quiet, "tail", np)
            self.assertEqual(session.detector.threshold_db, 0.8)
            session.process(burst, "no trigger at 0.8", np)
            session.adjust("-")
            self.assertEqual(session.detector.threshold_db, 0.7)
            session.finish("quit")
        old, new = self.csv_records("meteor_diagnostics.csv")
        self.assertEqual((old["Candidates"], old["Threshold_dB"]), ("1", "0.7"))
        self.assertEqual((new["AboveBlocks"], new["Threshold_dB"]), ("0", "0.8"))
        self.assertEqual(self.live.read_text().count("# THRESHOLD"), 2)
        self.assertEqual(len(self.csv_records("meteor_data.csv")), 1)
        self.assertEqual(self.csv_records("meteor_blocks.csv")[-1]["Threshold_dB"], "0.8")

    def test_pipe_gap_discards_pending_burst_and_warns_once(self):
        import numpy as np
        quiet = bytes([192, 128]) * meteor.BLOCK_SIZE
        burst = bytes([220, 128]) * meteor.BLOCK_SIZE
        with redirect_stdout(io.StringIO()):
            session = self.live_session()
            for _ in range(meteor.CALIBRATION_BLOCKS):
                session.process(quiet, "calibration", np)
            session.process(burst, "start", np)
            queue = Mock()
            queue.get.side_effect = [meteor.Empty(), meteor.Empty(), (quiet, "new"), None]
            with patch.object(meteor, "read_key", return_value=""), \
                    patch.object(meteor.time, "monotonic", side_effect=[0, 6, 7]):
                self.assertEqual(meteor.monitor(session, queue, self.directory, np), "end of stream")
            self.assertIsNone(session.detector.start)
            self.assertEqual(len(session.detector.calibration), 1)
            self.assertEqual(len(session.clips.history), 1)
            session.finish("end of stream")
        text = self.live.read_text()
        self.assertEqual(text.count("NO I/Q"), 1)
        self.assertEqual(text.count("I/Q RESUMED"), 1)
        self.assertFalse(self.csv_records("meteor_data.csv"))

    def test_clip_limit_preserves_candidate_logging(self):
        import numpy as np
        quiet = bytes([192, 128]) * meteor.BLOCK_SIZE
        burst = bytes([220, 128]) * meteor.BLOCK_SIZE
        with redirect_stdout(io.StringIO()), patch.object(meteor, "CLIP_LIMIT", 1):
            session = self.live_session()
            for _ in range(meteor.CALIBRATION_BLOCKS):
                session.process(quiet, "calibration", np)
            for duration in [meteor.MAX_BLOCKS, 3]:
                for _ in range(duration):
                    session.process(burst, "burst", np)
                for _ in range(meteor.QUIET_BLOCKS):
                    session.process(quiet, "tail", np)
            session.finish("quit")
        self.assertEqual(len(self.csv_records("meteor_data.csv")), 2)
        clip, = list(self.directory.rglob("*.cu8"))
        self.assertEqual(clip.read_bytes(), quiet * 15 + burst * meteor.MAX_BLOCKS + quiet * 15)

    def test_invalid_header_stops_before_appending(self):
        self.test.write_bytes(b"invalid header")
        result = self.run_cli("--test-once")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.test.read_bytes(), b"invalid header")

    def test_mixed_fm_and_legacy_csv_compatibility(self):
        self.live.write_text(
            ",".join(meteor.HEADER) + "\n"
            "Meteor_20261225_230507_1,2026-12-25 23:05:07.100,4,-55.00,0.50,-56.50\n"
            "FM_20261225_230600_0001,2026-12-25 23:06:00.200,3,-54.00,0.40,-55.40\n"
            "Meteor9,2026-12-25 23:07:00.000,5,-53.00,0.80,-54.80\n",
            encoding="utf-8",
        )
        live_log = meteor.EventLog(self.directory, test=False)
        written = live_log.write(meteor.Event("2026-12-25T23:08:00.000Z", 3, -52.0, 0.7, -53.7))
        self.assertEqual(written, "Meteor10")

        self.test.write_text(
            ",".join(meteor.HEADER) + "\n"
            "Test_20261225_230507_1,2026-12-25 23:05:07.100,5,-52.50,1.50,-55.00\n",
            encoding="utf-8",
        )
        test_log = meteor.EventLog(self.directory, test=True)
        self.assertEqual(test_log.write(meteor.Event("2026-12-25T23:09:00.000Z", 5, -52.5, 1.5, -55.0)), "Test1")

    def test_meteor_data_dir_env_override(self):
        env = dict(os.environ, METEOR_DATA_DIR=str(self.directory))
        result = subprocess.run(
            [sys.executable, "-B", str(Path(meteor.__file__)), "--test-once", "--no-emoji"],
            capture_output=True, text=True, env=env, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.test.exists())


if __name__ == "__main__":
    unittest.main()
