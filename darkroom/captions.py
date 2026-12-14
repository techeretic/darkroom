"""Caption drafts: write a short caption per photo, keep it as a draft, and publish it only once approved.

Drafts never touch a published caption. `approve` is the only thing that writes photos.caption, and the
manifest picks the new caption up on the next push. Drafts come from a pluggable backend:

* ``openai``: any OpenAI-compatible chat endpoint that accepts images (a hosted API, or a local server such as
  vLLM, llama.cpp or Ollama). It is sent a small, metadata-free render of the photo plus the facts below.
* ``export`` / ``import``: write a prompt pack (small images + facts + rules) to caption elsewhere, by hand or
  with any tool, then read the captions back from a JSONL file.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path

from . import db
from .manifest import camera_name
from .util import shutter

STATUSES = ("draft", "approved", "rejected")

# Built-in rules, sent to the backend and written into every prompt pack. A [captions] style file is added
# after them, so a photographer's own voice guide can refine or override the defaults.
RULES = """\
Write one caption for this photograph, as the photographer, in the first person.
- One or two short, plain sentences. Talk like a person, not a brochure.
- Ground it in what is in the frame and in the facts given (lens, focal length, shutter, aperture, ISO, time).
  Mention a setting only when it explains the picture (a long exposure, a high ISO, a very long or wide lens).
- Never invent memories: who was there, how long you waited, how you felt, what happened before or after.
- Name a place or species only if the facts or the photo make it certain; otherwise describe it.
- Each caption stands alone: photos are shown shuffled, so never say "again", "the same" or refer to another photo.
- No em dashes. No aphorisms or clever closing lines. No lists of adjectives.
- Never give away where the photographer lives (home, backyard, street names, neighbourhood).
Reply with the caption text only."""

# Phrases that make a caption read as generated. Extended by [captions] banned.
BANNED = (
    "testament", "tapestry", "symphony", "delve", "whisper", "dance of", "seamless", "serene", "breathtaking",
    "majestic", "captur", "it's not ", "reminder of", "nature's", "in all its glory", "a moment frozen",
    "stunning", "awe-inspiring", "embrace", "vibrant",
)
_BACKREF = re.compile(r"\b(again|the same (?:bird|one|spot|view|place|tree|animal)|another one)\b", re.I)


class CaptionError(Exception):
    pass


# --- facts and rules ---------------------------------------------------------------------------------

def facts(row: sqlite3.Row, cfg, analysis: sqlite3.Row | None = None) -> dict:
    """What a caption may rely on: the photo's own metadata and what analysis found. Nothing else."""
    f = {
        "album": row["album_title"],
        "taken": row["taken"][:16].replace("T", " ") if row["taken"] else None,
        "camera": camera_name(row["make"], row["model"], cfg["exif"]["camera_names"]),
        "lens": row["lens"],
        "focal_mm": round(row["focal"]) if row["focal"] else None,
        # Adapted and manual lenses often record nonsense apertures; drop anything no real lens has.
        "aperture": f"f/{row['fnumber']:g}" if row["fnumber"] and 0.7 <= row["fnumber"] <= 64 else None,
        "shutter": _secs(shutter(row["exposure"])) if row["exposure"] else None,
        "iso": row["iso"],
        "title": (row["title"] or row["src_title"] or "").strip() or None,
    }
    if analysis is not None:
        sp = json.loads(analysis["species"] or "[]")
        sc = json.loads(analysis["scenes"] or "[]")
        f["species"] = sorted({s["name"] for s in sp if isinstance(s, dict) and s.get("name")}) or None
        f["scenes"] = [s["name"] for s in sc[:3] if isinstance(s, dict)] or None
    return {k: v for k, v in f.items() if v not in (None, "", [])}


def _secs(s: str | None) -> str | None:
    return s if not s or s.endswith("s") else s + "s"


def rules(cfg) -> str:
    style = cfg["captions"]["style"]
    if not style:
        return RULES
    p = cfg.path(style)
    if not p.is_file():
        raise CaptionError(f"[captions] style file not found: {p}")
    return f"{RULES}\n\nThe photographer's own style guide follows. Where it disagrees with the rules above, it wins.\n\n" \
           f"{p.read_text().strip()}"


def lint(text: str, cfg) -> list[str]:
    """Problems that make a caption read as generated, or break the rules. Empty means clean."""
    out = []
    t = text.strip()
    if not t:
        return ["empty"]
    if "—" in t or "–" in t:
        out.append("em dash")
    low = t.lower()
    for b in (*BANNED, *cfg["captions"]["banned"]):
        if b.lower() in low:
            out.append(f"phrase: {b.strip()}")
    m = _BACKREF.search(t)
    if m:
        out.append(f"refers to another photo: {m.group(0)}")
    if len(t) > cfg["captions"]["max_chars"]:
        out.append(f"too long ({len(t)} > {cfg['captions']['max_chars']})")
    if t.startswith(("Here is", "Caption:", "Sure")):
        out.append("model preamble")
    return out


# --- drafts ------------------------------------------------------------------------------------------

def drafts(con: sqlite3.Connection, status: str | None = None, ids=None) -> dict[int, sqlite3.Row]:
    q, args = "SELECT * FROM caption_drafts", []
    if status:
        q += " WHERE status = ?"
        args.append(status)
    rows = {r["photo_id"]: r for r in con.execute(q, args)}
    if ids is not None:
        want = set(ids)
        rows = {k: v for k, v in rows.items() if k in want}
    return rows


def save(con: sqlite3.Connection, cfg, photo_id: int, text: str, source: str, replace: bool = False) -> bool:
    """Store a draft. Never replaces an approved one; replaces a draft or rejected one only with `replace`."""
    text = " ".join(text.split())
    have = con.execute("SELECT status FROM caption_drafts WHERE photo_id = ?", (photo_id,)).fetchone()
    if have and (have["status"] == "approved" or not replace):
        return False
    now = db.now()
    con.execute(
        """INSERT INTO caption_drafts (photo_id, text, status, source, lint, created, updated)
           VALUES (?, ?, 'draft', ?, ?, ?, ?)
           ON CONFLICT(photo_id) DO UPDATE SET text = excluded.text, status = 'draft', source = excluded.source,
             lint = excluded.lint, updated = excluded.updated""",
        (photo_id, text, source, json.dumps(lint(text, cfg)), now, now))
    con.commit()
    return True


def edit(con: sqlite3.Connection, cfg, photo_id: int, text: str) -> None:
    """The photographer's own edit of a draft (or of an approved caption, which goes back to draft)."""
    text = " ".join(text.split())
    now = db.now()
    con.execute(
        """INSERT INTO caption_drafts (photo_id, text, status, source, lint, created, updated)
           VALUES (?, ?, 'draft', 'edit', ?, ?, ?)
           ON CONFLICT(photo_id) DO UPDATE SET text = excluded.text, status = 'draft', source = 'edit',
             lint = excluded.lint, updated = excluded.updated""",
        (photo_id, text, json.dumps(lint(text, cfg)), now, now))
    con.commit()


def approve(con: sqlite3.Connection, cfg, photo_id: int, text: str | None = None, force: bool = False,
            source: str | None = None) -> str:
    """Publish a draft as the photo's caption (on the next push). Refuses a draft that fails lint unless forced.
    With `source` (a candidate's source), records where the approved text came from."""
    if text is not None:
        edit(con, cfg, photo_id, text)
        same = [c["source"] for c in con.execute(
            "SELECT source, text FROM caption_candidates WHERE photo_id = ?", (photo_id,))
            if " ".join(c["text"].split()) == " ".join(text.split())]
        # The text decides: a candidate it matches word for word is the source, whatever was clicked last.
        label = (source if source in same else same[0]) if same else (f"edit:{source}" if source else None)
        if label:
            con.execute("UPDATE caption_drafts SET source = ? WHERE photo_id = ?", (label, photo_id))
    row = con.execute("SELECT * FROM caption_drafts WHERE photo_id = ?", (photo_id,)).fetchone()
    if row is None:
        raise CaptionError(f"photo {photo_id} has no caption draft")
    problems = lint(row["text"], cfg)
    if problems and not force:
        raise CaptionError(f"photo {photo_id}: {', '.join(problems)} (fix it, or approve with --force)")
    con.execute("UPDATE photos SET caption = ? WHERE id = ?", (row["text"], photo_id))
    con.execute("UPDATE caption_drafts SET status = 'approved', updated = ? WHERE photo_id = ?", (db.now(), photo_id))
    con.commit()
    return row["text"]


def reject(con: sqlite3.Connection, photo_id: int) -> None:
    """Drop a draft. The published caption, if any, stays as it is."""
    n = con.execute("UPDATE caption_drafts SET status = 'rejected', updated = ? WHERE photo_id = ? AND status != 'approved'",
                    (db.now(), photo_id)).rowcount
    con.commit()
    if not n:
        raise CaptionError(f"photo {photo_id} has no open caption draft")


# --- candidates (comparing several sources on the same photos) ---------------------------------------

def add_candidate(con: sqlite3.Connection, cfg, photo_id: int, source: str, text: str,
                  seconds: float | None = None) -> None:
    text = " ".join(text.split())
    con.execute(
        """INSERT INTO caption_candidates (photo_id, source, text, lint, seconds, created) VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(photo_id, source) DO UPDATE SET text = excluded.text, lint = excluded.lint,
             seconds = excluded.seconds, created = excluded.created""",
        (photo_id, source, text, json.dumps(lint(text, cfg)), seconds, db.now()))


def candidates(con: sqlite3.Connection, ids=None) -> dict[int, list[sqlite3.Row]]:
    out: dict[int, list[sqlite3.Row]] = {}
    for r in con.execute("SELECT * FROM caption_candidates ORDER BY source"):
        if ids is None or r["photo_id"] in ids:
            out.setdefault(r["photo_id"], []).append(r)
    return out


def read_run(con: sqlite3.Connection, path: Path, source: str | None = None) -> list[tuple[int, str, str, float | None]]:
    """A `captions draft --out` file (or any JSONL with id and caption). The source is --name, the line's
    model, or the file name."""
    items = read_import(con, path)
    meta = {}
    for line in path.read_text().splitlines():
        if line.strip():
            d = json.loads(line)
            meta[str(d["id"])] = d
    out = []
    by_public = {r["public_id"]: r["id"] for r in con.execute("SELECT id, public_id FROM photos WHERE public_id IS NOT NULL")}
    rev = {v: k for k, v in by_public.items()}
    for pid, text in items:
        m = meta.get(str(pid)) or meta.get(rev.get(pid, ""), {}) or {}
        out.append((pid, text, source or m.get("model") or path.stem, m.get("seconds")))
    return out


# --- images ------------------------------------------------------------------------------------------

def image(row: sqlite3.Row, width: int) -> bytes:
    """A small JPEG of the photo with every bit of metadata stripped (no GPS ever leaves the machine)."""
    import pyvips

    im = pyvips.Image.thumbnail(str(Path(row["root"]) / row["path"]), width, height=width, size="down")
    if im.interpretation not in ("srgb", "b-w"):
        im = im.colourspace("srgb")
    if im.hasalpha():
        im = im.flatten()
    return im.jpegsave_buffer(Q=82, strip=True)


# --- backends ----------------------------------------------------------------------------------------

def openai_draft(cfg, row: sqlite3.Row, f: dict, rule_text: str, opener=urllib.request.urlopen) -> str:
    """One caption from an OpenAI-compatible /chat/completions endpoint that accepts image input."""
    c = cfg["captions"]
    if not c["url"] or not c["model"]:
        raise CaptionError("set [captions] url and model for the openai backend")
    img = base64.b64encode(image(row, c["image_width"])).decode()
    body = {
        **(c["extra"] or {}),
        "model": c["model"],
        "temperature": c["temperature"],
        "max_tokens": c["max_tokens"],
        "messages": [
            {"role": "system", "content": rule_text},
            {"role": "user", "content": [
                {"type": "text", "text": "Facts about this photo (JSON):\n" + json.dumps(f, ensure_ascii=False)},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}},
            ]},
        ],
    }
    headers = {"Content-Type": "application/json"}
    key = os.environ.get(c["api_key_env"]) if c["api_key_env"] else None
    if key:
        headers["Authorization"] = f"Bearer {key}"
    url = c["url"].rstrip("/") + "/chat/completions"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with opener(req, timeout=c["timeout_s"]) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise CaptionError(f"caption backend answered {e.code}: {e.read()[:200]!r}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise CaptionError(f"caption backend unreachable: {e}") from None
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise CaptionError("caption backend sent an unexpected reply") from None
    if isinstance(text, list):  # some servers return content parts
        text = " ".join(p.get("text", "") for p in text if isinstance(p, dict))
    text = re.sub(r"(?s)<think>.*?</think>", "", str(text or ""))  # servers that inline their reasoning
    text = " ".join(text.strip().strip('"').split())
    if not text:
        raise CaptionError("caption backend returned no text (raise [captions] max_tokens for reasoning models)")
    return text


def export_pack(cfg, rows: list[sqlite3.Row], analysis: dict, out: Path) -> int:
    """Write a prompt pack: RULES.md, images/<id>.jpg and photos.jsonl with the facts per photo.
    Caption them anywhere, then `darkroom captions import` a JSONL of {"id": ..., "caption": ...} lines."""
    (out / "images").mkdir(parents=True, exist_ok=True)
    (out / "RULES.md").write_text(rules(cfg) + "\n")
    with open(out / "photos.jsonl", "w") as fh:
        for r in rows:
            (out / "images" / f"{r['id']}.jpg").write_bytes(image(r, cfg["captions"]["image_width"]))
            fh.write(json.dumps({"id": r["id"], "image": f"images/{r['id']}.jpg",
                                 "facts": facts(r, cfg, analysis.get(r["id"])), "caption": ""},
                                ensure_ascii=False) + "\n")
    return len(rows)


def read_import(con: sqlite3.Connection, path: Path) -> list[tuple[int, str]]:
    """Parse a JSONL of {"id": photo id or public id, "caption": text}. Blank captions are skipped."""
    by_public = {r["public_id"]: r["id"] for r in con.execute("SELECT id, public_id FROM photos WHERE public_id IS NOT NULL")}
    known = {r["id"] for r in con.execute("SELECT id FROM photos")}
    out = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            key, text = d["id"], (d.get("caption") or "").strip()
        except (ValueError, KeyError, TypeError):
            raise CaptionError(f"{path}:{n}: expected a JSON object with id and caption") from None
        if not text:
            continue
        pid = key if isinstance(key, int) else by_public.get(str(key))
        if pid is None and str(key).isdigit():
            pid = int(key)
        if pid not in known:
            raise CaptionError(f"{path}:{n}: unknown photo {key!r}")
        out.append((pid, text))
    return out
