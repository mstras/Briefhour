"""Speech-to-text (local faster-whisper, CPU) and narrative cleanup (optional Ollama)."""
import json
import logging
import os
import re
import threading
import urllib.request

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

PROMPT = """You turn an attorney's dictated note into one legal billing narrative line.
Rules:
- Start with an action verb in the present tense (Review, Draft, Revise, Correspond with, Confer with, Analyze, Prepare).
- Be concise and specific: 1-2 sentences, under 40 words. Use "re:" for the subject.
- Use only facts in the note or the email subject. Never invent names, documents or outcomes.
- Do not mention time spent, rates or the word "dictation".
- Output only the narrative text, no quotes, no preamble.

Email subject: {subject}
Client: {client}
Dictated note: {note}
"""


def basic_cleanup(text: str) -> str:
    t = _FILLERS.sub("", text or "").strip()
    t = re.sub(r"\s+", " ", t)
    if t and not t.endswith((".", "!", "?")):
        t += "."
    return t[:1].upper() + t[1:]


def polish(note: str, subject: str = "", client: str = "") -> str:
    """Return a billing narrative. Falls back to simple cleanup if Ollama isn't configured or fails."""
    url = os.environ.get("OLLAMA_URL", "").rstrip("/")
    if not note.strip():
        return ""
    if not url:
        return basic_cleanup(note)
    payload = {
        "model": os.environ.get("OLLAMA_MODEL", "llama3.2:3b"),
        "prompt": PROMPT.format(subject=subject or "(none)", client=client or "(unassigned)", note=note),
        "stream": False,
        "options": {"temperature": 0.2},
    }
    try:
        req = urllib.request.Request(f"{url}/api/generate", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=int(os.environ.get("OLLAMA_TIMEOUT", "90"))) as r:
            out = json.loads(r.read())["response"].strip().strip('"').strip()
        return out or basic_cleanup(note)
    except Exception as ex:
        log.warning("ollama failed, using basic cleanup: %s", ex)
        return basic_cleanup(note)
