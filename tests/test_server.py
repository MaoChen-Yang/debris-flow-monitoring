import asyncio
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import httpx

import server


MINIMAL_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _request(method: str, path: str, **kwargs) -> httpx.Response:
    async def _run() -> httpx.Response:
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(_run())


def _get(path: str, **kwargs) -> httpx.Response:
    return _request("GET", path, **kwargs)


def _post(path: str, **kwargs) -> httpx.Response:
    return _request("POST", path, **kwargs)


ACK_KEY = "test-ack-key"
ACK_HEADERS = {"X-API-Key": ACK_KEY}


def test_import_and_app_instance():
    assert server.app is not None
    assert server.app.title == "Debris Flow Monitoring API"


def test_healthz():
    resp = _get("/healthz")
    assert resp.status_code == 200
    assert resp.text == "ok"


def test_root_console():
    resp = _get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")


def test_existing_api_health_and_status():
    health_resp = _get("/api/health")
    assert health_resp.status_code == 200
    body = health_resp.json()
    assert body["status"] == "healthy"

    status_resp = _get("/api/status")
    assert status_resp.status_code == 200
    assert isinstance(status_resp.json(), dict)


def test_metrics_without_status_file(tmp_path: Path):
    missing = tmp_path / "camera_status.json"
    with mock.patch.object(server, "CAMERA_STATUS_FILE", missing):
        resp = _get("/metrics")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    text = resp.text
    assert "debris_flow_server_up 1" in text
    assert "debris_flow_cameras_total 0" in text
    assert 'debris_flow_cameras_by_alert{alert="green"} 0' in text
    assert 'debris_flow_cameras_by_alert{alert="yellow"} 0' in text
    assert 'debris_flow_cameras_by_alert{alert="red"} 0' in text
    assert "debris_flow_last_inference_timestamp_seconds 0" in text


def test_metrics_with_status_file(tmp_path: Path):
    status_file = tmp_path / "camera_status.json"
    sample = {
        "Station A": {"alert": "green", "timestamp": "2026-01-15 10:00:00"},
        "Station B": {"alert": "yellow", "timestamp": "2026-01-15 10:05:30"},
        "Station C": {"alert": "red", "timestamp": "2026-01-15 10:02:00"},
        "Station D": {"alert": "green", "timestamp": "2026-01-15 09:59:00"},
    }
    status_file.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    expected_latest = int(datetime.strptime("2026-01-15 10:05:30", "%Y-%m-%d %H:%M:%S").timestamp())

    with mock.patch.object(server, "CAMERA_STATUS_FILE", status_file):
        resp = _get("/metrics")

    assert resp.status_code == 200
    text = resp.text
    assert "debris_flow_server_up 1" in text
    assert "debris_flow_cameras_total 4" in text
    assert 'debris_flow_cameras_by_alert{alert="green"} 2' in text
    assert 'debris_flow_cameras_by_alert{alert="yellow"} 1' in text
    assert 'debris_flow_cameras_by_alert{alert="red"} 1' in text
    assert f"debris_flow_last_inference_timestamp_seconds {expected_latest}" in text


def test_metrics_corrupt_and_nondict_status_file(tmp_path: Path):
    corrupt = tmp_path / "camera_status.json"
    corrupt.write_text("{broken json", encoding="utf-8")
    with mock.patch.object(server, "CAMERA_STATUS_FILE", corrupt):
        resp = _get("/metrics")
    assert resp.status_code == 200
    assert "debris_flow_cameras_total 0" in resp.text

    corrupt.write_text('["not", "a", "dict"]', encoding="utf-8")
    with mock.patch.object(server, "CAMERA_STATUS_FILE", corrupt):
        resp = _get("/metrics")
    assert resp.status_code == 200
    assert "debris_flow_cameras_total 0" in resp.text


# ===== POST /api/acks =====

def test_post_acks_valid_and_unack(tmp_path: Path):
    acks_file = tmp_path / "logs" / "acks.jsonl"
    with mock.patch.object(server, "ACKS_FILE", acks_file), \
            mock.patch.object(server, "ACK_API_KEY", ACK_KEY):
        resp = _post(
            "/api/acks",
            headers=ACK_HEADERS,
            json={
                "action": "ack",
                "camera": "Station A",
                "by": "Alice",
                "reason": "fp_noise",
                "alert": "red",
                "eventKey": "2026-01-15 10:00:00",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["success"] is True

        got = _get("/api/acks")
        assert got.status_code == 200
        assert got.json()["acks"]["Station A"]["by"] == "Alice"

        unack = _post(
            "/api/acks",
            headers=ACK_HEADERS,
            json={"action": "unack", "camera": "Station A", "by": "Alice"},
        )
        assert unack.status_code == 200
        assert "Station A" not in _get("/api/acks").json()["acks"]


def test_post_acks_validation_errors(tmp_path: Path):
    acks_file = tmp_path / "logs" / "acks.jsonl"
    with mock.patch.object(server, "ACKS_FILE", acks_file), \
            mock.patch.object(server, "ACK_API_KEY", ACK_KEY):
        # Missing required fields
        assert _post("/api/acks", headers=ACK_HEADERS, json={"action": "ack", "by": "Alice", "reason": "fp_noise"}).status_code == 400
        assert _post("/api/acks", headers=ACK_HEADERS, json={"action": "ack", "camera": "Cam", "reason": "fp_noise"}).status_code == 400
        assert _post("/api/acks", headers=ACK_HEADERS, json={"action": "ack", "camera": "Cam", "by": "Alice"}).status_code == 400
        # Invalid action / reason
        assert _post("/api/acks", headers=ACK_HEADERS, json={"action": "bogus", "camera": "Cam", "by": "Alice", "reason": "fp_noise"}).status_code == 400
        assert _post("/api/acks", headers=ACK_HEADERS, json={"action": "ack", "camera": "Cam", "by": "Alice", "reason": "invalid"}).status_code == 400
        # reason=other requires reasonText
        assert _post("/api/acks", headers=ACK_HEADERS, json={"action": "ack", "camera": "Cam", "by": "Alice", "reason": "other"}).status_code == 400


def test_post_acks_auth(tmp_path: Path):
    acks_file = tmp_path / "logs" / "acks.jsonl"
    payload = {"action": "ack", "camera": "Cam", "by": "Alice", "reason": "fp_noise"}
    with mock.patch.object(server, "ACKS_FILE", acks_file), \
            mock.patch.object(server, "ACK_API_KEY", ACK_KEY):
        assert _post("/api/acks", json=payload).status_code == 401
        assert _post("/api/acks", headers={"X-API-Key": "wrong"}, json=payload).status_code == 401
        assert _post("/api/acks", headers=ACK_HEADERS, json=payload).status_code == 200
    # No key configured at all -> 500, like the sync endpoints.
    with mock.patch.object(server, "ACKS_FILE", acks_file), \
            mock.patch.object(server, "ACK_API_KEY", ""):
        assert _post("/api/acks", headers=ACK_HEADERS, json=payload).status_code == 500


# ===== POST /api/sync/status =====

def test_sync_status_auth_and_validation(tmp_path: Path):
    status_file = tmp_path / "camera_status.json"
    with mock.patch.object(server, "CAMERA_STATUS_FILE", status_file), \
         mock.patch.object(server, "API_KEY", ""):
        assert _post("/api/sync/status", data={"status_data": "{}"}).status_code == 500

    with mock.patch.object(server, "CAMERA_STATUS_FILE", status_file), \
         mock.patch.object(server, "API_KEY", "secret-key"):
        # Invalid or missing API key
        assert _post("/api/sync/status", data={"status_data": "{}"}).status_code == 401
        assert _post("/api/sync/status", data={"status_data": "{}"}, headers={"X-API-Key": "wrong"}).status_code == 401

        # Malformed / non-dict JSON
        assert _post("/api/sync/status", data={"status_data": "{bad"}, headers={"X-API-Key": "secret-key"}).status_code == 400
        assert _post("/api/sync/status", data={"status_data": "[]"}, headers={"X-API-Key": "secret-key"}).status_code == 400

        # Valid upload writes atomically (no leftover .tmp file)
        payload = {"Demo Cam": {"alert": "green", "timestamp": "2026-01-15 12:00:00"}}
        ok = _post(
            "/api/sync/status",
            data={"status_data": json.dumps(payload)},
            headers={"X-API-Key": "secret-key"},
        )
        assert ok.status_code == 200
        assert ok.json()["cameras"] == 1
        assert json.loads(status_file.read_text(encoding="utf-8")) == payload
        assert not status_file.with_name(status_file.name + ".tmp").exists()

        # Internal OSError must not leak str(e)
        with mock.patch("server.os.replace", side_effect=OSError("disk secret path /var/private")):
            err = _post(
                "/api/sync/status",
                data={"status_data": json.dumps(payload)},
                headers={"X-API-Key": "secret-key"},
            )
        assert err.status_code == 500
        assert "/var/private" not in err.text


# ===== POST /api/sync/image =====

def test_sync_image_auth_validation_and_sanitization(tmp_path: Path):
    images_dir = tmp_path / "saved_images"
    with mock.patch.object(server, "SAVED_IMAGES_DIR", images_dir), \
         mock.patch.object(server, "API_KEY", "secret-key"):
        # Invalid key
        r_auth = _post(
            "/api/sync/image",
            data={"camera": "Demo Cam", "filename": "a.jpg"},
            files={"image": ("a.jpg", MINIMAL_JPEG, "image/jpeg")},
            headers={"X-API-Key": "wrong"},
        )
        assert r_auth.status_code == 401

        # Invalid JPEG magic bytes
        r_magic = _post(
            "/api/sync/image",
            data={"camera": "Demo Cam", "filename": "bad.jpg"},
            files={"image": ("bad.jpg", b"not-a-jpeg-file", "image/jpeg")},
            headers={"X-API-Key": "secret-key"},
        )
        assert r_magic.status_code == 400
        assert not images_dir.exists()

        # Exceeds 10 MB limit
        oversized = MINIMAL_JPEG + (b"\x00" * (server.MAX_UPLOAD_IMAGE_BYTES + 1))
        r_big = _post(
            "/api/sync/image",
            data={"camera": "Demo Cam", "filename": "big.jpg"},
            files={"image": ("big.jpg", oversized, "image/jpeg")},
            headers={"X-API-Key": "secret-key"},
        )
        assert r_big.status_code == 413

        # Valid JPEG with spaces & traversal attempt stays safely contained
        r_ok = _post(
            "/api/sync/image",
            data={"camera": "Demo Cam 1 - Taipei", "filename": "../../frame_01.jpg"},
            files={"image": ("frame_01.jpg", MINIMAL_JPEG, "image/jpeg")},
            headers={"X-API-Key": "secret-key"},
        )
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["path"] == "/saved_images/DemoCam1-Taipei/frame_01.jpg"
        saved = images_dir / "DemoCam1-Taipei" / "frame_01.jpg"
        assert saved.is_file()
        assert saved.read_bytes() == MINIMAL_JPEG


# ===== POST /api/cleanup =====

def test_cleanup_skips_demo_directory(tmp_path: Path):
    images_dir = tmp_path / "saved_images"
    demo_dir = images_dir / "demo"
    cam_dir = images_dir / "StationA"
    demo_dir.mkdir(parents=True)
    cam_dir.mkdir(parents=True)
    demo_img = demo_dir / "demo_red.jpg"
    old_img = cam_dir / "old.jpg"
    demo_img.write_bytes(MINIMAL_JPEG)
    old_img.write_bytes(MINIMAL_JPEG)

    old_mtime = time.time() - 48 * 3600
    os.utime(demo_img, (old_mtime, old_mtime))
    os.utime(old_img, (old_mtime, old_mtime))

    with mock.patch.object(server, "SAVED_IMAGES_DIR", images_dir), \
         mock.patch.object(server, "API_KEY", "secret-key"):
        resp = _post("/api/cleanup", data={"max_age_hours": "24"}, headers={"X-API-Key": "secret-key"})

    assert resp.status_code == 200
    assert resp.json()["deleted"] == 1
    assert demo_img.exists()
    assert not old_img.exists()


# ===== GET /api/metrics/{camera} =====

def test_metrics_path_traversal_rejected(tmp_path: Path):
    import pytest
    from fastapi import HTTPException

    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    with mock.patch.object(server, "METRICS_DIR", metrics_dir):
        # Direct helper check covers raw traversal inputs before HTTP URL normalization
        for raw_bad in ("..", "../secrets", "..\\secrets", "a..b", "cam\x00x"):
            with pytest.raises(HTTPException) as exc:
                server._metrics_path(raw_bad)
            assert exc.value.status_code == 400

        # HTTP-level checks: single-segment '..' substring returns 400;
        # encoded slashes or literal '/..' are rejected by router (404) or handler (400)
        assert _get("/api/metrics/a..b").status_code == 400
        for bad in ("..", "..%2fsecrets", "..%5csecrets"):
            assert _get(f"/api/metrics/{bad}").status_code in (400, 404)


def test_metrics_downsampling_preserves_transitions_and_caps_max_points(tmp_path: Path):
    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    csv_path = metrics_dir / "Cam1.csv"
    base = datetime.now() - timedelta(minutes=120)
    lines = ["timestamp,clear_water_prop,muddy_water_prop,debris_flow_prop,large_rock_prop,clear_water_conf,muddy_water_conf,debris_flow_conf,large_rock_conf,alert,yellowReason,redReason"]
    for i in range(50):
        ts = (base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S")
        alert = "yellow" if i == 25 else "green"
        lines.append(f"{ts},0.1,0.0,0.0,0.0,0.7,0.0,0.0,0.0,{alert},,")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with mock.patch.object(server, "METRICS_DIR", metrics_dir):
        resp = _get("/api/metrics/Cam1?hours=24&max_points=10")
        assert resp.status_code == 200
        body = resp.json()
        assert body["truncated"] is True
        assert any(p["alert"] == "yellow" for p in body["points"])

        # Very large max_points is clamped safely without error
        resp_big = _get("/api/metrics/Cam1?hours=24&max_points=99999999")
        assert resp_big.status_code == 200


CSV_HEADER = (
    "timestamp,clear_water_prop,muddy_water_prop,debris_flow_prop,large_rock_prop,"
    "clear_water_conf,muddy_water_conf,debris_flow_conf,large_rock_conf,"
    "alert,yellowReason,redReason"
)


def _write_metrics_csv(path: Path, entries: list[tuple[datetime, str]], mtime: float | None = None) -> None:
    lines = [CSV_HEADER]
    for dt, alert in entries:
        lines.append(f"{dt.strftime('%Y-%m-%d %H:%M:%S')},0.1,0.0,0.0,0.0,0.8,0.0,0.0,0.0,{alert},,")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def test_metrics_merges_rotated_backups_oldest_to_newest(tmp_path: Path):
    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    now = datetime.now().replace(microsecond=0)

    # Deliberately spread rows across .3, .2, .1, active including a shared second
    # between .1 and active (green in .1, yellow in active) and an out-of-order row.
    _write_metrics_csv(metrics_dir / "DemoMerge.csv.3", [(now - timedelta(minutes=40), "green")])
    _write_metrics_csv(metrics_dir / "DemoMerge.csv.2", [(now - timedelta(minutes=30), "yellow")])
    _write_metrics_csv(
        metrics_dir / "DemoMerge.csv.1",
        [
            (now - timedelta(minutes=10), "green"),
            (now - timedelta(minutes=20), "red"),  # out-of-order older timestamp
        ],
    )
    _write_metrics_csv(
        metrics_dir / "DemoMerge.csv",
        [
            (now - timedelta(minutes=10), "yellow"),  # same second as .1
            (now - timedelta(minutes=1), "green"),
        ],
    )

    with mock.patch.object(server, "METRICS_DIR", metrics_dir):
        resp = _get("/api/metrics/DemoMerge?hours=24")

    assert resp.status_code == 200
    body = resp.json()
    assert body["camera"] == "DemoMerge"
    assert body["truncated"] is False
    got = [(p["t"], p["alert"]) for p in body["points"]]
    expected = [
        ((now - timedelta(minutes=40)).strftime("%Y-%m-%d %H:%M:%S"), "green"),
        ((now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S"), "yellow"),
        ((now - timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S"), "red"),
        ((now - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"), "green"),
        ((now - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"), "yellow"),
        ((now - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"), "green"),
    ]
    assert got == expected


def test_metrics_returns_backups_when_active_missing(tmp_path: Path):
    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    now = datetime.now().replace(microsecond=0)

    _write_metrics_csv(metrics_dir / "DemoOnlyBackup.csv.1", [(now - timedelta(minutes=5), "yellow")])

    with mock.patch.object(server, "METRICS_DIR", metrics_dir):
        resp = _get("/api/metrics/DemoOnlyBackup?hours=24")

    assert resp.status_code == 200
    pts = resp.json()["points"]
    assert len(pts) == 1
    assert pts[0]["alert"] == "yellow"


def test_metrics_skips_old_backup_without_opening(tmp_path: Path):
    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    now = datetime.now().replace(microsecond=0)

    active = metrics_dir / "DemoMtime.csv"
    old_backup = metrics_dir / "DemoMtime.csv.1"
    _write_metrics_csv(active, [(now - timedelta(minutes=2), "green")])
    # Put a recent-looking timestamp inside the old backup to prove it was skipped by mtime.
    old_mtime = time.time() - 48 * 3600
    _write_metrics_csv(old_backup, [(now - timedelta(minutes=10), "red")], mtime=old_mtime)

    opened: list[Path] = []
    real_open = open

    def spy_open(file, *args, **kwargs):
        try:
            opened.append(Path(file))
        except TypeError:
            pass
        return real_open(file, *args, **kwargs)

    with mock.patch.object(server, "METRICS_DIR", metrics_dir), \
         mock.patch("builtins.open", side_effect=spy_open):
        resp = _get("/api/metrics/DemoMtime?hours=24")

    assert resp.status_code == 200
    pts = resp.json()["points"]
    assert len(pts) == 1
    assert pts[0]["alert"] == "green"
    assert active in opened
    assert old_backup not in opened


def test_metrics_downsampling_preserves_cross_file_transition(tmp_path: Path):
    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    base = datetime.now().replace(microsecond=0) - timedelta(minutes=80)

    b1_entries = [(base + timedelta(minutes=i), "red" if i == 15 else "green") for i in range(30)]
    cur_entries = [(base + timedelta(minutes=30 + i), "green") for i in range(30)]
    _write_metrics_csv(metrics_dir / "DemoCrossDS.csv.1", b1_entries)
    _write_metrics_csv(metrics_dir / "DemoCrossDS.csv", cur_entries)

    with mock.patch.object(server, "METRICS_DIR", metrics_dir):
        resp = _get("/api/metrics/DemoCrossDS?hours=24&max_points=8")

    assert resp.status_code == 200
    body = resp.json()
    assert body["truncated"] is True
    assert any(p["alert"] == "red" for p in body["points"])
    # Output remains oldest -> newest.
    ts_list = [p["t"] for p in body["points"]]
    assert ts_list == sorted(ts_list)


def test_metrics_dedups_inode_when_rotated_mid_read(tmp_path: Path):
    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    now = datetime.now().replace(microsecond=0)

    active = metrics_dir / "DemoMidRotate.csv"
    b1 = metrics_dir / "DemoMidRotate.csv.1"
    b2 = metrics_dir / "DemoMidRotate.csv.2"
    _write_metrics_csv(b1, [(now - timedelta(minutes=20), "yellow")])
    _write_metrics_csv(active, [(now - timedelta(minutes=5), "green")])

    real_open = open
    rotated = False

    def rotating_open(file, *args, **kwargs):
        nonlocal rotated
        p = Path(file)
        if not rotated and p == b1:
            # Simulate rotation completing after active was read and closed:
            # old .1 -> .2, old active -> .1, new active created.
            rotated = True
            os.replace(b1, b2)
            os.replace(active, b1)
            _write_metrics_csv(active, [(now - timedelta(minutes=1), "red")])
        return real_open(file, *args, **kwargs)

    with mock.patch.object(server, "METRICS_DIR", metrics_dir), \
         mock.patch("builtins.open", side_effect=rotating_open):
        resp = _get("/api/metrics/DemoMidRotate?hours=24")

    assert resp.status_code == 200
    got = [(p["t"], p["alert"]) for p in resp.json()["points"]]
    expected = [
        ((now - timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S"), "yellow"),
        ((now - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"), "green"),
    ]
    assert got == expected


def test_metrics_skips_corrupt_backup_and_keeps_500_for_active(tmp_path: Path):
    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    now = datetime.now().replace(microsecond=0)

    active = metrics_dir / "DemoBadBackup.csv"
    b1 = metrics_dir / "DemoBadBackup.csv.1"
    b2 = metrics_dir / "DemoBadBackup.csv.2"
    _write_metrics_csv(active, [(now - timedelta(minutes=1), "green")])
    b1.write_bytes(b"\xff\xfe\x00invalid-utf8")
    _write_metrics_csv(b2, [(now - timedelta(minutes=10), "yellow")])

    with mock.patch.object(server, "METRICS_DIR", metrics_dir):
        resp = _get("/api/metrics/DemoBadBackup?hours=24")

    assert resp.status_code == 200
    alerts = [p["alert"] for p in resp.json()["points"]]
    assert alerts == ["yellow", "green"]

    # Active file OSError still returns 500.
    real_open = open

    def fail_active_open(file, *args, **kwargs):
        if Path(file) == active:
            raise PermissionError("active locked")
        return real_open(file, *args, **kwargs)

    with mock.patch.object(server, "METRICS_DIR", metrics_dir), \
         mock.patch("builtins.open", side_effect=fail_active_open):
        err = _get("/api/metrics/DemoBadBackup?hours=24")
    assert err.status_code == 500


def test_metrics_backup_count_path_traversal_still_rejected(tmp_path: Path):
    metrics_dir = tmp_path / "logs" / "metrics"
    metrics_dir.mkdir(parents=True)
    now = datetime.now().replace(microsecond=0)
    outside = tmp_path / "secret.csv.1"
    _write_metrics_csv(outside, [(now - timedelta(minutes=1), "red")])

    with mock.patch.object(server, "METRICS_DIR", metrics_dir):
        assert _get("/api/metrics/..%2fsecret?hours=24").status_code in (400, 404)
        assert _get("/api/metrics/..secret?hours=24").status_code == 400


# ===== GET /api/events =====

def test_events_skips_bad_json_and_clamps_tail_bytes(tmp_path: Path):
    events_file = tmp_path / "logs" / "events.jsonl"
    events_file.parent.mkdir(parents=True)
    valid = json.dumps({"ts": "2026-01-15T10:00:00Z", "event": "alert_change", "camera": "Cam1", "prev": "green", "curr": "yellow", "yellowReason": "muddy_dominant"})
    events_file.write_text(f"{{corrupt line\n{valid}\nnot-json\n", encoding="utf-8")

    with mock.patch.object(server, "EVENTS_FILE", events_file):
        resp = _get("/api/events?tail_bytes=999999999")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["events"]) == 1
    assert data["events"][0]["camera"] == "Cam1"
    assert data["events"][0]["curr"] == "yellow"


def _ev_line(rec: dict) -> str:
    return json.dumps(rec, ensure_ascii=False) + "\n"


def _alert_rec(ts: str, cam: str, prev: str = "green", curr: str = "yellow") -> dict:
    return {"ts": ts, "event": "alert_change", "camera": cam, "prev": prev, "curr": curr, "yellowReason": "muddy_dominant", "redReason": ""}


def _fail_rec(ts: str, cam: str, ev: str = "download_fail") -> dict:
    return {"ts": ts, "event": ev, "camera": cam}


def _frame_rec(ts: str, cam: str) -> dict:
    return {"ts": ts, "event": "frame", "camera": cam, "alert": "green"}


def test_events_reads_rotated_backups_newest_first_up_to_five(tmp_path: Path):
    events_file = tmp_path / "logs" / "events.jsonl"
    events_file.parent.mkdir(parents=True)

    # .6 must NOT be read (only active + .1..5).
    (events_file.parent / "events.jsonl.6").write_text(
        _ev_line(_alert_rec("2026-01-01T00:00:00Z", "CamTooOld")), encoding="utf-8"
    )
    for idx in range(5, 0, -1):
        lines = _ev_line(_alert_rec(f"2026-01-01T0{6 - idx}:00:00Z", f"CamB{idx}"))
        if idx == 4:
            lines += _ev_line(_fail_rec("2026-01-01T02:30:00Z", "CamFail", "decode_fail"))
        if idx == 2:
            lines += _ev_line(_fail_rec("2026-01-01T04:30:00Z", "CamFail", "download_fail"))
        (events_file.parent / f"events.jsonl.{idx}").write_text(lines, encoding="utf-8")
    events_file.write_text(
        _ev_line(_alert_rec("2026-01-01T06:00:00Z", "CamActive")), encoding="utf-8"
    )

    with mock.patch.object(server, "EVENTS_FILE", events_file):
        resp = _get("/api/events?tail_bytes=100000")

    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert [e["camera"] for e in data["events"]] == [
        "CamActive", "CamB1", "CamB2", "CamB3", "CamB4", "CamB5",
    ]
    assert data["failures"] == {"CamFail": {"ts": "2026-01-01T04:30:00Z", "event": "download_fail"}}
    assert data["truncated"] is True


def test_events_tail_boundary_mid_line_vs_exact_line_start(tmp_path: Path):
    events_file = tmp_path / "logs" / "events.jsonl"
    events_file.parent.mkdir(parents=True)

    # Build a file > 1024 bytes (min clamped tail_bytes).
    # First line is a filler alert we expect either cut off or skipped cleanly.
    l_old = _ev_line(_alert_rec("2026-01-01T01:00:00Z", "CamOld"))
    l_exact = _ev_line(_alert_rec("2026-01-01T02:00:00Z", "CamExact"))
    # Pad l_tail so len(l_exact + l_tail) == 1024 bytes exactly.
    pad_len = 1024 - len(l_exact.encode("utf-8")) - len(_ev_line(_frame_rec("2026-01-01T02:01:00Z", "P")).encode("utf-8"))
    l_pad = _ev_line(_frame_rec("2026-01-01T02:01:00Z", "P" + ("x" * pad_len)))
    assert len((l_exact + l_pad).encode("utf-8")) == 1024

    # Case 1: tail_bytes=1024 lands EXACTLY at the start of l_exact (byte before is '\n').
    events_file.write_bytes((l_old + l_exact + l_pad).encode("utf-8"))
    with mock.patch.object(server, "EVENTS_FILE", events_file):
        resp_exact = _get("/api/events?tail_bytes=1024")
    assert resp_exact.status_code == 200
    d_exact = resp_exact.json()
    assert [e["camera"] for e in d_exact["events"]] == ["CamExact"]
    assert d_exact["truncated"] is True

    # Case 2: tail_bytes=1024 lands MID-LINE inside l_exact (shifted by +5 bytes).
    l_newest = _ev_line(_alert_rec("2026-01-01T03:00:00Z", "CamNewest"))
    empty_frame_len = len(_ev_line(_frame_rec("2026-01-01T02:02:00Z", "")).encode("utf-8"))
    pad_mid = 1024 - len(l_newest.encode("utf-8")) - len(l_exact.encode("utf-8")) - empty_frame_len + 5
    assert pad_mid > 0
    trailing_pad = _ev_line(_frame_rec("2026-01-01T02:02:00Z", "Z" * pad_mid))
    assert len((l_exact + trailing_pad + l_newest).encode("utf-8")) == 1029
    events_file.write_bytes((l_old + l_exact + trailing_pad + l_newest).encode("utf-8"))
    with mock.patch.object(server, "EVENTS_FILE", events_file):
        resp_mid = _get("/api/events?tail_bytes=1024")
    assert resp_mid.status_code == 200
    d_mid = resp_mid.json()
    # CamExact was cut in half -> dropped; CamNewest intact -> kept.
    assert [e["camera"] for e in d_mid["events"]] == ["CamNewest"]
    assert d_mid["truncated"] is True


def test_events_mixed_legacy_backup_and_early_alert_preserved(tmp_path: Path):
    events_file = tmp_path / "logs" / "events.jsonl"
    events_file.parent.mkdir(parents=True)

    # Legacy .1 has an early alert followed by many frame records; active has only frames.
    legacy = _ev_line(_alert_rec("2026-01-01T01:00:00Z", "EarlyCam"))
    legacy += "".join(_ev_line(_frame_rec(f"2026-01-01T01:00:{i:02d}Z", "Noise")) for i in range(1, 25))
    (events_file.parent / "events.jsonl.1").write_text(legacy, encoding="utf-8")
    events_file.write_text(_ev_line(_frame_rec("2026-01-01T02:00:00Z", "Noise")), encoding="utf-8")

    with mock.patch.object(server, "EVENTS_FILE", events_file):
        resp = _get("/api/events?tail_bytes=100000")

    assert resp.status_code == 200
    data = resp.json()
    assert [e["camera"] for e in data["events"]] == ["EarlyCam"]
    assert data["truncated"] is False


def test_events_dedups_inode_on_mid_read_rotation(tmp_path: Path):
    events_file = tmp_path / "logs" / "events.jsonl"
    events_file.parent.mkdir(parents=True)
    b1 = events_file.parent / "events.jsonl.1"
    b2 = events_file.parent / "events.jsonl.2"

    b1.write_text(_ev_line(_alert_rec("2026-01-01T01:00:00Z", "OldCam")), encoding="utf-8")
    events_file.write_text(_ev_line(_alert_rec("2026-01-01T02:00:00Z", "ActiveCam")), encoding="utf-8")

    real_open = open
    rotated = False

    def rotating_open(file, *args, **kwargs):
        nonlocal rotated
        p = Path(file)
        if not rotated and p == b1:
            rotated = True
            os.replace(b1, b2)
            os.replace(events_file, b1)
            events_file.write_text(_ev_line(_alert_rec("2026-01-01T03:00:00Z", "NewCam")), encoding="utf-8")
        return real_open(file, *args, **kwargs)

    with mock.patch.object(server, "EVENTS_FILE", events_file), \
         mock.patch("builtins.open", side_effect=rotating_open):
        resp = _get("/api/events?tail_bytes=100000")

    assert resp.status_code == 200
    data = resp.json()
    # ActiveCam and OldCam must appear once each (no duplicate ActiveCam, no dropped OldCam).
    assert [e["camera"] for e in data["events"]] == ["ActiveCam", "OldCam"]
    assert data["truncated"] is False


def test_events_skips_unreadable_backup_and_reads_when_active_missing(tmp_path: Path):
    events_file = tmp_path / "logs" / "events.jsonl"
    events_file.parent.mkdir(parents=True)
    b1 = events_file.parent / "events.jsonl.1"
    b2 = events_file.parent / "events.jsonl.2"

    # Active missing, .1 unreadable, .2 readable.
    b1.write_text(_ev_line(_alert_rec("2026-01-01T02:00:00Z", "LockedCam")), encoding="utf-8")
    b2.write_text(_ev_line(_alert_rec("2026-01-01T01:00:00Z", "OlderCam")), encoding="utf-8")

    real_open = open

    def fail_b1(file, *args, **kwargs):
        if Path(file) == b1:
            raise PermissionError("backup locked")
        return real_open(file, *args, **kwargs)

    with mock.patch.object(server, "EVENTS_FILE", events_file), \
         mock.patch("builtins.open", side_effect=fail_b1):
        resp = _get("/api/events?tail_bytes=100000")

    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert [e["camera"] for e in data["events"]] == ["OlderCam"]
    assert data["truncated"] is False


def test_events_truncated_exact_budget_with_and_without_backup(tmp_path: Path):
    events_file = tmp_path / "logs" / "events.jsonl"
    events_file.parent.mkdir(parents=True)

    base_line = _ev_line(_alert_rec("2026-01-01T02:00:00Z", "ExactActive"))
    pad_len = 1024 - len(base_line.encode("utf-8")) - len(_ev_line(_frame_rec("2026-01-01T02:01:00Z", "")).encode("utf-8"))
    content = (base_line + _ev_line(_frame_rec("2026-01-01T02:01:00Z", "a" * pad_len))).encode("utf-8")
    assert len(content) == 1024
    events_file.write_bytes(content)

    # No backup -> exact fit is NOT truncated.
    with mock.patch.object(server, "EVENTS_FILE", events_file):
        r_no_backup = _get("/api/events?tail_bytes=1024")
    assert r_no_backup.status_code == 200
    assert [e["camera"] for e in r_no_backup.json()["events"]] == ["ExactActive"]
    assert r_no_backup.json()["truncated"] is False

    # Add non-empty backup -> exact fit of active leaves older unread data -> truncated is True.
    (events_file.parent / "events.jsonl.1").write_text(
        _ev_line(_alert_rec("2026-01-01T01:00:00Z", "Older")), encoding="utf-8"
    )
    with mock.patch.object(server, "EVENTS_FILE", events_file):
        r_with_backup = _get("/api/events?tail_bytes=1024")
    assert r_with_backup.status_code == 200
    assert [e["camera"] for e in r_with_backup.json()["events"]] == ["ExactActive"]
    assert r_with_backup.json()["truncated"] is True


def test_events_respects_limit_and_returns_unavailable_when_none_exist(tmp_path: Path):
    events_file = tmp_path / "logs" / "events.jsonl"
    with mock.patch.object(server, "EVENTS_FILE", events_file):
        resp_missing = _get("/api/events")
    assert resp_missing.status_code == 200
    assert resp_missing.json()["available"] is False
    assert resp_missing.json()["events"] == []

    events_file.parent.mkdir(parents=True)
    (events_file.parent / "events.jsonl.1").write_text(
        _ev_line(_alert_rec("2026-01-01T01:00:00Z", "Cam1"))
        + _ev_line(_alert_rec("2026-01-01T02:00:00Z", "Cam2")),
        encoding="utf-8",
    )
    events_file.write_text(
        _ev_line(_alert_rec("2026-01-01T03:00:00Z", "Cam3")), encoding="utf-8"
    )
    with mock.patch.object(server, "EVENTS_FILE", events_file):
        resp_lim = _get("/api/events?limit=2&tail_bytes=100000")
    assert resp_lim.status_code == 200
    assert [e["camera"] for e in resp_lim.json()["events"]] == ["Cam3", "Cam2"]



def test_cctv_urls_filtered_by_default(monkeypatch):
    monkeypatch.delenv("EXPOSE_CCTV_URLS", raising=False)
    resp = _get("/api/cctv")
    assert resp.status_code == 200
    rows = resp.json()
    assert rows, "demo cctv list should be served"
    for row in rows:
        assert "影像連結網址" not in row
        assert "攝影機名稱" in row


def test_cctv_urls_exposed_only_when_opted_in(monkeypatch):
    monkeypatch.setenv("EXPOSE_CCTV_URLS", "1")
    resp = _get("/cctv.json")
    assert resp.status_code == 200
    assert any("影像連結網址" in row for row in resp.json())


def test_no_cors_allow_all_by_default():
    resp = _get("/api/cctv", headers={"Origin": "https://evil.example"})
    assert resp.headers.get("access-control-allow-origin") != "*"


def test_metrics_stale_cameras_and_read_error_counter(tmp_path: Path):
    now = datetime.now()
    fresh_ts = (now - timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")
    stale_ts = (now - timedelta(seconds=900)).strftime("%Y-%m-%d %H:%M:%S")

    status_file = tmp_path / "camera_status.json"
    sample = {
        "FreshA": {"alert": "green", "timestamp": fresh_ts},
        "StaleB": {"alert": "yellow", "timestamp": stale_ts},
        "MissingTsC": {"alert": "green"},
        "BadTsD": {"alert": "green", "timestamp": "not-a-timestamp"},
    }
    status_file.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")

    with mock.patch.object(server, "CAMERA_STATUS_FILE", status_file), \
         mock.patch.object(server, "CAMERA_STALE_SECONDS", 300), \
         mock.patch.dict(server.stats, {"status_read_errors": 0}):
        resp = _get("/metrics")
        assert resp.status_code == 200
        text = resp.text
        assert "debris_flow_cameras_total 4" in text
        assert "debris_flow_cameras_stale 3" in text
        assert "debris_flow_status_read_errors_total 0" in text

        # Corrupt JSON increments status_read_errors_total
        status_file.write_text("{broken json", encoding="utf-8")
        resp_corrupt = _get("/metrics")
        assert resp_corrupt.status_code == 200
        assert "debris_flow_status_read_errors_total 1" in resp_corrupt.text

        # Non-dict JSON also increments status_read_errors_total
        status_file.write_text('["not", "a", "dict"]', encoding="utf-8")
        resp_nondict = _get("/metrics")
        assert resp_nondict.status_code == 200
        assert "debris_flow_status_read_errors_total 2" in resp_nondict.text

        # Missing file does NOT increment status_read_errors_total
        status_file.unlink()
        resp_missing = _get("/metrics")
        assert resp_missing.status_code == 200
        assert "debris_flow_status_read_errors_total 2" in resp_missing.text
        assert "debris_flow_cameras_stale 0" in resp_missing.text


def test_alerts_yml_contains_stale_ratio_and_no_data_rules():
    alerts_text = (Path(server.BASE_DIR) / "monitoring" / "alerts.yml").read_text(encoding="utf-8")
    for expected in (
        "alert: DebrisFlowServerDown",
        "alert: DebrisFlowRedAlert",
        "alert: DebrisFlowInferenceStale",
        "alert: DebrisFlowNoInferenceData",
        "alert: DebrisFlowHighStaleRatio",
        "debris_flow_cameras_stale / debris_flow_cameras_total",
        "debris_flow_last_inference_timestamp_seconds == 0",
    ):
        assert expected in alerts_text
