"""INSTALL_PASSWORD: new apps are only installed with this password.

The password never travels: the agent keeps only a key derived from it (PBKDF2 with a
random salt), and hands out single-use challenges. To install, Home Assistant derives
the same key from the password the user typed and returns HMAC(key, challenge). Nothing
that's sent can be used again, or turned back into the password. Wrong answers lock
installing for a while, so a stolen Home Assistant login can't guess the password.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from .policy import PolicyError

ITERATIONS = 200_000
CHALLENGE_SECONDS = 120  # how long a challenge can be answered
MAX_CHALLENGES = 20
FREE_FAILURES = 3  # wrong passwords before installing is locked
LOCK_SECONDS = 60  # first lock; doubles with each further wrong password, up to an hour
MAX_LOCK_SECONDS = 3600


class InstallPasswordError(PolicyError):
    """The install needs the right password. code: what the AppDock page should do."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)


def answer(key: bytes, nonce: str) -> str:
    """The response to a challenge: what Home Assistant sends instead of the password."""
    return hmac.new(key, bytes.fromhex(nonce), hashlib.sha256).hexdigest()


class InstallPassword:
    def __init__(self, password: str) -> None:
        self.enabled = bool(password)
        self._salt = secrets.token_bytes(16)
        self._iterations = ITERATIONS  # the challenges tell Home Assistant these
        self._key = derive_key(password, self._salt, self._iterations) if password else b""
        self._challenges: dict[str, float] = {}  # nonce -> expires
        self._failures = 0
        self._locked_until = 0.0

    def challenge(self) -> dict[str, Any]:
        now = time.monotonic()
        self._challenges = {n: t for n, t in self._challenges.items() if t > now}
        while len(self._challenges) >= MAX_CHALLENGES:
            self._challenges.pop(next(iter(self._challenges)))
        nonce = secrets.token_hex(32)
        self._challenges[nonce] = now + CHALLENGE_SECONDS
        return {"required": self.enabled, "salt": self._salt.hex(),
                "iterations": self._iterations, "nonce": nonce}

    def check(self, proof: dict[str, Any] | None) -> None:
        """Raise InstallPasswordError unless proof answers one of our challenges."""
        if not self.enabled:
            return
        now = time.monotonic()
        if now < self._locked_until:
            minutes = max(1, round((self._locked_until - now) / 60))
            raise InstallPasswordError(
                "password_locked", "Too many wrong install passwords: try again in "
                f"{minutes} minute{'s' if minutes > 1 else ''}.")
        if not proof:
            raise InstallPasswordError(
                "password_required", "This AppDock agent asks for its install password "
                "to install new apps.")
        nonce, given = str(proof.get("nonce", "")), str(proof.get("proof", ""))
        expires = self._challenges.pop(nonce, 0)  # single use, right or wrong
        if expires > now and hmac.compare_digest(given, answer(self._key, nonce)):
            self._failures = 0
            return
        self._failures += 1
        if self._failures >= FREE_FAILURES:
            extra = self._failures - FREE_FAILURES
            self._locked_until = now + min(LOCK_SECONDS * 2 ** extra, MAX_LOCK_SECONDS)
        raise InstallPasswordError("password_wrong", "Wrong install password.")
