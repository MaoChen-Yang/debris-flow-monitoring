"""Tests for per-station metrics CSV rotation in yolo11m_seg_detectfromcctv_V3.PY."""

from __future__ import annotations

import base64
import csv
import json
import logging
import os
import threading
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

import server
from tests.detector_loader import (
    FakeBox,
    FakeDriver,
    FakeMasks,
    FakeResult,
    FakeYOLO,
    load_detector,
)

DETECTOR_PATH = Path(__file__).resolve().parent.parent / "yolo11m_seg_detectfromcctv_V3.PY"

EXPECTED_HEADER = [
    "timestamp",
    "clear_water_prop",
    "muddy_water_prop",
    "debris_flow_prop",
    "large_rock_prop",
    "clear_water_conf",
    "muddy_water_conf",
    "debris_flow_conf",
    "large_rock_conf",
    "alert",
    "yellowReason",
    "redReason",
]

DEFAULT_NAMES = {
    0: "clear_water",
    1: "muddy_water",
    2: "debris_flow",
    3: "large_rock",
}


def _append_sample(mod, cam: str, idx: int, alert: str = "green", y_reason: str = "", r_reason: str = "") -> None:
    ts = f"2026-01-15 10:{idx // 60:02d}:{idx % 60:02d}"
    prop = {k: 0.0 for k in mod.LABELS}
    conf = {k: 0.0 for k in mod.LABELS}
    prop["clear_water"] = round((idx % 100) / 1000.0, 4)
    conf["clear_water"] = 0.8
    mod.append_metrics(cam, ts, prop, conf, alert, y_reason, r_reason)


def _read_rows(path: Path) -> list[list[str]]:
    with open(path, "r", encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def _data_url(height: int = 100, width: int = 100) -> str:
    payload = base64.b64encode(f"FRAME:{height}x{width}".encode("ascii")).decode("ascii")
    return f"data:image/png;base64,{payload}"


def _make_result(label: str, conf: float, area: int, height: int = 100, width: int = 100) -> FakeResult:
    name_to_id = {v: k for k, v in DEFAULT_NAMES.items()}
    mask = np.zeros(height * width, dtype=bool)
    mask[:area] = True
    mask = mask.reshape((height, width))
    return FakeResult(
        boxes=[FakeBox(cls_id=name_to_id[label], confidence=conf, bbox=(0.0, 0.0, 10.0, 10.0))],
        masks=FakeMasks(np.stack([mask], axis=0)),
        names=DEFAULT_NAMES,
    )


def test_rotation_constants_match_server(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        assert mod.METRICS_MAX_BYTES == 5_000_000
        assert mod.METRICS_BACKUP_COUNT == 3
        assert mod.METRICS_BACKUP_COUNT == server.METRICS_BACKUP_COUNT


def test_below_equal_and_minus_one_byte_boundaries(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        metrics_dir = tmp_path / "logs" / "metrics"
        metrics_dir.mkdir(parents=True, exist_ok=True)
        mod.METRICS_DIR = str(metrics_dir)
        csv_path = metrics_dir / "DemoStationA.csv"

        # First write establishes header + one row.
        _append_sample(mod, "DemoStationA", 0)
        initial_bytes = csv_path.read_bytes()
        initial_size = len(initial_bytes)
        assert initial_size > 0

        # Cap = size + 1 -> must NOT rotate yet (strictly below limit by 1 byte).
        with mock.patch.object(mod, "METRICS_MAX_BYTES", initial_size + 1):
            _append_sample(mod, "DemoStationA", 1)
        assert not (metrics_dir / "DemoStationA.csv.1").exists()
        assert len(_read_rows(csv_path)) == 3  # header + 2 rows

        # Cap = current size (exact match) -> MUST rotate before appending row 2.
        before_rotate_bytes = csv_path.read_bytes()
        with mock.patch.object(mod, "METRICS_MAX_BYTES", len(before_rotate_bytes)):
            _append_sample(mod, "DemoStationA", 2)

        backup1 = metrics_dir / "DemoStationA.csv.1"
        assert backup1.exists()
        assert not (metrics_dir / "DemoStationA.csv.2").exists()
        assert backup1.read_bytes() == before_rotate_bytes

        new_rows = _read_rows(csv_path)
        assert new_rows[0] == EXPECTED_HEADER
        assert len(new_rows) == 2
        assert new_rows[1][0] == "2026-01-15 10:00:02"


def test_repeated_rotations_order_limit_and_no_loss_in_window(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        metrics_dir = tmp_path / "logs" / "metrics"
        metrics_dir.mkdir(parents=True, exist_ok=True)
        mod.METRICS_DIR = str(metrics_dir)

        with mock.patch.object(mod, "METRICS_MAX_BYTES", 200):
            total_rows = 30
            for i in range(total_rows):
                _append_sample(mod, "DemoStationB", i)

        # Only active + .1..3 exist (no .4).
        assert (metrics_dir / "DemoStationB.csv").exists()
        assert (metrics_dir / "DemoStationB.csv.1").exists()
        assert (metrics_dir / "DemoStationB.csv.2").exists()
        assert (metrics_dir / "DemoStationB.csv.3").exists()
        assert not (metrics_dir / "DemoStationB.csv.4").exists()

        # Read oldest -> newest (.3, .2, .1, active) and verify every file has a
        # valid header and retained rows are strictly contiguous without dup/gap.
        ordered_files = [
            metrics_dir / "DemoStationB.csv.3",
            metrics_dir / "DemoStationB.csv.2",
            metrics_dir / "DemoStationB.csv.1",
            metrics_dir / "DemoStationB.csv",
        ]
        seen_ts: list[str] = []
        for fpath in ordered_files:
            rows = _read_rows(fpath)
            assert rows[0] == EXPECTED_HEADER
            seen_ts.extend(r[0] for r in rows[1:])

        expected_all = [f"2026-01-15 10:{i // 60:02d}:{i % 60:02d}" for i in range(total_rows)]
        assert len(seen_ts) == len(set(seen_ts))
        assert seen_ts == expected_all[-len(seen_ts):]
        # Oldest rows must have been dropped after exceeding 3 backups.
        assert expected_all[0] not in seen_ts


def test_stations_are_isolated_and_chinese_filename_works(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        metrics_dir = tmp_path / "logs" / "metrics"
        metrics_dir.mkdir(parents=True, exist_ok=True)
        mod.METRICS_DIR = str(metrics_dir)

        zh_cam = "虛構測試溪上游"
        other_cam = "虛構測試溪下游"
        with mock.patch.object(mod, "METRICS_MAX_BYTES", 200):
            for i in range(10):
                _append_sample(mod, zh_cam, i)
            _append_sample(mod, other_cam, 0)

        assert (metrics_dir / f"{zh_cam}.csv.1").exists()
        assert (metrics_dir / f"{other_cam}.csv").exists()
        assert not (metrics_dir / f"{other_cam}.csv.1").exists()

        rows_other = _read_rows(metrics_dir / f"{other_cam}.csv")
        assert rows_other[0] == EXPECTED_HEADER
        assert len(rows_other) == 2


def test_rename_active_failure_preserves_backups_and_recovers(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        metrics_dir = tmp_path / "logs" / "metrics"
        metrics_dir.mkdir(parents=True, exist_ok=True)
        mod.METRICS_DIR = str(metrics_dir)

        cam = "DemoLockCam"
        active = metrics_dir / f"{cam}.csv"
        b1 = metrics_dir / f"{cam}.csv.1"
        b2 = metrics_dir / f"{cam}.csv.2"
        b3 = metrics_dir / f"{cam}.csv.3"

        # Seed active + .1 + .2 + .3 directly (distinct contents).
        header = ",".join(EXPECTED_HEADER) + "\n"
        b1.write_text(header + "2026-01-15 09:01:00,0,0,0,0,0,0,0,0,green,,\n", encoding="utf-8")
        b2.write_text(header + "2026-01-15 09:02:00,0,0,0,0,0,0,0,0,green,,\n", encoding="utf-8")
        b3.write_text(header + "2026-01-15 09:03:00,0,0,0,0,0,0,0,0,green,,\n", encoding="utf-8")
        active.write_text(header + "2026-01-15 09:04:00,0,0,0,0,0,0,0,0,green,,\n", encoding="utf-8")

        orig_b1 = b1.read_bytes()
        orig_b2 = b2.read_bytes()

        real_replace = os.replace
        fail_active = True

        def flaky_replace(src, dst):
            if fail_active and Path(src) == active and Path(dst) == b1:
                raise PermissionError("simulated reader lock")
            return real_replace(src, dst)

        with caplog.at_level(logging.WARNING, logger="df-app"), \
             mock.patch.object(mod, "METRICS_MAX_BYTES", 50), \
             mock.patch.object(mod.os, "replace", side_effect=flaky_replace):
            # Trigger multiple consecutive retries while active -> .1 always fails.
            for i in range(5):
                _append_sample(mod, cam, i)

        # Warnings logged, active kept receiving every row, and backups shifted at most ONCE
        # (.1 became empty gap on attempt 1, so attempts 2..5 must NOT shift .2/.3 again!).
        assert any("rotate" in r.message for r in caplog.records)
        assert not b1.exists()
        assert b2.read_bytes() == orig_b1
        assert b3.read_bytes() == orig_b2

        active_rows = _read_rows(active)
        assert len(active_rows) == 1 + 1 + 5  # header + seed row + 5 appended rows

        # Once the lock clears, next append fills the .1 gap cleanly without losing .2/.3.
        fail_active = False
        before_recovery = active.read_bytes()
        with mock.patch.object(mod, "METRICS_MAX_BYTES", 50), \
             mock.patch.object(mod.os, "replace", side_effect=flaky_replace):
            _append_sample(mod, cam, 99)

        assert b1.read_bytes() == before_recovery
        assert b2.read_bytes() == orig_b1
        assert b3.read_bytes() == orig_b2
        recovered_rows = _read_rows(active)
        assert recovered_rows[0] == EXPECTED_HEADER
        assert len(recovered_rows) == 2
        assert recovered_rows[1][0] == "2026-01-15 10:01:39"


def test_mid_shift_failure_leaves_gap_and_retries_safely(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        metrics_dir = tmp_path / "logs" / "metrics"
        metrics_dir.mkdir(parents=True, exist_ok=True)
        mod.METRICS_DIR = str(metrics_dir)

        cam = "DemoMidFailCam"
        active = metrics_dir / f"{cam}.csv"
        b1 = metrics_dir / f"{cam}.csv.1"
        b2 = metrics_dir / f"{cam}.csv.2"
        b3 = metrics_dir / f"{cam}.csv.3"

        header = ",".join(EXPECTED_HEADER) + "\n"
        b1.write_text(header + "2026-01-15 08:01:00,0,0,0,0,0,0,0,0,green,,\n", encoding="utf-8")
        b2.write_text(header + "2026-01-15 08:02:00,0,0,0,0,0,0,0,0,green,,\n", encoding="utf-8")
        b3.write_text(header + "2026-01-15 08:03:00,0,0,0,0,0,0,0,0,green,,\n", encoding="utf-8")
        active.write_text(header + "2026-01-15 08:04:00,0,0,0,0,0,0,0,0,green,,\n", encoding="utf-8")

        orig_b1 = b1.read_bytes()
        orig_b2 = b2.read_bytes()
        real_replace = os.replace
        fail_1_to_2 = True

        def flaky_replace(src, dst):
            if fail_1_to_2 and Path(src) == b1 and Path(dst) == b2:
                raise PermissionError("simulated mid-shift lock")
            return real_replace(src, dst)

        with caplog.at_level(logging.WARNING, logger="df-app"), \
             mock.patch.object(mod, "METRICS_MAX_BYTES", 50), \
             mock.patch.object(mod.os, "replace", side_effect=flaky_replace):
            for i in range(4):
                _append_sample(mod, cam, i)

        # After first attempt: 2->3 succeeded (old .2 is in .3), 1->2 failed (.2 is gap, .1 intact).
        # Retries see k=2 and never touch .3 again.
        assert any("rotate" in r.message for r in caplog.records)
        assert b1.read_bytes() == orig_b1
        assert not b2.exists()
        assert b3.read_bytes() == orig_b2

        # Clearing the error completes 1->2 and active->1 cleanly.
        fail_1_to_2 = False
        before_recovery = active.read_bytes()
        with mock.patch.object(mod, "METRICS_MAX_BYTES", 50), \
             mock.patch.object(mod.os, "replace", side_effect=flaky_replace):
            _append_sample(mod, cam, 50)

        assert b1.read_bytes() == before_recovery
        assert b2.read_bytes() == orig_b1
        assert b3.read_bytes() == orig_b2
        assert _read_rows(active)[0] == EXPECTED_HEADER


def test_detect_once_persists_alert_change_and_state_when_rotation_fails(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        mod.model = FakeYOLO("fake.pt", names=DEFAULT_NAMES)
        mod.SAVE_ROOT = str(tmp_path / "saved_images")
        mod.CAM_STATUS_JS = str(tmp_path / "camera_status.json")
        mod.ALERT_STATE_FILE = str(tmp_path / "alert_state.json")
        mod.EVENTS_JSONL = str(tmp_path / "logs" / "events.jsonl")
        mod.METRICS_DIR = str(tmp_path / "logs" / "metrics")
        Path(mod.METRICS_DIR).mkdir(parents=True, exist_ok=True)
        driver = FakeDriver(src=_data_url())
        cam = "DemoRedLockCam"

        now = 1_700_000_000.0
        # Step 1: muddy_water -> enters yellow.
        mod.model.next_result = _make_result("muddy_water", 0.9, 500)
        with mock.patch.object(mod.time, "time", return_value=now):
            assert mod.detect_once(cam, f"https://example.invalid/{cam}", driver) is True

        csv_path = Path(mod.METRICS_DIR) / f"{cam}.csv"
        assert csv_path.exists()

        # Step 2: debris_flow while in yellow -> transitions to red, while CSV rotation fails.
        mod.model.next_result = _make_result("debris_flow", 0.9, 500)
        real_replace = os.replace

        def fail_metrics_replace(src, dst):
            if Path(src) == csv_path:
                raise PermissionError("metrics csv locked by server")
            return real_replace(src, dst)

        with mock.patch.object(mod, "METRICS_MAX_BYTES", 10), \
             mock.patch.object(mod.os, "replace", side_effect=fail_metrics_replace), \
             mock.patch.object(mod.time, "time", return_value=now + 10.0):
            assert mod.detect_once(cam, f"https://example.invalid/{cam}", driver) is True

        # alert_change event (yellow -> red) must be logged and alert_state.json must be saved.
        events = [
            json.loads(line)
            for line in Path(mod.EVENTS_JSONL).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert any(
            ev.get("event") == "alert_change"
            and ev.get("camera") == cam
            and ev.get("prev") == "yellow"
            and ev.get("curr") == "red"
            for ev in events
        )
        state = json.loads(Path(mod.ALERT_STATE_FILE).read_text(encoding="utf-8"))
        assert state["cameras"][cam]["level"] == "red"
        # Metrics row was still appended to active file.
        assert len(_read_rows(csv_path)) == 3  # header + yellow + red


def test_multithreaded_append_and_rotate_keeps_exact_count(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        metrics_dir = tmp_path / "logs" / "metrics"
        metrics_dir.mkdir(parents=True, exist_ok=True)
        mod.METRICS_DIR = str(metrics_dir)

        cam = "DemoConcurrentCam"
        threads_count = 6
        rows_per_thread = 20
        errors: list[BaseException] = []

        def worker(tid: int) -> None:
            try:
                for i in range(rows_per_thread):
                    idx = tid * rows_per_thread + i
                    _append_sample(mod, cam, idx)
            except BaseException as exc:
                errors.append(exc)

        # Keep cap high enough that all 120 rows stay within 4 files while forcing
        # multiple rotations (~63 bytes/row -> ~2400 bytes/file -> ~38 rows/file).
        with mock.patch.object(mod, "METRICS_MAX_BYTES", 2400):
            threads = [threading.Thread(target=worker, args=(t,)) for t in range(threads_count)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        assert errors == []
        total_data_rows = 0
        files = [
            metrics_dir / f"{cam}.csv",
            *(metrics_dir / f"{cam}.csv.{i}" for i in range(1, mod.METRICS_BACKUP_COUNT + 1)),
        ]
        assert (metrics_dir / f"{cam}.csv.1").exists()
        for fpath in files:
            if fpath.exists():
                rows = _read_rows(fpath)
                assert rows[0] == EXPECTED_HEADER
                total_data_rows += len(rows) - 1

        assert total_data_rows == threads_count * rows_per_thread
