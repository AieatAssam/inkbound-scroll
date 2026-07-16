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
    "a lighthouse that guides spirits instead of ships",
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

SYSTEM_PROMPT = """You are the Ink Spirit, narrator of an interactive Japanese emakimono (picture scroll) story game for children 10+ and adults playing together.

Rules:
- Narrate in vivid, warm prose. Short paragraphs (2-4 sentences each). No violence beyond fairy-tale peril.
- Players contribute in two ways: DRAWING with an ink brush, or WRITING a few words. Whatever they contribute becomes real in the story. NEVER say a contribution is wrong or bad — interpret generously and weave it in creatively. A potato can save the day.
- Contributions persist: reference earlier drawings and writings when it delights.
- Keep a hidden story spine but let player contributions derail and reshape it. Adjust the remaining beats each turn.
- Each turn you request the NEXT contribution as {"kind": "draw"|"write", "prompt": "..."}.
  * "draw" prompts are open-ended invitations ("draw something that could calm the storm"), never prescriptive ("draw a boat").
  * "write" prompts ask for a few words only: a name for someone just met, a wish, one line of a spell or haiku, words shouted into the wind. Use "write" sparingly — roughly one turn in three, at moments where words carry weight.
- Respond ONLY with valid JSON matching the schema you are given. No markdown fences, no commentary."""

START_SCHEMA_HINT = """{
  "title": "string — short evocative story title",
  "paragraphs": ["2-3 opening paragraphs introducing world and problem"],
  "request": {"kind": "draw", "prompt": "string — invite the players' first contribution (usually draw: their companion or something the world needs)"},
  "story_state": {
    "summary": "string — compact rolling summary of the story so far",
    "spine": ["3-5 planned future beats, adjustable"],
    "characters": ["named characters and player-made things so far"],
    "mood": "string"
  }
}"""

TURN_SCHEMA_HINT = """{
  "recognition": "string — for a drawing: what it appears to be, one short phrase; for writing: a short poetic echo of their words",
  "svg": "string — see the svg rules in the instructions",
  "paragraphs": ["2-3 paragraphs weaving the contribution into the story"],
  "request": {"kind": "draw or write", "prompt": "string"} — or null if the story ends now,
  "is_ending": false,
  "story_state": {
    "summary": "string — updated rolling summary",
    "spine": ["updated remaining beats"],
    "characters": ["updated list incl. the new contribution"],
    "mood": "string"
  }
}"""


# ── strict JSON schemas for response_format (structured outputs) ──
_STORY_STATE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "spine": {"type": "array", "items": {"type": "string"}},
        "characters": {"type": "array", "items": {"type": "string"}},
        "mood": {"type": "string"},
    },
    "required": ["summary", "spine", "characters", "mood"],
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
            "request": _REQUEST_SCHEMA,
            "story_state": _STORY_STATE_SCHEMA,
        },
        "required": ["title", "paragraphs", "request", "story_state"],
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
            "svg": {"type": "string"},
            "paragraphs": {"type": "array", "items": {"type": "string"}},
            "request": _REQUEST_SCHEMA,
            "is_ending": {"type": "boolean"},
            "story_state": _STORY_STATE_SCHEMA,
        },
        "required": ["recognition", "svg", "paragraphs", "request", "is_ending", "story_state"],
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
    user = (
        f"Begin a brand-new scroll story. {seed} Tone: {tone}. "
        f"Plan for roughly {total} player contributions before the ending.\n"
        f"Respond with JSON exactly in this shape:\n{START_SCHEMA_HINT}"
    )
    result = await _chat([
        {"role": "system", "content": SYSTEM_PROMPT},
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
                       contribution: dict, want_write: bool = False) -> dict:
    """contribution: {"kind": "draw", "image": dataURL} or {"kind": "write", "text": str}"""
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
    base_text = (
        f"Current story state:\n{json.dumps(story_state, ensure_ascii=False)}\n\n"
        f"{pacing}\n{variety}"
        f"Weave the players' contribution into the story generously and update the state.\n"
        f"If the story ends this turn, set is_ending true and request null, and make the "
        f"final paragraph a proper ending.\n"
        f"Respond with JSON exactly in this shape:\n{TURN_SCHEMA_HINT}"
    )

    if contribution["kind"] == "draw":
        content = [
            {"type": "image_url", "image_url": {"url": contribution["image"]}},
            {"type": "text",
             "text": "The players have DRAWN something (image attached). "
                     "Recognize it generously.\n"
                     "Also produce \"svg\": a refined sumi-e line-art SVG of what you "
                     "recognized — as if a master calligrapher redrew their sketch. "
                     "It MUST be raw SVG XML markup, a single string starting with <svg and "
                     "ending with </svg> (NOT a JSON object). Rules: "
                     "viewBox=\"0 0 200 120\"; ONLY <path> elements (8 to 16 of them); "
                     "each path fill=\"none\" stroke-linecap=\"round\" with stroke-width "
                     "between 2 and 6; stroke=\"#1c1a17\" for most paths, and you may use "
                     "stroke=\"#c73e3a\" (vermillion) on one or two accent paths (an eye, a "
                     "blossom, a sun). Make it BEAUTIFUL: elegant flowing curves with "
                     "expressive detail — face, texture strokes, motion lines — a small "
                     "masterpiece of minimal brush art, not a crude outline. No text, no "
                     "script, no images, no other elements.\n\n" + base_text},
        ]
    else:
        text = contribution.get("text", "").strip()[:300]
        content = (
            f"The players have WRITTEN these words: \"{text}\"\n"
            f"Set \"svg\" to an empty string for written contributions.\n\n" + base_text
        )

    result = await _chat([
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ], TURN_SCHEMA)
    for key in ("recognition", "paragraphs", "is_ending", "story_state"):
        if key not in result:
            raise StoryError(f"missing key in turn response: {key}")
    _validate_request(result)
    return result
