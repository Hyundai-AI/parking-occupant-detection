"""측면 카메라 노드 실행 (A·B). 녹화 없이 psafe 노드와 같다 (실시간 YOLO 판정만).

    python -m psafe_v2 --config config/field/node_a.yaml
    python -m psafe_v2 --config config/video_yolo.yaml --mode sync                (영상 파일로 시험)

2026-12-07 팀 결정으로 하차 장면 녹화·사후 분석·C 업로드를 지웠다. 노드 설정(--config)은 psafe와 같은 파일이다.
허브(C)·출력(D) 설정은 받지 않는다 (psafe로 실행).
"""

import argparse
import logging
import sys

from psafe.common.config import ConfigError, is_hub_config, is_output_config, read_yaml


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="psafe_v2", description="camera node (real-time YOLO only)")
    ap.add_argument("--config", required=True, help="camera node config (same file as psafe)")
    ap.add_argument("--mode", choices=["sync", "threaded"], help="override runner.mode")
    ap.add_argument("--max-frames", type=int, default=None, help="sync mode only")
    ap.add_argument("--seconds", type=float, default=None, help="threaded mode only: stop after N s")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("-q", "--quiet", action="store_true", help="hide per-decision logs")
    args = ap.parse_args(argv)

    level = logging.DEBUG if args.verbose else logging.WARNING if args.quiet else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s.%(msecs)03d %(levelname)-5s %(threadName)-9s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )

    from psafe.node.app import build
    from psafe.node.config import parse_config
    from psafe.node.runners import SyncRunner, ThreadedRunner

    try:
        data = read_yaml(args.config)
        if is_hub_config(data) or is_output_config(data):
            logging.error("psafe_v2 runs camera nodes only; run C/D with: python -m psafe --config %s", args.config)
            return 2
        cfg = parse_config(data)
        if args.mode:
            cfg.runner.mode = args.mode
            if cfg.runner.clock == "fake" and args.mode == "threaded":
                cfg.runner.clock = "real"
        c = build(cfg)
    except (ConfigError, FileNotFoundError, ValueError) as e:
        logging.error("config error: %s", e)
        return 2

    try:
        if cfg.runner.mode == "sync":
            SyncRunner(c, max_frames=args.max_frames).run()
            return 0
        result = ThreadedRunner(c, max_seconds=args.seconds).run()
    except (FileNotFoundError, RuntimeError, OSError, ValueError) as e:  # 모델·카메라·영상 열기 실패, 포트 사용 중(E-30)
        logging.error("startup failed: %s", e)
        return 2
    return 1 if result.error else 0


if __name__ == "__main__":
    sys.exit(main())
