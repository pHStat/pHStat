import tkinter as tk
from tkinter import ttk, messagebox
import threading, serial, time, re, csv, os, math
from datetime import datetime
from collections import deque
import matplotlib
matplotlib.use('TkAgg')
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.ticker as mticker

# === Regex patterns ===
set_pompdur_pattern = re.compile(r"SET:POMPDUR:(\d+)")
set_pauzedur_pattern = re.compile(r"SET:PAUZEDUR:(\d+)")
pump_start_token = re.compile(r"^PUMP:START:(\d+)")
pump_stop_token  = re.compile(r"^POMP:STOP:(\d+)")
ph_voltage_pattern = re.compile(r"pH:\s*(-?\d+\.\d+)\s+V:\s*(-?\d+\.\d+)")
pomp_start_pattern = re.compile(r"pH.*pomp starten", re.IGNORECASE)

# === Configuraties ===
SERIAL_PORT = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'  # pas aan indien nodig
BAUDRATE = 9600
ser = None

# === Syringe global parameters ===
spuit_lengte_mm  = 60.0
spuit_volume_ml  = 10.0
mm_per_s         = 0.5
cumulatief_volume = 0.0

# === Data storage for plot/logging ===
ph_data, time_stamps, volume_data = [], [], []
log_queue = deque(maxlen=5000)
start_time = None
next_update_time = None

# === CSV logging setup ===
timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
log_dir = os.path.expanduser("~/ph_logs"); os.makedirs(log_dir, exist_ok=True)
csv_filename = os.path.join(log_dir, f"ph_spuit_log_{timestamp_str}.csv")

# === GUI root ===
root = tk.Tk(); root.title("💧 pHStat + Spuitpomp Monitor")

# === Syringe settings panel ===
frame_syringe = tk.LabelFrame(root, text="Spuit Instellingen")
frame_syringe.pack(side=tk.TOP, fill="x", padx=10, pady=5)
entry_len = ttk.Entry(frame_syringe); entry_len.insert(0,str(spuit_lengte_mm))
entry_vol = ttk.Entry(frame_syringe); entry_vol.insert(0,str(spuit_volume_ml))
entry_spd = ttk.Entry(frame_syringe); entry_spd.insert(0,str(mm_per_s))
ttk.Label(frame_syringe,text="Lengte (mm):").grid(row=0,column=0,sticky="w"); entry_len.grid(row=0,column=1)
ttk.Label(frame_syringe,text="Volume (ml):").grid(row=1,column=0,sticky="w"); entry_vol.grid(row=1,column=1)
ttk.Label(frame_syringe,text="Snelheid (mm/s):").grid(row=2,column=0,sticky="w"); entry_spd.grid(row=2,column=1)

def apply_syringe_settings():
    global spuit_lengte_mm, spuit_volume_ml, mm_per_s
    try:
        spuit_lengte_mm = float(entry_len.get())
        spuit_volume_ml = float(entry_vol.get())
        mm_per_s = float(entry_spd.get())
        log_queue.append(f"⚙️ Syringe updated → {spuit_lengte_mm} mm, {spuit_volume_ml} ml, {mm_per_s} mm/s")
    except:
        messagebox.showerror("Fout", "Ongeldige waarden voor spuit!")
ttk.Button(frame_syringe,text="Toepassen",command=apply_syringe_settings).grid(row=3,column=0,columnspan=2)

# Cumulative volume label
total_label_var = tk.StringVar(value="Totaal: 0.0000 ml")
ttk.Label(frame_syringe,textvariable=total_label_var, font=("Arial",12,"bold")).grid(row=4,column=0,columnspan=2,pady=5)

# === Calibration frame ===
frame_calib = tk.LabelFrame(root, text="Kalibratie")
frame_calib.pack(side=tk.TOP, fill=tk.X, padx=10, pady=5)
entry_ph4 = tk.Entry(frame_calib); entry_ph7 = tk.Entry(frame_calib); entry_ph10 = tk.Entry(frame_calib)
tk.Label(frame_calib, text="pH4 voltage:").grid(row=0, column=0); entry_ph4.grid(row=0, column=1)
tk.Label(frame_calib, text="pH7 voltage:").grid(row=1, column=0); entry_ph7.grid(row=1, column=1)
tk.Label(frame_calib, text="pH10 voltage:").grid(row=2, column=0); entry_ph10.grid(row=2, column=1)

def send_calibration():
    try:
        v4=float(entry_ph4.get()); v7=float(entry_ph7.get()); v10=float(entry_ph10.get())
    except: messagebox.showerror("Fout","Vul geldige getallen in!"); return
    def calib_thread():
        global ser
        try:
            if ser is None or not ser.is_open:
                root.after(0, lambda: messagebox.showwarning("Waarschuwing","Seriële poort niet open")); return
            for cmd in (f"CAL:4:{v4}\n",f"CAL:7:{v7}\n",f"CAL:10:{v10}\n","CAL:APPLY\n"):
                ser.write(cmd.encode()); time.sleep(0.2)
            root.after(0, lambda: append_serial_text("✅ Kalibratie verzonden\n"))
        except Exception as e:
            root.after(0, lambda: messagebox.showerror("Fout",str(e)))
    threading.Thread(target=calib_thread,daemon=True).start()
tk.Button(frame_calib,text="Verstuur kalibratie",command=send_calibration).grid(row=3,column=0,columnspan=2,pady=5)

# === Threshold frame ===
frame_thresh=tk.LabelFrame(root,text="Drempelwaarde pH"); frame_thresh.pack(side=tk.TOP,fill=tk.X,padx=10,pady=5)
entry_drempel=tk.Entry(frame_thresh); entry_drempel.insert(0,"7.00"); entry_drempel.grid(row=0,column=1)
tk.Label(frame_thresh,text="pH drempel:").grid(row=0,column=0)
def verstuur_drempel():
    try: drempel=float(entry_drempel.get())
    except: messagebox.showerror("Fout","Onjuiste waarde!"); return
    def drempel_thread():
        try:
            if ser is None or not ser.is_open:
                root.after(0, lambda: append_serial_text(f"⚠️ (Sim) DREMPEL:{drempel:.2f}\n")); return
            ser.write(f"DREMPEL:{drempel:.2f}\n".encode()); time.sleep(0.2)
            root.after(0, lambda: append_serial_text(f"✅ Drempel {drempel:.2f} verzonden\n"))
        except Exception as e: root.after(0, lambda: messagebox.showerror("Fout",str(e)))
    threading.Thread(target=drempel_thread,daemon=True).start()
tk.Button(frame_thresh,text="Verstuur drempel",command=verstuur_drempel).grid(row=0,column=2,padx=5)

# === Pump settings frame ===
frame_pomp=tk.LabelFrame(root,text="Pompinstellingen"); frame_pomp.pack(side=tk.TOP,fill=tk.X,padx=10,pady=10)
slider_pompduur=tk.Scale(frame_pomp,from_=1,to=10,orient="horizontal",length=200); slider_pompduur.set(5)
slider_pauzeduur=tk.Scale(frame_pomp,from_=1,to=10,orient="horizontal",length=200); slider_pauzeduur.set(5)
tk.Label(frame_pomp,text="Pompduur (s):").grid(row=0,column=0,sticky="w"); slider_pompduur.grid(row=0,column=1)
tk.Label(frame_pomp,text="Pauzeduur (s):").grid(row=1,column=0,sticky="w"); slider_pauzeduur.grid(row=1,column=1)
def verstuur_pompinstellingen():
    pompduur=slider_pompduur.get(); pauzeduur=slider_pauzeduur.get()
    def pomp_thread():
        try:
            if ser is None or not ser.is_open:
                root.after(0, lambda: append_serial_text(f"⚠️ (Sim) POMP {pompduur}s PAUZE {pauzeduur}s\n")); return
            for cmd in (f"POMPDUR:{pompduur}\n",f"PAUZEDUR:{pauzeduur}\n"):
                ser.write(cmd.encode()); time.sleep(0.2)
            root.after(0, lambda: append_serial_text(f"✅ Verzonden POMP {pompduur}s, PAUZE {pauzeduur}s\n"))
        except Exception as e: root.after(0, lambda: messagebox.showerror("Fout",str(e)))
    threading.Thread(target=pomp_thread,daemon=True).start()
tk.Button(frame_pomp,text="Verstuur instellingen",command=verstuur_pompinstellingen).grid(row=2,column=0,columnspan=2,pady=5)

# === Live pH labels ===
frame_live=tk.Frame(root); frame_live.pack(pady=5)
label_live_ph=tk.Label(frame_live,text="Laatste pH: --",font=("Arial",12)); label_live_ph.pack()
label_live_voltage=tk.Label(frame_live,text="Laatste voltage: --",font=("Arial",12)); label_live_voltage.pack()

# === Serial Monitor box ===
frame_monitor=tk.Frame(root); frame_monitor.pack(fill="both",expand=True,padx=10,pady=5)
scrollbar=tk.Scrollbar(frame_monitor); scrollbar.pack(side="right",fill="y")
text_monitor=tk.Text(frame_monitor,height=1,yscrollcommand=scrollbar.set,wrap="none"); text_monitor.pack(side="left",fill="both",expand=True)
scrollbar.config(command=text_monitor.yview)
def append_serial_text(txt): text_monitor.insert(tk.END,txt); text_monitor.see(tk.END)

# === Plot ===
#fig,ax1=plt.subplots(); ax2=ax1.twinx()

fig, ax1 = plt.subplots(figsize=(6, 3))  # hoogte kleiner dan standaard
ax2 = ax1.twinx()


line_ph,=ax1.plot([],[],"b-",label="pH")
line_volume,=ax2.plot([],[],"g--",label="Volume ml")
ax1.set_xlabel("Tijd (min)"); ax1.set_ylabel("pH"); ax2.set_ylabel("Volume (ml)")
fig.legend(loc="upper right")

canvas=FigureCanvasTkAgg(fig,master=root); canvas.get_tk_widget().pack(fill="both",expand=True)

#canvas.get_tk_widget().pack(fill="x", expand=False, ipadx=0, ipady=0)
canvas.get_tk_widget().pack(fill="x", expand=False)
canvas.get_tk_widget().config(height=200)  # hoogte in pixels


# === System toggle ===
systeem_actief=False
def toggle_systeem():
    global systeem_actief
    try:
        if ser is None or not ser.is_open: messagebox.showerror("Fout","Geen seriële poort"); return
        if systeem_actief:
            ser.write(b"ACTIEF:0\n"); append_serial_text("🔴 Gestopt\n"); knop_toggle.config(text="🟢 Start systeem"); systeem_actief=False
        else:
            ser.write(b"ACTIEF:1\n"); append_serial_text("🟢 Gestart\n"); knop_toggle.config(text="🔴 Stop systeem"); systeem_actief=True
            try: drempel=float(entry_drempel.get()); ser.write(f"DREMPEL:{drempel:.2f}\n".encode())
            except: append_serial_text("⚠️ Geen geldige drempel")
    except Exception as e: messagebox.showerror("Fout",str(e))
frame_btn=tk.Frame(root); frame_btn.pack()
knop_toggle=tk.Button(frame_btn,text="🟢 Start systeem",command=toggle_systeem); knop_toggle.pack(pady=5)

# === Update plot ===
def update_plot():
    line_ph.set_data(time_stamps,ph_data); line_volume.set_data(time_stamps,volume_data)
    ax1.relim(); ax1.autoscale_view(); ax2.relim(); ax2.autoscale_view()
    total_label_var.set(f"Totaal: {cumulatief_volume:.4f} ml")
    canvas.draw_idle()

# === Serial thread ===
def serial_read_thread():
    global ser,cumulatief_volume,start_time,next_update_time
    try:
        with open(csv_filename,"w",newline="") as f:
            writer=csv.writer(f); writer.writerow(["Tijd (min)","pH","Voltage (V)","Volume (ml)"])
            try:
                ser=serial.Serial(SERIAL_PORT,BAUDRATE,timeout=1)
            except Exception as e:
                log_queue.append(f"❌ Kan seriële poort niet openen: {e}"); return
            time.sleep(2); start_time=time.time(); next_update_time=start_time
            while True:
                if ser.in_waiting:
                    raw=ser.readline().decode("utf-8","ignore").strip()
                    if raw: log_queue.append(f"📥 {raw}")
                    now=time.time()

                    # Pump STOP → compute volume from syringe settings
                    m=pump_stop_token.search(raw)
                    if m:
                        duur_ms=int(m.group(1)); duur_s=duur_ms/1000.0
                        vol_ul_per_mm=(spuit_volume_ml*1000)/spuit_lengte_mm
                        slag_mm=duur_s*mm_per_s
                        delta_ml=(slag_mm*vol_ul_per_mm)/1000.0
                        cumulatief_volume+=delta_ml
                        log_queue.append(f"🧪 +{delta_ml:.4f} ml (duur {duur_s:.2f}s) → totaal {cumulatief_volume:.4f} ml")

                    # pH detection
                    mp=ph_voltage_pattern.search(raw)
                    if mp:
                        ph=float(mp.group(1)); volt=float(mp.group(2))
                        if now>=next_update_time:
                            mins=(now-start_time)/60.0; ph_data.append(ph); time_stamps.append(mins); volume_data.append(cumulatief_volume)
                            writer.writerow([f"{mins:.2f}",f"{ph:.3f}",f"{volt:.3f}",f"{cumulatief_volume:.4f}"]); f.flush()
                            root.after(0, lambda ph=ph: label_live_ph.config(text=f"Laatste pH: {ph:.3f}"))
                            root.after(0, lambda v=volt: label_live_voltage.config(text=f"Laatste voltage: {v:.3f} V"))
                            root.after(0, update_plot)
                            next_update_time+=1
                time.sleep(0.01)
    except Exception as e: log_queue.append(f"❌ Thread error: {e}")

# === Log updater ===
def drain_log_queue():
    if log_queue:
        chunk=[]
        while log_queue: chunk.append(log_queue.popleft())
        append_serial_text("\n".join(chunk)+"\n")
    root.after(200,drain_log_queue)

# Start threads
threading.Thread(target=serial_read_thread,daemon=True).start()
root.after(200,drain_log_queue)
root.mainloop()
