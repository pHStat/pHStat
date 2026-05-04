import serial
import matplotlib.pyplot as plt
import time
import re
import os
import sys

# Hardcoded device path
device_path = '/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_24238313935351011222-if00'
device_dir = os.path.dirname(device_path)

try:
    os.chdir(device_dir)
    print(f"Changed directory to {device_dir}")
except Exception as e:
    print(f"Error changing directory: {e}")
    sys.exit(1)

print("Opening serial port...")
try:
    ser = serial.Serial(device_path, 9600)
except serial.SerialException as e:
    print(f"FOUT bij openen van seriële poort: {e}")
    sys.exit(1)

print("Seriële poort geopend.")
time.sleep(2)
print("Klaar om data te ontvangen...")

data = []

plt.ion()
fig, ax = plt.subplots()
line, = ax.plot(data)
ax.set_title("Live pHValue")
ax.set_ylabel("pH")
ax.set_xlabel("Tijd (samples)")

ph_pattern = re.compile(r"pH:\s*(-?\d+\.\d+)")

try:
    while True:
        if ser.in_waiting:
            raw = ser.readline()
            try:
                value = raw.decode('utf-8').strip()
                print(f"Ontvangen: '{value}'")

                match = ph_pattern.search(value)
                if match:
                    ph = float(match.group(1))
                    data.append(ph)
                    print(f"Ingelezen pHValue: {ph}")

                    line.set_ydata(data)
                    line.set_xdata(range(len(data)))
                    ax.relim()
                    ax.autoscale_view()
                    plt.draw()
                    plt.pause(0.01)
                else:
                    print(f"⚠️ Geen pH-waarde gevonden in: {value}")
            except UnicodeDecodeError as e:
                print(f"⚠️ Decodeerfout: {e}")
except KeyboardInterrupt:
    print("Gebruiker heeft het script gestopt.")
finally:
    ser.close()
    print("Seriële poort gesloten.")
