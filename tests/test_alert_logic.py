"""Unit tests for pure functions and constants in alert_logic.py."""

from __future__ import annotations

import copy

import pytest

import alert_logic
from alert_logic import (
    BASE_CONF,
    HOLD_RED_SEC,
    IOU_TH_ROCK,
    MIN_PROP,
    MIN_YELLOW_SEC,
    MOVE_CONSEC,
    YELLOW_CLEAR_SEC,
    AlertObservation,
    AlertState,
    RockTrackingState,
    evaluate_alert,
    iou_box,
    update_rock_tracking,
)


def _obs(
    *,
    clear_prop: float = 0.0,
    clear_conf: float = 0.0,
    muddy_prop: float = 0.0,
    muddy_conf: float = 0.0,
    debris_prop: float = 0.0,
    debris_conf: float = 0.0,
    overlap_mc: bool = False,
    rock_moved: bool = False,
) -> AlertObservation:
    return AlertObservation(
        prop={
            "clear_water": clear_prop,
            "muddy_water": muddy_prop,
            "debris_flow": debris_prop,
            "large_rock": 0.0,
        },
        conf={
            "clear_water": clear_conf,
            "muddy_water": muddy_conf,
            "debris_flow": debris_conf,
            "large_rock": 0.0,
        },
        overlap_mc=overlap_mc,
        rock_moved=rock_moved,
    )


def test_constants_match_original_values():
    assert IOU_TH_ROCK == 0.30
    assert MOVE_CONSEC == 3
    assert BASE_CONF == 0.539
    assert MIN_PROP == 0.0008
    assert HOLD_RED_SEC == 86400
    assert MIN_YELLOW_SEC == 8
    assert YELLOW_CLEAR_SEC == 90


def test_iou_box_cases():
    assert iou_box([0, 0, 10, 10], [20, 20, 30, 30]) == 0.0
    assert iou_box([0, 0, 10, 10], [0, 0, 10, 10]) == pytest.approx(1.0, abs=1e-6)
    # Exact boundary accounting for +1e-6 denominator.
    assert iou_box([0, 0, 10, 10], [0, 0, 10, 3]) < IOU_TH_ROCK
    assert iou_box([0, 0, 10, 10], [0, 0, 10, 3.000001]) >= IOU_TH_ROCK


def test_update_rock_tracking_pure_and_boundaries():
    state = RockTrackingState()
    raw_box = [0, 0, 10, 10]
    res1 = update_rock_tracking(state, [raw_box])
    assert state == RockTrackingState()  # input unchanged
    assert res1.rock_moved is False
    assert res1.state.move_count == 0
    assert res1.state.history == (((0, 0, 10, 10),),)

    # Mutating caller list does not affect returned state.
    raw_box[0] = 999
    assert res1.state.history == (((0, 0, 10, 10),),)

    # Empty previous frame with non-empty current frame does not count as move.
    empty_state = RockTrackingState(history=((),), move_count=2)
    res_after_empty_prev = update_rock_tracking(empty_state, [[0, 0, 10, 10]])
    assert res_after_empty_prev.rock_moved is False
    assert res_after_empty_prev.state.move_count == 0

    # Three consecutive moves reach MOVE_CONSEC=3 and cap history length to 3.
    r2 = update_rock_tracking(res1.state, [[50, 50, 60, 60]])
    r3 = update_rock_tracking(r2.state, [[0, 0, 10, 10]])
    r4 = update_rock_tracking(r3.state, [[50, 50, 60, 60]])
    assert r2.state.move_count == 1 and r2.rock_moved is False
    assert r3.state.move_count == 2 and r3.rock_moved is False
    assert r4.state.move_count == 3 and r4.rock_moved is True
    assert len(r4.state.history) == MOVE_CONSEC
    assert r4.state.history == (
        ((50, 50, 60, 60),),
        ((0, 0, 10, 10),),
        ((50, 50, 60, 60),),
    )

    # Non-moving rock resets move_count to 0.
    r5 = update_rock_tracking(r4.state, [[50, 50, 60, 60]])
    assert r5.state.move_count == 0
    assert r5.rock_moved is False

    # Missing rocks resets move_count to 0 and records empty frame.
    r6 = update_rock_tracking(r3.state, [])
    assert r6.state.move_count == 0
    assert r6.rock_moved is False
    assert r6.state.history[-1] == ()


def test_rock_iou_equal_to_threshold_is_not_a_move(monkeypatch):
    prev, cur = (0, 0, 10, 10), (0, 0, 10, 4)
    monkeypatch.setattr(alert_logic, "IOU_TH_ROCK", iou_box(prev, cur))
    res = update_rock_tracking(RockTrackingState(history=((prev,),)), [cur])
    assert res.state.move_count == 0


def test_evaluate_alert_does_not_mutate_inputs_and_is_pure():
    state = AlertState(level="green")
    obs = _obs(muddy_prop=0.01, muddy_conf=0.8)
    obs_copy = copy.deepcopy(obs)
    d1 = evaluate_alert(state, obs, now=1000.0)
    d2 = evaluate_alert(state, obs, now=1000.0)
    assert d1 == d2
    assert obs == obs_copy
    assert d1.alert == "yellow"
    assert d1.yellow_reason == "muddy_dominant"
    assert d1.red_reason == ""
    assert d1.state == AlertState(level="yellow", yellow_since_ts=1000.0)


def test_evaluate_alert_all_branches():
    # Empty -> green.
    d = evaluate_alert(AlertState(), _obs(), now=100.0)
    assert d.alert == "green"
    assert d.yellow_reason == ""

    # OR thresholds: MIN_PROP and BASE_CONF exact vs slightly below.
    assert evaluate_alert(AlertState(), _obs(muddy_prop=MIN_PROP, muddy_conf=0.1), 100.0).alert == "yellow"
    assert evaluate_alert(AlertState(), _obs(muddy_prop=MIN_PROP - 1e-6, muddy_conf=BASE_CONF - 1e-6), 100.0).alert == "green"
    assert evaluate_alert(AlertState(), _obs(muddy_prop=0.0, muddy_conf=BASE_CONF), 100.0).alert == "yellow"

    # Overlap vs non-overlap comparison including ties.
    assert evaluate_alert(
        AlertState(),
        _obs(clear_prop=0.1, clear_conf=0.6, muddy_prop=0.5, muddy_conf=0.7, overlap_mc=True),
        100.0,
    ).yellow_reason == "muddy_vs_clear_overlap"
    assert evaluate_alert(
        AlertState(),
        _obs(clear_prop=0.1, clear_conf=0.7, muddy_prop=0.5, muddy_conf=0.7, overlap_mc=True),
        100.0,
    ).alert == "green"
    assert evaluate_alert(
        AlertState(),
        _obs(clear_prop=0.2, clear_conf=0.9, muddy_prop=0.3, muddy_conf=0.5, overlap_mc=False),
        100.0,
    ).yellow_reason == "muddy_dominant"
    assert evaluate_alert(
        AlertState(),
        _obs(clear_prop=0.3, clear_conf=0.5, muddy_prop=0.3, muddy_conf=0.9, overlap_mc=False),
        100.0,
    ).alert == "green"

    # Debris from green -> yellow first, then yellow -> red with debris_flow reason.
    y = evaluate_alert(AlertState(), _obs(debris_conf=0.8), now=200.0)
    assert y.alert == "yellow"
    assert y.yellow_reason == "muddy_dominant"
    r_debris = evaluate_alert(y.state, _obs(debris_conf=0.8, rock_moved=True), now=201.0)
    assert r_debris.alert == "red"
    assert r_debris.red_reason == "debris_flow"
    assert r_debris.state.expire_ts == 201.0 + HOLD_RED_SEC
    assert r_debris.state.red_since_ts == 201.0

    # Rock move from yellow -> red with large_rock_move reason; updates last_muddy_seen_ts when muddy present.
    y_muddy = AlertState(level="yellow", yellow_since_ts=200.0, last_muddy_seen_ts=0.0)
    r_rock = evaluate_alert(y_muddy, _obs(muddy_conf=0.8, rock_moved=True), now=205.0)
    assert r_rock.alert == "red"
    assert r_rock.red_reason == "large_rock_move"
    assert r_rock.state.last_muddy_seen_ts == 205.0

    # Red hold: preserves redReason and backfills red_since_ts when 0.0.
    exp = 1000.0 + HOLD_RED_SEC
    held_no_since = evaluate_alert(
        AlertState(level="red", expire_ts=exp, red_since_ts=0.0, red_reason="large_rock_move"),
        _obs(clear_conf=0.9),
        now=1050.0,
    )
    assert held_no_since.alert == "red"
    assert held_no_since.red_reason == "large_rock_move"
    assert held_no_since.state.red_since_ts == 1000.0
    assert held_no_since.state.expire_ts == exp

    held_with_since = evaluate_alert(
        AlertState(level="red", expire_ts=exp, red_since_ts=1001.0, red_reason="debris_flow"),
        _obs(clear_conf=0.9),
        now=exp - 0.01,
    )
    assert held_with_since.state.red_since_ts == 1001.0

    # Red expiry at now == exp clears red_since_ts and red_reason.
    expired_green = evaluate_alert(
        AlertState(level="red", expire_ts=exp, red_since_ts=1000.0, red_reason="debris_flow"),
        _obs(clear_conf=0.9),
        now=exp,
    )
    assert expired_green.alert == "green"
    assert expired_green.state.expire_ts == 0.0
    assert expired_green.state.red_since_ts == 0.0
    assert expired_green.state.red_reason == ""

    expired_yellow = evaluate_alert(
        AlertState(level="red", expire_ts=exp, red_since_ts=1000.0, red_reason="debris_flow"),
        _obs(debris_conf=0.9),
        now=exp,
    )
    assert expired_yellow.alert == "yellow"
    assert expired_yellow.state.yellow_since_ts == exp
    assert expired_yellow.state.red_since_ts == 0.0
    assert expired_yellow.state.red_reason == ""

    # Yellow exit hysteresis: MIN_YELLOW_SEC holds yellow when < 8s, releases at == 8s.
    y_state = AlertState(level="yellow", yellow_since_ts=500.0, last_muddy_seen_ts=501.0)
    assert evaluate_alert(y_state, _obs(), now=500.0 + MIN_YELLOW_SEC - 0.01).alert == "yellow"
    assert evaluate_alert(y_state, _obs(), now=500.0 + MIN_YELLOW_SEC).alert == "green"
    # Yellow with clear water only (no muddy) respects MIN_YELLOW_SEC.
    assert evaluate_alert(y_state, _obs(clear_conf=0.9), now=500.0 + MIN_YELLOW_SEC - 0.01).alert == "yellow"
    assert evaluate_alert(y_state, _obs(clear_conf=0.9), now=500.0 + MIN_YELLOW_SEC).alert == "green"
    # Yellow with debris_flow and elapsed > YELLOW_CLEAR_SEC triggers YELLOW_CLEAR_SEC branch
    # before go_red overrides it to red.
    r_after_clear = evaluate_alert(y_state, _obs(debris_conf=0.9), now=501.0 + YELLOW_CLEAR_SEC + 1.0)
    assert r_after_clear.alert == "red"
    assert r_after_clear.red_reason == "debris_flow"
    # Yellow with muddy keeps yellow and updates last_muddy_seen_ts.
    y_stay = evaluate_alert(y_state, _obs(muddy_conf=0.8), now=510.0)
    assert y_stay.alert == "yellow"
    assert y_stay.state.last_muddy_seen_ts == 510.0
