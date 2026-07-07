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
SAMPLE_RATE = 240000  # 240k S/s

# This is our "bucket size" for processing (~15 blocks per second).
BLOCK_SIZE_IQ = 16384  # 16k I/Q samples per block

# --- Detector Configuration ---
# This is our "tripwire." 
THRESHOLD_DB = 1.5       

# The "warm-up" period to get a stable noise floor.
CALIBRATION_BLOCKS = 100  

# Controls how fast the noise floor adapts to changes.
NOISE_FLOOR_ALPHA = 0.005

# Use peak detection instead of averaging to catch brief meteor pings.
PEAK_PERCENTILE = 95
PEAK_DETECTION = True

# ---------------------------------------------------------
# NEW: EVENT-BASED DETECTION (Pulse Width Filtering)
# ---------------------------------------------------------
# Instead of a cooldown, we now measure how *long* the signal stays loud.
# At 15 blocks per second, 45 blocks = ~3.0 seconds. 
# Anything longer than this is almost certainly an airplane or interference.
MAX_EVENT_BLOCKS = 45 

# NEW: HYSTERESIS (Drop-out Tolerance)
# How many "quiet" blocks to wait before officially declaring an event over?
# This prevents a wavering signal from being chopped into dozens of tiny meteors.
EVENT_TOLERANCE_BLOCKS = 10 

# Shows live power levels in the console as the detector runs.
DEBUG_PRINT = True

# DIAGNOSTIC MODE: Set to True to see if your signal has variation.
DIAGNOSTIC_MODE = True

# SENSITIVITY BOOST MODE: Uses minimum noise floor instead of average
SENSITIVITY_BOOST = False

# --- Setup ---
print("=" * 60)
print("    METEOR DSP DETECTOR V3 - EVENT BASED (STATE MACHINE)")
print("=" * 60)
print(f"CSV Output: {CSV_FILE_PATH}")
print(f"Detection Threshold: {THRESHOLD_DB}dB above noise floor")
print(f"Max Meteor Duration: {MAX_EVENT_BLOCKS} blocks (~3 seconds)")
print("=" * 60)
print()

# Global variables
noise_floor_db = -60.0  
meteor_count = 1
processed_blocks = 0

# Event State Machine Variables
in_alert = False          # Are we currently tracking a loud signal?
alert_start_block = 0     # When did the loud signal start?
alert_max_db = -999.0     # What is the loudest peak we've seen during this event?
silence_blocks = 0        # NEW: Counter for our drop-out tolerance

# Diagnostic tracking
power_db_min = 999.0
power_db_max = -999.0

# --- Function to check/create the CSV file ---
def setup_csv():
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
            meteor_count = len(all_rows) 
        print(f"✅ CSV file found. Starting count from: Meteor{meteor_count}")
    print()

# --- Main Processing Loop ---
def process_stream():
    global noise_floor_db, meteor_count, processed_blocks
    global power_db_min, power_db_max
    global in_alert, alert_start_block, alert_max_db
    
    try:
        stream = sys.stdin.buffer
        print("🔧 Waiting for RTL-SDR data stream...\n")
        
        while True:
            # 1: Read I/Q Data from the Stream
            block_bytes = stream.read(BLOCK_SIZE_IQ * 2) 
            if len(block_bytes) < BLOCK_SIZE_IQ * 2:
                print("\n⚠️  End of stream detected.")
                break
            
            # 2: Normalize I/Q Data
            iq_samples = (np.frombuffer(block_bytes, dtype=np.uint8).astype(np.float64) - 127.5) / 127.5
            
            # 3: De-interleave I and Q Samples
            i_samples = iq_samples[0::2] 
            q_samples = iq_samples[1::2] 

            # 4: Calculate Signal Power
            instantaneous_power = np.square(i_samples) + np.square(q_samples)
            
            if PEAK_DETECTION:
                power = np.percentile(instantaneous_power, PEAK_PERCENTILE)
            else:
                power = np.mean(instantaneous_power)
            
            power_db = 10 * np.log10(power + 1e-9)

            # 5: Calibration Phase
            if processed_blocks < CALIBRATION_BLOCKS:
                if processed_blocks == 0:
                    noise_floor_db = power_db  
                else:
                    if SENSITIVITY_BOOST:
                        noise_floor_db = min(noise_floor_db, power_db)
                    else:
                        noise_floor_db = (noise_floor_db * 0.99) + (power_db * 0.01)
                
                processed_blocks += 1

                if processed_blocks % 20 == 0:
                    progress = (processed_blocks / CALIBRATION_BLOCKS) * 100
                    print(f"🔄 Calibrating... {progress:.0f}% complete (Noise Floor: {noise_floor_db:.2f}dB)")

                if processed_blocks == CALIBRATION_BLOCKS:
                    print(f"\n✅ CALIBRATION COMPLETE")
                    print(f"Final Noise Floor: {noise_floor_db:.2f}dB\n🎯 ARMED.\n")
                    power_db_min, power_db_max = 999.0, -999.0
            
            # 6: Armed Detector Phase (The State Machine)
            else:
                current_thresh = noise_floor_db + THRESHOLD_DB

                if DIAGNOSTIC_MODE:
                    power_db_min = min(power_db_min, power_db)
                    power_db_max = max(power_db_max, power_db)

                # --- STATE MACHINE LOGIC ---
                
                # Check if the current power is above our tripwire
                is_above_thresh = power_db > current_thresh
                
                if is_above_thresh:
                    # ---------------------------------------------------
                    # STATE: ALERT MODE (Signal is loud)
                    # ---------------------------------------------------
                    silence_blocks = 0  # Reset our patience counter because we hear signal!
                    
                    if not in_alert:
                        # EVENT JUST STARTED!
                        in_alert = True
                        alert_start_block = processed_blocks
                        alert_max_db = power_db
                        if DEBUG_PRINT:
                            sys.stdout.write(f"\r⚠️ SPIKE DETECTED! Analyzing duration...                      ")
                            sys.stdout.flush()
                    else:
                        # WE ARE IN THE MIDDLE OF AN EVENT
                        # Keep track of the absolute highest peak we see during this event
                        if power_db > alert_max_db:
                            alert_max_db = power_db
                    
                    # *CRITICAL*: We DO NOT update the noise floor while in Alert Mode.
                    # If we did, an airplane would pull the noise floor up with it!
                
                else:
                    # ---------------------------------------------------
                    # STATE: IDLE MODE (Signal is quiet)
                    # ---------------------------------------------------
                    if in_alert:
                        # THE SIGNAL JUST DIPPED BELOW THRESHOLD.
                        # Instead of ending it instantly, we test our patience.
                        silence_blocks += 1
                        
                        if silence_blocks >= EVENT_TOLERANCE_BLOCKS:
                            # OUT OF PATIENCE! AN EVENT TRULY FINISHED! 
                            in_alert = False
                            
                            # Calculate how many blocks the event lasted 
                            # (We subtract the tolerance blocks so they don't artificially inflate the duration)
                            event_duration = (processed_blocks - EVENT_TOLERANCE_BLOCKS) - alert_start_block
                            
                            if DEBUG_PRINT:
                                print("\n") # Clear the line
                                
                            # If the event was short, it's a meteor!
                            if event_duration <= MAX_EVENT_BLOCKS:
                                
                                # We use the MAX power seen during the event for our math
                                delta_db = alert_max_db - current_thresh
                                timestamp = datetime.datetime.now().strftime("%H:%M:%S")
                                
                                print("=" * 60)
                                print(f"    🌠 METEOR DETECTED! #{meteor_count}")
                                print("=" * 60)
                                print(f"Time: {timestamp} (Duration: {event_duration} blocks)")
                                print(f"Peak Power: {alert_max_db:.2f}dB (Delta: +{delta_db:.2f}dB)")
                                print("=" * 60)
                                
                                row_name = f'Meteor{meteor_count}'
                                loc_x = (meteor_count % 10) * 50 
                                loc_y = ((meteor_count // 10) % 10) * 50  
                                
                                # --- SCALE FIX MATH ---
                                # Multiply the dB difference to heavily exaggerate visual sizes in UE
                                raw_scale = 1.0 + (delta_db * 3.0)
                                scale = np.clip(raw_scale, 0.5, 10.0) 
                                
                                new_row = [row_name, "Sphere", loc_x, loc_y, 50, scale, scale, scale]
                                
                                try:
                                    with open(CSV_FILE_PATH, 'a', newline='') as file:
                                        writer = csv.writer(file)
                                        writer.writerow(new_row)
                                    print(f"✅ Written to CSV: {row_name} (Scale: {scale:.2f}x)\n")
                                    meteor_count += 1
                                except Exception as e:
                                    print(f"❌ Error writing to CSV: {e}\n")
                                    
                            else:
                                # If the event was too long, it was an airplane. Throw it out!
                                print(f"✈️ REJECTED: Event lasted too long ({event_duration} blocks). Likely airplane/interference.\n")

                    else:
                        # NOTHING IS HAPPENING (True Idle)
                        # Safe to update the noise floor and print normal diagnostics
                        if SENSITIVITY_BOOST:
                            if power_db < noise_floor_db:
                                noise_floor_db = power_db
                        else:
                            noise_floor_db = (noise_floor_db * (1 - NOISE_FLOOR_ALPHA)) + (power_db * NOISE_FLOOR_ALPHA)
                        
                        if DEBUG_PRINT:
                            delta = power_db - current_thresh
                            msg = f"NF: {noise_floor_db:.2f}dB | Pwr: {power_db:.2f}dB | Thresh: {current_thresh:.2f}dB | Δ: {delta:.2f}dB   "
                            sys.stdout.write('\r' + msg)
                            sys.stdout.flush()

                            # ---------------------------------------------------
                            # PERIODIC DIAGNOSTIC OUTPUT
                            # ---------------------------------------------------
                            # Prints detailed stats every 45 blocks (~3 seconds)
                            # to help you monitor signal health and gain levels.
                            if DIAGNOSTIC_MODE and processed_blocks % 45 == 0:
                                signal_range = power_db_max - power_db_min
                                print("\n") # Break the single-line print so it formats cleanly
                                print(f"📊 [DIAGNOSTIC] Block Range Stats (Last ~3 sec):")
                                print(f"   Min Power: {power_db_min:.2f}dB | Max Power: {power_db_max:.2f}dB | Range: {signal_range:.2f}dB")
                                
                                # Quick interpretation of the signal health
                                if signal_range < 0.5:
                                    print(f"   ⚠️  WARNING: Signal too stable! Is gain too high? (Try reducing to 30-40 dB)")
                                elif signal_range < 1.5:
                                    print(f"   ⚡ Signal variation is low but present.")
                                    # Warn you if your variation is physically smaller than your tripwire
                                    if signal_range < THRESHOLD_DB:
                                        print(f"   💡 SUGGESTION: Range < Threshold. You may never trigger a hit. Try increasing gain.")
                                else:
                                    print(f"   ✅ Good signal variation detected!")
                                
                                # Show exactly what the current math is seeing
                                print(f"   Current Instantaneous Power Stats:")
                                power_95 = 10 * np.log10(np.percentile(instantaneous_power, 95) + 1e-9)
                                power_max = 10 * np.log10(np.max(instantaneous_power) + 1e-9)
                                print(f"      As dB -> 95th Percentile: {power_95:.2f}dB | Absolute Max: {power_max:.2f}dB\n")
                                
                                # Reset trackers for the next 3-second window
                                power_db_min = 999.0
                                power_db_max = -999.0

                processed_blocks += 1

    except KeyboardInterrupt:
        print("\n\n🛑 Detector stopped by user (Ctrl+C)")
    except Exception as e:
        print(f"\n❌ Error: {e}")

if __name__ == "__main__":
    setup_csv()
    process_stream()