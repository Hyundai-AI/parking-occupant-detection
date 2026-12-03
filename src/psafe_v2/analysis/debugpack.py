"""선별 8장 디버그 팩: 분석 한 번(동결 또는 lab 이벤트)마다 폴더 하나를 만든다.

    <팩 폴더>/
      sheet.jpg      선별한 프레임 격자 (시각 순). 칸마다
                       초록 박스 = 센 사람 (psafe 기준), 주황 박스 = 못 센 사람 후보
                         (숫자만 = 신뢰도 미달, 숫자+R = ROI 밖이라 안 셈)
                       파란 선 = ROI, 노란 테두리 = 최소 인원을 정한 프레임
                       윗줄 = 순번 · 시간 칸 · 구간 시작부터 초 · 사람 수 · 선별 점수 · 선명도 · 움직임
      timeline.png   구간 전체 프레임의 움직임(빨강)·선명도(초록) + 시간 칸 경계(회색) + 고른 프레임(세로선, 사람 수)
      frames/        고른 프레임 원본 크기 (박스를 그린 것)
      result.json    분석 요약 + 프레임별 상세 + 타임라인 숫자
    <팩 폴더의 부모>/index.html   팩 목록 (sheet 미리보기, 최소 인원)

알고리즘 개선용으로 "왜 이 인원이 나왔나"를 사람이 보는 도구다. 판정·화면에는 쓰지 않는다.
사람이 찍힌 사진이므로 현장(Pi)에서는 dump_dir를 지정한 시험에서만 쓴다 (개인정보 E14).
"""

from __future__ import annotations

import html
import json
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np

from psafe.node.roi import Roi
from psafe_v2.analysis.analyze import AnalysisResult, FrameResult
from psafe_v2.recording.buffer import BufferedFrame

TILE_W = 480
COLS = 4
GREEN, ORANGE, BLUE, YELLOW, RED, WHITE = (0, 220, 0), (0, 150, 255), (255, 160, 0), (0, 230, 255), (0, 0, 255), (255, 255, 255)


def _decode(f: BufferedFrame) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(f.jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        img = np.zeros((max(1, f.height), max(1, f.width), 3), np.uint8)
    return img


def near_label(b, roi: Roi | None) -> str:
    """후보 박스 라벨: ROI 밖이면 'R'을 붙여 '신뢰도 미달'과 구분한다."""
    outside = roi is not None and not roi.touches(tuple(b[:4]))
    return f"{b[4]:.2f}" + ("R" if outside else "")


def _box(img, b, color, thick, label=None):
    h, w = img.shape[:2]
    x1, y1, x2, y2, conf = b
    p1, p2 = (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h))
    cv2.rectangle(img, p1, p2, color, thick)
    cv2.putText(img, label or f"{conf:.2f}", (p1[0] + 2, max(12, p1[1] - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color,
                1, cv2.LINE_AA)


def annotate(f: BufferedFrame, r: FrameResult, roi_polygon: Sequence[Sequence[float]] | None,
             t0: float, index: int, best: bool) -> np.ndarray:
    """고른 프레임 1장에 ROI·박스·설명을 그린다 (원본 크기)."""
    img = _decode(f)
    h, w = img.shape[:2]
    if roi_polygon:
        pts = np.array([[int(x * w), int(y * h)] for x, y in roi_polygon], np.int32)
        cv2.polylines(img, [pts], True, BLUE, 1, cv2.LINE_AA)
    roi = Roi(roi_polygon) if roi_polygon else None
    for b in r.near:
        _box(img, b, ORANGE, 1, near_label(b, roi))
    for b in r.boxes:
        _box(img, b, GREEN, 2)
    text = (f"#{index} b{r.bucket} +{r.timestamp - t0:.2f}s n={r.persons} "
            f"s={r.score:.2f} sh={f.sharpness:.0f} mo={f.motion:.1f}")
    cv2.rectangle(img, (0, 0), (w, 22), (0, 0, 0), -1)
    cv2.putText(img, text, (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, WHITE, 1, cv2.LINE_AA)
    if r.error:
        cv2.putText(img, r.error, (4, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.6, RED, 2, cv2.LINE_AA)
    if best:
        cv2.rectangle(img, (0, 0), (w - 1, h - 1), YELLOW, 4)
    return img


def sheet(tiles: list[np.ndarray], header: str) -> np.ndarray:
    cells = []
    for t in tiles:
        s = TILE_W / t.shape[1]
        cells.append(cv2.resize(t, (TILE_W, max(1, int(t.shape[0] * s))), interpolation=cv2.INTER_AREA))
    th = max((c.shape[0] for c in cells), default=TILE_W * 3 // 4)
    cells = [cv2.copyMakeBorder(c, 0, th - c.shape[0], 0, 0, cv2.BORDER_CONSTANT) for c in cells]
    cells += [np.zeros((th, TILE_W, 3), np.uint8)] * ((-len(cells)) % COLS or (COLS if not cells else 0))
    grid = np.vstack([np.hstack(cells[i:i + COLS]) for i in range(0, len(cells), COLS)])
    bar = np.zeros((30, grid.shape[1], 3), np.uint8)
    cv2.putText(bar, header, (6, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.6, WHITE, 1, cv2.LINE_AA)
    return np.vstack([bar, grid])


def timeline(frames: Sequence[BufferedFrame], result: AnalysisResult, buckets: int,
             motion_threshold: float | None, w: int = 1200, h: int = 240) -> np.ndarray:
    img = np.full((h, w, 3), 24, np.uint8)
    if not frames:
        return img
    ts = np.array([f.timestamp for f in frames])
    t0, t1 = float(ts.min()), float(ts.max())
    span = max(t1 - t0, 1e-6)
    pad = 30
    X = lambda t: int(pad + (t - t0) / span * (w - 2 * pad))  # noqa: E731
    top, bot = 20, h - 30

    def curve(vals, color, vmax):
        vmax = max(vmax, 1e-6)
        pts = np.array([[X(t), int(bot - min(v / vmax, 1.0) * (bot - top))] for t, v in zip(ts, vals)], np.int32)
        cv2.polylines(img, [pts], False, color, 1, cv2.LINE_AA)

    mo = [f.motion for f in frames]
    sh = [f.sharpness for f in frames]
    mo_max = max(max(mo), (motion_threshold or 0) * 2)
    for i in range(1, max(1, buckets)):
        x = X(t0 + span * i / buckets)
        cv2.line(img, (x, top), (x, bot), (90, 90, 90), 1)
    if motion_threshold:
        y = int(bot - motion_threshold / max(mo_max, 1e-6) * (bot - top))
        cv2.line(img, (pad, y), (w - pad, y), (0, 0, 120), 1)
    curve(mo, (60, 60, 255), mo_max)
    curve(sh, (60, 200, 60), max(sh))
    for r in result.frames:
        x = X(r.timestamp)
        color = YELLOW if r.seq == result.best_seq else (GREEN if r.persons else WHITE)
        cv2.line(img, (x, top), (x, bot), color, 2)
        cv2.putText(img, str(r.persons), (x - 4, top - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
    cv2.putText(img, "0s", (pad - 10, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.45, WHITE, 1)
    cv2.putText(img, f"{span:.1f}s  ({len(frames)} frames)  red=motion green=sharpness", (w - 420, h - 10),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, WHITE, 1)
    return img


def write_pack(pack_dir: str | Path, frames: Sequence[BufferedFrame], result: AnalysisResult,
               roi_polygon: Sequence[Sequence[float]] | None = None, meta: dict | None = None,
               buckets: int = 4, motion_threshold: float | None = None) -> Path:
    """팩 폴더 하나를 쓰고 그 경로를 돌려준다. 부모 폴더의 index.html도 갱신한다."""
    pack = Path(pack_dir)
    (pack / "frames").mkdir(parents=True, exist_ok=True)
    by_seq = {f.seq: f for f in frames}
    t0 = min((f.timestamp for f in frames), default=0.0)
    chosen = sorted((r for r in result.frames if r.seq in by_seq), key=lambda r: r.timestamp)
    tiles = []
    for i, r in enumerate(chosen):
        img = annotate(by_seq[r.seq], r, roi_polygon, t0, i, r.seq == result.best_seq)
        cv2.imwrite(str(pack / "frames" / f"{i:02d}_seq{r.seq:06d}_p{r.persons}.jpg"), img,
                    [cv2.IMWRITE_JPEG_QUALITY, 85])
        tiles.append(img)
    header = (f"{pack.name}  min_count={result.min_count}  selected {result.selected}/{result.frames_in}  "
              f"errors {result.errors}  {result.elapsed_s:.2f}s")
    cv2.imwrite(str(pack / "sheet.jpg"), sheet(tiles, header), [cv2.IMWRITE_JPEG_QUALITY, 85])
    cv2.imwrite(str(pack / "timeline.png"), timeline(frames, result, buckets, motion_threshold))
    doc = {**(meta or {}), **result.summary(),
           "timeline": [{"seq": f.seq, "t": round(f.timestamp - t0, 3), "motion": round(f.motion, 2),
                         "sharpness": round(f.sharpness, 1)} for f in frames]}
    (pack / "result.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    write_index(pack.parent)
    return pack


def write_index(root: str | Path) -> Path:
    """root 아래 팩(result.json이 있는 폴더) 목록 html. 최소 인원별 색으로 훑어보기 쉽게."""
    root = Path(root)
    rows = []
    for d in sorted(p for p in root.iterdir() if (p / "result.json").exists()):
        try:
            r = json.loads((d / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        n = r.get("min_count")
        rows.append(f'<tr><td>{html.escape(d.name)}</td><td class="n{n if n is not None else "x"}">{n}</td>'
                    f'<td>{r.get("selected")}/{r.get("frames_in")}</td><td>{r.get("errors")}</td>'
                    f'<td>{r.get("elapsed_s")}</td>'
                    f'<td><a href="{html.escape(d.name)}/sheet.jpg"><img src="{html.escape(d.name)}/sheet.jpg"></a><br>'
                    f'<img src="{html.escape(d.name)}/timeline.png"></td></tr>')
    page = ("<!doctype html><meta charset='utf-8'><title>v2 debug packs</title><style>"
            "body{font-family:sans-serif;background:#111;color:#ddd}td{border-bottom:1px solid #333;padding:4px;"
            "vertical-align:top}img{width:900px}.n0{color:#888}.nx{color:#f55}td[class^=n]{font-size:28px}</style>"
            f"<h3>{html.escape(str(root))} - {len(rows)} packs</h3><table><tr><th>pack</th><th>min</th>"
            "<th>sel</th><th>err</th><th>s</th><th>sheet / timeline</th></tr>" + "".join(rows) + "</table>")
    out = root / "index.html"
    out.write_text(page, encoding="utf-8")
    return out
