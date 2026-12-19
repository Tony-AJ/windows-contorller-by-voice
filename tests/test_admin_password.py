"""Admin password: hashed storage, strength rules, change needs the old one, lockout."""

import json

import pytest

from jarvis.security import admin_password as ap
from jarvis.security.admin_password import AdminPassword, PasswordError, setup_interactive

GOOD = "blue-Kettle-42"


@pytest.fixture(autouse=True)
def fast_scrypt(monkeypatch):
    monkeypatch.setattr(ap, "SCRYPT", {"n": 2**10, "r": 8, "p": 1})


def test_only_a_hash_is_stored(tmp_path):
    store = AdminPassword(tmp_path)
    assert not store.is_set()
    store.set(GOOD)
    raw = store.path.read_text("utf-8")
    assert GOOD not in raw and "Kettle" not in raw
    assert store.verify(GOOD) and not store.verify("blue-kettle-42")


def test_weak_passwords_refused(tmp_path):
    store = AdminPassword(tmp_path)
    for weak in ["short", "aaaaaaaaaa", "password", " spaced-pass1"]:
        with pytest.raises(PasswordError):
            store.set(weak)
    assert not store.is_set()


def test_change_needs_current_password(tmp_path):
    store = AdminPassword(tmp_path)
    store.set(GOOD)
    with pytest.raises(PasswordError):
        store.set("another-Pass-7", current="wrong-guess")
    store.set("another-Pass-7", current=GOOD)
    assert store.verify("another-Pass-7")


def test_lockout_after_five_failures_and_it_survives_restart(tmp_path):
    now = [1000.0]
    store = AdminPassword(tmp_path, clock=lambda: now[0])
    store.set(GOOD)
    for _ in range(ap.MAX_FAILURES):
        assert not store.verify("nope-nope-nope")
    restarted = AdminPassword(tmp_path, clock=lambda: now[0])
    assert restarted.locked_for() == ap.LOCK_SECONDS
    with pytest.raises(PasswordError):
        restarted.verify(GOOD)  # even the right one, while locked
    now[0] += ap.LOCK_SECONDS + 1
    assert restarted.verify(GOOD)
    assert json.loads(store.path.read_text("utf-8"))["failures"] == 0


def test_success_resets_failure_count(tmp_path):
    store = AdminPassword(tmp_path)
    store.set(GOOD)
    for _ in range(ap.MAX_FAILURES - 1):
        store.verify("nope-nope-nope")
    assert store.verify(GOOD)
    for _ in range(ap.MAX_FAILURES - 1):
        store.verify("nope-nope-nope")
    assert store.locked_for() == 0


def test_interactive_setup_retries_mismatch_and_never_echoes(tmp_path):
    answers = iter([GOOD, "typo-typo-99", GOOD, GOOD])
    lines = []
    assert setup_interactive(tmp_path, ask=lambda _: next(answers), out=lines.append)
    assert AdminPassword(tmp_path).verify(GOOD)
    assert not any(GOOD in line for line in lines)


def test_interactive_change_rejects_wrong_current(tmp_path):
    AdminPassword(tmp_path).set(GOOD)
    assert not setup_interactive(tmp_path, ask=lambda _: "wrong-guess-1", out=lambda _: None)
    assert AdminPassword(tmp_path).verify(GOOD)
