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

# === Configuraties ===
SERIAL_PORT = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'  # pas aan indien nodig
BAUDRATE = 9600
ser = None

# Pomp parameters (voor volume-berekening)
spuit_volume_ml = 1.0
spuit_lengte_mm = 60.0
infusion_rate_ul_hr = 1000.0
duur_pompactie_s = 10.0
UPDATE_INTERVAL_S = 1  # Hoe vaak pH gemeten/logged/geplot wordt (in seconden)

def bereken_spuit_diameter(volume_ml, lengte_mm):
    volume_mm3 = volume_ml * 1000.0
    straal = math.sqrt(volume_mm3 / (math.pi * lengte_mm))
    return 2 * straal

def bereken_volume_per_pompactie(rate_ul_hr, pompduur_s):
    return (rate_ul_hr * pompduur_s) / 3600000.0

spuit_diameter_mm = bereken_spuit_diameter(spuit_volume_ml, spuit_lengte_mm)
volume_per_pomp = bereken_volume_per_pompactie(infusion_rate_ul_hr, duur_pompactie_s)

# === Regex ===
ph_voltage_pattern = re.compile(r"pH:\s*(-?\d+\.\d+)\s+V:\s*(-?\d+\.\d+)")
pomp_start_pattern = re.compile(r"pH.*pomp starten", re.IGNORECASE)

# === Data ===
ph_data = []
time_stamps = []
volume_data = []
cumulatief_volume = 0.0
start_time = None
next_update_time = None  # voor gebruik in meerdere functies

# === CSV Setup ===
timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
log_dir = os.path.expanduser("~/ph_logs")
os.makedirs(log_dir, exist_ok=True)
csv_filename = os.path.join(log_dir, f"ph_spuit_log_{timestamp_str}.csv")

# === GUI Setup ===
root = tk.Tk()
#root.geometry("800x600")
root.title("💧 pHStat Interface")

# === Kalibratieframe ===
frame_calib = tk.LabelFrame(root, text="Kalibratie")
frame_calib.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)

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

            root.after(0, lambda: messagebox.showinfo("Klaar", "Kalibratie verzonden"))
            root.after(0, lambda: append_serial_text("✅ Kalibratie verzonden\n"))

        except Exception as e:
            root.after(0, lambda: messagebox.showerror("Fout", f"Seriële fout: {e}"))

    threading.Thread(target=calib_thread, daemon=True).start()

tk.Button(frame_calib, text="Verstuur kalibratie", command=send_calibration).grid(row=3, column=0, columnspan=2, pady=5)

# === Pompinstellingen met sliders ===
frame_pomp = tk.LabelFrame(root, text="Pompinstellingen")
frame_pomp.pack(side=tk.TOP, fill=tk.X, padx=10, pady=10)

tk.Label(frame_pomp, text="Pompduur (seconden):").grid(row=0, column=0, sticky="w")
slider_pompduur = tk.Scale(frame_pomp, from_=1, to=10, orient=tk.HORIZONTAL, length=200)
slider_pompduur.set(5)
slider_pompduur.grid(row=0, column=1)

tk.Label(frame_pomp, text="Pauzeduur (seconden):").grid(row=1, column=0, sticky="w")
slider_pauzeduur = tk.Scale(frame_pomp, from_=1, to=10, orient=tk.HORIZONTAL, length=200)
slider_pauzeduur.set(5)
slider_pauzeduur.grid(row=1, column=1)

def verstuur_pompinstellingen():
    pompduur = slider_pompduur.get()
    pauzeduur = slider_pauzeduur.get()

    print(f"[DEBUG] Verstuur instellingen: pompduur={pompduur}, pauzeduur={pauzeduur}")

    if ser is None or not ser.is_open:
        print("[WAARSCHUWING] Seriële poort is niet open. Simuleer verzending.")
        append_serial_text(f"⚠️ Simulatie: POMP {pompduur}s, PAUZE {pauzeduur}s\n")
        messagebox.showinfo("Simulatie", f"(Geen seriële poort)\nPOMP: {pompduur} sec\nPAUZE: {pauzeduur} sec")
        return

    try:
        cmds = [f"POMPDUR:{pompduur}\n", f"PAUZEDUR:{pauzeduur}\n"]

        for cmd in cmds:
            print(f"[DEBUG] Schrijf naar seriële poort: {cmd.strip()}")
            ser.write(cmd.encode())
            time.sleep(0.2)

        append_serial_text(f"✅ Verzonden naar Arduino: POMP {pompduur}s, PAUZE {pauzeduur}s\n")
        messagebox.showinfo("Verzonden", f"POMP: {pompduur} sec\nPAUZE: {pauzeduur} sec")

    except Exception as e:
        print(f"❌ Fout tijdens verzending: {e}")
        messagebox.showerror("Verzendfout", str(e))


# threading.Thread(target=achtergrond_thread, daemon=True).start()

tk.Button(frame_pomp, text="Verstuur instellingen", command=verstuur_pompinstellingen)\
    .grid(row=2, column=0, columnspan=2, pady=5)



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

# === Live Plot ===
# Maak de plot
fig, ax1 = plt.subplots()
ax2 = ax1.twinx()

import matplotlib.ticker as mticker

ax1.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
ax2.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))


line_ph, = ax1.plot([], [], 'b-', label="pH")
line_volume, = ax2.plot([], [], 'g--', label="Cumulatief volume (ml)")

ax1.set_title("Live pH en toegevoegd volume")
ax1.set_xlabel("Tijd (min)")
ax1.set_ylabel("pH", color='blue')
ax2.set_ylabel("Volume (ml)", color='green')
fig.legend(loc="upper right")

# Container voor plot en knop samen
frame_plot_container = tk.Frame(root)
frame_plot_container.pack(fill=tk.BOTH, expand=True)

# Knop bovenaan
frame_button = tk.Frame(frame_plot_container)
frame_button.pack(side=tk.TOP, fill=tk.X, pady=10)

def toggle_systeem():
    global systeem_actief

    if ser is None or not ser.is_open:
        messagebox.showerror("Fout", "Seriële poort is niet beschikbaar.")
        return

    try:
        if systeem_actief:
            ser.write(b"ACTIEF:0\n")
            append_serial_text("🔴 Pompregeling gedeactiveerd\n")
            knop_toggle_systeem.config(text="🟢 Start systeem")
            systeem_actief = False
        else:
            ser.write(b"ACTIEF:1\n")
            append_serial_text("🟢 Pompregeling geactiveerd\n")
            knop_toggle_systeem.config(text="🔴 Stop systeem")
            systeem_actief = True

    except Exception as e:
        messagebox.showerror("Fout bij verzenden", str(e))

knop_toggle_systeem = tk.Button(frame_button, text="🟢 Start systeem", command=toggle_systeem)
knop_toggle_systeem.pack(pady=5)

# Plot eronder
frame_plot = tk.Frame(frame_plot_container)
frame_plot.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

canvas = FigureCanvasTkAgg(fig, master=frame_plot)
canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

def update_plot():
    line_ph.set_data(time_stamps, ph_data)
    line_volume.set_data(time_stamps, volume_data)

    ax1.relim()
    ax1.autoscale_view()
    ax2.relim()
    ax2.autoscale_view()

    canvas.draw_idle()
    
def start_nieuwe_grafiek():
    global start_time, ph_data, time_stamps, volume_data, cumulatief_volume, next_update_time

    ph_data.clear()
    time_stamps.clear()
    volume_data.clear()
    cumulatief_volume = 0.0
    start_time = time.time()
    next_update_time = start_time

    line_ph.set_data([], [])
    line_volume.set_data([], [])

    ax1.set_title("Live pH en toegevoegd volume")
    ax1.set_xlabel("Tijd (min)")
    ax1.set_ylabel("pH", color='blue')
    ax2.set_ylabel("Volume (ml)", color='green')

    ax1.relim()
    ax1.autoscale_view()
    ax2.relim()
    ax2.autoscale_view()

    canvas.draw_idle()

    append_serial_text("🔄 Nieuwe grafiek gestart\n")
    label_live_ph.config(text="Laatste pH: --")
    label_live_voltage.config(text="Laatste voltage: --")

tk.Button(frame_button, text="🟢 Start nieuwe grafiek", command=start_nieuwe_grafiek).pack()

# === Seriële uitlezing thread ===
def serial_read_thread():
    global ser, cumulatief_volume, start_time

    try:
        with open(csv_filename, mode='w', newline='') as csv_file:
            csv_writer = csv.writer(csv_file)
            csv_writer.writerow(["Tijd (s)", "pH", "Voltage (V)", "Cumulatief volume (ml)"])

            try:
                ser = serial.Serial(SERIAL_PORT, BAUDRATE, timeout=1)
                print(f"[DEBUG] Seriële poort geopend: {SERIAL_PORT}")
            except Exception as e:
                print(f"❌ Kan seriële poort niet openen: {e}")
                ser = None
                return  # Stop deze thread

            time.sleep(2)
            start_time = time.time()
            next_update_time = start_time


            while True:
                if ser.in_waiting:
                    raw = ser.readline()
                    try:
                        value = raw.decode('utf-8').strip()
                        root.after(0, lambda v=value: append_serial_text(f"📥 {v}\n"))

                        now = time.time() - start_time

                        match = ph_voltage_pattern.search(value)
                        if match:
                            ph = float(match.group(1))
                            voltage = float(match.group(2))
                            now = time.time()

                            if now >= next_update_time:
                                tijd_in_minuten = (now - start_time) / 60.0

                                ph_data.append(ph)
                                time_stamps.append(tijd_in_minuten)
                                volume_data.append(cumulatief_volume)

                                csv_writer.writerow([f"{tijd_in_minuten:.2f}", f"{ph:.2f}", f"{voltage:.3f}", f"{cumulatief_volume:.4f}"])
                                csv_file.flush()

                                root.after(0, lambda: label_live_ph.config(text=f"Laatste pH: {ph:.2f}"))
                                root.after(0, lambda: label_live_voltage.config(text=f"Laatste voltage: {voltage:.3f} V"))
                                root.after(0, update_plot)

                                next_update_time += UPDATE_INTERVAL_S


                        elif pomp_start_pattern.search(value):
                            cumulatief_volume += volume_per_pomp
                            print(f"🚰 Pomp gestart: +{volume_per_pomp:.4f} ml → totaal: {cumulatief_volume:.4f} ml")

                    except UnicodeDecodeError:
                        pass

                time.sleep(0.05)  # belangrijk: geef CPU en GUI ademruimte

    except Exception as e:
        print(f"❌ Seriële fout: {e}")
    finally:
        if ser and ser.is_open:
            ser.close()

# === Systeem activeren / deactiveren ===
systeem_actief = False  # Beginstatus: uit



# === Start alles ===
threading.Thread(target=serial_read_thread, daemon=True).start()
root.mainloop()
