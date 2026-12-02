"""
analyze.py - process one recording from logger.py (BCG + optional ECG).

Usage:
    python pc\\analyze.py data\\T5_chest_ecg.csv
    python pc\\analyze.py data\\T1_bench_quiet.csv --no-ecg
    python pc\\analyze.py data\\T6_paced.csv --paced "0-120:6,120-240:12,240-360:18"
        (--paced gives the true breathing rate for time ranges in seconds from the
         start of the recording, e.g. when breathing to a metronome)

Results go to results\\<file name>\\ unless you give --out.

Pipeline (methods follow the two project papers where noted)
  1. Signal quality: clipping (0 V / 3.3 V), movement (rolling-SD "stability gate",
     as in Chokalingam et al. 2026), ECG lead-off. Bad stretches are shaded in the plots
     and excluded from every metric.
  2. ECG: R-peaks (Pan-Tompkins-style) -> reference heart rate.
  3. BCG heart: 1-10 Hz band, J-peaks -> heart rate in 10 s windows (Albukhari et al.
     2019 used ~10 s windows and a +/-5 bpm acceptance criterion).
  4. BCG respiration (Chokalingam et al. 2026): median filter + detrend, 0.1-0.7 Hz
     band-pass, peak detection, RR = 60 / median breath interval, quality score;
     120 s windows every 60 s (60/30 s for short recordings). A spectral estimate is
     kept for comparison.
  5. Reference RR: paced-breathing schedule (--paced) if given, otherwise ECG-derived
     respiration (EDR, weaker).
  6. Metrics: detection rate, MAE, RMSE, bias, 95% limits of agreement, Pearson r,
     % within +/-5 bpm (HR) and +/-3 breaths/min (RR); beat sensitivity / PPV.
"""
import argparse, os, json
import numpy as np
import pandas as pd
from scipy import signal, stats, interpolate, ndimage
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# ----------------------------- CONFIG -----------------------------
FS = 250
VREF_ADC = 3.3
CLIP_LO, CLIP_HI = 0.03, 3.25     # V: samples outside are "clipped"
MOTION_FACTOR = 4.0               # rolling SD > 4x its median -> movement
ECG_BAND = (0.5, 40.0)
BCG_BAND = (1.0, 10.0)
RESP_BAND = (0.1, 0.7)            # Chokalingam et al.: 0.1-0.7 Hz (6-42 br/min)
RJ_WINDOW = (0.10, 0.45)          # s, J-peak expected this long after an R-peak
MIN_BEAT_GAP = 0.40               # s (max 150 bpm)
HR_WIN, HR_STEP = 10, 5           # s
HR_TOL, RR_TOL = 5.0, 3.0         # acceptance: +/-5 bpm (Albukhari), +/-3 br/min
MAX_BAD_FRAC = 0.10               # window rejected if >10% of it is bad
# ------------------------------------------------------------------


def bandpass(x, lo, hi, order=2):
    sos = signal.butter(order, [lo, hi], btype="band", fs=FS, output="sos")
    return signal.sosfiltfilt(sos, x)


def notch(x, f0, q=30):
    b, a = signal.iirnotch(f0, q, FS)
    return signal.filtfilt(b, a, x)


def rolling_sd(x, win_s):
    w = max(int(win_s * FS), 3)
    m = ndimage.uniform_filter1d(x, w)
    m2 = ndimage.uniform_filter1d(x * x, w)
    return np.sqrt(np.clip(m2 - m * m, 0, None))


def dilate(mask, s):
    return ndimage.binary_dilation(mask, iterations=max(int(s * FS), 1)) if mask.any() else mask


# ---------------------------- quality -----------------------------
def pinned_runs(mask, min_s):
    """keep only runs of True that last at least min_s seconds"""
    out = np.zeros_like(mask)
    edges = np.flatnonzero(np.diff(np.r_[0, mask.astype(int), 0]))
    for a, b in zip(edges[::2], edges[1::2]):
        if b - a >= min_s * FS:
            out[a:b] = True
    return out


def quality_masks(bcg, ecg, lo, use_ecg):
    clip_b = (bcg < CLIP_LO) | (bcg > CLIP_HI)
    hp = bandpass(bcg, 0.5, 20.0)
    rsd = rolling_sd(hp, 2.0)
    motion = rsd > MOTION_FACTOR * np.median(rsd)
    bad_b = dilate(clip_b | motion, 1.0)
    if use_ecg:
        clip_e = (ecg < CLIP_LO) | (ecg > CLIP_HI) | (lo > 0)
        # amplifier saturation: output pinned at its own max or min for >= 0.1 s
        sat = pinned_runs(ecg >= ecg.max() - 0.01, 0.1) | pinned_runs(ecg <= ecg.min() + 0.01, 0.1)
        bad_e = dilate(clip_e | sat, 0.5)
    else:
        clip_e = bad_e = np.zeros_like(bad_b)
    return {"bcg_clip": clip_b, "motion": motion, "bad_bcg": bad_b, "ecg_clip": clip_e, "bad_ecg": bad_e}


def quality_report(t, bcg, ecg, masks, use_ecg):
    hb = bandpass(bcg, *BCG_BAND)
    quiet = rolling_sd(hb, 10.0)
    good = ~masks["bad_bcg"]
    rep = {
        "duration_s": round(float(t[-1] - t[0]), 1),
        "bcg_baseline_V": round(float(np.median(bcg)), 3),
        "bcg_clipped_pct": round(100 * float(masks["bcg_clip"].mean()), 1),
        "bcg_motion_pct": round(100 * float(masks["motion"].mean()), 1),
        "bcg_usable_pct": round(100 * float(good.mean()), 1),
        "bcg_noise_mV_rms_quietest_10s": round(1000 * float(np.min(quiet[good])) if good.any() else float("nan"), 2),
        "bcg_cardiac_band_mV_p2p": round(1000 * float(np.percentile(hb[good], 95) - np.percentile(hb[good], 5)), 2) if good.any() else None,
    }
    if use_ecg:
        rep["ecg_usable_pct"] = round(100 * float((~masks["bad_ecg"]).mean()), 1)
    warn = []
    if not 0.5 < rep["bcg_baseline_V"] < 2.8:
        warn.append(f"BCG baseline {rep['bcg_baseline_V']} V is far from mid-range (~1.4-1.65 V): check the level shifter.")
    if rep["bcg_clipped_pct"] > 1:
        warn.append(f"BCG clipped {rep['bcg_clipped_pct']}% of the time: lower the gain or fix the level shift.")
    if rep["bcg_motion_pct"] > 20:
        warn.append("Lots of movement detected: tape the sensor and cable down, keep still.")
    if use_ecg and rep["ecg_usable_pct"] < 70:
        warn.append("ECG unusable most of the time: check electrodes/leads (or run with --no-ecg).")
    rep["warnings"] = warn
    return rep


# ------------------------------ ECG -------------------------------
def detect_r_peaks(ecg_f, bad):
    d = np.diff(ecg_f, prepend=ecg_f[0])
    w = int(0.12 * FS)
    energy = np.convolve(d ** 2, np.ones(w) / w, mode="same")
    energy[bad] = 0
    if not energy.any():
        return np.array([], int), 1
    pk, _ = signal.find_peaks(energy, height=0.3 * np.percentile(energy[~bad], 99),
                              distance=int(MIN_BEAT_GAP * FS))
    sign = 1 if np.percentile(ecg_f[~bad], 99.5) >= -np.percentile(ecg_f[~bad], 0.5) else -1
    w = int(0.06 * FS)
    r = [i - w + np.argmax(sign * ecg_f[i - w:i + w]) for i in pk if w <= i < len(ecg_f) - w]
    return np.unique(np.array(r, dtype=int)), sign


# ------------------------------ BCG -------------------------------
def detect_j_peaks(bcg_c, bad):
    if (~bad).sum() < FS * 5:
        return np.array([], int)
    prom = 0.35 * np.percentile(np.abs(bcg_c[~bad]), 95)
    pk, _ = signal.find_peaks(bcg_c, distance=int(MIN_BEAT_GAP * FS), prominence=prom)
    return pk[~bad[pk]]


def match_beats(r_idx, j_idx):
    pairs, used = [], set()
    for r in r_idx:
        c = [j for j in j_idx if RJ_WINDOW[0] * FS <= j - r <= RJ_WINDOW[1] * FS and j not in used]
        if c:
            used.add(c[0]); pairs.append((r, c[0]))
    sens = len(pairs) / len(r_idx) if len(r_idx) else np.nan
    ppv = len(pairs) / len(j_idx) if len(j_idx) else np.nan
    return pairs, sens, ppv


def windowed_hr(peaks, bad, n, win, step):
    starts = np.arange(0, n / FS - win + 1e-9, step)
    out = []
    for s in starts:
        a, b = int(s * FS), int((s + win) * FS)
        if bad[a:b].mean() > MAX_BAD_FRAC:
            out.append(np.nan); continue
        p = peaks[(peaks >= a) & (peaks < b)] / FS
        ibi = np.diff(p); ibi = ibi[(ibi > MIN_BEAT_GAP) & (ibi < 2.0)]
        out.append(60.0 / np.median(ibi) if len(ibi) >= 3 else np.nan)
    return starts, np.array(out)


# --------------------------- Respiration --------------------------
def resp_windows(n, paced):
    dur = n / FS
    win, step = (120, 60) if (dur >= 240 and not paced) else (60, 30)
    return np.arange(0, dur - win + 1e-9, step), win


def resp_rate_peaks(raw_seg, bad_seg):
    """Chokalingam et al. 2026 style: median filter, detrend, 0.1-0.7 Hz, peaks."""
    if bad_seg.mean() > 0.2 or len(raw_seg) < 20 * FS:
        return np.nan, np.nan, 0.0
    x = signal.medfilt(raw_seg, int(0.5 * FS) | 1)
    x = signal.detrend(x)
    x = bandpass(x, *RESP_BAND)
    prom = 0.3 * (np.percentile(x, 95) - np.percentile(x, 5))
    pk, _ = signal.find_peaks(x, distance=int(FS / RESP_BAND[1]), prominence=prom)
    pk = pk[~bad_seg[pk]]
    if len(pk) < 3:
        return np.nan, np.nan, 0.0
    ibi = np.diff(pk) / FS
    rr = 60.0 / np.median(ibi)
    cv = np.std(ibi) / np.mean(ibi)
    q = float(np.clip(1 - cv, 0, 1))                     # 1 = perfectly regular breathing
    spec_f, spec_p = signal.periodogram(x * np.hanning(len(x)), FS, nfft=1 << 16)
    band = (spec_f >= RESP_BAND[0]) & (spec_f <= RESP_BAND[1])
    rr_spec = 60.0 * spec_f[band][np.argmax(spec_p[band])]
    return (rr if q >= 0.6 else np.nan), rr_spec, q


def edr_series(ecg_f, r_idx, sign, n):
    if len(r_idx) < 8:
        return None
    amp = sign * ecg_f[r_idx]
    f = interpolate.interp1d(r_idx, amp, kind="cubic", bounds_error=False, fill_value=(amp[0], amp[-1]))
    return bandpass(f(np.arange(n)), *RESP_BAND)


def paced_reference(spec, starts, win, t0):
    if not spec:
        return None
    segs = []
    for part in spec.split(","):
        rng, rate = part.split(":"); a, b = map(float, rng.split("-"))
        segs.append((a, b, float(rate)))
    ref = []
    for s in starts:
        ws, we = s + t0, s + t0 + win
        val = np.nan
        for a, b, r in segs:
            if min(we, b) - max(ws, a) >= 0.8 * win:
                val = r
        ref.append(val)
    return np.array(ref)


# --------------------------- Statistics ---------------------------
def agreement(ref, test, name, tol, n_windows):
    valid_ref = ~np.isnan(ref)
    m = valid_ref & ~np.isnan(test)
    out = {"metric": name, "windows": int(n_windows), "ref_valid": int(valid_ref.sum()), "paired": int(m.sum()),
           "detection_rate_pct": round(100 * m.sum() / valid_ref.sum(), 1) if valid_ref.sum() else np.nan}
    if m.sum() < 3:
        return out
    diff = test[m] - ref[m]
    bias, sd = diff.mean(), diff.std(ddof=1)
    r = stats.pearsonr(ref[m], test[m])[0] if np.std(ref[m]) > 0 and np.std(test[m]) > 0 else np.nan
    out.update({"MAE": np.abs(diff).mean(), "RMSE": np.sqrt((diff ** 2).mean()), "bias": bias,
                "LoA_low": bias - 1.96 * sd, "LoA_high": bias + 1.96 * sd, "pearson_r": r,
                f"within_pm{tol:g}_pct": 100 * np.mean(np.abs(diff) <= tol)})
    return out


def bland_altman(ax, ref, test, title, unit):
    m = ~np.isnan(ref) & ~np.isnan(test)
    if m.sum() < 3:
        ax.set_title(title + " (not enough valid windows)"); ax.axis("off"); return
    mean, diff = (ref[m] + test[m]) / 2, test[m] - ref[m]
    b, sd = diff.mean(), diff.std(ddof=1)
    ax.scatter(mean, diff, s=16)
    for y, ls in [(b, "-"), (b + 1.96 * sd, "--"), (b - 1.96 * sd, "--")]:
        ax.axhline(y, ls=ls, c="gray")
    ax.set_xlabel(f"Mean of reference and BCG ({unit})"); ax.set_ylabel(f"BCG − reference ({unit})")
    ax.set_title(f"{title}: bias {b:.2f}, LoA ±{1.96 * sd:.2f}")


def shade(ax, t, bad):
    if not bad.any():
        return
    edges = np.flatnonzero(np.diff(np.r_[0, bad.astype(int), 0]))
    for a, b in zip(edges[::2], edges[1::2]):
        ax.axvspan(t[a], t[min(b, len(t) - 1)], color="red", alpha=0.12, lw=0)


# ------------------------------ main ------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--out")
    ap.add_argument("--skip", type=float, default=20, help="seconds to drop at the start (circuit settling)")
    ap.add_argument("--no-ecg", action="store_true")
    ap.add_argument("--paced", help='true breathing rate schedule, e.g. "0-120:6,120-240:12"')
    ap.add_argument("--mains", type=float, default=60.0)
    args = ap.parse_args()
    out = args.out or os.path.join("results", os.path.splitext(os.path.basename(args.csv))[0])
    os.makedirs(out, exist_ok=True)
    use_ecg = not args.no_ecg

    df = pd.read_csv(args.csv, comment="#")
    t_all = (df["n"].to_numpy() - df["n"].iloc[0]) / FS
    keep = t_all >= min(args.skip, max(t_all[-1] - 30, 0))
    t = t_all[keep]; t0 = t[0]
    bcg = df["bcg"].to_numpy()[keep] * VREF_ADC / 65535.0
    ecg = df["ecg"].to_numpy()[keep] * VREF_ADC / 65535.0
    lo = df["lo"].to_numpy()[keep]
    n = len(t)
    gaps = int(np.sum(np.diff(df["n"].to_numpy()) != 1))

    masks = quality_masks(bcg, ecg, lo, use_ecg)
    rep = quality_report(t, bcg, ecg, masks, use_ecg)
    rep["sample_gaps"] = gaps
    bad_b, bad_e = masks["bad_bcg"], masks["bad_ecg"]

    ecg_f = notch(bandpass(ecg, *ECG_BAND, order=3), args.mains) if use_ecg else None
    bcg_c = notch(bandpass(bcg, *BCG_BAND, order=3), args.mains)
    bcg_r = bandpass(signal.medfilt(bcg, int(0.5 * FS) | 1), *RESP_BAND)

    # beats
    j_idx = detect_j_peaks(bcg_c, bad_b)
    if use_ecg:
        r_idx, sign = detect_r_peaks(ecg_f, bad_e)
        r_ok = r_idx[~bad_b[r_idx]] if len(r_idx) else r_idx   # only score beats where BCG is usable
        pairs, sens, ppv = match_beats(r_ok, j_idx)
        rj = np.array([(j - r) / FS * 1000 for r, j in pairs])
    else:
        r_idx, sign, pairs, sens, ppv, rj = np.array([], int), 1, [], np.nan, np.nan, np.array([])

    # heart rate
    hs, hr_bcg = windowed_hr(j_idx, bad_b, n, HR_WIN, HR_STEP)
    if use_ecg:
        _, hr_ecg = windowed_hr(r_idx, bad_e, n, HR_WIN, HR_STEP)
    else:
        hr_ecg = np.full_like(hr_bcg, np.nan)

    # respiration
    rs, rwin = resp_windows(n, bool(args.paced))
    rr_pk, rr_sp, rr_q = [], [], []
    for s in rs:
        a, b = int(s * FS), int((s + rwin) * FS)
        p, sp, q = resp_rate_peaks(bcg[a:b], bad_b[a:b])
        rr_pk.append(p); rr_sp.append(sp); rr_q.append(q)
    rr_pk, rr_sp, rr_q = map(np.array, (rr_pk, rr_sp, rr_q))
    ref_paced = paced_reference(args.paced, rs, rwin, t0)
    edr = edr_series(ecg_f, r_idx, sign, n) if use_ecg else None
    if ref_paced is not None:
        rr_ref, ref_name = ref_paced, "paced"
    elif edr is not None:
        rr_ref = np.array([resp_rate_peaks(edr[int(s * FS):int((s + rwin) * FS)] + 1.0,
                                           bad_e[int(s * FS):int((s + rwin) * FS)])[1] for s in rs])
        ref_name = "EDR"
    else:
        rr_ref, ref_name = np.full_like(rr_pk, np.nan), "none"

    # metrics
    rows = []
    if use_ecg:
        rows.append(agreement(hr_ecg, hr_bcg, "heart_rate_bpm (vs ECG)", HR_TOL, len(hs)))
    rows.append(agreement(rr_ref, rr_pk, f"resp_rate_brpm peaks (vs {ref_name})", RR_TOL, len(rs)))
    rows.append(agreement(rr_ref, rr_sp, f"resp_rate_brpm spectral (vs {ref_name})", RR_TOL, len(rs)))
    summary = pd.DataFrame(rows)
    beats = {"R_peaks": int(len(r_idx)), "J_peaks": int(len(j_idx)),
             "beat_sensitivity": None if np.isnan(sens) else round(float(sens), 3),
             "beat_PPV": None if np.isnan(ppv) else round(float(ppv), 3),
             "RJ_interval_ms_mean": round(float(rj.mean()), 1) if len(rj) else None,
             "RJ_interval_ms_sd": round(float(rj.std()), 1) if len(rj) else None,
             "BCG_HR_windows_valid_pct": round(100 * float(np.mean(~np.isnan(hr_bcg))), 1) if len(hr_bcg) else None,
             "BCG_HR_median_bpm": round(float(np.nanmedian(hr_bcg)), 1) if np.any(~np.isnan(hr_bcg)) else None,
             "BCG_RR_median_brpm": round(float(np.nanmedian(rr_pk)), 1) if np.any(~np.isnan(rr_pk)) else None}

    # save
    with open(os.path.join(out, "quality.json"), "w") as f:
        json.dump(rep, f, indent=2)
    with open(os.path.join(out, "beats.json"), "w") as f:
        json.dump(beats, f, indent=2)
    summary.to_csv(os.path.join(out, "summary_agreement.csv"), index=False)
    pd.DataFrame({"t_start_s": hs + t0, "hr_ecg": hr_ecg, "hr_bcg": hr_bcg}).to_csv(os.path.join(out, "hr_windows.csv"), index=False)
    pd.DataFrame({"t_start_s": rs + t0, "rr_ref": rr_ref, "rr_bcg_peaks": rr_pk, "rr_bcg_spectral": rr_sp,
                  "quality": rr_q}).to_csv(os.path.join(out, "resp_windows.csv"), index=False)

    # print
    print("\n=== SIGNAL QUALITY ===")
    for k, v in rep.items():
        if k != "warnings":
            print(f"  {k:34s} {v}")
    for w in rep["warnings"]:
        print("  WARNING:", w)
    print("\n=== BEATS ===")
    for k, v in beats.items():
        print(f"  {k:34s} {v}")
    print("\n=== AGREEMENT ===")
    print(summary.round(2).to_string(index=False))

    # plots
    nrow = 4 if use_ecg else 3
    fig, ax = plt.subplots(nrow, 1, figsize=(13, 2.6 * nrow + 1), sharex=True)
    ax[0].plot(t, bcg, lw=0.5); ax[0].set_ylabel("BCG raw (V)"); ax[0].set_ylim(-0.1, 3.4)
    ax[0].axhline(CLIP_LO, c="r", ls=":", lw=0.8); ax[0].axhline(CLIP_HI, c="r", ls=":", lw=0.8)
    ax[1].plot(t, bcg_c * 1000, lw=0.5); ax[1].plot(t[j_idx], bcg_c[j_idx] * 1000, "rv", ms=4)
    ax[1].set_ylabel("BCG 1–10 Hz (mV)")
    ax[2].plot(t, bcg_r * 1000, lw=0.8); ax[2].set_ylabel("BCG resp (mV)")
    if use_ecg:
        ax[3].plot(t, ecg_f, lw=0.5)
        if len(r_idx):
            ax[3].plot(t[r_idx], ecg_f[r_idx], "rv", ms=4)
        ax[3].set_ylabel("ECG (V)"); shade(ax[3], t, bad_e)
    for a in ax[:3]:
        shade(a, t, bad_b)
    ax[-1].set_xlabel("Time (s)   —   red shading = excluded (clipping / movement / bad ECG)")
    fig.suptitle(os.path.basename(args.csv) + ("   |   " + " ".join(rep["warnings"])[:150] if rep["warnings"] else ""), fontsize=10)
    fig.tight_layout(); fig.savefig(os.path.join(out, "signals.png"), dpi=110)

    # BCG averaged around each ECG R-peak (ensemble average): shows whether the BCG carries a
    # heartbeat-locked waveform even when single beats are too small to detect
    if use_ecg and len(r_idx) >= 10:
        pre, post = int(0.2 * FS), int(0.8 * FS)
        hb20 = bandpass(bcg, 1.0, 20.0, order=3)
        ok = [p for p in r_idx if p - pre > 0 and p + post < n and not bad_b[p - pre:p + post].any()
              and not bad_e[p]]
        if len(ok) >= 10:
            segs = np.array([hb20[p - pre:p + post] for p in ok]); avg = segs.mean(0)
            se_ = segs.std(0) / np.sqrt(len(segs)); tt = np.arange(-pre, post) / FS * 1000
            rng = np.random.default_rng(0); good_idx = np.flatnonzero(~bad_b[pre:n - post]) + pre
            ctrl = [np.ptp(hb20[rng.choice(good_idx, len(ok))[:, None] + np.arange(-pre, post)].mean(0)) for _ in range(200)]
            beats["BCG_ensemble_beats"] = len(ok)
            beats["BCG_ensemble_p2p_mV"] = round(1000 * float(np.ptp(avg)), 3)
            beats["BCG_random_alignment_p2p_mV_95pct"] = round(1000 * float(np.percentile(ctrl, 95)), 3)
            beats["BCG_ensemble_split_half_r"] = round(float(np.corrcoef(segs[::2].mean(0), segs[1::2].mean(0))[0, 1]), 2)
            with open(os.path.join(out, "beats.json"), "w") as f:
                json.dump(beats, f, indent=2)
            print(f"  BCG ensemble: {len(ok)} beats, p2p {beats['BCG_ensemble_p2p_mV']} mV "
                  f"(random alignment 95th pct {beats['BCG_random_alignment_p2p_mV_95pct']} mV), "
                  f"split-half r {beats['BCG_ensemble_split_half_r']}")
            fig, ax = plt.subplots(1, 2, figsize=(13, 4.5))
            ax[0].plot(tt, np.array([ecg_f[p - pre:p + post] for p in ok]).mean(0) * 1000, c="tab:orange")
            ax[0].set_title(f"ECG averaged over {len(ok)} beats (mV)"); ax[0].set_xlabel("ms from R-peak")
            for sgm in segs:
                ax[1].plot(tt, sgm * 1000, c="gray", alpha=0.12, lw=0.6)
            ax[1].plot(tt, avg * 1000, lw=2, label="average"); ax[1].fill_between(tt, (avg - 2 * se_) * 1000, (avg + 2 * se_) * 1000, alpha=0.3)
            ax[1].axvline(0, c="tab:orange", ls="--", lw=1); ax[1].legend()
            ax[1].set_title("BCG (1–20 Hz) aligned to ECG R-peaks (mV)"); ax[1].set_xlabel("ms from R-peak")
            lim = 4 * np.abs(avg).max() + 1e-6; ax[1].set_ylim(-lim * 1000, lim * 1000)
            fig.tight_layout(); fig.savefig(os.path.join(out, "bcg_ensemble.png"), dpi=110)

    # 15 s zoom on the first clean stretch, so individual beats are visible
    bad_any = bad_b | (bad_e if use_ecg else False)
    clean = ndimage.uniform_filter1d((~bad_any).astype(float), 15 * FS) > 0.999
    if clean.any() and n > 15 * FS:
        c = int(np.argmax(clean)); a = min(max(c - int(7.5 * FS), 0), n - 15 * FS); b = a + 15 * FS
        fig, ax = plt.subplots(nrow - 1, 1, figsize=(13, 2.6 * (nrow - 1) + 1), sharex=True)
        ax = np.atleast_1d(ax)
        jj = j_idx[(j_idx >= a) & (j_idx < b)]
        ax[0].plot(t[a:b], bcg_c[a:b] * 1000, lw=0.8); ax[0].plot(t[jj], bcg_c[jj] * 1000, "rv")
        ax[0].set_ylabel("BCG 1–10 Hz (mV)")
        ax[1].plot(t[a:b], bcg_r[a:b] * 1000, lw=0.8); ax[1].set_ylabel("BCG resp (mV)")
        if use_ecg:
            rr_ = r_idx[(r_idx >= a) & (r_idx < b)]
            ax[2].plot(t[a:b], ecg_f[a:b], lw=0.8); ax[2].plot(t[rr_], ecg_f[rr_], "rv"); ax[2].set_ylabel("ECG (V)")
        ax[-1].set_xlabel("Time (s)")
        fig.suptitle("15 s zoom on a clean stretch (red markers = detected beats)", fontsize=10)
        fig.tight_layout(); fig.savefig(os.path.join(out, "signals_zoom.png"), dpi=110)

    fig, ax = plt.subplots(1, 2, figsize=(12, 4.5))
    if use_ecg:
        bland_altman(ax[0], hr_ecg, hr_bcg, "Heart rate", "bpm")
    else:
        ax[0].plot(hs + t0, hr_bcg, "o-"); ax[0].set_title("BCG heart rate (no ECG reference)")
        ax[0].set_xlabel("Window start (s)"); ax[0].set_ylabel("bpm")
    bland_altman(ax[1], rr_ref, rr_pk, f"Respiration vs {ref_name}", "breaths/min")
    fig.tight_layout(); fig.savefig(os.path.join(out, "bland_altman.png"), dpi=110)
    print(f"\nPlots and CSVs saved in {out}{os.sep}")


if __name__ == "__main__":
    main()
