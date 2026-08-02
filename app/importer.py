"""
Import pipeline: raw spreadsheet -> cleaned Donor/Donation rows + review flags.

Grouping rule: rows sharing the same source donor_id become one Donor (that's
just consolidating formatting noise within a known identity — casing, phone
as a number vs a string, etc). Rows with no donor_id each become their own
placeholder donor and are flagged. Cross-donor_id duplicates are detected
separately in dedup.py and only ever *suggested*, never auto-merged.

Default mode is UPSERT: re-importing an updated spreadsheet adds new donation
rows and updates changed ones, but never wipes Jonathan's manual work (thank-you
marks, confirmed merges, dismissed flags). A full `reset=True` wipe is available
as an explicit escape hatch (used by the local seed script, and an opt-in
checkbox on the Import page) for starting over from scratch.
"""
import statistics
from collections import Counter, defaultdict

import pandas as pd

from app.db import Donor, Donation, ReviewFlag, CampaignAlias, DonorAlias, get_session
from app.cleaning import (
    parse_date_value, parse_amount_value, normalize_currency_value, convert_to_sgd,
    normalize_phone_value, normalize_email_value, is_valid_email,
    canonicalize_campaign, CAMPAIGN_SEED_ALIASES,
)
from app.dedup import find_probable_duplicates


def _most_common(values):
    values = [v for v in values if v not in (None, "")]
    if not values:
        return None
    return Counter(values).most_common(1)[0][0]


def _best_phone(raw_phones):
    """Prefer a nicely formatted '+65 ...' string over a bare numeric-looking one."""
    formatted = [normalize_phone_value(p) for p in raw_phones if p not in (None, "")]
    formatted = [f for f in formatted if f]
    pretty = [f for f in formatted if f.startswith("+")]
    return _most_common(pretty) or _most_common(formatted)


def _flag_exists(session, flag_type, donation_id=None, donor_id=None, donor_id_2=None):
    """Check for ANY existing flag (open/confirmed/ignored) matching these targets —
    used to avoid re-raising something Jonathan already reviewed and resolved."""
    q = session.query(ReviewFlag).filter_by(flag_type=flag_type)
    if donation_id is not None:
        q = q.filter_by(donation_id=donation_id)
    if donor_id is not None and donor_id_2 is not None:
        q = q.filter(
            ((ReviewFlag.donor_id == donor_id) & (ReviewFlag.donor_id_2 == donor_id_2))
            | ((ReviewFlag.donor_id == donor_id_2) & (ReviewFlag.donor_id_2 == donor_id))
        )
    elif donor_id is not None:
        q = q.filter_by(donor_id=donor_id, donation_id=None)
    return session.query(q.exists()).scalar()


def run_import(xlsx_path: str, reset: bool = False):
    session = get_session()

    if reset:
        session.query(ReviewFlag).delete()
        session.query(Donation).delete()
        session.query(Donor).delete()
        session.query(CampaignAlias).delete()
        session.commit()

    df = pd.read_excel(xlsx_path)
    df = df.where(pd.notnull(df), None)

    # Load campaign alias lookup: prior learned mappings (from DB) take precedence,
    # falling back to the seed list only on a fresh/empty database.
    alias_lookup = {a.raw_text_normalized: a.canonical_name for a in session.query(CampaignAlias).all()}
    if not alias_lookup:
        alias_lookup = dict(CAMPAIGN_SEED_ALIASES)
    known_alias_keys = set(alias_lookup.keys())

    # --- Group rows by source donor_id (None-id rows are each standalone/new every import) ---
    groups = defaultdict(list)
    noid_counter = 0
    for _, row in df.iterrows():
        source_id = row.get("donor_id")
        if source_id in (None, ""):
            noid_counter += 1
            source_id = f"__NOID_{noid_counter}"
        groups[str(source_id)].append(row)

    existing_donors = {d.source_donor_id: d for d in session.query(Donor).all() if d.source_donor_id}
    # Merged-away donor_ids resolve to the donor they were merged into, so a
    # re-import doesn't recreate a duplicate that Jonathan already confirmed away.
    for alias in session.query(DonorAlias).all():
        existing_donors[alias.source_donor_id] = session.get(Donor, alias.canonical_donor_id)

    # Pass 1: resolve every group to a donor (existing, alias-redirected, or brand
    # new), and collect ALL of this upload's rows per *actual* donor.id — a merge
    # can mean two different groups (e.g. D007 and the merged-away D033) resolve
    # to the same donor, and its identity must be computed from their combined
    # rows once, not recomputed separately per group (the second pass would win
    # with a skewed, partial sample).
    donor_by_group_key = {}
    new_rows_by_donor_id = defaultdict(list)
    new_donor_count = 0

    for source_id, rows in groups.items():
        is_placeholder = source_id.startswith("__NOID_")
        real_source_id = None if is_placeholder else source_id
        donor = None if is_placeholder else existing_donors.get(real_source_id)

        if not donor:
            donor = Donor(source_donor_id=real_source_id, display_name="Unknown")
            session.add(donor)
            session.flush()
            new_donor_count += 1

            if real_source_id is None:
                session.add(ReviewFlag(
                    flag_type="missing_field", severity="high", donor_id=donor.id,
                    reason=f"No donor_id in source data for '{donor.display_name}' — assigned a placeholder.",
                ))

        donor_by_group_key[source_id] = donor
        new_rows_by_donor_id[donor.id].extend(rows)

    session.flush()

    # Pass 2: recompute canonical name/email/phone/type once per distinct donor,
    # from its full history (existing stored raw values + this upload's rows).
    for donor_id, rows in new_rows_by_donor_id.items():
        donor = session.get(Donor, donor_id)
        existing_raw_rows = (
            session.query(Donation.raw_full_name, Donation.raw_email, Donation.raw_phone, Donation.donor_type)
            .filter_by(donor_id=donor_id).all()
        )
        names = [r.get("full_name") for r in rows] + [r[0] for r in existing_raw_rows]
        emails = [normalize_email_value(r.get("email")) for r in rows] + [normalize_email_value(r[1]) for r in existing_raw_rows]
        phones = [r.get("phone") for r in rows] + [r[2] for r in existing_raw_rows]
        donor_types = [r.get("donor_type") for r in rows] + [r[3] for r in existing_raw_rows]

        donor.display_name = _most_common(names) or donor.display_name or "Unknown"
        donor.email = _most_common(emails) or donor.email
        donor.phone = _best_phone(phones) or donor.phone
        donor.donor_type = _most_common(donor_types) or donor.donor_type

    session.commit()

    # --- Build/update donation rows ---
    # Natural key for matching an existing row: (donor, donation_date) — the source
    # data has at most one gift per donor per date, so this is enough to detect
    # "already imported" vs "new" without a stable per-row spreadsheet ID.
    new_donation_ids = []
    updated_donation_count = 0
    touched_donation_ids = []

    for source_id, rows in groups.items():
        donor = donor_by_group_key[source_id]
        for row in rows:
            amount = parse_amount_value(row.get("amount"))
            currency = normalize_currency_value(row.get("currency"))
            amount_sgd = convert_to_sgd(amount, currency)
            campaign_raw = row.get("campaign")
            campaign_canonical = canonicalize_campaign(campaign_raw, alias_lookup)
            donation_date = parse_date_value(row.get("donation_date"))
            thanked_at = parse_date_value(row.get("thanked"))
            email = normalize_email_value(row.get("email"))

            # Natural key is (donor, date). For the rare row missing a date, fall back
            # to matching the donor's existing undated donation, if there is exactly
            # one — otherwise it's treated as new (can't reliably dedupe with no key).
            if donation_date is not None:
                existing_donation = (
                    session.query(Donation)
                    .filter_by(donor_id=donor.id, donation_date=donation_date)
                    .first()
                )
            else:
                undated = session.query(Donation).filter_by(donor_id=donor.id, donation_date=None).all()
                existing_donation = undated[0] if len(undated) == 1 else None

            if existing_donation:
                d = existing_donation
                d.amount = amount if amount is not None else d.amount
                d.currency = currency or d.currency
                d.amount_sgd = amount_sgd if amount_sgd is not None else d.amount_sgd
                d.campaign_raw = campaign_raw or d.campaign_raw
                d.campaign_canonical = campaign_canonical or d.campaign_canonical
                d.notes = row.get("notes") or d.notes
                # Never clobber a thank-you Jonathan already marked in the app with a blank cell.
                d.thanked_at = thanked_at or d.thanked_at
                updated_donation_count += 1
                touched_donation_ids.append((d.id, False))
            else:
                d = Donation(
                    donor_id=donor.id,
                    raw_source_donor_id=str(row.get("donor_id")) if row.get("donor_id") else None,
                    raw_full_name=row.get("full_name"),
                    raw_phone=str(row.get("phone")) if row.get("phone") else None,
                    raw_email=row.get("email"),
                    amount=amount,
                    currency=currency,
                    amount_sgd=amount_sgd,
                    donation_date=donation_date,
                    campaign_raw=campaign_raw,
                    campaign_canonical=campaign_canonical,
                    donor_type=row.get("donor_type"),
                    thanked_at=thanked_at,
                    notes=row.get("notes"),
                )
                session.add(d)
                session.flush()
                new_donation_ids.append(d.id)
                touched_donation_ids.append((d.id, True))

    session.commit()

    # --- Trust-the-data flags: only raised for genuinely new rows, so previously
    # dismissed flags on existing rows aren't silently recreated. ---
    for donation_id, is_new in touched_donation_ids:
        if not is_new:
            continue
        d = session.get(Donation, donation_id)
        missing = []
        if not d.raw_email:
            missing.append("email")
        if not d.raw_phone:
            missing.append("phone")
        if d.amount is None:
            missing.append("amount")
        if d.donation_date is None:
            missing.append("donation date")
        if missing and d.donor.display_name != "Anonymous":
            session.add(ReviewFlag(
                flag_type="missing_field", severity="medium", donation_id=d.id, donor_id=d.donor_id,
                reason=f"Missing {', '.join(missing)} on this donation record.",
            ))

        email = normalize_email_value(d.raw_email)
        if email and not is_valid_email(email):
            session.add(ReviewFlag(
                flag_type="invalid_email", severity="medium", donation_id=d.id, donor_id=d.donor_id,
                reason=f"Email '{email}' doesn't look valid (missing @ or domain).",
            ))
    session.commit()

    # --- Anomalous amount detection (simple IQR on SGD-normalized amounts, recomputed
    # over the full current dataset — but only inserted if this exact donation has
    # never been flagged for this before, so a dismissed flag doesn't reappear). ---
    all_amounts_sgd = [
        (d.id, d.donor_id, d.amount_sgd)
        for d in session.query(Donation).filter(Donation.amount_sgd.isnot(None)).all()
    ]
    if len(all_amounts_sgd) >= 4:
        values = sorted(v for _, _, v in all_amounts_sgd)
        q1 = statistics.median(values[: len(values) // 2])
        q3 = statistics.median(values[(len(values) + 1) // 2:])
        iqr = q3 - q1
        upper_bound = q3 + 3 * iqr if iqr > 0 else q3 * 3

        for donation_id, donor_id, amount_sgd in all_amounts_sgd:
            if amount_sgd > upper_bound and not _flag_exists(session, "anomalous_amount", donation_id=donation_id):
                session.add(ReviewFlag(
                    flag_type="anomalous_amount", severity="low", donation_id=donation_id, donor_id=donor_id,
                    reason=f"Amount (S${amount_sgd:,.2f}) is unusually high compared to other donations — "
                           f"worth a quick sanity check, may be legitimate (e.g. corporate gift).",
                ))
    session.commit()

    # --- Probable duplicate donors — skip pairs Jonathan has already reviewed (in any status). ---
    all_donors = session.query(Donor).all()
    for donor_a, donor_b, reason, confidence in find_probable_duplicates(all_donors):
        if _flag_exists(session, "probable_duplicate", donor_id=donor_a.id, donor_id_2=donor_b.id):
            continue
        session.add(ReviewFlag(
            flag_type="probable_duplicate",
            severity="high" if confidence == "high" else "low",
            donor_id=donor_a.id,
            donor_id_2=donor_b.id,
            reason=f"'{donor_a.display_name}' ({donor_a.source_donor_id}) and "
                   f"'{donor_b.display_name}' ({donor_b.source_donor_id}) — {reason}.",
        ))
    session.commit()

    # --- Persist newly-learned campaign aliases only (existing ones untouched). ---
    for normalized_key, canonical in alias_lookup.items():
        if normalized_key == "" or normalized_key in known_alias_keys:
            continue
        session.add(CampaignAlias(raw_text_normalized=normalized_key, canonical_name=canonical))
    session.commit()

    total_donors = session.query(Donor).count()
    total_donations = session.query(Donation).count()
    new_flags = session.query(ReviewFlag).filter_by(status="open").count()
    session.close()

    return {
        "donors": total_donors,
        "new_donors": new_donor_count,
        "donations": total_donations,
        "new_donations": len(new_donation_ids),
        "updated_donations": updated_donation_count,
        "flags": new_flags,
    }
