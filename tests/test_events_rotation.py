"""Tests for events.jsonl rotation in yolo11m_seg_detectfromcctv_V3.PY."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

import pytest

from tests.detector_loader import load_detector

DETECTOR_PATH = Path(__file__).resolve().parent.parent / "yolo11m_seg_detectfromcctv_V3.PY"


@pytest.fixture
def detector(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        mod.EVENTS_JSONL = str(tmp_path / "events.jsonl")
        yield mod


def _ids(path: Path) -> list[int]:
    return [json.loads(line)["n"] for line in path.read_text(encoding="utf-8").splitlines()]


def _backup(mod, idx: int) -> Path:
    return Path(f"{mod.EVENTS_JSONL}.{idx}")


def test_rotates_at_limit_and_keeps_newest_five_backups(detector):
    active = Path(detector.EVENTS_JSONL)
    assert (detector.EVENTS_MAX_BYTES, detector.EVENTS_BACKUP_COUNT) == (10_000_000, 5)
    detector.log_event("frame", "DemoCam", n=0)

    with mock.patch.object(detector, "EVENTS_MAX_BYTES", active.stat().st_size + 1):
        detector.log_event("frame", "DemoCam", n=1)
    assert _ids(active) == [0, 1]
    assert not _backup(detector, 1).exists()

    with mock.patch.object(detector, "EVENTS_MAX_BYTES", active.stat().st_size):
        detector.log_event("frame", "DemoCam", n=2)
    assert _ids(_backup(detector, 1)) == [0, 1]
    assert _ids(active) == [2]

    with mock.patch.object(detector, "EVENTS_MAX_BYTES", 1):
        for n in range(3, 10):
            detector.log_event("frame", "DemoCam", n=n)
    assert _ids(active) == [9]
    assert [_ids(_backup(detector, i)) for i in range(1, 6)] == [[8], [7], [6], [5], [4]]
    assert not _backup(detector, 6).exists()


@pytest.mark.parametrize("blocked", ["active", "backup"])
def test_repeated_rename_failure_does_not_discard_backups(detector, blocked: str):
    active = Path(detector.EVENTS_JSONL)
    active.write_text('{"n": 0}\n', encoding="utf-8")
    for i in range(1, 6):
        _backup(detector, i).write_text(f'{{"n": -{i}}}\n', encoding="utf-8")
    locked = active if blocked == "active" else _backup(detector, 2)
    real_replace = os.replace

    def replace(src, dst):
        if Path(src) == locked:
            raise PermissionError("simulated reader lock")
        return real_replace(src, dst)

    with mock.patch.object(detector, "EVENTS_MAX_BYTES", 1):
        with mock.patch.object(detector.os, "replace", side_effect=replace):
            for n in range(1, 7):
                detector.log_event("frame", "DemoCam", n=n)
        # One rotation drops only the oldest backup, however often it is retried.
        kept = [_ids(_backup(detector, i)) for i in range(1, 6) if _backup(detector, i).exists()]
        assert kept == [[-1], [-2], [-3], [-4]]
        assert _ids(active) == [0, 1, 2, 3, 4, 5, 6]

        detector.log_event("frame", "DemoCam", n=7)
    assert _ids(active) == [7]
    assert [_ids(_backup(detector, i)) for i in range(1, 6)] == [[0, 1, 2, 3, 4, 5, 6], [-1], [-2], [-3], [-4]]
