"""Job entry point.

Accepts one job::

    {"job_id": "<uuid>", "url": "https://...", "user_id": "<app user>", "lang_hint": "auto_en_hi"}

``process_job`` returns the ``reel_extraction/1.1`` envelope, or
``{"job_id", "error"}`` with an ``ExtractorError`` body. Pass ``out`` to also
write that JSON.

TODO(supabase-pgmq): consume jobs from Supabase Queue (pgmq) instead of a
direct call. Not implemented — call ``process_job`` directly.

Intended wiring, when it is built:

- Read ``SUPABASE_URL`` and ``SUPABASE_SERVICE_ROLE_KEY``.
- Queue name from ``SUPABASE_PGMQ_QUEUE`` (default ``reel_extractions``).
- Read: ``select pgmq.read('reel_extractions', vt => 120, qty => 1);``
  Message body is ``{job_id, url, user_id, lang_hint}``.
- On success, write the envelope (Storage + ``saved_reels``) and
  ``select pgmq.delete('reel_extractions', msg_id);``.
- On a retryable ``ExtractorError``, leave the message until the visibility
  timeout. On a terminal error, record it and delete the message.

``user_id`` is part of the job so that future persistence can attribute the
draft. It is not a field on the extraction envelope.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from travelhues_extractor.pipeline import extract_reel

logger = logging.getLogger(__name__)


def process_job(job: dict, *, out: str | Path | None = None, **kwargs) -> dict:
    """Run one extraction job and optionally write the JSON response."""
    job = job or {}
    job_id = str(job.get("job_id") or "")
    url = job.get("url") or ""
    lang_hint = job.get("lang_hint") or "auto_en_hi"
    user_id = job.get("user_id")
    logger.info("process_job id=%s user_id=%s", job_id, user_id)
    result = extract_reel(
        url,
        job_id=job_id,
        lang_hint=lang_hint,
        user_id=str(user_id) if user_id is not None else None,
        **kwargs,
    )
    if out is not None:
        path = Path(out)
        if path.is_dir() or (out.endswith("/") if isinstance(out, str) else False):
            path.mkdir(parents=True, exist_ok=True)
            path = path / f"{job_id or 'job'}.json"
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def consume_pgmq_forever() -> None:
    """TODO(supabase-pgmq): poll ``reel_extractions`` and call ``process_job``.

    See the module docstring. This function does not connect to Supabase.
    """
    raise NotImplementedError(
        "Supabase pgmq consumer is not wired. Call process_job({job_id, url, user_id, lang_hint}) directly."
    )


def main(argv: list[str] | None = None) -> int:
    """``python -m travelhues_extractor.worker job.json --out response.json``."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Run one extractor job from a JSON file.")
    parser.add_argument("job_file")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    job = json.loads(Path(args.job_file).read_text(encoding="utf-8"))
    result = process_job(job, out=args.out)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if "error" not in result else 2


if __name__ == "__main__":
    import sys

    sys.exit(main())
