#!/usr/bin/env python3
"""
spectral_subtract.py — Spectral Subtraction for Pico MUX microphone array data.
────────────────────────────────────────────────────────────────────────────────
Removes stationary noise (fan hum, electrical buzz, etc.) from each microphone
channel independently using the classic spectral subtraction algorithm:

    1. STFT the signal to get magnitude + phase in the frequency domain.
    2. Estimate the noise profile by averaging the magnitude spectrum over
       a user-defined "quiet" period at the start of the recording.
    3. Subtract the scaled noise magnitude from every frame's magnitude.
    4. Half-wave rectify (clamp negatives to a small floor) to avoid
       heavy "musical noise" artifacts.
    5. Reconstruct via ISTFT using the modified magnitude and original phase.

The output CSV has the exact same structure (timestamp + 36 mic channels)
with "_SS" appended to the filename.

Usage
─────
    # Defaults: 1400 Hz sample rate, first 0.5 s for noise profile
    python spectral_subtract.py data3_20260318_203614.csv

    # Custom sample rate and noise window
    python spectral_subtract.py data.csv --sr 1400 --noise-sec 1.0

    # Aggressive noise removal (over-subtraction factor > 1)
    python spectral_subtract.py data.csv --over-subtraction 2.0

    # Include specific MUXes only
    python spectral_subtract.py data.csv --mux 0 2

Dependencies
─────────────
    pip install numpy pandas scipy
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

try:
    from scipy.signal import stft, istft
except ImportError:
    sys.exit("scipy not found. Run:  pip install scipy")


# ── Spectral subtraction on a single channel ─────────────────────────────────

def spectral_subtract_channel(
    signal: np.ndarray,
    sr: float,
    noise_sec: float,
    over_subtraction: float,
    noise_floor: float = 0.001,
    nperseg: int = 256,
) -> np.ndarray:
    """
    Apply spectral subtraction to a single 1-D signal.

    Parameters
    ----------
    signal          : 1-D array of sample values (centred around 0).
    sr              : Sample rate in Hz.
    noise_sec       : Seconds at the start of the signal used to estimate
                      the stationary noise profile.
    over_subtraction: Multiplier (alpha) applied to the noise magnitude
                      estimate before subtraction.  1.0 = standard,
                      >1.0 = more aggressive removal.
    noise_floor     : Small positive constant that negative magnitude bins
                      are clamped to after subtraction.  Prevents "musical
                      noise" artifacts from hard zeros in the spectrum.
    nperseg         : STFT window length in samples.  Shorter windows give
                      better time resolution; longer windows give better
                      frequency resolution.  256 is a reasonable default
                      for sample rates around 1–2 kHz.

    Returns
    -------
    cleaned : 1-D array, same length as `signal`, with stationary noise
              removed.
    """
    n_samples = len(signal)

    # Guard: if the signal is too short for even one STFT frame, return as-is
    if n_samples < nperseg:
        return signal.copy()

    # ── Step 1: STFT ─────────────────────────────────────────────────────────
    # noverlap = 75% gives good reconstruction quality with the default
    # Hann window that scipy uses.
    noverlap = nperseg * 3 // 4
    freqs, times, Zxx = stft(signal, fs=sr, nperseg=nperseg, noverlap=noverlap)

    # Separate magnitude and phase — we only modify the magnitude
    magnitude = np.abs(Zxx)
    phase     = np.angle(Zxx)

    # ── Step 2: Estimate noise profile ───────────────────────────────────────
    # Find how many STFT time frames fall within the noise window.
    noise_frame_count = int(np.sum(times <= noise_sec))
    # Ensure at least one frame is used
    noise_frame_count = max(noise_frame_count, 1)

    # Average magnitude spectrum over the noise frames → noise profile
    # Shape: (n_freq_bins,)
    noise_profile = magnitude[:, :noise_frame_count].mean(axis=1)

    # ── Step 3: Subtract scaled noise from every frame ───────────────────────
    # Broadcasting: noise_profile[:, None] → (n_freq, 1) across all time frames
    cleaned_mag = magnitude - over_subtraction * noise_profile[:, np.newaxis]

    # ── Step 4: Half-wave rectification ──────────────────────────────────────
    # Clamp to a small positive floor instead of hard zero to reduce
    # "musical noise" (isolated tonal artifacts from zeroed-out bins).
    cleaned_mag = np.maximum(cleaned_mag, noise_floor)

    # ── Step 5: Reconstruct complex spectrum and invert ──────────────────────
    cleaned_Zxx = cleaned_mag * np.exp(1j * phase)
    _, cleaned_signal = istft(cleaned_Zxx, fs=sr, nperseg=nperseg, noverlap=noverlap)

    # ISTFT may return slightly more or fewer samples due to framing —
    # trim or pad to match the original length exactly.
    if len(cleaned_signal) >= n_samples:
        cleaned_signal = cleaned_signal[:n_samples]
    else:
        cleaned_signal = np.pad(cleaned_signal, (0, n_samples - len(cleaned_signal)))

    return cleaned_signal


# ── CSV processing ───────────────────────────────────────────────────────────

def process_csv(
    input_path: Path,
    sr: float,
    noise_sec: float,
    over_subtraction: float,
    include_muxes: list[int] | None,
) -> None:
    """
    Load a Pico MUX CSV, apply spectral subtraction to each mic channel,
    and write the cleaned data to a new CSV with '_SS' appended.
    """
    # ── Load ─────────────────────────────────────────────────────────────────
    print(f"Loading: {input_path}")
    df = pd.read_csv(input_path, comment="#", on_bad_lines="skip")
    df = df.dropna()

    if df.empty:
        sys.exit(f"ERROR: No valid data rows in '{input_path}'.")

    print(f"  Rows: {len(df):,}")

    # ── Identify mic columns ─────────────────────────────────────────────────
    all_mic_cols = [c for c in df.columns
                    if len(c) > 1 and c[0] == "m" and "c" in c[1:]]
    if not all_mic_cols:
        sys.exit("ERROR: No mXcY mic columns found in CSV.")

    # Apply MUX filter if requested
    if include_muxes is not None:
        mic_cols = [c for c in all_mic_cols
                    if int(c[1:c.index("c")]) in include_muxes]
        excluded = set(all_mic_cols) - set(mic_cols)
        if excluded:
            print(f"  Including MUXes {include_muxes}, "
                  f"passing through {len(excluded)} excluded channels unchanged.")
    else:
        mic_cols = all_mic_cols

    print(f"  Processing {len(mic_cols)} channels  "
          f"(sr={sr} Hz, noise_sec={noise_sec} s, alpha={over_subtraction})")

    # ── Derive actual sample rate from timestamps if available ────────────────
    if "timestamp_us" in df.columns:
        dt_us = df["timestamp_us"].diff().median()
        actual_sr = 1e6 / dt_us
        print(f"  Detected sample rate from timestamps: {actual_sr:.1f} Hz")
        if sr == 1400 and abs(actual_sr - sr) > 100:
            print(f"  [info] Using detected rate {actual_sr:.0f} Hz instead of default {sr} Hz.")
            sr = actual_sr

    # ── Choose STFT window size ──────────────────────────────────────────────
    # Target ~10 ms window length, rounded to nearest power of 2 for FFT speed
    raw_nperseg = int(sr * 0.01)
    nperseg = max(16, 2 ** int(np.ceil(np.log2(max(raw_nperseg, 16)))))
    # Don't let nperseg exceed half the signal length
    nperseg = min(nperseg, len(df) // 2)
    nperseg = max(nperseg, 16)  # absolute minimum
    print(f"  STFT window: {nperseg} samples ({nperseg / sr * 1000:.1f} ms)")

    # ── Process each channel ─────────────────────────────────────────────────
    result_df = df.copy()

    for i, col in enumerate(mic_cols):
        # Centre the signal: subtract ADC mid-rail (2048 for 12-bit)
        raw = df[col].values.astype(np.float64)
        centred = raw - 2048.0

        cleaned = spectral_subtract_channel(
            centred,
            sr=sr,
            noise_sec=noise_sec,
            over_subtraction=over_subtraction,
            nperseg=nperseg,
        )

        # Shift back to ADC range and round to integer
        result_df[col] = np.round(cleaned + 2048.0).astype(int)

        # Progress indicator
        if (i + 1) % 6 == 0 or (i + 1) == len(mic_cols):
            print(f"    [{i+1}/{len(mic_cols)}] channels done", end="\r")

    print()

    # ── Write output ─────────────────────────────────────────────────────────
    out_path = input_path.with_name(f"{input_path.stem}_SS{input_path.suffix}")
    result_df.to_csv(out_path, index=False)
    print(f"  Saved: {out_path}")
    print(f"  Rows: {len(result_df):,}  Columns: {len(result_df.columns)}")


# ── CLI ──────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Spectral Subtraction denoiser for Pico MUX microphone array CSVs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "input",
        type=Path,
        help="Path to the input CSV file.",
    )
    p.add_argument(
        "--sr",
        type=float,
        default=1400,
        help="Sample rate in Hz. Default: 1400 (auto-detected from timestamps "
             "if available).",
    )
    p.add_argument(
        "--noise-sec",
        type=float,
        default=0.5,
        help="Seconds at the start of the recording to use for building "
             "the noise profile. Default: 0.5.",
    )
    p.add_argument(
        "--over-subtraction",
        type=float,
        default=1.0,
        help="Over-subtraction factor (alpha). 1.0 = standard subtraction, "
             ">1.0 = more aggressive noise removal. Default: 1.0.",
    )
    p.add_argument(
        "--mux",
        nargs="+",
        type=int,
        metavar="N",
        default=None,
        help="MUX indices to process (e.g. --mux 0 2). Omit to process all. "
             "Excluded MUX channels are passed through unchanged.",
    )
    return p


def main() -> None:
    args = build_parser().parse_args()

    if not args.input.exists():
        sys.exit(f"ERROR: File not found: {args.input}")

    if args.noise_sec <= 0:
        sys.exit("ERROR: --noise-sec must be positive.")

    if args.over_subtraction < 0:
        sys.exit("ERROR: --over-subtraction must be non-negative.")

    process_csv(
        input_path=args.input,
        sr=args.sr,
        noise_sec=args.noise_sec,
        over_subtraction=args.over_subtraction,
        include_muxes=args.mux,
    )


if __name__ == "__main__":
    main()
