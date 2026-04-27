#!/usr/bin/env python3
"""
calibrate_polar.py — Relative amplitude calibration for a circular mic array.
────────────────────────────────────────────────────────────────────────────────
Two modes of operation:

  COMPUTE MODE (default):
    Takes a baseline CSV (e.g. uniform sound field, no obstructions) and a
    trial CSV (e.g. with a reflector, barrier, or directional source).
    Computes per-channel amplitude for both, then outputs the relative
    amplitude ratio  A_trial / A_baseline  as a lightweight key-value CSV
    and plots it on a polar plot.

  PLOT-ONLY MODE (--precomputed):
    Skips amplitude computation entirely and loads a previously saved
    relative-amplitude CSV (the key-value format this script writes).
    Useful for re-plotting old calibration data with different fit or
    display options.

Relative-amplitude CSV format
─────────────────────────────
    channel,angle_deg,mux,ch,relative_amplitude
    m0c0,0.0,0,0,1.023
    m0c1,10.0,0,1,0.987
    ...

Usage
─────
    # Compute mode: baseline + trial → relative CSV + polar plot
    python calibrate_polar.py baseline.csv trial.csv

    # With options
    python calibrate_polar.py baseline.csv trial.csv --method percentile --mux 0 2
    python calibrate_polar.py baseline.csv trial.csv --denoise min --out cal.png

    # Save the relative-amplitude CSV to a custom path
    python calibrate_polar.py baseline.csv trial.csv --csv-out rel_400hz.csv

    # Plot-only mode: load a pre-computed relative-amplitude CSV
    python calibrate_polar.py --precomputed rel_400hz.csv
    python calibrate_polar.py --precomputed rel_400hz.csv --fit fourier --out replot.png

Dependencies: numpy, pandas, matplotlib  (no scipy needed)
────────────────────────────────────────────────────────────────────────────────
"""

import argparse
import sys
from pathlib import Path

import numpy as np

try:
    import pandas as pd
except ImportError:
    sys.exit("pandas not found. Run:  pip install pandas")

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.cm as cm


# ── Amplitude extraction (shared with plot_polar_amp.py logic) ───────────────

def _detect_mic_layout(df):
    """Return (mic_cols, all_mux_indices, ch_per_mux) from a raw Pico CSV."""
    mic_cols = [c for c in df.columns
                if len(c) > 1 and c[0] == "m" and "c" in c[1:]]
    if not mic_cols:
        sys.exit("ERROR: No mXcY mic columns found in CSV.")

    all_mux_indices = sorted(set(int(c[1:c.index("c")]) for c in mic_cols))
    ch_per_mux = sum(1 for c in mic_cols
                     if c.startswith(f"m{all_mux_indices[0]}c"))
    return mic_cols, all_mux_indices, ch_per_mux


def compute_amplitude(csv_path, method, percentile):
    """
    Load a raw Pico MUX CSV and return per-channel amplitude.

    Returns
    -------
    amp_series : pd.Series indexed by channel name (e.g. 'm0c0')
    all_mux_indices, ch_per_mux : array layout metadata
    """
    df = pd.read_csv(csv_path, comment="#", on_bad_lines="skip").dropna()
    if df.empty:
        sys.exit(f"ERROR: No valid data in '{csv_path}'.")

    print(f"  {csv_path}: {len(df):,} rows")

    _, all_mux_indices, ch_per_mux = _detect_mic_layout(df)
    n_mux = len(all_mux_indices)

    # Ordered column list — full array
    ordered = [f"m{m}c{ch}"
               for m in all_mux_indices for ch in range(ch_per_mux)]

    # Centre around zero (12-bit ADC mid-rail)
    centered = df[ordered].astype(float) - 2048.0

    if method == "peak-to-peak":
        amp = (centered.max(axis=0) - centered.min(axis=0)) / 2.0
    elif method == "percentile":
        lo = (100.0 - percentile) / 2.0
        hi = 100.0 - lo
        amp = (centered.quantile(hi / 100.0) - centered.quantile(lo / 100.0)) / 2.0
    elif method == "std":
        amp = centered.std(axis=0) * np.sqrt(2)
    else:
        sys.exit(f"Unknown method: {method}")

    return amp, all_mux_indices, ch_per_mux


# ── Relative-amplitude CSV I/O ───────────────────────────────────────────────

def write_relative_csv(rel_df, path):
    """Write the relative-amplitude DataFrame to a CSV."""
    rel_df.to_csv(path, index=False, float_format="%.6f")
    print(f"  Relative-amplitude CSV saved: {path}")


def load_relative_csv(path):
    """
    Load a previously saved relative-amplitude CSV.

    Returns
    -------
    angles_deg, rel_values, mux_labels : np arrays
    all_mux_indices, ch_per_mux        : layout metadata
    """
    df = pd.read_csv(path)

    required = {"channel", "angle_deg", "mux", "ch", "relative_amplitude"}
    if not required.issubset(df.columns):
        sys.exit(f"ERROR: Precomputed CSV must have columns: {required}\n"
                 f"       Got: {set(df.columns)}")

    # Sort by mux then channel to guarantee consistent ordering
    df = df.sort_values(["mux", "ch"]).reset_index(drop=True)

    all_mux_indices = sorted(df["mux"].unique())
    ch_per_mux = df.groupby("mux").size().iloc[0]

    angles_deg = df["angle_deg"].values
    rel_values = df["relative_amplitude"].values
    mux_labels = df["mux"].values

    print(f"  Loaded precomputed CSV: {path}")
    print(f"  {len(df)} channels, MUXes {all_mux_indices}, {ch_per_mux} ch/MUX")

    return angles_deg, rel_values, mux_labels, all_mux_indices, ch_per_mux


# ── Fit functions (from plot_polar_amp.py) ───────────────────────────────────

def dft_interpolation(angles_rad, values, n_fine=720):
    """Periodic DFT interpolation — passes through every data point."""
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
    """Least-squares truncated Fourier series."""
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


# ── Plotting ─────────────────────────────────────────────────────────────────

def plot_polar(angles_deg, rel_amp, mux_labels, all_mux_indices, ch_per_mux,
               fit_mode, fourier_terms, title, subtitle, out_path):
    angles_rad = np.deg2rad(angles_deg)
    n_mics = len(angles_deg)
    n_mux_total = len(all_mux_indices)

    fig, ax = plt.subplots(subplot_kw={"projection": "polar"}, figsize=(8, 8))
    ax.set_theta_zero_location("N")
    ax.set_theta_direction(-1)

    # ── Scatter — one colour per MUX ─────────────────────────────────────────
    mux_colors = {m: cm.tab10(i / max(n_mux_total - 1, 1))
                  for i, m in enumerate(all_mux_indices)}
    included_muxes = sorted(set(mux_labels))

    for mux_i in included_muxes:
        mask = mux_labels == mux_i
        ax.scatter(
            angles_rad[mask],
            rel_amp[mask],
            color=mux_colors[mux_i],
            s=80, zorder=5,
            label=f"MUX {mux_i}",
        )
        # Channel number annotations
        ch_idx = 0
        for j in range(len(mask)):
            if mask[j]:
                ax.annotate(
                    str(ch_idx),
                    xy=(angles_rad[j], rel_amp[j]),
                    xytext=(angles_rad[j], rel_amp[j] * 1.07),
                    fontsize=6, ha="center", va="center",
                    color=mux_colors[mux_i],
                )
                ch_idx += 1

    # ── Reference circle at 1.0 (baseline = trial means ratio = 1) ──────────
    theta_ref = np.linspace(0, 2 * np.pi, 360)
    ax.plot(theta_ref, np.ones_like(theta_ref),
            linestyle="-", linewidth=1.0, color="gray", alpha=0.5,
            label="Baseline (1.0)", zorder=3)

    # ── Best-fit overlays ────────────────────────────────────────────────────
    if fit_mode in ("spline", "both"):
        theta_s, r_s = dft_interpolation(angles_rad, rel_amp)
        ax.plot(theta_s, r_s, linestyle="--", linewidth=1.8,
                color="steelblue", alpha=0.85,
                label="Smooth interpolation", zorder=4)

    if fit_mode in ("fourier", "both"):
        theta_f, r_f = fourier_fit(angles_rad, rel_amp, fourier_terms)
        ax.plot(theta_f, r_f, linestyle=":", linewidth=2.2,
                color="tomato", alpha=0.9,
                label=f"Fourier fit (N={fourier_terms})", zorder=4)

    # ── Cosmetics ────────────────────────────────────────────────────────────
    mux_str = ", ".join(str(m) for m in included_muxes)
    ax.set_title(
        title or (
            f"Calibration — Relative Amplitude (trial / baseline)\n"
            f"{subtitle}\n"
            f"({n_mics} mics, MUX [{mux_str}] x {ch_per_mux} ch)"
        ),
        pad=20, fontsize=12,
    )
    ax.legend(loc="upper right", bbox_to_anchor=(1.35, 1.12), fontsize=8)
    ax.tick_params(labelsize=9)
    ax.grid(True, linestyle="--", alpha=0.4)
    ax.set_xticks(np.deg2rad(np.arange(0, 360, 30)))
    ax.set_xticklabels([f"{d}" for d in range(0, 360, 30)], fontsize=8)

    plt.tight_layout()

    if out_path:
        fig.savefig(out_path, dpi=150, bbox_inches="tight")
        print(f"  Plot saved: {out_path}")
    else:
        plt.show()


# ── CLI ──────────────────────────────────────────────────────────────────────

def build_parser():
    p = argparse.ArgumentParser(
        description="Mic array calibration: compute and plot relative amplitude "
                    "(trial / baseline) per channel.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # ── Input mode ───────────────────────────────────────────────────────────
    p.add_argument(
        "baseline", nargs="?", type=Path, default=None,
        help="Baseline CSV (uniform sound field). Required in compute mode.",
    )
    p.add_argument(
        "trial", nargs="?", type=Path, default=None,
        help="Trial CSV (with obstruction / directional source). "
             "Required in compute mode.",
    )
    p.add_argument(
        "--precomputed", type=Path, default=None, metavar="CSV",
        help="Skip computation — load a previously saved relative-amplitude "
             "CSV and go straight to plotting.",
    )

    # ── Amplitude method (compute mode only) ─────────────────────────────────
    p.add_argument(
        "--method",
        choices=["peak-to-peak", "percentile", "std"],
        default="peak-to-peak",
        help="Amplitude estimation method. Default: peak-to-peak.",
    )
    p.add_argument(
        "--percentile", type=float, default=95.0, metavar="P",
        help="Percentile width for 'percentile' method. Default: 95.",
    )

    # ── Denoise ──────────────────────────────────────────────────────────────
    p.add_argument(
        "--denoise",
        nargs="?", const="min", default=None,
        choices=["min", "percentile", "mean"],
        metavar="MODE",
        help="Subtract noise floor from relative amplitudes. "
             "Modes: min (default), percentile (P10), mean.",
    )

    # ── MUX filter ───────────────────────────────────────────────────────────
    p.add_argument(
        "--mux", nargs="+", type=int, metavar="N", default=None,
        help="MUX indices to include (e.g. --mux 0 2). Angles preserved.",
    )

    # ── Fit / plot options ───────────────────────────────────────────────────
    p.add_argument(
        "--fit",
        choices=["spline", "fourier", "both", "none"],
        default="both",
        help="Best-fit overlay. Default: both.",
    )
    p.add_argument(
        "--fourier-terms", type=int, default=4, metavar="N",
        help="Fourier series order. Default: 4.",
    )
    p.add_argument("--title", default=None, help="Custom plot title.")
    p.add_argument(
        "--out", default=None, metavar="FILE",
        help="Save plot to FILE (e.g. --out cal.png).",
    )

    # ── Output CSV path ──────────────────────────────────────────────────────
    p.add_argument(
        "--csv-out", type=Path, default=None, metavar="CSV",
        help="Custom path for the relative-amplitude CSV output. "
             "Defaults to <trial_stem>_rel.csv in the trial's directory.",
    )

    return p


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    args = build_parser().parse_args()

    # ── Decide mode ──────────────────────────────────────────────────────────
    if args.precomputed:
        # ── Plot-only mode ───────────────────────────────────────────────────
        if not args.precomputed.exists():
            sys.exit(f"ERROR: File not found: {args.precomputed}")

        print("Plot-only mode (precomputed CSV)")
        angles_deg, rel_values, mux_labels, all_mux_indices, ch_per_mux = \
            load_relative_csv(args.precomputed)

        subtitle = f"Source: {args.precomputed.name}"

    else:
        # ── Compute mode ─────────────────────────────────────────────────────
        if args.baseline is None or args.trial is None:
            sys.exit("ERROR: Provide both baseline and trial CSVs, "
                     "or use --precomputed for plot-only mode.\n"
                     "Usage: calibrate_polar.py baseline.csv trial.csv\n"
                     "       calibrate_polar.py --precomputed rel.csv")

        if not args.baseline.exists():
            sys.exit(f"ERROR: Baseline file not found: {args.baseline}")
        if not args.trial.exists():
            sys.exit(f"ERROR: Trial file not found: {args.trial}")

        print(f"Compute mode: {args.method}")
        print(f"  Baseline: {args.baseline}")
        print(f"  Trial:    {args.trial}")

        # Compute amplitude for both files
        amp_base, all_mux_indices, ch_per_mux = compute_amplitude(
            args.baseline, args.method, args.percentile)
        amp_trial, _, _ = compute_amplitude(
            args.trial, args.method, args.percentile)

        # Guard against division by zero — channels with zero baseline
        # amplitude get a relative amplitude of 0
        safe_base = amp_base.copy()
        zero_mask = safe_base.abs() < 1e-6
        if zero_mask.any():
            n_zero = zero_mask.sum()
            print(f"  [warn] {n_zero} baseline channel(s) near zero — "
                  f"setting their relative amplitude to 0.")
            safe_base[zero_mask] = np.inf  # makes ratio → 0

        rel_amp = amp_trial / safe_base
        rel_amp[zero_mask] = 0.0

        # Build full-array angles
        n_mux = len(all_mux_indices)
        n_mics = n_mux * ch_per_mux
        all_angles_deg = np.linspace(0, 360, n_mics, endpoint=False)

        # Build the output DataFrame
        rows = []
        idx = 0
        for i, m in enumerate(all_mux_indices):
            for ch in range(ch_per_mux):
                col = f"m{m}c{ch}"
                rows.append({
                    "channel": col,
                    "angle_deg": all_angles_deg[idx],
                    "mux": m,
                    "ch": ch,
                    "relative_amplitude": rel_amp[col],
                })
                idx += 1

        rel_df = pd.DataFrame(rows)

        # Save the relative-amplitude CSV
        csv_out = args.csv_out or args.trial.with_name(
            f"{args.trial.stem}_rel.csv")
        write_relative_csv(rel_df, csv_out)

        # Extract arrays for plotting
        angles_deg = rel_df["angle_deg"].values
        rel_values = rel_df["relative_amplitude"].values
        mux_labels = rel_df["mux"].values

        subtitle = (f"{args.method} | "
                    f"baseline={args.baseline.name} | "
                    f"trial={args.trial.name}")

    # ── Apply MUX filter (both modes) ────────────────────────────────────────
    if args.mux is not None:
        bad = [m for m in args.mux if m not in all_mux_indices]
        if bad:
            sys.exit(f"ERROR: MUX indices {bad} not found. "
                     f"Available: {all_mux_indices}")
        keep = np.isin(mux_labels, args.mux)
        angles_deg = angles_deg[keep]
        rel_values = rel_values[keep]
        mux_labels = mux_labels[keep]
        print(f"  MUX filter: keeping {args.mux}")

    # ── Apply denoise (both modes) ───────────────────────────────────────────
    if args.denoise is not None:
        if args.denoise == "min":
            floor = rel_values.min()
            tag = "min"
        elif args.denoise == "percentile":
            floor = np.percentile(rel_values, 10)
            tag = "P10"
        elif args.denoise == "mean":
            floor = rel_values.mean()
            tag = "mean"
        else:
            floor = 0.0
            tag = "none"

        print(f"  [denoise] Subtracting floor ({tag}): {floor:.4f}")
        rel_values = np.maximum(rel_values - floor, 0)
        subtitle += f"  [denoised: {tag}]"

    # ── Stats ────────────────────────────────────────────────────────────────
    print(f"\n  Relative amplitude stats:")
    print(f"    Min  : {rel_values.min():.4f}")
    print(f"    Max  : {rel_values.max():.4f}")
    print(f"    Mean : {rel_values.mean():.4f}")
    print(f"    StdDev: {rel_values.std():.4f}")
    print()

    # ── Plot ─────────────────────────────────────────────────────────────────
    plot_polar(
        angles_deg, rel_values, mux_labels, all_mux_indices, ch_per_mux,
        fit_mode=args.fit,
        fourier_terms=args.fourier_terms,
        title=args.title,
        subtitle=subtitle,
        out_path=args.out,
    )


if __name__ == "__main__":
    main()
