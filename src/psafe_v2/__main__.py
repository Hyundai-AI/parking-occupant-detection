"""카메라 노드 + 하차 장면 녹화 실행 (트랙 2).

    python -m psafe_v2 --config config/field/node_a.yaml
    python -m psafe_v2 --config config/field/node_a.yaml --dump-dir ~/v2_dump     (현장 시험: 동결 구간 저장)
    python -m psafe_v2 --config config/video_yolo.yaml --mode sync                (영상 파일로 시험)

노드 설정(--config)은 psafe와 같은 파일을 그대로 쓴다. 녹화 설정은 --recording (기본 config/v2/recording.yaml).
psafe 노드와 동작이 같고, 녹화만 더해진다. 허브(C)·출력(D) 설정은 받지 않는다 (psafe로 실행).
"""

import argparse
import logging
import sys

from psafe.common.config import ConfigError, is_hub_config, is_output_config, read_yaml


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="psafe_v2", description="camera node + exit-scene recording (v2 track 2)")
    ap.add_argument("--config", required=True, help="camera node config (same file as psafe)")
    ap.add_argument("--recording", default="config/v2/recording.yaml", help="v2 recording config")
    ap.add_argument("--dump-dir", help="write frozen segments to this folder (field test only; overrides dump_dir)")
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
    from psafe_v2.config import load_v2_config
    from psafe_v2.node import attach_recording

    try:
        data = read_yaml(args.config)
        if is_hub_config(data) or is_output_config(data):
            logging.error("psafe_v2 runs camera nodes only; run C/D with: python -m psafe --config %s", args.config)
            return 2
        cfg = parse_config(data)
        v2 = load_v2_config(args.recording)
        if args.dump_dir is not None:
            if not args.dump_dir.strip():
                raise ConfigError("--dump-dir: must be a folder path")
            v2.dump_dir = args.dump_dir
        if args.mode:
            cfg.runner.mode = args.mode
            if cfg.runner.clock == "fake" and args.mode == "threaded":
                cfg.runner.clock = "real"
        c = build(cfg)
    except (ConfigError, FileNotFoundError, ValueError) as e:
        logging.error("config error: %s", e)
        return 2

    src = None
    try:
        src = attach_recording(c, v2)    # 분석 검출기 load·warmup 포함 (모델 파일이 없으면 여기서 실패)
        if cfg.runner.mode == "sync":
            SyncRunner(c, max_frames=args.max_frames).run()
            return 0
        result = ThreadedRunner(c, max_seconds=args.seconds).run()
    except (FileNotFoundError, RuntimeError, OSError, ValueError) as e:  # 모델·카메라·영상 열기 실패, 포트 사용 중(E-30)
        logging.error("startup failed: %s", e)
        return 2
    finally:
        if src is not None and src.analysis is not None:
            src.analysis.close()         # 소스를 열기 전에 실패한 경우까지 (여러 번 불러도 된다)
    return 1 if result.error else 0


if __name__ == "__main__":
    sys.exit(main())
