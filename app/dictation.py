"""Speech-to-text (local faster-whisper, CPU) and narrative cleanup (optional Ollama)."""
import logging
import os
import re
import threading

log = logging.getLogger("dictation")
_model = None
_model_lock = threading.Lock()


def _get_model():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel  # imported lazily: heavy
            name = os.environ.get("WHISPER_MODEL", "base.en")
            log.info("loading whisper model %s (first run downloads it)", name)
            _model = WhisperModel(name, device="cpu", compute_type="int8",
                                  download_root=os.environ.get("MODEL_DIR", "/data/models"),
                                  cpu_threads=int(os.environ.get("WHISPER_THREADS", "4")))
        return _model


def transcribe(path: str) -> str:
    segments, _ = _get_model().transcribe(path, language="en", beam_size=1, vad_filter=True)
    return " ".join(s.text.strip() for s in segments).strip()


_FILLERS = re.compile(r"\b(um+|uh+|er+|ah+|you know|like,)\s*", re.I)
_WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}


def basic_cleanup(text: str) -> str:
    t = _FILLERS.sub("", text or "").strip()
    t = re.sub(r"\s+", " ", t)
    if t and not t.endswith((".", "!", "?")):
        t += "."
    return t[:1].upper() + t[1:]


def spoken_tenths(text: str) -> int | None:
    """'point three' / '0.3 hours' / '20 minutes' / 'half an hour' → tenths (rounded up)."""
    t = (text or "").lower()
    m = re.search(r"\bpoint (one|two|three|four|five|six|seven|eight|nine)\b", t)
    if m:
        return _WORDNUM[m.group(1)]
    m = re.search(r"\b(\d+(?:\.\d)?)\s*(?:hours?|hrs?)\b", t)
    if m:
        return max(1, round(float(m.group(1)) * 10))
    m = re.search(r"\b(\d{1,3})\s*(?:minutes?|mins?)\b", t)
    if m:
        return max(1, -(-int(m.group(1)) // 6))
    if re.search(r"\bhalf an hour\b", t):
        return 5
    return None


def polish(note: str, subject: str = "", client: str = "") -> dict:
    """Return {"narrative", "tenths", "ai"}. Uses the configured AI provider if enabled, else simple cleanup."""
    from . import ai  # local import avoids a cycle at startup
    if not (note or "").strip():
        return {"narrative": "", "tenths": None, "ai": False}
    if ai.enabled():
        try:
            r = ai.polish(note, subject, client)
            if r["narrative"]:
                return {**r, "tenths": r["tenths"] or spoken_tenths(note), "ai": True}
        except Exception as ex:
            log.warning("AI polish failed, using basic cleanup: %s", ex)
    return {"narrative": basic_cleanup(note), "tenths": spoken_tenths(note), "ai": False}
