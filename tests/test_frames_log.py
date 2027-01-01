"""Tests for separating per-frame logs (frames.jsonl) from events.jsonl."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from unittest import mock

import pytest

from tests.detector_loader import FakeDriver, FakeResult, FakeYOLO, load_detector

DETECTOR_PATH = Path(__file__).resolve().parent.parent / "yolo11m_seg_detectfromcctv_V3.PY"


def _make_data_url() -> str:
    payload = base64.b64encode(b"FRAME:100x100").decode("ascii")
    return f"data:image/png;base64,{payload}"


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def detector(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        mod.model = FakeYOLO("fake.pt", names={0: "clear_water", 1: "muddy_water", 2: "debris_flow", 3: "large_rock"})
        mod.SAVE_ROOT = str(tmp_path / "saved_images")
        mod.CAM_STATUS_JS = str(tmp_path / "camera_status.json")
        mod.ALERT_STATE_FILE = str(tmp_path / "alert_state.json")
        mod.EVENTS_JSONL = str(tmp_path / "logs" / "events.jsonl")
        mod.FRAMES_JSONL = str(tmp_path / "logs" / "frames.jsonl")
        mod.METRICS_DIR = str(tmp_path / "logs" / "metrics")
        Path(mod.METRICS_DIR).mkdir(parents=True, exist_ok=True)
        Path(mod.EVENTS_JSONL).parent.mkdir(parents=True, exist_ok=True)
        yield mod


def test_frame_and_alert_change_routed_to_separate_files_with_same_schema(detector):
    driver = FakeDriver(src=_make_data_url())
    cam = "DemoCamA"

    # First call stays green -> emits only a frame record in frames.jsonl.
    detector.model.next_result = FakeResult()
    assert detector.detect_once(cam, f"https://example.invalid/{cam}", driver) is True

    events = _read_jsonl(Path(detector.EVENTS_JSONL))
    frames = _read_jsonl(Path(detector.FRAMES_JSONL))
    assert events == []
    assert len(frames) == 1
    rec = frames[0]
    assert set(rec.keys()) == {"ts", "event", "camera", "site", "alert"}
    assert rec["event"] == "frame"
    assert rec["camera"] == cam
    assert rec["site"] == detector.SITE_NAME
    assert rec["alert"] == "green"
    assert rec["ts"].endswith("Z")

    # Second call triggers green -> yellow alert_change -> events.jsonl only.
    from tests.detector_loader import FakeBox, FakeMasks
    import numpy as np

    mask = np.zeros((1, 100, 100), dtype=bool)
    mask[0, 0:40, 0:40] = True
    detector.model.next_result = FakeResult(
        boxes=[FakeBox(cls_id=1, confidence=0.80, bbox=(0, 0, 40, 40))],
        masks=FakeMasks(mask),
        names={0: "clear_water", 1: "muddy_water", 2: "debris_flow", 3: "large_rock"},
    )
    assert detector.detect_once(cam, f"https://example.invalid/{cam}", driver) is True

    events = _read_jsonl(Path(detector.EVENTS_JSONL))
    frames = _read_jsonl(Path(detector.FRAMES_JSONL))
    assert len(events) == 1
    assert events[0]["event"] == "alert_change"
    assert events[0]["prev"] == "green"
    assert events[0]["curr"] == "yellow"
    assert len(frames) == 1


def test_frames_uses_own_lock_and_propagates_write_errors(detector):
    assert hasattr(detector, "frames_lock")
    assert detector.frames_lock is not detector.events_lock

    with mock.patch("builtins.open", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            detector.log_frame("DemoCamA", "green")


def test_frames_rotates_at_limit_and_keeps_five_backups(detector):
    assert (detector.FRAMES_MAX_BYTES, detector.FRAMES_BACKUP_COUNT) == (10_000_000, 5)
    active = Path(detector.FRAMES_JSONL)

    detector.log_frame("Cam0", "green")
    with mock.patch.object(detector, "FRAMES_MAX_BYTES", active.stat().st_size + 1):
        detector.log_frame("Cam1", "green")
    assert [r["camera"] for r in _read_jsonl(active)] == ["Cam0", "Cam1"]
    assert not Path(f"{detector.FRAMES_JSONL}.1").exists()

    with mock.patch.object(detector, "FRAMES_MAX_BYTES", active.stat().st_size):
        detector.log_frame("Cam2", "green")
    assert [r["camera"] for r in _read_jsonl(Path(f"{detector.FRAMES_JSONL}.1"))] == ["Cam0", "Cam1"]
    assert [r["camera"] for r in _read_jsonl(active)] == ["Cam2"]

    with mock.patch.object(detector, "FRAMES_MAX_BYTES", 1):
        for idx in range(3, 10):
            detector.log_frame(f"Cam{idx}", "yellow")

    assert [r["camera"] for r in _read_jsonl(active)] == ["Cam9"]
    assert [
        [r["camera"] for r in _read_jsonl(Path(f"{detector.FRAMES_JSONL}.{i}"))]
        for i in range(1, 6)
    ] == [["Cam8"], ["Cam7"], ["Cam6"], ["Cam5"], ["Cam4"]]
    assert not Path(f"{detector.FRAMES_JSONL}.6").exists()


def test_many_frames_do_not_crowd_out_earlier_alert_change(detector):
    driver = FakeDriver(src=_make_data_url())
    cam = "DemoCamCrowd"
    detector.log_event("alert_change", cam, prev="green", curr="yellow", yellowReason="muddy_dominant", redReason="")

    detector.model.next_result = FakeResult()
    for _ in range(50):
        assert detector.detect_once(cam, f"https://example.invalid/{cam}", driver) is True

    events = _read_jsonl(Path(detector.EVENTS_JSONL))
    frames = _read_jsonl(Path(detector.FRAMES_JSONL))
    assert [e["event"] for e in events] == ["alert_change"]
    assert len(frames) == 50
    assert all(f["event"] == "frame" for f in frames)
