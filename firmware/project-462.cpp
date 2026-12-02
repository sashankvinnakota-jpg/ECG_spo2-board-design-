/*
 * project-462.cpp  -  BME462 ECG board (+ optional BCG) data logger, Raspberry Pi Pico 2 (Pico SDK)
 *
 * Board: "BME462 ECG Rev1" (University of Wisconsin-Madison, KiCad schematic 2026-10-11)
 *   FINAL_ECG (level shifter U6B output)  -> GP26 / ADC0, pin 31
 *   BCG front end output (your own board) -> GP27 / ADC1, pin 32   (optional, see BCG_ENABLED)
 *   DAC module on header J1 (I2C0)        -> GP20 SDA (pin 26), GP21 SCL (pin 27)
 *   MCP4132 digital rheostat (SPI1)       -> NOT USED: a fixed Rg resistor sets the INA gain.
 *                                            GP13 (its chip select) is held high so it stays idle.
 *
 * ECG gain chain (from the schematic, for reference / the status line):
 *   LT1920 INA:   G1 = 1 + 49.4k / Rg            (Rg = 1.8k  -> 28.4)
 *   Band-pass U6A: G2 = -R3/R7 = -3M/15k = -200  (0.48 Hz - 530 Hz)
 *   Level shift U6B: FINAL_ECG = 0.255 * (3.3 V - ECG_BP)  -> centred ~0.84 V, gain -0.255
 *   Total: ~ G1 * 51 V/V at FINAL_ECG
 *
 * USB serial output, one line per sample at FS_HZ (same format the PC scripts use):
 *      n,bcg,ecg,lo
 *   n   : sample index (time = n / FS_HZ s, crystal-accurate)
 *   bcg : GP27, sum of OVERSAMPLE 12-bit readings -> 0..65520  (volts = value * 3.3 / 65535)
 *   ecg : GP26, same scale
 *   lo  : flags: bit0 = ECG at its saturation limit this sample (helps spot clipping)
 * Lines starting with '#' are status/info (ignored by logger.py / analyze.py).
 *
 * DAC: outputs the ECG after a live 0.5-40 Hz band-pass + 60 Hz notch, centred at mid-scale,
 *      so you can look at a clean ECG on an oscilloscope at the J1 OUT pin / J3 pin 7.
 *
 * PWM analog outputs (BCG filtered live on the Pico, no extra chips needed):
 *   GP14 (pin 19)  HEARTBEAT band  = BCG 1-10 Hz,    out = 1.65 V + hb_gain * band   (default x8)
 *   GP15 (pin 20)  BREATHING band  = BCG 0.1-0.7 Hz, out = 1.65 V + br_gain * band   (default x3)
 *   GP12 (pin 16)  ECG             = ECG 0.5-40 Hz,   out = 1.65 V + ecg_gain * ecg   (default x2)
 *   All have the 60 Hz notch first. PWM is 12-bit at ~36.6 kHz: put an RC low-pass on each pin
 *   (10k series + 100 nF to GND, fc ~160 Hz; two of these in a row for a cleaner trace) and
 *   measure across the capacitor. 1.65 V = zero. Output impedance is 10k: scope/ADC only, buffer it
 *   with an op-amp follower to drive anything else.
 *
 * Serial commands (type in the VS Code Serial Monitor, then Enter):
 *   ?        print status (gain, DAC, PWM gains, sample counts)
 *   s <x>    DAC scale: DAC volts = 1.65 V + x * (filtered ECG volts)   (default 2.0)
 *   h <x>    heartbeat PWM gain (default 8)
 *   b <x>    breathing PWM gain (default 3)
 *   e <x>    ECG PWM gain (default 2; a negative value flips the ECG upside down)
 *   r <ohm>  tell the firmware your Rg value so the printed gain is right (default 1800)
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <inttypes.h>
#include "pico/stdlib.h"
#include "pico/stdio_usb.h"
#include "hardware/adc.h"
#include "hardware/irq.h"
#include "hardware/gpio.h"
#include "hardware/sync.h"
#include "hardware/i2c.h"
#include "hardware/pwm.h"

/* ------------------------------ configuration ------------------------------ */
#define FS_HZ        250u
#define OVERSAMPLE   16u
#define N_CH         2u
#define ADC_RATE_HZ  (FS_HZ * OVERSAMPLE * N_CH)   /* 8000 conversions/s */

#define ECG_GPIO     26u    /* ADC0, pin 31 - FINAL_ECG */
#define BCG_GPIO     27u    /* ADC1, pin 32 - BCG_FINAL */
#define ECG_ADC_CH   0u
#define BCG_ADC_CH   1u
#define BCG_ENABLED  1      /* set 0 if nothing is wired to GP27 */

#define POT_CS_GPIO  13u    /* MCP4132 nCS - held high (pot unused) */

#define DAC_I2C      i2c0
#define DAC_SDA      20u
#define DAC_SCL      21u
#define DAC_BAUD     400000u

#define HB_PWM_GPIO  14u    /* pin 19: heartbeat band out  (PWM slice 7 A) */
#define BR_PWM_GPIO  15u    /* pin 20: breathing band out  (PWM slice 7 B) */
#define PWM_TOP      4095u  /* 12-bit -> 150 MHz / 4096 = 36.6 kHz */
#define ECG_PWM_GPIO 12u    /* pin 16: filtered ECG out    (PWM slice 6 A) */
#define HB_GAIN_DEFAULT  8.0
#define ECG_GAIN_DEFAULT 2.0
#define BR_GAIN_DEFAULT  3.0

#define RG_DEFAULT_OHMS   1800.0f
#define RB_SIZE      1024u
/* --------------------------------------------------------------------------- */

typedef struct { uint32_t n; uint16_t bcg, ecg; } sample_t;

static sample_t rb[RB_SIZE];
static volatile uint32_t rb_head = 0, rb_tail = 0;
static volatile uint32_t overflow_count = 0, adc_error_count = 0;

static uint32_t acc_ecg = 0, acc_bcg = 0, n_acc = 0, sample_n = 0, slot = 0;

static void adc_fifo_irq_handler(void) {
    while (!adc_fifo_is_empty()) {
        uint16_t v = adc_fifo_get();
        if (v & 0x8000u) adc_error_count++;
        v &= 0x0FFFu;
#if BCG_ENABLED
        if (slot == 0) acc_ecg += v; else acc_bcg += v;
        slot ^= 1u;
        if (slot != 0) continue;
#else
        acc_ecg += v;
#endif
        if (++n_acc < OVERSAMPLE) continue;

        uint32_t head = rb_head;
        if (head - rb_tail < RB_SIZE) {
            sample_t *s = &rb[head & (RB_SIZE - 1u)];
            s->n = sample_n; s->ecg = (uint16_t)acc_ecg; s->bcg = (uint16_t)acc_bcg;
            __dmb();
            rb_head = head + 1u;
        } else {
            overflow_count++;
        }
        sample_n++;
        acc_ecg = acc_bcg = n_acc = 0;
    }
}

static void adc_start(void) {
    adc_init();
    adc_gpio_init(ECG_GPIO);
#if BCG_ENABLED
    adc_gpio_init(BCG_GPIO);
    adc_select_input(ECG_ADC_CH);
    adc_set_round_robin((1u << ECG_ADC_CH) | (1u << BCG_ADC_CH));
    adc_set_clkdiv(48000000.0f / (float)ADC_RATE_HZ - 1.0f);
#else
    adc_select_input(ECG_ADC_CH);
    adc_set_round_robin(0);
    adc_set_clkdiv(48000000.0f / (float)(FS_HZ * OVERSAMPLE) - 1.0f);
#endif
    adc_fifo_setup(true, false, 1, true, false);
    irq_set_exclusive_handler(ADC_IRQ_FIFO, adc_fifo_irq_handler);
    adc_irq_set_enabled(true);
    irq_set_enabled(ADC_IRQ_FIFO, true);
    adc_fifo_drain();
    adc_run(true);
}

/* ------------------------- biquad filters (for the DAC) ------------------------- */
typedef struct { float b0, b1, b2, a1, a2, z1, z2; } biquad_t;

static float bq_run(biquad_t *f, float x) {             /* transposed direct form II */
    float y = f->b0 * x + f->z1;
    f->z1 = f->b1 * x - f->a1 * y + f->z2;
    f->z2 = f->b2 * x - f->a2 * y;
    return y;
}

static void bq_design(biquad_t *f, char type, float f0, float q) {   /* RBJ cookbook */
    float w = 2.0f * (float)M_PI * f0 / (float)FS_HZ, c = cosf(w), al = sinf(w) / (2.0f * q);
    float b0, b1, b2, a0 = 1.0f + al, a1 = -2.0f * c, a2 = 1.0f - al;
    if (type == 'h')      { b0 = (1 + c) / 2; b1 = -(1 + c); b2 = (1 + c) / 2; }
    else if (type == 'l') { b0 = (1 - c) / 2; b1 = 1 - c;    b2 = (1 - c) / 2; }
    else                  { b0 = 1;           b1 = -2 * c;   b2 = 1; }         /* notch */
    f->b0 = b0 / a0; f->b1 = b1 / a0; f->b2 = b2 / a0; f->a1 = a1 / a0; f->a2 = a2 / a0;
    f->z1 = f->z2 = 0.0f;
}

static biquad_t f_hp, f_lp, f_notch;

/* double-precision biquads for the BCG bands: the 0.1 Hz corner at 250 Hz needs more than float */
typedef struct { double b0, b1, b2, a1, a2, z1, z2; } dbiquad_t;

static double dbq_run(dbiquad_t *f, double x) {
    double y = f->b0 * x + f->z1;
    f->z1 = f->b1 * x - f->a1 * y + f->z2;
    f->z2 = f->b2 * x - f->a2 * y;
    return y;
}

static void dbq_design(dbiquad_t *f, char type, double f0, double q) {   /* RBJ cookbook */
    double w = 2.0 * M_PI * f0 / (double)FS_HZ, c = cos(w), al = sin(w) / (2.0 * q);
    double b0, b1, b2, a0 = 1.0 + al, a1 = -2.0 * c, a2 = 1.0 - al;
    if (type == 'h')      { b0 = (1 + c) / 2; b1 = -(1 + c); b2 = (1 + c) / 2; }
    else if (type == 'l') { b0 = (1 - c) / 2; b1 = 1 - c;    b2 = (1 - c) / 2; }
    else                  { b0 = 1;           b1 = -2 * c;   b2 = 1; }
    f->b0 = b0 / a0; f->b1 = b1 / a0; f->b2 = b2 / a0; f->a1 = a1 / a0; f->a2 = a2 / a0;
    f->z1 = f->z2 = 0.0;
}

static dbiquad_t g_notch, hb_hp, hb_lp, br_hp, br_lp;

/* ------------------------- PWM analog outputs (GP14 / GP15) ------------------------- */
static double hb_gain = HB_GAIN_DEFAULT, br_gain = BR_GAIN_DEFAULT, ecg_gain = ECG_GAIN_DEFAULT;
static double bcg_offset = -1.0;          /* first sample, removed so the filters start near 0 */

static void pwm_outputs_init(void) {
    gpio_set_function(HB_PWM_GPIO, GPIO_FUNC_PWM);
    gpio_set_function(BR_PWM_GPIO, GPIO_FUNC_PWM);
    gpio_set_function(ECG_PWM_GPIO, GPIO_FUNC_PWM);
    uint slice = pwm_gpio_to_slice_num(HB_PWM_GPIO);           /* GP14 and GP15 share slice 7 */
    pwm_config cfg = pwm_get_default_config();
    pwm_config_set_clkdiv(&cfg, 1.0f);
    pwm_config_set_wrap(&cfg, PWM_TOP);
    pwm_init(slice, &cfg, true);
    pwm_config cfg_e = pwm_get_default_config();                /* GP12 = slice 6 */
    pwm_config_set_clkdiv(&cfg_e, 1.0f);
    pwm_config_set_wrap(&cfg_e, PWM_TOP);
    pwm_init(pwm_gpio_to_slice_num(ECG_PWM_GPIO), &cfg_e, true);
    pwm_set_gpio_level(ECG_PWM_GPIO, (PWM_TOP + 1u) / 2u);
    pwm_set_gpio_level(HB_PWM_GPIO, (PWM_TOP + 1u) / 2u);      /* start at 1.65 V */
    pwm_set_gpio_level(BR_PWM_GPIO, (PWM_TOP + 1u) / 2u);
    dbq_design(&g_notch, 'n', 60.0, 30.0);
    dbq_design(&hb_hp, 'h', 1.0, 0.7071);
    dbq_design(&hb_lp, 'l', 10.0, 0.7071);
    dbq_design(&br_hp, 'h', 0.1, 0.7071);
    dbq_design(&br_lp, 'l', 0.7, 0.7071);
}

static uint16_t volts_to_level(double v) {
    if (v < 0.0) v = 0.0;
    if (v > 3.3) v = 3.3;
    return (uint16_t)(v * ((double)PWM_TOP / 3.3) + 0.5);
}

static void pwm_outputs_update(double v_bcg) {
    if (bcg_offset < 0.0) bcg_offset = v_bcg;
    double x  = dbq_run(&g_notch, v_bcg - bcg_offset);
    double hb = dbq_run(&hb_lp, dbq_run(&hb_hp, x));
    double br = dbq_run(&br_lp, dbq_run(&br_hp, x));
    pwm_set_gpio_level(HB_PWM_GPIO, volts_to_level(1.65 + hb_gain * hb));
    pwm_set_gpio_level(BR_PWM_GPIO, volts_to_level(1.65 + br_gain * br));
}

static void pwm_ecg_update(double ecg_filtered) {
    pwm_set_gpio_level(ECG_PWM_GPIO, volts_to_level(1.65 + ecg_gain * ecg_filtered));
}

/* ------------------------------- DAC (MCP4725) ------------------------------- */
static int dac_addr = -1;
static float dac_scale = 2.0f;

static void dac_find(void) {
    i2c_init(DAC_I2C, DAC_BAUD);
    gpio_set_function(DAC_SDA, GPIO_FUNC_I2C);
    gpio_set_function(DAC_SCL, GPIO_FUNC_I2C);
    gpio_pull_up(DAC_SDA); gpio_pull_up(DAC_SCL);
    for (int a = 0x60; a <= 0x67 && dac_addr < 0; a++) {
        uint8_t dummy;
        if (i2c_read_timeout_us(DAC_I2C, (uint8_t)a, &dummy, 1, false, 2000) == 1) dac_addr = a;
    }
}

static void dac_write(uint16_t code) {                 /* MCP4725 fast-write, 12 bit */
    if (dac_addr < 0) return;
    uint8_t buf[2] = { (uint8_t)((code >> 8) & 0x0F), (uint8_t)(code & 0xFF) };
    if (i2c_write_timeout_us(DAC_I2C, (uint8_t)dac_addr, buf, 2, false, 1000) < 0) dac_addr = -1;
}

/* --------------------------------- status ---------------------------------- */
static float rg_ohms = RG_DEFAULT_OHMS;
static uint32_t sat_count = 0;

static void print_status(void) {
    float g_ina = 1.0f + 49400.0f / rg_ohms;
    printf("# BME462 ECG logger fs=%u oversample=%u scale=0-65520 bcg=%s\n",
           FS_HZ, OVERSAMPLE, BCG_ENABLED ? "GP27" : "off");
    printf("# Rg=%.0f ohm -> INA gain %.1f, total ECG gain ~%.0f V/V at FINAL_ECG\n",
           rg_ohms, g_ina, g_ina * 200.0f * 0.255f);
    if (dac_addr >= 0) printf("# DAC found at I2C 0x%02X, scale %.2f (filtered ECG 0.5-40 Hz + 60 Hz notch)\n", dac_addr, dac_scale);
    else               printf("# DAC not found on I2C0 (GP20/GP21) - analog output off\n");
    printf("# PWM out: GP14 heartbeat 1-10 Hz x%.1f, GP15 breathing 0.1-0.7 Hz x%.1f, GP12 ECG 0.5-40 Hz x%.1f (1.65 V = zero; add RC 10k/100nF)\n",
           hb_gain, br_gain, ecg_gain);
    printf("# samples=%" PRIu32 " overflow=%" PRIu32 " adc_err=%" PRIu32 " ecg_saturated_samples=%" PRIu32 "\n",
           sample_n, overflow_count, adc_error_count, sat_count);
}

static void handle_command(char *line) {
    char *arg = line + 1;
    while (*arg == ' ') arg++;
    switch (line[0]) {
        case '?': print_status(); break;
        case 's': dac_scale = strtof(arg, NULL); printf("# DAC scale = %.2f\n", dac_scale); break;
        case 'h': hb_gain = strtod(arg, NULL); printf("# heartbeat PWM gain = %.1f\n", hb_gain); break;
        case 'e': ecg_gain = strtod(arg, NULL); printf("# ECG PWM gain = %.1f\n", ecg_gain); break;
        case 'b': br_gain = strtod(arg, NULL); printf("# breathing PWM gain = %.1f\n", br_gain); break;
        case 'r': { float r = strtof(arg, NULL); if (r > 10.0f) rg_ohms = r; print_status(); break; }
        default:  printf("# commands: ?   s <dac scale>   h <heartbeat gain>   b <breathing gain>   e <ecg gain>   r <Rg ohms>\n");
    }
}

int main(void) {
    stdio_init_all();

    gpio_init(POT_CS_GPIO); gpio_set_dir(POT_CS_GPIO, GPIO_OUT); gpio_put(POT_CS_GPIO, 1);

#ifdef PICO_DEFAULT_LED_PIN
    gpio_init(PICO_DEFAULT_LED_PIN); gpio_set_dir(PICO_DEFAULT_LED_PIN, GPIO_OUT);
#endif

    bq_design(&f_hp, 'h', 0.5f, 0.7071f);
    bq_design(&f_lp, 'l', 40.0f, 0.7071f);
    bq_design(&f_notch, 'n', 60.0f, 30.0f);
    dac_find();
    pwm_outputs_init();
    adc_start();

    bool was_connected = false;
    uint32_t reported_overflow = 0;
    char line[48]; int len = 0;

    while (true) {
        bool connected = stdio_usb_connected();
        if (connected && !was_connected) { print_status(); printf("n,bcg,ecg,lo\n"); }
        was_connected = connected;

        /* serial commands */
        int ch;
        while ((ch = getchar_timeout_us(0)) != PICO_ERROR_TIMEOUT) {
            if (ch == '\r' || ch == '\n') { if (len) { line[len] = 0; handle_command(line); len = 0; } }
            else if (len < (int)sizeof(line) - 1) line[len++] = (char)ch;
        }

        while (rb_tail != rb_head) {
            __dmb();
            sample_t s = rb[rb_tail & (RB_SIZE - 1u)];
            rb_tail = rb_tail + 1u;

            float v_ecg = (float)s.ecg * (3.3f / 65535.0f);
            uint8_t flags = 0;
            /* FINAL_ECG can only swing ~0.3-1.4 V (TL072 on +/-3.3 V into a 0.255x shifter);
               flag samples pinned near the ends of that range */
            if (v_ecg < 0.05f || v_ecg > 1.40f) { flags |= 1u; sat_count++; }

            float y = bq_run(&f_notch, bq_run(&f_lp, bq_run(&f_hp, v_ecg)));
            float dv = 1.65f + dac_scale * y;
            if (dv < 0.0f) dv = 0.0f;
            if (dv > 3.3f) dv = 3.3f;
            dac_write((uint16_t)(dv * (4095.0f / 3.3f)));
            pwm_ecg_update((double)y);
#if BCG_ENABLED
            pwm_outputs_update((double)s.bcg * (3.3 / 65535.0));
#endif

            if (connected) printf("%" PRIu32 ",%u,%u,%u\n", s.n, s.bcg, s.ecg, flags);
#ifdef PICO_DEFAULT_LED_PIN
            if (s.n % FS_HZ == 0) gpio_xor_mask(1u << PICO_DEFAULT_LED_PIN);
#endif
        }

        if (connected && overflow_count != reported_overflow) {
            reported_overflow = overflow_count;
            printf("# overflow total=%" PRIu32 "\n", reported_overflow);
        }
        tight_loop_contents();
    }
}
