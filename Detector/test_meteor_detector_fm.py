"""Offline DSP, immunity, benchmark, and integration tests for the FM meteor pipeline."""

from __future__ import annotations

import csv
import math
import os
from pathlib import Path
import tempfile
import time
import unittest

import numpy as np

from meteor_detector_fm import (
    BLOCK_SIZE_IN,
    CALIBRATION_BLOCKS,
    DEFAULT_DATA_DIR,
    SAMPLE_RATE_CLIP,
    SAMPLE_RATE_IN,
    TARGET_OFFSET_HZ,
    UNREAL_HEADER,
    ClipRecorder256k,
    FMMeteorDetector,
    LiveFMSession,
    measure_19k_pilot_snr,
    to_cu8_bytes,
)
from scan_fm_band import format_top_table, rank_fm_channels, run_scan


def _make_noise_block(rng: np.random.Generator, sigma: float = 0.08) -> np.ndarray:
    return (
        rng.normal(0.0, sigma, BLOCK_SIZE_IN)
        + 1j * rng.normal(0.0, sigma, BLOCK_SIZE_IN)
    ).astype(np.complex64)


class TestFMMeteorDetector(unittest.TestCase):
    def test_01_thermal_noise_zero_false_alarms(self) -> None:
        rng = np.random.default_rng(1)
        det = FMMeteorDetector(offset_hz=TARGET_OFFSET_HZ, threshold_db=1.0)
        net_rises: list[float] = []
        for _ in range(250):
            m, ev, _ = det.process_block(to_cu8_bytes(_make_noise_block(rng)))
            self.assertIsNone(ev)
            if m.calibrated:
                net_rises.append(m.net_rise_db)
        self.assertEqual(det.candidates, 0)
        self.assertEqual(det.too_short, 0)
        self.assertLess(float(np.std(net_rises)), 0.15)
        self.assertLess(max(net_rises), 0.5)

    def test_02_synthetic_fm_burst_with_19k_pilot_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = LiveFMSession(
                target_mhz=91.9,
                gain_db=28.0,
                threshold_db=1.0,
                data_dir=tmp,
                save_iq=True,
                use_emoji=False,
                demo=True,
            )
            rc = sess.run()
            self.assertEqual(rc, 0)
            self.assertEqual(sess.detector.candidates, 1)

            # Demo runs must NEVER create or modify scientific meteor_data.csv
            self.assertFalse(os.path.exists(os.path.join(tmp, "meteor_data.csv")))
            self.assertTrue(os.path.basename(sess.run_dir).startswith("FM_Demo_"))

            # Synthetic burst must go to meteor_test.csv with Test_* prefix
            test_csv = os.path.join(tmp, "meteor_test.csv")
            self.assertTrue(os.path.exists(test_csv))
            with open(test_csv, newline="", encoding="utf-8") as f:
                rows = [r for r in csv.reader(f) if r and not r[0].startswith("#")]
            self.assertEqual(rows[0], UNREAL_HEADER)
            self.assertEqual(len(rows), 2)
            self.assertTrue(rows[1][0].startswith("Test_"))
            self.assertGreater(int(rows[1][2]), 1)

            # Check detailed events CSV + 19 kHz pilot jump during burst
            ev_csv = os.path.join(sess.run_dir, "meteor_events_fm.csv")
            with open(ev_csv, newline="", encoding="utf-8") as f:
                ev_rows = list(csv.reader(f))
            self.assertEqual(len(ev_rows), 2)
            hdr = {name: i for i, name in enumerate(ev_rows[0])}
            ev = ev_rows[1]
            self.assertEqual(ev[hdr["Category"]], "Meteor")
            self.assertTrue(ev[hdr["EventID"]].startswith("FM_DEMO_"))
            pilot_pre = float(ev[hdr["PilotPre_dB"]])
            pilot_burst = float(ev[hdr["PilotBurst_dB"]])
            pilot_post = float(ev[hdr["PilotPost_dB"]])
            self.assertGreater(pilot_burst, 10.0)
            self.assertGreater(pilot_burst - pilot_pre, 5.0)
            self.assertGreater(pilot_burst - pilot_post, 5.0)

            # Check 256 kS/s IQ clip file saved in isolated demo folder
            iq_dir = os.path.join(sess.run_dir, "IQ_fm")
            clips = os.listdir(iq_dir)
            self.assertEqual(len(clips), 1)
            self.assertTrue(clips[0].endswith(".cu8"))
            self.assertGreater(os.path.getsize(os.path.join(iq_dir, clips[0])), 65536)

            # Check diagnostics CSV
            self.assertTrue(os.path.exists(sess.diag_path))

    def test_03_broadband_rfi_immunity_via_guard_gaps(self) -> None:
        rng = np.random.default_rng(7)
        det = FMMeteorDetector(offset_hz=TARGET_OFFSET_HZ, threshold_db=1.0)
        for _ in range(CALIBRATION_BLOCKS + 10):
            det.process_block(to_cu8_bytes(_make_noise_block(rng, sigma=0.05)))

        # Wideband noise jump raising the entire 1 MHz passband by ~4.5 dB
        max_net = -999.0
        for _ in range(25):
            m, ev, _ = det.process_block(to_cu8_bytes(_make_noise_block(rng, sigma=0.09)))
            self.assertIsNone(ev)
            max_net = max(max_net, m.net_rise_db)
        self.assertEqual(det.candidates, 0)
        self.assertLess(max_net, 1.0)

    def test_04_adjacent_channel_immunity(self) -> None:
        rng = np.random.default_rng(11)
        det = FMMeteorDetector(offset_hz=TARGET_OFFSET_HZ, threshold_db=1.0)
        t_idx = np.arange(BLOCK_SIZE_IN, dtype=np.float64) / float(SAMPLE_RATE_IN)

        # Steady moderate carriers on -200 kHz and +200 kHz neighbors relative to target
        # (-100 kHz and +300 kHz relative to DC tune), then strong fade-up on +200 kHz neighbor
        for b in range(CALIBRATION_BLOCKS + 35):
            sig = _make_noise_block(rng, sigma=0.04)
            adj_amp = 0.04 if b < CALIBRATION_BLOCKS + 10 else 0.30
            sig += (
                adj_amp * np.exp(1j * 2.0 * math.pi * 300_000.0 * t_idx)
            ).astype(np.complex64)
            sig += (
                0.04 * np.exp(1j * 2.0 * math.pi * (-100_000.0) * t_idx)
            ).astype(np.complex64)
            m, ev, _ = det.process_block(to_cu8_bytes(sig))
            self.assertIsNone(ev)
            if b >= CALIBRATION_BLOCKS + 15:
                self.assertGreater(m.adj_rise_db, 5.0)

        self.assertEqual(det.candidates, 0)

    def test_05_realtime_cpu_budget_under_25ms(self) -> None:
        rng = np.random.default_rng(99)
        det = FMMeteorDetector(offset_hz=TARGET_OFFSET_HZ, threshold_db=1.0)
        clip_rec = ClipRecorder256k(iq_dir=tempfile.gettempdir(), save_iq=False)
        sample_blocks = [to_cu8_bytes(_make_noise_block(rng)) for _ in range(120)]

        # Warmup calibration
        for raw in sample_blocks[:CALIBRATION_BLOCKS]:
            det.process_block(raw, clip_recorder=clip_rec)

        t0 = time.perf_counter()
        n_bench = 100
        for i in range(n_bench):
            det.process_block(sample_blocks[CALIBRATION_BLOCKS + (i % 20)], clip_recorder=clip_rec)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0 / float(n_bench)
        self.assertLess(
            elapsed_ms,
            25.0,
            f"Block processing took {elapsed_ms:.2f} ms/block (>= 25 ms limit)",
        )

    def test_06_scan_fm_band_preview_100_channels(self) -> None:
        summary = run_scan(seconds=1.2, preview=True)
        ranked = summary["ranked_channels"]
        self.assertEqual(len(ranked), 100)
        freqs = sorted(round(r["freq_mhz"], 1) for r in ranked)
        self.assertAlmostEqual(freqs[0], 88.1)
        self.assertAlmostEqual(freqs[-1], 107.9)

        by_f = {round(r["freq_mhz"], 1): r for r in ranked}
        # Local occupied stations in preview must show high 19 kHz pilot SNR & rank near bottom
        self.assertGreater(by_f[90.5]["pilot_19k_db"], 10.0)
        self.assertGreater(by_f[90.5]["rank"], 80)
        # Top ranked channel should be quiet with low 19 kHz pilot SNR
        self.assertLess(ranked[0]["pilot_19k_db"], 6.0)

    def test_07_weak_fm_19k_pilot_prefilter_gain(self) -> None:
        rng = np.random.default_rng(123)
        n = int(0.24 * SAMPLE_RATE_CLIP)
        t = np.arange(n, dtype=np.float64) / float(SAMPLE_RATE_CLIP)
        noise = (rng.normal(0.0, 0.08, n) + 1j * rng.normal(0.0, 0.08, n)).astype(
            np.complex64
        )
        # Weak FM signal (~0 dB inside +-30 kHz, negative SNR across 256 kHz)
        weak_fm = (
            0.055 * np.exp(1j * (0.45 * np.sin(2.0 * math.pi * 19_000.0 * t)))
        ).astype(np.complex64)
        z = noise + weak_fm
        snr_prefiltered = measure_19k_pilot_snr(z, prefilter=True)
        snr_raw = measure_19k_pilot_snr(z, prefilter=False)
        self.assertGreater(snr_prefiltered, 8.0)
        self.assertGreater(snr_prefiltered, snr_raw)

    def test_08_continuous_station_suppressed_from_unreal_csv(self) -> None:
        rng = np.random.default_rng(777)
        step = 2.0 * math.pi * TARGET_OFFSET_HZ / float(SAMPLE_RATE_IN)
        t_idx = np.arange(BLOCK_SIZE_IN, dtype=np.float64)
        sample_phase = 0.0
        blocks: list[bytes] = []
        for b in range(160):
            noise = _make_noise_block(rng, sigma=0.04)
            t_sec = (sample_phase + t_idx) / float(SAMPLE_RATE_IN)
            pilot_phase = 0.45 * np.sin(2.0 * math.pi * 19_000.0 * t_sec)
            # Continuous local FM station present on channel; fade up +5 dB during blocks 125..130
            amp = 0.36 if 125 <= b < 131 else 0.16
            carrier = (
                amp * np.exp(1j * (step * (sample_phase + t_idx) + pilot_phase))
            ).astype(np.complex64)
            blocks.append(to_cu8_bytes(noise + carrier))
            sample_phase += BLOCK_SIZE_IN

        with tempfile.TemporaryDirectory() as tmp:
            sess = LiveFMSession(
                target_mhz=107.5,
                gain_db=36.0,
                threshold_db=1.0,
                data_dir=tmp,
                save_iq=True,
                use_emoji=False,
                demo=True,
            )
            sess._demo_blocks = lambda count=160: blocks  # type: ignore[method-assign]
            rc = sess.run()
            self.assertEqual(rc, 0)
            self.assertEqual(sess.detector.candidates, 0)
            self.assertEqual(sess.detector.station_on_events, 1)

            self.assertFalse(os.path.exists(os.path.join(tmp, "meteor_data.csv")))
            with open(os.path.join(tmp, "meteor_test.csv"), newline="", encoding="utf-8") as f:
                test_rows = [r for r in csv.reader(f) if r and not r[0].startswith("#")]
            self.assertEqual(len(test_rows), 1)  # Header only

            ev_csv = os.path.join(sess.run_dir, "meteor_events_fm.csv")
            with open(ev_csv, newline="", encoding="utf-8") as f:
                ev_rows = list(csv.reader(f))
            hdr = {name: i for i, name in enumerate(ev_rows[0])}
            self.assertEqual(len(ev_rows), 2)
            self.assertEqual(ev_rows[1][hdr["Category"]], "StationOn")
            self.assertGreater(float(ev_rows[1][hdr["PilotPre_dB"]]), 15.0)
            self.assertIn("Core5k_dB", hdr)
            self.assertIn("Asym_dB", hdr)
            self.assertIn("PostDrop_dB", hdr)

            iq_dir = os.path.join(sess.run_dir, "IQ_fm")
            clips = os.listdir(iq_dir) if os.path.exists(iq_dir) else []
            self.assertEqual(len(clips), 0)

    def test_09_scan_excludes_pll_unlocked_chunk(self) -> None:
        channels = [
            {
                "freq_mhz": 101.9,
                "chunk_center_mhz": 101.0,
                "offset_khz": 900,
                "ch_pwr_db": -80.0,
                "pilot_19k_db": 0.0,
                "rail_pct": 0.0,
                "pll_unlocked": True,
            },
            {
                "freq_mhz": 104.7,
                "chunk_center_mhz": 105.0,
                "offset_khz": -300,
                "ch_pwr_db": -60.0,
                "pilot_19k_db": 2.0,
                "rail_pct": 0.0,
                "pll_unlocked": False,
            },
            {
                "freq_mhz": 92.7,
                "chunk_center_mhz": 93.0,
                "offset_khz": -300,
                "ch_pwr_db": -55.0,
                "pilot_19k_db": 3.0,
                "rail_pct": 0.0,
                "pll_unlocked": False,
            },
        ]
        ranked = rank_fm_channels(channels)
        self.assertEqual(ranked[0]["freq_mhz"], 104.7)
        self.assertEqual(ranked[-1]["freq_mhz"], 101.9)
        table = format_top_table(ranked, top_n=15)
        self.assertIn("104.7", table)
        self.assertNotIn("101.9", table.split("(Excluded")[0])
        self.assertIn("101.0 MHz", table)

    def test_10_default_data_dir_targets_unreal_content_data(self) -> None:
        if "METEOR_DATA_DIR" in os.environ:
            self.skipTest("METEOR_DATA_DIR override is active in environment")
        expected = (Path(__file__).resolve().parent.parent / "Content" / "Data").resolve()
        self.assertEqual(Path(DEFAULT_DATA_DIR).resolve(), expected)

    def test_11_demo_and_test_once_preserve_existing_meteor_data_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            live_csv = os.path.join(tmp, "meteor_data.csv")
            original = (
                "RowName,Timestamp,Duration_Blocks,PeakPower_dB,Delta_dB,NoiseFloor_dB\n"
                "Meteor_20261214_030824_1,2026-12-14 03:08:24.526,3,-61.87,0.34,-63.47\n"
            ).encode("utf-8")
            with open(live_csv, "wb") as f:
                f.write(original)

            # --test-once must work with a nonexistent rtl_sdr path without opening hardware
            t_sess = LiveFMSession(
                data_dir=tmp,
                rtl_sdr_exe=os.path.join(tmp, "missing_rtl_sdr.exe"),
                use_emoji=False,
                test_once=True,
            )
            self.assertEqual(t_sess.run(), 0)
            self.assertIsNone(t_sess.run_dir)

            # --demo must also leave meteor_data.csv untouched byte-for-byte
            d_sess = LiveFMSession(
                target_mhz=107.5,
                data_dir=tmp,
                use_emoji=False,
                demo=True,
                save_iq=False,
            )
            self.assertEqual(d_sess.run(), 0)

            with open(live_csv, "rb") as f:
                self.assertEqual(f.read(), original)

            with open(os.path.join(tmp, "meteor_test.csv"), newline="", encoding="utf-8") as f:
                rows = [r for r in csv.reader(f) if r and not r[0].startswith("#")]
            self.assertEqual(len(rows), 3)  # header + test_once + demo burst
            self.assertTrue(rows[1][0].startswith("Test_"))
            self.assertTrue(rows[2][0].startswith("Test_"))

    def test_12_threshold_change_deferred_during_active_event(self) -> None:
        from unittest.mock import patch

        def _make_det_with_burst(rise_db: float, new_thresh: float):
            det = FMMeteorDetector(offset_hz=TARGET_OFFSET_HZ, threshold_db=1.0)
            det.calibrating = False
            det.floor_db = -50.0
            det.guard_floors_db = np.zeros(len(det.guard_masks), dtype=np.float64)
            det.adj_lo_floor_db = -50.0
            det.adj_hi_floor_db = -50.0
            raw = to_cu8_bytes(np.zeros(BLOCK_SIZE_IN, dtype=np.complex64))

            def _fake_band(_psd: np.ndarray, mask: np.ndarray) -> float:
                if mask is det.target_mask:
                    return -50.0 + current_rise[0]
                if mask is det.adj_lo_mask or mask is det.adj_hi_mask:
                    return -50.0
                return 0.0

            current_rise = [rise_db]
            events = []
            with patch.object(FMMeteorDetector, "_band_db", staticmethod(_fake_band)):
                det.process_block(raw)
                det.process_block(raw)
                applied, target = det.request_threshold(new_thresh)
                self.assertFalse(applied)
                self.assertAlmostEqual(target, new_thresh)
                self.assertAlmostEqual(det.threshold_db, 1.0)
                current_rise[0] = 0.0
                for _ in range(6):
                    _, ev, _ = det.process_block(raw)
                    if ev is not None:
                        events.append(ev)
            self.assertEqual(len(events), 1)
            return det, events[0]

        # Raise 1.0 -> 1.1 on a +1.05 dB burst: margin stays +0.05 dB, then 1.1 applies
        det_hi, ev_hi = _make_det_with_burst(1.05, 1.1)
        self.assertAlmostEqual(ev_hi.margin_db, 0.05, places=2)
        self.assertGreater(ev_hi.margin_db, 0.0)
        self.assertAlmostEqual(det_hi.threshold_db, 1.1, places=2)

        # Lower 1.0 -> 0.8 on a +1.20 dB burst: margin stays +0.20 dB, then 0.8 applies
        det_lo, ev_lo = _make_det_with_burst(1.20, 0.8)
        self.assertAlmostEqual(ev_lo.margin_db, 0.20, places=2)
        self.assertAlmostEqual(det_lo.threshold_db, 0.8, places=2)

    def test_13_discontinuity_discards_pending_event_and_recalibrates(self) -> None:
        rng = np.random.default_rng(55)
        det = FMMeteorDetector(offset_hz=TARGET_OFFSET_HZ, threshold_db=1.0)
        rec = ClipRecorder256k(iq_dir=tempfile.gettempdir(), save_iq=False)
        for _ in range(CALIBRATION_BLOCKS + 5):
            det.process_block(to_cu8_bytes(_make_noise_block(rng, sigma=0.04)), clip_recorder=rec)
        # Inject strong tone to start an event
        t_idx = np.arange(BLOCK_SIZE_IN, dtype=np.float64) / float(SAMPLE_RATE_IN)
        tone = (0.30 * np.exp(1j * 2.0 * math.pi * TARGET_OFFSET_HZ * t_idx)).astype(np.complex64)
        det.process_block(to_cu8_bytes(_make_noise_block(rng, sigma=0.04) + tone), clip_recorder=rec)
        self.assertTrue(det.in_event)
        self.assertGreater(len(rec.history), 0)

        discarded = det.handle_discontinuity(rec)
        self.assertTrue(discarded)
        self.assertFalse(det.in_event)
        self.assertTrue(det.calibrating)
        self.assertEqual(len(rec.history), 0)

    def test_14_repeated_rtl_failure_returns_nonzero(self) -> None:
        import sys
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            fail_script = os.path.join(tmp, "fail_rtl.py")
            with open(fail_script, "w", encoding="utf-8") as f:
                f.write("import sys; sys.stderr.write('simulated error\\n'); sys.exit(2)\n")

            sess = LiveFMSession(
                target_mhz=107.5,
                data_dir=tmp,
                rtl_sdr_exe=sys.executable,
                save_iq=False,
                use_emoji=False,
            )

            def _spawn_failing() -> object:
                import subprocess
                return subprocess.Popen(
                    [sys.executable, fail_script],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )

            with patch.object(sess, "_spawn_rtl", _spawn_failing), patch(
                "meteor_detector_fm.time.sleep", return_value=None
            ):
                rc = sess.run()
            self.assertEqual(rc, 1)

    def test_15_scan_all_pll_unlocked_gives_no_recommendation(self) -> None:
        channels = [
            {
                "freq_mhz": 101.7,
                "chunk_center_mhz": 101.0,
                "offset_khz": 700,
                "ch_pwr_db": -80.0,
                "pilot_19k_db": 0.0,
                "rail_pct": 0.0,
                "pll_unlocked": True,
            },
            {
                "freq_mhz": 101.9,
                "chunk_center_mhz": 101.0,
                "offset_khz": 900,
                "ch_pwr_db": -75.0,
                "pilot_19k_db": 0.0,
                "rail_pct": 0.0,
                "pll_unlocked": True,
            },
        ]
        ranked = rank_fm_channels(channels)
        table = format_top_table(ranked, top_n=15)
        self.assertIn("No valid recommendation", table)
        self.assertNotIn("101.7", table)
        self.assertIn("101.0 MHz", table)

        # Ensure an unlocked neighbor does not contaminate adj200 on a locked channel
        mixed = channels + [
            {
                "freq_mhz": 102.1,
                "chunk_center_mhz": 103.0,
                "offset_khz": -900,
                "ch_pwr_db": -60.0,
                "pilot_19k_db": 1.0,
                "rail_pct": 0.0,
                "pll_unlocked": False,
            }
        ]
        ranked_mixed = rank_fm_channels(mixed)
        locked_row = [r for r in ranked_mixed if r["freq_mhz"] == 102.1][0]
        self.assertEqual(locked_row["adj200_max_db"], -120.0)


if __name__ == "__main__":
    unittest.main()
