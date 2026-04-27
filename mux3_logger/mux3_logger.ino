/**
 * mux3_logger.ino  —  ESP32 · Three-Multiplexer ADC Logger (Prototype)
 *
 * Scans 3 × CD74HC4067 (or similar) MUXes in lock-step using shared
 * selector lines. One channel index is selected at a time and all three
 * MUX outputs are read before advancing — reducing the scan loop from
 * 36 iterations to NUM_CH_PER_MUX.
 *
 * Wiring
 * ─────────────────────────────────────────────────────────────────────
 *   MUX0 SIG/OUT  →  GPIO 33  (ADC1_CH5)   ← original data pin
 *   MUX1 SIG/OUT  →  GPIO 32  (ADC1_CH4)
 *   MUX2 SIG/OUT  →  GPIO 35  (ADC1_CH7)
 *
 *   S0 (all 3 MUXes tied together)  →  GPIO 12
 *   S1 (all 3 MUXes tied together)  →  GPIO  4
 *   S2 (all 3 MUXes tied together)  →  GPIO  2   ⚠ strapping pin
 *   S3 (all 3 MUXes tied together)  →  GPIO 14
 *
 *  ⚠  All three data pins are on ADC1 (GPIO32–39).
 *     ADC2 (GPIO0,2,4,12–15,25–27) conflicts with WiFi — avoid it.
 *  ⚠  GPIO2 (S2) and GPIO12 (S0) are strapping pins on some boards.
 *     If the ESP32 won't boot, try moving S2 to GPIO25 and update S2_PIN.
 *
 * Serial / CSV output
 * ─────────────────────────────────────────────────────────────────────
 *   Baud rate : 921600  — CP2102 hard ceiling; do NOT raise this
 *   Format    : timestamp_us, m0c0…m0c11, m1c0…m1c11, m2c0…m2c11
 *   Column key: mXcY = MUX index X, channel index Y
 *
 * Throughput budget @ 921600 baud (~92 KB/s)
 * ─────────────────────────────────────────────────────────────────────
 *   Line size ≈ 10 + 36 × 5 = ~190 bytes
 *   Max safe scan rate = 92 000 / 190 ≈ 484 Hz
 *   → SAMPLE_TIME floor is 0.00207 s; default below is 0.002 (500 Hz)
 *     The TX buffer will occasionally stall above this — that's expected
 *     on this USB bridge chip. Switch to a Pi Pico to lift this ceiling.
 */

#include <Arduino.h>

// ── User configuration ────────────────────────────────────────────────────────

#define NUM_MUX           3    // Number of multiplexers
#define NUM_CH_PER_MUX   12   // Active channels per MUX (1–16)

/**
 * Seconds between full scans.
 * With CP2102 + 36 channels, keep at 0.002 (500 Hz) or slower.
 * The serial line is the bottleneck here, not the ADC.
 */
#define SAMPLE_TIME   0.002f

// ── Pin definitions ───────────────────────────────────────────────────────────

// One data pin per MUX — all must be ADC1 pins (GPIO32–39)
static const uint8_t MUX_PINS[NUM_MUX] = { 33, 32, 35 };

// Shared selector pins — connect the same pin on every MUX together
#define S0_PIN  12
#define S1_PIN   4
#define S2_PIN   2
#define S3_PIN  14

// ── Serial ────────────────────────────────────────────────────────────────────

#define BAUD_RATE  921600   // CP2102 maximum — do not increase

// ── Timing ───────────────────────────────────────────────────────────────────

/**
 * MUX output settling time in µs after asserting new selector lines.
 * CD74HC4067 typical propagation: ~115 ns. 5 µs is conservative.
 */
#define MUX_SETTLE_US  5

static const uint32_t INTERVAL_US = (uint32_t)(SAMPLE_TIME * 1e6f);
#define TOTAL_CHANNELS (NUM_MUX * NUM_CH_PER_MUX)

// ── Helpers ───────────────────────────────────────────────────────────────────

static inline void selectChannel(uint8_t ch) {
    digitalWrite(S0_PIN, (ch >> 0) & 1);
    digitalWrite(S1_PIN, (ch >> 1) & 1);
    digitalWrite(S2_PIN, (ch >> 2) & 1);
    digitalWrite(S3_PIN, (ch >> 3) & 1);
}

// ── Setup ─────────────────────────────────────────────────────────────────────

void setup() {
    Serial.begin(BAUD_RATE);

    // Selector pins
    const uint8_t selPins[] = { S0_PIN, S1_PIN, S2_PIN, S3_PIN };
    for (uint8_t i = 0; i < 4; i++) {
        pinMode(selPins[i], OUTPUT);
        digitalWrite(selPins[i], LOW);
    }

    // ADC data pins
    for (uint8_t m = 0; m < NUM_MUX; m++) {
        pinMode(MUX_PINS[m], INPUT);
    }
    analogReadResolution(12);        // 0–4095
    analogSetAttenuation(ADC_11db);  // 0–3.3 V

    // Human-readable header (all lines start with # so serial_to_csv.py skips them)
    Serial.println("# ESP32 3-MUX Logger");
    Serial.printf("# MUXes       : %d\r\n", NUM_MUX);
    Serial.printf("# Ch / MUX    : %d\r\n", NUM_CH_PER_MUX);
    Serial.printf("# Total ch    : %d\r\n", TOTAL_CHANNELS);
    Serial.printf("# Interval    : %.3f ms  (%.1f Hz target)\r\n",
                  SAMPLE_TIME * 1000.0f, 1.0f / SAMPLE_TIME);
    Serial.printf("# Baud        : %d\r\n", BAUD_RATE);
    Serial.printf("# MUX data    : GPIO%d  GPIO%d  GPIO%d\r\n",
                  MUX_PINS[0], MUX_PINS[1], MUX_PINS[2]);
    Serial.printf("# Sel pins    : S0=GPIO%d S1=GPIO%d S2=GPIO%d S3=GPIO%d\r\n",
                  S0_PIN, S1_PIN, S2_PIN, S3_PIN);

    // Column header consumed by serial_to_csv.py to name CSV columns
    Serial.print("# Columns     : timestamp_us");
    for (uint8_t m = 0; m < NUM_MUX; m++)
        for (uint8_t c = 0; c < NUM_CH_PER_MUX; c++)
            Serial.printf(",m%dc%d", m, c);
    Serial.println();
}

// ── Loop ──────────────────────────────────────────────────────────────────────

void loop() {
    static uint32_t nextUs = 0;

    uint32_t now = micros();
    if ((int32_t)(now - nextUs) < 0) return;
    nextUs += INTERVAL_US;

    // Buffer all readings before printing so output is a single atomic burst
    uint16_t buf[NUM_MUX][NUM_CH_PER_MUX];

    for (uint8_t ch = 0; ch < NUM_CH_PER_MUX; ch++) {
        selectChannel(ch);
        delayMicroseconds(MUX_SETTLE_US);
        for (uint8_t m = 0; m < NUM_MUX; m++) {
            buf[m][ch] = (uint16_t)analogRead(MUX_PINS[m]);
        }
    }

    // Emit CSV row: timestamp first, then MUX0 all channels, MUX1, MUX2
    Serial.print(now);
    for (uint8_t m = 0; m < NUM_MUX; m++) {
        for (uint8_t ch = 0; ch < NUM_CH_PER_MUX; ch++) {
            Serial.print(',');
            Serial.print(buf[m][ch]);
        }
    }
    Serial.print("\r\n");
}
