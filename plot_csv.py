"""
plot_csv.py
────────────────────────────────────────────────────────────────────────────────
Loads a CSV produced by serial_to_csv.py, prints per-channel sample-rate
statistics, and plots all channels.

Usage
─────
    python plot_csv.py                        # opens a file-picker dialog
    python plot_csv.py data_20260318_143022.csv
    python plot_csv.py my_run.csv --channels 0 1 2   # plot only ch0–ch2
    python plot_csv.py my_run.csv --save plot.png    # save instead of showing

Dependencies
─────────────
    pip install pandas matplotlib
────────────────────────────────────────────────────────────────────────────────
"""

import argparse
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

try:
    import pandas as pd
except ImportError:
    sys.exit("pandas not found. Run:  pip install pandas")

try:
    import matplotlib.pyplot as plt
    import matplotlib.ticker as mticker
    from matplotlib.gridspec import GridSpec
except ImportError:
    sys.exit("matplotlib not found. Run:  pip install matplotlib")


# ── Load data ─────────────────────────────────────────────────────────────────

def load_csv(path: Path) -> pd.DataFrame:
    """
    Robustly load a MUX-logger CSV without relying on pandas' C parser for
    line-splitting. Handles three real-world serial data problems:

    1. Firmware comment lines (starting with '#').
    2. Partial/truncated first row causing a corrupt 1-column header.
    3. Serial buffer overflow merging two rows into one line
       (e.g. "T,0,1,2,3T,0,1,2,3" — 9 fields instead of 5).
       Because we strip whitespace character-by-character and build the
       DataFrame from pre-split Python lists, pandas' C parser never sees
       the raw text and cannot choke on it.
    """
    from collections import Counter

    # ── Step 1: read, strip ALL whitespace (including \r), skip comments ──────
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        cleaned = []
        for line in fh:
            line = line.strip()          # removes \r, \n, spaces, tabs
            if line and not line.startswith("#"):
                cleaned.append(line)

    if not cleaned:
        sys.exit("CSV file is empty or contains only comment lines.")

    # ── Step 2: split every line into fields ──────────────────────────────────
    split_rows = [line.split(",") for line in cleaned]

    # ── Step 3: majority-vote to find the true column count ───────────────────
    field_counts = Counter(len(row) for row in split_rows)
    true_ncols = field_counts.most_common(1)[0][0]

    # ── Step 4: find or reconstruct column names ──────────────────────────────
    first = split_rows[0]
    has_text_header = "timestamp_us" in first[0] or any("ch" in f for f in first)

    if has_text_header and len(first) == true_ncols:
        col_names  = [f.strip() for f in first]
        data_rows  = split_rows[1:]
    else:
        col_names  = ["timestamp_us"] + [f"ch{i}" for i in range(true_ncols - 1)]
        data_rows  = split_rows        # first row is already data

    # ── Step 5: drop rows whose field count doesn't match ────────────────────
    good_rows = [row for row in data_rows if len(row) == true_ncols]
    skipped   = len(data_rows) - len(good_rows)
    if skipped:
        print(f"  [warn] Dropped {skipped} malformed row(s) "
              f"(field count ≠ {true_ncols})")

    if not good_rows:
        sys.exit("No valid data rows found after filtering.")

    # ── Step 6: build DataFrame directly from Python lists ───────────────────
    # Bypasses pd.read_csv entirely — no C parser, no tokenisation errors.
    df = pd.DataFrame(good_rows, columns=col_names)

    if "timestamp_us" not in df.columns:
        sys.exit(
            f"Expected a 'timestamp_us' column but got: {list(df.columns)}\n"
            "Make sure you're loading a file from serial_to_csv.py."
        )

    # ── Step 7: coerce all columns to numeric ─────────────────────────────────
    for col in df.columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=["timestamp_us"]).reset_index(drop=True)
    df["time_s"] = (df["timestamp_us"] - df["timestamp_us"].iloc[0]) / 1e6

    return df


def channel_columns(df: pd.DataFrame) -> list[str]:
    """Return all columns that look like channel data (ch0, ch1, …)."""
    return [c for c in df.columns if c.startswith("ch")]


# ── Sample-rate analysis ──────────────────────────────────────────────────────

def print_sample_rates(df: pd.DataFrame, ch_cols: list[str]) -> None:
    """
    Print per-channel sample rate statistics.

    Because all channels are sampled in a single burst per scan, their
    timestamps are identical — the 'sample rate' here is the scan rate
    (full sweeps per second) which is the same for every channel.
    The per-channel figures are included for completeness and to catch
    any dropped rows.
    """
    total_rows  = len(df)
    time_span_s = df["time_s"].iloc[-1] - df["time_s"].iloc[0]

    print("=" * 60)
    print(f"  File summary")
    print(f"  Rows       : {total_rows:,}")
    print(f"  Duration   : {time_span_s:.3f} s")
    print(f"  Scan rate  : {total_rows / time_span_s:,.1f} scans/s")
    print("=" * 60)

    print(f"\n  {'Channel':<10}  {'Samples':>8}  {'Rate (Hz)':>10}  "
          f"{'Min ADC':>8}  {'Max ADC':>8}  {'Mean ADC':>9}")
    print(f"  {'-'*10}  {'-'*8}  {'-'*10}  {'-'*8}  {'-'*8}  {'-'*9}")

    for col in ch_cols:
        series   = pd.to_numeric(df[col], errors="coerce").dropna()
        n        = len(series)
        rate     = n / time_span_s if time_span_s > 0 else float("nan")
        print(
            f"  {col:<10}  {n:>8,}  {rate:>10,.1f}  "
            f"{series.min():>8.0f}  {series.max():>8.0f}  {series.mean():>9.1f}"
        )

    print()


# ── Plotting ──────────────────────────────────────────────────────────────────

def plot_channels(
    df: pd.DataFrame,
    ch_cols: list[str],
    save_path: Path | None = None,
) -> None:
    n = len(ch_cols)
    time_s = df["time_s"].values

    # ── Layout: stacked subplots, shared x-axis ───────────────────────────────
    fig = plt.figure(figsize=(14, max(3, 2.2 * n)), constrained_layout=True)
    fig.suptitle("ESP32 MUX Logger — Channel Data", fontsize=13, fontweight="bold")

    gs = GridSpec(n, 1, figure=fig)
    axes = []

    for i, col in enumerate(ch_cols):
        ax = fig.add_subplot(gs[i], sharex=axes[0] if axes else None)
        axes.append(ax)

        values = pd.to_numeric(df[col], errors="coerce").values

        ax.plot(time_s, values, linewidth=0.8, color=f"C{i % 10}")
        ax.set_ylabel(col, fontsize=9, rotation=0, labelpad=28, va="center")
        ax.set_ylim(-50, 4145)                     # 12-bit ADC range + margin
        ax.yaxis.set_major_locator(mticker.MultipleLocator(1024))
        ax.grid(True, linestyle="--", alpha=0.4)
        ax.tick_params(axis="both", labelsize=8)

        # Hide x tick labels on all but the bottom subplot
        if i < n - 1:
            plt.setp(ax.get_xticklabels(), visible=False)

    axes[-1].set_xlabel("Time (s)", fontsize=10)

    # ── Secondary overview: all channels overlaid ─────────────────────────────
    fig2, ax2 = plt.subplots(figsize=(14, 4))
    ax2.set_title("All Channels — Overlay", fontsize=12, fontweight="bold")

    for i, col in enumerate(ch_cols):
        values = pd.to_numeric(df[col], errors="coerce").values
        ax2.plot(time_s, values, linewidth=0.6, alpha=0.75,
                 label=col, color=f"C{i % 10}")

    ax2.set_xlabel("Time (s)", fontsize=10)
    ax2.set_ylabel("ADC value (12-bit)", fontsize=10)
    ax2.set_ylim(-50, 4145)
    ax2.legend(loc="upper right", ncol=max(1, n // 4),
               fontsize=8, framealpha=0.7)
    ax2.grid(True, linestyle="--", alpha=0.4)
    fig2.tight_layout()

    if save_path:
        fig.savefig(save_path, dpi=150)
        stem = save_path.stem
        overlay_path = save_path.with_name(f"{stem}_overlay{save_path.suffix}")
        fig2.savefig(overlay_path, dpi=150)
        print(f"Saved: {save_path.resolve()}")
        print(f"Saved: {overlay_path.resolve()}")
    else:
        plt.show()


# ── CLI ───────────────────────────────────────────────────────────────────────

def pick_file() -> Path:
    """Open a native file-picker dialog to select the CSV."""
    root = tk.Tk()
    root.withdraw()
    path_str = filedialog.askopenfilename(
        title="Select MUX logger CSV",
        filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
    )
    root.destroy()
    if not path_str:
        sys.exit("No file selected.")
    return Path(path_str)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Plot ESP32 MUX CSV data and print sample rate statistics.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "csv",
        nargs="?",
        type=Path,
        default=None,
        help="Path to the CSV file. Opens a file picker if omitted.",
    )
    p.add_argument(
        "--channels", "-c",
        nargs="+",
        type=int,
        default=None,
        metavar="N",
        help="Channel indices to plot (e.g. --channels 0 1 4). Plots all if omitted.",
    )
    p.add_argument(
        "--save", "-s",
        type=Path,
        default=None,
        metavar="FILE",
        help="Save plots to FILE instead of displaying (e.g. --save plot.png).",
    )
    return p


def main() -> None:
    args = build_parser().parse_args()

    csv_path: Path = args.csv or pick_file()

    if not csv_path.exists():
        sys.exit(f"File not found: {csv_path}")

    print(f"\nLoading: {csv_path.resolve()}")
    df = load_csv(csv_path)

    all_ch_cols = channel_columns(df)
    if not all_ch_cols:
        # Check whether this looks like a 3-MUX file (mXcY columns)
        import re
        mux_cols = [c for c in df.columns if re.match(r"^m\d+c\d+$", c)]
        if mux_cols:
            sys.exit(
                "This CSV contains 3-MUX columns (m0c0, m1c3, …), not single-MUX "
                "columns (ch0, ch1, …).\n"
                "Use plot_csv_3mux.py instead:\n\n"
                f"    python plot_csv_3mux.py \"{csv_path}\""
            )
        sys.exit("No channel columns (ch0, ch1, …) found in the CSV.")

    # Filter to requested channels
    if args.channels is not None:
        selected = [f"ch{i}" for i in args.channels]
        missing  = [c for c in selected if c not in all_ch_cols]
        if missing:
            sys.exit(f"Requested channels not in file: {missing}\n"
                     f"Available: {all_ch_cols}")
        ch_cols = selected
    else:
        ch_cols = all_ch_cols

    print_sample_rates(df, ch_cols)
    plot_channels(df, ch_cols, save_path=args.save)


if __name__ == "__main__":
    main()
