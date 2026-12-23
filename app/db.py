"""SQLite storage. Money is stored in integer cents, time in integer tenths of an hour."""
import os
import sqlite3

# Installs from when the app was called PointOne keep their existing database file.
_OLD_DB, _NEW_DB = "/data/pointone.db", "/data/briefhour.db"
DB_PATH = os.environ.get("DB_PATH") or (_OLD_DB if os.path.exists(_OLD_DB) and not os.path.exists(_NEW_DB) else _NEW_DB)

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
    mailbox_id  INTEGER,
    folder      TEXT NOT NULL,
    uidvalidity INTEGER NOT NULL,
    last_uid    INTEGER NOT NULL,
    PRIMARY KEY (mailbox_id, folder)
);

CREATE TABLE IF NOT EXISTS emails (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER REFERENCES users(id) ON DELETE CASCADE,   -- mailbox owner; nobody else sees it
    message_id  TEXT NOT NULL,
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
    status      TEXT NOT NULL DEFAULT 'new',  -- new | logged | ignored
    body_purged_at TEXT,
    UNIQUE (user_id, message_id)           -- two attorneys cc'd on one email each get their own copy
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
    user_id     INTEGER REFERENCES users(id) ON DELETE CASCADE,
    raw_name    TEXT NOT NULL,
    path        TEXT NOT NULL,
    delimiter   TEXT,
    flags       TEXT,
    special     TEXT NOT NULL DEFAULT 'other',  -- inbox|sent|drafts|junk|trash|archive|system|other
    selectable  INTEGER NOT NULL DEFAULT 1,
    sync        INTEGER,                        -- NULL = automatic, 0/1 = user override
    client_id   INTEGER REFERENCES clients(id) ON DELETE SET NULL,
    matter_id   INTEGER REFERENCES matters(id) ON DELETE SET NULL,
    map_source  TEXT,                           -- pattern | manual | NULL
    last_seen   TEXT,
    UNIQUE (user_id, raw_name)
);
CREATE INDEX IF NOT EXISTS emails_folder ON emails(folder, status);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS expenses (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER REFERENCES users(id),
    client_id    INTEGER NOT NULL REFERENCES clients(id),
    matter_id    INTEGER REFERENCES matters(id),
    expense_date TEXT NOT NULL,          -- YYYY-MM-DD
    code         TEXT NOT NULL,          -- UTBMS expense code, e.g. E112 court fees
    description  TEXT NOT NULL,
    quantity     REAL NOT NULL DEFAULT 1 CHECK (quantity > 0),
    unit_cents   INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL,
    invoice_id   INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS expenses_unbilled ON expenses(client_id, invoice_id, expense_date);

CREATE TABLE IF NOT EXISTS timers (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    client_id  INTEGER REFERENCES clients(id) ON DELETE SET NULL,
    matter_id  INTEGER REFERENCES matters(id) ON DELETE SET NULL,
    note       TEXT,
    seconds    INTEGER NOT NULL DEFAULT 0,   -- time from earlier runs
    started_at INTEGER,                      -- unix time while running, else NULL
    work_date  TEXT NOT NULL
);

-- Flat fees (or instalments of one) charged to a matter, billed like time and expenses.
CREATE TABLE IF NOT EXISTS fees (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER REFERENCES users(id),      -- timekeeper shown on LEDES
    client_id    INTEGER NOT NULL REFERENCES clients(id),
    matter_id    INTEGER NOT NULL REFERENCES matters(id),
    fee_date     TEXT NOT NULL,                     -- billed once a bill's period covers this date
    description  TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    task_code    TEXT,
    invoice_id   INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Money received (or written off) against an issued invoice. Never edited or deleted: a mistake is reversed.
CREATE TABLE IF NOT EXISTS payments (
    id           INTEGER PRIMARY KEY,
    invoice_id   INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL DEFAULT 'payment',   -- payment | writeoff
    paid_date    TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    method       TEXT,
    reference    TEXT,
    note         TEXT,
    user_id      INTEGER REFERENCES users(id),
    reversed_at  TEXT,
    reverse_reason TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS payments_invoice ON payments(invoice_id);

-- A bill the client sent back (rejected) or won't pay in full (reduced). At most one open per invoice.
CREATE TABLE IF NOT EXISTS disputes (
    id           INTEGER PRIMARY KEY,
    invoice_id   INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,                     -- reduced | rejected
    status       TEXT NOT NULL DEFAULT 'open',      -- open | appealed | closed
    outcome      TEXT,                              -- settled | resubmitted | rebilled | voided | withdrawn
    notice_date  TEXT NOT NULL,
    respond_by   TEXT,
    appealed_date TEXT,
    closed_date  TEXT,
    reference    TEXT,
    reason       TEXT,                              -- for a rejected bill; reduced lines carry their own
    note         TEXT,
    user_id      INTEGER REFERENCES users(id),
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS disputes_open ON disputes(invoice_id) WHERE status!='closed';
CREATE TABLE IF NOT EXISTS dispute_items (
    id           INTEGER PRIMARY KEY,
    dispute_id   INTEGER NOT NULL REFERENCES disputes(id) ON DELETE CASCADE,
    line_type    TEXT NOT NULL,                     -- fee | flat_fee | expense | invoice (the whole bill)
    line_id      INTEGER,
    work_date    TEXT,
    description  TEXT,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    reason       TEXT NOT NULL,
    client_note  TEXT,
    response     TEXT,
    recovered_cents INTEGER                         -- set when settled
);
CREATE INDEX IF NOT EXISTS dispute_items_dispute ON dispute_items(dispute_id);

-- One read-only calendar per person, used only to find meetings with no time logged.
CREATE TABLE IF NOT EXISTS calendar_sources (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,             -- microsoft | google | ics
    secret     TEXT NOT NULL,             -- encrypted refresh token or private calendar link
    label      TEXT,
    last_run   TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS calendar_events (
    id        INTEGER PRIMARY KEY,
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,   -- nobody else sees it
    ext_id    TEXT NOT NULL,
    start_at  TEXT NOT NULL,              -- UTC ISO
    end_at    TEXT NOT NULL,
    title     TEXT,                       -- encrypted
    people    TEXT,                       -- encrypted, outside attendees only
    client_id INTEGER REFERENCES clients(id) ON DELETE SET NULL,
    matter_id INTEGER REFERENCES matters(id) ON DELETE SET NULL,
    status    TEXT NOT NULL DEFAULT 'new',  -- new | logged | ignored
    logged_entry_id INTEGER,
    UNIQUE (user_id, ext_id)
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


SCHEMA_INTEGRATION = """
-- Deletions, so API consumers syncing by updated_since also learn what disappeared.
CREATE TABLE IF NOT EXISTS deleted_records (
    id         INTEGER PRIMARY KEY,
    entity     TEXT NOT NULL,
    entity_id  INTEGER NOT NULL,
    uid        TEXT,
    deleted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS deleted_since ON deleted_records(deleted_at);

CREATE TABLE IF NOT EXISTS api_tokens (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    prefix       TEXT NOT NULL,          -- first characters, shown in the UI
    token_hash   TEXT NOT NULL UNIQUE,   -- sha256 of the token; the token itself is never stored
    scopes       TEXT NOT NULL,          -- space-separated: read write emails
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    last_used_at TEXT,
    revoked_at   TEXT
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key        TEXT NOT NULL,
    token_id   INTEGER NOT NULL,
    status     INTEGER NOT NULL,
    response   TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (key, token_id)
);

CREATE TABLE IF NOT EXISTS webhooks (
    id         INTEGER PRIMARY KEY,
    url        TEXT NOT NULL,
    secret     TEXT NOT NULL,
    events     TEXT NOT NULL DEFAULT '*',  -- space-separated event names or *
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id          INTEGER PRIMARY KEY,
    webhook_id  INTEGER NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    event_id    TEXT NOT NULL,
    event       TEXT NOT NULL,
    payload     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending | delivered | failed
    attempts    INTEGER NOT NULL DEFAULT 0,
    next_at     TEXT NOT NULL DEFAULT (datetime('now')),
    last_code   INTEGER,
    last_error  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS deliveries_due ON webhook_deliveries(status, next_at);
"""

# Entities exposed to other systems get a stable public uid, updated_at and deletion tombstones.
TRACKED = {"clients": "client", "matters": "matter", "time_entries": "time_entry", "invoices": "invoice",
           "match_rules": "rule", "users": "user", "expenses": "expense", "fees": "flat_fee", "payments": "payment", "disputes": "dispute"}
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_UUID = ("lower(hex(randomblob(4))||'-'||hex(randomblob(2))||'-4'||substr(hex(randomblob(2)),2)||'-'||"
         "substr('89ab',1+(abs(random())%4),1)||substr(hex(randomblob(2)),2)||'-'||hex(randomblob(6)))")


def _migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_INTEGRATION)
    for table, entity in TRACKED.items():
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if "uid" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN uid TEXT")
        if "updated_at" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN updated_at TEXT")
        conn.execute(f"UPDATE {table} SET uid={_UUID} WHERE uid IS NULL")
        conn.execute(f"UPDATE {table} SET updated_at={_NOW} WHERE updated_at IS NULL")
        conn.executescript(f"""
            CREATE UNIQUE INDEX IF NOT EXISTS {table}_uid ON {table}(uid);
            CREATE INDEX IF NOT EXISTS {table}_updated ON {table}(updated_at, id);
            CREATE TRIGGER IF NOT EXISTS {table}_ai AFTER INSERT ON {table} BEGIN
                UPDATE {table} SET uid = COALESCE(NEW.uid, {_UUID}), updated_at = {_NOW} WHERE id = NEW.id;
            END;
            CREATE TRIGGER IF NOT EXISTS {table}_au AFTER UPDATE ON {table}
                WHEN NEW.updated_at IS OLD.updated_at BEGIN
                UPDATE {table} SET updated_at = {_NOW} WHERE id = NEW.id;
            END;
            CREATE TRIGGER IF NOT EXISTS {table}_ad AFTER DELETE ON {table} BEGIN
                INSERT INTO deleted_records(entity, entity_id, uid) VALUES ('{entity}', OLD.id, OLD.uid);
            END;
        """)


_COLUMNS = [
    ("clients", "legal_hold", "INTEGER NOT NULL DEFAULT 0"), ("clients", "legal_hold_reason", "TEXT"),
    ("clients", "legal_hold_at", "TEXT"),
    ("matters", "legal_hold", "INTEGER NOT NULL DEFAULT 0"), ("matters", "legal_hold_reason", "TEXT"),
    ("matters", "legal_hold_at", "TEXT"),
    ("invoices", "status", "TEXT NOT NULL DEFAULT 'issued'"), ("invoices", "voided_at", "TEXT"),
    ("invoices", "void_reason", "TEXT"), ("invoices", "html_snapshot", "TEXT"), ("invoices", "ledes_snapshot", "TEXT"),
    ("invoices", "lines_snapshot", "TEXT"),
    ("emails", "body_purged_at", "TEXT"),
    ("api_tokens", "expires_at", "TEXT"),
    ("api_tokens", "user_id", "INTEGER REFERENCES users(id)"),
    ("time_entries", "user_id", "INTEGER REFERENCES users(id)"),
    ("mailboxes", "google_refresh_token", "TEXT"),
    ("clients", "billing_rules", "TEXT"),                 # JSON, see bill_rules.py
    ("time_entries", "billed_tenths", "INTEGER"),         # NULL = bill the time as worked; 0 = no charge
    ("time_entries", "billed_narrative", "TEXT"),         # NULL = bill the narrative as recorded
    ("invoices", "discount_cents", "INTEGER NOT NULL DEFAULT 0"), ("invoices", "discount_note", "TEXT"),
    ("invoices", "expenses_snapshot", "TEXT"),
    ("matters", "flat_fee", "INTEGER NOT NULL DEFAULT 0"),  # 1 = time is covered by a flat fee and isn't billed by the hour
    ("matters", "split", "TEXT"),                         # JSON [{client_id, bp}]: who pays what share, in 1/100 of a percent
    ("invoices", "due_date", "TEXT"), ("invoices", "reminded_at", "TEXT"), ("invoices", "fees_snapshot", "TEXT"),
    ("payments", "dispute_id", "INTEGER"),                # a write-off made by settling a dispute
    ("invoices", "replaces_id", "INTEGER"),               # the rejected invoice this one was rebilled from
    ("invoices", "split_of", "INTEGER"),                  # the invoice that carries the time, for the other payers' bills
    ("invoices", "share_bp", "INTEGER"),                  # this payer's share, when a bill is split
    ("emails", "logged_entry_id", "INTEGER"),             # the entry that covers this email, when several share one
]


def _table_sql(name: str) -> str:
    """The CREATE TABLE statement for `name` from SCHEMA (used to rebuild old tables)."""
    start = SCHEMA.index(f"CREATE TABLE IF NOT EXISTS {name} (")
    return SCHEMA[start:SCHEMA.index(");", start) + 2]


def _rebuild_for_accounts(conn) -> None:
    """0.1 → 0.2: emails, folders and imap_state become per user / per mailbox. SQLite can't change UNIQUE
    constraints in place, so rebuild those tables and copy rows across (ownership is assigned at bootstrap)."""
    for table, marker in (("emails", "user_id"), ("folders", "user_id"), ("imap_state", "mailbox_id")):
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        if not cols or marker in cols:
            continue
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("PRAGMA legacy_alter_table=ON")  # keep other tables' FKs pointing at the new table
        for (idx,) in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                                   (table,)).fetchall():
            conn.execute(f"DROP INDEX {idx}")
        conn.execute(f"ALTER TABLE {table} RENAME TO {table}__old")
        conn.execute(_table_sql(table))
        new_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        common = ",".join(c for c in cols if c in new_cols)
        conn.execute(f"INSERT INTO {table} ({common}) SELECT {common} FROM {table}__old")
        conn.execute(f"DROP TABLE {table}__old")
        conn.execute("PRAGMA legacy_alter_table=OFF")
        conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript("""
        CREATE INDEX IF NOT EXISTS emails_status ON emails(status, sent_at);
        CREATE INDEX IF NOT EXISTS emails_thread ON emails(thread_key);
        CREATE INDEX IF NOT EXISTS emails_folder ON emails(folder, status);
        CREATE INDEX IF NOT EXISTS emails_owner ON emails(user_id, status, sent_at);
        CREATE INDEX IF NOT EXISTS entries_user ON time_entries(user_id, work_date);
    """)


def _add_columns(conn) -> None:
    for table, col, decl in _COLUMNS:
        if col not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def init() -> None:
    d = os.path.dirname(DB_PATH)
    if d:
        os.makedirs(d, exist_ok=True)
    conn = connect()
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        from . import accounts
        conn.executescript(accounts.SCHEMA)
        conn.executescript(SCHEMA)
        conn.executescript(SCHEMA_INTEGRATION)
        _add_columns(conn)
        _rebuild_for_accounts(conn)
        _migrate(conn)
        from . import audit, crypto
        conn.executescript(audit.SCHEMA)
        conn.commit()
        crypto.migrate(conn)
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
