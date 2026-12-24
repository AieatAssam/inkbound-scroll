"""Inkbound Scroll — FastAPI server: static frontend + websocket rooms + story engine."""

import asyncio
import base64
import json
import os
import random
import re
import secrets
import string
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from contextlib import asynccontextmanager  # noqa: E402

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field, field_validator  # noqa: E402

from . import db, story  # noqa: E402
from .turns import is_current_entry  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init()
    yield
    await db.close()


app = FastAPI(title="Inkbound Scroll", lifespan=lifespan)

PUBLIC = Path(__file__).resolve().parent.parent / "public"

LENGTHS = {"quick": 4, "classic": 6, "epic": 9}

# how long a room with nobody in it is kept, so players can come back to it
ROOM_GRACE_SECONDS = max(0.0, float(os.environ.get("ROOM_GRACE_SECONDS") or 900))
MAX_EMPTY_ROOMS = 100
# close code for a connection whose seat was reclaimed by a newer one
SEAT_REPLACED = 4001

# the canvas is 880x440, so even incompressible RGBA fits in this many characters
MAX_DRAWING_CHARS = 2_100_000
DRAWING_RE = re.compile(r"data:image/png;base64,([A-Za-z0-9+/]+={0,2})")


def is_drawing(value) -> bool:
    """True only for a base64 PNG data URL of a sensible size."""
    if not isinstance(value, str) or len(value) > MAX_DRAWING_CHARS:
        return False
    m = DRAWING_RE.fullmatch(value)
    if not m:
        return False
    try:
        return base64.b64decode(m[1], validate=True).startswith(b"\x89PNG\r\n\x1a\n")
    except ValueError:
        return False


class Room:
    def __init__(self, code: str, config: dict):
        self.code = code
        self.config = config
        self.total_turns = LENGTHS.get(config.get("length"), 6)
        self.sockets: dict[WebSocket, str] = {}  # socket -> its secret seat token
        self.story_state: dict | None = None
        self.turn = 0
        self.busy = False
        self.history: list[dict] = []
        self.title: str | None = None
        self.ended = False
        self.last_request: dict | None = None
        self.request_kinds: list[str] = []
        self.start_failed = False
        self.tasks: set[asyncio.Task] = set()
        self.expiry: asyncio.TimerHandle | None = None
        self.emptied_at = 0.0

    async def broadcast(self, msg: dict, exclude: WebSocket | None = None):
        # iterate a copy: players come and go while we await each send
        for ws in list(self.sockets):
            if ws is exclude:
                continue
            try:
                await ws.send_text(json.dumps(msg))
            except Exception:
                pass  # its own receive loop notices the drop and detaches it

    def spawn(self, coro):
        """Run work that belongs to the room, not to whoever asked for it."""
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)


rooms: dict[str, Room] = {}


# ── room lifetime ──
# Everything here is synchronous, so a rejoin and an expiry can never interleave.
def attach(room: Room, ws: WebSocket, seat: str):
    if room.expiry:
        room.expiry.cancel()
        room.expiry = None
    room.sockets[ws] = seat


def detach(room: Room, ws: WebSocket) -> bool:
    if room.sockets.pop(ws, None) is None:
        return False
    if not room.sockets:
        keep_for_return(room)
    return True


def keep_for_return(room: Room):
    """Start (or restart) the grace period of a room nobody is in."""
    if room.sockets or rooms.get(room.code) is not room:
        return
    loop = asyncio.get_running_loop()
    if room.expiry:
        room.expiry.cancel()
    room.emptied_at = loop.time()
    room.expiry = loop.call_later(ROOM_GRACE_SECONDS, expire, room)
    empty = [r for r in rooms.values() if not r.sockets]
    if len(empty) > MAX_EMPTY_ROOMS:
        # give up the room with the least to lose: idle, unwritten, longest empty
        drop(min(empty, key=lambda r: (r.busy, r.story_state is not None, r.emptied_at)))


def expire(room: Room):
    # a busy room gets a fresh grace period when its work finishes
    if not room.sockets and not room.busy:
        drop(room)


def drop(room: Room):
    if rooms.get(room.code) is room:
        del rooms[room.code]
    if room.expiry:
        room.expiry.cancel()
    for task in room.tasks:
        task.cancel()


def new_code() -> str:
    while True:
        code = "".join(random.choices(string.ascii_uppercase, k=4))
        if code not in rooms:
            return code


def clean_config(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "length": raw.get("length") if raw.get("length") in (*LENGTHS,) else "classic",
        "tone": raw.get("tone") if raw.get("tone") in (*story.TONES, "random") else "random",
        "voice": raw.get("voice") if raw.get("voice") in ("prose", "verse") else "prose",
        "idea": str(raw.get("idea") or "")[:300],
    }


async def send(ws: WebSocket, msg: dict):
    await ws.send_text(json.dumps(msg))


def full_story_text(room: "Room") -> str:
    """The whole scroll as the players have read it, contributions included."""
    parts = []
    for entry in room.history:
        if entry.get("kind") == "draw":
            parts.append(f"[The players drew: {entry.get('recognition', 'something')}]")
        elif entry.get("kind") == "write":
            parts.append(f"[The players wrote: \"{entry.get('text', '')}\"]")
        parts.extend(entry.get("paragraphs", []))
    return "\n\n".join(parts)


async def finish_scene(room: "Room", index: int, description: str, mood: str):
    """Paint the key-moment panorama in the background and push it when done."""
    try:
        svg = await story.generate_scene_svg(description, mood)
    except Exception:
        svg = ""
    if 0 <= index < len(room.history):
        room.history[index]["scene_svg"] = svg
    if not is_current_entry(room, index):
        return
    await room.broadcast({"type": "scene_svg", "index": index, "svg": svg})


async def finish_svg(room: "Room", index: int, svg_task: "asyncio.Task[str]"):
    """Await the art task (already running since submit) and push the result."""
    try:
        svg = await svg_task
    except Exception:
        svg = ""
    if not svg:
        # tell clients to stop holding the narration for this drawing
        if is_current_entry(room, index):
            await room.broadcast({"type": "morph_svg", "index": index, "svg": ""})
        return
    if 0 <= index < len(room.history):
        room.history[index]["svg"] = svg
    if not is_current_entry(room, index):
        return
    await room.broadcast({"type": "morph_svg", "index": index, "svg": svg})


async def begin_story(room: "Room"):
    try:
        await room.broadcast({"type": "thinking", "what": "start"})
        result = await story.start_story(
            {**room.config, "length": room.total_turns})
        scene = (result.get("scene") or "").strip() or None
        mood = result["story_state"].get("mood", "")
        entry = {"paragraphs": result["paragraphs"]}
        if scene:
            entry["scene"] = scene
            entry["scene_svg"] = ""
        room.request_kinds.append(result["request"].get("kind", "draw"))
        room.last_request = result["request"]
        room.title = result["title"]
        room.turn = 1
        room.history.append(entry)
        index = len(room.history) - 1
        room.story_state = result["story_state"]
        # before the broadcast: someone returning during a slow send must see
        # an open turn, because they will not be sent this result
        room.busy = False
        await room.broadcast({
            "type": "story_started", "title": result["title"],
            "paragraphs": result["paragraphs"],
            "scene": scene,
            "request": result["request"],
        })
        if scene:
            room.spawn(finish_scene(room, index, scene, mood))
    except Exception as e:
        room.busy = False
        room.start_failed = room.story_state is None
        message = str(e) if isinstance(e, story.StoryError) else f"the ink spilled: {e}"
        await room.broadcast({"type": "error", "message": message,
                              "reason": "start_failed" if room.start_failed else None})
    finally:
        keep_for_return(room)


async def take_turn(room: "Room", kind: str, contribution: dict):
    try:
        await room.broadcast({"type": "thinking", "what": "turn"})
        # nudge a "write" turn if the last two requests were drawings
        want_write = (len(room.request_kinds) >= 2
                      and all(k == "draw" for k in room.request_kinds[-2:]))
        result = await story.resolve_turn(
            room.story_state, room.turn, room.total_turns, contribution,
            want_write=want_write,
            voice=room.config.get("voice", "prose"),
            full_story=full_story_text(room))
        entry = {"paragraphs": result["paragraphs"],
                 "recognition": result["recognition"],
                 "kind": kind}
        if kind == "draw":
            entry["drawing"] = contribution["image"]
            entry["svg"] = ""
        else:
            entry["text"] = contribution["text"].strip()[:300]
        scene = (result.get("scene") or "").strip() or None
        if scene:
            entry["scene"] = scene
            entry["scene_svg"] = ""
        mood = result["story_state"].get("mood", "")
        room.story_state = result["story_state"]
        room.last_request = result.get("request")
        if room.last_request:
            room.request_kinds.append(room.last_request.get("kind", "draw"))
        room.turn += 1
        room.ended = bool(result["is_ending"])
        room.history.append(entry)
        index = len(room.history) - 1
        room.busy = False  # before the broadcast, as in begin_story
        await room.broadcast({
            "type": "turn_result",
            "recognition": result["recognition"],
            "paragraphs": result["paragraphs"],
            "request": result.get("request"),
            "is_ending": room.ended,
            "entry": entry,
        })
        if kind == "draw":
            # art needs the story's recognition so chip and drawing agree;
            # the client holds narration until it arrives (8s failsafe)
            svg_task = asyncio.create_task(story.generate_svg(
                result["recognition"], contribution["image"]))
            room.spawn(finish_svg(room, index, svg_task))
        if scene:
            room.spawn(finish_scene(room, index, scene, mood))
    except Exception as e:
        room.busy = False
        message = str(e) if isinstance(e, story.StoryError) else f"the ink spilled: {e}"
        await room.broadcast({"type": "error", "message": message})
    finally:
        keep_for_return(room)


async def leave(room: "Room | None", ws: WebSocket):
    if room and detach(room, ws):
        await room.broadcast({"type": "players", "count": len(room.sockets)})


async def close_replaced(ws: WebSocket):
    try:
        await ws.close(SEAT_REPLACED)
    except Exception:
        pass  # already gone


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    room: Room | None = None
    try:
        while True:
            try:
                msg = json.loads(await ws.receive_text())
            except (ValueError, KeyError, TypeError, RecursionError):
                continue  # not usable JSON, or a binary frame
            if not isinstance(msg, dict):
                continue
            t = msg.get("type")
            if room and ws not in room.sockets:
                continue  # seat reclaimed by a newer connection; the close is on its way

            if t == "create_room":
                old, room = room, None
                await leave(old, ws)
                code = new_code()
                room = Room(code, clean_config(msg.get("config")))
                rooms[code] = room
                seat = secrets.token_urlsafe(16)
                attach(room, ws, seat)
                await send(ws, {"type": "room_joined", "code": code, "seat": seat,
                                "players": 1, "config": room.config})

            elif t == "join_room":
                code = str(msg.get("code") or "").strip().upper()
                target = rooms.get(code)
                if not target:
                    await send(ws, {"type": "error", "reason": "no_room",
                                    "message": f"No scroll room named {code[:8]}."})
                    continue
                # Only the secret token reclaims a seat; the room code alone is
                # a new player. This also replaces a half-dead old connection.
                seat = msg.get("seat")
                stale = next((s for s, held in target.sockets.items()
                              if held == seat and s is not ws), None)
                if stale is None:
                    seat = secrets.token_urlsafe(16)
                old, room = room, target
                attach(target, ws, seat)
                if stale is not None:
                    detach(target, stale)
                    target.spawn(close_replaced(stale))
                if old is not target:
                    await leave(old, ws)
                await send(ws, {"type": "room_joined", "code": code, "seat": seat,
                                "players": len(room.sockets), "config": room.config})
                await send(ws, {"type": "sync", "title": room.title,
                                "history": room.history, "turn": room.turn,
                                "ended": room.ended, "request": room.last_request,
                                "busy": room.busy, "start_failed": room.start_failed})
                await room.broadcast({"type": "players", "count": len(room.sockets)}, exclude=ws)

            elif t == "stroke" and room:
                stroke = msg.get("stroke")
                if isinstance(stroke, dict) and isinstance(stroke.get("points"), list):
                    await room.broadcast({"type": "stroke", "stroke": stroke}, exclude=ws)

            elif t == "clear_canvas" and room:
                await room.broadcast({"type": "clear_canvas"}, exclude=ws)

            elif t == "start_story" and room:
                if room.busy or room.story_state is not None:
                    continue
                room.busy = True
                room.start_failed = False
                room.spawn(begin_story(room))

            elif t == "submit_contribution" and room:
                if room.busy or room.story_state is None or room.ended:
                    continue
                contribution = msg.get("contribution")
                if not isinstance(contribution, dict):
                    continue
                kind = contribution.get("kind")
                if kind == "draw":
                    if not is_drawing(contribution.get("image")):
                        await send(ws, {"type": "error",
                                        "message": "That drawing could not be read. Try again."})
                        continue
                elif kind == "write":
                    text = contribution.get("text")
                    if not isinstance(text, str) or not text.strip():
                        continue
                else:
                    continue
                room.busy = True
                room.spawn(take_turn(room, kind, contribution))

    except WebSocketDisconnect:
        pass
    finally:
        # whatever ended this connection, never strand its room
        await leave(room, ws)


# ── scroll archive API (postgres mode only) ──
class ScrollEntry(BaseModel):
    """The parts of a chapter the client renders; anything else is not kept."""
    paragraphs: list[str] = []
    kind: str | None = None
    recognition: str | None = None
    text: str | None = None
    drawing: str | None = None
    svg: str | None = None
    scene: str | None = None
    scene_svg: str | None = None

    @field_validator("drawing")
    @classmethod
    def check_drawing(cls, value):
        if value is not None and not is_drawing(value):
            raise ValueError("drawing must be a PNG data URL")
        return value


class ScrollIn(BaseModel):
    title: str = ""
    history: list[ScrollEntry] = Field(max_length=50)


@app.get("/api/config")
async def get_config():
    return {"persistence": db.enabled()}


@app.post("/api/scrolls")
async def api_save_scroll(scroll: ScrollIn):
    if not db.enabled():
        raise HTTPException(404, "persistence is not enabled")
    title = (scroll.title or "Untitled Scroll").strip()[:200]
    if not scroll.history:
        raise HTTPException(422, "history must be a non-empty list")
    return await db.save_scroll(
        title, [entry.model_dump(exclude_unset=True) for entry in scroll.history])


@app.get("/api/scrolls")
async def api_list_scrolls():
    if not db.enabled():
        raise HTTPException(404, "persistence is not enabled")
    return await db.list_scrolls()


@app.delete("/api/scrolls/{scroll_id}")
async def api_delete_scroll(scroll_id: int):
    if not db.enabled():
        raise HTTPException(404, "persistence is not enabled")
    await db.delete_scroll(scroll_id)
    return {"ok": True}


@app.middleware("http")
async def no_cache_static(request, call_next):
    response = await call_next(request)
    # dev-friendly: browsers must revalidate js/css so fixes actually ship
    if request.url.path.endswith((".js", ".css", ".html")) or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/", StaticFiles(directory=str(PUBLIC), html=True), name="static")
