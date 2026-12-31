# Pin plan (Raspberry Pi 5)

> **UNVERIFIED. Do not wire from this table yet.** Check every row against the official Pi 5 pinout, the datasheets and the labels on the modules first.

| Function | GPIO | Physical pin | Note |
|---|---|---|---|
| I2C1 SDA / SCL (PCA9685) | 2 / 3 | 3 / 5 | Confirm the address with `i2cdetect -y 1` |
| I2S bit clock, shared | 18 | 12 | INMP441 SCK and MAX98357A BCLK |
| I2S word clock, shared | 19 | 35 | INMP441 WS and MAX98357A LRC |
| I2S data in | 20 | 38 | From INMP441 SD |
| I2S data out | 21 | 40 | To MAX98357A DIN |
| Amplifier on/off (MAX98357A SD) | 16 | 36 | Set by the `googlevoicehat-soundcard` overlay (read from the installed file); not GPIO4 |
| "I'm OK" button | 17 | 11 | To GND, internal pull-up |
| Buzzer | 22 | 15 | Through a transistor, not directly from the pin; add a pull-down resistor on the transistor input, because the pin floats when the program is not running |
| LED red / green | 23 / 24 | 16 / 18 | One resistor per colour; note whether it is common cathode or common anode |

- Keep free: GPIO 0/1 (HAT ID), 14/15 (serial), 7-11 (SPI).
- INMP441: 3.3 V, never 5 V. L/R pin to GND; check in its datasheet which channel that selects.
- PCA9685: logic from 3.3 V; servos from the separate 5 V supply, grounds connected together.
- Open: microphone and amplifier working at the same time on the Pi 5 is untested (`try_part.py duplex`).
- No push-to-talk button: the person at home talks hands-free (`adr/edge/local-parts.md`).
