"""Judging what a search provider answered: relevance and off-topic rows.

Some providers answer a query with rows about something else entirely (Cyrillic
queries are a common trigger). ``relevance`` counts how many rows mention the
query at all, so the search loop can treat an all-off-topic answer like an empty
one and ask the next provider, saying so in the response instead of passing the
rows on.
"""
from __future__ import annotations

import re

_WORD = re.compile(r"\w{3,}", re.UNICODE)


def query_stems(query: str) -> list[str]:
    """Word stems to look for: the first four letters of every word of three or more."""
    return sorted({word.casefold()[:4] for word in _WORD.findall(query) if not word.isdigit()})


def relevance(query: str, results: list[dict[str, str]]) -> tuple[int, int] | None:
    """``(rows mentioning a query word, rows)``; None when the query has no words to check."""
    stems = query_stems(query)
    if not stems or not results:
        return None
    hits = 0
    for row in results:
        text = " ".join(str(row.get(key) or "") for key in ("title", "snippet", "url")).casefold()
        if any(stem in text for stem in stems):
            hits += 1
    return hits, len(results)


def off_topic(query: str, results: list[dict[str, str]]) -> bool:
    """True when not one row mentions any word of the query."""
    measured = relevance(query, results)
    return measured is not None and measured[0] == 0


# ------------------------------------------------ Cyrillic fallback
#
# WHY this lives here: a provider can mangle Cyrillic words or return mostly
# unrelated indexed pages. A best-effort transliteration is the cheap bridge: it
# keeps the words recognizable to a provider that indexes Latin, and it is only
# ever a FALLBACK - an operator who can write the query in Latin or English should.

CYRILLIC_RANGES = ((0x0400, 0x048F), (0x0490, 0x04FF))
TRANSLIT_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh",
    "з": "z", "и": "i", "й": "j", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def has_cyrillic(text: Any) -> bool:
    """Whether any character of ``text`` sits in the Cyrillic blocks."""
    for char in str(text or ""):
        if any(low <= ord(char) <= high for low, high in CYRILLIC_RANGES):
            return True
    return False


def transliterate(text: Any) -> str | None:
    """The Latin shape of a Cyrillic query; None when there is nothing to convert.

    Lowercase output: engines fold case anyway, and a folded query is what the
    cache key uses. Characters outside Cyrillic pass through untouched.
    """
    if not has_cyrillic(text):
        return None
    out = []
    for char in str(text):
        low = ord(char)
        if any(block_low <= low <= block_high for block_low, block_high in CYRILLIC_RANGES):
            out.append(TRANSLIT_MAP.get(char.lower(), char))
        else:
            out.append(char)
    return "".join(out).casefold().strip() or None
