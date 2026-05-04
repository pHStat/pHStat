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
import numpy as np

# === Configuraties ===
# Arduino (USB, alleen sensor)
SENSOR_PORT = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'  # pas aan indien nodig
SENSOR_BAUD = 9600

# Pomp (UART)
POMP_PORT = "/dev/ttyAMA0"     # of "/dev/serial0"
POMP_BAUD = 9600
POMP_ADDR = "1"

# Pomp parameters
spuit_volume_ml = 1.0
spuit_lengte_mm = 60.0
infusion_rate_ul_hr = 1000.0
UPDATE_INTERVAL_S = 1

# === Regex ===
ph_voltage_pattern = re.compile(r"pH:\s*(-?\d+\.\d+)\s+V:\s*(-?\d+\.\d+)")

# === Hulpfuncties ===
def bereken_spuit_diameter(volume_ml, lengte_mm):
    volume_mm3 = volume_ml * 1000.0
    straal = math.sqrt(volume_mm3 / (math.pi * lengte_mm))
    return 2 * straal

def bereken_volume_per_pompactie(rate_ul_hr, pompduur_s):
    return (rate_ul_hr * pompduur_s) / 3600000.0

# Globale pompwaarden
spuit_diameter_mm = bereken_spuit_diameter(spuit_volume_ml, spuit_lengte_mm)
duur_pompactie_s = 5.0
volume_per_pomp = bereken_volume_per_pompactie(infusion_rate_ul_hr, duur_pompactie_s)

# === Data ===
ph_data = []
time_stamps = []
volume_data = []
cumulatief_volume = 0.0
start_time = None
next_update_time = None

# === Buffered log-queue ===
log_queue = deque(maxlen=5000)

# === CSV Setup ===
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
#ph_drempelwaarde = 7.0  # standaard drempelwaarde pH

# === GUI Setup ===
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
    kalibratieKlaar = True
    slope, intercept = np.polyfit(cal_voltage, cal_ph, 1)
    log_queue.append(f"✅ Kalibratie toegepast: slope={slope:.3f}, intercept={intercept:.3f}")
 


tk.Button(frame_calib, text="Verstuur kalibratie", command=apply_calibration).grid(row=3, column=0, columnspan=2, pady=5)

# === Drempelwaarde invoer ===
frame_thresh = tk.LabelFrame(root, text="Drempelwaarde pH")
frame_thresh.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)

entry_drempel = tk.Entry(frame_thresh)
entry_drempel.insert(0, "7.00")
entry_drempel.grid(row=0, column=1)

tk.Label(frame_thresh, text="pH drempel:").grid(row=0, column=0)

def verstuur_drempel():
    global ph_drempelwaarde
    try:
        drempel = float(entry_drempel.get())
        ph_drempelwaarde = drempel
        log_queue.append(f"✅ Drempelwaarde ingesteld op {drempel:.2f} pH")
    except ValueError:
        messagebox.showerror("Fout", "Voer een geldige drempelwaarde in!")


tk.Button(frame_thresh, text="Verstuur drempelwaarde",
          command=verstuur_drempel).grid(row=1, column=0, columnspan=2, pady=5)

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

# === Live pH-display ===
frame_live = tk.Frame(root)
frame_live.pack(pady=5)

label_live_ph = tk.Label(frame_live, text="Laatste pH: --", font=('Arial', 12))
label_live_ph.pack()

label_live_voltage = tk.Label(frame_live, text="Laatste voltage: --", font=('Arial', 12))
label_live_voltage.pack()

# === Seriële Monitor ===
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

# === Log-drain ===
def drain_log_queue():
    if log_queue:
        chunk = []
        for _ in range(200):
            if not log_queue:
                break
            chunk.append(log_queue.popleft())
        append_serial_text("\n".join(chunk) + "\n")
    root.after(100, drain_log_queue)

# === Live Plot ===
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

systeem_actief = False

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

def pomp_start():
    cmd = f"{POMP_ADDR}RUN\r"
    stuur_pomp_commando(cmd)
    cmd = f"\r"
    stuur_pomp_commando(cmd)

def pomp_stop():
    cmd = f"{POMP_ADDR}STP\r"
    stuur_pomp_commando(cmd)
    cmd = f"\r"
    stuur_pomp_commando(cmd)

# === GUI knoppen ===
def toggle_systeem():
    global systeem_actief
    try:
        if systeem_actief:
            pomp_stop()
            append_serial_text("🔴 Pompregeling gedeactiveerd\n")
            knop_toggle_systeem.config(text="🟢 Start systeem")
            systeem_actief = False
        else:
            append_serial_text("🟢 Pompregeling geactiveerd\n")
            knop_toggle_systeem.config(text="🔴 Stop systeem")
            systeem_actief = True
    except Exception as e:
        messagebox.showerror("Fout", str(e))


knop_toggle_systeem = tk.Button(frame_button, text="🟢 Start systeem", command=toggle_systeem)
knop_toggle_systeem.pack(pady=5)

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

def start_nieuwe_grafiek():
    global start_time, ph_data, time_stamps, volume_data, cumulatief_volume, next_update_time
    ph_data.clear(); time_stamps.clear(); volume_data.clear()
    cumulatief_volume = 0.0
    start_time = time.time(); next_update_time = start_time
    line_ph.set_data([], []); line_volume.set_data([], [])
    ax1.relim(); ax1.autoscale_view()
    ax2.relim(); ax2.autoscale_view()
    canvas.draw_idle()
    append_serial_text("🔄 Nieuwe grafiek gestart\n")
    label_live_ph.config(text="Laatste pH: --")
    label_live_voltage.config(text="Laatste voltage: --")

tk.Button(frame_button, text="🟢 Start nieuwe grafiek", command=start_nieuwe_grafiek).pack()

# === Seriële uitlezing thread (Arduino sensor) ===
pomp_bezig = False
pomp_eindtijd = 0
pauze_bezig = False
pauze_eindtijd = 0
ph_drempelwaarde = 7.0

def sensor_read_thread():
    global cumulatief_volume, start_time, next_update_time, ph_drempelwaarde
    global pomp_bezig, pomp_eindtijd, pauze_bezig, pauze_eindtijd

    try:
        with open(csv_filename, mode='w', newline='') as csv_file:
            csv_writer = csv.writer(csv_file)
            csv_writer.writerow(["Tijd (min)", "pH", "Voltage (V)", "Cumulatief volume (ml)"])

            try:
                ser = serial.Serial(SENSOR_PORT, SENSOR_BAUD, timeout=1)
            except Exception as e:
                log_queue.append(f"❌ Kan sensorpoort niet openen: {e}")
                return

            time.sleep(2)
            start_time = time.time()
            next_update_time = start_time

            while True:
                try:
                    if ser.in_waiting:
                        raw = ser.readline()
                        try:
                            value = raw.decode('utf-8', errors='ignore').strip()
                        except Exception:
                            value = ''

                        now = time.time()
                        match = ph_voltage_pattern.search(value)

                        if match:  # <<< ALLES BINNEN IF MATCH
                            voltage = float(match.group(2))
                            # Bereken gekalibreerde pH
                            ph = slope * voltage + intercept if kalibratieKlaar else -5.69 * voltage + 21.58

                            # Log de gekalibreerde waarde
                            log_queue.append(f"📥 Voltage={voltage:.3f} V, pH={ph:.3f}")

                            # === Automatische pompregeling ===
                            if systeem_actief:
                                nu = time.time()
                                pompduur = slider_pompduur.get()
                                pauzeduur = slider_pauzeduur.get()

                                if not pomp_bezig and not pauze_bezig:
                                    if ph < ph_drempelwaarde:
                                        pomp_start()
                                        log_queue.append(
                                            f"⚠️ pH={ph:.2f} > drempel {ph_drempelwaarde:.2f} → pomp gestart voor {pompduur}s"
                                        )
                                        pomp_bezig = True
                                        pomp_eindtijd = nu + pompduur

                                elif pomp_bezig:
                                    if nu >= pomp_eindtijd:
                                        pomp_stop()
                                        log_queue.append("⏸️ Pompduur voorbij → pomp gestopt, pauze gestart")
                                        pomp_bezig = False
                                        pauze_bezig = True
                                        pauze_eindtijd = nu + pauzeduur

                                elif pauze_bezig:
                                    if nu >= pauze_eindtijd:
                                        log_queue.append("▶️ Pauze voorbij → systeem wacht op nieuwe trigger")
                                        pauze_bezig = False

                            # === Data loggen en grafiek updaten ===
                            if now >= next_update_time:
                                tijd_in_minuten = (now - start_time) / 60.0
                                ph_data.append(ph)
                                time_stamps.append(tijd_in_minuten)
                                volume_data.append(cumulatief_volume)
                                csv_writer.writerow([
                                    f"{tijd_in_minuten:.2f}",
                                    f"{ph:.3f}",
                                    f"{voltage:.3f}",
                                    f"{cumulatief_volume:.4f}"
                                ])
                                csv_file.flush()

                                root.after(0, lambda ph=ph: label_live_ph.config(text=f"Laatste pH: {ph:.3f}"))
                                root.after(0, lambda v=voltage: label_live_voltage.config(text=f"Laatste voltage: {v:.3f} V"))
                                root.after(0, update_plot)
                                next_update_time += UPDATE_INTERVAL_S

                    time.sleep(0.01)

                except serial.SerialException as e:
                    log_queue.append(f"❌ Sensor seriële fout: {e}")
                    break

    except Exception as e:
        log_queue.append(f"❌ Fout: {e}")



# Start log-drain en threads
root.after(100, drain_log_queue)
threading.Thread(target=sensor_read_thread, daemon=True).start()

# Start GUI
root.mainloop()
