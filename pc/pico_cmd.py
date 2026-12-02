"""
pico_cmd.py - send a command to the Pico and show its reply (no Serial Monitor needed).

Examples:
    python pc\\pico_cmd.py h 15      heartbeat output (GP14) gain = 15
    python pc\\pico_cmd.py b 4       breathing output (GP15) gain = 4
    python pc\\pico_cmd.py ?         show status and current gains

Close monitor.py / logger.py / live_plot.py first (only one program can use the port).
Gains reset to the firmware defaults (x8, x3) when the Pico is unplugged.
"""
import sys, time
import serial
from serial.tools import list_ports

cmd = " ".join(sys.argv[1:]).strip() or "?"
pico = [p for p in list_ports.comports() if p.vid == 0x2E8A]
if not pico:
    sys.exit("No Pico found - check the USB cable.")
port = pico[0].device
try:
    s = serial.Serial(port, 115200, timeout=0.2)
except serial.SerialException as e:
    sys.exit(f"Could not open {port}: {e}\n-> close monitor.py / logger.py / live_plot.py / Serial Monitor first.")
s.dtr = True
time.sleep(0.3)
s.reset_input_buffer()
s.write((cmd + "\n").encode())
end = time.time() + 1.0
out = []
while time.time() < end:
    line = s.readline().decode(errors="ignore").strip()
    if line.startswith("#"):
        out.append(line)
s.close()
print(f"Sent '{cmd}' to {port}")
for line in out:
    print("  Pico:", line[1:].strip())
if not out:
    print("  (no reply - is the new PWM firmware flashed?)")
