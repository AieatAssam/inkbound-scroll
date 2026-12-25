# Inkbound Scroll

Collaborative sumi-e drawing story game. An LLM narrates an evolving emakimono
(Japanese picture scroll) story; players draw with an ink brush and whatever
they draw becomes part of the tale. Fully dynamic — every scroll is a new,
randomized story that adapts to the drawings.

<p align="center">
  <img src="docs/screenshots/lobby.jpg" width="49%" alt="Lobby: length, tone, and prose/poem voice options on a hand-drawn scroll UI">
  <img src="docs/screenshots/poem-narration.jpg" width="49%" alt="A story narrated as free verse on the unrolled scroll">
  <br>
  <img src="docs/screenshots/brush-drawing.jpg" width="49%" alt="Drawing a companion with the sumi-e ink brush">
  <img src="docs/screenshots/ink-morph.jpg" width="49%" alt="The ink spirit's line-art scene painting itself in over the player's sketch">
</p>

## Features

- **Dynamic story engine** — LLM generates a fresh story seed each scroll and
  rewrites its hidden "spine" every turn based on what players draw.
- **Vision recognition + ink morph** — drawings are sent as PNG to a vision
  model via OpenRouter. The model also returns a refined sumi-e line-art SVG of
  what it recognized; the sketch dissolves while the spirit's version draws
  itself in (SVG is sanitized to bare `<path>` geometry before touching the DOM).
- **Draw and write turns** — the narrator alternates between asking players to
  draw with the brush and to write a few words (names, wishes, spell lines).
- **Sumi-e brush** — stamp-based renderer with bristle grain, ink pooling,
  dry-brush gaps at speed, Catmull-Rom smoothing, devicePixelRatio-sharp lines;
  two inks (sumi / vermillion) and two brush sizes.
- **Story config** — scroll length (quick 4 / classic 6 / epic 9 turns), tone
  (fate / gentle / funny / mysterious / brave / bittersweet), optional player
  seed idea; otherwise a 3-part randomized seed (setting × trouble × presence).
- **Multiplayer** — 4-letter room codes; strokes sync live over websockets.
  A refresh or dropped connection returns you to your seat automatically.
- **Keepsakes** — with `DATABASE_URL` set, finished scrolls persist to
  Postgres (save / browse / delete via a small REST API); without it, no
  persistence controls exist at all. Either way every scroll exports as a
  PDF rendered as the scroll itself: weathered wall, parchment column,
  walnut rods and brocade, the story's own fonts (Caveat + Yomogi embedded),
  players' ink extracted onto the parchment, the spirit's line art and
  scene paintings, and a closing 終 seal.
- **Sound & motion** — the scroll unfurls with a heavy-paper sound when a tale
  begins, a fountain-pen nib scratches while narration appears, and the brush
  drags audibly (with slight pitch variation) while anyone draws. Mute toggle
  bottom-right, remembered across visits; all motion respects
  `prefers-reduced-motion`.

## Quick start (local)

Requires **Python 3.10+** and an [OpenRouter](https://openrouter.ai/keys) API key.

```bash
git clone https://github.com/AieatAssam/inkbound-scroll.git
cd inkbound-scroll
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env         # then edit .env and paste your OPENROUTER_API_KEY
.venv/bin/uvicorn server.main:app --port 8000
```

Open http://localhost:8000 — one player clicks **Begin a New Scroll**, friends
join with the room code. `.env` is git-ignored; never commit it or paste a
real key into an issue/PR.

By default no database is configured, so the game runs **persistence-free**:
no "Keep This Scroll" or "Finished Scrolls" controls exist at all — every
scroll can still be exported as a PDF. See [Persistence](#persistence-optional)
below to enable saving scrolls server-side.

## Config

| env var | required | default | notes |
|---|---|---|---|
| `OPENROUTER_API_KEY` | **yes** | — | get one at [openrouter.ai/keys](https://openrouter.ai/keys); story generation and drawing recognition fail without it |
| `DATABASE_URL` | no | — | optional; when set (e.g. `postgresql://localhost/inkbound`), finished scrolls persist to Postgres and can be browsed under "Finished Scrolls". When unset the game runs persistence-free — see above. |
| `OPENROUTER_MODEL` | no | `google/gemini-2.5-flash` | any vision-capable OpenRouter model |
| `ROOM_GRACE_SECONDS` | no | `900` | how long a room with nobody in it is kept, so players can refresh or reconnect without losing the story |
| `OPENROUTER_SVG_MODEL` | no | `anthropic/claude-sonnet-4.5` | line-art model; `anthropic/claude-haiku-4.5` is the faster budget option |

## Persistence (optional)

Without `DATABASE_URL`, nothing is stored server-side and no such controls
appear in the UI — the only way to keep a scroll is the PDF download.

To enable saving finished scrolls to Postgres:

```bash
# 1. create a database (adjust for your Postgres setup)
createdb inkbound

# 2. point the app at it
echo 'DATABASE_URL=postgresql://localhost/inkbound' >> .env

# 3. run as usual — the scrolls table is created automatically on startup
.venv/bin/uvicorn server.main:app --port 8000
```

The schema is a single `scrolls` table (id, title, history JSONB, saved_at);
`server/db.py` creates it with `CREATE TABLE IF NOT EXISTS` on every startup,
so there is no separate migration step. Scrolls are exposed through a small
REST API (`GET/POST /api/scrolls`, `DELETE /api/scrolls/{id}`) that the
frontend calls directly — point `DATABASE_URL` at any reachable Postgres
instance (local, Docker, or a managed service like Supabase/RDS/Neon) and it
works the same way.

## Deploying

The app is a single FastAPI process serving both the API/websocket and the
static frontend (`server/main.py` mounts `public/` directly) — there is no
separate build step or frontend bundler.

**Any host that runs a long-lived Python process works** (a plain VM,
Fly.io, Railway, Render, etc.) — **do not use a serverless/functions
platform**: the game holds live WebSocket connections per room, which
serverless request-response models don't support.

Minimal production setup:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
export OPENROUTER_API_KEY=sk-or-...
export DATABASE_URL=postgresql://...   # optional, see above
.venv/bin/uvicorn server.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Notes:
- **Keep `--workers 1`** (or use a single instance) unless you also move
  in-memory room state (`server/main.py`'s `rooms` dict) into shared storage
  — rooms currently live in one process's memory, so a second worker or
  a second instance behind a load balancer would split players into
  different rooms with the same code.
- Rooms do not survive a restart: deploying ends every story in progress.
- Put a reverse proxy (nginx, Caddy, or your platform's built-in one) in
  front for TLS; make sure it's configured to forward WebSocket upgrades
  (`Upgrade`/`Connection` headers) to `/ws`, not just plain HTTP.
- Set `OPENROUTER_API_KEY` (and `DATABASE_URL`, if used) as the platform's
  secret/environment variable mechanism — never bake real keys into the
  image or repo. `.env` is for local development only and is git-ignored.
- Static assets (`public/`) are served with `Cache-Control: no-cache` by
  design (see `no_cache_static` in `server/main.py`) so frontend fixes ship
  immediately; fine for this app's scale, but put a CDN in front if you
  expect heavy traffic.

## Choosing a model

The model must support **image input** (drawings are recognized by vision, so
text-only models like DeepSeek won't work) and ideally structured outputs.
Prices per 1M tokens (in/out); a story turn is roughly 2-4k tokens total.

| tier | model | price | why |
|---|---|---|---|
| **default** | `google/gemini-2.5-flash` | $0.30 / $2.50 | strong narrator, reliable vision + strict JSON, ~$0.005/turn |
| budget | `google/gemini-2.5-flash-lite` | $0.10 / $0.40 | fine stories, noticeably plainer prose |
| premium | `anthropic/claude-sonnet-4.5` | $3.00 / $15.00 | best prose and drawing interpretation |

Requests use strict `response_format: json_schema` with up to 3 retries and a
`json_object` fallback for providers that reject strict schemas.

Line-art generation uses a **separate art model** (`OPENROUTER_SVG_MODEL`,
default `anthropic/claude-sonnet-4.5`, ~$0.01/drawing) prompted for
silhouette-first recognizability in the sumi-e/woodblock tradition. It runs
right after each turn with the story's recognition (so chip and art always
agree); the client holds narration until the morph plays (12s failsafe),
showing "the spirit takes up the brush…" meanwhile. Budget alternative:
`anthropic/claude-haiku-4.5` (faster, ~$0.003, great on simple/geometric
subjects, weaker on complex creatures).

## Layout

```
server/main.py    FastAPI app: static files + websocket rooms + REST archive API
server/story.py   OpenRouter calls, prompts, JSON contract
server/db.py      optional Postgres persistence (asyncpg), no-op if DATABASE_URL unset
public/           vanilla JS frontend (brush, story flow, PDF, archive, audio)
public/audio/     CC0 sound effects (see Audio credits)
public/fonts/     embedded TTFs for PDF export (see Font credits)
public/img/       CC0 textures (see Texture credits)
design-system/    generated design tokens (ui-ux-pro-max)
docs/screenshots/ images used in this README
```

## Audio credits

All sound effects are from [Freesound](https://freesound.org) under the
[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) (public domain)
license. Attribution is not required by CC0 but is given with thanks:

| file | sound | author |
|---|---|---|
| `public/audio/pen-writing.mp3` | [Writing with Fountain Pen Nib](https://freesound.org/people/black_trillium/sounds/397282/) | black_trillium |
| `public/audio/brush-stroke.mp3` | [Underlining Stroke on Paper](https://freesound.org/people/zembacraftworks/sounds/428338/) | zembacraftworks |
| `public/audio/scroll-unroll.mp3` | [Unrolling Scroll](https://freesound.org/people/spookymodem/sounds/202107/) | spookymodem |
| `public/audio/scene-paint.mp3` | [painting_1.aif](https://freesound.org/people/ssalo/sounds/482891/) | ssalo |

## Font credits

`public/fonts/` bundles TTF instances of
[Caveat](https://fonts.google.com/specimen/Caveat) (© Impallari Type) and
[Yomogi](https://fonts.google.com/specimen/Yomogi) (© Satsuyako), both under
the [SIL Open Font License 1.1](https://openfontlicense.org/), embedded into
exported PDFs.

## Texture credits

All textures are [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/):

| file | material | used for |
|---|---|---|
| `public/img/wood-rod.jpg`, `public/img/wood-knob.jpg` | [Wood 027](https://ambientcg.com/view?id=Wood027) (ambientCG) | scroll rod and finials |
| `public/img/texture-wall.jpg` | [Plaster 004](https://ambientcg.com/view?id=Plaster004) (ambientCG) | weathered gallery-wall background |
| `public/img/texture-paper.jpg` | [Parchement Textures](https://opengameart.org/content/parchement-textures) by VWolfdog (OpenGameArt), mirror-tiled here for seamlessness | aged parchment scroll surface |

## License

[MIT](LICENSE) for the game code. Bundled fonts, textures, and audio keep
their own licenses (CC0 / SIL OFL) — see the credit tables above.
