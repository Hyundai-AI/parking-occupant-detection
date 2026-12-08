"""라이브러리 버전 고정 (requirements/*.txt) 확인 도구와 ~/.bashrc 정리 (2026-12-08 5대 버전 통일)."""

from pathlib import Path

import pytest

from psafe.tools import bashrc_fix, envcheck

REPO = Path(__file__).resolve().parents[2]
NODE_PINS = {"numpy": "2.2.4", "PyYAML": "6.0.2", "onnxruntime": "1.32.0",
             "opencv-python-headless": "4.11.0.86", "flatbuffers": "25.12.19", "protobuf": "7.36.2",
             "packaging": "25.0"}


def test_repo_pins_are_the_agreed_versions():
    assert envcheck.read_pins(("base.txt",), REPO / "requirements") == {"numpy": "2.2.4", "PyYAML": "6.0.2"}
    assert envcheck.read_pins(("base.txt", "node.txt"), REPO / "requirements") == NODE_PINS


def test_pyproject_pins_match_requirements():
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    for name, ver in [("numpy", "2.2.4"), ("pyyaml", "6.0.2"), ("opencv-python-headless", "4.11.0.86"),
                      ("onnxruntime", "1.32.0")]:
        assert f'"{name}=={ver}"' in text, name


@pytest.mark.parametrize("role, n", [("a", 7), ("b", 7), ("c", 2), ("d", 2), ("e", 2)])
def test_roles_check_their_files(role, n):
    r = envcheck.check(role, installed=lambda name: NODE_PINS.get(name), python=(3, 13, 5),
                       directory=REPO / "requirements")
    assert len(r.rows) == n and r.ok and r.line().endswith("-> OK")


def test_board_b_old_env_is_flagged():
    # 2026-12-08 B(~/eg): numpy 1.26.4 pip판
    got = {**NODE_PINS, "numpy": "1.26.4"}
    r = envcheck.check("b", installed=got.get, python=(3, 13, 5), directory=REPO / "requirements")
    assert not r.ok and "numpy 1.26.4 (기대 2.2.4)" in r.line()


def test_board_a_old_env_is_flagged():
    # 2026-12-08 A(~/psafe-venv): OpenCV 5.1.0.95, psafe editable 설치
    got = {**NODE_PINS, "opencv-python-headless": "5.1.0.95", "psafe": "0.1.0"}
    r = envcheck.check("a", installed=got.get, python=(3, 13, 5), directory=REPO / "requirements")
    line = r.line()
    assert not r.ok and "opencv-python-headless 5.1.0.95 (기대 4.11.0.86)" in line and "psafe가 pip로" in line


def test_two_opencv_packages_and_wrong_python_warn():
    got = {**NODE_PINS, "opencv-python": "4.11.0.86"}
    r = envcheck.check("a", installed=got.get, python=(3, 9, 25), directory=REPO / "requirements")
    assert not r.ok and "OpenCV 패키지가 여럿" in r.line() and "python 3.9.25" in r.line()


def test_missing_package_shows_none():
    r = envcheck.check("a", installed=lambda n: None, python=(3, 13, 5), directory=REPO / "requirements")
    assert "onnxruntime 없음 (기대 1.32.0)" in r.line()


def test_main_strict_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(envcheck, "_installed", lambda n: None)
    assert envcheck.main(["--role", "c"]) == 0                  # 기본: 경고만
    assert envcheck.main(["--role", "c", "--strict"]) == 1      # 설치 확인용
    assert "[env]" in capsys.readouterr().out


# ---- ~/.bashrc 정리 -----------------------------------------------------------

def test_bashrc_comments_removed_venv_and_old_psafe_venv(tmp_path):
    home = str(tmp_path)
    (tmp_path / "kept" / "bin").mkdir(parents=True)
    text = ("alias ll='ls -l'\n"
            "source ~/coral-env/bin/activate\n"          # A 116번째 줄 (지운 환경)
            f". {home}/kept/bin/activate\n"              # 남아 있는 환경은 그대로
            "export PSAFE_VENV=/home/linux/eg\n"         # B 115번째 줄
            "# source ~/old/bin/activate\n")
    new = bashrc_fix.fix(text, f"{home}/psafe-venv", home)
    lines = new.splitlines()
    assert lines[0] == "alias ll='ls -l'"
    assert lines[1] == bashrc_fix.MARK + "source ~/coral-env/bin/activate"
    assert lines[2] == f". {home}/kept/bin/activate"
    assert lines[3] == bashrc_fix.MARK + "export PSAFE_VENV=/home/linux/eg"
    assert lines[4] == "# source ~/old/bin/activate"
    assert lines[-1].startswith(f"export PSAFE_VENV={home}/psafe-venv")
    assert bashrc_fix.fix(new, f"{home}/psafe-venv", home) == new          # 두 번 실행해도 같다


def test_leftover_egg_info_in_repo_src_is_not_an_install(tmp_path, monkeypatch):
    # 2026-12-08 C·E: 예전 `pip install -e .`가 남긴 src/psafe.egg-info 때문에 "psafe가 pip로 설치됨"으로 오인
    import importlib.metadata as md
    import sys
    fake_repo = tmp_path / "repo"
    egg = fake_repo / "src" / "psafe.egg-info"
    egg.mkdir(parents=True)
    (egg / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: psafe\nVersion: 0.1.0\n")
    monkeypatch.setattr(envcheck, "REPO", fake_repo)
    monkeypatch.setattr(sys, "path", [str(fake_repo / "src"), *sys.path])
    assert md.version("psafe") == "0.1.0"                    # 메타데이터로는 보이지만
    assert envcheck._installed("psafe") is None              # 저장소 안이라 설치로 세지 않는다
    other = tmp_path / "site" / "psafe-0.1.0.dist-info"      # 다른 곳에 설치된 것은 그대로 경고
    other.mkdir(parents=True)
    (other / "METADATA").write_text("Metadata-Version: 2.1\nName: psafe\nVersion: 0.1.0\n")
    monkeypatch.setattr(sys, "path", [str(tmp_path / "site"), *sys.path])
    assert envcheck._installed("psafe") == "0.1.0"
