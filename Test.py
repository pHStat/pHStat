import serial

try:
    with serial.Serial('/dev/ttyACM0', 9600, timeout=2) as ser:
        ser.write(b'TEST\n')
    print("TEST succesvol verzonden!")
except Exception as e:
    print("Fout:", e)
