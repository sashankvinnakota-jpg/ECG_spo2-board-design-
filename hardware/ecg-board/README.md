# ECG board

4-layer ECG / SpO2 board for the Raspberry Pi Pico 2, designed in Altium Designer
(instrumentation-amplifier front end, SPI digital potentiometer for gain, I2C DAC,
negative-rail charge pump). Its output `FINAL_ECG` goes to Pico 2 GP26 (ADC0, pin 31).

![Board preview (JLCPCB Gerber viewer)](board_preview.png)

## Files

| Path | Contents |
|---|---|
| `altium/bme462/bme462.PrjPcb` | Altium project (open this) |
| `altium/bme462/Sheet1.SchDoc` | Schematic |
| `altium/bme462/PCB1.PcbDoc` | PCB layout (Top, Inner1, Inner2, Bottom) |
| `altium/bme462/BME462_STUDENT.SchLib`, `.PcbLib` | Symbol and footprint libraries |
| `altium/bme462/bme462.BomDoc` | Bill of materials |
| `altium/bme462/Job1.OutJob` | Output job used to generate the fabrication files |
| `altium/bme462/Project Outputs for bme462/JLC_Upload.zip` | **Fabrication package (Gerbers + drill) uploaded to JLCPCB** |
| `altium/bme462/Project Outputs for bme462/Gerber/`, `NC Drill/` | The same Gerber and drill files, unzipped |
| `altium/bme462/Project Outputs for bme462/Design Rule Check - PCB1.html` | DRC report |
| `altium/bme462/Project Outputs for Free Documents/` | An earlier output run (8 Nov 2026, 12:34 PM); the folder above is the later one (12:45 PM) |

Altium's local `History/` backups are not included.
