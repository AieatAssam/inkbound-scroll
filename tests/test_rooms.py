"""Room lifetime, seats, malformed messages and drawing checks.

Story calls and the database are stubbed: nothing here reaches the network.
"""

import asyncio
import base64
import os
import sys
import threading
import time
from pathlib import Path

os.environ["OPENROUTER_API_KEY"] = ""
os.environ["DATABASE_URL"] = ""
os.environ["ROOM_GRACE_SECONDS"] = "60"
sys.path.insert(0, str(Path(__file__).parents[1]))

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import db, main, story

PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"ink" * 9).decode()
XSS = 'data:image/png;base64,x" onerror="window.pwned=1'

fail_start = False
gate = threading.Event()  # closed = the story spirit is still thinking
gate.set()


async def think():
    while not gate.is_set():
        await asyncio.sleep(0.01)


async def start_story(config):
    await think()
    if fail_start:
        raise story.StoryError("no ink today")
    return {"title": "The Fox", "paragraphs": ["Once."], "story_state": {},
            "request": {"kind": "draw", "prompt": "Draw a fox"}}


async def resolve_turn(state, turn, total, contribution, **kw):
    await think()
    return {"recognition": "a fox", "paragraphs": ["Then."], "is_ending": False,
            "story_state": {}, "request": {"kind": "write", "prompt": "Name it"}}


async def generate_svg(*args):
    return ""


story.start_story = start_story
story.resolve_turn = resolve_turn
story.generate_svg = generate_svg


def until(check, what):
    deadline = time.time() + 5
    while not check():
        assert time.time() < deadline, f"timed out waiting: {what}"
        time.sleep(0.01)


def receive(ws, kind):
    while True:
        msg = ws.receive_json()
        if msg["type"] == kind:
            return msg


def create(ws, start=True):
    ws.send_json({"type": "create_room", "config": {}})
    joined = receive(ws, "room_joined")
    if start:
        ws.send_json({"type": "start_story"})
        receive(ws, "story_started")
    return joined


def join(ws, joined, seat=None):
    ws.send_json({"type": "join_room", "code": joined["code"], "seat": seat})
    first = ws.receive_json()
    return first, (receive(ws, "sync") if first["type"] == "room_joined" else None)


def test_solo_player_returns_to_their_story(client):
    with client.websocket_connect("/ws") as ws:
        room = create(ws)
    with client.websocket_connect("/ws") as ws:
        joined, sync = join(ws, room, room["seat"])
        assert joined["type"] == "room_joined" and joined["players"] == 1
        assert sync["title"] == "The Fox" and sync["history"][0]["paragraphs"] == ["Once."]
        assert main.rooms[room["code"]].expiry is None


def test_empty_room_expires(client):
    main.ROOM_GRACE_SECONDS = 0.05
    with client.websocket_connect("/ws") as ws:
        room = create(ws)
        time.sleep(0.15)
        assert room["code"] in main.rooms, "an occupied room never expires"
    until(lambda: room["code"] not in main.rooms, "expiry")
    with client.websocket_connect("/ws") as ws:
        assert join(ws, room)[0]["reason"] == "no_room"


def test_rejoin_cancels_expiry(client):
    main.ROOM_GRACE_SECONDS = 0.3
    with client.websocket_connect("/ws") as ws:
        room = create(ws)
    with client.websocket_connect("/ws") as ws:
        join(ws, room, room["seat"])
        time.sleep(0.5)
        assert room["code"] in main.rooms


def test_work_outlives_the_connection_and_the_grace_period(client):
    main.ROOM_GRACE_SECONDS = 0.2
    gate.clear()
    with client.websocket_connect("/ws") as ws:
        room = create(ws, start=False)
        ws.send_json({"type": "start_story"})
        receive(ws, "thinking")
    until(lambda: not main.rooms[room["code"]].sockets, "disconnect noticed mid-story")
    time.sleep(0.4)
    assert room["code"] in main.rooms, "a room is kept while its story is being written"
    with client.websocket_connect("/ws") as ws:
        assert join(ws, room, room["seat"])[1]["busy"] is True
        gate.set()
        assert receive(ws, "story_started")["title"] == "The Fox"
    until(lambda: room["code"] not in main.rooms, "expiry after the work finished")


def test_empty_rooms_are_capped(client):
    main.MAX_EMPTY_ROOMS = 2
    kept = []
    for start in (True, False, True):
        with client.websocket_connect("/ws") as ws:
            kept.append(create(ws, start=start)["code"])
        until(lambda: all(not r.sockets for r in main.rooms.values()), "disconnect")
    assert set(main.rooms) == {kept[0], kept[2]}, "the unwritten room goes first"


def test_seat_token_replaces_a_stale_connection(client):
    with client.websocket_connect("/ws") as stale:
        room = create(stale)
        with client.websocket_connect("/ws") as ws:
            joined, _ = join(ws, room, room["seat"])
            assert joined["players"] == 1 and joined["seat"] == room["seat"]
            try:
                receive(stale, "never")
            except WebSocketDisconnect as e:
                assert e.code == main.SEAT_REPLACED


def test_room_code_alone_never_takes_a_seat(client):
    with client.websocket_connect("/ws") as owner:
        room = create(owner)
        for guess in (None, "", "guess", 7, ["x"]):
            with client.websocket_connect("/ws") as ws:
                joined, _ = join(ws, room, guess)
                assert joined["players"] == 2 and joined["seat"] != room["seat"]
                assert receive(owner, "players") == {"type": "players", "count": 2}
            assert receive(owner, "players") == {"type": "players", "count": 1}


def test_failed_start_is_reported_and_can_be_retried(client):
    global fail_start
    fail_start = True
    with client.websocket_connect("/ws") as ws:
        room = create(ws, start=False)
        ws.send_json({"type": "start_story"})
        assert receive(ws, "error")["reason"] == "start_failed"
    with client.websocket_connect("/ws") as ws:
        assert join(ws, room, room["seat"])[1]["start_failed"] is True
        fail_start = False
        ws.send_json({"type": "start_story"})
        assert receive(ws, "story_started")["title"] == "The Fox"


def test_returning_during_a_slow_broadcast_finds_the_turn_open(client):
    held = threading.Event()

    async def slow_broadcast(self, msg, exclude=None):
        while msg["type"] == "turn_result" and not held.is_set():
            await asyncio.sleep(0.01)
        await broadcast(self, msg, exclude)

    main.Room.broadcast, broadcast = slow_broadcast, main.Room.broadcast
    try:
        with client.websocket_connect("/ws") as ws:
            room = create(ws)
            ws.send_json({"type": "submit_contribution",
                          "contribution": {"kind": "write", "text": "Kit"}})
            until(lambda: len(main.rooms[room["code"]].history) == 2, "the turn")
            with client.websocket_connect("/ws") as back:
                sync = join(back, room, room["seat"])[1]
                assert len(sync["history"]) == 2 and sync["busy"] is False
                held.set()
    finally:
        held.set()
        main.Room.broadcast = broadcast


def test_malformed_messages_are_ignored(client):
    with client.websocket_connect("/ws") as ws:
        room = create(ws)
        ws.send_text("{not json")
        ws.send_bytes(b"\x00\x01")
        ws.send_text("[" * 200_000)
        for bad in (None, 3, [], "x", {"type": []}, {"type": "stroke"},
                    {"type": "stroke", "stroke": 5},
                    {"type": "submit_contribution", "contribution": "x"},
                    {"type": "submit_contribution", "contribution": {"kind": "write", "text": 5}}):
            ws.send_json(bad)
        ws.send_json({"type": "join_room", "code": 7})
        assert receive(ws, "error")["reason"] == "no_room"
        assert main.rooms[room["code"]].sockets
        ws.send_json({"type": "create_room", "config": {"length": [], "tone": {}}})
        assert receive(ws, "room_joined")["config"]["length"] == "classic"
        ws.send_json({"type": "create_room", "config": "x"})
        last = receive(ws, "room_joined")["code"]
        assert [c for c, r in main.rooms.items() if r.sockets] == [last]
    until(lambda: not any(r.sockets for r in main.rooms.values()), "disconnect")
    assert all(r.expiry for r in main.rooms.values()), "every empty room is due to expire"


def test_unexpected_error_does_not_strand_the_room(client):
    def explode(image):
        raise RuntimeError("bug")

    main.is_drawing, original = explode, main.is_drawing
    try:
        with client.websocket_connect("/ws") as ws:
            room = create(ws)
            ws.send_json({"type": "submit_contribution", "contribution": {"kind": "draw"}})
            until(lambda: main.rooms[room["code"]].expiry, "the room is due to expire")
    except RuntimeError as e:
        assert str(e) == "bug"
    finally:
        main.is_drawing = original


def test_drawings_are_checked_on_the_socket(client):
    with client.websocket_connect("/ws") as ws:
        room = create(ws)
        ws.send_json({"type": "submit_contribution",
                      "contribution": {"kind": "draw", "image": XSS}})
        assert "could not be read" in receive(ws, "error")["message"]
        assert len(main.rooms[room["code"]].history) == 1
        ws.send_json({"type": "submit_contribution",
                      "contribution": {"kind": "draw", "image": PNG}})
        assert receive(ws, "turn_result")["entry"]["drawing"] == PNG


def test_is_drawing():
    assert main.is_drawing(PNG)
    for bad in (None, 5, "", "https://example.com/a.png", XSS, PNG + "\n", PNG + '"',
                PNG.replace("png", "svg+xml"), PNG.replace("data:", "DATA:"),
                "data:image/png;base64,aGVsbG8=", "data:image/png;base64,iVBOR",
                PNG + "A" * main.MAX_DRAWING_CHARS):
        assert not main.is_drawing(bad), str(bad)[:60]


def test_saved_scrolls_are_checked(client):
    saved = []

    async def save_scroll(title, history):
        saved.append(history)
        return {"id": 1, "savedAt": ""}

    db.enabled, enabled = lambda: True, db.enabled
    db.save_scroll, original = save_scroll, db.save_scroll
    try:
        def post(history):
            return client.post("/api/scrolls", json={"title": "t", "history": history}).status_code

        good = [{"paragraphs": ["Once."]},
                {"paragraphs": ["Then."], "kind": "draw", "drawing": PNG, "svg": "",
                 "recognition": None}]
        assert post(good) == 200 and saved == [good]
        assert post([{"paragraphs": ["a"], "extra": 1}]) == 200
        assert saved[-1] == [{"paragraphs": ["a"]}]
        for bad in ([], [None], ["x"], [{"drawing": XSS}], [{"drawing": 5}],
                    [{"paragraphs": "x"}], [{"text": {}}], [{}] * 51):
            assert post(bad) == 422, str(bad)[:60]
        assert len(saved) == 2
    finally:
        db.enabled, db.save_scroll = enabled, original


if __name__ == "__main__":
    failed = 0
    with TestClient(main.app) as client:
        for name, test in list(globals().items()):
            if not name.startswith("test_"):
                continue
            main.ROOM_GRACE_SECONDS, main.MAX_EMPTY_ROOMS = 60, 100
            main.rooms.clear()
            fail_start = False
            gate.set()
            try:
                test(client) if test.__code__.co_argcount else test()
                print("ok  ", name)
            except Exception as e:
                failed += 1
                print("FAIL", name, type(e).__name__, str(e)[:120])
    sys.exit(1 if failed else 0)
