"""Field-level encryption at rest (AES-256-GCM).

Encrypted: email bodies and previews, raw dictation, the Microsoft refresh token, webhook signing secrets.
Not encrypted (needed for search, sorting and billing): subjects, addresses, dates, narratives, amounts.
Also use full-disk / volume encryption on the host — this protects the database file and its backups
if they are copied off the server without the key.

Key, in order of preference:
  DATA_KEY_FILE   path to a file holding the key (Docker/Swarm secret, mounted read-only)   ← recommended
  DATA_KEY        base64 32-byte key in the environment
  (neither)       a key is generated at /data/keys/data.key (0600) and a warning is shown in Settings,
                  because a key stored next to the data protects copies of the database but not the server.
Generate a key:  python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
"""
import base64
import logging
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger("crypto")
PREFIX = "enc:v1:"
_key: bytes | None = None
key_source = "unset"


def _load() -> bytes:
    global _key, key_source
    if _key:
        return _key
    raw = None
    if os.environ.get("DATA_KEY_FILE"):
        raw = open(os.environ["DATA_KEY_FILE"]).read().strip()
        key_source = "file"
    elif os.environ.get("DATA_KEY"):
        raw = os.environ["DATA_KEY"].strip()
        key_source = "env"
    else:
        from .db import DB_PATH
        path = os.path.join(os.path.dirname(DB_PATH) or ".", "keys", "data.key")
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(base64.b64encode(os.urandom(32)).decode())
            log.warning("Generated a data encryption key at %s — move it to DATA_KEY_FILE for full protection", path)
        raw = open(path).read().strip()
        key_source = "generated"
    try:
        k = base64.b64decode(raw)
    except Exception:
        raise RuntimeError("DATA_KEY must be base64")
    if len(k) != 32:
        raise RuntimeError("DATA_KEY must decode to exactly 32 bytes")
    _key = k
    return k


# Part of every encrypted value ever stored. The app was called PointOne then; changing this would make them unreadable.
_AAD = b"pointone"


def key_bytes() -> bytes:
    return _load()


def enc(text: str | None) -> str | None:
    if text is None or text == "" or text.startswith(PREFIX):
        return text
    nonce = os.urandom(12)
    ct = AESGCM(_load()).encrypt(nonce, text.encode(), _AAD)
    return PREFIX + base64.b64encode(nonce + ct).decode()


def dec(value: str | None) -> str | None:
    if not value or not isinstance(value, str) or not value.startswith(PREFIX):
        return value
    try:
        raw = base64.b64decode(value[len(PREFIX):])
        return AESGCM(_load()).decrypt(raw[:12], raw[12:], _AAD).decode()
    except Exception:
        log.error("decryption failed (wrong DATA_KEY?)")
        return "[unreadable: encrypted with a different key]"


def dec_row(row: dict | None, *fields: str) -> dict | None:
    if row:
        for f in fields:
            if f in row:
                row[f] = dec(row[f])
    return row


ENCRYPTED_COLUMNS = [("emails", "body_text"), ("emails", "snippet"), ("time_entries", "dictation_raw"),
                     ("webhooks", "secret")]
ENCRYPTED_SETTINGS = ["ms_refresh_token"]


def migrate(conn) -> int:
    """Encrypt any plaintext left from earlier versions. Idempotent."""
    n = 0
    for table, col in ENCRYPTED_COLUMNS:
        rows = conn.execute(f"SELECT id, {col} FROM {table} WHERE {col} IS NOT NULL AND {col} != '' "
                            f"AND {col} NOT LIKE '{PREFIX}%'").fetchall()
        for r in rows:
            conn.execute(f"UPDATE {table} SET {col}=? WHERE id=?", (enc(r[1]), r[0]))
        n += len(rows)
    for key in ENCRYPTED_SETTINGS:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row and row[0] and not row[0].startswith(PREFIX):
            conn.execute("UPDATE settings SET value=? WHERE key=?", (enc(row[0]), key))
            n += 1
    return n
