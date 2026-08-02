"""
The four "Jonathan" views: donors needing follow-up, needs-thank-you, top donors, campaign totals.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from app.db import Donor, Donation, ReviewFlag, ReengagementReminder, EmailLog, get_session

FOLLOWUP_THRESHOLD_DAYS = 30
REENGAGEMENT_COOLDOWN_DAYS = 30

# Which EmailLog outcomes are worth surfacing on the Notifications page.
# "sent" and "already_thanked"-type no-ops aren't failures; "skipped_missing_data"
# is a data-entry problem already flagged on the Data Quality page, not a
# delivery failure, so it's left out here to avoid showing the same issue twice.
NOTIFICATION_STATUSES = {"failed", "not_configured", "skipped_no_email"}


def classify_email_failure(status: str, detail: str) -> dict:
    """
    Turns the raw status/detail already captured in EmailLog (real smtplib
    exception text, or our own "no email on file" message — never fabricated)
    into a notification Jonathan can act on: a short reason, whether resending
    is likely to help, and a concrete call-to-action.

    Donor Desk has no background job queue, so nothing here is ever retried
    automatically — every outcome below requires Jonathan to take an action,
    even when that action is just clicking "Resend."
    """
    text = (detail or "").lower()

    if status == "skipped_no_email":
        return {
            "code": "no_email_on_file",
            "label": "No email on file",
            "action_kind": "call_donor",
            "action_text": ("Unable to deliver — this donor has no email address on file. Please contact "
                             "the donor by phone to explain the issue and personally thank them for their donation."),
        }
    if status == "not_configured":
        return {
            "code": "not_configured",
            "label": "Email account not configured",
            "action_kind": "fix_settings",
            "action_text": "No SMTP account is set up yet. Configure one on the Email Settings page, then resend.",
        }
    if "authentication" in text:
        return {
            "code": "smtp_auth_error",
            "label": "SMTP authentication error",
            "action_kind": "fix_settings",
            "action_text": ("Your email account rejected the login (this is your SMTP setup, not the donor's "
                             "address). Check the username/app password on the Email Settings page, then resend."),
        }
    if any(kw in text for kw in ("refused", "550", "does not exist", "user unknown", "no such user")):
        return {
            "code": "invalid_address",
            "label": "Invalid or rejected address",
            "action_kind": "call_donor",
            "action_text": ("Unable to deliver the thank-you email to this donor — their address appears "
                             "invalid or was rejected by the mail server. Please contact the donor by phone "
                             "to explain the issue and personally thank them for their donation."),
        }
    if any(kw in text for kw in ("mailbox full", "quota", "552")):
        return {
            "code": "mailbox_full",
            "label": "Mailbox full",
            "action_kind": "resend",
            "action_text": ("The donor's mailbox is full and couldn't accept the email. Try resending in a "
                             "few days — if it keeps failing, contact the donor by phone in the meantime."),
        }
    if any(kw in text for kw in ("rate", "too many", "421", "throttle")):
        return {
            "code": "rate_limited",
            "label": "Rate limit exceeded",
            "action_kind": "resend",
            "action_text": "Your email provider temporarily throttled sending. Wait a few minutes, then resend.",
        }
    if any(kw in text for kw in ("connection", "timed out", "timeout", "disconnected", "could not connect")):
        return {
            "code": "connection_error",
            "label": "Connection error",
            "action_kind": "resend",
            "action_text": ("A temporary network or SMTP connection problem prevented delivery. This usually "
                             "succeeds on retry — resend when convenient."),
        }
    return {
        "code": "smtp_error",
        "label": "Delivery error",
        "action_kind": "call_donor",
        "action_text": ("Unable to deliver the email to this donor. Please contact the donor by phone to "
                         "explain the issue and personally thank them for their donation."),
    }


def get_donors_needing_followup(session=None, today: date = None, threshold_days: int = FOLLOWUP_THRESHOLD_DAYS):
    """
    Every donor — monthly, one-off, corporate, doesn't matter — whose most
    recent gift was threshold_days or more ago. One simple rule replaces what
    used to be two separate, differently-thresholded lists (a dynamic
    per-donor interval for monthly givers, a fixed 90 days for one-time
    givers): any donor can go quiet, and 30 days without a follow-up is
    30 days too many either way.
    """
    own_session = session is None
    session = session or get_session()
    today = today or date.today()

    donations_by_donor = defaultdict(list)
    for donation in session.query(Donation).filter(Donation.donation_date.isnot(None)).all():
        donations_by_donor[donation.donor_id].append(donation)

    results = []
    for donor_id, donations in donations_by_donor.items():
        donor = session.get(Donor, donor_id)
        dates = sorted(d.donation_date for d in donations)
        last_gift = dates[-1]
        days_since = (today - last_gift).days
        if days_since < threshold_days:
            continue

        on_cooldown = False
        if donor.last_reengagement_sent_at:
            days_since_reengagement = (datetime.utcnow() - donor.last_reengagement_sent_at).days
            on_cooldown = days_since_reengagement < REENGAGEMENT_COOLDOWN_DAYS

        results.append({
            "donor": donor,
            "last_gift_date": last_gift,
            "days_since": days_since,
            "total_gifts": len(dates),
            "donor_type": donor.donor_type,
            "on_cooldown": on_cooldown,
            "last_reengagement_sent_at": donor.last_reengagement_sent_at,
        })

    results.sort(key=lambda r: r["days_since"], reverse=True)
    if own_session:
        session.close()
    return results


def get_open_reminders(session=None, limit: int = 30):
    own_session = session is None
    session = session or get_session()

    rows = (
        session.query(ReengagementReminder)
        .options(joinedload(ReengagementReminder.donor))
        .filter(ReengagementReminder.status == "open")
        .order_by(ReengagementReminder.due_date.asc())
        .limit(limit)
        .all()
    )
    if own_session:
        session.close()
    return rows


def get_needs_thank_you(session=None):
    own_session = session is None
    session = session or get_session()

    rows = (
        session.query(Donation)
        .options(joinedload(Donation.donor))
        .filter(Donation.thanked_at.is_(None))
        .order_by(Donation.donation_date.desc())
        .all()
    )
    if own_session:
        session.close()
    return rows


def get_thanked_awaiting_receipt(session=None):
    """Thanked, but the separate receipt-sending step hasn't happened yet."""
    own_session = session is None
    session = session or get_session()

    rows = (
        session.query(Donation)
        .options(joinedload(Donation.donor))
        .filter(Donation.thanked_at.isnot(None), Donation.receipt_sent_at.is_(None))
        .order_by(Donation.thanked_at.desc())
        .all()
    )
    if own_session:
        session.close()
    return rows


def get_receipts_sent(session=None, limit=15):
    own_session = session is None
    session = session or get_session()

    rows = (
        session.query(Donation)
        .options(joinedload(Donation.donor))
        .filter(Donation.receipt_sent_at.isnot(None))
        .order_by(Donation.receipt_sent_at.desc())
        .limit(limit)
        .all()
    )
    if own_session:
        session.close()
    return rows


def get_thanked_donations(session=None, limit=20):
    """Every already-thanked donation, most recent first — the pool "Thank
    Again" (an explicit resend) can act on, regardless of whether a receipt
    was ever attached to that original thank-you."""
    own_session = session is None
    session = session or get_session()

    rows = (
        session.query(Donation)
        .options(joinedload(Donation.donor))
        .filter(Donation.thanked_at.isnot(None))
        .order_by(Donation.thanked_at.desc())
        .limit(limit)
        .all()
    )
    if own_session:
        session.close()
    return rows


def get_top_donors(session=None, year: int = None, limit: int = 20):
    own_session = session is None
    session = session or get_session()

    donations_by_donor = defaultdict(float)
    names = {}
    for donation in session.query(Donation).filter(Donation.amount_sgd.isnot(None)).all():
        if year and (not donation.donation_date or donation.donation_date.year != year):
            continue
        donations_by_donor[donation.donor_id] += donation.amount_sgd
        names[donation.donor_id] = donation.donor.display_name

    ranked = sorted(donations_by_donor.items(), key=lambda kv: kv[1], reverse=True)[:limit]
    results = [{"donor_id": did, "name": names[did], "total_sgd": round(total, 2)} for did, total in ranked]
    if own_session:
        session.close()
    return results


def get_campaign_totals(session=None, year: int = None):
    own_session = session is None
    session = session or get_session()

    totals = defaultdict(float)
    counts = defaultdict(int)
    for donation in session.query(Donation).filter(Donation.amount_sgd.isnot(None)).all():
        if year and (not donation.donation_date or donation.donation_date.year != year):
            continue
        key = donation.campaign_canonical or "General / Recurring"
        totals[key] += donation.amount_sgd
        counts[key] += 1

    results = [
        {"campaign": k, "total_sgd": round(v, 2), "gift_count": counts[k]}
        for k, v in sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    ]
    if own_session:
        session.close()
    return results


def get_open_review_flags(session=None):
    own_session = session is None
    session = session or get_session()
    rows = (
        session.query(ReviewFlag)
        .filter(ReviewFlag.status == "open")
        .order_by(ReviewFlag.severity.desc(), ReviewFlag.created_at.desc())
        .all()
    )
    if own_session:
        session.close()
    return rows


def get_dashboard_summary(session=None):
    own_session = session is None
    session = session or get_session()

    total_donors = session.query(func.count(Donor.id)).scalar()
    total_raised = session.query(func.sum(Donation.amount_sgd)).scalar() or 0
    open_flags = session.query(func.count(ReviewFlag.id)).filter(ReviewFlag.status == "open").scalar()
    needs_thanks = session.query(func.count(Donation.id)).filter(Donation.thanked_at.is_(None)).scalar()
    lapsed_count = len(get_donors_needing_followup(session))

    summary = {
        "total_donors": total_donors,
        "total_raised_sgd": round(total_raised, 2),
        "open_flags": open_flags,
        "needs_thanks": needs_thanks,
        "lapsed_count": lapsed_count,
    }
    if own_session:
        session.close()
    return summary


def get_notification_count(session=None):
    own_session = session is None
    session = session or get_session()
    count = (
        session.query(func.count(EmailLog.id))
        .filter(EmailLog.status.in_(NOTIFICATION_STATUSES), EmailLog.reviewed_at.is_(None))
        .scalar()
    )
    if own_session:
        session.close()
    return count


def get_notifications(session=None, include_reviewed=False, limit=100):
    """Delivery-failure entries from EmailLog, each paired with its donor and
    a classify_email_failure() verdict — this is the Notifications page's
    entire data source, no separate table of its own."""
    own_session = session is None
    session = session or get_session()

    query = session.query(EmailLog).filter(EmailLog.status.in_(NOTIFICATION_STATUSES))
    if not include_reviewed:
        query = query.filter(EmailLog.reviewed_at.is_(None))
    rows = query.order_by(EmailLog.created_at.desc()).limit(limit).all()

    donors_by_id = {d.id: d for d in session.query(Donor).all()}
    results = []
    for log in rows:
        verdict = classify_email_failure(log.status, log.detail)
        results.append({
            "log": log,
            "donor": donors_by_id.get(log.donor_id),
            **verdict,
        })
    if own_session:
        session.close()
    return results


def get_sidebar_badges(session=None):
    """Small, cheap counts shown next to each module link in the main
    sidebar — reuses get_dashboard_summary's queries rather than duplicating them."""
    own_session = session is None
    session = session or get_session()
    summary = get_dashboard_summary(session)
    notifications_count = get_notification_count(session)
    if own_session:
        session.close()
    return {
        "flags_count": summary["open_flags"],
        "lapsed_count": summary["lapsed_count"],
        "unthanked_count": summary["needs_thanks"],
        "notifications_count": notifications_count,
    }
