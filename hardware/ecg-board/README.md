# ECG board

4-layer ECG / SpO2 board built around the Raspberry Pi Pico 2, designed in Altium Designer:
instrumentation-amplifier front end, SPI digital potentiometer (MCP4132) for gain, I2C DAC (MCP4725),
negative-rail charge pump, and Gerber files for fabrication.

Its output `FINAL_ECG` goes to Pico 2 GP26 (ADC0, pin 31).

**The Altium project and Gerber files have not been added yet.** Put them in this folder:

```
hardware/ecg-board/
  altium/    (.PrjPcb, .SchDoc, .PcbDoc)
  gerbers/   (fabrication outputs)
```
