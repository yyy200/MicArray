#include <inttypes.h>
#include <stdio.h>
#include <stdint.h>
#include "pico/stdlib.h"
#include "hardware/adc.h"
#include "hardware/gpio.h"
#include "hardware/pwm.h"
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

/* ── Speaker configuration ──────────────────────────────────────────────── */

/*
 * Speaker output frequency in Hz.
 * The hardware PWM generates a 50% duty-cycle square wave at this frequency.
 * Change this #define to set a different tone.
 *
 * Future: this could be made runtime-configurable via USB command or a
 * potentiometer on an ADC input.
 *
 * Valid range: ~8 Hz to ~62.5 MHz (practical speaker range: 20–20000 Hz).
 */
#define SPEAKER_FREQ_HZ   440

/*
 * GPIO pin connected to the speaker/piezo.
 * Must be a PWM-capable pin (all GPIO 0–29 on RP2040 support PWM).
 * GPIO 15 → PWM slice 7, channel B.
 */
#define SPEAKER_PIN  15

/* Set to 0 to start with speaker off, 1 to start with speaker on */
#define SPEAKER_START_ON  1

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

#define LINE_BUF_SIZE  256

/* ── Fast integer → ASCII (avoids printf format-string parsing) ──────────── */

static inline int write_u32(char *buf, int pos, uint32_t v) {
    if (v == 0) { buf[pos++] = '0'; return pos; }
    char tmp[10]; int len = 0;
    while (v) { tmp[len++] = '0' + (v % 10); v /= 10; }
    for (int i = len - 1; i >= 0; i--) buf[pos++] = tmp[i];
    return pos;
}

static inline int write_u64_fast(char *buf, int pos, uint64_t v) {
    uint32_t hi = (uint32_t)(v / 1000000000ULL);
    uint32_t lo = (uint32_t)(v % 1000000000ULL);
    if (hi > 0) {
        pos = write_u32(buf, pos, hi);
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

/* ── Speaker PWM control ────────────────────────────────────────────────── */

/*
 * The RP2040 system clock is 125 MHz.  PWM frequency is:
 *
 *   f_pwm = f_sys / (divider × (wrap + 1))
 *
 * We choose divider and wrap to hit the target frequency as closely as
 * possible while keeping wrap large (for good duty-cycle resolution)
 * and divider within the 1–255 integer range.
 *
 * Strategy:
 *   1. Compute total_cycles = 125 000 000 / target_freq
 *   2. Pick the smallest integer divider that keeps wrap ≤ 65535
 *   3. wrap = (total_cycles / divider) − 1
 *   4. Set duty to wrap/2 for 50% square wave
 */

static uint   speaker_slice;
static uint   speaker_channel;
static uint16_t speaker_wrap;

static void speaker_init(uint32_t freq_hz) {
    gpio_set_function(SPEAKER_PIN, GPIO_FUNC_PWM);

    speaker_slice   = pwm_gpio_to_slice_num(SPEAKER_PIN);
    speaker_channel = pwm_gpio_to_channel(SPEAKER_PIN);

    /* Compute divider and wrap */
    uint32_t sys_clk = 125000000;  /* 125 MHz default */
    uint32_t total_cycles = sys_clk / freq_hz;

    /* Find smallest integer divider that keeps wrap ≤ 65535 */
    uint16_t divider = 1;
    while (total_cycles / divider > 65536 && divider < 255) {
        divider++;
    }

    speaker_wrap = (uint16_t)((total_cycles / divider) - 1);

    pwm_config cfg = pwm_get_default_config();
    pwm_config_set_clkdiv_int(&cfg, divider);
    pwm_config_set_wrap(&cfg, speaker_wrap);
    pwm_init(speaker_slice, &cfg, false);  /* Don't start yet */

    /* 50% duty cycle */
    pwm_set_chan_level(speaker_slice, speaker_channel, speaker_wrap / 2);
}

static inline void speaker_on(void) {
    pwm_set_enabled(speaker_slice, true);
}

static inline void speaker_off(void) {
    pwm_set_enabled(speaker_slice, false);
    /* Drive pin low when off so speaker doesn't hold DC bias */
    gpio_set_function(SPEAKER_PIN, GPIO_FUNC_SIO);
    gpio_set_dir(SPEAKER_PIN, GPIO_OUT);
    gpio_put(SPEAKER_PIN, 0);
    /* Re-assign to PWM so next speaker_on() works immediately */
    gpio_set_function(SPEAKER_PIN, GPIO_FUNC_PWM);
}

/*
 * Change frequency at runtime.  Can be called from a USB command handler
 * or from a potentiometer read in the main loop later.
 */
static void speaker_set_freq(uint32_t freq_hz) {
    /* Temporarily disable while reconfiguring */
    bool was_running = pwm_hw->slice[speaker_slice].csr & 1;  /* EN bit */
    pwm_set_enabled(speaker_slice, false);

    uint32_t sys_clk = 125000000;
    uint32_t total_cycles = sys_clk / freq_hz;

    uint16_t divider = 1;
    while (total_cycles / divider > 65536 && divider < 255) {
        divider++;
    }

    speaker_wrap = (uint16_t)((total_cycles / divider) - 1);

    pwm_set_clkdiv_int_frac(speaker_slice, divider, 0);
    pwm_set_wrap(speaker_slice, speaker_wrap);
    pwm_set_chan_level(speaker_slice, speaker_channel, speaker_wrap / 2);

    if (was_running) {
        pwm_set_enabled(speaker_slice, true);
    }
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

    /* Speaker — hardware PWM on GPIO 15 */
    speaker_init(SPEAKER_FREQ_HZ);
    if (SPEAKER_START_ON) {
        speaker_on();
    }

    /* Header — printf is fine here, only runs once */
    printf("# Pico RP2040 3-MUX Logger + Speaker (direct TinyUSB writes)\n");
    printf("# MUXes: %d | Ch/MUX: %d | Total: %d\n",
           NUM_MUX, NUM_CH_PER_MUX, TOTAL_CHANNELS);
    printf("# Interval: %.3f ms (%.1f Hz target)\n",
           SCAN_INTERVAL_US / 1000.0, 1000000.0 / SCAN_INTERVAL_US);
    printf("# MUX pins: GPIO%d GPIO%d GPIO%d\n",
           MUX0_SIG_PIN, MUX1_SIG_PIN, MUX2_SIG_PIN);
    printf("# Sel pins: S0=GPIO%d S1=GPIO%d S2=GPIO%d S3=GPIO%d\n",
           S0_PIN, S1_PIN, S2_PIN, S3_PIN);
    printf("# Speaker: GPIO%d @ %d Hz (PWM slice %d, ch %d, wrap %d)\n",
           SPEAKER_PIN, SPEAKER_FREQ_HZ, speaker_slice, speaker_channel, speaker_wrap);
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
        if (tud_cdc_write_available() >= (uint32_t)pos) {
            tud_cdc_write(line, pos);
            if (++flush_counter >= FLUSH_EVERY_N_SCANS) {
                tud_cdc_write_flush();
                flush_counter = 0;
            }
        } else {
            flush_counter = 0;
        }

        /* ── Maintain target scan rate ───────────────────────────────────── */
        next_scan_us += SCAN_INTERVAL_US;
        while (time_us_64() < next_scan_us) {
            tight_loop_contents();
        }
    }

    return 0;
}
