"""Minimal Devanagari -> Latin transliteration for fuzzy place-name matching.

Ported from the prototype. No third-party transliteration library: the output only
has to be close enough for difflib to line up Hindi and Hinglish spellings of the
same place (Rishikesh / ऋषिकेश).
"""

from __future__ import annotations

import re

VOWELS = {
    "अ": "a",
    "आ": "aa",
    "इ": "i",
    "ई": "ee",
    "उ": "u",
    "ऊ": "oo",
    "ऋ": "ri",
    "ए": "e",
    "ऐ": "ai",
    "ओ": "o",
    "औ": "au",
    "ऑ": "o",
}
MATRAS = {
    "ा": "aa",
    "ि": "i",
    "ी": "ee",
    "ु": "u",
    "ू": "oo",
    "ृ": "ri",
    "े": "e",
    "ै": "ai",
    "ो": "o",
    "ौ": "au",
    "ॉ": "o",
}
CONSONANTS = {
    "क": "k",
    "ख": "kh",
    "ग": "g",
    "घ": "gh",
    "ङ": "n",
    "च": "ch",
    "छ": "chh",
    "ज": "j",
    "झ": "jh",
    "ञ": "n",
    "ट": "t",
    "ठ": "th",
    "ड": "d",
    "ढ": "dh",
    "ण": "n",
    "त": "t",
    "थ": "th",
    "द": "d",
    "ध": "dh",
    "न": "n",
    "प": "p",
    "फ": "ph",
    "ब": "b",
    "भ": "bh",
    "म": "m",
    "य": "y",
    "र": "r",
    "ल": "l",
    "व": "v",
    "श": "sh",
    "ष": "sh",
    "स": "s",
    "ह": "h",
    "क़": "q",
    "ख़": "kh",
    "ग़": "g",
    "ज़": "z",
    "ड़": "d",
    "ढ़": "dh",
    "फ़": "f",
    "य़": "y",
}


def dev2lat(text: str) -> str:
    """Transliterate a Devanagari string to a rough Latin spelling."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in CONSONANTS:
            base = CONSONANTS[ch]
            if nxt == "्":
                out.append(base)
                i += 2
                continue
            if nxt in MATRAS:
                out.append(base + MATRAS[nxt])
                i += 2
                continue
            out.append(base + "a")
            i += 1
            continue
        if ch in VOWELS:
            out.append(VOWELS[ch])
            i += 1
            continue
        if ch in ("ं", "ँ"):
            out.append("n")
            i += 1
            continue
        if ch in ("\u200d", "\u200c", "्", "़"):
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def normalize(text: str) -> str:
    """Lowercase Latin form used for loose place-name comparison.

    Collapses a few systematic spelling differences (ph/f, aa/a, doubled letters)
    so a Devanagari gazetteer alias can match Hinglish speech-to-text.
    """
    text = dev2lat(text).lower()
    text = text.replace("ph", "f").replace("w", "v").replace("ee", "i").replace("oo", "u")
    text = text.replace("aa", "a")
    text = re.sub(r"[^a-z ]", "", text)
    text = re.sub(r"(.)\1+", r"\1", text)
    return text.strip()
