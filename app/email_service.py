"""
Real email sending via SMTP. Config comes from the Email Settings page
(EmailSettings DB row, password encrypted at rest — see crypto.py), falling
back to SMTP_* env vars if the DB isn't configured (useful for a headless
deploy that prefers env config over the UI).

If neither is set, sends return status="not_configured" — never a simulated
success. Bulk sends should use SmtpBatch to authenticate once and reuse that
connection for every message: opening a fresh connection (full TLS handshake
+ login) per email is what made a 24-donation bulk send take ~50 seconds
instead of a few.
"""
import os
import re
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.application import MIMEApplication
from email.utils import formataddr

from app.db import get_email_settings
from app.crypto import decrypt

ORG_NAME = "Harbour Lights"

# {{token}} — double-curly, matching what's documented on the Email Templates
# page. Plain regex substitution, NOT a template engine rendering this text:
# the body is user-authored HTML from a rich-text editor, and letting
# arbitrary template syntax execute against that would be an injection risk.
# Unknown tokens are left as-is rather than raising, so a typo in a
# placeholder name doesn't take down a send.
_TOKEN_PATTERN = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def apply_placeholders(text: str, values: dict) -> str:
    if not text:
        return ""

    def _replace(match):
        key = match.group(1)
        value = values.get(key)
        return str(value) if value is not None else match.group(0)

    return _TOKEN_PATTERN.sub(_replace, text)


def get_effective_config(session):
    """Returns a config dict, or None if nothing is configured anywhere."""
    settings = get_email_settings(session)
    if settings and settings.is_configured:
        return {
            "host": settings.smtp_host,
            "port": settings.smtp_port or 587,
            "username": settings.smtp_username,
            "password": decrypt(settings.smtp_password_encrypted),
            "use_tls": settings.use_tls == "1",
            "from_email": settings.from_email,
            "from_name": settings.from_name or ORG_NAME,
            "source": "Email Settings page",
        }

    host = os.environ.get("SMTP_HOST")
    if host and os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASSWORD") and os.environ.get("FROM_EMAIL"):
        return {
            "host": host,
            "port": int(os.environ.get("SMTP_PORT", 587)),
            "username": os.environ.get("SMTP_USER"),
            "password": os.environ.get("SMTP_PASSWORD"),
            "use_tls": os.environ.get("SMTP_USE_TLS", "1") == "1",
            "from_email": os.environ.get("FROM_EMAIL"),
            "from_name": os.environ.get("FROM_NAME", ORG_NAME),
            "source": "SMTP_* environment variables",
        }

    return None


def render_thank_you_html_email(templates, donor, donation, receipt_number):
    """Builds the thank-you email from the saved Thank You Email template —
    entirely Jonathan's own wording, substituted with this donation's data."""
    values = {
        "donor_name": donor.display_name,
        "organization_name": templates.organization_name,
        "administrator_name": templates.administrator_name,
        "donation_amount": f"{donation.currency} {donation.amount:,.2f}",
        "donation_date": donation.donation_date.strftime("%d %B %Y") if donation.donation_date else "",
        "receipt_number": receipt_number,
        "campaign": donation.campaign_canonical or "General / Recurring",
    }
    subject = apply_placeholders(templates.thank_you_subject, values)
    body = apply_placeholders(templates.thank_you_body, values)
    return subject, body


def render_followup_html_email(templates, donor, last_gift_date, days_since):
    """Builds the re-engagement email from the saved Follow-Up Email template."""
    values = {
        "donor_name": donor.display_name,
        "organization_name": templates.organization_name,
        "administrator_name": templates.administrator_name,
        "last_gift_date": last_gift_date.strftime("%d %B %Y") if last_gift_date else "a while ago",
        "days_since": days_since if days_since is not None else "",
    }
    subject = apply_placeholders(templates.followup_subject, values)
    body = apply_placeholders(templates.followup_body, values)
    return subject, body


def render_receipt_cover_email(donor, receipt_number, organization_name):
    """Short covering note for the backfill flow, which emails just a receipt
    on its own (no thank-you) — not one of the three named templates, so it
    stays a simple auto-generated note rather than a fourth editable thing."""
    subject = f"Your {organization_name} donation receipt ({receipt_number})"
    body = (
        f"Dear {donor.display_name},\n\n"
        f"Please find attached your official donation receipt ({receipt_number}) from {organization_name}.\n\n"
        f"Thank you again for your generous support.\n\n"
        f"{organization_name}"
    )
    return subject, body


def _connect(config):
    """Opens, EHLOs, STARTTLSes, and logs in. Returns (server, error_detail);
    server is None on failure."""
    try:
        server = smtplib.SMTP(config["host"], config["port"], timeout=15)
        server.ehlo()
        if config["use_tls"]:
            server.starttls()
            server.ehlo()
        server.login(config["username"], config["password"])
        return server, None
    except smtplib.SMTPAuthenticationError as exc:
        return None, f"SMTP authentication failed — check username/password (Gmail/Outlook need an app password, not your login password): {exc}"
    except smtplib.SMTPConnectError as exc:
        return None, f"Could not connect to {config['host']}:{config['port']}: {exc}"
    except (smtplib.SMTPException, OSError, TimeoutError) as exc:
        return None, f"Could not connect/authenticate: {exc}"


def _build_message(config, to_address, subject, body, attachment_bytes=None, attachment_filename=None,
                    mime_subtype="pdf", is_html=False):
    text_part = MIMEText(body, "html" if is_html else "plain")
    if attachment_bytes:
        msg = MIMEMultipart()
        msg.attach(text_part)
        part = MIMEApplication(attachment_bytes, _subtype=mime_subtype)
        part.add_header("Content-Disposition", "attachment", filename=attachment_filename)
        msg.attach(part)
    else:
        msg = text_part
    msg["Subject"] = subject
    msg["From"] = formataddr((config["from_name"], config["from_email"]))
    msg["To"] = to_address
    return msg


class SmtpBatch:
    """
    One authenticated connection, reused across many sends. Use as a context
    manager:

        with SmtpBatch(session) as batch:
            if not batch.ready:
                ...  # batch.status / batch.detail explain why
            for donor in donors:
                ok, status, detail = batch.send(donor.email, subject, body)

    Individual one-off sends (test email, a single resend click) still go
    through this — a batch of one connects, sends once, and closes, same as
    the plain functions below.
    """

    def __init__(self, session):
        self.config = get_effective_config(session)
        self.server = None
        self.status = None
        self.detail = None

    def __enter__(self):
        if not self.config:
            self.status, self.detail = "not_configured", "No email account configured — set one up on the Email Settings page."
            return self
        self.server, error = _connect(self.config)
        if not self.server:
            self.status, self.detail = "failed", error
        return self

    @property
    def ready(self):
        return self.server is not None

    def send(self, to_address, subject, body, attachment_bytes=None, attachment_filename=None,
              mime_subtype="pdf", is_html=False):
        """Returns (success, status, detail). Reconnects once, automatically,
        if the shared connection was dropped mid-batch (idle timeout etc)."""
        if not to_address:
            return False, "failed", "No recipient address."
        if not self.ready:
            return False, self.status or "failed", self.detail or "No connection available."

        msg = _build_message(self.config, to_address, subject, body, attachment_bytes, attachment_filename,
                              mime_subtype, is_html)
        ok, status, detail = self._send_once(msg, to_address)
        if ok or status != "disconnected":
            return ok, status, detail

        # One reconnect attempt, then retry this single message.
        self.server, error = _connect(self.config)
        if not self.server:
            return False, "failed", f"Connection was lost mid-batch and reconnecting failed: {error}"
        return self._send_once(msg, to_address)

    def _send_once(self, msg, to_address):
        try:
            refused = self.server.sendmail(self.config["from_email"], [to_address], msg.as_string())
            if refused:
                return False, "failed", f"Server refused this recipient: {refused}"
            return True, "sent", f"Delivered via {self.config['host']} ({self.config['source']})"
        except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, ConnectionError) as exc:
            return False, "disconnected", f"Connection lost: {exc}"
        except smtplib.SMTPRecipientsRefused as exc:
            return False, "failed", f"Recipient address refused by the server: {exc}"
        except (smtplib.SMTPException, OSError) as exc:
            return False, "failed", f"Send failed: {exc}"

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.server:
            try:
                self.server.quit()
            except Exception:
                pass


def send_email(session, to_address: str, subject: str, body: str, is_html: bool = False):
    """
    Real send attempt. Returns (success: bool, status: str, detail: str).
    status is one of: "sent", "failed", "not_configured" — this is what gets
    written to EmailLog and shown on the Needs Thank-You page, so it always
    reflects what actually happened, never a simulated result.
    """
    with SmtpBatch(session) as batch:
        return batch.send(to_address, subject, body, is_html=is_html)


def send_email_with_attachment(session, to_address: str, subject: str, body: str,
                                attachment_bytes: bytes, attachment_filename: str,
                                mime_subtype: str = "pdf", is_html: bool = False):
    """Same contract as send_email, plus a single file attachment."""
    with SmtpBatch(session) as batch:
        return batch.send(to_address, subject, body, attachment_bytes, attachment_filename, mime_subtype, is_html)
