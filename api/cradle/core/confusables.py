"""Folding text for security checks: lookalike characters become the plain letters they imitate.

A check that reads only plain ASCII is easy to dodge: fullwidth letters, Cyrillic or Greek lookalikes
("еvil" with a Cyrillic e), ideographic dots ("evil。com"), zero width characters inside a word, or
letter spacing ("i g n o r e"). fold() undoes those for matching only; stored and shown text never change.
fold_with_map() also returns, for each folded character, where it came from in the original, so a match
found in the folded text can be cut out of the original.
"""

import unicodedata

# Characters dropped before matching: zero width and format characters, the soft hyphen.
_DROP = frozenset("​‌‍‎‏⁠⁡⁢⁣⁤﻿­")
# Dots that read as a full stop in an address.
_DOTS = frozenset("。．｡﹒․‧・··⸱⸳˙")
# Cyrillic and Greek letters (lower case, after casefold) that look like Latin ones.
_LOOKALIKE = {
    "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c",
    "т": "t", "у": "y", "х": "x", "і": "i", "ї": "i", "ј": "j", "ѕ": "s", "ԁ": "d", "ԛ": "q", "ԝ": "w",
    "һ": "h", "ӏ": "l", "ɡ": "g", "ı": "i", "ℓ": "l",
    "α": "a", "β": "b", "ε": "e", "η": "n", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t",
    "υ": "u", "χ": "x", "ω": "w", "ϲ": "c", "ϳ": "j",
}  # fmt: skip


def _fold_char(ch: str) -> str:
    if ch in _DROP:
        return ""
    out = []
    for part in unicodedata.normalize("NFKC", ch).casefold():
        if part in _DOTS:
            out.append(".")
        elif part not in _DROP:
            out.append(_LOOKALIKE.get(part, part))
    return "".join(out)


def fold_with_map(text: str) -> tuple[str, list[int]]:
    """The folded text (NFKC, lower case, lookalikes and dots made plain, format characters dropped) and,
    for each folded character, the index of the original character it came from, plus len(text) last."""
    chars: list[str] = []
    origins: list[int] = []
    for index, ch in enumerate(text):
        for part in _fold_char(ch):
            chars.append(part)
            origins.append(index)
    origins.append(len(text))
    return "".join(chars), origins


def fold(text: str) -> str:
    return fold_with_map(text)[0]
