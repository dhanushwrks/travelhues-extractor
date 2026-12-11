"""faster-whisper transcription. CPU, int8, default model large-v3-turbo.

Language mode ``auto_en_hi`` (the product default) does not use Whisper's open
language detector. That detector is unreliable on Indian travel reels: Hinglish
is often labelled Urdu, Punjabi, or another nearby language, and the decode
then drifts. ``auto_en_hi`` reads the language probabilities and keeps only
English vs Hindi, whichever scores higher, then decodes with that language
locked. ``auto`` remains available for benchmarks and still means open detection.

Temp audio created by :func:`run` is deleted in a finally block. ``transcribe_wav``
does not delete the caller's file. No login, cookies, or proxies.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from travelhues_extractor.errors import DownloadFailed, NoSpeech, PipelineError, TranscriptionFailed

try:
    import psutil
except ImportError:  # pragma: no cover - bench only
    psutil = None

DEFAULT_MODEL = "large-v3-turbo"
DEFAULT_COMPUTE = "int8"
DEFAULT_DEVICE = "cpu"
DEFAULT_LANG = "auto_en_hi"
LANG_MODES = ("auto", "auto_en_hi", "en", "hi")
HINGLISH_PROMPT = "Travel vlog spoken in English or Hindi, often mixed Hinglish. Keep place names as spoken."

_MODELS: dict[tuple, object] = {}


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def model_name() -> str:
    return _env("TRAVELHUES_WHISPER_MODEL", DEFAULT_MODEL)


def compute_type() -> str:
    return _env("TRAVELHUES_WHISPER_COMPUTE_TYPE", DEFAULT_COMPUTE)


def device() -> str:
    return _env("TRAVELHUES_WHISPER_DEVICE", DEFAULT_DEVICE)


def get_model(name: str, threads: int = 0, compute: str | None = None, device_name: str | None = None):
    """Load one Whisper model at a time so a bench loop does not stack RAM."""
    from faster_whisper import WhisperModel

    compute = compute or compute_type()
    device_name = device_name or device()
    key = (name, compute, device_name, threads)
    if key not in _MODELS:
        _MODELS.clear()
        _MODELS[key] = WhisperModel(name, device=device_name, compute_type=compute, cpu_threads=threads)
    return _MODELS[key]


def resolve_language(model, audio, mode: str) -> tuple[str | None, dict]:
    """Return the language code passed to Whisper, plus a small trace.

    ``None`` means open auto-detect (mode ``auto`` only). ``auto_en_hi`` never
    returns None: it picks ``en`` or ``hi``.
    """
    if mode in ("en", "hi"):
        return mode, {"mode": mode, "restricted": False, "chosen": mode}
    if mode == "auto":
        return None, {"mode": "auto", "restricted": False, "chosen": None}
    if mode != "auto_en_hi":
        raise ValueError(f"unknown language mode: {mode}")
    info: dict = {"mode": "auto_en_hi", "restricted": True}
    try:
        detected = model.detect_language(audio)
    except Exception as exc:
        info.update(fallback=f"detect_failed:{type(exc).__name__}", chosen="en", open_detect=None)
        return "en", info
    probs: dict[str, float] = {}
    top = None
    top_p = None
    if isinstance(detected, tuple) and detected:
        top = detected[0]
        if len(detected) >= 2:
            top_p = detected[1]
        raw_probs = detected[2] if len(detected) >= 3 else ()
        if isinstance(raw_probs, (list, tuple)):
            for item in raw_probs:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    probs[str(item[0])] = float(item[1])
        if top is not None and str(top) not in probs and top_p is not None:
            probs[str(top)] = float(top_p)
    en = float(probs.get("en", 0.0))
    hi = float(probs.get("hi", 0.0))
    chosen = "hi" if hi > en else "en"
    info.update(open_detect=top, open_probability=top_p, en=round(en, 4), hi=round(hi, 4), chosen=chosen)
    return chosen, info


class PeakRSS:
    """Sample process RSS (including children) and report the peak in MB."""

    def __init__(self) -> None:
        self.peak = 0
        self._stop = False
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        assert psutil is not None
        proc = psutil.Process()
        while not self._stop:
            try:
                self.peak = max(self.peak, proc.memory_info().rss)
            except Exception:
                pass
            time.sleep(0.05)

    def __enter__(self) -> PeakRSS:
        if psutil:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop = True
        if self._thread:
            self._thread.join()

    @property
    def mb(self) -> float:
        return round(self.peak / 1e6, 1)


def transcribe_wav(
    wav: str,
    *,
    model_name_override: str | None = None,
    language: str = DEFAULT_LANG,
    beam_size: int = 5,
    threads: int = 0,
    initial_prompt: str | None = None,
    vad: bool = True,
    fallback: bool = True,
) -> dict:
    """Transcribe one wav. Raises ``NoSpeech`` or ``TranscriptionFailed``.

    Does not delete ``wav``.
    """
    name = model_name_override or model_name()
    started = time.time()
    try:
        model = get_model(name, threads)
    except Exception as exc:
        raise TranscriptionFailed(f"{type(exc).__name__}: {exc}") from exc
    load_s = time.time() - started
    lang, resolution = resolve_language(model, wav, language)
    prompt = initial_prompt
    if prompt is None and language == "auto_en_hi":
        prompt = HINGLISH_PROMPT
    decode_started = time.time()
    kwargs = {} if fallback else {"temperature": 0.0}
    try:
        segments_iter, info = model.transcribe(
            wav,
            language=lang,
            beam_size=beam_size,
            vad_filter=vad,
            vad_parameters={"min_silence_duration_ms": 500},
            initial_prompt=prompt,
            condition_on_previous_text=False,
            **kwargs,
        )
        segments = [
            {
                "start": round(seg.start, 2),
                "end": round(seg.end, 2),
                "text": seg.text.strip(),
                "no_speech_prob": round(seg.no_speech_prob, 3),
            }
            for seg in segments_iter
            if seg.text and seg.text.strip()
        ]
    except Exception as exc:
        raise TranscriptionFailed(f"{type(exc).__name__}: {exc}") from exc
    tx_s = time.time() - decode_started
    text = " ".join(seg["text"] for seg in segments).strip()
    duration = float(getattr(info, "duration", 0.0) or 0.0)
    speech = float(getattr(info, "duration_after_vad", 0.0) or 0.0)
    result = {
        "model": name,
        "language_requested": language,
        "language_detected": getattr(info, "language", None) or lang,
        "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 3),
        "language_resolution": resolution,
        "audio_duration_s": round(duration, 2),
        "speech_duration_s": round(speech, 2),
        "text": text,
        "segments": segments,
        "timings": {
            "model_load_s": round(load_s, 2),
            "transcribe_s": round(tx_s, 2),
            "real_time_factor": round(tx_s / duration, 3) if duration else None,
        },
    }
    if len(text) < 3 or speech < 3:
        raise NoSpeech(
            "no speech detected (music-only or silent audio)",
            details={"word_count": len(text.split()), "speech_duration_s": round(speech, 2)},
        )
    return result


def extract_audio_from_file(path: str, workdir: str) -> dict:
    wav = os.path.join(workdir, "audio.wav")
    completed = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", path, "-vn", "-ar", "16000", "-ac", "1", wav],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0 or not os.path.exists(wav):
        raise DownloadFailed("ffmpeg could not read file: " + (completed.stderr or "")[-300:])
    return {
        "path": wav,
        "title": os.path.basename(path),
        "uploader": None,
        "description": "",
        "duration": None,
    }


def run(
    url: str | None = None,
    file: str | None = None,
    model: str | None = None,
    language: str = "auto",
    beam_size: int = 5,
    threads: int = 0,
    initial_prompt: str | None = None,
    fallback: bool = True,
) -> dict:
    """Prototype-compatible one-shot: download or read a file, transcribe, delete temp audio.

    The bench scripts shell out to this and parse the JSON. ``language`` defaults
    to ``auto`` here so old benchmark commands keep open detection; the product
    CLI defaults to ``auto_en_hi``.
    """
    from travelhues_extractor.fetch import download_audio

    started = time.time()
    tmp = tempfile.mkdtemp(prefix="reel_")
    result: dict = {"source": url or file, "ok": False}
    try:
        with PeakRSS() as rss:
            t0 = time.time()
            meta = download_audio(url, tmp) if url else extract_audio_from_file(file or "", tmp)
            result["timings"] = {"download_s": round(time.time() - t0, 2)}
            result["meta"] = {key: meta[key] for key in ("title", "uploader", "description", "duration")}
            transcribed = transcribe_wav(
                meta["path"],
                model_name_override=model,
                language=language,
                beam_size=beam_size,
                threads=threads,
                initial_prompt=initial_prompt,
                fallback=fallback,
            )
            result["timings"].update(transcribed.pop("timings"))
            result.update(transcribed)
        result["peak_rss_mb"] = rss.mb
        result["ok"] = True
    except NoSpeech as exc:
        result["error"] = {"category": exc.category, "message": str(exc)[:600]}
        if exc.details:
            result["error"]["details"] = exc.details
    except PipelineError as exc:
        result["error"] = {"category": exc.category, "message": str(exc)[:600]}
    except Exception as exc:
        result["error"] = {"category": "unknown", "message": f"{type(exc).__name__}: {exc}"[:600]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        result["temp_deleted"] = not os.path.exists(tmp)
        result.setdefault("timings", {})["total_s"] = round(time.time() - started, 2)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Transcribe a reel URL or a local file with faster-whisper.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", nargs="?")
    parser.add_argument("--file")
    parser.add_argument("--model", default=None, help="default: large-v3-turbo (or TRAVELHUES_WHISPER_MODEL)")
    parser.add_argument("--lang", default="auto", choices=list(LANG_MODES))
    parser.add_argument("--beam", type=int, default=5)
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--prompt", default=None)
    parser.add_argument("--no-fallback", action="store_true", help="temperature 0 only (faster on music)")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if not args.url and not args.file:
        parser.error("give a URL or --file")
    result = run(
        args.url,
        args.file,
        args.model,
        args.lang,
        args.beam,
        args.threads,
        args.prompt,
        fallback=not args.no_fallback,
    )
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(payload)
    print(payload)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
