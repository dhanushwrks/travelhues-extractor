"""Pipeline errors and the contract's ExtractorError mapping.

Categories follow the prototype (blocked_login_required, rate_limited, not_found,
no_speech, download_failed, unknown). ``code`` values are the contract's ErrorCode
enum, which is what the app renders.
"""

from __future__ import annotations


class PipelineError(Exception):
    category = "unknown"
    code = "internal"
    stage = "fetching"
    retryable = True
    needs_user_action = "retry_later"
    user_message = "Something went wrong while reading that reel. Try again in a bit."
    retry_after_s: int | None = None

    def __init__(self, message: str, *, details: dict | None = None, meta: object | None = None):
        super().__init__(message)
        self.details = details or {}
        self.meta = meta


class UnsupportedURL(PipelineError):
    category = "unsupported_url"
    code = "unsupported_url"
    stage = "submit"
    retryable = False
    needs_user_action = "change_url"
    user_message = "That link isn't an Instagram reel or a YouTube video we can read."


class BlockedOrLoginRequired(PipelineError):
    category = "blocked_login_required"
    code = "download_blocked"
    stage = "fetching"
    retryable = True
    needs_user_action = "upload_screen_recording"
    retry_after_s = 600
    user_message = "We couldn't open that reel. Paste the caption or upload a screen recording instead."


class RateLimited(PipelineError):
    category = "rate_limited"
    code = "rate_limited"
    stage = "fetching"
    retryable = True
    needs_user_action = "retry_later"
    retry_after_s = 60
    user_message = "The video site is rate-limiting us. Try again in a minute."


class NotFound(PipelineError):
    category = "not_found"
    code = "private_or_deleted"
    stage = "fetching"
    retryable = False
    needs_user_action = "change_url"
    user_message = "That reel is private, deleted, or not a public video."


class NoSpeech(PipelineError):
    category = "no_speech"
    code = "no_speech"
    stage = "transcribing"
    retryable = False
    needs_user_action = "upload_screen_recording"
    user_message = (
        "This reel looks like music only. Paste the caption or upload a screen recording "
        "and we'll read the on-screen text."
    )


class DownloadFailed(PipelineError):
    category = "download_failed"
    code = "internal"
    stage = "fetching"
    retryable = True
    needs_user_action = "retry_later"
    user_message = "We couldn't download that reel. Try again in a bit."


class VideoTooLong(PipelineError):
    category = "video_too_long"
    code = "video_too_long"
    stage = "fetching"
    retryable = False
    needs_user_action = "none"
    user_message = "That video is longer than the short-form limit for this extractor."


class TranscriptionFailed(PipelineError):
    category = "stt_failed"
    code = "stt_failed"
    stage = "transcribing"
    retryable = True
    needs_user_action = "retry_later"
    user_message = "We couldn't transcribe the audio. Try again in a bit."


class LLMFailed(PipelineError):
    category = "llm_failed"
    code = "llm_failed"
    stage = "extracting"
    retryable = True
    needs_user_action = "retry_later"
    user_message = "The extraction model failed. Try again in a bit."


def to_extractor_error(exc: PipelineError, *, trace_id: str | None = None) -> dict:
    """Shape a pipeline error as a contract ExtractorError object."""
    return {
        "code": exc.code,
        "message": str(exc)[:600],
        "user_message": exc.user_message,
        "stage": exc.stage,
        "retryable": exc.retryable,
        "retry_after_s": exc.retry_after_s,
        "needs_user_action": exc.needs_user_action,
        "details": exc.details,
        "trace_id": trace_id,
    }
