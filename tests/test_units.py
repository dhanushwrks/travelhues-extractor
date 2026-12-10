"""Pure helpers: transliteration, URLs, error classification, language lock."""

from __future__ import annotations

import difflib
from datetime import UTC, datetime

from travelhues_extractor.fetch import (
    classify_ytdlp_error,
    parse_url,
    thumbnail_expires_at,
)
from travelhues_extractor.llm import build_day_map, parse_caption_days
from travelhues_extractor.places import extract, gazetteer_fuzzy
from travelhues_extractor.transcribe import resolve_language
from travelhues_extractor.translit import dev2lat, normalize


def test_devanagari_normalizes_near_latin_rishikesh():
    latin = normalize("Rishikesh")
    hindi = normalize("ऋषिकेश")
    assert hindi
    assert difflib.SequenceMatcher(None, latin, hindi).ratio() >= 0.78
    assert "r" in dev2lat("ऋषिकेश")


def test_gazetteer_finds_palace_and_hindi_alias():
    english = extract("On day 1 start with Gyeongbokgung Palace then Bukchon Hanok Village")
    names = {row[0] for row in english["gazetteer_fuzzy"]}
    assert "Gyeongbokgung Palace" in names
    assert "Bukchon Hanok Village" in names
    assert "Amer Fort" in regex_or_fuzzy("We stayed near Amer Fort")
    hindi = {row[0] for row in gazetteer_fuzzy("next stop ऋषिकेश")}
    assert "Rishikesh" in hindi


def regex_or_fuzzy(text: str) -> set[str]:
    found = extract(text)
    return set(found["poi_regex"]) | {row[0] for row in found["gazetteer_fuzzy"]}


def test_parse_url_strips_tracking_and_shares_youtube_id():
    reel = parse_url("https://www.instagram.com/reel/DXi265iTnDH/?jplx=bjczM3AwMGl5dGpm")
    assert reel["platform"] == "instagram"
    assert reel["external_id"] == "DXi265iTnDH"
    assert reel["canonical_url"] == "https://www.instagram.com/reel/DXi265iTnDH/"
    short = parse_url("https://www.youtube.com/shorts/fxUx3_3YXfU")
    watch = parse_url("https://youtu.be/fxUx3_3YXfU?si=abc")
    assert short["canonical_url"] == watch["canonical_url"] == "https://www.youtube.com/watch?v=fxUx3_3YXfU"
    assert short["platform"] == "youtube"


def test_thumbnail_oe_is_unix_hex():
    stamp = 1733870000
    url = f"https://scontent.cdninstagram.com/v/t.jpg?oe={stamp:x}&_nc_ht=scontent"
    parsed = thumbnail_expires_at(url)
    expected = datetime.fromtimestamp(stamp, UTC).isoformat().replace("+00:00", "Z")
    assert parsed == expected
    assert thumbnail_expires_at("https://i.ytimg.com/vi/abc/hqdefault.jpg") is None
    assert thumbnail_expires_at(None) is None


def test_classify_ytdlp_errors():
    assert classify_ytdlp_error("HTTP 403 login required").category == "blocked_login_required"
    assert classify_ytdlp_error("429 too many requests").category == "rate_limited"
    assert classify_ytdlp_error("ERROR: 404 video unavailable").category == "not_found"
    assert classify_ytdlp_error("video has no audio stream").category == "no_speech"
    assert classify_ytdlp_error("Unsupported URL: ftp://example").category == "unsupported_url"
    assert classify_ytdlp_error("connection reset").category == "download_failed"


def test_caption_day_ranges_and_consistent_map():
    caption = "Day 1 - Day 2 : Seoul\nDay 3 - Day 4 - Busan\n"
    ranges = parse_caption_days(caption)
    assert (1, 2, "Seoul") in ranges
    assert (3, 4, "Busan") in ranges
    mismatch = build_day_map(
        reel_days=[1, 2],
        caption=caption,
        destination_name="Seoul",
        transcript_text="On day 1 start. Day 2 is next.",
    )
    assert mismatch["status"] == "needs_confirmation"
    assert any(entry["reel_day"] is None and entry["location"] == "Busan" for entry in mismatch["entries"])
    consistent = build_day_map(
        reel_days=[1],
        caption="Day 1: Seoul",
        destination_name="Seoul",
        transcript_text="On day 1 start with the palace",
    )
    assert consistent["status"] == "consistent"
    assert consistent["entries"][0]["basis"] == "same_numbering"
    assert (
        build_day_map(reel_days=[], caption="", destination_name=None, transcript_text="")["status"] == "not_applicable"
    )


class _Detect:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def detect_language(self, _audio):
        self.calls += 1
        return self.result


def test_auto_en_hi_ignores_open_detect():
    # Open detection says Urdu. English/Hindi scores still pick Hindi.
    model = _Detect(("ur", 0.62, [("ur", 0.62), ("hi", 0.31), ("en", 0.04)]))
    chosen, info = resolve_language(model, "clip.wav", "auto_en_hi")
    assert chosen == "hi"
    assert info["open_detect"] == "ur"
    assert info["restricted"] is True

    english = _Detect(("en", 0.9, [("en", 0.9), ("hi", 0.02), ("ur", 0.05)]))
    assert resolve_language(english, "clip.wav", "auto_en_hi")[0] == "en"

    plain = _Detect(("ur", 1.0, []))
    assert resolve_language(plain, "clip.wav", "auto") == (None, {"mode": "auto", "restricted": False, "chosen": None})
    assert plain.calls == 0
    assert resolve_language(plain, "clip.wav", "en")[0] == "en"
    assert plain.calls == 0

    class _Boom:
        def detect_language(self, _audio):
            raise RuntimeError("detector down")

    assert resolve_language(_Boom(), "clip.wav", "auto_en_hi")[0] == "en"
