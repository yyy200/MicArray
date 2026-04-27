#!/bin/bash
# run_all_polar.sh — Batch-run plot_polar_amp.py on all data3_*.csv files.
# Outputs PNGs to a results/ directory with matching filenames.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
RESULTS_DIR="$SCRIPT_DIR/results"

mkdir -p "$RESULTS_DIR"

count=0
for csv in "$SCRIPT_DIR"/data3_*.csv; do
    [ -f "$csv" ] || continue
    name="$(basename "$csv" .csv)"
    out="$RESULTS_DIR/${name}.png"
    echo "[$((++count))] $name → $out"
    python3 "$SCRIPT_DIR/plot_polar_amp.py" "$csv" --mux 0 2 --fit fourier --out "$out"
done

echo ""
echo "Done. $count plots saved to $RESULTS_DIR/"
