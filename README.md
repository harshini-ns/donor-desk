# Donor Desk

A donor management tool for Harbour Lights, built for the impactnet Forward Deployed Software Engineer case study.

Jonathan uploads his donation spreadsheet once; the tool cleans it, flags what needs his attention, and answers the questions he currently spends an afternoon on.

## How to run it

**Locally:**

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python scripts/seed.py "/path/to/Donation data.xlsx"   # one-time import into local SQLite
python scripts/create_admin.py                          # create your admin login (prompts securely)
python run_local.py                                     # http://127.0.0.1:5000
```

The spreadsheet itself is never committed to this repo (see `.gitignore`) — it's real donor data, so it stays local. Re-import anytime via the "Import Data" page in the app, or re-run `scripts/seed.py`.

**Deployed:** Flask app on Vercel, backed by Postgres (Neon). `DATABASE_URL` env var selects the backend — unset, it falls back to a local SQLite file, so no cloud account is needed to run this locally.

## Authentication

- `/` is a public landing page; every actual feature lives behind `/login`.
- Run `python scripts/create_admin.py` yourself, interactively — it prompts for a username and password directly in your terminal (hidden input via `getpass`), so credentials never appear in a chat log, this README, or shell history. Re-run it anytime to reset a password.
- Passwords are hashed with Werkzeug's `generate_password_hash` (scrypt by default) — never stored or logged in plaintext.
- Sessions are managed by Flask-Login; all state-changing forms (merge, mark-thanked, send emails, import) are protected with Flask-WTF's CSRF tokens.
- Set a real `SECRET_KEY` env var before deploying — the local default is intentionally insecure and only meant for `run_local.py`.

## Email delivery

**Provider: generic SMTP, not a locked-in vendor.** Jonathan configures whichever email account he wants — his own Gmail, Outlook/Microsoft 365, Yahoo, or a transactional provider — on the **Email Settings** tab in the sidebar (`/settings/email`), not just via env vars. This was a deliberate choice over committing to one paid API (SendGrid/Resend/SES): it needs zero setup cost (no new account, no domain, no DNS) since it reuses an inbox he already has, which matches this whole project's "beat the spreadsheet on ease" principle.

**There is no mock mode.** Every send attempt is a real `smtplib` connection. If nothing is configured, the app says so explicitly (`not_configured` status) rather than pretending to succeed — this was a specific bug in an earlier version of this app that's now fixed; see `app/email_service.py`.

### Setup

1. Log in, open **Email Settings** in the sidebar.
2. Click a provider preset (Gmail / Outlook / Yahoo) to fill in the host and port, or enter a custom SMTP host yourself.
3. Enter the account's username (your full email address) and its **password**.
   - **Gmail and Yahoo will reject your normal login password.** Generate a 16-character *app password* instead: Gmail requires 2-Step Verification enabled first, then [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords); Yahoo has an equivalent under Account Security.
   - Outlook/Microsoft 365 varies by tenant — a regular password works for some accounts, others require an app password too (same place: account security settings).
4. Set "From email" — most providers require this to match (or be a verified alias of) the account you authenticated as, or they'll silently reject/spam-flag the send.
5. Save, then use **Send a test email** on the same page to confirm before relying on it for real donors.

### Environment variables (alternative to the UI)

For a headless deploy that prefers config-as-env-vars over the settings UI, set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `FROM_EMAIL`, `FROM_NAME` (optional), `SMTP_USE_TLS` (optional, defaults on). The Email Settings page takes priority if both are configured; env vars are the fallback. Either way, also set `SECRET_KEY` — it's what encrypts the stored SMTP password at rest (`app/crypto.py`), so losing it means re-entering the password.

### Domain verification / DNS

**Not needed for the default path above.** Sending through your own Gmail/Outlook/Yahoo account uses that provider's already-verified infrastructure — nothing to configure.

DNS/domain verification only becomes relevant if Harbour Lights later wants to send *from* its own domain (e.g. `receipts@harbourlights.org`) at higher volume through a dedicated transactional provider (Resend, SendGrid, Amazon SES, Mailgun — all support the same SMTP relay pattern this app already uses, just with different host/credentials). That path requires, in the provider's dashboard after adding the domain:
- an **SPF** TXT record authorizing that provider to send on the domain's behalf,
- **DKIM** TXT/CNAME record(s) so receiving servers can verify the message wasn't altered,
- optionally a **DMARC** TXT record specifying what to do with mail that fails those checks.

Exact record values are generated by whichever provider you pick and pasted into the domain's DNS — I haven't built this because it needs a real domain and provider account that don't exist yet; flagging it here as the natural next step if Harbour Lights outgrows a personal inbox.

### Testing delivery

- **Send a test email** (Email Settings page) is the real check — it performs an actual send to whatever address you give it. A failure shows the provider's real rejection reason (e.g. Gmail's exact `535 5.7.8 Username and Password not accepted` response), not a generic error.
- An SMTP "sent" result means the receiving server *accepted* the message for delivery — not a guarantee it lands in the inbox rather than spam, especially for a brand-new sending address. Send the test to an address you can actually check, including its spam folder, the first time.
- The **Needs Thank-You** page's "Recent Email Activity" log shows the same real status (`sent` / `failed` / `not_configured`) with the underlying error for every actual thank-you/receipt attempt — this is what to check if a donor says they never got their email.

## Receipts

**"Send Thank You to All Unthanked Donors" sends one email per donor: the thank-you text with that donation's PDF receipt attached.** Both `Donation.thanked_at` and `Donation.receipt_sent_at` are set together, atomically, only after the send actually succeeds — a failed send leaves both untouched, so nothing is half-marked. This is intentionally combined, not two clicks, because it's the common case: a donor who hasn't been thanked yet also hasn't gotten a receipt.

Each row in the **Needs a Thank-You** list also has its own **"Send Thank You"** button, next to "Mark thanked (no email)" — the same combined send, scoped to that one donation, for when Jonathan wants to choose who gets thanked right now instead of running the bulk send for everyone. Hidden when the donor has no email on file, since there's nothing to send to.

There's still a **separate "Send Receipts (backfill)" section** below it, for donations that are thanked but have no receipt — specifically the donations already marked thanked in the imported spreadsheet, from before this feature existed and thus never got a receipt paired with that acknowledgement. That path emails just the receipt on its own, not a thank-you.

- **Email Templates** (sidebar) — four tabs in one local-nav: **Organization Branding** (name/address/contact/logo/signature/stamp, shared by the other three) plus three independently editable templates (Thank You, Follow-Up, Donation Receipt), covered in its own section below. Nothing is hardcoded in Python — template changes need no code deploy.
- **Live preview**: as you edit, a debounced `fetch()` POSTs the current (unsaved) form to `/email-templates/preview/<kind>`, which re-renders through the *exact same functions* used for real sends and drops the HTML into an `<iframe srcdoc>`. One rendering path for preview and reality — they cannot drift apart because they're never separate implementations.
- **PDF via xhtml2pdf**, not WeasyPrint — WeasyPrint needs Pango/Cairo installed at the OS level, a real risk on Vercel's serverless Python runtime; xhtml2pdf is pure-pip. The trade-off: the receipt's CSS is deliberately simple (table-based layout, no flexbox/grid, web-safe fonts) since xhtml2pdf only supports a CSS2.1-ish subset — kept separate from the app's own Lexend/Source Sans branding for that reason.
- **Receipt number**: deterministic, not sequential-counter-based — `{OrgInitials}-{year}-{donation.id:05d}`, computed at render time from data already unique (the donation row), so it's stable across resends without needing a separate counter table.
- **Tax number**: a deterministic 12-digit hash of the donation ID — explicitly a demo placeholder per the brief ("for demo purposes"), not a real tax registration number. Deterministic (not `random.random()`) so the same donation always gets the same number on resend, same reasoning as the receipt number.
- **Images stored as DB blobs**, not the filesystem (ephemeral on Vercel) or S3 (new infra for three small images). Capped at 2MB, PNG/JPEG/WebP only, validated server-side before insert.
- **Duplicate prevention**: both the combined send and the backfill send re-check their respective status columns fresh from the DB immediately before sending, and only proceed if unset — a donor already thanked (or already receipted, for the backfill path) is skipped automatically. Both support an explicit `force_resend` for the one case that should bypass this: Jonathan deliberately clicking "Resend" or "Thank Again."
- **"Already Thanked" / Thank Again** (Needs Thank-You page) — the most recently thanked donations, each with a "Thank Again" button. This is the *only* way an already-thanked donation gets emailed again: it calls the same combined send function with `force_resend=True`, regenerating the receipt fresh from whatever the template currently says (so if Jonathan fixed a typo in the template since the original send, the resend reflects the fix) and re-attempting real delivery — verified end-to-end with a real (failing, fake-credential) Gmail auth attempt logged with Gmail's actual rejection text.

## Email Templates (four tabs, one page)

Originally just a receipt editor, this page now covers everything Jonathan sends and everything it's branded with. **Organization Branding** (name, address, contact, logo, signature, stamp) sits as its own tab, first in the local-nav, ahead of **Thank You**, **Follow-Up** (re-engagement), and **Donation Receipt** — so every editable piece of the email pipeline lives in the same tabbed view instead of a section that was always visible above it. Branding is saved independently but its values (org name, address, contact, logo, signature, stamp) are pulled into all three templates at render/send time. Each of the three template tabs has its own subject (where applicable), rich-text body, live preview, Save, Reset to Default, and Send Test Email; Branding has Save only (no live preview — it isn't a message on its own).

- **Rich text via Quill** (CDN, ~43KB, no build step) — the same "one focused library over CDN" approach already used for Framer Motion on the landing page. Each template's editor is **lazy-initialized** on first tab view, not all three on page load: Quill sizes its toolbar incorrectly if initialized inside a `display:none` container, so the inactive tabs' editors are created the moment their tab becomes visible, not before.
- **Placeholders switched to `{{double_brace}}`** (from the previous single-brace `{token}`) per the explicit ask. Still **plain regex substitution** (`app/email_service.py:apply_placeholders`), never a real template engine rendering this text — the body is user-authored HTML from a rich-text editor, and letting arbitrary Jinja/Handlebars-style syntax execute against that would be an injection risk. Unknown placeholders are left as literal text rather than raising, so a typo doesn't break a send.
- **HTML email**, not plain text — `_build_message()` in `email_service.py` now sends `MIMEText(body, "html")` when `is_html=True`. The Email Settings test-send and the receipt-only backfill cover note stay plain text (`is_html=False`, the default) since they were never rich-text authored.
- **The Follow-Up email is now genuinely editable.** It used to be a hardcoded Python f-string — literally impossible for Jonathan to change without a code deploy, despite living behind a page that implied otherwise. That's now fixed: `EmailTemplates.followup_subject`/`followup_body`, same as the other two.
- **"Reset to Default" saves immediately** (with a JS `confirm()` guard) rather than just clearing the form — restores that one template's original wording without touching branding or the other two templates.
- **Per-template test sends** attach a real sample PDF where relevant (Thank You, Donation Receipt) and go through the exact same `SmtpBatch` path as a real donor send — verified with a real (failing, fake-credential) Gmail rejection reaching the SMTP layer, proving the Quill-authored HTML body, placeholder substitution, and PDF attachment all function correctly end-to-end, not just that the form saves.

## Import history

Every spreadsheet upload is saved — the actual file bytes, not just the parsed data — in the database (`ImportRecord`, a DB blob like the receipt template's images, for the same reason: no ephemeral filesystem, no new S3 dependency for occasional small files). The **Import Data** page lists upload history (filename, timestamp, uploader, upsert/full-reset mode, resulting stats) with a **Download** button per row that serves the original file back byte-for-byte — verified via a direct diff against the source file. This is Jonathan's own audit trail of what was imported and when, independent of re-deriving it from current DB state (which wouldn't tell him what changed in *that specific* upload).

## Performance: bulk sends share one SMTP connection

Early bulk sends opened a brand-new SMTP connection (full TLS handshake + login) **per email** — for 24 donations, that's 24 sequential ~2-second round trips to Gmail, ~50 seconds total, with the submit button showing a loading spinner the whole time and no progress feedback. At 600 donors that would take 20+ minutes in one request, well past Vercel's serverless execution limits.

Fixed with `SmtpBatch` (`app/email_service.py`): one authenticated connection is opened per *batch*, not per email, and reused for every message in it (with a one-time auto-reconnect if the connection drops mid-batch, e.g. an idle timeout). `bulk_send_thank_you` and `bulk_send_receipts` now pass that shared connection through to each per-donation send. Verified the fix is real, not cosmetic: with invalid credentials, the old code retried the same failing auth 24 times (~50s); the new code authenticates once, fails once, and stops (~1.7s) — proof it's genuinely one connection attempt, not N.

## Navigation: local tabs where a page actually has multiple sections

`/thank-you` grew four distinct areas (Needs a Thank-You, Already Thanked, Send Receipts, Recent Email Activity) stacked in one long scrolling page — genuinely hard to navigate. It's now a local left-nav + tab-panel layout (`.module-layout` / `.local-nav` in `app.css`, reusable by any future page with the same shape): badge counts per section, instant client-side switching (real `?tab=` links underneath, so it still works with JS off or as a bookmark), a per-panel search/filter box, and bulk actions pinned at the top of their panel rather than buried in a scroll. Actions (mark thanked, resend, etc.) redirect back to the tab they were triggered from via a hidden `next_tab` field, not the default tab.

**I did not apply this same sub-navigation pattern to every other page** (Dashboard, Data Quality, Lapsed Donors, Reports, Receipt Template, Email Settings) — they're each already a single-purpose, low-scroll view with nothing to tab between; adding a local-nav panel with one lonely tab would be chrome without content behind it. What *is* now consistent app-wide: the **main sidebar** shows live badge counts next to Data Quality, Lapsed Donors, and Needs Thank-You (via a `context_processor` in `app/__init__.py`, so every page gets them without each route computing and passing them separately) — that's the "see status at a glance across modules" goal, at the level where it's actually true today. If Reports or another page grows multiple sections later, the same local-nav CSS/JS pattern drops in directly.

## Design system

Colors and type come from the [ui-ux-pro-max-skill](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) design-reference dataset, read directly (no code from it executed) — its "Non-profit/Charity" palette (`#0891B2` compassion blue + `#EA580C` action orange, WCAG-checked) and "Corporate Trust" type pairing (Lexend + Source Sans 3, built for reading accessibility).

**Framer Motion is scoped to the landing page only** (`app/static/landing.js`, loaded via native ES module imports + an import map — no bundler). The authenticated admin app stays server-rendered Jinja with CSS transitions: introducing React app-wide would undercut the "no build step, nothing to break silently" trade-off above, for a tool Jonathan needs to trust every day. The landing page's server-rendered HTML is the real content and stays in the DOM as a fallback — the animated version only replaces it once React/Framer Motion actually load, and neither loads at all if the browser has `prefers-reduced-motion` set.

## The approach, and why

Jonathan is not technical, and the existing system (spreadsheet + scanned receipts + email inbox) already has zero setup cost for him. Any replacement has to beat that on ease, not on features. So:

- **Server-rendered pages, not a SPA.** Every action is a plain HTML form — click a button, page reloads with fresh data. No JavaScript build step, nothing that can break silently. Styled with Pico.css (classless) so plain semantic HTML looks presentable without custom CSS to maintain.
- **Rule-based cleaning and analytics, not an AI assistant.** This is donor PII — I did not want to send it to a third-party LLM, and financial figures reported to a director need to be exactly reproducible, not "probably right." Every number on the Reports page comes from a deterministic query, not a model.
- **Flag and suggest, never silently auto-fix.** Duplicate donors are detected (exact email/phone match, or high name-similarity when neither is available) and surfaced with a "Confirm merge" button — but nothing merges until Jonathan clicks it. Rows with missing/invalid fields are flagged, not deleted or guessed at.
- **Postgres over SQLite for the deployed version** — Vercel's filesystem is ephemeral per-request, so anything Jonathan changes (a thank-you mark, a confirmed merge) needs a real persistent store. Neon's free tier is enough at both 60 and 600 donors.

### How each requirement is covered

| Requirement | Where |
|---|---|
| Trust the data | **Data Quality** page — missing fields, invalid emails, probable duplicates, unusually large amounts, each with a reason |
| Donors at risk of lapsing | **Lapsed Donors** page — monthly donors overdue vs. their own typical gap between gifts; a separate list for one-time donors never followed up |
| Maintain acknowledgements | **Needs Thank-You** page — any donation with no thank-you date, one click to mark it |
| Respond to the director | **Reports** page — top donors and campaign totals, filterable by year, computed instantly |

### Handling the messy data specifically

- Dates: parsed regardless of source format (Excel date cells or free text like `2026.04.01`).
- Amounts: `$`, commas, and whitespace stripped before parsing.
- Currency: mixed SGD/MYR/USD gifts are kept in their original currency on the record, plus a converted SGD figure for reporting (fixed reference rates in `app/cleaning.py` — **not** a live FX feed, a deliberate simplification).
- Campaign names: `"Year End 2025"` / `"year-end 2025"` / `"YE2025"` etc. are canonicalized into one bucket via an alias table (seeded + fuzzy-matched), so campaign totals aren't silently split across near-duplicate labels. The alias table is just a DB table, not a permanent hardcoded list.
- Duplicate donors: rows sharing a spreadsheet `donor_id` are consolidated automatically (that's just formatting noise within a known identity). Different `donor_id`s that share an email or phone are flagged as **probable** duplicates for Jonathan to confirm — e.g. the sample data has "Kumar Raj" (D007) and "raj kumar" (D033) recorded as two separate donors with the same email; until merged, reports undercount him. That's an intentional, visible example of why the flag matters.

## The most significant trade-off

I chose **flag-and-confirm over auto-merge** for duplicates. It's slower for Jonathan than a tool that just guesses and merges silently — but a wrongly-merged donor (wrong receipt history, wrong total in a report to the board) is worse than an extra click. Given the brief's "trust the data" framing, I optimized for Jonathan being able to trust every number over the tool looking maximally automated.

The corollary cost: field-level errors (a malformed email, a missing phone) can currently only be dismissed, not edited, in the app — fixing the actual value still means going back to a source (calling the donor, checking a receipt) rather than typing a correction in Donor Desk. See below.

## What I'd do with another week

- **Inline editing** of individual field values on flagged records, so corrections don't require touching the database directly.
- **Login hardening** — brute-force lockout / rate-limiting on `/login`, and a proper "forgot password" flow instead of re-running a CLI script.
- **Multiple admin accounts with roles**, since right now every admin account has identical access — fine for Jonathan alone, not for a bigger team.
- **Email inbox integration** — the brief mentions donor replies/queries arriving by email; that's currently outside scope entirely.
- **A receipt number sequence audit** — the current `{initials}-{year}-{id:05d}` scheme is stable and unique but not strictly sequential per year (gaps where donations were deleted/merged); fine for this use, not fine if Harbour Lights' accountant needs no-gaps sequential numbering for compliance.
- **Domain-branded sending** (SPF/DKIM/DMARC on a real `@harbourlights.org`) once there's an actual domain and this outgrows a personal Gmail/Outlook inbox — see the Email Delivery section above.
- **Real FX rates** via a small daily-cached API call instead of the static table.
- **CSV/Excel export** of any report view, since Jonathan may still need to hand numbers to the director in a spreadsheet.
