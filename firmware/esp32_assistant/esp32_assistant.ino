// RED 
#include <Arduino.h>
#include <WiFi.h>
#include <driver/i2s_std.h>
#include <soc/ledc_reg.h>
#include "secrets.h"
#ifndef CONFIG_IDF_TARGET_ESP32S3
#error Select ESP32S3 Dev Module
#endif

WiFiClient linkToPC;
i2s_chan_handle_t mic;
hw_timer_t *audioTimer;
constexpr unsigned MASK = 8191;
static uint8_t playback[MASK + 1];
static volatile unsigned head = 0, tail = 0;
static portMUX_TYPE guard = portMUX_INITIALIZER_UNLOCKED;
static int lowByte = -1;

void ARDUINO_ISR_ATTR playSample() {
  uint32_t duty = 128;
  portENTER_CRITICAL_ISR(&guard);
  if (tail != head) {
    duty = playback[tail];
    tail = (tail + 1) & MASK;
  }
  portEXIT_CRITICAL_ISR(&guard);
  // S3 low-speed LEDC channel 0. Hardware uses four fractional bits.
  REG_WRITE(LEDC_LSCH0_DUTY_REG, duty << 4);
  REG_SET_BIT(LEDC_LSCH0_CONF1_REG, LEDC_DUTY_START_LSCH0);
  REG_SET_BIT(LEDC_LSCH0_CONF0_REG, LEDC_PARA_UP_LSCH0);
}

void receiveAudio() {
  uint8_t buffer[1280];
  while (linkToPC.available()) {
    int got = linkToPC.read(buffer, sizeof(buffer));
    if (got <= 0) break;
    for (int i = 0; i < got; ++i) {
      if (lowByte < 0) { lowByte = buffer[i]; continue; }
      int16_t sample = int16_t(lowByte | (buffer[i] << 8));
      lowByte = -1;
      portENTER_CRITICAL(&guard);
      unsigned next = (head + 1) & MASK;
      if (next != tail) {
        playback[head] = 128 + (sample * 4) / (5 * 256);
        head = next;
      }
      portEXIT_CRITICAL(&guard);
    }
  }
}

void setup() {
  Serial.begin(115200);
  i2s_chan_config_t channel = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
  ESP_ERROR_CHECK(i2s_new_channel(&channel, nullptr, &mic));
  i2s_std_config_t cfg = {};
  cfg.clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(16000);
  cfg.slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO);
  cfg.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT;
  cfg.gpio_cfg.mclk = I2S_GPIO_UNUSED;
  cfg.gpio_cfg.bclk = GPIO_NUM_9;
  cfg.gpio_cfg.ws = GPIO_NUM_10;
  cfg.gpio_cfg.din = GPIO_NUM_11;
  cfg.gpio_cfg.dout = I2S_GPIO_UNUSED;
  ESP_ERROR_CHECK(i2s_channel_init_std_mode(mic, &cfg));
  ESP_ERROR_CHECK(i2s_channel_enable(mic));
  if (!ledcAttachChannel(6, 156250, 8, 0)) abort();
  ledcWrite(6, 128);
  audioTimer = timerBegin(2000000);
  if (!audioTimer) abort();
  timerAttachInterrupt(audioTimer, &playSample);
  timerAlarm(audioTimer, 125, true, 0);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

void loop() {
  if (WiFi.status() != WL_CONNECTED || !linkToPC.connected()) {
    linkToPC.stop();
    portENTER_CRITICAL(&guard);
    head = tail = 0;
    portEXIT_CRITICAL(&guard);
    lowByte = -1;
    if (WiFi.status() != WL_CONNECTED) {
      Serial.println("Waiting for Wi-Fi");
      delay(1500);
      return;
    }
    if (!linkToPC.connect(SERVER_IP, SERVER_PORT)) {
      Serial.println("Check bridge, firewall and PC IP");
      delay(1500);
      return;
    }
    linkToPC.setNoDelay(true);
    Serial.println("RED connected");
  }
  receiveAudio();
  int32_t raw[320];
  int16_t pcm[320];
  size_t bytes = 0;
  esp_err_t result = i2s_channel_read(mic, raw, sizeof(raw), &bytes, 100);
  if (result != ESP_OK || !bytes) return;
  size_t count = bytes / sizeof(raw[0]);
  for (size_t i = 0; i < count; ++i) {
    int value = raw[i] >> 14; // 4x digital gain
    pcm[i] = constrain(value, -32768, 32767);
  }
  size_t length = count * sizeof(pcm[0]);
  if (linkToPC.write((uint8_t *)pcm, length) != length) linkToPC.stop();
}
