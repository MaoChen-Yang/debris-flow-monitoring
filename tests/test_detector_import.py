"""Tests for detector import isolation, CLI handling, and startup model loading."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

import alert_logic
from tests.detector_loader import load_detector

DETECTOR_PATH = Path(__file__).resolve().parent.parent / "yolo11m_seg_detectfromcctv_V3.PY"


def test_import_does_not_instantiate_yolo_or_fail_on_external_argv(tmp_path: Path):
    external_argv = [str(DETECTOR_PATH), "--unknown-pytest-flag", "value", "-q"]
    with load_detector(DETECTOR_PATH, tmp_path, argv=external_argv) as loaded:
        mod = loaded.module
        assert loaded.yolo_calls == []
        assert mod.model is None
        # Constants remain accessible on the detector module.
        for name in (
            "IOU_TH_ROCK",
            "MOVE_CONSEC",
            "BASE_CONF",
            "MIN_PROP",
            "HOLD_RED_SEC",
            "MIN_YELLOW_SEC",
            "YELLOW_CLEAR_SEC",
        ):
            assert getattr(mod, name) == getattr(alert_logic, name)
        assert mod.iou_box.__module__ == "alert_logic"
        assert Path(mod.iou_box.__code__.co_filename).resolve() == Path(alert_logic.__file__).resolve()
        assert mod.iou_box([0, 0, 10, 10], [0, 0, 10, 5]) == alert_logic.iou_box([0, 0, 10, 10], [0, 0, 10, 5])
        # Non-__main__ import uses CLI defaults.
        assert mod.CONF_THRES == 0.539
        assert mod.IOU_THRES == 0.50
        assert mod.INTERVAL_SEC == 1.0


def test_load_model_sets_thresholds_and_startup_loads_before_alert_state(tmp_path: Path):
    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        assert mod.model is None
        assert loaded.yolo_calls == []

        model = mod.load_model()
        assert len(loaded.yolo_calls) == 1
        assert loaded.yolo_calls[0]["model_path"] == mod.MODEL_PATH
        assert model is mod.model
        assert model.conf == mod.CONF_THRES
        assert model.iou == mod.IOU_THRES


def test_main_calls_load_model_before_load_alert_state(tmp_path: Path):
    cctv_file = tmp_path / "empty_cctv.json"
    cctv_file.write_text("[]", encoding="utf-8")

    # Verify ordering in the __main__ block by executing with a failing load_model.
    order: list[str] = []

    def fake_yolo(path: str):
        order.append(f"yolo:{path}")
        raise FileNotFoundError("missing weights")

    def fake_open(*_args, **_kwargs):
        order.append("open")
        raise AssertionError("should not reach open when weights are missing")

    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        mod = loaded.module
        mod.ALERT_STATE_FILE = str(tmp_path / "alert_state.json")
        (tmp_path / "alert_state.json").write_text('{"cameras":{}}', encoding="utf-8")

        def spy_load_alert_state():
            order.append("load_alert_state")

        with mock.patch.object(mod, "YOLO", side_effect=fake_yolo):
            with mock.patch.object(mod, "load_alert_state", side_effect=spy_load_alert_state):
                with pytest.raises(FileNotFoundError, match="missing weights"):
                    mod.load_model()
        assert order == [f"yolo:{mod.MODEL_PATH}"]

    # Verify actual __main__ startup order from source file by running with fake YOLO.
    import importlib.machinery
    import importlib.util
    import logging

    saved_cwd = Path.cwd()
    saved_argv = list(sys.argv)
    saved_modules = dict(sys.modules)
    root_logger = logging.getLogger()
    saved_handlers = list(root_logger.handlers)

    # load_alert_state would restore this record if it ran before load_model.
    locked = {"cameras": {"station_locked": {"level": "red", "expire": 9999999999.0}}}
    (tmp_path / "alert_state.json").write_text(json.dumps(locked), encoding="utf-8")

    run_order: list[str] = []
    fake_ultralytics = __import__("types").ModuleType("ultralytics")

    def _boom_yolo(path: str):
        run_order.append("load_model")
        raise SystemExit(42)

    fake_ultralytics.YOLO = _boom_yolo  # type: ignore[attr-defined]

    with load_detector(DETECTOR_PATH, tmp_path) as loaded:
        # Execute the detector source directly as __main__ while reusing fake cv2/selenium.
        fake_cv2 = loaded.fake_cv2
        import os

        try:
            sys.modules["cv2"] = fake_cv2
            sys.modules["ultralytics"] = fake_ultralytics
            sys.modules.pop("alert_logic", None)
            sys.path.insert(0, str(DETECTOR_PATH.parent))
            os.chdir(tmp_path)
            sys.argv = [str(DETECTOR_PATH), "--cctv-json", str(cctv_file)]
            loader = importlib.machinery.SourceFileLoader("__main__", str(DETECTOR_PATH))
            spec = importlib.util.spec_from_loader("__main__", loader)
            assert spec is not None
            main_mod = importlib.util.module_from_spec(spec)
            with pytest.raises(SystemExit) as exc_info:
                loader.exec_module(main_mod)
            assert exc_info.value.code == 42
            assert run_order == ["load_model"]
            # A still-locked red is on disk; it must not have been restored yet.
            assert dict(main_mod.alert_state) == {}
        finally:
            os.chdir(saved_cwd)
            sys.argv[:] = saved_argv
            for h in list(root_logger.handlers):
                if h not in saved_handlers:
                    root_logger.removeHandler(h)
                    h.close()
            root_logger.handlers[:] = saved_handlers
            for k in list(sys.modules.keys()):
                if k not in saved_modules:
                    sys.modules.pop(k, None)
                elif sys.modules[k] is not saved_modules[k]:
                    sys.modules[k] = saved_modules[k]


def test_direct_cli_help_still_works(tmp_path: Path):
    script = (
        "import importlib.machinery, importlib.util, os, sys, types;"
        "sys.modules['cv2'] = types.ModuleType('cv2');"
        "u = types.ModuleType('ultralytics'); u.YOLO = lambda *a, **k: None; sys.modules['ultralytics'] = u;"
        "names = ['selenium','selenium.webdriver','selenium.webdriver.chrome','selenium.webdriver.chrome.service',"
        "'selenium.webdriver.chrome.options','selenium.webdriver.common','selenium.webdriver.common.by',"
        "'selenium.webdriver.support','selenium.webdriver.support.ui','selenium.webdriver.support.expected_conditions',"
        "'selenium.common','selenium.common.exceptions'];"
        "[sys.modules.__setitem__(n, types.ModuleType(n)) for n in names];"
        "sys.modules['selenium.webdriver.chrome.service'].Service = object;"
        "sys.modules['selenium.webdriver.chrome.options'].Options = object;"
        "sys.modules['selenium.webdriver.common.by'].By = object;"
        "sys.modules['selenium.webdriver.support.ui'].WebDriverWait = object;"
        "ex = sys.modules['selenium.common.exceptions'];"
        "[setattr(ex, c, type(c, (Exception,), {})) for c in ('TimeoutException','NoSuchElementException','InvalidSessionIdException','WebDriverException')];"
        f"sys.path.insert(0, {str(DETECTOR_PATH.parent)!r});"
        f"os.chdir({str(tmp_path)!r});"
        f"sys.argv = [{str(DETECTOR_PATH)!r}, '--help'];"
        f"loader = importlib.machinery.SourceFileLoader('__main__', {str(DETECTOR_PATH)!r});"
        "spec = importlib.util.spec_from_loader('__main__', loader);"
        "m = importlib.util.module_from_spec(spec); loader.exec_module(m)"
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert "--model" in proc.stdout
    assert "--interval-yellow" in proc.stdout
    assert "--status-json" in proc.stdout
    assert "--history-max" in proc.stdout
