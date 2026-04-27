"""
plot_csv_3mux.py
────────────────────────────────────────────────────────────────────────────────
Loads a 3-MUX CSV (from serial_to_csv_3mux.py), prints per-MUX and per-channel
sample-rate statistics, and produces two figures:

  Figure 1 — MUX overview: 3 stacked subplots, one per MUX, all channels of
             that MUX overlaid on the same axes. Good for comparing MUXes.

  Figure 2 — Channel detail: individual stacked subplots for selected channels.
             Only produced when --mux or --ch filters are applied, or when the
             total channel count is ≤ 12.

Column naming: m{M}c{C}  (M = MUX index 0–2, C = channel index 0–11)

Usage
─────
    python plot_csv_3mux.py                          # file picker
    python plot_csv_3mux.py data3_20260318.csv       # all MUXes, overview only
    python plot_csv_3mux.py data3.csv --mux 0        # only MUX0, with detail view
    python plot_csv_3mux.py data3.csv --mux 1 --ch 0 3 7  # MUX1 ch0,3,7 detail
    python plot_csv_3mux.py data3.csv --denoise           # subtract mid-rail DC offset
    python plot_csv_3mux.py data3.csv --save plot.png     # save instead of show

Dependencies
─────────────
    pip install pandas matplotlib
────────────────────────────────────────────────────────────────────────────────
"""

import argparse
import re
import sys
import tkinter as tk
from collections import defaultdict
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
    from matplotlib.lines import Line2D
except ImportError:
    sys.exit("matplotlib not found. Run:  pip install matplotlib")


# ── Column helpers ────────────────────────────────────────────────────────────

_MUX_CH_PAT = re.compile(r"^m(\d+)c(\d+)$")

def parse_col(name: str) -> tuple[int, int] | None:
    """Return (mux_index, ch_index) for a column named mXcY, else None."""
    m = _MUX_CH_PAT.match(name.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None

def group_by_mux(cols: list[str]) -> dict[int, list[str]]:
    """Group column names by MUX index: {0: ['m0c0', ...], 1: [...], ...}"""
    groups: dict[int, list[str]] = defaultdict(list)
    for col in cols:
        parsed = parse_col(col)
        if parsed:
            groups[parsed[0]].append(col)
    # Sort channels within each MUX
    for mux in groups:
        groups[mux].sort(key=lambda c: parse_col(c)[1])
    return dict(sorted(groups.items()))


# ── Data loading (same robust approach as plot_csv.py) ───────────────────────

def load_csv(path: Path) -> pd.DataFrame:
    """Load a 3-MUX CSV, stripping comments and recovering from malformed rows."""
    from collections import Counter

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        cleaned = []
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                cleaned.append(line)

    if not cleaned:
        sys.exit("CSV file is empty or contains only comment lines.")

    split_rows  = [line.split(",") for line in cleaned]
    field_counts = Counter(len(r) for r in split_rows)
    true_ncols  = field_counts.most_common(1)[0][0]

    first           = split_rows[0]
    has_text_header = ("timestamp_us" in first[0] or
                       any(_MUX_CH_PAT.match(f) for f in first))

    if has_text_header and len(first) == true_ncols:
        col_names = [f.strip() for f in first]
        data_rows = split_rows[1:]
    else:
        # Synthetic header: assume MUX-grouped layout
        n_ch   = true_ncols - 1
        n_mux  = 3
        ch_per = n_ch // n_mux
        col_names = (["timestamp_us"] +
                     [f"m{m}c{c}" for m in range(n_mux) for c in range(ch_per)])
        data_rows = split_rows

    good_rows = [r for r in data_rows if len(r) == true_ncols]
    skipped   = len(data_rows) - len(good_rows)
    if skipped:
        print(f"  [warn] Dropped {skipped} malformed row(s) "
              f"(field count ≠ {true_ncols})")

    if not good_rows:
        sys.exit("No valid data rows found after filtering.")

    df = pd.DataFrame(good_rows, columns=col_names)

    if "timestamp_us" not in df.columns:
        sys.exit(f"No 'timestamp_us' column found. Got: {list(df.columns)[:6]} …")

    for col in df.columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=["timestamp_us"]).reset_index(drop=True)
    df["time_s"] = (df["timestamp_us"] - df["timestamp_us"].iloc[0]) / 1e6
    return df


# ── Statistics ────────────────────────────────────────────────────────────────

def print_stats(df: pd.DataFrame, mux_groups: dict[int, list[str]]) -> None:
    total_rows  = len(df)
    time_span_s = df["time_s"].iloc[-1] - df["time_s"].iloc[0]
    scan_rate   = total_rows / time_span_s if time_span_s > 0 else float("nan")

    print("=" * 68)
    print(f"  File summary")
    print(f"  Rows       : {total_rows:,}")
    print(f"  Duration   : {time_span_s:.3f} s")
    print(f"  Scan rate  : {scan_rate:,.1f} scans/s  "
          f"(all MUXes sampled per scan)")
    print("=" * 68)

    for mux_idx, cols in mux_groups.items():
        print(f"\n  MUX {mux_idx}")
        print(f"  {'Channel':<10}  {'Samples':>8}  {'Rate (Hz)':>10}  "
              f"{'Min':>6}  {'Max':>6}  {'Mean':>8}")
        print(f"  {'-'*10}  {'-'*8}  {'-'*10}  {'-'*6}  {'-'*6}  {'-'*8}")
        for col in cols:
            s    = df[col].dropna()
            n    = len(s)
            rate = n / time_span_s if time_span_s > 0 else float("nan")
            _, ch_idx = parse_col(col)
            print(f"  ch{ch_idx:<8}  {n:>8,}  {rate:>10,.1f}  "
                  f"{s.min():>6.0f}  {s.max():>6.0f}  {s.mean():>8.1f}")
    print()


# ── Figure 1: MUX overview ────────────────────────────────────────────────────

def plot_overview(df: pd.DataFrame,
                  mux_groups: dict[int, list[str]],
                  save_path: Path | None = None,
                  denoise: bool = False) -> None:
    """One subplot per MUX, all channels of that MUX overlaid."""
    n_mux  = len(mux_groups)
    time_s = df["time_s"].values

    denoise_tag = " (denoised)" if denoise else ""
    fig = plt.figure(figsize=(14, 3.5 * n_mux), constrained_layout=True)
    fig.suptitle(f"3-MUX Logger — Per-MUX Channel Overview{denoise_tag}",
                 fontsize=13, fontweight="bold")
    gs   = GridSpec(n_mux, 1, figure=fig)
    axes = []

    # Use a consistent colour cycle per channel index (not per MUX)
    max_ch = max(len(cols) for cols in mux_groups.values())
    cmap   = plt.get_cmap("tab20", max_ch)

    for row_i, (mux_idx, cols) in enumerate(mux_groups.items()):
        ax = fig.add_subplot(gs[row_i], sharex=axes[0] if axes else None)
        axes.append(ax)

        for col in cols:
            _, ch_idx = parse_col(col)
            y = df[col].values - 2048 if denoise else df[col].values
            ax.plot(time_s, y,
                    linewidth=0.7, alpha=0.8,
                    color=cmap(ch_idx), label=f"ch{ch_idx}")

        ax.set_ylabel(f"MUX {mux_idx}", fontsize=10,
                      rotation=0, labelpad=42, va="center")
        if denoise:
            ax.set_ylim(-2100, 2100)
            ax.yaxis.set_major_locator(mticker.MultipleLocator(512))
            ax.axhline(0, color="black", linewidth=0.5, alpha=0.5)
        else:
            ax.set_ylim(-50, 4145)
            ax.yaxis.set_major_locator(mticker.MultipleLocator(1024))
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.tick_params(labelsize=8)

        # Legend: one entry per channel, shown as a small colour strip
        legend_handles = [
            Line2D([0], [0], color=cmap(parse_col(c)[1]),
                   linewidth=2, label=f"ch{parse_col(c)[1]}")
            for c in cols
        ]
        ax.legend(handles=legend_handles, loc="upper right",
                  ncol=max(1, len(cols) // 3),
                  fontsize=7, framealpha=0.6)

        if row_i < n_mux - 1:
            plt.setp(ax.get_xticklabels(), visible=False)

    axes[-1].set_xlabel("Time (s)", fontsize=10)

    if save_path:
        out = save_path.with_name(f"{save_path.stem}_overview{save_path.suffix}")
        fig.savefig(out, dpi=150)
        print(f"Saved: {out.resolve()}")
    else:
        fig.show()


# ── Figure 2: Channel detail (stacked) ───────────────────────────────────────

def plot_detail(df: pd.DataFrame,
                selected_cols: list[str],
                save_path: Path | None = None,
                denoise: bool = False) -> None:
    """Individual stacked subplots for a selected set of channels."""
    if not selected_cols:
        return

    n      = len(selected_cols)
    time_s = df["time_s"].values

    denoise_tag = " (denoised)" if denoise else ""
    fig = plt.figure(figsize=(14, max(3, 2.0 * n)), constrained_layout=True)
    fig.suptitle(f"3-MUX Logger — Channel Detail View{denoise_tag}",
                 fontsize=13, fontweight="bold")
    gs   = GridSpec(n, 1, figure=fig)
    axes = []

    for i, col in enumerate(selected_cols):
        mux_idx, ch_idx = parse_col(col)
        ax = fig.add_subplot(gs[i], sharex=axes[0] if axes else None)
        axes.append(ax)

        color = f"C{(mux_idx * 4 + ch_idx) % 10}"
        y = df[col].values - 2048 if denoise else df[col].values
        ax.plot(time_s, y, linewidth=0.8, color=color)
        ax.set_ylabel(f"M{mux_idx}\nch{ch_idx}",
                      fontsize=8, rotation=0, labelpad=32, va="center")
        if denoise:
            ax.set_ylim(-2100, 2100)
            ax.yaxis.set_major_locator(mticker.MultipleLocator(512))
            ax.axhline(0, color="black", linewidth=0.5, alpha=0.5)
        else:
            ax.set_ylim(-50, 4145)
            ax.yaxis.set_major_locator(mticker.MultipleLocator(1024))
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.tick_params(labelsize=8)

        if i < n - 1:
            plt.setp(ax.get_xticklabels(), visible=False)

    axes[-1].set_xlabel("Time (s)", fontsize=10)

    if save_path:
        out = save_path.with_name(f"{save_path.stem}_detail{save_path.suffix}")
        fig.savefig(out, dpi=150)
        print(f"Saved: {out.resolve()}")
    else:
        fig.show()


# ── CLI ───────────────────────────────────────────────────────────────────────

def pick_file() -> Path:
    root = tk.Tk(); root.withdraw()
    p = filedialog.askopenfilename(
        title="Select 3-MUX logger CSV",
        filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
    )
    root.destroy()
    if not p:
        sys.exit("No file selected.")
    return Path(p)

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Plot 3-MUX logger CSV data with per-MUX statistics.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("csv", nargs="?", type=Path, default=None,
                   help="CSV file path. Opens file picker if omitted.")
    p.add_argument("--mux", nargs="+", type=int, choices=[0, 1, 2],
                   metavar="N", default=None,
                   help="MUX indices to include, e.g. --mux 0 2")
    p.add_argument("--ch", nargs="+", type=int, metavar="N", default=None,
                   help="Channel indices within selected MUXes for the detail "
                        "view, e.g. --ch 0 3 7. Applies to all selected MUXes.")
    p.add_argument("--denoise", action="store_true",
                   help="Subtract the mid-rail DC offset (2048) from all channels "
                        "so the plot shows the AC signal centred around zero.")
    p.add_argument("--save", "-s", type=Path, default=None, metavar="FILE",
                   help="Save plots to FILE (e.g. --save out.png) instead of "
                        "displaying. Two files are saved: *_overview.png and "
                        "*_detail.png (if applicable).")
    return p

def main() -> None:
    args = build_parser().parse_args()

    csv_path: Path = args.csv or pick_file()
    if not csv_path.exists():
        sys.exit(f"File not found: {csv_path}")

    print(f"\nLoading: {csv_path.resolve()}")
    df = load_csv(csv_path)

    # All mXcY columns present in the file
    all_mux_cols = [c for c in df.columns if parse_col(c) is not None]
    if not all_mux_cols:
        sys.exit("No mXcY channel columns found. "
                 "Is this a 3-MUX CSV from serial_to_csv_3mux.py?")

    full_groups = group_by_mux(all_mux_cols)

    # Apply --mux filter
    if args.mux is not None:
        mux_groups = {k: v for k, v in full_groups.items() if k in args.mux}
        if not mux_groups:
            sys.exit(f"None of the requested MUXes {args.mux} found in file. "
                     f"Available: {list(full_groups.keys())}")
    else:
        mux_groups = full_groups

    # Print stats
    print_stats(df, mux_groups)

    # Build the detail column list (used in Figure 2)
    if args.ch is not None:
        detail_cols = [
            f"m{mux}c{ch}"
            for mux in sorted(mux_groups.keys())
            for ch in args.ch
            if f"m{mux}c{ch}" in df.columns
        ]
        missing = [f"m{mux}c{ch}"
                   for mux in sorted(mux_groups.keys())
                   for ch in args.ch
                   if f"m{mux}c{ch}" not in df.columns]
        if missing:
            print(f"  [warn] Channels not in file (skipped): {missing}")
    else:
        # Show detail view automatically only when a filter reduces the count
        flat = [c for cols in mux_groups.values() for c in cols]
        detail_cols = flat if len(flat) <= 12 else []

    if args.denoise:
        print("  [denoise] Subtracting mid-rail DC offset (2048) from all channels.")

    # Figure 1: always shown
    plot_overview(df, mux_groups, save_path=args.save, denoise=args.denoise)

    # Figure 2: shown when there are ≤ 12 detail channels or user filtered
    if detail_cols:
        plot_detail(df, detail_cols, save_path=args.save, denoise=args.denoise)
    elif args.ch is None and not detail_cols:
        print("  [info] Skipping detail view (>12 channels). "
              "Use --mux and/or --ch to select a subset.")

    if not args.save:
        plt.show()

if __name__ == "__main__":
    main()
