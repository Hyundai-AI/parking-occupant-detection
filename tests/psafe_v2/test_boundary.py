"""의존 방향 고정: psafe_v2 -> psafe 만 허용 (docs/V2_FINAL_DESIGN.md §3 원칙 3)."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"


def imported_modules(path: Path) -> set[str]:
    """파일이 import하는 최상위 모듈 이름 (import a, b / from a.b import c 모두, 함수 안 import 포함)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_psafe_never_imports_psafe_v2():
    offenders = [str(p.relative_to(SRC)) for p in (SRC / "psafe").rglob("*.py")
                 if "psafe_v2" in imported_modules(p)]
    assert offenders == []


def test_checker_sees_all_import_forms(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("import os, psafe_v2.x\ndef g():\n    from psafe_v2 import y\n", encoding="utf-8")
    assert "psafe_v2" in imported_modules(f)
