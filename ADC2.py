#!/usr/bin/env python3
import time
import board
import busio
import adafruit_ads1x15.ads1115 as ADS
from adafruit_ads1x15.analog_in import AnalogIn

# I2C bus openen
i2c = busio.I2C(board.SCL, board.SDA)

# ADS1115 object
ads = ADS.ADS1115(i2c)

# Kanaal A0 uitlezen
chan = AnalogIn(ads, ADS.P0)

while True:
    print(f"Raw: {chan.value}, Voltage: {chan.voltage:.3f} V")
    time.sleep(1)
    main()
