/*
 * ============================================================================
 *  Project : Two-Factor Attendance System (RFID + Facial Recognition)
 *  Module  : OPTION A firmware - regular ESP32 + RC522
 *  Camera  : USB webcam connected to the PC (NOT to the ESP32)
 *  Board   : ESP32 DevKit V1 (or any ESP32 with Wi-Fi)
 *  Reader  : MFRC522 (RC522) over SPI
 * ----------------------------------------------------------------------------
 *  Behaviour:
 *   1. Connects to a Wi-Fi network.
 *   2. Polls the RC522 for an RFID card.
 *   3. When a card is presented, sends the UID as JSON to the PC server:
 *         { "uid": "A1B2C3D4", "device": "esp32-door-1" }
 *      The PC then captures a frame from its USB webcam, verifies the face,
 *      and replies with { "status": "ok|denied|unknown", "name": "..." }.
 *   4. Local feedback is given via two LEDs and an active buzzer.
 *
 *  Wiring (RC522 -> ESP32):
 *      SDA / SS  -> GPIO 5
 *      SCK       -> GPIO 18
 *      MOSI      -> GPIO 23
 *      MISO      -> GPIO 19
 *      RST       -> GPIO 22
 *      GND       -> GND
 *      3.3V      -> 3V3   (NEVER 5V - the RC522 is 3.3V tolerant only)
 *
 *  Feedback:
 *      GREEN LED -> GPIO 2   (attendance accepted)   via 220 ohm to GND
 *      RED   LED -> GPIO 4   (denied / unknown)      via 220 ohm to GND
 *      BUZZER    -> GPIO 15  (active buzzer +)       (-) to GND
 *
 *  Required Arduino libraries (install via Library Manager):
 *      - MFRC522 by GithubCommunity
 *      - ArduinoJson by Benoit Blanchon
 *      - WiFi          (built-in)
 *      - HTTPClient    (built-in)
 * ============================================================================
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <SPI.h>
#include <MFRC522.h>
#include <ArduinoJson.h>

// ---------- USER CONFIGURATION -------------------------------------------------
// Fill these in with YOUR Wi-Fi credentials and the LAN IP of the PC that
// is running server.py. Do NOT commit real credentials to a public repo.
const char* WIFI_SSID     = "YOUR_WIFI_NAME";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
const char* SERVER_HOST   = "http://YOUR_LAPTOP_IP:5001";   // base URL only
const char* DEVICE_NAME   = "esp32-door-1";                 // unique per board

// Heartbeat: how often to ping the server so it shows "online" in the
// status bar even when no cards are being tapped.
const unsigned long HEARTBEAT_INTERVAL_MS = 5000;

// ---------- PIN MAP ------------------------------------------------------------
#define RST_PIN     22
#define SS_PIN      5
#define LED_GREEN   2
#define LED_RED     4
#define BUZZER_PIN  15

// ---------- GLOBALS ------------------------------------------------------------
MFRC522 rfid(SS_PIN, RST_PIN);
unsigned long lastScanMs      = 0;
unsigned long lastHeartbeatMs = 0;
const unsigned long SCAN_DEBOUNCE_MS = 2000;

// ---------- Helpers ------------------------------------------------------------
void beep(int ms) {
  digitalWrite(BUZZER_PIN, HIGH);
  delay(ms);
  digitalWrite(BUZZER_PIN, LOW);
}
void flashLed(int pin, int times, int onMs) {
  for (int i = 0; i < times; ++i) {
    digitalWrite(pin, HIGH); delay(onMs);
    digitalWrite(pin, LOW);  delay(onMs);
  }
}
String uidToHexString(const MFRC522::Uid& uid) {
  String s;
  for (byte i = 0; i < uid.size; ++i) {
    if (uid.uidByte[i] < 0x10) s += "0";
    s += String(uid.uidByte[i], HEX);
  }
  s.toUpperCase();
  return s;
}

// ---------- Wi-Fi --------------------------------------------------------------
void connectWifi() {
  Serial.printf("[WiFi] Connecting to %s ", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  int tries = 0;
  while (WiFi.status() != WL_CONNECTED && tries < 40) {
    delay(500); Serial.print("."); tries++;
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.println();
    Serial.print("[WiFi] IP: "); Serial.println(WiFi.localIP());
    flashLed(LED_GREEN, 2, 100);
  } else {
    Serial.println("\n[WiFi] FAILED");
    flashLed(LED_RED, 5, 100);
  }
}

// ---------- HTTP -------------------------------------------------------------
String postUid(const String& uid) {
  if (WiFi.status() != WL_CONNECTED) {
    connectWifi();
    if (WiFi.status() != WL_CONNECTED) return "";
  }
  HTTPClient http;
  String url = String(SERVER_HOST) + "/scan";
  http.begin(url);
  http.addHeader("Content-Type", "application/json");
  http.setTimeout(8000);

  StaticJsonDocument<128> body;
  body["uid"]    = uid;
  body["device"] = DEVICE_NAME;
  String payload;
  serializeJson(body, payload);

  int code = http.POST(payload);
  String response = http.getString();
  http.end();

  Serial.printf("[HTTP] code=%d body=%s\n", code, response.c_str());
  return code == 200 ? response : "";
}

// Periodic short ping so the server can show the device as "online" in
// the status bar even between card taps.
void sendHeartbeat() {
  if (WiFi.status() != WL_CONNECTED) return;
  HTTPClient http;
  String url = String(SERVER_HOST) + "/heartbeat";
  http.begin(url);
  http.addHeader("Content-Type", "application/json");
  http.setTimeout(2500);

  StaticJsonDocument<128> body;
  body["device"] = DEVICE_NAME;
  body["ip"]     = WiFi.localIP().toString();
  String payload;
  serializeJson(body, payload);
  http.POST(payload);
  http.end();
}

void handleServerResponse(const String& json) {
  if (json.length() == 0) {
    flashLed(LED_RED, 3, 80);
    return;
  }
  StaticJsonDocument<256> doc;
  if (deserializeJson(doc, json)) {
    flashLed(LED_RED, 3, 80);
    return;
  }
  const char* status = doc["status"] | "unknown";
  const char* name   = doc["name"]   | "";

  if (strcmp(status, "ok") == 0) {
    Serial.printf("[ATTEND] OK -> %s\n", name);
    beep(120);
    flashLed(LED_GREEN, 2, 200);
  } else if (strcmp(status, "denied") == 0) {
    Serial.printf("[ATTEND] DENIED for %s\n", name);
    beep(60); delay(80); beep(60);
    flashLed(LED_RED, 3, 150);
  } else {
    Serial.println("[ATTEND] UNKNOWN card");
    beep(300);
    flashLed(LED_RED, 5, 80);
  }
}

// ============================================================================
//  Lifecycle
// ============================================================================
void setup() {
  Serial.begin(115200);
  delay(200);

  pinMode(LED_GREEN,  OUTPUT);
  pinMode(LED_RED,    OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);

  SPI.begin();         // SCK=18, MISO=19, MOSI=23 (defaults on ESP32)
  rfid.PCD_Init();
  delay(50);
  Serial.println("[RFID] MFRC522 initialised");
  rfid.PCD_DumpVersionToSerial();

  connectWifi();
}

void loop() {
  unsigned long now = millis();

  // Periodic heartbeat so the web dashboard knows we're alive.
  if (now - lastHeartbeatMs > HEARTBEAT_INTERVAL_MS) {
    lastHeartbeatMs = now;
    sendHeartbeat();
  }

  if (!rfid.PICC_IsNewCardPresent()) return;
  if (!rfid.PICC_ReadCardSerial())   return;

  if (now - lastScanMs < SCAN_DEBOUNCE_MS) {
    rfid.PICC_HaltA(); rfid.PCD_StopCrypto1();
    return;
  }
  lastScanMs = now;

  String uid = uidToHexString(rfid.uid);
  Serial.printf("[RFID] Card detected: %s\n", uid.c_str());

  digitalWrite(LED_GREEN, HIGH); digitalWrite(LED_RED, HIGH);
  String response = postUid(uid);
  digitalWrite(LED_GREEN, LOW);  digitalWrite(LED_RED, LOW);

  handleServerResponse(response);

  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
}
