# Security

## Reporting a vulnerability
Please report privately through GitHub's **Security → Report a vulnerability** on this repository; don't open a public issue. Include steps to reproduce. You'll get an acknowledgement within a few days.

## Deployment hardening checklist
The **Settings → Security & compliance** panel checks most of these automatically.

- [ ] Serve only over **HTTPS** through a reverse proxy (Caddy, Traefik, nginx, a tunnel), and keep `COOKIE_SECURE=1`. Port 8787 shouldn't be reachable from the internet directly.
- [ ] Set a random `SECRET_KEY` (`openssl rand -hex 32`). Use `ADMIN_EMAIL` and `APP_PASSWORD` only for the first start, then remove `APP_PASSWORD`.
- [ ] Turn on two-factor for every administrator, then **Require two-factor for everyone** (Settings → Users).
- [ ] Give people the least-privileged role that works, and deactivate leavers the same day.
- [ ] Provide the encryption key with `DATA_KEY_FILE` (a Docker secret), not from inside the data folder.
- [ ] Encrypt the host disk or volume.
- [ ] Schedule **encrypted backups**, keep one off-site, and test a restore.
- [ ] Optionally add your proxy's SSO or VPN in front of Briefhour as a second layer.
- [ ] Use Microsoft 365 or Google sign-in (OAuth), or a mail app password — never a primary account password.
- [ ] With Google sign-in, set Briefhour's public HTTPS address (Settings → Mail setup) and keep the OAuth client's audience Internal.
- [ ] Give API tokens the smallest scope that works and an expiry date, and revoke unused ones.
- [ ] Keep the image current (`docker compose pull` / rebuild) for security fixes.
- [ ] If AI is on, use only internal models or paid no-training APIs (see README).

## What's built in
- AES-256-GCM encryption of email content, dictation and secrets at rest; read-only IMAP over TLS; no attachments stored; audio deleted after transcription
- Individual accounts with least-privilege roles (deny by default), private per-user mailboxes, scrypt password hashing, password policy, TOTP two-factor with replay protection and recovery codes, per-account and per-address lockout
- Idle and absolute session expiry, sessions ended on password, role or status changes, sign out everywhere, SameSite cookies plus a cross-site request check
- Strict Content-Security-Policy (no inline scripts), HSTS, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `Cache-Control: no-store` on all data
- Append-only, hash-chained audit trail with an integrity check
- Calendar links are fetched over HTTPS only, never from private or local addresses (unless you allow it), and the checked address is the one connected to
- Spreadsheet formula-injection protection in exports; size and type limits on uploads; parameterized SQL throughout; output escaped in the UI and invoices
- API tokens stored only as SHA-256 hashes; webhook payloads signed with HMAC-SHA256; webhook secrets encrypted
