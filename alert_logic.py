"""純函式化的岩塊位移追蹤與燈號判定邏輯（僅使用標準函式庫）。

本模組自 yolo11m_seg_detectfromcctv_V3.PY 原樣抽出判定常數、IoU 計算、
岩塊追蹤與燈號遲滯判定，確保行為完全等價：不讀時鐘、不做 I/O、不修改輸入、
不碰全域狀態。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# ── 追蹤與配對（rock）──────────────────────
IOU_TH_ROCK = 0.30
MOVE_CONSEC = 3
# ── 判定門檻 ─────────────────────────────
BASE_CONF = 0.539  # 基礎信心門檻
MIN_PROP = 0.0008  # 最小比例門檻（0.08%）
# ── 黃/紅燈時間 ─────────────────────────
HOLD_RED_SEC = 86400  # 紅燈 hold 1 天
MIN_YELLOW_SEC = 8
YELLOW_CLEAR_SEC = 90

Box = tuple[float, ...]


@dataclass(frozen=True)
class RockTrackingState:
    history: tuple[tuple[Box, ...], ...] = ()
    move_count: int = 0


@dataclass(frozen=True)
class RockTrackingResult:
    state: RockTrackingState
    rock_moved: bool


@dataclass(frozen=True)
class AlertState:
    level: str = "green"
    expire_ts: float = 0.0
    red_since_ts: float = 0.0
    red_reason: str = ""
    yellow_since_ts: float = 0.0
    last_muddy_seen_ts: float = 0.0


@dataclass(frozen=True)
class AlertObservation:
    prop: Mapping[str, float]
    conf: Mapping[str, float]
    overlap_mc: bool
    rock_moved: bool


@dataclass(frozen=True)
class AlertDecision:
    state: AlertState
    alert: str
    yellow_reason: str
    red_reason: str


def iou_box(a: Sequence[float], b: Sequence[float]) -> float:
    xA, yA = max(a[0], b[0]), max(a[1], b[1])
    xB, yB = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, xB - xA) * max(0, yB - yA)
    areaA = (a[2] - a[0]) * (a[3] - a[1])
    areaB = (b[2] - b[0]) * (b[3] - b[1])
    return inter / (areaA + areaB - inter + 1e-6)


def update_rock_tracking(
    state: RockTrackingState,
    rocks_now: Sequence[Sequence[float]],
) -> RockTrackingResult:
    """更新岩塊追蹤狀態並判斷是否已連續 MOVE_CONSEC 幀位移。"""
    moved_this_frame = False
    if state.history and rocks_now:
        for pb in state.history[-1]:
            if max(iou_box(pb, rb) for rb in rocks_now) < IOU_TH_ROCK:
                moved_this_frame = True
                break
    new_move_cnt = state.move_count + 1 if moved_this_frame else 0
    rock_moved = new_move_cnt >= MOVE_CONSEC
    frame_boxes = tuple(tuple(rb) for rb in rocks_now)
    new_history = (*state.history, frame_boxes)
    if len(new_history) > MOVE_CONSEC:
        new_history = new_history[-MOVE_CONSEC:]
    return RockTrackingResult(
        state=RockTrackingState(history=new_history, move_count=new_move_cnt),
        rock_moved=rock_moved,
    )


def evaluate_alert(
    state: AlertState,
    obs: AlertObservation,
    now: float,
) -> AlertDecision:
    """依目前狀態、本幀觀測值與時間戳記計算下一輪燈號與新狀態。"""
    cur = state.level
    exp = state.expire_ts

    def present(lbl: str) -> bool:
        return (obs.prop[lbl] >= MIN_PROP) or (obs.conf[lbl] >= BASE_CONF)

    has_clear = present("clear_water")
    has_muddy = present("muddy_water")
    has_debris = present("debris_flow")

    red_reason = ""
    yellow_reason = ""

    if cur == "red" and now < exp:
        alert = "red"
        red_reason = state.red_reason
        # 鎖定期間補回起始時間。exp 就是 start + HOLD_RED_SEC，所以這是精確
        # 反推而非估計；沒有它，重啟後回復的紅燈會永遠說不出事件何時發生。
        new_red_since = state.red_since_ts if state.red_since_ts else (exp - HOLD_RED_SEC)
        new_state = AlertState(
            level="red",
            expire_ts=exp,
            red_since_ts=new_red_since,
            red_reason=state.red_reason,
            yellow_since_ts=state.yellow_since_ts,
            last_muddy_seen_ts=state.last_muddy_seen_ts,
        )
        return AlertDecision(
            state=new_state,
            alert=alert,
            yellow_reason=yellow_reason,
            red_reason=red_reason,
        )

    base = "green" if (has_clear or (not has_muddy and not has_debris)) else "yellow"

    if has_muddy and has_clear:
        if obs.overlap_mc:
            base = "green" if obs.conf["clear_water"] >= obs.conf["muddy_water"] else "yellow"
        else:
            base = "green" if obs.prop["clear_water"] >= obs.prop["muddy_water"] else "yellow"

    new_last_muddy = state.last_muddy_seen_ts
    if cur == "yellow":
        if has_muddy:
            new_last_muddy = now
        if (not has_muddy and has_clear) or (not has_muddy and (now - new_last_muddy > YELLOW_CLEAR_SEC)):
            base = "green"

    # ★ 刻意的去彈跳（debounce）：紅燈只從「已經是黃燈」的狀態升上去。
    #   由綠燈直接偵測到 debris_flow 時，本輪先進黃燈，需連續兩輪才會轉紅。
    #   目的是避免單一雜訊幀就觸發長達一天（HOLD_RED_SEC）的紅燈鎖定。
    #   與 MOVE_CONSEC=3、MIN_YELLOW_SEC、YELLOW_CLEAR_SEC 是同一套遲滯設計。
    #   注意：離線版 debris_offline_inference.py 的 Judge 是「一偵測到就轉紅」，
    #   兩者判定不同屬已知且刻意的差異，勿逕自改成一致。
    go_red = (cur == "yellow") and (has_debris or obs.rock_moved)

    if go_red:
        alert = "red"
        red_reason = "debris_flow" if has_debris else "large_rock_move"
        new_state = AlertState(
            level="red",
            expire_ts=now + HOLD_RED_SEC,
            red_since_ts=now,
            red_reason=red_reason,
            yellow_since_ts=state.yellow_since_ts,
            last_muddy_seen_ts=new_last_muddy,
        )
    else:
        new_yellow_since = now if (base == "yellow" and cur != "yellow") else state.yellow_since_ts
        if base == "green" and cur == "yellow" and (now - new_yellow_since < MIN_YELLOW_SEC):
            base = "yellow"
        new_red_since = 0.0 if cur == "red" else state.red_since_ts
        new_red_reason = "" if cur == "red" else state.red_reason
        alert = base
        yellow_reason = (
            "muddy_vs_clear_overlap" if (base == "yellow" and obs.overlap_mc)
            else "muddy_dominant" if base == "yellow"
            else ""
        )
        new_state = AlertState(
            level=base,
            expire_ts=0.0,
            red_since_ts=new_red_since,
            red_reason=new_red_reason,
            yellow_since_ts=new_yellow_since,
            last_muddy_seen_ts=new_last_muddy,
        )

    return AlertDecision(
        state=new_state,
        alert=alert,
        yellow_reason=yellow_reason,
        red_reason=red_reason,
    )
