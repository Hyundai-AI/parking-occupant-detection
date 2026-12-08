"""deploy/autostart: 현장 주소일 때만 자동 실행 (run_if_home.sh), 등록 내용 (install.sh), run.sh 겹침 방지.
hostname·systemctl·sudo는 가짜 실행 파일로 바꿔 시험한다 (보드 없이)."""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GUARD = REPO / "deploy" / "autostart" / "run_if_home.sh"
INSTALL = REPO / "deploy" / "autostart" / "install.sh"
RUN = REPO / "deploy" / "run.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash 없음")


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def fake(tmp_path):
    """가짜 bin 폴더: hostname은 $FAKE_IPS를 출력, run은 받은 인자를 $CALLS에 적는다."""
    b = tmp_path / "bin"
    b.mkdir()
    _exe(b / "hostname", 'echo "$FAKE_IPS"\n')
    _exe(b / "sleep", "exit 0\n")                                     # 기다림을 건너뛴다 (시험을 빠르게)
    calls = tmp_path / "calls.txt"
    _exe(tmp_path / "run", f'echo "$* auto=$PSAFE_AUTOSTART" >> {calls}\nexit "${{FAKE_EXIT:-0}}"\n')

    def go(role, want, ips, wait=3, exit_code=0, script=GUARD, args=None, extra_env=None):
        env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "FAKE_IPS": ips,
               "PSAFE_AUTOSTART_EXEC": str(tmp_path / "run"), "PSAFE_AUTOSTART_WAIT_S": str(wait),
               "FAKE_EXIT": str(exit_code), **(extra_env or {})}
        env.pop("PSAFE_AUTOSTART", None)
        r = subprocess.run(["bash", str(script), *(args if args is not None else [role, want])],
                           capture_output=True, text=True, env=env, timeout=20)
        lines = calls.read_text().splitlines() if calls.exists() else []
        return r, lines

    go.bin = b
    go.tmp = tmp_path
    return go


@pytest.mark.parametrize("role", ["a", "b", "c", "e"])
def test_runs_when_board_has_site_ip(fake, role):
    r, calls = fake(role, "192.168.20.42", "192.168.20.42 fe80::1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls == [f"{role} --no-pull auto=1"]                      # 코드는 받지 않고, 자동 실행 표시를 붙인다
    assert "현장 주소 192.168.20.42 확인" in r.stdout


def test_does_not_run_on_other_network(fake):
    r, calls = fake("c", "192.168.20.42", "10.42.0.17")              # 핫스팟 등 다른 장소
    assert r.returncode == 0 and calls == []                          # 실행하지 않고 정상 종료 (systemd가 다시 띄우지 않음)
    assert "자동 실행하지 않음" in r.stdout


def test_ip_must_match_exactly(fake):
    r, calls = fake("b", "192.168.20.10", "192.168.20.101")          # 앞부분만 같은 주소는 다른 주소
    assert calls == []
    r, calls = fake("b", "192.168.20.10", "192.168.20.110 192.168.20.10")
    assert calls == ["b --no-pull auto=1"]


def test_screen_role_restarts_after_crash_but_stops_on_clean_exit(fake):
    r, calls = fake("d", "192.168.20.221", "192.168.20.221", exit_code=0)
    assert calls == ["d --no-pull auto=1"]                            # 정상 종료(ESC)면 다시 띄우지 않는다


def test_log_option_writes_to_home_cache(fake):
    home = fake.tmp / "home"
    r, calls = fake(None, None, "10.0.0.9", args=["d", "192.168.20.221", "--log"], extra_env={"HOME": str(home)})
    assert r.returncode == 0 and r.stdout == "" and calls == []
    assert "자동 실행하지 않음" in (home / ".cache" / "psafe-autostart.log").read_text()


@pytest.mark.parametrize("args", [[], ["x", "192.168.20.42"], ["c", "not-an-ip"]])
def test_bad_arguments(fake, args):
    r, calls = fake(None, None, "192.168.20.42", args=args)
    assert r.returncode == 2 and calls == []


def test_install_dry_run_service(fake):
    r, _ = fake(None, None, "192.168.20.22", script=INSTALL, args=["a", "192.168.20.22"],
                extra_env={"PSAFE_AUTOSTART_DRYRUN": "1", "PSAFE_VENV": "/home/linux/eg"})
    out = r.stdout
    assert r.returncode == 0, out + r.stderr
    assert f"ExecStart={GUARD} a 192.168.20.22" in out
    assert "Restart=on-failure" in out                               # 다른 주소면 exit 0 -> 다시 띄우지 않는다
    assert "After=network-online.target" in out and f"WorkingDirectory={REPO}" in out
    assert "Environment=PSAFE_AUTOSTART=1" in out and "Environment=PSAFE_VENV=/home/linux/eg" in out


def test_install_dry_run_screen_uses_desktop_autostart(fake):
    r, _ = fake(None, None, "192.168.20.221", script=INSTALL, args=["d", "192.168.20.221"],
                extra_env={"PSAFE_AUTOSTART_DRYRUN": "1"})
    assert r.returncode == 0
    assert "psafe-kiosk.desktop" in r.stdout and f"Exec={GUARD} d 192.168.20.221 --log" in r.stdout
    assert "psafe-auto.service" not in r.stdout                      # 화면 Pi는 systemd를 쓰지 않는다


def test_install_e_replaces_old_light_service(fake):
    _exe(fake.bin / "systemctl", 'echo "psafe-light.service enabled"\n')
    r, _ = fake(None, None, "192.168.20.30", script=INSTALL, args=["e", "192.168.20.30"],
                extra_env={"PSAFE_AUTOSTART_DRYRUN": "1"})
    assert "+ sudo systemctl disable --now psafe-light" in r.stdout


def test_install_warns_when_ip_not_present_now(fake):
    r, _ = fake(None, None, "10.0.0.5", script=INSTALL, args=["c", "192.168.20.42"],
                extra_env={"PSAFE_AUTOSTART_DRYRUN": "1"})
    assert r.returncode == 0 and "자동 실행되지 않습니다" in r.stdout


def test_run_sh_refuses_second_copy_while_service_runs(fake):
    _exe(fake.bin / "systemctl", '[ "$1 $2 $3" = "is-active --quiet psafe-auto" ] && exit 0\nexit 3\n')
    r, _ = fake(None, None, "", script=RUN, args=["c", "--no-pull"])
    assert r.returncode == 1 and "이미 자동 실행(psafe-auto)" in r.stdout
    assert "sudo systemctl stop psafe-auto" in r.stdout


# ---- deploy/setup_venv.sh (가상환경 통일, 2026-12-08) ------------------------------

import importlib.metadata as _md  # noqa: E402
import sys  # noqa: E402

SETUP = REPO / "deploy" / "setup_venv.sh"


def _fake_home(tmp_path):
    home = tmp_path / "home"
    for v in ("coral-env", "eg", "psafe-venv", "MockOndeviceProject/.venv", "project_1/repo/.venv"):
        (home / v).mkdir(parents=True)
        (home / v / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (home / "MockOndeviceProject" / "main.py").write_text("x = 1\n")      # 프로젝트 파일은 지우지 않는다
    (home / ".bashrc").write_text("source ~/coral-env/bin/activate\nexport PSAFE_VENV=/home/linux/eg\n")
    return home


def _run_setup(fake, home, args, extra_env=None):
    env = {**os.environ, "HOME": str(home), "PATH": f"{fake.bin}:{os.environ['PATH']}",
           "PSAFE_SYSTEM_PYTHON": sys.executable, **(extra_env or {})}
    return subprocess.run(["bash", str(SETUP), *args], capture_output=True, text=True, env=env, timeout=180)


@pytest.mark.skipif(sys.version_info[:2] != (3, 13), reason="setup_venv.sh는 Python 3.13을 요구한다")
def test_setup_dry_run_lists_every_venv_and_changes_nothing(fake, tmp_path):
    home = _fake_home(tmp_path)
    r = _run_setup(fake, home, ["b", "--dry-run"])
    assert r.returncode == 0, r.stdout + r.stderr
    for v in ("coral-env", "eg", "psafe-venv", "MockOndeviceProject/.venv", "project_1/repo/.venv"):
        assert f"{home}/{v} " in r.stdout, v
    assert "영구 삭제할 가상환경 5개" in r.stdout and "opencv-python-headless==4.11.0.86" in r.stdout
    assert all((home / v).is_dir() for v in ("coral-env", "eg"))           # 그대로
    assert "coral-env" in (home / ".bashrc").read_text() and "setup_venv" not in (home / ".bashrc").read_text()


def test_setup_rejects_bad_role_and_options(fake, tmp_path):
    assert _run_setup(fake, tmp_path, []).returncode == 2
    assert _run_setup(fake, tmp_path, ["x"]).returncode == 2
    assert _run_setup(fake, tmp_path, ["c", "--force"]).returncode == 2


@pytest.mark.skipif(sys.version_info[:2] != (3, 13), reason="setup_venv.sh는 Python 3.13을 요구한다")
def test_setup_answer_no_keeps_everything(fake, tmp_path):
    home = _fake_home(tmp_path)
    env = {**os.environ, "HOME": str(home), "PATH": f"{fake.bin}:{os.environ['PATH']}",
           "PSAFE_SYSTEM_PYTHON": sys.executable}
    r = subprocess.run(["bash", str(SETUP), "c"], input="n\n", capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 1 and "취소" in r.stdout
    assert (home / "eg").is_dir() and not (home / "psafe-venv" / "bin").exists()


@pytest.mark.skipif(sys.version_info[:2] != (3, 13) or sys.prefix != sys.base_prefix,
                    reason="Python 3.13 시스템 파이썬에서만 (가상환경 안에서 돌리면 시스템 패키지가 다르게 보인다)")
def test_setup_full_run_role_c(fake, tmp_path):
    """C 역할(pip 설치 없음): 가상환경 5개를 지우고 ~/psafe-venv를 만들고, .bashrc를 고치고, 버전 확인까지."""
    home = _fake_home(tmp_path)
    for tool in ("sudo", "pkill"):
        _exe(fake.bin / tool, "exit 0\n")
    _exe(fake.bin / "systemctl", "exit 3\n")                                  # psafe-auto 없음
    req = tmp_path / "req"
    req.mkdir()
    pins = "".join(f"{n}=={_md.version(n)}\n" for n in ("numpy", "PyYAML"))  # 이 시험 기계의 시스템 판
    (req / "base.txt").write_text(pins)
    r = _run_setup(fake, home, ["c", "--yes"], {"PSAFE_REQ_DIR": str(req)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert not any((home / v).exists() for v in ("coral-env", "eg", "MockOndeviceProject/.venv",
                                                  "project_1/repo/.venv"))
    assert (home / "MockOndeviceProject" / "main.py").is_file()              # 가상환경만 지운다
    assert (home / "psafe-venv" / "bin" / "python").exists()
    assert "include-system-site-packages = true" in (home / "psafe-venv" / "pyvenv.cfg").read_text()
    bashrc = (home / ".bashrc").read_text()
    assert "# [setup_venv 2026-12-08] source ~/coral-env/bin/activate" in bashrc
    assert f"export PSAFE_VENV={home}/psafe-venv" in bashrc
    assert "[env] python 3.13" in r.stdout and "-> OK" in r.stdout
