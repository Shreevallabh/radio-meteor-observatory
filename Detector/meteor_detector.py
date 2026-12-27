"""Read RTL-SDR unsigned 8-bit I/Q pairs and send event summaries to Unreal.

Run with --demo for interactive test events or --test-once for a single marker.
The two test modes need neither an SDR nor NumPy.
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
from statistics import median
import sys
from threading import Thread
import time


SAMPLE_RATE = 240_000
BLOCK_SIZE = 16_384  # Complex samples, two bytes per sample.
CALIBRATION_BLOCKS = 100
ALPHA = 0.005
QUIET_BLOCKS = 30
MIN_BLOCKS = 2
MAX_BLOCKS = 45
PERCENTILE = 95
BLOCK_SECONDS = BLOCK_SIZE / SAMPLE_RATE
REPORT_BLOCKS = math.ceil(60 / BLOCK_SECONDS)
MAX_TRACKING_BLOCKS = math.ceil(10 / BLOCK_SECONDS)
CLIP_PAD = 15  # Keep a second of context on either side of a candidate.
CLIP_LIMIT = 250  # Bound disk use even on a noisy channel.
HEADER = ["RowName", "Timestamp", "Duration_Blocks", "PeakPower_dB", "Delta_dB", "NoiseFloor_dB"]


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Event:
    timestamp: str
    blocks: int
    peak_db: float
    margin_db: float
    floor_db: float


class Detector:
    """Compare each block with a slowly updated estimate of background power."""

    def __init__(self, threshold_db):
        self.threshold_db = threshold_db
        self.floor_db = None
        self.calibration = []
        self.start = None
        self.block = 0
        self.too_short = self.too_long = self.candidates = 0
        self.recalibrations = 0

    def reset_baseline(self):
        self.recalibrations += 1
        self.start = self.floor_db = None
        self.calibration.clear()

    @property
    def rejected(self):
        return self.too_short + self.too_long

    @property
    def state(self):
        if self.floor_db is None:
            return "Calibrating"
        if self.start is None:
            return "Listening"
        if self.last_high - self.start + 1 > MAX_BLOCKS:
            return "Too long"
        return "Tracking"

    def process(self, power_db, timestamp):
        self.block += 1
        if self.floor_db is None:
            self.calibration.append(power_db)
            if len(self.calibration) == CALIBRATION_BLOCKS:
                # A few short bursts during startup should not dominate the floor.
                self.floor_db = median(self.calibration)
            return None

        threshold = self.floor_db + self.threshold_db
        if power_db > threshold:
            if self.start is None:
                self.start = self.block
                self.timestamp = timestamp
                self.peak_db = power_db
            self.peak_db = max(self.peak_db, power_db)
            self.last_high = self.block
        elif self.start is None:
            # Freeze the baseline during an event, including brief gaps.
            self.floor_db += ALPHA * (power_db - self.floor_db)
            return None

        # A persistent change in background can otherwise freeze the floor all night.
        # This span is already far outside the acceptance range, even allowing for gaps.
        if self.block - self.start + 1 >= MAX_TRACKING_BLOCKS:
            self.too_long += 1
            self.reset_baseline()
            return None

        if self.block - self.last_high < QUIET_BLOCKS:
            return None

        # Count both endpoint blocks. Exclude the trailing quiet window.
        duration = self.last_high - self.start + 1
        self.start = None
        if duration < MIN_BLOCKS:
            self.too_short += 1
            return None
        if duration > MAX_BLOCKS:
            self.too_long += 1
            return None
        self.candidates += 1
        return Event(self.timestamp, duration, self.peak_db, self.peak_db - threshold, self.floor_db)


def _parse_event_row_id(row_id: str, *, test: bool) -> int | None:
    """Validate legacy and FM/FFT event IDs; return numeric suffix when countable."""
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


class EventLog:
    """Keep synthetic markers physically separate from receiver observations."""

    def __init__(self, directory, *, test):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / ("meteor_test.csv" if test else "meteor_data.csv")
        self.prefix = "Test" if test else "Meteor"
        self.last_id = 0
        if not self.path.exists() or self.path.stat().st_size == 0:
            self.append(HEADER)
            return

        # Reuse the highest numeric ID across legacy and underscore-format rows.
        with self.path.open(encoding="utf-8-sig", newline="") as source:
            rows = csv.reader(source)
            if next(rows, None) != HEADER:
                raise ValueError(f"Unexpected CSV header in {self.path}. Choose a new --data-dir.")
            for row in rows:
                if not row or row[0].startswith("#"):
                    continue
                parsed = _parse_event_row_id(row[0], test=test)
                if len(row) != len(HEADER) or parsed is None:
                    raise ValueError(f"Invalid event on line {rows.line_num} of {self.path}")
                self.last_id = max(self.last_id, parsed)

        # Some editors remove the final newline when saving a CSV.
        with self.path.open("rb") as source:
            source.seek(-1, os.SEEK_END)
            needs_newline = source.read(1) not in (b"\n", b"\r")
        if needs_newline:
            with self.path.open("ab") as output:
                output.write(b"\n")

    def append(self, row):
        with self.path.open("a", encoding="utf-8", newline="") as output:
            csv.writer(output).writerow(row)

    def write(self, event):
        name = f"{self.prefix}{self.last_id + 1}"
        self.append([name, event.timestamp, event.blocks, f"{event.peak_db:.2f}",
                     f"{event.margin_db:.2f}", f"{event.floor_db:.2f}"])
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
                # Legacy Windows terminals may only support their local code page.
                self.emoji = False
        print(message, flush=True)


def emit_marker(directory, console):
    # Repeatable examples with the same duration and margin units as live data.
    log = EventLog(directory, test=True)
    examples = [(12, 0.75), (5, 0.20), (30, 1.80)]
    blocks, margin = examples[log.last_id % len(examples)]
    floor = -15.0
    event = Event(utc_now(), blocks, floor + 1.0 + margin, margin, floor)
    name = log.write(event)
    console.show("🧪", f"TEST  {name}  {blocks} blocks  +{margin:.2f} dB  {log.path}")


def read_key():
    # msvcrt talks to the console even when the receiver owns standard input.
    import msvcrt

    if not msvcrt.kbhit():
        return ""
    key = msvcrt.getwch()
    if key in ("\x00", "\xe0"):
        msvcrt.getwch()  # Discard the second byte of an arrow or function key.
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
    """Feed complete blocks to the main loop while it handles console input."""
    try:
        while True:
            block = bytearray()
            while len(block) < 2 * BLOCK_SIZE:
                chunk = os.read(descriptor, 2 * BLOCK_SIZE - len(block))
                if not chunk:
                    if block:
                        raise ValueError(f"Input ended with a partial block ({len(block)} bytes).")
                    queue.put(None)
                    return
                block.extend(chunk)
            queue.put((block, utc_now()))
    except OSError as error:
        # Windows reports a closed producer as a broken pipe on some runtimes.
        if isinstance(error, BrokenPipeError) and not block:
            queue.put(None)
        else:
            queue.put(error)
    except ValueError as error:
        queue.put(error)


def block_power_db(block, np):
    samples = (np.frombuffer(block, dtype=np.uint8).astype(np.float64) - 127.5) / 127.5
    power = samples[0::2] ** 2 + samples[1::2] ** 2
    return 10 * math.log10(np.percentile(power, PERCENTILE) + 1e-9)


def open_csv(files, path, header):
    """Keep a line-buffered CSV open during capture. Check the schema before appending."""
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


@dataclass
class Window:
    """Summarize all monitored blocks, including the ones between console updates."""

    first: str = ""
    last: str = ""
    floor: float = 0.0
    blocks: int = 0
    minimum: float = math.inf
    maximum: float = -math.inf
    max_rise: float = -math.inf
    rails: int = 0
    above: int = 0
    crossings: int = 0
    candidates: int = 0
    short: int = 0
    long: int = 0

    def add(self, timestamp, power, floor, rails, above, crossing):
        if not self.blocks:
            self.first = timestamp
        self.last = timestamp
        self.floor = floor
        self.blocks += 1
        self.minimum = min(self.minimum, power)
        self.maximum = max(self.maximum, power)
        # Use each block's actual decision floor, before the adaptive update.
        self.max_rise = max(self.max_rise, power - floor)
        self.rails += rails
        self.above += above
        self.crossings += crossing


class ClipRecorder:
    """A short rolling buffer is enough because events close after 30 quiet blocks."""

    def __init__(self, directory):
        self.directory = directory / "IQ"
        self.history = deque(maxlen=CLIP_PAD + MAX_BLOCKS + QUIET_BLOCKS)
        self.saved = 0

    def save(self, name, event):
        # The trigger block is at index CLIP_PAD. Keep half the closing quiet period.
        start = len(self.history) - QUIET_BLOCKS - event.blocks - CLIP_PAD
        stop = len(self.history) - QUIET_BLOCKS + CLIP_PAD
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / f"{name}.cu8").open("xb") as output:
            output.writelines(list(self.history)[start:stop])
        self.saved += 1


class LiveSession:
    """Keep observation summaries, diagnostics and optional evidence separate."""

    def __init__(self, args, console, files):
        self.console = console
        self.detector = Detector(args.threshold_db)
        self.requested = args.threshold_db
        self.window = Window()
        self.log = EventLog(args.data_dir, test=False)
        self.clips = ClipRecorder(args.data_dir) if args.save_iq else None
        self.block_log = None
        self.started = time.monotonic()
        self.session = utc_now()
        self.frequency = args.frequency_mhz if args.frequency_mhz is not None else "unknown"
        self.gain = args.gain_db if args.gain_db is not None else "unknown"
        path = args.data_dir / "meteor_diagnostics.csv"
        self.diagnostics = open_csv(files, path, [
            "SessionUTC", "FirstUTC", "LastUTC", "MHz", "Gain_dB", "Threshold_dB",
            "Blocks", "SampleSeconds", "MinPower_dB", "MaxPower_dB", "LastFloor_dB",
            "MaxRise_dB", "MaxMargin_dB", "AboveBlocks", "Crossings", "Candidates",
            "TooShort", "TooLong", "RailPercent", "State", "Reason",
        ])
        if args.log_blocks:
            self.block_log = open_csv(files, args.data_dir / "meteor_blocks.csv", [
                "SessionUTC", "TimestampUTC", "Block", "Power_dB", "Floor_dB",
                "Threshold_dB", "Rise_dB", "Above", "RailPercent",
            ])
        self.log.append([f"# SESSION START | UTC: {self.session} | Detector: v7.1 | "
                         f"Rate: {SAMPLE_RATE} | Block: {BLOCK_SIZE} | Threshold: {args.threshold_db} dB | "
                         f"Declared MHz: {self.frequency} | Declared gain dB: {self.gain} | "
                         f"Block log: {bool(self.block_log)} | IQ clips: {bool(self.clips)}"])
        console.show("📡", f"Reading I/Q samples  |  {self.log.path}")
        console.show("📋", f"Diagnostics  |  {path}")
        console.show("⏳", f"Calibrating with {CALIBRATION_BLOCKS} blocks  |  Threshold +{args.threshold_db:g} dB")

    def note(self, text):
        self.log.append([f"# {text} | UTC: {utc_now()} | Block: {self.detector.block}"])
        self.console.show("🔧", text)

    def report(self, reason):
        w = self.window
        if not w.blocks:
            return
        d = self.detector
        seconds = w.blocks * BLOCK_SECONDS
        margin = w.max_rise - d.threshold_db
        percent = 100 * w.rails / (2 * BLOCK_SIZE * w.blocks)
        self.diagnostics.writerow([
            self.session, w.first, w.last, self.frequency, self.gain, d.threshold_db,
            w.blocks, f"{seconds:.3f}", f"{w.minimum:.4f}", f"{w.maximum:.4f}",
            f"{w.floor:.4f}", f"{w.max_rise:.4f}", f"{margin:.4f}",
            w.above, w.crossings, w.candidates, w.short, w.long, f"{percent:.6f}", d.state, reason,
        ])
        self.console.show("📋", f"{seconds:.1f}s  |  Power {w.minimum:.2f} to {w.maximum:.2f} dB  "
                          f"Max rise {w.max_rise:+.3f} dB  Threshold +{d.threshold_db:g} dB  "
                          f"Best margin {margin:+.3f} dB")
        self.console.show("📊", f"Above {w.above}/{w.blocks} blocks  Crossings {w.crossings}  "
                          f"Candidates {w.candidates}  Too short {w.short}  Too long {w.long}  "
                          f"Rails {percent:.4f}%")
        self.window = Window()

    def adjust(self, key):
        # Never change the trigger halfway through an event or its closing quiet period.
        step = -0.1 if key in ("-", "_") else 0.1
        updated = max(0.1, round(self.requested + step, 6))
        if key in ("-", "_") and updated >= self.requested:
            self.console.show("🔧", "Already at or below the 0.1 dB hotkey minimum")
            return
        self.requested = updated
        if self.detector.start is not None:
            self.console.show("🔧", f"Threshold +{self.requested:g} dB queued until tracking ends")
        self.apply_threshold()

    def apply_threshold(self):
        d = self.detector
        if d.start is None and self.requested != d.threshold_db:
            self.report("threshold change")
            old = d.threshold_db
            d.threshold_db = self.requested
            self.note(f"THRESHOLD | +{old:g} to +{d.threshold_db:g} dB")

    def record_candidate(self, event):
        name = self.log.write(event)
        self.console.show("🌠", f"Candidate  {name}  {event.timestamp}  {event.blocks} blocks  "
                          f"Peak {event.peak_db:.2f} dB  Margin +{event.margin_db:.2f} dB")
        if self.clips:
            try:
                self.clips.save(name, event)
                if self.clips.saved >= CLIP_LIMIT:
                    self.clips = None
                    self.note(f"IQ clip limit reached ({CLIP_LIMIT}). CSV logging continues.")
            except OSError as error:
                self.clips = None
                self.note(f"IQ clip failed for {name} ({error}). Continuing with CSV only.")

    def process(self, block, timestamp, np):
        d = self.detector
        if self.clips:
            self.clips.history.append(block)
        power = block_power_db(block, np)
        floor = d.floor_db
        previous_high = d.start is not None and d.last_high == d.block
        short, long = d.too_short, d.too_long
        event = d.process(power, timestamp)
        if floor is None:
            if d.floor_db is not None:
                self.note(f"CALIBRATION COMPLETE | Baseline: {d.floor_db:.2f} dB")
                self.console.show("✅", f"Monitoring  |  Trigger above {d.floor_db + d.threshold_db:.2f} dB")
            return

        # Count I and Q bytes touching either rail. This is a warning sign, not proof of overload.
        rails = block.count(0) + block.count(255)
        above = power > floor + d.threshold_db
        if self.block_log:
            self.block_log.writerow([
                self.session, timestamp, d.block, f"{power:.6f}", f"{floor:.6f}", d.threshold_db,
                f"{power - floor:.6f}", int(above), f"{100 * rails / len(block):.6f}",
            ])
        w = self.window
        w.add(timestamp, power, floor, rails, above, above and not previous_high)
        w.short += d.too_short - short
        w.long += d.too_long - long
        if event:
            w.candidates += 1
            self.record_candidate(event)
        if d.floor_db is None:
            self.report("prolonged tracking")
            self.note("RECALIBRATING | 10s in tracking. If repeated, check interference or raise threshold with +.")
        elif w.blocks >= REPORT_BLOCKS:
            self.report("interval")
        elif d.block % 75 == 0:
            elapsed = int(time.monotonic() - self.started)
            hours, remainder = divmod(elapsed, 3600)
            uptime = f"{hours:02}:{remainder // 60:02}:{remainder % 60:02}"
            age = "" if d.start is None else f" {(d.block - d.start + 1) * BLOCK_SECONDS:.1f}s"
            self.console.show("📊", f"{d.state}{age}  |  Up {uptime}  Power {power:.2f} dB  "
                              f"Floor {floor:.2f} dB  Rise {power - floor:+.2f}/{d.threshold_db:g} dB  "
                              f"Candidates {d.candidates}  Rejected {d.rejected}")
        self.apply_threshold()

    def finish(self, reason):
        d = self.detector
        self.report(reason)
        if d.start is not None:
            self.note("Discarded an unfinished event at shutdown.")
        self.log.append([f"# SESSION END | UTC: {utc_now()} | Blocks: {d.block} | "
                         f"Candidates: {d.candidates} | Too short: {d.too_short} | "
                         f"Too long: {d.too_long} | Recalibrations: {d.recalibrations} | {reason}"])


def monitor(session, queue, directory, np):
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
            if not stalled and time.monotonic() - last_input >= 5:
                stalled = True
                session.report("input stall")
                session.note("NO I/Q | No complete block for 5s. Check the receiver and pipe.")
            continue
        if item is None:
            session.console.show("📡", "End of I/Q stream")
            return "end of stream"
        if isinstance(item, Exception):
            raise item
        last_input = time.monotonic()
        if stalled:
            # A disconnected stream must not join two bursts across a gap.
            stalled = False
            session.detector.reset_baseline()
            if session.clips:
                session.clips.history.clear()
            session.note("I/Q RESUMED | Recalibrating after input gap. Any pending event was discarded.")
            session.apply_threshold()
        block, timestamp = item
        session.process(block, timestamp, np)


def run_live(args, console):
    import numpy as np

    if sys.stdin is None or sys.stdin.isatty():
        raise ValueError("Pipe rtl_sdr into this script, or use --demo without a receiver.")
    descriptor = sys.stdin.fileno()
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(descriptor, os.O_BINARY)

    # Read in a separate thread so hotkeys still work if the receiver stalls.
    with ExitStack() as files:
        session = LiveSession(args, console, files)
        queue = Queue(maxsize=4)
        reason = "error"
        try:
            Thread(target=read_blocks, args=(descriptor, queue), daemon=True).start()
            reason = monitor(session, queue, args.data_dir, np)
        except KeyboardInterrupt:
            reason = "interrupted"
        finally:
            session.finish(reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="interactive test markers without an SDR")
    mode.add_argument("--test-once", action="store_true", help="append one synthetic marker and exit")
    parser.add_argument("--no-emoji", action="store_true", help="start with plain console output")
    parser.add_argument("--data-dir", type=Path, help="directory for CSV logs and optional I/Q clips")
    parser.add_argument("--threshold-db", type=float, default=1.0, help="trigger margin above the floor (default 1.0 dB)")
    parser.add_argument("--log-blocks", action="store_true", help="log each monitored block to meteor_blocks.csv")
    parser.add_argument("--save-iq", action="store_true",
                        help=f"save raw I/Q around the first {CLIP_LIMIT} candidates per run")
    parser.add_argument("--frequency-mhz", type=float, help="receiver frequency for the log only")
    parser.add_argument("--gain-db", type=float, help="receiver gain for the log only")
    args = parser.parse_args()

    if not math.isfinite(args.threshold_db) or args.threshold_db <= 0:
        parser.error("--threshold-db must be positive and finite")
    if args.frequency_mhz is not None and (not math.isfinite(args.frequency_mhz) or args.frequency_mhz <= 0):
        parser.error("--frequency-mhz must be positive and finite")
    if args.gain_db is not None and not math.isfinite(args.gain_db):
        parser.error("--gain-db must be finite")

    if args.data_dir is None:
        env_dir = os.environ.get("METEOR_DATA_DIR")
        if env_dir:
            args.data_dir = Path(env_dir)
        else:
            project = Path(__file__).resolve().parents[1]
            if not (project / "MeteorDetection.uproject").is_file():
                parser.error("Use --data-dir to specify the project's Content/Data directory.")
            args.data_dir = project / "Content" / "Data"

    console = Console(not args.no_emoji)
    try:
        if args.test_once:
            emit_marker(args.data_dir, console)
            return 0
        if os.name == "nt" or args.demo:
            print("M  Test meteor    E  Toggle icons    Q  Quit", flush=True)
        if os.name == "nt" and not args.demo:
            print("-  More sensitive    +  Less sensitive    (0.1 dB steps)", flush=True)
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
            run_live(args, console)
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
    except ImportError as error:
        print(f"{error}. Install NumPy for live capture.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"Detector error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
