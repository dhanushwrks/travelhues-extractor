"""Assemble a ``reel_extraction/1.1`` envelope from fetch, transcript, and the LLM draft.

The draft (Gemini or the gazetteer stub) names places and unresolved mentions.
This module assigns local ids (``p1``, ``a1``, ``b1``, ``m1``), links unresolved
mentions to activities and itinerary blocks both ways, and fills ``day_map``
including caption-only trip days. Place resolution stays ``pending``: Google
Places is a later stage.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from travelhues_extractor import PROMPT_VERSION, SCHEMA_VERSION, __version__
from travelhues_extractor.fetch import Media, caption_tags

CAPTION_CAP = 8000
CATEGORIES = {"stay", "food", "activity", "sightseeing", "shop"}
NAME_SOURCES = {
    "spoken",
    "caption",
    "caption_corrected",
    "llm_corrected",
    "knowledge_expanded",
    "ocr",
}
REEL_TYPES = {
    "day_itinerary",
    "listicle",
    "single_place",
    "food_crawl",
    "hotel_review",
    "tips_only",
    "vlog",
    "transport_guide",
    "other",
}
TIME_OF_DAY = {"early_morning", "morning", "afternoon", "evening", "night", "any"}
MODES = {
    "walk",
    "bike",
    "auto_rickshaw",
    "taxi",
    "bus",
    "train",
    "metro",
    "ferry",
    "boat",
    "cable_car",
    "zipline",
    "flight",
    "self_drive",
    "other",
}
BASIS = {
    "same_numbering",
    "caption_stated",
    "transcript_stated",
    "inferred_from_places",
    "caption_only",
    "user_confirmed",
    "unknown",
}
FOUND = {"caption", "transcript", "ocr", "multiple"}
TIP_CATEGORIES = {
    "timing",
    "crowd",
    "money",
    "safety",
    "booking",
    "transport",
    "food",
    "etiquette",
    "packing",
    "photo",
    "planning",
    "other",
}
MENTION_REASONS = {"ambiguous", "garbled", "not_a_place", "too_generic", "unknown"}


def _clamp(value: object, default: float = 0.5) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return round(max(0.0, min(1.0, number)), 4)


def _opt_int(value: object) -> int | None:
    if value is None or value is False:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _band(overall: float, name_source: str) -> str:
    """High / medium / low. ``llm_corrected`` and ``knowledge_expanded`` cannot be high."""
    if overall >= 0.8:
        band = "high"
    elif overall >= 0.5:
        band = "medium"
    else:
        band = "low"
    if name_source in ("llm_corrected", "knowledge_expanded") and band == "high":
        return "medium"
    return band


def _clip_quote(text: str, needle: str | None) -> str:
    """Verbatim slice of ``text``, at most 25 words and 240 characters."""
    if not text:
        return (needle or "")[:240]
    spans = [(match.start(), match.end()) for match in re.finditer(r"\S+", text)]
    if not spans:
        return text[:240]
    if len(spans) <= 25 and len(text) <= 240:
        return text.strip()
    idx = 0
    if needle:
        pos = text.lower().find(needle.lower())
        if pos >= 0:
            for i, (start, end) in enumerate(spans):
                if start <= pos < end:
                    idx = i
                    break
    start_i = max(0, idx - 4)
    end_i = min(len(spans), start_i + 25)
    start_i = max(0, end_i - 25)
    return text[spans[start_i][0] : spans[end_i - 1][1]][:240]


def index_segments(transcript: dict | None) -> tuple[str, list[dict]]:
    if not transcript:
        return "", []
    raw_segments = transcript.get("segments") or []
    indexed: list[dict] = []
    if raw_segments:
        cursor = 0
        parts: list[str] = []
        for seg in raw_segments:
            text = str(seg.get("text") or "").strip()
            if not text:
                continue
            indexed.append(
                {
                    "id": len(indexed) + 1,
                    "start_s": float(seg.get("start", seg.get("start_s", 0)) or 0),
                    "end_s": float(seg.get("end", seg.get("end_s", 0)) or 0),
                    "text": text,
                    "no_speech_prob": seg.get("no_speech_prob"),
                    "char_start": cursor,
                    "char_end": cursor + len(text),
                }
            )
            parts.append(text)
            cursor += len(text) + 1
        return " ".join(parts), indexed
    text = str(transcript.get("text") or "").strip()
    if not text:
        return "", []
    return text, [
        {
            "id": 1,
            "start_s": 0.0,
            "end_s": float(transcript.get("audio_duration_s") or 0),
            "text": text,
            "no_speech_prob": None,
            "char_start": 0,
            "char_end": len(text),
        }
    ]


def _locate(corpus: str, segments: list[dict], *needles: str | None) -> tuple[dict | None, str]:
    for needle in needles:
        if not needle:
            continue
        for seg in segments:
            if needle.lower() in seg["text"].lower():
                return seg, needle
        if corpus and needle.lower() in corpus.lower():
            if segments:
                return segments[0], needle
    return None, next((n for n in needles if n), "") or ""


def _evidence(source: str, quote: str, segment: dict | None, *, verified: bool) -> dict:
    if source == "caption" or segment is None:
        return {
            "source": "caption" if source == "caption" else source,
            "segment_ids": [],
            "start_s": None,
            "end_s": None,
            "quote": quote[:240],
            "verified": verified,
            "match_score": 1.0 if verified else 0.0,
        }
    return {
        "source": "transcript",
        "segment_ids": [int(segment["id"])],
        "start_s": segment["start_s"],
        "end_s": segment["end_s"],
        "quote": quote[:240],
        "verified": verified,
        "match_score": 1.0 if verified else 0.0,
    }


def _evidence_for(needle: str | None, corpus: str, segments: list[dict], caption: str) -> dict:
    seg, found = _locate(corpus, segments, needle)
    if seg is not None and found:
        quote = _clip_quote(seg["text"], found)
        verified = quote in seg["text"]
        return _evidence("transcript", quote, seg, verified=verified)
    if needle and caption and needle.lower() in caption.lower():
        quote = _clip_quote(caption, needle)
        return _evidence("caption", quote, None, verified=quote in caption)
    quote = _clip_quote(needle or corpus or caption or "mention", needle)
    source = "transcript" if corpus else "caption"
    host = corpus if source == "transcript" else caption
    return _evidence(source, quote or "mention", seg, verified=bool(quote and host and quote in host))


def _found_in(name: str, as_said: str, corpus: str, caption: str, hinted: str | None) -> str:
    in_tx = bool(corpus) and (name.lower() in corpus.lower() or (as_said or "").lower() in corpus.lower())
    in_cap = bool(caption) and (name.lower() in caption.lower() or (as_said or "").lower() in caption.lower())
    if in_tx and in_cap:
        return "multiple"
    if in_cap and not in_tx:
        return "caption"
    if in_tx:
        return "transcript"
    if hinted in FOUND:
        return hinted  # type: ignore[return-value]
    return "transcript" if corpus else "caption"


def _time_of_day(text: str | None) -> str | None:
    if not text:
        return None
    lowered = text.lower()
    if "early morning" in lowered:
        return "early_morning"
    for token, value in (
        ("morning", "morning"),
        ("afternoon", "afternoon"),
        ("evening", "evening"),
        ("tonight", "night"),
        ("night", "night"),
    ):
        if token in lowered:
            return value
    return None


def _pending_resolution() -> dict:
    return {
        "status": "pending",
        "source": None,
        "place_id": None,
        "match_confidence": None,
        "formatted_address": None,
        "location": None,
        "candidates": [],
    }


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "area"


def _author(media: Media) -> dict | None:
    if not (media.author_handle or media.author_name or media.author_url):
        return None
    return {
        "handle": media.author_handle,
        "display_name": media.author_name,
        "profile_url": media.author_url,
    }


def _script_flags(*texts: str | None) -> tuple[str | None, bool]:
    blob = "\n".join(text for text in texts if text)
    if not blob:
        return None, False
    dev = re.search(r"[\u0900-\u097F]", blob) is not None
    lat = re.search(r"[A-Za-z]", blob) is not None
    if dev and lat:
        return "hi", True
    if dev:
        return "hi", False
    if lat:
        return "en", False
    return None, False


def _contract_segments(segments: list[dict]) -> list[dict]:
    out = []
    for seg in segments:
        item = {
            "id": int(seg["id"]),
            "start_s": float(seg["start_s"]),
            "end_s": float(seg["end_s"]),
            "text": seg["text"],
        }
        if seg.get("no_speech_prob") is not None:
            item["no_speech_prob"] = _clamp(seg["no_speech_prob"])
        item["confidence"] = None
        out.append(item)
    return out


def _sanitize_day_map(raw: dict | None) -> dict:
    raw = raw or {}
    status = raw.get("status")
    if status not in ("not_applicable", "consistent", "needs_confirmation", "confirmed"):
        status = "not_applicable"
    entries = []
    for item in raw.get("entries") or []:
        if not isinstance(item, dict):
            continue
        basis = item.get("basis") if item.get("basis") in BASIS else "unknown"
        entry = {
            "reel_day": _opt_int(item.get("reel_day")),
            "trip_day": _opt_int(item.get("trip_day")),
            "location": item.get("location") if isinstance(item.get("location"), str) else None,
            "basis": basis,
            "confidence": _clamp(item.get("confidence"), 0.5),
        }
        note = item.get("note")
        if isinstance(note, str) and note:
            entry["note"] = note
        quote = item.get("quote")
        if isinstance(quote, str) and quote.strip():
            entry["evidence"] = [
                {
                    "source": "caption" if basis == "caption_only" else "transcript",
                    "segment_ids": [],
                    "start_s": None,
                    "end_s": None,
                    "quote": quote.strip()[:240],
                    "verified": True,
                    "match_score": 1.0,
                }
            ]
        entries.append(entry)
    if status == "not_applicable":
        return {
            "status": "not_applicable",
            "reel_days_count": 0,
            "trip_days_count": None,
            "entries": [],
            "needs_input": None,
        }
    if not entries:
        return {
            "status": "not_applicable",
            "reel_days_count": 0,
            "trip_days_count": None,
            "entries": [],
            "needs_input": None,
        }
    reel_days = sorted({entry["reel_day"] for entry in entries if entry["reel_day"] is not None})
    trip_days = sorted({entry["trip_day"] for entry in entries if entry["trip_day"] is not None})
    needs = None
    if status == "needs_confirmation":
        choices = [{"reel_day": entry["reel_day"], "trip_day": entry["trip_day"]} for entry in entries]
        needs = {
            "reason": "day_map_unclear",
            "prompt": ("Check the day mapping. Some trip days are listed in the caption and not narrated in the reel."),
            "options": [
                {"type": "confirm_day_map", "label": "Use this mapping", "day_map": choices},
                {"type": "edit_day_map", "label": "Edit the day mapping"},
            ],
        }
    return {
        "status": status,
        "reel_days_count": len(reel_days),
        "trip_days_count": len(trip_days) if trip_days else None,
        "entries": entries,
        "needs_input": needs,
    }


def _confidence_block(score: float, name_source: str, evidence_score: float) -> dict:
    overall = _clamp(min(score, evidence_score) if evidence_score < 1 else score)
    return {
        "extraction": _clamp(score),
        "evidence": _clamp(evidence_score),
        "resolution": None,
        "overall": overall,
        "band": _band(overall, name_source),
    }


def build_response(
    *,
    job_id: str,
    media: Media,
    transcript: dict | None,
    draft: dict,
    llm_meta: dict,
    timings_ms: dict,
    generated_at: str | None = None,
    stt_model: str | None = None,
) -> dict:
    """Return a dict that should validate as ``reel_extraction/1.1``."""
    draft = draft or {}
    corpus, segments = index_segments(transcript)
    caption_full = media.caption or ""
    truncated = len(caption_full) > CAPTION_CAP
    caption = caption_full[:CAPTION_CAP] if truncated else caption_full
    caption_or_none = caption if caption else None
    hashtags, mentions = caption_tags(caption_or_none)
    if media.hashtags:
        hashtags = list(dict.fromkeys([*media.hashtags, *hashtags]))
    if media.mentioned_accounts:
        mentions = list(dict.fromkeys([*media.mentioned_accounts, *mentions]))

    spoken = None
    spoken_p = None
    if transcript and transcript.get("language_detected"):
        spoken = str(transcript["language_detected"])
        if transcript.get("language_probability") is not None:
            spoken_p = _clamp(transcript["language_probability"])
    caption_lang, code_mixed = _script_flags(caption_or_none, corpus)
    transcript_used = bool(corpus.strip())

    places_out: list[dict] = []
    place_ids: dict[str, str] = {}
    for raw in draft.get("places") or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or raw.get("normalized") or "").strip()
        if not name:
            continue
        as_said = str(raw.get("as_said") or raw.get("quote") or name).strip() or name
        key = name.casefold()
        if key in place_ids:
            continue
        pid = f"p{len(places_out) + 1}"
        place_ids[key] = pid
        name_source = raw.get("name_source") if raw.get("name_source") in NAME_SOURCES else None
        found = _found_in(name, as_said, corpus, caption, raw.get("found_in"))
        if name_source is None:
            name_source = "caption" if found == "caption" else "spoken"
        category = raw.get("category") if raw.get("category") in CATEGORIES else "sightseeing"
        kind = str(raw.get("kind") or "place")
        needle = as_said if as_said.lower() in (corpus + "\n" + caption).lower() else name
        evidence = _evidence_for(needle, corpus, segments, caption)
        score = _clamp(raw.get("score", raw.get("confidence", 0.7)), 0.7)
        aliases = []
        if as_said.casefold() != name.casefold():
            aliases.append(as_said)
        for alias in raw.get("aliases") or []:
            if isinstance(alias, str) and alias not in aliases and alias.casefold() != name.casefold():
                aliases.append(alias)
        area = raw.get("area_hint")
        if not isinstance(area, str) or not area.strip():
            dest = draft.get("destination") or {}
            area = dest.get("name") if isinstance(dest, dict) else None
            if not isinstance(area, str):
                area = None
        mention_count = (corpus + "\n" + caption).lower().count(name.lower())
        places_out.append(
            {
                "id": pid,
                "name": {"as_said": as_said, "normalized": name, "aliases": aliases},
                "name_source": name_source,
                "found_in": found,
                "category": category,
                "kind": kind,
                "area_hint": area,
                "day": _opt_int(raw.get("day")),
                "is_chain": bool(raw.get("is_chain", False)),
                "mention_count": max(1, mention_count),
                "evidence": [evidence],
                "confidence": _confidence_block(score, name_source, evidence["match_score"] or 0.5),
                "resolution": _pending_resolution(),
                "_position": int(raw.get("position") or 10**9),
            }
        )

    mentions_out: list[dict] = []
    mention_ids: dict[str, str] = {}
    for raw in draft.get("unresolved_mentions") or []:
        if not isinstance(raw, dict):
            continue
        raw_text = str(raw.get("raw_text") or "").strip()
        if not raw_text:
            continue
        key = raw_text.casefold()
        if key in mention_ids:
            continue
        mid = f"m{len(mentions_out) + 1}"
        mention_ids[key] = mid
        reason = raw.get("reason") if raw.get("reason") in MENTION_REASONS else "unknown"
        evidence = _evidence_for(raw_text, corpus, segments, caption)
        item = {
            "id": mid,
            "raw_text": raw_text,
            "reason": reason,
            "evidence": [evidence],
            "day": _opt_int(raw.get("day")),
            "activity_ids": [],
            "block_ids": [],
            "_position": int(raw.get("position") or 10**9),
        }
        hint = raw.get("hint")
        if isinstance(hint, str) and hint.strip():
            item["hint"] = hint.strip()
        mentions_out.append(item)

    # Activities: one visit per place and one per unresolved mention, unless the
    # draft already listed activities. Ids are assigned here either way.
    drafted_activities = [row for row in (draft.get("activities") or []) if isinstance(row, dict)]
    activity_specs: list[dict] = []
    if drafted_activities:
        for raw in drafted_activities:
            activity_specs.append(raw)
    else:
        for place in places_out:
            activity_specs.append(
                {
                    "text": f"Visit {place['name']['normalized']}",
                    "place_name": place["name"]["normalized"],
                    "day": place["day"],
                    "quote": place["name"]["as_said"],
                    "kind": "visit",
                    "_position": place["_position"],
                }
            )
        for mention in mentions_out:
            activity_specs.append(
                {
                    "text": f"Visit {mention['raw_text']}",
                    "unresolved_raw": mention["raw_text"],
                    "day": mention["day"],
                    "quote": mention["raw_text"],
                    "kind": "mention",
                    "_position": mention["_position"],
                }
            )

    activities: list[dict] = []
    for raw in activity_specs:
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        place_name = str(raw.get("place_name") or raw.get("place") or "").strip()
        unresolved_raw = str(raw.get("unresolved_raw") or raw.get("raw_text") or "").strip()
        pid = place_ids.get(place_name.casefold()) if place_name else None
        mid = mention_ids.get(unresolved_raw.casefold()) if unresolved_raw else None
        if pid is None and place_name:
            # Model named a place we did not keep. Surface it as unresolved.
            mid = mention_ids.get(place_name.casefold())
            if mid is None:
                mid = f"m{len(mentions_out) + 1}"
                mention_ids[place_name.casefold()] = mid
                evidence = _evidence_for(place_name, corpus, segments, caption)
                mentions_out.append(
                    {
                        "id": mid,
                        "raw_text": place_name,
                        "reason": "unknown",
                        "hint": "Named in an activity but not matched to a place.",
                        "evidence": [evidence],
                        "day": _opt_int(raw.get("day")),
                        "activity_ids": [],
                        "block_ids": [],
                        "_position": int(raw.get("_position") or 10**9),
                    }
                )
        quote = str(raw.get("quote") or text)
        evidence = _evidence_for(quote, corpus, segments, caption)
        found = evidence["source"] if evidence["source"] in ("caption", "transcript", "ocr") else "transcript"
        if quote and caption and corpus and quote.lower() in caption.lower() and quote.lower() in corpus.lower():
            found = "multiple"
        aid = f"a{len(activities) + 1}"
        tod = raw.get("time_of_day") if raw.get("time_of_day") in TIME_OF_DAY else _time_of_day(text + " " + quote)
        activity = {
            "id": aid,
            "place_id": pid,
            "text": text,
            "kind": str(raw.get("kind") or "visit"),
            "day": _opt_int(raw.get("day")),
            "time_of_day": tod,
            "confidence": _clamp(raw.get("confidence", 0.7), 0.7),
            "evidence": [evidence],
            "found_in": found,
            "_position": int(raw.get("_position") or 10**9),
        }
        if pid is None:
            if mid is None:
                label = text[:80] or "mention"
                mid = f"m{len(mentions_out) + 1}"
                mention_ids[label.casefold()] = mid
                mentions_out.append(
                    {
                        "id": mid,
                        "raw_text": label,
                        "reason": "unknown",
                        "evidence": [evidence],
                        "day": _opt_int(raw.get("day")),
                        "activity_ids": [],
                        "block_ids": [],
                        "_position": int(raw.get("_position") or 10**9),
                    }
                )
            activity["unresolved_mention_id"] = mid
            mention = next(item for item in mentions_out if item["id"] == mid)
            mention["activity_ids"].append(aid)
        activities.append(activity)

    for mention in mentions_out:
        if mention["activity_ids"]:
            continue
        evidence = mention["evidence"][0]
        aid = f"a{len(activities) + 1}"
        activities.append(
            {
                "id": aid,
                "place_id": None,
                "text": f"Visit {mention['raw_text']}",
                "kind": "mention",
                "day": mention.get("day"),
                "time_of_day": _time_of_day(mention["raw_text"]),
                "confidence": 0.5,
                "evidence": [dict(evidence)],
                "found_in": evidence["source"] if evidence["source"] in FOUND else "transcript",
                "unresolved_mention_id": mention["id"],
                "_position": mention.get("_position", 10**9),
            }
        )
        mention["activity_ids"].append(aid)

    known_days = sorted(
        {item["day"] for item in places_out + activities + mentions_out if isinstance(item.get("day"), int)}
    )
    explicit = bool(known_days)

    def bucket(day: int | None) -> int:
        if isinstance(day, int):
            return day
        if known_days:
            return known_days[0]
        return 1

    ordered = sorted(activities, key=lambda act: (bucket(act["day"]), act["_position"], act["id"]))
    by_day: dict[int, list[dict]] = {}
    for activity in ordered:
        by_day.setdefault(bucket(activity["day"]), []).append(activity)

    day_titles: dict[int, str | None] = {}
    raw_map = draft.get("day_map") if isinstance(draft.get("day_map"), dict) else {}
    for entry in raw_map.get("entries") or []:
        if isinstance(entry, dict) and isinstance(entry.get("location"), str):
            day = _opt_int(entry.get("reel_day"))
            if day is not None and day not in day_titles:
                day_titles[day] = entry["location"]

    days = []
    block_n = 0
    if ordered:
        for day in sorted(by_day):
            blocks = []
            for order, activity in enumerate(by_day[day], start=1):
                block_n += 1
                bid = f"b{block_n}"
                block = {
                    "id": bid,
                    "order": order,
                    "time_of_day": activity["time_of_day"],
                    "place_id": activity["place_id"],
                    "activity_ids": [activity["id"]],
                    "basis": "stated" if activity["evidence"][0]["verified"] else "inferred",
                    "evidence": [dict(activity["evidence"][0])],
                }
                if activity.get("unresolved_mention_id"):
                    block["unresolved_mention_id"] = activity["unresolved_mention_id"]
                    mention = next(item for item in mentions_out if item["id"] == activity["unresolved_mention_id"])
                    mention["block_ids"].append(bid)
                blocks.append(block)
            title_loc = day_titles.get(day)
            days.append(
                {
                    "day": day,
                    "title": f"Day {day}" + (f" — {title_loc}" if title_loc else ""),
                    "blocks": blocks,
                    **({"area_label": title_loc} if title_loc else {}),
                }
            )
        structure = "explicit_days" if explicit else "implied_order"
    else:
        structure = "none"

    day_map = _sanitize_day_map(raw_map if isinstance(raw_map, dict) else None)
    # Prefer the draft's status when the sanitized entries still show a mismatch
    # the draft called out. _sanitize_day_map already keeps needs_confirmation.
    if day_map["status"] == "needs_confirmation" and day_map["needs_input"] is None:
        day_map = _sanitize_day_map({**raw_map, "status": "needs_confirmation"})

    commutes = []
    for raw in draft.get("commutes") or []:
        if not isinstance(raw, dict):
            continue
        mode = raw.get("mode") if raw.get("mode") in MODES else "other"
        kind = (
            raw.get("kind")
            if raw.get("kind")
            in {
                "between_places",
                "within_area",
                "inter_city",
                "airport_transfer",
                "general",
            }
            else "between_places"
        )
        from_name = str(raw.get("from_place") or "")
        to_name = str(raw.get("to_place") or "")
        quote = str(raw.get("quote") or f"{from_name} {to_name}").strip()
        evidence = _evidence_for(quote, corpus, segments, caption)
        commutes.append(
            {
                "id": f"c{len(commutes) + 1}",
                "from": {
                    "place_id": place_ids.get(from_name.casefold()),
                    "text": from_name or None,
                },
                "to": {
                    "place_id": place_ids.get(to_name.casefold()),
                    "text": to_name or None,
                },
                "kind": kind,
                "mode": mode,
                "day": _opt_int(raw.get("day")),
                "note": raw.get("note") if isinstance(raw.get("note"), str) else None,
                "source": "reel",
                "evidence": [evidence],
            }
        )

    tips = []
    for raw in draft.get("tips") or []:
        if not isinstance(raw, dict) or not str(raw.get("text") or "").strip():
            continue
        place_name = str(raw.get("place_name") or "")
        quote = str(raw.get("quote") or raw.get("text"))
        tips.append(
            {
                "id": f"t{len(tips) + 1}",
                "scope": raw.get("scope") if raw.get("scope") in ("trip", "day", "place") else "trip",
                "place_id": place_ids.get(place_name.casefold()) if place_name else None,
                "day": _opt_int(raw.get("day")),
                "category": raw.get("category") if raw.get("category") in TIP_CATEGORIES else "other",
                "text": str(raw["text"]).strip(),
                "confidence": _clamp(raw.get("confidence", 0.6), 0.6),
                "evidence": [_evidence_for(quote, corpus, segments, caption)],
            }
        )

    destination = None
    raw_dest = draft.get("destination")
    if isinstance(raw_dest, dict) and str(raw_dest.get("name") or "").strip():
        code = raw_dest.get("country_code")
        if not (isinstance(code, str) and re.fullmatch(r"[A-Z]{2}", code)):
            code = None
        quote = str(raw_dest.get("quote") or raw_dest.get("name"))
        region = raw_dest.get("region") if isinstance(raw_dest.get("region"), str) else None
        destination = {
            "name": str(raw_dest["name"]).strip(),
            "country_code": code,
            "confidence": _clamp(raw_dest.get("confidence", 0.6), 0.6),
            "evidence": [_evidence_for(quote, corpus, segments, caption)],
        }
        if region:
            destination["region"] = region

    reel_type_value = draft.get("reel_type") if draft.get("reel_type") in REEL_TYPES else None
    if reel_type_value is None:
        if explicit and (day_map["reel_days_count"] or 0) >= 1:
            reel_type_value = "day_itinerary"
        elif len(places_out) == 1:
            reel_type_value = "single_place"
        elif places_out:
            reel_type_value = "listicle"
        else:
            reel_type_value = "other"

    warnings = []
    if llm_meta.get("provider") == "stub":
        warnings.append(
            {
                "code": "llm_stub",
                "severity": "info",
                "message": "GEMINI_API_KEY is not set. Places came from the gazetteer heuristic, not a model.",
            }
        )
    warnings.append(
        {
            "code": "resolution_pending",
            "severity": "info",
            "message": "Google Places resolution is not run by this worker. resolution.status is pending.",
        }
    )
    if not transcript_used:
        warnings.append(
            {
                "code": "no_speech",
                "severity": "warn",
                "message": "No speech transcript. Places were taken from the caption only.",
                "ref": "inputs_used.transcript",
            }
        )
    if truncated:
        warnings.append(
            {
                "code": "caption_truncated",
                "severity": "warn",
                "message": f"Caption stored at {CAPTION_CAP} characters.",
                "ref": "source.caption",
            }
        )
    if day_map["status"] == "needs_confirmation":
        warnings.append(
            {
                "code": "day_map_needs_confirmation",
                "severity": "info",
                "message": (
                    "The caption and the reel do not use the same day list. "
                    "Confirm day_map before adding this to a trip."
                ),
                "ref": "day_map",
            }
        )
    for raw in draft.get("warnings") or []:
        if isinstance(raw, dict) and raw.get("code") and raw.get("message") and raw.get("severity") in ("info", "warn"):
            item = {"code": str(raw["code"]), "severity": raw["severity"], "message": str(raw["message"])}
            if isinstance(raw.get("ref"), str):
                item["ref"] = raw["ref"]
            warnings.append(item)

    if places_out:
        outcome = "ok" if transcript_used else "partial"
        needs_input = None
    elif mentions_out:
        outcome = "partial"
        needs_input = None
    elif not transcript_used and not caption_or_none:
        outcome = "needs_input"
        needs_input = {
            "reason": "no_speech",
            "prompt": (
                "This reel looks like music only. Paste the caption or upload a screen recording "
                "and we'll read the on-screen text."
            ),
            "options": [
                {"type": "paste_caption", "label": "Paste the caption"},
                {"type": "upload_screen_recording", "label": "Upload a screen recording"},
            ],
        }
    else:
        outcome = "needs_input"
        needs_input = {
            "reason": "no_places_found",
            "prompt": "We couldn't find any places in this reel. Paste the caption or try another link.",
            "options": [
                {"type": "paste_caption", "label": "Paste the caption"},
                {"type": "upload_screen_recording", "label": "Upload a screen recording"},
            ],
        }

    probs = [
        1.0 - float(seg["no_speech_prob"]) for seg in segments if isinstance(seg.get("no_speech_prob"), (int, float))
    ]
    mean_conf = round(sum(probs) / len(probs), 4) if probs else None
    audio_s = None
    if transcript and transcript.get("audio_duration_s"):
        audio_s = float(transcript["audio_duration_s"])
    elif media.duration_s:
        audio_s = float(media.duration_s)
    speech_s = float(transcript["speech_duration_s"]) if transcript and transcript.get("speech_duration_s") else None
    speech_ratio = None
    if audio_s and speech_s is not None and audio_s > 0:
        speech_ratio = round(max(0.0, min(1.0, speech_s / audio_s)), 4)
    resolution_note = (transcript or {}).get("language_resolution") or {}
    basis_bits = []
    if spoken_p is not None:
        basis_bits.append(f"language_probability {spoken_p}")
    if speech_ratio is not None:
        basis_bits.append(f"speech_ratio {speech_ratio}")
    if resolution_note.get("mode") == "auto_en_hi":
        basis_bits.append(
            "language mode auto_en_hi locked detection to "
            f"{resolution_note.get('chosen')} (open detect {resolution_note.get('open_detect')})"
        )
    tx_confidence = spoken_p if transcript_used else None
    if transcript_used and mean_conf is not None and spoken_p is not None:
        tx_confidence = _clamp(min(spoken_p, mean_conf))

    word_count = len(corpus.split()) if corpus else 0
    provider = str(llm_meta.get("provider") or "stub")
    model = str(llm_meta.get("model") or "gazetteer-heuristic-v1")
    extracting_basis = "estimated" if provider == "gemini" else "not_run"
    stages = [
        {
            "stage": "fetching",
            "provider": "yt-dlp",
            "model": None,
            "duration_ms": int(timings_ms.get("fetching") or 0),
            "audio_seconds": audio_s,
            "input_tokens": None,
            "output_tokens": None,
            "requests": 1,
            "cost_usd": 0.0,
            "cost_basis": "self_hosted_unpriced",
        },
        {
            "stage": "transcribing",
            "provider": "faster-whisper",
            "model": stt_model,
            "duration_ms": int(timings_ms.get("transcribing") or 0),
            "audio_seconds": audio_s,
            "input_tokens": None,
            "output_tokens": None,
            "requests": 1 if stt_model else 0,
            "cost_usd": 0.0,
            "cost_basis": "self_hosted_unpriced" if transcript_used or stt_model else "not_run",
        },
        {
            "stage": "ocr",
            "provider": "none",
            "model": None,
            "duration_ms": 0,
            "audio_seconds": None,
            "input_tokens": None,
            "output_tokens": None,
            "requests": 0,
            "cost_usd": 0.0,
            "cost_basis": "not_run",
        },
        {
            "stage": "extracting",
            "provider": provider,
            "model": model,
            "duration_ms": int(timings_ms.get("extracting") or 0),
            "audio_seconds": None,
            "input_tokens": llm_meta.get("input_tokens"),
            "output_tokens": llm_meta.get("output_tokens"),
            "requests": 1 if provider == "gemini" else 0,
            "cost_usd": 0.0,
            "cost_basis": extracting_basis,
        },
        {
            "stage": "resolving",
            "provider": "google_places",
            "model": None,
            "duration_ms": 0,
            "audio_seconds": None,
            "input_tokens": None,
            "output_tokens": None,
            "requests": 0,
            "cost_usd": 0.0,
            "cost_basis": "not_run",
        },
    ]
    # token fields must be int or null, never a stray string
    for stage in stages:
        for key in ("input_tokens", "output_tokens", "requests"):
            if stage[key] is not None and not isinstance(stage[key], int):
                try:
                    stage[key] = int(stage[key])
                except (TypeError, ValueError):
                    stage[key] = None

    input_tokens = stages[3]["input_tokens"]
    output_tokens = stages[3]["output_tokens"]
    platform = media.platform if media.platform in ("instagram", "tiktok", "youtube", "other") else "other"
    external = media.external_id or "unknown"
    title = str(draft.get("title") or "").strip() or "Reel itinerary"

    def _strip(rows: list[dict]) -> list[dict]:
        cleaned = []
        for row in rows:
            cleaned.append({key: value for key, value in row.items() if not key.startswith("_")})
        return cleaned

    response = {
        "schema_version": SCHEMA_VERSION,
        "job_id": job_id,
        "generated_at": generated_at or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "outcome": outcome,
        "completeness": "extracted",
        "title": title,
        "source": {
            "platform": platform,
            "url": media.url,
            "canonical_url": media.canonical_url,
            "external_id": media.external_id,
            "title": media.title,
            "caption": caption_or_none,
            "caption_chars": len(caption),
            "caption_truncated": truncated,
            "hashtags": hashtags,
            "mentioned_accounts": mentions,
            "duration_s": media.duration_s,
            "languages": {
                "spoken": spoken,
                "spoken_probability": spoken_p,
                "caption": caption_lang,
                "code_mixed": code_mixed,
            },
            "posted_at": media.posted_at,
            "thumbnail_url": media.thumbnail_url,
            "thumbnail_expires_at": media.thumbnail_expires_at,
            "thumbnail_storage_path": None,
            "location_tag": media.location_tag,
        },
        "inputs_used": {
            "transcript": {
                "used": transcript_used,
                "engine": "local_whisper" if stt_model else None,
                "model": stt_model,
                "language": spoken if transcript_used else None,
                "language_probability": spoken_p if transcript_used else None,
                "speech_ratio": speech_ratio,
                "word_count": word_count,
                "mean_segment_confidence": mean_conf,
                "confidence": tx_confidence,
                "confidence_basis": "; ".join(basis_bits) if basis_bits else "no transcript",
                "escalated": False,
                "segments": _contract_segments(segments),
            },
            "caption": {
                "used": bool(caption_or_none),
                "chars": len(caption),
                "confidence": 0.6 if caption_or_none and transcript_used else (0.5 if caption_or_none else None),
                "role": (
                    "primary"
                    if caption_or_none and not transcript_used
                    else ("context" if caption_or_none else "unused")
                ),
            },
            "ocr": {"used": False, "frames_analyzed": 0, "engine": None, "confidence": None},
        },
        "reel_type": {
            "value": reel_type_value,
            "confidence": _clamp(draft.get("reel_type_confidence", 0.6), 0.6),
        },
        "destination": destination,
        "day_map": day_map,
        "places": _strip(places_out),
        "activities": _strip(activities),
        "itinerary": {"structure": structure, "days_count": len(days), "days": days},
        "commutes": commutes,
        "tips": tips,
        "costs": [],
        "best_time": None,
        "groupings": _groupings(_strip(places_out)),
        "unresolved_mentions": _strip(mentions_out),
        "warnings": warnings,
        "needs_input": needs_input,
        "usage": {
            "stages": stages,
            "totals": {
                "duration_ms": sum(int(stage["duration_ms"]) for stage in stages),
                "cost_usd": 0.0,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            },
            "cache": {
                "hit": False,
                "key": f"{platform}:{external}:{SCHEMA_VERSION}:{PROMPT_VERSION}",
                "source_job_id": None,
            },
        },
        "versions": {
            "schema": SCHEMA_VERSION,
            "prompt": PROMPT_VERSION,
            "extractor": __version__,
            "stt": {"engine": "local_whisper", "model": stt_model or "none"},
            "llm": {"provider": provider, "model": model},
            "resolver": None,
        },
    }
    author = _author(media)
    if author:
        response["source"]["author"] = author
    return response


def _groupings(places: list[dict]) -> dict:
    by_day: dict[int, list[str]] = {}
    by_area: dict[str, list[str]] = {}
    by_category: dict[str, list[str]] = {}
    area_labels: dict[str, str] = {}
    for place in places:
        if isinstance(place.get("day"), int):
            by_day.setdefault(place["day"], []).append(place["id"])
        if isinstance(place.get("area_hint"), str) and place["area_hint"].strip():
            label = place["area_hint"].strip()
            key = _slug(label)
            area_labels[key] = label
            by_area.setdefault(key, []).append(place["id"])
        by_category.setdefault(place["category"], []).append(place["id"])
    return {
        "by_day": [{"day": day, "place_ids": ids} for day, ids in sorted(by_day.items())],
        "by_area": [
            {
                "area_key": key,
                "label": area_labels[key],
                "basis": "reel_stated",
                "place_ids": ids,
            }
            for key, ids in by_area.items()
        ],
        "by_category": [{"category": category, "place_ids": ids} for category, ids in by_category.items()],
    }
