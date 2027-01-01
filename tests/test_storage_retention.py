"""Tests for batched storage trimming, scandir scanning, logging, and retry backoff."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from tests.detector_loader import load_detector

DETECTOR_PATH = Path(__file__).resolve().parent.parent / "yolo11m_seg_detectfromcctv_V3.PY"


@pytest.fixture
def detector(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        mod._storage_state["total"] = None
        mod._storage_state["checked_ts"] = 0.0
        mod._storage_state["cleaning"] = False
        if "pending_bytes" in mod._storage_state:
            mod._storage_state["pending_bytes"] = 0
        if "retry_after" in mod._storage_state:
            mod._storage_state["retry_after"] = 0.0
        yield mod


def _write_sized(path: Path, size: int, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (mtime, mtime))
    return path


def _remaining_files(root: Path) -> set[str]:
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file()
    }


def test_trims_to_90_percent_oldest_first_and_leaves_demo_and_outside(detector, tmp_path: Path):
    assert detector.STORAGE_TRIM_RATIO == pytest.approx(0.9)
    root = tmp_path / "saved_images"
    sibling = tmp_path / "other_dir"
    base_t = 1_700_000_000.0

    # Outside file must never be touched.
    outside_file = _write_sized(sibling / "keep.jpg", 100, base_t - 5000)
    # Demo file has oldest mtime and must never be touched or counted.
    demo_file = _write_sized(root / "demo" / "demo_red.jpg", 500, base_t - 10000)

    # 11 files × 100 bytes = 1100 bytes (> limit 1000). Target = 900 bytes.
    for i in range(11):
        _write_sized(root / "CamA" / f"f{i:02d}.jpg", 100, base_t + i)

    detector.keep_under(str(root), 1000)

    assert outside_file.exists()
    assert demo_file.exists()
    remaining = _remaining_files(root)
    assert "demo/demo_red.jpg" in remaining
    cam_remaining = sorted(p for p in remaining if p.startswith("CamA/"))
    # Oldest 2 files (f00, f01) deleted -> 9 files = 900 bytes remain.
    assert cam_remaining == [f"CamA/f{i:02d}.jpg" for i in range(2, 11)]
    assert detector._storage_state["total"] == 900


def test_exact_limit_does_not_delete(detector, tmp_path: Path):
    root = tmp_path / "saved_images"
    base_t = 1_700_000_000.0
    for i in range(10):
        _write_sized(root / "CamA" / f"f{i:02d}.jpg", 100, base_t + i)

    detector.keep_under(str(root), 1000)
    assert len(_remaining_files(root)) == 10
    assert detector._storage_state["total"] == 1000


def test_no_rescan_after_trim_until_limit_exceeded_again(detector, tmp_path: Path):
    root = tmp_path / "saved_images"
    base_t = 1_700_000_000.0
    now = base_t + 100.0
    for i in range(11):
        _write_sized(root / "CamA" / f"f{i:02d}.jpg", 100, base_t + i)

    scan_count = 0
    real_scan = detector._keep_under_scan

    def spy_scan(folder, limit):
        nonlocal scan_count
        scan_count += 1
        return real_scan(folder, limit)

    with mock.patch.object(detector, "_keep_under_scan", side_effect=spy_scan), \
         mock.patch.object(detector.time, "time", return_value=now):
        detector.keep_under(str(root), 1000)
        assert scan_count == 1
        assert detector._storage_state["total"] == 900

        # Adding 100 bytes reaches exactly 1000 (not > 1000): must NOT rescan.
        _write_sized(root / "CamA" / "new1.jpg", 50, base_t + 20)
        detector.note_new_bytes(50)
        detector.keep_under(str(root), 1000)
        _write_sized(root / "CamA" / "new2.jpg", 50, base_t + 21)
        detector.note_new_bytes(50)
        detector.keep_under(str(root), 1000)
        assert scan_count == 1

        # Next byte pushes over 1000 -> triggers second scan.
        _write_sized(root / "CamA" / "new3.jpg", 50, base_t + 22)
        detector.note_new_bytes(50)
        detector.keep_under(str(root), 1000)
        assert scan_count == 2


def test_summary_log_is_single_line_and_summarizes_failures(detector, tmp_path: Path, caplog):
    root = tmp_path / "saved_images"
    base_t = 1_700_000_000.0
    for i in range(12):
        _write_sized(root / "CamA" / f"f{i:02d}.jpg", 100, base_t + i)

    with caplog.at_level(logging.WARNING, logger="df-app"):
        detector.keep_under(str(root), 1000)

    warn_records = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warn_records) == 1
    msg = warn_records[0].getMessage()
    assert "3" in msg        # removed 3 files
    assert "300" in msg      # freed 300 bytes
    assert "900" in msg      # remaining 900 bytes

    # Now test failure summary with first error type.
    caplog.clear()
    root2 = tmp_path / "saved_images_fail"
    for i in range(12):
        _write_sized(root2 / "CamA" / f"f{i:02d}.jpg", 100, base_t + i)
    detector._storage_state["total"] = None
    detector._storage_state["checked_ts"] = 0.0
    if "retry_after" in detector._storage_state:
        detector._storage_state["retry_after"] = 0.0

    calls = 0

    def fail_remove(_p):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise PermissionError("locked")
        raise FileNotFoundError("gone")

    with mock.patch.object(detector.os, "remove", side_effect=fail_remove), \
         caplog.at_level(logging.WARNING, logger="df-app"):
        detector.keep_under(str(root2), 1000)

    warn_records = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warn_records) == 1
    msg = warn_records[0].getMessage()
    assert "PermissionError" in msg
    assert "12" in msg


def test_delete_failure_backoff_prevents_rescan_storm_then_retries(detector, tmp_path: Path):
    root = tmp_path / "saved_images"
    base_t = 1_700_000_000.0
    clock = {"now": base_t}
    for i in range(12):
        _write_sized(root / "CamA" / f"f{i:02d}.jpg", 100, base_t + i)

    scan_count = 0
    real_scan = detector._keep_under_scan

    def spy_scan(folder, limit):
        nonlocal scan_count
        scan_count += 1
        return real_scan(folder, limit)

    with mock.patch.object(detector.time, "time", side_effect=lambda: clock["now"]), \
         mock.patch.object(detector, "_keep_under_scan", side_effect=spy_scan), \
         mock.patch.object(detector.os, "remove", side_effect=PermissionError("locked")):
        detector.keep_under(str(root), 1000)
        assert scan_count == 1
        # Still over limit, immediate calls must NOT rescan.
        clock["now"] += 1.0
        detector.keep_under(str(root), 1000)
        clock["now"] += 5.0
        detector.keep_under(str(root), 1000)
        assert scan_count == 1

    # Advance past retry interval -> retries and cleans successfully.
    clock["now"] += detector.STORAGE_RETRY_SEC + 1.0
    with mock.patch.object(detector.time, "time", side_effect=lambda: clock["now"]), \
         mock.patch.object(detector, "_keep_under_scan", side_effect=spy_scan):
        detector.keep_under(str(root), 1000)
    assert scan_count == 2
    assert detector._storage_state["total"] == 900


def test_concurrent_new_bytes_during_scan_are_not_underestimated(detector, tmp_path: Path):
    root = tmp_path / "saved_images"
    base_t = 1_700_000_000.0
    for i in range(5):
        _write_sized(root / "CamA" / f"f{i:02d}.jpg", 100, base_t + i)

    real_scandir = os.scandir
    injected = False

    def spy_scandir(path):
        nonlocal injected
        if not injected:
            injected = True
            # Simulate another worker adding 250 bytes after scan started.
            detector.note_new_bytes(250)
        return real_scandir(path)

    with mock.patch.object(detector.os, "scandir", side_effect=spy_scandir):
        detector.keep_under(str(root), 10_000)

    # 500 scanned bytes + 250 bytes added during scan = 750 (must NOT drop to 500).
    assert injected is True
    assert detector._storage_state["total"] >= 750


def test_uses_scandir_not_os_walk(detector, tmp_path: Path):
    root = tmp_path / "saved_images"
    _write_sized(root / "CamA" / "a.jpg", 100, 1_700_000_000.0)

    with mock.patch.object(detector.os, "walk", side_effect=AssertionError("os.walk should not be used")):
        detector.keep_under(str(root), 10_000)
    assert detector._storage_state["total"] == 100


def test_does_not_follow_symlinks(detector, tmp_path: Path):
    root = tmp_path / "saved_images"
    outside = tmp_path / "outside"
    base_t = 1_700_000_000.0
    target_file = _write_sized(outside / "secret.jpg", 500, base_t - 5000)
    _write_sized(root / "CamA" / "local.jpg", 100, base_t)
    _write_sized(root / "CamA" / "local2.jpg", 100, base_t + 1)

    link_file = root / "CamA" / "link_secret.jpg"
    link_dir = root / "linked_outside"
    try:
        os.symlink(target_file, link_file)
        os.symlink(outside, link_dir, target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"Platform/permissions do not support symlinks: {e}")

    detector.keep_under(str(root), 150)
    assert target_file.exists()
    assert detector._storage_state["total"] <= 150


def test_single_cleaner_flag_allows_only_one_concurrent_scan(detector, tmp_path: Path):
    root = tmp_path / "saved_images"
    _write_sized(root / "CamA" / "a.jpg", 100, 1_700_000_000.0)

    entered = threading.Event()
    release = threading.Event()
    scan_calls = 0
    calls_lock = threading.Lock()
    real_scan = detector._keep_under_scan

    def slow_scan(folder, limit):
        nonlocal scan_calls
        with calls_lock:
            scan_calls += 1
        entered.set()
        release.wait(timeout=5)
        return real_scan(folder, limit)

    with mock.patch.object(detector, "_keep_under_scan", side_effect=slow_scan):
        t1 = threading.Thread(target=detector.keep_under, args=(str(root), 10_000))
        t2 = threading.Thread(target=detector.keep_under, args=(str(root), 10_000))
        t1.start()
        assert entered.wait(timeout=5)
        t2.start()
        t2.join(timeout=5)
        time.sleep(0.05)
        release.set()
        t1.join(timeout=5)

    assert scan_calls == 1
