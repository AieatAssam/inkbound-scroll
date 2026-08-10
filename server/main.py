"""Inkbound Scroll — FastAPI server: static frontend + websocket rooms + story engine."""

import asyncio
import json
import random
import string
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from contextlib import asynccontextmanager  # noqa: E402

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel  # noqa: E402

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


class Room:
    def __init__(self, code: str, config: dict):
        self.code = code
        self.config = config
        self.total_turns = LENGTHS.get(config.get("length"), 6)
        self.sockets: list[WebSocket] = []
        self.story_state: dict | None = None
        self.turn = 0
        self.busy = False
        self.history: list[dict] = []
        self.title: str | None = None
        self.ended = False
        self.last_request: dict | None = None
        self.request_kinds: list[str] = []

    async def broadcast(self, msg: dict, exclude: WebSocket | None = None):
        dead = []
        for ws in self.sockets:
            if ws is exclude:
                continue
            try:
                await ws.send_text(json.dumps(msg))
            except Exception:
                dead.append(ws)
        for ws in dead:
            if ws in self.sockets:
                self.sockets.remove(ws)


rooms: dict[str, Room] = {}


def new_code() -> str:
    while True:
        code = "".join(random.choices(string.ascii_uppercase, k=4))
        if code not in rooms:
            return code


def clean_config(raw: dict) -> dict:
    return {
        "length": raw.get("length") if raw.get("length") in LENGTHS else "classic",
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


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    room: Room | None = None
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            t = msg.get("type")

            if t == "create_room":
                code = new_code()
                room = Room(code, clean_config(msg.get("config") or {}))
                rooms[code] = room
                room.sockets.append(ws)
                await send(ws, {"type": "room_joined", "code": code, "players": 1,
                                "config": room.config})

            elif t == "join_room":
                code = (msg.get("code") or "").strip().upper()
                target = rooms.get(code)
                if not target:
                    await send(ws, {"type": "error", "message": f"No scroll room named {code}."})
                    continue
                if room and ws in room.sockets:
                    room.sockets.remove(ws)
                room = target
                room.sockets.append(ws)
                await send(ws, {"type": "room_joined", "code": code,
                                "players": len(room.sockets), "config": room.config})
                await send(ws, {"type": "sync", "title": room.title,
                                "history": room.history, "turn": room.turn,
                                "ended": room.ended, "request": room.last_request})
                await room.broadcast({"type": "players", "count": len(room.sockets)}, exclude=ws)

            elif t == "stroke" and room:
                await room.broadcast({"type": "stroke", "stroke": msg["stroke"]}, exclude=ws)

            elif t == "clear_canvas" and room:
                await room.broadcast({"type": "clear_canvas"}, exclude=ws)

            elif t == "start_story" and room:
                if room.busy or room.story_state is not None:
                    continue
                room.busy = True
                await room.broadcast({"type": "thinking", "what": "start"})
                try:
                    result = await story.start_story(
                        {**room.config, "length": room.total_turns})
                    room.story_state = result["story_state"]
                    room.last_request = result["request"]
                    room.request_kinds.append(result["request"].get("kind", "draw"))
                    room.title = result["title"]
                    room.turn = 1
                    scene = (result.get("scene") or "").strip() or None
                    entry = {"paragraphs": result["paragraphs"]}
                    if scene:
                        entry["scene"] = scene
                        entry["scene_svg"] = ""
                    room.history.append(entry)
                    await room.broadcast({
                        "type": "story_started", "title": result["title"],
                        "paragraphs": result["paragraphs"],
                        "scene": scene,
                        "request": result["request"],
                    })
                    if scene:
                        asyncio.create_task(finish_scene(
                            room, len(room.history) - 1, scene,
                            result["story_state"].get("mood", "")))
                except story.StoryError as e:
                    await room.broadcast({"type": "error", "message": str(e)})
                except Exception as e:  # never let a turn kill the socket loop
                    await room.broadcast({"type": "error", "message": f"the ink spilled: {e}"})
                finally:
                    room.busy = False

            elif t == "submit_contribution" and room:
                if room.busy or room.story_state is None or room.ended:
                    continue
                contribution = msg.get("contribution") or {}
                kind = contribution.get("kind")
                if kind not in ("draw", "write"):
                    continue
                if kind == "draw" and not str(contribution.get("image", "")).startswith("data:image/png"):
                    continue
                if kind == "write" and not str(contribution.get("text", "")).strip():
                    continue
                room.busy = True
                await room.broadcast({"type": "thinking", "what": "turn"})
                svg_task = None
                try:
                    # nudge a "write" turn if the last two requests were drawings
                    want_write = (len(room.request_kinds) >= 2
                                  and all(k == "draw" for k in room.request_kinds[-2:]))
                    result = await story.resolve_turn(
                        room.story_state, room.turn, room.total_turns, contribution,
                        want_write=want_write,
                        voice=room.config.get("voice", "prose"),
                        full_story=full_story_text(room))
                    room.story_state = result["story_state"]
                    room.last_request = result.get("request")
                    if room.last_request:
                        room.request_kinds.append(room.last_request.get("kind", "draw"))
                    room.turn += 1
                    room.ended = bool(result["is_ending"])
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
                    room.history.append(entry)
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
                        asyncio.create_task(finish_svg(
                            room, len(room.history) - 1, svg_task))
                    if scene:
                        asyncio.create_task(finish_scene(
                            room, len(room.history) - 1, scene,
                            result["story_state"].get("mood", "")))
                except story.StoryError as e:
                    if svg_task is not None:
                        svg_task.cancel()
                    await room.broadcast({"type": "error", "message": str(e)})
                except Exception as e:  # never let a turn kill the socket loop
                    if svg_task is not None:
                        svg_task.cancel()
                    await room.broadcast({"type": "error", "message": f"the ink spilled: {e}"})
                finally:
                    room.busy = False

    except WebSocketDisconnect:
        if room and ws in room.sockets:
            room.sockets.remove(ws)
            await room.broadcast({"type": "players", "count": len(room.sockets)})
            if not room.sockets:
                rooms.pop(room.code, None)


# ── scroll archive API (postgres mode only) ──
class ScrollIn(BaseModel):
    title: str = ""
    history: list


@app.get("/api/config")
async def get_config():
    return {"persistence": db.enabled()}


@app.post("/api/scrolls")
async def api_save_scroll(scroll: ScrollIn):
    if not db.enabled():
        raise HTTPException(404, "persistence is not enabled")
    title = (scroll.title or "Untitled Scroll").strip()[:200]
    if not isinstance(scroll.history, list) or not scroll.history:
        raise HTTPException(422, "history must be a non-empty list")
    return await db.save_scroll(title, scroll.history)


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
