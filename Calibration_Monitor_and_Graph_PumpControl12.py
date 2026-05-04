import tkinter as tk
from tkinter import ttk
import serial
import serial.tools.list_ports
import threading
import queue
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import time

# === Queue voor logs en data ===
log_queue = queue.Queue()
data_queue = queue.Queue()

# === Seriële instellingen ===
BAUDRATE = 9600
ser = None
stop_thread = False

# === Data buffers voor grafiek ===
timestamps = []
ph_values = []
volumes = []

# === Vind Arduino poort ===
def find_arduino_port():
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        if "Arduino" in p.description or "CH340" in p.description:
            return p.device
    if ports:
        return ports[0].device
    return None

# === Seriële uitlees-thread ===
def serial_read_thread():
    global ser
    port = find_arduino_port()
    if not port:
        log_queue.put("❌ Geen seriële poort gevonden!\n")
        return

    try:
        ser = serial.Serial(port, BAUDRATE, timeout=1)
        log_queue.put(f"✅ Verbonden met {port}\n")
        while not stop_thread:
            if ser.in_waiting > 0:
                line = ser.readline().decode(errors="ignore").strip()
                if line:
                    log_queue.put(line + "\n")
                    if line.startswith("pH:"):
                        try:
                            parts = line.replace("pH:", "").replace("V:", "").split()
                            pH = float(parts[0])
                            V = float(parts[1])
                            data_queue.put((time.time(), pH, V))
                        except Exception:
                            pass
    except Exception as e:
        log_queue.put(f"❌ Seriële fout: {e}\n")

# === Log uitlezen naar GUI ===
def drain_log_queue():
    while not log_queue.empty():
        line = log_queue.get_nowait()
        text_log.insert(tk.END, line)
        text_log.see(tk.END)
    root.after(100, drain_log_queue)

# === Grafiek updaten ===
def update_plot():
    while not data_queue.empty():
        t, pH, V = data_queue.get_nowait()
        timestamps.append(t)
        ph_values.append(pH)
        volumes.append(V)

    ax1.clear()
    ax2.clear()

    ax1.plot(timestamps, ph_values, label="pH", color="blue")
    ax2.plot(timestamps, volumes, label="Voltage", color="green")

    ax1.set_ylabel("pH-waarde")
    ax2.set_ylabel("Voltage (V)")
    ax1.set_xlabel("Tijd (s)")

    ax1.legend(loc="upper left")
    ax2.legend(loc="upper right")

    canvas.draw()
    root.after(1000, update_plot)

# === Commando sturen naar Arduino ===
def send_command(cmd):
    if ser and ser.is_open:
        ser.write((cmd + "\n").encode())
        log_queue.put(f"➡️ Verstuurd: {cmd}\n")
    else:
        log_queue.put("⚠️ Geen seriële verbinding actief!\n")

# === Knoppen-acties ===
def start_regeling():
    send_command("ACTIEF:1")

def stop_regeling():
    send_command("ACTIEF:0")

def vernieuw_grafiek():
    timestamps.clear()
    ph_values.clear()
    volumes.clear()
    log_queue.put("🔄 Grafiek geleegd.\n")

# === GUI bouwen ===
root = tk.Tk()
root.title("pH-regeling met Arduino")

# Bovenbalk met knoppen
frame_buttons = ttk.Frame(root)
frame_buttons.pack(pady=5)

btn_start = ttk.Button(frame_buttons, text="Start regeling", command=start_regeling)
btn_start.grid(row=0, column=0, padx=5)

btn_stop = ttk.Button(frame_buttons, text="Stop regeling", command=stop_regeling)
btn_stop.grid(row=0, column=1, padx=5)

btn_clear = ttk.Button(frame_buttons, text="Vernieuw grafiek", command=vernieuw_grafiek)
btn_clear.grid(row=0, column=2, padx=5)

# Matplotlib figuur
fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(6, 5))
canvas = FigureCanvasTkAgg(fig, master=root)
canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

# Log venster
text_log = tk.Text(root, height=10)
text_log.pack(fill=tk.BOTH, expand=True)

# Start threads
threading.Thread(target=serial_read_thread, daemon=True).start()
root.after(100, drain_log_queue)
root.after(1000, update_plot)

root.protocol("WM_DELETE_WINDOW", root.quit)
root.mainloop()

stop_thread = True
if ser and ser.is_open:
    ser.close()

