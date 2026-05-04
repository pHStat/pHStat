import threading
import time
from gpiozero import RGBLED
import tkinter as tk

# === Globale status ===
stop_threads = False
sensor_thread = None

# === LED setup ===
led = RGBLED(red=17, green=27, blue=22, active_high=True)

def set_led_color(r, g, b):
    led.color = (r, g, b)

# Startkleur: groen (systeem uit)
set_led_color(0, 1, 0)

# === Sensor-thread simulatie ===
def sensor_read_thread():
    print("Sensor thread gestart.")
    while not stop_threads:
        # Laat LED langzaam van blauw naar wit knipperen om te zien dat hij leeft
        set_led_color(0, 0, 1)
        time.sleep(0.5)
        set_led_color(1, 1, 1)
        time.sleep(0.5)
    print("Sensor thread netjes gestopt.")

# === Tkinter GUI ===
root = tk.Tk()
root.title("LED/Thread test")

label = tk.Label(root, text="Testvenster actief", font=('Arial', 16))
label.pack(padx=20, pady=20)

# === Afsluitfunctie ===
def afsluiten():
    global stop_threads
    print("Programma wordt afgesloten...")

    stop_threads = True

    # wacht op thread
    if sensor_thread and sensor_thread.is_alive():
        print("Wachten op sensor thread...")
        sensor_thread.join(timeout=2)
        print("Sensor thread beëindigd of timeout bereikt")

    try:
        set_led_color(0, 0, 0)
        led.close()
        print("LED afgesloten")
    except Exception as e:
        print(f"Fout bij afsluiten LED: {e}")

    root.destroy()
    print("Tkinter GUI afgesloten")

root.protocol("WM_DELETE_WINDOW", afsluiten)

# Start de sensor-thread
sensor_thread = threading.Thread(target=sensor_read_thread, daemon=True)
sensor_thread.start()

root.mainloop()
print("Toepassing netjes afgesloten.")
