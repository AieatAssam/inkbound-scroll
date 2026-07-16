# Inkbound Scroll

Collaborative sumi-e drawing story game. An LLM narrates an evolving emakimono
(Japanese picture scroll) story; players draw with an ink brush and whatever
they draw becomes part of the tale. Fully dynamic — every scroll is a new,
randomized story that adapts to the drawings.

## Features

- **Dynamic story engine** — LLM generates a fresh story seed each scroll and
  rewrites its hidden "spine" every turn based on what players draw.
- **Vision recognition** — drawings are sent as PNG to a vision model via
  OpenRouter; no local classifier.
- **Draw and write turns** — the narrator alternates between asking players to
  draw with the brush and to write a few words (names, wishes, spell lines).
- **Sumi-e brush** — stamp-based renderer with bristle grain, ink pooling,
  dry-brush gaps at speed, Catmull-Rom smoothing, devicePixelRatio-sharp lines;
  two inks (sumi / vermillion) and two brush sizes.
- **Story config** — scroll length (quick 4 / classic 6 / epic 9 turns), tone
  (fate / gentle / funny / mysterious / brave / bittersweet), optional player
  seed idea; otherwise a 3-part randomized seed (setting × trouble × presence).
- **Multiplayer** — 4-letter room codes; strokes sync live over websockets.
- **Keepsakes** — finished scrolls save to the browser (IndexedDB) and export
  as a PDF with all drawings and narration.

## Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # add your OPENROUTER_API_KEY
.venv/bin/uvicorn server.main:app --port 8000
```

Open http://localhost:8000 — one player clicks **Begin a New Scroll**, friends
join with the room code.

## Config

| env var | default | notes |
|---|---|---|
| `OPENROUTER_API_KEY` | — | required |
| `OPENROUTER_MODEL` | `google/gemini-2.5-flash-lite` | any vision-capable OpenRouter model |

## Layout

```
server/main.py    FastAPI app: static files + websocket rooms
server/story.py   OpenRouter calls, prompts, JSON contract
public/           vanilla JS frontend (brush, story flow, PDF, archive)
design-system/    generated design tokens (ui-ux-pro-max)
```
