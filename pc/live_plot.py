"""
live_plot.py - watch the Pico's BCG and ECG in real time (like an oscilloscope).

Usage:
    python live_plot.py --no-ecg               (finds the Pico automatically)
    python live_plot.py --port COM5            (or give the port yourself)
    python live_plot.py --port COM5 --window 15   (show the last 15 s)
    python live_plot.py --port COM5 --no-ecg   (BCG only, ECG not connected yet)
    python live_plot.py --demo                 (no Pico: fake data, to check the script works)

Panels:
  1. BCG raw voltage at GP26 (should sit near 1.65 V)
  2. BCG heartbeat band (1-10 Hz, filtered live) - look for one bump per heartbeat
  3. ECG (AD8232) - look for sharp R-peaks

Close the window or press Ctrl+C to stop. Close the VS Code Serial Monitor first -
only one program can use the COM port at a time.
"""
import argparse, collections, threading, time
import numpy as np
from scipy import signal
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation

FS = 250
SCALE = 3.3 / 65535.0

ap = argparse.ArgumentParser()
ap.add_argument("--port")
ap.add_argument("--window", type=float, default=10.0, help="seconds shown")
ap.add_argument("--demo", action="store_true", help="fake data, no Pico needed")
ap.add_argument("--no-ecg", action="store_true", help="hide the ECG panel (AD8232 not connected)")
args = ap.parse_args()
if not args.port and not args.demo:
    args.port = "auto"

N = int(args.window * FS)
bcg_raw = collections.deque([np.nan] * N, maxlen=N)
bcg_hb = collections.deque([np.nan] * N, maxlen=N)
ecg = collections.deque([np.nan] * N, maxlen=N)
lock = threading.Lock()
status = {"samples": 0, "gaps": 0, "lo": 0, "last_n": None, "msg": "waiting for data..."}

# streaming filters (keep their state between samples)
sos_hb = signal.butter(2, [1.0, 10.0], btype="band", fs=FS, output="sos")
zi_hb = signal.sosfilt_zi(sos_hb) * 0
sos_ecg = signal.butter(2, [0.5, 40.0], btype="band", fs=FS, output="sos")
zi_ecg = signal.sosfilt_zi(sos_ecg) * 0


def handle(n, b, e, lo):
    global zi_hb, zi_ecg
    vb, ve = b * SCALE, e * SCALE
    yb, zi_hb = signal.sosfilt(sos_hb, [vb], zi=zi_hb)
    ye, zi_ecg = signal.sosfilt(sos_ecg, [ve], zi=zi_ecg)
    with lock:
        bcg_raw.append(vb); bcg_hb.append(yb[0] * 1000); ecg.append(ye[0])
        if status["last_n"] is not None and n != status["last_n"] + 1:
            status["gaps"] += 1
        status["last_n"] = n; status["samples"] += 1; status["lo"] = lo


def find_pico():
    from serial.tools import list_ports
    ports = list(list_ports.comports())
    pico = [p for p in ports if p.vid == 0x2E8A]          # Raspberry Pi USB vendor ID
    if pico:
        print(f"Found Pico on {pico[0].device} ({pico[0].description})")
        return pico[0].device
    print("No Pico found. Serial ports on this computer:")
    for p in ports:
        print(f"   {p.device:8s} {p.description}")
    if not ports:
        print("   (none) -> Pico not detected: check the USB cable (must be a data cable) and that it is flashed.")
    raise SystemExit()


def open_port():
    import serial  # pip install pyserial
    if args.port.lower() == "auto":
        args.port = find_pico()
    try:
        ser = serial.Serial(args.port, 115200, timeout=1)
    except serial.SerialException as e:
        raise SystemExit(f"\nCould not open {args.port}: {e}\n"
                         "-> Check the port in Device Manager > Ports (COM & LPT),\n"
                         "   and close the VS Code Serial Monitor / Thonny / other scripts using it.")
    try:
        ser.dtr = True        # tells the Pico a program is listening (it only streams when DTR is set)
    except OSError:
        pass
    ser.reset_input_buffer()
    print(f"Opened {args.port}. Waiting for data...")
    return ser


def serial_reader(ser):
    shown, t_start = 0, time.time()
    while True:
        raw = ser.readline()
        line = raw.decode(errors="ignore").strip()
        if line and shown < 5:
            print("  received:", line)
            shown += 1
        if not line:
            if status["samples"] == 0 and time.time() - t_start > 3:
                print("  ...no data yet. Is the Pico flashed with project-462.uf2 and on this port?")
                t_start = time.time()
            continue
        if line.startswith("#"):
            continue
        p = line.split(",")
        if len(p) == 4 and all(x.isdigit() for x in p):
            handle(*map(int, p))


def demo_reader():
    n, t0 = 0, time.time()
    rng = np.random.default_rng(0)
    while True:
        while n < (time.time() - t0) * FS:
            t = n / FS
            ph = (t * 1.15) % 1.0
            e = 1.5 + 0.9 * np.exp(-((ph - 0.1) / 0.012) ** 2) + 0.01 * rng.standard_normal()
            j = ph - 0.32
            bc = 0.08 * np.exp(-max(j, 0) / 0.15) * np.cos(2 * np.pi * 7 * j) if -0.1 < j < 0.5 else 0
            b = 1.65 + 0.5 * np.sin(2 * np.pi * 0.25 * t) + bc + 0.005 * rng.standard_normal()
            handle(n, int(b / SCALE), int(e / SCALE), 0)
            n += 1
        time.sleep(0.01)


if args.demo:
    threading.Thread(target=demo_reader, daemon=True).start()
else:
    _ser = open_port()
    threading.Thread(target=serial_reader, args=(_ser,), daemon=True).start()

t_axis = np.arange(-N, 0) / FS
NP = 2 if args.no_ecg else 3
fig, ax = plt.subplots(NP, 1, figsize=(11, 3 * NP), sharex=True)
lines = [a.plot(t_axis, np.full(N, np.nan), lw=1)[0] for a in ax]
ax[0].set_ylabel("BCG raw (V)")
ax[1].set_ylabel("BCG 1–10 Hz (mV)")
if NP == 3:
    ax[2].set_ylabel("ECG (V)")
ax[-1].set_xlabel("Time (s)")
for a in ax:
    a.grid(alpha=0.3)
title = fig.suptitle("")


def autoscale(a, y, min_span):
    y = y[~np.isnan(y)]
    if len(y):
        lo, hi = np.percentile(y, 0.5), np.percentile(y, 99.5)
        mid, span = (lo + hi) / 2, max(hi - lo, min_span) * 1.2
        a.set_ylim(mid - span / 2, mid + span / 2)


def update(_):
    with lock:
        data = [np.array(bcg_raw), np.array(bcg_hb), np.array(ecg)]
        s = dict(status)
    for ln, y in zip(lines, data[:NP]):
        ln.set_ydata(y)
    autoscale(ax[0], data[0], 0.05)
    autoscale(ax[1], data[1], 2.0)
    if NP == 3:
        autoscale(ax[2], data[2], 0.1)
    raw = data[0][~np.isnan(data[0])]
    level = f"BCG level {raw[-FS:].mean():.2f} V" if len(raw) else ""
    warn = []
    if len(raw) and (raw[-FS:].min() < 0.1 or raw[-FS:].max() > 3.2):
        warn.append("BCG CLIPPING")
    if s["lo"] and NP == 3:
        warn.append("ECG ELECTRODE OFF")
    if s["gaps"]:
        warn.append(f"{s['gaps']} gaps")
    title.set_text(f"{s['samples'] / FS:6.1f} s received   {level}   " + "   ".join(warn))
    return lines


ani = FuncAnimation(fig, update, interval=100, blit=False, cache_frame_data=False)
plt.tight_layout()
plt.show()
