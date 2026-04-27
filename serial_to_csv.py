"""
serial_to_csv.py
────────────────────────────────────────────────────────────────────────────────
Listens to the ESP32 MUX logger on a serial port and writes all data to a CSV.

Usage
─────
    python serial_to_csv.py                          # auto-detects port
    python serial_to_csv.py --port COM3              # Windows
    python serial_to_csv.py --port /dev/ttyUSB0      # Linux
    python serial_to_csv.py --port /dev/cu.usbserial-0001  # macOS
    python serial_to_csv.py --port COM3 --baud 921600 --out my_data.csv

Dependencies
─────────────
    pip install pyserial
────────────────────────────────────────────────────────────────────────────────
"""

import argparse
import csv
import datetime
import sys
import time
from pathlib import Path

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    sys.exit(
        "pyserial is not installed. Run:  pip install pyserial"
    )


# ── Defaults ──────────────────────────────────────────────────────────────────

DEFAULT_BAUD    = 921600
DEFAULT_TIMEOUT = 2          # seconds – serial read timeout
PRINT_INTERVAL  = 1.0        # seconds between progress updates in the terminal
COMMENT_CHAR    = "#"        # lines starting with this are treated as comments


# ── Port auto-detection ───────────────────────────────────────────────────────

def auto_detect_port() -> str:
    """Return the first available serial port, favouring likely ESP32 names."""
    ports = list(serial.tools.list_ports.comports())
    if not ports:
        sys.exit("No serial ports found. Connect your device and try again.")

    # Prefer ports whose description hints at a common ESP32 USB bridge
    priority_keywords = ["cp210", "ch340", "ch341", "ftdi", "usb serial", "uart"]
    for p in ports:
        desc = p.description.lower()
        if any(kw in desc for kw in priority_keywords):
            print(f"[auto] Selected port: {p.device}  ({p.description})")
            return p.device

    # Fall back to the first port
    print(f"[auto] Selected port: {ports[0].device}  ({ports[0].description})")
    return ports[0].device


def list_ports() -> None:
    """Print all available serial ports and exit."""
    ports = list(serial.tools.list_ports.comports())
    if not ports:
        print("No serial ports found.")
    else:
        print("Available serial ports:")
        for p in ports:
            print(f"  {p.device:<20}  {p.description}")


# ── Main ──────────────────────────────────────────────────────────────────────

def run(port: str, baud: int, outfile: Path) -> None:
    print(f"Opening {port} at {baud} baud …")
    print(f"Writing to: {outfile}")
    print("Press Ctrl+C to stop.\n")

    with serial.Serial(port, baud, timeout=DEFAULT_TIMEOUT) as ser, \
         outfile.open("w", newline="", encoding="utf-8") as csvfile:

        writer      = csv.writer(csvfile)
        header_written = False
        row_count   = 0
        error_count = 0
        t_last_print = time.monotonic()
        t_start      = time.monotonic()

        while True:
            try:
                raw = ser.readline()
            except serial.SerialException as exc:
                sys.exit(f"\nSerial error: {exc}")

            if not raw:
                continue    # timeout with no data

            # Decode, strip whitespace
            try:
                line = raw.decode("utf-8", errors="replace").strip()
            except Exception:
                error_count += 1
                continue

            if not line:
                continue

            # ── Comment / header lines ────────────────────────────────────────
            if line.startswith(COMMENT_CHAR):
                print(f"  {line}")          # echo to terminal

                # The firmware emits a column-name comment like:
                #   # Columns  : timestamp_us,ch0,ch1,...
                # Extract that and use it as the CSV header.
                if not header_written and "columns" in line.lower():
                    _, _, cols_part = line.partition(":")
                    cols = [c.strip() for c in cols_part.split(",")]
                    if cols:
                        writer.writerow(cols)
                        csvfile.flush()
                        header_written = True
                continue

            # ── Data lines ────────────────────────────────────────────────────
            fields = line.split(",")
            n_fields = len(fields)

            if n_fields < 2:
                # Single-field line means a partial/truncated serial read.
                # Discard it — using it as a header would corrupt the CSV.
                error_count += 1
                continue

            # Write a default header if we never saw the firmware header
            if not header_written:
                header = ["timestamp_us"] + [f"ch{i}" for i in range(n_fields - 1)]
                writer.writerow(header)
                header_written = True

            writer.writerow(fields)
            row_count += 1

            # Flush every 100 rows so data survives an abrupt stop
            if row_count % 100 == 0:
                csvfile.flush()

            # ── Progress display ──────────────────────────────────────────────
            now = time.monotonic()
            if now - t_last_print >= PRINT_INTERVAL:
                elapsed   = now - t_start
                rate      = row_count / elapsed if elapsed > 0 else 0.0
                print(
                    f"\r  rows: {row_count:>8,}   "
                    f"rate: {rate:>7.1f} rows/s   "
                    f"errors: {error_count}   "
                    f"elapsed: {elapsed:>6.1f} s",
                    end="",
                    flush=True,
                )
                t_last_print = now


# ── CLI ───────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Stream ESP32 MUX serial data to a CSV file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "--port", "-p",
        default=None,
        help="Serial port (e.g. COM3 or /dev/ttyUSB0). Auto-detected if omitted.",
    )
    p.add_argument(
        "--baud", "-b",
        type=int,
        default=DEFAULT_BAUD,
        help=f"Baud rate (default: {DEFAULT_BAUD}).",
    )
    p.add_argument(
        "--out", "-o",
        type=Path,
        default=None,
        help="Output CSV file path. Defaults to data_YYYYMMDD_HHMMSS.csv",
    )
    p.add_argument(
        "--list-ports",
        action="store_true",
        help="Print available serial ports and exit.",
    )
    return p


def main() -> None:
    args = build_parser().parse_args()

    if args.list_ports:
        list_ports()
        return

    port = args.port or auto_detect_port()

    outfile: Path = args.out or Path(
        f"data_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    )

    try:
        run(port, args.baud, outfile)
    except KeyboardInterrupt:
        print(f"\n\nStopped. Data saved to: {outfile.resolve()}")


if __name__ == "__main__":
    main()
