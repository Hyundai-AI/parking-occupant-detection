// 이용자 안내 화면 (Pi D). 규격: docs/UI_SCREEN.md (상태 JSON v1), 구현 참고: src/psafe/ui/contract.py, client.py
//
// 이 화면은 판정하지 않는다 (UI_SCREEN §4 화면 규칙 1).
//   - display 블록(level · color · title · message · action)만 그린다.
//   - verdict.kind · nodes로 색·문구를 다시 계산하지 않는다 (nodes는 ?debug=1 표시용).
// 스스로 정하는 것은 안전 쪽 하나뿐이다 (규칙 2·3·6·7):
//   - 첫 메시지 전 / 1초 넘게 새 메시지 없음 / 버전 불일치 / 규격 위반 -> 빨간 "확인할 수 없습니다"
//   - 같은 연결 안에서 seq가 줄면 버린다. 다시 연결되면 seq를 잊는다 (C가 재시작하면 0부터).
// SOS는 막는 쪽으로만 동작한다 (§5). 화면에서 운행을 허가하거나 판정을 바꾸는 요청은 없다.

(function () {
  "use strict";

  // ---- 규격 상수 (contract.py와 같아야 한다) ---------------------------------
  const VERSION = 1;
  const STALE_MS = 1000;                         // 이보다 오래 소식이 없으면 빨간 표시
  const LEVEL_COLORS = { IDLE: "green", WARNING: "yellow", BLOCKED: "red" };
  const ACTIONS = [null, "check_inside", "open_window", "call_admin"];
  const KINDS = ["EMPTY", "OCCUPIED", "CHECKING", "UNKNOWN"];
  const ROLES = ["interior", "exterior"];
  const SEVERITY = { green: 0, yellow: 1, red: 2 };

  // 요청 행동 표시 문구 (UI_SCREEN §3.1 display.action 표). 행동을 "할지"는 C가 정하고, 화면은 그림만 고른다.
  const ACTION_LOOKS = {
    check_inside: { icon: "i-car", title: "차량 내부 확인", message: "동승자나 잠든 사람이 남아 있지 않은지 뒷좌석까지 확인해 주세요." },
    open_window: { icon: "i-window", title: "유리창 내리기", message: "유리창을 내려 주세요. 창을 내리면 차량 내부를 다시 확인합니다." },
    call_admin: { icon: "i-phone", title: "관리자 확인 대기", message: "관리자가 확인한 뒤 안내해 드립니다. 차량 근처에서 기다려 주세요." },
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
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    let timer = null;
    const timeout = new Promise((resolve) => {
      timer = setTimeout(() => {
        if (ctrl) ctrl.abort();
        resolve({ ok: false, reason: "timeout" });
      }, timeoutMs);
    });
    const attempt = (async () => {
      try {
        const res = await fetchFn("/api/sos", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
          signal: ctrl ? ctrl.signal : undefined,
        });
        const body = await res.json().catch(() => ({}));
        const ok = res.ok && body.accepted === true;
        return { ok, reason: ok ? "" : body.reason || `HTTP ${res.status}` };
      } catch (e) {
        return { ok: false, reason: "network" };
      }
    })();
    return Promise.race([attempt, timeout]).then((r) => { clearTimeout(timer); return r; });
  }

  const api = { validate, createReceiver, requestSos, STALE_MS, VERSION, SOS_TIMEOUT_MS };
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
      color = d.color; icon = { green: "i-idle", yellow: "i-warning", red: "i-blocked" }[color];
      tag = ""; title = d.title; message = d.message; action = d.action;
    }

    const key = [color, tag, title, message, action].join("|");
    if (key !== lastKey) {
      lastKey = key;
      $("root").className = "lv-" + color;
      setIcon("status-icon", icon);
      $("status-tag").textContent = tag;
      $("status-title").textContent = title;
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

    if (DEBUG) renderNodes(cur.kind === "message" ? cur.msg : null);
    beat();                                          // 끝까지 그렸을 때만 (중간에 예외가 나면 beat 없음)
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
  let demoMsg = null, demoSeq = 0, demoTimer = null;
  async function startDemo() {
    $("demo-bar").hidden = false;
    const loaded = {};
    for (const name of SAMPLES) {
      try { loaded[name] = await (await fetch(`samples/${name}.json`)).json(); } catch (e) { /* 없으면 건너뜀 */ }
    }
    const pick = (i) => {
      const s = loaded[SAMPLES[i]];
      if (!s) return;
      demoMsg = s;
      if (!demoTimer) {
        rx.newConnection();
        demoTimer = setInterval(() => onState(JSON.stringify({ ...demoMsg, seq: ++demoSeq })), 200);
      }
    };
    document.addEventListener("keydown", (e) => {
      if (e.key >= "1" && e.key <= String(SAMPLES.length)) pick(Number(e.key) - 1);
      if (e.key === "0" && demoTimer) { clearInterval(demoTimer); demoTimer = null; }   // 수신 중단 -> 1초 뒤 빨강
    });
    pick(0);
  }

  // ---- 모달 ----------------------------------------------------------------
  const modalTimers = {};
  function openModal(id, autoCloseMs) {
    $(id).hidden = false;
    clearTimeout(modalTimers[id]);
    if (autoCloseMs) modalTimers[id] = setTimeout(() => closeModal(id), autoCloseMs);
  }
  function closeModal(id) { $(id).hidden = true; clearTimeout(modalTimers[id]); }

  $("btn-help").addEventListener("click", () => openModal("modal-help", 30000));
  $("btn-help-close").addEventListener("click", () => closeModal("modal-help"));

  // ---- SOS (UI_SCREEN §5). 호출에 성공했다는 응답이 없으면 "호출했다"고 표시하지 않는다 ----
  $("btn-sos").addEventListener("click", () => { closeModal("modal-help"); openModal("modal-sos", 15000); });
  $("btn-sos-no").addEventListener("click", () => closeModal("modal-sos"));
  $("btn-sos-result-close").addEventListener("click", () => closeModal("modal-sos-result"));
  $("btn-sos-yes").addEventListener("click", async () => {
    closeModal("modal-sos");
    let ok = false, reason = "";
    if (DEMO) {
      reason = "demo";
    } else {
      const r = await requestSos(fetch.bind(window), SOS_TIMEOUT_MS);
      ok = r.ok; reason = r.reason;
    }
    showSosResult(ok, reason);
  });

  function showSosResult(ok, reason) {
    $("sos-result-icon").classList.toggle("ic-red", !ok);
    if (ok) {
      $("sos-result-title").textContent = "호출 요청을 보냈습니다";
      $("sos-result-text").textContent = "관리자가 확인할 때까지 차량 근처에서 기다려 주세요.";
    } else {
      $("sos-result-title").textContent = reason === "demo" ? "시연 모드입니다" : "지금은 화면으로 호출할 수 없습니다";
      $("sos-result-text").textContent = reason === "demo"
        ? "실제로 호출하지 않았습니다."
        : "비상 인터폰 또는 관리실 전화를 이용해 주세요.";
    }
    openModal("modal-sos-result", 10000);
  }

  // ---- 시계 · 주기 -----------------------------------------------------------
  function tickClock() { $("clock").textContent = new Date().toTimeString().slice(0, 8); }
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
