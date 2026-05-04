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
SENSOR_PORT = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'  # pas aan indien nodig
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

# === Pomp ===
duur_pomp_s = 5
pauze_pomp_s = 5
systeem_actief = False
pomp_actief = False
pomp_wacht_tot = 0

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

# Verstuur kalibratie knop
def apply_calibration():
    global slope, intercept, kalibratieKlaar
    try:
        cal_voltage[0] = float(entry_ph4.get())
        cal_voltage[1] = float(entry_ph7.get())
        cal_voltage[2] = float(entry_ph10.get())
    except ValueError:
        messagebox.showerror("Fout", "Voer geldige getallen in!")
        return
    n = 3
    sumX = sum(cal_voltage)
    sumY = sum(cal_ph)
    sumXY = sum(cal_voltage[i]*cal_ph[i] for i in range(3))
    sumX2 = sum(v**2 for v in cal_voltage)
    slope = (n*sumXY - sumX*sumY)/(n*sumX2 - sumX**2)
    intercept = (sumY - slope*sumX)/n
    kalibratieKlaar = True
    log_queue.append(f"✅ Kalibratie toegepast: slope={slope:.3f}, intercept={intercept:.3f}")

tk.Button(frame_calib, text="Verstuur kalibratie", command=apply_calibration).grid(row=3, column=0, columnspan=2, pady=5)

# Drempel frame
frame_thresh = tk.LabelFrame(root, text="Drempelwaarde pH")
frame_thresh.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)
entry_drempel = tk.Entry(frame_thresh)
entry_drempel.insert(0, "7.00")
entry_drempel.grid(row=0, column=1)
tk.Label(frame_thresh, text="pH drempel:").grid(row=0, column=0)

def verstuur_drempel():
    try:
        drempel = float(entry_drempel.get())
        log_queue.append(f"✅ Nieuwe pH-drempel ingesteld: {drempel:.2f}")
        messagebox.showinfo("Drempelwaarde", f"Nieuwe pH-drempel: {drempel:.2f}")
    except ValueError:
        messagebox.showerror("Fout", "Voer een geldig getal in voor de drempelwaarde!")

tk.Button(frame_thresh, text="Verstuur drempel", command=verstuur_drempel).grid(row=0, column=2, padx=5)

# Pomp instellingen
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

# === Live plot ===
fig, ax1 = plt.subplots()
ax2 = ax1.twinx()
ax1.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
ax2.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
line_ph, = ax1.plot([], [], 'b-', label="pH")
line_volume, = ax2.plot([], [], 'g--', label="Cumulatief volume (ml)")
ax1.set_title("Live pH en toegevoegd volume")
ax1.set_xlabel("Tijd (min)")
ax1.set_ylabel("pH")
ax2.set_ylabel("Volume (ml)")
fig.legend(loc="upper right")
frame_plot_container = tk.Frame(root)
frame_plot_container.pack(fill=tk.BOTH, expand=True)
frame_button = tk.Frame(frame_plot_container)
frame_button.pack(side=tk.TOP, fill=tk.X, pady=10)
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

                        # Pomp regeling
                        try:
                            drempel = float(entry_drempel.get())
                        except ValueError:
                            drempel = 7.0
                        if systeem_actief and not pomp_actief and ph < drempel:
                            stuur_pomp(b"1RUN\r")    
                            pomp_actief = True
                            pomp_wacht_tot = time.time() + slider_pompduur.get()
                            cumulatief_volume += (infusion_rate_ul_hr*slider_pompduur.get())/3600000
                        if pomp_actief and time.time() >= pomp_wacht_tot:
                            stuur_pomp(f"{POMP_ADDR}STP\r")
                            pomp_actief = False
                            pomp_wacht_tot = time.time() + slider_pauzeduur.get()
                time.sleep(0.01)
    except Exception as e:
        log_queue.append(f"❌ Sensor thread fout: {e}")

# Start threads
root.after(100, drain_log_queue)
th = threading.Thread(target=sensor_thread, daemon=True)
th.start()

root.mainloop()
