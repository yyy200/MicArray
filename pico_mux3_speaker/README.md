# Pico RP2040 — 3-MUX ADC Logger + Speaker

Samples 36 capacitance channels across three CD74HC4067 multiplexers at ~1400 Hz and streams the data over USB as CSV. Simultaneously drives a speaker or piezo buzzer with a hardware PWM square wave at a configurable frequency — with zero impact on sampling rate.

---

## Pin Connections

### Multiplexer Selector Lines (shared by all 3 MUXes)

| Pico GPIO | MUX Pin | Signal |
|-----------|---------|--------|
| GPIO 2    | 9 (S0)  | Selector bit 0 |
| GPIO 3    | 10 (S1) | Selector bit 1 |
| GPIO 4    | 11 (S2) | Selector bit 2 |
| GPIO 5    | 14 (S3) | Selector bit 3 |

Connect these four lines in parallel to all three MUX ICs.

### Multiplexer Signal Outputs (one ADC pin per MUX)

| Pico GPIO | ADC Input | MUX |
|-----------|-----------|-----|
| GPIO 26   | ADC0      | MUX 0 signal output (pin 1 / SIG) |
| GPIO 27   | ADC1      | MUX 1 signal output (pin 1 / SIG) |
| GPIO 28   | ADC2      | MUX 2 signal output (pin 1 / SIG) |

### Speaker / Piezo

| Pico GPIO | Speaker Terminal |
|-----------|-----------------|
| GPIO 15   | Speaker + (positive) |
| GND       | Speaker − (negative) |

For a **bare piezo buzzer**, connect directly between GPIO 15 and GND — no extra components needed.

For a **small speaker** that needs more current than the GPIO's ~12 mA limit, add a transistor driver:

```
GPIO 15 ──[ 1 kΩ ]──┤B  NPN transistor (e.g. 2N2222)
                      C ── Speaker − ── GND
                      E ── GND
                     Speaker + ── 3.3 V (or VBUS for louder output)
```

### Power

| Pico Pin | Connect to |
|----------|-----------|
| 3V3 (pin 36) | MUX VCC (all three) |
| GND (any)    | MUX GND (all three), Speaker − |

### Pico Pinout Reference

```
                  ┌──────────────────┐
             VBUS─┤1              40├─VBUS
              GND─┤2              39├─VSYS
    [future use]  ┤3  GPIO 29    38├─GND
    [future use]  ┤4  GPIO 28    37├─3V3_EN
    [future use]  ┤5  GPIO 27    36├─3V3(OUT) ──→ MUX VCC
    [future use]  ┤6  GPIO 26    35├─ADC_VREF
 ADC2 ← MUX2 SIG─┤7  GPIO 28    34├─GPIO 28 (ADC2)  ← MUX2 SIG *
 ADC1 ← MUX1 SIG─┤8  GPIO 27    33├─GPIO 27 (ADC1)  ← MUX1 SIG *
 ADC0 ← MUX0 SIG─┤9  GPIO 26    32├─GPIO 26 (ADC0)  ← MUX0 SIG *
              GND─┤10             31├─GND
     Speaker  ←───┤11 GPIO 15    30├─GPIO 14
                  ┤12 GPIO 14    29├─GPIO 13
                  ┤13 GPIO 13    28├─GPIO 12
                  ┤14 GPIO 12    27├─GPIO 11
                  ┤15 GPIO 11    26├─GPIO 10
                  ┤16 GPIO 10    25├─GPIO 9
                  ┤17 GPIO 9     24├─GPIO 8
                  ┤18 GND        23├─GND
                  ┤19 GPIO 8     22├─GPIO 7
                  ┤20 GPIO 7     21├─GPIO 6
              S3 ─┤21 GPIO 5     20├─GPIO 5  ─ S3
              S2 ─┤22 GPIO 4     19├─GPIO 4  ─ S2
              S1 ─┤23 GPIO 3     18├─GPIO 3  ─ S1
              S0 ─┤24 GPIO 2     17├─GPIO 2  ─ S0
                  ┤25 GPIO 1     16├─GPIO 1
             USB ─┤26 GPIO 0     15├─GPIO 0
              GND─┤27             14├─GND
    SWCLK (debug)─┤28 SWCLK      13├─SWDIO (debug)
                  └──────────────────┘

* Pins 7-9 correspond to ADC GPIO 26-28 (left side, toward bottom)
```

The pins actually used are: **GPIO 2, 3, 4, 5** (selector), **GPIO 26, 27, 28** (ADC), **GPIO 15** (speaker).

---

## Building the Firmware

### 1. Install prerequisites

**Linux / macOS:**
```bash
sudo apt install cmake gcc-arm-none-eabi libnewlib-arm-none-eabi build-essential
# or on macOS: brew install cmake arm-gcc-toolchain

cd ~/pico
git clone -b master https://github.com/raspberrypi/pico-sdk.git --recursive
```

**Windows:**
- CMake: https://cmake.org/download/
- ARM GCC toolchain: https://developer.arm.com/downloads/-/gnu-rm
- Pico SDK: `git clone -b master https://github.com/raspberrypi/pico-sdk.git --recursive`

### 2. Set the SDK path

```bash
# Linux / macOS
export PICO_SDK_PATH=~/pico/pico-sdk

# Windows CMD
set PICO_SDK_PATH=C:\pico\pico-sdk

# Windows PowerShell
$env:PICO_SDK_PATH = "C:\pico\pico-sdk"
```

### 3. Build

```bash
cd pico_mux3_speaker
mkdir build && cd build
cmake ..
make          # Linux/macOS
nmake         # Windows NMake
mingw32-make  # Windows MinGW / Git Bash
```

After a successful build you will find:

```
build/
  pico_mux3_speaker.uf2   ← this is the file you flash
  pico_mux3_speaker.elf
  pico_mux3_speaker.hex
```

---

## Flashing to the Pico

1. **Hold the BOOTSEL button** on the Pico.
2. While holding it, **plug the USB cable** into your computer.
3. **Release BOOTSEL** — the Pico appears as a USB storage drive called `RPI-RP2`.
4. **Copy the .uf2 file** onto the drive:

```bash
# Linux
cp build/pico_mux3_speaker.uf2 /media/RPI-RP2/

# macOS
cp build/pico_mux3_speaker.uf2 /Volumes/RPI-RP2/

# Windows — drag and drop in File Explorer, or:
copy build\pico_mux3_speaker.uf2 E:\   # replace E: with your drive letter
```

5. The Pico **reboots automatically** and disappears as a storage device, reappearing as a USB serial (CDC) port.

---

## Verifying It Works

Open a serial terminal on the Pico's CDC port:

```bash
# Linux
cat /dev/ttyACM0

# macOS
cat /dev/tty.usbmodem*

# Windows — use PuTTY or Arduino IDE Serial Monitor on the assigned COM port
```

You should see a header followed by CSV data:

```
# Pico RP2040 3-MUX Logger + Speaker (direct TinyUSB writes)
# MUXes: 3 | Ch/MUX: 12 | Total: 36
# Speaker: GPIO15 @ 1000 Hz (PWM slice 7, ch 1, wrap 62499)
# Columns : timestamp_us,m0c0,m0c1,...,m2c11
1234567,2048,2051,...
```

The speaker/piezo should start beeping at 1000 Hz immediately on boot.

---

## Configuration

All tunable parameters are `#define`s at the top of `main.c`:

| Define | Default | Description |
|--------|---------|-------------|
| `SPEAKER_FREQ_HZ` | `1000` | Speaker tone frequency in Hz (20–20000 Hz practical range) |
| `SPEAKER_PIN` | `15` | GPIO pin driving the speaker |
| `SPEAKER_START_ON` | `1` | `1` = speaker on at boot, `0` = silent at boot |
| `SCAN_INTERVAL_US` | `700` | Time between ADC scans (700 µs ≈ 1400 Hz) |
| `NUM_CH_PER_MUX` | `12` | Active channels per MUX (max 16) |

After changing any value, recompile (`make` in the `build/` folder) and re-flash.

---

## Using the Data

The existing `serial_to_csv.py` and `plot_csv.py` scripts from the project work unchanged — the CSV format is identical to `pico_mux3`.

```bash
python ../serial_to_csv_3mux.py --port /dev/ttyACM0 --output data.csv
python ../plot_csv_3mux.py data.csv
```
