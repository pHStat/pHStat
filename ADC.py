#!/usr/bin/env python3
import time, os, csv
import board, busio
import numpy as np
from adafruit_ads1x15.ads1115 import ADS1115
from adafruit_ads1x15.analog_in import AnalogIn

# === ADC setup ===
i2c = busio.I2C(board.SCL, board.SDA)
ads = ADS1115(i2c)
ads.gain = 1            # meetbereik ±4.096V
chan = AnalogIn(ads, ADS.P0)  # gebruik kanaal A0


# === Calibratie (voorlopig standaard, later meten!) ===
slope = -5.69
intercept = 15.0
kalibratieKlaar = False

def voltage_to_ph(v):
    if kalibratieKlaar:
        return slope * v + intercept
    else:
        # eenvoudige default lineaire benadering
        return slope * v + intercept

def main(interval_s=1.0):
    logdir = os.path.expanduser("~/ph_logs")
    os.makedirs(logdir, exist_ok=True)
    fname = os.path.join(logdir, f"ph_ads1115_{int(time.time())}.csv")
    with open(fname, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp", "voltage_V", "pH"])
        print("Logbestand:", fname)
        try:
            while True:
                v = chan.voltage
                ph = voltage_to_ph(v)
                t = time.strftime("%Y-%m-%d %H:%M:%S")
                print(f"{t} | V={v:.4f} V | pH={ph:.2f}")
                writer.writerow([t, f"{v:.6f}", f"{ph:.3f}"])
                f.flush()
                time.sleep(interval_s)
        except KeyboardInterrupt:
            print("\nGestopt door gebruiker.")

if __name__ == "__main__":
    main()
