#!/usr/bin/env python3
"""Download-only bench. Writes 16 kHz wavs under bench/audio and appends JSONL.

    GAP=30 python bench/dl_batch.py bench/urls/urls_batch1.txt

No login, cookies, or proxies. Failures keep the prototype categories
(blocked_login_required, rate_limited, not_found, no_speech, download_failed).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from travelhues_extractor.errors import PipelineError
from travelhues_extractor.fetch import download_audio

HERE = Path(__file__).resolve().parent


def _sid(url: str) -> str:
    if "instagram" in url:
        token = url.rstrip("/").split("/")[-1].split("?")[0]
        return re.sub(r"\W+", "", token)
    if "youtu" in url:
        if "v=" in url:
            return url.split("v=")[-1].split("&")[0][:11]
        return url.rstrip("/").split("/")[-1].split("?")[0][:11]
    return re.sub(r"\W+", "", url)[-32:]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: dl_batch.py urls.txt", file=sys.stderr)
        return 2
    gap = float(os.environ.get("GAP", "0"))
    audio_dir = HERE / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    log_path = HERE / "results" / "downloads.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    urls = Path(args[0]).read_text(encoding="utf-8").split()
    for url in urls:
        time.sleep(gap)
        sid = _sid(url)
        tmp = audio_dir / f"_tmp_{sid}"
        tmp.mkdir(parents=True, exist_ok=True)
        started = time.time()
        record: dict = {
            "url": url,
            "id": sid,
            "platform": "instagram" if "instagram" in url else ("youtube" if "youtu" in url else "other"),
        }
        try:
            fetched = download_audio(url, str(tmp))
            os.replace(fetched["path"], audio_dir / f"{sid}.wav")
            record.update(
                ok=True,
                title=fetched["title"],
                uploader=fetched["uploader"],
                duration=fetched["duration"],
                caption=fetched["description"],
            )
        except PipelineError as exc:
            record.update(ok=False, category=exc.category, error=str(exc)[:500])
        except Exception as exc:
            record.update(ok=False, category="unknown", error=f"{type(exc).__name__}: {exc}"[:500])
        record["dl_s"] = round(time.time() - started, 1)
        shutil.rmtree(tmp, ignore_errors=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(
            sid,
            record["ok"],
            record.get("category", ""),
            str(record.get("error", ""))[:150].replace("\n", " "),
            record["dl_s"],
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
