import serial
import matplotlib.pyplot as plt
import time
import re
import os
import sys
import csv
import math
from datetime import datetime

# === Instellingen voor berekening ===
spuit_volume_ml = 1.0         # ml
spuit_lengte_mm = 60.0        # mm
infusion_rate_ul_hr = 1000.0    # µL/uur
duur_pompactie_s = 10.0        # seconden

# === Bereken diameter van spuit (in mm) ===
def bereken_spuit_diameter(volume_ml, lengte_mm):
    volume_mm3 = volume_ml * 1000.0  # 1 ml = 1000 mm³
    straal = math.sqrt(volume_mm3 / (math.pi * lengte_mm))
    diameter = 2 * straal
    return diameter

# === Bereken volume toegediend tijdens pompactie ===
def bereken_volume_per_pompactie(infusion_rate_ul_hr, pompduur_s):
    return (infusion_rate_ul_hr * pompduur_s) / 3600000.0  # µL → mL

# Bepaal waarden
spuit_diameter_mm = bereken_spuit_diameter(spuit_volume_ml, spuit_lengte_mm)
volume_per_pomp = bereken_volume_per_pompactie(infusion_rate_ul_hr, duur_pompactie_s)

print(f"🔍 Berekende spuitdiameter: {spuit_diameter_mm:.2f} mm")
print(f"💧 Volume per pompactie: {volume_per_pomp:.4f} mL")

# === Seriële poort naar Arduino ===
device_path = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'

# === Regex patronen ===
ph_pattern = re.compile(r"pH:\s*(-?\d+\.\d+)")
pomp_start_pattern = re.compile(r"pH te laag - pomp START")

# === Data opslag ===
ph_data = []
time_stamps = []
volume_data = []

cumulatief_volume = 0.0
start_time = time.time()

# === Realtime plot setup ===
plt.ion()
fig, ax1 = plt.subplots()
ax2 = ax1.twinx()

line_ph, = ax1.plot([], [], 'b-', label="pH")
line_volume, = ax2.plot([], [], 'g--', label="Cumulatief volume (ml)")

ax1.set_title("Live pH en toegevoegd volume")
ax1.set_xlabel("Tijd (s)")
ax1.set_ylabel("pH", color='blue')
ax2.set_ylabel("Volume (ml)", color='green')
fig.legend(loc="upper right")

# === CSV-bestand maken in veilige map ===
timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
log_dir = os.path.expanduser("~/ph_logs")
os.makedirs(log_dir, exist_ok=True)

csv_filename = os.path.join(log_dir, f"ph_spuit_log_{timestamp_str}.csv")
try:
    csv_file = open(csv_filename, mode='w', newline='')
    csv_writer = csv.writer(csv_file)
    csv_writer.writerow(["Tijd (s)", "pH-waarde", "Cumulatief volume (ml)"])
    print(f"✅ Logging naar CSV-bestand: {csv_filename}")
except Exception as e:
    print(f"❌ Fout bij maken van CSV-bestand: {e}")
    sys.exit(1)

# === Verbind met Arduino ===
print("🔌 Verbinden met Arduino...")
try:
    ser = serial.Serial(device_path, 9600)
except serial.SerialException as e:
    print(f"❌ Fout bij openen van seriële poort: {e}")
    csv_file.close()
    sys.exit(1)

print("✅ Seriële poort geopend.")
time.sleep(2)
print("📡 Klaar om data te ontvangen...\n")

# === Hoofdlus ===
try:
    while True:
        if ser.in_waiting:
            raw = ser.readline()
            try:
                value = raw.decode('utf-8').strip()
                current_time = time.time() - start_time
                print(f"📥 Ontvangen: '{value}'")

                # === pH uitlezen ===
                match = ph_pattern.search(value)
                if match:
                    ph = float(match.group(1))
                    ph_data.append(ph)
                    time_stamps.append(current_time)
                    volume_data.append(cumulatief_volume)

                    # Log naar CSV
                    csv_writer.writerow([f"{current_time:.2f}", f"{ph:.2f}", f"{cumulatief_volume:.4f}"])
                    csv_file.flush()

                    # Plot updaten
                    line_ph.set_data(time_stamps, ph_data)
                    line_volume.set_data(time_stamps, volume_data)

                    ax1.relim()
                    ax1.autoscale_view()
                    ax2.relim()
                    ax2.autoscale_view()

                    plt.draw()
                    plt.pause(0.01)

                # === Pompstart gedetecteerd ===
                elif pomp_start_pattern.search(value):
                    cumulatief_volume += volume_per_pomp
                    print(f"🚰 Pomp gestart: +{volume_per_pomp:.4f} ml → totaal: {cumulatief_volume:.4f} ml")

            except UnicodeDecodeError as e:
                print(f"⚠️ Decodeerfout: {e}")

except KeyboardInterrupt:
    print("\n🛑 Script gestopt door gebruiker.")

finally:
    ser.close()
    csv_file.close()
    print("✅ Seriële poort en CSV-bestand gesloten.")
