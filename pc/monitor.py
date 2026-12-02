"""
monitor.py - record AND watch the BCG live, styled like a bedside patient monitor.

It does what logger.py does (saves the CSV) and shows a live display at the same time,
so you no longer need to run logger.py and live_plot.py separately (only one program
can use the Pico's COM port at a time).

Usage:
    python pc\\monitor.py --seconds 180 --out data\\T16_back.csv     (record + display)
    python pc\\monitor.py                                           (display only, nothing saved)
    python pc\\monitor.py --ecg --out data\\T20.csv                  (also show the ECG / pulse trace on GP26)
    python pc\\monitor.py --demo                                    (no Pico: fake data to test the screen)

Screen:
    green  trace  = heartbeat band of the BCG (1-10 Hz), sweeping left to right like an ECG monitor
    cyan   trace  = breathing (0.1-0.7 Hz)
    yellow trace  = ECG / pulse sensor on GP26 (only with --ecg)
    HR  = heart rate from the BCG (last 10 s);  RR = breathing rate (last 30 s); t = elapsed time
    (recording progress is printed in the terminal, not on the screen)
    "--" means the signal is not trustworthy right now (moving, clipping, or not enough data yet)

Recording stops automatically after --seconds (the display keeps running); close the
window or press Ctrl+C to quit. The CSV is the same format as logger.py, so analyze.py works on it.
"""
import argparse, collections, csv, os, sys, threading, time
import numpy as np
from scipy import signal
import matplotlib
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation

FS = 250
SCALE = 3.3 / 65535.0

ap = argparse.ArgumentParser()
ap.add_argument("--port", default="auto")
ap.add_argument("--out", help="CSV file to save (leave out to only watch)")
ap.add_argument("--seconds", type=float, default=180, help="recording length")
ap.add_argument("--sweep", type=float, default=8.0, help="seconds across the screen")
ap.add_argument("--ecg", action="store_true", help="show the GP26 trace (ECG or pulse sensor)")
ap.add_argument("--demo", action="store_true", help="fake data, no Pico needed")
ap.add_argument("--headless", type=float, default=0, help=argparse.SUPPRESS)  # testing: run N s, save png
args = ap.parse_args()

# ---------------------------------------------------------------- shared state
incoming = collections.deque()          # (n, bcg, ecg, lo) tuples from the reader thread
lock = threading.Lock()
rec = {"rows": 0, "target": int(args.seconds * FS), "done": args.out is None, "gaps": 0,
       "last_n": None, "t0": None, "msg": "waiting for data..."}


def find_pico():
    from serial.tools import list_ports
    ports = list(list_ports.comports())
    pico = [p for p in ports if p.vid == 0x2E8A]
    if pico:
        print(f"Found Pico on {pico[0].device} ({pico[0].description})")
        return pico[0].device
    print("No Pico found. Serial ports on this computer:")
    for p in ports:
        print(f"   {p.device:8s} {p.description}")
    sys.exit("Check the USB data cable and that the Pico is flashed with project-462.uf2.")


def open_port():
    import serial
    port = find_pico() if args.port.lower() == "auto" else args.port
    try:
        ser = serial.Serial(port, 115200, timeout=1)
    except serial.SerialException as e:
        sys.exit(f"Could not open {port}: {e}\n-> Close logger.py / live_plot.py / the VS Code Serial Monitor.")
    try:
        ser.dtr = True
    except OSError:
        pass
    ser.reset_input_buffer()
    ser.write(b"?\n")
    return ser


def record_row(writer, fh, parts):
    if rec["done"]:
        return
    writer.writerow(parts)
    rec["rows"] += 1
    if rec["rows"] >= rec["target"]:
        rec["done"] = True
        fh.flush()
        print(f"Recording finished: {rec['rows']} samples ({rec['rows'] / FS:.0f} s) saved to {args.out}")
        print(f"Next: python pc\\analyze.py {args.out}" + ("" if args.ecg else " --no-ecg"))


def serial_reader(ser, writer, fh):
    while True:
        line = ser.readline().decode(errors="ignore").strip()
        if not line:
            continue
        if line.startswith("#"):
            print("  Pico:", line[1:].strip())
            continue
        p = line.split(",")
        if len(p) != 4 or not all(x.isdigit() for x in p):
            continue
        n, b, e, lo = map(int, p)
        with lock:
            if rec["last_n"] is not None and n != rec["last_n"] + 1:
                rec["gaps"] += 1
            rec["last_n"] = n
            if rec["t0"] is None:
                rec["t0"] = time.time()
            incoming.append((n, b, e, lo))
            if writer is not None:
                record_row(writer, fh, p)


def demo_reader(writer, fh):
    rng = np.random.default_rng(1)
    n, t0 = 0, time.time()
    rec["t0"] = t0
    speed = 20.0 if args.headless else 1.0
    while True:
        while n < (time.time() - t0) * FS * speed:
            t = n / FS
            ph = (t * 1.12) % 1.0
            e = 0.8 + 0.6 * np.exp(-((ph - 0.08) / 0.012) ** 2) + 0.005 * rng.standard_normal()
            j = ph - 0.32
            hb = 0.06 * np.exp(-max(j, 0) / 0.12) * np.cos(2 * np.pi * 7 * j) if -0.08 < j < 0.5 else 0
            b = 1.35 + 0.35 * np.sin(2 * np.pi * 0.23 * t) + hb + 0.004 * rng.standard_normal()
            row = [str(n), str(int(b / SCALE)), str(int(e / SCALE)), "0"]
            with lock:
                incoming.append((n, int(b / SCALE), int(e / SCALE), 0))
                if writer is not None:
                    record_row(writer, fh, row)
            n += 1
        time.sleep(0.005)


# ---------------------------------------------------------------- recording file + reader thread
writer = fh = None
if args.out:
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    fh = open(args.out, "w", newline="")
    writer = csv.writer(fh)
    writer.writerow(["n", "bcg", "ecg", "lo"])
    print(f"Recording {args.seconds:.0f} s to {args.out}  (close the window or Ctrl+C to stop early)")
if args.demo:
    threading.Thread(target=demo_reader, args=(writer, fh), daemon=True).start()
else:
    ser = open_port()
    threading.Thread(target=serial_reader, args=(ser, writer, fh), daemon=True).start()

# ---------------------------------------------------------------- signal processing (main thread)
HIST = 40 * FS                                    # 40 s of history for the rate estimates
raw_h = collections.deque(maxlen=HIST)            # BCG volts
hb_h = collections.deque(maxlen=HIST)             # heartbeat band, mV
br_h = collections.deque(maxlen=HIST)             # breathing band, V
ecg_h = collections.deque(maxlen=HIST)
sos_hb = signal.butter(2, [1.0, 10.0], "band", fs=FS, output="sos")
sos_br = signal.butter(2, [0.1, 0.7], "band", fs=FS, output="sos")
sos_ecg = signal.butter(2, [0.5, 30.0], "band", fs=FS, output="sos")
sos_notch = signal.tf2sos(*signal.iirnotch(60.0, 30.0, fs=FS))
z = {"hb": np.zeros((sos_hb.shape[0], 2)), "br": np.zeros((sos_br.shape[0], 2)),
     "ecg": np.zeros((sos_ecg.shape[0], 2)), "n1": np.zeros((1, 2)), "n2": np.zeros((1, 2))}
primed = {"v": False}

SW = int(args.sweep * FS)                         # samples across the screen
GAP = int(0.25 * FS)                              # blank "eraser" ahead of the sweep
scr_hb = np.full(SW, np.nan); scr_br = np.full(SW, np.nan); scr_ecg = np.full(SW, np.nan)
pos = {"i": 0, "total": 0}
est = {"hr": None, "rr": None, "q": "WAIT", "clip": 0.0, "last": 0.0}


def process_new():
    with lock:
        batch = list(incoming); incoming.clear()
    if not batch:
        return
    a = np.array(batch, dtype=float)
    vb, ve = a[:, 1] * SCALE, a[:, 2] * SCALE
    if not primed["v"]:                           # start filters at the current level (no big start-up step)
        z["n1"] = signal.sosfilt_zi(sos_notch) * vb[0]
        z["n2"] = signal.sosfilt_zi(sos_notch) * ve[0]
        primed["v"] = True
    xb, z["n1"] = signal.sosfilt(sos_notch, vb, zi=z["n1"])
    xe, z["n2"] = signal.sosfilt(sos_notch, ve, zi=z["n2"])
    hb, z["hb"] = signal.sosfilt(sos_hb, xb, zi=z["hb"])
    br, z["br"] = signal.sosfilt(sos_br, xb, zi=z["br"])
    ec, z["ecg"] = signal.sosfilt(sos_ecg, xe, zi=z["ecg"])
    raw_h.extend(vb); hb_h.extend(hb * 1000); br_h.extend(br); ecg_h.extend(ec)
    for k in range(len(vb)):                      # write into the sweeping screen buffers
        i = pos["i"]
        scr_hb[i] = hb[k] * 1000; scr_br[i] = br[k]; scr_ecg[i] = ec[k]
        pos["i"] = (i + 1) % SW
        pos["total"] += 1
    j = np.arange(pos["i"], pos["i"] + GAP) % SW  # eraser gap in front of the pen
    scr_hb[j] = np.nan; scr_br[j] = np.nan; scr_ecg[j] = np.nan


def estimate():
    """Rates from the history; '--' unless the signal looks clean."""
    n = len(raw_h)
    if n < 10 * FS:
        est.update(hr=None, rr=None, q="WAIT"); return
    raw = np.asarray(raw_h)
    last10 = raw[-10 * FS:]
    est["clip"] = float(np.mean((last10 < 0.03) | (last10 > 3.25)))
    # movement: 1 s rolling SD of the heartbeat band vs its typical level over the history
    hb = np.asarray(hb_h)
    sd = np.array([hb[k:k + FS].std() for k in range(max(0, n - 30 * FS), n - FS + 1, FS // 2)])
    moving = len(sd) > 4 and sd[-8:].max() > 4 * np.median(sd)
    q = "CLIP" if est["clip"] > 0.01 else ("MOVING" if moving else "GOOD")
    est["q"] = q
    # heart rate: autocorrelation of the heartbeat-band envelope, last 10 s
    seg = hb[-10 * FS:]
    env = np.abs(signal.hilbert(seg))
    env = signal.sosfiltfilt(signal.butter(2, 3.0, fs=FS, output="sos"), env)
    env -= env.mean()
    ac = np.correlate(env, env, "full")[len(env) - 1:]
    hr = None
    if ac[0] > 0:
        ac /= ac[0]
        lo, hi = int(0.4 * FS), int(1.5 * FS)           # 40-150 bpm
        pk, prop = signal.find_peaks(ac[lo:hi], height=0.3)
        if len(pk):
            best = pk[np.argmax(prop["peak_heights"])] + lo
            hr = 60.0 * FS / best
    est["hr"] = hr if q == "GOOD" else None
    # breathing rate: peaks of the breathing band, last 30 s
    rr = None
    if n >= 20 * FS:
        b = np.asarray(br_h)[-30 * FS:]
        pk, _ = signal.find_peaks(b, distance=int(1.5 * FS), prominence=0.3 * np.std(b) * 2)
        if len(pk) >= 3:
            iv = np.diff(pk) / FS
            if np.std(iv) / np.mean(iv) < 0.5:
                rr = 60.0 / np.median(iv)
    est["rr"] = rr if q != "CLIP" else None


# ---------------------------------------------------------------- the monitor screen
BG, GRID, GRID2 = "#000000", "#0b3d0b", "#062006"
C_HB, C_BR, C_ECG, C_TXT = "#33ff66", "#33ddff", "#ffdd33", "#cfcfcf"
plt.rcParams["toolbar"] = "None"
fig = plt.figure(figsize=(13, 7), facecolor=BG)
try:
    fig.canvas.manager.set_window_title("BCG monitor")
except Exception:
    pass
NTR = 3 if args.ecg else 2
gs = fig.add_gridspec(NTR, 2, width_ratios=[4.2, 1], left=0.03, right=0.99, top=0.93, bottom=0.04,
                      hspace=0.08, wspace=0.03)
x = np.arange(SW) / FS
trace_axes, trace_lines = [], []
specs = [("BCG  heartbeat 1-10 Hz", C_HB), ("RESP  breathing", C_BR)] + ([("GP26  ECG / pulse", C_ECG)] if args.ecg else [])
for r, (lab, col) in enumerate(specs):
    a = fig.add_subplot(gs[r, 0], facecolor=BG)
    a.set_xlim(0, args.sweep)
    a.set_xticks(np.arange(0, args.sweep + 0.01, 1.0)); a.set_xticks(np.arange(0, args.sweep, 0.2), minor=True)
    a.set_yticks([]); a.tick_params(colors=GRID, labelbottom=False, labelleft=False, length=0, which="both")
    a.grid(True, which="major", color=GRID, lw=0.8); a.grid(True, which="minor", axis="x", color=GRID2, lw=0.5)
    for s in a.spines.values():
        s.set_color(GRID)
    a.text(0.005, 0.95, lab, transform=a.transAxes, color=col, fontsize=11, va="top", family="monospace")
    ln, = a.plot(x, np.full(SW, np.nan), color=col, lw=1.4)
    trace_axes.append(a); trace_lines.append(ln)
scale_txt = [a.text(0.995, 0.95, "", transform=a.transAxes, color="#3fa03f", fontsize=9, ha="right", va="top",
                    family="monospace", alpha=0.9) for a in trace_axes]

side = fig.add_subplot(gs[:, 1], facecolor=BG); side.axis("off")
side.add_patch(plt.Rectangle((0, 0), 1, 1, transform=side.transAxes, fill=False, ec=GRID, lw=1))
T = lambda y, s, c, fs, w="normal": side.text(0.08, y, s, color=c, fontsize=fs, weight=w,
                                                transform=side.transAxes, family="monospace", va="center")
T(0.95, "HR  bpm", C_HB, 12)
hr_txt = T(0.84, "--", C_HB, 44, "bold")
T(0.70, "RR  br/min", C_BR, 12)
rr_txt = T(0.59, "--", C_BR, 44, "bold")
q_txt = T(0.39, "WAIT", C_TXT, 18, "bold")
clip_txt = T(0.32, "", C_TXT, 11)
rec_txt = T(0.21, "", "#ff4040", 14, "bold")
for _t in (q_txt, clip_txt, rec_txt):      # signal-quality / REC / SAVED not shown on screen
    _t.set_visible(False)
time_txt = T(0.40, "", C_TXT, 14)
info_txt = T(0.06, "", "#808080", 9)
title = fig.text(0.03, 0.965, "UNDER-MATTRESS BCG MONITOR", color=C_TXT, fontsize=13, family="monospace", weight="bold")
level_txt = fig.text(0.81, 0.965, "", color="#808080", fontsize=10, family="monospace", ha="right")


def set_range(a, arr, min_span, unit, txt):
    y = arr[~np.isnan(arr)]
    if len(y) < FS:
        return
    lo, hi = np.percentile(y, 1), np.percentile(y, 99)
    span = max(hi - lo, min_span) * 1.4
    cur = a.get_ylim()
    mid = (lo + hi) / 2
    if abs((cur[1] - cur[0]) - span) / span > 0.25 or not (cur[0] < mid < cur[1]):   # rescale only on big change
        a.set_ylim(mid - span / 2, mid + span / 2)
    txt.set_text(f"{span / 5:.3g} {unit}/div")
    a.set_yticks(np.linspace(*a.get_ylim(), 6)[1:-1])


frame = {"k": 0}


def update(_):
    process_new()
    for ln, arr in zip(trace_lines, [scr_hb, scr_br, scr_ecg][:NTR]):
        ln.set_ydata(arr)
    frame["k"] += 1
    if frame["k"] % 10 == 0:                      # rates + scaling once a second
        estimate()
        set_range(trace_axes[0], scr_hb, 5.0, "mV", scale_txt[0])
        set_range(trace_axes[1], scr_br, 0.05, "V", scale_txt[1])
        if args.ecg:
            set_range(trace_axes[2], scr_ecg, 0.1, "V", scale_txt[2])
        hr_txt.set_text(f"{est['hr']:.0f}" if est["hr"] else "--")
        rr_txt.set_text(f"{est['rr']:.0f}" if est["rr"] else "--")
        col = {"GOOD": "#33ff66", "MOVING": "#ffaa00", "CLIP": "#ff4040", "WAIT": C_TXT}[est["q"]]
        q_txt.set_text({"GOOD": "GOOD", "MOVING": "MOVEMENT", "CLIP": "CLIPPING", "WAIT": "SETTLING"}[est["q"]])
        q_txt.set_color(col)
        clip_txt.set_text(f"clip {100 * est['clip']:.0f}%")
        if len(raw_h):
            level_txt.set_text(f"BCG level {np.mean(list(raw_h)[-FS:]):.2f} V")
    with lock:
        r = dict(rec)
    t_rx = pos["total"] / FS
    time_txt.set_text(f"t {int(t_rx // 60):02d}:{int(t_rx % 60):02d}")
    if args.out:
        if not r["done"]:
            blink = "●" if int(time.time() * 2) % 2 == 0 else " "
            rec_txt.set_text(f"{blink} REC {r['rows'] / FS:3.0f}/{args.seconds:.0f}s")
        else:
            rec_txt.set_text("■ SAVED"); rec_txt.set_color("#33ff66")
    else:
        rec_txt.set_text("not recording"); rec_txt.set_color("#808080")
    info_txt.set_text((f"{r['gaps']} gaps  " if r["gaps"] else "") + ("DEMO" if args.demo else ""))
    if pos["total"] == 0:
        level_txt.set_text("waiting for data from the Pico...")
    return trace_lines


if args.headless:                                  # test mode: run, then save a screenshot
    matplotlib.use("Agg")
    t_end = time.time() + args.headless
    while time.time() < t_end:
        update(0); time.sleep(0.1)
    fig.savefig("monitor_test.png", facecolor=BG, dpi=80)
    print("est", est, "rows", rec["rows"])
    sys.exit(0)

ani = FuncAnimation(fig, update, interval=100, blit=False, cache_frame_data=False)
try:
    plt.show()
except KeyboardInterrupt:
    pass
if fh:
    fh.flush(); fh.close()
    if not rec["done"]:
        print(f"Stopped early: {rec['rows']} samples ({rec['rows'] / FS:.1f} s) saved to {args.out}")
