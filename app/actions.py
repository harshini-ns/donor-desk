"""Write actions triggered from the UI — kept separate from read-only insights.py."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import func

from app.db import (
    Donor, Donation, ReviewFlag, DonorAlias, EmailLog, EmailSettings,
    ReengagementReminder, get_email_settings, get_email_templates,
)
from app.email_service import (
    render_receipt_cover_email, render_thank_you_html_email, render_followup_html_email,
    send_email, send_email_with_attachment, get_effective_config, SmtpBatch,
)
from app.receipts import donation_context, sample_context, render_receipt_html, render_receipt_pdf, image_data_uri
from app.insights import get_donors_needing_followup, REENGAGEMENT_COOLDOWN_DAYS, NOTIFICATION_STATUSES
from app.crypto import encrypt

REMINDER_DUE_IN_DAYS = 7


def merge_donors(session, keep_id: int, remove_id: int):
    if keep_id == remove_id:
        return

    removed_donor = session.get(Donor, remove_id)

    session.query(Donation).filter_by(donor_id=remove_id).update({"donor_id": keep_id})
    session.query(ReviewFlag).filter_by(donor_id=remove_id).update({"donor_id": keep_id})
    session.query(ReviewFlag).filter_by(donor_id_2=remove_id).update({"donor_id_2": keep_id})

    # Remember the merged-away donor_id so a future spreadsheet re-import
    # updates the surviving donor instead of recreating the duplicate.
    if removed_donor and removed_donor.source_donor_id:
        session.add(DonorAlias(source_donor_id=removed_donor.source_donor_id, canonical_donor_id=keep_id))
    # If the removed donor had itself absorbed earlier merges, repoint those too.
    session.query(DonorAlias).filter_by(canonical_donor_id=remove_id).update({"canonical_donor_id": keep_id})

    session.query(Donor).filter_by(id=remove_id).delete()
    session.commit()


def resolve_flag(session, flag_id: int, status: str):
    flag = session.get(ReviewFlag, flag_id)
    if not flag:
        return
    flag.status = status
    session.commit()


def mark_thanked(session, donation_id: int, thanked_date: date = None):
    donation = session.get(Donation, donation_id)
    if not donation:
        return
    donation.thanked_at = thanked_date or date.today()
    session.commit()


def send_thank_you(session, donation_id: int, force_resend: bool = False, batch: SmtpBatch = None) -> str:
    """
    Send the thank-you email for one donation — WITH that donation's PDF
    receipt attached, generated fresh from the saved Email Templates — and
    mark it both thanked AND receipted on success, together, since it's one
    email covering both. Always re-checks thanked_at fresh from the DB first,
    so an already-thanked donation is never emailed again unless
    force_resend=True (the explicit "Resend" action).

    batch: an already-open SmtpBatch to reuse (bulk sends pass one in so N
    donations share one connection instead of reconnecting N times — that
    reconnect-per-email was making bulk sends take ~2s per donation). Omit it
    for a one-off send (a single "Thank Again" click), which opens its own
    short-lived connection.

    Note: this is the path for donations not yet thanked. Donations thanked
    before this combined flow existed (e.g. rows already marked thanked in
    the imported spreadsheet) have no receipt paired with that thank-you —
    see send_receipt_to_donor/bulk_send_receipts, which remains the backfill
    path for exactly that case.

    Returns one of: "sent", "already_thanked", "skipped_no_email",
    "skipped_missing_data", "not_configured", "failed".
    """
    donation = session.get(Donation, donation_id)
    if not donation:
        return "not_found"
    if donation.thanked_at is not None and not force_resend:
        return "already_thanked"

    donor = donation.donor
    email = donor.email

    if not email:
        session.add(EmailLog(
            donation_id=donation.id, donor_id=donor.id, email_type="thank_you_receipt",
            recipient=None, subject=None, status="skipped_no_email",
            detail="Donor has no email on file.",
        ))
        session.commit()
        return "skipped_no_email"

    if donation.amount is None or donation.donation_date is None:
        session.add(EmailLog(
            donation_id=donation.id, donor_id=donor.id, email_type="thank_you_receipt",
            recipient=email, subject=None, status="skipped_missing_data",
            detail="Donation is missing an amount or date — fix in Data Quality first.",
        ))
        session.commit()
        return "skipped_missing_data"

    templates = get_email_templates(session)
    context = donation_context(templates, donor, donation)
    pdf_bytes = render_receipt_pdf(render_receipt_html(context))

    # Both subject and body come from the saved Thank You Email template —
    # edited on the Email Templates page, not hardcoded here.
    subject, body = render_thank_you_html_email(templates, donor, donation, context["receipt_number"])
    filename = f"{context['receipt_number']}.pdf"

    if batch is not None:
        ok, status, detail = batch.send(email, subject, body, pdf_bytes, filename, is_html=True)
    else:
        ok, status, detail = send_email_with_attachment(session, email, subject, body, pdf_bytes, filename, is_html=True)
    session.add(EmailLog(
        donation_id=donation.id, donor_id=donor.id, email_type="thank_you_receipt",
        recipient=email, subject=subject, status=status,
        detail=f"{detail} (receipt {context['receipt_number']} attached)" if status == "sent" else detail,
    ))
    session.commit()
    if not ok:
        return "not_configured" if status == "not_configured" else "failed"

    donation.thanked_at = date.today()
    donation.receipt_sent_at = datetime.utcnow()
    session.commit()
    return "sent"


def bulk_send_thank_you(session) -> dict:
    """Process every currently-unthanked donation over ONE shared SMTP
    connection (see SmtpBatch) — opening a fresh connection per email was
    making this take roughly 2 seconds per donation."""
    results = {"sent": 0, "already_thanked": 0, "skipped_no_email": 0, "skipped_missing_data": 0,
               "not_configured": False, "connection_error": None, "failed": 0}

    donation_ids = [d.id for d in session.query(Donation).filter(Donation.thanked_at.is_(None)).all()]
    if not donation_ids:
        return results

    with SmtpBatch(session) as batch:
        if not batch.ready:
            if batch.status == "not_configured":
                results["not_configured"] = True
            else:
                results["connection_error"] = batch.detail
            return results

        for donation_id in donation_ids:
            outcome = send_thank_you(session, donation_id, batch=batch)
            if outcome == "sent":
                results["sent"] += 1
            elif outcome == "already_thanked":
                results["already_thanked"] += 1
            elif outcome == "skipped_no_email":
                results["skipped_no_email"] += 1
            elif outcome == "skipped_missing_data":
                results["skipped_missing_data"] += 1
            else:
                results["failed"] += 1
    return results


def send_receipt_to_donor(session, donation_id: int, force_resend: bool = False, batch: SmtpBatch = None) -> str:
    """
    Generate the PDF receipt from the saved template and email it to the
    donor. Requires the donation to already be thanked (per the brief: this
    is a follow-up step, not a substitute for the thank-you). Idempotent by
    default — re-checks receipt_sent_at fresh from the DB — unless
    force_resend=True (the explicit "Resend receipt" action).

    batch: see send_thank_you — an already-open SmtpBatch to reuse for bulk
    sends instead of reconnecting per donation.

    Returns one of: "sent", "not_thanked_yet", "already_sent", "skipped_no_email",
    "skipped_missing_data", "not_configured", "failed".
    """
    donation = session.get(Donation, donation_id)
    if not donation:
        return "not_found"
    if donation.thanked_at is None:
        return "not_thanked_yet"
    if donation.receipt_sent_at is not None and not force_resend:
        return "already_sent"

    donor = donation.donor
    email = donor.email

    if not email:
        session.add(EmailLog(
            donation_id=donation.id, donor_id=donor.id, email_type="receipt_pdf",
            recipient=None, subject=None, status="skipped_no_email",
            detail="Donor has no email on file.",
        ))
        session.commit()
        return "skipped_no_email"

    if donation.amount is None or donation.donation_date is None:
        session.add(EmailLog(
            donation_id=donation.id, donor_id=donor.id, email_type="receipt_pdf",
            recipient=email, subject=None, status="skipped_missing_data",
            detail="Donation is missing an amount or date — fix in Data Quality first.",
        ))
        session.commit()
        return "skipped_missing_data"

    templates = get_email_templates(session)
    context = donation_context(templates, donor, donation)
    html = render_receipt_html(context)
    pdf_bytes = render_receipt_pdf(html)

    subject, body = render_receipt_cover_email(donor, context["receipt_number"], context["organization_name"])
    filename = f"{context['receipt_number']}.pdf"
    if batch is not None:
        ok, status, detail = batch.send(email, subject, body, pdf_bytes, filename)
    else:
        ok, status, detail = send_email_with_attachment(session, email, subject, body, pdf_bytes, filename)
    session.add(EmailLog(
        donation_id=donation.id, donor_id=donor.id, email_type="receipt_pdf",
        recipient=email, subject=subject, status=status, detail=detail,
    ))
    session.commit()
    if not ok:
        return "not_configured" if status == "not_configured" else "failed"

    donation.receipt_sent_at = datetime.utcnow()
    session.commit()
    return "sent"


def bulk_send_receipts(session) -> dict:
    """Every thanked donation that hasn't had a receipt sent yet, over ONE
    shared SMTP connection. Resends are always individual/explicit (see
    send_receipt_to_donor(force_resend=True)) — the bulk action never
    re-sends something already delivered."""
    results = {"sent": 0, "skipped_no_email": 0, "skipped_missing_data": 0,
               "not_configured": False, "connection_error": None, "failed": 0}

    donation_ids = [
        d.id for d in session.query(Donation)
        .filter(Donation.thanked_at.isnot(None), Donation.receipt_sent_at.is_(None))
        .all()
    ]
    if not donation_ids:
        return results

    with SmtpBatch(session) as batch:
        if not batch.ready:
            if batch.status == "not_configured":
                results["not_configured"] = True
            else:
                results["connection_error"] = batch.detail
            return results

        for donation_id in donation_ids:
            outcome = send_receipt_to_donor(session, donation_id, batch=batch)
            if outcome == "sent":
                results["sent"] += 1
            elif outcome == "skipped_no_email":
                results["skipped_no_email"] += 1
            elif outcome == "skipped_missing_data":
                results["skipped_missing_data"] += 1
            else:
                results["failed"] += 1
    return results


def save_branding(session, *, organization_name, administrator_name,
                   organization_address, organization_contact, updated_by,
                   logo_bytes=None, logo_mime=None,
                   signature_bytes=None, signature_mime=None,
                   stamp_bytes=None, stamp_mime=None):
    """Image params: pass None to leave the existing stored image unchanged
    (the form only uploads a new one when Jonathan actually picks a file).
    Shared across all three templates — saved independently of them."""
    templates = get_email_templates(session)
    templates.organization_name = organization_name
    templates.administrator_name = administrator_name
    templates.organization_address = organization_address
    templates.organization_contact = organization_contact

    if logo_bytes:
        templates.logo_image, templates.logo_mime = logo_bytes, logo_mime
    if signature_bytes:
        templates.signature_image, templates.signature_mime = signature_bytes, signature_mime
    if stamp_bytes:
        templates.stamp_image, templates.stamp_mime = stamp_bytes, stamp_mime

    templates.updated_by = updated_by
    templates.updated_at = datetime.utcnow()
    session.commit()
    return templates


def save_thank_you_template(session, *, subject, body, updated_by):
    templates = get_email_templates(session)
    templates.thank_you_subject = subject
    templates.thank_you_body = body
    templates.updated_by = updated_by
    templates.updated_at = datetime.utcnow()
    session.commit()
    return templates


def save_followup_template(session, *, subject, body, updated_by):
    templates = get_email_templates(session)
    templates.followup_subject = subject
    templates.followup_body = body
    templates.updated_by = updated_by
    templates.updated_at = datetime.utcnow()
    session.commit()
    return templates


def save_receipt_content(session, *, title, message, footer_notes, updated_by):
    templates = get_email_templates(session)
    templates.receipt_title = title
    templates.receipt_message = message
    templates.footer_notes = footer_notes
    templates.updated_by = updated_by
    templates.updated_at = datetime.utcnow()
    session.commit()
    return templates


def reset_email_template_field(session, field: str, updated_by: str):
    """Resets a single template's subject/body back to the built-in default —
    the "Reset to Default" button. Doesn't touch branding or the other two templates."""
    from app.db import (
        DEFAULT_THANK_YOU_SUBJECT, DEFAULT_THANK_YOU_BODY,
        DEFAULT_FOLLOWUP_SUBJECT, DEFAULT_FOLLOWUP_BODY, DEFAULT_RECEIPT_MESSAGE,
    )
    defaults = {
        "thank_you": {"thank_you_subject": DEFAULT_THANK_YOU_SUBJECT, "thank_you_body": DEFAULT_THANK_YOU_BODY},
        "followup": {"followup_subject": DEFAULT_FOLLOWUP_SUBJECT, "followup_body": DEFAULT_FOLLOWUP_BODY},
        "receipt": {"receipt_title": "Donation Receipt", "receipt_message": DEFAULT_RECEIPT_MESSAGE},
    }
    if field not in defaults:
        return None
    templates = get_email_templates(session)
    for key, value in defaults[field].items():
        setattr(templates, key, value)
    templates.updated_by = updated_by
    templates.updated_at = datetime.utcnow()
    session.commit()
    return templates


def save_email_settings(session, *, smtp_host, smtp_port, smtp_username, smtp_password,
                         use_tls, from_email, from_name, updated_by):
    """smtp_password: pass "" / None to keep whatever password is already stored
    (the settings form never displays it back, so a blank submit means unchanged)."""
    settings = get_email_settings(session)
    if not settings:
        settings = EmailSettings(id=1)
        session.add(settings)

    settings.smtp_host = smtp_host
    settings.smtp_port = smtp_port
    settings.smtp_username = smtp_username
    if smtp_password:
        settings.smtp_password_encrypted = encrypt(smtp_password)
    settings.use_tls = "1" if use_tls else "0"
    settings.from_email = from_email
    settings.from_name = from_name
    settings.updated_by = updated_by
    settings.updated_at = datetime.utcnow()
    session.commit()
    return settings


def send_test_email(session, to_address: str):
    subject = "Donor Desk test email"
    body = (
        "This is a test email from Donor Desk, sent to confirm your email settings work.\n\n"
        "If you're reading this in your inbox, outgoing email is configured correctly."
    )
    return send_email(session, to_address, subject, body)


def send_reengagement_email(session, donor_id: int, batch: SmtpBatch = None, force: bool = False) -> str:
    """
    Emails one lapsed donor a gentle re-engagement note, and creates an
    in-app reminder for Jonathan to personally follow up (a phone call often
    matters more than a template email for someone who's gone quiet).
    Enforces a 30-day cooldown between re-engagement emails to the same
    donor — re-checked fresh from the DB — unless force=True.

    Returns one of: "sent", "on_cooldown", "skipped_no_email", "not_configured", "failed".
    """
    donor = session.get(Donor, donor_id)
    if not donor:
        return "not_found"

    if donor.last_reengagement_sent_at and not force:
        days_since = (datetime.utcnow() - donor.last_reengagement_sent_at).days
        if days_since < REENGAGEMENT_COOLDOWN_DAYS:
            return "on_cooldown"

    email = donor.email
    if not email:
        session.add(EmailLog(
            donation_id=None, donor_id=donor.id, email_type="reengagement",
            recipient=None, subject=None, status="skipped_no_email",
            detail="Donor has no email on file.",
        ))
        session.commit()
        return "skipped_no_email"

    last_gift = (
        session.query(func.max(Donation.donation_date))
        .filter(Donation.donor_id == donor.id, Donation.donation_date.isnot(None))
        .scalar()
    )
    days_since = (date.today() - last_gift).days if last_gift else None

    templates = get_email_templates(session)
    subject, body = render_followup_html_email(templates, donor, last_gift, days_since)
    if batch is not None:
        ok, status, detail = batch.send(email, subject, body, is_html=True)
    else:
        ok, status, detail = send_email(session, email, subject, body, is_html=True)

    session.add(EmailLog(
        donation_id=None, donor_id=donor.id, email_type="reengagement",
        recipient=email, subject=subject, status=status, detail=detail,
    ))
    session.commit()
    if not ok:
        return "not_configured" if status == "not_configured" else "failed"

    donor.last_reengagement_sent_at = datetime.utcnow()
    session.add(ReengagementReminder(
        donor_id=donor.id,
        note=f"Follow up personally with {donor.display_name} — re-engagement email sent, "
             f"no gift in {days_since} days." if days_since is not None
             else f"Follow up personally with {donor.display_name} — re-engagement email sent.",
        due_date=date.today() + timedelta(days=REMINDER_DUE_IN_DAYS),
    ))
    session.commit()
    return "sent"


def bulk_send_reengagement(session) -> dict:
    """Every donor currently needing follow-up (30+ days since last gift) and
    not on cooldown, over ONE shared SMTP connection."""
    results = {"sent": 0, "on_cooldown": 0, "skipped_no_email": 0,
               "not_configured": False, "connection_error": None, "failed": 0}

    candidates = [r for r in get_donors_needing_followup(session) if not r["on_cooldown"]]
    if not candidates:
        return results

    with SmtpBatch(session) as batch:
        if not batch.ready:
            if batch.status == "not_configured":
                results["not_configured"] = True
            else:
                results["connection_error"] = batch.detail
            return results

        for r in candidates:
            outcome = send_reengagement_email(session, r["donor"].id, batch=batch)
            if outcome == "sent":
                results["sent"] += 1
            elif outcome == "on_cooldown":
                results["on_cooldown"] += 1
            elif outcome == "skipped_no_email":
                results["skipped_no_email"] += 1
            else:
                results["failed"] += 1
    return results


def review_notification(session, log_id: int, updated_by: str):
    log = session.get(EmailLog, log_id)
    if not log:
        return
    log.reviewed_at = datetime.utcnow()
    log.reviewed_by = updated_by
    session.commit()


def review_all_notifications(session, updated_by: str) -> int:
    logs = (
        session.query(EmailLog)
        .filter(EmailLog.status.in_(NOTIFICATION_STATUSES), EmailLog.reviewed_at.is_(None))
        .all()
    )
    for log in logs:
        log.reviewed_at = datetime.utcnow()
        log.reviewed_by = updated_by
    session.commit()
    return len(logs)


def resolve_reminder(session, reminder_id: int):
    reminder = session.get(ReengagementReminder, reminder_id)
    if not reminder:
        return
    reminder.status = "done"
    reminder.resolved_at = datetime.utcnow()
    session.commit()


def _sample_receipt_context(templates):
    return sample_context({
        "receipt_title": templates.receipt_title,
        "organization_name": templates.organization_name,
        "administrator_name": templates.administrator_name,
        "receipt_message": templates.receipt_message,
        "organization_address": templates.organization_address,
        "organization_contact": templates.organization_contact,
        "footer_notes": templates.footer_notes,
        "logo_uri": image_data_uri(templates.logo_image, templates.logo_mime),
        "signature_uri": image_data_uri(templates.signature_image, templates.signature_mime),
        "stamp_uri": image_data_uri(templates.stamp_image, templates.stamp_mime),
    })


def send_thank_you_template_test(session, to_address: str):
    """Sends the SAVED Thank You Email template, rendered with sample donor
    data and a real sample PDF attached — exactly what a donor would receive."""
    templates = get_email_templates(session)
    donor = SimpleNamespace(display_name="Jane Sample", email=to_address)
    donation = SimpleNamespace(
        currency="SGD", amount=100.0, donation_date=date.today(),
        campaign_canonical="General / Recurring",
    )
    context = _sample_receipt_context(templates)
    pdf_bytes = render_receipt_pdf(render_receipt_html(context))
    subject, body = render_thank_you_html_email(templates, donor, donation, context["receipt_number"])
    return send_email_with_attachment(
        session, to_address, f"[TEST] {subject}", body, pdf_bytes,
        f"{context['receipt_number']}-sample.pdf", is_html=True,
    )


def send_followup_template_test(session, to_address: str):
    """Sends the SAVED Follow-Up Email template, rendered with sample donor data."""
    templates = get_email_templates(session)
    donor = SimpleNamespace(display_name="Jane Sample", email=to_address)
    subject, body = render_followup_html_email(templates, donor, date.today() - timedelta(days=45), 45)
    return send_email(session, to_address, f"[TEST] {subject}", body, is_html=True)


def send_receipt_template_test(session, to_address: str):
    """Sends the SAVED Donation Receipt template as a sample PDF attachment."""
    templates = get_email_templates(session)
    context = _sample_receipt_context(templates)
    pdf_bytes = render_receipt_pdf(render_receipt_html(context))
    subject = f"[TEST] Your {context['organization_name']} donation receipt (sample)"
    body = "This is a test send of your Donation Receipt template. The generated sample PDF is attached."
    return send_email_with_attachment(
        session, to_address, subject, body, pdf_bytes, f"{context['receipt_number']}-sample.pdf",
    )
