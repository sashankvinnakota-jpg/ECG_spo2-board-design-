# Recordings

Format: CSV with columns `n,bcg,ecg,lo`, 250 Hz.
`n` = sample number, `bcg` / `ecg` = ADC value 0–65520 (volts = value × 3.3 / 65535),
`lo` = ECG saturation flag.

| File | Setup | Notes |
|---|---|---|
| S1_matA_upperback.csv | First test, sensor under upper back on a mat | Early circuit |
| T1_bench.csv, T1_bench_quiet.csv | Bench, no subject | Early circuit noise check |
| T2_tap.csv | Tapping the sensor | Early circuit |
| T3_chest.csv, T3c_chest_2min.csv | Chest | Early circuit |
| T5_chest_ecg.csv, T6_chest_ecg_v2.csv | Chest + ECG | First ECG recordings |
| T8_bench_v3.csv | Bench, TLV271 front end | ≈3.8 mV noise (1–10 Hz), no clipping |
| T9_chest_v3.csv | Chest, 180 s, gain ×452 | Breathing 12–14/min, 9% clipped |
| T10_chest_v3b.csv | Chest, gain ×210 | Sensor lead came loose |
| T11_chest.csv – T13_chest.csv | Chest | Supply / wiring faults, not usable |
| T14_test.csv, T15_test.csv | Chest, 30 s | Working again, clear breathing |
| T16_ecg.csv | BCG + ECG, 177 s | Used for the accuracy results |
| T17_breath.csv | Breathing, 60 s | Output offset fault (0.23 V), fixed afterwards |
