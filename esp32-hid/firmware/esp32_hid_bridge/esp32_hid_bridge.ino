/*
 * esp32-hid-bridge firmware
 * Board: WEMOS LOLIN S2 Mini (ESP32-S2, native USB OTG)
 *
 * What it does
 *  - Emulates a composite USB HID keyboard + mouse (+ CDC serial console) for
 *    the target machine it is plugged into.
 *  - Connects to a saved 2.4GHz Wi-Fi network (STA). If none is saved or the
 *    saved network is unreachable it starts an open setup hotspot
 *    "ESP32-HID-Setup" (web UI at http://192.168.4.1) where another Wi-Fi can
 *    be chosen; the keyboard/mouse web UI keeps working while in AP mode.
 *  - Once on the LAN it is reachable at http://esp32-hid.local (mDNS) and can
 *    be discovered via UDP broadcast on port 4210 ("ESP32HID_DISCOVER").
 *  - HTTP JSON API consumed by the bundled web UI and by the MCP server.
 *
 * Toolchain: arduino-cli + esp32:esp32 core, board esp32:esp32:lolin_s2_mini
 */

#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <WiFiUdp.h>
#include <ArduinoJson.h>
#include <esp_mac.h>
#include <vector>
#include <algorithm>

#include "USB.h"
#include "USBHIDKeyboard.h"
#include "USBHIDMouse.h"

#include "config.h"
#include "web_ui.h"

// ---------------------------------------------------------------------------
// Globals
// ---------------------------------------------------------------------------
USBHIDKeyboard Keyboard;
USBHIDMouse Mouse;

// Arduino-ESP32 4.x auto-starts USB before setup() when "USB CDC On Boot" is
// enabled, which freezes the USB configuration before HID can be registered
// (and calling USB.begin() again breaks enumeration). This firmware is built
// with CDCOnBoot=disabled and registers CDC itself, together with HID, before
// calling USB.begin() exactly once.
#if ENABLE_USB_CDC
#if ARDUINO_USB_CDC_ON_BOOT
#define LOGC Serial
#else
USBCDC USBSerial;
#define LOGC USBSerial
#endif
#endif

#if ENABLE_LOG
  #if ENABLE_UART_LOG && ENABLE_USB_CDC
    #define LOGF(...) do { Serial1.printf(__VA_ARGS__); LOGC.printf(__VA_ARGS__); } while (0)
  #elif ENABLE_UART_LOG
    #define LOGF(...) do { Serial1.printf(__VA_ARGS__); } while (0)
  #elif ENABLE_USB_CDC
    #define LOGF(...) do { LOGC.printf(__VA_ARGS__); } while (0)
  #else
    #define LOGF(...) do { } while (0)
  #endif
#else
  #define LOGF(...) do { } while (0)
#endif

WebServer server(HTTP_PORT);
WiFiUDP udp;
Preferences prefs;

enum NetMode { NET_AP, NET_STA };

static NetMode netMode = NET_AP;
static bool usbReady = false;

static String cfgSsid;
static String cfgPass;
static String cfgHost = DEFAULT_HOSTNAME;

static bool pendingApShutdown = false;
static uint32_t apShutdownAt = 0;

static bool announcePending = false;
static bool rebootPending = false;
static uint32_t rebootAt = 0;

static uint32_t staDownSince = 0;
static int staRetryCount = 0;
static uint32_t staNextAttemptAt = 0;

// After a Wi-Fi mode/AP transition the lwIP netif can be re-created; the
// listening HTTP/UDP sockets may then accept TCP handshakes but never deliver
// data to WebServer. Re-open them once the transition has settled.
static bool servicesStarted = false;
static bool netRestartPending = false;

// ---------------------------------------------------------------------------
// HID: key name -> USB HID usage / Arduino modifier code
// ---------------------------------------------------------------------------
struct KeyDef {
  const char* name;
  uint8_t code;      // modifier ? Arduino KEY_LEFT_* (0x80..0x87) : HID usage (0x04..)
  bool modifier;
};

static const KeyDef KEY_TABLE[] = {
  // Modifiers (handled by USBHIDKeyboard::press/release)
  {"CTRL",      KEY_LEFT_CTRL,   true},
  {"CONTROL",   KEY_LEFT_CTRL,   true},
  {"LCTRL",     KEY_LEFT_CTRL,   true},
  {"SHIFT",     KEY_LEFT_SHIFT,  true},
  {"LSHIFT",    KEY_LEFT_SHIFT,  true},
  {"ALT",       KEY_LEFT_ALT,    true},
  {"LALT",      KEY_LEFT_ALT,    true},
  {"GUI",       KEY_LEFT_GUI,    true},
  {"WIN",       KEY_LEFT_GUI,    true},
  {"WINDOWS",   KEY_LEFT_GUI,    true},
  {"META",      KEY_LEFT_GUI,    true},
  {"CMD",       KEY_LEFT_GUI,    true},
  {"COMMAND",   KEY_LEFT_GUI,    true},
  {"SUPER",     KEY_LEFT_GUI,    true},
  {"LGUI",      KEY_LEFT_GUI,    true},
  {"RCTRL",     KEY_RIGHT_CTRL,  true},
  {"RIGHT_CTRL",KEY_RIGHT_CTRL,  true},
  {"RSHIFT",    KEY_RIGHT_SHIFT, true},
  {"RIGHT_SHIFT",KEY_RIGHT_SHIFT,true},
  {"RALT",      KEY_RIGHT_ALT,   true},
  {"ALTGR",     KEY_RIGHT_ALT,   true},
  {"RIGHT_ALT", KEY_RIGHT_ALT,   true},
  {"RGUI",      KEY_RIGHT_GUI,   true},
  {"RWIN",      KEY_RIGHT_GUI,   true},
  {"RIGHT_GUI", KEY_RIGHT_GUI,   true},

  // Editing / navigation
  {"ENTER",     0x28, false}, {"RETURN",   0x28, false},
  {"ESC",       0x29, false}, {"ESCAPE",   0x29, false},
  {"BACKSPACE", 0x2A, false}, {"BKSP",     0x2A, false},
  {"TAB",       0x2B, false},
  {"SPACE",     0x2C, false},
  {"CAPSLOCK",  0x39, false}, {"CAPS_LOCK", 0x39, false},
  {"PRINTSCREEN", 0x46, false}, {"PSCREEN", 0x46, false}, {"PRTSC", 0x46, false},
  {"SCROLLLOCK", 0x47, false},
  {"PAUSE",     0x48, false}, {"BREAK",    0x48, false},
  {"INSERT",    0x49, false}, {"INS",      0x49, false},
  {"HOME",      0x4A, false},
  {"PAGEUP",    0x4B, false}, {"PGUP",     0x4B, false},
  {"DELETE",    0x4C, false}, {"DEL",      0x4C, false},
  {"END",       0x4D, false},
  {"PAGEDOWN",  0x4E, false}, {"PGDN",     0x4E, false},
  {"RIGHT",     0x4F, false}, {"RIGHT_ARROW", 0x4F, false},
  {"LEFT",      0x50, false}, {"LEFT_ARROW",  0x50, false},
  {"DOWN",      0x51, false}, {"DOWN_ARROW",  0x51, false},
  {"UP",        0x52, false}, {"UP_ARROW",    0x52, false},
  {"NUMLOCK",   0x53, false}, {"NUM_LOCK",    0x53, false},
  {"MENU",      0x65, false}, {"APP",      0x65, false}, {"APPLICATION", 0x65, false},

  // Function keys
  {"F1",  0x3A, false}, {"F2",  0x3B, false}, {"F3",  0x3C, false}, {"F4",  0x3D, false},
  {"F5",  0x3E, false}, {"F6",  0x3F, false}, {"F7",  0x40, false}, {"F8",  0x41, false},
  {"F9",  0x42, false}, {"F10", 0x43, false}, {"F11", 0x44, false}, {"F12", 0x45, false},
  {"F13", 0x68, false}, {"F14", 0x69, false}, {"F15", 0x6A, false}, {"F16", 0x6B, false},
  {"F17", 0x6C, false}, {"F18", 0x6D, false}, {"F19", 0x6E, false}, {"F20", 0x6F, false},
  {"F21", 0x70, false}, {"F22", 0x71, false}, {"F23", 0x72, false}, {"F24", 0x73, false},

  // Punctuation names (physical keys, no Shift applied)
  {"PLUS",      0x2E, false},
  {"MINUS",     0x2D, false},
  {"EQUALS",    0x2E, false},
  {"EQUAL",     0x2E, false},
  {"LBRACKET",  0x2F, false},
  {"RBRACKET",  0x30, false},
  {"BACKSLASH", 0x31, false},
  {"SEMICOLON", 0x33, false},
  {"QUOTE",     0x34, false},
  {"GRAVE",     0x35, false},
  {"COMMA",     0x36, false},
  {"PERIOD",    0x37, false},
  {"SLASH",     0x38, false},
};

static bool resolveKey(const String& raw, uint8_t& code, bool& isModifier) {
  String t = raw;
  t.trim();
  if (t.length() == 0) return false;

  String up = t;
  up.toUpperCase();
  const size_t tableSize = sizeof(KEY_TABLE) / sizeof(KEY_TABLE[0]);
  for (size_t i = 0; i < tableSize; i++) {
    if (up == KEY_TABLE[i].name) {
      code = KEY_TABLE[i].code;
      isModifier = KEY_TABLE[i].modifier;
      return true;
    }
  }

  // Single character tokens: physical keys, no implicit Shift
  if (t.length() == 1) {
    char c = t[0];
    if (c >= 'a' && c <= 'z') { code = 0x04 + (c - 'a'); isModifier = false; return true; }
    if (c >= 'A' && c <= 'Z') { code = 0x04 + (c - 'A'); isModifier = false; return true; }
    if (c >= '1' && c <= '9') { code = 0x1E + (c - '1'); isModifier = false; return true; }
    if (c == '0') { code = 0x27; isModifier = false; return true; }

    static const char PUNCT_CHARS[] = "-=[]\\;'`,./ ";
    static const uint8_t PUNCT_USAGE[] = {0x2D, 0x2E, 0x2F, 0x30, 0x31, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38, 0x2C};
    for (size_t i = 0; i < sizeof(PUNCT_USAGE); i++) {
      if (c == PUNCT_CHARS[i]) { code = PUNCT_USAGE[i]; isModifier = false; return true; }
    }
  }
  return false;
}

static void pressKeyCode(uint8_t code, bool isModifier) {
  if (isModifier) Keyboard.press(code);
  else            Keyboard.pressRaw(code);
}

static void releaseKeyCode(uint8_t code, bool isModifier) {
  if (isModifier) Keyboard.release(code);
  else            Keyboard.releaseRaw(code);
}

// ---------------------------------------------------------------------------
// HTTP helpers
// ---------------------------------------------------------------------------
static void sendJsonStr(int code, const String& body) {
  server.sendHeader("Cache-Control", "no-store");
  server.send(code, "application/json; charset=utf-8", body);
}

static void sendDoc(int code, DynamicJsonDocument& doc) {
  String out;
  serializeJson(doc, out);
  sendJsonStr(code, out);
}

static void sendError(int code, const String& msg) {
  DynamicJsonDocument d(320);
  d["ok"] = false;
  d["error"] = msg;
  sendDoc(code, d);
}

static void sendOk() {
  sendJsonStr(200, "{\"ok\":true}");
}

static bool parseJsonBody(DynamicJsonDocument& doc, const char*& err) {
  String body = server.arg("plain");
  if (body.length() == 0) { err = "empty body"; return false; }
  if (body.length() > MAX_JSON_BODY) { err = "body too large"; return false; }
  DeserializationError e = deserializeJson(doc, body);
  if (e) { err = "invalid JSON"; return false; }
  if (!doc.is<JsonObject>()) { err = "JSON object expected"; return false; }
  return true;
}

static bool jsonNumber(JsonVariant v, double& out) {
  if (v.is<double>() || v.is<long>() || v.is<int>() || v.is<float>()) {
    out = v.as<double>();
    return true;
  }
  return false;
}

// Reads an optional/required numeric field; returns false on wrong type.
static bool readIntField(JsonDocument& doc, const char* key, long& out, bool required, bool& ok) {
  ok = true;
  if (!doc.containsKey(key)) {
    if (required) { ok = false; return false; }
    return true;
  }
  double v;
  if (!jsonNumber(doc[key], v)) { ok = false; return false; }
  out = lround(v);
  return true;
}

static bool readButton(DynamicJsonDocument& doc, uint8_t& mask, bool allowDefault) {
  String b = allowDefault ? String("left") : String("");
  if (doc.containsKey("button")) {
    if (!doc["button"].is<const char*>()) return false;
    b = doc["button"].as<const char*>();
    b.toLowerCase();
  }
  if (b.length() == 0 || b == "left" || b == "l") { mask = MOUSE_LEFT; return true; }
  if (b == "right" || b == "r")                   { mask = MOUSE_RIGHT; return true; }
  if (b == "middle" || b == "m" || b == "center") { mask = MOUSE_MIDDLE; return true; }
  return false;
}

static long clampLong(long v, long lo, long hi) {
  return v < lo ? lo : (v > hi ? hi : v);
}

// ---------------------------------------------------------------------------
// Network helpers
// ---------------------------------------------------------------------------
static String sanitizeHost(const String& in) {
  String out;
  out.reserve(in.length());
  for (size_t i = 0; i < in.length() && out.length() < 24; i++) {
    char c = (char)tolower((unsigned char)in[i]);
    if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-') out += c;
    else if (c == ' ' || c == '_' || c == '.') out += '-';
  }
  if (out.length() == 0) out = DEFAULT_HOSTNAME;
  if (out[0] == '-') out = String("hid") + out;
  return out;
}

static void loadPrefs() {
  prefs.begin("hidcfg", false);
  cfgSsid = prefs.getString("ssid", "");
  cfgPass = prefs.getString("pass", "");
  cfgHost = prefs.getString("host", DEFAULT_HOSTNAME);
  String h = sanitizeHost(cfgHost);
  if (h != cfgHost) {
    cfgHost = h;
    prefs.putString("host", cfgHost);
  }
}

static void saveCreds(const String& ssid, const String& pass) {
  prefs.putString("ssid", ssid);
  prefs.putString("pass", pass);
}

static bool waitForSta(uint32_t timeoutMs) {
  uint32_t t0 = millis();
  int lastStatus = -1;
  while (millis() - t0 < timeoutMs) {
    int st = (int)WiFi.status();
    if (st != lastStatus) {
      LOGF("[wifi] status=%d (t=%lums)\n", st, (unsigned long)(millis() - t0));
      lastStatus = st;
    }
    if (st == WL_CONNECTED) {
      delay(120);
      return true;
    }
    delay(100);
  }
  return WiFi.status() == WL_CONNECTED;
}

// Try ssid/pass up to WIFI_MAX_RETRIES times (each attempt gets
// WIFI_ATTEMPT_TIMEOUT_MS). Caller must have put Wi-Fi into STA/AP_STA mode.
static bool staConnectAttempts(const String& ssid, const String& pass) {
  for (int attempt = 1; attempt <= WIFI_MAX_RETRIES; attempt++) {
    LOGF("[wifi] connect '%s' attempt %d/%d\n", ssid.c_str(), attempt, WIFI_MAX_RETRIES);
    WiFi.disconnect(false, false);
    delay(150);
    LOGF("[wifi] WiFi.begin('%s') -> %d\n", ssid.c_str(), (int)WiFi.begin(ssid.c_str(), pass.c_str()));
    if (waitForSta(WIFI_ATTEMPT_TIMEOUT_MS)) {
      return true;
    }
    LOGF("[wifi] attempt %d/%d failed (status=%d)\n", attempt, WIFI_MAX_RETRIES, (int)WiFi.status());
    delay(WIFI_RETRY_GAP_MS);
  }
  return false;
}

static void startMdns() {
  MDNS.end();
  if (MDNS.begin(cfgHost.c_str())) {
    MDNS.addService("http", "tcp", HTTP_PORT);
    MDNS.addService("esp32hid", "tcp", HTTP_PORT);
    MDNS.addServiceTxt("esp32hid", "tcp", "version", FW_VERSION);
    MDNS.addServiceTxt("esp32hid", "tcp", "path", "/api/status");
    LOGF("[mdns] http://%s.local/\n", cfgHost.c_str());
  } else {
    LOGF("[mdns] begin failed\n");
  }
}

static void startApFallback() {
  // Do NOT call WiFi.softAPConfig() before WiFi.softAP() with core 4.x: that
  // path can stop the DHCP server without restarting it, leaving clients
  // associated but unable to get an IP. The default softAP lease is already
  // 192.168.4.1/24 with DHCP enabled (pool 192.168.4.2+).
  WiFi.mode(WIFI_AP);
  WiFi.setSleep(false);
  bool ok = WiFi.softAP(AP_SSID);
  netMode = NET_AP;
  pendingApShutdown = false;
  staDownSince = 0;
  staRetryCount = 0;
  staNextAttemptAt = 0;
  if (servicesStarted) netRestartPending = true;
  LOGF("[wifi] setup AP '%s' %s ip=%s\n", AP_SSID, ok ? "up" : "FAILED", WiFi.softAPIP().toString().c_str());
}

static String currentIp() {
  return netMode == NET_STA ? WiFi.localIP().toString() : String("192.168.4.1");
}

static String currentSsid() {
  if (netMode == NET_STA) return WiFi.SSID();
  return String(AP_SSID);
}

// WiFi.macAddress() can return 00:00:00:00:00:00 in pure AP mode before the STA
// netif exists, so read the eFuse MAC directly.
static String deviceMac() {
  uint8_t mac[6] = {0};
  esp_read_mac(mac, ESP_MAC_WIFI_STA);
  char buf[18];
  snprintf(buf, sizeof(buf), "%02X:%02X:%02X:%02X:%02X:%02X",
           mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
  return String(buf);
}

static String buildStatusJson() {
  DynamicJsonDocument d(1024);
  bool sta = (netMode == NET_STA);
  d["ok"] = true;
  d["device"] = "esp32-hid-bridge";
  d["name"] = DEVICE_NAME;
  d["version"] = FW_VERSION;
  d["chip"] = ESP.getChipModel();
  d["mac"] = deviceMac();
  d["mode"] = sta ? "sta" : "ap";
  d["ip"] = currentIp();
  d["ssid"] = currentSsid();
  d["rssi"] = sta ? WiFi.RSSI() : 0;
  d["ap_ssid"] = AP_SSID;
  d["ap_ip"] = "192.168.4.1";
  d["hid_ready"] = (bool)USB;   // true once the USB host has enumerated the HID device
  d["uptime_ms"] = (unsigned long)millis();
  d["hostname"] = cfgHost;
  d["discovery_port"] = DISCOVERY_PORT;
  d["free_heap"] = (unsigned long)ESP.getFreeHeap();
  String out;
  serializeJson(d, out);
  return out;
}

static String buildDiscoveryJson(const char* type) {
  DynamicJsonDocument d(512);
  bool sta = (netMode == NET_STA);
  d["type"] = type;
  d["name"] = DEVICE_NAME;
  d["version"] = FW_VERSION;
  d["ip"] = currentIp();
  d["port"] = HTTP_PORT;
  d["mac"] = deviceMac();
  d["mode"] = sta ? "sta" : "ap";
  d["ssid"] = currentSsid();
  String out;
  serializeJson(d, out);
  return out;
}

static void sendBeacon() {
  if (netMode != NET_STA) return;
  String msg = buildDiscoveryJson("esp32-hid-announce");
  IPAddress bcast(255, 255, 255, 255);
  IPAddress ip = WiFi.localIP();
  IPAddress mask = WiFi.subnetMask();
  IPAddress dbcast((ip[0] & mask[0]) | (~mask[0] & 0xFF),
                   (ip[1] & mask[1]) | (~mask[1] & 0xFF),
                   (ip[2] & mask[2]) | (~mask[2] & 0xFF),
                   (ip[3] & mask[3]) | (~mask[3] & 0xFF));
  for (int i = 0; i < 3; i++) {
    udp.beginPacket(bcast, DISCOVERY_PORT);
    udp.write((const uint8_t*)msg.c_str(), msg.length());
    udp.endPacket();
    if (dbcast != bcast) {
      udp.beginPacket(dbcast, DISCOVERY_PORT);
      udp.write((const uint8_t*)msg.c_str(), msg.length());
      udp.endPacket();
    }
    delay(25);
  }
}

static void handleUdp() {
  int sz = udp.parsePacket();
  if (sz <= 0) return;
  char buf[128];
  int len = udp.read(buf, sizeof(buf) - 1);
  if (len <= 0) return;
  buf[len] = 0;
  String msg(buf);
  msg.trim();
  if (msg == "ESP32HID_DISCOVER") {
    LOGF("[udp] discovery from %s:%u\n", udp.remoteIP().toString().c_str(), (unsigned)udp.remotePort());
    String reply = buildDiscoveryJson("esp32-hid");
    udp.beginPacket(udp.remoteIP(), udp.remotePort());
    udp.write((const uint8_t*)reply.c_str(), reply.length());
    udp.endPacket();
    LOGF("[udp] replied (%u bytes)\n", (unsigned)reply.length());
  }
}

// ---------------------------------------------------------------------------
// HTTP: status
// ---------------------------------------------------------------------------
static void handleStatus() {
  sendJsonStr(200, buildStatusJson());
}

// ---------------------------------------------------------------------------
// HTTP: keyboard
// ---------------------------------------------------------------------------
static void handleKeyboardKey() {
  DynamicJsonDocument req(1024);
  const char* err = nullptr;
  if (!parseJsonBody(req, err)) return sendError(400, err);
  if (!req["keys"].is<JsonArray>()) return sendError(400, "missing 'keys' array");
  JsonArray arr = req["keys"].as<JsonArray>();
  size_t n = arr.size();
  if (n < 1 || n > MAX_KEYS_PER_COMBO) return sendError(400, "keys must contain 1..8 items");

  uint8_t codes[MAX_KEYS_PER_COMBO];
  bool isMod[MAX_KEYS_PER_COMBO];
  size_t idx = 0;
  for (JsonVariant v : arr) {
    if (!v.is<const char*>()) return sendError(400, "keys must be strings");
    if (!resolveKey(String(v.as<const char*>()), codes[idx], isMod[idx])) {
      String msg = String("unknown key: ") + v.as<const char*>();
      return sendError(400, msg);
    }
    idx++;
  }

  // Modifiers first, then normal keys; release in reverse groups.
  for (size_t i = 0; i < n; i++) {
    if (isMod[i]) { pressKeyCode(codes[i], true); delay(8); }
  }
  for (size_t i = 0; i < n; i++) {
    if (!isMod[i]) { pressKeyCode(codes[i], false); delay(8); }
  }
  delay(18);
  for (size_t i = n; i-- > 0;) {
    if (!isMod[i]) { releaseKeyCode(codes[i], false); delay(6); }
  }
  for (size_t i = n; i-- > 0;) {
    if (isMod[i]) { releaseKeyCode(codes[i], true); delay(6); }
  }
  sendOk();
}

static void handleKeyboardType() {
  DynamicJsonDocument req(MAX_TEXT_LEN * 2 + 512);
  const char* err = nullptr;
  if (!parseJsonBody(req, err)) return sendError(400, err);
  if (!req["text"].is<const char*>()) return sendError(400, "missing 'text' string");
  String text = req["text"].as<const char*>();
  if (text.length() > MAX_TEXT_LEN) return sendError(400, "text too long (max 1024)");

  size_t typed = 0;
  size_t skipped = 0;
  for (size_t i = 0; i < text.length();) {
    uint8_t c = (uint8_t)text[i];
    if (c < 0x80) {
      if (c == '\n' || c == '\r') {
        Keyboard.pressRaw(0x28); delay(8); Keyboard.releaseRaw(0x28); delay(12);
        typed++;
      } else if (c == '\t') {
        Keyboard.pressRaw(0x2B); delay(8); Keyboard.releaseRaw(0x2B); delay(12);
        typed++;
      } else if (c >= 0x20 && c <= 0x7E) {
        // Explicit press/hold/release per character: sending press and release
        // back-to-back can drop the first character on some hosts.
        if (Keyboard.press(c)) {
          delay(8);
          Keyboard.release(c);
          typed++;
          delay(8);
        } else {
          skipped++;
          delay(5);
        }
      } else {
        skipped++;
      }
      i++;
    } else {
      // Non-ASCII (e.g. CJK): skip one UTF-8 code point
      skipped++;
      i++;
      while (i < text.length() && (((uint8_t)text[i]) & 0xC0) == 0x80) i++;
    }
  }

  DynamicJsonDocument out(256);
  out["ok"] = true;
  out["typed"] = (unsigned long)typed;
  out["skipped"] = (unsigned long)skipped;
  sendDoc(200, out);
}

static void handleKeyboardRelease() {
  Keyboard.releaseAll();
  delay(8);
  sendOk();
}

// ---------------------------------------------------------------------------
// HTTP: mouse
// ---------------------------------------------------------------------------
static void doMouseMove(long dx, long dy) {
  const long MAX_STEP = 100;
  int guard = 0;
  while ((dx != 0 || dy != 0) && guard++ < 2000) {
    long maxAbs = max(labs(dx), labs(dy));
    long steps = (maxAbs + MAX_STEP - 1) / MAX_STEP;
    if (steps < 1) steps = 1;
    long sx = dx / steps;
    long sy = dy / steps;
    if (sx == 0 && sy == 0) {
      if (dx != 0) sx = (dx > 0 ? 1 : -1);
      if (dy != 0) sy = (dy > 0 ? 1 : -1);
    }
    sx = clampLong(sx, -127, 127);
    sy = clampLong(sy, -127, 127);
    Mouse.move((int8_t)sx, (int8_t)sy, 0, 0);
    dx -= sx;
    dy -= sy;
    delay(4);
  }
}

static void handleMouseMove() {
  DynamicJsonDocument req(256);
  const char* err = nullptr;
  if (!parseJsonBody(req, err)) return sendError(400, err);
  long dx = 0, dy = 0;
  bool ok = true;
  readIntField(req, "dx", dx, false, ok);
  if (ok) readIntField(req, "dy", dy, false, ok);
  if (!ok) return sendError(400, "dx/dy must be numbers");
  if (!req.containsKey("dx") && !req.containsKey("dy")) return sendError(400, "dx or dy required");
  dx = clampLong(dx, -MAX_MOUSE_DELTA, MAX_MOUSE_DELTA);
  dy = clampLong(dy, -MAX_MOUSE_DELTA, MAX_MOUSE_DELTA);

  doMouseMove(dx, dy);

  DynamicJsonDocument out(160);
  out["ok"] = true;
  out["dx"] = dx;
  out["dy"] = dy;
  sendDoc(200, out);
}

static void handleMouseClick() {
  DynamicJsonDocument req(256);
  const char* err = nullptr;
  if (!parseJsonBody(req, err)) return sendError(400, err);

  uint8_t mask = MOUSE_LEFT;
  if (req.containsKey("button") && !readButton(req, mask, true)) return sendError(400, "button must be left|right|middle");

  long count = 1;
  bool ok = true;
  readIntField(req, "count", count, false, ok);
  if (!ok) return sendError(400, "count must be a number");
  if (count < 1 || count > 5) return sendError(400, "count must be 1..5");

  for (long i = 0; i < count; i++) {
    Mouse.click(mask);
    if (i + 1 < count) delay(30);
  }
  delay(10);
  sendOk();
}

static void handleMouseButton(bool down) {
  DynamicJsonDocument req(256);
  const char* err = nullptr;
  if (!parseJsonBody(req, err)) return sendError(400, err);
  uint8_t mask = MOUSE_LEFT;
  if (req.containsKey("button") && !readButton(req, mask, true)) return sendError(400, "button must be left|right|middle");
  if (down) Mouse.press(mask); else Mouse.release(mask);
  delay(8);
  sendOk();
}

static void handleMouseDown() { handleMouseButton(true); }
static void handleMouseUp()   { handleMouseButton(false); }

static void handleMouseScroll() {
  DynamicJsonDocument req(256);
  const char* err = nullptr;
  if (!parseJsonBody(req, err)) return sendError(400, err);
  long dy = 0, dx = 0;
  bool ok = true;
  readIntField(req, "dy", dy, true, ok);
  if (ok) readIntField(req, "dx", dx, false, ok);
  if (!ok) return sendError(400, "dy (and optional dx) must be numbers");
  dy = clampLong(dy, -MAX_SCROLL_DELTA, MAX_SCROLL_DELTA);
  dx = clampLong(dx, -MAX_SCROLL_DELTA, MAX_SCROLL_DELTA);

  int tickY = dy > 0 ? 1 : -1;
  for (long i = 0; i < labs(dy); i++) { Mouse.move(0, 0, (int8_t)tickY, 0); delay(6); }
  int tickX = dx > 0 ? 1 : -1;
  for (long i = 0; i < labs(dx); i++) { Mouse.move(0, 0, 0, (int8_t)tickX); delay(6); }
  delay(8);
  sendOk();
}

static void handleHidRelease() {
  Keyboard.releaseAll();
  Mouse.release(MOUSE_LEFT | MOUSE_RIGHT | MOUSE_MIDDLE);
  delay(8);
  sendOk();
}

// ---------------------------------------------------------------------------
// HTTP: Wi-Fi
// ---------------------------------------------------------------------------
static void handleWifiScan() {
  int n = WiFi.scanNetworks(false, false, false, 150);
  if (n < 0 && netMode == NET_AP) {
    // Some ESP-IDF versions refuse to scan in pure AP mode: enable AP+STA briefly.
    WiFi.mode(WIFI_AP_STA);
    delay(120);
    n = WiFi.scanNetworks(false, false, false, 150);
  }
  if (n < 0) {
    LOGF("[wifi] scan failed (%d)\n", n);
    return sendError(500, "Wi-Fi scan failed");
  }

  struct NetEntry { String ssid; int32_t rssi; int32_t channel; bool secure; };
  std::vector<NetEntry> nets;
  for (int i = 0; i < n; i++) {
    String s = WiFi.SSID(i);
    if (s.length() == 0) continue;
    int32_t r = WiFi.RSSI(i);
    int32_t ch = WiFi.channel(i);
    bool secure = (int)WiFi.encryptionType(i) != 0;
    bool found = false;
    for (auto& e : nets) {
      if (e.ssid == s) {
        if (r > e.rssi) { e.rssi = r; e.channel = ch; e.secure = secure; }
        found = true;
        break;
      }
    }
    if (!found) nets.push_back({s, r, ch, secure});
  }
  WiFi.scanDelete();

  std::sort(nets.begin(), nets.end(), [](const NetEntry& a, const NetEntry& b) {
    return a.rssi > b.rssi;
  });

  DynamicJsonDocument d(4096);
  d["ok"] = true;
  JsonArray arr = d.createNestedArray("networks");
  int limit = (int)nets.size();
  if (limit > MAX_SCAN_RESULTS) limit = MAX_SCAN_RESULTS;
  for (int i = 0; i < limit; i++) {
    JsonObject o = arr.createNestedObject();
    o["ssid"] = nets[i].ssid;
    o["rssi"] = nets[i].rssi;
    o["channel"] = nets[i].channel;
    o["secure"] = nets[i].secure;
  }
  sendDoc(200, d);
}

static void handleWifiConnect() {
  DynamicJsonDocument req(768);
  const char* err = nullptr;
  if (!parseJsonBody(req, err)) return sendError(400, err);
  if (!req["ssid"].is<const char*>()) return sendError(400, "missing 'ssid'");
  String ssid = req["ssid"].as<const char*>();
  ssid.trim();
  String pass = "";
  if (req.containsKey("password")) {
    if (!req["password"].is<const char*>()) return sendError(400, "'password' must be a string");
    pass = req["password"].as<const char*>();
  }
  if (ssid.length() == 0 || ssid.length() > 32) return sendError(400, "ssid must be 1..32 chars");
  if (pass.length() > 64) return sendError(400, "password too long (max 64)");

  DynamicJsonDocument out(640);
  out["ok"] = true;

  out["retries"] = WIFI_MAX_RETRIES;

  if (netMode == NET_AP) {
    LOGF("[wifi] AP mode: trying '%s'\n", ssid.c_str());
    WiFi.mode(WIFI_AP_STA);           // keep the setup AP reachable while connecting
    WiFi.setSleep(false);
    WiFi.setHostname(cfgHost.c_str());
    WiFi.setAutoReconnect(false);
    bool connected = staConnectAttempts(ssid, pass);
    if (connected) {
      delay(150);
      saveCreds(ssid, pass);
      cfgSsid = ssid;
      cfgPass = pass;
      netMode = NET_STA;
      staDownSince = 0;
      staRetryCount = 0;
      staNextAttemptAt = 0;
      startMdns();
      pendingApShutdown = true;
      apShutdownAt = millis() + AP_SHUTDOWN_DELAY_MS;
      announcePending = true;
      out["connected"] = true;
      out["ip"] = WiFi.localIP().toString();
      out["mode"] = "sta";
      out["message"] = "连接成功，设备将切换到该 Wi-Fi";
      LOGF("[wifi] connected to '%s' ip=%s\n", ssid.c_str(), WiFi.localIP().toString().c_str());
    } else {
      WiFi.disconnect(false, false);
      startApFallback();
      startMdns();
      String msg = String("连接失败（已重试 ") + WIFI_MAX_RETRIES + " 次）：请检查 Wi-Fi 名称、密码或信号强度";
      out["connected"] = false;
      out["ip"] = "192.168.4.1";
      out["mode"] = "ap";
      out["message"] = msg;
      LOGF("[wifi] connect to '%s' failed after %d attempts, staying in AP mode\n", ssid.c_str(), WIFI_MAX_RETRIES);
    }
    sendDoc(200, out);
    return;
  }

  // STA mode: switching networks cuts this HTTP connection, so clients should
  // expect a network error and re-discover the device afterwards. If the new
  // network cannot be joined after WIFI_MAX_RETRIES attempts, fall back to the
  // setup hotspot automatically instead of restoring the previous network.
  LOGF("[wifi] STA mode: switching to '%s'\n", ssid.c_str());
  WiFi.setAutoReconnect(false);
  bool connected = staConnectAttempts(ssid, pass);
  if (connected) {
    delay(150);
    saveCreds(ssid, pass);
    cfgSsid = ssid;
    cfgPass = pass;
    staDownSince = 0;
    staRetryCount = 0;
    staNextAttemptAt = 0;
    startMdns();
    announcePending = true;
    out["connected"] = true;
    out["ip"] = WiFi.localIP().toString();
    out["mode"] = "sta";
    out["message"] = "连接成功";
    LOGF("[wifi] switched to '%s' ip=%s\n", ssid.c_str(), WiFi.localIP().toString().c_str());
  } else {
    LOGF("[wifi] switch to '%s' failed after %d attempts, starting setup AP\n", ssid.c_str(), WIFI_MAX_RETRIES);
    startApFallback();
    startMdns();
    String msg = String("新 Wi-Fi 连接失败（已重试 ") + WIFI_MAX_RETRIES + " 次），已自动进入配网热点模式";
    out["connected"] = false;
    out["ip"] = "192.168.4.1";
    out["mode"] = "ap";
    out["message"] = msg;
  }
  sendDoc(200, out);
}

static void handleWifiForget() {
  prefs.remove("ssid");
  prefs.remove("pass");
  cfgSsid = "";
  cfgPass = "";
  sendOk();
  rebootPending = true;
  rebootAt = millis() + REBOOT_DELAY_MS;
  LOGF("[wifi] credentials forgotten, rebooting to AP mode\n");
}

static void handleReboot() {
  sendOk();
  rebootPending = true;
  rebootAt = millis() + REBOOT_DELAY_MS;
  LOGF("[sys] reboot requested\n");
}

// ---------------------------------------------------------------------------
// HTTP: web UI + routing
// ---------------------------------------------------------------------------
static void handleIndex() {
  server.sendHeader("Cache-Control", "no-store");
  server.send_P(200, "text/html; charset=utf-8", INDEX_HTML);
}

static void handleNotFound() {
  if (server.uri().startsWith("/api/")) {
    sendError(404, "not found");
  } else {
    server.send(404, "text/plain; charset=utf-8", "Not Found");
  }
}

static void initRoutes() {
  server.on("/", HTTP_GET, handleIndex);

  server.on("/api/status", HTTP_GET, handleStatus);

  server.on("/api/wifi/scan", HTTP_GET, handleWifiScan);
  server.on("/api/wifi/connect", HTTP_POST, handleWifiConnect);
  server.on("/api/wifi/forget", HTTP_POST, handleWifiForget);
  server.on("/api/system/reboot", HTTP_POST, handleReboot);

  server.on("/api/keyboard/key", HTTP_POST, handleKeyboardKey);
  server.on("/api/keyboard/type", HTTP_POST, handleKeyboardType);
  server.on("/api/keyboard/release", HTTP_POST, handleKeyboardRelease);

  server.on("/api/mouse/move", HTTP_POST, handleMouseMove);
  server.on("/api/mouse/click", HTTP_POST, handleMouseClick);
  server.on("/api/mouse/down", HTTP_POST, handleMouseDown);
  server.on("/api/mouse/up", HTTP_POST, handleMouseUp);
  server.on("/api/mouse/scroll", HTTP_POST, handleMouseScroll);

  server.on("/api/hid/release", HTTP_POST, handleHidRelease);

  server.onNotFound(handleNotFound);
}

// ---------------------------------------------------------------------------
// Main loop helpers
// ---------------------------------------------------------------------------
static void handleScheduled() {
  uint32_t now = millis();
  if (netRestartPending) {
    netRestartPending = false;
    LOGF("[net] restarting HTTP/UDP/mDNS services\n");
    server.stop();
    server.begin();
    udp.stop();
    udp.begin(DISCOVERY_PORT);
    startMdns();
  }
  if (announcePending) {
    announcePending = false;
    sendBeacon();
  }
  if (pendingApShutdown && (int32_t)(now - apShutdownAt) >= 0) {
    pendingApShutdown = false;
    LOGF("[wifi] shutting down setup AP\n");
    WiFi.softAPdisconnect(true);
    WiFi.mode(WIFI_STA);
    delay(80);
    startMdns();
    sendBeacon();
    netRestartPending = true;   // re-open sockets on the STA-only netif next loop
  }
  if (rebootPending && (int32_t)(now - rebootAt) >= 0) {
    rebootPending = false;
    LOGF("[sys] restarting\n");
    delay(60);
    ESP.restart();
  }
}

// Runtime supervision: if the LAN connection drops, try to reconnect up to
// WIFI_MAX_RETRIES times (WIFI_ATTEMPT_TIMEOUT_MS each); when all attempts fail,
// switch to the "ESP32-HID-Setup" AP so the user can reconfigure Wi-Fi.
static void handleWifiState() {
  if (netMode != NET_STA) {
    staDownSince = 0;
    staRetryCount = 0;
    staNextAttemptAt = 0;
    return;
  }
  if (pendingApShutdown) return;

  int st = (int)WiFi.status();
  if (st == WL_CONNECTED) {
    if (staDownSince != 0) {
      LOGF("[wifi] connection restored: ip=%s rssi=%d\n",
           WiFi.localIP().toString().c_str(), WiFi.RSSI());
      announcePending = true;
      startMdns();
    }
    staDownSince = 0;
    staRetryCount = 0;
    staNextAttemptAt = 0;
    return;
  }

  uint32_t now = millis();
  if (staDownSince == 0) {
    // Connection just dropped: start reconnect attempt #1 right away.
    staDownSince = now ? now : 1;
    staRetryCount = 1;
    staNextAttemptAt = now + WIFI_ATTEMPT_TIMEOUT_MS;
    LOGF("[wifi] connection lost (status=%d), reconnect attempt 1/%d\n", st, WIFI_MAX_RETRIES);
    WiFi.reconnect();
    return;
  }

  if ((int32_t)(now - staNextAttemptAt) < 0) return;

  // Previous attempt timed out.
  if (staRetryCount >= WIFI_MAX_RETRIES) {
    LOGF("[wifi] reconnect failed after %d attempts -> starting setup AP\n", staRetryCount);
    startApFallback();
    startMdns();
    return;
  }
  staRetryCount++;
  staNextAttemptAt = now + WIFI_ATTEMPT_TIMEOUT_MS;
  LOGF("[wifi] reconnect attempt %d/%d (status=%d)\n", staRetryCount, WIFI_MAX_RETRIES, st);
  WiFi.reconnect();
}

// ---------------------------------------------------------------------------
// setup / loop
// ---------------------------------------------------------------------------
void setup() {
#if ENABLE_UART_LOG
  Serial1.begin(UART_LOG_BAUD, SERIAL_8N1, UART_LOG_RX_PIN, UART_LOG_TX_PIN);
  delay(100);
#endif
  LOGF("\n[boot] %s %s starting (reset reason %d)\n", DEVICE_NAME, FW_VERSION, (int)esp_reset_reason());

#if ENABLE_USB_CDC
  LOGC.begin();
  delay(50);
#else
  Serial.begin(115200);
  delay(50);
#endif
  LOGF("[boot] 1. serial ready\n");

  loadPrefs();
  LOGF("[boot] 2. prefs loaded (saved ssid='%s', host='%s')\n", cfgSsid.c_str(), cfgHost.c_str());

  // Register all USB functions first, then start the composite device once:
  // CDC console (if enabled) + HID keyboard + HID mouse.
  Keyboard.begin();
  Mouse.begin();
  USB.begin();
  usbReady = true;
  delay(100);
  LOGF("[boot] 3. USB composite started (mounted=%d)\n", (int)USB);

  initRoutes();
  LOGF("[boot] 4. routes registered\n");

  // Important: bring up Wi-Fi BEFORE WebServer::begin()/UDP. With Arduino-ESP32
  // 4.x, starting the web server while the Wi-Fi mode is still OFF panics
  // (lwIP netif is not initialized yet).
  if (cfgSsid.length() > 0) {
    LOGF("[wifi] connecting to saved SSID '%s' (up to %d attempts)...\n", cfgSsid.c_str(), WIFI_MAX_RETRIES);
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);
    WiFi.setAutoReconnect(false);
    WiFi.setHostname(cfgHost.c_str());
    if (staConnectAttempts(cfgSsid, cfgPass)) {
      netMode = NET_STA;
      staDownSince = 0;
      staRetryCount = 0;
      staNextAttemptAt = 0;
      LOGF("[wifi] connected: ip=%s rssi=%d\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
    } else {
      LOGF("[wifi] saved network unreachable after %d attempts, starting setup AP\n", WIFI_MAX_RETRIES);
      startApFallback();
    }
  } else {
    startApFallback();
  }
  LOGF("[boot] 5. wifi ready (mode=%s)\n", netMode == NET_STA ? "sta" : "ap");

  server.begin();
  LOGF("[boot] 6. web server started\n");
  udp.begin(DISCOVERY_PORT);
  LOGF("[boot] 7. udp started\n");

  startMdns();
  if (netMode == NET_STA) sendBeacon();
  LOGF("[boot] 8. mdns ready\n");

  servicesStarted = true;
  netRestartPending = false;
  LOGF("[boot] ready: mode=%s ip=%s heap=%lu\n", netMode == NET_STA ? "sta" : "ap",
       currentIp().c_str(), (unsigned long)ESP.getFreeHeap());
}

void loop() {
  server.handleClient();
  handleUdp();
  handleWifiState();
  handleScheduled();
#if LOOP_HEARTBEAT_MS > 0
  static uint32_t lastBeat = 0;
  if (millis() - lastBeat >= LOOP_HEARTBEAT_MS) {
    lastBeat = millis();
    LOGF("[loop] t=%lu heap=%lu usb=%d\n", (unsigned long)millis(),
         (unsigned long)ESP.getFreeHeap(), (int)USB);
  }
#endif
  delay(1);
}
