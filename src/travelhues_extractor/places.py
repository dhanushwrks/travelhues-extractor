"""Gazetteer and heuristic place extraction. No network, no model.

Signals, same as the prototype:
  1. spaCy NER (en_core_web_sm) for GPE / LOC / FAC on Latin text, when that
     model happens to be installed. Missing spaCy is not an error.
  2. Capitalised phrase + place-type keyword regex (Fort, Beach, Palace, ...).
  3. Fuzzy match of 1-3 word windows against places_gazetteer.txt, after
     Devanagari -> Latin normalization.

``DESTINATIONS`` are gazetteer entries that name a city or region. The stub
extractor uses them as the trip destination instead of as a stop.
"""

from __future__ import annotations

import difflib
import re
from importlib.resources import files

from travelhues_extractor.translit import normalize

KEYWORDS = (
    "Fort|Palace|Beach|Temple|Mandir|Village|Market|Bazaar|Bazar|Lake|Valley|Falls|"
    "Waterfall|Park|Tower|Church|Cathedral|Pass|Stream|Island|Hanok|Mahal|Gate|Museum|"
    "Bridge|Road|Street|Garden|Hill|River|Cave|Monastery|Mall|Forest|Library|Statue|"
    "Shrine|Basilica|Ghat|Kund|Dwar|Jhula|Setu|Ashram|Hostel"
)
POI = re.compile(
    r"\b((?:[A-Z][\w'’-]+\s+){1,3}(?:" + KEYWORDS + r")s?)\b"
    r"|\b((?:" + KEYWORDS + r")\s+(?:of\s+)?[A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+)?)\b"
)
STOP = {
    "The",
    "A",
    "An",
    "And",
    "Or",
    "Then",
    "Go",
    "To",
    "At",
    "In",
    "Start",
    "Spend",
    "Day",
    "One",
    "Two",
    "Three",
    "This",
    "That",
    "You",
    "Your",
    "On",
    "Of",
}

# canonical name -> (ISO country, region or None)
DESTINATIONS: dict[str, tuple[str | None, str | None]] = {
    "Rishikesh": ("IN", "Uttarakhand"),
    "Haridwar": ("IN", "Uttarakhand"),
    "Dehradun": ("IN", "Uttarakhand"),
    "Mussoorie": ("IN", "Uttarakhand"),
    "Jaipur": ("IN", "Rajasthan"),
    "Manali": ("IN", "Himachal Pradesh"),
    "Kasol": ("IN", "Himachal Pradesh"),
    "Goa": ("IN", None),
    "North Goa": ("IN", "Goa"),
    "South Goa": ("IN", "Goa"),
    "Panjim": ("IN", "Goa"),
    "Dubai": ("AE", None),
    "Seoul": ("KR", None),
    "Bali": ("ID", None),
    "Ubud": ("ID", "Bali"),
    "Thailand": ("TH", None),
    "Bangkok": ("TH", None),
    "Phi Phi Islands": ("TH", None),
    "Varkala": ("IN", "Kerala"),
    "Ladakh": ("IN", None),
    "Leh": ("IN", "Ladakh"),
}

_NLP = None
_GAZ: list[tuple[str, str]] | None = None


def gazetteer_path():
    return files("travelhues_extractor").joinpath("data/places_gazetteer.txt")


def load_gazetteer() -> list[tuple[str, str]]:
    """Return (canonical, variant) pairs. Variants may be Devanagari aliases."""
    global _GAZ
    if _GAZ is None:
        out: list[tuple[str, str]] = []
        text = gazetteer_path().read_text(encoding="utf-8")
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [part.strip() for part in line.split("|") if part.strip()]
            if not parts:
                continue
            out.extend((parts[0], variant) for variant in parts)
        _GAZ = out
    return _GAZ


def spacy_ents(text: str) -> list[str]:
    """GPE/LOC/FAC entities when en_core_web_sm is installed, else []."""
    global _NLP
    try:
        if _NLP is None:
            import spacy

            _NLP = spacy.load("en_core_web_sm")
    except Exception:
        return []
    found: list[str] = []
    for ent in _NLP(text).ents:
        if ent.label_ in ("GPE", "LOC", "FAC") and ent.text not in found:
            found.append(ent.text)
    return found


def regex_pois(text: str) -> list[str]:
    found: list[str] = []
    keywords = set(KEYWORDS.split("|"))
    for match in POI.finditer(text):
        phrase = (match.group(1) or match.group(2)).strip()
        words = phrase.split()
        while words and words[0] in STOP:
            words = words[1:]
        phrase = " ".join(words)
        if not phrase or phrase in found:
            continue
        if len(words) == 1 and words[0] in keywords:
            continue
        found.append(phrase)
    return found


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def gazetteer_fuzzy(text: str, threshold: float = 0.78) -> list[list]:
    """Return [canonical, score, matched window] sorted by score descending."""
    entries = [(canon, normalize(variant)) for canon, variant in load_gazetteer()]
    words = [word.strip('.,!?;:"()[]') for word in text.split()]
    hits: dict[str, tuple[float, str]] = {}
    for size in (1, 2, 3):
        if len(words) < size:
            continue
        for i in range(len(words) - size + 1):
            window = " ".join(words[i : i + size])
            folded = normalize(window).replace(" ", "")
            if len(folded) < 3:
                continue
            for canon, variant in entries:
                folded_variant = variant.replace(" ", "")
                if len(folded_variant) < 3:
                    continue
                if (len(folded_variant) < 5 or len(folded) < 5) and _ratio(folded, folded_variant) < 0.85:
                    continue
                if abs(len(folded) - len(folded_variant)) > max(3, 0.35 * len(folded_variant)):
                    continue
                score = _ratio(folded, folded_variant)
                if score >= threshold and (canon not in hits or hits[canon][0] < score):
                    hits[canon] = (round(score, 2), window)
    ranked = [[canon, score, window] for canon, (score, window) in hits.items()]
    ranked.sort(key=lambda row: -row[1])
    return ranked


def extract(text: str, threshold: float = 0.78) -> dict:
    return {
        "spacy_ner": spacy_ents(text),
        "poi_regex": regex_pois(text),
        "gazetteer_fuzzy": gazetteer_fuzzy(text, threshold),
    }


def main(argv: list[str] | None = None) -> None:
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(description="Heuristic place extraction (no API).")
    parser.add_argument("file")
    parser.add_argument("--threshold", type=float, default=0.78)
    args = parser.parse_args(argv)
    text = open(args.file, encoding="utf-8").read()
    json.dump(extract(text, args.threshold), sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
