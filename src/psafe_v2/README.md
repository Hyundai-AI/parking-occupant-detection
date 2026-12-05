# psafe_v2 — v2 하차 장면 요약(recap) 통신

v2 설계(트랙 2, 하차 장면 녹화 분석)에서 **노드 → C → D로 "인원 + 사진"을 전달하는 통신 경로**다.

> 2026-12-03: 아래 핵심 수정(패치)은 본 코드에 반영됐다 (`hub/recap.py` 등). 노드 분석 → 업로드 연결은 `node.py`
> (`analysis.upload`), 측면 인원 vs RGB 하차 비교는 [`docs/SIDE_EXIT_COMPARE.md`](../../docs/SIDE_EXIT_COMPARE.md).
> `patches/core_recap.patch`는 기록용이다 (지금 main에는 적용되지 않는다).

**이 패키지에 들어 있는 것은 노드 쪽 클라이언트뿐이다.** C·공통 코드(`src/psafe/common/`·`hub/`·`ui/`)는 핵심 담당 영역이라 직접 고치지 않고, 필요한 수정을 아래 [핵심 코드에 필요한 수정](#핵심-코드에-필요한-수정-담당자-반영)과 패치 파일(`patches/core_recap.patch`)로 정리했다. 녹화·분석(`RecordingSource`)과 화면 표시(`app.js`)도 이 패키지에 없다.

- 프로토콜 정의(제안): [`docs/COMM_PROTOCOL.md` §9.5](../../docs/COMM_PROTOCOL.md)
- 핵심 수정 전에는 `hub_session()`이 늘 `None`을 돌려주므로, 이 패키지를 써도 아무것도 업로드되지 않는다(안전).
- **핵심 수정 후에도 기본값 OFF.** `hub.recap.enabled: false`면 UDP 바이트·HTTP 응답·SSE JSON이 지금과 같다.
- 인원과 사진은 **화면 참고용**이다. 운행 허가는 기존 검사(DETECTING)만 쓴다.

## 전체 흐름

```
[노드]  분석 결과 ──RecapUploader.submit()──► POST /api/recap/<boot>/<session>/<node>      {"count": n}
                                             POST /api/recap/<boot>/<session>/<node>/<i>  JPEG
[C]     RecapStore (메모리, 현재 세션만) ──► SSE /api/events 의 wizard.recap
[D]     wizard.recap.photos 주소로 GET /api/recap/... ──► JPEG를 화면에 그림
[D→C]   버튼은 기존 POST /api/wizard/<action> 그대로
```

사진은 SSE에 넣지 않는다. 200 ms마다 나가는 상태 메시지를 가볍게 두고, 화면이 주소로 가져간다 (탐지 근거 사진과 같은 방식).

## 세션 (늦게 온 결과가 새 이용자 화면을 덮지 않게)

- C는 노드 기동(`Control.active`)이 `false → true`가 될 때마다 세션 번호를 1 올려 `Control.session`에 싣는다.
- **세션 키 = `(Control.boot, session)`.** C가 재시작하면 `boot`가 바뀌어 이전 결과는 모두 거부된다.
- 세션이 닫히는 때: 대기 화면 복귀(`active=false`), 관리자 초기화, 허브 종료. 닫히면 C의 사진과 인원을 모두 지운다.
- 2026-12-04 위저드 흐름에는 세션 잠금·`ADMIN_WAIT`이 없다. 관리자 호출(`ALERT`→`MANAGER`)은 시연용이며 끝나면 대기 화면으로 돌아가 세션이 닫힌다.

## 핵심 코드에 필요한 수정 (담당자 반영)

`patches/core_recap.patch`는 팀 `main` `7d2930e`(세션 잠금 PR #44 반영) 기준이며, 그대로 적용된다(`git apply --check` 확인). 적용하면 전체 테스트가 통과한다(PC, 781 passed, 10 skipped).

```bash
git apply src/psafe_v2/patches/core_recap.patch
python -m pytest -q
```

패치를 그대로 쓰지 않고 손으로 반영한다면, 파일별로 필요한 내용은 다음과 같다.

| 파일 | 수정 내용 | 이유 |
|---|---|---|
| `src/psafe/common/messages.py` | `Control`에 `session: int \| None = None` 추가. `_opt_int` 범위 검사, `session`이 있으면 `active=true` 필수. `to_dict()`는 `None`이면 키 생략. `decode()`는 Control 필드 집합이 기존 또는 기존+`session`이면 받음 | 세션 키 `(boot, session)`으로 늦게 온 이전 결과를 거부. 키 생략으로 기존 바이트 유지 |
| `src/psafe/common/verdict.py` | `WizardInfo`에 `recap: tuple[int \| None, tuple[str, ...]] \| None = None` 추가 | C가 화면 상태에 요약을 실을 자리 |
| `src/psafe/hub/config.py` | `RecapConfig(enabled=False, max_photos_per_node=4, max_photo_bytes=262144)`를 `HubConfig.recap`으로. `enabled`는 `wizard.enabled`일 때만 허용 | 기본 OFF. 트랙 1과 충돌하지 않게 `WizardConfig`와 분리 |
| `src/psafe/hub/recap.py` (새 파일) | `RecapStore`: 현재 세션 하나의 노드별 인원(0~99)·사진(JPEG, 장수·크기 제한)만 메모리 보관. 세션이 바뀌면 삭제. 사유별 카운터 | `EvidenceStore`와 같은 구조. 검사 번호가 아니라 세션 기준이라 Q1에서 지워지지 않음 |
| `src/psafe/hub/runner.py` | recap이 켜져 있으면 `active` false→true마다 세션 번호 발급(0..MAX_SEQ 순환), `active` 동안 Control에 `session` 실음, 대기 복귀·`admin_reset`·종료 시 세션 닫음. tick마다 `WizardInfo.recap`을 채움. 상태 서버에 `recap_store` 주입 | 세션은 위저드가 아니라 runner가 관리 (`wizard.py` 수정 0줄) |
| `src/psafe/ui/state_server.py` | `POST /api/recap/<boot>/<session>/<node>` (JSON `{"count": n}`), `POST/GET .../<i>` (JPEG, `no-store`). 꺼져 있으면 404. boot·세션이 현재와 다르면 409 stale | 사진은 SSE에 넣지 않고 주소로 가져감 (탐지 근거 사진과 같은 방식) |
| `src/psafe/ui/contract.py` | `RECAP_PREFIX = "/api/recap/"`, wizard 선택 필드 `recap = {"count", "photos"}` 직렬화·검증. 없으면 키 생략 | 화면이 다른 주소를 불러오지 않게 접두사 검사 |
| 테스트 | `tests/common/test_recap_messages.py`, `tests/hub/test_recap.py`, `tests/ui/test_recap_contract.py` | 기존 바이트 동일성, 세션 발급·종료, 늦은 업로드 거부, HTTP→SSE→GET 왕복, OFF 시 404 |

반영하면 `tests/node/test_recap_client.py`(지금은 `Control.session`이 없어 건너뜀)도 자동으로 실행된다.

주의:
- `session`이 실린 Control은 이전 버전 노드가 `bad_fields`로 거부한다. 켤 때는 Pi 5대를 같은 커밋으로 함께 올린다.
- 패치는 트랙 1(잠금, PR #44)이 반영된 `hub/config.py` 위에서 다시 만들었다. 이후 `hub/config.py`·`runner.py`가 바뀌면 다시 만들어야 할 수 있다.

## C 설정 (`config/field/hub_c.yaml`, 핵심 수정 후)

```yaml
hub:
  wizard:
    enabled: true          # recap은 위저드가 켜져 있어야 켤 수 있다
  recap:
    enabled: true          # 기본 false
    max_photos_per_node: 4
    max_photo_bytes: 262144
```

## 연결할 사람에게

### 1. 녹화·분석 담당 (`RecordingSource`, 트랙 2)

```python
from psafe_v2.recap_client import RecapUploader, hub_session

uploader = RecapUploader(link, "http://<C_IP>:8080/api/recap",
                         max_photos_per_node=4, max_photo_bytes=256 * 1024)
uploader.open()

# 1차 동결 (터치 → active false→true): 동결하는 순간의 세션 키를 같이 잡아 둔다
key = hub_session(link, clock.now())      # C 무응답이거나 세션이 없으면 None → 동결하지 않는다
...분석...
uploader.submit(key, count, jpegs)        # count: 0..99, jpegs: JPEG bytes 목록. 큐가 차면 False (버려짐)

uploader.close()                          # 종료 시
```

- **동결 트리거는 세션 키가 바뀌는 것으로 본다.** `hub_session()` 값이 이전과 달라지면 새 이용자다. `active`의 false→true만 보면 짧은 대기 패킷이 유실됐을 때 놓친다.
- **2차 동결(Q1 예 → DETECTING)은 `link.request(now).key`(`(C boot, confirm_id)`)가 바뀌는 것으로 본다.** `None → int` 전이만 보면 패킷 하나가 빠질 때 놓친다.
- 업로더는 요청을 보내기 직전마다 세션 키를 다시 확인한다. 그 사이 세션이 바뀌었으면 보내지 않는다(`counts["stale"]`).
- `hub_session()`은 `NodeLink` 내부(`_lock`, `_tracker`)를 읽는다. `psafe/node`를 수정하지 않기 위해서다. NodeLink 내부가 바뀌면 `tests/node/test_recap_client.py`가 깨져서 알려 준다.
- 인원을 여러 카메라에서 합치는 일은 C가 한다(측면 노드 값의 **합**, 12-04: 최댓값이면 양쪽 하차를 한쪽만 센다). 노드는 자기 카메라의 값만 보낸다.

### 2. 화면 담당 (`web/screen/app.js`)

SSE 상태의 `wizard`에 선택 필드 `recap`이 온다. 세션이 열려 있지 않으면 키가 없다.

```json
"wizard": {
  "step": "Q1", "...": "...",
  "recap": { "count": 2, "photos": ["/api/recap/1a2b3c4d/7/A/0", "/api/recap/1a2b3c4d/7/B/0"] }
}
```

- `count`: 정수 또는 `null`(아직 받은 인원이 없음). 0은 "0명 받음"이고 `null`과 다르다.
- `photos`: 각 주소로 `GET`하면 JPEG가 온다. **`/api/recap/`으로 시작하는 주소만 그린다**(`EVIDENCE_PREFIX` 검사와 같게, `RECAP_PREFIX`).
- 지금 `app.js`는 모르는 필드를 무시하므로 이 필드가 와도 깨지지 않는다. 그리는 코드는 탐지 근거 사진을 그리는 부분(`app.js`의 `EVIDENCE_STEPS` 부근)과 같은 형태로 만들면 된다.
- 어느 단계에서 보여 줄지(Q1 제안)와 문구는 팀이 정한다. 검토 의견: "최소 N명"은 행인·오탐이 섞일 수 있어 보장된 하한이 아니다. "참고 사진(누락 가능) — 동승자와 뒷좌석을 직접 확인하세요" 같은 문구를 권한다.

## 확인한 것과 남은 것

- 이 브랜치(클라이언트만): PC 전체 테스트 통과. `tests/node/test_recap_client_compat.py`가 핵심 수정 전 동작(`hub_session()` = `None`)을 확인한다.
- 패치 적용 상태(`7d2930e` 기준): PC 전체 테스트 781 passed, 10 skipped (실제 HTTP 업로드 → SSE → GET 왕복 포함).
- **아직 안 한 것:** 핵심 코드 반영(담당자), 실제 Pi에서 실행, `RecordingSource` 연결, `app.js` 표시, 현장 설정에서 켜기.
- `session`이 실린 Control은 이 코드 이전 버전 노드가 `bad_fields`로 거부한다. 켤 때는 Pi 5대를 같은 커밋으로 함께 올린다(기존 프로토콜 운용 규칙과 같다).
