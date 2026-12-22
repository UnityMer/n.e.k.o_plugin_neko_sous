"""Keep and schedule game announcements that are still relevant."""
from __future__ import annotations

import asyncio
from collections import deque
from time import monotonic

from .event_categories import KITCHEN_EVENTS, ORDER_EVENTS, URGENT_EVENTS
from .event_validation import valid_event
from .kitchen import KitchenFeedback
from .orders import OrderFeedback

ORDINARY_INTERVAL = 5.0
COUNTDOWN_LOOKAHEAD = 0.3


class GameEvents:
    def __init__(self) -> None:
        self.queue: deque[tuple[float, dict]] = deque(maxlen=16)
        self._changed = asyncio.Event()
        self._chatter: dict | None = None
        self._last_submission = float("-inf")
        self._seen: deque[str] = deque(maxlen=256)
        self._retired: deque[str] = deque(maxlen=64)
        self._scene = ""
        self._round = ""
        self._stages: set[tuple[str, int | None]] = set()
        self._finished = False
        self._orders = OrderFeedback()
        self._kitchen = KitchenFeedback()

    def configure(self, enabled: dict[str, bool]) -> None:
        self._orders.configure(enabled)
        self._kitchen.configure(enabled)
        self._chatter = None

    def kitchen_pending(self) -> bool:
        return self._kitchen.has_pending()

    def clear(self) -> None:
        self._orders.reset()
        self._kitchen.clear()
        self.queue.clear()
        self._chatter = None

    def update_state(self, state: dict) -> None:
        self._kitchen.update_state(state)
        if self._chatter is not None and (state.get("round_id") != self._chatter["round_id"]
                                          or state.get("timer_suppressed") is True):
            self._chatter = None
        if state.get("in_round") is True and state.get("phase") == "playing":
            return
        self._chatter = None
        self._orders.clear_pending()
        self.queue = deque((item for item in self.queue if item[1]["event"] == "round_finished"
                            and item[1].get("round_id") == state.get("round_id")), maxlen=self.queue.maxlen)

    def accept(self, payload: dict) -> bool:
        if not valid_event(payload) or payload["event_id"] in self._seen:
            return False
        self._seen.append(payload["event_id"])
        name = payload["event"]
        scene = payload["scene_name"]
        round_id = payload.get("round_id") or ""
        if round_id and round_id in self._retired:
            return False
        if scene != self._scene:
            self.clear()
            if self._round:
                self._retired.append(self._round)
            self._scene, self._round = scene, ""
            self._stages.clear()
            self._finished = False
        if round_id and round_id != self._round:
            self.clear()
            if self._round:
                self._retired.append(self._round)
            self._round = round_id
            self._stages.clear()
            self._finished = False
        stage = (name, payload.get("threshold_seconds"))
        if (name not in {*ORDER_EVENTS, *KITCHEN_EVENTS} and stage in self._stages) or (self._finished and name != "scene_ready"):
            return False
        self._changed.set()
        if name in ORDER_EVENTS:
            self._orders.add(payload)
            return True
        if name in KITCHEN_EVENTS:
            self._kitchen.add(payload)
            return True
        if stage == ("time_warning", 30) and ("time_warning", 10) in self._stages:
            return False
        self._stages.add(stage)
        if name == "time_warning":
            self._orders.clear_pending(keep_required=True)
        if name == "round_finished":
            self._finished = True
            self.clear()
        self.queue.append((monotonic(), dict(payload)))
        return True

    def _prune_queue(self, now: float) -> None:
        keep = deque(maxlen=self.queue.maxlen)
        for received, event in self.queue:
            lifetime = 5
            if event["event"] == "time_warning":
                if event["threshold_seconds"] == 30:
                    if ("time_warning", 10) in self._stages:
                        continue
                    # Give a timeout batch entering the lookahead its full two-second window.
                    lifetime = 3
                else:
                    lifetime = 2
            if now - received <= lifetime:
                keep.append((received, event))
        self.queue = keep

    def can_offer_chatter(self) -> bool:
        now = monotonic()
        self._prune_queue(now)
        return (self._chatter is None and now - self._last_submission >= ORDINARY_INTERVAL
                and not self.queue and not self._orders.has_pending(now) and not self._kitchen.has_pending())

    def offer_chatter(self, event: dict) -> bool:
        if not self.can_offer_chatter():
            return False
        self._chatter = event
        self._changed.set()
        return True

    def note_submission(self) -> None:
        self._last_submission = monotonic()

    def take_ready(self) -> dict | None:
        now = monotonic()
        self._prune_queue(now)

        urgent = self._kitchen.pop(urgent=True)
        if urgent is not None or self._kitchen.has_urgent():
            return urgent

        waiting_for_countdown = False
        for received, event in self.queue:
            if event["event"] not in URGENT_EVENTS:
                continue
            combined = None
            if event["event"] == "time_warning" and event["threshold_seconds"] == 30:
                if now - received < COUNTDOWN_LOOKAHEAD:
                    waiting_for_countdown = True
                    continue
                expiry, waiting = self._orders.expiry_for_warning(received, now, COUNTDOWN_LOOKAHEAD)
                if waiting:
                    waiting_for_countdown = True
                    continue
                if expiry is not None:
                    combined = dict(event, expired_count=expiry["expired_count"])
            self.queue.remove((received, event))
            return combined or event

        if waiting_for_countdown or now - self._last_submission < ORDINARY_INTERVAL:
            return None
        if self.queue:
            return self.queue.popleft()[1]
        feedback = self._orders.pop() or self._kitchen.pop(urgent=False)
        if feedback is not None:
            return feedback
        if self._orders.has_pending(now) or self._kitchen.has_pending():
            return None
        chatter, self._chatter = self._chatter, None
        return chatter

    async def next(self) -> dict:
        while True:
            event = self.take_ready()
            if event is not None:
                return event
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), .25)
            except TimeoutError:
                pass
