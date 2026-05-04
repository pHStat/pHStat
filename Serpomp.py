import serial
import time
import sys

# === Instellingen ===
POMP_PORT = "/dev/ttyAMA0"   # de UART op GPIO14/15
POMP_BAUD = 9600
POMP_ADDR = "1"              # adres van Harvard pomp

def stuur_en_log(cmd, ser):
    print(f"➡️  Stuur: {repr(cmd)}")
    ser.write(cmd.encode())
    time.sleep(0.2)
    resp = ser.read(64)
    print(f"⬅️  Ontvang: {resp!r}")
    return resp

def main():
    print("=== UART / POMP TEST ===")
    print(f"Open {POMP_PORT} @ {POMP_BAUD} baud...")
    try:
        ser = serial.Serial(
            port=POMP_PORT,
            baudrate=POMP_BAUD,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_TWO,
            timeout=1
        )
    except Exception as e:
        print(f"❌ Fout bij openen poort: {e}")
        sys.exit(1)

    time.sleep(1)
    print("✅ Poort geopend")

    # --- Basiscommunicatie test ---
    stuur_en_log("\r", ser)             # reset
    time.sleep(0.2)
    stuur_en_log(f"{POMP_ADDR}VER\r", ser)  # vraag firmwareversie op
    time.sleep(0.5)

    print("\n=== Pomp RUN/STOP test ===")
    stuur_en_log(f"{POMP_ADDR}RUN\r", ser)
    stuur_en_log("\r", ser)
    print("⏳ Wacht 5 seconden terwijl pomp zou moeten draaien...")
    time.sleep(5)
    stuur_en_log(f"{POMP_ADDR}STP\r", ser)
    stuur_en_log("\r", ser)

    ser.close()
    print("\n✅ Test klaar. Controleer of de pomp fysiek bewoog of geluid maakte.")

if __name__ == "__main__":
    main()
