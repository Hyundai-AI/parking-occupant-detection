"""입력 주입 도구: python -m psafe_v3.inject <door|window> <0|1> [--url http://<C>:8090]"""

import argparse
import json
import sys
import urllib.request


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="psafe_v3.inject")
    ap.add_argument("name", choices=["door", "window"])
    ap.add_argument("value", choices=["0", "1"])
    ap.add_argument("--url", default="http://127.0.0.1:8090")
    a = ap.parse_args(argv)
    req = urllib.request.Request(f"{a.url.rstrip('/')}/api/input/{a.name}", data=a.value.encode(), method="POST")
    with urllib.request.urlopen(req, timeout=3) as r:
        print(json.loads(r.read()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
