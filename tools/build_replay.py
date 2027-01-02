"""Turn a real detector run into the static bundle behind console.html?replay=1.

Input is a recording folder holding the detector's own output:
  saved_images/<camera>/*.jpg   annotated frames and their *_raw.jpg twins
  snap/<epoch>.json             camera_status.json, copied every ~10 s
Station metadata comes from the public open-data list, never from cctv.json.

Status rows are dense (they drive the board's staleness rule, which is a multiple
of an ~8 s report interval); images are sparse, because they are nearly all the
weight. Every image keeps its own capture time.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path

LABELS = ["clear_water", "muddy_water", "debris_flow", "large_rock"]
FRAME_RE = re.compile(r"_(\d{8})_(\d{6})_(green|yellow|red)\.jpg$")
TS = "%Y-%m-%d %H:%M:%S"
OUT = Path(__file__).resolve().parent.parent / "web_gis" / "replay"


def pick_frames(frames: list[dict], spacing: timedelta) -> list[dict]:
    """Choose which captured frames to publish for one camera (oldest first).

    Always keeps the first frame and every alert-level change, then one distinct
    picture per `spacing`. Cameras often re-serve the same still; those repeats
    are dropped unless the level changed.
    """
    picked: list[dict] = []
    for f in frames:
        last = picked[-1] if picked else None
        if (
            last is None
            or f["level"] != last["level"]
            or (f["at"] - last["at"] >= spacing and f["digest"] != last["digest"])
        ):
            picked.append(f)
    return picked


def stamp(src: Path, dst: Path, at: datetime, width: int, quality: int, font) -> None:
    """Shrink and burn in the disclaimer, so a cropped screenshot still carries it."""
    from PIL import Image, ImageDraw

    with Image.open(src) as im:
        im = im.convert("RGB")
        im.thumbnail((width, width))
    bar = 26
    out = Image.new("RGB", (im.width, im.height + bar), (24, 28, 34))
    out.paste(im, (0, 0))
    ImageDraw.Draw(out).text(
        (8, im.height + 2),
        f"研究回放，非官方警報｜農村水保署影像｜{at.strftime(TS)}",
        font=font, fill=(255, 255, 255),
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    out.save(dst, "JPEG", quality=quality, optimize=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording", type=Path)
    ap.add_argument("--stations", type=Path, required=True, help="open-data station list (JSON)")
    ap.add_argument("--start", required=True, help=f"window start, {TS.replace('%', '%%')}")
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--image-every", type=float, default=120, help="seconds between published frames")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--quality", type=int, default=60)
    ap.add_argument("--font", default="C:/Windows/Fonts/msjh.ttc")
    ap.add_argument("--commit", required=True, help="detector commit used for the run")
    a = ap.parse_args()
    from PIL import ImageFont   # build-time only; not a dependency of the web app

    start = datetime.strptime(a.start, TS)
    end = start + timedelta(minutes=a.minutes)
    font = ImageFont.truetype(a.font, 17)
    shutil.rmtree(OUT / "img", ignore_errors=True)

    snaps = [json.loads(p.read_text("utf-8")) for p in sorted((a.recording / "snap").glob("*.json"))]
    stations = json.loads(a.stations.read_text("utf-8-sig"))
    cameras = []
    for i, s in enumerate(stations):
        name = s["攝影機名稱"]
        rows, seen = [], set()
        for snap in snaps:
            v = snap.get(name)
            if not v or v["timestamp"] in seen:
                continue
            at = datetime.strptime(v["timestamp"], TS)
            if not start <= at <= end:
                continue
            seen.add(v["timestamp"])
            rows.append([
                int((at - start).total_seconds()), v["alert"], round(v["reportInterval"], 1),
                [round(v["proportion"].get(k, 0), 4) for k in LABELS],
                [round(v["confidence"].get(k, 0), 2) for k in LABELS],
                v["yellowReason"], v["redReason"], int(bool(v.get("overlap_muddy_clear"))),
                v["redSince"], v["redHoldUntil"],
            ])

        frames = []
        for p in sorted((a.recording / "saved_images" / name).rglob("*.jpg")):
            m = FRAME_RE.search(p.name)
            if not m:
                continue
            at = datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S")
            raw = p.with_name(p.stem + "_raw.jpg")
            if start <= at <= end and raw.exists():
                frames.append({"at": at, "level": m[3], "path": p, "raw": raw,
                               "digest": hashlib.sha1(raw.read_bytes()).hexdigest()})
        kept = pick_frames(frames, timedelta(seconds=a.image_every))
        for f in kept:
            base = OUT / "img" / f"{i:02d}" / f"frame_{f['at']:%Y%m%d_%H%M%S}_{f['level']}"
            stamp(f["path"], base.with_suffix(".jpg"), f["at"], a.width, a.quality, font)

        cameras.append({
            "name": name, "county": s["縣市"], "district": s["行政區"], "place": s["架設或拍攝地點"],
            "lon": float(s["經度"]), "lat": float(s["緯度"]),
            "rows": rows,
            "frames": [[int((f["at"] - start).total_seconds()), f["level"]] for f in kept],
        })

    bundle = {
        "start": start.strftime(TS), "end": end.strftime(TS), "commit": a.commit,
        "labels": LABELS, "cameras": cameras,
    }
    (OUT / "replay.json").write_text(
        json.dumps(bundle, ensure_ascii=False, separators=(",", ":")), "utf-8", newline="\n")
    n = [p.stat().st_size for p in (OUT / "img").rglob("*.jpg")]
    print(f"{len(cameras)} cameras, {sum(len(c['rows']) for c in cameras)} rows, "
          f"{len(n)} images, {sum(n) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
