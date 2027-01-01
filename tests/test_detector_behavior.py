"""Characterization tests pinning the current alert behavior of yolo11m_seg_detectfromcctv_V3.PY.

All assertions are derived directly from the original detector implementation
and driven through detect_once / save_alert_state / load_alert_state /
_desired_interval_for with fake driver, fake image bytes, fake YOLO results,
and a controllable clock.
"""

from __future__ import annotations

import base64
import csv
import json
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pytest

from tests.detector_loader import (
    FakeBox,
    FakeDriver,
    FakeMasks,
    FakeResult,
    FakeYOLO,
    load_detector,
)

DETECTOR_PATH = Path(__file__).resolve().parent.parent / "yolo11m_seg_detectfromcctv_V3.PY"

DEFAULT_NAMES = {
    0: "clear_water",
    1: "muddy_water",
    2: "debris_flow",
    3: "large_rock",
}
NAME_TO_ID = {v: k for k, v in DEFAULT_NAMES.items()}


def _make_data_url(height: int = 100, width: int = 100) -> str:
    payload = base64.b64encode(f"FRAME:{height}x{width}".encode("ascii")).decode("ascii")
    return f"data:image/png;base64,{payload}"


def _make_mask(height: int, width: int, y0: int, x0: int, y1: int, x1: int) -> np.ndarray:
    m = np.zeros((height, width), dtype=bool)
    m[y0:y1, x0:x1] = True
    return m


def _rect_mask_pixels(height: int, width: int, area: int) -> np.ndarray:
    """Create a boolean mask with exactly `area` True pixels."""
    m = np.zeros(height * width, dtype=bool)
    m[:area] = True
    return m.reshape((height, width))


def _make_result(
    items: list[tuple[str, float, tuple[int, int, int, int], np.ndarray | None]],
    *,
    names: dict[int, str] | None = None,
) -> FakeResult:
    active_names = names if names is not None else DEFAULT_NAMES
    name_to_id = {v: k for k, v in active_names.items()}
    boxes: list[FakeBox] = []
    mask_list: list[np.ndarray] = []
    any_mask = any(mask is not None for _, _, _, mask in items)
    for label, conf, bbox, mask in items:
        boxes.append(FakeBox(cls_id=name_to_id[label], confidence=conf, bbox=bbox))
        if any_mask:
            if mask is None:
                raise ValueError("If any item has a mask, all items must provide a mask array")
            mask_list.append(mask)
    masks = FakeMasks(np.stack(mask_list, axis=0)) if mask_list else None
    return FakeResult(boxes=boxes, masks=masks, names=active_names)


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = float(start)

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class DetectorHarness:
    def __init__(self, mod: Any, tmp_path: Path, clock: FakeClock) -> None:
        self.mod = mod
        self.tmp_path = tmp_path
        self.clock = clock
        self.model = FakeYOLO("fake.pt", names=DEFAULT_NAMES)
        self.mod.model = self.model
        self.mod.SAVE_ROOT = str(tmp_path / "saved_images")
        self.mod.CAM_STATUS_JS = str(tmp_path / "camera_status.json")
        self.mod.ALERT_STATE_FILE = str(tmp_path / "alert_state.json")
        self.mod.EVENTS_JSONL = str(tmp_path / "logs" / "events.jsonl")
        self.mod.FRAMES_JSONL = str(tmp_path / "logs" / "frames.jsonl")
        self.mod.METRICS_DIR = str(tmp_path / "logs" / "metrics")
        Path(self.mod.METRICS_DIR).mkdir(parents=True, exist_ok=True)
        self.driver = FakeDriver(src=_make_data_url(100, 100))

    def step(
        self,
        cam: str,
        result: FakeResult,
        *,
        at: float | None = None,
        height: int = 100,
        width: int = 100,
    ) -> bool:
        if at is not None:
            self.clock.now = float(at)
        self.driver.src = _make_data_url(height, width)
        self.model.next_result = result
        with mock.patch.object(self.mod.time, "time", side_effect=self.clock.time):
            return self.mod.detect_once(cam, f"https://example.invalid/{cam}", self.driver)

    def read_status_file(self) -> dict[str, Any]:
        return json.loads(Path(self.mod.CAM_STATUS_JS).read_text(encoding="utf-8"))

    def read_events(self) -> list[dict[str, Any]]:
        path = Path(self.mod.EVENTS_JSONL)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def read_frames(self) -> list[dict[str, Any]]:
        path = Path(self.mod.FRAMES_JSONL)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def read_csv_rows(self, cam: str) -> list[dict[str, str]]:
        path = Path(self.mod.METRICS_DIR) / f"{cam}.csv"
        if not path.exists():
            return []
        with path.open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))


@pytest.fixture
def harness(tmp_path: Path):
    clock = FakeClock(1_700_000_000.0)
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        yield DetectorHarness(loaded.module, tmp_path, clock)


# ---------------------------------------------------------------------------
# 1. Basic alert transitions and two-step red escalation
# ---------------------------------------------------------------------------


def test_empty_frame_and_clear_water_stay_green(harness: DetectorHarness):
    cam = "station_alpha"
    assert harness.step(cam, FakeResult()) is True
    assert harness.mod.alert_state[cam] == ("green", 0.0)
    status = harness.read_status_file()[cam]
    assert status["alert"] == "green"
    assert status["yellowReason"] == ""
    assert status["redReason"] == ""
    assert status["overlap_muddy_clear"] is False
    assert harness.mod.red_since_ts.get(cam, 0.0) == 0.0
    assert cam not in harness.mod.red_reason_map
    assert harness.mod.yellow_since_ts.get(cam, 0.0) == 0.0
    assert harness.mod.last_muddy_seen_ts.get(cam, 0.0) == 0.0
    assert list(harness.mod.prev_rock_boxes[cam]) == [[]]
    assert harness.mod.prev_move_cnt[cam] == 0

    rows = harness.read_csv_rows(cam)
    assert len(rows) == 1
    assert rows[0]["alert"] == "green"
    assert rows[0]["yellowReason"] == ""
    assert rows[0]["redReason"] == ""

    assert harness.read_events() == []
    frames = harness.read_frames()
    assert len(frames) == 1
    assert frames[0]["event"] == "frame"
    assert frames[0]["camera"] == cam
    assert frames[0]["alert"] == "green"

    # Clear water frame keeps green.
    harness.clock.advance(1.0)
    clear_res = _make_result([("clear_water", 0.80, (0, 0, 50, 50), _make_mask(100, 100, 0, 0, 50, 50))])
    assert harness.step(cam, clear_res) is True
    assert harness.mod.alert_state[cam] == ("green", 0.0)
    assert harness.read_status_file()[cam]["alert"] == "green"
    assert harness.read_status_file()[cam]["proportion"]["clear_water"] == 0.25
    assert harness.read_status_file()[cam]["confidence"]["clear_water"] == 0.8


def test_muddy_only_turns_yellow_with_muddy_dominant(harness: DetectorHarness):
    cam = "station_beta"
    t0 = harness.clock.now
    muddy_res = _make_result([("muddy_water", 0.70, (0, 0, 40, 40), _make_mask(100, 100, 0, 0, 40, 40))])
    assert harness.step(cam, muddy_res) is True

    assert harness.mod.alert_state[cam] == ("yellow", 0.0)
    assert harness.mod.yellow_since_ts[cam] == t0
    # Existing behavior: last_muddy_seen_ts is NOT updated when entering yellow from green.
    assert harness.mod.last_muddy_seen_ts.get(cam, 0.0) == 0.0

    status = harness.read_status_file()[cam]
    assert status["alert"] == "yellow"
    assert status["yellowReason"] == "muddy_dominant"
    assert status["redReason"] == ""
    assert status["redSince"] is None
    assert status["redHoldUntil"] is None

    events = harness.read_events()
    assert events[-1]["event"] == "alert_change"
    assert events[-1]["prev"] == "green"
    assert events[-1]["curr"] == "yellow"
    assert events[-1]["yellowReason"] == "muddy_dominant"
    assert events[-1]["redReason"] == ""

    rows = harness.read_csv_rows(cam)
    assert rows[-1]["alert"] == "yellow"
    assert rows[-1]["yellowReason"] == "muddy_dominant"
    assert rows[-1]["redReason"] == ""


def test_debris_flow_only_is_yellow_first_round_then_red_second_round(harness: DetectorHarness):
    cam = "station_gamma"
    t0 = harness.clock.now
    debris_res = _make_result([("debris_flow", 0.80, (10, 10, 60, 60), _make_mask(100, 100, 10, 10, 60, 60))])

    # Round 1: green -> yellow with existing yellowReason='muddy_dominant'.
    assert harness.step(cam, debris_res, at=t0) is True
    assert harness.mod.alert_state[cam] == ("yellow", 0.0)
    assert harness.mod.yellow_since_ts[cam] == t0
    assert harness.mod.red_since_ts.get(cam, 0.0) == 0.0
    assert cam not in harness.mod.red_reason_map
    s1 = harness.read_status_file()[cam]
    assert s1["alert"] == "yellow"
    assert s1["yellowReason"] == "muddy_dominant"
    assert s1["redReason"] == ""

    # Round 2: yellow -> red with 86400s hold.
    t1 = t0 + 1.0
    assert harness.step(cam, debris_res, at=t1) is True
    assert harness.mod.alert_state[cam] == ("red", t1 + 86400.0)
    assert harness.mod.red_since_ts[cam] == t1
    assert harness.mod.red_reason_map[cam] == "debris_flow"
    s2 = harness.read_status_file()[cam]
    assert s2["alert"] == "red"
    assert s2["yellowReason"] == ""
    assert s2["redReason"] == "debris_flow"
    assert s2["redSince"] is not None
    assert s2["redHoldUntil"] is not None

    events = harness.read_events()
    assert [e["event"] for e in events] == ["alert_change", "alert_change"]
    assert (events[0]["prev"], events[0]["curr"], events[0]["yellowReason"]) == ("green", "yellow", "muddy_dominant")
    assert (events[1]["prev"], events[1]["curr"], events[1]["redReason"]) == ("yellow", "red", "debris_flow")

    rows = harness.read_csv_rows(cam)
    assert rows[0]["alert"] == "yellow"
    assert rows[0]["yellowReason"] == "muddy_dominant"
    assert rows[1]["alert"] == "red"
    assert rows[1]["redReason"] == "debris_flow"


# ---------------------------------------------------------------------------
# 2. MIN_PROP and BASE_CONF boundaries (and OR semantics)
# ---------------------------------------------------------------------------


def test_min_prop_and_base_conf_boundaries_and_or(harness: DetectorHarness):
    # Using a 100x100 = 10,000 pixel frame: 8 pixels = 0.0008 == MIN_PROP, 7 pixels = 0.0007 < MIN_PROP.
    cam_eq_prop = "station_min_prop_eq"
    res_eq_prop = _make_result([("muddy_water", 0.10, (0, 0, 8, 1), _rect_mask_pixels(100, 100, 8))])
    harness.step(cam_eq_prop, res_eq_prop)
    assert harness.mod.alert_state[cam_eq_prop][0] == "yellow"

    cam_lt_prop = "station_min_prop_lt"
    res_lt_prop = _make_result([("muddy_water", 0.5389, (0, 0, 7, 1), _rect_mask_pixels(100, 100, 7))])
    harness.step(cam_lt_prop, res_lt_prop)
    assert harness.mod.alert_state[cam_lt_prop][0] == "green"

    cam_eq_conf = "station_base_conf_eq"
    res_eq_conf = _make_result([("muddy_water", 0.539, (0, 0, 1, 1), None)])
    harness.step(cam_eq_conf, res_eq_conf)
    assert harness.mod.alert_state[cam_eq_conf][0] == "yellow"

    cam_lt_conf = "station_base_conf_lt"
    res_lt_conf = _make_result([("muddy_water", 0.5389, (0, 0, 1, 1), None)])
    harness.step(cam_lt_conf, res_lt_conf)
    assert harness.mod.alert_state[cam_lt_conf][0] == "green"

    # OR check: high prop + low conf => present; zero prop + exact BASE_CONF => present.
    cam_or_prop = "station_or_prop"
    res_or_prop = _make_result([("debris_flow", 0.01, (0, 0, 10, 1), _rect_mask_pixels(100, 100, 10))])
    harness.step(cam_or_prop, res_or_prop)
    assert harness.mod.alert_state[cam_or_prop][0] == "yellow"

    cam_or_conf = "station_or_conf"
    res_or_conf = _make_result([("debris_flow", 0.539, (0, 0, 10, 10), _rect_mask_pixels(100, 100, 0))])
    harness.step(cam_or_conf, res_or_conf)
    assert harness.mod.alert_state[cam_or_conf][0] == "yellow"


# ---------------------------------------------------------------------------
# 3. Clear vs muddy: overlap compares conf, non-overlap compares prop, ties
# ---------------------------------------------------------------------------


def test_clear_and_muddy_overlap_compares_confidence_including_tie(harness: DetectorHarness):
    overlap_a = _make_mask(100, 100, 0, 0, 30, 30)
    overlap_b = _make_mask(100, 100, 20, 20, 60, 60)  # overlaps on [20:30, 20:30]

    # Muddy has higher conf -> yellow with muddy_vs_clear_overlap (even though muddy prop > clear prop).
    cam_m = "station_ov_muddy"
    res_m = _make_result([
        ("clear_water", 0.60, (0, 0, 30, 30), overlap_a),
        ("muddy_water", 0.70, (20, 20, 60, 60), overlap_b),
    ])
    harness.step(cam_m, res_m)
    sm = harness.read_status_file()[cam_m]
    assert sm["alert"] == "yellow"
    assert sm["overlap_muddy_clear"] is True
    assert sm["yellowReason"] == "muddy_vs_clear_overlap"

    # Clear has higher conf -> green (even though muddy prop is much larger).
    cam_c = "station_ov_clear"
    res_c = _make_result([
        ("clear_water", 0.80, (0, 0, 30, 30), overlap_a),
        ("muddy_water", 0.70, (20, 20, 60, 60), overlap_b),
    ])
    harness.step(cam_c, res_c)
    sc = harness.read_status_file()[cam_c]
    assert sc["alert"] == "green"
    assert sc["overlap_muddy_clear"] is True
    assert sc["yellowReason"] == ""

    # Equal conf -> green (>=).
    cam_tie = "station_ov_tie"
    res_tie = _make_result([
        ("clear_water", 0.75, (0, 0, 30, 30), overlap_a),
        ("muddy_water", 0.75, (20, 20, 60, 60), overlap_b),
    ])
    harness.step(cam_tie, res_tie)
    st = harness.read_status_file()[cam_tie]
    assert st["alert"] == "green"
    assert st["overlap_muddy_clear"] is True
    assert st["yellowReason"] == ""


def test_clear_and_muddy_non_overlap_compares_proportion_including_tie(harness: DetectorHarness):
    left = _make_mask(100, 100, 0, 0, 20, 20)    # 400 px = 0.04
    right = _make_mask(100, 100, 50, 50, 80, 80)  # 900 px = 0.09
    same_right = _make_mask(100, 100, 50, 50, 70, 70)  # 400 px = 0.04

    # Muddy has larger prop -> yellow with muddy_dominant (even though clear conf > muddy conf).
    cam_m = "station_noov_muddy"
    res_m = _make_result([
        ("clear_water", 0.99, (0, 0, 20, 20), left),
        ("muddy_water", 0.55, (50, 50, 80, 80), right),
    ])
    harness.step(cam_m, res_m)
    sm = harness.read_status_file()[cam_m]
    assert sm["alert"] == "yellow"
    assert sm["overlap_muddy_clear"] is False
    assert sm["yellowReason"] == "muddy_dominant"

    # Clear has larger prop -> green (even though muddy conf > clear conf).
    cam_c = "station_noov_clear"
    res_c = _make_result([
        ("clear_water", 0.55, (50, 50, 80, 80), right),
        ("muddy_water", 0.99, (0, 0, 20, 20), left),
    ])
    harness.step(cam_c, res_c)
    sc = harness.read_status_file()[cam_c]
    assert sc["alert"] == "green"
    assert sc["overlap_muddy_clear"] is False
    assert sc["yellowReason"] == ""

    # Equal prop -> green (>=).
    cam_tie = "station_noov_tie"
    res_tie = _make_result([
        ("clear_water", 0.55, (0, 0, 20, 20), left),
        ("muddy_water", 0.99, (50, 50, 70, 70), same_right),
    ])
    harness.step(cam_tie, res_tie)
    st = harness.read_status_file()[cam_tie]
    assert st["alert"] == "green"
    assert st["overlap_muddy_clear"] is False
    assert st["yellowReason"] == ""


# ---------------------------------------------------------------------------
# 4. Rock tracking: consecutive count, reset, IoU 0.30, missing rock, deque cap
# ---------------------------------------------------------------------------


def test_rock_move_counting_reset_and_deque_cap(harness: DetectorHarness):
    cam = "station_rock_green"
    # Stay green: rock moving 3 consecutive times must NOT jump directly to red.
    r1 = _make_result([("large_rock", 0.9, (0, 0, 10, 10), None)])
    r2 = _make_result([("large_rock", 0.9, (50, 50, 60, 60), None)])
    r3 = _make_result([("large_rock", 0.9, (0, 0, 10, 10), None)])
    r4 = _make_result([("large_rock", 0.9, (50, 50, 60, 60), None)])

    harness.step(cam, r1)
    assert harness.mod.prev_move_cnt[cam] == 0
    assert list(harness.mod.prev_rock_boxes[cam]) == [[[0, 0, 10, 10]]]

    harness.step(cam, r2)
    assert harness.mod.prev_move_cnt[cam] == 1
    assert harness.mod.alert_state[cam][0] == "green"

    harness.step(cam, r3)
    assert harness.mod.prev_move_cnt[cam] == 2
    assert harness.mod.alert_state[cam][0] == "green"

    harness.step(cam, r4)
    assert harness.mod.prev_move_cnt[cam] == 3
    # Still green because cur != 'yellow'.
    assert harness.mod.alert_state[cam][0] == "green"
    # Deque capped at MOVE_CONSEC=3 (keeps r2, r3, r4).
    assert len(harness.mod.prev_rock_boxes[cam]) == 3
    assert list(harness.mod.prev_rock_boxes[cam]) == [
        [[50, 50, 60, 60]],
        [[0, 0, 10, 10]],
        [[50, 50, 60, 60]],
    ]

    # Interruption with same rock resets prev_move_cnt to 0.
    harness.step(cam, r4)
    assert harness.mod.prev_move_cnt[cam] == 0

    # Two moves followed by empty-rock frame also resets prev_move_cnt to 0 and appends [].
    harness.step(cam, r3)
    harness.step(cam, r4)
    assert harness.mod.prev_move_cnt[cam] == 2
    harness.step(cam, FakeResult())
    assert harness.mod.prev_move_cnt[cam] == 0
    assert list(harness.mod.prev_rock_boxes[cam])[-1] == []

    # After empty frame, next rock frame does not increment count.
    harness.step(cam, r3)
    assert harness.mod.prev_move_cnt[cam] == 0


def test_rock_iou_030_boundary(harness: DetectorHarness):
    cam = "station_rock_iou"
    # Base box [0, 0, 13, 10] has area 130.
    # Box [7, 0, 20, 10] has area 130, intersection 60, union 200 -> 60 / (200 + 1e-6) < 0.30 (moved).
    # Box [5, 0, 15, 10] vs [0, 0, 10, 10] has intersection 50, union 150 -> 50 / (150 + 1e-6) >= 0.30 (not moved).
    harness.step(cam, _make_result([("large_rock", 0.9, (0, 0, 13, 10), None)]))
    harness.step(cam, _make_result([("large_rock", 0.9, (7, 0, 20, 10), None)]))
    assert harness.mod.prev_move_cnt[cam] == 1

    # Also verify exact-ratio box [0, 0, 10, 10] -> [0, 0, 10, 3]: 30 / (100 + 1e-6) < 0.30 (moved).
    harness.step(cam, _make_result([("large_rock", 0.9, (0, 0, 10, 10), None)]))
    harness.step(cam, _make_result([("large_rock", 0.9, (0, 0, 10, 3), None)]))
    assert harness.mod.prev_move_cnt[cam] == 3

    # Non-move: [0, 0, 10, 10] -> [0, 0, 10, 4] has IoU ~ 0.40 >= 0.30, resets count.
    harness.step(cam, _make_result([("large_rock", 0.9, (0, 0, 10, 10), None)]))
    harness.step(cam, _make_result([("large_rock", 0.9, (0, 0, 10, 4), None)]))
    assert harness.mod.prev_move_cnt[cam] == 0

    # Check direct iou_box helper around 0.30 including exact threshold.
    assert harness.mod.iou_box([0, 0, 10, 10], [0, 0, 10, 3]) < 0.30
    assert harness.mod.iou_box([0, 0, 10, 10], [0, 0, 10, 3.000001]) >= 0.30


def test_rock_move_escalates_only_from_yellow_and_debris_takes_precedence(harness: DetectorHarness):
    cam = "station_rock_yellow"
    t0 = harness.clock.now
    muddy = ("muddy_water", 0.80, (0, 0, 20, 20), _make_mask(100, 100, 0, 0, 20, 20))
    rock_a = ("large_rock", 0.90, (0, 0, 10, 10), _make_mask(100, 100, 0, 0, 10, 10))
    rock_b = ("large_rock", 0.90, (60, 60, 70, 70), _make_mask(100, 100, 60, 60, 70, 70))

    harness.step(cam, _make_result([muddy, rock_a]), at=t0)
    assert harness.mod.alert_state[cam][0] == "yellow"
    harness.step(cam, _make_result([muddy, rock_b]), at=t0 + 1)
    assert harness.mod.prev_move_cnt[cam] == 1
    assert harness.mod.alert_state[cam][0] == "yellow"
    harness.step(cam, _make_result([muddy, rock_a]), at=t0 + 2)
    assert harness.mod.prev_move_cnt[cam] == 2
    assert harness.mod.alert_state[cam][0] == "yellow"
    harness.step(cam, _make_result([muddy, rock_b]), at=t0 + 3)
    assert harness.mod.prev_move_cnt[cam] == 3
    assert harness.mod.alert_state[cam] == ("red", t0 + 3 + 86400.0)
    assert harness.mod.red_reason_map[cam] == "large_rock_move"
    assert harness.read_status_file()[cam]["redReason"] == "large_rock_move"

    # When both debris_flow and rock_moved occur in yellow, redReason is 'debris_flow'.
    cam2 = "station_debris_and_rock"
    debris = ("debris_flow", 0.80, (20, 20, 40, 40), _make_mask(100, 100, 20, 20, 40, 40))
    harness.step(cam2, _make_result([muddy, rock_a]), at=t0)
    harness.step(cam2, _make_result([muddy, rock_b]), at=t0 + 1)
    harness.step(cam2, _make_result([muddy, rock_a]), at=t0 + 2)
    harness.step(cam2, _make_result([muddy, debris, rock_b]), at=t0 + 3)
    assert harness.mod.prev_move_cnt[cam2] == 3
    assert harness.mod.alert_state[cam2][0] == "red"
    assert harness.mod.red_reason_map[cam2] == "debris_flow"
    assert harness.read_status_file()[cam2]["redReason"] == "debris_flow"


# ---------------------------------------------------------------------------
# 5. Red lock hold, expiry boundaries, cleanup, and red_since backfill
# ---------------------------------------------------------------------------


def test_red_hold_ignores_clear_keeps_expire_updates_rocks_and_backfills_since(harness: DetectorHarness):
    cam = "station_red_hold"
    t0 = 1_700_000_000.0
    exp = t0 + 86400.0
    # Simulate restored red state with missing red_since_ts.
    harness.mod.alert_state[cam] = ("red", exp)
    harness.mod.red_reason_map[cam] = "large_rock_move"
    harness.mod.red_since_ts.pop(cam, None)

    clear_rock_a = _make_result([
        ("clear_water", 0.90, (0, 0, 50, 50), _make_mask(100, 100, 0, 0, 50, 50)),
        ("large_rock", 0.90, (0, 0, 10, 10), _make_mask(100, 100, 0, 0, 10, 10)),
    ])
    clear_rock_b = _make_result([
        ("clear_water", 0.90, (0, 0, 50, 50), _make_mask(100, 100, 0, 0, 50, 50)),
        ("large_rock", 0.90, (70, 70, 80, 80), _make_mask(100, 100, 70, 70, 80, 80)),
    ])

    harness.step(cam, clear_rock_a, at=t0 + 100.0)
    assert harness.mod.alert_state[cam] == ("red", exp)
    assert harness.mod.red_since_ts[cam] == t0
    assert harness.read_status_file()[cam]["alert"] == "red"
    assert harness.read_status_file()[cam]["redReason"] == "large_rock_move"

    # Note: redReason prefers camera_status[cam]['redReason'] over red_reason_map[cam] while locked.
    harness.mod.camera_status[cam] = {"redReason": "status_override"}
    harness.step(cam, clear_rock_a, at=t0 + 200.0)
    assert harness.mod.alert_state[cam] == ("red", exp)
    assert harness.read_status_file()[cam]["redReason"] == "status_override"
    harness.mod.camera_status.pop(cam, None)

    # Just before expiry: now = exp - 0.1 still holds red and rock tracking still updates.
    harness.step(cam, clear_rock_b, at=exp - 0.1)
    assert harness.mod.alert_state[cam] == ("red", exp)
    assert harness.mod.prev_move_cnt[cam] == 1
    assert len(harness.mod.prev_rock_boxes[cam]) == 3
    assert harness.read_status_file()[cam]["redReason"] == "large_rock_move"

    # No alert_change event during hold.
    assert harness.read_events() == []
    assert [e["event"] for e in harness.read_frames()] == ["frame", "frame", "frame"]

    # Exact boundary: now == exp -> lock HAS expired, clears red_since_ts & red_reason_map -> green.
    harness.step(cam, clear_rock_b, at=exp)
    assert harness.mod.alert_state[cam] == ("green", 0.0)
    assert cam not in harness.mod.red_since_ts
    assert cam not in harness.mod.red_reason_map
    assert harness.read_status_file()[cam]["alert"] == "green"
    assert harness.read_status_file()[cam]["redReason"] == ""
    assert harness.read_events()[-1]["event"] == "alert_change"
    assert harness.read_events()[-1]["prev"] == "red"
    assert harness.read_events()[-1]["curr"] == "green"


def test_red_expiry_to_yellow_and_debris_requires_two_rounds(harness: DetectorHarness):
    t0 = 1_700_000_000.0
    exp = t0 + 86400.0

    # Expiry into muddy -> yellow.
    cam_y = "station_exp_yellow"
    harness.mod.alert_state[cam_y] = ("red", exp)
    harness.mod.red_since_ts[cam_y] = t0
    harness.mod.red_reason_map[cam_y] = "debris_flow"
    muddy = _make_result([("muddy_water", 0.80, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))])
    harness.step(cam_y, muddy, at=exp)
    assert harness.mod.alert_state[cam_y] == ("yellow", 0.0)
    assert harness.mod.yellow_since_ts[cam_y] == exp
    assert cam_y not in harness.mod.red_since_ts
    assert cam_y not in harness.mod.red_reason_map
    assert harness.read_status_file()[cam_y]["yellowReason"] == "muddy_dominant"

    # Expiry with debris present -> yellow first round, red second round.
    cam_d = "station_exp_debris"
    harness.mod.alert_state[cam_d] = ("red", exp)
    harness.mod.red_since_ts[cam_d] = t0
    harness.mod.red_reason_map[cam_d] = "debris_flow"
    debris = _make_result([("debris_flow", 0.85, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))])
    harness.step(cam_d, debris, at=exp)
    assert harness.mod.alert_state[cam_d] == ("yellow", 0.0)
    assert cam_d not in harness.mod.red_since_ts
    assert cam_d not in harness.mod.red_reason_map
    assert harness.read_status_file()[cam_d]["yellowReason"] == "muddy_dominant"

    harness.step(cam_d, debris, at=exp + 1.0)
    assert harness.mod.alert_state[cam_d] == ("red", exp + 1.0 + 86400.0)
    assert harness.mod.red_since_ts[cam_d] == exp + 1.0
    assert harness.mod.red_reason_map[cam_d] == "debris_flow"


# ---------------------------------------------------------------------------
# 6. Yellow exit hysteresis: MIN_YELLOW_SEC=8, YELLOW_CLEAR_SEC=90, last_muddy quirk
# ---------------------------------------------------------------------------


def test_yellow_min_duration_8s_boundary_and_last_muddy_only_updates_when_yellow(harness: DetectorHarness):
    cam = "station_yellow_quirk"
    t0 = 1_700_000_000.0
    muddy = _make_result([("muddy_water", 0.80, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))])
    empty = FakeResult()

    # Enter yellow from green at t0: last_muddy_seen_ts is NOT updated!
    harness.step(cam, muddy, at=t0)
    assert harness.mod.alert_state[cam] == ("yellow", 0.0)
    assert harness.mod.yellow_since_ts[cam] == t0
    assert harness.mod.last_muddy_seen_ts.get(cam, 0.0) == 0.0

    # At t0 + 7.9 (< 8s), empty frame stays yellow due to MIN_YELLOW_SEC.
    harness.step(cam, empty, at=t0 + 7.9)
    assert harness.mod.alert_state[cam] == ("yellow", 0.0)
    assert harness.read_status_file()[cam]["yellowReason"] == "muddy_dominant"

    # At t0 + 8.0 (== 8s), exits to green right at MIN_YELLOW_SEC (not waiting 90s).
    # In the current code, base is already 'green' for an empty frame and last_muddy_seen_ts is still 0.0.
    harness.step(cam, empty, at=t0 + 8.0)
    assert harness.mod.alert_state[cam] == ("green", 0.0)
    assert harness.read_status_file()[cam]["yellowReason"] == ""


def test_yellow_clear_sec_90s_boundary_after_seen_while_yellow(harness: DetectorHarness):
    cam = "station_yellow_90s"
    t0 = 1_700_000_000.0
    muddy = _make_result([("muddy_water", 0.80, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))])
    empty = FakeResult()

    # Frame 1: green -> yellow (last_muddy_seen_ts stays 0.0).
    harness.step(cam, muddy, at=t0)
    assert harness.mod.last_muddy_seen_ts.get(cam, 0.0) == 0.0

    # Frame 2: already yellow + muddy -> last_muddy_seen_ts updates to t0 + 1.0.
    t_seen = t0 + 1.0
    harness.step(cam, muddy, at=t_seen)
    assert harness.mod.last_muddy_seen_ts[cam] == t_seen

    # Current behavior: on an empty frame, base is initialized to 'green' before checking
    # YELLOW_CLEAR_SEC, so once MIN_YELLOW_SEC (8s) has passed it exits to green even at
    # now - last_muddy_seen_ts == 90.0 (and also at 90.1).
    harness.step(cam, empty, at=t_seen + 90.0)
    assert harness.mod.alert_state[cam] == ("green", 0.0)
    assert harness.read_status_file()[cam]["yellowReason"] == ""

    # Verify on a fresh sequence that even 7s after last_muddy_seen_ts (once 8s yellow elapsed) exits to green.
    cam2 = "station_yellow_90s_short"
    harness.step(cam2, muddy, at=t0)
    harness.step(cam2, muddy, at=t0 + 1.0)
    assert harness.mod.last_muddy_seen_ts[cam2] == t0 + 1.0
    harness.step(cam2, empty, at=t0 + 8.0)
    assert harness.mod.alert_state[cam2] == ("green", 0.0)
    assert harness.read_status_file()[cam2]["yellowReason"] == ""

    # Verify on a fresh sequence that t_seen + 90.1 also exits to green.
    cam3 = "station_yellow_90s_after"
    harness.step(cam3, muddy, at=t0)
    harness.step(cam3, muddy, at=t_seen)
    harness.step(cam3, empty, at=t_seen + 90.1)
    assert harness.mod.alert_state[cam3] == ("green", 0.0)
    assert harness.read_status_file()[cam3]["yellowReason"] == ""


def test_yellow_with_clear_water_only_exits_after_min_yellow_sec(harness: DetectorHarness):
    cam = "station_yellow_clear"
    t0 = 1_700_000_000.0
    muddy = _make_result([("muddy_water", 0.80, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))])
    clear = _make_result([("clear_water", 0.80, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))])

    harness.step(cam, muddy, at=t0)
    harness.step(cam, muddy, at=t0 + 1.0)
    assert harness.mod.last_muddy_seen_ts[cam] == t0 + 1.0

    # Clear water before 8s: MIN_YELLOW_SEC still holds yellow.
    harness.step(cam, clear, at=t0 + 7.9)
    assert harness.mod.alert_state[cam] == ("yellow", 0.0)

    # Clear water at 8s: exits to green even though last_muddy_seen_ts was only 7s ago.
    harness.step(cam, clear, at=t0 + 8.0)
    assert harness.mod.alert_state[cam] == ("green", 0.0)


# ---------------------------------------------------------------------------
# 7. Persistence across restarts and fail-open loading
# ---------------------------------------------------------------------------


def test_save_and_reload_preserves_red_lock(tmp_path: Path):
    cam = "station_persist"
    t0 = 1_700_000_000.0
    exp = t0 + 86400.0

    with load_detector(DETECTOR_PATH, tmp_path) as loaded1:
        mod1 = loaded1.module
        mod1.ALERT_STATE_FILE = str(tmp_path / "alert_state.json")
        mod1.alert_state[cam] = ("red", exp)
        mod1.red_since_ts[cam] = t0
        mod1.red_reason_map[cam] = "large_rock_move"
        with mock.patch.object(mod1.time, "time", return_value=t0):
            mod1.save_alert_state()

    saved = json.loads((tmp_path / "alert_state.json").read_text(encoding="utf-8"))
    assert saved["cameras"][cam] == {
        "level": "red",
        "expire": exp,
        "redSince": t0,
        "redReason": "large_rock_move",
    }

    # Reload into a fresh module instance at t0 + 3600 (still locked).
    with load_detector(DETECTOR_PATH, tmp_path) as loaded2:
        mod2 = loaded2.module
        mod2.ALERT_STATE_FILE = str(tmp_path / "alert_state.json")
        with mock.patch.object(mod2.time, "time", return_value=t0 + 3600.0):
            mod2.load_alert_state()
        assert mod2.alert_state[cam] == ("red", exp)
        assert mod2.red_since_ts[cam] == t0
        assert mod2.red_reason_map[cam] == "large_rock_move"


def test_load_alert_state_fail_open_cases(tmp_path: Path):
    state_file = tmp_path / "alert_state.json"
    now = 1_700_000_000.0

    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        mod.ALERT_STATE_FILE = str(state_file)

        # Missing file: no error, empty state.
        with mock.patch.object(mod.time, "time", return_value=now):
            mod.load_alert_state()
        assert dict(mod.alert_state) == {}

        # Corrupted JSON: no error, empty state.
        state_file.write_text("{broken json", encoding="utf-8")
        with mock.patch.object(mod.time, "time", return_value=now):
            mod.load_alert_state()
        assert dict(mod.alert_state) == {}

        # Mixed valid, corrupted, non-red, and expired entries.
        mixed = {
            "cameras": {
                "bad_expire": {"level": "red", "expire": "not-a-number"},
                "non_red": {"level": "yellow", "expire": now + 1000},
                "expired": {"level": "red", "expire": now},
                "valid_red": {
                    "level": "red",
                    "expire": now + 500,
                    "redSince": now - 100,
                    "redReason": "debris_flow",
                },
            }
        }
        state_file.write_text(json.dumps(mixed), encoding="utf-8")
        with mock.patch.object(mod.time, "time", return_value=now):
            mod.load_alert_state()

        assert "bad_expire" not in mod.alert_state
        assert "non_red" not in mod.alert_state
        assert "expired" not in mod.alert_state
        assert mod.alert_state["valid_red"] == ("red", now + 500)
        assert mod.red_since_ts["valid_red"] == now - 100
        assert mod.red_reason_map["valid_red"] == "debris_flow"


# ---------------------------------------------------------------------------
# 8. Multi-station isolation, unmapped/legacy classes, _desired_interval_for
# ---------------------------------------------------------------------------


def test_multi_station_isolation_and_class_mapping(harness: DetectorHarness):
    legacy_names = {
        0: "river",
        1: "muddy",
        2: "debris-flow",
        3: "rock",
        4: "level",
    }
    cam_a = "station_one"
    cam_b = "station_two"

    # Unmapped 'level' class is ignored (still green).
    res_level = _make_result([("level", 0.99, (0, 0, 80, 80), _make_mask(100, 100, 0, 0, 80, 80))], names=legacy_names)
    harness.step(cam_a, res_level)
    assert harness.mod.alert_state[cam_a] == ("green", 0.0)
    assert harness.read_status_file()[cam_a]["proportion"] == {
        "clear_water": 0.0,
        "muddy_water": 0.0,
        "debris_flow": 0.0,
        "large_rock": 0.0,
    }

    # Legacy names map properly and do not leak to cam_b.
    res_muddy = _make_result([("muddy", 0.80, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))], names=legacy_names)
    res_river = _make_result([("river", 0.80, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))], names=legacy_names)
    harness.step(cam_a, res_muddy)
    harness.step(cam_b, res_river)
    assert harness.mod.alert_state[cam_a][0] == "yellow"
    assert harness.mod.alert_state[cam_b][0] == "green"

    # Legacy debris-flow escalates cam_a to red while cam_b stays green.
    res_debris = _make_result([("debris-flow", 0.90, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))], names=legacy_names)
    harness.step(cam_a, res_debris)
    assert harness.mod.alert_state[cam_a][0] == "red"
    assert harness.mod.red_reason_map[cam_a] == "debris_flow"
    assert harness.mod.alert_state[cam_b][0] == "green"
    assert cam_b not in harness.mod.red_reason_map

    # Legacy 'rock' participates in rock tracking on cam_b only.
    res_rock_1 = _make_result([("rock", 0.90, (0, 0, 10, 10), None)], names=legacy_names)
    res_rock_2 = _make_result([("rock", 0.90, (50, 50, 60, 60), None)], names=legacy_names)
    harness.step(cam_b, res_rock_1)
    harness.step(cam_b, res_rock_2)
    assert harness.mod.prev_move_cnt[cam_b] == 1
    assert harness.mod.prev_move_cnt[cam_a] == 0


def test_desired_interval_for_each_alert_level(harness: DetectorHarness):
    mod = harness.mod
    assert mod._desired_interval_for("unknown_cam") == pytest.approx(mod.INTERVAL_GREEN)

    mod.alert_state["cam_state_red"] = ("red", 9999999999.0)
    assert mod._desired_interval_for("cam_state_red") == pytest.approx(mod.INTERVAL_RED)

    mod.camera_status["cam_status_yellow"] = {"alert": "yellow"}
    assert mod._desired_interval_for("cam_status_yellow") == pytest.approx(mod.INTERVAL_YELLOW)

    mod.camera_status["cam_status_green"] = {"alert": "green"}
    assert mod._desired_interval_for("cam_status_green") == pytest.approx(mod.INTERVAL_GREEN)


# ---------------------------------------------------------------------------
# 9. Exception after alert update leaves in-memory state mutated
# ---------------------------------------------------------------------------


def test_exception_before_file_write_keeps_in_memory_state_updated(harness: DetectorHarness):
    cam = "station_exc"
    t0 = 1_700_000_000.0
    debris = _make_result([("debris_flow", 0.85, (0, 0, 30, 30), _make_mask(100, 100, 0, 0, 30, 30))])

    # First round enters yellow normally.
    assert harness.step(cam, debris, at=t0) is True
    assert harness.mod.alert_state[cam] == ("yellow", 0.0)

    # Second round triggers red, then write_camera_status raises RuntimeError.
    t1 = t0 + 1.0
    with mock.patch.object(harness.mod, "write_camera_status", side_effect=RuntimeError("disk full")):
        ok = harness.step(cam, debris, at=t1)

    assert ok is False
    # Existing behavior: alert_state, red_since_ts, red_reason_map, and rock tracking were already updated.
    assert harness.mod.alert_state[cam] == ("red", t1 + 86400.0)
    assert harness.mod.red_since_ts[cam] == t1
    assert harness.mod.red_reason_map[cam] == "debris_flow"
    assert len(harness.mod.prev_rock_boxes[cam]) == 2
    assert harness.read_events()[-1]["event"] == "exception"
