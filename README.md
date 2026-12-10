Extractor for reels DY

# TravelHues extractor

Worker that turns a public Instagram Reel or YouTube link into a `reel_extraction/1.1` itinerary draft: caption and metadata, a transcript, places, a day map, and itinerary blocks.

Speech-to-text runs locally (faster-whisper, CPU, int8). Place names are then structured either by Gemini or, when `GEMINI_API_KEY` is unset, by a deterministic gazetteer stub. Google Places resolution and the Supabase queue are not wired.

## Setup

ffmpeg is required (yt-dlp uses it to write 16 kHz mono wav). PyAV must stay on **16.1.0**. av 17 and newer break audio decoding in faster-whisper 1.2.x.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
python -c "import av; assert av.__version__ == '16.1.0'"
```

Copy `.env.example` to `.env` if you want Gemini. With `GEMINI_API_KEY` empty the worker still returns a schema-valid draft from the gazetteer. No login, cookies, or proxies are used. Temp audio lives in a private directory and is deleted when the job finishes.

Optional: `pip install spacy` and `python -m spacy download en_core_web_sm` adds NER on top of the regex and gazetteer. The package does not require it.

Defaults when the matching env var is empty:

| Variable | Default |
| --- | --- |
| `GEMINI_MODEL` | `gemini-2.5-flash` |
| `TRAVELHUES_WHISPER_MODEL` | `large-v3-turbo` |
| `TRAVELHUES_WHISPER_COMPUTE_TYPE` | `int8` |
| `TRAVELHUES_WHISPER_DEVICE` | `cpu` |
| `TRAVELHUES_LANG_HINT` | `auto_en_hi` |
| `TRAVELHUES_MAX_DURATION_S` | `180` |
| `SUPABASE_PGMQ_QUEUE` | `reel_extractions` (not consumed yet) |

## CLI

```bash
travelhues-extract "https://www.instagram.com/reel/XXXX/" --lang-hint auto_en_hi --out out.json
travelhues-extract "https://www.youtube.com/shorts/XXXXXXXXXXX" --user-id user_123 --job-id 00000000-0000-4000-8000-000000000001
```

`--lang-hint` is `auto_en_hi` (default), `auto`, `en`, or `hi`.

`auto_en_hi` does not trust Whisper's open language detector. On Indian travel reels that detector often labels Hinglish as Urdu or another nearby language and the decode drifts. The worker reads the language probabilities, keeps only English and Hindi, and decodes with the higher of those two locked. `auto` is the old open detector, kept for benchmarks.

Exit code 0 prints a `reel_extraction/1.1` document. Exit code 2 prints `{"job_id", "error"}` where `error` is an `ExtractorError` (`no_speech`, `download_blocked`, `video_too_long`, ...).

Transcription only, same shape as the original prototype script:

```bash
python -m travelhues_extractor.transcribe "https://www.instagram.com/reel/XXXX/" --model large-v3-turbo --lang auto_en_hi
python -m travelhues_extractor.transcribe --file local.mp4 --model medium --lang hi --no-fallback
python -m travelhues_extractor.places transcript.txt
```

## Jobs

```bash
python -m travelhues_extractor.worker job.json --out response.json
```

`job.json` is `{job_id, url, user_id, lang_hint}`. `process_job` returns the envelope and, when `out` is set, writes it. `user_id` is for the app that queued the job. It is not a field on the contract, so it is not copied into the response.

`consume_pgmq_forever` raises `NotImplementedError`. The Supabase pgmq consumer (queue `reel_extractions`, read / delete, then write `saved_reels`) is left as a TODO in `src/travelhues_extractor/worker.py`.

## Docker

The image is multi-arch (`linux/amd64` and `linux/arm64`): `python:3.12-slim-bookworm` plus ffmpeg, with `av==16.1.0` installed before the rest of the stack. Model weights are not baked in; faster-whisper downloads `large-v3-turbo` on first transcription.

```bash
docker buildx build --platform linux/amd64,linux/arm64 -t travelhues-extractor:local .
docker run --rm -e GEMINI_API_KEY travelhues-extractor:local "https://www.youtube.com/shorts/XXXXXXXXXXX" --out /tmp/out.json
```

The default entrypoint is `travelhues-extract`. Override it to run `python -m travelhues_extractor.worker`.

## Architecture

```
URL
  -> fetch      yt-dlp: 16 kHz mono wav, caption, metadata, thumbnail URL
  -> transcribe faster-whisper large-v3-turbo, int8, CPU, lang auto_en_hi
                no_speech falls back to the caption instead of failing
  -> places     gazetteer fuzzy match + place-type regex (optional spaCy)
  -> llm        Gemini JSON (GEMINI_MODEL), or the deterministic stub
  -> build      reel_extraction/1.1 envelope
  -> validate   jsonschema draft 2020-12 + id cross-checks
```

What this worker fills in:

- `source` including `thumbnail_expires_at` decoded from an Instagram CDN `oe` timestamp. `thumbnail_storage_path` stays null; nothing is uploaded.
- `day_map`. Spoken "day N" lines are reel days. Caption ranges such as `Day 5 - Day 6 - Busan` become trip days. A trip day the reel never narrates has `reel_day: null` and basis `caption_only`. A mismatch sets `day_map.status` to `needs_confirmation` with a non-blocking `day_map.needs_input`. The top-level `outcome` stays `ok` or `partial`.
- `unresolved_mentions` for unnamed stops ("the market", "log bridge"), each linked to an activity and an itinerary block (`b1`, `b2`, ...).
- `completeness: extracted`. Every place has `resolution.status: pending`.

Not in this process (stubbed or omitted):

- **Gemini** when `GEMINI_API_KEY` is unset. The stub is deterministic and marked with warning `llm_stub`. A set key calls `google-genai`; a failed call returns `llm_failed` rather than silently switching to the stub.
- **Google Places** (`GOOGLE_PLACES_API_KEY`). The resolving stage is `cost_basis: not_run`.
- **Supabase pgmq** and any write to `saved_reels` or Storage.
- **OCR / keyframes** for silent reels. Caption text is the fallback; there is no frame pass.
- **OSRM / commute routing.** A commute is emitted only when the text names a mode (boat, zipline, metro, ...).
- **Cache.** `usage.cache.hit` is always false. The cache key is `{platform}:{external_id}:reel_extraction/1.1:extract-v1`.

Error categories from the prototype still classify yt-dlp failures: `blocked_login_required`, `rate_limited`, `not_found`, `no_speech`, `download_failed`. The JSON error `code` is the contract enum (`download_blocked`, `rate_limited`, `private_or_deleted`, `no_speech`, `internal`, ...).

## Contract

`contract/` is the 1.1 spec:

- `reel-extractor.schema.json` (draft 2020-12, `schema_version` const `reel_extraction/1.1`)
- `extractor.types.ts`, `dart-notes.md`, `CHANGELOG.md`
- `samples/seoul-example.response.json`, `samples/DXi265iTnDH.response.json`, plus that reel's transcript and caption
- `samples/sample.request.json`, `sample.status.json`, `sample.events.json`, `sample.error.json`
- `validate.py` re-exports the jsonschema helper

The package loads a byte copy at `src/travelhues_extractor/data/reel-extractor.schema.json`. Those two files must stay identical; `tests/test_contract.py` checks that, and validates both sample responses (including `day_map`, unresolved mentions, and block ids).

1.0 payloads do not validate as 1.1. `day_map`, `found_in`, and itinerary block `id` are required.

## Benchmarks

```bash
python bench/bench_models.py large-v3-turbo,small auto,auto_en_hi path/to/clip.wav
GAP=30 python bench/dl_batch.py bench/urls/urls_batch1.txt
```

`bench/urls/` holds the prototype URL lists. `bench/results/` keeps the smaller prototype logs (download attempts, `bench_largev3.jsonl`, `bench_missing.jsonl`, `bench_yt_nofb.jsonl`). The full `results/bench.jsonl` from the prototype (~214KB of default-model runs) is not committed.

## Tests

```bash
pytest
ruff check src tests bench contract
```

Tests do not download media or Whisper weights. Fetch, transcribe, and Gemini are faked. GitHub Actions runs the same lint and pytest on Ubuntu.

## Layout

```
src/travelhues_extractor/   fetch, transcribe, places, translit, llm, build, worker, cli
contract/                   1.1 schema, types, samples, validation helper
bench/                      bench_models.py, dl_batch.py, url lists, small result logs
tests/                      offline pytest
```
