#!/usr/bin/env python3
"""
plot_polar.py — Polar amplitude plot for a circular microphone array.

Each MUX covers an equal arc of the circle. Channels within each MUX are
evenly spaced. The script auto-detects the number of MUXes and channels per
MUX from the CSV header, so it works with any array size.

Usage
-----
    python plot_polar.py data.csv
    python plot_polar.py data.csv --mux 0 2             # only MUX 0 and 2 (angles unchanged)
    python plot_polar.py data.csv --fit spline          # smooth interpolation only
    python plot_polar.py data.csv --fit fourier         # Fourier model fit only
    python plot_polar.py data.csv --fit both            # both fits (default)
    python plot_polar.py data.csv --fit none            # scatter only
    python plot_polar.py data.csv --fourier-terms 3     # Fourier series order
    python plot_polar.py data.csv --title "My Array"
    python plot_polar.py data.csv --out polar.png       # save instead of display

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
        description="Polar amplitude plot for a circular mic array.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("csv", help="Path to the CSV file from the Pico logger.")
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
        help="Plot title. Defaults to the CSV filename.",
    )
    p.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="Save plot to FILE instead of displaying (e.g. polar.png).",
    )
    return p.parse_args()


# ── Data loading ──────────────────────────────────────────────────────────────

def load_rms(csv_path, include_muxes=None):
    """
    Load the CSV, skip comment lines, detect MUX/channel structure from the
    header, and return:
        angles_deg    — mic angles in degrees (full-array positions), shape (N_included,)
        rms_values    — RMS amplitude per mic,                        shape (N_included,)
        mux_labels    — MUX index for each included mic,              shape (N_included,)
        all_mux_indices — all MUX indices found in the file
        ch_per_mux    — channels per MUX
    """
    df = pd.read_csv(csv_path, comment="#", on_bad_lines="skip")

    # Drop rows where any column is NaN (can result from partially-written lines)
    df = df.dropna()

    if df.empty:
        sys.exit(f"ERROR: No valid data rows found in '{csv_path}'.")

    print(f"Note: {len(df):,} clean rows kept (bad/partial lines were skipped).")

    mic_cols = [c for c in df.columns if len(c) > 1 and c[0] == "m" and "c" in c[1:]]
    if not mic_cols:
        sys.exit(
            f"ERROR: No microphone columns found in '{csv_path}'.\n"
            "Expected columns named like m0c0, m0c1, … m2c11."
        )

    all_mux_indices = sorted(set(int(c[1:c.index("c")]) for c in mic_cols))
    n_mux = len(all_mux_indices)
    ch_per_mux = sum(1 for c in mic_cols if c.startswith(f"m{all_mux_indices[0]}c"))
    n_mics = n_mux * ch_per_mux

    print(f"Detected {n_mux} MUX(es) × {ch_per_mux} channels = {n_mics} microphones.")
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

    # Subtract the mid-rail DC offset (2048 for a 12-bit ADC) so that RMS
    # reflects the actual signal amplitude, not the DC bias.
    centered = df[keep_cols].astype(float) - 2048
    rms_values = np.sqrt((centered ** 2).mean(axis=0)).values

    return angles_deg, rms_values, mux_labels, all_mux_indices, ch_per_mux


# ── Fit functions (pure NumPy) ────────────────────────────────────────────────

def dft_interpolation(angles_rad, rms, n_fine=720):
    """
    Periodic interpolation via the DFT.  The curve passes exactly through
    every data point and is maximally smooth — equivalent to a periodic
    spline but implemented with the FFT.
    """
    N = len(rms)
    # FFT of the data
    F = np.fft.rfft(rms)
    # Evaluate at n_fine evenly-spaced angles using the same frequency content
    theta_fine = np.linspace(0, 2 * np.pi, n_fine, endpoint=False)
    r_fine = np.zeros(n_fine)
    freqs = np.arange(len(F))
    for k, coeff in enumerate(F):
        r_fine += (coeff * np.exp(1j * k * theta_fine * N / (2 * np.pi))).real / N
    # Re-use IFFT evaluation via interpolating in the spectral domain
    # Simpler: zero-pad the FFT and invert
    pad = n_fine // 2 + 1
    F_padded = np.zeros(pad, dtype=complex)
    half = min(len(F), pad)
    F_padded[:half] = F[:half]
    # Scale to compensate for padding
    r_fine = np.fft.irfft(F_padded, n=n_fine) * (n_fine / N)
    return theta_fine, np.maximum(r_fine, 0)


def fourier_fit(angles_rad, rms, n_terms, n_fine=720):
    """
    Least-squares truncated Fourier series:
        r(θ) = a0 + Σ_{k=1}^{N} [a_k cos(kθ) + b_k sin(kθ)]

    Returns (theta_fine, r_fine) evaluated at n_fine angles.
    """
    # Design matrix on the data angles
    cols = [np.ones(len(angles_rad))]
    for k in range(1, n_terms + 1):
        cols += [np.cos(k * angles_rad), np.sin(k * angles_rad)]
    A = np.column_stack(cols)
    coeffs, _, _, _ = np.linalg.lstsq(A, rms, rcond=None)

    # Evaluate on fine grid
    theta_fine = np.linspace(0, 2 * np.pi, n_fine, endpoint=False)
    cols_fine = [np.ones(n_fine)]
    for k in range(1, n_terms + 1):
        cols_fine += [np.cos(k * theta_fine), np.sin(k * theta_fine)]
    r_fine = np.column_stack(cols_fine) @ coeffs

    return theta_fine, np.maximum(r_fine, 0)


# ── Plotting ──────────────────────────────────────────────────────────────────

def plot_polar(angles_deg, rms, mux_labels, all_mux_indices, ch_per_mux,
               fit_mode, fourier_terms, title, out_path):
    angles_rad = np.deg2rad(angles_deg)
    n_mics = len(angles_deg)
    n_mux_total = len(all_mux_indices)

    fig, ax = plt.subplots(subplot_kw={"projection": "polar"}, figsize=(8, 8))
    ax.set_theta_zero_location("N")   # 0° at the top (like a compass)
    ax.set_theta_direction(-1)        # clockwise

    # ── Scatter — one colour per MUX ─────────────────────────────────────────
    # Colour map is based on ALL MUX indices so colours stay consistent
    mux_colors = {m: cm.tab10(i / max(n_mux_total - 1, 1))
                  for i, m in enumerate(all_mux_indices)}
    included_muxes = sorted(set(mux_labels))
    for mux_i in included_muxes:
        mask = mux_labels == mux_i
        ax.scatter(
            angles_rad[mask],
            rms[mask],
            color=mux_colors[mux_i],
            s=80,
            zorder=5,
            label=f"MUX {mux_i}",
        )
        # Small channel-number label beside each point
        ch_idx = 0
        for j in range(len(mask)):
            if mask[j]:
                ax.annotate(
                    str(ch_idx),
                    xy=(angles_rad[j], rms[j]),
                    xytext=(angles_rad[j], rms[j] * 1.07),
                    fontsize=6,
                    ha="center",
                    va="center",
                    color=mux_colors[mux_i],
                )
                ch_idx += 1

    # ── Best-fit overlays ─────────────────────────────────────────────────────
    if fit_mode in ("spline", "both"):
        theta_s, r_s = dft_interpolation(angles_rad, rms)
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
        theta_f, r_f = fourier_fit(angles_rad, rms, fourier_terms)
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
            f"Microphone Array — RMS Amplitude\n"
            f"({n_mics} mics, MUX [{mux_str}] × {ch_per_mux} ch)"
        ),
        pad=20,
        fontsize=13,
    )
    ax.legend(loc="upper right", bbox_to_anchor=(1.32, 1.12), fontsize=9)
    ax.tick_params(labelsize=9)
    ax.grid(True, linestyle="--", alpha=0.4)
    ax.set_xticks(np.deg2rad(np.arange(0, 360, 30)))
    ax.set_xticklabels([f"{d}°" for d in range(0, 360, 30)], fontsize=8)

    plt.tight_layout()

    if out_path:
        fig.savefig(out_path, dpi=150, bbox_inches="tight")
        print(f"Plot saved to '{out_path}'.")
    else:
        plt.show()


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    args = parse_args()
    angles_deg, rms, mux_labels, all_mux_indices, ch_per_mux = load_rms(
        args.csv, include_muxes=args.mux,
    )
    plot_polar(
        angles_deg, rms, mux_labels, all_mux_indices, ch_per_mux,
        fit_mode=args.fit,
        fourier_terms=args.fourier_terms,
        title=args.title,
        out_path=args.out,
    )


if __name__ == "__main__":
    main()
