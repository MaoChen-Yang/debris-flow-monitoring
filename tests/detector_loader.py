"""Isolated loader for yolo11m_seg_detectfromcctv_V3.PY.

Loads the uppercase .PY detector script via importlib.machinery.SourceFileLoader
with lightweight fake modules for ultralytics, selenium, and cv2 while keeping
real numpy, requests, and urllib3. Runs module import inside tmp_path with a
clean sys.argv and restores sys.modules, logging handlers, sys.path, sys.argv,
and cwd on exit.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import logging
import os
import sys
import types
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

# Pre-import real dependencies so C extensions are never evicted from sys.modules.
import numpy as _np  # noqa: F401
import requests as _requests  # noqa: F401
import urllib3 as _urllib3  # noqa: F401

_PROTECTED_PREFIXES = ("numpy", "requests", "urllib3")


@dataclass
class FakeTensor:
    data: Any

    def cpu(self) -> FakeTensor:
        return self

    def numpy(self) -> Any:
        return _np.asarray(self.data)

    def tolist(self) -> Any:
        if isinstance(self.data, _np.ndarray):
            return self.data.tolist()
        return list(self.data)

    def __getitem__(self, idx: int) -> Any:
        return self.data[idx]


@dataclass
class FakeBox:
    cls_id: int
    confidence: float
    bbox: tuple[float, float, float, float]

    @property
    def cls(self) -> list[int]:
        return [self.cls_id]

    @property
    def conf(self) -> list[float]:
        return [self.confidence]

    @property
    def xyxy(self) -> list[FakeTensor]:
        return [FakeTensor(list(self.bbox))]


@dataclass
class FakeMasks:
    array: Any

    @property
    def data(self) -> FakeTensor:
        return FakeTensor(_np.asarray(self.array))


@dataclass
class FakeResult:
    boxes: list[FakeBox] = field(default_factory=list)
    masks: FakeMasks | None = None
    names: dict[int, str] | None = None


class FakeYOLO:
    """Minimal stand-in for ultralytics.YOLO."""

    def __init__(
        self,
        model_path: str = "",
        *,
        call_log: list[dict[str, Any]] | None = None,
        names: dict[int, str] | None = None,
    ) -> None:
        self.model_path = model_path
        self.conf: float = 0.0
        self.iou: float = 0.0
        self.names: dict[int, str] = names or {}
        self.next_result: FakeResult = FakeResult()
        self.infer_calls: list[dict[str, Any]] = []
        if call_log is not None:
            call_log.append({"model_path": model_path, "instance": self})

    def __call__(self, frame: Any, conf: float = 0.0, verbose: bool = False) -> list[FakeResult]:
        self.infer_calls.append({"shape": getattr(frame, "shape", None), "conf": conf, "verbose": verbose})
        return [self.next_result]


class _FakeElement:
    def __init__(self, src: str) -> None:
        self._src = src

    def get_attribute(self, name: str) -> str:
        if name == "src":
            return self._src
        return ""


class _FakeSwitchTo:
    def default_content(self) -> None:
        return None

    def frame(self, _frame: Any) -> None:
        return None


class FakeDriver:
    """Minimal stand-in for selenium.webdriver.Chrome."""

    def __init__(self, src: str = "") -> None:
        self.src = src
        self.visited: list[str] = []
        self.switch_to = _FakeSwitchTo()
        self.quit_called = False

    def get(self, url: str) -> None:
        self.visited.append(url)

    def find_elements(self, _by: Any, value: str) -> list[_FakeElement]:
        if value == "img#img1" and self.src:
            return [_FakeElement(self.src)]
        return []

    def quit(self) -> None:
        self.quit_called = True


@dataclass
class LoadedDetector:
    module: types.ModuleType
    yolo_calls: list[dict[str, Any]]
    fake_cv2: types.ModuleType
    fake_ultralytics: types.ModuleType


def _build_fake_cv2() -> types.ModuleType:
    cv2 = types.ModuleType("cv2")
    cv2.IMREAD_COLOR = 1
    cv2.INTER_NEAREST = 0
    cv2.FONT_HERSHEY_SIMPLEX = 0
    cv2.written_files = []  # type: ignore[attr-defined]

    def imdecode(buf: Any, _flags: int) -> Any:
        raw = bytes(buf)
        if raw == b"INVALID":
            return None
        if raw.startswith(b"FRAME:"):
            dims = raw[len(b"FRAME:") :].decode("ascii").split("x")
            h, w = int(dims[0]), int(dims[1])
            return _np.zeros((h, w, 3), dtype=_np.uint8)
        return _np.zeros((100, 100, 3), dtype=_np.uint8)

    def resize(src: Any, dsize: tuple[int, int], interpolation: int = 0) -> Any:  # noqa: ARG001
        w, h = dsize
        arr = _np.asarray(src)
        if arr.shape[0] == h and arr.shape[1] == w:
            return arr
        y_idx = (_np.arange(h) * arr.shape[0] // h).astype(int)
        x_idx = (_np.arange(w) * arr.shape[1] // w).astype(int)
        return arr[_np.ix_(y_idx, x_idx)]

    def rectangle(*_args: Any, **_kwargs: Any) -> None:
        return None

    def put_text(*_args: Any, **_kwargs: Any) -> None:
        return None

    def imwrite(path: str, _img: Any) -> bool:
        cv2.written_files.append(path)  # type: ignore[attr-defined]
        Path(path).write_bytes(b"fake-jpeg")
        return True

    cv2.imdecode = imdecode  # type: ignore[attr-defined]
    cv2.resize = resize  # type: ignore[attr-defined]
    cv2.rectangle = rectangle  # type: ignore[attr-defined]
    cv2.putText = put_text  # type: ignore[attr-defined]
    cv2.imwrite = imwrite  # type: ignore[attr-defined]
    return cv2


def _build_fake_ultralytics(yolo_calls: list[dict[str, Any]]) -> types.ModuleType:
    mod = types.ModuleType("ultralytics")

    def _yolo_factory(model_path: str = "") -> FakeYOLO:
        return FakeYOLO(model_path, call_log=yolo_calls)

    mod.YOLO = _yolo_factory  # type: ignore[attr-defined]
    return mod


def _build_fake_selenium() -> dict[str, types.ModuleType]:
    selenium = types.ModuleType("selenium")
    webdriver = types.ModuleType("selenium.webdriver")
    chrome = types.ModuleType("selenium.webdriver.chrome")
    service = types.ModuleType("selenium.webdriver.chrome.service")
    options = types.ModuleType("selenium.webdriver.chrome.options")
    common = types.ModuleType("selenium.webdriver.common")
    by_mod = types.ModuleType("selenium.webdriver.common.by")
    support = types.ModuleType("selenium.webdriver.support")
    ui = types.ModuleType("selenium.webdriver.support.ui")
    ec = types.ModuleType("selenium.webdriver.support.expected_conditions")
    sel_common = types.ModuleType("selenium.common")
    exceptions = types.ModuleType("selenium.common.exceptions")

    class _Chrome:
        pass

    class _Service:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class _Options:
        def add_argument(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def add_experimental_option(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class _By:
        CSS_SELECTOR = "css selector"
        TAG_NAME = "tag name"

    class _WebDriverWait:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class TimeoutException(Exception):
        pass

    class NoSuchElementException(Exception):
        pass

    class WebDriverException(Exception):
        pass

    class InvalidSessionIdException(WebDriverException):
        pass

    webdriver.Chrome = _Chrome  # type: ignore[attr-defined]
    service.Service = _Service  # type: ignore[attr-defined]
    options.Options = _Options  # type: ignore[attr-defined]
    by_mod.By = _By  # type: ignore[attr-defined]
    ui.WebDriverWait = _WebDriverWait  # type: ignore[attr-defined]

    exceptions.TimeoutException = TimeoutException  # type: ignore[attr-defined]
    exceptions.NoSuchElementException = NoSuchElementException  # type: ignore[attr-defined]
    exceptions.InvalidSessionIdException = InvalidSessionIdException  # type: ignore[attr-defined]
    exceptions.WebDriverException = WebDriverException  # type: ignore[attr-defined]

    selenium.webdriver = webdriver  # type: ignore[attr-defined]
    selenium.common = sel_common  # type: ignore[attr-defined]
    webdriver.chrome = chrome  # type: ignore[attr-defined]
    webdriver.common = common  # type: ignore[attr-defined]
    webdriver.support = support  # type: ignore[attr-defined]
    chrome.service = service  # type: ignore[attr-defined]
    chrome.options = options  # type: ignore[attr-defined]
    common.by = by_mod  # type: ignore[attr-defined]
    support.ui = ui  # type: ignore[attr-defined]
    support.expected_conditions = ec  # type: ignore[attr-defined]
    sel_common.exceptions = exceptions  # type: ignore[attr-defined]

    return {
        "selenium": selenium,
        "selenium.webdriver": webdriver,
        "selenium.webdriver.chrome": chrome,
        "selenium.webdriver.chrome.service": service,
        "selenium.webdriver.chrome.options": options,
        "selenium.webdriver.common": common,
        "selenium.webdriver.common.by": by_mod,
        "selenium.webdriver.support": support,
        "selenium.webdriver.support.ui": ui,
        "selenium.webdriver.support.expected_conditions": ec,
        "selenium.common": sel_common,
        "selenium.common.exceptions": exceptions,
    }


def _is_protected(mod_name: str) -> bool:
    return any(mod_name == p or mod_name.startswith(p + ".") for p in _PROTECTED_PREFIXES)


def _restore_logger(logger: logging.Logger, old_handlers: list[logging.Handler], old_level: int) -> None:
    current = list(logger.handlers)
    old_set = {id(h) for h in old_handlers}
    for handler in current:
        if id(handler) not in old_set:
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
    logger.handlers[:] = old_handlers
    logger.setLevel(old_level)


@contextmanager
def load_detector(
    detector_path: Path,
    tmp_path: Path,
    *,
    argv: list[str] | None = None,
    module_name: str = "detector_under_test",
) -> Iterator[LoadedDetector]:
    """Load the detector module in isolation and restore process state on exit."""
    resolved_detector = Path(detector_path).resolve()
    resolved_tmp = Path(tmp_path).resolve()
    resolved_tmp.mkdir(parents=True, exist_ok=True)

    saved_cwd = os.getcwd()
    saved_argv = list(sys.argv)
    saved_path = list(sys.path)
    saved_modules = dict(sys.modules)

    root_logger = logging.getLogger()
    saved_root_handlers = list(root_logger.handlers)
    saved_root_level = root_logger.level
    df_logger = logging.getLogger("df-app")
    saved_df_handlers = list(df_logger.handlers)
    saved_df_level = df_logger.level

    yolo_calls: list[dict[str, Any]] = []
    fake_cv2 = _build_fake_cv2()
    fake_ultralytics = _build_fake_ultralytics(yolo_calls)
    fake_selenium_mods = _build_fake_selenium()

    try:
        sys.modules["cv2"] = fake_cv2
        sys.modules["ultralytics"] = fake_ultralytics
        sys.modules.update(fake_selenium_mods)
        # Ensure alert_logic (if present alongside detector_path) is loaded fresh.
        sys.modules.pop("alert_logic", None)
        sys.modules.pop(module_name, None)

        detector_dir = str(resolved_detector.parent)
        sys.path.insert(0, detector_dir)
        os.chdir(resolved_tmp)
        sys.argv = list(argv) if argv is not None else [str(resolved_detector)]

        loader = importlib.machinery.SourceFileLoader(module_name, str(resolved_detector))
        spec = importlib.util.spec_from_loader(module_name, loader)
        if spec is None:
            raise RuntimeError(f"Cannot build import spec for {resolved_detector}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        loader.exec_module(module)

        yield LoadedDetector(
            module=module,
            yolo_calls=yolo_calls,
            fake_cv2=fake_cv2,
            fake_ultralytics=fake_ultralytics,
        )
    finally:
        _restore_logger(df_logger, saved_df_handlers, saved_df_level)
        _restore_logger(root_logger, saved_root_handlers, saved_root_level)
        os.chdir(saved_cwd)
        sys.argv[:] = saved_argv
        sys.path[:] = saved_path

        for name in list(sys.modules.keys()):
            if _is_protected(name):
                continue
            if name not in saved_modules:
                sys.modules.pop(name, None)
            elif sys.modules[name] is not saved_modules[name]:
                sys.modules[name] = saved_modules[name]
        for name, mod in saved_modules.items():
            if _is_protected(name):
                continue
            if name not in sys.modules:
                sys.modules[name] = mod
