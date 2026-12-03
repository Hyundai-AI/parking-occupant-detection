"""psafe_v3 — 진입 확인 (입구 문 열림 -> 창문 안내 -> 탑승 인원 N -> RGB 하차 M과 비교). docs/ENTRY_WINDOW_CHECK.md

C(판정 Pi)에서만 실행한다: python -m psafe_v3 --config config/field/hub_c.yaml
핵심 코드(psafe)에는 기본값이 '아무것도 안 함'인 훅만 있다 (hub/extension.py, wizard.pass_gate,
exit_counter.since_override, WizardInfo의 선택 필드). psafe로 실행하면 예전과 같다.
"""
