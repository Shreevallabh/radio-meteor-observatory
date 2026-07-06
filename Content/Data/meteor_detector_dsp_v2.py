import sys
import numpy as np
import csv
import datetime
import os

# --- Configuration ---
# This is the full, absolute path to the CSV file our Unreal Engine project is *reading*.
CSV_FILE_PATH = r'C:\path\to\MeteorDetection\Content\Data\meteor_data.csv'

# --- DSP Configuration ---
# This is the "flow rate" of our data stream from the SDR.
# We chose 240,000 (240k) because it's a stable, "native" rate for the dongle.
# It's high enough to be a clean signal but low enough for Python to process in real-time.
SAMPLE_RATE = 240000  # 240k S/s

# This is our "bucket size" for processing.
# 1. It's a power of 2 (2^14), which is highly efficient for all DSP math.
# 2. It controls our "responsiveness". We process one block about 15 times
#    per second (SAMPLE_RATE / BLOCK_SIZE_IQ = 240,000 / 16,384 ≈ 14.6 checks/sec).
BLOCK_SIZE_IQ = 16384  # 16k I/Q samples per block

# --- Detector Configuration ---
# This is our "tripwire." A hit is only registered if the Current Power
# spikes this many decibels *above* the average noise floor.
# CHANGED: Reduced from 3.0 to 1.0 because your signal variation is ~0.6-0.9dB
# With 3.0dB threshold, you'll never detect anything when variation is < 1dB
THRESHOLD_DB = 1.0       

# The "warm-up" period to get a stable noise floor.
# Increased from 50 to 100 to get a more reliable baseline.
CALIBRATION_BLOCKS = 100  

# Controls how fast the noise floor adapts to changes.
# 0.001 = very slow adaptation (takes ~1000 blocks to significantly change)
# This prevents the detector from "chasing" spikes and becoming desensitized.
# CHANGED: Increased to 0.005 for faster adaptation to slowly changing conditions
NOISE_FLOOR_ALPHA = 0.005

# Use peak detection instead of averaging to catch brief meteor pings.
# Meteor reflections can be very short (milliseconds), so averaging across
# 16k samples can smooth them out. Peak detection looks at the 99th percentile.
# CHANGED: Trying 95th percentile instead of 99th - might catch more variation
PEAK_PERCENTILE = 95
PEAK_DETECTION = True

# Cooldown period between detections (~1 second at 240k sample rate).
# This prevents one meteor ping from creating multiple CSV entries.
MIN_BLOCKS_BETWEEN_HITS = 15

# Shows live power levels in the console as the detector runs.
DEBUG_PRINT = True

# DIAGNOSTIC MODE: Set to True to see if your signal has variation.
# If your signal doesn't vary much, you might be saturated or not receiving the station.
DIAGNOSTIC_MODE = True

# SENSITIVITY BOOST MODE: Uses minimum noise floor instead of average
# This makes the detector MUCH more sensitive by tracking the quietest moments
# and triggering on any spike above that. Good for weak signals.
SENSITIVITY_BOOST = False

# --- Setup ---
print("=" * 60)
print("    METEOR DSP DETECTOR V2 - ENHANCED EDITION")
print("=" * 60)
print(f"CSV Output: {CSV_FILE_PATH}")
print(f"Detection Threshold: {THRESHOLD_DB}dB above noise floor")
print(f"Calibration Period: {CALIBRATION_BLOCKS} blocks (~7 seconds)")
print(f"Peak Detection: {'ENABLED' if PEAK_DETECTION else 'DISABLED'} (Using {PEAK_PERCENTILE}th percentile)")
print(f"Diagnostic Mode: {'ENABLED' if DIAGNOSTIC_MODE else 'DISABLED'}")
print(f"Sensitivity Boost: {'ENABLED' if SENSITIVITY_BOOST else 'DISABLED'}")
print(f"Cooldown Between Hits: {MIN_BLOCKS_BETWEEN_HITS} blocks (~1 second)")
print("=" * 60)
print()

# Global variables
noise_floor_db = -60.0  # Initial guess (will be updated immediately)
meteor_count = 1
processed_blocks = 0

# Diagnostic tracking
power_db_min = 999.0
power_db_max = -999.0

# --- Function to check/create the CSV file ---
def setup_csv():
    """
    Checks if the CSV file exists. If not, creates it with a header.
    If it *does* exist, it reads all the rows to find out what number
    to start our 'MeteorX' count from, preventing duplicate row names.
    """
    global meteor_count
    if not os.path.exists(CSV_FILE_PATH):
        print("📄 CSV file not found, creating a new one...")
        with open(CSV_FILE_PATH, 'w', newline='') as file:
            writer = csv.writer(file)
            writer.writerow([
                "RowName", "ObjectType", 
                "ObjectSpawnLocation_X", "ObjectSpawnLocation_Y", "ObjectSpawnLocation_Z",
                "ObjectScale_X", "ObjectScale_Y", "ObjectScale_Z"
            ])
        meteor_count = 1
        print("✅ CSV file created successfully.")
    else:
        with open(CSV_FILE_PATH, 'r', newline='') as file:
            reader = csv.reader(file)
            all_rows = list(reader)
            # The count starts at 1 (for the header), so len(all_rows) is the
            # correct number for the *next* meteor to be written.
            meteor_count = len(all_rows) 
        print(f"✅ CSV file found. Starting count from: Meteor{meteor_count}")
    print()

# --- Main Processing Loop ---
def process_stream():
    """
    This is the core logic. It runs in a continuous loop, reading data from
    the `rtl_sdr` stream, processing it, and checking for hits.
    
    The script uses several key techniques:
    1. Peak detection to catch brief meteor pings
    2. Slow noise floor adaptation to avoid chasing spikes
    3. Cooldown period to prevent duplicate detections
    4. Diagnostic mode to verify signal variation
    """
    global noise_floor_db, meteor_count, processed_blocks
    global power_db_min, power_db_max
    
    # Track when the last hit occurred to implement cooldown period
    last_hit_block = -999
    
    try:
        # `sys.stdin.buffer` is the Python name for the "standard input" pipe.
        # The `|` in our command (`rtl_sdr ... | py ...`) automatically feeds
        # all of `rtl_sdr`'s raw binary output *directly* into this stream.
        stream = sys.stdin.buffer
        
        print("🔧 Waiting for RTL-SDR data stream...")
        print()
        
        while True:
            # ═══════════════════════════════════════════════════════════════
            # STEP 1: Read I/Q Data from the Stream
            # ═══════════════════════════════════════════════════════════════
            
            # This is a **blocking call**. Our script PAUSES here and waits for
            # the OS "pipe" to fill up with the requested number of bytes.
            # This perfectly syncs our script to the SDR's sample rate.
            # We multiply by 2 because each I/Q sample is *2 bytes* (1 for I, 1 for Q).
            block_bytes = stream.read(BLOCK_SIZE_IQ * 2) 
            
            # If the stream ends (e.g., rtl_sdr is closed), stop the loop.
            if len(block_bytes) < BLOCK_SIZE_IQ * 2:
                print("\n⚠️  End of stream detected.")
                break
            
            # ═══════════════════════════════════════════════════════════════
            # STEP 2: Normalize I/Q Data
            # ═══════════════════════════════════════════════════════════════
            
            # `np.frombuffer`: Converts the raw chunk of bytes into a numpy array
            # of *unsigned 8-bit integers* (numbers from 0 to 255).
            # `astype(np.float64)`: Converts them to high-precision decimals.
            # `... - 127.5`: The raw data is centered at 127.5 (silence). This
            #                "re-centers" the wave so that silence is now 0.0.
            # `... / 127.5`: This "normalizes" the data, scaling the full range
            #                to be between -1.0 and +1.0. This is standard DSP practice.
            iq_samples = (np.frombuffer(block_bytes, dtype=np.uint8).astype(np.float64) - 127.5) / 127.5
            
            # ═══════════════════════════════════════════════════════════════
            # STEP 3: De-interleave I and Q Samples
            # ═══════════════════════════════════════════════════════════════
            
            # The data comes in as [I1, Q1, I2, Q2, I3, Q3, ...].
            # This "slicing" syntax is a fast way to separate them.
            i_samples = iq_samples[0::2]  # Takes every 2nd element, starting at index 0
            q_samples = iq_samples[1::2]  # Takes every 2nd element, starting at index 1

            # ═══════════════════════════════════════════════════════════════
            # STEP 4: Calculate Signal Power (AM Demodulation)
            # ═══════════════════════════════════════════════════════════════
            
            # This is the core DSP math. The total power of an I/Q signal
            # is (I^2 + Q^2). We calculate this for each sample to create
            # an array of instantaneous power values across the block.
            instantaneous_power = np.square(i_samples) + np.square(q_samples)
            
            # CHANGED: Use peak detection instead of averaging to catch brief meteor pings
            # Meteor reflections can be very short (milliseconds), so averaging across
            # 16k samples can smooth them out. Instead, we look at a high percentile,
            # which captures the strongest signals while ignoring random noise spikes.
            if PEAK_DETECTION:
                # Use configurable percentile (95th or 99th) instead of max to avoid outliers
                power = np.percentile(instantaneous_power, PEAK_PERCENTILE)
            else:
                # Original method: average power (kept as fallback option)
                power = np.mean(instantaneous_power)
            
            # Convert the linear power number to the logarithmic Decibel (dB) scale.
            # This is much easier for setting human-readable thresholds.
            power_db = 10 * np.log10(power + 1e-9)  # (add 1e-9 to avoid log(0) error)

            # ═══════════════════════════════════════════════════════════════
            # STEP 5: Calibration Phase (The "Warm-up")
            # ═══════════════════════════════════════════════════════════════
            
            if processed_blocks < CALIBRATION_BLOCKS:
                # During the first 100 blocks, we are in "listen-only" mode.
                if processed_blocks == 0:
                    noise_floor_db = power_db  # Use the first block as our starting guess
                else:
                    if SENSITIVITY_BOOST:
                        # Track the MINIMUM power seen (quietest moment)
                        # This makes detector trigger on any spike above the floor
                        noise_floor_db = min(noise_floor_db, power_db)
                    else:
                        # This is an "exponential moving average." It takes 99% of the
                        # old average and adds 1% of the current power. This builds a
                        # very *stable, smooth* baseline and ignores random spikes.
                        noise_floor_db = (noise_floor_db * 0.99) + (power_db * 0.01)
                
                processed_blocks += 1

                # Show calibration progress
                if processed_blocks % 20 == 0:
                    progress = (processed_blocks / CALIBRATION_BLOCKS) * 100
                    print(f"🔄 Calibrating... {progress:.0f}% complete (Noise Floor: {noise_floor_db:.2f}dB)")

                if processed_blocks == CALIBRATION_BLOCKS:
                    print()
                    print("=" * 60)
                    print("    ✅ CALIBRATION COMPLETE")
                    print("=" * 60)
                    print(f"Final Noise Floor: {noise_floor_db:.2f}dB")
                    print(f"Detection Threshold: {noise_floor_db + THRESHOLD_DB:.2f}dB")
                    print()
                    print("🎯 Detector is now ARMED. Hunting for meteor pings...")
                    print()
                    
                    # Reset diagnostic variables
                    power_db_min = 999.0
                    power_db_max = -999.0
            
            # ═══════════════════════════════════════════════════════════════
            # STEP 6: Armed Detector Phase (The "Hunt")
            # ═══════════════════════════════════════════════════════════════
            
            else:
                # This is our "tripwire"
                current_thresh = noise_floor_db + THRESHOLD_DB
                
                # Calculate how many blocks have passed since the last hit
                blocks_since_hit = processed_blocks - last_hit_block

                # Track min/max for diagnostics
                if DIAGNOSTIC_MODE:
                    power_db_min = min(power_db_min, power_db)
                    power_db_max = max(power_db_max, power_db)

                # ───────────────────────────────────────────────────────────
                # Debug Output (Live Status Line)
                # ───────────────────────────────────────────────────────────
                
                if DEBUG_PRINT:
                    # This prints the status on a single line that constantly updates.
                    # '\r' (carriage return) moves the cursor to the start of the line.
                    delta = power_db - current_thresh
                    
                    # Color coding for delta
                    if delta > 0:
                        delta_str = f"+{delta:.2f}dB ⚠️"
                    elif delta > -1:
                        delta_str = f"{delta:.2f}dB 🔸"
                    else:
                        delta_str = f"{delta:.2f}dB"
                    
                    msg = f"NF: {noise_floor_db:.2f}dB | Pwr: {power_db:.2f}dB | Thresh: {current_thresh:.2f}dB | Δ: {delta_str}   "
                    sys.stdout.write('\r' + msg)
                    sys.stdout.flush()
                    
                    # ───────────────────────────────────────────────────────
                    # Periodic Diagnostic Output
                    # ───────────────────────────────────────────────────────
                    
                    if DIAGNOSTIC_MODE and processed_blocks % 150 == 0:
                        signal_range = power_db_max - power_db_min
                        print()
                        print(f"📊 [DIAGNOSTIC] Block Range Stats (Last 150 blocks ~10 sec):")
                        print(f"   Min Power: {power_db_min:.2f}dB")
                        print(f"   Max Power: {power_db_max:.2f}dB")
                        print(f"   Range: {signal_range:.2f}dB")
                        
                        # Interpretation
                        if signal_range < 0.5:
                            print(f"   ⚠️  WARNING: Signal too stable! Check:")
                            print(f"      - Is gain too high? (Try reducing from 49.6 to 30-40 dB)")
                            print(f"      - Is the FM station being received?")
                            print(f"      - Try a different frequency")
                        elif signal_range < 1.5:
                            print(f"   ⚡ Signal variation is low but present.")
                            if signal_range < THRESHOLD_DB:
                                print(f"   💡 SUGGESTION: Range ({signal_range:.2f}dB) < Threshold ({THRESHOLD_DB:.2f}dB)")
                                print(f"      Try: Increase gain to 40dB, or enable SENSITIVITY_BOOST mode")
                        else:
                            print(f"   ✅ Good signal variation detected!")
                        
                        print(f"   Current Instantaneous Power Stats:")
                        print(f"      Mean: {np.mean(instantaneous_power):.6f}")
                        print(f"      Max: {np.max(instantaneous_power):.6f}")
                        print(f"      95th: {np.percentile(instantaneous_power, 95):.6f}")
                        print(f"      99th: {np.percentile(instantaneous_power, 99):.6f}")
                        
                        # Show what percentiles would give as power_db
                        power_95 = 10 * np.log10(np.percentile(instantaneous_power, 95) + 1e-9)
                        power_99 = 10 * np.log10(np.percentile(instantaneous_power, 99) + 1e-9)
                        power_max = 10 * np.log10(np.max(instantaneous_power) + 1e-9)
                        print(f"      As dB -> 95th: {power_95:.2f}dB, 99th: {power_99:.2f}dB, Max: {power_max:.2f}dB")
                        print()
                        
                        # Reset for next period
                        power_db_min = 999.0
                        power_db_max = -999.0

                # ───────────────────────────────────────────────────────────
                # Detection Logic (Check for HIT with cooldown)
                # ───────────────────────────────────────────────────────────
                
                if power_db > current_thresh and blocks_since_hit > MIN_BLOCKS_BETWEEN_HITS:
                    # ═══════════════════════════════════════════════════════
                    # 🎯 HIT DETECTED!
                    # ═══════════════════════════════════════════════════════
                    
                    if DEBUG_PRINT:
                        print("\n")  # Move to new line

                    delta_db = power_db - current_thresh
                    timestamp = datetime.datetime.now().strftime("%H:%M:%S")
                    
                    print("=" * 60)
                    print(f"    🌠 METEOR DETECTED! #{meteor_count}")
                    print("=" * 60)
                    print(f"Time: {timestamp}")
                    print(f"Signal Power: {power_db:.2f}dB")
                    print(f"Threshold: {current_thresh:.2f}dB")
                    print(f"Delta: +{delta_db:.2f}dB above threshold")
                    print("=" * 60)
                    print()
                    
                    # ───────────────────────────────────────────────────────
                    # CSV Writing Logic
                    # ───────────────────────────────────────────────────────
                    
                    row_name = f'Meteor{meteor_count}'
                    
                    # Create a grid layout for spawned objects
                    loc_x = (meteor_count % 10) * 50 
                    loc_y = ((meteor_count // 10) % 10) * 50  # Fixed: Use integer division
                    
                    # Calculate scale based on how *far* over the threshold the spike was
                    # Stronger signals = bigger spheres in Unreal Engine
                    raw_scale = 1.0 + delta_db / 10.0
                    scale = np.clip(raw_scale, 0.5, 5.0)  # Clamp to reasonable range
                    
                    new_row = [row_name, "Sphere", loc_x, loc_y, 50, scale, scale, scale]
                    
                    try:
                        # 'a' = append mode. 'newline=''' prevents CSV line-break bugs.
                        with open(CSV_FILE_PATH, 'a', newline='') as file:
                            writer = csv.writer(file)
                            writer.writerow(new_row)
                        print(f"✅ Written to CSV: {row_name} (Scale: {scale:.2f}x)")
                        print()
                        meteor_count += 1
                        last_hit_block = processed_blocks  # Record when this hit occurred
                    except Exception as e:
                        print(f"❌ Error writing to CSV: {e}")
                        print()
                
                else:
                    # ───────────────────────────────────────────────────────
                    # No Hit: Update Noise Floor (Adaptive Baseline)
                    # ───────────────────────────────────────────────────────
                    
                    # CHANGED: Much slower noise floor adaptation to prevent "chasing" spikes
                    # Only update noise floor if we're not in a cooldown period after a hit.
                    # This prevents the detector from becoming desensitized after a detection.
                    if blocks_since_hit > MIN_BLOCKS_BETWEEN_HITS:
                        if SENSITIVITY_BOOST:
                            # Track minimum (floor) - any spike above this will trigger
                            if power_db < noise_floor_db:
                                noise_floor_db = power_db
                        else:
                            # Use the configured NOISE_FLOOR_ALPHA (0.005) for slow adaptation
                            # This means the noise floor takes ~200 blocks (~14 seconds) to 
                            # significantly change.
                            noise_floor_db = (noise_floor_db * (1 - NOISE_FLOOR_ALPHA)) + (power_db * NOISE_FLOOR_ALPHA)
                
                processed_blocks += 1

    except KeyboardInterrupt:
        print("\n")
        print("=" * 60)
        print("🛑 Detector stopped by user (Ctrl+C)")
        print("=" * 60)
        print(f"Total blocks processed: {processed_blocks}")
        print(f"Total meteors detected: {meteor_count - 1}")
        print(f"Final noise floor: {noise_floor_db:.2f}dB")
        print()
        
    except Exception as e:
        print("\n")
        print("=" * 60)
        print(f"❌ An error occurred: {e}")
        print("=" * 60)
        import traceback
        traceback.print_exc()

# ═══════════════════════════════════════════════════════════════════════════
# Run the Script
# ═══════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    setup_csv()
    process_stream()
