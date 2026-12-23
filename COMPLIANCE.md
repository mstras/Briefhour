# Briefhour — data protection, retention and professional-responsibility notes

> **Not legal advice.** This explains how Briefhour is built to support a lawyer's duties. The lawyer remains responsible for compliance in their own jurisdiction. Rules differ by state and country, so check your rules of professional conduct, your bar's ethics opinions, and the privacy and breach laws that apply to you and your clients. Rule texts and opinions were checked in December 2026.

## 1. Duties this software is designed around

| Duty | Source | How Briefhour supports it |
|---|---|---|
| **Reasonable efforts to prevent unauthorized access or disclosure** | ABA Model Rule 1.6(c) and Comment [18]: a risk-based standard that weighs how sensitive the information is, how likely disclosure is, and the cost and difficulty of safeguards | Self-hosted. Email bodies, dictation and secrets are encrypted at rest. Login lockout, idle sign-out, sign out everywhere, HTTPS-only cookies, strict browser security policy, no caching of privileged pages, read-only mailbox access, no attachments stored |
| **Technology competence** | Model Rule 1.1, Comment [8] | A security checklist in Settings shows what is configured and what is missing |
| **Securing client communications** | ABA Formal Opinion 477R (2017) | Mail is fetched only over TLS (IMAPS 993) and Microsoft 365 and Google use OAuth2. Nothing is sent anywhere unless you set up AI, webhooks or API tokens |
| **Monitoring for and responding to breaches** | ABA Formal Opinion 483 (2018) | Tamper-evident audit trail of logins, data views, exports, API access and changes; integrity check; CSV export for investigators. See §5 |
| **Supervising lawyers, staff, vendors and AI** | Model Rules 5.1/5.3; ABA Formal Opinion 512 (2024) | Role-based access, private mailboxes and a per-person audit trail. AI is off by default and allowed only with internal models or paid APIs that don't train on your data; text is redacted before sending, and every AI call is logged |
| **Keeping copies of bills and billing records** | ABA Model Rules for Client Trust Account Records (5 years); stricter states such as NY 22 NYCRR 1200 Rule 1.15(d), CO 1.15D, NJ (7 years) | Invoices are stored exactly as issued. Voiding marks an invoice VOID but never deletes it, and numbers are never reused. Write-downs on a draft never overwrite the hours or narrative originally recorded. Billing records are kept 7 years by default and destroyed only after someone types a confirmation |
| **Preservation when litigation is anticipated** | Litigation-hold duty (case law and court rules) | Legal hold on a client or matter blocks every purge, deletion and erasure until it is released, and both placing and releasing it are logged |
| **Privacy requests (erasure)** | GDPR Art. 17, whose 17(3)(b) and (e) exceptions cover legal obligations and legal claims; US state privacy laws with similar exceptions | "Erase…" on a client removes email content, dictation and sender rules, keeps the billing records the law requires, shows the date they can go, and logs the action |
| **Data minimization** | GDPR Art. 5(1)(c); general privacy best practice | Retention schedule: email bodies purged after 90 days, raw dictation after 30, emails marked not billable after 30; audio deleted right after transcription; first sync limited to 14 days back |

**Client trust funds are out of scope.** Briefhour records payments against issued invoices only. It has no trust ledger or reconciliation, so it doesn't meet Rule 1.15 trust-accounting requirements.

## 2. Retention schedule (defaults)

| Record | Default | Setting | Why |
|---|---|---|---|
| Time entries, expenses, flat fees, payments, disputes, invoices (issued copies) | **7 years** from the work or issue date | `RETAIN_BILLING_YEARS` | Strictest common US rule; the ABA model is 5. **Never destroyed automatically:** they are listed in Settings and destroyed only when you type the cutoff date |
| Email body text (logged / not billable) | 90 days | `RETAIN_EMAIL_BODY_DAYS` | The time entry and email metadata are the billing record; the full body stays in your mail system |
| Email body text (never reviewed) | 365 days | `RETAIN_UNREVIEWED_EMAIL_BODY_DAYS` | |
| Emails marked "Not billable" | 30 days | `RETAIN_IGNORED_EMAIL_DAYS` | Not needed at all |
| Raw dictation transcripts | 30 days | `RETAIN_DICTATION_DAYS` | The polished narrative is kept on the entry |
| Calendar copies (client meetings only) | 100 days | — | Encrypted; needed only to find unlogged time |
| Client guidelines documents | **not stored** | — | Read in memory to suggest billing rules |
| Audio recordings | **not stored** | — | Deleted as soon as they are transcribed |
| Webhook delivery log, API idempotency keys | 90 days | `RETAIN_OPERATIONAL_LOG_DAYS` | |
| AI usage log (no content) | 365 days | `RETAIN_AI_LOG_DAYS` | |
| API deletion tombstones | 365 days | `RETAIN_SYNC_TOMBSTONE_DAYS` | |
| Audit trail | kept | — | Append-only; needed for breach investigation |

Set any value to `0` to keep that record forever. Retention runs daily (Settings → Records retention shows a preview, and you can apply it now). **Legal holds override everything.**

Your client file, meaning the substance of the matter, lives in your document and email systems, not in Briefhour. Follow your jurisdiction's file-retention rules there.

## 3. Encryption and keys

- **In the app:** AES-256-GCM, applied field by field to email bodies and previews, raw dictation, the Microsoft and Google refresh tokens and webhook signing secrets. Subjects, addresses, dates and narratives stay unencrypted so search and billing work, which is why **full-disk or volume encryption on the host** is also recommended.
- **The key:** use `DATA_KEY_FILE` (a Docker secret or a file outside the data folder). Without one, Briefhour generates a key in `data/keys/` and the checklist warns, because a key stored beside the database protects copies of the database but not the server itself.
- **In transit:** IMAP over TLS only. Serve the web UI only over HTTPS (`COOKIE_SECURE=1` is the default and turns on HSTS).
- **Backups:** Settings → Encrypted backup produces a passphrase-sealed file (scrypt + AES-256-GCM) containing a consistent database snapshot and its key. Keep one off-site and test a restore: `python -m app.security restore <file> <dir>`.
- **Losing the key or passphrase means losing the encrypted fields.** Store them in your password manager.

## 4. Access control

- **Individual accounts** with least-privilege roles: administrator, attorney, paralegal/staff and billing. Anything not explicitly allowed is denied, and refused attempts are logged.
- **Mailboxes are private to their owner;** administrators can't read other people's email. Lawyers and staff see only the information their role needs, in line with Rules 5.1 and 5.3 on supervising lawyers and nonlawyer assistants.
- **Passwords:** stored as scrypt hashes and at least 12 characters. New and reset accounts get a temporary password that must be changed. Accounts lock for 15 minutes after 5 failures, and the address is throttled as well.
- **Two-factor:** TOTP from an authenticator app, with replay protection and single-use recovery codes. An administrator can require it for everyone, and the security checklist flags administrators without it.
- **Sessions:** end after 30 idle minutes (`SESSION_IDLE_MINUTES`) and 12 hours in total (`SESSION_MAX_HOURS`). Changing a password, changing a role or deactivating someone signs out their other sessions. Users can sign themselves out everywhere, and administrators can sign out one person or everyone.
- **Leavers:** deactivate the account. Sign-in stops immediately, and their time, invoices and audit history stay on record.
- **API tokens:** created by administrators, owned by the creator, scoped (read, write, emails), stored only as a hash, expiring after 1 year by default, and revocable. The `emails` scope reads only the owner's own mailbox.
- **Attribution:** the audit trail records the person or token behind every action.

## 5. If you suspect a breach (Formal Opinion 483 checklist)

1. **Contain:** Settings → *Sign out all devices*; deactivate or reset any affected accounts (Settings → Users); revoke every API token; pause webhooks; change `SECRET_KEY`; disconnect Microsoft and Google accounts (disconnecting Google also revokes Briefhour's access at Google). If the server itself may be compromised, take it offline.
2. **Preserve evidence:** Settings → Audit trail → *Download audit log*, run the integrity check, and keep copies of the server and proxy logs. Don't wipe anything until counsel or a forensic expert says so.
3. **Assess:** use the audit trail (logins and their IPs, `email.viewed`, `export.downloaded`, `api.request`, `backup.downloaded`) to work out what was accessed, when and by whom.
4. **Notify:** Opinion 483 requires notifying current clients whose material confidential information was, or likely was, compromised. Some states extend that to former clients. State data-breach statutes and client contracts may impose their own deadlines and content requirements. Consider your cyber-insurance carrier and law enforcement.
5. **Recover and improve:** rotate `DATA_KEY` (restore from backup into a fresh instance with a new key), patch, and record what changed.

## 6. AI

See the README's AI section. In short: off by default; only internal models or paid APIs whose contract says they don't train on your data; your confirmation (`AI_POLICY_ACK`) is required; personal identifiers are redacted; text sent per call is capped; every call is logged without its content; and the attorney reviews all output. Consider telling clients about AI use in your engagement letter (see ABA Formal Opinion 512).

## 7. What Briefhour does not do

- **No trust accounting:** Briefhour doesn't track client funds or IOLTA. Keep trust records in your accounting system as Rule 1.15 requires.
- **Not the client file:** Briefhour doesn't store documents or attachments and isn't your client file.
- **Not a mail archive:** your email system's own retention and legal-hold settings still apply to the mailbox itself.
