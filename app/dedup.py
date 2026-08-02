"""
Cross-donor duplicate detection.

Donors are first grouped strictly by their source spreadsheet donor_id (see
importer.py) — that's just normalizing formatting noise within a known identity,
not "dedup". This module finds *different* donor_ids that likely refer to the
same real person, and raises a review_flags entry for Jonathan to confirm.
Nothing is merged automatically.
"""
from itertools import combinations

from app.cleaning import normalize_text_key, name_similarity


def _phone_key(phone):
    if not phone:
        return None
    digits = "".join(ch for ch in phone if ch.isdigit())
    return digits[-8:] if len(digits) >= 8 else None


def find_probable_duplicates(donors):
    """
    donors: list of Donor ORM objects (already committed, have .id).
    Returns list of (donor_a, donor_b, reason, confidence) tuples.
    """
    by_email = {}
    by_phone = {}
    for d in donors:
        email_key = normalize_text_key(d.email) if d.email else None
        phone_key = _phone_key(d.phone)
        if email_key:
            by_email.setdefault(email_key, []).append(d)
        if phone_key:
            by_phone.setdefault(phone_key, []).append(d)

    flagged_pairs = set()
    results = []

    def add_result(a, b, reason, confidence):
        pair_key = tuple(sorted((a.id, b.id)))
        if pair_key in flagged_pairs:
            return
        flagged_pairs.add(pair_key)
        results.append((a, b, reason, confidence))

    for email_key, group in by_email.items():
        if len(group) > 1:
            for a, b in combinations(group, 2):
                add_result(a, b, f"Same email address ({email_key})", "high")

    for phone_key, group in by_phone.items():
        if len(group) > 1:
            for a, b in combinations(group, 2):
                add_result(a, b, f"Same phone number (…{phone_key})", "high")

    # Lower-confidence pass: very similar names with no shared email/phone at all.
    no_contact = [d for d in donors if not d.email and not d.phone]
    for a, b in combinations(no_contact, 2):
        score = name_similarity(a.display_name, b.display_name)
        if score >= 92:
            add_result(a, b, f"Very similar name, no email/phone to confirm ({score:.0f}% match)", "low")

    return results
