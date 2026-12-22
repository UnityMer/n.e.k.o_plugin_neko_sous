import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from plugin.plugins.neko_sous import client as module
from plugin.plugins.neko_sous.client import NekoSousClient
from websockets.asyncio.server import serve


async def running():
    return True


async def wait_until(predicate, timeout=5):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def welcome(ws, *, wrong_id=False, modes=False, playmate=False, profile=False, skills=False, auto_skill=False):
    hello = json.loads(await ws.recv())
    assert hello["type"] == "hello"
    assert hello["payload"]["client_name"] == "neko_sous"
    await ws.send(json.dumps({
        "version": 1, "type": "welcome", "id": "server-1",
        "reply_to": "wrong" if wrong_id else hello["id"],
        "payload": {"session_id": "session-1", "server_version": "0.1.0",
                    "heartbeat_interval_seconds": 1, "heartbeat_timeout_seconds": 3,
                    **({"capabilities": ["mode_switch", *(["playmate_control"] if playmate else []), *(["playmate_profile"] if profile else []), *(["playmate_skills"] if skills else []), *(["playmate_auto_skill"] if auto_skill else [])],
                        "mode": "companion"} if modes or playmate else {})},
    }))


async def pong(ws, ping):
    await ws.send(json.dumps({"version": 1, "type": "pong", "id": "pong-1",
                              "reply_to": ping["id"], "payload": {}}))


@asynccontextmanager
async def server(monkeypatch, handler):
    async with serve(handler, "127.0.0.1", 0) as instance:
        port = instance.sockets[0].getsockname()[1]
        monkeypatch.setattr(module, "ADDRESS", f"ws://127.0.0.1:{port}/neko")
        yield


@pytest.mark.asyncio
async def test_startup_and_missing_game_never_connect():
    async def stopped():
        return False
    client = NekoSousClient(probe=stopped)
    assert not client.desired and client._task is None
    state = await client.start()
    assert state["last_error"]["code"] == "game_not_running"
    assert state["game_state"] == "stopped"
    assert client._task is None and not client.desired


@pytest.mark.asyncio
async def test_process_detection_failure_is_not_reported_as_game_stopped():
    async def denied():
        raise PermissionError("denied")
    client = NekoSousClient(probe=denied)
    state = await client.start()
    assert state["game_state"] == "unknown"
    assert state["last_error"]["code"] == "game_check_failed"
    assert client._task is None


@pytest.mark.asyncio
async def test_heartbeat_and_manual_disconnect_stop_reconnection(monkeypatch):
    pings = []
    connections = []
    async def handler(ws):
        connections.append(ws)
        await welcome(ws)
        async for raw in ws:
            ping = json.loads(raw)
            pings.append(ping)
            await pong(ws, ping)
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await asyncio.gather(client.start(), client.start())
            await wait_until(lambda: len(pings) >= 2)
            assert client.state == "connected" and client.session_id == "session-1"
            assert len(connections) == 1
            await client.stop()
            await asyncio.sleep(1.1)
            assert len(connections) == 1
            assert client.state == "disconnected" and not client.desired and client._task is None
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_unexpected_disconnect_reconnects(monkeypatch):
    count = 0
    async def handler(ws):
        nonlocal count
        count += 1
        await welcome(ws)
        if count == 1:
            await ws.close()
            return
        async for raw in ws:
            await pong(ws, json.loads(raw))
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: count >= 2 and client.state == "connected")
            assert client.last_error is None
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_welcome_correlation_is_required(monkeypatch):
    async def handler(ws):
        await welcome(ws, wrong_id=True)
        await ws.wait_closed()
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.last_error is not None)
            assert client.last_error["code"] == "protocol_error"
            assert client.state == "reconnecting" and not client.session_id
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_server_error_is_preserved_for_ui(monkeypatch):
    async def handler(ws):
        await ws.send(json.dumps({"version": 1, "type": "error", "id": "busy", "reply_to": None,
                                  "payload": {"code": "server_busy", "message": "Another client"}}))
        await ws.wait_closed()
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.last_error is not None)
            assert client.last_error["code"] == "server_busy"
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_missing_pong_causes_reconnect(monkeypatch):
    async def handler(ws):
        await welcome(ws)
        await ws.wait_closed()
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.last_error is not None)
            assert client.last_error["code"] == "heartbeat_timeout"
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_game_exit_waits_without_connecting_and_recovers(monkeypatch):
    game = True
    connections = []
    async def probe():
        return game
    async def handler(ws):
        connections.append(ws)
        await welcome(ws)
        async for raw in ws:
            await pong(ws, json.loads(raw))
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=probe)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            game = False
            await connections[0].close()
            await wait_until(lambda: client.state == "waiting_game")
            assert len(connections) == 1
            game = True
            await wait_until(lambda: len(connections) == 2 and client.state == "connected")
        finally:
            await client.stop()


def test_error_deduplication():
    client = NekoSousClient()
    client.report_error("connection_lost", "closed")
    error_id = client.last_error["id"]
    client.report_error("connection_lost", "closed")
    assert client.last_error["id"] == error_id


def test_locales_cover_all_backend_errors_and_states():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    english = json.loads((root / "i18n/en.json").read_text(encoding="utf-8"))
    chinese = json.loads((root / "i18n/zh-CN.json").read_text(encoding="utf-8"))
    assert set(english) == set(chinese)
    assert all(english.values()) and all(chinese.values())
    for state in ("disconnected", "connecting", "connected", "reconnecting", "waiting_game"):
        assert f"connection.{state}" in english


@pytest.mark.asyncio
async def test_shutdown_from_new_event_loop_after_worker_was_cancelled():
    # Host shutdown hooks may run in a new asyncio.run after the command loop closes.
    client = NekoSousClient(probe=running)
    async def first_loop():
        await client.start()
    await asyncio.to_thread(asyncio.run, first_loop())
    assert client._task.done()
    await client.stop()
    assert not client.desired


async def confirm_mode(ws, request, mode=None):
    await ws.send(json.dumps({"version": 1, "type": "mode_changed", "id": "mode-response",
                              "reply_to": request["id"], "payload": {"mode": mode or request["payload"]["mode"]}}))


@pytest.mark.asyncio
async def test_mode_only_changes_after_confirmation_and_heartbeats_continue(monkeypatch):
    received = asyncio.Event()
    allow_confirmation = asyncio.Event()
    async def handler(ws):
        await welcome(ws, modes=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                received.set()
                await allow_confirmation.wait()
                await confirm_mode(ws, request)
            else:
                await pong(ws, request)
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            assert client.mode == "companion" and client.mode_supported
            pending = asyncio.create_task(client.set_mode("playmate"))
            await asyncio.wait_for(received.wait(), 3)
            assert client.mode == "companion" and client.pending_mode == "playmate"
            allow_confirmation.set()
            await pending
            assert client.mode == "playmate" and client.pending_mode is None
            await asyncio.sleep(1.1)
            assert client.state == "connected"
            await client.set_mode("companion")
            assert client.mode == "companion"
        finally:
            allow_confirmation.set()
            await client.stop()


@pytest.mark.asyncio
async def test_rejected_mode_keeps_confirmed_mode(monkeypatch):
    async def handler(ws):
        await welcome(ws, modes=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                await ws.send(json.dumps({"version": 1, "type": "error", "id": "rejected",
                                          "reply_to": request["id"], "payload": {"code": "invalid_mode", "message": "rejected"}}))
            else:
                await pong(ws, request)
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            assert client.mode == "companion" and client.state == "connected"
            assert client.last_error["code"] == "invalid_mode"
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_old_server_cannot_receive_mode_requests(monkeypatch):
    requests = []
    async def handler(ws):
        await welcome(ws)
        async for raw in ws:
            request = json.loads(raw)
            requests.append(request["type"])
            await pong(ws, request)
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            assert client.mode == "companion" and not client.mode_supported
            assert client.last_error["code"] == "mode_not_supported"
            assert "set_mode" not in requests
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_disconnect_and_reconnect_reset_mode_without_replaying_request(monkeypatch):
    connections = []
    mode_requests = []
    async def handler(ws):
        connections.append(ws)
        await welcome(ws, modes=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                mode_requests.append(request)
                await confirm_mode(ws, request)
            else:
                await pong(ws, request)
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            assert client.mode == "playmate"
            await connections[0].close()
            await wait_until(lambda: client.state == "reconnecting")
            assert client.mode == "companion" and not client.mode_supported
            await wait_until(lambda: len(connections) == 2 and client.state == "connected")
            assert client.mode == "companion" and len(mode_requests) == 1
            await client.set_mode("playmate")
            await client.stop()
            assert client.mode == "companion"
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_disconnect_cancels_pending_mode_and_rejects_offline_changes(monkeypatch):
    received = asyncio.Event()
    async def handler(ws):
        await welcome(ws, modes=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                received.set()
            else:
                await pong(ws, request)
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        await client.start()
        await wait_until(lambda: client.state == "connected")
        pending = asyncio.create_task(client.set_mode("playmate"))
        await asyncio.wait_for(received.wait(), 3)
        await client.stop()
        await asyncio.wait_for(pending, 2)
        assert client.mode == "companion" and client.pending_mode is None
        await client.set_mode("playmate")
        assert client.last_error["code"] == "not_connected"


@pytest.mark.asyncio
async def test_wrong_mode_confirmation_cannot_change_mode(monkeypatch):
    async def handler(ws):
        await welcome(ws, modes=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                await confirm_mode(ws, request, "companion")
            else:
                await pong(ws, request)
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            assert client.mode == "companion"
            assert client.last_error["code"] == "protocol_error"
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_mode_confirmation_timeout_resets_connection(monkeypatch):
    async def handler(ws):
        await welcome(ws, modes=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "ping":
                await pong(ws, request)
    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            assert client.mode == "companion" and client.pending_mode is None
            assert client.last_error["code"] == "mode_timeout"
            assert client.state == "reconnecting"
        finally:
            await client.stop()


def playmate_status(*, state="idle", round_id=None, ready=False, preparation=None):
    return {"state": state, "reason": None, "slot": 2, "round_id": round_id, "input_ready": ready,
            "preparation_ready": ready and not (preparation and preparation["state"] == "running"),
            "holding_item": False, "position": [1.0, 0.0, 2.0] if ready else None,
            "profile": {"name": "N.E.K.O.", "avatar": "playmate-avatar.png", "profile_url": "https://example.com/"},
            "preparation": preparation}


async def reply_playmate(ws, request, kind, payload=None):
    await ws.send(json.dumps({"version": 1, "type": kind, "id": "playmate-reply", "reply_to": request["id"],
                              "payload": payload or {}}))


@pytest.mark.asyncio
async def test_playmate_join_task_and_stop_observe_actual_game_status(monkeypatch):
    status = playmate_status()
    requests = []

    async def handler(ws):
        nonlocal status
        await welcome(ws, playmate=True)
        async for raw in ws:
            request = json.loads(raw)
            kind = request["type"]
            requests.append(request)
            if kind == "set_mode":
                await confirm_mode(ws, request)
            elif kind == "playmate_status":
                await reply_playmate(ws, request, kind, status)
            elif kind == "playmate_join":
                status = playmate_status(state="joined", round_id="r1", ready=True)
                await reply_playmate(ws, request, "playmate_join_requested")
            elif kind == "playmate_prepare":
                assert request["payload"] == {"round_id": "r1", "task": "auto_cook"}
                preparation = {"state": "running", "reason": None, "task": "auto_cook", "round_id": "r1",
                               "request_id": request["id"], "order_id": 7, "phase": "fetch_Rice", "assignment": "cooperate",
                               "partner_action": "receive_ingredient", "washed_plates": 1, "plate_scoops": 0}
                status = playmate_status(state="joined", round_id="r1", ready=True, preparation=preparation)
                await reply_playmate(ws, request, "playmate_prepare_requested", {"request_id": request["id"]})
            elif kind == "playmate_input":
                assert request["payload"] == {"round_id": "r1", "move_x": 0, "move_y": 0, "duration_ms": 100}
                status = playmate_status(state="joined", round_id="r1", ready=True,
                                         preparation=dict(status["preparation"], state="cancelled", reason="manual_input"))
                await reply_playmate(ws, request, "playmate_input_accepted")
            elif kind == "playmate_leave":
                status = playmate_status()
                await reply_playmate(ws, request, "playmate_leave_requested")
            else:
                await pong(ws, request)

    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            assert client.snapshot()["playmate_supported"] is True
            assert not any(req["type"].startswith("playmate_") for req in requests)
            await client.set_mode("playmate")
            await client.playmate_action("join")
            assert client.playmate_status["state"] == "joined"
            await client.playmate_action("auto_cook")
            assert client.playmate_status["preparation"]["state"] == "running"
            assert client.playmate_status["preparation"]["partner_action"] == "receive_ingredient"
            await client.playmate_action("stop")
            assert client.playmate_status["preparation"]["state"] == "cancelled"
            await client.playmate_action("leave")
            assert client.playmate_status["state"] == "idle"
            await client.set_mode("companion")
            assert client.playmate_status is None
            assert client.last_error is None
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_playmate_task_waits_for_game_focus_and_never_replays_after_round_change(monkeypatch):
    status = playmate_status(state="joined", round_id="r1")
    starts = []

    async def handler(ws):
        nonlocal status
        await welcome(ws, playmate=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                await confirm_mode(ws, request)
            elif request["type"] == "playmate_status":
                await reply_playmate(ws, request, "playmate_status", status)
            elif request["type"] == "playmate_prepare":
                starts.append(request["payload"])
                task = {"state": "running", "task": "fulfill_order", "round_id": "r1", "request_id": request["id"]}
                status = playmate_status(state="joined", round_id="r1", ready=True, preparation=task)
                await reply_playmate(ws, request, "playmate_prepare_requested", {"request_id": request["id"]})
            else:
                await pong(ws, request)

    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            action = asyncio.create_task(client.playmate_action("fulfill_order"))
            await wait_until(lambda: client.playmate_pending == "fulfill_order")
            await asyncio.sleep(.3)
            assert starts == []
            status = playmate_status(state="joined", round_id="r1", ready=True)
            await asyncio.wait_for(action, 3)
            assert starts == [{"round_id": "r1", "task": "fulfill_order"}]

            status = playmate_status(state="joined", round_id="r2")
            later = asyncio.create_task(client.playmate_action("fulfill_order"))
            await wait_until(lambda: client.playmate_status["round_id"] == "r2")
            status = playmate_status(state="joined", round_id="r3", ready=True)
            await asyncio.wait_for(later, 3)
            assert len(starts) == 1
            assert client.last_error["code"] == "playmate_round_changed"
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_playmate_skills_switch_in_same_round(monkeypatch):
    status = playmate_status(state="joined", round_id="r1", ready=True)
    status["skill_ready"] = True
    requests = []

    async def handler(ws):
        nonlocal status
        await welcome(ws, playmate=True, skills=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                await confirm_mode(ws, request)
            elif request["type"] == "playmate_status":
                await reply_playmate(ws, request, "playmate_status", status)
            elif request["type"] == "playmate_prepare":
                requests.append(request["payload"])
                task = {"state": "running", "task": request["payload"]["task"], "round_id": "r1", "request_id": request["id"]}
                status = playmate_status(state="joined", round_id="r1", ready=True, preparation=task)
                status["skill_ready"] = True
                await reply_playmate(ws, request, "playmate_prepare_requested", {"request_id": request["id"]})
            else:
                await pong(ws, request)

    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            assert client.snapshot()["playmate_skills_supported"] is True
            await client.set_mode("playmate")
            for skill in ("prepare_ingredients", "serve_orders", "fill_in", "auto_cook"):
                await client.playmate_action(skill)
                assert client.last_error is None
                assert client.playmate_status["preparation"]["task"] == skill
                assert client.playmate_status["preparation"]["state"] == "running"
            assert [request["task"] for request in requests] == ["prepare_ingredients", "serve_orders", "fill_in", "auto_cook"]
            assert all(request["round_id"] == "r1" for request in requests)
            await client.playmate_action("auto_cook")
            assert client.last_error["code"] == "playmate_busy"
            assert len(requests) == 4
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_auto_skill_can_be_selected_and_disabled_outside_round(monkeypatch):
    status = dict(playmate_status(), selected_skill=None, skill_request_id=None)
    selected = []

    async def handler(ws):
        nonlocal status
        await welcome(ws, playmate=True, skills=True, auto_skill=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                await confirm_mode(ws, request)
            elif request["type"] == "playmate_status":
                await reply_playmate(ws, request, "playmate_status", status)
            elif request["type"] == "playmate_select_skill":
                skill = request["payload"]["skill"]
                selected.append(skill)
                status = dict(status, selected_skill=None if skill == "off" else skill, skill_request_id=request["id"])
                await reply_playmate(ws, request, "playmate_skill_requested", {"request_id": request["id"]})
            elif request["type"] == "playmate_join":
                status = dict(status, state="joined")
                await reply_playmate(ws, request, "playmate_join_requested")
            else:
                assert request["type"] not in ("playmate_prepare", "playmate_input")
                await pong(ws, request)

    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            assert client.snapshot()["playmate_auto_skill_supported"] is True
            await client.set_mode("playmate")
            await client.playmate_action("prepare_ingredients")
            assert client.playmate_status["selected_skill"] == "prepare_ingredients"
            assert client.playmate_status["state"] == "idle"
            assert client.playmate_status["round_id"] is None
            await client.playmate_action("join")
            assert client.playmate_status["selected_skill"] == "prepare_ingredients"
            await client.playmate_action("serve_orders")
            current = {"state": "running", "task": "serve_orders", "round_id": "r1", "request_id": "automatic-r1"}
            status = dict(status, round_id="r1", input_ready=True, preparation=current)
            await wait_until(lambda: client.playmate_status.get("preparation") == current)
            status = dict(status, round_id=None, input_ready=False, preparation=None)
            await wait_until(lambda: client.playmate_status.get("round_id") is None)
            assert client.playmate_status["selected_skill"] == "serve_orders"
            await client.playmate_action("stop")
            assert client.playmate_status["selected_skill"] is None
            assert client.last_error is None
            assert selected == ["prepare_ingredients", "serve_orders", "off"]
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_legacy_game_never_receives_playmate_requests(monkeypatch):
    requests = []

    async def handler(ws):
        await welcome(ws, modes=True)
        async for raw in ws:
            request = json.loads(raw)
            requests.append(request["type"])
            if request["type"] == "set_mode":
                await confirm_mode(ws, request)
            else:
                await pong(ws, request)

    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            await client.playmate_action("join")
            assert client.last_error["code"] == "playmate_unavailable"
            assert not any(kind.startswith("playmate_") for kind in requests)
        finally:
            await client.stop()


@pytest.mark.asyncio
async def test_focus_wait_is_cancelled_on_disconnect_without_automatic_task_replay(monkeypatch):
    connections = []
    requested_tasks = []

    async def handler(ws):
        connections.append(ws)
        await welcome(ws, playmate=True)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                await confirm_mode(ws, request)
            elif request["type"] == "playmate_status":
                await reply_playmate(ws, request, "playmate_status", playmate_status(state="joined", round_id="r1"))
            elif request["type"] == "playmate_prepare":
                requested_tasks.append(request)
            else:
                await pong(ws, request)

    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            action = asyncio.create_task(client.playmate_action("auto_cook"))
            await wait_until(lambda: client.playmate_pending == "auto_cook" and client.playmate_status is not None)
            await connections[0].close()
            await asyncio.wait_for(action, 3)
            await wait_until(lambda: len(connections) == 2 and client.state == "connected")
            assert client.mode == "companion" and client.playmate_status is None and client.playmate_pending is None
            assert requested_tasks == []
        finally:
            await client.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("supports_profile", [True, False])
async def test_join_sends_saved_profile_only_when_supported(monkeypatch, supports_profile):
    profile = {"name": "副厨测试", "avatar": "", "profile_url": "https://example.com/neko"}
    status = playmate_status()
    joins = []

    async def handler(ws):
        nonlocal status
        await welcome(ws, playmate=True, profile=supports_profile)
        async for raw in ws:
            request = json.loads(raw)
            if request["type"] == "set_mode":
                await confirm_mode(ws, request)
            elif request["type"] == "playmate_status":
                await reply_playmate(ws, request, "playmate_status", status)
            elif request["type"] == "playmate_join":
                joins.append(request["payload"])
                status = playmate_status(state="joined")
                if supports_profile:
                    status["profile"] = profile
                await reply_playmate(ws, request, "playmate_join_requested")
            else:
                await pong(ws, request)

    async with server(monkeypatch, handler):
        client = NekoSousClient(probe=running)
        client.playmate_profile = profile
        try:
            await client.start()
            await wait_until(lambda: client.state == "connected")
            await client.set_mode("playmate")
            await client.playmate_action("join")
            assert joins == ([{"profile": profile}] if supports_profile else [{}])
            assert client.playmate_status["state"] == "joined"
            assert client.playmate_profile_supported is supports_profile
            assert client.playmate_profile == profile
        finally:
            await client.stop()
