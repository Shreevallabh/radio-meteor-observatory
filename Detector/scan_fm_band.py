"""Survey all 100 US FM broadcast channels (88.1-107.9 MHz) in ~50 seconds.

Captures 10 overlapping 2.048 MS/s chunks (89.0..107.0 MHz, 5 s each by default),
measures 1 kHz-binned power (+-60 kHz), 19 kHz stereo pilot SNR at 256 kS/s,
adjacent-channel (+-200 / +-400 kHz) occupancy, and ranks the Top 15 quietest
empty FM channels for meteor-scatter monitoring.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
import subprocess
import sys
import tempfile
from typing import Any, Optional

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.signal import firwin

from meteor_detector_fm import (
    DEFAULT_DATA_DIR,
    RTL_SDR_EXE,
    cu8_bytes_to_c64,
    measure_19k_pilot_snr,
    to_cu8_bytes,
)


SCAN_CENTERS_MHZ = [89.0, 91.0, 93.0, 95.0, 97.0, 99.0, 101.0, 103.0, 105.0, 107.0]
ODD_OFFSETS_HZ = list(range(-900_000, 900_001, 200_000))
SCAN_SAMPLE_RATE = 2_048_000
SCAN_DECIM = 8                     # 2.048 MS/s -> 256 kS/s for 19 kHz pilot test
SCAN_NFFT = 2048                   # 1.000 kHz bins
SCAN_FIR_TAPS = 64
SCAN_FIR_CUTOFF_HZ = 75_000.0
SKIP_SECONDS = 0.5
PILOT_SECONDS = 3.5
CH_HALF_BW_HZ = 60_000.0
DEFAULT_GAIN_DB = 22.0
DEFAULT_SECONDS = 5.0


_FIR_2M_TO_256K = firwin(
    SCAN_FIR_TAPS,
    cutoff=SCAN_FIR_CUTOFF_HZ,
    fs=float(SCAN_SAMPLE_RATE),
    window=("kaiser", 8.0),
).astype(np.float32)
_H_REV_C64 = _FIR_2M_TO_256K[::-1].astype(np.complex64)


def analyze_chunk_cu8(
    raw_bytes: bytes | bytearray,
    center_mhz: float,
    skip_seconds: float = SKIP_SECONDS,
    pilot_seconds: float = PILOT_SECONDS,
) -> tuple[float, list[dict[str, Any]]]:
    """Measure channel power and 19 kHz pilot SNR for the 10 odd FM channels in a chunk."""
    skip_samples = int(round(skip_seconds * SCAN_SAMPLE_RATE))
    total_samples = len(raw_bytes) // 2
    if total_samples <= skip_samples + SCAN_NFFT:
        raise ValueError(
            f"Chunk for {center_mhz:.1f} MHz too short ({total_samples} samples)"
        )

    z_full, rail_pct = cu8_bytes_to_c64(raw_bytes)
    z = z_full[skip_samples:]

    # 1) 2048-pt Welch PSD (1.0 kHz bins) over all post-skip frames
    n_frames = z.size // SCAN_NFFT
    z_frames = z[: n_frames * SCAN_NFFT].reshape(n_frames, SCAN_NFFT)
    win = np.hanning(SCAN_NFFT).astype(np.float32)
    psd_norm = float(np.sum(win ** 2) * SCAN_NFFT)
    spec = np.fft.fftshift(np.fft.fft(z_frames * win, axis=1), axes=1)
    psd = np.mean(
        spec.real.astype(np.float64) ** 2 + spec.imag.astype(np.float64) ** 2,
        axis=0,
    ) / psd_norm
    freqs = np.fft.fftshift(np.fft.fftfreq(SCAN_NFFT, d=1.0 / float(SCAN_SAMPLE_RATE)))

    # 2) Slice up to pilot_seconds for 256 kS/s FM-discriminator 19 kHz pilot measurement
    pilot_n = min(z.size, int(round(pilot_seconds * SCAN_SAMPLE_RATE)))
    # Align length for sliding window + decimation
    pilot_n = (pilot_n // SCAN_DECIM) * SCAN_DECIM
    z_p = z[:pilot_n]
    t_idx = np.arange(z_p.size, dtype=np.float64)

    results: list[dict[str, Any]] = []
    for off_hz in ODD_OFFSETS_HZ:
        freq_mhz = round(center_mhz + off_hz / 1e6, 1)
        ch_mask = np.abs(freqs - float(off_hz)) <= CH_HALF_BW_HZ
        ch_pwr_db = 10.0 * math.log10(max(float(np.mean(psd[ch_mask])), 1e-18))

        if z_p.size >= SCAN_FIR_TAPS + 4096 * SCAN_DECIM:
            phases = (-2.0 * math.pi * float(off_hz) / float(SCAN_SAMPLE_RATE)) * t_idx
            mixer = (np.cos(phases) + 1j * np.sin(phases)).astype(np.complex64)
            shifted = z_p * mixer
            windows = sliding_window_view(shifted, SCAN_FIR_TAPS)[
                SCAN_DECIM - 1 :: SCAN_DECIM
            ]
            z_256k = np.ascontiguousarray(windows @ _H_REV_C64, dtype=np.complex64)
            pilot_db = measure_19k_pilot_snr(z_256k)
        else:
            pilot_db = 0.0

        results.append(
            {
                "freq_mhz": freq_mhz,
                "chunk_center_mhz": round(center_mhz, 1),
                "offset_khz": int(round(off_hz / 1000.0)),
                "ch_pwr_db": ch_pwr_db,
                "pilot_19k_db": pilot_db,
                "rail_pct": rail_pct,
            }
        )

    return rail_pct, results


def rank_fm_channels(all_channels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate +-200/+-400 kHz neighbor powers and sort quietest empty FM candidates."""
    # Exclude PLL-unlocked chunks from neighbor lookups so invalid captures
    # cannot contaminate adjacent-channel metrics on valid channels.
    by_freq = {
        round(ch["freq_mhz"], 1): ch
        for ch in all_channels
        if not ch.get("pll_unlocked", False)
    }
    ranked: list[dict[str, Any]] = []

    for ch in all_channels:
        f = round(ch["freq_mhz"], 1)
        n200 = [
            by_freq[k]["ch_pwr_db"]
            for k in (round(f - 0.2, 1), round(f + 0.2, 1))
            if k in by_freq
        ]
        n400 = [
            by_freq[k]["ch_pwr_db"]
            for k in (round(f - 0.4, 1), round(f + 0.4, 1))
            if k in by_freq
        ]
        adj200_max = max(n200) if n200 else -120.0
        adj400_max = max(n400) if n400 else -120.0
        margin_below_adj200 = adj200_max - ch["ch_pwr_db"]

        # Empty-channel score (lower = cleaner & safer from adjacent overload)
        pilot_penalty = max(0.0, ch["pilot_19k_db"] - 5.0) * 1.5
        score = ch["ch_pwr_db"] + 0.35 * adj200_max + 0.15 * adj400_max + pilot_penalty

        item = dict(ch)
        item["adj200_max_db"] = adj200_max
        item["adj400_max_db"] = adj400_max
        item["margin_below_adj200_db"] = margin_below_adj200
        item["score"] = score
        item["tune_mhz"] = round(f - 0.1, 3)
        ranked.append(item)

    ranked.sort(
        key=lambda r: (
            bool(r.get("pll_unlocked", False)),
            r["pilot_19k_db"] >= 8.0,
            r["score"],
        )
    )
    for i, item in enumerate(ranked, start=1):
        item["rank"] = i
    return ranked


def _synthetic_preview_chunks(seconds: float = DEFAULT_SECONDS) -> dict[float, bytes]:
    """Generate realistic synthetic 2.048 MS/s chunks for --preview verification."""
    rng = np.random.default_rng(100)
    n_samples = int(round(seconds * SCAN_SAMPLE_RATE))
    t = np.arange(n_samples, dtype=np.float64) / float(SCAN_SAMPLE_RATE)

    # Known local FM stations (MHz -> relative amplitude)
    stations = {
        89.7: 0.22,   # WITR
        90.1: 0.08,   # WGMC
        90.5: 0.42,   # WBER (strongest)
        91.5: 0.28,   # WXXO
        95.1: 0.24,
        98.9: 0.30,
        101.3: 0.26,
        106.7: 0.18,
    }

    chunks: dict[float, bytes] = {}
    pilot_mod = 0.35 * np.sin(2.0 * np.pi * 19_000.0 * t)
    for c_mhz in SCAN_CENTERS_MHZ:
        sig = (
            rng.normal(0.0, 0.015, n_samples)
            + 1j * rng.normal(0.0, 0.015, n_samples)
        ).astype(np.complex64)
        for st_mhz, amp in stations.items():
            off_hz = (st_mhz - c_mhz) * 1e6
            if abs(off_hz) <= 950_000.0:
                sig += (
                    amp * np.exp(1j * (2.0 * np.pi * off_hz * t + pilot_mod))
                ).astype(np.complex64)
        chunks[c_mhz] = to_cu8_bytes(sig)
    return chunks


def _capture_chunk_rtl(
    out_path: str,
    center_mhz: float,
    gain_db: float,
    seconds: float,
    rtl_sdr_exe: str = RTL_SDR_EXE,
) -> tuple[bytes, bool]:
    n_samples = int(round(seconds * SCAN_SAMPLE_RATE))
    center_hz = int(round(center_mhz * 1_000_000))
    cmd = [
        rtl_sdr_exe,
        "-f",
        str(center_hz),
        "-s",
        str(SCAN_SAMPLE_RATE),
        "-g",
        f"{gain_db:.1f}",
        "-n",
        str(n_samples),
        out_path,
    ]
    try:
        res = subprocess.run(cmd, check=False, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"Could not find '{rtl_sdr_exe}'. Add rtl_sdr to PATH, "
            "set RTL_SDR_EXE (e.g. C:\\path\\to\\rtl-sdr\\rtl_sdr.exe), "
            "or pass --rtl-sdr-exe."
        ) from exc
    stderr_txt = res.stderr or ""
    if stderr_txt.strip():
        print(stderr_txt.rstrip(), flush=True)
    pll_unlocked = "pll not locked" in stderr_txt.lower()
    if res.returncode != 0 or not os.path.exists(out_path):
        raise RuntimeError(
            f"rtl_sdr failed on {center_mhz:.1f} MHz (code={res.returncode})"
        )
    with open(out_path, "rb") as f:
        return f.read(), pll_unlocked


def format_top_table(ranked: list[dict[str, Any]], top_n: int = 15) -> str:
    locked = [r for r in ranked if not r.get("pll_unlocked", False)]
    excluded_chunks = sorted(
        {
            r["chunk_center_mhz"]
            for r in ranked
            if r.get("pll_unlocked", False) and "chunk_center_mhz" in r
        }
    )
    if not locked:
        lines = [
            "=== FM BAND EMPTY-CHANNEL SURVEY ===",
            "No valid recommendation: R82XX PLL failed to lock on all scanned chunks.",
        ]
        if excluded_chunks:
            chunks_str = ", ".join(f"{c:.1f} MHz" for c in excluded_chunks)
            lines.append(f"(Excluded PLL-unlocked chunk(s): {chunks_str})")
        return "\n".join(lines)

    lines = [
        "=== FM BAND EMPTY-CHANNEL SURVEY (TOP 15) ===",
        "Rank  MHz    ChPwr_dB  Adj200_dB  Adj400_dB  19kPilot_dB  Rail%   TuneMHz",
    ]
    for r in locked[:top_n]:
        lines.append(
            f"{r['rank']:>4d}  {r['freq_mhz']:5.1f}  {r['ch_pwr_db']:>8.2f}  "
            f"{r['adj200_max_db']:>9.2f}  {r['adj400_max_db']:>9.2f}  "
            f"{r['pilot_19k_db']:>11.2f}  {r['rail_pct']:>5.2f}  {r['tune_mhz']:>7.2f}"
        )
    if excluded_chunks:
        chunks_str = ", ".join(f"{c:.1f} MHz" for c in excluded_chunks)
        lines.append(
            f"(Excluded PLL-unlocked chunk(s): {chunks_str})"
        )
    return "\n".join(lines)


def run_scan(
    out_root: str = DEFAULT_DATA_DIR,
    gain_db: float = DEFAULT_GAIN_DB,
    seconds: float = DEFAULT_SECONDS,
    keep_raw: bool = False,
    preview: bool = False,
    rtl_sdr_exe: str = RTL_SDR_EXE,
) -> dict[str, Any]:
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    tmp_ctx: Optional[tempfile.TemporaryDirectory[str]] = None
    if preview:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="fm_scan_preview_")
        scan_dir = tmp_ctx.name
    else:
        scan_dir = os.path.join(out_root, f"FM_Band_Scan_{stamp}")
        os.makedirs(scan_dir, exist_ok=True)

    log_lines: list[str] = []

    def _log(msg: str) -> None:
        print(msg, flush=True)
        log_lines.append(msg)

    try:
        mode = "PREVIEW (synthetic)" if preview else "LIVE RTL-SDR"
        _log(
            f"FM 100-Channel Survey [{mode}] | chunks={len(SCAN_CENTERS_MHZ)} | "
            f"{seconds:.1f}s/chunk | rate={SCAN_SAMPLE_RATE} S/s | gain={gain_db:.1f} dB"
        )
        preview_chunks = _synthetic_preview_chunks(seconds) if preview else None

        all_channels: list[dict[str, Any]] = []
        chunk_rails: list[dict[str, Any]] = []

        for idx, c_mhz in enumerate(SCAN_CENTERS_MHZ, start=1):
            raw_path = os.path.join(scan_dir, f"FM_{c_mhz:.1f}MHz.cu8")
            _log(f"[{idx}/{len(SCAN_CENTERS_MHZ)}] Scanning {c_mhz - 1.0:.1f}-{c_mhz + 1.0:.1f} MHz (center {c_mhz:.1f} MHz)...")
            if preview_chunks is not None:
                raw_bytes = preview_chunks[c_mhz]
                pll_unlocked = False
            else:
                raw_bytes, pll_unlocked = _capture_chunk_rtl(
                    raw_path, c_mhz, gain_db, seconds, rtl_sdr_exe=rtl_sdr_exe
                )
                if pll_unlocked:
                    _log(
                        f"[WARN] R82XX PLL not locked on {c_mhz:.1f} MHz — "
                        "excluding chunk from Top 15 ranking."
                    )

            rail_pct, ch_list = analyze_chunk_cu8(raw_bytes, c_mhz)
            for item in ch_list:
                item["pll_unlocked"] = pll_unlocked
            all_channels.extend(ch_list)
            chunk_rails.append(
                {
                    "center_mhz": c_mhz,
                    "rail_pct": rail_pct,
                    "pll_unlocked": pll_unlocked,
                }
            )

            if not keep_raw and not preview and os.path.exists(raw_path):
                try:
                    os.remove(raw_path)
                except OSError:
                    pass

        ranked = rank_fm_channels(all_channels)
        table = format_top_table(ranked, top_n=15)
        _log("")
        _log(table)

        max_rail = max(c["rail_pct"] for c in chunk_rails)
        if max_rail > 0.01:
            _log(
                f"\nWARNING: ADC rail saturation detected ({max_rail:.3f}%). "
                f"Re-run scan with lower gain (e.g. --gain-db {max(8, int(gain_db) - 6)})."
            )

        locked_ranked = [r for r in ranked if not r.get("pll_unlocked", False)]
        if locked_ranked:
            best = locked_ranked[0]
            recommended_mhz: Optional[float] = best["freq_mhz"]
            _log(
                f"\nRecommended detector target: {best['freq_mhz']:.1f} MHz "
                f"(tune {best['tune_mhz']:.2f} MHz, 19kHz pilot {best['pilot_19k_db']:.1f} dB, "
                f"adj200 {best['adj200_max_db']:.1f} dB)"
            )
            _log(
                f'  Detector\\run_fm_detector.cmd '
                f"{best['freq_mhz']:.1f} 36 1.0"
            )
        else:
            recommended_mhz = None
            _log(
                "\n[WARN] No reliable FM channel recommendation: "
                "all scanned chunks reported R82XX PLL unlock."
            )

        summary = {
            "mode": mode,
            "timestamp": stamp,
            "gain_db": gain_db,
            "seconds_per_chunk": seconds,
            "sample_rate": SCAN_SAMPLE_RATE,
            "recommended_mhz": recommended_mhz,
            "chunk_rails": chunk_rails,
            "ranked_channels": ranked,
        }

        if not preview:
            with open(os.path.join(scan_dir, "scan_fm_summary.json"), "w", encoding="utf-8") as f:
                json.dump(summary, f, indent=2)
            with open(os.path.join(scan_dir, "scan.log"), "w", encoding="utf-8") as f:
                f.write("\n".join(log_lines) + "\n")
            _log(f"\nSaved summary: {os.path.join(scan_dir, 'scan_fm_summary.json')}")

        return summary
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Survey all 100 FM channels (88.1-107.9 MHz) for quietest empty scatter channels"
    )
    p.add_argument("--out-root", type=str, default=DEFAULT_DATA_DIR)
    p.add_argument("--rtl-sdr-exe", type=str, default=RTL_SDR_EXE)
    p.add_argument("--gain-db", type=float, default=DEFAULT_GAIN_DB)
    p.add_argument("--seconds", type=float, default=DEFAULT_SECONDS)
    p.add_argument("--keep-raw", action="store_true")
    p.add_argument("--preview", action="store_true")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    run_scan(
        out_root=args.out_root,
        gain_db=args.gain_db,
        seconds=args.seconds,
        keep_raw=args.keep_raw,
        preview=args.preview,
        rtl_sdr_exe=args.rtl_sdr_exe,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
