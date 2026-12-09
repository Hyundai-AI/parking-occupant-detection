"""window_band: 회차 시작 때 창문을 찾아 사람 검출 띠를 위아래로 옮긴다. 못 찾으면 기본 영역 전체 또는 고정 띠."""

import numpy as np
import pytest

from psafe.common.packets import Detection, FrameDetections, FramePacket
from psafe.node.detectors import DETECTORS
from psafe.node.detectors.window_band import Band, WindowBandDetector, choose_band

W, H = 1280, 640          # 현장 기본 영역 (가로 전체 x 세로 640)


class FakeModel:
    """YoloOnnxDetector 대역: 입력 크기(_hw)와 정해 둔 검출 결과, 받은 이미지 크기 기록."""

    def __init__(self, hw, results=None):
        self._hw = hw
        self.results = list(results or [])     # predict마다 하나씩 (끝나면 마지막 것 반복)
        self.seen = []                          # predict가 받은 이미지 (높이, 너비)
        self.loaded = self.closed = False

    def load(self):
        self.loaded = True

    def warmup(self):
        pass

    def close(self):
        self.closed = True

    def predict(self, pkt):
        self.seen.append(pkt.image.shape[:2])
        objs = self.results[min(len(self.seen) - 1, len(self.results) - 1)] if self.results else ()
        return FrameDetections(pkt.seq, pkt.timestamp, tuple(objs), "fake", 1.0)


def win(conf, x1, y1, x2, y2):
    """창문 박스 (입력 이미지 픽셀 -> 정규화)."""
    return Detection("side_window", conf, (x1 / W, y1 / H, x2 / W, y2 / H))


def person(conf, x1, y1, x2, y2):
    return Detection("person", conf, (x1, y1, x2, y2))


def make(window_results, band_results=None, full_results=None, **kw):
    models = {}

    def factory(weights, conf, classes, cmap):
        if weights == "w":
            models["w"] = FakeModel((320, 640), window_results)
        elif weights == "b":
            models["b"] = FakeModel((192, 640), band_results)
        else:
            models["f"] = FakeModel((320, 640), full_results)
        return models[weights[0]]

    d = WindowBandDetector("w", "b", "f", _factory=factory, **kw)
    d.load()
    return d, models


def pkt(seq=0):
    return FramePacket(seq, seq * 0.1, "t", np.zeros((H, W, 3), np.uint8))


# ---- 띠 고르기 ----

def test_choose_band_centers_on_window_with_margin():
    b = choose_band([(0.9, (0.0, 300 / H, 1.0, 420 / H))], W, H, 384, 0.15)
    assert b.h == 384 and b.conf == 0.9
    assert b.y0 == round(360 - 192)                      # 창문 가운데 360에 띠 가운데를 맞춤
    assert b.y0 <= 300 - 18 and b.y0 + b.h >= 420 + 18   # 위아래 여유(120*0.15)까지 들어감


def test_choose_band_clamps_to_image_edges():
    top = choose_band([(0.8, (0.1, 0.0, 0.9, 60 / H))], W, H, 384, 0.15)
    bottom = choose_band([(0.8, (0.1, 600 / H, 0.9, 1.0))], W, H, 384, 0.15)
    assert top.y0 == 0 and bottom.y0 == H - 384


def test_choose_band_merges_window_pieces():
    """사람이 창문 가운데를 가려 두 조각으로 잡혀도 하나의 창문으로 본다."""
    b = choose_band([(0.8, (0.05, 280 / H, 0.30, 380 / H)), (0.9, (0.60, 260 / H, 0.98, 390 / H))],
                    W, H, 384, 0.0)
    assert b.window == (64, 260, 1254, 390) and b.conf == 0.9


def test_choose_band_none_when_window_too_tall_or_missing():
    assert choose_band([], W, H, 384, 0.15) is None
    assert choose_band([(0.9, (0.0, 100 / H, 1.0, 460 / H))], W, H, 384, 0.15) is None   # 360+여유 > 384


# ---- 검출기 동작 ----

def test_window_found_switches_to_band_and_maps_boxes_back():
    d, m = make([[win(0.95, 60, 300, 1270, 420)]],
                band_results=[[person(0.8, 0.4, 0.25, 0.5, 0.75)]],
                full_results=[[person(0.7, 0.1, 0.1, 0.2, 0.2)]], window_frames=1)
    first = d.predict(pkt(0))                             # 마지막으로 찾아 보는 장: 띠를 정하고 바로 띠로 찾음
    assert m["w"].seen == [(H, W)] and m["f"].seen == []
    assert first.model_name == "window_band:band@168" and d.band.y0 == 168
    # 사람 모델 640x192에는 띠(384행)만 들어간다
    assert m["b"].seen == [(384, W)]
    (o,) = first.objects
    assert o.bbox[0] == 0.4 and o.bbox[1] == pytest.approx((168 + 0.25 * 384) / H)
    assert o.bbox[3] == pytest.approx((168 + 0.75 * 384) / H)
    d.predict(pkt(1))
    assert len(m["w"].seen) == 1                         # 창문은 회차마다 한 번만 찾는다
    assert m["b"].seen == [(384, W), (384, W)] and m["f"].seen == []
    assert d.stats == {"sessions": 1, "found": 1, "not_found": 0}


def test_window_not_found_uses_full_input_for_whole_session():
    d, m = make([[]], band_results=[[]], full_results=[[person(0.7, 0.1, 0.1, 0.2, 0.2)]], window_frames=3)
    for i in range(6):
        out = d.predict(pkt(i))
        assert out.model_name == "window_band:full" and out.objects[0].bbox == (0.1, 0.1, 0.2, 0.2)
    assert len(m["w"].seen) == 3 and len(m["f"].seen) == 6 and m["b"].seen == []
    assert d.band is None and d.stats["not_found"] == 1


def test_low_confidence_or_other_class_is_not_a_window():
    d, m = make([[win(0.29, 60, 300, 1270, 420), Detection("person", 0.99, (0, 0.4, 1, 0.6))]],
                window_frames=1)
    d.predict(pkt())
    assert d.band is None


def test_best_of_window_frames_is_kept():
    """회차 시작 3장 중 가장 확실한 창문으로 띠를 정한다 (첫 장이 가려져도)."""
    d, m = make([[], [win(0.5, 60, 200, 1270, 300)], [win(0.9, 60, 300, 1270, 420)]], window_frames=3)
    for i in range(3):
        d.predict(pkt(i))
    assert d.band.conf == 0.9 and d.band.y0 == 168
    assert len(m["f"].seen) == 2 and len(m["b"].seen) == 1   # 정한 3번째 장부터 띠


def test_reset_starts_new_session_and_searches_again():
    d, m = make([[win(0.9, 60, 300, 1270, 420)], [win(0.9, 60, 100, 1270, 200)]], window_frames=1)
    d.predict(pkt(0))
    assert d.band.y0 == 168
    d.reset()                                             # 노드가 다시 깨어남 (다음 차)
    assert d.band is None
    d.predict(pkt(1))
    assert d.band.y0 == 0 and len(m["w"].seen) == 2 and d.stats["sessions"] == 2


def test_rejects_bad_settings_and_is_registered():
    with pytest.raises(ValueError):
        make([[]], window_conf=0)
    with pytest.raises(ValueError):
        make([[]], window_frames=0)
    with pytest.raises(ValueError):
        make([[]], margin=1.5)
    assert "window_band" in DETECTORS._items


# ---- 창문을 못 찾으면 고정 띠 (fallback_y, 2026-12-09) ----

def make_fixed(window_results, band_results=None, fallback_y=128, **kw):
    models = {}

    def factory(weights, conf, classes, cmap):
        models[weights] = FakeModel((320, 640) if weights == "w" else (192, 640),
                                    window_results if weights == "w" else band_results)
        return models[weights]

    d = WindowBandDetector("w", "b", _factory=factory, fallback_y=fallback_y, **kw)
    d.load()
    return d, models


def test_no_window_uses_fixed_old_band_with_band_model():
    d, m = make_fixed([[]], band_results=[[person(0.8, 0.4, 0.5, 0.5, 1.0)]], window_frames=3)
    assert d.full_model is None and set(m) == {"w", "b"}           # 기본 모델은 만들지 않는다
    for i in range(5):
        out = d.predict(pkt(i))
        assert out.model_name == "window_band:fixed@128"           # 찾아 보는 3장 동안에도 고정 띠
        (o,) = out.objects
        assert o.bbox[1] == pytest.approx((128 + 0.5 * 384) / H) and o.bbox[3] == pytest.approx(512 / H)
    assert len(m["w"].seen) == 3 and m["b"].seen == [(384, W)] * 5
    assert d.band is None and d.stats["not_found"] == 1
    assert d.current_band(W, H) == Band(128, 384, None, 0.0)


def test_window_found_overrides_fixed_band():
    d, m = make_fixed([[], [win(0.95, 60, 300, 1270, 420)]], window_frames=2)
    assert d.predict(pkt(0)).model_name == "window_band:fixed@128"   # 아직 찾는 중
    assert d.predict(pkt(1)).model_name == "window_band:band@168"    # 마지막 장에서 창문 띠로
    d.predict(pkt(2))
    assert d.band.y0 == 168 and d.stats["found"] == 1 and len(m["w"].seen) == 2
    d.reset()                                                          # 다음 회차: 다시 고정 띠부터
    m["w"].results = [[]]
    for i in range(2):
        d.predict(pkt(3 + i))
    assert d.band is None and d.predict(pkt(9)).model_name == "window_band:fixed@128"


def test_fixed_band_is_clamped_inside_image():
    d, _ = make_fixed([[]], fallback_y=500, window_frames=1)
    assert d.current_band(W, H).y0 == H - 384


def test_needs_full_weights_or_fallback_y():
    with pytest.raises(ValueError, match="full_weights or fallback_y"):
        WindowBandDetector("w", "b", _factory=lambda *a: FakeModel((192, 640)))
    for bad in (-1, 1.5, True):
        with pytest.raises(ValueError, match="fallback_y"):
            WindowBandDetector("w", "b", _factory=lambda *a: FakeModel((192, 640)), fallback_y=bad)


def test_band_class_dataclass():
    assert Band(1, 2, (0, 0, 1, 1), 0.5).h == 2


def test_activity_gate_resets_detector_on_wake():
    """노드가 깨어날 때(C: active) 검출기의 reset()을 부른다 -> window_band가 창문을 다시 찾는다."""
    from types import SimpleNamespace

    from psafe.node.pipeline import ActivityGate

    calls = []
    link = SimpleNamespace(active=lambda now: state["active"])
    state = {"active": False}
    c = SimpleNamespace(link=link, cfg=SimpleNamespace(link=SimpleNamespace(rest_on_standby=True)),
                        clock=SimpleNamespace(now=lambda: 0.0),
                        fsm=SimpleNamespace(reset=lambda: calls.append("fsm")),
                        health=SimpleNamespace(reset=lambda: calls.append("health")),
                        detector=SimpleNamespace(reset=lambda: calls.append("detector")))
    g = ActivityGate()
    assert g.check(c) is False
    state["active"] = True
    assert g.check(c) is True and calls == ["fsm", "health", "detector"]
