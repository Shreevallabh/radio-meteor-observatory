"""Offline DSP and state-machine tests for meteor_detector_fft.py and scan_dtv_pilots.py.

Run from the repository root with:
    python -m unittest discover -s Detector -v
"""

import csv
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import numpy as np
from scipy import signal

import meteor_detector_fft as fft_det


def to_cu8_bytes(z):
    """Quantize normalized complex samples into unsigned 8-bit interleaved I/Q bytes."""
    i_u8 = np.clip(np.round(z.real * 127.5 + 127.5), 0, 255).astype(np.uint8)
    q_u8 = np.clip(np.round(z.imag * 127.5 + 127.5), 0, 255).astype(np.uint8)
    interleaved = np.empty(2 * len(z), dtype=np.uint8)
    interleaved[0::2] = i_u8
    interleaved[1::2] = q_u8
    return interleaved.tobytes()


class ChannelizerTests(unittest.TestCase):
    def test_frequency_accuracy_and_out_of_band_rejection(self):
        offset_hz = 99_441.0
        ch = fft_det.TwoStageChannelizer(offset_hz, np_mod=np, sig_mod=signal)

        n_blocks = 12
        total_samples = n_blocks * fft_det.BLOCK_SIZE_IN
        t = np.arange(total_samples, dtype=np.float64) / fft_det.SAMPLE_RATE_IN

        # Target pilot at +99,441 Hz (amp 0.05) + massive out-of-band interferer at +400 kHz (amp 0.50 = +20 dB stronger!)
        target = 0.05 * np.exp(2j * np.pi * offset_hz * t)
        interferer = 0.50 * np.exp(2j * np.pi * 400_000.0 * t)
        combined = (target + interferer).astype(np.complex64)

        bb_blocks = []
        for k in range(n_blocks):
            blk = combined[k * fft_det.BLOCK_SIZE_IN:(k + 1) * fft_det.BLOCK_SIZE_IN]
            bb_blocks.append(ch.process_complex(blk))

        # Check steady-state blocks (skip first 2 transient blocks)
        steady = np.concatenate(bb_blocks[2:])
        # Measure tone power at DC (0 Hz) vs total power in baseband
        dc_amp = abs(np.mean(steady))
        dc_db = 20.0 * np.log10(dc_amp + 1e-12)
        expected_db = 20.0 * np.log10(0.05)
        self.assertAlmostEqual(dc_db, expected_db, delta=0.5)

        # Residual non-DC power (including any folded 400 kHz leakage) must be > 70 dB below interferer!
        residual = steady - np.mean(steady)
        res_power_db = 10.0 * np.log10(np.mean(np.abs(residual) ** 2) + 1e-18)
        interferer_db = 20.0 * np.log10(0.50)
        self.assertGreater(interferer_db - res_power_db, 70.0)

    def test_channelizer_and_fft_realtime_budget(self):
        rng = np.random.default_rng(7)
        ch = fft_det.TwoStageChannelizer(99_441.0, np_mod=np, sig_mod=signal)
        det = fft_det.FFTMeteorDetector(10.0, np_mod=np)
        raw = rng.integers(90, 166, size=2 * fft_det.BLOCK_SIZE_IN, dtype=np.uint8).tobytes()

        # Warm up 1 block then time 50 blocks (50 * 64 ms = 3.2 s of real-time data)
        bb, _ = ch.process_bytes(raw)
        det.process_baseband(bb, "warmup")
        t0 = time.perf_counter()
        for _ in range(50):
            bb, _ = ch.process_bytes(raw)
            det.process_baseband(bb, "now")
        per_block_ms = ((time.perf_counter() - t0) / 50.0) * 1000.0
        self.assertLess(per_block_ms, 25.0, f"Too slow for 64ms real-time budget: {per_block_ms:.2f} ms/block")


class FFTDetectorTests(unittest.TestCase):
    def make_noise_bb(self, rng, sigma=0.02):
        return (rng.normal(0.0, sigma, fft_det.BLOCK_SIZE_BB)
                + 1j * rng.normal(0.0, sigma, fft_det.BLOCK_SIZE_BB)).astype(np.complex64)

    def calibrate(self, det, rng, sigma=0.02):
        for k in range(fft_det.CALIBRATION_BLOCKS):
            det.process_baseband(self.make_noise_bb(rng, sigma), f"cal-{k}")
        self.assertFalse(det.is_calibrating)

    def test_thermal_noise_false_alarm_and_band_symmetry(self):
        rng = np.random.default_rng(101)
        det = fft_det.FFTMeteorDetector(threshold_db=10.0, np_mod=np)
        self.assertEqual(len(det.pilot_idx), 51)
        self.assertEqual(len(det.control_idx), 51)

        self.calibrate(det, rng)
        for k in range(2000):  # ~128 seconds of pure Gaussian thermal noise
            det.process_baseband(self.make_noise_bb(rng), f"t-{k}")

        self.assertLessEqual(det.pilot.candidates, 1)
        self.assertLessEqual(det.control.candidates, 1)

    def test_synthetic_meteor_echo_with_doppler_chirp_and_files(self):
        rng = np.random.default_rng(202)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            cmd = [
                sys.executable, "-B", fft_det.__file__,
                "--channel", "5", "--gain-db", "38", "--threshold-db", "10.0",
                "--save-iq", "--data-dir", str(data_dir), "--no-emoji",
            ]
            # Build raw 1.024 MS/s cu8 input: 100 cal blocks + 15 pre + 10 meteor blocks + 15 post
            offset_hz = fft_det.ATSC_CHANNELS[5]["pilot_hz"] - fft_det.ATSC_CHANNELS[5]["tune_hz"]
            sigma_in = 0.08
            n_cal = fft_det.CALIBRATION_BLOCKS
            n_pre = 15
            n_echo = 10
            n_post = 15
            total_blks = n_cal + n_pre + n_echo + n_post
            chunks = []

            phase = 0.0
            for b in range(total_blks):
                z = (rng.normal(0.0, sigma_in, fft_det.BLOCK_SIZE_IN)
                     + 1j * rng.normal(0.0, sigma_in, fft_det.BLOCK_SIZE_IN))
                if n_cal + n_pre <= b < n_cal + n_pre + n_echo:
                    idx_e = b - (n_cal + n_pre)
                    # Sharp rise then exponential decay; linear Doppler chirp +120 Hz -> +40 Hz
                    env = 0.065 * (0.55 if idx_e == 0 else math.exp(-0.22 * (idx_e - 1)))
                    doppler_hz = 120.0 - 80.0 * (idx_e / max(1, n_echo - 1))
                    f_inst = offset_hz + doppler_hz
                    t_blk = np.arange(fft_det.BLOCK_SIZE_IN, dtype=np.float64) / fft_det.SAMPLE_RATE_IN
                    z = z + env * np.exp(1j * (phase + 2.0 * np.pi * f_inst * t_blk))
                    phase = math.fmod(phase + 2.0 * np.pi * f_inst * fft_det.BLOCK_SECONDS, 2.0 * np.pi)
                chunks.append(to_cu8_bytes(z))

            res = subprocess.run(cmd, input=b"".join(chunks), capture_output=True, timeout=30)
            self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", errors="replace"))

            # Verify 6-column Unreal CSV
            with (data_dir / "meteor_data.csv").open(encoding="utf-8-sig", newline="") as f:
                rows = [r for r in csv.reader(f) if r and not r[0].startswith("#")]
            self.assertEqual(rows[0], fft_det.UNREAL_HEADER)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][0], "Meteor_1")
            self.assertGreaterEqual(int(rows[1][2]), 4)

            # Verify scientific FFT CSV & Doppler span
            with (data_dir / "meteor_events_fft.csv").open(encoding="utf-8-sig", newline="") as f:
                ev_rows = list(csv.DictReader(f))
            pilot_cands = [r for r in ev_rows if r["Band"] == "PILOT" and r["Category"] == "CANDIDATE"]
            ctrl_cands = [r for r in ev_rows if r["Band"] == "CONTROL" and r["Category"] == "CANDIDATE"]
            self.assertEqual(len(pilot_cands), 1)
            self.assertEqual(len(ctrl_cands), 0)
            self.assertGreater(float(pilot_cands[0]["DopplerSpan_Hz"]), 30.0)
            self.assertGreater(float(pilot_cands[0]["PeakSNR_dB"]), 14.0)

            # Verify 4 kS/s clip byte size: (Duration + CLIP_PAD + min(QUIET_BLOCKS, CLIP_PAD)) * 256 complex64
            clip_path = data_dir / "IQ_4k" / "Meteor_1.cf32"
            self.assertTrue(clip_path.is_file())
            post_blks = min(fft_det.QUIET_BLOCKS, fft_det.CLIP_PAD)
            expected_len = (int(rows[1][2]) + fft_det.CLIP_PAD + post_blks) * fft_det.BLOCK_SIZE_BB * 8
            self.assertEqual(clip_path.stat().st_size, expected_len)

    def test_broadband_impulse_rfi_immunity(self):
        rng = np.random.default_rng(303)
        det = fft_det.FFTMeteorDetector(10.0, np_mod=np)
        self.calibrate(det, rng, sigma=0.02)

        # Inject a +20 dB (10x amplitude) broadband white-noise burst for 5 blocks
        for k in range(5):
            det.process_baseband(self.make_noise_bb(rng, sigma=0.20), f"rfi-{k}")
        for k in range(fft_det.QUIET_BLOCKS + 2):
            det.process_baseband(self.make_noise_bb(rng, sigma=0.02), f"tail-{k}")

        self.assertEqual(det.pilot.candidates, 0)
        self.assertEqual(det.control.candidates, 0)

    def test_steady_indoor_spur_absorbed_by_per_bin_floor(self):
        rng = np.random.default_rng(404)
        det = fft_det.FFTMeteorDetector(10.0, np_mod=np)
        t_blk = np.arange(fft_det.BLOCK_SIZE_BB, dtype=np.float64) / fft_det.SAMPLE_RATE_BB
        spur = (0.015 * np.exp(2j * np.pi * 220.0 * t_blk)).astype(np.complex64)

        # Steady +220 Hz spur present from block 0 through calibration and monitoring
        for k in range(fft_det.CALIBRATION_BLOCKS + 60):
            det.process_baseband(self.make_noise_bb(rng, 0.02) + spur, f"spur-{k}")
        self.assertEqual(det.pilot.candidates, 0)

        # Now inject a real transient meteor ping at -80 Hz alongside the steady +220 Hz spur
        ping = (0.03 * np.exp(2j * np.pi * (-80.0) * t_blk)).astype(np.complex64)
        events = []
        for k in range(5):
            _, _, _, evs, _ = det.process_baseband(self.make_noise_bb(rng, 0.02) + spur + ping, f"p-{k}")
            events.extend(evs)
        for k in range(fft_det.QUIET_BLOCKS + 1):
            _, _, _, evs, _ = det.process_baseband(self.make_noise_bb(rng, 0.02) + spur, f"q-{k}")
            events.extend(evs)

        pilot_cands = [e for e in events if e.band == "PILOT" and e.category == "CANDIDATE"]
        self.assertEqual(len(pilot_cands), 1)
        self.assertAlmostEqual(pilot_cands[0].peak_freq_hz, -78.125, delta=20.0)

    def test_long_airplane_rejection_and_recovery(self):
        rng = np.random.default_rng(505)
        det = fft_det.FFTMeteorDetector(10.0, np_mod=np)
        self.calibrate(det, rng, sigma=0.02)

        t_blk = np.arange(fft_det.BLOCK_SIZE_BB, dtype=np.float64) / fft_det.SAMPLE_RATE_BB
        plane = (0.03 * np.exp(2j * np.pi * 30.0 * t_blk)).astype(np.complex64)

        events = []
        # 20 seconds (~313 blocks) continuous plane reflection (> MAX_METEOR_BLOCKS=156)
        for k in range(320):
            _, _, _, evs, _ = det.process_baseband(self.make_noise_bb(rng, 0.02) + plane, f"pl-{k}")
            events.extend(evs)
        for k in range(fft_det.QUIET_BLOCKS + 2):
            _, _, _, evs, _ = det.process_baseband(self.make_noise_bb(rng, 0.02), f"post-{k}")
            events.extend(evs)

        long_evs = [e for e in events if e.band == "PILOT" and e.category == "LONG"]
        self.assertEqual(det.pilot.candidates, 0)
        self.assertEqual(len(long_evs), 1)

    def test_early_trigger_clip_recorder_does_not_wrap_negatively(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = fft_det.ClipRecorder4k(Path(tmp))
            # Append only 10 blocks (< CLIP_PAD=15 + QUIET_BLOCKS=6 + dur=3 = 24), simulating trigger near startup
            sample_blk = np.ones(fft_det.BLOCK_SIZE_BB, dtype=np.complex64)
            for _ in range(10):
                rec.append(sample_blk)
            saved = rec.save("Meteor1", duration_blocks=3, quiet_wait=fft_det.QUIET_BLOCKS)
            self.assertTrue(saved)
            clip_file = Path(tmp) / "IQ_4k" / "Meteor1.cf32"
            self.assertTrue(clip_file.is_file())
            self.assertEqual(clip_file.stat().st_size, 10 * fft_det.BLOCK_SIZE_BB * 8)


class ScannerPreviewTests(unittest.TestCase):
    def test_mixed_csv_ids_emit_64ms_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "meteor_data.csv").write_text(
                ",".join(fft_det.UNREAL_HEADER) + "\n"
                "Meteor_20261225_230507_1,2026-12-25 23:05:07.100,4,-55.00,0.50,-56.50\n"
                "Meteor_4,2026-12-25 23:06:00.000,3,-54.00,0.40,-55.40\n",
                encoding="utf-8",
            )
            log = fft_det.UnrealEventLog(data_dir, test=False)
            self.assertEqual(log.write("2026-12-25T23:07:00.000Z", 5, -52.0, 1.0, -54.0), "Meteor_5")

    def test_scanner_preview_mode(self):
        scanner = Path(__file__).resolve().parent / "scan_dtv_pilots.py"
        with tempfile.TemporaryDirectory() as tmp:
            new_out = Path(tmp) / "new_scan_dir"
            res = subprocess.run(
                [sys.executable, "-B", str(scanner), "--preview", "--out-root", str(new_out)],
                capture_output=True, text=True, timeout=15,
            )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Preview mode only", res.stdout)
        self.assertIn("rtl_sdr", res.stdout.lower())
        self.assertIn("76210000", res.stdout)


if __name__ == "__main__":
    unittest.main()
