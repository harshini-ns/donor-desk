"""
Cleaning / normalization pipeline for the Harbour Lights donation export.

Design principle: normalize and flag, never silently discard or auto-merge
across different source donor_ids. Jonathan confirms anything ambiguous.
"""
import re
from datetime import datetime, date

import pandas as pd
from dateutil import parser as dateparser
from rapidfuzz import fuzz

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Static FX rates to SGD, documented simplification (not a live rate feed).
FX_TO_SGD = {
    "SGD": 1.0,
    "MYR": 0.30,   # approx MYR -> SGD
    "USD": 1.35,   # approx USD -> SGD
}

# Seed campaign canonicalization — extend via campaign_aliases table at runtime.
CAMPAIGN_SEED_ALIASES = {
    "year end 2025": "Year End 2025",
    "ye2025": "Year End 2025",
    "building fund": "Building Fund",
    "ramadan": "Ramadan Appeal 2026",
    "ramadan appeal 2026": "Ramadan Appeal 2026",
    "mid year": "Mid-Year Appeal",
    "mid year appeal": "Mid-Year Appeal",
    "": "General / Recurring",
}


def normalize_text_key(value: str) -> str:
    if value is None:
        return ""
    value = str(value).lower().strip()
    value = re.sub(r"[\-_/]+", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def parse_date_value(value):
    """Handle both real datetime objects (from Excel date cells) and free-text strings."""
    if value is None or value == "" or (pd.api.types.is_scalar(value) and pd.isna(value)):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return dateparser.parse(str(value), dayfirst=False, fuzzy=True).date()
    except (ValueError, OverflowError):
        return None


def parse_amount_value(value):
    """Strip $ signs / commas / whitespace, return float or None."""
    if value is None or value == "" or (pd.api.types.is_scalar(value) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = re.sub(r"[^\d.\-]", "", str(value))
    if cleaned in ("", "-", "."):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def normalize_currency_value(value):
    if value is None or str(value).strip() == "":
        return "SGD"  # default assumption, flagged separately if amount had a $ sign only
    return str(value).strip().upper()


def convert_to_sgd(amount, currency):
    if amount is None:
        return None
    rate = FX_TO_SGD.get((currency or "SGD").upper(), 1.0)
    return round(amount * rate, 2)


def normalize_phone_value(value):
    """Return a consistently formatted +65 XXXX XXXX string where possible."""
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, float):
        value = str(int(value))
    digits = re.sub(r"\D", "", str(value))
    if digits.startswith("65") and len(digits) == 10:
        digits = digits[2:]
    if len(digits) == 8:
        return f"+65 {digits[:4]} {digits[4:]}"
    # Fallback: return original cleaned string rather than guessing a bad format.
    return str(value).strip()


def normalize_email_value(value):
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip().lower()


def is_valid_email(value):
    if not value:
        return False
    return bool(EMAIL_RE.match(value))


def name_similarity(a: str, b: str) -> float:
    return fuzz.token_sort_ratio(normalize_text_key(a), normalize_text_key(b))


def canonicalize_campaign(raw, alias_lookup: dict):
    """
    alias_lookup: dict of normalized_raw_text -> canonical_name, pre-loaded from
    the campaign_aliases table (seed + any learned mappings). Mutated in place
    when a new mapping is inferred so callers can persist it.
    """
    key = normalize_text_key(raw)
    if key in alias_lookup:
        return alias_lookup[key]

    # Try fuzzy match against existing canonical names before minting a new one.
    best_score, best_canonical = 0, None
    for canonical in set(alias_lookup.values()):
        score = fuzz.token_sort_ratio(key, normalize_text_key(canonical))
        if score > best_score:
            best_score, best_canonical = score, canonical

    if best_score >= 85 and best_canonical:
        alias_lookup[key] = best_canonical
        return best_canonical

    canonical_new = str(raw).strip() if raw else "General / Recurring"
    alias_lookup[key] = canonical_new
    return canonical_new
