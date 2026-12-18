import sys
import numpy as np
import csv
import datetime
import os

# --- Configuration ---
CSV_FILE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'meteor_data_v6.csv')

# --- SDR Documentation (For CSV Metadata) ---
# Since Python doesn't know what you typed into the command line, 
# enter your settings here so they are permanently logged in your CSV records!
SDR_FREQ = "90.1 MHz"
SDR_GAIN = "40.0 dB" # Try changing this to 40.0 in your cmd line if Range is too low!

# --- DSP Configuration ---
SAMPLE_RATE = 240000  # 240k S/s
BLOCK_SIZE_IQ = 16384  # 16k I/Q samples per block

# --- Detector Configuration ---
# Lowered to 1.0. Your signal range in the logs is ~0.8dB. 
# A 1.0dB threshold will make it highly sensitive for the Perseids!
THRESHOLD_DB = 1.0       

CALIBRATION_BLOCKS = 100  
NOISE_FLOOR_ALPHA = 0.005
PEAK_PERCENTILE = 95
PEAK_DETECTION = True

# --- State Machine Configuration (Event-Based Detection) ---
# Maximum duration before we classify it as an airplane.
MAX_EVENT_BLOCKS = 45 # ~3 seconds. 

# HYSTERESIS (Drop-out Tolerance)
# Waits this many blocks before declaring an event over (fixes signal chatter).
EVENT_TOLERANCE_BLOCKS = 30 

DEBUG_PRINT = True
DIAGNOSTIC_MODE = True
SENSITIVITY_BOOST = False

# --- Setup ---
print("=" * 60)
print("    METEOR DSP DETECTOR V6 - SCIENTIFIC METADATA")
print("=" * 60)
print(f"CSV Output: {CSV_FILE_PATH}")
print(f"Detection Threshold: {THRESHOLD_DB}dB")
print("=" * 60)
print()

noise_floor_db = -60.0  
meteor_count = 1
processed_blocks = 0

# Event State Machine Variables
in_alert = False          
alert_start_block = 0     
alert_max_db = -999.0     
silence_blocks = 0        

power_db_min = 999.0
power_db_max = -999.0

# --- Function to check/create the CSV file ---
def setup_csv():
    """
    Checks if the CSV file exists. Writes the header if new.
    Logs the detailed Session Metadata as comment lines.
    """
    global meteor_count
    file_exists = os.path.exists(CSV_FILE_PATH)
    
    if not file_exists:
        print("📄 CSV file not found, creating a new one...")
        with open(CSV_FILE_PATH, 'w', newline='') as file:
            writer = csv.writer(file)
            # ADDED METADATA: Column 6 is now the baseline noise floor at time of strike
            writer.writerow([
                "RowName", "Timestamp", "Duration_Blocks", "PeakPower_dB", "Delta_dB", "NoiseFloor_dB"
            ])
        meteor_count = 1
    else:
        with open(CSV_FILE_PATH, 'r', newline='') as file:
            reader = csv.reader(file)
            all_rows = list(reader)
            # Safely count existing meteors
            meteor_count = sum(1 for row in all_rows if len(row) > 0 and row[0].startswith("Meteor")) + 1
        print(f"✅ CSV file found. Starting count from: Meteor{meteor_count}")
    
    # Write the expanded Session Metadata Header 
    session_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    session_info = [f"# --- SESSION START | Time: {session_time} | Freq: {SDR_FREQ} | Gain: {SDR_GAIN} | Thresh: {THRESHOLD_DB}dB ---"]
    
    with open(CSV_FILE_PATH, 'a', newline='') as file:
        writer = csv.writer(file)
        writer.writerow(session_info)
    
    print("✅ Session metadata logged.")
    print()

# --- Main Processing Loop ---
def process_stream():
    global noise_floor_db, meteor_count, processed_blocks
    global power_db_min, power_db_max
    global in_alert, alert_start_block, alert_max_db, silence_blocks
    
    try:
        stream = sys.stdin.buffer
        print("🔧 Waiting for RTL-SDR data stream...\n")
        
        while True:
            # STEP 1: Read I/Q Data
            block_bytes = stream.read(BLOCK_SIZE_IQ * 2) 
            if len(block_bytes) < BLOCK_SIZE_IQ * 2:
                print("\n⚠️  End of stream detected.")
                break
            
            # STEP 2 & 3: Normalize and De-interleave
            iq_samples = (np.frombuffer(block_bytes, dtype=np.uint8).astype(np.float64) - 127.5) / 127.5
            i_samples = iq_samples[0::2] 
            q_samples = iq_samples[1::2] 

            # STEP 4: Calculate Power
            instantaneous_power = np.square(i_samples) + np.square(q_samples)
            if PEAK_DETECTION:
                power = np.percentile(instantaneous_power, PEAK_PERCENTILE)
            else:
                power = np.mean(instantaneous_power)
            
            power_db = 10 * np.log10(power + 1e-9)

            # STEP 5: Calibration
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
                    print(f"\n✅ CALIBRATION COMPLETE\nFinal Noise Floor: {noise_floor_db:.2f}dB\n🎯 ARMED.\n")
                    power_db_min, power_db_max = 999.0, -999.0
                    
                    # NEW: Log the final calibration baseline to the CSV!
                    calib_info = [f"# --- CALIBRATION COMPLETE | Baseline Noise Floor: {noise_floor_db:.2f}dB ---"]
                    with open(CSV_FILE_PATH, 'a', newline='') as file:
                        writer = csv.writer(file)
                        writer.writerow(calib_info)
            
            # STEP 6: Armed Detector (State Machine)
            else:
                current_thresh = noise_floor_db + THRESHOLD_DB

                if DIAGNOSTIC_MODE:
                    power_db_min = min(power_db_min, power_db)
                    power_db_max = max(power_db_max, power_db)

                is_above_thresh = power_db > current_thresh
                
                # --- STATE 1: ALERT MODE (Signal is loud) ---
                if is_above_thresh:
                    silence_blocks = 0  # Reset patience counter!
                    
                    if not in_alert:
                        in_alert = True
                        alert_start_block = processed_blocks
                        alert_max_db = power_db
                        if DEBUG_PRINT:
                            sys.stdout.write(f"\r⚠️ SPIKE DETECTED! Analyzing duration...                      ")
                            sys.stdout.flush()
                    else:
                        if power_db > alert_max_db:
                            alert_max_db = power_db
                            
                # --- STATE 2: SIGNAL DROPPED ---
                else:
                    if in_alert:
                        # Hysteresis: Test our patience before ending the event
                        silence_blocks += 1
                        
                        if silence_blocks >= EVENT_TOLERANCE_BLOCKS:
                            in_alert = False
                            # Calculate real duration (subtract tolerance blocks)
                            event_duration = (processed_blocks - EVENT_TOLERANCE_BLOCKS) - alert_start_block
                            
                            if DEBUG_PRINT:
                                print("\n") 
                                
                            # If event duration is 1 then it's likely a microsocpic pop like USB static or a random digital glitch. Ignore it. Also, if it's longer than MAX_EVENT_BLOCKS it's likely an airplane. Ignore it.
                            # If it's in between 2 and MAX_EVENT_BLOCKS, IT'S A METEOR!    
                            if event_duration >=2 and event_duration <= MAX_EVENT_BLOCKS:

                                delta_db = alert_max_db - current_thresh
                                timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                
                                print("=" * 60)
                                print(f"    🌠 METEOR DETECTED! #{meteor_count}")
                                print("=" * 60)
                                print(f"Time: {timestamp} (Duration: {event_duration} blocks)")
                                print(f"Peak Power: {alert_max_db:.2f}dB (Delta: +{delta_db:.2f}dB)")
                                print("=" * 60)
                                
                                row_name = f'Meteor{meteor_count}'
                                
                                # NEW: We now log the exact noise floor at the time of the event!
                                new_row = [
                                    row_name, timestamp, event_duration, 
                                    round(alert_max_db, 2), round(delta_db, 2), round(noise_floor_db, 2)
                                ]
                                
                                try:
                                    with open(CSV_FILE_PATH, 'a', newline='') as file:
                                        writer = csv.writer(file)
                                        writer.writerow(new_row)
                                    print(f"✅ Written to CSV: {row_name}\n")
                                    meteor_count += 1
                                except Exception as e:
                                    print(f"❌ Error writing to CSV: {e}\n")
                            
                            elif event_duration < 2:
                                print(f"👻 REJECTED: Event too short ({event_duration} blocks). Just a static glitch.\n")
                            else:
                                print(f"✈️ REJECTED: Event lasted too long ({event_duration} blocks). Likely airplane/interference.\n")
                    
                    # --- STATE 3: TRUE IDLE ---
                    else:
                        # Update adaptive noise floor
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

                            # Periodic diagnostics
                            if DIAGNOSTIC_MODE and processed_blocks % 45 == 0:
                                signal_range = power_db_max - power_db_min
                                print("\n") 
                                print(f"📊 [DIAGNOSTIC] Block Range Stats (Last ~3 sec):")
                                print(f"   Min Power: {power_db_min:.2f}dB | Max Power: {power_db_max:.2f}dB | Range: {signal_range:.2f}dB")
                                
                                if signal_range < 0.5:
                                    print(f"   ⚠️  WARNING: Signal too stable! Is gain too high?")
                                elif signal_range < 1.5:
                                    print(f"   ⚡ Signal variation is low but present.")
                                    if signal_range < THRESHOLD_DB:
                                        print(f"   💡 SUGGESTION: Range < Threshold. You may never trigger a hit.")
                                else:
                                    print(f"   ✅ Good signal variation detected!")
                                
                                print(f"   Current Instantaneous Power Stats:")
                                power_95 = 10 * np.log10(np.percentile(instantaneous_power, 95) + 1e-9)
                                power_max = 10 * np.log10(np.max(instantaneous_power) + 1e-9)
                                print(f"      As dB -> 95th Percentile: {power_95:.2f}dB | Absolute Max: {power_max:.2f}dB\n")
                                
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
    