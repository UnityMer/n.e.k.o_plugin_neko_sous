"""Game event names and announcement settings categories."""

ORDER_EVENTS = {"order_delivered", "delivery_failed", "order_expired"}
MIXING_EVENTS = {"mixing_ready": "mixing_ready", "mixing_warning": "mixing_warning", "mixing_ruined": "mixing_ruined"}
KITCHEN_EVENTS = {"fire_started": "fire", "food_ready": "ready", "food_overcooking": "overcooking", **MIXING_EVENTS,
                  "plate_stacks_empty": "plates", "food_burned": "burned"}
URGENT_EVENTS = {"fire_started", "food_overcooking", "mixing_warning", "mixing_ruined", "food_burned",
                 "time_warning", "round_finished"}

CATEGORIES = ("delivery", "expiry", "failure", "combo", *KITCHEN_EVENTS.values())


def category(event: dict) -> str | None:
    name = event["event"]
    if name in KITCHEN_EVENTS:
        return KITCHEN_EVENTS[name]
    if name in {"first_delivery", "delivery_streak"}:
        return "delivery"
    if name == "combo_broken":
        return "combo"
    if name == "order_problem":
        return "expiry" if event.get("expired_count") else "failure"
    return None
