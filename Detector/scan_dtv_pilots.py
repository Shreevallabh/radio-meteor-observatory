"""Automated pre-flight RF survey across Low-VHF ATSC 1.0 channels (2-6).

Captures short 1.024 MS/s blocks via rtl_sdr.exe, channelizes to 4 kS/s around
each nominal pilot carrier, checks for ADC saturation and local/indoor spurs,
and recommends the cleanest channel for overnight meteor-scatter monitoring.
"""

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from meteor_detector_fft import (
    ATSC_CHANNELS,
    BLOCK_SIZE_BB,
    BLOCK_SIZE_IN,
    FFTMeteorDetector,
    SAMPLE_RATE_BB,
    SAMPLE_RATE_IN,
    TwoStageChannelizer,
)

# Locate rtl_sdr on PATH by default. Set RTL_SDR_EXE or pass --rtl-sdr-exe to override.
RECORDER = Path(os.environ.get("RTL_SDR_EXE") or shutil.which("rtl_sdr") or "rtl_sdr")

# Default scan output folder matches Unreal Engine's Content/Data directory.
# Set METEOR_DATA_DIR or pass --out-root to store scans elsewhere.
DEFAULT_SCAN_ROOT = Path(
    os.environ.get("METEOR_DATA_DIR")
    or (Path(__file__).resolve().parent.parent / "Content" / "Data")
)
# Example weights prioritizing East/SE illuminators for a Rochester, NY N-S dipole.
PRIORITY_WEIGHT = {5: 3.0, 6: 2.5, 3: 2.0, 4: 0.5, 2: 0.5}


def analyze_cu8_channel(cu8_path, ch_num, np_mod, sig_mod):
    """Channelize a raw 1.024 MS/s cu8 capture and return quality & PSD metrics."""
    info = ATSC_CHANNELS[ch_num]
    offset_hz = info["pilot_hz"] - info["tune_hz"]
    channelizer = TwoStageChannelizer(offset_hz, np_mod=np_mod, sig_mod=sig_mod)

    raw_bytes = cu8_path.read_bytes()
    block_bytes = 2 * BLOCK_SIZE_IN
    n_blocks = len(raw_bytes) // block_bytes
    total_rails = 0
    bb_blocks = []
    for k in range(n_blocks):
        chunk = raw_bytes[k * block_bytes:(k + 1) * block_bytes]
        bb, rails = channelizer.process_bytes(chunk)
        total_rails += rails
        bb_blocks.append(bb)

    rail_pct = 100.0 * total_rails / max(1, len(raw_bytes))

    # Drop first ~1.024 s (16 blocks) to avoid startup tuner/filter transient.
    drop_blocks = min(16, max(0, len(bb_blocks) - 4))
    steady_blocks = bb_blocks[drop_blocks:]
    bb_stream = np_mod.concatenate(steady_blocks).astype(np_mod.complex64, copy=False)

    freqs = np_mod.fft.fftshift(np_mod.fft.fftfreq(BLOCK_SIZE_BB, 1.0 / SAMPLE_RATE_BB))
    win = np_mod.hanning(BLOCK_SIZE_BB).astype(np_mod.float32)
    win_norm = float(np_mod.sum(win.astype(np_mod.float64) ** 2)) * BLOCK_SIZE_BB

    pilot_mask = np_mod.abs(freqs) <= 400.0
    ctrl_mask = (freqs >= -1350.0) & (freqs <= -550.0)
    ref_mask = (freqs >= 550.0) & (freqs <= 1350.0)
    full_mask = np_mod.abs(freqs) <= 1400.0

    frame_psds = []
    frame_ref_dbs = []
    ref_factor = FFTMeteorDetector._exp_trim_factor((int(np_mod.sum(ref_mask)) - 5) / int(np_mod.sum(ref_mask)))
    for bb in steady_blocks:
        spec = np_mod.fft.fftshift(np_mod.fft.fft(bb * win))
        psd = (spec.real.astype(np_mod.float64) ** 2 + spec.imag.astype(np_mod.float64) ** 2) / win_norm
        frame_psds.append(psd)
        ref_sorted = np_mod.sort(psd[ref_mask])
        ref_trim = ref_sorted[:-5] if len(ref_sorted) > 10 else ref_sorted
        frame_ref_dbs.append(10.0 * math.log10(float(np_mod.mean(ref_trim)) / ref_factor + 1e-18))

    psd_stack = np_mod.asarray(frame_psds)
    mean_psd = np_mod.mean(psd_stack, axis=0)
    ref_sorted = np_mod.sort(mean_psd[ref_mask])
    ref_trim = ref_sorted[:-5] if len(ref_sorted) > 10 else ref_sorted
    ref_noise_db = 10.0 * math.log10(float(np_mod.mean(ref_trim)) + 1e-18)

    mean_psd_db = 10.0 * np_mod.log10(mean_psd + 1e-18)
    pilot_rel = mean_psd_db[pilot_mask] - ref_noise_db
    pilot_steady_peak_db = float(np_mod.max(pilot_rel))
    pilot_peak_hz = float(freqs[pilot_mask][int(np_mod.argmax(pilot_rel))])
    spurs_gt6db = int(np_mod.sum((mean_psd_db[full_mask] - ref_noise_db) > 6.0))

    # Per-frame transient peak SNR normalized by each bin's steady average and frame ref
    eff_floor = np_mod.maximum(mean_psd_db, ref_noise_db)
    max_frame_pilot = -math.inf
    max_frame_ctrl = -math.inf
    for idx, psd in enumerate(psd_stack):
        pdb = 10.0 * np_mod.log10(psd + 1e-18)
        frame_floor = np_mod.maximum(eff_floor, frame_ref_dbs[idx])
        max_frame_pilot = max(max_frame_pilot, float(np_mod.max(pdb[pilot_mask] - frame_floor[pilot_mask])))
        max_frame_ctrl = max(max_frame_ctrl, float(np_mod.max(pdb[ctrl_mask] - frame_floor[ctrl_mask])))

    return {
        "channel": ch_num,
        "label": info["label"],
        "tune_hz": info["tune_hz"],
        "pilot_hz": info["pilot_hz"],
        "bytes": len(raw_bytes),
        "blocks": n_blocks,
        "rail_percent": round(rail_pct, 6),
        "ref_noise_db": round(ref_noise_db, 3),
        "pilot_steady_peak_db": round(pilot_steady_peak_db, 3),
        "pilot_peak_hz": round(pilot_peak_hz, 2),
        "spurs_gt6db": spurs_gt6db,
        "max_frame_snr_pilot_db": round(max_frame_pilot, 3),
        "max_frame_snr_ctrl_db": round(max_frame_ctrl, 3),
        "bb_stream": bb_stream,
    }


def score_channel(entry):
    """Rank cleanest distant-illuminator channel: zero rails, quiet pilot, low spurs."""
    score = PRIORITY_WEIGHT.get(entry["channel"], 0.0)
    if entry["rail_percent"] > 0.0:
        score -= 50.0 + 10.0 * entry["rail_percent"]
    if entry["pilot_steady_peak_db"] > 6.0:
        score -= 20.0 + (entry["pilot_steady_peak_db"] - 6.0)
    elif entry["pilot_steady_peak_db"] > 3.5:
        score -= 3.0 * (entry["pilot_steady_peak_db"] - 3.5)
    score -= 1.5 * entry["spurs_gt6db"]
    return score


def run_scan(args):
    recorder = Path(args.rtl_sdr_exe)
    if not args.preview:
        if not recorder.is_file() and shutil.which(str(recorder)) is None:
            raise FileNotFoundError(
                f"rtl_sdr executable not found: {recorder}. "
                "Add rtl_sdr to PATH, set RTL_SDR_EXE, or pass --rtl-sdr-exe."
            )
        args.out_root.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(args.out_root).free < 250_000_000:
            raise OSError("Free at least 250 MB on the output drive before scanning.")

    stamp = datetime.now().strftime("DTV_Pilot_Scan_%Y-%m-%d_%H%M%S")
    scan_dir = args.out_root / stamp
    if args.preview:
        print("Preview mode only. No files created and no receiver opened.")
    else:
        scan_dir.mkdir(parents=True, exist_ok=False)
        print(f"Scan folder: {scan_dir}", flush=True)

    def log_line(msg):
        print(msg, flush=True)
        if not args.preview:
            with (scan_dir / "scan.log").open("a", encoding="utf-8") as logf:
                ts = datetime.now().astimezone().isoformat(timespec="milliseconds")
                logf.write(f"{ts}  {msg}\n")

    pairs = args.seconds * SAMPLE_RATE_IN
    expected_bytes = 2 * pairs
    results = []

    if not args.preview:
        import numpy as np_mod
        from scipy import signal as sig_mod
    else:
        np_mod = sig_mod = None

    log_line(
        f"Pre-flight ATSC scan | channels={args.channels} | {args.seconds}s/ch | "
        f"rate={SAMPLE_RATE_IN} S/s | gain={args.gain_db:g} dB"
    )

    recorder = Path(args.rtl_sdr_exe)
    for idx, ch_num in enumerate(args.channels):
        info = ATSC_CHANNELS[ch_num]
        cu8_path = scan_dir / f"Ch{ch_num}_{info['tune_hz']}_{SAMPLE_RATE_IN}Sps.cu8"
        cmd = [
            str(recorder),
            "-f", str(info["tune_hz"]),
            "-s", str(SAMPLE_RATE_IN),
            "-g", str(args.gain_db),
            "-n", str(pairs),
            str(cu8_path),
        ]
        log_line(f"[Ch {ch_num}] {info['label']} | {subprocess.list2cmdline(cmd)}")
        if args.preview:
            continue

        run_cwd = recorder.parent if (recorder.is_absolute() or recorder.parent != Path(".")) else None
        run = subprocess.run(
            cmd, cwd=run_cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=args.seconds + 60, check=False,
        )
        if run.stdout.strip():
            log_line(run.stdout.strip())
        actual_size = cu8_path.stat().st_size if cu8_path.exists() else 0
        if run.returncode != 0 or actual_size != expected_bytes:
            raise RuntimeError(
                f"Capture failed on Ch {ch_num}: exit={run.returncode}, bytes={actual_size}/{expected_bytes}"
            )

        metrics = analyze_cu8_channel(cu8_path, ch_num, np_mod, sig_mod)
        bb_stream = metrics.pop("bb_stream")
        cf32_path = scan_dir / f"Ch{ch_num}_4000Sps.cf32"
        bb_stream.tofile(cf32_path)
        if not args.keep_raw:
            cu8_path.unlink()

        results.append(metrics)
        if idx < len(args.channels) - 1:
            time.sleep(1.5)

    if args.preview:
        return 0

    ranked = sorted(results, key=score_channel, reverse=True)
    summary_payload = {
        "created_local": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample_rate_in": SAMPLE_RATE_IN,
        "sample_rate_bb": SAMPLE_RATE_BB,
        "seconds_per_channel": args.seconds,
        "gain_db": args.gain_db,
        "recommended_channel": ranked[0]["channel"],
        "channels_ranked": ranked,
    }
    (scan_dir / "scan_summary.json").write_text(
        json.dumps(summary_payload, indent=2), encoding="utf-8"
    )

    print("\n=== LOW-VHF ATSC PILOT SCAN SUMMARY (RANKED) ===", flush=True)
    header = (
        f"{'Rank':>4}  {'Ch':>2}  {'Rails%':>7}  {'RefdB':>7}  "
        f"{'SteadyPk':>8}  {'@Hz':>7}  {'Spurs>6dB':>9}  {'MaxP/MaxC':>11}  Channel"
    )
    print(header, flush=True)
    for rank, r in enumerate(ranked, start=1):
        print(
            f"{rank:4d}  {r['channel']:2d}  {r['rail_percent']:7.4f}  {r['ref_noise_db']:7.2f}  "
            f"{r['pilot_steady_peak_db']:+8.2f}  {r['pilot_peak_hz']:+7.1f}  "
            f"{r['spurs_gt6db']:9d}  {r['max_frame_snr_pilot_db']:+5.1f}/{r['max_frame_snr_ctrl_db']:+5.1f}  "
            f"{r['label']}",
            flush=True,
        )

    best = ranked[0]
    if any(r["rail_percent"] > 0.0 for r in ranked):
        print("\nWARNING: ADC rail saturation detected! Re-run scan with lower gain (e.g. --gain-db 28).", flush=True)
    if best["pilot_steady_peak_db"] > 6.0:
        print("\nNOTE: Even the top channel shows a strong steady carrier (> +6 dB) on the pilot.", flush=True)

    detector_dir = Path(__file__).resolve().parent
    print("\nRecommended overnight launcher command:", flush=True)
    print(f'  "{detector_dir / "run_dtv_detector.cmd"}" {best["channel"]} {args.gain_db:g}', flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channels", type=int, nargs="+", default=[2, 3, 4, 5, 6],
                        choices=sorted(ATSC_CHANNELS), help="ATSC channels to scan (default: 2 3 4 5 6)")
    parser.add_argument("--seconds", type=int, default=15, help="capture duration per channel in seconds (default: 15)")
    parser.add_argument("--gain-db", type=float, default=38.0, help="tuner gain in dB (default: 38.0)")
    parser.add_argument("--out-root", type=Path, default=DEFAULT_SCAN_ROOT, help="parent directory for scan folder")
    parser.add_argument("--rtl-sdr-exe", type=Path, default=RECORDER, help="path to rtl_sdr executable (default: RTL_SDR_EXE env var or PATH)")
    parser.add_argument("--keep-raw", action="store_true", help="keep full 1.024 MS/s .cu8 files after channelizing")
    parser.add_argument("--preview", action="store_true", help="print commands without touching SDR or disk")
    args = parser.parse_args()

    if args.seconds < 3:
        parser.error("--seconds must be >= 3")
    if not math.isfinite(args.gain_db):
        parser.error("--gain-db must be finite")

    try:
        return run_scan(args)
    except (OSError, RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        print(f"Scan stopped: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
