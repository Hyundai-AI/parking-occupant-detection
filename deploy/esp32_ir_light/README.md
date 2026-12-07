# ESP32 적외선 조명 컨트롤러

> 현장에서는 설치 위치의 2.4 GHz 신호가 약해 접속이 유지되지 않아, 같은 규격의 **조명 Pi(E, rpi-lhs5979)**로 바꿨다(2026-12-07). 조명 Pi 안내는 [deploy/pi_light](../pi_light/README.md). 이 펌웨어는 참고용으로 둔다.

Pi C가 검사(ANALYZING) 직전에 적외선 조명을 켜고, 결과가 나오면 끈다. ESP32는 C의 HTTP 요청을 받아 GPIO를 바꾸고, 바뀐 상태를 응답으로 돌려준다. 규격은 `docs/COMM_PROTOCOL.md` §9.6, C 쪽 코드는 `src/psafe/hub/light.py`.

## 흐름

1. D 화면 터치 2(또는 Q1 '하차했습니다') → C: `POST http://<ESP32>/light {"on":true}`
2. ESP32: GPIO 켬 → 200 `{"on":true,...}` (이 응답이 '켜짐 확인')
3. C: 확인 뒤 0.5초 기다렸다가 A·B에 분석 요청 (3초)
4. 결과(SAFE·경고·관리자 호출) → C: `POST /light {"on":false}`
5. 10초 안에 켜짐 확인이 없으면 C는 분석하지 않고 대기 화면으로 돌아가고, D에 "적외선 조명이 켜지지 않아 시스템 점검이 필요합니다!" 배너가 뜬다.

ESP32는 켬 뒤 30초 동안 새 명령이 없으면 스스로 끈다 (C가 죽어도 계속 켜져 있지 않게).

## 배선

ESP32 GPIO는 3.3 V·수 mA라 적외선 조명을 직접 켤 수 없다. 스위치 소자를 거친다.

| 방식 | 연결 |
|---|---|
| 로직 레벨 N-MOSFET (예: IRLZ44N) | GPIO26 → 220 Ω → 게이트, 게이트–GND 10 kΩ. 드레인 → 조명 (−), 조명 (+) → 조명 전원 (+), 소스 → GND. 조명 전원 GND와 ESP32 GND 공통 |
| 릴레이 모듈 (3.3 V 입력 가능) | GPIO26 → IN, 3V3/5V → VCC, GND → GND. 조명 전원을 COM–NO에. 모듈이 LOW에서 켜지면 코드의 `ACTIVE_HIGH = false` |

## 올리기 (Arduino IDE)

1. 보드 매니저에서 **esp32 by Espressif Systems** 설치, 보드 **ESP32 Dev Module** 선택
2. `esp32_ir_light.ino`를 열고 맨 위 설정을 고친다
   - `WIFI_SSID`, `WIFI_PASS`: Pi들이 붙은 공유기 (2.4 GHz만 됨)
   - `LOCAL_IP`, `GATEWAY`, `SUBNET`, `DNS1`: 고정 IP (예: 192.168.20.50, 공유기 DHCP 범위 밖)
   - `IR_PIN`, `ACTIVE_HIGH`: 배선에 맞게
3. 업로드 후 시리얼 모니터(115200)에서 `[wifi] connected, IP 192.168.20.50` 확인

## 시험 (Pi C에서)

```
curl -s -X POST -H 'Content-Type: application/json' -d '{"on":true}'  http://192.168.20.50/light
curl -s -X POST -H 'Content-Type: application/json' -d '{"on":false}' http://192.168.20.50/light
curl -s http://192.168.20.50/light
```

각각 `{"on":true,...}`, `{"on":false,...}`가 오고 조명이 켜졌다 꺼지면 된다.

## C에 연결

C의 `config/field/hub_c.yaml`:

```yaml
  light:
    url: http://192.168.20.50     # ESP32 IP
    confirm_timeout_s: 10.0
```

`psafe` 시작 로그에 `IR light: ESP32 http://192.168.20.50 (confirm timeout 10.0s)`가 나오고, 분석할 때 `IR light on confirmed by ESP32`가 찍히면 연결된 것이다. `url: null`로 두면 조명 없이 예전처럼 바로 분석한다.
