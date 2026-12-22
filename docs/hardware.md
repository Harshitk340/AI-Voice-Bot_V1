# RED hardware and wiring

Use an ESP32-S3-WROOM-1 development board, INMP441 I2S microphone, RC low-pass filter, 10 µF coupling capacitor, volume potentiometer, PAM8403 amplifier, compatible speaker and suitable power supply.

| INMP441 | ESP32-S3 |
| --- | --- |
| VDD | 3.3 V |
| GND | GND |
| L/R | GND for left channel |
| SCK / BCLK | GPIO 9 |
| WS / LRCLK | GPIO 10 |
| SD / DOUT | GPIO 11 |

## Speaker path

GPIO 6 drives a series resistor. Connect the filter capacitor from the resistor output to ground. Feed that filtered signal through the 10 µF series coupling capacitor to one outside terminal of the potentiometer. Ground the other outside terminal. Connect its wiper to the PAM8403 input for one channel. Use the existing circuit's RC and potentiometer values, which were not recorded in the project summary.

Use a common signal ground and a supply rated for the amplifier module. Wire the speaker across the matching channel's + and − outputs. Keep both speaker leads isolated from ground. Start at minimum volume and position the mic away from the speaker.

## Audio settings

- The INMP441 supplies 32-bit I2S slots. The sketch selects the left channel, applies gain and clips to signed 16-bit PCM.
- Both TCP directions use 16,000 samples per second, mono, signed 16-bit little-endian PCM without a WAV header. Each 20 ms frame contains 320 samples or 640 bytes.
- The reconstructed player uses ESP32-S3 LEDC channel 0 at 156,250 Hz with 8-bit duty and 80% digital volume. The hardware timer advances playback at 16 kHz. It outputs midscale on underrun and drops samples if the buffer fills.
