import os
import tempfile
from datetime import date, timedelta
from types import SimpleNamespace

from flask import Blueprint, render_template, request, redirect, url_for, flash, Response
from flask_login import login_user, logout_user, login_required, current_user
from werkzeug.security import check_password_hash

from app.db import (
    get_session, ReviewFlag, Donor, EmailLog, AdminUser, ImportRecord,
    get_email_settings, get_email_templates,
)
from app.insights import (
    get_dashboard_summary, get_donors_needing_followup, get_open_reminders,
    get_needs_thank_you, get_top_donors, get_campaign_totals, get_open_review_flags,
    get_thanked_awaiting_receipt, get_receipts_sent, get_thanked_donations,
    get_notifications,
)
from app.actions import (
    merge_donors, resolve_flag, mark_thanked, bulk_send_thank_you,
    save_email_settings, send_test_email,
    send_receipt_to_donor, bulk_send_receipts,
    save_branding, save_thank_you_template, save_followup_template, save_receipt_content,
    reset_email_template_field,
    send_thank_you_template_test, send_followup_template_test, send_receipt_template_test,
    send_thank_you, send_reengagement_email, bulk_send_reengagement, resolve_reminder,
    review_notification, review_all_notifications,
)
from app.email_service import render_thank_you_html_email, render_followup_html_email
from app.receipts import sample_context, render_receipt_html, render_receipt_pdf, image_data_uri
from app.importer import run_import
from app.db import init_db

MAX_IMAGE_BYTES = 2 * 1024 * 1024
ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp"}

SMTP_PRESETS = {
    "gmail": {"host": "smtp.gmail.com", "port": 587},
    "outlook": {"host": "smtp.office365.com", "port": 587},
    "yahoo": {"host": "smtp.mail.yahoo.com", "port": 587},
}

bp = Blueprint("main", __name__)


# --- Public pages ---

@bp.route("/")
def landing():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    return render_template("landing.html")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        session = get_session()
        user = session.query(AdminUser).filter_by(username=username).first()
        session.close()

        if user and check_password_hash(user.password_hash, password):
            login_user(user)
            next_url = request.args.get("next")
            return redirect(next_url or url_for("main.dashboard"))

        flash("Incorrect username or password.", "error")

    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return redirect(url_for("main.landing"))


# --- Admin pages (all require login) ---

@bp.route("/dashboard")
@login_required
def dashboard():
    session = get_session()
    summary = get_dashboard_summary(session)
    session.close()
    return render_template("dashboard.html", summary=summary)


@bp.route("/data-quality")
@login_required
def data_quality():
    session = get_session()
    flags = get_open_review_flags(session)
    donors_by_id = {d.id: d for d in session.query(Donor).all()}
    session.close()
    return render_template("data_quality.html", flags=flags, donors_by_id=donors_by_id)


@bp.route("/data-quality/<int:flag_id>/merge", methods=["POST"])
@login_required
def confirm_merge(flag_id):
    session = get_session()
    flag = session.get(ReviewFlag, flag_id)
    if flag and flag.donor_id and flag.donor_id_2:
        merge_donors(session, keep_id=flag.donor_id, remove_id=flag.donor_id_2)
        resolve_flag(session, flag_id, "confirmed")
        flash("Donors merged.", "success")
    session.close()
    return redirect(url_for("main.data_quality"))


@bp.route("/data-quality/<int:flag_id>/dismiss", methods=["POST"])
@login_required
def dismiss_flag(flag_id):
    session = get_session()
    resolve_flag(session, flag_id, "ignored")
    session.close()
    return redirect(url_for("main.data_quality"))


@bp.route("/notifications")
@login_required
def notifications():
    session = get_session()
    needs_attention = get_notifications(session, include_reviewed=False)
    reviewed = get_notifications(session, include_reviewed=True, limit=100)
    reviewed = [n for n in reviewed if n["log"].reviewed_at is not None][:20]
    session.close()
    return render_template(
        "notifications.html", needs_attention=needs_attention, reviewed=reviewed,
    )


@bp.route("/notifications/<int:log_id>/review", methods=["POST"])
@login_required
def review_notification_route(log_id):
    session = get_session()
    review_notification(session, log_id, current_user.display_name)
    session.close()
    flash("Notification marked reviewed.", "success")
    return redirect(url_for("main.notifications"))


@bp.route("/notifications/review-all", methods=["POST"])
@login_required
def review_all_notifications_route():
    session = get_session()
    count = review_all_notifications(session, current_user.display_name)
    session.close()
    flash(f"{count} notification(s) marked reviewed.", "success")
    return redirect(url_for("main.notifications"))


@bp.route("/lapsed")
@login_required
def lapsed():
    session = get_session()
    needing_followup = get_donors_needing_followup(session)
    reminders = get_open_reminders(session)
    session.close()
    return render_template("lapsed.html", needing_followup=needing_followup, reminders=reminders)


@bp.route("/lapsed/<int:donor_id>/reengage", methods=["POST"])
@login_required
def reengage_donor(donor_id):
    session = get_session()
    outcome = send_reengagement_email(session, donor_id)
    session.close()

    messages = {
        "sent": ("Re-engagement email sent, and a follow-up reminder was added for you.", "success"),
        "on_cooldown": ("This donor was already re-engaged within the last 30 days — no email sent.", "error"),
        "skipped_no_email": ("This donor has no email on file.", "error"),
        "not_configured": ("No email account is set up yet — add one on the Email Settings page.", "error"),
        "failed": ("Re-engagement email failed to send — see Needs Thank-You → Recent Email Activity for why.", "error"),
    }
    text, category = messages.get(outcome, ("Something went wrong.", "error"))
    flash(text, category)
    return redirect(url_for("main.lapsed"))


@bp.route("/lapsed/reengage-all", methods=["POST"])
@login_required
def reengage_all():
    session = get_session()
    results = bulk_send_reengagement(session)
    session.close()

    if results["not_configured"]:
        flash("No email account is set up yet — add one on the Email Settings page before sending.", "error")
        return redirect(url_for("main.email_settings"))
    if results["connection_error"]:
        flash(f"Couldn't connect to your email account: {results['connection_error']}", "error")
        return redirect(url_for("main.email_settings"))

    parts = [f"{results['sent']} re-engagement email(s) sent, with a follow-up reminder added for each"]
    if results["on_cooldown"]:
        parts.append(f"{results['on_cooldown']} skipped (already re-engaged within the last 30 days)")
    if results["skipped_no_email"]:
        parts.append(f"{results['skipped_no_email']} skipped (no email on file)")
    if results["failed"]:
        parts.append(f"{results['failed']} failed to deliver")
    flash(", ".join(parts) + ".", "success" if not results["failed"] else "error")
    return redirect(url_for("main.lapsed"))


@bp.route("/lapsed/reminders/<int:reminder_id>/done", methods=["POST"])
@login_required
def complete_reminder(reminder_id):
    session = get_session()
    resolve_reminder(session, reminder_id)
    session.close()
    flash("Reminder marked done.", "success")
    return redirect(url_for("main.lapsed"))


THANK_YOU_TABS = {"needs", "already-thanked", "receipts", "activity"}


def _thank_you_redirect(request_form, default_tab="needs"):
    tab = request_form.get("next_tab", default_tab)
    if tab not in THANK_YOU_TABS:
        tab = default_tab
    return redirect(url_for("main.thank_you", tab=tab))


@bp.route("/thank-you")
@login_required
def thank_you():
    active_tab = request.args.get("tab", "needs")
    if active_tab not in THANK_YOU_TABS:
        active_tab = "needs"

    session = get_session()
    donations = get_needs_thank_you(session)
    awaiting_receipt = get_thanked_awaiting_receipt(session)
    receipts_sent = get_receipts_sent(session, limit=15)
    already_thanked = get_thanked_donations(session, limit=20)
    recent_emails = (
        session.query(EmailLog).order_by(EmailLog.created_at.desc()).limit(20).all()
    )
    session.close()
    return render_template(
        "thank_you.html", donations=donations, recent_emails=recent_emails,
        awaiting_receipt=awaiting_receipt, receipts_sent=receipts_sent,
        already_thanked=already_thanked, active_tab=active_tab,
    )


@bp.route("/thank-you/<int:donation_id>/mark", methods=["POST"])
@login_required
def mark_thank_you(donation_id):
    session = get_session()
    mark_thanked(session, donation_id)
    session.close()
    return _thank_you_redirect(request.form, "needs")


@bp.route("/thank-you/<int:donation_id>/send", methods=["POST"])
@login_required
def send_one_thank_you(donation_id):
    """Send the thank-you + receipt email for exactly one donation — the
    individual counterpart to 'Send Thank You to All Unthanked Donors', for
    when Jonathan wants to choose who gets thanked right now rather than
    running the bulk send."""
    session = get_session()
    outcome = send_thank_you(session, donation_id)
    session.close()

    messages = {
        "sent": ("Thank-you email with receipt sent.", "success"),
        "already_thanked": ("This donation was already thanked.", "error"),
        "skipped_no_email": ("This donor has no email on file.", "error"),
        "skipped_missing_data": ("This donation is missing an amount or date — fix in Data Quality first.", "error"),
        "not_configured": ("No email account is set up yet — add one on the Email Settings page.", "error"),
        "failed": ("Send failed — see Recent Email Activity below for why.", "error"),
    }
    text, category = messages.get(outcome, ("Something went wrong.", "error"))
    flash(text, category)
    return _thank_you_redirect(request.form, "needs")


@bp.route("/thank-you/<int:donation_id>/thank-again", methods=["POST"])
@login_required
def thank_again(donation_id):
    """Explicit resend for an already-thanked donation — regenerates the
    receipt fresh from the current template and emails the full thank-you
    + receipt again. This is the only way an already-thanked donation gets
    emailed again; nothing else bypasses that guard."""
    session = get_session()
    outcome = send_thank_you(session, donation_id, force_resend=True)
    session.close()

    messages = {
        "sent": ("Thank-you email with receipt resent.", "success"),
        "skipped_no_email": ("This donor has no email on file.", "error"),
        "skipped_missing_data": ("This donation is missing an amount or date — fix in Data Quality first.", "error"),
        "not_configured": ("No email account is set up yet — add one on the Email Settings page.", "error"),
        "failed": ("Resend failed — see Recent Email Activity below for why.", "error"),
    }
    text, category = messages.get(outcome, ("Something went wrong.", "error"))
    flash(text, category)
    return _thank_you_redirect(request.form, "already-thanked")


@bp.route("/thank-you/send-all", methods=["POST"])
@login_required
def send_all_thank_you():
    session = get_session()
    results = bulk_send_thank_you(session)
    session.close()

    if results["not_configured"]:
        flash("No email account is set up yet — add one on the Email Settings page before sending.", "error")
        return redirect(url_for("main.email_settings"))
    if results["connection_error"]:
        flash(f"Couldn't connect to your email account: {results['connection_error']}", "error")
        return redirect(url_for("main.email_settings"))

    parts = [f"{results['sent']} thank-you email(s) with receipt attached actually sent"]
    if results["skipped_no_email"]:
        parts.append(f"{results['skipped_no_email']} skipped (no email on file)")
    if results["skipped_missing_data"]:
        parts.append(f"{results['skipped_missing_data']} skipped (missing amount/date — fix in Data Quality)")
    if results["failed"]:
        parts.append(f"{results['failed']} failed to deliver — see Recent Email Activity below for why")
    flash(", ".join(parts) + ".", "success" if not results["failed"] else "error")
    return _thank_you_redirect(request.form, "needs")


@bp.route("/thank-you/send-receipts", methods=["POST"])
@login_required
def send_all_receipts():
    session = get_session()
    results = bulk_send_receipts(session)
    session.close()

    if results["not_configured"]:
        flash("No email account is set up yet — add one on the Email Settings page before sending.", "error")
        return redirect(url_for("main.email_settings"))
    if results["connection_error"]:
        flash(f"Couldn't connect to your email account: {results['connection_error']}", "error")
        return redirect(url_for("main.email_settings"))

    parts = [f"{results['sent']} receipt(s) sent"]
    if results["skipped_no_email"]:
        parts.append(f"{results['skipped_no_email']} skipped (no email on file)")
    if results["skipped_missing_data"]:
        parts.append(f"{results['skipped_missing_data']} skipped (missing amount/date)")
    if results["failed"]:
        parts.append(f"{results['failed']} failed to deliver — see Recent Email Activity below for why")
    flash(", ".join(parts) + ".", "success" if not results["failed"] else "error")
    return _thank_you_redirect(request.form, "receipts")


@bp.route("/thank-you/<int:donation_id>/send-receipt", methods=["POST"])
@login_required
def send_one_receipt(donation_id):
    force_resend = request.form.get("resend") == "1"
    session = get_session()
    outcome = send_receipt_to_donor(session, donation_id, force_resend=force_resend)
    session.close()

    messages = {
        "sent": ("Receipt sent.", "success"),
        "not_thanked_yet": ("Send the thank-you email first — receipts only go to already-thanked donations.", "error"),
        "already_sent": ("A receipt was already sent for this donation.", "error"),
        "skipped_no_email": ("This donor has no email on file.", "error"),
        "skipped_missing_data": ("This donation is missing an amount or date — fix in Data Quality first.", "error"),
        "not_configured": ("No email account is set up yet — add one on the Email Settings page.", "error"),
        "failed": ("Receipt failed to send — see Recent Email Activity below for why.", "error"),
    }
    text, category = messages.get(outcome, ("Something went wrong.", "error"))
    flash(text, category)
    return _thank_you_redirect(request.form, "receipts")


# --- Email settings ---

@bp.route("/settings/email", methods=["GET", "POST"])
@login_required
def email_settings():
    session = get_session()

    if request.method == "POST":
        smtp_host = request.form.get("smtp_host", "").strip()
        smtp_port = request.form.get("smtp_port", "").strip()
        smtp_username = request.form.get("smtp_username", "").strip()
        smtp_password = request.form.get("smtp_password", "")
        from_email = request.form.get("from_email", "").strip()
        from_name = request.form.get("from_name", "").strip() or "Harbour Lights"
        use_tls = request.form.get("use_tls") == "on"

        if not smtp_host or not smtp_username or not from_email:
            flash("SMTP host, username, and from-email are all required.", "error")
            session.close()
            return redirect(url_for("main.email_settings"))

        existing = get_email_settings(session)
        if not smtp_password and not (existing and existing.smtp_password_encrypted):
            flash("A password is required the first time you set this up.", "error")
            session.close()
            return redirect(url_for("main.email_settings"))

        save_email_settings(
            session,
            smtp_host=smtp_host,
            smtp_port=int(smtp_port) if smtp_port else 587,
            smtp_username=smtp_username,
            smtp_password=smtp_password,
            use_tls=use_tls,
            from_email=from_email,
            from_name=from_name,
            updated_by=current_user.display_name,
        )
        flash("Email settings saved. Send a test email below to confirm it works.", "success")
        session.close()
        return redirect(url_for("main.email_settings"))

    settings = get_email_settings(session)
    session.close()
    return render_template("email_settings.html", settings=settings, presets=SMTP_PRESETS)


@bp.route("/settings/email/test", methods=["POST"])
@login_required
def send_test_email_route():
    to_address = request.form.get("test_recipient", "").strip()
    if not to_address:
        flash("Enter an address to send the test email to.", "error")
        return redirect(url_for("main.email_settings"))

    session = get_session()
    ok, status, detail = send_test_email(session, to_address)
    session.close()

    if ok:
        flash(f"Test email sent to {to_address}. Check that inbox (and spam folder) to confirm it arrived.", "success")
    elif status == "not_configured":
        flash("Save your email settings below first, then try the test again.", "error")
    else:
        flash(f"Test email failed: {detail}", "error")
    return redirect(url_for("main.email_settings"))


@bp.route("/reports")
@login_required
def reports():
    year = request.args.get("year", type=int)
    session = get_session()
    top_donors = get_top_donors(session, year=year)
    campaign_totals = get_campaign_totals(session, year=year)
    session.close()
    return render_template("reports.html", top_donors=top_donors, campaign_totals=campaign_totals, year=year)


MAX_IMPORT_FILE_BYTES = 10 * 1024 * 1024


@bp.route("/import", methods=["GET", "POST"])
@login_required
def import_data():
    if request.method == "POST":
        file = request.files.get("file")
        if not file or file.filename == "":
            flash("Please choose a spreadsheet file.", "error")
            return redirect(url_for("main.import_data"))

        full_reset = request.form.get("full_reset") == "on"

        # Vercel's filesystem is ephemeral/read-only outside /tmp — write there.
        tmp_path = os.path.join(tempfile.gettempdir(), "donor_desk_upload.xlsx")
        file.save(tmp_path)

        with open(tmp_path, "rb") as f:
            file_bytes = f.read()
        if len(file_bytes) > MAX_IMPORT_FILE_BYTES:
            os.remove(tmp_path)
            flash("That file is too large (max 10MB).", "error")
            return redirect(url_for("main.import_data"))

        init_db()
        stats = run_import(tmp_path, reset=full_reset)
        os.remove(tmp_path)

        # The spreadsheet itself is saved here — in the DB, not the ephemeral
        # filesystem or git — so Jonathan can see what was uploaded and when,
        # and re-download the original file later if he needs it.
        session = get_session()
        session.add(ImportRecord(
            filename=file.filename, file_data=file_bytes, file_size=len(file_bytes),
            full_reset="1" if full_reset else "0",
            donors_total=stats["donors"], donations_total=stats["donations"],
            new_donors=stats["new_donors"], new_donations=stats["new_donations"],
            updated_donations=stats["updated_donations"], flags_open=stats["flags"],
            uploaded_by=current_user.display_name,
        ))
        session.commit()
        session.close()

        if full_reset:
            flash(f"Full reset: imported {stats['donations']} donations for {stats['donors']} donors "
                  f"({stats['flags']} open items to review).", "success")
        else:
            flash(f"Import complete — {stats['new_donations']} new donation(s), "
                  f"{stats['updated_donations']} updated, {stats['new_donors']} new donor(s). "
                  f"Existing thank-you marks and confirmed merges were preserved. "
                  f"({stats['flags']} open items to review.)", "success")
        return redirect(url_for("main.dashboard"))

    session = get_session()
    history = session.query(ImportRecord).order_by(ImportRecord.uploaded_at.desc()).limit(20).all()
    session.close()
    return render_template("import.html", history=history)


@bp.route("/import/<int:record_id>/download")
@login_required
def download_import(record_id):
    session = get_session()
    record = session.get(ImportRecord, record_id)
    if not record:
        session.close()
        flash("That import record no longer exists.", "error")
        return redirect(url_for("main.import_data"))
    data, filename = record.file_data, record.filename
    session.close()
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={
        "Content-Disposition": f"attachment; filename=\"{filename}\""
    })


# --- Email templates ---

EMAIL_TEMPLATE_TABS = {"branding", "thank-you", "followup", "receipt"}
EMAIL_TEMPLATE_PREVIEW_KINDS = {"thank-you", "followup", "receipt"}  # branding has no live preview
SAMPLE_DONOR = SimpleNamespace(display_name="Jane Sample")
SAMPLE_DONATION = SimpleNamespace(currency="SGD", amount=100.0, donation_date=date.today(), campaign_canonical="General / Recurring")


def _read_uploaded_image(field_name):
    """Returns (bytes, mime) or (None, None) if no file was chosen. Raises
    ValueError with a user-facing message if the file is invalid."""
    file = request.files.get(field_name)
    if not file or file.filename == "":
        return None, None
    data = file.read()
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"{field_name.replace('_', ' ').title()} is too large — max 2MB.")
    mime = file.mimetype
    if mime not in ALLOWED_IMAGE_TYPES:
        raise ValueError(f"{field_name.replace('_', ' ').title()} must be a PNG, JPEG, or WebP image.")
    return data, mime


def _sample_receipt_preview_context(templates, overrides=None):
    fields = {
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
    }
    if overrides:
        fields.update(overrides)
    return sample_context(fields)


@bp.route("/email-templates", methods=["GET", "POST"])
@login_required
def email_templates():
    active_tab = request.args.get("tab", "branding")
    if active_tab not in EMAIL_TEMPLATE_TABS:
        active_tab = "branding"

    session = get_session()

    if request.method == "POST":
        fields = {
            "organization_name": request.form.get("organization_name", "").strip() or "Harbour Lights",
            "administrator_name": request.form.get("administrator_name", "").strip() or "Jonathan",
            "organization_address": request.form.get("organization_address", "").strip(),
            "organization_contact": request.form.get("organization_contact", "").strip(),
        }
        try:
            logo_bytes, logo_mime = _read_uploaded_image("logo_image")
            signature_bytes, signature_mime = _read_uploaded_image("signature_image")
            stamp_bytes, stamp_mime = _read_uploaded_image("stamp_image")
        except ValueError as exc:
            flash(str(exc), "error")
            session.close()
            return redirect(url_for("main.email_templates", tab=active_tab))

        save_branding(
            session, **fields, updated_by=current_user.display_name,
            logo_bytes=logo_bytes, logo_mime=logo_mime,
            signature_bytes=signature_bytes, signature_mime=signature_mime,
            stamp_bytes=stamp_bytes, stamp_mime=stamp_mime,
        )
        flash("Organization branding saved.", "success")
        session.close()
        return redirect(url_for("main.email_templates", tab=active_tab))

    templates = get_email_templates(session)
    receipt_context = _sample_receipt_preview_context(templates)
    receipt_preview_html = render_receipt_html(receipt_context)
    thank_you_subject, thank_you_body = render_thank_you_html_email(
        templates, SAMPLE_DONOR, SAMPLE_DONATION, receipt_context["receipt_number"]
    )
    followup_subject, followup_body = render_followup_html_email(
        templates, SAMPLE_DONOR, date.today() - timedelta(days=45), 45
    )
    thumbnails = {
        "logo": image_data_uri(templates.logo_image, templates.logo_mime),
        "signature": image_data_uri(templates.signature_image, templates.signature_mime),
        "stamp": image_data_uri(templates.stamp_image, templates.stamp_mime),
    }
    session.close()
    return render_template(
        "email_templates.html", templates=templates, active_tab=active_tab, thumbnails=thumbnails,
        receipt_preview_html=receipt_preview_html,
        thank_you_preview_html=render_template("email_preview_render.html", subject=thank_you_subject, body=thank_you_body),
        followup_preview_html=render_template("email_preview_render.html", subject=followup_subject, body=followup_body),
    )


@bp.route("/email-templates/preview/<kind>", methods=["POST"])
@login_required
def email_templates_preview(kind):
    """Live preview for whatever's currently typed — saved or not. `kind` is
    thank-you / followup / receipt; each renders through the exact same
    function used for the real send, so preview and reality can't drift."""
    if kind not in EMAIL_TEMPLATE_PREVIEW_KINDS:
        return Response("Unknown template", status=400)

    session = get_session()
    templates = get_email_templates(session)

    if kind == "receipt":
        overrides = {
            "receipt_title": request.form.get("receipt_title", "").strip() or "Donation Receipt",
            "receipt_message": request.form.get("body", ""),
            "footer_notes": request.form.get("footer_notes", templates.footer_notes),
        }
        context = _sample_receipt_preview_context(templates, overrides)
        html = render_receipt_html(context)
        session.close()
        return Response(html, mimetype="text/html")

    subject_raw = request.form.get("subject", "")
    body_raw = request.form.get("body", "")
    stub = SimpleNamespace(organization_name=templates.organization_name, administrator_name=templates.administrator_name)
    if kind == "thank-you":
        stub.thank_you_subject, stub.thank_you_body = subject_raw, body_raw
        subject, body = render_thank_you_html_email(stub, SAMPLE_DONOR, SAMPLE_DONATION, "SAMPLE-00000")
    else:
        stub.followup_subject, stub.followup_body = subject_raw, body_raw
        subject, body = render_followup_html_email(stub, SAMPLE_DONOR, date.today() - timedelta(days=45), 45)

    html = render_template("email_preview_render.html", subject=subject, body=body)
    session.close()
    return Response(html, mimetype="text/html")


@bp.route("/email-templates/thank-you/save", methods=["POST"])
@login_required
def save_thank_you_email():
    session = get_session()
    save_thank_you_template(
        session, subject=request.form.get("subject", "").strip(),
        body=request.form.get("body", ""), updated_by=current_user.display_name,
    )
    flash("Thank You Email template saved.", "success")
    session.close()
    return redirect(url_for("main.email_templates", tab="thank-you"))


@bp.route("/email-templates/thank-you/reset", methods=["POST"])
@login_required
def reset_thank_you_email():
    session = get_session()
    reset_email_template_field(session, "thank_you", current_user.display_name)
    flash("Thank You Email reset to its default.", "success")
    session.close()
    return redirect(url_for("main.email_templates", tab="thank-you"))


@bp.route("/email-templates/thank-you/test", methods=["POST"])
@login_required
def test_thank_you_email():
    to_address = request.form.get("test_recipient", "").strip()
    if not to_address:
        flash("Enter an address to send the test to.", "error")
        return redirect(url_for("main.email_templates", tab="thank-you"))
    session = get_session()
    ok, status, detail = send_thank_you_template_test(session, to_address)
    session.close()
    if ok:
        flash(f"Test thank-you email sent to {to_address} (with sample receipt attached).", "success")
    elif status == "not_configured":
        flash("Set up your email account on the Email Settings page first.", "error")
    else:
        flash(f"Test email failed: {detail}", "error")
    return redirect(url_for("main.email_templates", tab="thank-you"))


@bp.route("/email-templates/followup/save", methods=["POST"])
@login_required
def save_followup_email():
    session = get_session()
    save_followup_template(
        session, subject=request.form.get("subject", "").strip(),
        body=request.form.get("body", ""), updated_by=current_user.display_name,
    )
    flash("Follow-Up Email template saved.", "success")
    session.close()
    return redirect(url_for("main.email_templates", tab="followup"))


@bp.route("/email-templates/followup/reset", methods=["POST"])
@login_required
def reset_followup_email():
    session = get_session()
    reset_email_template_field(session, "followup", current_user.display_name)
    flash("Follow-Up Email reset to its default.", "success")
    session.close()
    return redirect(url_for("main.email_templates", tab="followup"))


@bp.route("/email-templates/followup/test", methods=["POST"])
@login_required
def test_followup_email():
    to_address = request.form.get("test_recipient", "").strip()
    if not to_address:
        flash("Enter an address to send the test to.", "error")
        return redirect(url_for("main.email_templates", tab="followup"))
    session = get_session()
    ok, status, detail = send_followup_template_test(session, to_address)
    session.close()
    if ok:
        flash(f"Test follow-up email sent to {to_address}.", "success")
    elif status == "not_configured":
        flash("Set up your email account on the Email Settings page first.", "error")
    else:
        flash(f"Test email failed: {detail}", "error")
    return redirect(url_for("main.email_templates", tab="followup"))


@bp.route("/email-templates/receipt/save", methods=["POST"])
@login_required
def save_receipt_email():
    session = get_session()
    save_receipt_content(
        session, title=request.form.get("receipt_title", "").strip() or "Donation Receipt",
        message=request.form.get("body", ""),
        footer_notes=request.form.get("footer_notes", "").strip(),
        updated_by=current_user.display_name,
    )
    flash("Donation Receipt template saved.", "success")
    session.close()
    return redirect(url_for("main.email_templates", tab="receipt"))


@bp.route("/email-templates/receipt/reset", methods=["POST"])
@login_required
def reset_receipt_email():
    session = get_session()
    reset_email_template_field(session, "receipt", current_user.display_name)
    flash("Donation Receipt reset to its default.", "success")
    session.close()
    return redirect(url_for("main.email_templates", tab="receipt"))


@bp.route("/email-templates/receipt/test", methods=["POST"])
@login_required
def test_receipt_email():
    to_address = request.form.get("test_recipient", "").strip()
    if not to_address:
        flash("Enter an address to send the test to.", "error")
        return redirect(url_for("main.email_templates", tab="receipt"))
    session = get_session()
    ok, status, detail = send_receipt_template_test(session, to_address)
    session.close()
    if ok:
        flash(f"Sample receipt emailed to {to_address}.", "success")
    elif status == "not_configured":
        flash("Set up your email account on the Email Settings page first.", "error")
    else:
        flash(f"Test email failed: {detail}", "error")
    return redirect(url_for("main.email_templates", tab="receipt"))


@bp.route("/email-templates/receipt/sample-pdf")
@login_required
def email_templates_sample_pdf():
    session = get_session()
    templates = get_email_templates(session)
    context = _sample_receipt_preview_context(templates)
    html = render_receipt_html(context)
    pdf_bytes = render_receipt_pdf(html)
    session.close()
    return Response(pdf_bytes, mimetype="application/pdf", headers={
        "Content-Disposition": "inline; filename=sample-receipt.pdf"
    })
