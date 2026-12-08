"""이 보드의 파이썬 라이브러리 버전이 저장소에 고정한 버전(requirements/*.txt)과 같은지 확인한다.

    python -m psafe.tools.envcheck --role a          (deploy/run.sh가 실행 전에 한 줄로 찍는다)
    python -m psafe.tools.envcheck --role a --strict (다르면 exit 1. deploy/setup_venv.sh가 설치 뒤 확인에 쓴다)

역할별로 보는 파일: 모든 보드 requirements/base.txt, 카메라 A·B는 requirements/node.txt도.
라이브러리를 import하지 않고 설치 정보(importlib.metadata)만 읽는다 (빠르고, 깨진 설치에서도 돈다).
판정·실행에는 영향이 없다: 버전이 달라도 run.sh는 경고만 하고 그대로 실행한다.

함께 경고하는 것 (2026-12-08 5대 점검에서 실제로 나온 것):
    * OpenCV 패키지가 둘 이상 (opencv-python·opencv-python-headless·opencv-contrib-python은 cv2를 같이 쓴다)
    * psafe가 pip로 설치되어 있음 (editable 설치가 다른 저장소·포크를 가리키고 있었다. run.sh는 src를 직접 쓰므로 필요 없다).
      이 저장소 src/ 안에 남은 설치 흔적(psafe.egg-info, 예전 `pip install -e .`)은 설치가 아니므로 세지 않는다
"""

import argparse
import importlib.metadata as md
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
EXPECTED_PYTHON = (3, 13)                     # Debian 13 trixie 기본 (5대 모두 3.13.5)
ROLE_FILES = {"a": ("base.txt", "node.txt"), "b": ("base.txt", "node.txt"),
              "c": ("base.txt",), "d": ("base.txt",), "e": ("base.txt",)}
OPENCV_DISTS = ("opencv-python", "opencv-python-headless", "opencv-contrib-python",
                "opencv-contrib-python-headless")
_PIN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([^\s;#]+)")


def req_dir() -> Path:
    return Path(os.environ.get("PSAFE_REQ_DIR") or REPO / "requirements")


def read_pins(files: tuple[str, ...], directory: Path | None = None) -> dict[str, str]:
    """requirements 파일들의 `이름==버전` 줄을 모은다 (-r 줄은 무시: 역할별 파일 목록이 이미 base를 포함)."""
    d = directory or req_dir()
    pins: dict[str, str] = {}
    for f in files:
        for line in (d / f).read_text(encoding="utf-8").splitlines():
            m = _PIN.match(line)
            if m:
                pins[m.group(1)] = m.group(2)
    return pins


def _installed(name: str) -> str | None:
    try:
        dist = md.distribution(name)
    except md.PackageNotFoundError:
        return None
    if name == "psafe" and _inside_repo(dist):
        return None                            # src/psafe.egg-info: 예전 editable 설치의 흔적일 뿐 (2026-12-08 C·E)
    return dist.version


def _inside_repo(dist: md.Distribution) -> bool:
    path = getattr(dist, "_path", None)        # 설치 정보 폴더 (PathDistribution)
    try:
        return path is not None and Path(path).resolve().is_relative_to((REPO / "src").resolve())
    except OSError:
        return False


@dataclass
class Report:
    python: str
    rows: list[tuple[str, str, str | None]]   # (이름, 기대, 설치됨)
    warnings: list[str]

    @property
    def ok(self) -> bool:
        return not self.warnings and all(want == got for _, want, got in self.rows)

    def line(self) -> str:
        parts = [f"python {self.python}"] + [f"{n} {got or '없음'}" for n, _, got in self.rows]
        bad = [f"{n} {got or '없음'} (기대 {want})" for n, want, got in self.rows if got != want]
        status = "OK" if self.ok else "버전 다름: " + ", ".join(bad + self.warnings)
        return "[env] " + " | ".join(parts) + " -> " + status


def check(role: str, installed: Callable[[str], str | None] = _installed,
          python: tuple[int, ...] | None = None, directory: Path | None = None) -> Report:
    py = tuple(python or sys.version_info[:3])
    pins = read_pins(ROLE_FILES[role], directory)
    rows = [(name, want, installed(name)) for name, want in pins.items()]
    warnings: list[str] = []
    if py[:2] != EXPECTED_PYTHON:
        warnings.append(f"python {'.'.join(map(str, py))} (기대 {'.'.join(map(str, EXPECTED_PYTHON))}.x)")
    cv = [d for d in OPENCV_DISTS if installed(d)] if "node.txt" in ROLE_FILES[role] else []   # OpenCV는 카메라 A·B만 쓴다
    if len(cv) > 1:
        warnings.append("OpenCV 패키지가 여럿: " + ", ".join(cv))
    if installed("psafe"):
        warnings.append("psafe가 pip로 설치되어 있음 (다른 저장소를 가리킬 수 있다: pip uninstall psafe)")
    return Report(".".join(map(str, py)), rows, warnings)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="psafe.tools.envcheck", description=__doc__.splitlines()[0])
    ap.add_argument("--role", choices=sorted(ROLE_FILES), required=True)
    ap.add_argument("--strict", action="store_true", help="버전이 다르면 exit 1")
    args = ap.parse_args(argv)
    r = check(args.role)
    print(r.line(), flush=True)
    return 1 if args.strict and not r.ok else 0


if __name__ == "__main__":
    sys.exit(main())
