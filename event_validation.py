"""Validate event and snapshot payloads received from the game server."""
from __future__ import annotations

import math
from typing import Any, cast

from .event_categories import KITCHEN_EVENTS, MIXING_EVENTS, ORDER_EVENTS


def valid_plate_supply(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    for key in ("revision", "clean_stack_count", "clean_plate_count"):
        if type(item.get(key)) is not int or item[key] < 0:
            return False
    if any(type(item.get(key)) is not bool for key in ("dirty_plates_pending", "orders_pending", "low")):
        return False
    return not item["low"] or (item["clean_stack_count"] > 0 and item["clean_plate_count"] == 0
                               and item["dirty_plates_pending"] and item["orders_pending"])


def valid_object(item: dict[str, Any], *, fire: bool = False, mixing: bool = False) -> bool:
    if not isinstance(item, dict) or type(item.get("object_id")) is not int:
        return False
    if type(item.get("cycle")) is not int or item["cycle"] < 0:
        return False
    if fire:
        return type(item.get("on_fire")) is bool
    if type(item.get("on_mixer" if mixing else "on_heat")) is not bool:
        return False
    if mixing and type(item.get("mixer_running")) is not bool:
        return False
    prefix = "mixing" if mixing else "cooking"
    state = item.get(f"{prefix}_state")
    if not isinstance(state, str) or state not in {"idle", "progressing", "completed", "overdoing", "ruined"}:
        return False
    for key in (f"{prefix}_progress", f"{prefix}_time", "progress_ratio"):
        value = item.get(key)
        if type(value) not in (int, float):
            return False
        number = cast(int | float, value)
        if not math.isfinite(number) or number < 0:
            return False
    return item[f"{prefix}_time"] > 0


def valid_event(payload: dict) -> bool:
    name = payload.get("event")
    if not isinstance(name, str) or name not in {"scene_ready", "round_started", "time_warning", "round_finished", *ORDER_EVENTS, *KITCHEN_EVENTS}:
        return False
    for key in ("event_id", "scene_name"):
        if not isinstance(payload.get(key), str) or not 0 < len(payload[key]) <= 256:
            return False
    if payload.get("round_id") is not None and not isinstance(payload["round_id"], str):
        return False
    if name != "scene_ready" and (not isinstance(payload.get("round_id"), str)
                                  or not 0 < len(payload["round_id"]) <= 128):
        return False
    for key in ("duration_seconds", "remaining_seconds", "elapsed_seconds"):
        value = payload.get(key)
        if value is None:
            continue
        if type(value) not in (int, float):
            return False
        number = cast(int | float, value)
        if not 0 <= number <= 1e9 or not math.isfinite(number):
            return False
    for key in ("score", "other_score", "recipe_count", "stars"):
        value = payload.get(key)
        if value is not None and type(value) is not int:
            return False
    if payload.get("recipe_count") is not None and payload["recipe_count"] < 0:
        return False
    if payload.get("stars") is not None and not 0 <= payload["stars"] <= 4:
        return False
    for key in ("in_round", "timer_suppressed"):
        if key in payload and type(payload[key]) is not bool:
            return False
    if name in ORDER_EVENTS:
        if payload.get("in_round") is not True or payload.get("phase") != "playing":
            return False
        if not isinstance(payload.get("team"), str) or payload["team"] not in {"one", "two"}:
            return False
        for key in ("successful_deliveries", "delivery_streak"):
            if type(payload.get(key)) is not int or payload[key] < 0:
                return False
        for key in ("order_id", "recipe_id", "tip", "team_score", "score_delta", "combo", "multiplier",
                    "total_expiry_deductions", "deducted_points", "previous_combo", "previous_multiplier"):
            if payload.get(key) is not None and type(payload[key]) is not int:
                return False
        if payload.get("was_combo") is not None and type(payload["was_combo"]) is not bool:
            return False
        if payload.get("combo_broken") is not None and type(payload["combo_broken"]) is not bool:
            return False
    if name in KITCHEN_EVENTS:
        if payload.get("in_round") is not True or payload.get("phase") != "playing":
            return False
        if name == "plate_stacks_empty":
            if not valid_plate_supply(payload) or payload["low"] is not True:
                return False
        elif not valid_kitchen_event(name, payload):
            return False
    timer = payload.get("timer_kind")
    if timer is not None and (not isinstance(timer, str) or timer not in {"countdown", "modifiable", "unlimited"}):
        return False
    if name == "time_warning":
        threshold = payload.get("threshold_seconds")
        if type(threshold) is not int or threshold not in (10, 30):
            return False
        remaining_value = payload.get("remaining_seconds")
        if remaining_value is None:
            return False
        threshold = cast(int, threshold)
        remaining = cast(int | float, remaining_value)
        if not 0 < remaining <= threshold:
            return False
        if threshold == 30 and remaining <= 10:
            return False
        return payload.get("in_round") is True
    elif payload.get("threshold_seconds") is not None:
        return False
    return True


def valid_kitchen_event(name: str, payload: dict) -> bool:
    mixing = name in MIXING_EVENTS
    if not valid_object(payload, fire=name == "fire_started", mixing=mixing):
        return False
    if name == "fire_started":
        return payload["on_fire"] is True
    state = payload["mixing_state" if mixing else "cooking_state"]
    if name in {"mixing_ruined", "food_burned"}:
        return state == "ruined"
    expected = {"completed", "overdoing"} if name in {"food_ready", "mixing_ready"} else {"overdoing"}
    return state in expected and payload["on_mixer" if mixing else "on_heat"] is True


def valid_state(state: dict, message_id: str) -> bool:
    return valid_event({**state, "event": "scene_ready", "event_id": message_id})
