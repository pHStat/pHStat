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
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

# --- Configuraties ---
SERIAL_PORT = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'
BAUDRATE = 9600
ser = None

# Pomp parameters
spuit_volume_ml = 1.0
spuit_lengte_mm = 60.0
infusion_rate_ul_hr = 1000.0
duur_pompactie_s = 10.0

def bereken_spuit_diameter(volume_ml, lengte_mm):
    volume_mm3 = volume_ml * 1000.0
    straal = math.sqrt(volume_mm3 / (math.pi * lengte_mm))
    return 2 * straal

def bereken_volume_per_pompactie(rate_ul_hr, pompduur_s):
    return (rate_ul_hr * pompduur_s) / 3600000.0

spuit_diameter_mm = bereken_spuit_diameter(spuit_volume_ml, spuit_lengte_mm)
volume_per_pomp = bereken_volume_per_pompactie(infusion_rate_ul_hr, duur_pompactie_s)

print(f"🔍 Spuitdiameter: {spuit_diameter_mm:.2f} mm")
print(f"💧 Volume per pompactie: {volume_per_pomp:.4f} mL")

# --- Regex pattern ---
ph_voltage_pattern = re.compile(r"pH:\s*(-?\d+\.\d+)\s+V:\s*(-?\d+\.\d+)")  # Nieuw
pomp_start_pattern = re.compile(r"pH te laag - pomp START")

# --- Data opslag ---
ph_data = []
time_stamps = []
volume_data = []
cumulatief_volume = 0.0
start_time = None

# CSV setup
timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
log_dir = os.path.expanduser("~/ph_logs")
os.makedirs(log_dir, exist_ok=True)
csv_filename = os.path.join(log_dir, f"ph_spuit_log_{timestamp_str}.csv")
csv_file = None
csv_writer = None

# --- GUI setup ---
root = tk.Tk()
root.title("pHStat Interface")

# Kalibratieveld
frame_calib = tk.Frame(root)
frame_calib.pack(side=tk.TOP, fill=tk.X, padx=10, pady=10)

tk.Label(frame_calib, text="pH4 voltage:").grid(row=0, column=0)
entry_ph4 = tk.Entry(frame_calib)
entry_ph4.grid(row=0, column=1)
tk.Label(frame_calib, text="pH7 voltage:").grid(row=1, column=0)
entry_ph7 = tk.Entry(frame_calib)
entry_ph7.grid(row=1, column=1)
tk.Label(frame_calib, text="pH10 voltage:").grid(row=2, column=0)
entry_ph10 = tk.Entry(frame_calib)
entry_ph10.grid(row=2, column=1)

def send_calibration():
    try:
        v4 = float(entry_ph4.get())
        v7 = float(entry_ph7.get())
        v10 = float(entry_ph10.get())
    except ValueError:
        messagebox.showerror("Fout", "Gebruik geldige getallen!")
        return

    def calib_thread():
        global ser
        try:
            if ser is None or not ser.is_open:
                raise serial.SerialException("Seriële poort is niet open")

            for cmd in (f"CAL:4:{v4}\n", f"CAL:7:{v7}\n", f"CAL:10:{v10}\n", "CAL:APPLY\n"):
                ser.write(cmd.encode())
                time.sleep(0.2)
            
            root.after(0, lambda: messagebox.showinfo("Klaar", "Kalibratie succesvol verzonden"))
            root.after(0, lambda: append_serial_text("✅ Kalibratie succesvol verzonden\n"))

        except Exception as e:
            root.after(0, lambda: messagebox.showerror("Fout", f"Seriële fout: {e}"))

    threading.Thread(target=calib_thread, daemon=True).start()

tk.Button(frame_calib, text="Verstuur kalibratie", command=send_calibration).grid(row=3, column=0, columnspan=2, pady=5)

# --- Live display van pH en voltage ---
frame_live = tk.Frame(root)
frame_live.pack(pady=10)

label_live_ph = tk.Label(frame_live, text="Laatste pH: --", font=('Arial', 12))
label_live_ph.pack()

label_live_voltage = tk.Label(frame_live, text="Laatste voltage: --", font=('Arial', 12))
label_live_voltage.pack()

# --- Seriële monitor ---
frame_monitor = tk.Frame(root)
frame_monitor.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

scrollbar = tk.Scrollbar(frame_monitor)
scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

text_monitor = tk.Text(frame_monitor, height=15, yscrollcommand=scrollbar.set, wrap='none')
text_monitor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

scrollbar.config(command=text_monitor.yview)

def append_serial_text(text):
    text_monitor.insert(tk.END, text)
    text_monitor.see(tk.END)

# --- Plot setup ---
fig, ax1 = plt.subplots()
ax2 = ax1.twinx()

line_ph, = ax1.plot([], [], 'b-', label="pH")
line_volume, = ax2.plot([], [], 'g--', label="Cumulatief volume (ml)")

ax1.set_title("Live pH en toegevoegd volume")
ax1.set_xlabel("Tijd (s)")
ax1.set_ylabel("pH", color='blue')
ax2.set_ylabel("Volume (ml)", color='green')
fig.legend(loc="upper right")

canvas = FigureCanvasTkAgg(fig, master=root)
canvas.get_tk_widget().pack(fill=tk.BOTH, expand=1)

def update_plot():
    line_ph.set_data(time_stamps, ph_data)
    line_volume.set_data(time_stamps, volume_data)

    ax1.relim()
    ax1.autoscale_view()
    ax2.relim()
    ax2.autoscale_view()

    canvas.draw_idle()

# --- Seriële uitlezing thread ---
def serial_read_thread():
    global ser, cumulatief_volume, start_time, csv_file, csv_writer

    try:
        csv_file = open(csv_filename, mode='w', newline='')
        csv_writer = csv.writer(csv_file)
        csv_writer.writerow(["Tijd (s)", "pH-waarde", "Voltage (V)", "Cumulatief volume (ml)"])
    except Exception as e:
        print(f"❌ Fout bij maken van CSV-bestand: {e}")
        return

    try:
        ser = serial.Serial(SERIAL_PORT, BAUDRATE, timeout=1)
        time.sleep(2)
    except serial.SerialException as e:
        print(f"❌ Fout bij openen seriële poort: {e}")
        csv_file.close()
        return

    start_time = time.time()

    try:
        while True:
            if ser.in_waiting:
                raw = ser.readline()
                try:
                    value = raw.decode('utf-8').strip()
                    root.after(0, lambda v=value: append_serial_text(f"📥 {v}\n"))

                    current_time = time.time() - start_time

                    match = ph_voltage_pattern.search(value)
                    if match:
                        ph = float(match.group(1))
                        voltage = float(match.group(2))

                        ph_data.append(ph)
                        time_stamps.append(current_time)
                        volume_data.append(cumulatief_volume)

                        csv_writer.writerow([f"{current_time:.2f}", f"{ph:.2f}", f"{voltage:.3f}", f"{cumulatief_volume:.4f}"])
                        csv_file.flush()

                        root.after(0, lambda: label_live_ph.config(text=f"Laatste pH: {ph:.2f}"))
                        root.after(0, lambda: label_live_voltage.config(text=f"Laatste voltage: {voltage:.3f} V"))
                        root.after(0, update_plot)

                    elif pomp_start_pattern.search(value):
                        cumulatief_volume += volume_per_pomp
                        print(f"🚰 Pomp gestart: +{volume_per_pomp:.4f} ml → totaal: {cumulatief_volume:.4f} ml")

                except UnicodeDecodeError as e:
                    print(f"⚠️ Decodeerfout: {e}")

    except Exception as e:
        print(f"❌ Fout in seriële uitlezing: {e}")
    finally:
        if ser and ser.is_open:
            ser.close()
        if csv_file:
            csv_file.close()
        print("✅ Seriële poort en CSV gesloten.")

# --- Start alles ---
threading.Thread(target=serial_read_thread, daemon=True).start()
root.mainloop()
