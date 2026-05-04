import tkinter as tk
from tkinter import messagebox
import threading
import serial
import time

SERIAL_PORT = '/dev/ttyACM0'
BAUDRATE = 9600

def background_task(v4, v7, v10):
    try:
        with serial.Serial(SERIAL_PORT, BAUDRATE, timeout=2) as ser:
            time.sleep(2)  # Arduino opstarten
            for cmd in (f"CAL:4:{v4}\n", f"CAL:7:{v7}\n", f"CAL:10:{v10}\n", "CAL:APPLY\n"):
                ser.write(cmd.encode())
    except Exception as e:
        root.after(0, lambda: messagebox.showerror("Fout", f"Seriële fout: {e}"))
    else:
        root.after(0, lambda: messagebox.showinfo("Klaar", "Kalibratie succesvol verzonden"))

def send_calibratie():
    try:
        v4 = float(entry_ph4.get())
        v7 = float(entry_ph7.get())
        v10 = float(entry_ph10.get())
    except ValueError:
        messagebox.showerror("Fout", "Use valid numbers!")
        return
    threading.Thread(target=background_task, args=(v4, v7, v10), daemon=True).start()

root = tk.Tk()
root.attributes('-topmost', True)
root.lift()
root.title("Kalibratie")

tk.Label(root, text="pH4 voltage:").grid(row=0, column=0)
entry_ph4 = tk.Entry(root); entry_ph4.grid(row=0, column=1)
tk.Label(root, text="pH7 voltage:").grid(row=1, column=0)
entry_ph7 = tk.Entry(root); entry_ph7.grid(row=1, column=1)
tk.Label(root, text="pH10 voltage:").grid(row=2, column=0)
entry_ph10 = tk.Entry(root); entry_ph10.grid(row=2, column=1)

tk.Button(root, text="Verstuur", command=send_calibratie).grid(row=3, column=0, columnspan=2)

root.mainloop()
