import tkinter as tk
from tkinter import messagebox
import threading
import serial
import time
import re
import csv
import os
import math
from datetime import datetime
from collections import deque
import matplotlib
matplotlib.use('TkAgg')
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.ticker as mticker

# === Configuraties ===
SENSOR_PORT = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'
SENSOR_BAUD = 9600
POMP_PORT = "/dev/ttyAMA0"   # UART pomp
POMP_BAUD = 9600
POMP_ADDR = "1"

UPDATE_INTERVAL_S = 1
spuit_volume_ml = 1.0
spuit_lengte_mm = 60.0
infusion_rate_ul_hr = 1000.0

# === Regex ===
ph_voltage_pattern = re.compile(r"pH:\s*(-?\d+\.\d+)\s+V:\s*(-?\d+\.\d+)")

# === Globale variabelen ===
ph_data = []
time_stamps = []
volume_data = []
cumulatief_volume = 0.0
start_time = None
next_update_time = None

log_queue = deque(maxlen=5000)

# CSV logging
timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
log_dir = os.path.expanduser("~/ph_logs")
os.makedirs(log_dir, exist_ok=True)
csv_filename = os.path.join(log_dir, f"ph_spuit_log_{timestamp_str}.csv")

# === Kalibratie ===
cal_voltage = [0.0, 0.0, 0.0]
cal_ph = [4.0, 7.0, 10.0]
slope = -5.69
intercept = 21.58
kalibratieKlaar = False

# === Pomp instellingen ===
duur_pomp_s = 5
pauze_pomp_s = 5
systeem_actief = False
pomp_actief = False
pomp_wacht_tot = 0
ser_pomp = None   # globale pomp connectie

# === Functies pompverbinding ===
def init_pomp():
    global ser_pomp
    try:
        ser_pomp = serial.Serial(
            port=POMP_PORT,
            baudrate=POMP_BAUD,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_TWO,   # belangrijk: 2 stopbits
            timeout=1
        )
        time.sleep(0.2)
        log_queue.append("✅ Pompverbinding geopend")
    except Exception as e:
        log_queue.append(f"❌ Fout bij openen pompverbinding: {e}")
        ser_pomp = None

def stuur_pomp(command: str):
    global ser_pomp
    if ser_pomp is None or not ser_pomp.is_open:
        log_queue.append("❌ Geen open pompverbinding!")
        return
    try:
        bericht = f"{POMP_ADDR}{command}\r"
        ser_pomp.write(bericht.encode("ascii"))
        log_queue.append(f"➡️ Verstuurd: {bericht.strip()}")
        time.sleep(0.1)
        resp = ser_pomp.read(ser_pomp.in_waiting or 64)
        if resp:
            log_queue.append(f"⬅️ Ontvangen: {resp.decode(errors='ignore')}")
    except Exception as e:
        log_queue.append(f"❌ Fout bij sturen pompcommando: {e}")

def sluit_pomp():
    global ser_pomp
    if ser_pomp and ser_pomp.is_open:
        ser_pomp.close()
        log_queue.append("🔌 Pompverbinding gesloten")

# === GUI setup ===
root = tk.Tk()
root.title("💧 pHStat Interface")

# ... [alles wat je al had voor kalibratie, drempel, sliders, monitor, plot etc.] ...

# === Seriële uitlezing Arduino sensor ===
def sensor_thread():
    global start_time, next_update_time, cumulatief_volume, pomp_actief, pomp_wacht_tot
    try:
        with open(csv_filename, 'w', newline='') as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["Tijd(min)","pH","Voltage(V)","Cumulatief volume(ml)"])
            try:
                ser = serial.Serial(SENSOR_PORT, SENSOR_BAUD, timeout=1)
            except Exception as e:
                log_queue.append(f"❌ Sensorpoort fout: {e}")
                return
            time.sleep(2)
            start_time = time.time()
            next_update_time = start_time

            while True:
                line = ser.readline()
                if line:
                    try:
                        value = line.decode('utf-8').strip()
                    except:
                        value = ''
                    if value:
                        log_queue.append(f"📥 {value}")
                    now = time.time()
                    match = ph_voltage_pattern.search(value)
                    if match:
                        voltage = float(match.group(2))
                        ph = slope*voltage + intercept if kalibratieKlaar else -5.69*voltage + 21.58
                        if now >= next_update_time:
                            tijd_min = (now-start_time)/60
                            ph_data.append(ph)
                            time_stamps.append(tijd_min)
                            volume_data.append(cumulatief_volume)
                            writer.writerow([f"{tijd_min:.2f}", f"{ph:.3f}", f"{voltage:.3f}", f"{cumulatief_volume:.4f}"])
                            csv_file.flush()
                            root.after(0, lambda ph=ph: label_live_ph.config(text=f"Laatste pH: {ph:.3f}"))
                            root.after(0, lambda v=voltage: label_live_voltage.config(text=f"Laatste voltage: {v:.3f} V"))
                            root.after(0, update_plot)
                            next_update_time += UPDATE_INTERVAL_S

                        # === Pomp regeling ===
                        try:
                            drempel = float(entry_drempel.get())
                        except ValueError:
                            drempel = 7.0
                        if systeem_actief and not pomp_actief and ph < drempel:
                            stuur_pomp("RUN")   # pomp starten
                            pomp_actief = True
                            pomp_wacht_tot = time.time() + slider_pompduur.get()
                            cumulatief_volume += (infusion_rate_ul_hr*slider_pompduur.get())/3600000
                        if pomp_actief and time.time() >= pomp_wacht_tot:
                            stuur_pomp("STP")   # pomp stoppen
                            pomp_actief = False
                            pomp_wacht_tot = time.time() + slider_pauzeduur.get()
                time.sleep(0.01)
    except Exception as e:
        log_queue.append(f"❌ Sensor thread fout: {e}")

# === Afsluiten netjes afhandelen ===
def on_closing():
    sluit_pomp()
    root.destroy()

root.protocol("WM_DELETE_WINDOW", on_closing)

# Start pomp en sensor
init_pomp()
#root.after(100, drain_log_queue)
th = threading.Thread(target=sensor_thread, daemon=True)
th.start()

root.mainloop()
