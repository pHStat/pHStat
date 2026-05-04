import serial
import time

# Open seriële poort
ser = serial.Serial(
    '/dev/serial0',    # UART naar MAX3232 → PHD 2000
    baudrate=9600,
    bytesize=serial.EIGHTBITS,
    parity=serial.PARITY_NONE,
    stopbits=serial.STOPBITS_ONE,
    timeout=1           # 1 seconde timeout op readline()
)

# Eventueel eerst een korte pauze
time.sleep(0.5)

# Commando sturen om te starten
ser.write(b'RUN\r')   # of b'RUN\n' afhankelijk van PHD 2000

# Optioneel: antwoord lezen
response = ser.readline()
print('Antwoord:', response)

ser.close()
