# Inkbound Scroll

Collaborative sumi-e drawing story game. An LLM narrates an evolving emakimono
(Japanese picture scroll) story; players draw with an ink brush and whatever
they draw becomes part of the tale. Fully dynamic — every scroll is a new,
randomized story that adapts to the drawings.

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
| `DATABASE_URL` | — | optional; when set (e.g. `postgresql://localhost/inkbound`), finished scrolls can be kept in Postgres and browsed under "Finished Scrolls". When unset the game runs persistence-free: those controls disappear entirely and only the PDF keepsake remains. |
| `OPENROUTER_MODEL` | `google/gemini-2.5-flash` | any vision-capable OpenRouter model |
| `OPENROUTER_SVG_MODEL` | `anthropic/claude-sonnet-4.5` | line-art model; `anthropic/claude-haiku-4.5` is the faster budget option |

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
server/main.py    FastAPI app: static files + websocket rooms
server/story.py   OpenRouter calls, prompts, JSON contract
public/           vanilla JS frontend (brush, story flow, PDF, archive, audio)
public/audio/     CC0 sound effects (see Audio credits)
design-system/    generated design tokens (ui-ux-pro-max)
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
