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

import smbus

bus = smbus.SMBus(1)
ATLAS_PH_ADDR = 0x63

#import board
#import busio
#import adafruit_ads1x15.ads1115 as ADS
#from adafruit_ads1x15.analog_in import AnalogIn

import numpy as np

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 16
})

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

POMP_PORT = "/dev/ttyAMA0"
POMP_BAUD = 9600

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
#i2c = busio.I2C(board.SCL, board.SDA)
#ads = ADS.ADS1115(i2c)
#ads.gain = 1

# Twee probes op ADS1115
#chan_a0 = AnalogIn(ads, 0)  # Probe 1
#chan_a1 = AnalogIn(ads, 1)  # Probe 2

# =========================
# GLOBAL STATE
# =========================
stop_threads = False
sensor_thread = None
systeem_actief = False

log_queue = deque(maxlen=5000)

csv_file = None
csv_writer = None
csv_filename = None
start_time = None
next_update_time = None

# Gezamenlijke kalibratie voor beide probes
# Als je per probe aparte kalibratie wilt, kan dat later ook.
# cal_voltage = [0.0, 1.5, 0.0]
# cal_ph = [4.0, 7.0, 10.0]
# slope = -5.69
# intercept = 21.58
# kalibratieKlaar = False

# Per kanaal state
channels = {
    "ch1": {
        "name": "Kanaal 1",
        "addr": "1",   # pomp-adres
        "chan": chan_a0,
        "threshold": 7.00,
        "pump_duration": 5.0,
        "pause_duration": 5.0,
        "pomp_bezig": False,
        "pomp_eindtijd": 0.0,
        "pauze_bezig": False,
        "pauze_eindtijd": 0.0,
        "cumulatief_volume": 0.0,
        "ph_buffer": [],
        "voltage_buffer": [],
        "ph_data": [],
        "volume_data": [],
        "last_ph": None,
        "last_voltage": None,
        
        # Kalibratie per kanaal
        "cal_voltage": [0.0, 1.5, 0.0],
        "cal_ph": [4.0, 7.0, 10.0],
        "slope": -5.69,
        "intercept": 15.0,
        "calibrated": False,
    },
    "ch2": {
        "name": "Kanaal 2",
        "addr": "2",   # pomp-adres
        "chan": chan_a1,
        "threshold": 7.00,
        "pump_duration": 5.0,
        "pause_duration": 5.0,
        "pomp_bezig": False,
        "pomp_eindtijd": 0.0,
        "pauze_bezig": False,
        "pauze_eindtijd": 0.0,
        "cumulatief_volume": 0.0,
        "ph_buffer": [],
        "voltage_buffer": [],
        "ph_data": [],
        "volume_data": [],
        "last_ph": None,
        "last_voltage": None,
        
        # Kalibratie per kanaal
        "cal_voltage": [0.0, 1.5, 0.0],
        "cal_ph": [4.0, 7.0, 10.0],
        "slope": -5.69,
        "intercept": 15.0,
        "calibrated": False,
    }
}

time_stamps = []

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

        self.title("💧 pHStat - 2 Probes Dashboard")
        self.geometry("1500x900")
        self.minsize(1200, 800)

        # responsive grid
        self.grid_columnconfigure(0, weight=0)   # settings
        self.grid_columnconfigure(1, weight=1)   # dashboard
        self.grid_rowconfigure(0, weight=0)      # topbar
        self.grid_rowconfigure(1, weight=1)      # graphs
        self.grid_rowconfigure(2, weight=0)      # log

        self.channel_widgets = {}

        self._build_topbar()
        self._build_main_tabs()

        self.after(100, self.drain_log_queue)
        self.protocol("WM_DELETE_WINDOW", self.afsluiten)

    def _build_topbar(self):
        self.topbar = ctk.CTkFrame(self)
        self.topbar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(12, 6))
        self.topbar.grid_columnconfigure((0, 1, 2, 3, 4, 5), weight=1)

        self.status_label = ctk.CTkLabel(
            self.topbar, text="Systeem: UIT", font=ctk.CTkFont(size=22, weight="bold")
        )
        self.status_label.grid(row=0, column=0, padx=12, pady=12, sticky="w")

        self.btn_toggle = ctk.CTkButton(
            self.topbar, text="Start systeem", command=self.toggle_systeem, width=160
        )
        self.btn_toggle.grid(row=0, column=1, padx=12, pady=12)

        self.btn_new_graph = ctk.CTkButton(
            self.topbar, text="Nieuwe sessie / CSV", command=self.start_nieuwe_grafiek, width=180
        )
        self.btn_new_graph.grid(row=0, column=2, padx=12, pady=12)

        self.entry_bestandsnaam = ctk.CTkEntry(self.topbar, placeholder_text="bestandsnaam")
        self.entry_bestandsnaam.insert(0, "experiment")
        self.entry_bestandsnaam.grid(row=0, column=3, padx=12, pady=12, sticky="ew")

        self.last_update_label = ctk.CTkLabel(self.topbar, text="Laatste update: --")
        self.last_update_label.grid(row=0, column=4, padx=12, pady=12)

        self.serial_status_label = ctk.CTkLabel(
            self.topbar,
            text="Pomp serial: OK" if pompser else "Pomp serial: FOUT"
        )
        self.serial_status_label.grid(row=0, column=5, padx=12, pady=12)

    def _build_settings_panel(self):
        self.settings_panel = ctk.CTkFrame(self)
        self.settings_panel.grid(row=1, column=0, sticky="nsw", padx=(12, 6), pady=6)
        self.settings_panel.grid_rowconfigure(0, weight=1)
        self.settings_panel.grid_columnconfigure(0, weight=1)

        self.tabview = ctk.CTkTabview(self.settings_panel)
        self.tabview.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        tab_cal = self.tabview.add("Kalibratie")
        tab_ch1 = self.tabview.add("Kanaal 1")
        tab_ch2 = self.tabview.add("Kanaal 2")

        self._build_calibration_tab(tab_cal)
        self._build_channel_tab(tab_ch1, "ch1")
        self._build_channel_tab(tab_ch2, "ch2")
        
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
        parent.grid_rowconfigure(0, weight=0)   # header
        parent.grid_rowconfigure(1, weight=0)   # status cards
        parent.grid_rowconfigure(2, weight=1)   # grafieken
        parent.grid_columnconfigure(0, weight=1)

        # =========================
        # Header / hero section
        # =========================
        header = ctk.CTkFrame(parent, corner_radius=20)
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 10))
        header.grid_columnconfigure(0, weight=1)
        header.grid_columnconfigure(1, weight=0)

        left_header = ctk.CTkFrame(header, fg_color="transparent")
        left_header.grid(row=0, column=0, sticky="w", padx=20, pady=18)

        ctk.CTkLabel(
            left_header,
            text="pHStat Dashboard",
            font=ctk.CTkFont(size=30, weight="bold")
        ).pack(anchor="w")

       # ctk.CTkLabel(
        #    left_header,
          #  text="Live monitoring van pH en toegevoegd volume per kanaal",
         #   font=ctk.CTkFont(size=14)
       # ).pack(anchor="w", pady=(4, 0))

        right_header = ctk.CTkFrame(header, fg_color="transparent")
        right_header.grid(row=0, column=1, sticky="e", padx=20, pady=18)

        self.dashboard_status_badge = ctk.CTkLabel(
            right_header,
            text="Systeem UIT",
            corner_radius=14,
            padx=14,
            pady=8,
            font=ctk.CTkFont(size=14, weight="bold")
        )
        self.dashboard_status_badge.pack(anchor="e")

        # =========================
        # Status cards per kanaal
        # =========================
        cards_frame = ctk.CTkFrame(parent, fg_color="transparent")
        cards_frame.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))
        cards_frame.grid_columnconfigure((0, 1), weight=1)

        self.dashboard_cards = {}

        for idx, ch_key in enumerate(["ch1", "ch2"]):
            ch = channels[ch_key]

            card = ctk.CTkFrame(cards_frame, corner_radius=20)
            card.grid(row=0, column=idx, sticky="nsew", padx=8, pady=0)
            card.grid_columnconfigure((0, 1), weight=1)

            # Titel
            ctk.CTkLabel(
                card,
                text=ch["name"],
                font=ctk.CTkFont(size=20, weight="bold")
            ).grid(row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(16, 8))

            # Grote pH
            lbl_ph = ctk.CTkLabel(
                card,
                text="--.--",
                font=ctk.CTkFont(size=42, weight="bold")
            )
            lbl_ph.grid(row=1, column=0, sticky="w", padx=18, pady=(0, 4))

            ctk.CTkLabel(
                card,
                text="Huidige pH",
                font=ctk.CTkFont(size=14)
            ).grid(row=2, column=0, sticky="w", padx=18, pady=(0, 14))

            # Volume
            lbl_vol = ctk.CTkLabel(
                card,
                text="0.0000 ml",
                font=ctk.CTkFont(size=26, weight="bold")
            )
            lbl_vol.grid(row=1, column=1, sticky="e", padx=18, pady=(0, 4))

            ctk.CTkLabel(
                card,
                text="Toegevoegd volume",
                font=ctk.CTkFont(size=14)
            ).grid(row=2, column=1, sticky="e", padx=18, pady=(0, 14))

            # Status badges onderaan
            badge_frame = ctk.CTkFrame(card, fg_color="transparent")
            badge_frame.grid(row=3, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 16))
            badge_frame.grid_columnconfigure((0, 1), weight=1)

            lbl_pump = ctk.CTkLabel(
                badge_frame,
               # text="Pomp: uit",
                corner_radius=12,
                padx=12,
                pady=6,
                font=ctk.CTkFont(size=13, weight="bold")
            )
            lbl_pump.grid(row=0, column=0, sticky="w")

            lbl_cal = ctk.CTkLabel(
                badge_frame,
             #   text="Kalibratie: standaard",
                corner_radius=12,
                padx=12,
                pady=6,
                font=ctk.CTkFont(size=13, weight="bold")
            )
            lbl_cal.grid(row=0, column=1, sticky="e")

            self.dashboard_cards[ch_key] = {
                "label_ph": lbl_ph,
                "label_volume": lbl_vol,
                "label_pump": lbl_pump,
                "label_cal": lbl_cal,
            }

        # =========================
        # Twee losse grafiek cards
        # =========================
        graph_cards = ctk.CTkFrame(parent, fg_color="transparent")
        graph_cards.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 16))
        graph_cards.grid_columnconfigure((0, 1), weight=1)
        graph_cards.grid_rowconfigure(0, weight=1)

        # ----- Kanaal 1 grafiek card
                # ----- Kanaal 1 grafiek card
        graph_card_1 = ctk.CTkFrame(graph_cards, corner_radius=20)
        graph_card_1.grid(row=0, column=0, sticky="nsew", padx=8, pady=0)
        graph_card_1.grid_rowconfigure(1, weight=1)
        graph_card_1.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            graph_card_1,
            text="Kanaal 1 trend",
            font=ctk.CTkFont(size=18, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 4))

        ctk.CTkLabel(
            graph_card_1,
            text="pH en cumulatief volume",
            font=ctk.CTkFont(size=13)
        ).grid(row=0, column=0, sticky="e", padx=18, pady=(14, 4))

        graph_inner_1 = ctk.CTkFrame(graph_card_1, fg_color="transparent")
        graph_inner_1.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        graph_inner_1.grid_rowconfigure(0, weight=1)
        graph_inner_1.grid_columnconfigure(0, weight=1)

        self.fig_ch1 = Figure(figsize=(6, 4.8), dpi=100)
        self.fig_ch1.patch.set_facecolor("#2b2b2b")

        self.ax_ch1_ph = self.fig_ch1.add_subplot(111)
        self.ax_ch1_vol = self.ax_ch1_ph.twinx()

        self.ax_ch1_ph.set_facecolor("#2b2b2b")
        self.ax_ch1_ph.set_xlabel("Tijd (uren)")
        self.ax_ch1_ph.set_ylabel("pH")
        self.ax_ch1_vol.set_ylabel("Volume (ml)")
        self.ax_ch1_ph.set_ylim(0, 14)

        #self.ax_ch1_ph.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.2f'))
        #self.ax_ch1_vol.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))
        
        # ticks wit
        self.ax_ch1_ph.tick_params(axis="x", colors="white", labelsize=10)
        self.ax_ch1_ph.tick_params(axis="y", colors="white", labelsize=11)
        self.ax_ch1_vol.tick_params(axis="y", colors="white", labelsize=11)

        # labels wit
        self.ax_ch1_ph.xaxis.label.set_color("white")
        self.ax_ch1_ph.yaxis.label.set_color("white")
        self.ax_ch1_vol.yaxis.label.set_color("white")
        
        self.ax_ch1_ph.grid(False)

        for spine in self.ax_ch1_ph.spines.values():
            spine.set_alpha(0.25)
        for spine in self.ax_ch1_vol.spines.values():
            spine.set_alpha(0.25)

        self.ax_ch1_ph.tick_params(axis="both", labelsize=10)
        self.ax_ch1_vol.tick_params(axis="y", labelsize=10)

        self.line_ch1_ph, = self.ax_ch1_ph.plot(
            [], [],
            color="#4A90E2",
            linewidth=2.6,
            label="pH"
        )

        self.line_ch1_vol, = self.ax_ch1_vol.plot(
            [], [],
            color="#ffffff",
            linewidth=2.2,
            alpha=0.9,
            label="Volume"
        )
       # self.line_ch1_vol, = self.ax_ch1_vol.plot([], [], linestyle="--", linewidth=2.2, alpha=0.85, label="Volume")

        legend_ph = self.ax_ch1_ph.legend(loc="upper left", frameon=False)
        legend_vol = self.ax_ch1_vol.legend(loc="upper right", frameon=False)

        # tekst wit maken
        for text in legend_ph.get_texts():
            text.set_color("white")
            text.set_fontsize(10)
            text.set_alpha(0.85)

        for text in legend_vol.get_texts():
            text.set_color("white")
            text.set_fontsize(10)
            text.set_alpha(0.85)

        self.fig_ch1.tight_layout()

        self.canvas_ch1 = FigureCanvasTkAgg(self.fig_ch1, master=graph_inner_1)
        self.canvas_ch1.get_tk_widget().grid(row=0, column=0, sticky="nsew")
        
        ph_color = self.line_ch1_ph.get_color()
        vol_color = self.line_ch1_vol.get_color()

        # kleuren toepassen op assen
        self.ax_ch1_ph.tick_params(axis="y", colors=ph_color)
        self.ax_ch1_ph.yaxis.label.set_color(ph_color)

        self.ax_ch1_vol.tick_params(axis="y", colors=vol_color)
        self.ax_ch1_vol.yaxis.label.set_color(vol_color)

        self.ax_ch1_ph.tick_params(axis="x", colors=ph_color)
        self.ax_ch1_ph.xaxis.label.set_color(ph_color)

        # ----- Kanaal 2 grafiek card
        graph_card_2 = ctk.CTkFrame(graph_cards, corner_radius=20)
        graph_card_2.grid(row=0, column=1, sticky="nsew", padx=8, pady=0)
        graph_card_2.grid_rowconfigure(1, weight=1)
        graph_card_2.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            graph_card_2,
            text="Kanaal 2 trend",
            font=ctk.CTkFont(size=18, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 4))

        ctk.CTkLabel(
            graph_card_2,
            text="pH en cumulatief volume",
            font=ctk.CTkFont(size=13)
        ).grid(row=0, column=0, sticky="e", padx=18, pady=(14, 4))

        graph_inner_2 = ctk.CTkFrame(graph_card_2, fg_color="transparent")
        graph_inner_2.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        graph_inner_2.grid_rowconfigure(0, weight=1)
        graph_inner_2.grid_columnconfigure(0, weight=1)

        self.fig_ch2 = Figure(figsize=(6, 4.8), dpi=100)
        self.fig_ch2.patch.set_facecolor("#2b2b2b")

        self.ax_ch2_ph = self.fig_ch2.add_subplot(111)
        self.ax_ch2_vol = self.ax_ch2_ph.twinx()

        self.ax_ch2_ph.set_facecolor("#2b2b2b")
        self.ax_ch2_ph.set_xlabel("Tijd (uren)")
        self.ax_ch2_ph.set_ylabel("pH")
        self.ax_ch2_vol.set_ylabel("Volume (ml)")
        self.ax_ch2_ph.set_ylim(0, 14)

        self.ax_ch2_ph.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.2f'))
        self.ax_ch2_vol.yaxis.set_major_formatter(mticker.FormatStrFormatter('%.3f'))

        self.ax_ch2_ph.grid(True, alpha=0.18, linewidth=0.8)

        for spine in self.ax_ch2_ph.spines.values():
            spine.set_alpha(0.25)
        for spine in self.ax_ch2_vol.spines.values():
            spine.set_alpha(0.25)

        self.ax_ch2_ph.tick_params(axis="both", labelsize=10)
        self.ax_ch2_vol.tick_params(axis="y", labelsize=10)

        self.line_ch2_ph, = self.ax_ch2_ph.plot([], [], linewidth=2.6, label="pH")
        self.line_ch2_vol, = self.ax_ch2_vol.plot([], [], linewidth=1.6, alpha=0.85, label="Volume")

        self.ax_ch2_ph.legend(loc="upper left", frameon=False)
        self.ax_ch2_vol.legend(loc="upper right", frameon=False)

        self.fig_ch2.tight_layout()

        self.canvas_ch2 = FigureCanvasTkAgg(self.fig_ch2, master=graph_inner_2)
        self.canvas_ch2.get_tk_widget().grid(row=0, column=0, sticky="nsew")
        
        ph_color = self.line_ch2_ph.get_color()
        vol_color = self.line_ch2_vol.get_color()

        # kleuren toepassen op assen
        self.ax_ch2_ph.tick_params(axis="y", colors=ph_color)
        self.ax_ch2_ph.yaxis.label.set_color(ph_color)

        self.ax_ch2_vol.tick_params(axis="y", colors=vol_color)
        self.ax_ch2_vol.yaxis.label.set_color(vol_color)

        self.ax_ch2_ph.tick_params(axis="x", colors=ph_color)
        self.ax_ch2_ph.xaxis.label.set_color(ph_color)
        
        self.fig_ch1.tight_layout()

        # 🔥 ZET DIT ALS LAATSTE
        self.ax_ch1_ph.xaxis.label.set_color("white")
        self.ax_ch1_ph.yaxis.label.set_color("white")
        self.ax_ch1_vol.yaxis.label.set_color("white")
        
        # as-labels wit
        self.ax_ch1_ph.set_xlabel("Tijd (uren)", color="white", fontweight="bold", fontsize=11)
        self.ax_ch1_ph.set_ylabel("pH", color="white", fontweight="bold", fontsize=11)
        self.ax_ch1_vol.set_ylabel("Volume (ml)", color="white", fontweight="bold", fontsize=11)

        # ticks wit
        self.ax_ch1_ph.tick_params(axis="x", colors="white", labelsize=10)
        self.ax_ch1_ph.tick_params(axis="y", colors="white", labelsize=11)
        self.ax_ch1_vol.tick_params(axis="y", colors="white", labelsize=11)

        # extra zeker: ticklabels zelf wit maken
        for label in self.ax_ch1_ph.get_xticklabels():
            label.set_color("white")
            label.set_fontweight("bold")

        for label in self.ax_ch1_ph.get_yticklabels():
            label.set_color("white")
            label.set_fontweight("bold")

        for label in self.ax_ch1_vol.get_yticklabels():
            label.set_color("white")
            label.set_fontweight("bold")
        
    def apply_channel_calibration(self, ch_key):
        ch = channels[ch_key]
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

    def _build_calibration_page(self, parent, ch_key):
        ch = channels[ch_key]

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

        ctk.CTkLabel(
            header,
            text="Voer hier de gemeten spanning in bij pH 4, pH 7 en pH 10 voor deze probe."
        ).pack(anchor="w", padx=20, pady=(0, 20))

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


    def _build_system_tab(self, parent):
        parent.grid_columnconfigure(0, weight=1)

        frame = ctk.CTkFrame(parent)
        frame.pack(fill="both", expand=True, padx=20, pady=20)

        ctk.CTkLabel(
            frame,
            text="Systeem",
            font=ctk.CTkFont(size=28, weight="bold")
        ).pack(anchor="w", padx=20, pady=(20, 10))

        ctk.CTkLabel(frame, text="CSV-bestandsnaam").pack(anchor="w", padx=20, pady=(10, 4))

        self.system_entry_bestandsnaam = ctk.CTkEntry(frame, placeholder_text="bestandsnaam")
        self.system_entry_bestandsnaam.insert(0, "experiment")
        self.system_entry_bestandsnaam.pack(fill="x", padx=20, pady=(0, 12))

        ctk.CTkLabel(
            frame,
            text=f"Pomp serial: {'OK' if pompser else 'FOUT'}"
        ).pack(anchor="w", padx=20, pady=10)

        ctk.CTkLabel(
            frame,
            text=f"Logmap: {LOG_DIR}"
        ).pack(anchor="w", padx=20, pady=10)    
        
    def _build_calibration_tab(self, parent):
        parent.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            parent,
            text="Kalibratie",
            font=ctk.CTkFont(size=18, weight="bold")
        ).grid(row=0, column=0, padx=10, pady=(12, 8), sticky="w")

        ctk.CTkLabel(parent, text="Voltage bij pH 4").grid(row=1, column=0, padx=10, pady=(8, 2), sticky="w")
        self.entry_ph4 = ctk.CTkEntry(parent, placeholder_text="bijv. 3.01")
        self.entry_ph4.grid(row=2, column=0, padx=10, pady=(0, 8), sticky="ew")

        ctk.CTkLabel(parent, text="Voltage bij pH 7").grid(row=3, column=0, padx=10, pady=(8, 2), sticky="w")
        self.entry_ph7 = ctk.CTkEntry(parent, placeholder_text="bijv. 1.50")
        self.entry_ph7.insert(0, "1.5")
        self.entry_ph7.grid(row=4, column=0, padx=10, pady=(0, 8), sticky="ew")

        ctk.CTkLabel(parent, text="Voltage bij pH 10").grid(row=5, column=0, padx=10, pady=(8, 2), sticky="w")
        self.entry_ph10 = ctk.CTkEntry(parent, placeholder_text="bijv. 0.20")
        self.entry_ph10.grid(row=6, column=0, padx=10, pady=(0, 12), sticky="ew")

        ctk.CTkButton(
            parent,
            text="Kalibratie toepassen",
            command=self.apply_calibration
        ).grid(row=7, column=0, padx=10, pady=10, sticky="ew")


    def _build_channel_tab(self, parent, ch_key):
        cfg = channels[ch_key]
        parent.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            parent,
            text=cfg["name"],
            font=ctk.CTkFont(size=18, weight="bold")
        ).grid(row=0, column=0, padx=10, pady=(12, 8), sticky="w")

        live_frame = ctk.CTkFrame(parent)
        live_frame.grid(row=1, column=0, padx=10, pady=8, sticky="ew")
        live_frame.grid_columnconfigure((0, 1, 2), weight=1)

        lbl_ph = ctk.CTkLabel(live_frame, text="pH\n--", font=ctk.CTkFont(size=22, weight="bold"))
        lbl_volt = ctk.CTkLabel(live_frame, text="Voltage\n--", font=ctk.CTkFont(size=16))
        lbl_vol = ctk.CTkLabel(live_frame, text="Volume\n0.0000 ml", font=ctk.CTkFont(size=16))

        lbl_ph.grid(row=0, column=0, padx=8, pady=10)
        lbl_volt.grid(row=0, column=1, padx=8, pady=10)
        lbl_vol.grid(row=0, column=2, padx=8, pady=10)

        ctk.CTkLabel(parent, text="Drempel pH").grid(row=2, column=0, padx=10, pady=(10, 2), sticky="w")
        entry_thresh = ctk.CTkEntry(parent)
        entry_thresh.insert(0, f'{cfg["threshold"]:.2f}')
        entry_thresh.grid(row=3, column=0, padx=10, pady=(0, 8), sticky="ew")

        ctk.CTkLabel(parent, text="Pompduur (s)").grid(row=4, column=0, padx=10, pady=(8, 2), sticky="w")
        slider_pomp = ctk.CTkSlider(parent, from_=1, to=20, number_of_steps=19)
        slider_pomp.set(cfg["pump_duration"])
        slider_pomp.grid(row=5, column=0, padx=10, pady=(0, 8), sticky="ew")

        ctk.CTkLabel(parent, text="Pauzeduur (s)").grid(row=6, column=0, padx=10, pady=(8, 2), sticky="w")
        slider_pause = ctk.CTkSlider(parent, from_=1, to=20, number_of_steps=19)
        slider_pause.set(cfg["pause_duration"])
        slider_pause.grid(row=7, column=0, padx=10, pady=(0, 8), sticky="ew")

        ctk.CTkButton(
            parent,
            text="Kanaalinstellingen toepassen",
            command=lambda ch=ch_key: self.apply_channel_settings(ch)
        ).grid(row=8, column=0, padx=10, pady=(10, 6), sticky="ew")

        ctk.CTkButton(
            parent,
            text="Test pomp 1 sec",
            fg_color="#444444",
            hover_color="#555555",
            command=lambda ch=ch_key: self.test_pomp(ch)
        ).grid(row=9, column=0, padx=10, pady=(0, 12), sticky="ew")

        self.channel_widgets[ch_key] = {
            "label_ph": lbl_ph,
            "label_voltage": lbl_volt,
            "label_volume": lbl_vol,
            "entry_threshold": entry_thresh,
            "slider_pomp": slider_pomp,
            "slider_pause": slider_pause,
        }
        
    def _build_graphs_panel(self):
        self.graph_panel = ctk.CTkFrame(self)
        self.graph_panel.grid(row=1, column=1, sticky="nsew", padx=(6, 12), pady=6)

        self.graph_panel.grid_rowconfigure(0, weight=1)
        self.graph_panel.grid_rowconfigure(1, weight=1)
        self.graph_panel.grid_columnconfigure(0, weight=1)

        self.fig = Figure(figsize=(10, 8), dpi=100)

        self.ax1 = self.fig.add_subplot(211)
        self.ax2 = self.fig.add_subplot(212)

        self.ax1.set_title("pH over tijd")
        self.ax1.set_xlabel("Tijd (uren)")
        self.ax1.set_ylabel("pH")

        self.ax2.set_title("Cumulatief toegevoegd volume")
        self.ax2.set_xlabel("Tijd (uren)")
        self.ax2.set_ylabel("Volume (ml)")

        self.line_ph1, = self.ax1.plot([], [], label="Kanaal 1 pH")
        self.line_ph2, = self.ax1.plot([], [], label="Kanaal 2 pH")

        self.line_vol1, = self.ax2.plot([], [], linestyle="--", label="Kanaal 1 volume")
        self.line_vol2, = self.ax2.plot([], [], linestyle="--", label="Kanaal 2 volume")

        self.ax1.legend(loc="upper right")
        self.ax2.legend(loc="upper right")

        self.canvas = FigureCanvasTkAgg(self.fig, master=self.graph_panel)
        self.canvas.get_tk_widget().pack(fill="both", expand=True, padx=10, pady=10)

    def _build_log_panel(self):
        self.log_panel = ctk.CTkFrame(self)
        self.log_panel.grid(row=2, column=0, columnspan=2, sticky="nsew", padx=12, pady=(6, 12))
        self.log_panel.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(self.log_panel, text="Log", font=ctk.CTkFont(size=18, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=10, pady=(10, 4)
        )

        self.text_monitor = ctk.CTkTextbox(self.log_panel, height=180)
        self.text_monitor.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))

    # -------------------------
    # UI actions
    # -------------------------
    def apply_calibration(self):
        global slope, intercept, kalibratieKlaar
        try:
            cal_voltage[0] = float(self.entry_ph4.get())
            cal_voltage[1] = float(self.entry_ph7.get())
            cal_voltage[2] = float(self.entry_ph10.get())
        except ValueError:
            messagebox.showerror("Fout", "Voer geldige kalibratiewaarden in.")
            return

        slope, intercept = np.polyfit(cal_voltage, cal_ph, 1)
        kalibratieKlaar = True
        log_queue.append(f"✅ Kalibratie toegepast: slope={slope:.3f}, intercept={intercept:.3f}")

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
            self.status_label.configure(text="Systeem: ACTIEF")
            self.btn_toggle.configure(text="Stop systeem")
            log_queue.append("🟢 Pompregeling geactiveerd")
        else:
            self.status_label.configure(text="Systeem: UIT")
            self.btn_toggle.configure(text="Start systeem")
            for ch in channels.values():
                if ch["pomp_bezig"]:
                    pomp_stop(ch["addr"])
                    ch["pomp_bezig"] = False
                ch["pauze_bezig"] = False
            log_queue.append("🔴 Pompregeling gedeactiveerd")

    def start_nieuwe_grafiek(self):
        global start_time, next_update_time, csv_file, csv_writer, csv_filename

        time_stamps.clear()

        for ch in channels.values():
            ch["ph_data"].clear()
            ch["volume_data"].clear()
            ch["cumulatief_volume"] = 0.0
            ch["ph_buffer"].clear()
            ch["voltage_buffer"].clear()
            ch["last_ph"] = None
            ch["last_voltage"] = None

        start_time = time.time()
        next_update_time = start_time

        if csv_file:
            csv_file.close()

        naam_input = self.entry_bestandsnaam.get().strip() or "meting"
        timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_filename = os.path.join(LOG_DIR, f"{naam_input}_{timestamp_str}.csv")

        csv_file = open(csv_filename, mode="w", newline="")
        csv_writer = csv.writer(csv_file)
        csv_writer.writerow([
            "Tijd (uren)",
            "pH1", "Voltage1 (V)", "Volume1 (ml)",
            "pH2", "Voltage2 (V)", "Volume2 (ml)"
        ])

        self.update_plot()
        log_queue.append(f"🔄 Nieuwe sessie gestart → logging naar {csv_filename}")

    def update_live_labels(self):
        for ch_key, ch in channels.items():
            ph_text = "--.--" if ch["last_ph"] is None else f"{ch['last_ph']:.2f}"
            vol_text = f"{ch['cumulatief_volume']:.4f} ml"

            if hasattr(self, "dashboard_cards") and ch_key in self.dashboard_cards:
                self.dashboard_cards[ch_key]["label_ph"].configure(text=ph_text)
                self.dashboard_cards[ch_key]["label_volume"].configure(text=vol_text)

             #   pump_text = "Pomp: actief" if ch["pomp_bezig"] else ("Pomp: pauze" if ch["pauze_bezig"] else "Pomp: uit")
             #   self.dashboard_cards[ch_key]["label_pump"].configure(text=pump_text)

                cal_text = "Kalibratie: actief" if ch.get("calibrated") else "Kalibratie: standaard"
                self.dashboard_cards[ch_key]["label_cal"].configure(text=cal_text)

            if hasattr(self, "calibration_widgets") and ch_key in self.calibration_widgets:
                volt = "--" if ch["last_voltage"] is None else f"{ch['last_voltage']:.3f} V"
                ph_full = "--" if ch["last_ph"] is None else f"{ch['last_ph']:.3f}"
                self.calibration_widgets[ch_key]["label_voltage"].configure(text=f"Huidige spanning\n{volt}")
                self.calibration_widgets[ch_key]["label_ph"].configure(text=f"Berekende pH\n{ph_full}")

        self.last_update_label.configure(
            text=f"Laatste update: {datetime.now().strftime('%H:%M:%S')}"
        )

        if hasattr(self, "dashboard_status_badge"):
            self.dashboard_status_badge.configure(
                text="Systeem ACTIEF" if systeem_actief else "Systeem UIT"
            )

    def update_plot(self):
        self.line_ch1_ph.set_data(time_stamps, channels["ch1"]["ph_data"])
        self.line_ch1_vol.set_data(time_stamps, channels["ch1"]["volume_data"])

        self.line_ch2_ph.set_data(time_stamps, channels["ch2"]["ph_data"])
        self.line_ch2_vol.set_data(time_stamps, channels["ch2"]["volume_data"])

        self.ax_ch1_ph.relim()
        self.ax_ch1_ph.autoscale_view()

        self.ax_ch2_ph.relim()
        self.ax_ch2_ph.autoscale_view()

        max_vol = max(
            max(channels["ch1"]["volume_data"], default=0),
            max(channels["ch2"]["volume_data"], default=0),
            0.1
        )

        self.ax_ch1_vol.set_ylim(0, max_vol * 1.1)
        self.ax_ch2_vol.set_ylim(0, max_vol * 1.1)

        self.canvas_ch1.draw_idle()
        self.canvas_ch2.draw_idle()

    def drain_log_queue(self):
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

            for ch_key, ch in channels.items():
                voltage = ch["chan"].voltage
                if ch["calibrated"]:
                    ph = ch["slope"] * voltage + ch["intercept"]
                else:
                    ph = -5.69 * voltage + 15

                ch["voltage_buffer"].append(voltage)
                ch["ph_buffer"].append(ph)

                if len(ch["voltage_buffer"]) > 50:
                    ch["voltage_buffer"].pop(0)
                if len(ch["ph_buffer"]) > 50:
                    ch["ph_buffer"].pop(0)

                # Pompregeling
                if systeem_actief:
                    threshold = ch["threshold"]
                    pompduur = ch["pump_duration"]
                    pauzeduur = ch["pause_duration"]

                    if (not ch["pomp_bezig"]) and (not ch["pauze_bezig"]) and ph < (threshold - HYSTERESE):
                        pomp_start(ch["addr"])
                        ch["pomp_bezig"] = True
                        ch["pomp_eindtijd"] = now + pompduur

                        volume_ml = bereken_volume_per_pompactie(INFUSION_RATE_UL_HR, pompduur)
                        ch["cumulatief_volume"] += volume_ml

                        log_queue.append(
                            f"⚠️ {ch['name']} pomp gestart, volume toegevoegd: {volume_ml:.4f} ml"
                        )

                    elif ch["pomp_bezig"]:
                        if now >= ch["pomp_eindtijd"] or ph >= (threshold + HYSTERESE):
                            pomp_stop(ch["addr"])
                            ch["pomp_bezig"] = False
                            ch["pauze_bezig"] = True
                            ch["pauze_eindtijd"] = now + pauzeduur

                            log_queue.append(
                                f"⏸️ {ch['name']} pomp gestopt (pH={ph:.2f}), pauze gestart"
                            )

                    elif ch["pauze_bezig"] and now >= ch["pauze_eindtijd"]:
                        ch["pauze_bezig"] = False
                        log_queue.append(f"▶️ {ch['name']} pauze voorbij")

            # Logging / grafiekupdate
            if now >= next_update_time:
                if start_time is None:
                    start_time = now

                tijd_in_uren = (now - start_time) / 3600.0
                time_stamps.append(tijd_in_uren)

                row = [f"{tijd_in_uren:.3f}"]

                for ch_key, ch in channels.items():
                    if ch["ph_buffer"]:
                        gem_ph = sum(ch["ph_buffer"]) / len(ch["ph_buffer"])
                        gem_voltage = sum(ch["voltage_buffer"]) / len(ch["voltage_buffer"])
                    else:
                        gem_ph = ch["last_ph"] if ch["last_ph"] is not None else 0.0
                        gem_voltage = ch["last_voltage"] if ch["last_voltage"] is not None else 0.0

                    ch["last_ph"] = gem_ph
                    ch["last_voltage"] = gem_voltage

                    ch["ph_data"].append(gem_ph)
                    ch["volume_data"].append(ch["cumulatief_volume"])

                    row.extend([
                        f"{gem_ph:.3f}",
                        f"{gem_voltage:.3f}",
                        f"{ch['cumulatief_volume']:.4f}",
                    ])

                    ch["ph_buffer"].clear()
                    ch["voltage_buffer"].clear()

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
