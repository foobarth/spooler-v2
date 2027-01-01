"""A valid browser push subscription key pair for tests."""

import base64

from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


P256DH = _b64url(generate_private_key(SECP256R1()).public_key().public_bytes(
    Encoding.X962, PublicFormat.UncompressedPoint))
AUTH = _b64url(b"\x02" * 16)
PUSH_KEYS = {"p256dh": P256DH, "auth": AUTH}
PUSH_ENDPOINT = "https://fcm.googleapis.com/fcm/send/"
