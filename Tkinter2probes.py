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
import board, busio
import adafruit_ads1x15.ads1115 as ADS
from adafruit_ads1x15.analog_in import AnalogIn
from gpiozero import RGBLED
from time import sleep

# === LED setup ===
led = RGBLED(red=17, green=27, blue=22, active_high=True)


def set_led_color(r, g, b):
    """Stel de LED-kleur in met RGB-waarden tussen 0 en 1."""
    led.color = (r, g, b)
    
# LED uit bij start van app  
set_led_color(0, 0, 0)   # LED uit bij start van app

# Startkleur = systeem niet actief (groen)
set_led_color(0, 1, 0)
stop_threads = False
sensor_thread = None

# === Configuraties ===
SENSOR_PORT = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'
SENSOR_BAUD = 9600
POMP_PORT = "/dev/ttyAMA0"
POMP_BAUD = 9600
POMP_ADDR = "1"

spuit_volume_ml = 1.0
spuit_lengte_mm = 60.0
infusion_rate_ul_hr = 1000.0
UPDATE_INTERVAL_S = 2
HYSTERESE = 0.05  # 0.05 pH marge (~0.7%)

# ADS1115 setup
i2c = busio.I2C(board.SCL, board.SDA)
ads = ADS.ADS1115(i2c)
ads.gain = 1  # ±4.096 V
chan_a0 = AnalogIn(ads, 0)  # sensor 1
chan_a1 = AnalogIn(ads, 1)  # sensor 2

# Regex
ph_voltage_pattern = re.compile(r"pH:\s*(-?\d+\.\d+)\s+V:\s*(-?\d+\.\d+)")

# Hulpfuncties
def bereken_spuit_diameter(volume_ml, lengte_mm):
    volume_mm3 = volume_ml * 1000.0
    straal = math.sqrt(volume_mm3 / (math.pi * lengte_mm))
    return 2 * straal

def bereken_volume_per_pompactie(rate_ul_hr, pompduur_s):
    return (rate_ul_hr * pompduur_s) / 3600000.0

spuit_diameter_mm = bereken_spuit_diameter(spuit_volume_ml, spuit_lengte_mm)
duur_pompactie_s = 5.0
volume_per_pomp = bereken_volume_per_pompactie(infusion_rate_ul_hr, duur_pompactie_s)

# Data
ph_data, time_stamps, volume_data = [], [], []
cumulatief_volume = 0.0
start_time, next_update_time = None, None


# Buffers voor gemiddelden (moeten bestaan vóór thread start)
ph_buffer1, ph_buffer2 = [], []
voltage_buffer1, voltage_buffer2 = [], []

# Logbuffer
log_queue = deque(maxlen=5000)

# CSV globals
csv_filename, csv_file, csv_writer = None, None, None

# Kalibratie
cal_voltage = [0.0, 1.5, 0.0]   # default bij pH 7 = 1.5 V
cal_ph = [4.0, 7.0, 10.0]
slope = -5.69
intercept = 21.58
kalibratieKlaar = False

# === GUI Setup ===
root = tk.Tk()
root.title("💧 Titron Interface")

# --- Kalibratie ---
frame_calib = tk.LabelFrame(root, text="Calibration")
frame_calib.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)

entry_ph4 = tk.Entry(frame_calib)
entry_ph7 = tk.Entry(frame_calib)
entry_ph10 = tk.Entry(frame_calib)

entry_ph7.insert(0, "1.5")  # standaard waarde voor pH 7

for i, entry in enumerate([entry_ph4, entry_ph7, entry_ph10]):
    entry.grid(row=i, column=1)
labels = ["pH4 voltage:", "pH7 voltage:", "pH10 voltage:"]
for i, label in enumerate(labels):
    tk.Label(frame_calib, text=label).grid(row=i, column=0)

def apply_calibration():
    global slope, intercept, kalibratieKlaar
    try:
        cal_voltage[0] = float(entry_ph4.get())
        cal_voltage[1] = float(entry_ph7.get())
        cal_voltage[2] = float(entry_ph10.get())
    except ValueError:
        messagebox.showerror("Fout", "Voer geldige getallen in!")
        return
    slope, intercept = np.polyfit(cal_voltage, cal_ph, 1)
    kalibratieKlaar = True
    log_queue.append(f"✅ Kalibratie toegepast: slope={slope:.3f}, intercept={intercept:.3f}")

tk.Button(frame_calib, text="Apply calibration", command=apply_calibration).grid(row=3, column=0, columnspan=2, pady=5)

# --- CSV instellingen ---
frame_csv = tk.LabelFrame(root, text="CSV-file settings")
frame_csv.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)
tk.Label(frame_csv, text="Filename:").grid(row=0, column=0, padx=5, pady=5)
entry_bestandsnaam = tk.Entry(frame_csv)
entry_bestandsnaam.insert(0, "experiment")
entry_bestandsnaam.grid(row=0, column=1, padx=5, pady=5)

# --- Drempelwaarde ---
frame_thresh = tk.LabelFrame(root, text="threshold pH")
frame_thresh.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)
entry_drempel = tk.Entry(frame_thresh)
entry_drempel.insert(0, "7.00")
entry_drempel.grid(row=0, column=1)
tk.Label(frame_thresh, text="pH threshfold:").grid(row=0, column=0)

ph_drempelwaarde = 7.0
def verstuur_drempel():
    global ph_drempelwaarde
    try:
        ph_drempelwaarde = float(entry_drempel.get())
        log_queue.append(f"✅ Drempelwaarde ingesteld op {ph_drempelwaarde:.2f} pH")
    except ValueError:
        messagebox.showerror("Fout", "Voer een geldige drempelwaarde in!")
tk.Button(frame_thresh, text="Verstuur drempelwaarde", command=verstuur_drempel).grid(row=1, column=0, columnspan=2, pady=5)

# --- Pompinstellingen ---
frame_pomp = tk.LabelFrame(root, text="Pump settings")
frame_pomp.pack(side=tk.TOP, fill=tk.X, padx=10, pady=10)
slider_pompduur = tk.Scale(frame_pomp, from_=1, to=10, orient=tk.HORIZONTAL, length=200)
slider_pauzeduur = tk.Scale(frame_pomp, from_=1, to=10, orient=tk.HORIZONTAL, length=200)
slider_pompduur.set(5); slider_pauzeduur.set(5)
tk.Label(frame_pomp, text="Pump duration (s):").grid(row=0, column=0, sticky="w")
slider_pompduur.grid(row=0, column=1)
tk.Label(frame_pomp, text="Pause (s):").grid(row=1, column=0, sticky="w")
slider_pauzeduur.grid(row=1, column=1)

# --- Live display ---
frame_live = tk.Frame(root); frame_live.pack(pady=5)
label_live_ph = tk.Label(frame_live, text="Last pH: --", font=('Arial', 12)); label_live_ph.pack()
label_live_voltage = tk.Label(frame_live, text="Last voltage: --", font=('Arial', 12)); label_live_voltage.pack()
label_live_volume = tk.Label(frame_live, text="Total added volume: 0.0000 ml", font=('Arial', 12))
label_live_volume.pack()


# --- Monitor ---
frame_monitor = tk.Frame(root); frame_monitor.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)
scrollbar = tk.Scrollbar(frame_monitor); scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
text_monitor = tk.Text(frame_monitor, height=10, yscrollcommand=scrollbar.set, wrap='none')
text_monitor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
scrollbar.config(command=text_monitor.yview)
def append_serial_text(text):
    text_monitor.insert(tk.END, text); text_monitor.see(tk.END)

# Logdrain
def drain_log_queue():
    if log_queue:
        chunk = [log_queue.popleft() for _ in range(min(200, len(log_queue)))]
        append_serial_text("\n".join(chunk) + "\n")
    root.after(100, drain_log_queue)

# --- Plot ---
fig, ax1 = plt.subplots(); ax2 = ax1.twinx()
ax1.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
ax2.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
line_ph, = ax1.plot([], [], 'b-', label="pH")
line_volume, = ax2.plot([], [], 'g--', label="Cumulatief volume (ml)")
ax1.set_title("Live pH en toegevoegd volume"); ax1.set_xlabel("Tijd (min)")
ax1.set_ylabel("pH"); ax2.set_ylabel("Volume (ml)")
fig.legend(loc="upper right")
frame_plot_container = tk.Frame(root); frame_plot_container.pack(fill=tk.BOTH, expand=True)
frame_button = tk.Frame(frame_plot_container); frame_button.pack(side=tk.TOP, fill=tk.X, pady=10)
frame_plot = tk.Frame(frame_plot_container); frame_plot.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
canvas = FigureCanvasTkAgg(fig, master=frame_plot); canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

def update_plot():
    line_ph.set_data(time_stamps, ph_data)
    line_volume.set_data(time_stamps, volume_data)
    ax1.relim(); ax1.autoscale_view(); ax2.relim(); ax2.autoscale_view()
    canvas.draw_idle()

# --- Seriële pomppoort éénmalig openen ---
try:
    pompser = serial.Serial(
        port=POMP_PORT,
        baudrate=POMP_BAUD,
        bytesize=serial.EIGHTBITS,
        parity=serial.PARITY_NONE,
        stopbits=serial.STOPBITS_TWO,
        timeout=1
    )
    log_queue.append(f"✅ Pomp seriële poort geopend op {POMP_PORT}")
except Exception as e:
    log_queue.append(f"❌ Kan pomp seriële poort niet openen: {e}")
    pompser = None

# --- Functies voor pomp ---
def stuur_pomp_commando(cmd):
    if pompser and pompser.is_open:
        try:
            pompser.write(cmd.encode())
            time.sleep(0.2)
            resp = pompser.read(64)
            log_queue.append(f"📤 Pomp cmd: {cmd.strip()} -> {resp}")
        except Exception as e:
            log_queue.append(f"❌ Pomp fout: {e}")


def pomp_start():
    stuur_pomp_commando(f"{POMP_ADDR}RUN\r")
    time.sleep(0.1)
    stuur_pomp_commando("\r")  # Harvard PHD2000 vereist

def pomp_stop():
    stuur_pomp_commando(f"{POMP_ADDR}STP\r")
    time.sleep(0.1)
    stuur_pomp_commando("\r")

# --- Knoppen ---
systeem_actief = False
def toggle_systeem():
    global systeem_actief
    if systeem_actief:
        pomp_stop(); append_serial_text("🔴 Pompregeling gedeactiveerd\n")
        knop_toggle_systeem.config(text="🟢 Start system"); systeem_actief = False
        set_led_color(0, 1, 0)  # Groen: systeem uit
    else:
        append_serial_text("🟢 Pompregeling geactiveerd\n")
        knop_toggle_systeem.config(text="🔴 Stop system"); systeem_actief = True
        set_led_color(0, 0, 1)  # Blauw: systeem actief
knop_toggle_systeem = tk.Button(frame_button, text="🟢 Start system", command=toggle_systeem)
knop_toggle_systeem.pack(pady=5)

def start_nieuwe_grafiek():
    global start_time, ph_data, time_stamps, volume_data, cumulatief_volume, next_update_time
    global csv_file, csv_writer, csv_filename
    ph_data.clear(); time_stamps.clear(); volume_data.clear()
    cumulatief_volume = 0.0
    start_time = time.time(); next_update_time = start_time
    if csv_file: csv_file.close()
    naam_input = entry_bestandsnaam.get().strip() or "meting"
    timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = os.path.expanduser("~/ph_logs"); os.makedirs(log_dir, exist_ok=True)
    csv_filename = os.path.join(log_dir, f"{naam_input}_{timestamp_str}.csv")
    csv_file = open(csv_filename, mode='w', newline=''); csv_writer = csv.writer(csv_file)
    csv_writer.writerow(["Tijd (uren)", "pH", "Voltage (V)", "Cumulatief volume (ml)"])
    line_ph.set_data([], []); line_volume.set_data([], [])
    ax1.relim(); ax1.autoscale_view(); ax2.relim(); ax2.autoscale_view(); canvas.draw_idle()
    append_serial_text(f"🔄 Nieuwe grafiek gestart → logging naar {csv_filename}\n")
    label_live_ph.config(text="Laatste pH: --"); label_live_voltage.config(text="Laatste voltage: --")
    label_live_volume.config(text="Totaal toegevoegd volume: 0.0000 ml")
tk.Button(frame_button, text="🟢 Start nieuwe grafiek", command=start_nieuwe_grafiek).pack()

# --- Sensor thread ---
pomp_bezig = False; pomp_eindtijd = 0
pauze_bezig = False; pauze_eindtijd = 0

# --- Sensor/ADC thread ---
def sensor_read_thread():
    global cumulatief_volume, start_time, next_update_time, ph_drempelwaarde
    global pomp_bezig, pomp_eindtijd, pauze_bezig, pauze_eindtijd
    global csv_writer, csv_file, stop_threads

    print("[THREAD] sensor_read_thread gestart")
    start_time = time.time()
    next_update_time = start_time

    try:
        while not stop_threads:
            try:
                # === Lees ADC en bereken pH ===
                voltage1 = chan_a0.voltage
                voltage2 = chan_a1.voltage

                ph1 = slope * voltage1 + intercept if kalibratieKlaar else -5.69 * voltage1 + 15
                ph2 = slope * voltage2 + intercept if kalibratieKlaar else -5.69 * voltage2 + 15
                # Voeg toe aan buffer voor gemiddelde
                voltage_buffer1.append(voltage1)
                voltage_buffer2.append(voltage2)

                ph_buffer1.append(ph1)
                ph_buffer2.append(ph2)

                # Beperk buffergrootte (veiligheidsmaatregel, max 50 metingen)
                if len(ph_buffer) > 50:
                    ph_buffer.pop(0)
                    voltage_buffer.pop(0)

                nu = time.time()
                pompduur = slider_pompduur.get()
                pauzeduur = slider_pauzeduur.get()

                # === LED-status bij inactiviteit ===
                if not systeem_actief:
                    set_led_color(0, 1, 0)  # Groen: systeem uit

                # === Pompregeling ===
                if systeem_actief:
                    if not pomp_bezig and not pauze_bezig and ph < ph_drempelwaarde - HYSTERESE:
                        pomp_start()
                        pomp_bezig = True
                        pomp_eindtijd = nu + pompduur
                        volume_ml = bereken_volume_per_pompactie(infusion_rate_ul_hr, pompduur)
                        cumulatief_volume += volume_ml
                        log_queue.append(f"⚠️ Pomp gestart, volume toegevoegd: {volume_ml:.4f} ml")
                        set_led_color(1, 1, 1)  # Wit: pomp draait
                    elif pomp_bezig:
                    # Stop als pompduur voorbij is OF pH inmiddels boven drempel is
                        if nu >= pomp_eindtijd or ph >= ph_drempelwaarde + HYSTERESE:
                            pomp_stop()
                            pomp_bezig = False
                            pauze_bezig = True
                            pauze_eindtijd = nu + pauzeduur
                            log_queue.append(f"⏸️ Pomp gestopt (pH={ph:.2f}), pauze gestart")
                            set_led_color(0, 0, 1)  # Blauw: systeem actief, pomp uit
                    elif pauze_bezig and nu >= pauze_eindtijd:
                        pauze_bezig = False
                        log_queue.append("▶️ Pauze voorbij, wacht op nieuwe trigger")

                # === Logging & grafiekupdate ===
                if csv_writer and nu >= next_update_time and ph_buffer:
                    tijd_in_uren = (nu - start_time) / 3600.0

                    # Bereken gemiddelde waarden van de buffer
                    gem_ph1 = sum(ph_buffer1) / len(ph_buffer1)
                    gem_ph2 = sum(ph_buffer2) / len(ph_buffer2)

                    gem_voltage1 = sum(voltage_buffer1) / len(voltage_buffer1)
                    gem_voltage2 = sum(voltage_buffer2) / len(voltage_buffer2)

                    # Sla data op voor grafiek
                    ph_data.append(gem_ph)
                    
                    time_stamps.append(tijd_in_uren)
                    volume_data.append(cumulatief_volume)

                    # Schrijf naar CSV
                    csv_writer.writerow([
                        f"{tijd_in_uren:.3f}",
                        f"{gem_ph:.3f}",
                        f"{gem_voltage:.3f}",
                        f"{cumulatief_volume:.4f}"
                    ])
                    csv_file.flush()

                    # Update GUI-elementen (in main thread)
                    root.after(0, lambda ph=gem_ph: label_live_ph.config(text=f"Laatste pH: {ph:.3f}"))
                    root.after(0, lambda v=gem_voltage: label_live_voltage.config(text=f"Laatste voltage: {v:.3f} V"))
                    root.after(0, lambda vol=cumulatief_volume: label_live_volume.config(
                    text=f"Totaal toegevoegd volume: {vol:.4f} ml"))
                    root.after(0, update_plot)

                    # Reset buffers voor volgende seconde
                    ph_buffer.clear()
                    voltage_buffer.clear()

                    next_update_time += UPDATE_INTERVAL_S

                # korte sleep om CPU te sparen en snelle shutdown mogelijk te maken
                time.sleep(0.1)

            except Exception as inner_e:
                # log naar console + monitor zodat je het ziet
                print("[THREAD] Fout in sensor loop:", inner_e)
                log_queue.append(f"❌ Fout in sensor loop: {inner_e}")
                # geef een korte pauze zodat het geen tight loop wordt
                time.sleep(0.5)

    except Exception as e_outer:
        print("[THREAD] Onverwachte fout in sensor_read_thread:", e_outer)
        log_queue.append(f"❌ Onverwachte fout in sensor_read_thread: {e_outer}")

    finally:
        print("[THREAD] sensor_read_thread gaan stoppen en cleanup doen")
        log_queue.append("✅ Sensor thread netjes gestopt.")

            
# kleine delay zodat thread netjes kan stoppen
    time.sleep(0.05)

# Start threads en GUI
# --- Netjes afsluiten bij sluiten van het venster ---
def afsluiten():
    global stop_threads, sensor_thread
    print("Programma wordt afgesloten...")

    # Stop de thread
    stop_threads = True
    if sensor_thread and sensor_thread.is_alive():
        print("Wachten op sensor thread om te stoppen...")
        sensor_thread.join(timeout=3)
        if sensor_thread.is_alive():
            print("Sensor thread is nog alive na timeout.")
        else:
            print("Sensor thread is gestopt.")

    # LED uit en GPIO vrijgeven
    try:
        set_led_color(0, 0, 0)
        led.close()
        print("LED afgesloten")
    except Exception as e:
        print(f"Fout tijdens LED afsluiten: {e}")

    # I2C netjes stoppen (indien beschikbaar)
    try:
        if hasattr(i2c, "deinit"):
            i2c.deinit()
            print("I2C deinitialized")
    except Exception as e:
        print(f"Fout tijdens I2C deinit: {e}")

    # Seriële pomppoort sluiten
    try:
        if 'pompser' in globals() and pompser and getattr(pompser, 'is_open', False):
            pompser.close()
            print("Pomp serial gesloten")
    except Exception as e:
        print(f"Fout bij sluiten pompser: {e}")

    # GUI afsluiten
    try:
        root.destroy()
        print("Tkinter destroyed")
    except Exception as e:
        print(f"Fout bij root.destroy(): {e}")

    print("Applicatie volledig afgesloten.")

# =============================
# Thread en GUI starten
# =============================
# 1️⃣ Sensor-thread (één keer)
sensor_thread = threading.Thread(target=sensor_read_thread, daemon=True)
sensor_thread.start()

# 2️⃣ Koppel afsluitfunctie aan sluiten venster
root.protocol("WM_DELETE_WINDOW", afsluiten)

# 3️⃣ Start log-drain
root.after(100, drain_log_queue)

# 4️⃣ Start GUI loop
root.mainloop()
