"""
logger.py - record the Pico's serial stream to a CSV file.

Usage:
    python logger.py --seconds 300 --out data/subject1_matA_upperback.csv
    (finds the Pico's COM port automatically; add --port COM7 to choose one yourself)

Tip: name files by condition (subject, mat, position) - analyze.py and your
statistics later will be much easier.
"""
import argparse, csv, os, sys, time
import serial  # pip install pyserial

ap = argparse.ArgumentParser()
ap.add_argument("--port", default="auto")
ap.add_argument("--seconds", type=float, default=300)
ap.add_argument("--out", required=True)
ap.add_argument("--fs", type=int, default=250)
args = ap.parse_args()

os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
from serial.tools import list_ports


def find_pico():
    ports = list(list_ports.comports())
    pico = [p for p in ports if p.vid == 0x2E8A]          # Raspberry Pi USB vendor ID
    if pico:
        print(f"Found Pico on {pico[0].device} ({pico[0].description})")
        return pico[0].device
    print("No Pico found. Serial ports on this computer:")
    for p in ports:
        print(f"   {p.device:8s} {p.description}")
    if not ports:
        print("   (none) - check the USB data cable and that the Pico is flashed (LED blinking).")
    sys.exit(1)


if args.port.lower() == "auto":
    args.port = find_pico()
try:
    ser = serial.Serial(args.port, 115200, timeout=1)  # baud is ignored by USB CDC
except serial.SerialException as e:
    sys.exit(f"Could not open {args.port}: {e}\n-> Close the VS Code Serial Monitor or any other program using it.")
try:
    ser.dtr = True   # the Pico only streams when a program has the port open with DTR set
except OSError:
    pass
ser.reset_input_buffer()
ser.write(b"?\n")   # ask the board to print its status (gain, DAC)

target = int(args.seconds * args.fs)
rows, last_n, gaps, late = 0, None, 0, 0
t_start = time.time()
print(f"Recording {args.seconds:.0f} s to {args.out} ... Ctrl+C to stop early")
with open(args.out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["n", "bcg", "ecg", "lo"])
    try:
        while rows < target:
            line = ser.readline().decode(errors="ignore").strip()
            if not line:
                continue
            if line.startswith("#"):
                if "late" in line or "overflow" in line:
                    late += 1
                print("  Pico:", line[1:].strip())      # board status (gain, DAC, ...)
                continue
            parts = line.split(",")
            if len(parts) != 4 or not all(p.isdigit() for p in parts):
                continue  # header or partial line
            n = int(parts[0])
            if last_n is not None and n != last_n + 1:
                gaps += 1
            last_n = n
            w.writerow(parts)
            rows += 1
            if rows % (args.fs * 10) == 0:
                print(f"  {rows / args.fs:5.0f} s   lead-off={parts[3]}")
    except KeyboardInterrupt:
        print("Stopped by user.")
ser.close()
dt = time.time() - t_start
print(f"Saved {rows} samples ({rows / args.fs:.1f} s) in {dt:.1f} s wall time.")
if gaps or late:
    print(f"WARNING: {gaps} sample-index gaps, {late} late-sample flags - check USB/cable.")
