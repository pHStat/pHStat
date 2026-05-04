import tkinter as tk

def print_values():
    print(f"Pompduur: {slider_pompduur.get()} s")
    print(f"Pauzeduur: {slider_pauzeduur.get()} s")

root = tk.Tk()
root.title("Slider test")

frame = tk.Frame(root)
frame.pack(padx=20, pady=20)

slider_pompduur = tk.Scale(frame, from_=1, to=60, orient=tk.HORIZONTAL, length=200, label="Pompduur (sec)")
slider_pompduur.pack()

slider_pauzeduur = tk.Scale(frame, from_=0, to=120, orient=tk.HORIZONTAL, length=200, label="Pauzeduur (sec)")
slider_pauzeduur.pack()

tk.Button(frame, text="Print waarden", command=print_values).pack(pady=10)

root.mainloop()
