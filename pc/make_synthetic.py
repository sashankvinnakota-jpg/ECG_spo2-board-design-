"""
make_synthetic.py - generate a fake recording in the same CSV format as logger.py,
so you can test analyze.py before the hardware works.

    python make_synthetic.py --seconds 300 --out data/synthetic.csv
"""
import argparse, os
import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("--seconds", type=float, default=300)
ap.add_argument("--out", default="data/synthetic.csv")
ap.add_argument("--fs", type=int, default=250)
args = ap.parse_args()
fs, N = args.fs, int(args.seconds * args.fs)
rng = np.random.default_rng(1)
t = np.arange(N) / fs

# respiration: ~15 breaths/min with slow drift
resp_f = 0.25 + 0.03 * np.sin(2 * np.pi * t / 120)
resp = np.sin(2 * np.pi * np.cumsum(resp_f) / fs)

# beat times: ~68 bpm with variability and respiratory sinus arrhythmia
beats, tb = [], 0.5
while tb < args.seconds - 1:
    beats.append(tb)
    tb += 60 / (68 + 4 * np.sin(2 * np.pi * tb / 40)) + 0.03 * rng.standard_normal() \
          + 0.02 * np.interp(tb, t, resp)
beats = np.array(beats)

ecg = np.zeros(N); bcg = np.zeros(N)
for b in beats:
    amp = 1 + 0.12 * np.interp(b, t, resp)            # respiration modulates R amplitude
    ecg += amp * 0.9 * np.exp(-((t - b) / 0.012) ** 2)            # R
    ecg -= 0.15 * np.exp(-((t - b - 0.03) / 0.012) ** 2)          # S
    ecg += 0.12 * np.exp(-((t - b + 0.16) / 0.03) ** 2)           # P
    ecg += 0.25 * np.exp(-((t - b - 0.28) / 0.05) ** 2)           # T
    tj = t - (b + 0.22 + 0.01 * rng.standard_normal())            # J-peak ~220 ms after R
    m = (tj > -0.15) & (tj < 0.6)
    bcg[m] += 0.08 * np.exp(-tj[m] / 0.15 * (tj[m] > 0)) * np.cos(2 * np.pi * 7 * tj[m])

ecg_v = 1.5 + ecg + 0.02 * rng.standard_normal(N) + 0.03 * np.sin(2 * np.pi * 60 * t)
bcg_v = 1.65 + 0.5 * resp + bcg + 0.01 * rng.standard_normal(N) + 0.02 * np.sin(2 * np.pi * 60 * t)
to_u16 = lambda v: np.clip(np.round(v / 3.3 * 65535), 0, 65535).astype(int)

os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
with open(args.out, "w") as f:
    f.write("n,bcg,ecg,lo\n")
    for i, (b_, e_) in enumerate(zip(to_u16(bcg_v), to_u16(ecg_v))):
        f.write(f"{i},{b_},{e_},0\n")
print(f"Wrote {N} samples to {args.out}  (true mean HR ~{60 / np.mean(np.diff(beats)):.1f} bpm)")
