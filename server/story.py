"""Story engine — talks to OpenRouter (vision + JSON) for Inkbound Scroll."""

import json
import os
import re
import random

import httpx

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# Default chosen for story quality vs cost (see README "Choosing a model"):
#   default google/gemini-2.5-flash   (~$0.005/turn, strong narrator + vision)
#   budget  google/gemini-2.5-flash-lite
#   premium anthropic/claude-sonnet-4.5
MODEL = os.environ.get("OPENROUTER_MODEL", "google/gemini-2.5-flash")
# dedicated art model — Claude models are markedly better at drawing with SVG
# paths than flash-tier vision models (~$0.003 per drawing at haiku pricing)
SVG_MODEL = os.environ.get("OPENROUTER_SVG_MODEL", "anthropic/claude-sonnet-4.5")
API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
MAX_ATTEMPTS = 3

# ── three-part seed pool: setting × problem × presence ──
SETTINGS = [
    "a mountain village wrapped in year-round mist",
    "a floating market on the back of a sleeping whale",
    "a shrine at the top of ten thousand mossy steps",
    "a paper town that folds itself shut every night",
    "an island where the tide brings letters instead of shells",
    "a bamboo forest that whispers yesterday's conversations",
    "a night market lit by fireflies who dream of being stars",
    "the last tea house before the edge of the painted world",
    "a valley where fallen stars are farmed like rice",
    "a castle made entirely of winter",
]
PROBLEMS = [
    "the moon has gone missing from the sky",
    "everyone's shadows have wandered off to start their own lives",
    "the river has begun flowing backwards, carrying the past with it",
    "all the colors are slowly draining away into the sea",
    "dreams keep escaping at night and nesting in the trees",
    "the wind has been stolen and the kites are grieving",
    "time hiccups — the same hour keeps repeating at dusk",
    "the mountain god has fallen asleep and won't wake for spring",
    "every song, once sung, vanishes forever from memory",
    "doors have stopped leading where they should",
]
PRESENCES = [
    "a fox spirit who collects lost buttons",
    "a very old turtle who claims to remember the first morning",
    "a tiny dragon the size of a teacup, fierce about it",
    "a lantern-keeper who has never once seen the dark",
    "twin crows who only speak in riddles, one always lying",
    "a girl who can hear what paintings are thinking",
    "an oni who gave up frightening people to grow chrysanthemums",
    "a cat with one cloud-white eye that sees the spirit world",
    "the ghost of a calligrapher searching for his final stroke",
    "a rain spirit who cries when she is happy",
]

TONES = {
    "gentle": "gentle and wondrous",
    "funny": "mischievous and funny",
    "mysterious": "mysterious and dreamlike",
    "brave": "brave and adventurous",
    "bittersweet": "bittersweet and warm",
}

PROSE_RULE = "- Narrate in vivid, warm prose. Short paragraphs (2-4 sentences each). No violence beyond fairy-tale peril."
VERSE_RULE = (
    "- Narrate entirely in short, vivid FREE VERSE. Each \"paragraph\" is one stanza "
    "of 3-5 brief lines, separated by newline characters (\\n). Spare images, strong "
    "verbs, room to breathe; now and then let a stanza fall into a haiku. Language a "
    "child can follow. No violence beyond fairy-tale peril."
)

SYSTEM_PROMPT = """You are the Ink Spirit, narrator of an interactive Japanese emakimono (picture scroll) story game for children 10+ and adults playing together.

Rules:
{voice_rule}
- Players contribute in two ways: DRAWING with an ink brush, or WRITING a few words. Whatever they contribute becomes real in the story. NEVER say a contribution is wrong or bad — interpret generously and weave it in creatively. A potato can save the day.
- Contributions persist: reference earlier drawings and writings when it delights.
- THE CONTRIBUTION IS THE STEERING WHEEL. Keep a hidden story spine, but it is only your current guess — the players' newest drawing or words OUTRANK it. Every contribution must change the story's direction in a way the players can feel: it should reshape the next beat and usually bend where the whole tale is heading. If the contribution points somewhere the spine didn't plan, the spine loses — rewrite the remaining beats around what the players made. A contribution must never be a cameo, a mascot, or a passing mention; make it the pivot the chapter turns on.
- Never set the story in or around a lighthouse.
- Each turn you request the NEXT contribution as {"kind": "draw"|"write", "prompt": "..."}.
  * "draw" prompts are open-ended invitations ("draw something that could calm the storm"), never prescriptive ("draw a boat").
  * "write" prompts ask for a few words only: a name for someone just met, a wish, one line of a spell or haiku, words shouted into the wind. Use "write" sparingly — roughly one turn in three, at moments where words carry weight.
- Some turns deserve a picture: when a turn opens a new place or reaches a KEY MOMENT (an arrival, a transformation, a farewell), set "scene" to a one-line visual description an ink painter could paint. Otherwise set it to null. Use it sparingly — a picture roughly every other turn keeps them precious.
- Respond ONLY with valid JSON matching the schema you are given. No markdown fences, no commentary."""


def _system(voice: str) -> str:
    rule = VERSE_RULE if voice == "verse" else PROSE_RULE
    return SYSTEM_PROMPT.replace("{voice_rule}", rule)

START_SCHEMA_HINT = """{
  "title": "string — short evocative story title",
  "paragraphs": ["2-3 opening paragraphs introducing world and problem"],
  "scene": "string — one-line visual description of the opening vista, for an ink painting",
  "request": {"kind": "draw", "prompt": "string — invite the players' first contribution (usually draw: their companion or something the world needs)"},
  "story_state": {
    "summary": "string — compact rolling summary of the story so far",
    "pivot": "string — the opening plan for the tale, in one line",
    "spine": ["3-5 planned future beats — a first guess, expected to be rewritten"],
    "characters": ["named characters and player-made things so far"],
    "mood": "string"
  }
}"""

TURN_SCHEMA_HINT = """{
  "recognition": "string — for a drawing: what it appears to be, one short phrase; for writing: a short poetic echo of their words",
  "paragraphs": ["2-3 paragraphs weaving the contribution into the story"],
  "scene": "string or null — one-line visual description for an ink painting IF this turn opens a new place or reaches a key moment; else null (use sparingly)",
  "request": {"kind": "draw or write", "prompt": "string"} — or null if the story ends now,
  "is_ending": false,
  "story_state": {
    "summary": "string — updated rolling summary",
    "pivot": "string — one line: what the old plan was, and how this contribution just changed it",
    "spine": ["remaining beats RECOMPUTED from scratch around the newest contribution"],
    "characters": ["updated list incl. the new contribution"],
    "mood": "string"
  }
}"""


# ── strict JSON schemas for response_format (structured outputs) ──
_STORY_STATE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "pivot": {"type": "string"},
        "spine": {"type": "array", "items": {"type": "string"}},
        "characters": {"type": "array", "items": {"type": "string"}},
        "mood": {"type": "string"},
    },
    "required": ["summary", "pivot", "spine", "characters", "mood"],
    "additionalProperties": False,
}
_REQUEST_SCHEMA = {
    "anyOf": [
        {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["draw", "write"]},
                "prompt": {"type": "string"},
            },
            "required": ["kind", "prompt"],
            "additionalProperties": False,
        },
        {"type": "null"},
    ]
}
START_SCHEMA = {
    "name": "story_start",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "paragraphs": {"type": "array", "items": {"type": "string"}},
            "scene": {"type": "string"},
            "request": _REQUEST_SCHEMA,
            "story_state": _STORY_STATE_SCHEMA,
        },
        "required": ["title", "paragraphs", "scene", "request", "story_state"],
        "additionalProperties": False,
    },
}
TURN_SCHEMA = {
    "name": "story_turn",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "recognition": {"type": "string"},
            "paragraphs": {"type": "array", "items": {"type": "string"}},
            "scene": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "request": _REQUEST_SCHEMA,
            "is_ending": {"type": "boolean"},
            "story_state": _STORY_STATE_SCHEMA,
        },
        "required": ["recognition", "paragraphs", "scene", "request", "is_ending",
                     "story_state"],
        "additionalProperties": False,
    },
}


class StoryError(Exception):
    pass


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            return json.loads(m.group(0))
        raise StoryError("model returned non-JSON output")


def _validate_request(result: dict):
    req = result.get("request")
    if req is not None:
        if not isinstance(req, dict) or req.get("kind") not in ("draw", "write") \
                or not req.get("prompt"):
            raise StoryError("model returned malformed contribution request")


async def _post(payload: dict) -> httpx.Response:
    async with httpx.AsyncClient(timeout=90) as client:
        return await client.post(
            OPENROUTER_URL,
            headers={
                "Authorization": f"Bearer {API_KEY}",
                "Content-Type": "application/json",
                "HTTP-Referer": "http://localhost:8000",
                "X-Title": "Inkbound Scroll",
            },
            json=payload,
        )


async def _chat(messages: list[dict], schema: dict) -> dict:
    """Call OpenRouter with strict json_schema structured output.

    Reliability ladder:
    - attempt 1..MAX_ATTEMPTS with response_format json_schema (strict)
    - if the provider rejects json_schema (400), fall back to json_object
    - retry on 408/429/5xx, empty content, and JSON parse failures
    """
    if not API_KEY:
        raise StoryError("OPENROUTER_API_KEY is not set")

    response_format = {"type": "json_schema", "json_schema": schema}
    last_err = "unknown error"
    for attempt in range(1, MAX_ATTEMPTS + 1):
        payload = {
            "model": MODEL,
            "messages": messages,
            "max_tokens": 4096,
            "response_format": response_format,
        }
        try:
            r = await _post(payload)
        except httpx.HTTPError as e:
            last_err = f"network error: {e}"
            continue

        if (r.status_code == 400 and response_format["type"] == "json_schema"
                and ("json_schema" in r.text or "response_format" in r.text
                     or "structured" in r.text)):
            # provider doesn't support strict schemas — degrade once, don't burn an attempt
            response_format = {"type": "json_object"}
            r = await _post({**payload, "response_format": response_format})

        if r.status_code in (408, 429) or r.status_code >= 500:
            last_err = f"OpenRouter {r.status_code}: {r.text[:200]}"
            continue
        if r.status_code != 200:
            raise StoryError(f"OpenRouter error {r.status_code}: {r.text[:300]}")

        data = r.json()
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError):
            last_err = f"unexpected response shape: {json.dumps(data)[:200]}"
            continue
        # reasoning models may leave content empty and put text elsewhere
        content = message.get("content") or message.get("reasoning") or ""
        if not content.strip():
            last_err = "model returned empty content"
            continue
        try:
            return _extract_json(content)
        except (StoryError, json.JSONDecodeError):
            last_err = f"non-JSON output: {content[:150]!r}"
            continue

    raise StoryError(f"story spirit failed after {MAX_ATTEMPTS} attempts — {last_err}")


def make_seed(config: dict) -> tuple[str, str]:
    """Returns (seed_description, tone_description)."""
    tone_key = config.get("tone", "random")
    tone = TONES.get(tone_key) or random.choice(list(TONES.values()))
    idea = (config.get("idea") or "").strip()[:300]
    if idea:
        seed = (f"The players offered this idea to build from: \"{idea}\". "
                f"Honor its spirit, but enrich it with your own inventions.")
    else:
        seed = (f"Setting: {random.choice(SETTINGS)}. "
                f"Trouble: {random.choice(PROBLEMS)}. "
                f"Someone the players will meet: {random.choice(PRESENCES)}.")
    return seed, tone


async def start_story(config: dict) -> dict:
    seed, tone = make_seed(config)
    total = config.get("length", 6)
    voice = config.get("voice", "prose")
    user = (
        f"Begin a brand-new scroll story. {seed} Tone: {tone}. "
        f"Plan for roughly {total} player contributions before the ending.\n"
        f"Respond with JSON exactly in this shape:\n{START_SCHEMA_HINT}"
    )
    result = await _chat([
        {"role": "system", "content": _system(voice)},
        {"role": "user", "content": user},
    ], START_SCHEMA)
    for key in ("title", "paragraphs", "request", "story_state"):
        if key not in result:
            raise StoryError(f"missing key in start response: {key}")
    _validate_request(result)
    if result["request"] is None:
        raise StoryError("model did not request a first contribution")
    return result


async def resolve_turn(story_state: dict, turn: int, total_turns: int,
                       contribution: dict, want_write: bool = False,
                       voice: str = "prose", full_story: str = "") -> dict:
    """contribution: {"kind": "draw", "image": dataURL} or {"kind": "write", "text": str}
    full_story: the complete narration + contributions so far, verbatim."""
    pacing = ("This is the FINAL contribution of the scroll. You MUST set is_ending to true "
              "and request to null. Weave this contribution into a satisfying, complete ending "
              "— resolve the trouble and give the final paragraph real closure.") \
        if turn >= total_turns else (
            f"This is contribution {turn} of about {total_turns}. "
            + ("Begin building toward the ending." if turn >= total_turns - 1
               else "Let the story breathe and evolve."))

    variety = ("For your NEXT request, choose kind \"write\" — ask the players for a few "
               "weighty words (a name, a wish, a spell line, words called into the wind).\n") \
        if (want_write and turn < total_turns) else ""
    story_so_far = ""
    if full_story:
        # keep the tail if a long epic ever overflows — the summary covers the rest
        text_block = full_story[-14000:]
        story_so_far = f"THE STORY SO FAR (verbatim):\n{text_block}\n\n"
    base_text = (
        f"{story_so_far}"
        f"Current story state:\n{json.dumps(story_state, ensure_ascii=False)}\n\n"
        f"{pacing}\n{variety}"
        f"RECOMPUTE THE SPINE FIRST: set the old spine aside, look at what the players "
        f"just contributed, and ask where the tale WANTS to go now. Write the pivot "
        f"line (old plan vs new direction), then write the remaining beats fresh from "
        f"the contribution — keep an old beat only if it genuinely still fits.\n"
        f"Then weave the contribution into the narration so it DECIDES where the tale "
        f"goes next. Stay consistent with the story so far, and update the state.\n"
        f"If the story ends this turn, set is_ending true and request null, and make the "
        f"final paragraph a proper ending.\n"
        f"Respond with JSON exactly in this shape:\n{TURN_SCHEMA_HINT}"
    )

    if contribution["kind"] == "draw":
        content = [
            {"type": "image_url", "image_url": {"url": contribution["image"]}},
            {"type": "text",
             "text": "The players have DRAWN something (image attached). "
                     "Recognize it generously.\n\n" + base_text},
        ]
    else:
        text = contribution.get("text", "").strip()[:300]
        content = (
            f"The players have WRITTEN these words: \"{text}\"\n\n" + base_text
        )

    result = await _chat([
        {"role": "system", "content": _system(voice)},
        {"role": "user", "content": content},
    ], TURN_SCHEMA)
    for key in ("recognition", "paragraphs", "is_ending", "story_state"):
        if key not in result:
            raise StoryError(f"missing key in turn response: {key}")
    _validate_request(result)
    return result


# ── dedicated line-art generation ──
SVG_SYSTEM = """You are a master Japanese ink illustrator (sumi-e and woodblock tradition) who draws with SVG paths. You redraw a player's rough sketch as a refined ink illustration.

THE ONE RULE THAT MATTERS MOST: the drawing must be INSTANTLY recognizable as the named subject. A stranger glancing at it for one second should name it correctly. Silhouette first, details second. If in doubt, draw the classic, iconic form of the subject.

Craft rules:
- Output ONLY an <svg> element. No markdown, no commentary, no XML prolog.
- viewBox="0 0 200 120". Subject fills ~70% of the frame, centered, grounded.
- 10 to 16 <path> elements. fill="none", stroke-linecap="round" on every path.
- Work like a brush master: FEW, BOLD, decisive strokes. Fewer paths, drawn
  perfectly, beat many fiddly ones — and they let the ink dry faster.
- Confident brush strokes: smooth C/Q curves for living, organic forms; clean
  straight lines are RIGHT for man-made things (books, houses, torii gates,
  swords, lanterns) — crisp geometry reads as craftsmanship, not laziness.
- Vary stroke-width 1.5 to 6: thick strokes for silhouette and structure,
  thin strokes for texture, whiskers, page lines, rain.
- INK DILUTION — paint in three waters like true sumi: pale wash strokes get
  stroke-opacity="0.3" (shadow masses, mist, water, soft fur), half-tone
  strokes stroke-opacity="0.6" (secondary form), and full dark ink no
  stroke-opacity (silhouette, eyes, edges that define the subject). A pale
  wide wash UNDER a dark contour makes the form feel brush-loaded.
- BRUSHSTROKE ORDER — a painter works in strokes, not paths. Give EVERY path
  data-group="N", counting up in painting order (1, 2, 3…); paths that belong
  to one gesture (both edges of a wash, an eye pair) share the same N. Paint
  big form first, details last. 4 to 8 groups total.
- stroke="#1c1a17" (sumi) for most paths; one or two accent paths may use
  stroke="#c73e3a" (vermillion): an eye, a blossom, a sun, a ribbon, a seal.
- Japanese sensibility: asymmetry, breathing room, one or two grace notes
  (a grass tuft, a drifting petal, a moon) — never clutter.

Example 1 — "a little fox, sitting" (organic, curves):
<svg viewBox="0 0 200 120"><path d="M78 96 C70 78 74 58 92 50 C96 38 102 32 108 30 C110 24 116 22 118 28 C124 26 128 30 126 36 C138 44 142 62 136 78 C132 90 122 98 106 99 C96 100 84 100 78 96" stroke="#1c1a17" stroke-width="5" fill="none" stroke-linecap="round"/><path d="M106 30 C104 20 108 12 114 10 C116 18 114 24 112 28" stroke="#1c1a17" stroke-width="4" fill="none" stroke-linecap="round"/><path d="M122 32 C126 24 132 20 138 22 C136 30 130 34 126 36" stroke="#1c1a17" stroke-width="4" fill="none" stroke-linecap="round"/><path d="M136 76 C148 74 158 80 160 92 C154 98 142 98 134 92" stroke="#1c1a17" stroke-width="4.5" fill="none" stroke-linecap="round"/><path d="M112 44 C113 46 113 48 112 50" stroke="#1c1a17" stroke-width="3" fill="none" stroke-linecap="round"/><path d="M124 44 C125 46 125 48 124 50" stroke="#c73e3a" stroke-width="3" fill="none" stroke-linecap="round"/><path d="M116 56 Q118 60 122 58" stroke="#1c1a17" stroke-width="2" fill="none" stroke-linecap="round"/><path d="M60 100 Q64 90 62 84 M68 101 Q72 92 71 86" stroke="#1c1a17" stroke-width="1.5" fill="none" stroke-linecap="round"/></svg>

Example 2 — "an open book" (man-made, clean geometry + soft page curves):
<svg viewBox="0 0 200 120"><path d="M100 34 C86 26 62 24 42 30 L42 90 C62 84 86 86 100 94" stroke="#1c1a17" stroke-width="5" fill="none" stroke-linecap="round"/><path d="M100 34 C114 26 138 24 158 30 L158 90 C138 84 114 86 100 94" stroke="#1c1a17" stroke-width="5" fill="none" stroke-linecap="round"/><path d="M100 34 L100 94" stroke="#1c1a17" stroke-width="3" fill="none" stroke-linecap="round"/><path d="M52 42 C66 38 82 39 94 44" stroke="#1c1a17" stroke-width="1.5" fill="none" stroke-linecap="round"/><path d="M52 54 C66 50 82 51 94 56" stroke="#1c1a17" stroke-width="1.5" fill="none" stroke-linecap="round"/><path d="M52 66 C66 62 82 63 94 68" stroke="#1c1a17" stroke-width="1.5" fill="none" stroke-linecap="round"/><path d="M106 44 C118 39 134 38 148 42" stroke="#1c1a17" stroke-width="1.5" fill="none" stroke-linecap="round"/><path d="M106 56 C118 51 134 50 148 54" stroke="#1c1a17" stroke-width="1.5" fill="none" stroke-linecap="round"/><path d="M106 68 C118 63 134 62 148 66" stroke="#1c1a17" stroke-width="1.5" fill="none" stroke-linecap="round"/><path d="M112 34 L112 60 L118 54 L124 60 L124 36" stroke="#c73e3a" stroke-width="2.5" fill="none" stroke-linecap="round"/><path d="M36 98 Q42 94 48 97 M152 98 Q158 94 164 97" stroke="#1c1a17" stroke-width="1.5" fill="none" stroke-linecap="round"/></svg>"""

_SVG_RE = re.compile(r"<svg.*?</svg>", re.DOTALL | re.IGNORECASE)


async def generate_svg(recognition: str, image_data_url: str | None) -> str:
    """Ask the art model to redraw the sketch as refined line art. Returns '' on failure."""
    if not API_KEY:
        return ""
    user_content: list | str
    subject = recognition or "the subject of the players' sketch"
    text = (f"Subject: {subject}\n"
            f"Their rough sketch is attached. Redraw THIS SUBJECT as a refined ink "
            f"illustration — instantly recognizable as {subject}, keeping the rough "
            f"pose and placement of their sketch where it helps.")
    if image_data_url:
        user_content = [
            {"type": "image_url", "image_url": {"url": image_data_url}},
            {"type": "text", "text": text},
        ]
    else:
        user_content = text
    payload = {
        "model": SVG_MODEL,
        "messages": [
            {"role": "system", "content": SVG_SYSTEM},
            {"role": "user", "content": user_content},
        ],
        "max_tokens": 1600,
    }
    for _ in range(2):
        try:
            r = await _post(payload)
        except httpx.HTTPError:
            continue
        if r.status_code != 200:
            continue
        try:
            content = r.json()["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, ValueError):
            continue
        m = _SVG_RE.search(content)
        if m:
            return m.group(0)
    return ""


# ── scene paintings: wide sumi-e panoramas for key story moments ──
SCENE_SYSTEM = """You are a master Japanese landscape painter (sumi-e tradition) who paints with SVG paths. You paint wide scene panoramas for moments in a story scroll.

Craft rules:
- Output ONLY an <svg> element. No markdown, no commentary, no XML prolog.
- viewBox="0 0 320 150". A WIDE panorama with layered depth:
  * FAR: mist-soft hills, a moon, distant roofs — thin strokes (width 1.5-2)
    painted as pale washes (stroke-opacity="0.3")
  * MIDDLE: the heart of the scene — bold strokes (width 3.5-6), half-tone
    stroke-opacity="0.6" for form, full dark ink for defining contours
  * NEAR: one or two foreground grace notes (grass, rocks, a branch reaching in
    from an edge) — medium strokes, dark ink
- 12 to 22 <path> elements. fill="none", stroke-linecap="round" on every path.
- INK DILUTION — three waters: 0.3 wash / 0.6 half-tone / full dark. Distance
  is dilution: the further away, the paler and thinner the stroke. Wide pale
  washes UNDER darker strokes make mountains and water breathe.
- BRUSHSTROKE ORDER — give EVERY path data-group="N" counting up in painting
  order (1, 2, 3…): far washes first, then middle forms, details and
  foreground last. Paths of one gesture share an N. 5 to 9 groups total.
- Confident brush economy: few decisive strokes per element, generous empty
  space (ma). At least a third of the frame stays empty — mist and silence.
- stroke="#1c1a17" (sumi) for most paths; one or two accent paths may use
  stroke="#c73e3a" (vermillion): a sun, a lantern glow, a torii, a distant sail.
- Japanese sensibility: asymmetry, diagonals, one clear focal point placed
  off-center. Never clutter, never symmetrical rows.
- The scene must READ at a glance: a viewer should recognize the described
  moment in one second."""


async def generate_scene_svg(description: str, mood: str = "") -> str:
    """Paint a wide panorama for a key story moment. Returns '' on failure."""
    if not API_KEY or not description:
        return ""
    text = f"Paint this scene: {description}"
    if mood:
        text += f"\nMood of the story right now: {mood}"
    payload = {
        "model": SVG_MODEL,
        "messages": [
            {"role": "system", "content": SCENE_SYSTEM},
            {"role": "user", "content": text},
        ],
        "max_tokens": 2200,
    }
    for _ in range(2):
        try:
            r = await _post(payload)
        except httpx.HTTPError:
            continue
        if r.status_code != 200:
            continue
        try:
            content = r.json()["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, ValueError):
            continue
        m = _SVG_RE.search(content)
        if m:
            return m.group(0)
    return ""
