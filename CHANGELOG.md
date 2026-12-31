# Changelog

## Unreleased

A calmer interface. Nothing about how time, bills or data work has changed, and there is no database update.

### Changed
- The menu moved from the top to a sidebar, with your mail folders under it while the inbox is open
- Each screen has one filled button. Less-used row actions (LEDES, Dispute, Void; Legal hold, Client data export, Erase;
  password and two-factor resets) moved into a “…” menu at the end of the row
- Bigger key figures on Reports, Owed, draft bills and client cards. Reports show a small bar for each month
- Logging time shows a clock face that fills in tenths of an hour, and Save stays in view on long emails
- Settings has a list of its sections on wide screens
- One icon set instead of emoji, clearer status colors in light and dark, and time and expense lists that stack on phones
- Fonts and icons are served by Briefhour itself, so no outside font service is contacted

## 0.5.5 — 2026-12-23

Rejected and reduced bills, and reports for partners.

### Upgrading from 0.5.0
Make an encrypted backup, then pull and restart. The database is updated on first start. No settings change.

### Added
- **Disputes:** record what a client cut, line by line, with the reason and reply deadline. Prepare the appeal, then settle:
  what they agree to pay stays owed and the rest is written off
- **Rejected bills:** mark one as sent again, or **Fix and rebill** to void it and correct the same work on a new draft,
  keeping write-downs and wording. The new invoice shows which one it replaces
- **Reports:** hours, bills, money received and write-offs by month; what became of the time by person, client or matter,
  with CSV download; why clients cut bills; what flat fees work out to per hour
- API: disputes, the time report and new webhook events; a `disputes` export table; `disputed` on invoices

### Behavior to know about
- Reminders leave out disputed amounts, and statements mark them "under review"
- A payment can't cover an amount in dispute until the dispute is settled. The API answers 409 in that case
- Administrators, attorneys and billing staff can see reports covering everyone. Paralegals can't

## 0.5.0 — 2026-12-23

Getting paid: payments, overdue bills, flat fees and shared bills. Missed time now covers meetings.

### Upgrading from 0.4.0
Make an encrypted backup, then pull and restart. The database is updated on first start.
- **Every invoice you've already issued starts as unpaid.** On the Invoices tab, tick the ones already paid and press
  **Mark paid in full**. No reminders are ever sent automatically.
- Calendars are optional. For Microsoft or Google sign-in, an administrator first adds the calendar permission (see the
  README). A private calendar link needs no setup.

### Fixed
- **Settings → Export: the client picker was empty in 0.4.0**, so an export couldn't be limited to one client. If you made
  an export in 0.4.0 meant for a single client, check what it contains before sharing it. "Client data export" on the
  Clients tab was not affected

### Added
- **Payments:** full, partial and several at once; write-offs; reversals that stay on record
- **Owed:** each client's balance by days late, printable statements, and reminder wording to send from your own email
- **Payment link and due date** on invoices, set under Firm & branding
- **Flat fees:** single or in instalments, with time on the matter kept but not billed hourly
- **Shared bills:** split a matter between payers by percentage, with a numbered invoice for each
- **Meetings in Missed time** from Microsoft, Google or a private calendar link
- **Read guidelines:** suggest a client's billing rules from their guidelines document, for you to check (needs AI)
- API: payments, flat fees, receivables; balances on invoices; new webhook events and export tables

### Behavior to know about
- An invoice with payments can't be voided until they're reversed
- A bill for all of a client's matters leaves out matters shared between payers, and says so. Bill those separately
- Exports have new `flat_fees` and `payments` tables, and invoice lines can include `flat_fee` and `split_adjustment` rows

## 0.4.0 — 2026-12-23

PointOne is now **Briefhour**, with a new logo, and gains missed time, timers, expenses, draft bills and client billing rules.

### Upgrading from 0.3.x
1. Make an encrypted backup (Settings → Encrypted backup).
2. **Stop the old container before switching to the new compose file:** run `docker compose down` first. The service and
   container are renamed, and the old one would otherwise keep port 8787.
3. Update the files, then `docker compose up -d`. Your `.env`, `data/` folder and `secrets/data.key` stay where they are.

Using your own compose file? Changing the image tag is enough; you don't have to rename anything.

What keeps working: `data/pointone.db` (used as is), the `POINTONE_IMAGE` setting, existing API tokens, older backups, and
webhook receivers that check `X-PointOne-*` headers. Images are published under both `briefhour` and `pointone` for now.
The database is updated on first start; to go back to 0.3.x, restore the backup from step 1.

### Behavior that changed
- **Create draft** replaces creating an invoice in one step. Nothing is numbered or final until you press **Issue bill**
- Bills now include unbilled expenses
- API: `POST /invoices` still issues in one step. It now includes expenses, and needs an `override` reason if the client's
  rules stop the bill. Exports, `/changes` and invoice totals can include expense and discount lines
- Saved export files name their format `briefhour-export`

### Added
- **Missed time:** your sent email with no time logged, grouped by conversation and day, with client and estimate filled in
- **Timers:** start from the header on any device; several at once with one running
- **Expenses:** UTBMS expense codes, quantity × price, on invoices, LEDES, exports, API and webhooks
- **Draft bills:** write down hours, no-charge lines, reword narratives, hold lines back, discounts, preview, discard.
  The time as recorded is never changed
- **Client billing rules:** limits, rate cap, block billing, vague wording, required codes, banned words, excluded
  expenses. Warn, or stop the bill until someone gives a reason. Runs without AI

### Changed
- New name, logo and default colors. A firm's own branding is untouched

## 0.3.6 — 2026-12-23

Security release. **Update as soon as possible**; every earlier version is affected.

### Security
- Sign-in could be bypassed with a forged request (CVE-2026-48710 in Starlette, combined with how the sign-in check read
  the address). The check now uses the address the server actually routes, and the web framework is updated to a
  patched version. If an earlier version was reachable by people you don't trust, review the audit trail and proxy logs.

### Fixed
- Two people invoicing the same client at the same moment can no longer bill the same time twice

## 0.3.5 — 2026-12-19

Mail setup and firm branding managed in the app.

### Upgrading from 0.3.0
Pull and restart. Existing `.env` values keep working and show as "from .env" in Settings; values saved in the app
take priority.

### Mail setup in the app
- New administrator card **Settings → Mail setup**: Microsoft 365 sign-in (application ID, tenant), Google sign-in
  (client ID, client secret, public address, with the redirect URI to copy) and firm mail rules (firm domains, other
  firm addresses, folder pattern, auto-create clients from folder names, check-for-mail interval)
- Changes take effect immediately — no `.env` edits or restarts
- Values saved in the app override `.env`; `.env` still works as a fallback, and each field shows where its value comes from
- The Google client secret is stored encrypted and never sent back to the browser
- Values are validated (all or nothing); every change is audited by setting name, never value
- A new folder pattern is re-applied at once to known folders and to email not yet billed; manual mappings are kept
- Before changing a sign-in app that people are already connected with, the card says how many will need to sign in again
- **Offer Microsoft or Google sign-in, or both:** an on/off switch for each. A turned-off method disappears from
  everyone's sign-in choices and can't be started; mailboxes already using it pause with a reason and resume
  (sign-in kept) when it's turned back on

### Firm branding
- New administrator card **Settings → Firm & branding**: logo, firm name and accent color replace the PointOne mark
  at the top left, on the sign-in page and in the browser tab ("Firm · PointOne")
- Logo: PNG, JPEG or WebP under 512 KB, checked by content; SVG refused (can carry script); served with nosniff
- Accent color must keep white button text readable (WCAG 3:1); dark mode gets a lighter shade automatically
- Invoice details move into the same card: address, phone, billing email, payment terms, LEDES law firm ID;
  invoices print the logo. Issued invoices keep the branding they were issued with
- `.env` values still work as a fallback; every change is audited

## 0.3.0 — 2026-12-19

### Gmail and Google Workspace
- **Sign in with Google** for each person's mailbox (OAuth2 authorization code with PKCE, IMAP over SASL XOAUTH2).
  Google no longer accepts regular passwords from mail apps; this replaces app passwords for Workspace firms.
- The sign-in is accepted only for the same signed-in PointOne user who started it, only for the mailbox address on
  their account, and only if Gmail access was granted; anything else is refused and revoked at Google
- Refresh token stored encrypted; disconnecting or changing the mailbox address revokes access at Google
- New settings: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` / `GOOGLE_CLIENT_SECRET_FILE`, `PUBLIC_URL`;
  security checklist flags Google sign-in without a fixed HTTPS `PUBLIC_URL`
- Choosing Google or Microsoft fills in the IMAP server; mailbox settings are saved before either sign-in starts
- Setup guide in the README, including personal @gmail.com accounts (App Password)

## 0.2.1 — 2026-12-18

### Fixed
- Phones: the signed-in user's name in the header no longer pushes tabs off-screen. It now shows as an initials
  badge (tap it for My account), and the tabs scroll sideways if they still don't fit.

### Docs
- README screenshots retaken from 0.2.0: timekeepers on time entries and invoices, sign-in, a paralegal's view,
  the security checklist, the AI data policy and folder mapping.

## 0.2.0 — 2026-12-18

Firm-ready release: individual accounts, Outlook and Microsoft 365 support, client folders, data export and integrations,
optional privacy-first AI, and the security, retention and compliance controls a law office needs.
See COMPLIANCE.md and SECURITY.md.

### Upgrading from 0.1.0
Automatic on first start, but read these first:
- **Sign-in now takes an email address.** The existing `APP_PASSWORD` becomes the first administrator's password, using
  `ADMIN_EMAIL` (or `IMAP_USER`) as the email. Their mailbox settings, email and time carry over. After that,
  `APP_PASSWORD` is only used to create the first administrator — remove it from `.env`.
- **Create the encryption key before upgrading.** Compose mounts it as a Docker secret (`secrets/data.key`).
  Existing email bodies are encrypted on first start.
- **The container runs as uid 1000.** `chown -R 1000:1000 data secrets`.
- **Mailbox settings move** from `.env` to each user's Settings → My account (existing values are imported once).
- **Voiding an invoice keeps it** on record as VOID instead of deleting it.

### Individual accounts
- Roles: Administrator, Attorney, Paralegal/staff, Billing — route-level authorization, deny by default
- Private per-user mailboxes (IMAP or Microsoft 365 per person); nobody, admins included, reads another user's email;
  a message sent to two colleagues is stored once for each
- scrypt password hashing, password policy, temporary passwords that must be changed, per-account lockout
- TOTP two-factor (QR enrollment, replay protection, 10 single-use recovery codes); "require for everyone" switch
- My account: password, two-factor, sign out other devices, mailbox setup with connection test
- Users admin: add, role, timekeeper id/class/rate, reset password or two-factor, unlock, sign out, deactivate;
  last administrator protected
- Time recorded per timekeeper; rates matter → client → timekeeper → default; "Everyone" filter for roles that see all time
- Invoices show per-line timekeeper initials and a timekeeper summary; LEDES carries each line's timekeeper

### Outlook / Microsoft 365 / Exchange
- Microsoft 365 and Outlook.com sign-in via OAuth2 (device code, SASL XOAUTH2); refresh token encrypted and rotated
- Full folder support: modified UTF-7 names (accents, `&`, non-Latin), any delimiter, literals, `\Noselect`
- Special folders by flag or name (Sent Items, Deleted Items, Junk Email, localized names); Calendar, Contacts, Outbox,
  Conversation History, Sync Issues are never synced
- Outlook reply markers ("From: … Sent: …") stripped from previews
- Folders opened read-only (EXAMINE); messages fetched with BODY.PEEK — the mailbox is never changed

### Folders as client/matter placeholders
- `FOLDER_PATTERN` (e.g. `Clients/{client}/{matter}`; several patterns with `;`); sub-folders inherit; Inbox-nested works
- Clients and matters auto-created from folder names (`FOLDER_AUTO_CREATE`)
- Folder mapping beats sender rules; moving an email into a client folder re-tags it without duplicates
- Manual mapping and per-folder sync toggle (⚙); `auto` syncs Inbox, Sent and client/matter folders
- Folder tree on the left with to-bill counts and client tags; folder picker on phones

### Exports, REST API and webhooks
- Exports (UI and API): Excel workbook, ZIP bundle (JSON + CSV + LEDES + printable invoices), JSON, CSV per table,
  combined LEDES 1998B, custom-column presets; spreadsheet formula-injection protection; UTF-8 BOM for Excel
- REST API v1 at `/api/v1` with interactive docs: clients, matters, timekeepers, time entries (CRUD), invoices
  (create, void, lines, LEDES, HTML), email metadata from the token owner's mailbox
- Scoped bearer tokens (`read`, `write`, `emails`), stored hashed, shown once, expiring, revocable
- Stable UUIDs on every record; `updated_since` + cursor paging; `/changes` feed with deletions; `Idempotency-Key`
- Time accepted as tenths, hours or minutes; money as integer cents and decimal strings
- Signed (HMAC-SHA256) webhooks for time entries, invoices, clients and matters, with retries, delivery log and test ping

### AI (optional, off by default)
- Providers: Ollama/vLLM (internal), OpenAI API, Azure OpenAI, Anthropic API, OpenAI-compatible gateways
- Hard gate: nothing is sent until `AI_POLICY_ACK=no-training-confirmed`; full data policy in README and the app
- Redaction of emails, phones and account numbers; per-call text limit; usage log without content
- ✨ Suggest (billable?, client/matter, tenths, narrative, UTBMS codes) · narrative polish with spoken time ("point three")
  · ✨ Pre-bill review (vague, block billing, duplicates, excessive, administrative)
- Spoken time is also understood without AI

### Security
- AES-256-GCM encryption at rest for email bodies and previews, dictation, two-factor secrets, mailbox passwords,
  Microsoft refresh tokens and webhook secrets; key via `DATA_KEY_FILE` / `DATA_KEY`
- Idle (30 min) and absolute (12 h) session expiry; sessions end on password, role or status changes; sign out everywhere
- Strict CSP (no inline script), HSTS, frame/sniff/referrer protections, `Cache-Control: no-store` on all data
- Cross-site request check on writes; audio type and size limits; address-level login throttling
- Security checklist in Settings

### Records and compliance
- Retention schedule (daily, with preview): email bodies 90 days, unreviewed 365, not-billable emails 30,
  raw dictation 30, operational logs 90; billing records 7 years, destroyed only on typed confirmation
- Legal hold on clients and matters blocks purges, deletions and erasure
- Invoices stored exactly as issued (HTML, LEDES and line snapshots); numbers never reused
- Client privacy tools: per-client data export package, erasure that keeps legally required billing records
- Append-only, SHA-256 hash-chained audit trail naming the person or token behind every action, including refused
  access; integrity check and CSV download
- Encrypted backups (scrypt + AES-256-GCM) with `python -m app.security restore`

### Engineering
- One service layer for UI and API writes, so validation, webhooks and auditing behave identically
- Automated test suites (workflow, Outlook folders, AI guardrails, API, security, accounts, upgrade from 0.1.0) run in CI

## 0.1.0 — 2026-12-17

First release.

- Read-only IMAP sync of Inbox and Sent (polling) with dedupe by Message-ID
- Clients, matters and per-matter rate overrides; address and @domain rules tag mail automatically
- One-tap time entry in tenths, with a suggested time from message length
- Dictation with local Whisper (CPU) and optional Ollama to polish billing narratives
- Manual entries, edit/delete, CSV export
- Invoices: printable HTML (save as PDF), LEDES 1998B export, void returns time to unbilled
- Password-protected web UI that works on phones
