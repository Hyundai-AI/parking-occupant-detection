// 이용자 안내 화면 (Pi D). 규격: docs/UI_SCREEN.md (상태 JSON v1), 구현 참고: src/psafe/ui/contract.py, client.py
//
// 이 화면은 판정하지 않는다 (UI_SCREEN §4 화면 규칙 1).
//   - display 블록(level · color · title · message · action)만 그린다.
//   - verdict.kind · nodes로 색·문구를 다시 계산하지 않는다 (nodes는 ?debug=1 표시용).
// 스스로 정하는 것은 안전 쪽 하나뿐이다 (규칙 2·3·6·7):
//   - 첫 메시지 전 / 1초 넘게 새 메시지 없음 / 버전 불일치 / 규격 위반 -> 빨간 "확인할 수 없습니다"
//   - 같은 연결 안에서 seq가 줄면 버린다. 다시 연결되면 seq를 잊는다 (C가 재시작하면 0부터).
// SOS('관리자 호출')는 막는 쪽으로만 동작한다 (§5). 버튼은 어느 화면에서든 맨 위에 보이고, 누르면 확인 창 없이 바로 보낸다 (2026-12-08).
// 터치 위저드(msg.wizard, docs/SCENARIOS.md): 화면은 C가 보낸 wizard.actions의 버튼만 그리고, 누르면
// 그때 화면에 있던 wizard.token과 함께 POST /api/wizard/<action>로 보낸다. 단계를 바꾸는 것은 C뿐이다:
// 화면은 응답을 보고 스스로 단계를 바꾸지 않고, 바뀐 상태가 /api/events로 돌아와야 다시 그린다.
// 화면 배치는 단계로 고른다: STANDBY = 로고 대기 화면 + 캐릭터(아무 곳이나 눌러 시작), STANDBY 인사 화면(reason welcome) = 안내 문구 +
// 큰 'AI 분석 시작' 버튼(아무 곳이나 눌러도 시작), ANALYZING = 로고 + 로딩 + 캐릭터, SAFE = 왼쪽 결과(캐릭터) · 오른쪽 큰 '차량 번호 입력' 버튼 (좌우 분할),
// WARNING = "경고!" 경고 카드 + 감지 사진 + '하차했습니다', INBOUND(번호 입력) = 차량 번호 키패드, 입고 진행 안내 = 상태 카드(캐릭터 없음),
// 그 밖 = 상태 카드 + 버튼. 문구는 모두 C의 display 블록 그대로다 (버튼 위 안내 문구·버튼 문구·키패드만 화면에 둔다). 제목이 "경고!"로 시작하면 그 낱말만 크게 떼어 그린다.

(function () {
  "use strict";

  // ---- 규격 상수 (contract.py와 같아야 한다) ---------------------------------
  const VERSION = 1;
  const STALE_MS = 1000;                         // 이보다 오래 소식이 없으면 빨간 표시
  const LEVEL_COLORS = { IDLE: "green", WARNING: "yellow", BLOCKED: "red", OFF: "off" };
  const ACTIONS = [null, "check_inside", "call_admin"];
  const KINDS = ["EMPTY", "OCCUPIED", "CHECKING", "UNKNOWN"];
  const ROLES = ["interior", "exterior"];
  const SEVERITY = { off: 0, green: 0, yellow: 1, red: 2 };
  const WIZARD_STEPS = ["STANDBY", "ANALYZING", "SAFE", "INBOUND", "WARNING",
                        "ALERT", "MANAGER"];
  const WIZARD_ACTIONS = ["start", "analyze", "exited", "proceed", "inbound", "sos", "admin_reset"];
  const WIZARD_GREEN = ["SAFE", "INBOUND"];
  const WIZARD_OFF = ["STANDBY"];
  // STANDBY 안의 인사 화면 (터치 1 뒤, C의 wizard.reason = "welcome"). 단계는 STANDBY 그대로다
  function isGreeting(w) { return !!w && w.step === "STANDBY" && w.reason === "welcome"; }
  const NODE_NAMES = { A: "실내 카메라 A", B: "실내 카메라 B", RGB: "외부 카메라" };   // 화면에 쓰는 카메라 이름 (node 테스트에서도 쓰므로 위쪽에 둔다)
  const EVIDENCE_PREFIX = "/api/evidence/";          // contract.py EVIDENCE_PREFIX와 같다
  const RECAP_PREFIX = "/api/recap/";                // contract.py RECAP_PREFIX와 같다

  // 위저드 버튼 문구 (어떤 버튼을 그릴지는 C가 wizard.actions로 정한다). 고령자도 읽기 쉽게 짧고 크게 (DEC-006)
  // inbound(입고)는 번호 키패드가 따로 그린다 (INBOUND 화면). icon: 버튼 글자 앞(위)에 그리는 아이콘 (index.html의 symbol)
  const WIZARD_LABELS = {
    start: { text: "시작하기", cls: "btn-go" },
    analyze: { text: "AI 분석 시작", cls: "btn-go", icon: "i-scan" },
    proceed: { text: "차량 번호 입력", cls: "btn-go", icon: "i-car" },
    exited: { text: "하차했습니다", cls: "btn-go", icon: "i-idle" },
  };
  const WIZARD_LABEL_BY_STEP = {};
  // 버튼 위 안내 (인사 화면에서만)
  const GREETING_PROMPT = "화면을 터치하면 잔류인원 감지 AI 분석을 시작합니다";

  // 요청 행동 표시 문구 (UI_SCREEN §3.1 display.action 표). 행동을 "할지"는 C가 정하고, 화면은 그림만 고른다.
  const ACTION_LOOKS = {
    check_inside: { icon: "i-car", title: "차량 내부 확인", message: "뒷좌석까지 확인해 주세요." },
    call_admin: { icon: "i-phone", title: "관리자 확인 대기", message: "관리자가 확인한 뒤 안내합니다." },
  };

  // 화면이 스스로 띄우는 빨간 표시 (판정 Pi의 메시지가 없거나 믿을 수 없을 때)
  const LOCAL_FAULTS = {
    connecting: { tag: "연결 중", message: "판정 장치에 연결하는 중입니다." },
    link_lost: { tag: "화면 연결 끊김", message: "판정 장치와 연결이 끊겼습니다. 잠시 기다려 주세요." },
    version: { tag: "화면 버전 불일치", message: "화면과 판정 장치의 버전이 맞지 않습니다. 관리자에게 문의해 주세요." },
    bad_message: { tag: "잘못된 상태 정보", message: "판정 장치의 정보를 확인할 수 없습니다. 잠시 기다려 주세요." },
  };

  // ---- 규격 검사 (contract.check와 같은 규칙) -------------------------------
  // 통과하면 null, 아니면 사유 문자열. 버전 불일치는 "version"으로 따로 돌려준다.
  function validate(m) {
    if (m === null || typeof m !== "object" || Array.isArray(m)) return "not an object";
    if (m.v !== VERSION) return "version";
    if (!Number.isInteger(m.seq) || m.seq < 0) return "seq";
    const d = m.display, s = m.signal, v = m.verdict;
    if (!d || typeof d !== "object") return "display";
    if (!(d.level in LEVEL_COLORS)) return "display.level";
    if (d.color !== LEVEL_COLORS[d.level]) return "display.color does not match level";
    if (typeof d.title !== "string" || typeof d.message !== "string") return "display.title/message";
    if (!ACTIONS.includes(d.action)) return "display.action";
    if (!s || typeof s !== "object") return "signal";
    if (s.light !== d.color) return "signal.light does not match display.color";
    if (typeof s.permit !== "boolean") return "signal.permit";
    if (!v || !KINDS.includes(v.kind)) return "verdict.kind";
    if (s.light === "green" && v.kind !== "EMPTY") return "green is only allowed with verdict EMPTY";
    if (s.permit && !(s.light === "green" && v.kind === "EMPTY")) return "permit only with green and EMPTY";
    if (m.nodes !== undefined) {
      if (!Array.isArray(m.nodes)) return "nodes";
      for (const n of m.nodes) if (!n || !ROLES.includes(n.role)) return "nodes.role";
    }
    const w = m.wizard;
    if (w !== undefined && w !== null) {
      if (typeof w !== "object" || Array.isArray(w)) return "wizard";
      if (!WIZARD_STEPS.includes(w.step)) return "wizard.step";
      if (!Number.isInteger(w.token) || w.token < 0) return "wizard.token";
      if (!Array.isArray(w.actions) || !w.actions.every((a) => WIZARD_ACTIONS.includes(a))) return "wizard.actions";
      if (s.light === "green" && !WIZARD_GREEN.includes(w.step)) return "green only in wizard SAFE/INBOUND";
      if (s.permit && w.step !== "INBOUND") return "permit only in wizard INBOUND";
      if (w.plate !== undefined && w.plate !== null && (w.step !== "INBOUND" || typeof w.plate !== "string")) return "wizard.plate";
      if (w.evidence !== undefined && (!Array.isArray(w.evidence) ||
          !w.evidence.every((u) => typeof u === "string" && u.startsWith(EVIDENCE_PREFIX)))) return "wizard.evidence";
      if (w.exit_count !== undefined && w.exit_count !== null &&
          !(Number.isInteger(w.exit_count) && w.exit_count >= 0)) return "wizard.exit_count";
      if (w.exit_gap !== undefined && w.exit_gap !== null &&
          !(Number.isInteger(w.exit_gap) && w.exit_gap >= 1)) return "wizard.exit_gap";
      if (w.recap !== undefined && w.recap !== null) {
        const r = w.recap;
        if (typeof r !== "object" || Array.isArray(r)) return "wizard.recap";
        if (r.count !== null && !(Number.isInteger(r.count) && r.count >= 0 && r.count <= 99)) return "wizard.recap.count";
        if (!Array.isArray(r.photos) ||
            !r.photos.every((u) => typeof u === "string" && u.startsWith(RECAP_PREFIX))) return "wizard.recap.photos";
      }
    }
    if (s.light === "off" && !(w && WIZARD_OFF.includes(w.step))) return "light off only in wizard STANDBY";
    return null;
  }

  // 수신 상태. client.py의 StateReceiver와 같은 규칙.
  function createReceiver(now) {
    const r = { msg: null, at: null, lastSeq: null, fresh: true, fault: null, counts: { ok: 0, old_seq: 0, bad: 0 } };
    r.newConnection = function () { r.fresh = true; };
    r.feed = function (text) {
      let m;
      try { m = JSON.parse(text); } catch (e) { r.fault = "bad_message"; r.counts.bad++; return false; }
      const why = validate(m);
      if (why) {
        r.fault = why === "version" ? "version" : "bad_message";
        r.counts.bad++;
        if (typeof console !== "undefined") console.warn("[screen] 규격 위반:", why);
        return false;
      }
      if (!r.fresh && r.lastSeq !== null && m.seq <= r.lastSeq) { r.counts.old_seq++; return false; }
      r.msg = m; r.at = now(); r.lastSeq = m.seq; r.fresh = false; r.fault = null; r.counts.ok++;
      return true;
    };
    // 지금 그릴 것: { kind: "message", msg } 또는 { kind: "fault", reason }
    r.current = function () {
      if (r.fault) return { kind: "fault", reason: r.fault };
      if (r.msg === null) return { kind: "fault", reason: "connecting" };
      if (now() - r.at > STALE_MS) return { kind: "fault", reason: "link_lost" };
      return { kind: "message", msg: r.msg };
    };
    return r;
  }

  // ---- SOS 요청 (UI_SCREEN §5). 3초 안에 성공 응답이 없으면 실패로 본다 ---------------------
  // AbortSignal.timeout은 Chrome 103+라서 Pi의 QtWebEngine 5.15(Chromium 87)에는 없다.
  // AbortController(Chrome 66+)로 직접 끊고, fetch가 signal을 무시하더라도 Promise.race로
  // 3초 뒤에는 반드시 결과가 나오게 한다 (응답 본문 읽기가 멈춰도 마찬가지).
  const SOS_TIMEOUT_MS = 3000;
  function requestSos(fetchFn, timeoutMs) {
    return postJson(fetchFn, "/api/sos", {}, timeoutMs).then((r) => ({ ok: r.ok, reason: r.reason }));
  }

  // ---- 위저드 버튼 (POST /api/wizard/<action>). 결과: { ok, accepted, reason } ----------------
  //   ok=false        보내지 못함 (네트워크 · 시간 초과 · HTTP 오류) -> 화면에 "다시 눌러 주세요"
  //   accepted=false  C가 무시함 (이미 화면이 바뀐 뒤의 입력 등) -> 아무것도 하지 않는다 (새 상태가 곧 온다)
  const WIZARD_TIMEOUT_MS = 3000;
  // extra: 동작에 붙는 값 (inbound의 { plate }). 차량 번호는 화면·C 어디에도 기록하지 않는다
  function requestWizard(fetchFn, action, token, timeoutMs, extra) {
    return postJson(fetchFn, "/api/wizard/" + encodeURIComponent(action), Object.assign({ token: token }, extra || {}), timeoutMs)
      .then((r) => ({ ok: r.sent, accepted: r.ok, reason: r.reason }));
  }

  // 그릴 버튼 목록 [{ action, text, cls, icon }]. 안전 쪽 빨간 표시(fault: 연결 끊김 등)일 때는 버튼을 그리지 않는다 (I7)
  function wizardButtons(cur) {
    if (!cur || cur.kind !== "message" || !cur.msg.wizard) return [];
    const w = cur.msg.wizard;
    const over = WIZARD_LABEL_BY_STEP[w.step] || {};
    return w.actions.filter((a) => WIZARD_LABELS[a]).map((a) => ({
      action: a, text: over[a] || WIZARD_LABELS[a].text, cls: WIZARD_LABELS[a].cls, icon: WIZARD_LABELS[a].icon || null,
    }));
  }

  // timeoutMs 안에 반드시 결과가 나오는 JSON POST.
  // { ok: 2xx이고 accepted === true, sent: 2xx 응답을 받음, reason }
  function postJson(fetchFn, path, bodyObj, timeoutMs) {
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    let timer = null;
    const timeout = new Promise((resolve) => {
      timer = setTimeout(() => {
        if (ctrl) ctrl.abort();
        resolve({ ok: false, sent: false, reason: "timeout" });
      }, timeoutMs);
    });
    const attempt = (async () => {
      try {
        const res = await fetchFn(path, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(bodyObj),
          signal: ctrl ? ctrl.signal : undefined,
        });
        const body = await res.json().catch(() => ({}));
        const ok = res.ok && body.accepted === true;
        return { ok, sent: res.ok, reason: ok ? "" : body.reason || `HTTP ${res.status}` };
      } catch (e) {
        return { ok: false, sent: false, reason: "network" };
      }
    })();
    return Promise.race([attempt, timeout]).then((r) => { clearTimeout(timer); return r; });
  }

  // 화면 아무 곳이나 눌렀을 때 보낼 동작: 대기 로고 화면(STANDBY) = start(터치 1), 인사 화면(STANDBY, reason welcome) = analyze(터치 2).
  // { action, token } 또는 null (그 밖의 단계 · 연결 끊김). 단계를 바꾸는 것은 여전히 C다 (동작을 보낼 뿐)
  function tapAction(cur) {
    if (!cur || cur.kind !== "message" || !cur.msg.wizard) return null;
    const w = cur.msg.wizard;
    const action = w.step !== "STANDBY" ? null : (isGreeting(w) ? "analyze" : "start");
    return action && w.actions.includes(action) ? { action: action, token: w.token } : null;
  }

  // 화면 배치: "idle"(로고 대기) | "welcome"(큰 분석 시작 버튼 하나) | "loading"(분석 중) |
  //           "safe"(사람 없음: 결과와 차량 번호 입력 버튼 좌우 분할) | "warning"(사람 감지 경고 + 하차했습니다) |
  //           "inbound"(차량 번호 입력) | "card"(그 밖, 연결 끊김 등 빨간 표시 포함)
  function layoutOf(cur) {
    const w = cur && cur.kind === "message" ? cur.msg.wizard : null;
    if (!w) return "card";
    if (isGreeting(w)) return "welcome";
    if (w.step === "STANDBY") return "idle";
    if (w.step === "ANALYZING") return "loading";
    if (w.step === "SAFE") return "safe";
    if (w.step === "WARNING") return "warning";
    if (w.step === "INBOUND" && w.actions.includes("inbound")) return "inbound";
    return "card";
  }

  // 상태 카드에 세우는 캐릭터 그림 (web/screen/assets, 현대 AI Insight Campus 캐릭터). 없으면 null = 큰 아이콘을 그린다.
  // 대기 로고 화면(오른쪽 아래 두 캐릭터)과 분석 중(노트북 캐릭터)은 index.html에 고정으로 둔다
  function mascotOf(cur) {
    const w = cur && cur.kind === "message" ? cur.msg.wizard : null;
    if (!w) return null;
    if (w.step === "SAFE") return "assets/mascot_wave.png";                                   // 사람 없음: 손 흔들기
    return null;
  }

  // 제목이 "경고!"로 시작하면 그 낱말을 따로 크게 그린다 (사람 감지 경고 화면). { kicker, title }
  function splitKicker(title) {
    const m = /^(경고!)\s*(.*)$/.exec(title || "");
    return m && m[2] ? { kicker: m[1], title: m[2] } : { kicker: "", title: title || "" };
  }

  // ---- 차량 번호 키패드 (INBOUND) -------------------------------------------------
  // 형식: 숫자 2~3자리 + 한글 1자 + 숫자 4자리 (예: 12가3456, 123가4567). C도 같은 형식만 받는다 (hub/wizard.py)
  const PLATE_LETTERS = ["가", "나", "다", "라", "마", "거", "너", "더", "러", "머",
                         "버", "서", "어", "저", "고", "노", "도", "로", "모", "보",
                         "소", "오", "조", "구", "누", "두", "루", "무", "부", "수",
                         "우", "주", "아", "바", "사", "자", "배", "하", "허", "호"];
  const PLATE_RE = /^[0-9]{2,3}[가-힣][0-9]{4}$/;
  function validPlate(p) { return typeof p === "string" && PLATE_RE.test(p); }
  // 지금 입력(plate) 뒤에 key를 붙일 수 있는가. 형식을 벗어나는 입력은 키를 막아 아예 만들 수 없게 한다
  function plateKeyAllowed(plate, key) {
    const m = /^([0-9]*)([가-힣]?)([0-9]*)$/.exec(plate);
    if (!m) return false;
    const [, head, letter, tail] = m;
    if (/^[0-9]$/.test(key)) return letter ? tail.length < 4 : head.length < 3;
    if (PLATE_LETTERS.includes(key)) return !letter && head.length >= 2;
    return false;
  }

  // 대기 화면의 시스템 상태 표시: 카메라 노드가 모두 응답하는지 (휴면 중에도 보고는 계속 온다)
  function idleHealth(msg) {
    const dead = (msg.nodes || []).filter((n) => !n.alive).map((n) => n.name);
    return dead.length
      ? { ok: false, pill: "CAMERA CHECK NEEDED", text: "카메라 점검 필요 (" + dead.join(", ") + " 무응답)" }
      : { ok: true, pill: "TOWER SYSTEM READY", text: "정상 가동 중" };
  }

  function wizardPrompt(cur) {
    if (!cur || cur.kind !== "message" || !cur.msg.wizard) return "";
    return isGreeting(cur.msg.wizard) ? GREETING_PROMPT : "";
  }

  // 적외선 조명(조명 Pi)이 켜지지 않아 분석하지 못하고 대기로 돌아왔을 때 (C의 wizard.reason = "light_failed", 2026-12-07).
  // 대기 화면에 점검 배너를 띄운다. 다음 터치(start)나 관리자 초기화로 reason이 바뀌면 사라진다
  const LIGHT_FAILED_TEXT = "적외선 조명이 켜지지 않아 시스템 점검이 필요합니다!";
  function lightFailed(w) { return !!w && w.step === "STANDBY" && w.reason === "light_failed"; }


  // RGB 하차 인원 (C의 hub/exit_count.py, 표시 전용). 모르면(null·없음) 아무것도 쓰지 않는다: "모름"은 0명이 아니다
  const EXIT_COUNT_STEPS = ["SAFE", "WARNING", "ALERT", "MANAGER"];   // + STANDBY 인사 화면
  function exitCountText(w) {
    if (!w || !(EXIT_COUNT_STEPS.includes(w.step) || isGreeting(w)) || !Number.isInteger(w.exit_count) || w.exit_count < 0) return "";
    const text = `출입문 하차 감지 ${w.exit_count}명 (참고)`;   // "확인"은 판정처럼 읽힌다: 참고 정보임을 밝힌다
    // 측면이 본 인원 > 하차 인원 (C의 runner._attach_exit_gap): 남은 사람이 있을 수 있음. 같거나 적어도 "모두 내림"은 아니다
    if (Number.isInteger(w.exit_gap) && w.exit_gap >= 1 && w.recap && Number.isInteger(w.recap.count)) {
      return `${text} · 측면 카메라에 ${w.recap.count}명 보임: 차 안을 다시 살펴 주세요`;
    }
    return text;
  }

  // 탐지 근거 사진: 사람 감지 경고·관리자 호출 화면에서만 그린다. 주소는 validate가 이미 C의 /api/evidence/로 제한했다
  const EVIDENCE_STEPS = ["WARNING", "ALERT"];   // 관리자 호출 완료(MANAGER)에는 사진을 두지 않는다
  function wizardEvidence(w) {
    if (!w || !EVIDENCE_STEPS.includes(w.step) || !Array.isArray(w.evidence)) return [];
    return w.evidence.filter((u) => typeof u === "string" && u.startsWith(EVIDENCE_PREFIX));
  }

  // 사진 주소 "/api/evidence/<검사번호>/<노드>/<번호>"에서 검사 번호와 카메라를 읽는다. 배너는 검사 번호마다 한 번 연다
  function evidenceInfo(urls) {
    const cids = new Set(), nodes = [];
    for (const u of urls || []) {
      const m = /^\/api\/evidence\/(\d+)\/([^/]+)\/\d+$/.exec(u);
      if (!m) continue;
      cids.add(m[1]);
      if (!nodes.includes(m[2])) nodes.push(m[2]);
    }
    return cids.size ? { cid: [...cids].join(","), nodes } : null;
  }

  const api = { validate, createReceiver, requestSos, requestWizard, wizardButtons, wizardEvidence, evidenceInfo, exitCountText, tapAction,
                validPlate, plateKeyAllowed, PLATE_LETTERS,
                layoutOf, splitKicker, mascotOf, wizardInfoText, idleHealth, wizardPrompt, lightFailed, LIGHT_FAILED_TEXT, STALE_MS, VERSION, SOS_TIMEOUT_MS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;   // node 테스트용
  if (typeof document === "undefined") return;
  window.PSafeScreen = api;

  // ===========================================================================
  // 여기부터 브라우저
  // ===========================================================================
  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(location.search);
  const DEMO = params.has("demo");
  const DEBUG = params.has("debug");
  let sosPending = false;                             // 관리자 호출 요청을 보내는 중 (연타 방지)
  const modalTimers = {};                            // 모달 자동 닫힘 (첫 그리기에서 closeModal을 불러도 되게 맨 앞에 둔다)
  const now = () => performance.now();
  const rx = createReceiver(now);

  // ---- 화면 멈춤 감시 (규칙 2를 화면 JS 자신에게도 적용) -------------------------
  // render()가 끝까지 돌 때마다 beat()를 부른다. render가 예외로 매번 멈추거나 JS가 얼면 beat가 끊긴다.
  //   * #frozen 덮개: beat마다 CSS 애니메이션을 다시 시작한다. 1.5초 넘게 끊기면 빨간 덮개가 드러난다
  //     (style.css). Chromium --kiosk로 띄워 실행기 감시가 없을 때도 동작한다.
  //   * renderAgeMs(): 실행기(deploy/pi_d/app_kiosk.py)가 1초마다 물어본다. 응답이 없거나 오래됐으면
  //     실행기가 빨간 대체 화면으로 바꾸고 다시 불러온다.
  let lastRenderOk = null;
  let beatPhase = false;
  function beat() {
    lastRenderOk = now();
    const f = $("frozen");
    if (f) {
      beatPhase = !beatPhase;
      f.className = beatPhase ? "frozen wd-a" : "frozen wd-b";   // 애니메이션 이름이 바뀌면 처음부터 다시 시작
    }
  }
  api.renderAgeMs = () => (lastRenderOk === null ? -1 : now() - lastRenderOk);

  // ---- 1024x600 기준 화면을 실제 디스플레이에 맞춤 ----------------------------
  const BASE_W = 1024, BASE_H = 600;
  function fitToScreen() {
    const W = window.innerWidth, H = window.innerHeight, root = $("root");
    if (!W || !H || !root) return;
    const sx = W / BASE_W, sy = H / BASE_H;
    if (Math.abs(sx / sy - 1) < 0.10) {              // 비율이 비슷하면 꽉 채움 (800x480 등)
      root.style.left = "0px"; root.style.top = "0px";
      root.style.transform = `scale(${sx}, ${sy})`;
    } else {                                         // 많이 다르면 비율 유지 + 가운데
      const s = Math.min(sx, sy);
      root.style.left = (W - BASE_W * s) / 2 + "px"; root.style.top = (H - BASE_H * s) / 2 + "px";
      root.style.transform = `scale(${s})`;
    }
  }
  window.addEventListener("resize", fitToScreen);
  fitToScreen();

  // ---- 그리기 --------------------------------------------------------------
  let lastKey = "";
  let lastColor = "red";

  function setIcon(svgId, symbol) { $(svgId).firstElementChild.setAttribute("href", "#" + symbol); }

  function render() {
    const cur = rx.current();
    let color, icon, tag, title, message, action;
    if (cur.kind === "fault") {
      const f = LOCAL_FAULTS[cur.reason] || LOCAL_FAULTS.bad_message;
      color = "red"; icon = "i-blocked"; tag = f.tag; title = "확인할 수 없습니다"; message = f.message; action = null;
    } else {
      const d = cur.msg.display;
      color = d.color; icon = { green: "i-idle", yellow: "i-warning", red: "i-blocked", off: "i-idle" }[color];
      tag = ""; title = d.title; message = d.message; action = d.action;
    }

    const key = [color, tag, title, message, action].join("|");
    if (key !== lastKey) {
      lastKey = key;
      $("root").className = "lv-" + color;            // 배치 클래스(lay-*)는 renderLayout이 다시 붙인다
      const k = splitKicker(title);
      setIcon("status-icon", k.kicker ? "i-warning" : icon);
      setIcon("status-mascot-badge", icon);
      $("status-tag").textContent = tag;
      $("status-kicker").textContent = k.kicker;
      $("status-title").textContent = k.title;
      $("status-message").textContent = message;
      const a = action ? ACTION_LOOKS[action] : null;
      $("card-action").hidden = !a;
      if (a) {
        setIcon("action-icon", a.icon);
        $("action-title").textContent = a.title;
        $("action-message").textContent = a.message;
      }
      // 화면이 바뀐 순간 기록 (실행기 --timing이 시각과 함께 출력 -> 음성·LED와 시차 측정)
      if (typeof console !== "undefined") console.info(`[screen] ${color} ${title}${tag ? " (" + tag + ")" : ""}`);
      // 더 엄격한 쪽으로 바뀌면 도움말을 닫아 상태가 가려지지 않게 한다
      if (SEVERITY[color] > SEVERITY[lastColor]) closeModal("modal-help");
      lastColor = color;
    }

    // 살아 있음 표시 (규칙 4)
    let live;
    if (cur.kind === "fault" && cur.reason !== "link_lost") {
      live = (LOCAL_FAULTS[cur.reason] || LOCAL_FAULTS.bad_message).tag;
    } else {
      const age = (now() - rx.at) / 1000;
      live = `마지막 갱신 ${age < 1 ? "방금" : Math.floor(age) + "초 전"}`;
    }
    $("live-text").textContent = live;

    renderLayout(cur, title, message);
    renderWizard(cur);
    if (DEBUG) renderNodes(cur.kind === "message" ? cur.msg : null);
    beat();                                          // 끝까지 그렸을 때만 (중간에 예외가 나면 beat 없음)
  }

  // ---- 배치: 대기 화면 / 로딩 / 카드 ------------------------------------------------
  function renderLayout(cur, title, message) {
    const layout = layoutOf(cur);
    $("idle-view").hidden = layout !== "idle";
    $("card-loading").hidden = layout !== "loading";
    $("card-status").hidden = layout === "loading" || layout === "inbound" || layout === "welcome";
    $("root").classList.toggle("lay-welcome", layout === "welcome");   // 상태 카드 없이 안내 문구와 큰 분석 시작 버튼만 가운데로
    const mascot = layout === "card" || layout === "safe" ? mascotOf(cur) : null;
    $("status-mascot").hidden = !mascot;
    $("card-status").classList.toggle("has-mascot", !!mascot);       // 캐릭터가 있으면 큰 아이콘 대신 캐릭터 + 작은 아이콘 배지
    if (mascot && $("status-mascot-img").getAttribute("src") !== mascot) $("status-mascot-img").setAttribute("src", mascot);
    $("root").classList.toggle("lay-safe", layout === "safe");         // 결과(왼쪽)와 차량 번호 입력 버튼(오른쪽) 좌우 분할
    $("root").classList.toggle("lay-warning", layout === "warning");   // 경고 카드 + 사진, 아래 큰 하차했습니다
    if (layout === "warning") $("card-action").hidden = true;          // 요청 사항 카드(문구 중복)는 두지 않는다
    if (layout === "loading") {
      $("card-action").hidden = true;
      $("loading-title").textContent = title;
      $("loading-message").textContent = message;
    }
    if (layout === "inbound") {
      $("card-action").hidden = true;
      $("inbound-title").textContent = title;
      $("inbound-message").textContent = message;
    }
    renderInbound();
    if (layout === "idle") {
      const h = idleHealth(cur.msg);
      const lf = lightFailed(cur.msg.wizard);
      $("idle-title").textContent = title;           // C의 display.title ("멈춰 시스템")
      $("idle-hint-text").textContent = message.replace(/[.。]$/, "");
      $("idle-alert").hidden = !lf;
      $("idle-alert-text").textContent = LIGHT_FAILED_TEXT;
      $("idle-pill").classList.toggle("warn", !h.ok || lf);
      $("idle-pill-text").textContent = lf ? "IR LIGHT CHECK NEEDED" : h.pill;
      $("idle-health").classList.toggle("warn", !h.ok);
      $("idle-health-text").textContent = h.text;
    }
  }

  // ---- 위저드 패널 -------------------------------------------------------------
  // 버튼은 (단계, token, 버튼 목록, 안내 문구)가 바뀔 때만 다시 만든다. 누른 뒤 응답을 기다리는 동안에는 모두 막는다.
  let wizKey = "", evidKey = "", wizPending = false, wizNoticeTimer = null;

  function wizardInfoText(w) {
    if (w.step === "ANALYZING") return `분석 ${Math.min(w.failures + 1, w.max_retries)}/${w.max_retries}회차`;
    const parts = [];
    const exited = exitCountText(w);
    if (exited) parts.push(exited);
    if (w.occupied_nodes && w.occupied_nodes.length) parts.push("감지: " + w.occupied_nodes.map((n) => NODE_NAMES[n] || n).join(", "));
    if (w.unknown_nodes && w.unknown_nodes.length) parts.push("확인 불가: " + w.unknown_nodes.map((n) => NODE_NAMES[n] || n).join(", "));
    // 횟수는 감지·확인 불가를 함께 센다 (1차 확인 불가 -> 2차 감지도 2회). 무엇 때문인지는 앞의 "감지:"·"확인 불가:"가 말한다
    if (w.failures > 0 && w.step !== "MANAGER") parts.push(`경고 ${w.failures}/${w.max_retries}회`);
    return parts.join(" · ");
  }

  function renderEvidence(urls) {
    const box = $("wizard-evidence");
    box.textContent = "";
    box.hidden = urls.length === 0;
    $("body").classList.toggle("has-evidence", urls.length > 0);
    for (const u of urls) {
      const img = document.createElement("img");
      img.src = u;
      img.alt = "감지된 부분 사진";
      img.addEventListener("error", () => {
        img.remove();
        box.hidden = box.children.length === 0;
        $("body").classList.toggle("has-evidence", !box.hidden);
      });
      box.appendChild(img);
    }
    renderEvidenceBanner(urls);
  }

  // ---- 사람 감지 사진 배너 ------------------------------------------------------
  // 새 감지 결과(검사 번호)의 사진이 처음 오면 자동으로 연다. 같은 검사의 사진이 늦게 더 오면 열려 있을 때만 내용을 바꾸고,
  // 닫은 뒤 다시 열지는 않는다 (작은 사진을 누르면 다시 연다). 사진이 없는 단계로 넘어가면 닫는다
  let bannerCid = "", bannerUrls = [];
  function fillEvidenceBanner(urls) {
    const info = evidenceInfo(urls);
    const names = info ? info.nodes.map((n) => NODE_NAMES[n] || n) : [];
    $("evidence-banner-text").textContent =
      (names.length ? names.join(", ") + "에서 " : "") + "사람으로 인식한 부분입니다. 차량 안을 직접 확인해 주세요.";
    const box = $("evidence-banner-photos");
    box.textContent = "";
    box.classList.toggle("many", urls.length > 2);
    for (const u of urls) {
      const m = /\/api\/evidence\/\d+\/([^/]+)\//.exec(u);
      const fig = document.createElement("figure");
      const img = document.createElement("img");
      img.src = u;
      img.alt = "사람으로 인식된 부분 사진";
      img.addEventListener("error", () => {
        fig.remove();
        if (!box.children.length) closeModal("modal-evidence");
      });
      const cap = document.createElement("figcaption");
      cap.textContent = m ? (NODE_NAMES[m[1]] || m[1]) : "";
      fig.append(img, cap);
      box.appendChild(fig);
    }
  }
  function renderEvidenceBanner(urls) {
    bannerUrls = urls;
    const info = evidenceInfo(urls);
    if (!info) { closeModal("modal-evidence"); bannerCid = ""; return; }
    if (info.cid !== bannerCid) {                    // 새 감지 결과: 자동으로 연다
      bannerCid = info.cid;
      fillEvidenceBanner(urls);
      closeModal("modal-help");
      openModal("modal-evidence");
    } else if (!$("modal-evidence").hidden) {        // 같은 검사의 늦은 사진: 열려 있으면 내용만 바꾼다
      fillEvidenceBanner(urls);
    }
  }

  function renderWizard(cur) {
    const w = cur.kind === "message" ? cur.msg.wizard : null;
    const buttons = wizardButtons(cur);
    const photos = wizardEvidence(w);
    const evid = photos.join(",");
    if (evid !== evidKey) {                          // 사진은 따로 그린다: 늦게 온 사진 때문에 버튼을 다시 만들지 않는다
      evidKey = evid;
      renderEvidence(photos);
    }
    const prompt = wizardPrompt(cur);
    const key = w ? [w.step, w.token, w.actions.join(","), wizardInfoText(w), prompt, buttons.map((b) => b.text).join(",")].join("|") : "none";
    if (key === wizKey) return;
    wizKey = key;
    hideWizardNotice();                              // 화면이 바뀌면 이전 단계의 "전송하지 못했습니다"는 지운다
    $("wizard").hidden = !w || layoutOf(cur) === "idle" || layoutOf(cur) === "inbound";   // 대기 로고 화면은 화면 전체가 시작 버튼
    if (!w) return;
    $("wizard-prompt").textContent = prompt;
    $("wizard-info").textContent = wizardInfoText(w);
    const row = $("wizard-buttons");
    row.textContent = "";
    for (const b of buttons) {
      const el = document.createElement("button");
      el.type = "button";
      el.className = "btn btn-wiz " + b.cls;
      if (b.icon) {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("class", "ic-wiz");
        svg.setAttribute("aria-hidden", "true");
        const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
        use.setAttribute("href", "#" + b.icon);
        svg.appendChild(use);
        el.appendChild(svg);
      }
      const label = document.createElement("span");
      label.textContent = b.text;
      el.appendChild(label);
      el.disabled = wizPending;
      el.addEventListener("click", () => pressWizard(b.action, w.token));
      row.appendChild(el);
    }
  }

  // ---- 차량 번호 입력 (INBOUND) --------------------------------------------------
  // 키는 한 번만 만든다. 지금 입력에 붙일 수 없는 키는 막는다 (형식을 벗어난 번호를 만들 수 없게).
  // 입력은 화면 메모리에만 있고, 새 INBOUND 화면(token이 바뀜)이 되면 지운다
  let plate = "", plateToken = null, inboundNoticeTimer = null;
  function buildKeypad() {
    const mk = (box, key) => {
      const el = document.createElement("button");
      el.type = "button"; el.className = "pkey"; el.textContent = key; el.dataset.key = key;
      el.addEventListener("click", () => {
        if (plateKeyAllowed(plate, key)) { plate += key; renderInbound(); }
      });
      $(box).appendChild(el);
    };
    for (const d of "1234567890") mk("plate-digits", d);
    for (const l of PLATE_LETTERS) mk("plate-letters", l);
    $("plate-back").addEventListener("click", () => { plate = plate.slice(0, -1); renderInbound(); });
    $("plate-submit").addEventListener("click", () => {
      const cur = rx.current();
      if (layoutOf(cur) !== "inbound" || !validPlate(plate)) return;
      pressWizard("inbound", cur.msg.wizard.token, { plate: plate });
    });
  }
  buildKeypad();

  function renderInbound() {
    const cur = rx.current();
    const show = layoutOf(cur) === "inbound";
    $("inbound-view").hidden = !show;
    if (!show) { plateToken = null; return; }
    const w = cur.msg.wizard;
    if (w.token !== plateToken) { plateToken = w.token; plate = ""; hideInboundNotice(); }
    const disp = $("plate-display");
    disp.textContent = plate || "예: 12가3456";
    disp.classList.toggle("empty", !plate);
    for (const el of document.querySelectorAll(".pkey")) el.disabled = wizPending || !plateKeyAllowed(plate, el.dataset.key);
    $("plate-back").disabled = wizPending || !plate;
    $("plate-submit").disabled = wizPending || !validPlate(plate);
  }

  function showInboundNotice(text) {
    $("inbound-notice").textContent = text;
    $("inbound-notice").hidden = false;
    clearTimeout(inboundNoticeTimer);
    inboundNoticeTimer = setTimeout(hideInboundNotice, 5000);
  }
  function hideInboundNotice() { $("inbound-notice").hidden = true; clearTimeout(inboundNoticeTimer); }

  // 대기·인사 화면: 화면 아무 곳이나 누르면 다음으로 (도움말·SOS 등 다른 버튼과 열린 창은 제외)
  $("root").addEventListener("click", (e) => {
    if (e.target.closest("button, .modal")) return;
    const t = tapAction(rx.current());
    if (t !== null) pressWizard(t.action, t.token);
  });

  function setWizardPending(on) {
    wizPending = on;
    for (const el of $("wizard-buttons").children) el.disabled = on;
    renderInbound();
  }

  function showWizardNotice(text) {
    $("wizard-notice").textContent = text;
    $("wizard-notice").hidden = false;
    clearTimeout(wizNoticeTimer);
    wizNoticeTimer = setTimeout(hideWizardNotice, 5000);
  }

  function hideWizardNotice() {
    $("wizard-notice").hidden = true;
    clearTimeout(wizNoticeTimer);
  }

  async function pressWizard(action, token, extra) {
    if (wizPending) return;
    if (DEMO) { showWizardNotice("시연 모드입니다. 실제로 보내지 않았습니다."); return; }
    hideWizardNotice();
    setWizardPending(true);
    const r = await requestWizard(fetch.bind(window), action, token, WIZARD_TIMEOUT_MS, extra);
    setWizardPending(false);
    renderInbound();                                 // 입고 버튼을 다시 켠다 (실패했을 때 다시 누를 수 있게)
    if (!r.ok) {
      if (layoutOf(rx.current()) === "inbound") showInboundNotice("전송하지 못했습니다. 다시 눌러 주세요.");
      else showWizardNotice("전송하지 못했습니다. 다시 눌러 주세요.");
    }
    if (typeof console !== "undefined") {                // 차량 번호는 남기지 않는다
      console.info(`[screen] wizard ${action} token=${token} -> ${r.ok ? (r.accepted ? "accepted" : "ignored") : r.reason}`);
    }
  }

  // 서버 문자열은 HTML로 해석하지 않는다 (textContent만 쓴다)
  function nodeChip(text, dead) {
    const span = document.createElement("span");
    span.className = dead ? "node dead" : "node";
    span.textContent = text;
    return span;
  }

  function renderNodes(m) {
    const box = $("nodes");
    box.hidden = false;
    if (!m) { box.textContent = "nodes: -"; return; }
    box.textContent = "";
    for (const n of m.nodes || []) {
      const where = n.role === "exterior" ? "외부" : "내부";
      box.appendChild(nodeChip(`${n.name}(${where}) ${n.alive ? n.state : "무응답"} · ${n.count}명`, !n.alive));
    }
    box.appendChild(nodeChip(`${m.state} · ${m.verdict.kind}(${m.verdict.reason}) · seq ${m.seq}`, false));
  }

  function onState(text) {
    if (rx.feed(text)) {
      $("live-dot").classList.toggle("on");          // 메시지마다 깜빡임
      render();                                      // 받는 즉시 그린다 (음성 출력과 시차를 줄임)
    }
  }

  // ---- 수신: 판정 Pi의 /api/events (SSE) ------------------------------------
  let es = null;
  function connect() {
    if (es) es.close();
    es = new EventSource("/api/events");
    es.addEventListener("open", () => rx.newConnection());
    es.addEventListener("state", (e) => onState(e.data));
    es.addEventListener("error", () => {
      // 보통은 브라우저가 알아서 다시 연결한다. 503(접속자 초과) 등으로 완전히 닫히면 직접 다시 연다.
      if (es.readyState === EventSource.CLOSED) setTimeout(connect, 1000);
    });
  }

  // ---- 시연 모드: samples/ JSON을 200 ms마다 보내는 것처럼 흉내 ------------------
  const SAMPLES = ["starting", "idle", "confirmed", "checking", "occupied", "unknown", "rgb_lost"];
  const WIZARD_SAMPLES = { a: "wizard_standby", q: "wizard_welcome", w: "wizard_analyzing", g: "wizard_welcome_gap",
                           e: "wizard_safe", r: "wizard_inbound", f: "wizard_inbound_go", t: "wizard_warning",
                           u: "wizard_alert", o: "wizard_manager" };
  let demoMsg = null, demoSeq = 0, demoTimer = null;
  async function startDemo() {
    $("demo-bar").hidden = false;
    const loaded = {};
    for (const name of [...SAMPLES, ...Object.values(WIZARD_SAMPLES)]) {
      try { loaded[name] = await (await fetch(`samples/${name}.json`)).json(); } catch (e) { /* 없으면 건너뜀 */ }
    }
    const pick = (i) => {
      const s = loaded[typeof i === "number" ? SAMPLES[i] : i];
      if (!s) return;
      demoMsg = s;
      if (!demoTimer) {
        rx.newConnection();
        demoTimer = setInterval(() => onState(JSON.stringify({ ...demoMsg, seq: ++demoSeq })), 200);
      }
    };
    document.addEventListener("keydown", (e) => {
      if (e.key >= "1" && e.key <= String(SAMPLES.length)) pick(Number(e.key) - 1);
      if (WIZARD_SAMPLES[e.key]) pick(WIZARD_SAMPLES[e.key]);
      if (e.key === "0" && demoTimer) { clearInterval(demoTimer); demoTimer = null; }   // 수신 중단 -> 1초 뒤 빨강
    });
    pick(0);
  }

  // ---- 모달 ----------------------------------------------------------------
  function openModal(id, autoCloseMs) {
    $(id).hidden = false;
    clearTimeout(modalTimers[id]);
    if (autoCloseMs) modalTimers[id] = setTimeout(() => closeModal(id), autoCloseMs);
  }
  function closeModal(id) { $(id).hidden = true; clearTimeout(modalTimers[id]); }

  $("btn-evidence-close").addEventListener("click", () => closeModal("modal-evidence"));
  $("card-evidence").addEventListener("click", () => {       // 사진 카드를 누르면 배너를 다시 연다
    if (!bannerUrls.length) return;
    fillEvidenceBanner(bannerUrls);
    openModal("modal-evidence");
  });

  // ---- 도움말 = 자주 묻는 질문 (index.html #modal-help) ----
  // 질문을 누르면 그 아래로 답이 펼쳐진다 (한 번에 하나, 다시 누르면 접힘). 창을 열면 지금 단계에 맞는 질문을 먼저 펼친다.
  // 고령자가 읽을 시간을 두려고 마지막으로 누른 뒤 HELP_MS가 지나야 저절로 닫힌다. 더 엄격한 색으로 바뀌면 지금처럼 바로 닫힌다 (render)
  const HELP_MS = 60000;
  const FAQ_BY_STEP = { ANALYZING: "analyze", SAFE: "safe", INBOUND: "safe", WARNING: "warning", ALERT: "warning", MANAGER: "warning" };
  let faqScrollTimer = null;
  function faqItems() { return Array.prototype.slice.call(document.querySelectorAll("#faq-list .faq-item")); }
  function faqOpen(key) {
    let opened = null;
    faqItems().forEach((item) => {
      const on = !!key && item.getAttribute("data-faq") === key;
      const ans = item.querySelector(".faq-a");
      item.classList.toggle("open", on);
      item.querySelector(".faq-q").setAttribute("aria-expanded", on ? "true" : "false");
      ans.style.maxHeight = on ? ans.scrollHeight + "px" : "0px";
      if (on) opened = item;
    });
    // 펼친 답이 목록 밖으로 나가면 목록만 옮긴다 (scrollIntoView는 화면 전체를 밀 수 있어 쓰지 않는다)
    clearTimeout(faqScrollTimer);
    if (opened) faqScrollTimer = setTimeout(() => faqReveal(opened), 280);
  }
  function faqReveal(item) {
    const list = $("faq-list");
    const top = item.offsetTop - list.offsetTop, bottom = top + item.offsetHeight;
    if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = Math.min(top, bottom - list.clientHeight);
    if (top < list.scrollTop) list.scrollTop = top;
  }
  function currentStep() {
    const cur = rx.current();
    return cur && cur.kind === "message" && cur.msg.wizard ? cur.msg.wizard.step : null;
  }
  faqItems().forEach((item) => {
    item.querySelector(".faq-q").addEventListener("click", () => {
      faqOpen(item.classList.contains("open") ? null : item.getAttribute("data-faq"));
      openModal("modal-help", HELP_MS);                // 누를 때마다 닫힘 시간을 다시 센다
    });
  });
  $("btn-help").addEventListener("click", () => {
    openModal("modal-help", HELP_MS);
    $("faq-list").scrollTop = 0;
    faqOpen(FAQ_BY_STEP[currentStep()] || null);
  });
  $("btn-help-close").addEventListener("click", () => closeModal("modal-help"));

  // ---- 관리자 호출 (UI_SCREEN §5) ----
  // 어느 화면에서든 맨 위에 보이는 버튼 (대기 로고 화면·사진 배너·도움말 위에도, style.css .btn-sos).
  // 누르면 확인 창 없이 바로 POST /api/sos를 보낸다 (2026-12-08). 접수되면 C가 "관리자 호출중" 화면(ALERT)으로 바꾸므로
  // 화면은 따로 알리지 않는다. 보내지 못하면(연결 끊김·시간 초과) 그 사실과 다른 연락 방법을 띄운다
  $("btn-sos-result-close").addEventListener("click", () => closeModal("modal-sos-result"));
  $("btn-sos").addEventListener("click", async (e) => {
    e.stopPropagation();                               // 대기 화면의 '아무 곳이나 눌러 시작'으로 번지지 않게
    if (sosPending) return;
    closeModal("modal-help");
    closeModal("modal-evidence");
    let ok = false, reason = "demo";
    if (!DEMO) {
      sosPending = true;
      $("btn-sos").disabled = true;
      const r = await requestSos(fetch.bind(window), SOS_TIMEOUT_MS);
      sosPending = false;
      $("btn-sos").disabled = false;
      ok = r.ok; reason = r.reason;
    }
    if (typeof console !== "undefined") console.info(`[screen] sos -> ${ok ? "accepted" : reason}`);
    if (!ok) showSosFailure(reason);
  });

  function showSosFailure(reason) {
    $("sos-result-title").textContent = reason === "demo" ? "시연 모드입니다" : "지금은 화면으로 호출할 수 없습니다";
    $("sos-result-text").textContent = reason === "demo"
      ? "실제로 호출하지 않았습니다."
      : "비상 인터폰 또는 관리실 전화를 이용해 주세요.";
    openModal("modal-sos-result", 10000);
  }

  // ---- 시계 · 주기 -----------------------------------------------------------
  function tickClock() {
    const t = new Date().toTimeString().slice(0, 8);
    $("clock").textContent = t;
    $("idle-clock").textContent = t;
  }
  setInterval(tickClock, 1000); tickClock();
  setInterval(render, 100);                          // 1초 끊김 감시 포함
  render();

  // ---- PC 시험: 키를 가짜 판정 Pi로 보낸다 (python -m psafe.tools.fake_hub, 주소에 ?testkeys=1) ----
  // 화면은 키로 아무것도 바꾸지 않는다. 가짜 허브가 판정을 바꾸고, 바뀐 상태가 /api/events로 돌아와야 화면이 바뀐다.
  // 실제 판정 Pi에는 이 경로가 없으므로(404) 실기에서는 아무 효과가 없다.
  if (params.has("testkeys") && !DEMO) {
    document.addEventListener("keydown", (e) => {
      if (/^[0-9ashq]$/i.test(e.key)) fetch("/api/test/key", { method: "POST", body: e.key }).catch(() => {});
    });
  }

  if (DEMO) startDemo(); else connect();
})();
