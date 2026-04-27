/**
 * mux_logger.ino
 * ESP32 – Analog Multiplexer Data Logger
 *
 * Scans NUM_CHANNELS channels on a 16-channel analog MUX (e.g. CD74HC4067)
 * and streams every full scan as a CSV line over Serial.
 *
 * Wiring
 * ──────────────────────────────────────────────────────
 *   MUX SIG/OUT  →  GPIO 33  (ADC1_CH5)
 *   S0           →  GPIO 12
 *   S1           →  GPIO  4
 *   S2           →  GPIO  2   ⚠ boot-mode pin on some boards
 *   S3           →  GPIO 14
 *
 * Baud rate: 921600
 *   Each scan line ≈ 10 + NUM_CHANNELS×5 bytes.
 *   At NUM_CHANNELS=16 and 1 kHz → ~90 000 B/s, well within 921600 bps (~92 KB/s).
 *
 * Output format (CSV, one line per full scan):
 *   timestamp_us,ch0,ch1,...,chN-1
 * ──────────────────────────────────────────────────────
 */

#include <Arduino.h>

// ── User-configurable parameters ─────────────────────────────────────────────

/** Number of MUX channels to scan each cycle (1–16). */
#define NUM_CHANNELS  12

/**
 * Time between full scans in seconds.
 * 0.001 = 1 kHz scan rate (1 scan of all NUM_CHANNELS channels every 1 ms).
 */
#define SAMPLE_TIME   0.001f

// ── Pin definitions ───────────────────────────────────────────────────────────

#define DATA_PIN  33   // ADC input — MUX SIG/OUT

#define S0_PIN    12   // MUX address bit 0 (LSB)
#define S1_PIN     4   // MUX address bit 1
#define S2_PIN     2   // MUX address bit 2  ⚠ see wiring note above
#define S3_PIN    14   // MUX address bit 3 (MSB)

// ── Serial configuration ──────────────────────────────────────────────────────

/**
 * 921600 baud ≈ 92 KB/s.
 * Calculated to handle NUM_CHANNELS=16 at 1 kHz with CSV overhead.
 * Increase (e.g. 2000000) if you raise NUM_CHANNELS or SAMPLE_TIME beyond this.
 */
#define BAUD_RATE  921600

// ── MUX settling time ─────────────────────────────────────────────────────────

/**
 * Microseconds to wait after asserting new selector pins before reading ADC.
 * CD74HC4067 typical propagation: ~115 ns. 5 µs is conservative and safe.
 * Lower to 1 µs if timing is critical and your MUX spec allows it.
 */
#define MUX_SETTLE_US  5

// ── Internal constants ────────────────────────────────────────────────────────

static const uint8_t  SEL_PINS[4]  = { S0_PIN, S1_PIN, S2_PIN, S3_PIN };
static const uint32_t INTERVAL_US  = (uint32_t)(SAMPLE_TIME * 1e6f);

// ── Helpers ───────────────────────────────────────────────────────────────────

/**
 * Drives S0–S3 to select the given MUX channel (0–15).
 * Channel `ch` is encoded as a 4-bit binary number on the selector lines.
 */
static inline void selectChannel(uint8_t ch) {
  digitalWrite(S0_PIN, (ch >> 0) & 1);
  digitalWrite(S1_PIN, (ch >> 1) & 1);
  digitalWrite(S2_PIN, (ch >> 2) & 1);
  digitalWrite(S3_PIN, (ch >> 3) & 1);
}

// ── Arduino entry points ──────────────────────────────────────────────────────

void setup() {
  Serial.begin(BAUD_RATE);

  // --- Selector pins ---
  for (uint8_t i = 0; i < 4; i++) {
    pinMode(SEL_PINS[i], OUTPUT);
    digitalWrite(SEL_PINS[i], LOW);
  }

  // --- ADC pin ---
  pinMode(DATA_PIN, INPUT);
  analogReadResolution(12);          // 12-bit: values 0–4095
  analogSetAttenuation(ADC_11db);    // Full-scale ≈ 3.3 V (0–3.3 V range)

  // --- Human-readable header ---
  Serial.println("# ESP32 MUX Logger");
  Serial.printf("# Channels : %d\r\n", NUM_CHANNELS);
  Serial.printf("# Interval : %.3f ms  (%.1f Hz)\r\n",
                SAMPLE_TIME * 1000.0f, 1.0f / SAMPLE_TIME);
  Serial.printf("# Baud     : %d\r\n", BAUD_RATE);
  Serial.printf("# ADC      : GPIO%d  12-bit  0-3.3V\r\n", DATA_PIN);
  Serial.print(  "# Columns  : timestamp_us");
  for (uint8_t i = 0; i < NUM_CHANNELS; i++) {
    Serial.printf(",ch%d", i);
  }
  Serial.println();
}

void loop() {
  static uint32_t nextUs = 0;

  uint32_t now = micros();

  // Non-blocking wait: cast to int32_t handles micros() rollover gracefully.
  if ((int32_t)(now - nextUs) < 0) return;

  nextUs += INTERVAL_US;

  // --- Timestamp (start of scan) ---
  Serial.print(now);

  // --- Sample each channel and append to line ---
  for (uint8_t ch = 0; ch < NUM_CHANNELS; ch++) {
    selectChannel(ch);
    delayMicroseconds(MUX_SETTLE_US);   // Let MUX output settle
    Serial.print(',');
    Serial.print(analogRead(DATA_PIN));
  }

  Serial.print("\r\n");
}
