"""
At-rest encryption for the one secret we need to retrieve, not just verify:
the SMTP password. (Login passwords are hashed one-way via werkzeug — that's
right for auth, but useless here since we need the plaintext back to hand to
smtplib.) Fernet (AES-128-CBC + HMAC) keyed from SECRET_KEY, so no separate
secret needs managing — just don't lose SECRET_KEY, or stored SMTP passwords
become unrecoverable and must be re-entered.
"""
import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken


def _fernet():
    secret = os.environ.get("SECRET_KEY", "dev-only-not-secret")
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def encrypt(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken:
        # SECRET_KEY changed since this was encrypted — treat as unset rather
        # than crashing the whole app.
        return ""
