#include <inttypes.h>
#include <stdio.h>
#include <stdint.h>
#include "pico/stdlib.h"
#include "hardware/adc.h"
#include "hardware/gpio.h"
#include "pico/stdio_usb.h"
#include "tusb.h"            /* Direct TinyUSB CDC API — bypasses slow newlib stdio */

/* ── Configuration ───────────────────────────────────────────────────────── */

#define NUM_CH_PER_MUX   12
#define NUM_MUX          3
#define TOTAL_CHANNELS   (NUM_CH_PER_MUX * NUM_MUX)

/*
 * Target scan interval in microseconds.
 * The TinyUSB direct-write path costs ~10 µs vs ~150 µs for 38× printf,
 * so 700 µs should yield ~1400 Hz.  Lower to push further.
 */
#define SCAN_INTERVAL_US  700

/*
 * How many scans to accumulate before flushing to USB.
 * TinyUSB sends data when the USB host polls (~every 1 ms on Full Speed).
 * Batching avoids one flush-stall per scan and keeps the loop tight.
 * 4 scans × ~190 bytes = ~760 bytes per flush — fits in one USB transfer.
 */
#define FLUSH_EVERY_N_SCANS  4

/* ── Pin definitions ─────────────────────────────────────────────────────── */

#define S0_PIN  2
#define S1_PIN  3
#define S2_PIN  4
#define S3_PIN  5

#define MUX0_SIG_PIN  26   /* ADC0 */
#define MUX1_SIG_PIN  27   /* ADC1 */
#define MUX2_SIG_PIN  28   /* ADC2 */

#define MUX_SETTLE_US  1   /* CD74HC4067 propagation ~115 ns; 1 µs is safe */

/* ── Output buffer ───────────────────────────────────────────────────────── */

/*
 * WHY DIRECT TinyUSB WRITES?
 *
 * fwrite(buf, 1, N, stdout) on the Pico SDK does NOT copy N bytes in one call.
 * It routes through newlib stdio → stdio_put_string → tud_cdc_write one byte
 * at a time.  For a 190-byte line that is 190 individual function calls into
 * TinyUSB, which is slower than the original 38 × printf.
 *
 * tud_cdc_write(buf, N) copies N bytes directly into TinyUSB's TX ring buffer
 * in a single call (~1–2 µs regardless of N), giving us the batching benefit
 * we actually wanted.  tud_cdc_write_flush() is called every FLUSH_EVERY_N_SCANS
 * to push accumulated data to the host without stalling every scan.
 */
#define LINE_BUF_SIZE  256

/* ── Fast integer → ASCII (avoids printf format-string parsing) ──────────── */

static inline int write_u32(char *buf, int pos, uint32_t v) {
    if (v == 0) { buf[pos++] = '0'; return pos; }
    char tmp[10]; int len = 0;
    while (v) { tmp[len++] = '0' + (v % 10); v /= 10; }
    for (int i = len - 1; i >= 0; i--) buf[pos++] = tmp[i];
    return pos;
}

/*
 * For the 64-bit timestamp we split into two 32-bit halves to avoid
 * slow software 64-bit division on the Cortex-M0+ (no hardware 64-bit divider).
 * High part = µs / 1 000 000 (seconds elapsed), low part = µs % 1 000 000.
 * Reconstructed by the Python script as a plain integer — identical output.
 */
static inline int write_u64_fast(char *buf, int pos, uint64_t v) {
    /* Split at 10^9 to keep both halves in 32-bit range */
    uint32_t hi = (uint32_t)(v / 1000000000ULL);
    uint32_t lo = (uint32_t)(v % 1000000000ULL);
    if (hi > 0) {
        pos = write_u32(buf, pos, hi);
        /* Zero-pad lower 9 digits */
        char tmp[9]; int i;
        for (i = 8; i >= 0; i--) { tmp[i] = '0' + (lo % 10); lo /= 10; }
        for (i = 0; i < 9; i++) buf[pos++] = tmp[i];
    } else {
        pos = write_u32(buf, pos, lo);
    }
    return pos;
}

/* ── Channel selector ────────────────────────────────────────────────────── */

static inline void selectChannel(uint8_t ch) {
    gpio_put(S0_PIN, (ch >> 0) & 1);
    gpio_put(S1_PIN, (ch >> 1) & 1);
    gpio_put(S2_PIN, (ch >> 2) & 1);
    gpio_put(S3_PIN, (ch >> 3) & 1);
}

/* ── Main ────────────────────────────────────────────────────────────────── */

int main() {
    stdio_usb_init();
    sleep_ms(2000);

    /* Selector pins */
    const uint sel_pins[] = { S0_PIN, S1_PIN, S2_PIN, S3_PIN };
    for (int i = 0; i < 4; i++) {
        gpio_init(sel_pins[i]);
        gpio_set_dir(sel_pins[i], GPIO_OUT);
        gpio_put(sel_pins[i], 0);
    }

    /* ADC */
    adc_init();
    adc_gpio_init(MUX0_SIG_PIN);
    adc_gpio_init(MUX1_SIG_PIN);
    adc_gpio_init(MUX2_SIG_PIN);

    /* Header — printf is fine here, only runs once */
    printf("# Pico RP2040 3-MUX Logger (direct TinyUSB writes)\n");
    printf("# MUXes: %d | Ch/MUX: %d | Total: %d\n",
           NUM_MUX, NUM_CH_PER_MUX, TOTAL_CHANNELS);
    printf("# Interval: %.3f ms (%.1f Hz target)\n",
           SCAN_INTERVAL_US / 1000.0, 1000000.0 / SCAN_INTERVAL_US);
    printf("# MUX pins: GPIO%d GPIO%d GPIO%d\n",
           MUX0_SIG_PIN, MUX1_SIG_PIN, MUX2_SIG_PIN);
    printf("# Sel pins: S0=GPIO%d S1=GPIO%d S2=GPIO%d S3=GPIO%d\n",
           S0_PIN, S1_PIN, S2_PIN, S3_PIN);
    printf("# Columns : timestamp_us,");
    for (int m = 0; m < NUM_MUX; m++)
        for (int c = 0; c < NUM_CH_PER_MUX; c++)
            printf("m%dc%d%s", m, c,
                   (m == NUM_MUX-1 && c == NUM_CH_PER_MUX-1) ? "" : ",");
    printf("\n");
    fflush(stdout);

    /* Scan loop */
    static char  line[LINE_BUF_SIZE];
    uint16_t     buf[NUM_MUX][NUM_CH_PER_MUX];
    uint64_t     next_scan_us = time_us_64() + SCAN_INTERVAL_US;
    int          flush_counter = 0;

    while (1) {
        uint64_t ts = time_us_64();

        /* ── Sample ──────────────────────────────────────────────────────── */
        for (uint8_t ch = 0; ch < NUM_CH_PER_MUX; ch++) {
            selectChannel(ch);
            sleep_us(MUX_SETTLE_US);
            adc_select_input(0); buf[0][ch] = adc_read();
            adc_select_input(1); buf[1][ch] = adc_read();
            adc_select_input(2); buf[2][ch] = adc_read();
        }

        /* ── Build line ──────────────────────────────────────────────────── */
        int pos = 0;
        pos = write_u64_fast(line, pos, ts);
        for (int m = 0; m < NUM_MUX; m++) {
            for (int c = 0; c < NUM_CH_PER_MUX; c++) {
                line[pos++] = ',';
                pos = write_u32(line, pos, buf[m][c]);
            }
        }
        line[pos++] = '\n';

        /* ── Non-blocking write to TinyUSB TX ring buffer ───────────────── */
        /*
         * tud_cdc_write_available() returns free bytes in the TX ring.
         * If there is not enough space, the host (Python) is reading too slowly
         * and has caused USB flow control to back up.  In that case we DROP
         * this scan and keep the timing loop running at full speed.
         * This prevents tud_cdc_write_flush() from blocking and dragging down
         * the scan rate — the rate stays stable and only data is lost, not time.
         */
        if (tud_cdc_write_available() >= (uint32_t)pos) {
            tud_cdc_write(line, pos);
            if (++flush_counter >= FLUSH_EVERY_N_SCANS) {
                tud_cdc_write_flush();
                flush_counter = 0;
            }
        } else {
            flush_counter = 0;   /* Reset so we flush promptly when space returns */
        }

        /* ── Maintain target scan rate ───────────────────────────────────── */
        next_scan_us += SCAN_INTERVAL_US;
        while (time_us_64() < next_scan_us) {
            tight_loop_contents();
        }
    }

    return 0;
}
