"""Empty-FM meteor scatter detector using 1.024 MS/s Welch PSD and 256 kS/s IQ clips.

Monitors an empty 200 kHz commercial FM broadcast channel for brief forward-scatter
bursts, using inter-channel guard bands to reject broadband interference, adjacent-
channel tracking, a 19 kHz stereo pilot check, and Unreal Engine 6-column CSV output.
"""

from __future__ import annotations

import argparse
from collections import deque
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.signal import firwin, lfilter

try:
    import msvcrt
except ImportError:  # pragma: no cover - non-Windows fallback
    msvcrt = None


# ---------------------------------------------------------------------------
# Radio / DSP constants
# ---------------------------------------------------------------------------

SAMPLE_RATE_IN = 1_024_000
BLOCK_SIZE_IN = 65_536          # 64.000 ms per block
DECIM_CLIP = 4
SAMPLE_RATE_CLIP = 256_000
BLOCK_SIZE_CLIP = 16_384
NFFT = 1024                     # 1.000 kHz bins, 64 subframes per block
TARGET_OFFSET_HZ = 100_000      # Tune 100 kHz below target channel center
FIR_TAPS = 64
FIR_CUTOFF_HZ = 75_000.0

CALIBRATION_BLOCKS = 100        # 6.4 s calibration window
ALPHA = 0.005                   # Slow quiet-block EMA (~12.8 s time constant)
QUIET_BLOCKS = 6                # 384 ms hysteresis tail
MIN_CONSECUTIVE_HIGH = 2        # >= 128 ms peak core
MAX_METEOR_BLOCKS = 156         # <= ~10 s meteor ceiling
MAX_TRACKING_BLOCKS = 468       # ~30 s runaway -> recalibrate
REPORT_BLOCKS = 938             # ~60 s status heartbeat
CLIP_PAD = 15                   # 15 pre-event context blocks (~0.96 s); post-event tail is QUIET_BLOCKS (6 blocks / 384 ms)
CLIP_LIMIT = 300
DEFAULT_THRESHOLD_DB = 1.0
# Run scan_fm_band.py first to pick a quiet empty FM channel for your location.
DEFAULT_TARGET_MHZ = 107.5
DEFAULT_GAIN_DB = 36.0
STATION_ON_PILOT_DB = 15.0

TARGET_HALF_BW_HZ = 25_000.0
PILOT_PREFILTER_HZ = 30_000.0
PILOT_PREFILTER_TAPS = 65
_PILOT_PRE_FIR = firwin(
    PILOT_PREFILTER_TAPS,
    cutoff=PILOT_PREFILTER_HZ,
    fs=float(SAMPLE_RATE_CLIP),
    window=("kaiser", 6.0),
).astype(np.float32)
ADJ_LOW_OFFSET_HZ = -200_000.0
ADJ_HIGH_OFFSET_HZ = 200_000.0
ADJ_HALF_BW_HZ = 60_000.0
GUARD_REL_OFFSETS_HZ = (-500_000.0, -300_000.0, 100_000.0, 300_000.0)
GUARD_HALF_BW_HZ = 10_000.0

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Default output folder matches Unreal Engine's AMeteorSpawner watch directory.
# To save observations elsewhere, set METEOR_DATA_DIR or pass --data-dir.
DEFAULT_DATA_DIR = os.environ.get(
    "METEOR_DATA_DIR",
    os.path.join(REPO_ROOT, "Content", "Data"),
)

# Locate rtl_sdr on PATH by default. If rtl_sdr.exe lives in a custom folder,
# set RTL_SDR_EXE (e.g. C:\path\to\rtl-sdr\rtl_sdr.exe) or pass --rtl-sdr-exe.
RTL_SDR_EXE = os.environ.get("RTL_SDR_EXE") or shutil.which("rtl_sdr") or "rtl_sdr"

UNREAL_HEADER = [
    "RowName",
    "Timestamp",
    "Duration_Blocks",
    "PeakPower_dB",
    "Delta_dB",
    "NoiseFloor_dB",
]

FM_EVENTS_HEADER = [
    "EventID",
    "Category",
    "StartUTC",
    "Duration_Blocks",
    "ActiveBlocks",
    "MaxConsecBlocks",
    "PeakRise_dB",
    "NetRise_dB",
    "Margin_dB",
    "PeakPower_dB",
    "Floor_dB",
    "GuardMaxRise_dB",
    "AdjMaxRise_dB",
    "PilotPre_dB",
    "PilotBurst_dB",
    "PilotPost_dB",
    "RailPercent",
    "Core5k_dB",
    "Asym_dB",
    "PostDrop_dB",
]

FM_DIAG_HEADER = [
    "SessionUTC",
    "FirstUTC",
    "LastUTC",
    "TargetMHz",
    "TuneMHz",
    "Gain_dB",
    "Threshold_dB",
    "Blocks",
    "SampleSeconds",
    "TargetFloor_dB",
    "TargetMaxRise_dB",
    "NetMaxRise_dB",
    "GuardMaxRise_dB",
    "AdjMaxRise_dB",
    "Candidates",
    "TooShort",
    "Long",
    "RailPercent",
    "State",
    "Reason",
]


# ---------------------------------------------------------------------------
# Fast cu8 conversion helpers
# ---------------------------------------------------------------------------

_CU8_LUT = ((np.arange(256, dtype=np.float32) - 127.5) / 127.5).astype(np.float32)


def cu8_bytes_to_c64(raw_bytes: bytes | bytearray) -> tuple[np.ndarray, float]:
    """Decode interleaved uint8 IQ bytes to complex64 [-1, +1] and ADC rail %."""
    u8 = np.frombuffer(raw_bytes, dtype=np.uint8)
    rail_pct = float(np.mean((u8 == 0) | (u8 == 255)) * 100.0)
    iq = _CU8_LUT[u8].reshape(-1, 2)
    z = np.empty(iq.shape[0], dtype=np.complex64)
    z.real = iq[:, 0]
    z.imag = iq[:, 1]
    return z, rail_pct


def to_cu8_bytes(z_c64: np.ndarray) -> bytes:
    """Quantize complex64 samples in [-1, +1] to interleaved RTL-SDR uint8 bytes."""
    if z_c64.size == 0:
        return b""
    peak = float(np.max(np.abs(z_c64)))
    scale = 0.90 / peak if peak > 0.90 else 1.0
    iq = np.empty((z_c64.size, 2), dtype=np.float32)
    iq[:, 0] = z_c64.real * scale
    iq[:, 1] = z_c64.imag * scale
    q = np.clip(np.rint(iq * 127.5 + 127.5), 0.0, 255.0).astype(np.uint8)
    return q.tobytes()


# ---------------------------------------------------------------------------
# Stage-1 256 kS/s channelizer + 19 kHz stereo pilot check
# ---------------------------------------------------------------------------


class FMChannelizer256k:
    """Frequency-shift target FM channel to DC and decimate 1.024 MS/s -> 256 kS/s."""

    def __init__(self, offset_hz: float = TARGET_OFFSET_HZ) -> None:
        self.offset_hz = float(offset_hz)
        self.nco_phase = 0.0
        self.phase_step = -2.0 * math.pi * self.offset_hz / float(SAMPLE_RATE_IN)
        taps = firwin(
            FIR_TAPS,
            cutoff=FIR_CUTOFF_HZ,
            fs=float(SAMPLE_RATE_IN),
            window=("kaiser", 8.0),
        ).astype(np.float32)
        # Reversed complex impulse response for dot product on sliding windows.
        self.h_rev = taps[::-1].astype(np.complex64)
        self.overlap = np.zeros(FIR_TAPS - 1, dtype=np.complex64)

    def reset(self) -> None:
        self.nco_phase = 0.0
        self.overlap.fill(0.0)

    def process(self, z_in: np.ndarray) -> np.ndarray:
        """Mix by -offset_hz, low-pass filter, and decimate by 4."""
        n = z_in.size
        if n == 0:
            return np.empty(0, dtype=np.complex64)
        phases = self.nco_phase + self.phase_step * np.arange(n, dtype=np.float64)
        self.nco_phase = float((self.nco_phase + self.phase_step * n) % (2.0 * math.pi))
        mixer = (np.cos(phases) + 1j * np.sin(phases)).astype(np.complex64)
        shifted = z_in * mixer

        buf = np.concatenate((self.overlap, shifted))
        self.overlap = shifted[-(FIR_TAPS - 1):].copy()
        windows = sliding_window_view(buf, FIR_TAPS)[DECIM_CLIP - 1 :: DECIM_CLIP]
        out = windows @ self.h_rev
        return np.ascontiguousarray(out, dtype=np.complex64)


def measure_19k_pilot_snr(
    z_256k: np.ndarray,
    np_mod: Any = np,
    prefilter: bool = True,
) -> float:
    """Measure FM discriminator 19 kHz stereo pilot SNR in dB (unbiased floor)."""
    if z_256k is None or len(z_256k) < 4096:
        return 0.0
    if prefilter and len(z_256k) > PILOT_PREFILTER_TAPS + 2048:
        z_work = lfilter(
            _PILOT_PRE_FIR, 1.0, np.asarray(z_256k, dtype=np.complex64)
        )[PILOT_PREFILTER_TAPS - 1 :]
    else:
        z_work = z_256k
    prod = z_work[1:] * np_mod.conj(z_work[:-1])
    inst_freq = np_mod.angle(prod).astype(np_mod.float64) * (
        float(SAMPLE_RATE_CLIP) / (2.0 * math.pi)
    )
    inst_freq -= np_mod.mean(inst_freq)
    win = np_mod.hanning(inst_freq.size)
    spec = np_mod.abs(np_mod.fft.rfft(inst_freq * win)) ** 2
    freqs = np_mod.fft.rfftfreq(inst_freq.size, d=1.0 / float(SAMPLE_RATE_CLIP))
    df = float(freqs[1] - freqs[0]) if freqs.size > 1 else 1.0

    pilot_mask = np_mod.abs(freqs - 19_000.0) <= max(4.0, df)
    noise_mask = ((freqs >= 17_500.0) & (freqs <= 18_800.0)) | (
        (freqs >= 19_200.0) & (freqs <= 20_500.0)
    )
    if not np_mod.any(pilot_mask) or not np_mod.any(noise_mask):
        return 0.0

    peak = float(np_mod.max(spec[pilot_mask]))
    noise_med = float(np_mod.median(spec[noise_mask])) / math.log(2.0)
    if noise_med <= 1e-18:
        return 0.0
    snr_db = 10.0 * math.log10(max(peak / noise_med, 1e-12))
    return float(max(0.0, snr_db))


# ---------------------------------------------------------------------------
# Event data structures and CSV loggers
# ---------------------------------------------------------------------------


@dataclass
class BlockMetrics:
    block_idx: int
    timestamp_utc: str
    calibrated: bool
    recalibrating: bool
    rail_pct: float
    target_db: float
    floor_db: float
    raw_rise_db: float
    guard_rise_db: float
    net_rise_db: float
    adj_rise_db: float
    triggered: bool


@dataclass
class FMEventRecord:
    event_id: str
    category: str
    start_utc: str
    duration_blocks: int
    active_blocks: int
    max_consec_blocks: int
    peak_rise_db: float
    net_rise_db: float
    margin_db: float
    peak_power_db: float
    floor_db: float
    guard_max_rise_db: float
    adj_max_rise_db: float
    pilot_pre_db: float
    pilot_burst_db: float
    pilot_post_db: float
    rail_pct: float
    core5k_db: float = 0.0
    asym_db: float = 0.0
    post_drop_db: float = 0.0


def utc_stamp(ts: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def open_csv(path: str, header: list[str], comment_lines: Optional[list[str]] = None) -> Any:
    """Open CSV file, validating existing header, ensuring newline, and appending comments."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    need_header = (not os.path.exists(path)) or (os.path.getsize(path) == 0)
    if not need_header:
        with open(path, "r", newline="", encoding="utf-8-sig") as existing:
            first_row = next(csv.reader(existing), None)
            if first_row != header:
                raise ValueError(f"Unexpected CSV header in {path}. Choose a new --data-dir.")
        with open(path, "rb") as existing_bin:
            existing_bin.seek(-1, os.SEEK_END)
            needs_newline = existing_bin.read(1) not in (b"\n", b"\r")
        if needs_newline:
            with open(path, "ab") as fix_nl:
                fix_nl.write(b"\n")
    handle = open(path, "a", newline="", encoding="utf-8")
    writer = csv.writer(handle)
    if need_header:
        writer.writerow(header)
    if comment_lines:
        for line in comment_lines:
            handle.write(f"# {line}\n")
    handle.flush()
    return handle


class UnrealEventLog:
    """Appends meteor/test rows to Unreal 6-column CSV without touching existing tools."""

    def __init__(self, path: str, prefix: str = "Meteor", start_index: int = 1) -> None:
        self.path = path
        self.prefix = prefix
        self.index = start_index
        self.handle = open_csv(path, UNREAL_HEADER)
        self.writer = csv.writer(self.handle)

    def write_comment(self, text: str) -> None:
        self.handle.write(f"# {text}\n")
        self.handle.flush()

    def write_event(
        self,
        timestamp_utc: str,
        duration_blocks: int,
        peak_power_db: float,
        delta_db: float,
        floor_db: float,
    ) -> str:
        row_name = f"{self.prefix}_{self.index}"
        self.index += 1
        self.writer.writerow(
            [
                row_name,
                timestamp_utc,
                int(duration_blocks),
                f"{peak_power_db:.2f}",
                f"{delta_db:.2f}",
                f"{floor_db:.2f}",
            ]
        )
        self.handle.flush()
        return row_name

    def close(self) -> None:
        self.handle.close()


class ClipRecorder256k:
    """Rolling ring buffer of 256 kS/s complex64 blocks for burst pilot check & IQ saving."""

    def __init__(self, iq_dir: str, save_iq: bool = True, max_clips: int = CLIP_LIMIT) -> None:
        self.iq_dir = iq_dir
        self.save_iq = save_iq
        self.max_clips = max_clips
        self.saved_count = 0
        cap = CLIP_PAD + MAX_METEOR_BLOCKS + QUIET_BLOCKS + 8
        self.history: deque[np.ndarray] = deque(maxlen=cap)

    def push(self, z_256k: np.ndarray) -> None:
        self.history.append(z_256k)

    @staticmethod
    def _band_psd_256k(z_seg: np.ndarray) -> tuple[Optional[np.ndarray], Optional[np.ndarray]]:
        n = 256
        nf = len(z_seg) // n
        if nf < 1:
            return None, None
        win = np.hanning(n).astype(np.float32)
        fr = z_seg[: nf * n].reshape(nf, n) * win
        spec = np.fft.fftshift(np.fft.fft(fr, axis=1), axes=1)
        pwr = np.mean(
            spec.real.astype(np.float64) ** 2 + spec.imag.astype(np.float64) ** 2,
            axis=0,
        )
        freqs = np.fft.fftshift(np.fft.fftfreq(n, d=1.0 / float(SAMPLE_RATE_CLIP)))
        return freqs, 10.0 * np.log10(pwr + 1e-18)

    def analyze_event(
        self,
        duration_blocks: int,
        quiet_tail: int = QUIET_BLOCKS,
    ) -> tuple[float, float, float, float, float, float, np.ndarray]:
        """Measure 19 kHz pilot SNR & spectral centering/drop metrics and extract clip."""
        blocks = list(self.history)
        total = len(blocks)
        if total == 0:
            return 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, np.empty(0, dtype=np.complex64)

        dur = max(1, int(duration_blocks))
        span_end = min(total, max(0, total - int(quiet_tail)))
        span_start = max(0, span_end - dur)
        pre_start = max(0, span_start - CLIP_PAD)
        post_end = min(total, span_end + CLIP_PAD)

        def _join(lo: int, hi: int) -> np.ndarray:
            if hi <= lo:
                return np.empty(0, dtype=np.complex64)
            return np.concatenate(blocks[lo:hi])

        z_pre = _join(pre_start, span_start)
        z_burst = _join(span_start, span_end)
        z_post = _join(span_end, post_end)

        pilot_pre = measure_19k_pilot_snr(z_pre)
        pilot_burst = measure_19k_pilot_snr(z_burst)
        pilot_post = measure_19k_pilot_snr(z_post)

        core5k_db = 0.0
        asym_db = 0.0
        post_drop_db = 0.0
        f, sp_pre = self._band_psd_256k(z_pre)
        _, sp_bur = self._band_psd_256k(z_burst)
        _, sp_pst = self._band_psd_256k(z_post)
        if f is not None and sp_bur is not None:
            diff = sp_bur - sp_pre
            core5k_db = float(np.mean(diff[np.abs(f) <= 5_000.0]))
            d_pos = float(np.mean(diff[(f > 10_000.0) & (f <= 25_000.0)]))
            d_neg = float(np.mean(diff[(f >= -25_000.0) & (f < -10_000.0)]))
            asym_db = d_pos - d_neg
            if sp_pst is not None:
                post_drop_db = float(np.mean((sp_pst - sp_pre)[np.abs(f) <= 25_000.0]))

        z_clip = _join(pre_start, post_end)
        return (
            pilot_pre,
            pilot_burst,
            pilot_post,
            core5k_db,
            asym_db,
            post_drop_db,
            z_clip,
        )

    def save_clip(self, event_id: str, z_clip: np.ndarray) -> Optional[str]:
        """Write extracted 256 kS/s IQ clip if saving is enabled and under limit."""
        if not self.save_iq or self.saved_count >= self.max_clips or z_clip.size == 0:
            return None
        os.makedirs(self.iq_dir, exist_ok=True)
        clip_path = os.path.join(self.iq_dir, f"{event_id}.cu8")
        with open(clip_path, "wb") as f:
            f.write(to_cu8_bytes(z_clip))
        self.saved_count += 1
        return clip_path

    def analyze_and_save(
        self,
        event_id: str,
        duration_blocks: int,
        quiet_tail: int = QUIET_BLOCKS,
        save_file: bool = True,
    ) -> tuple[float, float, float, float, float, float, Optional[str]]:
        """Analyze clip metrics and save .cu8 unless continuous local station is active."""
        p_pre, p_burst, p_post, core5k, asym, post_drop, z_clip = self.analyze_event(
            duration_blocks=duration_blocks,
            quiet_tail=quiet_tail,
        )
        clip_path: Optional[str] = None
        if save_file and p_pre < STATION_ON_PILOT_DB:
            clip_path = self.save_clip(event_id, z_clip)
        return p_pre, p_burst, p_post, core5k, asym, post_drop, clip_path


# ---------------------------------------------------------------------------
# Core detector state machine
# ---------------------------------------------------------------------------


class FMMeteorDetector:
    """Welch PSD empty-FM detector with 4-guard RFI cancellation and adj tracking."""

    def __init__(
        self,
        offset_hz: float = TARGET_OFFSET_HZ,
        threshold_db: float = DEFAULT_THRESHOLD_DB,
        target_half_bw_hz: float = TARGET_HALF_BW_HZ,
    ) -> None:
        self.offset_hz = float(offset_hz)
        self.threshold_db = max(0.2, float(threshold_db))
        self.target_half_bw_hz = float(target_half_bw_hz)
        self.channelizer = FMChannelizer256k(offset_hz=self.offset_hz)

        # FFT / Welch setup for 64 subframes of 1024 samples
        self.win = np.hanning(NFFT).astype(np.float32)
        self.psd_norm = float(np.sum(self.win ** 2) * NFFT)
        freqs = np.fft.fftshift(np.fft.fftfreq(NFFT, d=1.0 / float(SAMPLE_RATE_IN)))
        self.freqs = freqs

        self.target_mask = np.abs(freqs - self.offset_hz) <= self.target_half_bw_hz
        self.adj_lo_mask = (
            np.abs(freqs - (self.offset_hz + ADJ_LOW_OFFSET_HZ)) <= ADJ_HALF_BW_HZ
        )
        self.adj_hi_mask = (
            np.abs(freqs - (self.offset_hz + ADJ_HIGH_OFFSET_HZ)) <= ADJ_HALF_BW_HZ
        )

        self.guard_masks: list[np.ndarray] = []
        for rel in GUARD_REL_OFFSETS_HZ:
            center = self.offset_hz + rel
            mask = np.abs(freqs - center) <= GUARD_HALF_BW_HZ
            if np.any(mask):
                self.guard_masks.append(mask)
        if not self.guard_masks:
            raise ValueError("No valid guard-gap frequency bins inside Nyquist range.")

        self.reset()

    def reset(self) -> None:
        self.channelizer.reset()
        self.block_idx = 0
        self.calibrating = True
        self.cal_target: list[float] = []
        self.cal_guards: list[list[float]] = []
        self.cal_adj_lo: list[float] = []
        self.cal_adj_hi: list[float] = []

        self.floor_db = 0.0
        self.guard_floors_db = np.zeros(len(self.guard_masks), dtype=np.float64)
        self.adj_lo_floor_db = 0.0
        self.adj_hi_floor_db = 0.0

        self.in_event = False
        self.event_threshold_db = self.threshold_db
        self.pending_threshold_db: Optional[float] = None
        self.last_applied_threshold_db: Optional[float] = None
        self.event_blocks = 0
        self.active_blocks = 0
        self.consec_high = 0
        self.max_consec = 0
        self.quiet_count = 0
        self.event_start_utc = ""
        self.peak_rise_db = -999.0
        self.peak_net_rise_db = -999.0
        self.peak_power_db = -999.0
        self.peak_guard_rise_db = -999.0
        self.peak_adj_rise_db = -999.0
        self.event_max_rail = 0.0

        self.candidates = 0
        self.too_short = 0
        self.long_events = 0
        self.station_on_events = 0
        self.recalibrations = 0
        self.target_max_rise_db = -999.0
        self.net_max_rise_db = -999.0
        self.guard_max_rise_db = -999.0
        self.adj_max_rise_db = -999.0
        self.rail_sum = 0.0

    def request_threshold(self, new_threshold_db: float) -> tuple[bool, float]:
        """Apply threshold immediately when idle, or defer until active event closes."""
        clamped = max(0.2, round(float(new_threshold_db), 2))
        if self.in_event:
            self.pending_threshold_db = clamped
            return False, clamped
        self.threshold_db = clamped
        self.pending_threshold_db = None
        return True, clamped

    def _apply_pending_threshold(self) -> Optional[float]:
        if self.pending_threshold_db is not None:
            self.threshold_db = self.pending_threshold_db
            self.pending_threshold_db = None
            self.last_applied_threshold_db = self.threshold_db
            return self.threshold_db
        return None

    def handle_discontinuity(self, clip_recorder: Optional[ClipRecorder256k] = None) -> bool:
        """Discard any pending event and reset buffers/baseline after a stream gap."""
        had_event = self.in_event
        self.in_event = False
        self.event_blocks = 0
        self.active_blocks = 0
        self.consec_high = 0
        self.max_consec = 0
        self.quiet_count = 0
        self.event_start_utc = ""
        self.channelizer.reset()
        self._start_recalibration()
        self._apply_pending_threshold()
        if clip_recorder is not None:
            clip_recorder.history.clear()
        return had_event

    def _start_recalibration(self) -> None:
        self.calibrating = True
        self.cal_target.clear()
        self.cal_guards.clear()
        self.cal_adj_lo.clear()
        self.cal_adj_hi.clear()
        self.in_event = False
        self.recalibrations += 1

    def _compute_psd(self, z_in: np.ndarray) -> np.ndarray:
        frames = z_in.reshape(BLOCK_SIZE_IN // NFFT, NFFT) * self.win
        spec = np.fft.fftshift(np.fft.fft(frames, axis=1), axes=1)
        power = (spec.real.astype(np.float64) ** 2 + spec.imag.astype(np.float64) ** 2)
        return np.mean(power, axis=0) / self.psd_norm

    @staticmethod
    def _band_db(psd: np.ndarray, mask: np.ndarray) -> float:
        return 10.0 * math.log10(max(float(np.mean(psd[mask])), 1e-18))

    def process_block(
        self,
        raw_bytes: bytes | bytearray,
        timestamp_utc: Optional[str] = None,
        clip_recorder: Optional[ClipRecorder256k] = None,
        event_counter_fn: Optional[Callable[[], str]] = None,
    ) -> tuple[BlockMetrics, Optional[FMEventRecord], Optional[str]]:
        """Process one 64 ms block of raw cu8 IQ data.

        Returns (BlockMetrics, completed_or_rejected_event_record, clip_path).
        """
        ts = timestamp_utc or utc_stamp()
        z_in, rail_pct = cu8_bytes_to_c64(raw_bytes)
        if z_in.size != BLOCK_SIZE_IN:
            raise ValueError(f"Expected {BLOCK_SIZE_IN} complex samples, got {z_in.size}")

        self.block_idx += 1
        self.rail_sum += rail_pct

        z_256k = self.channelizer.process(z_in)
        if clip_recorder is not None:
            clip_recorder.push(z_256k)

        psd = self._compute_psd(z_in)
        p_target_db = self._band_db(psd, self.target_mask)
        guard_dbs = [self._band_db(psd, m) for m in self.guard_masks]
        p_adj_lo_db = self._band_db(psd, self.adj_lo_mask)
        p_adj_hi_db = self._band_db(psd, self.adj_hi_mask)

        if self.calibrating:
            self.cal_target.append(p_target_db)
            self.cal_guards.append(guard_dbs)
            self.cal_adj_lo.append(p_adj_lo_db)
            self.cal_adj_hi.append(p_adj_hi_db)
            if len(self.cal_target) >= CALIBRATION_BLOCKS:
                self.floor_db = float(np.median(self.cal_target))
                self.guard_floors_db = np.median(
                    np.array(self.cal_guards, dtype=np.float64), axis=0
                )
                self.adj_lo_floor_db = float(np.median(self.cal_adj_lo))
                self.adj_hi_floor_db = float(np.median(self.cal_adj_hi))
                self.calibrating = False
            metrics = BlockMetrics(
                block_idx=self.block_idx,
                timestamp_utc=ts,
                calibrated=not self.calibrating,
                recalibrating=False,
                rail_pct=rail_pct,
                target_db=p_target_db,
                floor_db=self.floor_db,
                raw_rise_db=0.0,
                guard_rise_db=0.0,
                net_rise_db=0.0,
                adj_rise_db=0.0,
                triggered=False,
            )
            return metrics, None, None

        raw_rise_db = p_target_db - self.floor_db
        guard_rises = np.array(guard_dbs, dtype=np.float64) - self.guard_floors_db
        guard_rise_db = float(np.median(guard_rises))
        net_rise_db = raw_rise_db - max(0.0, guard_rise_db)
        adj_rise_db = max(
            p_adj_lo_db - self.adj_lo_floor_db,
            p_adj_hi_db - self.adj_hi_floor_db,
        )

        self.target_max_rise_db = max(self.target_max_rise_db, raw_rise_db)
        self.net_max_rise_db = max(self.net_max_rise_db, net_rise_db)
        self.guard_max_rise_db = max(self.guard_max_rise_db, guard_rise_db)
        self.adj_max_rise_db = max(self.adj_max_rise_db, adj_rise_db)

        triggered = net_rise_db > self.threshold_db
        completed_event: Optional[FMEventRecord] = None
        clip_path: Optional[str] = None
        recal_now = False

        if not self.in_event:
            if triggered:
                self.in_event = True
                self.event_threshold_db = self.threshold_db
                self.event_blocks = 1
                self.active_blocks = 1
                self.consec_high = 1
                self.max_consec = 1
                self.quiet_count = 0
                self.event_start_utc = ts
                self.peak_rise_db = raw_rise_db
                self.peak_net_rise_db = net_rise_db
                self.peak_power_db = p_target_db
                self.peak_guard_rise_db = guard_rise_db
                self.peak_adj_rise_db = adj_rise_db
                self.event_max_rail = rail_pct
            elif net_rise_db <= self.threshold_db * 0.5:
                # Quiet block: slowly adapt baseline floors.
                self.floor_db += ALPHA * (p_target_db - self.floor_db)
                self.guard_floors_db += ALPHA * (
                    np.array(guard_dbs, dtype=np.float64) - self.guard_floors_db
                )
                self.adj_lo_floor_db += ALPHA * (p_adj_lo_db - self.adj_lo_floor_db)
                self.adj_hi_floor_db += ALPHA * (p_adj_hi_db - self.adj_hi_floor_db)
        else:
            self.event_blocks += 1
            self.event_max_rail = max(self.event_max_rail, rail_pct)
            self.peak_rise_db = max(self.peak_rise_db, raw_rise_db)
            self.peak_net_rise_db = max(self.peak_net_rise_db, net_rise_db)
            self.peak_power_db = max(self.peak_power_db, p_target_db)
            self.peak_guard_rise_db = max(self.peak_guard_rise_db, guard_rise_db)
            self.peak_adj_rise_db = max(self.peak_adj_rise_db, adj_rise_db)

            if triggered:
                self.active_blocks += 1
                self.consec_high += 1
                self.max_consec = max(self.max_consec, self.consec_high)
                self.quiet_count = 0
            else:
                self.consec_high = 0
                self.quiet_count += 1

            if self.event_blocks >= MAX_TRACKING_BLOCKS:
                self.long_events += 1
                eid = event_counter_fn() if event_counter_fn else f"Long_{self.long_events}"
                completed_event = FMEventRecord(
                    event_id=eid,
                    category="Long",
                    start_utc=self.event_start_utc,
                    duration_blocks=self.event_blocks,
                    active_blocks=self.active_blocks,
                    max_consec_blocks=self.max_consec,
                    peak_rise_db=self.peak_rise_db,
                    net_rise_db=self.peak_net_rise_db,
                    margin_db=self.peak_net_rise_db - self.event_threshold_db,
                    peak_power_db=self.peak_power_db,
                    floor_db=self.floor_db,
                    guard_max_rise_db=self.peak_guard_rise_db,
                    adj_max_rise_db=self.peak_adj_rise_db,
                    pilot_pre_db=0.0,
                    pilot_burst_db=0.0,
                    pilot_post_db=0.0,
                    rail_pct=self.event_max_rail,
                )
                self._start_recalibration()
                self._apply_pending_threshold()
                recal_now = True
            elif self.quiet_count >= QUIET_BLOCKS:
                dur = max(1, self.event_blocks - self.quiet_count)
                p_pre = p_burst = p_post = 0.0
                core5k = asym = post_drop = 0.0

                if self.max_consec >= MIN_CONSECUTIVE_HIGH and dur <= MAX_METEOR_BLOCKS:
                    z_clip = np.empty(0, dtype=np.complex64)
                    if clip_recorder is not None:
                        (
                            p_pre,
                            p_burst,
                            p_post,
                            core5k,
                            asym,
                            post_drop,
                            z_clip,
                        ) = clip_recorder.analyze_event(
                            duration_blocks=dur,
                            quiet_tail=self.quiet_count,
                        )

                    if p_pre >= STATION_ON_PILOT_DB:
                        category = "StationOn"
                        self.station_on_events += 1
                        eid = f"Station_{self.station_on_events:04d}"
                    else:
                        category = "Meteor"
                        self.candidates += 1
                        eid = (
                            event_counter_fn()
                            if event_counter_fn
                            else f"FM_{self.candidates:04d}"
                        )
                        if clip_recorder is not None:
                            clip_path = clip_recorder.save_clip(eid, z_clip)
                elif self.max_consec < MIN_CONSECUTIVE_HIGH:
                    category = "TooShort"
                    self.too_short += 1
                    eid = f"Short_{self.too_short:04d}"
                else:
                    category = "Long"
                    self.long_events += 1
                    eid = f"Long_{self.long_events:04d}"

                completed_event = FMEventRecord(
                    event_id=eid,
                    category=category,
                    start_utc=self.event_start_utc,
                    duration_blocks=dur,
                    active_blocks=self.active_blocks,
                    max_consec_blocks=self.max_consec,
                    peak_rise_db=self.peak_rise_db,
                    net_rise_db=self.peak_net_rise_db,
                    margin_db=self.peak_net_rise_db - self.event_threshold_db,
                    peak_power_db=self.peak_power_db,
                    floor_db=self.floor_db,
                    guard_max_rise_db=self.peak_guard_rise_db,
                    adj_max_rise_db=self.peak_adj_rise_db,
                    pilot_pre_db=p_pre,
                    pilot_burst_db=p_burst,
                    pilot_post_db=p_post,
                    rail_pct=self.event_max_rail,
                    core5k_db=core5k,
                    asym_db=asym,
                    post_drop_db=post_drop,
                )
                self.in_event = False
                self._apply_pending_threshold()

        metrics = BlockMetrics(
            block_idx=self.block_idx,
            timestamp_utc=ts,
            calibrated=True,
            recalibrating=recal_now,
            rail_pct=rail_pct,
            target_db=p_target_db,
            floor_db=self.floor_db,
            raw_rise_db=raw_rise_db,
            guard_rise_db=guard_rise_db,
            net_rise_db=net_rise_db,
            adj_rise_db=adj_rise_db,
            triggered=triggered,
        )
        return metrics, completed_event, clip_path


# ---------------------------------------------------------------------------
# Console & Keyboard helpers
# ---------------------------------------------------------------------------


class Console:
    def __init__(self, use_emoji: bool = True, log_path: Optional[str] = None) -> None:
        self.use_emoji = use_emoji
        self.log_handle = (
            open(log_path, "a", encoding="utf-8") if log_path is not None else None
        )

    def tag(self, emoji: str, ascii_tag: str) -> str:
        return emoji if self.use_emoji else ascii_tag

    def log(self, msg: str) -> None:
        print(msg, flush=True)
        if self.log_handle is not None:
            self.log_handle.write(msg + "\n")
            self.log_handle.flush()

    def close(self) -> None:
        if self.log_handle is not None:
            self.log_handle.close()


def read_key() -> Optional[str]:
    if msvcrt is None or not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0") and msvcrt.kbhit():
        msvcrt.getwch()
        return None
    return ch


# ---------------------------------------------------------------------------
# Live / Demo session runner
# ---------------------------------------------------------------------------


class LiveFMSession:
    """Runs rtl_sdr capture (or synthetic demo stream) through FMMeteorDetector."""

    def __init__(
        self,
        target_mhz: float = DEFAULT_TARGET_MHZ,
        tune_mhz: Optional[float] = None,
        gain_db: float = DEFAULT_GAIN_DB,
        threshold_db: float = DEFAULT_THRESHOLD_DB,
        data_dir: str = DEFAULT_DATA_DIR,
        rtl_sdr_exe: str = RTL_SDR_EXE,
        save_iq: bool = True,
        use_emoji: bool = True,
        demo: bool = False,
        test_once: bool = False,
        bw_khz: float = TARGET_HALF_BW_HZ / 1000.0,
    ) -> None:
        self.target_mhz = float(target_mhz)
        self.tune_mhz = (
            float(tune_mhz)
            if tune_mhz is not None
            else round(self.target_mhz - (TARGET_OFFSET_HZ / 1e6), 4)
        )
        self.offset_hz = round((self.target_mhz - self.tune_mhz) * 1e6, 1)
        self.gain_db = float(gain_db)
        self.threshold_db = float(threshold_db)
        self.bw_khz = float(bw_khz)
        self.data_dir = data_dir
        self.rtl_sdr_exe = rtl_sdr_exe
        self.save_iq = save_iq
        self.demo = demo
        self.test_once = test_once

        self.session_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.session_utc = utc_stamp()
        self.first_utc = ""
        self.last_utc = ""

        self.detector = FMMeteorDetector(
            offset_hz=self.offset_hz,
            threshold_db=self.threshold_db,
            target_half_bw_hz=self.bw_khz * 1000.0,
        )

        # Keep synthetic --demo and --test-once runs strictly out of meteor_data.csv.
        self.unreal_log: Optional[UnrealEventLog] = None
        self.events_handle: Optional[Any] = None
        self.events_writer: Optional[Any] = None
        self.diag_path: Optional[str] = None
        self.diag_handle: Optional[Any] = None
        self.diag_writer: Optional[Any] = None
        self.clip_recorder: Optional[ClipRecorder256k] = None
        self.run_dir: Optional[str] = None

        self.test_log = UnrealEventLog(
            os.path.join(self.data_dir, "meteor_test.csv"),
            prefix=f"Test_{self.session_tag}",
        )

        if self.test_once:
            self.console = Console(use_emoji=use_emoji, log_path=None)
        else:
            folder_prefix = "FM_Demo" if self.demo else "FM"
            self.run_dir = os.path.join(
                self.data_dir, f"{folder_prefix}_{self.target_mhz:.1f}_{self.session_tag}"
            )
            os.makedirs(self.run_dir, exist_ok=True)
            self.console = Console(
                use_emoji=use_emoji,
                log_path=os.path.join(self.run_dir, "fm_session.log"),
            )
            self.clip_recorder = ClipRecorder256k(
                iq_dir=os.path.join(self.run_dir, "IQ_fm"),
                save_iq=self.save_iq,
            )
            if not self.demo:
                self.unreal_log = UnrealEventLog(
                    os.path.join(self.data_dir, "meteor_data.csv"),
                    prefix=f"Meteor_{self.session_tag}",
                )
            self.events_handle = open_csv(
                os.path.join(self.run_dir, "meteor_events_fm.csv"),
                FM_EVENTS_HEADER,
            )
            self.events_writer = csv.writer(self.events_handle)
            self.diag_path = os.path.join(self.run_dir, "meteor_diagnostics_fm.csv")
            self.diag_handle = open_csv(self.diag_path, FM_DIAG_HEADER)
            self.diag_writer = csv.writer(self.diag_handle)

        self._stop = False
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._was_calibrated = False
        self._candidate_seq = 0

    def _next_event_id(self) -> str:
        self._candidate_seq += 1
        tag = "FM_DEMO" if self.demo else "FM"
        return f"{tag}_{self.session_tag}_{self._candidate_seq:04d}"

    def _handle_key(self, ch: Optional[str]) -> bool:
        if not ch:
            return False
        if ch in ("q", "Q"):
            self.console.log("[KEY] Quit requested by user.")
            self._stop = True
            return True
        if ch in ("+", "="):
            base = (
                self.detector.pending_threshold_db
                if self.detector.pending_threshold_db is not None
                else self.detector.threshold_db
            )
            applied, target = self.detector.request_threshold(base + 0.1)
            if applied:
                self.console.log(f"[KEY] Threshold raised to {target:.2f} dB")
            else:
                self.console.log(f"[KEY] Threshold {target:.2f} dB queued until current event closes")
        elif ch in ("-", "_"):
            base = (
                self.detector.pending_threshold_db
                if self.detector.pending_threshold_db is not None
                else self.detector.threshold_db
            )
            applied, target = self.detector.request_threshold(base - 0.1)
            if applied:
                self.console.log(f"[KEY] Threshold lowered to {target:.2f} dB")
            else:
                self.console.log(f"[KEY] Threshold {target:.2f} dB queued until current event closes")
        elif ch in ("e", "E"):
            self.console.use_emoji = not self.console.use_emoji
            self.console.log(f"[KEY] Emoji {'ON' if self.console.use_emoji else 'OFF'}")
        elif ch in ("m", "M"):
            ts = utc_stamp()
            row_id = self.test_log.write_event(
                timestamp_utc=ts,
                duration_blocks=5,
                peak_power_db=self.detector.floor_db + self.detector.threshold_db + 1.5,
                delta_db=1.5,
                floor_db=self.detector.floor_db,
            )
            self.console.log(f"[KEY] Wrote manual test marker {row_id} -> meteor_test.csv")
        return False

    def _spawn_rtl(self) -> subprocess.Popen[bytes]:
        tune_hz = int(round(self.tune_mhz * 1_000_000))
        cmd = [
            self.rtl_sdr_exe,
            "-f",
            str(tune_hz),
            "-s",
            str(SAMPLE_RATE_IN),
            "-g",
            f"{self.gain_db:.1f}",
            "-",
        ]
        try:
            return subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=BLOCK_SIZE_IN * 2 * 4,
            )
        except FileNotFoundError as exc:
            raise FileNotFoundError(
                f"Could not find '{self.rtl_sdr_exe}'. Add rtl_sdr to PATH, "
                "set RTL_SDR_EXE (e.g. C:\\path\\to\\rtl-sdr\\rtl_sdr.exe), "
                "or pass --rtl-sdr-exe."
            ) from exc

    def _reader_thread(
        self,
        stream: Any,
        q: queue.Queue[Optional[tuple[bytes, str, int]]],
    ) -> None:
        chunk_bytes = BLOCK_SIZE_IN * 2
        buf = bytearray()
        dropped = 0
        try:
            while not self._stop:
                data = stream.read(chunk_bytes - len(buf))
                if not data:
                    break
                buf.extend(data)
                if len(buf) == chunk_bytes:
                    arrival_utc = utc_stamp()
                    try:
                        q.put((bytes(buf), arrival_utc, dropped), timeout=2.0)
                        dropped = 0
                    except queue.Full:
                        dropped += 1
                    buf.clear()
        finally:
            try:
                q.put(None, timeout=1.0)
            except queue.Full:
                pass

    def _demo_blocks(self, count: int = 220) -> list[bytes]:
        rng = np.random.default_rng(42)
        blocks: list[bytes] = []
        step = 2.0 * math.pi * self.offset_hz / float(SAMPLE_RATE_IN)
        t_idx = np.arange(BLOCK_SIZE_IN, dtype=np.float64)
        sample_phase = 0.0
        for b in range(count):
            noise = (
                rng.normal(0.0, 0.08, BLOCK_SIZE_IN)
                + 1j * rng.normal(0.0, 0.08, BLOCK_SIZE_IN)
            ).astype(np.complex64)
            # Inject one synthetic WBFM meteor scatter burst with 19 kHz pilot
            if 130 <= b < 138:
                t_sec = (sample_phase + t_idx) / float(SAMPLE_RATE_IN)
                pilot_phase = (0.40 * np.sin(2.0 * np.pi * 19_000.0 * t_sec))
                burst = 0.35 * np.exp(
                    1j * (step * (sample_phase + t_idx) + pilot_phase)
                ).astype(np.complex64)
                noise = noise + burst
            sample_phase += BLOCK_SIZE_IN
            blocks.append(to_cu8_bytes(noise))
        return blocks

    def _record_event(self, ev: FMEventRecord, clip_path: Optional[str]) -> None:
        if self.events_writer is not None and self.events_handle is not None:
            self.events_writer.writerow(
                [
                    ev.event_id,
                    ev.category,
                    ev.start_utc,
                    ev.duration_blocks,
                    ev.active_blocks,
                    ev.max_consec_blocks,
                    f"{ev.peak_rise_db:.2f}",
                    f"{ev.net_rise_db:.2f}",
                    f"{ev.margin_db:.2f}",
                    f"{ev.peak_power_db:.2f}",
                    f"{ev.floor_db:.2f}",
                    f"{ev.guard_max_rise_db:.2f}",
                    f"{ev.adj_max_rise_db:.2f}",
                    f"{ev.pilot_pre_db:.2f}",
                    f"{ev.pilot_burst_db:.2f}",
                    f"{ev.pilot_post_db:.2f}",
                    f"{ev.rail_pct:.4f}",
                    f"{ev.core5k_db:.2f}",
                    f"{ev.asym_db:.2f}",
                    f"{ev.post_drop_db:.2f}",
                ]
            )
            self.events_handle.flush()

        if ev.category == "Meteor":
            clip_note = f" clip={os.path.basename(clip_path)}" if clip_path else ""
            if self.demo:
                row_id = self.test_log.write_event(
                    timestamp_utc=ev.start_utc,
                    duration_blocks=ev.duration_blocks,
                    peak_power_db=ev.peak_power_db,
                    delta_db=ev.margin_db,
                    floor_db=ev.floor_db,
                )
                self.console.log(
                    f"[DEMO TEST] {ev.event_id} -> {row_id} (meteor_test.csv) | "
                    f"dur={ev.duration_blocks} blk ({ev.duration_blocks * 64} ms) | "
                    f"net=+{ev.net_rise_db:.2f} dB (guard={ev.guard_max_rise_db:+.2f}, adj={ev.adj_max_rise_db:+.2f}) | "
                    f"19kHz pre/burst/post={ev.pilot_pre_db:.1f}/{ev.pilot_burst_db:.1f}/{ev.pilot_post_db:.1f} dB | "
                    f"core5k={ev.core5k_db:+.1f} drop={ev.post_drop_db:+.1f}"
                    f"{clip_note}"
                )
            else:
                if self.unreal_log is not None:
                    self.unreal_log.write_event(
                        timestamp_utc=ev.start_utc,
                        duration_blocks=ev.duration_blocks,
                        peak_power_db=ev.peak_power_db,
                        delta_db=ev.margin_db,
                        floor_db=ev.floor_db,
                    )
                icon = self.console.tag("☄️", "[METEOR]")
                self.console.log(
                    f"{icon} {ev.event_id} | dur={ev.duration_blocks} blk ({ev.duration_blocks * 64} ms) | "
                    f"net=+{ev.net_rise_db:.2f} dB (guard={ev.guard_max_rise_db:+.2f}, adj={ev.adj_max_rise_db:+.2f}) | "
                    f"19kHz pre/burst/post={ev.pilot_pre_db:.1f}/{ev.pilot_burst_db:.1f}/{ev.pilot_post_db:.1f} dB | "
                    f"core5k={ev.core5k_db:+.1f} drop={ev.post_drop_db:+.1f}"
                    f"{clip_note}"
                )
        elif ev.category == "StationOn":
            self.console.log(
                f"[STATION_ON] {ev.event_id} suppressed (continuous station 19kHz pre={ev.pilot_pre_db:.1f}, "
                f"burst={ev.pilot_burst_db:.1f} dB)"
            )
        else:
            self.console.log(
                f"[{ev.category.upper()}] {ev.event_id} | dur={ev.duration_blocks} blk | "
                f"consec={ev.max_consec_blocks} | net=+{ev.net_rise_db:.2f} dB"
            )

    def _write_diag(self, state: str, reason: str) -> None:
        if self.diag_writer is None or self.diag_handle is None:
            return
        blocks = max(1, self.detector.block_idx)
        avg_rail = self.detector.rail_sum / float(blocks)
        self.diag_writer.writerow(
            [
                self.session_utc,
                self.first_utc or self.session_utc,
                self.last_utc or utc_stamp(),
                f"{self.target_mhz:.3f}",
                f"{self.tune_mhz:.3f}",
                f"{self.gain_db:.1f}",
                f"{self.detector.threshold_db:.2f}",
                self.detector.block_idx,
                f"{self.detector.block_idx * 0.064:.1f}",
                f"{self.detector.floor_db:.2f}",
                f"{self.detector.target_max_rise_db:.2f}",
                f"{self.detector.net_max_rise_db:.2f}",
                f"{self.detector.guard_max_rise_db:.2f}",
                f"{self.detector.adj_max_rise_db:.2f}",
                self.detector.candidates,
                self.detector.too_short,
                self.detector.long_events,
                f"{avg_rail:.4f}",
                state,
                reason,
            ]
        )
        self.diag_handle.flush()

    def run(self) -> int:
        prev_sigint = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "_stop", True))
        exit_code = 0

        try:
            if self.test_once:
                ts = utc_stamp()
                row_id = self.test_log.write_event(
                    timestamp_utc=ts,
                    duration_blocks=5,
                    peak_power_db=-52.5,
                    delta_db=1.5,
                    floor_db=-55.0,
                )
                self.console.log(f"[TEST] Wrote synthetic marker {row_id} -> meteor_test.csv")
                return 0

            if self.unreal_log is not None:
                self.unreal_log.write_comment(
                    f"SESSION START | FM={self.target_mhz:.3f} MHz | tune={self.tune_mhz:.3f} MHz | "
                    f"bw=+-{self.bw_khz:.0f} kHz | gain={self.gain_db:.1f} dB | "
                    f"thresh={self.detector.threshold_db:.2f} dB | utc={self.session_utc}"
                )
            mode_label = "SYNTHETIC DEMO (writes meteor_test.csv only)" if self.demo else "Empty-FM Meteor Detector"
            self.console.log(
                f"=== {mode_label} | target={self.target_mhz:.3f} MHz | "
                f"tune={self.tune_mhz:.3f} MHz | bw=+-{self.bw_khz:.0f} kHz | "
                f"gain={self.gain_db:.1f} dB | thresh={self.detector.threshold_db:.2f} dB ==="
            )
            self.console.log(
                "Hotkeys: [+] / [-] adjust threshold +-0.1 dB | [M] test marker | [E] emoji | [Q] quit"
            )

            if self.demo:
                for raw in self._demo_blocks():
                    if self._handle_key(read_key()) or self._stop:
                        break
                    self._step_block(raw)
                self._write_diag("DemoComplete", "Synthetic FM burst written to meteor_test.csv")
                return 0

            max_restarts = 5
            stalls = 0
            reason = "NormalExit"
            while not self._stop:
                try:
                    proc = self._spawn_rtl()
                except FileNotFoundError as exc:
                    self.console.log(f"[ERR] {exc}")
                    reason = "MissingRtlSdr"
                    exit_code = 1
                    break
                self._proc = proc
                q_blocks: queue.Queue[Optional[tuple[bytes, str, int]]] = queue.Queue(maxsize=128)
                t = threading.Thread(
                    target=self._reader_thread,
                    args=(proc.stdout, q_blocks),
                    daemon=True,
                )
                t.start()

                stalled = False
                while not self._stop:
                    if self._handle_key(read_key()):
                        reason = "UserQuit"
                        break
                    try:
                        item = q_blocks.get(timeout=5.0)
                    except queue.Empty:
                        stalls += 1
                        discarded = self.detector.handle_discontinuity(self.clip_recorder)
                        self._was_calibrated = False
                        note = " (discarded pending event)" if discarded else ""
                        self.console.log(
                            f"[WARN] RTL-SDR stream stalled (#{stalls}); recalibrating{note}..."
                        )
                        if self.unreal_log is not None:
                            self.unreal_log.write_comment(
                                f"STREAM STALL | restart={stalls} | discarded_event={discarded} | utc={utc_stamp()}"
                            )
                        stalled = True
                        break
                    if item is None:
                        break
                    raw, capture_utc, dropped = item
                    if dropped > 0:
                        discarded = self.detector.handle_discontinuity(self.clip_recorder)
                        self._was_calibrated = False
                        note = " (discarded pending event)" if discarded else ""
                        self.console.log(
                            f"[WARN] Dropped {dropped} block(s) due to processing backlog; recalibrating{note}"
                        )
                        if self.unreal_log is not None:
                            self.unreal_log.write_comment(
                                f"DROPPED BLOCKS | count={dropped} | discarded_event={discarded} | utc={capture_utc}"
                            )
                    self._step_block(raw, timestamp_utc=capture_utc)

                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                t.join(timeout=2.0)

                if proc.stderr is not None:
                    err_txt = proc.stderr.read().decode("utf-8", errors="replace").strip() if not stalled else ""
                    if not self._stop and not stalled and err_txt:
                        self.console.log(f"[RTL] {err_txt.splitlines()[-1]}")
                    proc.stderr.close()
                if proc.stdout is not None:
                    proc.stdout.close()
                if self._stop:
                    break
                if not stalled:
                    stalls += 1
                    discarded = self.detector.handle_discontinuity(self.clip_recorder)
                    self._was_calibrated = False
                    note = " (discarded pending event)" if discarded else ""
                    reason = f"RtlExit({proc.returncode})"
                    self.console.log(
                        f"[WARN] RTL-SDR exited ({proc.returncode}); recalibrating{note}..."
                    )
                    if self.unreal_log is not None:
                        self.unreal_log.write_comment(
                            f"RECEIVER EXIT | code={proc.returncode} | restart={stalls} | "
                            f"discarded_event={discarded} | utc={utc_stamp()}"
                        )
                    if stalls < max_restarts:
                        time.sleep(1.5)
                if stalls >= max_restarts:
                    self.console.log("[ERR] Too many rtl_sdr restarts; exiting.")
                    reason = "TooManyRestarts"
                    exit_code = 1
                    break

            self._write_diag("SessionEnd", reason)
            return exit_code
        finally:
            if self.unreal_log is not None:
                self.unreal_log.write_comment(
                    f"SESSION END | blocks={self.detector.block_idx} | candidates={self.detector.candidates} | utc={utc_stamp()}"
                )
                self.unreal_log.close()
            self.test_log.close()
            if self.events_handle is not None:
                self.events_handle.close()
            if self.diag_handle is not None:
                self.diag_handle.close()
            self.console.close()
            signal.signal(signal.SIGINT, prev_sigint)

    def _step_block(self, raw: bytes, timestamp_utc: Optional[str] = None) -> None:
        metrics, ev, clip_path = self.detector.process_block(
            raw,
            timestamp_utc=timestamp_utc,
            clip_recorder=self.clip_recorder,
            event_counter_fn=self._next_event_id,
        )
        if not self.first_utc:
            self.first_utc = metrics.timestamp_utc
        self.last_utc = metrics.timestamp_utc

        if metrics.calibrated and not self._was_calibrated:
            self._was_calibrated = True
            if self.unreal_log is not None:
                self.unreal_log.write_comment(
                    f"CALIBRATION COMPLETE | floor={metrics.floor_db:.2f} dB | utc={metrics.timestamp_utc}"
                )
            self.console.log(
                f"[CAL] Complete after {CALIBRATION_BLOCKS} blk | "
                f"floor={metrics.floor_db:.2f} dB | thresh=+{self.detector.threshold_db:.2f} dB"
            )
        if metrics.recalibrating:
            self._was_calibrated = False
            if self.unreal_log is not None:
                self.unreal_log.write_comment(
                    f"RECALIBRATING | runaway event exceeded {MAX_TRACKING_BLOCKS} blk | utc={metrics.timestamp_utc}"
                )
            self.console.log("[CAL] Recalibrating after long tracking event...")

        if ev is not None:
            self._record_event(ev, clip_path)

        if self.detector.last_applied_threshold_db is not None:
            applied = self.detector.last_applied_threshold_db
            self.detector.last_applied_threshold_db = None
            self.console.log(f"[KEY] Applied queued threshold: {applied:.2f} dB")

        if metrics.calibrated and (metrics.block_idx % REPORT_BLOCKS == 0):
            self.console.log(
                f"[STATUS] blk={metrics.block_idx} ({metrics.block_idx * 0.064 / 60.0:.1f} min) | "
                f"floor={metrics.floor_db:.2f} dB | net={metrics.net_rise_db:+.2f} dB | "
                f"guard={metrics.guard_rise_db:+.2f} dB | adj={metrics.adj_rise_db:+.2f} dB | "
                f"cand={self.detector.candidates} short={self.detector.too_short} long={self.detector.long_events} | "
                f"rail={metrics.rail_pct:.3f}%"
            )


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Empty-FM 1.024 MS/s Welch PSD meteor scatter detector"
    )
    p.add_argument("--target-mhz", type=float, default=DEFAULT_TARGET_MHZ)
    p.add_argument("--tune-mhz", type=float, default=None)
    p.add_argument("--gain-db", type=float, default=DEFAULT_GAIN_DB)
    p.add_argument("--threshold-db", type=float, default=DEFAULT_THRESHOLD_DB)
    p.add_argument("--bw-khz", type=float, default=TARGET_HALF_BW_HZ / 1000.0)
    p.add_argument("--data-dir", type=str, default=DEFAULT_DATA_DIR)
    p.add_argument("--rtl-sdr-exe", type=str, default=RTL_SDR_EXE)
    p.add_argument("--no-save-iq", action="store_true")
    p.add_argument("--no-emoji", action="store_true")
    p.add_argument("--demo", action="store_true")
    p.add_argument("--test-once", action="store_true")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    session = LiveFMSession(
        target_mhz=args.target_mhz,
        tune_mhz=args.tune_mhz,
        gain_db=args.gain_db,
        threshold_db=args.threshold_db,
        data_dir=args.data_dir,
        rtl_sdr_exe=args.rtl_sdr_exe,
        save_iq=not args.no_save_iq,
        use_emoji=not args.no_emoji,
        demo=args.demo,
        test_once=args.test_once,
        bw_khz=args.bw_khz,
    )
    return session.run()


if __name__ == "__main__":
    raise SystemExit(main())
