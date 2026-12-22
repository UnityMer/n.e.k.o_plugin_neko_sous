import asyncio
import json
from pathlib import Path

import pytest
from plugin.plugins.neko_sous import client as client_module
from plugin.plugins.neko_sous import events as events_module
from plugin.plugins.neko_sous import kitchen, orders
from plugin.plugins.neko_sous.client import NekoSousClient
from plugin.plugins.neko_sous.events import GameEvents
from websockets.asyncio.server import serve


@pytest.fixture
def frames():
    path = Path(__file__).parent / "fixtures" / "protocol-v1.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def announcement_clock(monkeypatch):
    now = 100.0

    def elapsed():
        return now

    def set_time(seconds):
        nonlocal now
        now = 100.0 + seconds

    for module in (events_module, orders, kitchen):
        monkeypatch.setattr(module, "monotonic", elapsed)
    return set_time


@pytest.mark.asyncio
@pytest.mark.parametrize("capabilities", ["full", "previous", "basic", "legacy"])
async def test_client_negotiates_live_session_from_protocol_examples(monkeypatch, frames, capabilities):
    requests = []
    announced = asyncio.Queue()
    states = []
    heartbeat = asyncio.Event()

    async def running():
        return True

    async def announce(event):
        announced.put_nowait(event)

    async def handle(ws):
        hello = json.loads(await ws.recv())
        welcome = dict(frames["welcome"], reply_to=hello["id"])
        if capabilities == "previous":
            supported = [name for name in welcome["payload"]["capabilities"] if name != "kitchen_status_events"]
            welcome["payload"] = dict(welcome["payload"], capabilities=supported)
        elif capabilities != "full":
            supported = ["mode_switch", "game_events"] if capabilities == "basic" else ["mode_switch"]
            welcome["payload"] = dict(welcome["payload"], capabilities=supported)
        await ws.send(json.dumps(welcome))

        async for message in ws:
            request = json.loads(message)
            requests.append(request)
            if request["type"] == "ping":
                await ws.send(json.dumps(dict(frames["pong"], reply_to=request["id"])))
                heartbeat.set()
            elif request["type"] == "subscribe_events":
                keys = (("subscribed_all", "food_burned", "kitchen_status_state") if capabilities == "full" else
                        ("subscribed_all", "mixing_ruined", "game_state") if capabilities == "previous" else
                        ("subscribed_basic", "round_started"))
                acknowledgment, *pushes = keys
                await ws.send(json.dumps(dict(frames[acknowledgment], reply_to=request["id"])))
                for key in pushes:
                    await ws.send(json.dumps(frames[key]))

    async with serve(handle, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(client_module, "ADDRESS", f"ws://127.0.0.1:{port}/neko")
        client = NekoSousClient(probe=running, on_event=announce, on_state=states.append)
        try:
            await client.start()
            async with asyncio.timeout(4):
                await heartbeat.wait()
                while client.state != "connected":
                    await asyncio.sleep(0.01)

                subscriptions = [request for request in requests if request["type"] == "subscribe_events"]
                if capabilities == "legacy":
                    assert subscriptions == []
                    assert not client.events_supported and not client.events_subscribed
                    assert announced.empty() and not states
                elif capabilities == "basic":
                    assert len(subscriptions) == 1
                    assert subscriptions[0]["payload"] == {}
                    assert client.events_subscribed and not client.mixing_supported
                    assert await announced.get() == frames["round_started"]["payload"]
                else:
                    expected = dict(frames["subscribe_all"])
                    if capabilities == "full":
                        expected["payload"] = dict(expected["payload"], include_kitchen_status=True)
                    assert len(subscriptions) == 1
                    assert {**subscriptions[0], "id": expected["id"]} == expected
                    assert client.events_subscribed and client.mixing_supported
                    assert client.kitchen_status_supported == (capabilities == "full")
                    event = await announced.get()
                    alert = "food_burned" if capabilities == "full" else "mixing_ruined"
                    snapshot = "kitchen_status_state" if capabilities == "full" else "game_state"
                    assert event == dict(frames[alert]["payload"], kitchen_count=1)
                    assert frames[snapshot]["payload"] in states
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_mixing_ruined_replaces_pending_ready_announcement(monkeypatch, frames):
    monkeypatch.setattr(kitchen, "monotonic", lambda: 100.0)
    events = GameEvents()
    assert events.accept(frames["mixing_ready"]["payload"])
    assert events.kitchen_pending()
    assert events.accept(frames["mixing_ruined"]["payload"])
    events.update_state(frames["game_state"]["payload"])

    monkeypatch.setattr(kitchen, "monotonic", lambda: 101.0)
    event = await asyncio.wait_for(events.next(), 1)
    assert event == dict(frames["mixing_ruined"]["payload"], kitchen_count=1)
    assert not events.kitchen_pending()


def test_snapshot_discards_pending_ready_announcement_when_mixing_is_ruined(frames):
    events = GameEvents()
    assert events.accept(frames["mixing_ready"]["payload"])
    assert events.kitchen_pending()

    events.update_state(frames["game_state"]["payload"])

    assert not events.kitchen_pending()


def test_plate_alert_ignores_older_snapshot_and_clears_on_refill(frames, announcement_clock):
    events = GameEvents()
    alert = frames["plate_stacks_empty"]["payload"]
    ready = frames["kitchen_status_state"]["payload"]
    recovered = frames["kitchen_status_recovered"]["payload"]
    assert events.accept(alert)
    old_snapshot = dict(ready, plate_supply=dict(recovered["plate_supply"], revision=0))
    events.update_state(old_snapshot)
    assert events.kitchen_pending()

    events.update_state(recovered)
    assert not events.kitchen_pending()
    announcement_clock(1)
    assert events.take_ready() is None


def test_burned_food_supersedes_earlier_reminders_and_is_cleared_on_removal(frames, announcement_clock):
    events = GameEvents()
    burned = frames["food_burned"]["payload"]
    ready = dict(burned, event="food_ready", event_id="pot-ready", on_heat=True,
                 cooking_state="completed", cooking_progress=5.0, progress_ratio=1.0)
    warning = dict(ready, event="food_overcooking", event_id="pot-warning", cooking_state="overdoing",
                   cooking_progress=7.0, progress_ratio=1.4)
    assert events.accept(ready) and events.accept(warning) and events.accept(burned)
    state = frames["kitchen_status_state"]["payload"]
    events.update_state(dict(state, cooking=[warning]))
    assert events.kitchen_pending(), "An older progress snapshot cannot cancel confirmed burned food."
    announcement_clock(.5)
    assert events.take_ready() == dict(burned, kitchen_count=1)
    assert not events.kitchen_pending(), "The older ready and warning cues were superseded."

    assert events.accept(dict(burned, event_id="burned-again", cycle=2))
    events.update_state(frames["kitchen_status_recovered"]["payload"])
    assert not events.kitchen_pending()


@pytest.mark.parametrize("name", ["plate_stacks_empty", "food_burned"])
def test_kitchen_status_alerts_are_announced_when_current_and_expire_when_stale(frames, announcement_clock, name):
    events = GameEvents()
    event = frames[name]["payload"]
    assert events.accept(event)
    events.update_state(frames["kitchen_status_state"]["payload"])
    announcement_clock(1)
    assert events.take_ready() == dict(event, kitchen_count=1)

    assert events.accept(dict(event, event_id="stale-alert"))
    announcement_clock(6.1)
    assert events.take_ready() is None
    assert not events.kitchen_pending()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["finish", "restart"])
async def test_round_boundary_drops_old_messages(frames, boundary):
    events = GameEvents()
    started = frames["round_started"]["payload"]
    ready = frames["mixing_ready"]["payload"]
    assert events.accept(started)
    assert events.accept(ready)
    assert events.kitchen_pending()

    replacement = (frames["round_finished"]["payload"] if boundary == "finish" else
                   dict(started, event_id="next_round_started", round_id="round-2"))
    assert events.accept(replacement)
    assert not events.accept(dict(ready, event_id="late_mixing_ready"))
    assert await asyncio.wait_for(events.next(), 1) == replacement
    assert not events.queue
    assert not events.kitchen_pending()


@pytest.mark.parametrize("warning_first", [True, False], ids=["warning-first", "expiry-first"])
def test_two_order_timeouts_and_thirty_second_warning_share_one_cue(frames, announcement_clock, warning_first):
    events = GameEvents()
    playing = frames["round_started"]["payload"]
    expiry = dict(playing, event="order_expired", event_id="expired-1", team="one", successful_deliveries=0,
                  delivery_streak=0, remaining_seconds=30, order_id=7)
    warning = dict(playing, event="time_warning", event_id="warning-30", threshold_seconds=30, remaining_seconds=30)
    first, second = (warning, expiry) if warning_first else (expiry, warning)
    assert events.accept(first)
    assert events.take_ready() is None
    announcement_clock(0.2)
    assert events.accept(second)
    announcement_clock(1.5)
    assert events.accept(dict(expiry, event_id="expired-2", remaining_seconds=28.5))
    assert events.take_ready() is None

    announcement_clock(2.25)
    assert events.take_ready() == dict(warning, expired_count=2)
    events.note_submission()
    announcement_clock(7.3)
    assert events.take_ready() is None


def test_normal_cue_waits_five_seconds_but_urgent_cue_can_go_first(frames, announcement_clock):
    events = GameEvents()
    started = frames["round_started"]["payload"]
    assert events.accept(started)
    assert events.take_ready() == started
    events.note_submission()
    announcement_clock(1)
    delivery = dict(started, event="order_delivered", event_id="served-1", team="one", successful_deliveries=1,
                    delivery_streak=1, order_id=4)
    assert events.accept(delivery)
    assert events.take_ready() is None
    ruined = frames["mixing_ruined"]["payload"]
    assert events.accept(ruined)
    announcement_clock(1.5)
    assert events.take_ready() == dict(ruined, kitchen_count=1)
    events.note_submission()

    announcement_clock(6.49)
    assert events.take_ready() is None
    announcement_clock(6.5)
    assert events.take_ready() == dict(delivery, event="first_delivery")


@pytest.mark.asyncio
async def test_chatter_and_game_reminders_share_the_session_consumer(frames, announcement_clock):
    events = GameEvents()
    seen = asyncio.Queue()

    async def announce(event):
        seen.put_nowait(event)
        return True

    client = NekoSousClient(on_event=announce)
    client._events = events
    client.events_subscribed = True
    started = frames["round_started"]["payload"]
    assert events.accept(started)
    assert events.take_ready() == started
    chatter = dict(started, event="companion_chat", event_id="chatter-1")
    assert client.offer_chatter(chatter)
    ruined = frames["mixing_ruined"]["payload"]
    assert events.accept(ruined)
    announcement_clock(0.5)
    worker = asyncio.create_task(client._announce(events))
    try:
        assert await asyncio.wait_for(seen.get(), 1) == dict(ruined, kitchen_count=1)
        assert seen.empty()
        announcement_clock(5.5)
        assert await asyncio.wait_for(seen.get(), 1) == chatter
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
