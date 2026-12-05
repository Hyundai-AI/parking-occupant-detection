"""Run the five ExitGuard roles as separate local processes against main."""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import yaml


ROLES = ("A", "B", "RGB", "C")
HOST = "127.0.0.1"


def write_yaml(path, data):
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def poll(check, description, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {description}")


def run(repo, logs):
    def config(path):
        return yaml.safe_load((repo / "config" / path).read_text(encoding="utf-8"))

    with ExitStack() as reservations:
        def reserve(kind):
            sock = reservations.enter_context(socket.socket(socket.AF_INET, kind))
            sock.bind((HOST, 0))
            return f"{HOST}:{sock.getsockname()[1]}"

        addresses = {role: reserve(socket.SOCK_DGRAM) for role in ROLES}
        server_address = reserve(socket.SOCK_STREAM)
    base_url = f"http://{server_address}"

    hub = config("field/hub_c.yaml")
    hub["hub"]["bind"] = addresses["C"]
    for node in hub["hub"]["nodes"]:
        node["address"] = addresses[node["name"]]
    for output in hub["outputs"]:
        if output["name"] == "state_server":
            output["options"]["bind"] = server_address

    display = config("output_d.yaml")
    display["output_client"]["server"] = base_url
    paths = {
        "C": write_yaml(logs / "C.yaml", hub),
        "D": write_yaml(logs / "D.yaml", display),
    }
    empty = write_yaml(logs / "empty.yaml", {
        "fps": 15, "timeline": [{"from": 0, "to": 60, "objects": []}],
    })
    occupied = write_yaml(logs / "occupied.yaml", {
        "fps": 15, "timeline": [{"from": 0, "to": 60, "objects": ["person"]}],
    })
    for role in ("A", "B", "RGB"):
        node = config(f"field/node_{role.lower()}.yaml")
        node["link"].update(hub=addresses["C"], bind=addresses[role])
        node["source"] = {"name": "dummy", "options": {
            "scenario": str(empty), "width": 320, "height": 240, "loop": True,
        }}
        node["model"] = {"name": "dummy", "options": {}}
        node["evidence"]["url"] = base_url + "/api/evidence"
        paths[role] = write_yaml(logs / f"{role}.yaml", node)
        if role == "B":
            node["source"]["options"]["scenario"] = str(occupied)
            paths["B occupied"] = write_yaml(logs / "B-occupied.yaml", node)

    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(repo / "src"), env.get("PYTHONPATH"))))
    opener = build_opener(ProxyHandler({}))
    active = {}

    with ExitStack() as processes:
        def start(role, key=None):
            with (logs / f"{role}.log").open("ab") as log:
                process = subprocess.Popen(
                    [sys.executable, "-u", "-m", "psafe", "--config", str(paths[key or role])],
                    cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=log,
                    stderr=subprocess.STDOUT,
                )
            processes.callback(stop, process)
            active[role] = process

        def request(path, data=None):
            body = None if data is None else json.dumps(data).encode("utf-8")
            req = Request(base_url + path, data=body, headers={"Content-Type": "application/json"})
            with opener.open(req, timeout=1) as response:
                return response.read()

        def state():
            for role, process in active.items():
                if process.poll() is not None:
                    raise RuntimeError(f"{role} exited with {process.returncode}; see {role}.log")
            try:
                return json.loads(request("/api/state"))
            except OSError:
                return {}

        def wait_state(predicate, label):
            def ready():
                current = state()
                return current if current.get("wizard") and predicate(current) else None
            return poll(ready, label)

        def step(expected):
            return wait_state(lambda msg: msg["wizard"]["step"] == expected, expected)

        def click(action, current=None):
            body = {} if current is None else {"token": current["wizard"]["token"]}
            reply = json.loads(request("/api/wizard/" + action, body))
            if not reply.get("accepted"):
                raise RuntimeError(f"{action} rejected: {reply}")

        def inspect():
            click("start", step("STANDBY"))
            click("q1_yes", step("Q1"))

        def display_log():
            return (logs / "D.log").read_text(encoding="utf-8", errors="replace")

        def expect_output(marker, offset=0):
            poll(lambda: marker in display_log()[offset:], f"D output {marker}", timeout=6)

        def expect_permit(message, allowed):
            if message["signal"]["permit"] is not allowed:
                raise RuntimeError(f"Unexpected permit in {message['wizard']['step']}: {message['signal']}")

        for role in ("C", "A", "B", "RGB", "D"):
            start(role)
        print("Started five roles:", ", ".join(f"{role}={p.pid}" for role, p in active.items()), flush=True)
        print(f"Browser: {base_url}/", flush=True)
        wait_state(lambda msg: {n["name"] for n in msg["nodes"] if n["alive"]}
                   == {"A", "B", "RGB"}, "UDP reports from A, B and RGB")
        if not request("/"):
            raise RuntimeError("C returned an empty screen")

        inspect()
        pass_q2 = step("PASS_Q2")
        expect_permit(pass_q2, False)
        expect_output("LED green (ok)")
        offset = len(display_log())
        click("q2_yes", pass_q2)
        expect_permit(step("PERMIT"), True)
        expect_output("LED green +허가 (ok)", offset)
        print("PASS: Empty vehicle -> Q2 -> D receives permit", flush=True)

        click("admin_reset")
        stop(active.pop("B"))
        start("B", "B occupied")
        offset = len(display_log())
        inspect()
        warning = step("WARN_OCCUPIED")
        expect_permit(warning, False)
        if "B" not in warning["wizard"]["occupied_nodes"]:
            raise RuntimeError("Warning did not identify B")
        expect_output("LED red (ok)", offset)
        expect_output("voice: occupied", offset)
        photo = wait_state(lambda msg: msg["wizard"]["evidence"], "evidence from B")
        if not request(photo["wizard"]["evidence"][0]).startswith(b"\xff\xd8"):
            raise RuntimeError("Evidence was not a JPEG")
        print("PASS: Occupied B -> warning, mock LED, voice and evidence JPEG", flush=True)

        click("admin_reset")
        stop(active.pop("B"))
        start("B")
        stop(active.pop("RGB"))
        offset = len(display_log())
        inspect()
        unknown = step("WARN_UNKNOWN")
        expect_permit(unknown, False)
        if "RGB" not in unknown["wizard"]["unknown_nodes"]:
            raise RuntimeError("Warning did not identify the missing RGB node")
        expect_output("LED red (ok)", offset)
        print("PASS: RGB process stopped -> inspection refused", flush=True)

        start("RGB")
        click("admin_reset")
        inspect()
        click("q2_yes", step("PASS_Q2"))
        expect_permit(step("PERMIT"), True)
        offset = len(display_log())
        stop(active.pop("C"))
        expect_output("LED red (link_lost)", offset)
        expect_output("voice: link_lost", offset)
        print("PASS: RGB recovered; C stopped during permit -> D revokes permit", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="ExitGuard main checkout")
    args = parser.parse_args()
    repo = args.repo.resolve()
    if not (repo / "config/field/hub_c.yaml").is_file():
        parser.error("start in the main checkout or pass --repo to it")
    logs = Path(tempfile.mkdtemp(prefix="exitguard_e2e_"))
    print(f"Logs and temporary configs: {logs}", flush=True)
    try:
        run(repo, logs)
    except (OSError, KeyError, RuntimeError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
