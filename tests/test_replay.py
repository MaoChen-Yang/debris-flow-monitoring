"""Guards for the published replay: frame selection, attribution, bundle integrity."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPLAY = ROOT / "web_gis" / "replay"

_spec = importlib.util.spec_from_file_location("build_replay", ROOT / "tools" / "build_replay.py")
build_replay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_replay)


def _frame(sec: int, digest: str, level: str = "green") -> dict:
    return {"at": datetime(2027, 1, 2) + timedelta(seconds=sec), "digest": digest, "level": level}


def test_pick_frames_spaces_frames_and_drops_repeats() -> None:
    frames = [_frame(0, "a"), _frame(10, "b"), _frame(60, "a"), _frame(70, "c"), _frame(80, "d")]
    picked = build_replay.pick_frames(frames, timedelta(seconds=60))
    assert [f["digest"] for f in picked] == ["a", "c"]


def test_pick_frames_always_keeps_level_changes() -> None:
    frames = [_frame(0, "a"), _frame(5, "a", "red"), _frame(9, "b", "green")]
    picked = build_replay.pick_frames(frames, timedelta(seconds=60))
    assert [f["level"] for f in picked] == ["green", "red", "green"]


def test_bundle_matches_published_images() -> None:
    data = json.loads((REPLAY / "replay.json").read_text("utf-8"))
    start = datetime.strptime(data["start"], build_replay.TS)
    expected = set()
    for i, cam in enumerate(data["cameras"]):
        secs = [r[0] for r in cam["rows"]]
        assert secs == sorted(secs), cam["name"]
        for sec, level in cam["frames"]:
            at = start + timedelta(seconds=sec)
            expected.add(f"{i:02d}/frame_{at:%Y%m%d_%H%M%S}_{level}.jpg")
    actual = {p.relative_to(REPLAY / "img").as_posix() for p in (REPLAY / "img").rglob("*.jpg")}
    assert actual == expected


def test_published_paths_survive_jekyll() -> None:
    # GitHub Pages silently drops files and folders starting with "_", "." or "#".
    for p in REPLAY.rglob("*"):
        assert p.name[0] not in "_.#", p


def test_bundle_has_no_camera_urls() -> None:
    assert "http" not in (REPLAY / "replay.json").read_text("utf-8")


def test_source_page_carries_the_required_attribution() -> None:
    html = (REPLAY / "source.html").read_text("utf-8")
    for text in ("農業部農村發展及水土保持署", "土石流觀測站影像", "政府資料開放授權條款",
                 "https://data.gov.tw/license", "不是官方警報"):
        assert text in html
