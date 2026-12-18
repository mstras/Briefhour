# PointOne

Time capture for attorneys, starting from the inbox. It reads email over IMAP without changing the mailbox, tags each message with a client and matter, and lets the attorney log time in tenths. Narratives can be dictated. Unbilled time becomes a printable invoice or a LEDES 1998B file.

![Inbox: an email tagged to a client and matter, with time and a dictated narrative ready to save](docs/screenshots/inbox.png)

<table>
<tr>
<td width="50%"><img src="docs/screenshots/time.png" alt="Unbilled time entries with totals"><br><sub><b>Time</b> — unbilled entries, edit, manual entries, CSV export</sub></td>
<td width="50%"><img src="docs/screenshots/clients.png" alt="Clients with matters, rates and email rules"><br><sub><b>Clients</b> — matters, rate overrides and email-matching rules</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/invoice.png" alt="Printable invoice grouped by matter"><br><sub><b>Invoice</b> — grouped by matter; print to PDF or export LEDES</sub></td>
<td width="50%">
<img src="docs/screenshots/phone-inbox.png" width="48%" alt="Phone inbox">
<img src="docs/screenshots/phone-log.png" width="48%" alt="Phone time entry"><br><sub><b>Phone</b> — log time and dictate on the go</sub>
</td>
</tr>
</table>

<sub>Screenshots use fictional sample data.</sub>

## Workflow

1. **Inbox → To bill** lists new inbound and sent mail, already tagged by client when a rule matches.
2. Pick a time chip. Writing a long email suggests more time than reading a short one. Then tap **● Dictate**, talk, and tap **■ Stop**.
3. Whisper transcribes on the server. If Ollama is set up, it rewrites the note as a billing line ("Review and respond to correspondence from B. Jones re: lease amendment.").
4. **Save** (⌘/Ctrl+Enter) records the entry and moves to the next email. **Not billable** dismisses the email.
5. **Invoices** turns unbilled time for a client (one matter or all) into an invoice. Use View/PDF to print it or LEDES to e-bill.

Unassigned email: choose the client, set *Always: @acme.com*, and press **Assign**. That saves a rule and tags all other untagged mail from that domain.

## Deploy

```bash
cp .env.example .env    # fill in IMAP + firm details; openssl rand -hex 32 for SECRET_KEY
docker compose up -d --build   # data is kept in ./data next to the compose file
# optional narrative polishing with a local LLM:
#   set OLLAMA_URL=http://pointone-ollama:11434 in .env, then
docker compose --profile llm up -d
docker exec pointone-ollama ollama pull llama3.2:3b
```

Open `http://<server>:8787`. **Dictation needs HTTPS**, because browsers only allow the mic on secure origins, so put it behind a reverse proxy with TLS (Caddy, Traefik, nginx, a tunnel) or open it on localhost. For a quick LAN test over plain http, set `COOKIE_SECURE=0`.

On the first dictation the Whisper model (`base.en`, ~150 MB) downloads to `/data/models`. That first call takes a minute; after that, a 15-second note transcribes in a few seconds on CPU.

### Mail provider notes
- **Gmail / Google Workspace:** turn on 2FA, create an App Password, and use `IMAP_FOLDERS=INBOX,[Gmail]/Sent Mail`.
- **Microsoft 365:** basic-auth IMAP is disabled tenant-wide, so this needs OAuth2 (XOAUTH2). That is the next feature to add; see below.
- **Others (Fastmail, IONOS, cPanel hosts):** use the regular IMAP password or an app password.

## Data model

| table | what |
|---|---|
| `clients` | name, code (LEDES CLIENT_ID), default rate |
| `matters` | per client: name, firm number, client's matter id, rate override |
| `match_rules` | `jane@acme.com` or `@acme.com` → client (+ optional matter) |
| `emails` | IMAP copy: headers, text body, direction in/out, thread key, client/matter, status new/logged/ignored |
| `time_entries` | client, matter, optional email, date, **tenths** (int), **rate_cents** frozen at entry time, narrative, raw dictation, UTBMS codes, invoice |
| `invoices` | number `YYYY-NNNN`, client, optional matter, period, total. Voiding returns its entries to unbilled. |

The rate in effect is the matter rate, else the client rate, else `DEFAULT_RATE`. It is stored on each entry, so a later rate change doesn't alter time already logged. Entries on an invoice are locked until that invoice is voided.

## Privacy

Everything runs on your own server: SQLite, Whisper, Ollama. No email text or audio goes to a third party. Audio is deleted right after transcription, and only the text is kept. The UI requires `APP_PASSWORD`. Back up `/data/pointone.db`, because it holds the billing records.

## Next steps
- OAuth2 / XOAUTH2 for Microsoft 365 and Google
- IMAP IDLE for instant arrival (currently polls every 2 min)
- Multiple timekeepers (attorney + paralegal) with per-person rates
- Push entries to Clio / QuickBooks instead of invoicing here
- Thread-level logging (one entry covering a whole back-and-forth)

## Prebuilt images

Pushing a `v*` tag (or publishing a release) runs `.github/workflows/docker.yml`, which publishes `ghcr.io/<owner>/pointone` for amd64 and arm64. To use it instead of building locally, set `POINTONE_IMAGE=ghcr.io/<owner>/pointone:latest` and run `docker compose pull && docker compose up -d`.
