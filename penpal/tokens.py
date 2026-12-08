"""Signed tokens for links that must carry their own proof (a customer's private ticket link).

A ticket link is opened by a customer, who has no login, so the link itself must
prove it was made here. A token is the facts in plain sight plus a signature
over them:

    make("ticket", 41, "Xq3k2p")  ->  "41.Xq3k2p.b7Gm...e1"

read() gives the facts back only if the signature matches. Changing 41 to 42 (to
read somebody else's ticket) breaks the signature, so it gets nothing.

The signature is an HMAC-SHA256 with a key made from SECRET_KEY and the PURPOSE,
so a token made for one purpose can never be used for another. Never change
SECRET_KEY on the live site: every ticket link would stop working.

(Ported from Swak and Footnote.)
"""
import base64
import hashlib
import hmac

from flask import current_app

SIGNATURE_LENGTH = 22  # characters of base64: 132 bits, plenty for a link


def _key(purpose):
    secret = current_app.config["SECRET_KEY"].encode()
    return hmac.new(secret, f"pen-pal-token:{purpose}".encode(), hashlib.sha256).digest()


def _sign(purpose, body):
    digest = hmac.new(_key(purpose), body.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")[:SIGNATURE_LENGTH]


def make(purpose, *parts):
    """A token for these parts (ints or short strings without dots)."""
    body = ".".join(str(part) for part in parts)
    return f"{body}.{_sign(purpose, body)}"


def read(purpose, token, count=None):
    """The parts as strings if the token is genuine (and has `count` parts), else None."""
    body, _, signature = (token or "").rpartition(".")
    if not body or len(token) > 300 or not hmac.compare_digest(signature, _sign(purpose, body)):
        return None
    parts = body.split(".")
    if count is not None and len(parts) != count:
        return None
    return parts
