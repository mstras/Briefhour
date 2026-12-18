# Changelog

## 0.4.0 — 2026-12-17

Data protection, retention and compliance. See COMPLIANCE.md and SECURITY.md.

### Breaking
- `APP_PASSWORD` is now required (the app refuses to start without it; `ALLOW_NO_PASSWORD=1` for local tests only)
- Voiding an invoice keeps it on record as VOID (it used to be deleted); API `DELETE /invoices/{id}` accepts `?reason=`
- Compose mounts the encryption key as a Docker secret (`secrets/data.key`); create it before upgrading

### Security
- AES-256-GCM encryption at rest for email bodies/previews, dictation, Microsoft refresh token, webhook secrets
  (existing rows are encrypted on first start); key via `DATA_KEY_FILE` / `DATA_KEY`
- Login lockout (5 failures / 15 min), idle (30 min) and absolute (12 h) session expiry, "Sign out all devices"
- Strict CSP (no inline script), HSTS, frame/sniff/referrer protections, `Cache-Control: no-store` on all data
- Cross-site request check on writes; audio type/size limits; API tokens expire (default 1 year)
- Security checklist in Settings

### Records & compliance
- Retention schedule (daily, with preview): email bodies 90 d, unreviewed 365 d, not-billable emails 30 d,
  raw dictation 30 d, operational logs 90 d; billing records 7 years, destroyed only on typed confirmation
- Legal hold on clients and matters blocks purges, deletions and erasure
- Invoices stored exactly as issued (HTML + LEDES + lines snapshots); numbers never reused
- Client privacy tools: per-client data export package, erasure that keeps legally required billing records
- Append-only, SHA-256 hash-chained audit trail: logins, email views, exports, API access, holds, retention,
  billing changes, tokens, webhooks, backups; integrity check and CSV download
- Encrypted backups (scrypt + AES-256-GCM) with `python -m app.security restore`

## 0.3.0 — 2026-12-17

### REST API v1 (`/api/v1`, interactive docs at `/api/v1/docs`)
- Bearer tokens with scopes (`read`, `write`, `emails`); stored hashed, shown once, revocable, last-used tracking
- Clients, matters, time entries (CRUD), invoices (create, void, lines, LEDES, HTML), email metadata
- Stable UUIDs (`uid`) on every record; references accept id or uid
- Incremental sync: `updated_since` + cursor paging on every list, `/changes` feed with deletions and `next_since`
- Safe retries with `Idempotency-Key`; consistent error envelope
- Time accepted as tenths, hours or minutes; money as integer cents and decimal strings

### Exports (UI and API)
- Excel workbook (typed numbers/dates, one sheet per table), ZIP bundle (JSON + CSV + LEDES + printable invoices),
  JSON, CSV per table, combined LEDES 1998B
- Custom-column presets (built-ins: simple timesheet, accounting lines, minutes) with your own headers, date and time formats
- Spreadsheet formula-injection protection; UTF-8 BOM for Excel

### Webhooks
- Signed (HMAC-SHA256) events for time entries, invoices, clients and matters
- Persistent queue with exponential backoff for ~a day, delivery log, manual retry, test ping, pause/resume

### Internals
- All writes from UI and API go through one service layer so webhooks and validation behave identically
- `updated_at` and deletion tombstones maintained by database triggers

## 0.2.0 — 2026-12-17

### Outlook / Microsoft 365
- Microsoft 365 and Outlook.com sign-in via OAuth2 (device code, SASL XOAUTH2); refresh token stored locally and rotated
- Full folder support: modified UTF-7 names (accents, `&`, non-Latin), any delimiter, literals, `\Noselect`
- Special folders by flag or name (Sent Items, Deleted Items, Junk Email, localized names); Calendar, Contacts, Outbox,
  Conversation History, Sync Issues are never synced
- Outlook reply markers ("From: … Sent: …") stripped from previews
- Folders opened with EXAMINE; messages fetched with BODY.PEEK (mailbox is never changed)

### Folders as client/matter placeholders
- `FOLDER_PATTERN` (e.g. `Clients/{client}/{matter}`; several patterns with `;`), sub-folders inherit, Inbox-nested works
- Clients/matters auto-created from folder names (`FOLDER_AUTO_CREATE`)
- Folder mapping beats sender rules; moving an email into a client folder re-tags it without duplicates
- Manual mapping and per-folder sync toggle (⚙)
- `IMAP_FOLDERS=auto` syncs Inbox, Sent and client/matter folders

### UI
- Folder tree on the left with to-bill counts and client tags; folder picker on phones
- Settings tab: mail connection, Microsoft sign-in, folder mapping, AI status

### AI (optional, off by default)
- Providers: Ollama/vLLM (internal), OpenAI API, Azure OpenAI, Anthropic API, OpenAI-compatible gateways
- Hard gate: nothing is sent until `AI_POLICY_ACK=no-training-confirmed`; full data policy in README and the app
- Redaction of emails/phones/account numbers (default on for non-local providers), per-call text limit, audit log without content
- ✨ Suggest (billable?, client/matter, tenths, narrative, UTBMS codes) · narrative polish with spoken time ("point three")
  · ✨ Pre-bill review (vague, block billing, duplicates, excessive, administrative)
- Spoken time is also understood without AI


## 0.1.0 — 2026-12-17

First release.

- Read-only IMAP sync of Inbox and Sent (polling) with dedupe by Message-ID
- Clients, matters and per-matter rate overrides; address and @domain rules tag mail automatically
- One-tap time entry in tenths, with a suggested time from message length
- Dictation with local Whisper (CPU) and optional Ollama to polish billing narratives
- Manual entries, edit/delete, CSV export
- Invoices: printable HTML (save as PDF), LEDES 1998B export, void returns time to unbilled
- Password-protected web UI that works on phones
