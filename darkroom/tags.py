"""Photo tags: a short, fixed list of kinds of photo (macro, animals, water...) that a site can browse by.

Tags are suggested, reviewed, then approved; only approval writes ``photos.tags``, which the manifest publishes.

* **Rules** come from what darkroom already knows: a macro lens, animals found by ``analyze``, and the scene
  labels it scored. They are cheap and need no model, but scene labels are guesses.
* **Vision** (optional) asks any OpenAI-compatible chat endpoint that accepts images to choose tags for the
  photo, from the vocabulary only. Strong rules (a macro lens, an animal as the subject) are kept either way.

The vocabulary is ``[tags] vocabulary`` (slug = label). Some tags imply others (``waterfalls`` implies ``water``),
set with ``[tags] implies``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import urllib.error
import urllib.request

from . import db

STATUSES = ("draft", "approved", "rejected")

# What each default tag means, for the vision model. A tag added in config with no hint uses its label.
HINTS = {
    "animals": "any animal is a clear subject (birds, mammals, insects, reptiles, sea life, pets)",
    "birds": "a bird is a clear subject",
    "macro": "an extreme close-up of something small that fills the frame (an insect, the middle of a flower, a water drop, texture); never a landscape, and not a whole animal or bird seen from a distance",
    "flowers": "flowers are a main subject",
    "plants": "leaves, succulents, ferns, moss, fruit on the plant or other plants (not just trees in a landscape)",
    "water": "water is a big part of the picture (sea, lake, river, waterfall, stream, pool)",
    "coast": "the sea or ocean shore: beach, surf, sea cliffs, sea stacks, open ocean",
    "lakes-rivers": "a lake, river, stream, creek or pond",
    "waterfalls": "a waterfall or cascade",
    "mountains": "mountains, peaks or big ridgelines",
    "desert": "desert, red rock, slot canyons, sand dunes, cactus country",
    "forest": "in or looking at a forest or woods",
    "snow": "snow or ice",
    "night-sky": "a dark night sky with stars, the Milky Way, an aurora or the moon; not dusk, blue hour or a moon in a daytime sky",
    "sunset-sunrise": "the sun low at sunset or sunrise, or the colour in the sky around it",
    "city": "buildings, streets or a skyline are a main part of the picture; not a bridge, a lone house or a few distant lights",
    "vehicles": "a car, truck, plane, boat or ship is a main subject; not small boats in a marina or far-off traffic",
    "trains": "trains, railways or model railways",
}

# Scene labels from `analyze` (darkroom.labels.SCENES) -> tags, when the label scores at least [tags] scene_min.
SCENE_TAGS = {
    "mountain landscape": ["mountains"], "glacier": ["mountains", "snow"], "lake": ["lakes-rivers"],
    "river": ["lakes-rivers"], "waterfall": ["waterfalls"], "beach": ["coast"], "ocean waves": ["coast"],
    "coastline cliffs": ["coast"], "forest": ["forest"], "redwood forest": ["forest"], "desert": ["desert"],
    "canyon": ["desert"], "snowy landscape": ["snow"], "meadow with flowers": ["flowers"], "flowers": ["flowers"],
    "night sky with stars": ["night-sky"], "milky way": ["night-sky"], "aurora": ["night-sky"],
    "moon": ["night-sky"], "sunset": ["sunset-sunrise"], "sunrise": ["sunset-sunrise"],
    "city skyline": ["city"], "city street": ["city"], "architecture": ["city"], "macro close-up": ["macro"],
    "wildlife": ["animals"], "birds in flight": ["birds"], "cars": ["vehicles"], "airplane": ["vehicles"],
    "boat": ["vehicles"],
}

RULES = """\
You tag photographs for a photography website, so visitors can browse by kind of photo.
Choose every tag from the list below that clearly fits the photo. Choose only from the list.
A tag must describe what is plainly in the picture, not a guess. Most photos get one to four tags.
Tag what things are, not what they look like: glass art shaped like flowers is not "flowers", a bridge is not "city".
Reply with JSON only: {"tags": ["slug", ...]}"""


class TagError(Exception):
    pass


# --- vocabulary --------------------------------------------------------------------------------------

def vocabulary(cfg) -> dict[str, str]:
    """slug -> label, in display order."""
    return dict(cfg["tags"]["vocabulary"])


def implied(cfg, tags) -> list[str]:
    """The tags plus everything they imply, in vocabulary order, dropping anything not in the vocabulary."""
    vocab = vocabulary(cfg)
    out, todo = set(), list(tags)
    while todo:
        t = todo.pop()
        if t in vocab and t not in out:
            out.add(t)
            todo.extend(cfg["tags"]["implies"].get(t, []))
    return [t for t in vocab if t in out]


def clean(cfg, tags) -> list[str]:
    """Normalise user input: slugs or labels, any case. Raises on anything not in the vocabulary."""
    vocab = vocabulary(cfg)
    by_label = {v.lower(): k for k, v in vocab.items()}
    out = []
    for t in tags:
        k = str(t).strip().lower().lstrip("#")
        k = k if k in vocab else by_label.get(k)
        if k is None:
            raise TagError(f"unknown tag {t!r}; the vocabulary is {', '.join(vocab)}")
        out.append(k)
    return implied(cfg, out)


# --- suggestions -------------------------------------------------------------------------------------

def is_macro_lens(lens: str | None) -> bool:
    """A prime macro lens. Zooms that print "Macro" in the name (a 70-200 that focuses close) are not: what
    they shoot is mostly not macro, so the vision pass decides for them."""
    return bool(lens) and bool(re.search(r"\bmacro\b", lens, re.I)) and not re.search(r"\d\s*-\s*\d+\s*mm", lens)


def rule_tags(cfg, row: sqlite3.Row, analysis: sqlite3.Row | None) -> tuple[list[str], list[str]]:
    """(strong, weak) suggestions from metadata and analysis. Strong ones survive a vision pass."""
    strong, weak = set(), set()
    if is_macro_lens(row["lens"]):
        strong.add("macro")
    if analysis is not None:
        species = [s for s in json.loads(analysis["species"] or "[]") if isinstance(s, dict)]
        if analysis["animal_role"] == "subject":
            strong.add("animals")
            if any(s.get("group") == "bird" and s.get("in_focus", True) for s in species):
                strong.add("birds")
        elif analysis["animals"]:
            weak.add("animals")
        for s in json.loads(analysis["scenes"] or "[]")[:2]:
            if isinstance(s, dict) and s.get("score", 0) >= cfg["tags"]["scene_min"]:
                weak.update(SCENE_TAGS.get(s.get("name"), []))
    return implied(cfg, strong), implied(cfg, weak - strong)


def prompt(cfg) -> str:
    lines = [f"- {k}: {HINTS.get(k, v)}" for k, v in vocabulary(cfg).items()]
    return RULES + "\n\nTags:\n" + "\n".join(lines)


def parse_reply(cfg, text: str) -> list[str]:
    """The tag list from a model reply: JSON {"tags": [...]}, a bare JSON list, or comma-separated slugs.
    Anything not in the vocabulary is dropped."""
    text = re.sub(r"(?s)<think>.*?</think>", "", text or "").strip()
    m = re.search(r"(?s)(\{.*\}|\[.*\])", text)
    found = None
    if m:
        try:
            d = json.loads(m.group(1))
            found = d.get("tags") if isinstance(d, dict) else d
        except ValueError:
            found = None
    if not isinstance(found, list):
        found = re.split(r"[,\n]", text)
    vocab = vocabulary(cfg)
    by_label = {v.lower(): k for k, v in vocab.items()}
    out = []
    for t in found:
        k = str(t).strip().strip("\"'#").lower()
        k = k if k in vocab else by_label.get(k)
        if k:
            out.append(k)
    return implied(cfg, out)


def vision_tags(cfg, row: sqlite3.Row, opener=urllib.request.urlopen) -> list[str]:
    """Tags chosen by an OpenAI-compatible vision model, from the vocabulary only. Uses [tags] url/model, or
    the [captions] backend when those are empty."""
    from .captions import image

    t, c = cfg["tags"], cfg["captions"]
    url, model = t["url"] or c["url"], t["model"] or c["model"]
    if not url or not model:
        raise TagError("set [tags] url and model (or [captions] url and model) for the vision pass")
    img = base64.b64encode(image(row, t["image_width"])).decode()
    body = {
        **(t["extra"] or {}),
        "model": model,
        "temperature": 0,
        "max_tokens": t["max_tokens"],
        "messages": [
            {"role": "system", "content": prompt(cfg)},
            {"role": "user", "content": [
                {"type": "text", "text": "Which tags fit this photo?"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}},
            ]},
        ],
    }
    headers = {"Content-Type": "application/json"}
    env = t["api_key_env"] or c["api_key_env"]
    key = os.environ.get(env) if env else None
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    try:
        with opener(req, timeout=t["timeout_s"]) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise TagError(f"tag backend answered {e.code}: {e.read()[:200]!r}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise TagError(f"tag backend unreachable: {e}") from None
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise TagError("tag backend sent an unexpected reply") from None
    if isinstance(text, list):
        text = " ".join(p.get("text", "") for p in text if isinstance(p, dict))
    if not (text or "").strip():
        raise TagError("tag backend returned no text (raise [tags] max_tokens for reasoning models)")
    return parse_reply(cfg, str(text))


def suggest(cfg, row: sqlite3.Row, analysis: sqlite3.Row | None, vision: bool, opener=urllib.request.urlopen
            ) -> tuple[list[str], str]:
    """(tags, source) for one photo. With vision, the model decides and strong rules are added; without it,
    every rule counts."""
    strong, weak = rule_tags(cfg, row, analysis)
    if vision:
        return implied(cfg, [*vision_tags(cfg, row, opener), *strong]), "vision+rules"
    return implied(cfg, [*strong, *weak]), "rules"


# --- drafts ------------------------------------------------------------------------------------------

def drafts(con: sqlite3.Connection, status: str | None = None, ids=None) -> dict[int, sqlite3.Row]:
    q, args = "SELECT * FROM tag_drafts", []
    if status:
        q += " WHERE status = ?"
        args.append(status)
    rows = {r["photo_id"]: r for r in con.execute(q, args)}
    if ids is not None:
        want = set(ids)
        rows = {k: v for k, v in rows.items() if k in want}
    return rows


def published(row: sqlite3.Row) -> list[str]:
    return json.loads(row["tags"]) if row["tags"] else []


def save(con: sqlite3.Connection, photo_id: int, tags: list[str], source: str, replace: bool = False) -> bool:
    """Store a suggestion. Never replaces an approved one; replaces an open or rejected one only with `replace`."""
    have = con.execute("SELECT status FROM tag_drafts WHERE photo_id = ?", (photo_id,)).fetchone()
    if have and (have["status"] == "approved" or not replace):
        return False
    now = db.now()
    con.execute(
        """INSERT INTO tag_drafts (photo_id, tags, status, source, created, updated) VALUES (?, ?, 'draft', ?, ?, ?)
           ON CONFLICT(photo_id) DO UPDATE SET tags = excluded.tags, status = 'draft', source = excluded.source,
             updated = excluded.updated""",
        (photo_id, json.dumps(tags), source, now, now))
    con.commit()
    return True


def approve(con: sqlite3.Connection, cfg, photo_id: int, tags: list[str] | None = None) -> list[str]:
    """Publish a photo's tags (on the next push): the draft as it is, or `tags` if given (an edit)."""
    if tags is None:
        row = con.execute("SELECT * FROM tag_drafts WHERE photo_id = ?", (photo_id,)).fetchone()
        if row is None:
            raise TagError(f"photo {photo_id} has no tag suggestion")
        tags = json.loads(row["tags"])
        source = row["source"]
    else:
        source = "edit"
    tags = clean(cfg, tags)
    now = db.now()
    con.execute("UPDATE photos SET tags = ? WHERE id = ?", (json.dumps(tags) if tags else None, photo_id))
    con.execute(
        """INSERT INTO tag_drafts (photo_id, tags, status, source, created, updated) VALUES (?, ?, 'approved', ?, ?, ?)
           ON CONFLICT(photo_id) DO UPDATE SET tags = excluded.tags, status = 'approved',
             source = CASE WHEN excluded.source = 'edit' THEN 'edit' ELSE tag_drafts.source END,
             updated = excluded.updated""",
        (photo_id, json.dumps(tags), source, now, now))
    con.commit()
    return tags


def reject(con: sqlite3.Connection, photo_id: int) -> None:
    """Drop a suggestion. Published tags stay as they are."""
    n = con.execute("UPDATE tag_drafts SET status = 'rejected', updated = ? WHERE photo_id = ? AND status != 'approved'",
                    (db.now(), photo_id)).rowcount
    con.commit()
    if not n:
        raise TagError(f"photo {photo_id} has no open tag suggestion")


def counts(con: sqlite3.Connection, cfg) -> dict[str, int]:
    """Published tag -> number of picked photos carrying it, in vocabulary order."""
    n = dict.fromkeys(vocabulary(cfg), 0)
    for r in con.execute("SELECT tags FROM photos WHERE status = 'picked' AND tags IS NOT NULL"):
        for t in json.loads(r["tags"]):
            if t in n:
                n[t] += 1
    return n
