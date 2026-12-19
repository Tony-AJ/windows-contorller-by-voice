"""The admin password: the typed fallback when the voice check fails (a cold, a noisy room).

Only a salted scrypt hash is stored (.jarvis/admin/password.json), never the password. It is always typed, never
spoken: a spoken password would sit in the transcript and the STT logs. Five wrong tries lock it for 15 minutes;
the lock survives a restart because it is kept in the same file. See docs/adr/0015.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

MIN_LENGTH = 8
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
SCRYPT = {"n": 2**15, "r": 8, "p": 1}  # about 32 MB and a tenth of a second per try


class PasswordError(Exception):
    pass


def _hash(password: str, salt: bytes, params: dict) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, maxmem=128 * 1024 * 1024, dklen=32, **params)


def strength_problem(password: str) -> str | None:
    if len(password) < MIN_LENGTH:
        return f"use at least {MIN_LENGTH} characters"
    if password.strip() != password:
        return "don't start or end with a space"
    if len(set(password)) < 4:
        return "use more different characters"
    if password.lower() in {"password", "password1", "12345678", "123456789", "qwertyui", "jarvis123", "iloveyou"}:
        return "that one is too common"
    return None


class AdminPassword:
    def __init__(self, data_dir: Path, clock=time.time):
        self.path = Path(data_dir) / "admin" / "password.json"
        self.clock = clock

    def _load(self) -> dict | None:
        try:
            return json.loads(self.path.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            return None

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), "utf-8")
        os.replace(tmp, self.path)

    def is_set(self) -> bool:
        data = self._load()
        return bool(data and data.get("hash"))

    def locked_for(self) -> int:
        """Seconds until tries are allowed again (0 = not locked)."""
        data = self._load() or {}
        return max(0, int(data.get("locked_until", 0) - self.clock()))

    def set(self, new: str, current: str | None = None) -> None:
        if self.is_set() and not self.verify(current or ""):
            raise PasswordError("the current password is wrong")
        problem = strength_problem(new)
        if problem:
            raise PasswordError(problem)
        salt = secrets.token_bytes(16)
        self._save({"salt": salt.hex(), "hash": _hash(new, salt, SCRYPT).hex(), "params": SCRYPT,
                    "failures": 0, "locked_until": 0, "changed": int(self.clock())})

    def verify(self, password: str) -> bool:
        data = self._load()
        if not data or not data.get("hash"):
            return False
        if self.locked_for():
            raise PasswordError(f"too many wrong tries; locked for {self.locked_for() // 60 + 1} more minutes")
        ok = hmac.compare_digest(_hash(password, bytes.fromhex(data["salt"]), data["params"]),
                                 bytes.fromhex(data["hash"]))
        if ok:
            data["failures"] = 0
        else:
            data["failures"] = data.get("failures", 0) + 1
            if data["failures"] >= MAX_FAILURES:
                data["failures"] = 0
                data["locked_until"] = self.clock() + LOCK_SECONDS
        self._save(data)
        return ok


def setup_interactive(data_dir: Path, ask=None, out=print) -> bool:
    """Terminal dialog for `jarvis --set-password`. Input is hidden; nothing is echoed or logged."""
    import getpass

    ask = ask or getpass.getpass
    store = AdminPassword(data_dir)
    current = None
    if store.is_set():
        out("An admin password is already set. To change it, type the current one first.")
        current = ask("Current admin password: ")
        try:
            if not store.verify(current):
                out("That is not the current password.")
                return False
        except PasswordError as exc:
            out(f"Not changed: {exc}.")
            return False
    out(f"Choose an admin password ({MIN_LENGTH}+ characters). You will type it, never say it.")
    for _ in range(3):
        new = ask("New admin password: ")
        problem = strength_problem(new)
        if problem:
            out(f"Please {problem}.")
            continue
        if ask("Type it again: ") != new:
            out("The two did not match. Try again.")
            continue
        store.set(new, current)
        out("Admin password saved (only a scrambled hash is stored, in .jarvis/admin/).")
        return True
    out("Password not set. Run jarvis --set-password again when ready.")
    return False
