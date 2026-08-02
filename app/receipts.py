"""
Receipt template rendering: builds the context dict for receipt_render.html,
used identically for the live preview (unsaved form values + sample donor)
and real receipts (saved template + real donor/donation) — one template,
one rendering path, so the preview is never allowed to drift from reality.
"""
import base64
import hashlib
from datetime import date

from flask import render_template
from xhtml2pdf import pisa
from io import BytesIO

from app.email_service import apply_placeholders

CURRENCY_SYMBOLS = {
    "SGD": "S$", "USD": "US$", "EUR": "€", "GBP": "£", "MYR": "RM", "AUD": "A$", "JPY": "¥",
}

SAMPLE_DONOR_NAME = "Jane Sample"
SAMPLE_AMOUNT = 100.0
SAMPLE_CURRENCY = "SGD"
SAMPLE_DATE = date.today()
SAMPLE_CAMPAIGN = "General / Recurring"
SAMPLE_DONATION_ID = 0


def format_currency(amount, currency):
    if amount is None:
        amount = 0.0
    symbol = CURRENCY_SYMBOLS.get((currency or "SGD").upper(), (currency or "") + " ")
    return f"{symbol}{amount:,.2f}"


def generate_receipt_number(organization_name, donation_id, donation_date):
    initials = "".join(w[0] for w in (organization_name or "HL").split() if w)[:4].upper() or "HL"
    year = donation_date.year if donation_date else date.today().year
    return f"{initials}-{year}-{donation_id:05d}"


def generate_tax_number(donation_id):
    """Deterministic per-donation 12-digit number — explicitly a demo placeholder,
    not a real tax registration number (see the README / UI copy)."""
    digest = hashlib.sha256(f"tax-{donation_id}".encode()).hexdigest()
    return str(int(digest[:16], 16))[:12].zfill(12)


def image_data_uri(data: bytes, mime: str):
    if not data:
        return None
    return f"data:{mime or 'image/png'};base64,{base64.b64encode(data).decode()}"


def _build(*, receipt_title, organization_name, administrator_name, receipt_message,
           organization_address, organization_contact, footer_notes,
           logo_uri, signature_uri, stamp_uri,
           donor_name, amount, currency, donation_date, campaign, donation_id):
    amount_formatted = format_currency(amount, currency)
    receipt_number = generate_receipt_number(organization_name, donation_id, donation_date)
    token_values = {
        "donor_name": donor_name,
        "donation_amount": amount_formatted,
        "amount": amount_formatted,  # kept as an alias — some older saved templates may still use {{amount}}
        "donation_date": donation_date.strftime("%d %B %Y") if donation_date else "—",
        "organization_name": organization_name or "Harbour Lights",
        "receipt_number": receipt_number,
    }
    return {
        "receipt_title": receipt_title or "Donation Receipt",
        "organization_name": organization_name or "Harbour Lights",
        "administrator_name": administrator_name or "Jonathan",
        "receipt_message": apply_placeholders(receipt_message, token_values),
        "organization_address": organization_address or "",
        "organization_contact": organization_contact or "",
        "footer_notes": footer_notes or "",
        "logo_uri": logo_uri,
        "signature_uri": signature_uri,
        "stamp_uri": stamp_uri,
        "donor_name": donor_name,
        "amount_formatted": amount_formatted,
        "payment_status": "Successful",
        "donation_date": token_values["donation_date"],
        "day_of_week": donation_date.strftime("%A") if donation_date else "—",
        "campaign": campaign or "General / Recurring",
        "receipt_number": receipt_number,
        "tax_number": generate_tax_number(donation_id),
    }


def sample_context(overrides: dict):
    """overrides: dict of text fields (receipt_title, organization_name, administrator_name,
    receipt_message, organization_address, organization_contact, footer_notes) plus optional
    logo_uri/signature_uri/stamp_uri — used for the live preview with whatever is currently
    typed/uploaded in the form, saved or not."""
    return _build(
        receipt_title=overrides.get("receipt_title"),
        organization_name=overrides.get("organization_name"),
        administrator_name=overrides.get("administrator_name"),
        receipt_message=overrides.get("receipt_message"),
        organization_address=overrides.get("organization_address"),
        organization_contact=overrides.get("organization_contact"),
        footer_notes=overrides.get("footer_notes"),
        logo_uri=overrides.get("logo_uri"),
        signature_uri=overrides.get("signature_uri"),
        stamp_uri=overrides.get("stamp_uri"),
        donor_name=SAMPLE_DONOR_NAME, amount=SAMPLE_AMOUNT, currency=SAMPLE_CURRENCY,
        donation_date=SAMPLE_DATE, campaign=SAMPLE_CAMPAIGN, donation_id=SAMPLE_DONATION_ID,
    )


def donation_context(templates, donor, donation):
    """Real receipt for a real donation, using the saved templates row."""
    return _build(
        receipt_title=templates.receipt_title,
        organization_name=templates.organization_name,
        administrator_name=templates.administrator_name,
        receipt_message=templates.receipt_message,
        organization_address=templates.organization_address,
        organization_contact=templates.organization_contact,
        footer_notes=templates.footer_notes,
        logo_uri=image_data_uri(templates.logo_image, templates.logo_mime),
        signature_uri=image_data_uri(templates.signature_image, templates.signature_mime),
        stamp_uri=image_data_uri(templates.stamp_image, templates.stamp_mime),
        donor_name=donor.display_name, amount=donation.amount, currency=donation.currency,
        donation_date=donation.donation_date, campaign=donation.campaign_canonical,
        donation_id=donation.id,
    )


def render_receipt_html(context: dict) -> str:
    return render_template("receipt_render.html", **context)


def render_receipt_pdf(html: str) -> bytes:
    buffer = BytesIO()
    result = pisa.CreatePDF(src=html, dest=buffer)
    if result.err:
        raise RuntimeError(f"PDF generation failed ({result.err} error(s))")
    return buffer.getvalue()
