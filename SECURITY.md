# Security

## Reporting a vulnerability
Please report privately through GitHub's **Security → Report a vulnerability** on this repository; don't open a public issue. Include steps to reproduce. You'll get an acknowledgement within a few days.

## Deployment hardening checklist
The **Settings → Security & compliance** panel checks most of these automatically.

- [ ] Serve only over **HTTPS** through a reverse proxy (Caddy, Traefik, nginx, a tunnel), and keep `COOKIE_SECURE=1`. Port 8787 shouldn't be reachable from the internet directly.
- [ ] Set a long `APP_PASSWORD` (12+ characters, ideally a passphrase) and a random `SECRET_KEY` (`openssl rand -hex 32`).
- [ ] Provide the encryption key with `DATA_KEY_FILE` (a Docker secret), not from inside the data folder.
- [ ] Encrypt the host disk or volume.
- [ ] Schedule **encrypted backups**, keep one off-site, and test a restore.
- [ ] Add your proxy's SSO, MFA or VPN in front of PointOne if several people use it.
- [ ] Use mail app passwords or Microsoft 365 OAuth, never a primary account password.
- [ ] Give API tokens the smallest scope that works and an expiry date, and revoke unused ones.
- [ ] Keep the image current (`docker compose pull` / rebuild) for security fixes.
- [ ] If AI is on, use only internal models or paid no-training APIs (see README).

## What's built in
- AES-256-GCM encryption of email content, dictation and secrets at rest; read-only IMAP over TLS; no attachments stored; audio deleted after transcription
- Login lockout, idle and absolute session expiry, sign out all devices, SameSite cookies plus a cross-site request check
- Strict Content-Security-Policy (no inline scripts), HSTS, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `Cache-Control: no-store` on all data
- Append-only, hash-chained audit trail with an integrity check
- Spreadsheet formula-injection protection in exports; size and type limits on uploads; parameterized SQL throughout; output escaped in the UI and invoices
- API tokens stored only as SHA-256 hashes; webhook payloads signed with HMAC-SHA256; webhook secrets encrypted
