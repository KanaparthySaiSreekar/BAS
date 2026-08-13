"""Normalisation helpers shared by every provider adapter.

Cross-provider identity lives or dies here: BookMyShow and District spell the
same film and the same screen differently, so titles and venue names are
folded to a comparable form before anything is matched or linked.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

# Screen formats we recognise, longest first so "IMAX 3D" wins over "3D".
KNOWN_FORMATS = [
    "IMAX 3D",
    "IMAX 2D",
    "IMAX",
    "4DX 3D",
    "4DX",
    "ICE 3D",
    "ICE",
    "PXL",
    "EPIQ",
    "MX4D",
    "SCREENX",
    "DOLBY CINEMA",
    "DOLBY ATMOS",
    "ATMOS",
    "LUXE",
    "INSIGNIA",
    "GOLD",
    "PRIME",
    "RECLINER",
    "3D",
    "2D",
]

# Decorations BMS/District append to titles that are not part of the film.
_TITLE_NOISE = re.compile(
    r"\b(re[\s-]?release|4k|remastered|imax|3d|2d|hindi|telugu|tamil|kannada|malayalam"
    r"|english|dubbed|version|special\s+screening|premiere|fdfs)\b",
    re.IGNORECASE,
)
_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)
_WS = re.compile(r"\s+")

# Venue chain prefixes are kept, but the branch separator is not meaningful.
_VENUE_NOISE = re.compile(r"\b(cinemas?|cinema|theatres?|theaters?|multiplex|mall)\b", re.I)


def _fold(value: str) -> str:
    """Lowercase, strip accents and punctuation, squeeze whitespace."""
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _PUNCT.sub(" ", text.lower())
    return _WS.sub(" ", text).strip()


def norm_title(title: str) -> str:
    """Fold a movie title into a comparable key.

    "Dhurandhar (Telugu) - IMAX 2D" and "Dhurandhar" both fold to "dhurandhar".
    """
    text = _fold(title)
    text = _TITLE_NOISE.sub(" ", text)
    return _WS.sub(" ", text).strip()


def norm_venue(name: str) -> str:
    """Fold a cinema name: "PVR: Nexus, Koramangala" -> "pvr nexus koramangala"."""
    text = _fold(name)
    text = _VENUE_NOISE.sub(" ", text)
    return _WS.sub(" ", text).strip()


def extract_format(*candidates: str | None) -> str:
    """Pull a screen format out of provider attribute strings.

    Providers stuff format into free text ("2D SCREEN 3 DOLBY ATMOS"), so we
    look for the most specific known token and fall back to a cleaned-up
    version of the first non-empty candidate.
    """
    haystack = " ".join(c for c in candidates if c).upper()
    if not haystack:
        return ""
    for fmt in KNOWN_FORMATS:
        if re.search(rf"\b{re.escape(fmt)}\b", haystack):
            return fmt
    return _WS.sub(" ", haystack).strip()[:64]


def extract_language(value: str | None) -> str | None:
    """BMS renders language as "Telugu • 2D" in a sticky header row."""
    if not value:
        return None
    head = value.split("•")[0].strip()
    head = re.sub(r"[()\[\]]", "", head).strip()
    return head or None


def to_float(value: Any) -> float | None:
    """Provider prices arrive as "190.00", 190, or None."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def content_hash(payload: Any) -> str:
    """Stable hash of the fields that matter, for change detection."""
    blob = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def title_similarity(a: str, b: str) -> float:
    """0..1 similarity between two normalised titles (cross-provider linking)."""
    from difflib import SequenceMatcher

    left, right = norm_title(a), norm_title(b)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return SequenceMatcher(None, left, right).ratio()
