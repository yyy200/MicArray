"""
serial_to_csv_3mux.py
────────────────────────────────────────────────────────────────────────────────
Reads from either the ESP32 3-MUX logger (mux3_logger.ino) or the Pi Pico
C SDK logger (pico_mux3/main.c) and writes all data to a CSV file.

Differences from serial_to_csv.py:
  • Expects 37 columns: timestamp_us + 36 channel values (m0c0…m2c11)
  • Validates incoming data shape and warns if it looks wrong
  • --pico flag: the RP2040 uses USB CDC, so baud rate is ignored by the
    hardware. Pass any value for --baud (e.g. 115200) alongside --pico.
  • --mux flag: optionally record only selected MUX indices (0, 1, 2)
    to reduce CSV size and serial throughput on the ESP32.

Usage
─────
    # ESP32 (auto-detect port, 921600 baud, all MUXes)
    python serial_to_csv_3mux.py

    # ESP32, explicit port, record only MUX0 and MUX1
    python serial_to_csv_3mux.py --port COM3 --mux 0 1

    # Pi Pico (baud value is a placeholder — USB CDC ignores it)
    python serial_to_csv_3mux.py --port COM5 --pico

Dependencies
─────────────
    pip install pyserial
────────────────────────────────────────────────────────────────────────────────
"""

import argparse
import csv
import datetime
import re
import sys
import time
from pathlib import Path

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    sys.exit("pyserial is not installed. Run:  pip install pyserial")

# ── Defaults ──────────────────────────────────────────────────────────────────

DEFAULT_BAUD      = 921600   # CP2102 hard ceiling for ESP32
PICO_BAUD         = 921600   # Windows CDC driver uses this for buffer timing — keep high
NUM_MUX           = 3
NUM_CH_PER_MUX    = 12
TOTAL_CHANNELS    = NUM_MUX * NUM_CH_PER_MUX
EXPECTED_FIELDS   = 1 + TOTAL_CHANNELS   # timestamp + 36 channel values
COMMENT_CHAR      = "#"
PRINT_INTERVAL    = 1.0      # seconds between terminal progress updates
FLUSH_EVERY       = 100      # rows between CSV flushes

# ── Column filtering ──────────────────────────────────────────────────────────

def mux_col_indices(header: list[str], selected_muxes: list[int]) -> list[int]:
    """
    Return the column indices (0-based, including timestamp) to keep
    when the user selects a subset of MUXes.
    Column 0 is always timestamp_us.
    Columns matching m{M}c* are included if M is in selected_muxes.
    """
    keep = [0]   # always keep timestamp
    pat = re.compile(r"^m(\d+)c\d+$")
    for i, name in enumerate(header):
        m = pat.match(name.strip())
        if m and int(m.group(1)) in selected_muxes:
            keep.append(i)
    return keep

# ── Port helpers ──────────────────────────────────────────────────────────────

def auto_detect_port() -> str:
    ports = list(serial.tools.list_ports.comports())
    if not ports:
        sys.exit("No serial ports found. Connect your device and try again.")
    priority = ["cp210", "ch340", "ch341", "ftdi", "usb serial", "uart",
                "pico", "rp2040", "cdc"]
    for p in ports:
        if any(kw in p.description.lower() for kw in priority):
            print(f"[auto] Selected port: {p.device}  ({p.description})")
            return p.device
    print(f"[auto] Selected port: {ports[0].device}  ({ports[0].description})")
    return ports[0].device

def list_ports() -> None:
    ports = list(serial.tools.list_ports.comports())
    if not ports:
        print("No serial ports found.")
    else:
        print("Available serial ports:")
        for p in ports:
            print(f"  {p.device:<20}  {p.description}")

# ── Main recording loop ───────────────────────────────────────────────────────

def run(port: str, baud: int, outfile: Path,
        selected_muxes: list[int] | None, is_pico: bool) -> None:

    if is_pico:
        print("[pico] USB CDC mode — baud rate setting is ignored by hardware.")

    print(f"Opening {port} at {baud} baud …")
    print(f"Writing to: {outfile}")
    print(f"Expected columns: {EXPECTED_FIELDS} "
          f"(timestamp + {NUM_MUX} MUXes × {NUM_CH_PER_MUX} ch)")
    if selected_muxes is not None:
        print(f"Recording MUXes: {selected_muxes}")
    print("Press Ctrl+C to stop.\n")

    with serial.Serial(port, baud, timeout=2) as ser, \
         outfile.open("w", newline="", encoding="utf-8") as csvfile:

        writer          = csv.writer(csvfile)
        header_written  = False
        keep_indices    = None
        row_count       = 0
        error_count     = 0
        shape_warned    = False
        t_last_print    = time.monotonic()
        t_start         = time.monotonic()

        # Byte accumulator for the bulk-read loop
        # WHY NOT readline()?
        # readline() calls into the OS once per line. At 1400 Hz with 190-byte
        # lines that is 1400 individual syscalls/sec just to read data, plus
        # Python overhead per call. The OS serial buffer fills up faster than
        # Python can drain it, causing USB backpressure that slows the Pico down.
        #
        # Bulk reads drain the entire OS buffer in one syscall (ser.read(N)),
        # then split on newlines in Python — far fewer syscalls, much lower
        # latency, and the buffer stays nearly empty at all times.
        recv_buf = b""

        while True:
            try:
                # Read everything currently in the OS buffer (at least 1 byte)
                waiting = ser.in_waiting
                chunk   = ser.read(waiting if waiting > 0 else 1)
            except serial.SerialException as exc:
                sys.exit(f"\nSerial error: {exc}")

            if not chunk:
                continue

            recv_buf += chunk

            # Process all complete lines in the accumulated buffer
            while b"\n" in recv_buf:
                raw_line, recv_buf = recv_buf.split(b"\n", 1)

                try:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                except Exception:
                    error_count += 1
                    continue

                if not line:
                    continue

                # ── Comment / header lines ────────────────────────────────────
                if line.startswith(COMMENT_CHAR):
                    print(f"  {line}")

                    if not header_written and "columns" in line.lower():
                        _, _, cols_part = line.partition(":")
                        cols = [c.strip() for c in cols_part.split(",")]
                        if len(cols) >= 2:
                            if selected_muxes is not None:
                                keep_indices = mux_col_indices(cols, selected_muxes)
                                out_cols = [cols[i] for i in keep_indices]
                            else:
                                out_cols = cols
                            writer.writerow(out_cols)
                            csvfile.flush()
                            header_written = True
                    continue

                # ── Data lines ────────────────────────────────────────────────
                fields   = line.split(",")
                n_fields = len(fields)

                if n_fields < 2:
                    error_count += 1
                    continue

                # Warn once if field count doesn't match expectation
                if not shape_warned and n_fields != EXPECTED_FIELDS:
                    print(f"\n  [warn] Expected {EXPECTED_FIELDS} fields per row "
                          f"but got {n_fields}. Check NUM_CH_PER_MUX / NUM_MUX "
                          f"in the firmware match this script.\n")
                    shape_warned = True

                # Auto-generate header from first data row if firmware header missed
                if not header_written:
                    n_ch  = n_fields - 1
                    ch_per = n_ch // NUM_MUX
                    auto_cols = (["timestamp_us"] +
                                 [f"m{m}c{c}"
                                  for m in range(NUM_MUX) for c in range(ch_per)])
                    if selected_muxes is not None:
                        keep_indices = mux_col_indices(auto_cols, selected_muxes)
                        out_cols = [auto_cols[i] for i in keep_indices]
                    else:
                        out_cols = auto_cols
                    writer.writerow(out_cols)
                    header_written = True

                # Apply MUX filter if requested
                if keep_indices is not None:
                    try:
                        out_fields = [fields[i] for i in keep_indices]
                    except IndexError:
                        error_count += 1
                        continue
                else:
                    out_fields = fields

                writer.writerow(out_fields)
                row_count += 1

                if row_count % FLUSH_EVERY == 0:
                    csvfile.flush()

            # ── Progress (outside inner loop — update once per outer read) ────
            now = time.monotonic()
            if now - t_last_print >= PRINT_INTERVAL:
                elapsed = now - t_start
                rate    = row_count / elapsed if elapsed > 0 else 0.0
                print(
                    f"\r  scans: {row_count:>8,}   "
                    f"rate: {rate:>7.1f} scans/s   "
                    f"errors: {error_count}   "
                    f"elapsed: {elapsed:>6.1f} s",
                    end="", flush=True,
                )
                t_last_print = now

# ── CLI ───────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Stream ESP32 or Pico 3-MUX serial data to a CSV file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--port", "-p", default=None,
                   help="Serial port. Auto-detected if omitted.")
    p.add_argument("--baud", "-b", type=int, default=DEFAULT_BAUD,
                   help=f"Baud rate (default: {DEFAULT_BAUD}). "
                        "Ignored by Pico USB CDC hardware.")
    p.add_argument("--out", "-o", type=Path, default=None,
                   help="Output CSV path. Defaults to data3_YYYYMMDD_HHMMSS.csv")
    p.add_argument("--pico", action="store_true",
                   help="Target is a Pi Pico (USB CDC). Baud rate is a placeholder.")
    p.add_argument("--mux", nargs="+", type=int, choices=[0, 1, 2],
                   metavar="N", default=None,
                   help="Record only these MUX indices, e.g. --mux 0 1")
    p.add_argument("--list-ports", action="store_true",
                   help="Print available serial ports and exit.")
    return p

def main() -> None:
    args = build_parser().parse_args()

    if args.list_ports:
        list_ports()
        return

    port = args.port or auto_detect_port()
    baud = PICO_BAUD if args.pico else args.baud
    outfile = args.out or Path(
        f"data3_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    )

    try:
        run(port, baud, outfile, args.mux, args.pico)
    except KeyboardInterrupt:
        print(f"\n\nStopped. Data saved to: {outfile.resolve()}")

if __name__ == "__main__":
    main()
