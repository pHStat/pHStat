import customtkinter as ctk
import tkinter as tk
import matplotlib.ticker as mticker
import matplotlib.pyplot as plt
from tkinter import messagebox
import threading
import serial
import time
import csv
import os
import math
from datetime import datetime
from collections import deque

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

# Oude sensor via ADS1115 blijft op I2C
# Als de ADS1115 nog niet is aangesloten, mag de GUI toch starten.
try:
    import board
    import busio
    import adafruit_ads1x15.ads1115 as ADS
    from adafruit_ads1x15.analog_in import AnalogIn
except Exception:
    board = None
    busio = None
    ADS = None
    AnalogIn = None

# Atlas EZO-pH direct via I2C
import smbus

import numpy as np

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 16
})

# Fixed pH axis formatting
PH_AXIS_FORMATTER = mticker.FormatStrFormatter('%.3f')

# =========================
# APP THEME
# =========================
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

# =========================
# CONFIG
# =========================
UPDATE_INTERVAL_S = 2
HYSTERESE = 0.05

# Pompen blijven via UART/serial
POMP_PORT = "/dev/ttyAMA0"
POMP_BAUD = 9600

# Atlas EZO-pH I2C adres: i2cdetect toont 63 hex = 0x63
ATLAS_PH_ADDR = 0x63

# Syringe / pump assumptions
SPUIT_VOLUME_ML = 1.0
SPUIT_LENGTE_MM = 60.0
INFUSION_RATE_UL_HR = 1000.0

# CSV/logs
LOG_DIR = os.path.expanduser("~/ph_logs")
os.makedirs(LOG_DIR, exist_ok=True)

# =========================
# HELPERS
# =========================
def bereken_spuit_diameter(volume_ml, lengte_mm):
    volume_mm3 = volume_ml * 1000.0
    straal = math.sqrt(volume_mm3 / (math.pi * lengte_mm))
    return 2 * straal

def bereken_volume_per_pompactie(rate_ul_hr, pompduur_s):
    return (rate_ul_hr * pompduur_s) / 3600000.0

SPUIT_DIAMETER_MM = bereken_spuit_diameter(SPUIT_VOLUME_ML, SPUIT_LENGTE_MM)

# =========================
# HARDWARE SETUP
# =========================
# Atlas gebruikt smbus op dezelfde I2C bus.
atlas_bus = smbus.SMBus(1)

# Oude ADS1115 is optioneel: kanaal 2 werkt pas zodra hij aangesloten is.
i2c = None
ads = None
chan_a0 = None

try:
    if board is not None and busio is not None and ADS is not None and AnalogIn is not None:
        i2c = busio.I2C(board.SCL, board.SDA)
        ads = ADS.ADS1115(i2c)
        ads.gain = 1
        chan_a0 = AnalogIn(ads, 0)
except Exception as e:
    # Nog geen log_queue beschikbaar op dit punt; fout wordt later in kanaal 2 getoond.
    ads = None
    chan_a0 = None

# =========================
# ATLAS EZO-PH READ FUNCTION
# =========================
def read_atlas_ph(address=ATLAS_PH_ADDR):
    """
    Reads Atlas Scientific EZO-pH via I2C.
    Returns: (ph, error)
      - ph: float or None
      - error: None or string
    """
    try:
        # Send only ASCII 'R'
        atlas_bus.write_byte(address, ord("R"))
        time.sleep(1.0)  # Atlas needs time after the R command

        data = atlas_bus.read_i2c_block_data(address, 0x00, 32)
        status = data[0]

        if status == 1:
            text = "".join(chr(x) for x in data[1:] if 32 <= x <= 126)
            text = text.strip()
            return float(text), None

        if status == 2:
            return None, "Atlas syntax error"
        if status == 254:
            return None, "Atlas still processing"
        if status == 255:
            return None, "Atlas no data"

        return None, f"Atlas unknown status code: {status}"

    except Exception as e:
        return None, str(e)


def send_atlas_command(command, address=ATLAS_PH_ADDR, delay_s=1.3):
    """
    Sends a text command to Atlas EZO over I2C and returns (response, error).
    Example command: 'Cal,mid,7.00'

    Important: for multi-character commands, the first character is sent as the
    SMBus command byte and the rest as the data block. This avoids sending a
    leading 0x00 byte, which Atlas may reject.
    """
    try:
        if not command:
            return None, "Empty Atlas command"

        raw = [ord(c) for c in command]
        if len(raw) == 1:
            atlas_bus.write_byte(address, raw[0])
        else:
            atlas_bus.write_i2c_block_data(address, raw[0], raw[1:])

        time.sleep(delay_s)
        data = atlas_bus.read_i2c_block_data(address, 0x00, 32)
        status = data[0]
        response = "".join(chr(x) for x in data[1:] if 32 <= x <= 126).strip()

        if status == 1:
            return response or "*OK", None
        if status == 2:
            return response, "Atlas syntax error"
        if status == 254:
            return response, "Atlas still processing"
        if status == 255:
            return response, "Atlas no data"

        return response, f"Atlas unknown status code: {status}"

    except Exception as e:
        return None, str(e)

# =========================
# GLOBAL STATE
# =========================
stop_threads = False
sensor_thread = None
systeem_actief = False

# Voorkomt dat de GUI-reset en sensor-thread tegelijk dezelfde lijsten aanpassen.
data_lock = threading.Lock()

log_queue = deque(maxlen=5000)

csv_file = None
csv_writer = None
csv_filename = None
start_time = None
next_update_time = None

# Kanaal 1 = Atlas EZO-pH via I2C
# Kanaal 2 = oude pH sensor via ADS1115 A0
channels = {
    "ch1": {
        "name": "Kanaal 1 - Atlas EZO-pH",
        "sensor_type": "atlas",
        "i2c_addr": ATLAS_PH_ADDR,
        "addr": "1",   # pomp-adres
        "threshold": 7.00,
        "pump_duration": 5.0,
        "pause_duration": 5.0,
        "pomp_bezig": False,
        "pomp_eindtijd": 0.0,
        "pomp_starttijd": None,
        "pauze_bezig": False,
        "pauze_eindtijd": 0.0,
        "cumulatief_volume": 0.0,
        "ph_buffer": [],
        "voltage_buffer": [],
        "ph_data": [],
        "volume_data": [],
        "last_ph": None,
        "last_voltage": None,

        # Atlas geeft al pH terug. Deze kalibratie wordt bij Atlas niet gebruikt.
        "cal_voltage": [0.0, 1.5, 0.0],
        "cal_ph": [4.0, 7.0, 10.0],
        "slope": -5.69,
        "intercept": 15.0,
        "calibrated": False,

        # Pulse PID pump control
        "control_mode": "PID",
        "Kp": 2.0,
        "Ki": 0.0,
        "Kd": 0.0,
        "pid_integral": 0.0,
        "pid_last_error": 0.0,
        "pid_last_time": None,
        "min_pump_duration": 0.2,
        "max_pump_duration": 5.0,
    },
    "ch2": {
        "name": "Kanaal 2 - Oude sensor ADS1115",
        "sensor_type": "ads1115",
        "chan": chan_a0,
        "addr": "2",   # pomp-adres
        "threshold": 7.00,
        "pump_duration": 5.0,
        "pause_duration": 5.0,
        "pomp_bezig": False,
        "pomp_eindtijd": 0.0,
        "pomp_starttijd": None,
        "pauze_bezig": False,
        "pauze_eindtijd": 0.0,
        "cumulatief_volume": 0.0,
        "ph_buffer": [],
        "voltage_buffer": [],
        "ph_data": [],
        "volume_data": [],
        "last_ph": None,
        "last_voltage": None,

        # Kalibratie voor oude sensor via ADC
        "cal_voltage": [0.0, 1.5, 0.0],
        "cal_ph": [4.0, 7.0, 10.0],
        "slope": -5.69,
        "intercept": 15.0,
        "calibrated": False,

        # Pulse PID pump control
        "control_mode": "PID",
        "Kp": 2.0,
        "Ki": 0.0,
        "Kd": 0.0,
        "pid_integral": 0.0,
        "pid_last_error": 0.0,
        "pid_last_time": None,
        "min_pump_duration": 0.2,
        "max_pump_duration": 5.0,
    }
}

time_stamps = []

# =========================
# PH READ ABSTRACTION
# =========================
def read_ph_channel(ch):
    """
    Retourneert: (ph, voltage, error)
    - Atlas: voltage = None, ph direct van Atlas
    - ADS1115: voltage gemeten, ph berekend met kalibratie
    """
    if ch["sensor_type"] == "atlas":
        ph, err = read_atlas_ph(ch.get("i2c_addr", ATLAS_PH_ADDR))
        return ph, None, err

    if ch["sensor_type"] == "ads1115":
        try:
            if ch.get("chan") is None:
                return None, None, "ADS1115 niet aangesloten of niet gevonden"
            voltage = ch["chan"].voltage
            if ch["calibrated"]:
                ph = ch["slope"] * voltage + ch["intercept"]
            else:
                ph = -5.69 * voltage + 15
            return ph, voltage, None
        except Exception as e:
            return None, None, str(e)

    return None, None, f"Onbekend sensortype: {ch.get('sensor_type')}"

# =========================
# PID CONTROL
# =========================
def bereken_pid_pompduur(ch, ph, now):
    """
    Pulse-PID control.
    Returns pump duration in seconds.
    Only doses when pH is below the setpoint.
    """
    setpoint = ch["threshold"]
    error = setpoint - ph

    if error <= 0:
        ch["pid_integral"] = 0.0
        ch["pid_last_error"] = error
        ch["pid_last_time"] = now
        return 0.0

    last_time = ch.get("pid_last_time")
    dt = UPDATE_INTERVAL_S if last_time is None else max(now - last_time, 0.001)
    ch["pid_last_time"] = now

    ch["pid_integral"] += error * dt
    # Anti-windup
    ch["pid_integral"] = max(min(ch["pid_integral"], 20.0), -20.0)

    derivative = (error - ch.get("pid_last_error", 0.0)) / dt
    ch["pid_last_error"] = error

    output = (
        ch["Kp"] * error +
        ch["Ki"] * ch["pid_integral"] +
        ch["Kd"] * derivative
    )

    if output <= 0:
        return 0.0

    return max(ch["min_pump_duration"], min(output, ch["max_pump_duration"]))

# =========================
# SERIAL PUMP SETUP
# =========================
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

def stuur_pomp_commando(addr, cmd):
    if pompser and pompser.is_open:
        try:
            full_cmd = f"{addr}{cmd}\r"
            pompser.write(full_cmd.encode())
            time.sleep(0.2)
            resp = pompser.read(64)
            log_queue.append(f"📤 {full_cmd.strip()} -> {resp}")
        except Exception as e:
            log_queue.append(f"❌ Pomp fout ({addr}): {e}")

def pomp_start(addr):
    stuur_pomp_commando(addr, "RUN")
    time.sleep(0.1)
    if pompser and pompser.is_open:
        try:
            pompser.write(b"\r")
        except Exception:
            pass

def pomp_stop(addr):
    stuur_pomp_commando(addr, "STP")
    time.sleep(0.1)
    if pompser and pompser.is_open:
        try:
            pompser.write(b"\r")
        except Exception:
            pass

# =========================
# GUI
# =========================
class PHApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("💧 pHStat - Atlas + ADS1115 Dashboard")
        self.geometry("1500x900")
        self.minsize(1200, 800)

        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)

        self.channel_widgets = {}
        self.atlas_cal_values = deque(maxlen=10)
        self.atlas_selected_cal = None

        self._build_topbar()
        self._build_main_tabs()

        self.after(100, self.drain_log_queue)
        self.protocol("WM_DELETE_WINDOW", self.afsluiten)

    def _build_topbar(self):
        self.topbar = ctk.CTkFrame(self)
        self.topbar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(12, 6))
        self.topbar.grid_columnconfigure((0, 1, 2, 3, 4, 5), weight=1)

        self.status_label = ctk.CTkLabel(
            self.topbar, text="System: OFF", font=ctk.CTkFont(size=22, weight="bold")
        )
        self.status_label.grid(row=0, column=0, padx=12, pady=12, sticky="w")

        self.btn_toggle = ctk.CTkButton(
            self.topbar, text="Start System", command=self.toggle_systeem, width=160
        )
        self.btn_toggle.grid(row=0, column=1, padx=12, pady=12)

        self.btn_new_graph = ctk.CTkButton(
            self.topbar, text="New Session / CSV", command=self.start_nieuwe_grafiek, width=180
        )
        self.btn_new_graph.grid(row=0, column=2, padx=12, pady=12)

        self.entry_bestandsnaam = ctk.CTkEntry(self.topbar, placeholder_text="filename")
        self.entry_bestandsnaam.insert(0, "experiment")
        self.entry_bestandsnaam.grid(row=0, column=3, padx=12, pady=12, sticky="ew")

        self.last_update_label = ctk.CTkLabel(self.topbar, text="Last update: --")
        self.last_update_label.grid(row=0, column=4, padx=12, pady=12)

        self.serial_status_label = ctk.CTkLabel(
            self.topbar,
            text="Pump serial: OK" if pompser else "Pump serial: ERROR"
        )
        self.serial_status_label.grid(row=0, column=5, padx=12, pady=12)

    def _build_main_tabs(self):
        self.main_tabs = ctk.CTkTabview(self)
        self.main_tabs.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=12, pady=6)

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

        tab_dashboard = self.main_tabs.add("Dashboard")
        tab_cal1 = self.main_tabs.add("Kalibratie K1")
        tab_cal2 = self.main_tabs.add("Kalibratie K2")
        tab_system = self.main_tabs.add("Systeem")

        self._build_dashboard_tab(tab_dashboard)
        self._build_calibration_page(tab_cal1, "ch1")
        self._build_calibration_page(tab_cal2, "ch2")
        self._build_system_tab(tab_system)

    def _build_dashboard_tab(self, parent):
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=0)
        parent.grid_rowconfigure(2, weight=1)
        parent.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(parent, corner_radius=10, height=36)
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(2, 2))
        header.grid_propagate(False)

        ctk.CTkLabel(
            header,
            text="pHStat Dashboard",
            font=ctk.CTkFont(size=18, weight="bold")
        ).place(relx=0.5, rely=0.5, anchor="center")

        # Removed dashboard status badge for cleaner header

        cards_frame = ctk.CTkFrame(parent, fg_color="transparent")
        cards_frame.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))
        cards_frame.grid_columnconfigure((0, 1), weight=1)

        self.dashboard_cards = {}

        for idx, ch_key in enumerate(["ch1", "ch2"]):
            ch = channels[ch_key]

            card = ctk.CTkFrame(cards_frame, corner_radius=20)
            card.grid(row=0, column=idx, sticky="nsew", padx=8, pady=0)
            card.grid_columnconfigure((0, 1), weight=1)

            ctk.CTkLabel(
                card,
                text=ch["name"],
                font=ctk.CTkFont(size=20, weight="bold")
            ).grid(row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(16, 8))

            lbl_ph = ctk.CTkLabel(
                card,
                text="--.--",
                font=ctk.CTkFont(size=54, weight="bold")
            )
            lbl_ph.grid(row=1, column=0, columnspan=2, sticky="n", padx=18, pady=(10, 0))

            # Removed subtitle for cleaner dashboard

            lbl_vol = ctk.CTkLabel(
                card,
                text="0.0000 ml",
                font=ctk.CTkFont(size=34, weight="bold")
            )
            lbl_vol.grid(row=2, column=0, columnspan=2, sticky="n", padx=18, pady=(0, 8))

            target_label = ctk.CTkLabel(
                card,
                text=f"Channel {idx + 1} - Target pH",
                font=ctk.CTkFont(size=15, weight="bold")
            )
            target_label.grid(row=3, column=0, columnspan=2, sticky="n", padx=18, pady=(4, 2))

            entry_target = ctk.CTkEntry(card, width=90, justify="center")
            entry_target.insert(0, f"{ch['threshold']:.2f}")
            entry_target.grid(row=4, column=0, columnspan=2, sticky="n", padx=18, pady=(0, 6))

            btn_target = ctk.CTkButton(
                card,
                text="Apply target",
                width=110,
                command=lambda ck=ch_key, e=entry_target: self.set_threshold(ck, e)
            )
            btn_target.grid(row=5, column=0, columnspan=2, sticky="n", padx=18, pady=(0, 10))

            # Removed subtitle for cleaner dashboard

            badge_frame = ctk.CTkFrame(card, fg_color="transparent")
            badge_frame.grid(row=6, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 8))
            badge_frame.grid_columnconfigure((0, 1), weight=1)

            lbl_pump = ctk.CTkLabel(
                badge_frame,
                text="",
                width=1,
                height=1,
                font=ctk.CTkFont(size=1)
            )
            lbl_pump.grid(row=0, column=0, sticky="w")

            lbl_cal = ctk.CTkLabel(
                badge_frame,
                text="",
                width=1,
                height=1,
                font=ctk.CTkFont(size=1)
            )
            lbl_cal.grid(row=0, column=1, sticky="e")

            self.dashboard_cards[ch_key] = {
                "label_ph": lbl_ph,
                "label_volume": lbl_vol,
                "label_pump": lbl_pump,
                "label_cal": lbl_cal,
                "entry_target": entry_target,
            }

        graph_cards = ctk.CTkFrame(parent, fg_color="transparent")
        graph_cards.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 16))
        graph_cards.grid_columnconfigure((0, 1), weight=1)
        graph_cards.grid_rowconfigure(0, weight=1)

        graph_card_1 = ctk.CTkFrame(graph_cards, corner_radius=20)
        graph_card_1.grid(row=0, column=0, sticky="nsew", padx=8, pady=0)
        graph_card_1.grid_rowconfigure(1, weight=1)
        graph_card_1.grid_columnconfigure(0, weight=1)

        # Minimal clean graph header for channel 1

        graph_inner_1 = ctk.CTkFrame(graph_card_1, fg_color="transparent")
        graph_inner_1.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        graph_inner_1.grid_rowconfigure(0, weight=1)
        graph_inner_1.grid_columnconfigure(0, weight=1)

        self.fig_ch1 = Figure(figsize=(6, 4.8), dpi=100)
        self.fig_ch1.patch.set_facecolor("#2b2b2b")

        self.ax_ch1_ph = self.fig_ch1.add_subplot(111)
        self.ax_ch1_vol = self.ax_ch1_ph.twinx()

        self.ax_ch1_ph.set_facecolor("#2b2b2b")
        self.ax_ch1_ph.set_xlabel("Time (hours)")
        self.ax_ch1_ph.set_ylabel("pH")
        self.ax_ch1_ph.yaxis.set_major_formatter(PH_AXIS_FORMATTER)
        self.ax_ch1_vol.set_ylabel("Volume (mL)")
        self.ax_ch1_ph.set_ylim(0, 14)
        self.ax_ch1_ph.grid(False)

        for spine in self.ax_ch1_ph.spines.values():
            spine.set_alpha(0.25)
        for spine in self.ax_ch1_vol.spines.values():
            spine.set_alpha(0.25)

        self.line_ch1_ph, = self.ax_ch1_ph.plot([], [], color="#4A90E2", linewidth=2.6, label="pH")
        self.line_ch1_vol, = self.ax_ch1_vol.plot([], [], color="#ffffff", linewidth=2.2, alpha=0.9, label="Volume")

        legend_ph = self.ax_ch1_ph.legend(loc="upper left", frameon=False)
        legend_vol = self.ax_ch1_vol.legend(loc="upper right", frameon=False)
        for text in legend_ph.get_texts() + legend_vol.get_texts():
            text.set_color("white")
            text.set_fontsize(10)
            text.set_alpha(0.85)

        self.ax_ch1_ph.set_xlabel("Tijd (uren)", color="white", fontweight="bold", fontsize=11)
        self.ax_ch1_ph.set_ylabel("pH", color="white", fontweight="bold", fontsize=11)
        self.ax_ch1_vol.set_ylabel("Volume (ml)", color="white", fontweight="bold", fontsize=11)
        self.ax_ch1_ph.tick_params(axis="x", colors="white", labelsize=10)
        self.ax_ch1_ph.tick_params(axis="y", colors="white", labelsize=11)
        self.ax_ch1_vol.tick_params(axis="y", colors="white", labelsize=11)

        self.fig_ch1.tight_layout()
        self.canvas_ch1 = FigureCanvasTkAgg(self.fig_ch1, master=graph_inner_1)
        self.canvas_ch1.get_tk_widget().grid(row=0, column=0, sticky="nsew")

        graph_card_2 = ctk.CTkFrame(graph_cards, corner_radius=20)
        graph_card_2.grid(row=0, column=1, sticky="nsew", padx=8, pady=0)
        graph_card_2.grid_rowconfigure(1, weight=1)
        graph_card_2.grid_columnconfigure(0, weight=1)

        # Minimal clean graph header for channel 2

        graph_inner_2 = ctk.CTkFrame(graph_card_2, fg_color="transparent")
        graph_inner_2.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        graph_inner_2.grid_rowconfigure(0, weight=1)
        graph_inner_2.grid_columnconfigure(0, weight=1)

        self.fig_ch2 = Figure(figsize=(6, 4.8), dpi=100)
        self.fig_ch2.patch.set_facecolor("#2b2b2b")

        self.ax_ch2_ph = self.fig_ch2.add_subplot(111)
        self.ax_ch2_vol = self.ax_ch2_ph.twinx()

        self.ax_ch2_ph.set_facecolor("#2b2b2b")
        self.ax_ch2_ph.set_xlabel("Time (hours)")
        self.ax_ch2_ph.set_ylabel("pH")
        self.ax_ch2_ph.yaxis.set_major_formatter(PH_AXIS_FORMATTER)
        self.ax_ch2_vol.set_ylabel("Volume (mL)")
        self.ax_ch2_ph.set_ylim(0, 14)
        self.ax_ch2_ph.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.2f'))
        self.ax_ch2_vol.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
        self.ax_ch2_ph.grid(True, alpha=0.18, linewidth=0.8)

        for spine in self.ax_ch2_ph.spines.values():
            spine.set_alpha(0.25)
        for spine in self.ax_ch2_vol.spines.values():
            spine.set_alpha(0.25)

        self.line_ch2_ph, = self.ax_ch2_ph.plot([], [], linewidth=2.6, label="pH")
        self.line_ch2_vol, = self.ax_ch2_vol.plot([], [], linewidth=1.6, alpha=0.85, label="Volume")
        self.ax_ch2_ph.legend(loc="upper left", frameon=False)
        self.ax_ch2_vol.legend(loc="upper right", frameon=False)

        self.fig_ch2.tight_layout()
        self.canvas_ch2 = FigureCanvasTkAgg(self.fig_ch2, master=graph_inner_2)
        self.canvas_ch2.get_tk_widget().grid(row=0, column=0, sticky="nsew")

    def _build_calibration_page(self, parent, ch_key):
        ch = channels[ch_key]

        if ch["sensor_type"] == "atlas":
            self._build_atlas_calibration_page(parent, ch_key)
            return

        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(parent)
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=20)

        ctk.CTkLabel(
            header,
            text=f"Kalibratie {ch['name']}",
            font=ctk.CTkFont(size=28, weight="bold")
        ).pack(anchor="w", padx=20, pady=(20, 8))

        if ch["sensor_type"] == "atlas":
            help_text = "Atlas geeft direct pH via I2C. Kalibreer Atlas bij voorkeur met Atlas-commando's. Deze voltage-kalibratie wordt voor kanaal 1 niet gebruikt."
        else:
            help_text = "Voer hier de gemeten spanning in bij pH 4, pH 7 en pH 10 voor deze oude ADC-probe."

        ctk.CTkLabel(header, text=help_text).pack(anchor="w", padx=20, pady=(0, 20))

        body = ctk.CTkFrame(parent)
        body.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 20))
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)

        left = ctk.CTkFrame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))

        right = ctk.CTkFrame(body)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0))

        live_voltage = ctk.CTkLabel(left, text="Huidige spanning\n--", font=ctk.CTkFont(size=30, weight="bold"))
        live_voltage.pack(padx=20, pady=(30, 20))

        live_ph = ctk.CTkLabel(left, text="Berekende pH\n--", font=ctk.CTkFont(size=24))
        live_ph.pack(padx=20, pady=20)

        status = ctk.CTkLabel(left, text="Kalibratie: niet toegepast")
        status.pack(padx=20, pady=20)

        entry_ph4 = ctk.CTkEntry(right, placeholder_text="Voltage bij pH 4")
        entry_ph7 = ctk.CTkEntry(right, placeholder_text="Voltage bij pH 7")
        entry_ph10 = ctk.CTkEntry(right, placeholder_text="Voltage bij pH 10")

        entry_ph7.insert(0, "1.5")

        ctk.CTkLabel(right, text="pH 4").pack(anchor="w", padx=20, pady=(30, 4))
        entry_ph4.pack(fill="x", padx=20, pady=(0, 12))

        ctk.CTkLabel(right, text="pH 7").pack(anchor="w", padx=20, pady=(8, 4))
        entry_ph7.pack(fill="x", padx=20, pady=(0, 12))

        ctk.CTkLabel(right, text="pH 10").pack(anchor="w", padx=20, pady=(8, 4))
        entry_ph10.pack(fill="x", padx=20, pady=(0, 20))

        ctk.CTkButton(
            right,
            text="Kalibratie toepassen",
            command=lambda: self.apply_channel_calibration(ch_key)
        ).pack(fill="x", padx=20, pady=(10, 10))

        ctk.CTkButton(
            right,
            text="Kalibratie resetten",
            fg_color="#444444",
            hover_color="#555555",
            command=lambda: self.reset_channel_calibration(ch_key)
        ).pack(fill="x", padx=20, pady=(0, 20))

        if ch["sensor_type"] == "atlas":
            entry_ph4.configure(state="disabled")
            entry_ph7.configure(state="disabled")
            entry_ph10.configure(state="disabled")

        if not hasattr(self, "calibration_widgets"):
            self.calibration_widgets = {}

        self.calibration_widgets[ch_key] = {
            "entry_ph4": entry_ph4,
            "entry_ph7": entry_ph7,
            "entry_ph10": entry_ph10,
            "label_voltage": live_voltage,
            "label_ph": live_ph,
            "label_status": status,
        }

    def _build_atlas_calibration_page(self, parent, ch_key):
        ch = channels[ch_key]

        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(parent)
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(12, 10))

        ctk.CTkLabel(
            header,
            text=f"Calibration {ch['name']}",
            font=ctk.CTkFont(size=28, weight="bold")
        ).pack(anchor="w", padx=20, pady=(16, 6))

        ctk.CTkLabel(
            header,
            text="Place the probe in the selected buffer. When the pH is stable, Apply calibration becomes available."
        ).pack(anchor="w", padx=20, pady=(0, 16))

        body = ctk.CTkFrame(parent)
        body.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 20))
        body.grid_columnconfigure((0, 1), weight=1)
        body.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10), pady=0)
        left.grid_columnconfigure(0, weight=1)

        right = ctk.CTkFrame(body)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0), pady=0)
        right.grid_columnconfigure(0, weight=1)

        live_ph = ctk.CTkLabel(
            left,
            text="Current pH--.---",
            font=ctk.CTkFont(size=40, weight="bold")
        )
        live_ph.pack(padx=20, pady=(30, 12))

        stability = ctk.CTkLabel(
            left,
            text="Stability: waiting for data",
            font=ctk.CTkFont(size=20, weight="bold")
        )
        stability.pack(padx=20, pady=12)

        spread = ctk.CTkLabel(left, text="Range over last 10 samples: --")
        spread.pack(padx=20, pady=8)

        selected = ctk.CTkLabel(left, text="Selected buffer: none")
        selected.pack(padx=20, pady=8)

        warning_label = ctk.CTkLabel(
            left,
            text="",
            corner_radius=14,
            padx=16,
            pady=10,
            font=ctk.CTkFont(size=18, weight="bold")
        )
        warning_label.pack(padx=20, pady=(12, 8), fill="x")

        ctk.CTkLabel(
            right,
            text="Select calibration buffer",
            font=ctk.CTkFont(size=22, weight="bold")
        ).pack(anchor="w", padx=20, pady=(30, 16))

        btn_mid = ctk.CTkButton(
            right,
            text="Select pH 7.00 (mid)",
            command=lambda: self.select_atlas_calibration("mid", 7.00)
        )
        btn_mid.pack(fill="x", padx=20, pady=8)

        btn_low = ctk.CTkButton(
            right,
            text="Select pH 4.00 (low)",
            command=lambda: self.select_atlas_calibration("low", 4.00)
        )
        btn_low.pack(fill="x", padx=20, pady=8)

        btn_high = ctk.CTkButton(
            right,
            text="Select pH 10.00 (high)",
            command=lambda: self.select_atlas_calibration("high", 10.00)
        )
        btn_high.pack(fill="x", padx=20, pady=8)

        apply_btn = ctk.CTkButton(
            right,
            text="Apply calibration",
            state="disabled",
            command=self.apply_atlas_calibration
        )
        apply_btn.pack(fill="x", padx=20, pady=(24, 8))

        clear_btn = ctk.CTkButton(
            right,
            text="Clear Atlas calibration",
            fg_color="#444444",
            hover_color="#555555",
            command=self.clear_atlas_calibration
        )
        clear_btn.pack(fill="x", padx=20, pady=8)

        status = ctk.CTkLabel(right, text="Atlas calibration status: --")
        status.pack(anchor="w", padx=20, pady=(24, 8))

        if not hasattr(self, "calibration_widgets"):
            self.calibration_widgets = {}

        self.calibration_widgets[ch_key] = {
            "label_ph": live_ph,
            "label_stability": stability,
            "label_spread": spread,
            "label_selected": selected,
            "label_warning": warning_label,
            "button_apply": apply_btn,
            "label_status": status,
        }

    def select_atlas_calibration(self, cal_type, value):
        self.atlas_selected_cal = {"type": cal_type, "value": value}
        self.atlas_cal_values.clear()
        if hasattr(self, "calibration_widgets") and "ch1" in self.calibration_widgets:
            self.calibration_widgets["ch1"]["label_selected"].configure(
                text=f"Selected buffer: pH {value:.2f} ({cal_type})"
            )
            self.calibration_widgets["ch1"]["button_apply"].configure(state="disabled")
            self.calibration_widgets["ch1"]["label_stability"].configure(text="Stability: waiting for stable readings")
            if "label_warning" in self.calibration_widgets["ch1"]:
                self.calibration_widgets["ch1"]["label_warning"].configure(
                    text="",
                    fg_color="transparent"
                )
        log_queue.append(f"Selected Atlas calibration buffer: pH {value:.2f} ({cal_type})")

    def update_atlas_calibration_ui(self):
        if not hasattr(self, "calibration_widgets") or "ch1" not in self.calibration_widgets:
            return

        w = self.calibration_widgets["ch1"]
        last_ph = channels["ch1"].get("last_ph")

        if last_ph is None:
            w["label_ph"].configure(text="Current pH--.---")
            w["label_stability"].configure(text="Stability: waiting for data")
            w["label_spread"].configure(text="Range over last 10 samples: --")
            w["button_apply"].configure(state="disabled")
            return

        self.atlas_cal_values.append(last_ph)
        w["label_ph"].configure(text=f"Current pH{last_ph:.3f}")

        MIN_SAMPLES = 5
        STABILITY_WINDOW = 5
        STABILITY_LIMIT = 0.020
        BUFFER_LIMIT = 0.4

        if len(self.atlas_cal_values) < MIN_SAMPLES:
            w["label_stability"].configure(
                text=f"Stability: collecting samples ({len(self.atlas_cal_values)}/{MIN_SAMPLES})"
            )
            w["label_spread"].configure(text="Range: --")
            if "label_warning" in w:
                w["label_warning"].configure(text="", fg_color="transparent")
            w["button_apply"].configure(state="disabled")
            return

        values = list(self.atlas_cal_values)
        recent = values[-STABILITY_WINDOW:]
        ph_range = max(recent) - min(recent)
        measured_ph = sum(recent) / len(recent)
        stable = ph_range <= STABILITY_LIMIT

        w["label_spread"].configure(text=f"Range over last {len(recent)} samples: {ph_range:.3f} pH")

        if not stable:
            w["label_stability"].configure(text="Stability: not stable yet")
            if "label_warning" in w:
                w["label_warning"].configure(text="", fg_color="transparent")
            w["button_apply"].configure(state="disabled")
            return

        w["label_stability"].configure(text="Stability: STABLE")

        if self.atlas_selected_cal is None:
            if "label_warning" in w:
                w["label_warning"].configure(
                    text="Select a calibration buffer.",
                    fg_color="#444444",
                    text_color="white"
                )
            w["button_apply"].configure(state="disabled")
            return

        target_ph = float(self.atlas_selected_cal["value"])
        difference = abs(measured_ph - target_ph)

        if difference > BUFFER_LIMIT:
            if "label_warning" in w:
                w["label_warning"].configure(
                    text=(
                        f"⚠ Wrong buffer selected"
                        f"Measured pH: {measured_ph:.3f}    "
                        f"Selected buffer: pH {target_ph:.2f}"
                    ),
                    fg_color="#7a2e2e",
                    text_color="white"
                )
            w["button_apply"].configure(state="disabled")
            return

        if "label_warning" in w:
            w["label_warning"].configure(
                text=(
                    f"✓ Buffer matches"
                    f"Measured pH: {measured_ph:.3f}    "
                    f"Selected buffer: pH {target_ph:.2f}"
                ),
                fg_color="#2e6f40",
                text_color="white"
            )
        w["button_apply"].configure(state="normal")

    def apply_atlas_calibration(self):
        if self.atlas_selected_cal is None:
            messagebox.showwarning(
                "Calibration",
                "Select pH 7, pH 4, or pH 10 first."
            )
            return

        values = list(self.atlas_cal_values)[-5:]
        if len(values) < 5:
            messagebox.showwarning(
                "Calibration",
                "Wait until the pH reading is stable first."
            )
            return

        cal_type = self.atlas_selected_cal["type"]
        target_ph = float(self.atlas_selected_cal["value"])
        measured_ph = sum(values) / len(values)
        ph_range = max(values) - min(values)
        difference = abs(measured_ph - target_ph)

        if ph_range > 0.020:
            messagebox.showwarning(
                "Not stable",
                f"Range over last 5 samples = {ph_range:.3f} pH"
                "Wait until the pH reading is stable."
            )
            return

        if difference > 0.4:
            messagebox.showwarning(
                "Wrong buffer?",
                f"Measured pH = {measured_ph:.3f}"
                f"Selected buffer = pH {target_ph:.2f}"
                "Selected calibration buffer does not match the measured pH."
            )
            return

        command = f"Cal,{cal_type},{target_ph:.2f}"
        response, err = send_atlas_command(command)

        if err:
            messagebox.showerror(
                "Atlas calibration error",
                f"{err}Response: {response}"
            )
            log_queue.append(f"❌ Atlas calibration failed: {command} -> {err}, {response}")
            return

        log_queue.append(f"✅ Atlas calibration applied: {command} -> {response}")

        if hasattr(self, "calibration_widgets") and "ch1" in self.calibration_widgets:
            self.calibration_widgets["ch1"]["label_status"].configure(
                text=f"Atlas calibration applied: {command}"
            )
            self.calibration_widgets["ch1"]["button_apply"].configure(state="disabled")
            if "label_warning" in self.calibration_widgets["ch1"]:
                self.calibration_widgets["ch1"]["label_warning"].configure(
                    text="",
                    fg_color="transparent"
                )

        self.atlas_cal_values.clear()
        messagebox.showinfo(
            "Atlas calibration",
            f"Calibration applied:{command}"
        )

    def clear_atlas_calibration(self):
        if not messagebox.askyesno("Clear Atlas calibration", "Clear all Atlas calibration points?"):
            return

        response, err = send_atlas_command("Cal,clear")
        if err:
            messagebox.showerror("Atlas calibration error", f"{err}Response: {response}")
            log_queue.append(f"❌ Atlas calibration clear failed: {err}, {response}")
            return

        log_queue.append(f"↩️ Atlas calibration cleared -> {response}")
        if hasattr(self, "calibration_widgets") and "ch1" in self.calibration_widgets:
            self.calibration_widgets["ch1"]["label_status"].configure(text="Atlas calibration cleared")
        self.atlas_cal_values.clear()
        messagebox.showinfo("Atlas calibration", "Atlas calibration cleared.")

    def apply_channel_calibration(self, ch_key):
        ch = channels[ch_key]

        if ch["sensor_type"] == "atlas":
            messagebox.showinfo(
                "Atlas kalibratie",
                "Kanaal 1 gebruikt Atlas EZO-pH. Kalibreer deze met Atlas-commando's, niet met voltage-kalibratie."
            )
            return

        w = self.calibration_widgets[ch_key]

        try:
            v4 = float(w["entry_ph4"].get())
            v7 = float(w["entry_ph7"].get())
            v10 = float(w["entry_ph10"].get())
        except ValueError:
            messagebox.showerror("Fout", f"Voer geldige kalibratiewaarden in voor {ch['name']}.")
            return

        ch["cal_voltage"] = [v4, v7, v10]
        ch["slope"], ch["intercept"] = np.polyfit(ch["cal_voltage"], ch["cal_ph"], 1)
        ch["calibrated"] = True

        w["label_status"].configure(
            text=f"Kalibratie actief\nslope={ch['slope']:.3f}, intercept={ch['intercept']:.3f}"
        )

        log_queue.append(
            f"✅ {ch['name']} gekalibreerd: slope={ch['slope']:.3f}, intercept={ch['intercept']:.3f}"
        )

    def reset_channel_calibration(self, ch_key):
        ch = channels[ch_key]
        ch["slope"] = -5.69
        ch["intercept"] = 15.0
        ch["calibrated"] = False

        w = self.calibration_widgets[ch_key]
        w["label_status"].configure(text="Kalibratie: gereset naar standaard")

        log_queue.append(f"↩️ {ch['name']} kalibratie gereset")

    def _build_system_tab(self, parent):
        parent.grid_columnconfigure(0, weight=1)

        frame = ctk.CTkFrame(parent)
        frame.pack(fill="both", expand=True, padx=20, pady=20)

        ctk.CTkLabel(
            frame,
            text="System",
            font=ctk.CTkFont(size=28, weight="bold")
        ).pack(anchor="w", padx=20, pady=(20, 10))

        ctk.CTkLabel(frame, text="CSV filename").pack(anchor="w", padx=20, pady=(10, 4))

        self.system_entry_bestandsnaam = ctk.CTkEntry(frame, placeholder_text="filename")
        self.system_entry_bestandsnaam.insert(0, "experiment")
        self.system_entry_bestandsnaam.pack(fill="x", padx=20, pady=(0, 12))

        ctk.CTkLabel(frame, text=f"Pomp serial: {'OK' if pompser else 'FOUT'}").pack(anchor="w", padx=20, pady=10)
        ctk.CTkLabel(frame, text=f"Atlas adres: 0x{ATLAS_PH_ADDR:02X}").pack(anchor="w", padx=20, pady=10)
        ctk.CTkLabel(frame, text=f"Log directory: {LOG_DIR}").pack(anchor="w", padx=20, pady=10)

    def set_threshold(self, ch_key, entry):
        try:
            value = float(entry.get())
            if value < 0 or value > 14:
                raise ValueError

            channels[ch_key]["threshold"] = value
            log_queue.append(
                f"🎯 {channels[ch_key]['name']} target pH set to {value:.3f}"
            )
        except ValueError:
            messagebox.showerror(
                "Invalid target pH",
                "Enter a valid pH value between 0 and 14."
            )

    def apply_channel_settings(self, ch_key):
        try:
            w = self.channel_widgets[ch_key]
            channels[ch_key]["threshold"] = float(w["entry_threshold"].get())
            channels[ch_key]["pump_duration"] = float(w["slider_pomp"].get())
            channels[ch_key]["pause_duration"] = float(w["slider_pause"].get())

            log_queue.append(
                f"✅ {channels[ch_key]['name']} ingesteld: "
                f"drempel={channels[ch_key]['threshold']:.2f}, "
                f"pompduur={channels[ch_key]['pump_duration']:.1f}s, "
                f"pauze={channels[ch_key]['pause_duration']:.1f}s"
            )
        except ValueError:
            messagebox.showerror("Fout", f"Ongeldige invoer voor {channels[ch_key]['name']}.")

    def test_pomp(self, ch_key):
        addr = channels[ch_key]["addr"]
        log_queue.append(f"🧪 Test pomp {channels[ch_key]['name']} (1 sec)")
        pomp_start(addr)
        self.after(1000, lambda: pomp_stop(addr))

    def toggle_systeem(self):
        global systeem_actief
        systeem_actief = not systeem_actief

        if systeem_actief:
            self.status_label.configure(text="System: ACTIVE")
            self.btn_toggle.configure(text="Stop System")
            log_queue.append("🟢 Pump control activated")
        else:
            self.status_label.configure(text="System: OFF")
            self.btn_toggle.configure(text="Start System")
            for ch in channels.values():
                if ch["pomp_bezig"]:
                    pomp_stop(ch["addr"])
                    ch["pomp_bezig"] = False
                ch["pomp_starttijd"] = None
                ch["pauze_bezig"] = False
            log_queue.append("🔴 Pump control deactivated")

    def start_nieuwe_grafiek(self):
        global start_time, next_update_time, csv_file, csv_writer, csv_filename

        now = time.time()

        with data_lock:
            time_stamps.clear()

            for ch in channels.values():
                ch["ph_data"].clear()
                ch["volume_data"].clear()
                ch["cumulatief_volume"] = 0.0
                ch["ph_buffer"].clear()
                ch["voltage_buffer"].clear()
                ch["last_ph"] = None
                ch["last_voltage"] = None
                ch["pomp_bezig"] = False
                ch["pomp_starttijd"] = None
                ch["pauze_bezig"] = False

            start_time = now
            # Laat de sensor-thread vrijwel direct een nieuwe meting doen.
            next_update_time = now

            if csv_file:
                try:
                    csv_file.close()
                except Exception:
                    pass

            naam_input = self.entry_bestandsnaam.get().strip() or "meting"
            timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            csv_filename = os.path.join(LOG_DIR, f"{naam_input}_{timestamp_str}.csv")

            csv_file = open(csv_filename, mode="w", newline="")
            csv_writer = csv.writer(csv_file)
            csv_writer.writerow([
                "Tijd (uren)",
                "pH1_Atlas", "Voltage1 (V)", "Volume1 (ml)",
                "pH2_ADS1115", "Voltage2 (V)", "Volume2 (ml)"
            ])
            csv_file.flush()

        self.update_plot()
        self.update_live_labels()
        log_queue.append(f"🔄 Nieuwe sessie gestart → logging naar {csv_filename}")

    def update_live_labels(self):
        for ch_key, ch in channels.items():
            ph_text = "--.---" if ch["last_ph"] is None else f"{ch['last_ph']:.3f}"
            vol_text = f"{ch['cumulatief_volume']:.4f} ml"

            if hasattr(self, "dashboard_cards") and ch_key in self.dashboard_cards:
                self.dashboard_cards[ch_key]["label_ph"].configure(text=ph_text)
                self.dashboard_cards[ch_key]["label_volume"].configure(text=vol_text)

                self.dashboard_cards[ch_key]["label_cal"].configure(text="")

            if hasattr(self, "calibration_widgets") and ch_key in self.calibration_widgets:
                if ch["last_voltage"] is None:
                    volt = "n.v.t." if ch["sensor_type"] == "atlas" else "--"
                else:
                    volt = f"{ch['last_voltage']:.3f} V"

                ph_full = "--" if ch["last_ph"] is None else f"{ch['last_ph']:.3f}"
                if ch["sensor_type"] == "atlas":
                    self.update_atlas_calibration_ui()
                else:
                    self.calibration_widgets[ch_key]["label_voltage"].configure(text=f"Current voltage{volt}")
                    self.calibration_widgets[ch_key]["label_ph"].configure(text=f"Calculated pH{ph_full}")

        self.last_update_label.configure(text=f"Last update: {datetime.now().strftime('%H:%M:%S')}")

        if hasattr(self, "dashboard_status_badge"):
            self.dashboard_status_badge.configure(text="System ACTIVE" if systeem_actief else "System OFF")

    def update_plot(self):
        with data_lock:
            x = list(time_stamps)
            ch1_ph = list(channels["ch1"]["ph_data"])
            ch1_vol = list(channels["ch1"]["volume_data"])
            ch2_ph = list(channels["ch2"]["ph_data"])
            ch2_vol = list(channels["ch2"]["volume_data"])

        self.line_ch1_ph.set_data(x, ch1_ph)
        self.line_ch1_vol.set_data(x, ch1_vol)

        self.line_ch2_ph.set_data(x, ch2_ph)
        self.line_ch2_vol.set_data(x, ch2_vol)

        self.ax_ch1_ph.relim()
        self.ax_ch1_ph.autoscale_view()
        self._autoscale_ph_axis(self.ax_ch1_ph, ch1_ph)

        self.ax_ch2_ph.relim()
        self.ax_ch2_ph.autoscale_view()
        self._autoscale_ph_axis(self.ax_ch2_ph, ch2_ph)

        max_vol = max(
            max(ch1_vol, default=0),
            max(ch2_vol, default=0),
            0.1
        )

        self.ax_ch1_vol.set_ylim(0, max_vol * 1.1)
        self.ax_ch2_vol.set_ylim(0, max_vol * 1.1)

        self.canvas_ch1.draw_idle()
        self.canvas_ch2.draw_idle()

    def _autoscale_ph_axis(self, axis, values):
        if not values:
            axis.set_ylim(0, 14)
            return

        ymin = min(values)
        ymax = max(values)
        margin = max((ymax - ymin) * 0.2, 0.05)

        low = max(0, ymin - margin)
        high = min(14, ymax + margin)

        if high - low < 0.1:
            mid = (high + low) / 2
            low = max(0, mid - 0.05)
            high = min(14, mid + 0.05)

        axis.set_ylim(low, high)

    def drain_log_queue(self):
        # Je originele code bouwde geen log-paneel meer in _build_main_tabs.
        # Daarom tonen we logs alleen als text_monitor bestaat.
        if hasattr(self, "text_monitor") and log_queue:
            chunk = [log_queue.popleft() for _ in range(min(100, len(log_queue)))]
            self.text_monitor.insert("end", "\n".join(chunk) + "\n")
            self.text_monitor.see("end")
        self.after(100, self.drain_log_queue)

    def afsluiten(self):
        global stop_threads, sensor_thread, csv_file

        stop_threads = True

        if sensor_thread and sensor_thread.is_alive():
            sensor_thread.join(timeout=3)

        try:
            for ch in channels.values():
                if ch["pomp_bezig"]:
                    pomp_stop(ch["addr"])
        except Exception:
            pass

        try:
            if csv_file:
                csv_file.close()
        except Exception:
            pass

        try:
            if pompser and pompser.is_open:
                pompser.close()
        except Exception:
            pass

        try:
            if hasattr(i2c, "deinit"):
                i2c.deinit()
        except Exception:
            pass

        try:
            atlas_bus.close()
        except Exception:
            pass

        self.destroy()

# =========================
# SENSOR THREAD
# =========================
def sensor_read_thread(app):
    global next_update_time, start_time, csv_writer, csv_file, stop_threads

    log_queue.append("✅ Sensor thread gestart")

    if start_time is None:
        start_time = time.time()
    if next_update_time is None:
        next_update_time = start_time

    while not stop_threads:
        try:
            now = time.time()

            # Meet alleen op het ingestelde update-interval.
            # Dit voorkomt dat de Atlas EZO-pH te vaak een R-commando krijgt.
            if now >= next_update_time:
                if start_time is None:
                    start_time = now

                tijd_in_uren = (now - start_time) / 3600.0

                row = [f"{tijd_in_uren:.3f}"]

                for ch_key, ch in channels.items():
                    ph, voltage, err = read_ph_channel(ch)

                    if err:
                        # Log ADS1115-fout niet steeds als kanaal 2 nog niet aangesloten is.
                        if not (ch["sensor_type"] == "ads1115" and "niet aangesloten" in err):
                            log_queue.append(f"❌ {ch['name']} sensorfout: {err}")

                        gem_ph = ch["last_ph"] if ch["last_ph"] is not None else 0.0
                        gem_voltage = ch["last_voltage"] if ch["last_voltage"] is not None else 0.0
                    else:
                        gem_ph = ph
                        gem_voltage = 0.0 if voltage is None else voltage

                        ch["last_ph"] = gem_ph
                        ch["last_voltage"] = None if ch["sensor_type"] == "atlas" else gem_voltage

                        # Pompregeling alleen uitvoeren bij een geldige meting.
                        if systeem_actief:
                            threshold = ch["threshold"]
                            pauzeduur = ch["pause_duration"]

                            if ch.get("control_mode") == "PID":
                                pompduur = bereken_pid_pompduur(ch, gem_ph, now)
                            else:
                                pompduur = ch["pump_duration"] if gem_ph < (threshold - HYSTERESE) else 0.0

                            if (not ch["pomp_bezig"]) and (not ch["pauze_bezig"]) and pompduur > 0:
                                pomp_start(ch["addr"])
                                ch["pomp_bezig"] = True
                                ch["pomp_starttijd"] = now
                                ch["pomp_eindtijd"] = now + pompduur

                                log_queue.append(
                                    f"⚠️ {ch['name']} pump started for planned {pompduur:.2f} s"
                                )

                            elif ch["pomp_bezig"]:
                                if now >= ch["pomp_eindtijd"] or gem_ph >= (threshold + HYSTERESE):
                                    pomp_stop(ch["addr"])
                                    werkelijke_duur = max(0.0, now - (ch.get("pomp_starttijd") or now))
                                    volume_ml = bereken_volume_per_pompactie(INFUSION_RATE_UL_HR, werkelijke_duur)
                                    ch["cumulatief_volume"] += volume_ml
                                    ch["pomp_starttijd"] = None

                                    ch["pomp_bezig"] = False
                                    ch["pauze_bezig"] = True
                                    ch["pauze_eindtijd"] = now + pauzeduur

                                    log_queue.append(
                                        f"⏸️ {ch['name']} pump stopped (pH={gem_ph:.3f}), "
                                        f"actual run={werkelijke_duur:.2f}s, volume={volume_ml:.4f} ml"
                                    )

                            elif ch["pauze_bezig"] and now >= ch["pauze_eindtijd"]:
                                ch["pauze_bezig"] = False
                                log_queue.append(f"▶️ {ch['name']} pauze voorbij")

                    voltage_csv = "" if ch["sensor_type"] == "atlas" else f"{gem_voltage:.3f}"
                    row.extend([
                        f"{gem_ph:.3f}",
                        voltage_csv,
                        f"{ch['cumulatief_volume']:.4f}",
                    ])

                with data_lock:
                    time_stamps.append(tijd_in_uren)
                    for idx, ch_key in enumerate(channels.keys()):
                        ch = channels[ch_key]
                        # row: tijd + per kanaal 3 kolommen. pH staat op 1 + idx*3.
                        try:
                            ch["ph_data"].append(float(row[1 + idx * 3]))
                        except Exception:
                            ch["ph_data"].append(ch["last_ph"] if ch["last_ph"] is not None else 0.0)
                        ch["volume_data"].append(ch["cumulatief_volume"])

                    if csv_writer:
                        csv_writer.writerow(row)
                        csv_file.flush()

                app.after(0, app.update_live_labels)
                app.after(0, app.update_plot)

                next_update_time += UPDATE_INTERVAL_S

            time.sleep(0.1)

        except Exception as e:
            log_queue.append(f"❌ Fout in sensor loop: {e}")
            time.sleep(0.5)

    log_queue.append("✅ Sensor thread netjes gestopt.")

# =========================
# MAIN
# =========================
if __name__ == "__main__":
    app = PHApp()

    sensor_thread = threading.Thread(target=sensor_read_thread, args=(app,), daemon=True)
    sensor_thread.start()

    app.mainloop()
