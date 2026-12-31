<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.svg">
  <img src="docs/logo.svg" alt="Briefhour" height="72">
</picture>

# Briefhour

<sub>Formerly PointOne. Existing installs keep working: see the [upgrade notes](CHANGELOG.md).</sub>

Time capture for attorneys, starting from the inbox. It reads email over IMAP without changing the mailbox, tags each message with a client and matter (by folder or sender), and lets the attorney log time in tenths. Narratives can be dictated. It finds sent email and client meetings nobody logged, runs timers, and tracks expenses and flat fees. Unbilled work becomes a draft bill to review, then a printable invoice or a LEDES 1998B file, and payments show who still owes what, and everything can flow to other systems through exports, a REST API and webhooks. Optional AI drafts entries and reviews bills, but only with models that never train on your data.

![Inbox: folders on the left, an email filed under a client folder, with time and a narrative ready to save](docs/screenshots/inbox.png)

<table>
<tr>
<td width="50%"><img src="docs/screenshots/time.png" alt="Everyone's unbilled time by timekeeper, with an AI pre-bill review"><br><sub><b>Time</b> — every timekeeper's unbilled entries, optional AI pre-bill review, exports</sub></td>
<td width="50%"><img src="docs/screenshots/settings.png" alt="Settings: security checklist, users, mailbox, folders, AI, integrations"><br><sub><b>Settings</b> — security checklist, users, mailbox, folder mapping, AI, integrations</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/missed.png" alt="Missed time: sent email with no time logged, grouped by conversation and day"><br><sub><b>Missed time</b> — sent email with nothing logged, ready to log or dismiss</sub></td>
<td width="50%"><img src="docs/screenshots/draft-bill.png" alt="Draft bill with write-downs, expenses, a discount and billing-rule warnings"><br><sub><b>Draft bill</b> — adjust hours, wording and discounts before anything is final</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/owed.png" alt="What each client owes, by days past due"><br><sub><b>Owed</b> — balances by days late, statements and reminders</sub></td>
<td width="50%"><img src="docs/screenshots/invoices.png" alt="Invoices with balances and overdue status"><br><sub><b>Invoices</b> — balances, part payments and overdue bills at a glance</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/reports.png" alt="Reports: hours, value, written down, billed, client cuts and collected"><br><sub><b>Reports</b> — what became of the time, by person, client or matter</sub></td>
<td width="50%"><img src="docs/screenshots/disputes.png" alt="Bills clients rejected or reduced, with reply deadlines"><br><sub><b>Disputes</b> — bills a client sent back or cut, with deadlines</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/invoice.png" alt="Printable invoice grouped by matter with timekeepers"><br><sub><b>Invoice</b> — grouped by matter, with timekeepers; print to PDF or export LEDES</sub></td>
<td width="50%">
<img src="docs/screenshots/phone-inbox.png" width="48%" alt="Phone inbox">
<img src="docs/screenshots/phone-log.png" width="48%" alt="Phone time entry"><br><sub><b>Phone</b> — log time and dictate on the go</sub>
</td>
</tr>
</table>

<sub>Screenshots use fictional sample data.</sub>

## Why Briefhour

**The problem.** Much of a lawyer's billable work happens in email: reading, replying, reviewing attachments. Too often it goes unrecorded, or gets reconstructed at the end of the day or month, and minutes slip away on every message.

**The answer.** Briefhour reads the attorney's mailbox, works out the client and matter for each email, and lets them log the time in one tap, with a dictated narrative if they like. Unbilled time becomes an invoice or a LEDES file. Time is captured while the work is fresh, not rebuilt later.

- **Capture more of the time you work.** Log time against the email itself, in tenths, with the client and matter filled in. Outlook folders like `Clients/Acme/Lease` do the tagging.
- **Find what slipped through.** The missed-time list shows email you sent outside the firm and client meetings with no time against them, already grouped and estimated.
- **Send bills clients accept.** Each client's billing rules are checked while time is being logged and again before the bill goes out.
- **Get paid.** Record payments, see who's late, and prepare a reminder or statement in a click. When a client cuts a bill, track it, appeal it and settle it.
- **See where the money goes.** Reports follow time from worked to billed to collected.
- **Bill faster.** Unbilled time and expenses turn into a printable invoice or a LEDES 1998B file for e-billing clients, with each line showing who did the work at their rate.
- **Fits how lawyers already work.** Outlook and Microsoft 365, Gmail and Google Workspace, any IMAP mailbox, and phones. Dictation is transcribed on your own server.
- **Built for a firm.** Separate accounts for attorneys, paralegals and billing staff. Each mailbox is private, even from administrators. Two-factor sign-in.
- **AI without the privacy trade-off.** Optional and off by default. It suggests time and narratives and reviews bills before they go out. It only runs on internal models or paid APIs with zero-training terms, and personal identifiers are removed first.
- **Designed around confidentiality duties.** Read-only mailbox access, encryption at rest, a retention schedule, legal holds, invoices kept exactly as issued, a tamper-evident audit trail and encrypted backups.
- **No lock-in.** Export to Excel, CSV, JSON or LEDES, or connect practice-management and accounting systems through the REST API and webhooks.
- **You own it.** Runs on your own server in Docker, with no per-seat subscription and no third party holding client email.

**In short:** Briefhour turns email work into billed time with one tap, without sending clients' confidential messages to someone else's cloud.

<sub>Briefhour's controls support a firm's professional obligations; they don't replace the firm's own review under the rules of its jurisdiction.</sub>

## Individual accounts

Each person at the firm signs in with their own email and password, sees only their own mailbox, and records time under their own timekeeper ID and rate.

<img src="docs/screenshots/users.png" alt="Users: roles, timekeepers, rates, two-factor status">

| Role | Own mailbox & time | Everyone's time | Clients | Invoices & exports | Legal holds | Users, security, audit, integrations |
|---|---|---|---|---|---|---|
| **Administrator** | ✓ | view + edit | manage | ✓ | ✓ | ✓ |
| **Attorney** | ✓ | view | manage | ✓ | ✓ | |
| **Paralegal / staff** | ✓ | | view | | | |
| **Billing** | (no mailbox) | view + edit | manage | ✓ | | |

- **Mailboxes are private.** Nobody, administrators included, can open another user's email. If two people are copied on the same message, each gets their own copy. Each user connects their own mailbox (IMAP or Microsoft 365) under **Settings → My account**.
- **Timekeepers.** Each entry records who did the work. Rates come from the matter, then the client, then the timekeeper's standard rate, then `DEFAULT_RATE`. Invoices show initials on each line plus a **timekeeper summary**, and the LEDES file carries each line's timekeeper ID, name and class (PT, AS, OC, PL, LA).
- **Sign-in security:**
  - Passwords are stored as scrypt hashes and must be at least 12 characters, not common, and not contain the user's email name.
  - Each account locks after 5 failed attempts.
  - Two-factor uses an authenticator app (TOTP with a QR code). Codes can't be replayed, and each user gets 10 single-use recovery codes.
  - An administrator can **require two-factor for everyone**. Anyone without it is then sent straight to setup.
- **Administration:** add users (each gets a temporary password they must change at first sign-in), change roles, set timekeeper IDs and rates, reset passwords or two-factor, unlock accounts, sign a user out everywhere, or deactivate them (their time and invoices are kept). The last active administrator can't be removed.
- **Accountability:** the audit trail records the person behind every action (`user:bob@firm.com`), including access attempts that were refused.
- **Upgrading from 0.1.0:** the existing password becomes the first administrator's (email from `ADMIN_EMAIL`, or `IMAP_USER`). Their mailbox settings, email, time and API tokens carry over.

<table><tr>
<td width="50%"><img src="docs/screenshots/login.png" alt="Sign-in with email and password"><br><sub><b>Sign-in</b> — each person's own email and password, then two-factor</sub></td>
<td width="50%"><img src="docs/screenshots/mfa-setup.png" alt="Setting up two-factor"><br><sub><b>My account</b> — two-factor setup, password, sign-out</sub></td>
</tr><tr>
<td width="50%"><img src="docs/screenshots/paralegal-inbox.png" alt="A paralegal's view: only their own mailbox, no Invoices tab"><br><sub><b>Paralegal view</b> — only their own mailbox; no invoices or firm-wide time</sub></td>
<td width="50%"><img src="docs/screenshots/compliance.png" alt="Security checklist"><br><sub><b>Security checklist</b> — two-factor, encryption, retention, audit and backups at a glance</sub></td>
</tr></table>

## Workflow

1. **Folders** on the left mirror the mailbox. Client and matter folders show a green dot and their counts of emails still to bill.
2. **Inbox → To bill** lists new inbound and sent mail, already tagged by folder or by sender rule.
3. Pick a time chip, or say it while dictating ("…point three"). Tap **● Dictate**, talk, then **■ Stop**. Whisper transcribes on your server.
4. **Save** (⌘/Ctrl+Enter) records the entry and moves to the next email. **Not billable** dismisses the email.
5. **Timer** in the header covers calls and other work with no email behind it.
6. **Time → Missed time** shows what you sent but never logged.
7. **Invoices** gathers a client's unbilled time and expenses (one matter or all) into a draft. Adjust it, issue it, then use View/PDF to print it or LEDES to e-bill.
8. **Payment** records money received. **Invoices → Owed** shows who still owes what.

## Missed time

**Time → Missed time** lists the email you sent to people outside the firm that has no time logged and isn't marked not billable. Client meetings from your calendar appear too, once you connect it. Messages in the same conversation on the same day become one line, with the client, matter, an estimate and a narrative filled in. Correct it and press **Log time**, or press **Not billable**. The tab shows how many are waiting from the last 7 days.

- Estimates come from the length of what you wrote. They're a starting point, so check them before logging.
- Only you see your list. No AI is involved.
- It covers email and calendar meetings. Phone calls appear only if they're on your calendar.

### Connecting a calendar
Each person connects their own under **Settings → My calendar**. Access is read-only, and only they see the result.

| Way to connect | What it needs |
|---|---|
| **Microsoft 365 / Outlook.com** | An administrator adds the delegated permission **Calendars.Read** (Microsoft Graph) to the app registration used for mail |
| **Google Calendar** | An administrator enables the **Google Calendar API** in the same Google Cloud project and adds the scope `calendar.events.readonly` |
| **Private calendar link** | Nothing to set up. Paste the ICS link from Outlook ("Publish calendar"), Google ("Secret address in iCal format") or another calendar |

Briefhour keeps only finished meetings from the last 90 days that include someone outside the firm or name a client or matter. Private, declined, cancelled, free and all-day items are never stored, and titles and names are encrypted. Calendar links must be `https://` and can't point to a private network; set `CALENDAR_ALLOW_PRIVATE=1` if your calendar server is on your own network.

## Timers

**Timer** in the header starts the clock straight away; choose the client when you're done. You can keep several timers, but only one runs at a time, and starting another pauses it. Timers are kept on the server, so closing the browser or switching to your phone doesn't lose them. Time rounds up to the next tenth, and you can correct it before it's logged.

<img src="docs/screenshots/timers.png" width="45%" alt="Two timers, one running">

## Expenses

**Time → Expenses** records filing fees, mileage, couriers and other costs against a client or matter, using the standard UTBMS expense codes (E101–E124). Quantity × price covers items such as miles or copies. Unbilled expenses are picked up by the next bill and appear as expense lines in the LEDES file.

<img src="docs/screenshots/expenses.png" width="80%" alt="Unbilled expenses">

## Draft bills

**Create draft** collects unbilled time and expenses but doesn't issue anything. On the draft you can:

- bill fewer hours than were worked, or mark a line **No charge** (it still shows on the invoice)
- reword a narrative for the client
- **hold back** a line for a later bill
- add a discount, and preview the invoice

These changes apply only to the bill. The hours and narrative originally recorded are kept, and the audit trail records the change. A bill can't show more hours than were worked. The invoice number is assigned when you press **Issue bill**; after that the bill is fixed and can only be voided. Discarding a draft returns everything to unbilled.

## Payments and what's owed

Press **Payment** next to an invoice to record money received: all of it or part, with the date, method and check number. You can also tick several invoices and mark them paid together, which is the quick way to catch up on bills from before 0.5.0.

- **Owed** lists each client's balance by how late it is (1–30, 31–60, 61–90 and over 90 days).
- **Statement** is a printable summary of a client's open invoices.
- **Reminder** writes a polite note about overdue bills. Check it, then copy it or open it in your own email. Briefhour never emails clients itself.
- **Write-off** closes a balance you won't collect, with a reason.
- **Payment link:** add your payment processor's page under **Settings → Firm & branding** and it's printed on invoices and reminders. It can include `{number}` and `{amount}`. Briefhour doesn't process cards or see payment details. Payments aren't detected automatically: record them, or have your processor post them through the API.

Payments are never edited or deleted. If a check bounces, **Reverse** keeps the entry on record but stops counting it. An invoice with payments can't be voided until they're reversed.

> **Trust money isn't covered.** Briefhour won't record more than a bill's balance, because money paid in advance usually belongs in a client trust account. Keep using your trust accounting system for retainers.

<img src="docs/screenshots/payment.png" width="50%" alt="Recording a payment">

## Bills a client rejects or reduces

Open the **…** menu next to an invoice and choose **Dispute** when a client won't pay all of it.

- **They cut part of it:** tick the lines, enter how much came off each and why (rate, vague description, too much time and so on), and add the date you must reply by. Type your answer to each cut and **Prepare appeal** writes the message for you to send from your own email. When the client decides, enter what they agreed to pay after all and press **Settle**: that stays owed, and the rest is written off with the reason.
- **They sent the whole bill back:** mark it as sent again unchanged, or use **Fix and rebill**. That voids the bill and puts the same work on a new draft, keeping your write-downs and wording. The new invoice shows which one it replaces.

Disputed amounts are left out of payment reminders and marked "under review" on statements. The issued invoice itself never changes. Reversing the write-off reopens the dispute. On a split bill, each payer can dispute only their own share, and rebilling redoes every payer's invoice.

<img src="docs/screenshots/dispute.png" width="50%" alt="Answering and settling a reduced line">

## Reports

**Reports** covers any period you choose, and the time table downloads as CSV by person, client or matter.

| Part | What it answers |
|---|---|
| Totals and month by month | What happened in the period: hours worked, bills issued, money received, amounts written off |
| What became of the time | For time *worked* in the period: its value, how much isn't billed yet, was written down, was billed, was cut by the client, and was collected |
| Why clients cut bills | Cuts by reason, and how much you got back |
| Flat-fee matters | What each fee works out to per hour, against the same hours at normal rates |

**Kept** is billed time as a share of its value (often called billing realization). **Paid** is money received as a share of what was billed (collection realization). Part payments are shared across a bill's lines in proportion, so per-person figures are an allocation, not a record of who the client paid for. Utilization isn't reported, because Briefhour doesn't track non-billable hours.

Administrators, attorneys and billing staff can see reports for everyone. Paralegals can't.

## Flat fees and shared bills

Open **Clients → billing** next to a matter.

- **Flat fees:** add the fee, or one line per instalment with the date to bill it. Tick **Time on this matter is covered by a flat fee** and hours logged there are kept but never billed. Leave it off to bill a flat fee and hourly time together. Flat fees go out as single-unit fee lines in the LEDES file.
- **Several payers:** split a matter's bills by percentage between two or more clients, such as an insurer and its insured. You review one draft; issuing it creates a separately numbered invoice for each payer, showing the same work and their share. Shares add up to the cent. Every payer's billing rules are checked. Voiding one voids the set.

Each payer sees the full narratives, so check that sharing them is right for the matter. Payers' names aren't shown to each other.

<img src="docs/screenshots/matter-billing.png" width="50%" alt="A flat-fee matter split between two payers">

## Client billing rules

Many corporate clients set outside counsel guidelines and reject lines that break them. Under **Clients → set billing rules**, record what a client requires:

- the most hours in one entry, or in one day per person
- the highest rate, the oldest work accepted, the fewest words
- no block billing, no vague narratives, task or activity codes required
- words and expense types that aren't accepted

Problems show while you log time, in the Time list and on the draft. For each client you choose whether they only **warn** or also **stop the bill** until someone gives a reason, which goes in the audit trail. These are fixed checks that run on your server, without AI. Block-billing and vague-wording checks look for typical patterns, so they can miss some lines and flag good ones.

<img src="docs/screenshots/billing-rules.png" width="50%" alt="Billing rules for one client">

**Filling them in from a document.** If AI is on, open **Fill in from the client's guidelines** and choose a PDF, Word file or text. The model suggests rules and shows the sentence each came from. Anything it can't point to in the document is flagged. Nothing is saved until you press **Save rules**, and the document isn't stored. Scanned PDFs need their text pasted in. Requirements Briefhour can't check are kept as notes.

<img src="docs/screenshots/guidelines.png" width="50%" alt="Rules suggested from a guidelines document, each with its source sentence">

## Folders as client and matter placeholders

Name folders after clients and matters, and Briefhour tags everything filed there:

```
Clients/                         FOLDER_PATTERN=Clients/{client}/{matter}
  Acme Logistics/                → client "Acme Logistics"
    Warehouse lease/             → client "Acme Logistics", matter "Warehouse lease"
      Correspondence/            → same (sub-folders inherit)
  Müller GmbH/                   → client "Müller GmbH"
```

- **Several layouts:** separate patterns with `;`, for example `Clients/{client}/{matter}; Matters/{client} - {matter}`. Placeholders can sit inside one folder name (`{client} - {matter}`). The matter part is optional.
- **Outlook habits:** folders nested under the Inbox (`Inbox/Clients/…`) match too.
- **Unknown names:** clients and matters that don't exist yet are created automatically (`FOLDER_AUTO_CREATE=1`). Existing ones match by name or code, ignoring case.
- **Precedence:** a folder beats an address rule, because filing is a deliberate choice. When the attorney moves an email from the Inbox into a client folder in Outlook, Briefhour follows it and re-tags it (unless it's already billed). It never creates a duplicate.
- **Other folders:** any folder can be mapped by hand (⚙ next to it), including ones that don't follow the pattern.

<img src="docs/screenshots/folder-dialog.png" width="70%" alt="Mapping a folder to a client by hand">

### What gets synced
`IMAP_FOLDERS=auto` (the default) syncs the Inbox, Sent, and every client or matter folder. Junk, Deleted Items, Drafts, Archive, Outbox, Calendar, Contacts, Conversation History and Sync Issues are skipped. The ⚙ dialog turns syncing on or off for any folder.

## Outlook / Microsoft 365 / Exchange

Briefhour is tested against the folder conventions of Exchange, Microsoft 365, Outlook.com, Gmail and Dovecot:

- **Folder names with special characters**, such as `Müller GmbH`, `Okafor & Co`, quotes or non-Latin scripts (the IMAP "modified UTF-7" encoding).
- **Any hierarchy delimiter** (`/` or `.`), names sent as quoted strings or literals, and folders that exist only to hold others (`\Noselect`).
- **Special folders recognized by their flags first**, with a fallback to their names: `Sent Items`, `Deleted Items`, `Junk Email`, and localized versions like `Gesendete Elemente`.
- **Outlook's quoted-reply markers** ("From: … Sent: …" and the underscore line) are stripped from previews and time suggestions.
- **Read-only access throughout:** folders are opened read-only and messages fetched without being marked read.

**Signing in to Microsoft 365 / Outlook.com** requires OAuth2, because Microsoft has turned off password sign-in for IMAP:

1. In Microsoft Entra ID, go to **App registrations → New registration**. Under **Authentication**, set **Allow public client flows** to *Yes*.
2. Under **API permissions**, add the delegated permission **IMAP.AccessAsUser.All** (Office 365 Exchange Online), plus `offline_access`, then grant consent.
   To let people connect their calendars too, also add **Calendars.Read** (Microsoft Graph, delegated).
3. In Briefhour, go to **Settings → Mail setup → Microsoft 365 / Outlook.com** and enter the application (client) ID. For Outlook.com accounts, set the tenant to `consumers`.
4. Each person goes to **Settings → My account**, chooses **Microsoft 365 / Outlook.com** as the sign-in, then **Connect Microsoft account**, opens the link, enters the code and signs in. Briefhour keeps the refresh token encrypted and renews it automatically.

On-premises Exchange with IMAP enabled works with an ordinary password.

## Mail setup (administrators)

Firm-wide mail settings live in **Settings → Mail setup**, so nothing has to be edited on the server or restarted when the firm adds Microsoft or Google sign-in, a new domain, or a different folder pattern. Each person still connects their own mailbox under **My account**.

- **Microsoft 365 / Outlook.com:** an on/off switch, the application (client) ID and tenant.
- **Google / Gmail:** an on/off switch, client ID, client secret (stored encrypted, never shown again) and Briefhour's public address, with the redirect URI to copy into Google.
- **Firm mail rules:** firm email domains, other firm addresses, the folder pattern, whether folder names create clients, and how often to check for mail. A new folder pattern is applied straight away to every known folder and to email not yet billed; folders mapped by hand are left alone.

**Offering only one provider.** Turn off Microsoft or Google sign-in and it disappears from everyone's sign-in choices and can't be started. Mailboxes already using it pause with a message asking the person to switch; their sign-in is kept, so turning it back on resumes them. IMAP password / app password is always available.

Values saved here take priority over `.env`, and `.env` still works as a fallback (each field shows *from .env* or *default*), so existing installs need no changes. Every change is recorded in the audit trail by setting name, never by value.

<img src="docs/screenshots/mail-setup.png" width="70%" alt="Mail setup: Microsoft, Google and firm mail rules">

## Firm branding

Make Briefhour look like the firm's own tool. In **Settings → Firm & branding**, an administrator sets:

- **Logo:** PNG, JPEG or WebP under 512 KB, shown at the top left and on the sign-in page. SVG isn't accepted because it can carry script. The logo is visible before sign-in, so it shouldn't contain anything confidential.
- **Firm name:** shown next to the logo, in the browser tab ("Smith & Partners LLP · Briefhour") and on invoices. Without a logo, the firm's initials appear in the mark.
- **Accent color:** used for buttons, links and highlights. Colors too light for white button text are refused.
- **Invoice details:** address, phone, billing email, payment terms and the LEDES law firm ID.

Invoices print the logo and details. An invoice that has already been issued keeps the branding it was issued with. Every change is recorded in the audit trail.

<table><tr>
<td width="50%"><img src="docs/screenshots/branded-login.png" alt="Sign-in page with a firm's logo and color"><br><sub><b>Sign-in</b> — the firm's logo, name and color</sub></td>
<td width="50%"><img src="docs/screenshots/branding.png" alt="Firm and branding settings"><br><sub><b>Settings → Firm &amp; branding</b></sub></td>
</tr></table>

## Gmail / Google Workspace

Gmail labels work as folders, so a `Clients/Acme/Lease` label tags mail exactly like an Outlook folder. A message with several labels is stored once, and Sent Mail is synced while All Mail, Spam, Trash, Drafts, Important and Starred are skipped.

**Sign in with Google (recommended).** Google no longer accepts regular passwords from mail apps, so each person signs in with their Google account instead. Set up once per firm:

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project and enable the **Gmail API**.
2. Under **Google Auth Platform**, set the audience to **Internal** (Google Workspace). Under **Data access**, add the scope `https://mail.google.com/`. For calendars, also enable the **Google Calendar API** and add `https://www.googleapis.com/auth/calendar.events.readonly`.
3. Under **Clients**, create an OAuth client of type **Web application**, with the authorized redirect URI `https://<your Briefhour address>/api/oauth/google/callback`.
4. In Briefhour, go to **Settings → Mail setup → Google / Gmail** and enter the client ID, client secret and Briefhour's public `https://` address. The card shows the exact redirect URI to paste into Google.
5. Each person goes to **Settings → My account**, chooses **Google / Gmail** as the sign-in, and presses **Sign in with Google**.

<img src="docs/screenshots/mailbox-google.png" width="70%" alt="My mailbox set to Google / Gmail with a Sign in with Google button">

What to expect:
- **The permission sounds broader than it is.** Google's consent screen asks to "read, compose, send and permanently delete" email, because `https://mail.google.com/` is the only Google scope that allows IMAP. Briefhour still opens folders read-only and never changes, sends or deletes mail.
- **Sign-in is tied to the Briefhour user.** Google sends the browser back to Briefhour, and the result is accepted only for the same signed-in person who started it, only for the mailbox address on their account, and only if the mail permission was granted. Anything else is refused and revoked at Google.
- **Tokens:** the refresh token is stored encrypted (AES-256-GCM). Disconnecting, or changing the mailbox address, also revokes Briefhour's access at Google (unless your calendar is still connected through Google, because Google revokes both together).
- **Workspace admins** who restrict third-party apps need to mark the client ID as trusted under **Security → Access and data control → API controls**, and IMAP must be on for users.

**Personal @gmail.com accounts** can't use an Internal app. For those, an [App Password](https://myaccount.google.com/apppasswords) is simpler: turn on 2-Step Verification, create an App Password, and choose **IMAP password / app password** as the sign-in with server `imap.gmail.com`. (An External app works too, but Google limits unverified Gmail apps to test users whose sign-ins expire after 7 days, and verification requires a security assessment.)

## AI (optional, off by default)

> ### ⚠️ Data policy — read before enabling
> Client email and billing records are **privileged and confidential**. Briefhour will only talk to an AI model that you configure, only when someone presses an AI button, and only after you set `AI_POLICY_ACK=no-training-confirmed`.
>
> **Use only:**
> - **Internal models** running on hardware you control (Ollama, vLLM, LM Studio, llama.cpp), or
> - **Paid commercial APIs** whose contract states that your prompts and outputs are **not used to train or improve models**, preferably with zero data retention.
>
> **Never use** free tiers, trial or personal keys, consumer chat apps, browser extensions, or any public or "learning" service that may store, review or train on what you send. Free and paid tiers from the *same vendor* often have different terms.
>
> Before enabling a provider: read its **current** data-use terms, sign its data processing addendum (DPA) or business terms where offered, request zero data retention if available, and confirm it meets your professional-responsibility duties (confidentiality, competence, client consent where required — e.g. ABA Formal Opinion 512 and your state bar's guidance). Treat AI output as a draft: the attorney reviews every entry before it is saved or billed.

<img src="docs/screenshots/ai-policy.png" width="70%" alt="The AI data policy shown in the app">

### Examples of providers that fit the policy

The terms below were checked in December 2026. They change, so verify them yourself before relying on them.

| Kind | Examples | What their terms say |
|---|---|---|
| **Internal (best)** | Ollama, vLLM, LM Studio with open-weight models (Llama, Qwen, Mistral, Gemma) | Data never leaves your server. |
| Paid API | **OpenAI API** (`AI_PROVIDER=openai`) | API data isn't used to train or improve models unless you opt in. Abuse-monitoring logs are kept up to 30 days by default; Zero Data Retention needs OpenAI's approval. Briefhour sends `store: false`. |
| Paid API | **Anthropic API** (`anthropic`) | The commercial terms forbid training on customer content from paid services. |
| Paid cloud | **Azure OpenAI / Azure AI Foundry** (`azure_openai`) | Prompts and completions aren't used to train models and aren't available to OpenAI. Prompts may be kept up to 30 days for abuse monitoring unless you get an exemption. |
| Paid cloud | **Amazon Bedrock** (through an OpenAI-compatible gateway, `openai_compatible`) | Bedrock doesn't store or log prompts, train on them, or share them with model providers. Some newer models have their own data-sharing terms, so check each model. |
| Paid cloud | **Google Gemini API, paid tier** | Paid usage isn't used to improve Google products; prompts are logged briefly for abuse detection. **The free tier and AI Studio are used for training, so never use them.** |

**Do not use:** ChatGPT, Claude.ai, Gemini or Copilot consumer apps; any free API quota; "playground" keys; unknown third-party wrappers.

### What the AI does in Briefhour

| Feature | Where | What is sent |
|---|---|---|
| **✨ Suggest** | Email panel | This email's text (up to `AI_MAX_CHARS`), subject and folder, plus your client and matter names. Returns: billable or not and why, client and matter, time in tenths, narrative, and optional UTBMS codes. It fills in the form; nothing is saved until you press Save. |
| **Narrative polish** | Dictation / Polish text | The dictated note and email subject. Returns a clean narrative, plus the time if you said it ("point three", "twenty minutes"). |
| **✨ Read guidelines** | Client billing rules | The passages of the client's guidelines that mention billing. Returns suggested rules with the sentence each came from; a person checks and saves them. |
| **✨ Pre-bill review** | Time tab | Unbilled narratives with their dates and hours. Flags vague, block-billed, duplicate, excessive or administrative entries and suggests better wording. You choose what to apply. |

Safeguards:
- **Redaction:** email addresses, phone numbers and long account-style numbers are masked before sending. This is on by default for anything except internal models (`AI_REDACT`).
- **Audit log:** every call is recorded with its feature, provider, model and size, never the content. Totals appear in Settings.
- **Visible status:** the header badge shows which provider is active, and clicking it shows the policy.

### Other ways AI could help (ideas for later versions)
- **Matter summaries:** a running summary of each matter drawn from its folder, for status reports and invoice cover letters.
- **Suggested filing:** propose which client folder an Inbox email belongs in.
- **Smart rules:** learn sender-to-client rules from the attorney's corrections, without sending data anywhere.

## Data protection, retention and compliance

Briefhour holds privileged client communications, so it's built around a lawyer's duty under ABA Model Rule 1.6(c) to make reasonable efforts to protect them. **[COMPLIANCE.md](COMPLIANCE.md)** maps each relevant rule and opinion (Model Rules 1.1, 1.6(c) and 1.15; ABA Formal Opinions 477R, 483 and 512; GDPR Article 17) to the feature that addresses it. **[SECURITY.md](SECURITY.md)** has the deployment checklist. *(Not legal advice: confirm your own jurisdiction's rules.)*

<img src="docs/screenshots/compliance.png" width="80%" alt="Security and compliance checklist and retention schedule">

> **Keep the encryption key (`secrets/data.key`) and your backup passphrase in your password manager.** Without them, the encrypted email content and dictation can't be recovered.

- **Encryption at rest:** email bodies, dictation and secrets are encrypted with AES-256-GCM, using a key you keep separately (`DATA_KEY_FILE`). Audio is deleted right after transcription; attachments are never stored.
- **Retention schedule** (configurable, applied daily, with a preview):
  - Billing records are kept **7 years**, and destroyed only after someone confirms.
  - Email bodies are purged after 90 days and raw dictation after 30.
  - Emails marked not billable are deleted after 30 days.
- **Bills kept exactly as issued:** each invoice stores a snapshot of what was sent. Voiding marks it VOID but keeps it, and invoice numbers are never reused.
- **Legal hold:** a hold on a client or matter blocks every purge, deletion and erasure.
- **Privacy requests:** each client has a data export and an "Erase…" option. Erasing removes email content and keeps the billing records the law requires, showing the date they can be destroyed.
- **Audit trail:** append-only and hash-chained, so tampering is detectable. It records logins, email views, exports, API calls, holds, retention runs and every billing change. You can download it, and Settings checks its integrity.
- **Access control:** individual accounts with least-privilege roles and private mailboxes. Two-factor can be required for everyone. Accounts lock after 5 failed logins; sessions end after 30 idle minutes; one button signs out all devices. API tokens expire.
- **Hardened web layer:** strict CSP with no inline script, HSTS, `no-store` on all data, a cross-site request check, and upload limits.
- **Encrypted backups:** a passphrase-sealed snapshot plus a restore tool.
- **Security checklist:** Settings flags anything weak, such as the password, HTTPS, where the key is kept, how recent the last backup is, and whether AI data leaves the server.

<img src="docs/screenshots/clients.png" width="80%" alt="Clients with legal hold, client data export and erasure">

## Moving data to other systems

Briefhour has three ways to get data out. They all use the same record shapes, so a field means the same thing wherever you see it.

| | Best for | Where |
|---|---|---|
| **Exports** | One-off moves, month-end, backups, handing data to an accountant | Settings → Export, or `GET /api/v1/export` |
| **REST API** | Scheduled syncs to accounting, practice-management or BI tools; pushing time in from other tools | `/api/v1`, with interactive docs at `/api/v1/docs` |
| **Webhooks** | Real-time: tell another system the moment time is logged or an invoice is created | Settings → Webhooks |

<img src="docs/screenshots/integrations.png" width="80%" alt="Settings: export, API tokens and webhooks">

### Exports
- **Excel workbook:** one sheet per table, with real numbers and dates, filters and frozen headers.
- **ZIP bundle:** `briefhour.json` (everything), one CSV per table, LEDES 1998B and printable HTML for every invoice, and a README. This is the "take all my data elsewhere" button.
- **JSON / CSV per table / combined LEDES.**
- **Custom-column presets:** match the exact columns, headers, date format, time unit (hours, minutes or hh:mm) and delimiter another system's importer expects. Three are built in (simple timesheet, accounting lines, minutes); add your own in Settings.
- **Filters** for every export: client, date range, billed or unbilled.
- **Safe to open in a spreadsheet:** text that would run as a formula (`=…`, `+…`, `@…`) is neutralized, and CSVs carry a UTF-8 BOM so Excel shows accents correctly.

### REST API

```bash
TOKEN=bh_…   # Settings → API tokens (scopes: read, write, emails)

# what changed since my last sync (including deletions)? store next_since for next time
curl -H "Authorization: Bearer $TOKEN" "https://briefhour.example.com/api/v1/changes?since=2026-12-01T00:00:00Z"

# unbilled time for one client, 200 at a time
curl -H "Authorization: Bearer $TOKEN" "https://briefhour.example.com/api/v1/time-entries?client_id=3&billed=false&limit=200"

# log a phone call from another system (safe to retry with the same key)
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: call-8812" -H "Content-Type: application/json" \
  -d '{"client_uid":"…","matter_uid":"…","minutes":17,"narrative":"Telephone conference with client re: lease renewal."}' \
  https://briefhour.example.com/api/v1/time-entries
```

| Endpoint | |
|---|---|
| `GET /` | API version, server time, your token's scopes |
| `GET /timekeepers` | People who record time (use their `id`/`uid` as `user_id`/`user_uid` on entries) |
| `GET/POST /clients`, `GET/PATCH /clients/{id}` | |
| `GET/POST /matters`, `GET/PATCH /matters/{id}` | |
| `GET/POST /time-entries`, `GET/PATCH/DELETE /time-entries/{id}` | Billed entries are read-only |
| `GET/POST /expenses`, `GET/PATCH/DELETE /expenses/{id}` | Billed expenses are read-only |
| `GET/POST /flat-fees`, `DELETE /flat-fees/{id}` | Billed once a bill's period covers `fee_date` |
| `GET/POST /payments`, `DELETE /payments/{id}?reason=` | Record a payment or write-off; leave out the amount to settle the balance. DELETE reverses it and keeps it on record |
| `GET/POST /disputes` | Bills clients rejected or reduced, by line and reason. Appeals and settlement happen in the app |
| `GET /reports/work?start=&end=&by=` | What became of time worked, by `person`, `client` or `matter` |
| `GET /receivables` | What each client owes, by days past due |
| `GET/POST /invoices`, `GET/DELETE /invoices/{id}` | POST issues an invoice for a period's unbilled time and expenses in one step, with no draft; a client whose rules stop the bill needs an `override` reason. For a split matter the response's `issued` lists every payer's invoice, and `left_out` names split matters to bill separately. Invoices carry `balance`, `due_date` and `payment_status`. DELETE voids. Drafts made in the app aren't listed |
| `GET /invoices/{id}/ledes`, `/invoices/{id}/html` | |
| `GET /emails` | The token owner's own mailbox only; `include_body=true` needs the `emails` scope |
| `GET /changes?since=` | Everything changed since a point in time, plus deletions and `next_since` |
| `GET /deleted?since=` | Deletion tombstones |
| `GET /export?format=json\|csv\|xlsx\|zip\|ledes\|preset` | Same as the UI exports |

Conventions:
- **Stable IDs:** every record has an integer `id` and a **UUID `uid`**. References accept either, so use `uid` to match records across systems.
- **Money:** `*_cents` integers plus decimal strings (`"127.50"`). **Time:** `tenths`, `hours` (`"0.3"`) and `minutes`. Writes accept any of the three; minutes round up to the next tenth.
- **Sync:** every list takes `updated_since` and returns a `next_cursor`. Timestamps are UTC ISO 8601.
- **Errors:** `{"error": {"code": "not_found|invalid|conflict|forbidden|unauthorized", "message": "…"}}`
- **Security:** tokens are shown once and stored only as a SHA-256 hash; they can be revoked at any time. Email content needs its own `emails` scope.

### Webhooks

Events: `time_entry.created|updated|deleted`, `expense.created|updated|deleted`, `invoice.created|voided`, `payment.recorded|reversed`, `dispute.opened|appealed|closed`, `flat_fee.created|deleted`, `client.created|updated`, `matter.created|updated`.

```json
{"id": "evt_…", "type": "time_entry.created", "created_at": "2026-12-17T21:04:11.120Z", "data": { …same shape as the API… }}
```

Every request carries `X-Briefhour-Signature: t=<unix>,v1=<hex>`, where `v1 = HMAC-SHA256(secret, "<t>.<raw body>")`. (The same values are also sent as `X-PointOne-*` for receivers set up before the rename.) To verify a request:

```python
import hmac, hashlib, time
def verify(secret, header, body: bytes, tolerance=300):
    parts = dict(p.split("=", 1) for p in header.split(","))
    if abs(time.time() - int(parts["t"])) > tolerance:
        return False
    mac = hmac.new(secret.encode(), parts["t"].encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, parts["v1"])
```

A failed delivery is retried with backoff (30 seconds, then 1, 2, 4… minutes, capped at 6 hours, up to 8 attempts). 4xx responses other than 408, 409, 425 and 429 are not retried. Each event has a unique `id`, so receivers can ignore duplicates.

## Deploy

```bash
cp .env.example .env           # ADMIN_EMAIL + APP_PASSWORD (first admin), SECRET_KEY, firm details
mkdir -p data secrets
python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())" > secrets/data.key
sudo chown -R 1000:1000 data secrets && chmod 600 secrets/data.key   # the container runs as uid 1000
docker compose up -d --build   # data is kept in ./data; the encryption key is mounted as a Docker secret
# optional internal model for AI:
docker compose --profile llm up -d
docker exec briefhour-ollama ollama pull llama3.2:3b
```

Then sign in as the administrator and turn on two-factor (Settings → My account). Add your colleagues in Settings → Users, and remove `APP_PASSWORD` from `.env`: it's used only on the first start. Each person connects their own mailbox under Settings → My account.

Open it through your HTTPS reverse proxy (Caddy, Traefik, nginx, a tunnel) pointed at port 8787. HTTPS is required: the session cookie is HTTPS-only, and browsers only allow the microphone on secure origins. For a quick LAN test over plain HTTP, set `COOKIE_SECURE=0` (the security checklist will flag it).

On the first dictation the Whisper model (`base.en`, ~150 MB) downloads to `/data/models`. That first call takes a minute; after that, a 15-second note transcribes in a few seconds on CPU.

### Mail provider notes
- **Microsoft 365 / Outlook.com:** OAuth2 (see above).
- **Gmail / Google Workspace:** Sign in with Google, or an App Password for personal accounts (see above). Labels appear as folders, so a `Clients/Acme` label works as a placeholder.
- **Others (Fastmail, IONOS, cPanel hosts, on-premises Exchange):** use the regular IMAP password or an app password.

## Data model

| table | what |
|---|---|
| `users` | email, name, role, scrypt password hash, encrypted TOTP secret, timekeeper ID/class/rate, lockout and session state |
| `mailboxes` | one per user: server, sign-in method, encrypted password or Microsoft refresh token, sync settings and status |
| `clients` | name, code (LEDES CLIENT_ID), default rate, billing rules |
| `matters` | per client: name, firm number, client's matter id, rate override, whether time is covered by a flat fee, who pays |
| `folders` | server name (raw and decoded), type (inbox, sent, junk…), sync override, mapped client and matter, and how the mapping was set (pattern or manual) |
| `match_rules` | `jane@acme.com` or `@acme.com` → client (+ optional matter) |
| `emails` | per-user IMAP copy: headers, encrypted body, folder, direction in/out, thread key, client/matter, status new/logged/ignored |
| `time_entries` | timekeeper (user), client, matter, optional email, date, **tenths** (int), **rate_cents** frozen at entry time, narrative, raw dictation, UTBMS codes, invoice, and the billed hours and wording if the draft changed them |
| `expenses` | client, matter, date, UTBMS expense code, description, quantity × unit price, invoice |
| `fees` | flat fees: matter, date to bill, description, amount, invoice |
| `payments` | invoice, payment or write-off, date, amount, method, reference, and the reason if reversed |
| `disputes`, `dispute_items` | bills rejected or reduced: dates, reason, each line's cut, your answer, amount recovered |
| `calendar_sources`, `calendar_events` | per user: encrypted calendar access, and recent client meetings with encrypted titles and names |
| `timers` | per user: client, matter, note, accumulated seconds, running since |
| `invoices` | number `YYYY-NNNN`, client, optional matter, period, status (draft, issued, void), due date, discount, total, and the payer's share if the bill is split. Voiding returns its time and expenses to unbilled. |
| `ai_log` | time, feature, provider, model, characters sent, success. No content. |
| `audit_log` | append-only, hash-chained trail of who did what, when, from where |
| `deleted_records` | tombstones for API sync |
| `api_tokens`, `webhooks`, `webhook_deliveries` | integration settings and delivery log |

`clients`, `matters`, `time_entries`, `expenses`, `fees`, `payments`, `disputes`, `invoices` and `match_rules` also carry a `uid` (UUID) and an `updated_at` that database triggers keep current.

The rate in effect is the matter rate, else the client rate, else `DEFAULT_RATE`. It is stored on each entry, so a later rate change doesn't alter time already logged. Entries on an invoice are locked until that invoice is voided.

## Privacy

SQLite and Whisper always run on your own server. Email text leaves it only if you enable a cloud AI provider, and then only for the AI action you press. Use **Settings → Encrypted backup** rather than copying the database file. See [COMPLIANCE.md](COMPLIANCE.md).

## Prebuilt images

Pushing a `v*` tag (or publishing a release) runs `.github/workflows/docker.yml`, which publishes `ghcr.io/<owner>/briefhour` for amd64 and arm64. To use it instead of building locally, set `BRIEFHOUR_IMAGE=ghcr.io/<owner>/briefhour:latest` and run `docker compose pull && docker compose up -d`.

## Roadmap
- Single sign-on (OIDC / SAML) and WebAuthn passkeys
- Per-matter rates for individual timekeepers
- IMAP IDLE for instant arrival (currently polls every 2 minutes)
- Matter budgets, and issuing a month's bills in one run
- Trust accounting, as its own release with professional review
- Ready-made connectors for QuickBooks / Clio on top of the API
- The AI ideas listed above

## License

Copyright © 2026 Michael Strasser. All rights reserved. The source code is published for viewing only: it may not be used, copied, modified, hosted or redistributed without written permission. See [LICENSE](LICENSE).
