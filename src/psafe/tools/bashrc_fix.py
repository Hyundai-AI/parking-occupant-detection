"""~/.bashrc 정리 (deploy/setup_venv.sh가 쓴다). 지운 가상환경을 켜는 줄과 예전 PSAFE_VENV 줄을 주석으로 막고,
새 PSAFE_VENV 한 줄을 끝에 둔다. 줄을 지우지 않고 주석으로 남기므로 되돌릴 수 있다.

    python -m psafe.tools.bashrc_fix --bashrc ~/.bashrc --venv ~/psafe-venv
"""

import argparse
import os
import re
import sys
from pathlib import Path

MARK = "# [setup_venv 2026-12-08] "
_ACTIVATE = re.compile(r"^\s*(?:source|\.)\s+(\S+)/bin/activate\b")
_PSAFE_VENV = re.compile(r"^\s*export\s+PSAFE_VENV=")


def fix(text: str, venv: str, home: str) -> str:
    """활성화 줄은 그 가상환경 폴더가 없을 때만 막는다 (남아 있는 다른 환경은 건드리지 않는다)."""
    out = []
    want = f"export PSAFE_VENV={venv}   # deploy/setup_venv.sh"
    have = False
    for line in text.splitlines():
        if line == want and not have:          # 다시 실행해도 같은 줄을 또 붙이지 않는다
            out.append(line)
            have = True
            continue
        if line.lstrip().startswith("#"):
            out.append(line)
            continue
        m = _ACTIVATE.match(line)
        if m:
            path = os.path.expandvars(m.group(1).replace("~", home, 1)).replace("$HOME", home)
            if not Path(path).is_dir():
                out.append(MARK + line)
                continue
        if _PSAFE_VENV.match(line):
            out.append(MARK + line)
            continue
        out.append(line)
    if not have:
        out.append(want)
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="psafe.tools.bashrc_fix")
    ap.add_argument("--bashrc", required=True)
    ap.add_argument("--venv", required=True)
    args = ap.parse_args(argv)
    p = Path(args.bashrc)
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    new = fix(text, args.venv, str(Path.home()))
    if new != text:
        p.write_text(new, encoding="utf-8")
    before = set(text.splitlines())
    changed = [ln for ln in new.splitlines() if ln.startswith(MARK) and ln not in before]
    for ln in changed:
        print(f"[setup] ~/.bashrc 주석 처리: {ln[len(MARK):].strip()}")
    print(f"[setup] ~/.bashrc: export PSAFE_VENV={args.venv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
