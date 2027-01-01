"""Shared helpers and fictional test data for console e2e tests."""
from __future__ import annotations

import datetime as dt
import json
import time
from typing import Any

# The console reads detector timestamps as browser-local time, so both the clock
# and the browser context (see conftest) are pinned to Taiwan time.
TIMEZONE_ID = "Asia/Taipei"
FIXED_BASE = dt.datetime(2027, 1, 1, 12, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))


def fmt_ts(offset_sec: float, base: dt.datetime = FIXED_BASE) -> str:
    return (base + dt.timedelta(seconds=offset_sec)).strftime("%Y-%m-%d %H:%M:%S")


def fmt_iso(offset_sec: float, base: dt.datetime = FIXED_BASE) -> str:
    return (base + dt.timedelta(seconds=offset_sec)).isoformat()


def make_camera(name: str, county: str = "測試縣", district: str = "虛擬鄉", lon: float = 120.95, lat: float = 23.72) -> dict[str, Any]:
    return {
        "攝影機名稱": name,
        "縣市": county,
        "行政區": district,
        "架設或拍攝地點": f"{county}{district}{name}",
        "影像連結網址": "",
        "經度": str(lon),
        "緯度": str(lat),
    }


def make_status(
    alert: str,
    *,
    ts_offset: float = -5,
    beat: float = 10.0,
    red_since_offset: float | None = None,
    red_hold_offset: float | None = None,
    red_reason: str = "",
    yellow_reason: str = "",
    base: dt.datetime = FIXED_BASE,
) -> dict[str, Any]:
    img = f"/saved_images/demo/demo_{alert}.jpg"
    raw = f"/saved_images/demo/demo_{alert}_raw.jpg"
    return {
        "alert": alert,
        "timestamp": fmt_ts(ts_offset, base),
        "reportInterval": beat,
        "redSince": fmt_ts(red_since_offset, base) if red_since_offset is not None else None,
        "redHoldUntil": fmt_ts(red_hold_offset, base) if red_hold_offset is not None else None,
        "imageUrl": img,
        "rawUrl": raw,
        "history": [img],
        "historyRaw": [raw],
        "proportion": {
            "clear_water": 0.18 if alert == "green" else 0.02,
            "muddy_water": 0.25 if alert == "yellow" else (0.15 if alert == "red" else 0.0),
            "debris_flow": 0.41 if alert == "red" else 0.0,
            "large_rock": 0.08 if alert == "red" else 0.0,
        },
        "confidence": {
            "clear_water": 0.7 if alert == "green" else 0.3,
            "muddy_water": 0.68 if alert in ("yellow", "red") else 0.0,
            "debris_flow": 0.84 if alert == "red" else 0.0,
            "large_rock": 0.62 if alert == "red" else 0.0,
        },
        "overlap_muddy_clear": False,
        "yellowReason": yellow_reason,
        "redReason": red_reason,
    }


def make_fictional_fleet() -> list[dict[str, Any]]:
    return [
        make_camera(f"測試溪{i}號站", lon=120.80 + i * 0.04, lat=23.55 + i * 0.06)
        for i in range(1, 9)
    ]


class LiveMock:
    """Mutable mocked backend for non-demo console mode."""

    def __init__(self, cameras: list[dict[str, Any]], status: dict[str, Any]) -> None:
        self.cameras = cameras
        self.status = status
        self.events: list[dict[str, Any]] = []
        self.failures: dict[str, Any] = {}
        self.acks: dict[str, Any] = {}
        self.ack_posts: list[dict[str, Any]] = []
        self.ack_delay_ms: int = 0
        self.ack_status: int = 200
        self.ack_hook = None

    def attach(self, page) -> None:
        def _json(route, data: Any, status: int = 200):
            route.fulfill(
                status=status,
                content_type="application/json",
                body=json.dumps(data, ensure_ascii=False),
            )

        page.route("**/cctv.json*", lambda r: _json(r, self.cameras))
        page.route("**/camera_status.json*", lambda r: _json(r, self.status))
        page.route("**/api/status*", lambda r: _json(r, self.status))
        page.route("**/api/events*", lambda r: _json(r, {"events": self.events, "failures": self.failures}))
        page.route("**/api/metrics/*", lambda r: _json(r, {"points": []}))

        def _handle_acks(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                self.ack_posts.append(body)
                if self.ack_hook:
                    self.ack_hook(body)
                if self.ack_delay_ms > 0:
                    time.sleep(self.ack_delay_ms / 1000.0)
                if self.ack_status != 200:
                    _json(route, {"error": "mock error"}, status=self.ack_status)
                    return
                cam = body.get("camera", "")
                if body.get("action") == "unack":
                    self.acks.pop(cam, None)
                else:
                    self.acks[cam] = {
                        "action": body.get("action"),
                        "by": body.get("by"),
                        "reason": body.get("reason"),
                        "reasonText": body.get("reasonText", ""),
                        "eventKey": body.get("eventKey"),
                        "ts": fmt_iso(0),
                    }
                _json(route, {"ok": True})
            else:
                _json(route, {"acks": self.acks})

        page.route("**/api/acks*", _handle_acks)


def element_center_hits(page, selector: str) -> dict[str, Any]:
    return page.evaluate(
        """(sel) => {
            const el = document.querySelector(sel);
            if (!el) return { exists: false };
            const r = el.getBoundingClientRect();
            const cx = r.left + r.width / 2;
            const cy = r.top + r.height / 2;
            const inView = r.width > 0 && r.height > 0 &&
                r.top >= 0 && r.left >= 0 &&
                r.bottom <= window.innerHeight && r.right <= window.innerWidth;
            const hit = document.elementFromPoint(cx, cy);
            const hitsSelf = !!hit && (hit === el || el.contains(hit));
            return {
                exists: true,
                rect: { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height },
                viewport: { w: window.innerWidth, h: window.innerHeight },
                inView,
                hitsSelf,
                hitTag: hit ? hit.tagName : null,
                hitId: hit ? hit.id : null,
                hitClass: hit ? String(hit.className) : null,
            };
        }""",
        selector,
    )
