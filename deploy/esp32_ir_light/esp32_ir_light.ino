// ExitGuard 적외선 조명 컨트롤러 (ESP32, Arduino).
//
// Pi C가 HTTP로 켬/끔을 보내면 GPIO로 적외선 조명을 켜고 끈 뒤, 바뀐 상태를 HTTP 응답으로 돌려준다.
// 규격: docs/COMM_PROTOCOL.md §9.6, C 쪽 코드: src/psafe/hub/light.py
//
//   POST /light   본문 {"on": true} 또는 {"on": false}  ->  200 {"on": true|false, "pin": 26, "uptime_ms": ..., "rssi": ...}
//   GET  /light   ->  200 현재 상태 (점검용)
//
// 안전: 켬 뒤 새 명령 없이 AUTO_OFF_MS(30초)가 지나면 스스로 끈다 (C가 죽거나 끔 요청이 유실돼도 계속 켜져 있지 않게).
// 배선: ESP32 GPIO(3.3 V, 수 mA)로는 적외선 조명을 직접 켤 수 없다. 로직 레벨 MOSFET(예: IRLZ44N) 또는
//       릴레이 모듈의 입력에 IR_PIN을 연결하고, 조명 전원은 따로 둔다. GND는 공통 (deploy/esp32_ir_light/README.md).
//
// 보드: "ESP32 Dev Module" (Arduino IDE 보드 매니저에서 esp32 by Espressif 설치). 라이브러리는 기본 포함분만 쓴다.

#include <WiFi.h>
#include <WebServer.h>

// ---------------- 설정: 현장에 맞게 고친다 ----------------
const char* WIFI_SSID = "YOUR_WIFI_SSID";
const char* WIFI_PASS = "YOUR_WIFI_PASSWORD";

// 고정 IP. Pi C의 config/field/hub_c.yaml  hub.light.url 과 같게 (예: http://192.168.20.50).
// 공유기 DHCP 범위와 겹치지 않는 주소를 고른다. DHCP로 받으려면 USE_STATIC_IP를 0으로.
#define USE_STATIC_IP 1
IPAddress LOCAL_IP(192, 168, 20, 50);
IPAddress GATEWAY(192, 168, 20, 1);
IPAddress SUBNET(255, 255, 255, 0);
IPAddress DNS1(192, 168, 20, 1);

const int IR_PIN = 26;               // 적외선 조명 구동 핀 (MOSFET 게이트 / 릴레이 입력)
const bool ACTIVE_HIGH = true;       // true: HIGH = 켬. 릴레이 모듈이 LOW에서 켜지면 false
const int STATUS_LED = 2;            // 보드 내장 LED (켬 상태 표시). 없으면 -1
const uint32_t AUTO_OFF_MS = 30000;  // 켬 뒤 이 시간 동안 새 명령이 없으면 자동 꺼짐
const uint16_t HTTP_PORT = 80;
// ---------------------------------------------------------

WebServer server(HTTP_PORT);
bool lightOn = false;
uint32_t lastCommandMs = 0;
uint32_t lastWifiCheckMs = 0;

void applyLight(bool on) {
  digitalWrite(IR_PIN, (on == ACTIVE_HIGH) ? HIGH : LOW);
  if (STATUS_LED >= 0) digitalWrite(STATUS_LED, on ? HIGH : LOW);
  lightOn = on;
}

String stateJson() {
  String s = "{\"on\":";
  s += lightOn ? "true" : "false";
  s += ",\"pin\":";
  s += IR_PIN;
  s += ",\"uptime_ms\":";
  s += millis();
  s += ",\"rssi\":";
  s += WiFi.RSSI();
  s += "}";
  return s;
}

// 본문에서 "on" 값을 읽는다: true/false, 1/0. 못 읽으면 -1
int parseOn(const String& body) {
  int k = body.indexOf("\"on\"");
  if (k < 0) return -1;
  int c = body.indexOf(':', k + 4);
  if (c < 0) return -1;
  int i = c + 1;
  while (i < (int)body.length() && (body[i] == ' ' || body[i] == '\t' || body[i] == '\r' || body[i] == '\n')) i++;
  if (body.startsWith("true", i) || body.startsWith("1", i)) return 1;
  if (body.startsWith("false", i) || body.startsWith("0", i)) return 0;
  return -1;
}

void handlePostLight() {
  int on = parseOn(server.arg("plain"));
  if (on < 0) {
    server.send(400, "application/json", "{\"error\":\"bad_body\"}");
    return;
  }
  applyLight(on == 1);
  lastCommandMs = millis();
  Serial.printf("[light] %s (from %s)\n", lightOn ? "ON" : "OFF", server.client().remoteIP().toString().c_str());
  server.send(200, "application/json", stateJson());   // GPIO를 바꾼 뒤에 답한다 = C의 '켜짐 확인'
}

void handleGetLight() {
  server.send(200, "application/json", stateJson());
}

void handleRoot() {
  server.send(200, "text/plain", "ExitGuard IR light. POST /light {\"on\":true|false}, GET /light\n");
}

void connectWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);              // 절전을 끄면 응답 지연이 줄어든다
#if USE_STATIC_IP
  if (!WiFi.config(LOCAL_IP, GATEWAY, SUBNET, DNS1)) Serial.println("[wifi] static IP config failed");
#endif
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("[wifi] connecting to %s", WIFI_SSID);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 20000) {
    delay(250);
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("[wifi] connected, IP %s, RSSI %d dBm\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
  } else {
    Serial.println("[wifi] not connected yet (will keep retrying)");
  }
}

void setup() {
  Serial.begin(115200);
  pinMode(IR_PIN, OUTPUT);
  if (STATUS_LED >= 0) pinMode(STATUS_LED, OUTPUT);
  applyLight(false);                 // 켜질 때는 항상 끔
  connectWifi();
  server.on("/", HTTP_GET, handleRoot);
  server.on("/light", HTTP_POST, handlePostLight);
  server.on("/light", HTTP_GET, handleGetLight);
  server.onNotFound([]() { server.send(404, "application/json", "{\"error\":\"not_found\"}"); });
  server.begin();
  Serial.printf("[http] listening on port %u\n", HTTP_PORT);
}

void loop() {
  server.handleClient();
  uint32_t now = millis();
  if (lightOn && now - lastCommandMs >= AUTO_OFF_MS) {
    applyLight(false);
    Serial.println("[light] auto OFF (no command for AUTO_OFF_MS)");
  }
  if (now - lastWifiCheckMs >= 5000) {   // Wi-Fi가 끊기면 다시 붙는다
    lastWifiCheckMs = now;
    if (WiFi.status() != WL_CONNECTED) {
      Serial.println("[wifi] reconnecting");
      WiFi.reconnect();
    }
  }
  delay(2);
}
