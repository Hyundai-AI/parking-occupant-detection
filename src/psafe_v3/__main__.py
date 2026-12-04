"""C + 진입 확인 실행.

    python -m psafe_v3 --config config/field/hub_c.yaml [--entry config/v3/entry.yaml] [--seconds N]

입력 주입 (다른 터미널·장치에서):
    python -m psafe_v3.inject door 1        (입구 문 열림)
    python -m psafe_v3.inject window 1      (창문 열림)
"""

import argparse
import logging
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="psafe_v3", description="hub (C) + entry window check")
    ap.add_argument("--config", required=True, help="hub config (e.g. config/field/hub_c.yaml)")
    ap.add_argument("--entry", default="config/v3/entry.yaml", help="v3 entry config")
    ap.add_argument("--seconds", type=float, default=None, help="stop after N s")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s.%(msecs)03d %(levelname)-5s %(threadName)-9s %(name)s | %(message)s",
                        datefmt="%H:%M:%S")

    from psafe.common.config import ConfigError, is_hub_config, read_yaml
    from psafe.hub import HubRunner, build_hub
    from psafe.hub.config import parse_hub_config
    from psafe_v3.config import load_v3_config
    from psafe_v3.extension import EntryExtension
    from psafe_v3.inputs import InputServer, InputState

    try:
        data = read_yaml(args.config)
        if not is_hub_config(data):
            logging.error("psafe_v3 runs the hub (C) only: %s is not a hub config", args.config)
            return 2
        v3 = load_v3_config(args.entry)
        try:
            from psafe.ui import register_server_outputs
            register_server_outputs()
        except ModuleNotFoundError:
            logging.warning("ui 계층(psafe.ui)이 없어 등록된 출력이 없습니다")
        hub = build_hub(parse_hub_config(data))
        inputs = InputState()
        EntryExtension(v3.entry, inputs).attach(hub)
    except (ConfigError, KeyError, ValueError, OSError) as e:
        logging.error("config error: %s", e)
        return 2
    server = InputServer(inputs, v3.input_bind)
    server.open()
    try:
        result = HubRunner(hub, max_seconds=args.seconds).run()
    except OSError as e:
        logging.error("startup failed: %s", e)
        return 2
    finally:
        server.close()
    return 1 if result.error else 0


if __name__ == "__main__":
    sys.exit(main())
