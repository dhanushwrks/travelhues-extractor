"""Structured extraction: Gemini when GEMINI_API_KEY is set, otherwise a stub.

The stub is deterministic. It uses the gazetteer / regex place pass plus a few
day-map and "unnamed mention" heuristics. It does not call the network.

Gemini is asked for the same intermediate JSON. The builder, not the model,
assigns ``p`` / ``a`` / ``b`` / ``m`` ids and fills the 1.1 envelope.
"""

from __future__ import annotations

import json
import os
import re

from travelhues_extractor.places import DESTINATIONS, extract

WORD_DAYS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
DAY_TOKEN = re.compile(
    r"\bday\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
    re.I,
)
RANGE_RE = re.compile(
    r"day\s*(\d+)\s*(?:-|–|—|to)\s*day\s*(\d+)\s*[:\-–—]\s*([^\n\r]+)",
    re.I,
)
SINGLE_RE = re.compile(r"day\s*(\d+)\s*[:\-–—]\s*([^\n\r]+)", re.I)
GENERIC = (
    (re.compile(r"\blog bridge\b", re.I), "ambiguous", "Possible misheard bridge or path name."),
    (
        re.compile(r"\b(?:the|a|an|local|night|street)\s+market\b", re.I),
        "too_generic",
        "Unnamed market; not enough to pick a place.",
    ),
)
TRANSPORT = (
    ("ziplining", "zipline"),
    ("zipline", "zipline"),
    ("zip-line", "zipline"),
    ("cable car", "cable_car"),
    ("ferry", "ferry"),
    ("boat", "boat"),
    ("metro", "metro"),
    ("train", "train"),
    ("flight", "flight"),
)

INTERMEDIATE_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "reel_type": {
            "type": "string",
            "enum": [
                "day_itinerary",
                "listicle",
                "single_place",
                "food_crawl",
                "hotel_review",
                "tips_only",
                "vlog",
                "transport_guide",
                "other",
            ],
        },
        "reel_type_confidence": {"type": "number"},
        "destination": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "region": {"type": "string"},
                "country_code": {"type": "string"},
                "confidence": {"type": "number"},
            },
            "required": ["name"],
        },
        "places": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "as_said": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": ["stay", "food", "activity", "sightseeing", "shop"],
                    },
                    "kind": {"type": "string"},
                    "area_hint": {"type": "string"},
                    "day": {"type": "integer"},
                    "name_source": {
                        "type": "string",
                        "enum": [
                            "spoken",
                            "caption",
                            "caption_corrected",
                            "llm_corrected",
                            "knowledge_expanded",
                            "ocr",
                        ],
                    },
                    "quote": {"type": "string"},
                },
                "required": ["name"],
            },
        },
        "unresolved_mentions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "raw_text": {"type": "string"},
                    "reason": {
                        "type": "string",
                        "enum": ["ambiguous", "garbled", "not_a_place", "too_generic", "unknown"],
                    },
                    "hint": {"type": "string"},
                    "day": {"type": "integer"},
                    "quote": {"type": "string"},
                },
                "required": ["raw_text", "reason"],
            },
        },
        "day_map": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["not_applicable", "consistent", "needs_confirmation", "confirmed"],
                },
                "entries": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "reel_day": {"type": "integer"},
                            "trip_day": {"type": "integer"},
                            "location": {"type": "string"},
                            "basis": {
                                "type": "string",
                                "enum": [
                                    "same_numbering",
                                    "caption_stated",
                                    "transcript_stated",
                                    "inferred_from_places",
                                    "caption_only",
                                    "user_confirmed",
                                    "unknown",
                                ],
                            },
                            "confidence": {"type": "number"},
                            "note": {"type": "string"},
                            "quote": {"type": "string"},
                        },
                    },
                },
            },
        },
        "commutes": {"type": "array"},
        "tips": {"type": "array"},
    },
    "required": ["title", "reel_type", "places", "unresolved_mentions", "day_map"],
}


def gemini_model() -> str:
    return os.environ.get("GEMINI_MODEL", "").strip() or "gemini-2.5-flash"


def _day_number(token: str) -> int:
    token = token.lower()
    return int(token) if token.isdigit() else WORD_DAYS[token]


def day_before(text: str, pos: int) -> int | None:
    """Last 'day N' / 'day one' marker at or before ``pos``."""
    last = None
    for match in DAY_TOKEN.finditer(text or ""):
        if match.start() <= pos:
            last = _day_number(match.group(1))
        else:
            break
    return last


def _clean_location(raw: str) -> str:
    raw = raw.strip()
    raw = re.split(r"[|•]", raw)[0]
    raw = re.sub(r"[^\w\s'&.-]", "", raw, flags=re.UNICODE)
    raw = re.split(r"\s{2,}", raw)[0].strip(" -:\t.")
    return raw[:80]


def parse_caption_days(caption: str | None) -> list[tuple[int, int, str]]:
    """Caption ranges such as ``Day 1 - Day 4 : Seoul`` and ``Day 5- Day 6 - Busan``.

    Returns ``(start_day, end_day, location)`` inclusive. A single ``Day 3 - Busan``
    line is a one-day range. Lines already consumed by a multi-day range are skipped.
    """
    if not caption:
        return []
    ranges: list[tuple[int, int, str]] = []
    occupied: list[tuple[int, int]] = []
    for match in RANGE_RE.finditer(caption):
        start, end = int(match.group(1)), int(match.group(2))
        if end < start:
            start, end = end, start
        location = _clean_location(match.group(3))
        if re.match(r"day\s*\d+", location, re.I):
            continue
        ranges.append((start, end, location))
        occupied.append(match.span())
    for match in SINGLE_RE.finditer(caption):
        if any(start <= match.start() < end for start, end in occupied):
            continue
        location = _clean_location(match.group(2))
        if not location or re.match(r"day\s*\d+", location, re.I):
            continue
        day = int(match.group(1))
        ranges.append((day, day, location))
    return ranges


def _find(haystack: str, *needles: str) -> int | None:
    folded = haystack.lower()
    best: int | None = None
    for needle in needles:
        if not needle:
            continue
        idx = folded.find(needle.lower())
        if idx >= 0 and (best is None or idx < best):
            best = idx
    return best


def _kind_and_category(name: str) -> tuple[str, str]:
    lowered = name.lower()
    table = (
        ("palace", "palace", "sightseeing"),
        ("fort", "fort", "sightseeing"),
        ("temple", "temple", "sightseeing"),
        ("mandir", "temple", "sightseeing"),
        ("beach", "beach", "sightseeing"),
        ("museum", "museum", "sightseeing"),
        ("park", "park", "sightseeing"),
        ("tower", "tower", "sightseeing"),
        ("lake", "lake", "sightseeing"),
        ("island", "island", "sightseeing"),
        ("village", "village", "sightseeing"),
        ("falls", "waterfall", "sightseeing"),
        ("waterfall", "waterfall", "sightseeing"),
        ("cafe", "cafe", "food"),
        ("restaurant", "restaurant", "food"),
        ("market", "market", "shop"),
        ("bazaar", "market", "shop"),
        ("bazar", "market", "shop"),
        ("mall", "mall", "shop"),
        ("hotel", "hotel", "stay"),
        ("hostel", "hostel", "stay"),
        ("ashram", "ashram", "stay"),
    )
    for token, kind, category in table:
        if token in lowered:
            return kind, category
    return "place", "sightseeing"


def _in(haystack: str | None, needle: str) -> bool:
    return bool(haystack and needle and needle.lower() in haystack.lower())


def build_day_map(
    *,
    reel_days: list[int],
    caption: str | None,
    destination_name: str | None,
    transcript_text: str,
) -> dict:
    """Reel-day -> trip-day map from spoken day numbers and caption ranges.

    A caption day with no narration (Busan on a Seoul reel, for example) is an
    entry with ``reel_day: null`` and basis ``caption_only``. That mismatch, or
    more than one caption location, sets ``needs_confirmation``. The builder
    adds the non-blocking ``needs_input`` prompt.
    """
    ranges = parse_caption_days(caption)
    reel = sorted(set(reel_days))
    if not reel and not ranges:
        return {
            "status": "not_applicable",
            "reel_days_count": 0,
            "trip_days_count": None,
            "entries": [],
        }
    entries: list[dict] = []
    if ranges:
        locations = {loc for _, _, loc in ranges if loc}
        multi = len(locations) > 1
        covered: set[int] = set()
        for start, end, location in ranges:
            for day in range(start, end + 1):
                covered.add(day)
                if day in reel:
                    basis = "caption_stated" if multi else "same_numbering"
                    entries.append(
                        {
                            "reel_day": day,
                            "trip_day": day,
                            "location": location or destination_name,
                            "basis": basis,
                            "confidence": 0.8 if multi else 0.9,
                            "note": None,
                            "quote": _day_quote(transcript_text, caption, day),
                        }
                    )
                else:
                    entries.append(
                        {
                            "reel_day": None,
                            "trip_day": day,
                            "location": location or destination_name,
                            "basis": "caption_only",
                            "confidence": 0.7,
                            "note": "Listed in the caption; the reel does not narrate this day.",
                            "quote": _day_quote(None, caption, day),
                        }
                    )
        for day in reel:
            if day not in covered:
                entries.append(
                    {
                        "reel_day": day,
                        "trip_day": day,
                        "location": destination_name,
                        "basis": "transcript_stated",
                        "confidence": 0.6,
                        "note": None,
                        "quote": _day_quote(transcript_text, None, day),
                    }
                )
        caption_only = any(entry["reel_day"] is None for entry in entries)
        status = "needs_confirmation" if caption_only or multi else "consistent"
    else:
        contiguous = reel == list(range(reel[0], reel[-1] + 1)) and reel[0] == 1
        basis = "same_numbering" if contiguous else "transcript_stated"
        for day in reel:
            entries.append(
                {
                    "reel_day": day,
                    "trip_day": day,
                    "location": destination_name,
                    "basis": basis,
                    "confidence": 0.75,
                    "note": None,
                    "quote": _day_quote(transcript_text, caption, day),
                }
            )
        status = "consistent"
    entries.sort(key=lambda entry: (entry["trip_day"] is None, entry["trip_day"] or 0, entry["reel_day"] or 0))
    trip_days = sorted({entry["trip_day"] for entry in entries if entry["trip_day"] is not None})
    return {
        "status": status,
        "reel_days_count": len(reel),
        "trip_days_count": len(trip_days) if trip_days else None,
        "entries": entries,
    }


def _day_quote(transcript: str | None, caption: str | None, day: int) -> str | None:
    pattern = re.compile(rf"\bday\s+0*{day}\b", re.I)
    for source in (transcript, caption):
        if not source:
            continue
        match = pattern.search(source)
        if match:
            start = source.rfind(" ", 0, match.start())
            start = 0 if start < 0 else start + 1
            words = list(re.finditer(r"\S+", source[start:]))
            if not words:
                continue
            end = words[min(24, len(words) - 1)].end()
            return source[start : start + end]
    return None


def _commute(transcript: str, places: list[dict]) -> list[dict]:
    if len(places) < 2 or not transcript:
        return []
    folded = transcript.lower()
    found = None
    at = None
    for needle, mode in TRANSPORT:
        idx = folded.find(needle)
        if idx >= 0 and (at is None or idx < at):
            found, at = (needle, mode), idx
    if not found or at is None:
        return []
    needle, mode = found
    before = [place for place in places if place["position"] <= at]
    after = [place for place in places if place["position"] > at]
    origin = before[-1] if before else places[0]
    dest = after[0] if after else places[1]
    if origin["name"] == dest["name"]:
        return []
    return [
        {
            "from_place": origin["name"],
            "to_place": dest["name"],
            "mode": mode,
            "kind": "between_places",
            "day": origin.get("day"),
            "quote": needle,
        }
    ]


def stub_extract(transcript_text: str, caption: str | None, *, segments_text: str | None = None) -> dict:
    """Deterministic intermediate extraction. Same text in, same JSON out."""
    spoken = segments_text if segments_text is not None else (transcript_text or "")
    caption = caption or ""
    blob = "\n".join(part for part in (spoken, caption) if part)
    found = extract(blob) if blob.strip() else {"gazetteer_fuzzy": [], "poi_regex": [], "spacy_ner": []}

    destinations: list[tuple[str, float, str, int]] = []
    places: list[dict] = []
    seen: set[str] = set()
    for canon, score, window in found["gazetteer_fuzzy"]:
        if canon in DESTINATIONS:
            pos = _find(spoken, window, canon)
            cap_pos = _find(caption, window, canon)
            position = pos if pos is not None else (10**9 if cap_pos is None else 10**8 + cap_pos)
            destinations.append((canon, float(score), window, position))
            continue
        if canon in seen:
            continue
        seen.add(canon)
        places.append(_place_from_hit(canon, window, float(score), spoken, caption))

    for phrase in found["poi_regex"]:
        key = phrase.casefold()
        if key in {place["name"].casefold() for place in places}:
            continue
        if any(phrase.casefold() in place["name"].casefold() for place in places):
            continue
        if phrase in DESTINATIONS or phrase.casefold() in {name.casefold() for name in DESTINATIONS}:
            continue
        places.append(_place_from_hit(phrase, phrase, 0.6, spoken, caption))

    places.sort(key=lambda place: place["position"])

    unresolved: list[dict] = []
    for pattern, reason, hint in GENERIC:
        for match in pattern.finditer(spoken or caption):
            raw = match.group(0)
            if any(raw.casefold() == item["raw_text"].casefold() for item in unresolved):
                continue
            source = spoken if match.string is spoken else caption
            pos = match.start() if source is spoken else None
            day = day_before(spoken, pos) if pos is not None else None
            unresolved.append(
                {
                    "raw_text": raw,
                    "reason": reason,
                    "hint": hint,
                    "day": day,
                    "quote": raw,
                    "position": pos if pos is not None else 10**9,
                }
            )

    destination = None
    if destinations:
        destinations.sort(key=lambda row: (-row[1], row[3]))
        name, score, window, position = destinations[0]
        country, region = DESTINATIONS[name]
        destination = {
            "name": name,
            "region": region,
            "country_code": country,
            "confidence": round(min(0.95, max(0.5, score)), 2),
            "quote": window,
            "position": position,
        }

    reel_days = [place["day"] for place in places if isinstance(place.get("day"), int)]
    reel_days += [item["day"] for item in unresolved if isinstance(item.get("day"), int)]
    day_map = build_day_map(
        reel_days=reel_days,
        caption=caption,
        destination_name=destination["name"] if destination else None,
        transcript_text=spoken,
    )
    n_days = day_map["reel_days_count"] or 0
    if destination and n_days >= 2:
        title = f"{n_days} days in {destination['name']}"
        reel_type = "day_itinerary"
        type_confidence = 0.8
    elif destination and n_days == 1:
        title = f"1 day in {destination['name']}"
        reel_type = "day_itinerary"
        type_confidence = 0.7
    elif destination and len(places) == 1:
        title = f"{places[0]['name']} in {destination['name']}"
        reel_type = "single_place"
        type_confidence = 0.6
    elif places:
        title = "Places from the reel"
        reel_type = "listicle"
        type_confidence = 0.55
    else:
        title = "Reel itinerary"
        reel_type = "other"
        type_confidence = 0.4

    return {
        "title": title,
        "reel_type": reel_type,
        "reel_type_confidence": type_confidence,
        "destination": destination,
        "places": places,
        "unresolved_mentions": unresolved,
        "day_map": day_map,
        "commutes": _commute(spoken, places),
        "tips": [],
    }


def _place_from_hit(name: str, as_said: str, score: float, spoken: str, caption: str) -> dict:
    pos = _find(spoken, as_said, name)
    in_caption = _in(caption, as_said) or _in(caption, name)
    in_spoken = pos is not None or _in(spoken, name)
    day = day_before(spoken, pos) if pos is not None else None
    kind, category = _kind_and_category(name)
    if in_spoken and in_caption:
        found_in = "multiple"
        name_source = "spoken"
    elif in_caption and not in_spoken:
        found_in = "caption"
        name_source = "caption"
    else:
        found_in = "transcript"
        name_source = "spoken"
    return {
        "name": name,
        "as_said": as_said,
        "category": category,
        "kind": kind,
        "day": day,
        "name_source": name_source,
        "found_in": found_in,
        "score": round(score, 2),
        "quote": as_said,
        "position": pos if pos is not None else 10**9,
    }


def _prompt(transcript_text: str, caption: str | None, hints: list[str]) -> str:
    hint_line = ", ".join(hints) if hints else "(none)"
    return (
        "Extract a travel itinerary from this short-form video. "
        "Return JSON only, matching the schema. Do not invent Google place ids or coordinates.\n"
        "Rules:\n"
        "- places[].name is the corrected place name. places[].as_said is the verbatim wording.\n"
        "- name_source llm_corrected only when you fixed a misheard name from knowledge, "
        "with no caption support. knowledge_expanded only when you broadened a name.\n"
        "- day is the reel day as spoken (day 1 in the video), or omit it.\n"
        "- day_map maps reel days onto trip days from the caption. "
        "A trip day the reel never narrates has reel_day null and basis caption_only. "
        "Use needs_confirmation when caption days and spoken days disagree or the caption "
        "lists more than one city.\n"
        '- unresolved_mentions are unnamed or unclear stops ("the market", "log bridge"), '
        "not real places you can name.\n"
        f"Gazetteer hints: {hint_line}\n\n"
        f"CAPTION:\n{caption or ''}\n\nTRANSCRIPT:\n{transcript_text or ''}\n"
    )


def _strip_json(text: str) -> dict:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw).strip()
        raw = re.sub(r"```$", "", raw).strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("gemini response was not a JSON object")
    return data


def _call_gemini(prompt: str, schema: dict, model: str, api_key: str) -> tuple[str, dict]:
    """Call google-genai. Tests replace this; it is not used when the key is unset."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    fields = getattr(types.GenerateContentConfig, "model_fields", {}) or {}
    config_kwargs: dict = {"temperature": 0, "response_mime_type": "application/json"}
    if "response_json_schema" in fields:
        config_kwargs["response_json_schema"] = schema
    else:
        config_kwargs["response_schema"] = schema
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(**config_kwargs),
    )
    usage = {}
    meta = getattr(response, "usage_metadata", None)
    if meta is not None:
        usage = {
            "input_tokens": getattr(meta, "prompt_token_count", None),
            "output_tokens": getattr(meta, "candidates_token_count", None),
        }
    return response.text or "", usage


def extract_structured(
    transcript: dict | None,
    caption: str | None,
    *,
    lang_hint: str = "auto_en_hi",
) -> tuple[dict, dict]:
    """Return ``(draft, meta)``. Stub when ``GEMINI_API_KEY`` is empty.

    ``lang_hint`` is accepted so the pipeline has one signature; the stub does
    not branch on it. Gemini sees the transcript text as transcribed.
    """
    del lang_hint  # transcription already applied the language mode
    text = ""
    if transcript:
        text = transcript.get("text") or ""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        draft = stub_extract(text, caption)
        return draft, {
            "provider": "stub",
            "model": "gazetteer-heuristic-v1",
            "input_tokens": None,
            "output_tokens": None,
        }
    hints = [row[0] for row in extract("\n".join(filter(None, [text, caption or ""]))).get("gazetteer_fuzzy", [])]
    from travelhues_extractor.errors import LLMFailed

    try:
        raw, usage = _call_gemini(_prompt(text, caption, hints[:40]), INTERMEDIATE_SCHEMA, gemini_model(), api_key)
        draft = _strip_json(raw)
    except LLMFailed:
        raise
    except Exception as exc:
        raise LLMFailed(f"{type(exc).__name__}: {exc}") from exc
    return draft, {
        "provider": "gemini",
        "model": gemini_model(),
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
    }
