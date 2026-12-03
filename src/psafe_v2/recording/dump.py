"""동결 구간을 디스크에 저장 (현장 시험 전용, 기본 OFF).

원칙은 RAM 전용이다 (SCENARIOS E14). 12/05~06 현장 시험의 원본 장면은 이후 psafe_lab 검증 데이터가
되므로, 설정 `dump_dir`을 지정한 경우에만 저장한다. 켜져 있으면 시작할 때 경고를 남긴다.

    <dump_dir>/<node>_s<세션>_<first|second>_<시각>/
        000123_12.345678.jpg      (seq_촬영시각)
        meta.json                  프레임 목록 + 동결 정보
"""

import json
import logging
import time
from pathlib import Path

from psafe_v2.recording.source import FreezeEvent

log = logging.getLogger("psafe_v2.dump")


class DumpWriter:
    def __init__(self, root: str | Path, node: str):
        self.root = Path(root)
        self.node = node
        log.warning("recording dump is ON: frozen frames are written to %s (field test only, E14)", self.root)

    def __call__(self, ev: FreezeEvent) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        d = self.root / f"{self.node}_s{ev.session:04d}_{ev.kind.value}_{stamp}"
        d.mkdir(parents=True, exist_ok=True)
        files = []
        for f in ev.frames:
            name = f"{f.seq:06d}_{f.timestamp:.6f}.jpg"
            (d / name).write_bytes(f.jpeg)
            files.append({"file": name, "seq": f.seq, "timestamp": f.timestamp,
                          "width": f.width, "height": f.height, "motion": f.motion, "sharpness": f.sharpness})
        meta = {"node": self.node, "session": ev.session, "kind": ev.kind.value, "until": ev.until,
                "flushed": ev.flushed, "dropped_total": ev.dropped_total, "frames": files}
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info("dumped %d frames -> %s", len(files), d)
