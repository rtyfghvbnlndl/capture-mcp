#pragma once

// ---------------------------------------------------------------------------
// esp32-hid-bridge firmware configuration
// Board: WEMOS LOLIN S2 Mini (ESP32-S2, 4MB flash, native USB OTG)
// ---------------------------------------------------------------------------

#define FW_VERSION              "0.1.0"
#define DEVICE_NAME             "esp32-hid"
#define DEFAULT_HOSTNAME        "esp32-hid"        // mDNS: esp32-hid.local
#define AP_SSID                 "ESP32-HID-Setup"  // open setup hotspot (no password)
#define HTTP_PORT               80
#define DISCOVERY_PORT          4210               // UDP discovery: "ESP32HID_DISCOVER"

// Wi-Fi retry / fallback policy
//  - boot, wifi_connect and runtime reconnect all try WIFI_MAX_RETRIES attempts
//  - after the last failed attempt the device automatically starts the setup
//    hotspot "ESP32-HID-Setup" (AP config mode) instead of staying offline
#define WIFI_MAX_RETRIES          3
#define WIFI_ATTEMPT_TIMEOUT_MS   10000UL  // per attempt (worst case: 3 x 10 s)
#define WIFI_RETRY_GAP_MS         300UL

// Timing
#define AP_SHUTDOWN_DELAY_MS    3000UL    // keep AP alive briefly after STA connect (so reply gets out)
#define REBOOT_DELAY_MS         800UL

// Limits
#define MAX_KEYS_PER_COMBO      8
#define MAX_TEXT_LEN            1024
#define MAX_MOUSE_DELTA         5000
#define MAX_SCROLL_DELTA        100
#define MAX_SCAN_RESULTS        30
#define MAX_JSON_BODY           4096

// USB CDC serial console (part of the composite device) and debug logging.
// The build MUST use CDCOnBoot=disabled (see scripts/build.py): the sketch
// registers CDC + HID itself and calls USB.begin() once after all of them.
#define ENABLE_USB_CDC          1
#define ENABLE_LOG              1

// Optional UART debug mirror on remapped pins (LOLIN S2 Mini does not break out
// UART0 GPIO43/44; wire a 3.3V USB-TTL adapter to these pins, 115200 8N1):
//   ESP32 GPIO39 (TX) -> adapter RXD, ESP32 GPIO37 (RX) -> adapter TXD, GND-GND
#define ENABLE_UART_LOG         1
#define UART_LOG_TX_PIN         39
#define UART_LOG_RX_PIN         37
#define UART_LOG_BAUD           115200
#define LOOP_HEARTBEAT_MS       0     // 0 = disabled; e.g. 5000 logs a periodic status line
