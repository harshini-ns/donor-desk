import os
from datetime import datetime

from sqlalchemy import (
    create_engine, Column, Integer, String, Float, Date, DateTime, Text, ForeignKey, LargeBinary
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SQLITE_PATH = os.path.join(BASE_DIR, "data", "donor_desk.db")
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DEFAULT_SQLITE_PATH}")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

Base = declarative_base()


class Donor(Base):
    __tablename__ = "donors"

    id = Column(Integer, primary_key=True)
    source_donor_id = Column(String, nullable=True)  # first-seen donor_id from spreadsheet
    display_name = Column(String, nullable=False)
    email = Column(String, nullable=True)
    phone = Column(String, nullable=True)
    donor_type = Column(String, nullable=True)  # monthly / one-off / corporate
    created_at = Column(DateTime, default=datetime.utcnow)
    last_reengagement_sent_at = Column(DateTime, nullable=True)  # 30-day cooldown between nudges

    donations = relationship("Donation", back_populates="donor")


class Donation(Base):
    __tablename__ = "donations"

    id = Column(Integer, primary_key=True)
    donor_id = Column(Integer, ForeignKey("donors.id"), nullable=False)

    raw_source_donor_id = Column(String, nullable=True)
    raw_full_name = Column(String, nullable=True)
    raw_phone = Column(String, nullable=True)
    raw_email = Column(String, nullable=True)

    amount = Column(Float, nullable=True)
    currency = Column(String, nullable=True)
    amount_sgd = Column(Float, nullable=True)

    donation_date = Column(Date, nullable=True)

    campaign_raw = Column(String, nullable=True)
    campaign_canonical = Column(String, nullable=True)

    donor_type = Column(String, nullable=True)
    thanked_at = Column(Date, nullable=True)
    receipt_sent_at = Column(DateTime, nullable=True)  # separate from thanked_at — its own send/dedup step
    notes = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    donor = relationship("Donor", back_populates="donations")


class ReviewFlag(Base):
    __tablename__ = "review_flags"

    id = Column(Integer, primary_key=True)
    flag_type = Column(String, nullable=False)  # missing_field / probable_duplicate / anomalous_amount / invalid_email
    severity = Column(String, default="medium")  # low / medium / high
    donation_id = Column(Integer, ForeignKey("donations.id"), nullable=True)
    donor_id = Column(Integer, ForeignKey("donors.id"), nullable=True)
    donor_id_2 = Column(Integer, ForeignKey("donors.id"), nullable=True)  # for duplicate-pair flags
    reason = Column(Text, nullable=False)
    status = Column(String, default="open")  # open / confirmed / ignored
    created_at = Column(DateTime, default=datetime.utcnow)


class CampaignAlias(Base):
    __tablename__ = "campaign_aliases"

    id = Column(Integer, primary_key=True)
    raw_text_normalized = Column(String, unique=True, nullable=False)
    canonical_name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class AdminUser(Base):
    """Administrator account. Passwords are never stored in plaintext — see
    scripts/create_admin.py, which hashes via werkzeug (industry-standard,
    salted, currently scrypt by default)."""
    __tablename__ = "admin_users"

    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, nullable=False)
    password_hash = Column(String, nullable=False)
    display_name = Column(String, nullable=False)
    role = Column(String, default="Administrator")
    avatar_url = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    # Flask-Login's UserMixin API, implemented directly rather than as a mixin
    # to keep this a plain SQLAlchemy model (mixin + declarative metaclass can
    # conflict depending on SQLAlchemy version).
    @property
    def is_authenticated(self):
        return True

    @property
    def is_active(self):
        return True

    @property
    def is_anonymous(self):
        return False

    def get_id(self):
        return str(self.id)

    @property
    def initials(self):
        parts = self.display_name.split()
        letters = "".join(p[0] for p in parts[:2] if p)
        return (letters or self.username[:2]).upper()


class EmailSettings(Base):
    """
    Singleton row (always id=1) holding Jonathan's chosen outgoing email
    account. smtp_password_encrypted is Fernet-encrypted (see crypto.py) —
    never stored or displayed in plaintext.
    """
    __tablename__ = "email_settings"

    id = Column(Integer, primary_key=True)
    smtp_host = Column(String, nullable=True)
    smtp_port = Column(Integer, default=587)
    smtp_username = Column(String, nullable=True)
    smtp_password_encrypted = Column(String, nullable=True)
    use_tls = Column(String, default="1")  # "1"/"0" — Boolean kept simple across sqlite/postgres
    from_email = Column(String, nullable=True)
    from_name = Column(String, default="Harbour Lights")
    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @property
    def is_configured(self):
        return bool(self.smtp_host and self.smtp_username and self.smtp_password_encrypted and self.from_email)


class EmailLog(Base):
    """Audit trail of every thank-you / receipt / re-engagement email attempted
    — sent or not. donation_id is nullable because re-engagement emails are a
    donor-level action, not tied to any one donation."""
    __tablename__ = "email_log"

    id = Column(Integer, primary_key=True)
    donation_id = Column(Integer, ForeignKey("donations.id"), nullable=True)
    donor_id = Column(Integer, ForeignKey("donors.id"), nullable=False)
    email_type = Column(String, nullable=False)  # thank_you_receipt / receipt_pdf / reengagement
    recipient = Column(String, nullable=True)
    subject = Column(String, nullable=True)
    status = Column(String, nullable=False)  # sent / failed / skipped_no_email
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    reviewed_at = Column(DateTime, nullable=True)  # set when Jonathan acknowledges this on the Notifications page
    reviewed_by = Column(String, nullable=True)


class ReengagementReminder(Base):
    """
    An in-app task for Jonathan — not an email to him. A re-engagement email
    to a donor is a low-effort nudge; a lapsed donor often deserves an actual
    phone call, which nothing in this app can place for him. This is a
    visible to-do on the Lapsed Donors page so that follow-up doesn't rely on
    him remembering, or on an email to himself getting buried in his inbox.
    """
    __tablename__ = "reengagement_reminders"

    id = Column(Integer, primary_key=True)
    donor_id = Column(Integer, ForeignKey("donors.id"), nullable=False)
    note = Column(String, nullable=False)
    due_date = Column(Date, nullable=False)
    status = Column(String, default="open")  # open / done
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)

    donor = relationship("Donor")


class ImportRecord(Base):
    """
    Audit trail of every spreadsheet Jonathan has uploaded — the raw file
    itself (bytes, same reasoning as EmailTemplates' images: DB blob, not
    the ephemeral Vercel filesystem or a new S3 dependency), plus a snapshot
    of what the import did, so he can see history and re-download an
    original file without digging through his own folders.
    """
    __tablename__ = "import_records"

    id = Column(Integer, primary_key=True)
    filename = Column(String, nullable=False)
    file_data = Column(LargeBinary, nullable=False)
    file_size = Column(Integer, nullable=False)
    full_reset = Column(String, default="0")  # "1"/"0"

    donors_total = Column(Integer, nullable=True)
    donations_total = Column(Integer, nullable=True)
    new_donors = Column(Integer, nullable=True)
    new_donations = Column(Integer, nullable=True)
    updated_donations = Column(Integer, nullable=True)
    flags_open = Column(Integer, nullable=True)

    uploaded_by = Column(String, nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)


DEFAULT_THANK_YOU_SUBJECT = "Thank you for your generous gift, {{donor_name}}!"
DEFAULT_THANK_YOU_BODY = (
    "<p>Dear {{donor_name}},</p>"
    "<p>On behalf of everyone at {{organization_name}}, thank you for your gift of {{donation_amount}} "
    "on {{donation_date}}. Your support directly helps us provide emergency financial aid, food packs, "
    "and assistance to low-income families in our community.</p>"
    "<p>Your official donation receipt ({{receipt_number}}) is attached to this email.</p>"
    "<p>With gratitude,<br>The {{organization_name}} Team</p>"
)
DEFAULT_FOLLOWUP_SUBJECT = "We've missed you, {{donor_name}}"
DEFAULT_FOLLOWUP_BODY = (
    "<p>Dear {{donor_name}},</p>"
    "<p>It's been a little while since your last gift to {{organization_name}} on {{last_gift_date}}, "
    "and we wanted to check in. If your circumstances have changed or now isn't the right time, no "
    "explanation is needed — we're simply grateful for the support you've already given.</p>"
    "<p>If you'd like to continue giving, or have any questions, just reply to this email — we'd love to hear from you.</p>"
    "<p>With gratitude,<br>The {{organization_name}} Team</p>"
)
DEFAULT_RECEIPT_MESSAGE = (
    "<p>Dear {{donor_name}}, thank you for your generous contribution of {{donation_amount}}. "
    "Your support helps {{organization_name}} provide emergency financial aid, food packs, "
    "and assistance to low-income families in our community.</p>"
)


class EmailTemplates(Base):
    """
    Singleton row (always id=1) — every piece of donor-facing email content
    Jonathan can edit without a code change: shared organization branding,
    plus three independent templates (thank-you, follow-up/re-engagement,
    donation receipt). Body fields hold HTML (rich-text editor output).
    {{token}} placeholders are substituted by plain string replacement (see
    app/email_service.py:apply_placeholders) — never real template-engine
    rendering of this content, since it's user-authored HTML from a rich
    text editor and letting arbitrary template syntax execute against that
    would be an injection risk.

    Images are stored as bytes directly in the DB (not the filesystem, which
    is ephemeral on Vercel, and not S3, to avoid adding a new piece of
    infrastructure for a handful of small images).
    """
    __tablename__ = "email_templates"

    id = Column(Integer, primary_key=True)

    # Shared organization branding — used by all three templates below.
    organization_name = Column(String, default="Harbour Lights")
    administrator_name = Column(String, default="Jonathan")
    organization_address = Column(Text, default="123 Harbour Lights, Singapore 123456")
    organization_contact = Column(String, default="contact@harbourlights.org  |  +65 6123 4567")
    logo_image = Column(LargeBinary, nullable=True)
    logo_mime = Column(String, nullable=True)
    signature_image = Column(LargeBinary, nullable=True)
    signature_mime = Column(String, nullable=True)
    stamp_image = Column(LargeBinary, nullable=True)
    stamp_mime = Column(String, nullable=True)

    # Thank-you email (sent with the PDF receipt attached).
    thank_you_subject = Column(String, default=DEFAULT_THANK_YOU_SUBJECT)
    thank_you_body = Column(Text, default=DEFAULT_THANK_YOU_BODY)

    # Follow-up / re-engagement email (lapsed donors).
    followup_subject = Column(String, default=DEFAULT_FOLLOWUP_SUBJECT)
    followup_body = Column(Text, default=DEFAULT_FOLLOWUP_BODY)

    # Donation receipt (the PDF document itself).
    receipt_title = Column(String, default="Donation Receipt")
    receipt_message = Column(Text, default=DEFAULT_RECEIPT_MESSAGE)
    footer_notes = Column(Text, default="This receipt is computer-generated and does not require a physical signature to be valid.")

    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class DonorAlias(Base):
    """
    Records that a source spreadsheet donor_id used to point to its own Donor
    row, but was merged into another one (see actions.merge_donors). Without
    this, re-importing the spreadsheet would recreate the just-merged duplicate,
    since its original donor_id would no longer match any existing Donor.
    """
    __tablename__ = "donor_aliases"

    id = Column(Integer, primary_key=True)
    source_donor_id = Column(String, unique=True, nullable=False)
    canonical_donor_id = Column(Integer, ForeignKey("donors.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


def init_db():
    os.makedirs(os.path.dirname(DEFAULT_SQLITE_PATH), exist_ok=True)
    Base.metadata.create_all(engine)


def get_session():
    return SessionLocal()


def get_email_settings(session):
    return session.query(EmailSettings).filter_by(id=1).first()


def get_email_templates(session):
    """Fetch the singleton templates row, creating it with defaults on first use."""
    templates = session.query(EmailTemplates).filter_by(id=1).first()
    if not templates:
        templates = EmailTemplates(id=1)
        session.add(templates)
        session.commit()
    return templates
