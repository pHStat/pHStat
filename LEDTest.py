from gpiozero import RGBLED
from time import sleep

# Gebruik BCM-pin nummers — bijvoorbeeld GPIO17, GPIO27, GPIO22
led = RGBLED(red=17, green=27, blue=22, active_high=True)

kleuren = [
    ((1, 0, 0), "Rood"),
    ((0, 1, 0), "Groen"),
    ((0, 0, 1), "Blauw"),
    ((1, 1, 1), "Wit"),
    ((0, 0, 0), "Uit"),
]

for kleur, naam in kleuren:
    led.color = kleur
    print(f"Kleur: {naam}")
    sleep(1)
