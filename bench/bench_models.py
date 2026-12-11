#!/usr/bin/env python3
"""Run each Whisper model in a fresh subprocess (honest peak RAM) over audio files.

Appends one JSON object per run to ``bench/results/<OUT>`` (default ``bench.jsonl``).

    python bench/bench_models.py tiny,base en,hi audio/clip.wav
    EXTRA=--no-fallback OUT=bench_nofb.jsonl python bench/bench_models.py large-v3-turbo auto_en_hi clip.wav

The child process is ``python -m travelhues_extractor.transcribe``. Install the
package first (``pip install -e .``). ``--lang auto`` keeps open detection so
older benchmark rows stay comparable. The product default ``auto_en_hi`` is
what ``travelhues-extract`` uses.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 3:
        print("usage: bench_models.py models langs audio [audio ...]", file=sys.stderr)
        return 2
    models = [part for part in args[0].split(",") if part]
    langs = [part for part in args[1].split(",") if part]
    files = args[2:]
    extra = [part for part in os.environ.get("EXTRA", "").split() if part]
    out_dir = HERE / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / os.path.basename(os.environ.get("OUT", "bench.jsonl"))
    for audio in files:
        for model in models:
            for lang in langs:
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "travelhues_extractor.transcribe",
                        "--file",
                        audio,
                        "--model",
                        model,
                        "--lang",
                        lang,
                        *extra,
                    ],
                    capture_output=True,
                    text=True,
                )
                try:
                    start = proc.stdout.index("{")
                    result = json.loads(proc.stdout[start:])
                except (ValueError, json.JSONDecodeError):
                    print("FAIL", audio, model, lang, (proc.stderr or "")[-300:])
                    continue
                result["bench_file"] = os.path.basename(audio)
                with out_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(result, ensure_ascii=False) + "\n")
                timings = result.get("timings") or {}
                print(
                    os.path.basename(audio),
                    model,
                    lang,
                    result.get("language_detected"),
                    "load",
                    timings.get("model_load_s"),
                    "tx",
                    timings.get("transcribe_s"),
                    "RTF",
                    timings.get("real_time_factor"),
                    "RSS",
                    result.get("peak_rss_mb"),
                    (result.get("error") or {}).get("category", ""),
                    flush=True,
                )
    return 0


if __name__ == "__main__":
    sys.exit(main())
