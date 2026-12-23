"""Optional AI assistance, off by default.

DATA POLICY (enforced here, explained in the README and the Settings tab):
Email and billing data is privileged and confidential. Only two kinds of model may be connected:
  1. Internal models you run yourself (e.g. Ollama, vLLM, LM Studio on your own hardware), or
  2. Paid, commercial API services whose contract states that customer prompts and outputs are NOT used
     to train or improve models (ideally with zero data retention).
Free tiers, consumer chat apps and any service that may learn from submitted data must never be used.
Briefhour refuses to call any provider until AI_POLICY_ACK is set to the exact confirmation string.
"""
import json
import logging
import os
import re
import urllib.error
import urllib.request

from . import db

log = logging.getLogger("ai")
ACK_PHRASE = "no-training-confirmed"
PROVIDERS = {
    "ollama": "Ollama (internal)",
    "openai_compatible": "OpenAI-compatible endpoint",
    "openai": "OpenAI API (paid)",
    "azure_openai": "Azure OpenAI (paid)",
    "anthropic": "Anthropic API (paid)",
}
LOCAL_PROVIDERS = {"ollama"}


def _e(k, d=""):
    return os.environ.get(k, d)


def provider() -> str:
    p = _e("AI_PROVIDER", "").strip().lower()
    if not p and _e("OLLAMA_URL"):  # 0.1.0 compatibility
        return "ollama"
    return p


def model() -> str:
    defaults = {"ollama": _e("OLLAMA_MODEL", "llama3.2:3b")}
    return _e("AI_MODEL") or defaults.get(provider(), "")


def acknowledged() -> bool:
    return _e("AI_POLICY_ACK").strip().lower() == ACK_PHRASE


def enabled() -> bool:
    return provider() in PROVIDERS and acknowledged() and bool(model())


def redact_enabled() -> bool:
    default = "0" if provider() in LOCAL_PROVIDERS else "1"
    return _e("AI_REDACT", default) == "1"


def status() -> dict:
    p = provider()
    reason = None
    if not p:
        reason = "AI_PROVIDER not set"
    elif p not in PROVIDERS:
        reason = f"Unknown AI_PROVIDER '{p}'"
    elif not acknowledged():
        reason = f"AI_POLICY_ACK must be set to '{ACK_PHRASE}' after confirming the provider's no-training terms"
    elif not model():
        reason = "AI_MODEL not set"
    last = db.query("SELECT COUNT(*) n, SUM(chars_sent) chars FROM ai_log WHERE at >= datetime('now','-30 days')", one=True)
    return {"enabled": enabled(), "provider": p or None, "provider_label": PROVIDERS.get(p), "model": model() or None,
            "local": p in LOCAL_PROVIDERS, "redact": redact_enabled(), "max_chars": _max_chars(),
            "disabled_reason": reason, "calls_30d": last["n"] or 0, "chars_30d": last["chars"] or 0}


def _max_chars() -> int:
    return int(_e("AI_MAX_CHARS", "6000"))


_REDACTIONS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[ssn]"),
    (re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b"), "[phone]"),
    (re.compile(r"\b(?:\d[ -]?){8,19}\b"), "[number]"),  # account / card / routing numbers
]


def redact(text: str) -> str:
    if not text or not redact_enabled():
        return text or ""
    for rx, rep in _REDACTIONS:
        text = rx.sub(rep, text)
    return text


class AIError(RuntimeError):
    pass


def _http(url: str, body: dict, headers: dict, timeout: int) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise AIError(f"{e.code} from AI provider: {detail}")
    except urllib.error.URLError as e:
        raise AIError(f"Cannot reach AI provider: {e.reason}")


def chat(feature: str, system: str, user: str, json_mode: bool = False, max_tokens: int = 700) -> str:
    if not enabled():
        raise AIError(status()["disabled_reason"] or "AI is disabled")
    p, m, timeout = provider(), model(), int(_e("AI_TIMEOUT", "90"))
    user = user[: _max_chars() * 2]
    sent = len(system) + len(user)
    try:
        if p == "ollama":
            base = (_e("AI_BASE_URL") or _e("OLLAMA_URL", "http://localhost:11434")).rstrip("/")
            body = {"model": m, "stream": False, "options": {"temperature": 0.2},
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if json_mode:
                body["format"] = "json"
            out = _http(f"{base}/api/chat", body, {}, timeout)["message"]["content"]
        elif p in ("openai", "openai_compatible"):
            base = (_e("AI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
            body = {"model": m, "temperature": 0.2, "max_tokens": max_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if "api.openai.com" in base:
                body["store"] = False  # never keep completions in the OpenAI dashboard
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            hdr = {"Authorization": f"Bearer {_e('AI_API_KEY')}"} if _e("AI_API_KEY") else {}
            out = _http(f"{base}/chat/completions", body, hdr, timeout)["choices"][0]["message"]["content"]
        elif p == "azure_openai":
            base = _e("AI_BASE_URL").rstrip("/")  # https://<resource>.openai.azure.com
            ver = _e("AI_API_VERSION", "2024-10-21")
            body = {"temperature": 0.2, "max_tokens": max_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            url = f"{base}/openai/deployments/{m}/chat/completions?api-version={ver}"
            out = _http(url, body, {"api-key": _e("AI_API_KEY")}, timeout)["choices"][0]["message"]["content"]
        elif p == "anthropic":
            base = (_e("AI_BASE_URL") or "https://api.anthropic.com").rstrip("/")
            body = {"model": m, "max_tokens": max_tokens, "temperature": 0.2, "system": system,
                    "messages": [{"role": "user", "content": user + ("\n\nRespond with JSON only." if json_mode else "")}]}
            r = _http(f"{base}/v1/messages", body, {"x-api-key": _e("AI_API_KEY"), "anthropic-version": "2023-06-01"}, timeout)
            out = "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
        else:
            raise AIError(f"Unknown provider {p}")
        db.execute("INSERT INTO ai_log(feature,provider,model,chars_sent,ok) VALUES(?,?,?,?,1)", (feature, p, m, sent))
        return out.strip()
    except Exception as ex:
        db.execute("INSERT INTO ai_log(feature,provider,model,chars_sent,ok,error) VALUES(?,?,?,?,0,?)",
                   (feature, p, m, sent, str(ex)[:300]))
        raise


def chat_json(feature: str, system: str, user: str, max_tokens: int = 900) -> dict:
    text = chat(feature, system, user, json_mode=True, max_tokens=max_tokens)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise AIError("AI response was not JSON")
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError as ex:
        raise AIError(f"AI response was not valid JSON: {ex}")


# ---------------------------------------------------------------- features

_NARRATIVE_RULES = """Billing narrative rules:
- Start with a present-tense action verb (Review, Draft, Revise, Analyze, Correspond with, Confer with, Prepare, Research).
- Be specific about the document or issue; use "re:" for the subject; 1-2 sentences, under 40 words.
- Use only facts in the input. Never invent names, documents, dates or outcomes.
- No time amounts, rates, or words like "dictation" or "email from AI"."""


def _num(v, lo, hi):
    try:
        v = int(round(float(v)))
        return v if lo <= v <= hi else None
    except (TypeError, ValueError):
        return None


def polish(note: str, subject: str = "", client: str = "") -> dict:
    """Dictated note → {"narrative", "tenths"}; tenths only when the note states the time."""
    system = ("You are a legal billing assistant. Turn the attorney's dictated note into one billing narrative and "
              "extract the time ONLY if the note explicitly states it (e.g. 'point three', 'twenty minutes', "
              "'half an hour'). Convert time to tenths of an hour, rounding up (20 min = 4).\n" + _NARRATIVE_RULES +
              '\nReturn JSON: {"narrative": string, "tenths": integer or null}')
    user = f"Email subject: {redact(subject) or '(none)'}\nClient: {client or '(unassigned)'}\nDictated note: {redact(note)}"
    r = chat_json("polish", system, user, max_tokens=300)
    return {"narrative": str(r.get("narrative") or "").strip(), "tenths": _num(r.get("tenths"), 1, 240)}


def suggest_for_email(email: dict, thread_count: int, clients: list[dict]) -> dict:
    roster = "\n".join(
        f"- client {c['id']}: {c['name']}" + "".join(f"\n    - matter {m['id']}: {m['name']}" for m in c["matters"] if m["active"])
        for c in clients if c["active"])
    system = ("You help an attorney capture billable time from email. Decide whether handling this email is billable "
              "legal work, which client/matter it belongs to (only from the roster; null if unsure), how much time "
              "reading or writing it reasonably took in tenths of an hour (1 = 6 minutes; be conservative), and draft "
              "a billing narrative. Newsletters, marketing, automated notices and scheduling-only messages are usually "
              "not billable. Suggest UTBMS task (e.g. L120, L210, B110, P300) and activity (A101-A111) codes only when "
              "clearly applicable.\n" + _NARRATIVE_RULES +
              '\nReturn JSON: {"billable": bool, "reason": string, "client_id": int|null, "matter_id": int|null, '
              '"tenths": int, "narrative": string, "task_code": string|null, "activity_code": string|null, '
              '"summary": string (one sentence)}')
    body = (email.get("body_text") or email.get("snippet") or "")[: _max_chars()]
    user = (f"Client roster:\n{roster or '(none)'}\n\n"
            f"Direction: {'sent by the attorney' if email['direction'] == 'out' else 'received'}\n"
            f"From: {redact(email.get('from_name') or '')} <{redact(email.get('from_addr') or '')}>\n"
            f"To: {redact(email.get('to_addrs') or '')}\n"
            f"Sender domain: {(email.get('from_addr') or '').split('@')[-1]}\n"
            f"Folder: {email.get('folder')}\nSubject: {redact(email.get('subject') or '')}\n"
            f"Other messages in thread: {thread_count}\nWords (new text): {email.get('word_count')}\n\n"
            f"Body:\n{redact(body)}")
    r = chat_json("suggest", system, user)
    ids = {c["id"]: {m["id"] for m in c["matters"]} for c in clients}
    cid = r.get("client_id") if r.get("client_id") in ids else None
    mid = r.get("matter_id") if cid and r.get("matter_id") in ids.get(cid, set()) else None
    code = lambda v, rx: v.strip().upper() if isinstance(v, str) and re.fullmatch(rx, v.strip(), re.I) else None
    return {"billable": bool(r.get("billable", True)), "reason": str(r.get("reason") or "")[:300],
            "client_id": cid, "matter_id": mid, "tenths": _num(r.get("tenths"), 1, 30) or 1,
            "narrative": str(r.get("narrative") or "").strip(), "summary": str(r.get("summary") or "")[:300],
            "task_code": code(r.get("task_code"), r"[A-Z]\d{3}"), "activity_code": code(r.get("activity_code"), r"A\d{3}")}


def review_entries(entries: list[dict]) -> dict:
    """Pre-bill review: flag entries a client or billing auditor would push back on."""
    if not entries:
        return {"summary": "No entries to review.", "items": []}
    lines = "\n".join(f"[{e['id']}] {e['work_date']} | {e['tenths'] / 10:.1f}h | {e.get('matter_name') or 'General'} | "
                      f"{redact(e['narrative'])}" for e in entries[:150])
    system = ("You are a legal billing reviewer doing a pre-bill review. Flag only entries with real problems: "
              "vague (e.g. 'attention to file', 'review email'), block billing (several tasks lumped in one entry), "
              "likely duplicates, time that looks excessive for the task, clerical/administrative work billed at "
              "attorney rates, or missing subject matter. For each flagged entry give a short note and, where it helps, "
              "a better narrative using only facts present. Do not change hours.\n" + _NARRATIVE_RULES +
              '\nReturn JSON: {"summary": string, "items": [{"id": int, "issue": "vague"|"block_billing"|"duplicate"|'
              '"excessive"|"administrative"|"missing_detail", "note": string, "suggested_narrative": string|null}]}')
    r = chat_json("review", system, f"Entries:\n{lines}", max_tokens=1500)
    valid = {e["id"] for e in entries}
    items = [i for i in (r.get("items") or []) if isinstance(i, dict) and i.get("id") in valid]
    return {"summary": str(r.get("summary") or "")[:500], "items": items}
