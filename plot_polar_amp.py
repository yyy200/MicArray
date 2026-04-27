#!/usr/bin/env python3
"""
plot_polar_amp.py — Polar plot using signal amplitude (not RMS).

Computes the amplitude of each microphone channel as half the peak-to-peak
swing of the DC-centred signal.  Three methods are available:

  peak-to-peak  (default)  amp = (max - min) / 2          — true peak amplitude
  percentile               amp = (P97.5 - P2.5) / 2       — robust to outlier spikes
  std                      amp = std × sqrt(2)             — assumes sinusoidal signal

All methods first subtract the mid-rail DC offset (2048 for a 12-bit ADC).

Usage
-----
    python plot_polar_amp.py data.csv
    python plot_polar_amp.py data.csv --mux 0 2             # only MUX 0 and 2 (angles unchanged)
    python plot_polar_amp.py data.csv --denoise              # subtract noise floor
    python plot_polar_amp.py data.csv --denoise percentile   # robust noise floor
    python plot_polar_amp.py data.csv --method percentile
    python plot_polar_amp.py data.csv --method std
    python plot_polar_amp.py data.csv --percentile 99   # widen the window
    python plot_polar_amp.py data.csv --fit fourier --fourier-terms 3
    python plot_polar_amp.py data.csv --out polar_amp.png

Dependencies: numpy, pandas, matplotlib  (no scipy needed)
"""

import argparse
import sys
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")   # non-interactive backend — safe everywhere
import matplotlib.pyplot as plt
import matplotlib.cm as cm


# ── Argument parsing ──────────────────────────────────────────────────────────

def parse_args():
    p = argparse.ArgumentParser(
        description="Polar amplitude plot for a circular mic array (peak amplitude).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("csv", help="Path to the CSV file from the Pico logger.")
    p.add_argument(
        "--denoise",
        nargs="?",
        const="min",
        default=None,
        choices=["min", "percentile", "mean"],
        metavar="MODE",
        help="Subtract the noise floor from amplitudes so the quietest mic "
             "reads zero. Modes: 'min' (default) subtracts the minimum "
             "amplitude, 'percentile' subtracts the 10th-percentile amplitude, "
             "'mean' subtracts the mean amplitude.",
    )
    p.add_argument(
        "--mux",
        nargs="+",
        type=int,
        metavar="N",
        default=None,
        help="MUX indices to include (e.g. --mux 0 2). Omit for all. "
             "Angles are preserved from the full array layout.",
    )
    p.add_argument(
        "--method",
        choices=["peak-to-peak", "percentile", "std"],
        default="peak-to-peak",
        help="Amplitude estimation method. Default: peak-to-peak.",
    )
    p.add_argument(
        "--percentile",
        type=float,
        default=95.0,
        metavar="P",
        help="Percentile width for the 'percentile' method (e.g. 95 uses P2.5–P97.5). Default: 95.",
    )
    p.add_argument(
        "--fit",
        choices=["spline", "fourier", "both", "none"],
        default="both",
        help="Best-fit overlay. Default: both.",
    )
    p.add_argument(
        "--fourier-terms",
        type=int,
        default=4,
        metavar="N",
        help="Number of cos/sin Fourier terms for the Fourier model fit. Default: 4.",
    )
    p.add_argument(
        "--title",
        default=None,
        help="Plot title. Defaults to auto-generated.",
    )
    p.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="Save plot to FILE instead of displaying (e.g. polar_amp.png).",
    )
    return p.parse_args()


# ── Data loading ──────────────────────────────────────────────────────────────

def load_amplitude(csv_path, method, percentile, include_muxes=None, denoise=None):
    """
    Load the CSV, centre the signal around zero (subtract 2048), and compute
    per-channel amplitude using the chosen method.

    Returns:
        angles_deg      — mic angles in degrees (full-array positions), shape (N_included,)
        amp_values      — amplitude per mic,                            shape (N_included,)
        mux_labels      — MUX index for each included mic,              shape (N_included,)
        all_mux_indices — all MUX indices found in the file
        ch_per_mux      — channels per MUX
        method_label    — human-readable method name for the plot title
    """
    df = pd.read_csv(csv_path, comment="#", on_bad_lines="skip")
    df = df.dropna()

    if df.empty:
        sys.exit(f"ERROR: No valid data rows found in '{csv_path}'.")

    print(f"Note: {len(df):,} clean rows kept (bad/partial lines were skipped).")

    mic_cols = [c for c in df.columns if len(c) > 1 and c[0] == "m" and "c" in c[1:]]
    if not mic_cols:
        sys.exit(
            f"ERROR: No microphone columns found in '{csv_path}'.\n"
            "Expected columns named like m0c0, m0c1, ... m2c11."
        )

    all_mux_indices = sorted(set(int(c[1:c.index("c")]) for c in mic_cols))
    n_mux = len(all_mux_indices)
    ch_per_mux = sum(1 for c in mic_cols if c.startswith(f"m{all_mux_indices[0]}c"))
    n_mics = n_mux * ch_per_mux

    print(f"Detected {n_mux} MUX(es) x {ch_per_mux} channels = {n_mics} microphones.")
    print(f"Loaded {len(df):,} samples from '{csv_path}'.")

    # Validate the inclusion list
    if include_muxes is not None:
        bad = [m for m in include_muxes if m not in all_mux_indices]
        if bad:
            sys.exit(f"ERROR: MUX indices {bad} not found in file. "
                     f"Available: {all_mux_indices}")
        selected = sorted(include_muxes)
        print(f"Including MUXes: {selected}  (excluding {sorted(set(all_mux_indices) - set(selected))})")
    else:
        selected = all_mux_indices

    # Angles are based on the FULL array layout so positions stay fixed
    all_angles_deg = np.linspace(0, 360, n_mics, endpoint=False)

    # Build per-channel lists, keeping only included MUXes
    keep_cols = []
    keep_angles = []
    keep_mux_labels = []
    for i, m in enumerate(all_mux_indices):
        for ch in range(ch_per_mux):
            idx = i * ch_per_mux + ch
            if m in selected:
                keep_cols.append(f"m{m}c{ch}")
                keep_angles.append(all_angles_deg[idx])
                keep_mux_labels.append(m)

    angles_deg = np.array(keep_angles)
    mux_labels = np.array(keep_mux_labels)

    # Centre around zero — remove the 12-bit ADC mid-rail DC bias
    centered = df[keep_cols].astype(float) - 2048

    if method == "peak-to-peak":
        amp_values = (centered.max(axis=0) - centered.min(axis=0)).values / 2.0
        method_label = "Peak Amplitude  (max-min)/2"

    elif method == "percentile":
        lo = (100.0 - percentile) / 2.0
        hi = 100.0 - lo
        q_lo = centered.quantile(lo / 100.0)
        q_hi = centered.quantile(hi / 100.0)
        amp_values = ((q_hi - q_lo) / 2.0).values
        method_label = f"Percentile Amplitude  (P{hi:.1f}-P{lo:.1f})/2"

    elif method == "std":
        amp_values = (centered.std(axis=0) * np.sqrt(2)).values
        method_label = "Amplitude from StdDev  (std * sqrt2)"

    else:
        sys.exit(f"Unknown method: {method}")

    print(f"Method: {method_label}")
    print(f"  Min amplitude : {amp_values.min():.1f}")
    print(f"  Max amplitude : {amp_values.max():.1f}")
    print(f"  Mean amplitude: {amp_values.mean():.1f}")

    # ── Denoise: subtract the estimated noise floor ──────────────────────────
    if denoise is not None:
        if denoise == "min":
            noise_floor = amp_values.min()
            denoise_label = "min"
        elif denoise == "percentile":
            noise_floor = np.percentile(amp_values, 10)
            denoise_label = "P10"
        elif denoise == "mean":
            noise_floor = amp_values.mean()
            denoise_label = "mean"
        else:
            noise_floor = 0.0
            denoise_label = "none"

        print(f"  [denoise] Subtracting noise floor ({denoise_label}): {noise_floor:.1f}")
        amp_values = np.maximum(amp_values - noise_floor, 0)
        method_label += f"  [denoised: {denoise_label}={noise_floor:.0f}]"

        print(f"  After denoise:")
        print(f"    Min amplitude : {amp_values.min():.1f}")
        print(f"    Max amplitude : {amp_values.max():.1f}")
        print(f"    Mean amplitude: {amp_values.mean():.1f}")

    return angles_deg, amp_values, mux_labels, all_mux_indices, ch_per_mux, method_label


# ── Fit functions (pure NumPy) ────────────────────────────────────────────────

def dft_interpolation(angles_rad, values, n_fine=720):
    """
    Periodic interpolation via the DFT.  The curve passes exactly through
    every data point and is maximally smooth.
    """
    N = len(values)
    F = np.fft.rfft(values)
    pad = n_fine // 2 + 1
    F_padded = np.zeros(pad, dtype=complex)
    half = min(len(F), pad)
    F_padded[:half] = F[:half]
    theta_fine = np.linspace(0, 2 * np.pi, n_fine, endpoint=False)
    r_fine = np.fft.irfft(F_padded, n=n_fine) * (n_fine / N)
    return theta_fine, np.maximum(r_fine, 0)


def fourier_fit(angles_rad, values, n_terms, n_fine=720):
    """
    Least-squares truncated Fourier series:
        r(theta) = a0 + sum_{k=1}^{N} [a_k cos(k*theta) + b_k sin(k*theta)]
    """
    cols = [np.ones(len(angles_rad))]
    for k in range(1, n_terms + 1):
        cols += [np.cos(k * angles_rad), np.sin(k * angles_rad)]
    A = np.column_stack(cols)
    coeffs, _, _, _ = np.linalg.lstsq(A, values, rcond=None)

    theta_fine = np.linspace(0, 2 * np.pi, n_fine, endpoint=False)
    cols_fine = [np.ones(n_fine)]
    for k in range(1, n_terms + 1):
        cols_fine += [np.cos(k * theta_fine), np.sin(k * theta_fine)]
    r_fine = np.column_stack(cols_fine) @ coeffs

    return theta_fine, np.maximum(r_fine, 0)


# ── Plotting ──────────────────────────────────────────────────────────────────

def plot_polar(angles_deg, amp, mux_labels, all_mux_indices, ch_per_mux,
               fit_mode, fourier_terms, title, method_label, out_path):
    angles_rad = np.deg2rad(angles_deg)
    n_mics = len(angles_deg)
    n_mux_total = len(all_mux_indices)

    fig, ax = plt.subplots(subplot_kw={"projection": "polar"}, figsize=(8, 8))
    ax.set_theta_zero_location("N")
    ax.set_theta_direction(-1)

    # ── Scatter — one colour per MUX ─────────────────────────────────────────
    # Colour map is based on ALL MUX indices so colours stay consistent
    mux_colors = {m: cm.tab10(i / max(n_mux_total - 1, 1))
                  for i, m in enumerate(all_mux_indices)}
    included_muxes = sorted(set(mux_labels))
    for mux_i in included_muxes:
        mask = mux_labels == mux_i
        ax.scatter(
            angles_rad[mask],
            amp[mask],
            color=mux_colors[mux_i],
            s=80,
            zorder=5,
            label=f"MUX {mux_i}",
        )
        ch_idx = 0
        for j in range(len(mask)):
            if mask[j]:
                ax.annotate(
                    str(ch_idx),
                    xy=(angles_rad[j], amp[j]),
                    xytext=(angles_rad[j], amp[j] * 1.07),
                    fontsize=6,
                    ha="center",
                    va="center",
                    color=mux_colors[mux_i],
                )
                ch_idx += 1

    # ── Best-fit overlays ─────────────────────────────────────────────────────
    if fit_mode in ("spline", "both"):
        theta_s, r_s = dft_interpolation(angles_rad, amp)
        ax.plot(
            theta_s, r_s,
            linestyle="--",
            linewidth=1.8,
            color="steelblue",
            alpha=0.85,
            label="Smooth interpolation",
            zorder=4,
        )

    if fit_mode in ("fourier", "both"):
        theta_f, r_f = fourier_fit(angles_rad, amp, fourier_terms)
        ax.plot(
            theta_f, r_f,
            linestyle=":",
            linewidth=2.2,
            color="tomato",
            alpha=0.9,
            label=f"Fourier fit (N={fourier_terms})",
            zorder=4,
        )

    # ── Cosmetics ─────────────────────────────────────────────────────────────
    mux_str = ", ".join(str(m) for m in included_muxes)
    ax.set_title(
        title or (
            f"Microphone Array — {method_label}\n"
            f"({n_mics} mics, MUX [{mux_str}] x {ch_per_mux} ch)"
        ),
        pad=20,
        fontsize=13,
    )
    ax.legend(loc="upper right", bbox_to_anchor=(1.32, 1.12), fontsize=9)
    ax.tick_params(labelsize=9)
    ax.grid(True, linestyle="--", alpha=0.4)
    ax.set_xticks(np.deg2rad(np.arange(0, 360, 30)))
    ax.set_xticklabels([f"{d}" for d in range(0, 360, 30)], fontsize=8)

    plt.tight_layout()

    if out_path:
        fig.savefig(out_path, dpi=150, bbox_inches="tight")
        print(f"Plot saved to '{out_path}'.")
    else:
        plt.show()


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    args = parse_args()
    angles_deg, amp, mux_labels, all_mux_indices, ch_per_mux, method_label = load_amplitude(
        args.csv, args.method, args.percentile,
        include_muxes=args.mux, denoise=args.denoise,
    )
    plot_polar(
        angles_deg, amp, mux_labels, all_mux_indices, ch_per_mux,
        fit_mode=args.fit,
        fourier_terms=args.fourier_terms,
        title=args.title,
        method_label=method_label,
        out_path=args.out,
    )


if __name__ == "__main__":
    main()
