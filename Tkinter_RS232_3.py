import tkinter as tk
from tkinter import messagebox
import threading
import serial
import time
import re
import csv
import os
import math
import json
from datetime import datetime
from collections import deque
import matplotlib
matplotlib.use('TkAgg')
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.ticker as mticker

# === Configuraties ===
SENSOR_PORT = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'  # pas aan indien nodig
SENSOR_BAUD = 9600
UPDATE_INTERVAL_S = 1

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
kalibratie_file = os.path.join(log_dir, "kalibratie.json")
cal_voltage = [0.0, 0.0, 0.0]
cal_ph = [4.0, 7.0, 10.0]
slope = -5.69
intercept = 21.58
kalibratieKlaar = False

# === Pomp communicatie ===
def stuur_pomp_commando(cmd):
    try:
        with serial.Serial(
            port=POMP_PORT,
            baudrate=POMP_BAUD,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_TWO,
            timeout=1
        ) as pompser:
            pompser.write(cmd.encode())
            time.sleep(0.2)
            resp = pompser.read(pompser.in_waiting or 64)
            log_queue.append(f"📤 Pomp cmd: {cmd.strip()} -> {resp}")
    except Exception as e:
        log_queue.append(f"❌ Pomp fout: {e}")

def pomp_start(rate_mm_per_min=2,unit="MH"):
    cmd = f"{POMP_ADDR}RAT {rate_mm_per_min} {unit}\r"
    stuur_pomp_commando(cmd)

def pomp_stop():
    cmd = f"{POMP_ADDR}STP\r"
    stuur_pomp_commando(cmd)

# === GUI setup ===
root = tk.Tk()
root.title("💧 pHStat Interface")

# Kalibratie frame
frame_calib = tk.LabelFrame(root, text="Kalibratie")
frame_calib.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)
entry_ph4 = tk.Entry(frame_calib)
entry_ph7 = tk.Entry(frame_calib)
entry_ph10 = tk.Entry(frame_calib)
for i, entry in enumerate([entry_ph4, entry_ph7, entry_ph10]):
    entry.grid(row=i, column=1)
labels = ["pH4 voltage:", "pH7 voltage:", "pH10 voltage:"]
for i, label in enumerate(labels):
    tk.Label(frame_calib, text=label).grid(row=i, column=0)

# Laad kalibratie van bestand
if os.path.exists(kalibratie_file):
    try:
        with open(kalibratie_file, "r") as f:
            data = json.load(f)
            entry_ph4.insert(0, data.get("ph4", ""))
            entry_ph7.insert(0, data.get("ph7", ""))
            entry_ph10.insert(0, data.get("ph10", ""))
            cal_voltage[0] = float(data.get("ph4", 0))
            cal_voltage[1] = float(data.get("ph7", 0))
            cal_voltage[2] = float(data.get("ph10", 0))
            n = 3
            sumX = sum(cal_voltage)
            sumY = sum(cal_ph)
            sumXY = sum(cal_voltage[i]*cal_ph[i] for i in range(3))
            sumX2 = sum(v**2 for v in cal_voltage)
            slope = (n*sumXY - sumX*sumY)/(n*sumX2 - sumX**2)
            intercept = (sumY - slope*sumX)/n
            kalibratieKlaar = True
    except Exception as e:
        print(f"Fout bij laden kalibratiebestand: {e}")

# Verstuur kalibratie knop
def apply_calibration():
    global slope, intercept, kalibratieKlaar
    try:
        cal_voltage[0] = float(entry_ph4.get())
        cal_voltage[1] = float(entry_ph7.get())
        cal_voltage[2] = float(entry_ph10.get())
        with open(kalibratie_file, "w") as f:
            json.dump({"ph4": cal_voltage[0], "ph7": cal_voltage[1], "ph10": cal_voltage[2]}, f)
        n = 3
        sumX = sum(cal_voltage)
        sumY = sum(cal_ph)
        sumXY = sum(cal_voltage[i]*cal_ph[i] for i in range(3))
        sumX2 = sum(v**2 for v in cal_voltage)
        slope = (n*sumXY - sumX*sumY)/(n*sumX2 - sumX**2)
        intercept = (sumY - slope*sumX)/n
        kalibratieKlaar = True
        log_queue.append(f"✅ Kalibratie toegepast: slope={slope:.3f}, intercept={intercept:.3f}")
    except ValueError:
        messagebox.showerror("Fout", "Gebruik geldige getallen!")

tk.Button(frame_calib, text="Verstuur kalibratie", command=apply_calibration).grid(row=3, column=0, columnspan=2, pady=5)

# === Drempelwaarde invoer ===
frame_thresh = tk.LabelFrame(root, text="Drempelwaarde pH")
frame_thresh.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)

entry_drempel = tk.Entry(frame_thresh)
entry_drempel.insert(0, "7.00")
entry_drempel.grid(row=0, column=1)

tk.Label(frame_thresh, text="pH drempel:").grid(row=0, column=0)

# === Pompinstellingen ===
frame_pomp = tk.LabelFrame(root, text="Pompinstellingen")
frame_pomp.pack(side=tk.TOP, fill=tk.X, padx=10, pady=10)

slider_pompduur = tk.Scale(frame_pomp, from_=1, to=10, orient=tk.HORIZONTAL, length=200)
slider_pauzeduur = tk.Scale(frame_pomp, from_=1, to=10, orient=tk.HORIZONTAL, length=200)
slider_pompduur.set(5)
slider_pauzeduur.set(5)

tk.Label(frame_pomp, text="Pompduur (s):").grid(row=0, column=0, sticky="w")
slider_pompduur.grid(row=0, column=1)

tk.Label(frame_pomp, text="Pauzeduur (s):").grid(row=1, column=0, sticky="w")
slider_pauzeduur.grid(row=1, column=1)


# Live display
frame_live = tk.Frame(root)
frame_live.pack(pady=5)
label_live_ph = tk.Label(frame_live, text="Laatste pH: --", font=('Arial', 12))
label_live_ph.pack()
label_live_voltage = tk.Label(frame_live, text="Laatste voltage: --", font=('Arial', 12))
label_live_voltage.pack()

# Seriële monitor
frame_monitor = tk.Frame(root)
frame_monitor.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)
scrollbar = tk.Scrollbar(frame_monitor)
scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
text_monitor = tk.Text(frame_monitor, height=10, yscrollcommand=scrollbar.set, wrap='none')
text_monitor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
scrollbar.config(command=text_monitor.yview)

def append_serial_text(text):
    text_monitor.insert(tk.END, text)
    text_monitor.see(tk.END)

# Log queue drain
def drain_log_queue():
    if log_queue:
        chunk = []
        for _ in range(200):
            if not log_queue:
                break
            chunk.append(log_queue.popleft())
        append_serial_text("\n".join(chunk) + "\n")
    root.after(100, drain_log_queue)

# Live plot
fig, ax1 = plt.subplots()
ax2 = ax1.twinx()
ax1.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
ax2.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
line_ph, = ax1.plot([], [], 'b-', label="pH")
line_volume, = ax2.plot([], [], 'g--', label="Cumulatief volume")
ax1.set_title("Live pH en toegevoegd volume")
ax1.set_xlabel("Tijd (min)")
ax1.set_ylabel("pH")
ax2.set_ylabel("Volume (ml)")
fig.legend(loc="upper right")
frame_plot_container = tk.Frame(root)
frame_plot_container.pack(fill=tk.BOTH, expand=True)
frame_plot = tk.Frame(frame_plot_container)
frame_plot.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
canvas = FigureCanvasTkAgg(fig, master=frame_plot)
canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

def update_plot():
    line_ph.set_data(time_stamps, ph_data)
    line_volume.set_data(time_stamps, volume_data)
    ax1.relim(); ax1.autoscale_view()
    ax2.relim(); ax2.autoscale_view()
    canvas.draw_idle()

# Arduino uitlezing thread
def serial_read_thread():
    global start_time, next_update_time, cumulatief_volume
    try:
        ser = serial.Serial(SENSOR_PORT, SENSOR_BAUD, timeout=1)
        time.sleep(2)
        start_time = time.time()
        next_update_time = start_time
        with open(csv_filename, mode='w', newline='') as csv_file:
            csv_writer = csv.writer(csv_file)
            csv_writer.writerow(["Tijd (min)", "pH", "Voltage (V)"])
            while True:
                raw = ser.readline()
                if not raw:
                    continue
                try:
                    line = raw.decode('utf-8', errors='ignore').strip()
                except Exception:
                    line = ''
                if line:
                    #log_queue.append(f"📥 {line}")
                    match = ph_voltage_pattern.search(line)
                    if match:
                        raw_voltage = float(match.group(2))
                        # Bereken pH met huidige kalibratie
                        ph = slope * raw_voltage + intercept if kalibratieKlaar else float(match.group(1))
                        now = time.time()
                        log_queue.append(f"📥 {ph} {raw_voltage}")
                        if now >= next_update_time:
                            tijd_min = (now - start_time)/60
                            ph_data.append(ph)
                            time_stamps.append(tijd_min)
                            volume_data.append(cumulatief_volume)
                            csv_writer.writerow([f"{tijd_min:.2f}", f"{ph:.3f}", f"{raw_voltage:.3f}"])
                            csv_file.flush()
                            root.after(0, lambda ph=ph: label_live_ph.config(text=f"Laatste pH: {ph:.3f}"))
                            root.after(0, lambda v=raw_voltage: label_live_voltage.config(text=f"Laatste voltage: {v:.3f} V"))
                            root.after(0, update_plot)
                            next_update_time += UPDATE_INTERVAL_S
    except Exception as e:
        log_queue.append(f"❌ Seriële fout: {e}")




# Start log drain en seriële thread
root.after(100, drain_log_queue)
threading.Thread(target=serial_read_thread, daemon=True).start()

# GUI mainloop
root.mainloop()
