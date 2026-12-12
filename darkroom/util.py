"""Small helpers: ids, slugs, folder names."""

from __future__ import annotations

import re
import secrets
import unicodedata

# No 0/1/i/l/o so ids survive being read aloud or typed from a print.
ID_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"


def new_id(length: int = 6) -> str:
    return "".join(secrets.choice(ID_ALPHABET) for _ in range(length))


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return text or "untitled"


_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|december|"
    "sept|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec"
)
# "JUL_01_", "Aug_13th_", "01_Jul_", "2025-07-01_", "03_" at the start of a folder name.
_DATE_PREFIX = re.compile(
    rf"^(?:(?:{_MONTHS})[_\- ]*\d{{1,2}}(?:st|nd|rd|th)?"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?[_\- ]*(?:{_MONTHS})"
    rf"|\d{{4}}[-_]\d{{2}}[-_]\d{{2}}"
    rf"|\d{{1,2}})[_\- ]+",
    re.IGNORECASE,
)


def humanize_folder(name: str) -> str:
    """'JUL_01_Alaska' -> 'Alaska', 'FEB_06_MacroAtHome' -> 'Macro At Home'."""
    text = _DATE_PREFIX.sub("", name) or name
    text = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    text = re.sub(r"[_\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return name
    return text[0].upper() + text[1:]


def shutter(seconds: float | None) -> str | None:
    if not seconds:
        return None
    if seconds >= 1:
        return f"{seconds:g}s"
    return f"1/{round(1 / seconds)}"


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"
