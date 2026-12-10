"""``travelhues-extract <url> [--lang-hint] [--out]``."""

from __future__ import annotations

import argparse
import json
import sys

from travelhues_extractor.pipeline import new_job_id
from travelhues_extractor.transcribe import LANG_MODES
from travelhues_extractor.worker import process_job


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="travelhues-extract",
        description=("Turn a public Instagram reel or YouTube URL into a reel_extraction/1.1 itinerary draft."),
    )
    parser.add_argument("url", help="Public Instagram reel or YouTube URL")
    parser.add_argument(
        "--lang-hint",
        default="auto_en_hi",
        choices=list(LANG_MODES),
        help="default auto_en_hi: lock speech detection to English or Hindi",
    )
    parser.add_argument("--out", help="Write the JSON response to this path")
    parser.add_argument("--job-id", default=None, help="UUID. Generated when omitted.")
    parser.add_argument("--user-id", default=None, help="App user id, kept for the queue payload")
    args = parser.parse_args(argv)
    job = {
        "job_id": args.job_id or new_job_id(),
        "url": args.url,
        "user_id": args.user_id,
        "lang_hint": args.lang_hint,
    }
    result = process_job(job, out=args.out)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if "error" not in result or "schema_version" in result else 2


if __name__ == "__main__":
    sys.exit(main())
