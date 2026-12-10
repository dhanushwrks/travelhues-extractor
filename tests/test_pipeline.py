"""Response building with fetch, transcribe, and Gemini mocked. No model download."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from travelhues_extractor.build import build_response
from travelhues_extractor.errors import NoSpeech
from travelhues_extractor.fetch import Media
from travelhues_extractor.llm import stub_extract
from travelhues_extractor.validate import schema_errors, validate_extraction
from travelhues_extractor.worker import consume_pgmq_forever, process_job

JOB = "00000000-0000-4000-8000-0000000000aa"
USER = "user_123"
URL = "https://www.instagram.com/reel/DakYbj2PSjF/?utm_source=ig_web"
CAPTION = "Day 1 - Day 2 : Seoul\nDay 3 - Day 4 - Busan\n"
TRANSCRIPT = {
    "text": "On day 1 start with Gyeongbokgung Palace then the market. Day 2 is Bukchon Hanok Village.",
    "segments": [
        {
            "start": 0.0,
            "end": 5.0,
            "text": "On day 1 start with Gyeongbokgung Palace then the market.",
            "no_speech_prob": 0.05,
        },
        {
            "start": 5.0,
            "end": 9.0,
            "text": "Day 2 is Bukchon Hanok Village.",
            "no_speech_prob": 0.08,
        },
    ],
    "language_detected": "en",
    "language_probability": 0.97,
    "audio_duration_s": 9.0,
    "speech_duration_s": 9.0,
    "model": "large-v3-turbo",
    "language_resolution": {"mode": "auto_en_hi", "chosen": "en", "open_detect": "ur"},
}


def _media(**overrides) -> Media:
    data = dict(
        url=URL,
        canonical_url="https://www.instagram.com/reel/DakYbj2PSjF/",
        platform="instagram",
        external_id="DakYbj2PSjF",
        title="Video by example",
        caption=CAPTION,
        author_handle="example",
        author_name="Example",
        author_url="https://www.instagram.com/example/",
        duration_s=42.0,
        thumbnail_url="https://scontent.cdninstagram.com/v/t.jpg?oe=675a1b2c",
        thumbnail_expires_at="2024-12-11T12:00:00Z",
        audio_path="/tmp/does-not-need-to-exist.wav",
        posted_at=None,
        location_tag=None,
    )
    data.update(overrides)
    return Media(**data)


def _fetcher(media: Media):
    def fetch(_url, _workdir, **_kwargs):
        return media

    return fetch


def _transcriber(payload=TRANSCRIPT, error: Exception | None = None):
    def transcribe(_wav, language="auto_en_hi"):
        assert language == "auto_en_hi"
        if error:
            raise error
        return payload

    return transcribe


def _job(monkeypatch, **kwargs):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    kwargs.setdefault(
        "clock",
        lambda: datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
    )
    return process_job(
        {"job_id": JOB, "url": URL, "user_id": USER, "lang_hint": "auto_en_hi"},
        **kwargs,
    )


def test_stub_pipeline_validates_and_links_mentions(monkeypatch):
    result = _job(monkeypatch, fetcher=_fetcher(_media()), transcriber=_transcriber())
    validate_extraction(result)
    assert result["schema_version"] == "reel_extraction/1.1"
    assert result["completeness"] == "extracted"
    assert result["outcome"] == "ok"
    assert result["versions"]["llm"]["provider"] == "stub"
    assert USER not in json.dumps(result)
    names = {place["name"]["normalized"] for place in result["places"]}
    assert "Gyeongbokgung Palace" in names
    assert "Bukchon Hanok Village" in names
    assert all(place["resolution"]["status"] == "pending" for place in result["places"])
    assert all(place["resolution"]["place_id"] is None for place in result["places"])
    mentions = [item for item in result["unresolved_mentions"] if "market" in item["raw_text"].lower()]
    assert len(mentions) == 1
    mention = mentions[0]
    assert mention["day"] == 1
    assert mention["activity_ids"] and mention["block_ids"]
    for aid in mention["activity_ids"]:
        activity = next(row for row in result["activities"] if row["id"] == aid)
        assert activity["place_id"] is None
        assert activity["unresolved_mention_id"] == mention["id"]
    for bid in mention["block_ids"]:
        block = next(row for day in result["itinerary"]["days"] for row in day["blocks"] if row["id"] == bid)
        assert block["id"].startswith("b") and block["id"][1:].isdigit()
        assert block["place_id"] is None
        assert block["unresolved_mention_id"] == mention["id"]
    assert result["day_map"]["status"] == "needs_confirmation"
    assert result["day_map"]["needs_input"]["reason"] == "day_map_unclear"
    assert result["needs_input"] is None
    assert any(
        entry["reel_day"] is None and entry["basis"] == "caption_only" and entry["location"] == "Busan"
        for entry in result["day_map"]["entries"]
    )
    assert result["source"]["canonical_url"].endswith("/reel/DakYbj2PSjF/")
    assert result["source"]["thumbnail_expires_at"] == "2024-12-11T12:00:00Z"
    assert result["inputs_used"]["transcript"]["model"] == "large-v3-turbo"
    assert "auto_en_hi" in result["inputs_used"]["transcript"]["confidence_basis"]
    resolving = [stage for stage in result["usage"]["stages"] if stage["stage"] == "resolving"]
    assert resolving and resolving[0]["cost_basis"] == "not_run"
    assert any(warning["code"] == "llm_stub" for warning in result["warnings"])


def test_response_is_deterministic(monkeypatch):
    first = _job(monkeypatch, fetcher=_fetcher(_media()), transcriber=_transcriber())
    second = _job(monkeypatch, fetcher=_fetcher(_media()), transcriber=_transcriber())
    assert first == second


def test_caption_only_when_no_speech(monkeypatch):
    media = _media(caption="Day 1: Seoul\nGyeongbokgung Palace at opening.\n")
    result = _job(
        monkeypatch,
        fetcher=_fetcher(media),
        transcriber=_transcriber(error=NoSpeech("no speech detected")),
    )
    validate_extraction(result)
    assert result["outcome"] == "partial"
    assert result["inputs_used"]["transcript"]["used"] is False
    assert result["inputs_used"]["caption"]["role"] == "primary"
    assert any(place["name"]["normalized"] == "Gyeongbokgung Palace" for place in result["places"])
    assert any(warning["code"] == "no_speech" for warning in result["warnings"])


def test_no_speech_and_no_caption_is_an_error(monkeypatch):
    media = _media(caption=None)
    result = _job(
        monkeypatch,
        fetcher=_fetcher(media),
        transcriber=_transcriber(error=NoSpeech("no speech detected", details={"word_count": 1})),
    )
    assert "schema_version" not in result
    assert schema_errors("ExtractorError", result["error"]) == []
    assert result["error"]["code"] == "no_speech"
    assert result["error"]["needs_user_action"] == "upload_screen_recording"


def test_video_too_long_skips_transcribe(monkeypatch):
    calls = {"n": 0}

    def transcribe(_wav, language="auto_en_hi"):
        calls["n"] += 1
        raise AssertionError("should not transcribe")

    result = _job(monkeypatch, fetcher=_fetcher(_media(duration_s=500)), transcriber=transcribe)
    assert calls["n"] == 0
    assert result["error"]["code"] == "video_too_long"
    assert schema_errors("ExtractorError", result["error"]) == []


def test_bad_job_does_not_fetch():
    def fetch(*_args, **_kwargs):
        raise AssertionError("fetcher should not run")

    result = process_job(
        {"job_id": "not-a-uuid", "url": URL, "user_id": USER, "lang_hint": "en"},
        fetcher=fetch,
    )
    assert result["error"]["code"] == "internal"
    assert schema_errors("ExtractorError", result["error"]) == []


def test_unsupported_url_does_not_use_the_network():
    result = process_job({"job_id": JOB, "url": "ftp://example.com/video", "user_id": USER, "lang_hint": "en"})
    assert result["error"]["code"] == "unsupported_url"


def test_worker_writes_the_response(monkeypatch, tmp_path):
    out = tmp_path / "out.json"
    result = _job(
        monkeypatch,
        fetcher=_fetcher(_media()),
        transcriber=_transcriber(),
        out=out,
    )
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written == result
    assert written["job_id"] == JOB


def test_gemini_path_is_used_when_the_key_is_set(monkeypatch):
    draft = stub_extract(TRANSCRIPT["text"], CAPTION)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test")

    def fake_call(_prompt, _schema, model, api_key):
        assert model == "gemini-test"
        assert api_key == "test-key-not-real"
        return json.dumps(draft), {"input_tokens": 12, "output_tokens": 7}

    monkeypatch.setattr("travelhues_extractor.llm._call_gemini", fake_call)
    result = process_job(
        {"job_id": JOB, "url": URL, "user_id": USER, "lang_hint": "auto_en_hi"},
        fetcher=_fetcher(_media()),
        transcriber=_transcriber(),
    )
    validate_extraction(result)
    assert result["versions"]["llm"] == {"provider": "gemini", "model": "gemini-test"}
    assert result["usage"]["totals"]["input_tokens"] == 12
    assert not any(warning["code"] == "llm_stub" for warning in result["warnings"])


def test_llm_corrected_band_is_capped():
    media = _media(caption="Gyeongbokgung Palace")
    draft = {
        "title": "Seoul",
        "reel_type": "single_place",
        "reel_type_confidence": 0.9,
        "destination": {"name": "Seoul", "country_code": "KR", "confidence": 0.9, "quote": "Seoul"},
        "places": [
            {
                "name": "Gyeongbokgung Palace",
                "as_said": "Byungbukong Palace",
                "category": "sightseeing",
                "kind": "palace",
                "day": 1,
                "name_source": "llm_corrected",
                "score": 0.95,
                "quote": "Byungbukong Palace",
                "position": 0,
            }
        ],
        "unresolved_mentions": [],
        "day_map": {
            "status": "consistent",
            "entries": [
                {
                    "reel_day": 1,
                    "trip_day": 1,
                    "location": "Seoul",
                    "basis": "same_numbering",
                    "confidence": 0.9,
                    "quote": "Gyeongbokgung Palace",
                }
            ],
        },
    }
    result = build_response(
        job_id=JOB,
        media=media,
        transcript=TRANSCRIPT,
        draft=draft,
        llm_meta={"provider": "gemini", "model": "gemini-test", "input_tokens": None, "output_tokens": None},
        timings_ms={"fetching": 1, "transcribing": 2, "extracting": 3},
        generated_at=datetime(2026, 12, 10, tzinfo=UTC).isoformat().replace("+00:00", "Z"),
        stt_model="large-v3-turbo",
    )
    validate_extraction(result)
    place = result["places"][0]
    assert place["name_source"] == "llm_corrected"
    assert place["confidence"]["band"] == "medium"
    assert place["confidence"]["overall"] >= 0.8


def test_pgmq_consumer_is_not_wired():
    with pytest.raises(NotImplementedError, match="pgmq"):
        consume_pgmq_forever()


def test_cli_writes_stdout(monkeypatch, capsys, tmp_path):
    from travelhues_extractor.cli import main

    out = tmp_path / "cli.json"

    def fake_process(job, *, out=None, **_kwargs):
        payload = {"schema_version": "reel_extraction/1.1", "job_id": job["job_id"], "title": "ok"}
        if out:
            from pathlib import Path

            Path(out).write_text("{}", encoding="utf-8")
        assert job["user_id"] == "user_9"
        assert job["lang_hint"] == "hi"
        return payload

    monkeypatch.setattr("travelhues_extractor.cli.process_job", fake_process)
    code = main([URL, "--lang-hint", "hi", "--user-id", "user_9", "--job-id", JOB, "--out", str(out)])
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["job_id"] == JOB
    assert out.read_text(encoding="utf-8") == "{}"
