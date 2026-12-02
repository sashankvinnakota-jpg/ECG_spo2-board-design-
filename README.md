# ECG + BCG Monitor (BME462 Project 10)

Heart and breathing monitoring two ways, recorded on the same Raspberry Pi Pico 2:

- **ECG**: the BME462 ECG board (electrodes, instrumentation-amplifier front end).
- **BCG (ballistocardiography)**: a MiniSense 100 piezo sensor under the body and a three-stage
  TLV271 analog front end. It picks up the tiny recoil of the body each time the heart ejects
  blood, plus breathing.
- **ECG vs BCG**: both signals are sampled by the same ADC in the same sample, so the ECG is used as
  the reference to measure how well heart rate and breathing rate can be read from the BCG alone.

## Repository layout

| Path | Contents |
|---|---|
| `firmware/` | Pico 2 firmware (C/C++, Pico SDK). `project-462.cpp`, `CMakeLists.txt`, VS Code settings |
| `firmware/prebuilt/project-462_pwm.uf2` | Ready-to-flash build of the current firmware |
| `firmware/archive/` | Earlier firmware versions |
| `pc/` | Python tools: live monitor, logger, analysis, synthetic-data generator |
| `hardware/bcg-frontend/kicad/` | KiCad 7 schematic of the BCG front end (v3.3), with PDF/PNG export and netlist |
| `hardware/bcg-frontend/ltspice/` | SPICE netlists of earlier front-end versions |
| `hardware/bcg-frontend/schematics/` | Schematic images of each front-end revision |
| `hardware/ecg-board/` | ECG board: Altium project, schematic, 4-layer PCB, Gerbers / JLCPCB upload package |
| `data/` | All recordings (CSV), described in `data/README.md` |
| `docs/` | Report, slides and scope captures |

## BCG analog front end (v3.3)

Three TLV271 op-amps on ±3.3 V, overall gain about 210, output centred at about 1.35 V for the Pico ADC.

| Stage | What it does | Parts |
|---|---|---|
| 1 Input buffer | Bootstrapped unity buffer, about 332 MΩ input resistance | R1 2.2M, R2 330k to GND, R3 2.2k to output |
| 2 Pre-filter | High-pass 0.072 Hz, low-pass 15.4 Hz | C1 1 µF film, R4 2.2M, R5 220k, C2 47 nF film |
| 3 Main amplifier | Non-inverting, ×114 (×98 measured at 2 Hz) | R12 + R13 (2 × 2.2M), R7 39k, C3 22 µF |
| 4 Output gain + bias | Inverting ×2.1, DC bias to 1.35 V | R6 4.7k, R10 10k, R8 22k to +3.3 V, R9 3.3k |
| 5 ADC interface | Series resistor to the Pico | R11 1.1k to GP27 |

Open `hardware/bcg-frontend/kicad/bcg_frontend.kicad_pro` in KiCad 7 or newer (the symbols are embedded, no libraries needed).

## Wiring to the Pico 2

| Signal | Pico 2 pin |
|---|---|
| ECG board `FINAL_ECG` | GP26 / ADC0 (pin 31) |
| BCG front end output | GP27 / ADC1 (pin 32) |
| Analog ground | AGND (pin 33) |
| Optional DAC (filtered ECG) | I2C0: GP20 SDA (pin 26), GP21 SCL (pin 27) |
| Scope outputs (PWM, add 10k + 100 nF RC on each) | GP12 ECG · GP14 BCG heartbeat · GP15 breathing |

## Firmware

- Samples ECG and BCG at 250 Hz (16× oversampling) and streams `n,bcg,ecg,lo` over USB serial.
- Real-time filters drive the three PWM scope outputs.
- Serial commands: `?` status · `h <x>` heartbeat output gain · `b <x>` breathing output gain · `e <x>` ECG output gain · `s <x>` DAC scale.

Build with the VS Code Raspberry Pi Pico extension (open the `firmware/` folder, board = pico2), or hold
BOOTSEL and drag `firmware/prebuilt/project-462_pwm.uf2` onto the RP2350 drive.

## PC tools (run from the repository root)

```
python -m pip install -r pc/requirements.txt
python pc/monitor.py --ecg --seconds 180 --out data/T18_ecg.csv   # record + live bedside-style display
python pc/analyze.py data/T18_ecg.csv                             # accuracy analysis -> results/
python pc/pico_cmd.py h 15                                        # change a scope-output gain
python pc/monitor.py --demo                                       # try the display without hardware
```

## Results so far (recording T16, BCG + ECG, 177 s)

| Measure | Result |
|---|---|
| Heart-rate error (BCG vs ECG) | MAE 3.7 bpm, 71% of windows within ±5 bpm |
| Windows with a usable BCG heart rate | 7 of 34 (10-s windows) |
| Beat detection | Sensitivity 55%, PPV 53% |
| ECG R-peak to BCG J-peak | ≈265 ms |
| Breathing rate (BCG vs ECG-derived) | 17.9 vs 14.1 breaths/min, MAE 4.0 |

These come from one recording and are preliminary. Mattress-type and sensor-placement tests are still to do.
