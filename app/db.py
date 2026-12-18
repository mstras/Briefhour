"""SQLite storage. Money is stored in integer cents, time in integer tenths of an hour."""
import os
import sqlite3

DB_PATH = os.environ.get("DB_PATH", "/data/pointone.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    code          TEXT,                 -- short code / LEDES CLIENT_ID
    rate_cents    INTEGER,              -- default hourly rate for this client
    billing_email TEXT,
    address       TEXT,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS matters (
    id            INTEGER PRIMARY KEY,
    client_id     INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    number        TEXT,                 -- firm matter number / LEDES LAW_FIRM_MATTER_ID
    client_matter_id TEXT,              -- client's own matter id (LEDES CLIENT_MATTER_ID)
    rate_cents    INTEGER,              -- overrides client rate
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- pattern is a full address (jane@acme.com) or a domain (@acme.com)
CREATE TABLE IF NOT EXISTS match_rules (
    id        INTEGER PRIMARY KEY,
    pattern   TEXT NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    matter_id INTEGER REFERENCES matters(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS imap_state (
    folder      TEXT PRIMARY KEY,
    uidvalidity INTEGER NOT NULL,
    last_uid    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS emails (
    id          INTEGER PRIMARY KEY,
    message_id  TEXT NOT NULL UNIQUE,
    folder      TEXT NOT NULL,
    uid         INTEGER,
    direction   TEXT NOT NULL,          -- in | out
    thread_key  TEXT,
    from_addr   TEXT,
    from_name   TEXT,
    to_addrs    TEXT,
    cc_addrs    TEXT,
    subject     TEXT,
    sent_at     TEXT,                   -- ISO timestamp
    snippet     TEXT,
    body_text   TEXT,
    word_count  INTEGER NOT NULL DEFAULT 0,
    client_id   INTEGER REFERENCES clients(id) ON DELETE SET NULL,
    matter_id   INTEGER REFERENCES matters(id) ON DELETE SET NULL,
    status      TEXT NOT NULL DEFAULT 'new'   -- new | logged | ignored
);
CREATE INDEX IF NOT EXISTS emails_status ON emails(status, sent_at);
CREATE INDEX IF NOT EXISTS emails_thread ON emails(thread_key);

CREATE TABLE IF NOT EXISTS invoices (
    id           INTEGER PRIMARY KEY,
    number       TEXT NOT NULL UNIQUE,
    client_id    INTEGER NOT NULL REFERENCES clients(id),
    matter_id    INTEGER REFERENCES matters(id),
    issued_date  TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end   TEXT NOT NULL,
    total_cents  INTEGER NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS time_entries (
    id            INTEGER PRIMARY KEY,
    email_id      INTEGER REFERENCES emails(id) ON DELETE SET NULL,
    client_id     INTEGER NOT NULL REFERENCES clients(id),
    matter_id     INTEGER REFERENCES matters(id),
    work_date     TEXT NOT NULL,        -- YYYY-MM-DD
    tenths        INTEGER NOT NULL CHECK (tenths > 0),
    rate_cents    INTEGER NOT NULL,
    narrative     TEXT NOT NULL,
    dictation_raw TEXT,
    task_code     TEXT,                 -- UTBMS task code, e.g. L120
    activity_code TEXT,                 -- UTBMS activity code, e.g. A106
    invoice_id    INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS entries_unbilled ON time_entries(client_id, invoice_id, work_date);

-- One row per IMAP folder. raw_name is the server's (modified UTF-7) name used for SELECT;
-- path is the decoded name with the server's delimiter normalised to "/".
CREATE TABLE IF NOT EXISTS folders (
    id          INTEGER PRIMARY KEY,
    raw_name    TEXT NOT NULL UNIQUE,
    path        TEXT NOT NULL,
    delimiter   TEXT,
    flags       TEXT,
    special     TEXT NOT NULL DEFAULT 'other',  -- inbox|sent|drafts|junk|trash|archive|system|other
    selectable  INTEGER NOT NULL DEFAULT 1,
    sync        INTEGER,                        -- NULL = automatic, 0/1 = user override
    client_id   INTEGER REFERENCES clients(id) ON DELETE SET NULL,
    matter_id   INTEGER REFERENCES matters(id) ON DELETE SET NULL,
    map_source  TEXT,                           -- pattern | manual | NULL
    last_seen   TEXT
);
CREATE INDEX IF NOT EXISTS emails_folder ON emails(folder, status);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- What was sent to an AI provider (never the content itself).
CREATE TABLE IF NOT EXISTS ai_log (
    id         INTEGER PRIMARY KEY,
    at         TEXT NOT NULL DEFAULT (datetime('now')),
    feature    TEXT NOT NULL,
    provider   TEXT NOT NULL,
    model      TEXT,
    chars_sent INTEGER NOT NULL DEFAULT 0,
    ok         INTEGER NOT NULL,
    error      TEXT
);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init() -> None:
    d = os.path.dirname(DB_PATH)
    if d:
        os.makedirs(d, exist_ok=True)
    conn = connect()
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def query(sql: str, args=(), one: bool = False):
    conn = connect()
    try:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        return (rows[0] if rows else None) if one else rows
    finally:
        conn.close()


def execute(sql: str, args=()) -> int:
    conn = connect()
    try:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def get_setting(key: str, default=None):
    row = query("SELECT value FROM settings WHERE key=?", (key,), one=True)
    return row["value"] if row else default


def set_setting(key: str, value) -> None:
    if value is None:
        execute("DELETE FROM settings WHERE key=?", (key,))
    else:
        execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))


def amount_cents(tenths: int, rate_cents: int) -> int:
    return round(tenths * rate_cents / 10)
