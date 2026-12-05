"""A software passkey: real keys and signatures, so the server's verification is exercised, not faked."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from typing import Any

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

_PRESENT, _VERIFIED, _ATTESTED = 0x01, 0x04, 0x40


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class Authenticator:
    def __init__(self, origin: str, rp_id: str) -> None:
        self.origin = origin
        self.rp_id = rp_id
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = secrets.token_bytes(16)
        self.counter = 0

    def _client_data(self, kind: str, challenge: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": self.origin}).encode("utf-8")

    def _auth_data(self, flags: int) -> bytes:
        self.counter += 1
        return hashlib.sha256(self.rp_id.encode("utf-8")).digest() + bytes([flags]) + self.counter.to_bytes(4, "big")

    def create(self, options: dict[str, Any]) -> dict[str, Any]:
        numbers = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})
        attested = bytes(16) + len(self.credential_id).to_bytes(2, "big") + self.credential_id + cose
        auth = self._auth_data(_PRESENT | _VERIFIED | _ATTESTED) + attested
        return {"id": _b64(self.credential_id), "rawId": _b64(self.credential_id), "type": "public-key", "response": {
            "attestationObject": _b64(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})),
            "clientDataJSON": _b64(self._client_data("webauthn.create", options["challenge"]))}}

    def get(self, options: dict[str, Any], verified: bool = True) -> dict[str, Any]:
        client = self._client_data("webauthn.get", options["challenge"])
        auth = self._auth_data(_PRESENT | (_VERIFIED if verified else 0))
        signature = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": _b64(self.credential_id), "rawId": _b64(self.credential_id), "type": "public-key", "response": {
            "authenticatorData": _b64(auth), "clientDataJSON": _b64(client), "signature": _b64(signature), "userHandle": None}}
