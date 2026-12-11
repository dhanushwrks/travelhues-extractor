"""Run fetch -> transcribe -> extract -> build for one URL.

Network and the Whisper model are reached only through ``fetcher`` and
``transcriber``. Tests pass fakes. ``NoSpeech`` does not fail the job when the
post caption still has text: the extraction continues caption-only and the
envelope outcome is ``partial``.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from datetime import UTC, datetime

from travelhues_extractor.build import build_response
from travelhues_extractor.errors import (
    LLMFailed,
    NoSpeech,
    PipelineError,
    VideoTooLong,
    to_extractor_error,
)
from travelhues_extractor.fetch import fetch_reel
from travelhues_extractor.llm import extract_structured
from travelhues_extractor.transcribe import model_name, transcribe_wav
from travelhues_extractor.validate import ContractError

logger = logging.getLogger(__name__)

_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class InvalidJob(PipelineError):
    category = "invalid_job"
    code = "internal"
    stage = "submit"
    retryable = False
    needs_user_action = "none"
    user_message = "This job is missing a valid id, url, or language hint."


class SchemaInvalid(PipelineError):
    category = "schema_validation_failed"
    code = "schema_validation_failed"
    stage = "extracting"
    retryable = False
    needs_user_action = "none"
    user_message = "We couldn't structure that reel into the itinerary format."


def max_duration_s() -> int:
    raw = os.environ.get("TRAVELHUES_MAX_DURATION_S", "").strip()
    if not raw:
        return 180
    try:
        return max(1, int(raw))
    except ValueError:
        return 180


def _now(clock) -> str:
    moment = clock() if clock else datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.isoformat().replace("+00:00", "Z")


def _failure(job_id: str, exc: PipelineError) -> dict:
    return {"job_id": job_id, "error": to_extractor_error(exc)}


def extract_reel(
    url: str,
    *,
    job_id: str,
    lang_hint: str = "auto_en_hi",
    user_id: str | None = None,
    clock=None,
    fetcher=fetch_reel,
    transcriber=transcribe_wav,
    extractor=extract_structured,
) -> dict:
    """Return a 1.1 envelope, or ``{"job_id", "error"}`` when the job cannot finish.

    ``user_id`` is accepted for the queue payload. It is not copied into the
    envelope (the contract has no such field). Persistence belongs to the
    Supabase pgmq consumer, which is not wired yet.
    """
    logger.debug("extract job=%s user_id=%s", job_id, user_id)
    if not _UUID.match(job_id or ""):
        return _failure(job_id or "", InvalidJob("job_id must be a uuid"))
    if lang_hint not in ("auto", "auto_en_hi", "en", "hi"):
        return _failure(job_id, InvalidJob(f"unsupported lang_hint: {lang_hint}"))
    # Reject a missing scheme before any network call.
    if not url or "://" not in url:
        from travelhues_extractor.errors import UnsupportedURL

        return _failure(job_id, UnsupportedURL(f"not a public http(s) video url: {(url or '')[:180]}"))

    tmp = tempfile.mkdtemp(prefix="travelhues_")
    timings = {"fetching": 0, "transcribing": 0, "extracting": 0}
    try:
        started = time.perf_counter()
        try:
            media = fetcher(url, tmp)
        except NoSpeech as exc:
            timings["fetching"] = int((time.perf_counter() - started) * 1000)
            media = exc.meta
            if media is None or not (getattr(media, "caption", None) or "").strip():
                return _failure(job_id, exc)
            transcript = None
            stt_model = None
        except PipelineError as exc:
            return _failure(job_id, exc)
        else:
            timings["fetching"] = int((time.perf_counter() - started) * 1000)
            limit = max_duration_s()
            if media.duration_s is not None and media.duration_s > limit:
                return _failure(
                    job_id,
                    VideoTooLong(
                        f"duration {media.duration_s}s exceeds {limit}s",
                        details={"duration_s": media.duration_s, "max_duration_s": limit},
                    ),
                )
            started = time.perf_counter()
            try:
                transcript = transcriber(media.audio_path, language=lang_hint)
            except NoSpeech as exc:
                timings["transcribing"] = int((time.perf_counter() - started) * 1000)
                transcript = None
                stt_model = model_name()
                if not (media.caption or "").strip():
                    return _failure(job_id, exc)
            except PipelineError as exc:
                return _failure(job_id, exc)
            else:
                timings["transcribing"] = int((time.perf_counter() - started) * 1000)
                stt_model = (transcript or {}).get("model") or model_name()

        started = time.perf_counter()
        try:
            draft, llm_meta = extractor(transcript, media.caption, lang_hint=lang_hint)
        except LLMFailed as exc:
            return _failure(job_id, exc)
        except PipelineError as exc:
            return _failure(job_id, exc)
        timings["extracting"] = int((time.perf_counter() - started) * 1000)
        response = build_response(
            job_id=job_id,
            media=media,
            transcript=transcript,
            draft=draft,
            llm_meta=llm_meta,
            timings_ms=timings,
            generated_at=_now(clock),
            stt_model=stt_model,
        )
        try:
            from travelhues_extractor.validate import validate_extraction

            validate_extraction(response)
        except ContractError as exc:
            return _failure(job_id, SchemaInvalid(str(exc)[:600], details={"errors": exc.errors[:8]}))
        return response
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def new_job_id() -> str:
    return str(uuid.uuid4())
