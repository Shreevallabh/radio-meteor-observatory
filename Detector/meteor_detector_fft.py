"""Narrowband ATSC 1.0 TV pilot meteor detector.

Captures 1.024 MS/s unsigned 8-bit I/Q from rtl_sdr.exe, digitally shifts and
two-stage Kaiser-FIR decimates by 256 to 4,000 S/s (+/-2,000 Hz), and monitors
the pilot band [-400, +400] Hz alongside a matched off-pilot control band.

Run with --demo or --test-once for Unreal CSV verification without hardware.
"""

import argparse
from collections import deque
from contextlib import ExitStack
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Thread
import time


SAMPLE_RATE_IN = 1_024_000
BLOCK_SIZE_IN = 65_536  # 64.000 ms per block (~15.625 blocks/s)
DECIM1 = 32
DECIM2 = 8
DECIM_TOTAL = DECIM1 * DECIM2  # 256
SAMPLE_RATE_BB = SAMPLE_RATE_IN // DECIM_TOTAL  # 4,000 S/s
BLOCK_SIZE_BB = BLOCK_SIZE_IN // DECIM_TOTAL    # 256 samples (64.0 ms)
BLOCK_SECONDS = BLOCK_SIZE_IN / SAMPLE_RATE_IN  # 0.064 s

CALIBRATION_BLOCKS = 100   # 6.4 s
ALPHA = 0.005              # Idle per-bin EMA weight
QUIET_BLOCKS = 6           # 0.384 s dropout tolerance
MIN_CONSECUTIVE_HIGH = 2   # >= 128 ms sustained peak
MAX_METEOR_BLOCKS = 156    # ~10.0 s max meteor duration
MAX_TRACKING_BLOCKS = 468  # ~30.0 s forced recalibration timeout
REPORT_BLOCKS = math.ceil(60.0 / BLOCK_SECONDS)  # ~938 blocks (~60 s)
CLIP_PAD = 15              # 0.96 s before/after clip padding
CLIP_LIMIT = 300           # Max 4 kS/s clips saved per launch
DEFAULT_THRESHOLD_DB = 10.0

UNREAL_HEADER = ["RowName", "Timestamp", "Duration_Blocks", "PeakPower_dB", "Delta_dB", "NoiseFloor_dB"]
FFT_EVENTS_HEADER = [
    "EventID", "Band", "Category", "StartUTC", "Duration_Blocks", "ActiveBlocks",
    "MaxConsecBlocks", "PeakSNR_dB", "Margin_dB", "PeakPower_dB", "NoiseFloor_dB",
    "PeakFreq_Hz", "DopplerSpan_Hz", "OtherBandMaxSNR_dB", "RailPercent",
]
FFT_DIAG_HEADER = [
    "SessionUTC", "FirstUTC", "LastUTC", "Channel", "TuneMHz", "PilotMHz",
    "Gain_dB", "Threshold_dB", "Blocks", "SampleSeconds", "RefNoise_dB",
    "PilotMaxSNR_dB", "ControlMaxSNR_dB", "PilotCandidates", "ControlCandidates",
    "PilotTooShort", "PilotLong", "RailPercent", "State", "Reason",
]

# Example US East Coast (Rochester, NY) Low-VHF ATSC pilot illuminators.
ATSC_CHANNELS = {
    2: {"pilot_hz": 54_309_441, "tune_hz": 54_210_000, "label": "Ch 2 (54.31 MHz)"},
    3: {"pilot_hz": 60_309_441, "tune_hz": 60_210_000, "label": "Ch 3 (60.31 MHz · WJLP NJ ~420 km SE)"},
    4: {"pilot_hz": 66_309_441, "tune_hz": 66_210_000, "label": "Ch 4 (66.31 MHz)"},
    5: {"pilot_hz": 76_309_441, "tune_hz": 76_210_000, "label": "Ch 5 (76.31 MHz · WGBH Boston ~536 km E)"},
    6: {"pilot_hz": 82_309_441, "tune_hz": 82_210_000, "label": "Ch 6 (82.31 MHz · WRGB Albany ~304 km E / WPVI Philly ~392 km SE)"},
}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class TwoStageChannelizer:
    """Frequency-shift an offset pilot to DC and decimate 1.024 MS/s -> 4 kS/s."""

    def __init__(self, offset_hz, np_mod=None, sig_mod=None):
        if np_mod is None:
            import numpy as np_mod
        if sig_mod is None:
            from scipy import signal as sig_mod
        self.np = np_mod
        self.offset_hz = float(offset_hz)
        self.phase_rad = 0.0
        self.omega = -2.0 * math.pi * self.offset_hz / SAMPLE_RATE_IN

        self.l1 = 128
        self.l2 = 96
        h1 = sig_mod.firwin(self.l1, 12_000.0, fs=SAMPLE_RATE_IN, window=("kaiser", 8.0))
        h2 = sig_mod.firwin(self.l2, 1_550.0, fs=SAMPLE_RATE_IN / DECIM1, window=("kaiser", 8.0))
        self.h1_rev = h1[::-1].astype(self.np.float32)
        self.h2_rev = h2[::-1].astype(self.np.float32)

        self.tail1 = self.np.zeros(self.l1 - 1, dtype=self.np.complex64)
        self.tail2 = self.np.zeros(self.l2 - 1, dtype=self.np.complex64)
        self.idx_block = self.np.arange(BLOCK_SIZE_IN, dtype=self.np.float64)

    def reset(self):
        self.phase_rad = 0.0
        self.tail1.fill(0)
        self.tail2.fill(0)

    def process_complex(self, samples):
        """Channelize one BLOCK_SIZE_IN complex64 block to 256 complex64 baseband samples."""
        np = self.np
        phases = self.phase_rad + self.omega * self.idx_block
        nco = (np.cos(phases) + 1j * np.sin(phases)).astype(np.complex64)
        self.phase_rad = math.fmod(self.phase_rad + self.omega * len(samples), 2.0 * math.pi)

        shifted = samples.astype(np.complex64, copy=False) * nco
        buf1 = np.concatenate((self.tail1, shifted))
        self.tail1 = shifted[-(self.l1 - 1):].copy()
        win1 = np.lib.stride_tricks.sliding_window_view(buf1, self.l1)[DECIM1 - 1::DECIM1]
        y1 = win1 @ self.h1_rev

        buf2 = np.concatenate((self.tail2, y1))
        self.tail2 = y1[-(self.l2 - 1):].copy()
        win2 = np.lib.stride_tricks.sliding_window_view(buf2, self.l2)[DECIM2 - 1::DECIM2]
        y2 = (win2 @ self.h2_rev).astype(np.complex64, copy=False)
        return y2

    def process_bytes(self, raw_bytes):
        """Decode cu8 bytes, count rail hits (0 or 255), and channelize to 256 samples."""
        np = self.np
        raw_u8 = np.frombuffer(raw_bytes, dtype=np.uint8)
        rails = int(np.count_nonzero(raw_u8 == 0) + np.count_nonzero(raw_u8 == 255))
        norm = (raw_u8.astype(np.float32) - 127.5) / 127.5
        complex_in = norm[0::2] + 1j * norm[1::2]
        return self.process_complex(complex_in), rails


@dataclass(frozen=True)
class BandEvent:
    band: str
    category: str  # "CANDIDATE", "TOO_SHORT", or "LONG"
    start_utc: str
    duration_blocks: int
    active_blocks: int
    max_consec_blocks: int
    peak_snr_db: float
    margin_db: float
    peak_power_db: float
    floor_db: float
    peak_freq_hz: float
    doppler_span_hz: float
    other_band_max_snr_db: float


class BandTracker:
    """State machine tracking transient narrowband peaks in one frequency band."""

    def __init__(self, name, quiet_blocks=QUIET_BLOCKS, min_consec=MIN_CONSECUTIVE_HIGH,
                 max_blocks=MAX_METEOR_BLOCKS, max_tracking=MAX_TRACKING_BLOCKS):
        self.name = name
        self.quiet_blocks = quiet_blocks
        self.min_consec = min_consec
        self.max_blocks = max_blocks
        self.max_tracking = max_tracking
        self.candidates = 0
        self.too_short = 0
        self.too_long = 0
        self.reset_state()

    def reset_state(self):
        self.start = None
        self.start_utc = ""
        self.last_high = 0
        self.active_blocks = 0
        self.cur_consec = 0
        self.max_consec = 0
        self.peak_snr_db = -math.inf
        self.peak_power_db = -math.inf
        self.floor_db = 0.0
        self.peak_freq_hz = 0.0
        self.peak_freqs = []
        self.other_max_snr = -math.inf

    @property
    def is_tracking(self):
        return self.start is not None

    @property
    def state_label(self):
        if self.start is None:
            return "Listening"
        if self.last_high - self.start + 1 > self.max_blocks:
            return "Too long"
        return "Tracking"

    def update(self, block_idx, timestamp, snr_db, bin_power_db, bin_floor_db,
               freq_hz, threshold_db, other_snr_db):
        """Process one baseband FFT frame for this band; return BandEvent on close."""
        is_high = snr_db > threshold_db
        if is_high:
            if self.start is None:
                self.start = block_idx
                self.start_utc = timestamp
                self.last_high = block_idx
                self.active_blocks = 1
                self.cur_consec = 1
                self.max_consec = 1
                self.peak_snr_db = snr_db
                self.peak_power_db = bin_power_db
                self.floor_db = bin_floor_db
                self.peak_freq_hz = freq_hz
                self.peak_freqs = [freq_hz]
                self.other_max_snr = other_snr_db
            else:
                self.last_high = block_idx
                self.active_blocks += 1
                self.cur_consec += 1
                self.max_consec = max(self.max_consec, self.cur_consec)
                self.peak_freqs.append(freq_hz)
                self.other_max_snr = max(self.other_max_snr, other_snr_db)
                if snr_db > self.peak_snr_db:
                    self.peak_snr_db = snr_db
                    self.peak_power_db = bin_power_db
                    self.floor_db = bin_floor_db
                    self.peak_freq_hz = freq_hz
        else:
            if self.start is None:
                return None
            self.cur_consec = 0
            self.other_max_snr = max(self.other_max_snr, other_snr_db)

        span = block_idx - self.start + 1
        if span >= self.max_tracking:
            duration = self.last_high - self.start + 1
            doppler = (max(self.peak_freqs) - min(self.peak_freqs)) if self.peak_freqs else 0.0
            self.too_long += 1
            event = BandEvent(
                band=self.name, category="LONG", start_utc=self.start_utc,
                duration_blocks=duration, active_blocks=self.active_blocks,
                max_consec_blocks=self.max_consec, peak_snr_db=self.peak_snr_db,
                margin_db=self.peak_snr_db - threshold_db, peak_power_db=self.peak_power_db,
                floor_db=self.floor_db, peak_freq_hz=self.peak_freq_hz,
                doppler_span_hz=doppler, other_band_max_snr_db=self.other_max_snr,
            )
            self.reset_state()
            return event

        if block_idx - self.last_high < self.quiet_blocks:
            return None

        duration = self.last_high - self.start + 1
        doppler = (max(self.peak_freqs) - min(self.peak_freqs)) if self.peak_freqs else 0.0
        if self.max_consec < self.min_consec:
            category = "TOO_SHORT"
            self.too_short += 1
        elif duration > self.max_blocks:
            category = "LONG"
            self.too_long += 1
        else:
            category = "CANDIDATE"
            self.candidates += 1

        event = BandEvent(
            band=self.name, category=category, start_utc=self.start_utc,
            duration_blocks=duration, active_blocks=self.active_blocks,
            max_consec_blocks=self.max_consec, peak_snr_db=self.peak_snr_db,
            margin_db=self.peak_snr_db - threshold_db, peak_power_db=self.peak_power_db,
            floor_db=self.floor_db, peak_freq_hz=self.peak_freq_hz,
            doppler_span_hz=doppler, other_band_max_snr_db=self.other_max_snr,
        )
        self.reset_state()
        return event


class FFTMeteorDetector:
    """Narrowband FFT detector comparing [-400, +400] Hz pilot vs matched control."""

    def __init__(self, threshold_db=DEFAULT_THRESHOLD_DB, np_mod=None):
        if np_mod is None:
            import numpy as np_mod
        self.np = np_mod
        self.threshold_db = float(threshold_db)
        self.block = 0
        self.recalibrations = 0

        freqs = np_mod.fft.fftshift(np_mod.fft.fftfreq(BLOCK_SIZE_BB, 1.0 / SAMPLE_RATE_BB))
        self.freqs = freqs
        self.win = np_mod.hanning(BLOCK_SIZE_BB).astype(np_mod.float32)
        self.win_norm = float(np_mod.sum(self.win.astype(np_mod.float64) ** 2)) * BLOCK_SIZE_BB

        # Pilot band [-400, +400] Hz -> 51 bins at 15.625 Hz spacing
        self.pilot_idx = np_mod.flatnonzero(np_mod.abs(freqs) <= 400.0)
        n_bins = len(self.pilot_idx)

        # Control band: exact same 51-bin count centered closest to -950 Hz (in [-1350, -550] Hz)
        ctrl_candidates = np_mod.flatnonzero((freqs >= -1400.0) & (freqs <= -500.0))
        if len(ctrl_candidates) < n_bins:
            raise ValueError("Control band has fewer bins than pilot band")
        best_start = min(
            range(len(ctrl_candidates) - n_bins + 1),
            key=lambda s: abs(float(np_mod.mean(freqs[ctrl_candidates[s:s + n_bins]])) + 950.0),
        )
        self.control_idx = ctrl_candidates[best_start:best_start + n_bins]

        # Shared instantaneous noise reference: [+550, +1350] Hz (51 bins)
        self.ref_idx = np_mod.flatnonzero((freqs >= 550.0) & (freqs <= 1350.0))

        self.cal_spectra = []
        self.bin_floor_lin = None
        self.pilot = BandTracker("PILOT")
        self.control = BandTracker("CONTROL")
        self.last_ref_db = -math.inf

    @staticmethod
    def _exp_trim_factor(kept_fraction):
        """Exact E[X | X <= F^-1(p)] for Exp(1) so bottom-trimmed means are unbiased."""
        if kept_fraction >= 1.0:
            return 1.0
        q = 1.0 - kept_fraction
        return (1.0 - q * (1.0 - math.log(q))) / kept_fraction

    def reset_baseline(self):
        self.recalibrations += 1
        self.cal_spectra.clear()
        self.bin_floor_lin = None
        self.pilot.reset_state()
        self.control.reset_state()

    @property
    def is_calibrating(self):
        return self.bin_floor_lin is None

    @property
    def state_label(self):
        if self.bin_floor_lin is None:
            return "Calibrating"
        return self.pilot.state_label

    def compute_spectrum_linear(self, bb_samples):
        np = self.np
        spec = np.fft.fftshift(np.fft.fft(bb_samples * self.win))
        return (spec.real.astype(np.float64) ** 2 + spec.imag.astype(np.float64) ** 2) / self.win_norm

    def _ref_noise_lin(self, psd_lin):
        np = self.np
        ref_vals = np.sort(psd_lin[self.ref_idx])
        # Drop top 5 bins so stray single-bin spurs do not bias noise reference upward,
        # then unbias the Exponential(1) order-statistic trim factor (~0.748).
        if len(ref_vals) > 10:
            trimmed = ref_vals[:-5]
            factor = self._exp_trim_factor(len(trimmed) / len(ref_vals))
        else:
            trimmed = ref_vals
            factor = 1.0
        return float(np.mean(trimmed)) / factor

    def process_baseband(self, bb_samples, timestamp):
        """Process one 256-sample baseband block; return (ref_db, pilot_snr, ctrl_snr, events, recalibrated)."""
        np = self.np
        self.block += 1
        psd_lin = self.compute_spectrum_linear(bb_samples)
        ref_lin = self._ref_noise_lin(psd_lin)
        ref_db = float(10.0 * math.log10(ref_lin + 1e-18))
        self.last_ref_db = ref_db

        if self.bin_floor_lin is None:
            self.cal_spectra.append(psd_lin)
            if len(self.cal_spectra) == CALIBRATION_BLOCKS:
                stack = np.sort(np.asarray(self.cal_spectra), axis=0)
                trim_hi = max(1, int(0.90 * CALIBRATION_BLOCKS))
                cal_factor = self._exp_trim_factor(trim_hi / CALIBRATION_BLOCKS)
                self.bin_floor_lin = np.mean(stack[:trim_hi], axis=0) / cal_factor
                self.cal_spectra.clear()
            return ref_db, 0.0, 0.0, [], False

        psd_db = 10.0 * np.log10(psd_lin + 1e-18)
        eff_floor_lin = np.maximum(self.bin_floor_lin, ref_lin)
        eff_floor_db = 10.0 * np.log10(eff_floor_lin + 1e-18)

        p_snr_bins = psd_db[self.pilot_idx] - eff_floor_db[self.pilot_idx]
        p_imax = int(np.argmax(p_snr_bins))
        p_bin = int(self.pilot_idx[p_imax])
        p_snr = float(p_snr_bins[p_imax])
        p_pwr = float(psd_db[p_bin])
        p_flr = float(eff_floor_db[p_bin])
        p_freq = float(self.freqs[p_bin])

        c_snr_bins = psd_db[self.control_idx] - eff_floor_db[self.control_idx]
        c_imax = int(np.argmax(c_snr_bins))
        c_bin = int(self.control_idx[c_imax])
        c_snr = float(c_snr_bins[c_imax])
        c_pwr = float(psd_db[c_bin])
        c_flr = float(eff_floor_db[c_bin])
        c_freq = float(self.freqs[c_bin])

        if not self.pilot.is_tracking and not self.control.is_tracking:
            self.bin_floor_lin += ALPHA * (psd_lin - self.bin_floor_lin)

        p_event = self.pilot.update(
            self.block, timestamp, p_snr, p_pwr, p_flr, p_freq, self.threshold_db, c_snr
        )
        c_event = self.control.update(
            self.block, timestamp, c_snr, c_pwr, c_flr, c_freq, self.threshold_db, p_snr
        )

        events = []
        recalibrated = False
        for ev in (p_event, c_event):
            if ev is not None:
                events.append(ev)
                if ev.band == "PILOT" and ev.category == "LONG" and ev.duration_blocks + QUIET_BLOCKS >= MAX_TRACKING_BLOCKS:
                    recalibrated = True

        if recalibrated:
            self.reset_baseline()

        return ref_db, p_snr, c_snr, events, recalibrated


def _parse_event_row_id(row_id: str, *, test: bool):
    """Validate legacy and 64 ms underscore event IDs; return numeric suffix when countable."""
    def _digits_or_underscores(text: str) -> bool:
        return bool(text) and any(ch.isdigit() for ch in text) and all(
            ch.isdigit() or ch == "_" for ch in text
        )

    if test:
        if row_id.startswith("Test_"):
            suffix = row_id[5:]
            if suffix.isdecimal():
                return int(suffix)
            return 0 if _digits_or_underscores(suffix) else None
        if row_id.startswith("Test"):
            suffix = row_id[4:]
            return int(suffix) if suffix.isdecimal() else None
        return None

    if row_id.startswith("Meteor_"):
        suffix = row_id[7:]
        if suffix.isdecimal():
            return int(suffix)
        return 0 if _digits_or_underscores(suffix) else None
    if row_id.startswith("FM_"):
        suffix = row_id[3:]
        return 0 if _digits_or_underscores(suffix) else None
    if row_id.startswith("Meteor"):
        suffix = row_id[6:]
        return int(suffix) if suffix.isdecimal() else None
    return None


class UnrealEventLog:
    """Keep Unreal 6-column meteor_data.csv / meteor_test.csv cleanly formatted.

    Writes underscore IDs (Meteor_N / Test_N) so Unreal applies 64.00 ms block timing
    rather than legacy 68.27 ms timing, while still accepting mixed legacy rows.
    """

    def __init__(self, directory, *, test):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / ("meteor_test.csv" if test else "meteor_data.csv")
        self.prefix = "Test" if test else "Meteor"
        self.last_id = 0
        if not self.path.exists() or self.path.stat().st_size == 0:
            self.append(UNREAL_HEADER)
            return

        with self.path.open(encoding="utf-8-sig", newline="") as source:
            rows = csv.reader(source)
            if next(rows, None) != UNREAL_HEADER:
                raise ValueError(f"Unexpected CSV header in {self.path}. Choose a new --data-dir.")
            for row in rows:
                if not row or row[0].startswith("#"):
                    continue
                parsed = _parse_event_row_id(row[0], test=test)
                if len(row) != len(UNREAL_HEADER) or parsed is None:
                    raise ValueError(f"Invalid event on line {rows.line_num} of {self.path}")
                self.last_id = max(self.last_id, parsed)

        with self.path.open("rb") as source:
            source.seek(-1, os.SEEK_END)
            needs_newline = source.read(1) not in (b"\n", b"\r")
        if needs_newline:
            with self.path.open("ab") as output:
                output.write(b"\n")

    def append(self, row):
        with self.path.open("a", encoding="utf-8", newline="") as output:
            csv.writer(output).writerow(row)

    def write(self, timestamp, duration_blocks, peak_power_db, margin_db, floor_db):
        name = f"{self.prefix}_{self.last_id + 1}"
        self.append([
            name, timestamp, duration_blocks,
            f"{peak_power_db:.2f}", f"{margin_db:.2f}", f"{floor_db:.2f}",
        ])
        self.last_id += 1
        return name


class Console:
    def __init__(self, emoji):
        self.emoji = emoji

    def show(self, icon, message):
        if self.emoji:
            try:
                print(f"{icon}  {message}", flush=True)
                return
            except UnicodeEncodeError:
                self.emoji = False
        print(message, flush=True)


def open_csv(files, path, header):
    if path.exists() and path.stat().st_size:
        with path.open(encoding="utf-8-sig", newline="") as source:
            if next(csv.reader(source), None) != header:
                raise ValueError(f"Unexpected header in {path}. Choose a new --data-dir.")
        with path.open("rb") as source:
            source.seek(-1, os.SEEK_END)
            if source.read(1) not in (b"\n", b"\r"):
                raise ValueError(f"Incomplete last line in {path}. Choose a new --data-dir.")
    output = files.enter_context(path.open("a", encoding="utf-8", newline="", buffering=1))
    writer = csv.writer(output)
    if output.tell() == 0:
        writer.writerow(header)
    return writer


class ClipRecorder4k:
    """Rolling 4 kS/s complex64 clip saver with safe bounds against early triggers."""

    def __init__(self, directory):
        self.directory = directory / "IQ_4k"
        self.history = deque(maxlen=CLIP_PAD + MAX_METEOR_BLOCKS + QUIET_BLOCKS + 5)
        self.saved = 0

    def append(self, bb_samples):
        self.history.append(bb_samples.tobytes())

    def save(self, event_id, duration_blocks, quiet_wait=QUIET_BLOCKS):
        total = len(self.history)
        stop = min(total, max(0, total - quiet_wait + CLIP_PAD))
        start = max(0, total - quiet_wait - duration_blocks - CLIP_PAD)
        if stop <= start:
            return False
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / f"{event_id}.cf32").open("xb") as out:
            out.writelines(list(self.history)[start:stop])
        self.saved += 1
        return True


@dataclass
class DiagWindow:
    first: str = ""
    last: str = ""
    blocks: int = 0
    ref_noise_sum: float = 0.0
    pilot_max_snr: float = -math.inf
    control_max_snr: float = -math.inf
    pilot_candidates: int = 0
    control_candidates: int = 0
    pilot_short: int = 0
    pilot_long: int = 0
    rails: int = 0

    def add(self, timestamp, ref_db, pilot_snr, ctrl_snr, rails):
        if not self.blocks:
            self.first = timestamp
        self.last = timestamp
        self.blocks += 1
        self.ref_noise_sum += ref_db
        self.pilot_max_snr = max(self.pilot_max_snr, pilot_snr)
        self.control_max_snr = max(self.control_max_snr, ctrl_snr)
        self.rails += rails


class LiveFFTSession:
    """Manage dual-band FFT detection, CSV logs, diagnostics, and 4 kS/s clips."""

    def __init__(self, args, tune_hz, pilot_hz, console, files):
        self.console = console
        self.channel_label = f"Ch{args.channel}" if args.channel else "Custom"
        self.tune_mhz = tune_hz / 1e6
        self.pilot_mhz = pilot_hz / 1e6
        self.gain_db = args.gain_db if args.gain_db is not None else "unknown"
        self.requested = args.threshold_db
        self.detector = FFTMeteorDetector(args.threshold_db)
        self.channelizer = TwoStageChannelizer(pilot_hz - tune_hz)
        self.window = DiagWindow()
        self.started = time.monotonic()
        self.session = utc_now()
        self.unreal_log = UnrealEventLog(args.data_dir, test=False)
        self.clips = ClipRecorder4k(args.data_dir) if args.save_iq else None
        self.other_event_seq = 0

        self.events_csv = open_csv(files, args.data_dir / "meteor_events_fft.csv", FFT_EVENTS_HEADER)
        self.diag_csv = open_csv(files, args.data_dir / "meteor_diagnostics_fft.csv", FFT_DIAG_HEADER)

        self.unreal_log.append([
            f"# SESSION START | UTC: {self.session} | Detector: fft-v1.0 | "
            f"Channel: {self.channel_label} | TuneMHz: {self.tune_mhz:.6f} | PilotMHz: {self.pilot_mhz:.6f} | "
            f"RateIn: {SAMPLE_RATE_IN} | RateBB: {SAMPLE_RATE_BB} | BlockBB: {BLOCK_SIZE_BB} | "
            f"Threshold: {args.threshold_db} dB | Gain_dB: {self.gain_db} | IQ_4k: {bool(self.clips)}"
        ])
        console.show("📡", f"Channel {self.channel_label} | Tune {self.tune_mhz:.3f} MHz | Pilot {self.pilot_mhz:.6f} MHz")
        console.show("📋", f"Unreal CSV: {self.unreal_log.path}")
        console.show("⏳", f"Calibrating {CALIBRATION_BLOCKS} blocks ({CALIBRATION_BLOCKS * BLOCK_SECONDS:.1f}s) | Threshold +{args.threshold_db:g} dB")

    def note(self, text):
        self.unreal_log.append([f"# {text} | UTC: {utc_now()} | Block: {self.detector.block}"])
        self.console.show("🔧", text)

    def report(self, reason):
        w = self.window
        if not w.blocks:
            return
        d = self.detector
        seconds = w.blocks * BLOCK_SECONDS
        mean_ref = w.ref_noise_sum / w.blocks
        rail_pct = 100.0 * w.rails / (2 * BLOCK_SIZE_IN * w.blocks)
        self.diag_csv.writerow([
            self.session, w.first, w.last, self.channel_label,
            f"{self.tune_mhz:.6f}", f"{self.pilot_mhz:.6f}", self.gain_db,
            d.threshold_db, w.blocks, f"{seconds:.3f}", f"{mean_ref:.3f}",
            f"{w.pilot_max_snr:.3f}", f"{w.control_max_snr:.3f}",
            w.pilot_candidates, w.control_candidates, w.pilot_short, w.pilot_long,
            f"{rail_pct:.6f}", d.state_label, reason,
        ])
        self.console.show(
            "📋",
            f"{seconds:.1f}s | Ref {mean_ref:.1f} dB | PilotMax +{w.pilot_max_snr:.1f} dB | "
            f"CtrlMax +{w.control_max_snr:.1f} dB | Cand P:{w.pilot_candidates} C:{w.control_candidates} | "
            f"Short:{w.pilot_short} Long:{w.pilot_long} | Rails {rail_pct:.4f}%",
        )
        self.window = DiagWindow()

    def adjust(self, key):
        step = -0.5 if key in ("-", "_") else 0.5
        updated = max(2.0, round(self.requested + step, 6))
        if key in ("-", "_") and updated >= self.requested:
            self.console.show("🔧", "Already at minimum threshold (+2.0 dB)")
            return
        self.requested = updated
        if self.detector.pilot.is_tracking or self.detector.control.is_tracking:
            self.console.show("🔧", f"Threshold +{self.requested:g} dB queued until tracking ends")
        self.apply_threshold()

    def apply_threshold(self):
        d = self.detector
        if not d.pilot.is_tracking and not d.control.is_tracking and self.requested != d.threshold_db:
            self.report("threshold change")
            old = d.threshold_db
            d.threshold_db = self.requested
            self.note(f"THRESHOLD | +{old:g} to +{d.threshold_db:g} dB")

    def _record_event(self, ev, rail_pct):
        if ev.band == "PILOT" and ev.category == "CANDIDATE":
            event_id = self.unreal_log.write(
                ev.start_utc, ev.duration_blocks, ev.peak_power_db, ev.margin_db, ev.floor_db
            )
            self.console.show(
                "🌠",
                f"{event_id}  {ev.start_utc}  dur={ev.duration_blocks}({ev.active_blocks} hi)  "
                f"SNR=+{ev.peak_snr_db:.1f} dB  f={ev.peak_freq_hz:+.1f} Hz  "
                f"Doppler={ev.doppler_span_hz:.1f} Hz  CtrlMax=+{ev.other_band_max_snr_db:.1f} dB",
            )
        elif ev.category == "CANDIDATE" or (ev.band == "PILOT" and ev.category == "LONG"):
            self.other_event_seq += 1
            tag = "Ctrl" if ev.band == "CONTROL" else "Long"
            event_id = f"{tag}{self.other_event_seq}"
            icon = "🛰️" if ev.band == "CONTROL" else "✈️"
            self.console.show(
                icon,
                f"{event_id} ({ev.band} {ev.category})  dur={ev.duration_blocks}  "
                f"SNR=+{ev.peak_snr_db:.1f} dB  f={ev.peak_freq_hz:+.1f} Hz",
            )
        else:
            return

        self.events_csv.writerow([
            event_id, ev.band, ev.category, ev.start_utc, ev.duration_blocks,
            ev.active_blocks, ev.max_consec_blocks, f"{ev.peak_snr_db:.3f}",
            f"{ev.margin_db:.3f}", f"{ev.peak_power_db:.3f}", f"{ev.floor_db:.3f}",
            f"{ev.peak_freq_hz:.2f}", f"{ev.doppler_span_hz:.2f}",
            f"{ev.other_band_max_snr_db:.3f}", f"{rail_pct:.6f}",
        ])

        if self.clips and ev.duration_blocks <= MAX_METEOR_BLOCKS:
            try:
                self.clips.save(event_id, ev.duration_blocks)
                if self.clips.saved >= CLIP_LIMIT:
                    self.clips = None
                    self.note(f"IQ_4k clip limit reached ({CLIP_LIMIT}). CSV logging continues.")
            except OSError as error:
                self.clips = None
                self.note(f"IQ_4k clip failed for {event_id} ({error}). CSV logging continues.")

    def process(self, block_bytes, timestamp):
        bb, rails = self.channelizer.process_bytes(block_bytes)
        if self.clips:
            self.clips.append(bb)

        was_cal = self.detector.is_calibrating
        ref_db, p_snr, c_snr, events, recalibrated = self.detector.process_baseband(bb, timestamp)

        if was_cal:
            if not self.detector.is_calibrating:
                self.note(f"CALIBRATION COMPLETE | RefNoise: {ref_db:.2f} dB")
                self.console.show("✅", f"Monitoring | Trigger SNR > +{self.detector.threshold_db:g} dB above ref/bin floor")
            return

        w = self.window
        w.add(timestamp, ref_db, p_snr, c_snr, rails)
        rail_pct = 100.0 * rails / (2 * BLOCK_SIZE_IN)

        for ev in events:
            if ev.band == "PILOT":
                if ev.category == "CANDIDATE":
                    w.pilot_candidates += 1
                elif ev.category == "TOO_SHORT":
                    w.pilot_short += 1
                elif ev.category == "LONG":
                    w.pilot_long += 1
            elif ev.band == "CONTROL" and ev.category == "CANDIDATE":
                w.control_candidates += 1
            self._record_event(ev, rail_pct)

        if recalibrated:
            self.report("prolonged tracking")
            self.note("RECALIBRATING | 30s prolonged tracking timeout.")
        elif w.blocks >= REPORT_BLOCKS:
            self.report("interval")
        elif self.detector.block % 78 == 0:
            elapsed = int(time.monotonic() - self.started)
            hh, rem = divmod(elapsed, 3600)
            uptime = f"{hh:02}:{rem // 60:02}:{rem % 60:02}"
            self.console.show(
                "📊",
                f"{self.detector.state_label} | Up {uptime} | Ref {ref_db:.1f} dB | "
                f"PilotSNR {p_snr:+.1f} dB | CtrlSNR {c_snr:+.1f} dB | "
                f"Cand P:{self.detector.pilot.candidates} C:{self.detector.control.candidates}",
            )
        self.apply_threshold()

    def finish(self, reason):
        d = self.detector
        self.report(reason)
        if d.pilot.is_tracking or d.control.is_tracking:
            self.note("Discarded an unfinished event at shutdown.")
        self.unreal_log.append([
            f"# SESSION END | UTC: {utc_now()} | Blocks: {d.block} | "
            f"PilotCand: {d.pilot.candidates} | CtrlCand: {d.control.candidates} | "
            f"PilotShort: {d.pilot.too_short} | PilotLong: {d.pilot.too_long} | "
            f"Recalibrations: {d.recalibrations} | {reason}"
        ])


def emit_marker(directory, console):
    log = UnrealEventLog(directory, test=True)
    examples = [(12, 5.5), (5, 2.0), (30, 12.0)]
    blocks, margin = examples[log.last_id % len(examples)]
    floor = -65.0
    name = log.write(utc_now(), blocks, floor + DEFAULT_THRESHOLD_DB + margin, margin, floor)
    console.show("🧪", f"TEST  {name}  {blocks} blocks  +{margin:.2f} dB  {log.path}")


def read_key():
    import msvcrt
    if not msvcrt.kbhit():
        return ""
    key = msvcrt.getwch()
    if key in ("\x00", "\xe0"):
        msvcrt.getwch()
        return ""
    return key.lower()


def handle_key(key, directory, console):
    if key == "m":
        emit_marker(directory, console)
    elif key == "e":
        console.emoji = not console.emoji
        console.show("🔧", "Console icons enabled" if console.emoji else "Console icons disabled")
    return key != "q"


def read_blocks(descriptor, queue):
    """Read exact BLOCK_SIZE_IN complex cu8 blocks from binary stdin."""
    needed = 2 * BLOCK_SIZE_IN
    try:
        while True:
            block = bytearray()
            while len(block) < needed:
                chunk = os.read(descriptor, needed - len(block))
                if not chunk:
                    if block:
                        raise ValueError(f"Input ended with a partial block ({len(block)} bytes).")
                    queue.put(None)
                    return
                block.extend(chunk)
            queue.put((bytes(block), utc_now()))
    except OSError as error:
        if isinstance(error, BrokenPipeError) and not block:
            queue.put(None)
        else:
            queue.put(error)
    except ValueError as error:
        queue.put(error)


def monitor(session, queue, directory):
    last_input = time.monotonic()
    stalled = False
    while True:
        if os.name == "nt":
            key = read_key()
            if key in ("-", "_", "+", "="):
                session.adjust(key)
            elif not handle_key(key, directory, session.console):
                return "quit"
        try:
            item = queue.get(timeout=0.05)
        except Empty:
            if not stalled and time.monotonic() - last_input >= 5.0:
                stalled = True
                session.report("input stall")
                session.note("NO I/Q | No complete block for 5s. Check receiver pipe.")
            continue
        if item is None:
            session.console.show("📡", "End of I/Q stream")
            return "end of stream"
        if isinstance(item, Exception):
            raise item
        last_input = time.monotonic()
        if stalled:
            stalled = False
            session.detector.reset_baseline()
            session.channelizer.reset()
            if session.clips:
                session.clips.history.clear()
            session.note("I/Q RESUMED | Recalibrating after input gap.")
            session.apply_threshold()
        block_bytes, timestamp = item
        session.process(block_bytes, timestamp)


def resolve_frequencies(args, parser):
    if args.channel is not None:
        if args.tune_mhz is not None or args.pilot_mhz is not None:
            parser.error("Use either --channel or --tune-mhz/--pilot-mhz, not both.")
        ch = ATSC_CHANNELS[args.channel]
        return ch["tune_hz"], ch["pilot_hz"]
    if args.tune_mhz is None or args.pilot_mhz is None:
        ch = ATSC_CHANNELS[5]
        return ch["tune_hz"], ch["pilot_hz"]
    tune_hz = round(args.tune_mhz * 1e6)
    pilot_hz = round(args.pilot_mhz * 1e6)
    if abs(pilot_hz - tune_hz) > 400_000:
        parser.error("|pilot - tune| must be <= 400 kHz at 1.024 MS/s.")
    return tune_hz, pilot_hz


def run_live(args, tune_hz, pilot_hz, console):
    if sys.stdin is None or sys.stdin.isatty():
        raise ValueError("Pipe rtl_sdr at 1024000 S/s into this script, or use --demo.")
    descriptor = sys.stdin.fileno()
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(descriptor, os.O_BINARY)

    with ExitStack() as files:
        session = LiveFFTSession(args, tune_hz, pilot_hz, console, files)
        queue = Queue(maxsize=4)
        reason = "error"
        try:
            Thread(target=read_blocks, args=(descriptor, queue), daemon=True).start()
            reason = monitor(session, queue, args.data_dir)
        except KeyboardInterrupt:
            reason = "interrupted"
        finally:
            session.finish(reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="interactive test markers without an SDR")
    mode.add_argument("--test-once", action="store_true", help="append one synthetic marker and exit")
    parser.add_argument("--channel", type=int, choices=sorted(ATSC_CHANNELS), help="ATSC Low-VHF RF channel (2-6, default 5)")
    parser.add_argument("--tune-mhz", type=float, help="custom receiver center MHz")
    parser.add_argument("--pilot-mhz", type=float, help="custom pilot carrier MHz")
    parser.add_argument("--gain-db", type=float, help="declared receiver gain in dB")
    parser.add_argument("--threshold-db", type=float, default=DEFAULT_THRESHOLD_DB, help="SNR trigger above floor (default 10.0 dB)")
    parser.add_argument("--data-dir", type=Path, help="output directory for CSVs and IQ_4k clips")
    parser.add_argument("--save-iq", action="store_true", help=f"save 4 kS/s complex64 clips (first {CLIP_LIMIT} events)")
    parser.add_argument("--no-emoji", action="store_true", help="start with plain console output")
    args = parser.parse_args()

    if not math.isfinite(args.threshold_db) or args.threshold_db <= 0:
        parser.error("--threshold-db must be positive and finite")
    if args.gain_db is not None and not math.isfinite(args.gain_db):
        parser.error("--gain-db must be finite")

    tune_hz, pilot_hz = resolve_frequencies(args, parser)
    if args.channel is None and args.tune_mhz is None:
        args.channel = 5

    if args.data_dir is None:
        env_dir = os.environ.get("METEOR_DATA_DIR")
        if env_dir:
            args.data_dir = Path(env_dir)
        else:
            project = Path(__file__).resolve().parents[1]
            if not (project / "MeteorDetection.uproject").is_file():
                parser.error("Use --data-dir to specify the output directory.")
            args.data_dir = project / "Content" / "Data"

    console = Console(not args.no_emoji)
    try:
        if args.test_once:
            emit_marker(args.data_dir, console)
            return 0
        if os.name == "nt" or args.demo:
            print("M  Test meteor    E  Toggle icons    Q  Quit", flush=True)
        if os.name == "nt" and not args.demo:
            print("-  More sensitive    +  Less sensitive    (0.5 dB steps)", flush=True)
        if args.demo:
            while True:
                if os.name == "nt":
                    time.sleep(0.05)
                    key = read_key()
                else:
                    key = input("Command + Enter: ").strip().lower()
                if not handle_key(key, args.data_dir, console):
                    break
        else:
            run_live(args, tune_hz, pilot_hz, console)
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
    except ImportError as error:
        print(f"{error}. Install NumPy and SciPy for live FFT detection.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"Detector error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
