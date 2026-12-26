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

            # Check Unreal 6-column CSV
            unreal_csv = os.path.join(tmp, "meteor_data.csv")
            self.assertTrue(os.path.exists(unreal_csv))
            with open(unreal_csv, newline="", encoding="utf-8") as f:
                rows = [r for r in csv.reader(f) if r and not r[0].startswith("#")]
            self.assertEqual(rows[0], UNREAL_HEADER)
            self.assertEqual(len(rows), 2)
            self.assertTrue(rows[1][0].startswith("Meteor_"))
            self.assertGreater(int(rows[1][2]), 1)

            # Check detailed events CSV + 19 kHz pilot jump during burst
            ev_csv = os.path.join(sess.run_dir, "meteor_events_fm.csv")
            with open(ev_csv, newline="", encoding="utf-8") as f:
                ev_rows = list(csv.reader(f))
            self.assertEqual(len(ev_rows), 2)
            hdr = {name: i for i, name in enumerate(ev_rows[0])}
            ev = ev_rows[1]
            self.assertEqual(ev[hdr["Category"]], "Meteor")
            pilot_pre = float(ev[hdr["PilotPre_dB"]])
            pilot_burst = float(ev[hdr["PilotBurst_dB"]])
            pilot_post = float(ev[hdr["PilotPost_dB"]])
            self.assertGreater(pilot_burst, 10.0)
            self.assertGreater(pilot_burst - pilot_pre, 5.0)
            self.assertGreater(pilot_burst - pilot_post, 5.0)

            # Check 256 kS/s IQ clip file saved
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

            unreal_csv = os.path.join(tmp, "meteor_data.csv")
            with open(unreal_csv, newline="", encoding="utf-8") as f:
                data_rows = [r for r in csv.reader(f) if r and not r[0].startswith("#")]
            self.assertEqual(len(data_rows), 1)  # Header only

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


if __name__ == "__main__":
    unittest.main()
