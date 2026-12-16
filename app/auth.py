"""User accounts and roles.

Roles:
  accounts - upload invoices, correct extracted data, reprocess
  approver - everything accounts can do + approve / reject / override holds / approve debit notes
  admin    - everything + users, vendor & item mapping, settings
"""
import hashlib
import hmac
import os
import threading
import time

from . import db

ROLE_RANK = {"accounts": 1, "approver": 2, "admin": 3}
MIN_PASSWORD = 8
MAX_FAILS, LOCK_SECONDS = 5, 15 * 60
_fails = {}  # username -> [fail timestamps]; in memory is fine for one server process
_fails_lock = threading.Lock()


def hash_pw(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return salt.hex() + "$" + dk.hex()


def check_pw(pw: str, stored: str) -> bool:
    try:
        salt_hex, dk_hex = stored.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(dk.hex(), dk_hex)


def ensure_admin():
    """First run: create admin / admin123 (Glint's fixed login; it can still be changed under Account)."""
    if not db.row("SELECT id FROM users LIMIT 1"):
        db.execute(
            "INSERT INTO users(username, full_name, role, pw_hash, created_at, must_change) VALUES (?,?,?,?,?,0)",
            ("admin", "Administrator", "admin", hash_pw("admin123"), db.now()),
        )


def reset_admin():
    """Puts the admin login back to admin / admin123 (installer and the Start-menu reset shortcut)."""
    db.init()
    ensure_admin()
    if db.row("SELECT id FROM users WHERE username='admin'"):
        db.execute("UPDATE users SET pw_hash=?, must_change=0, active=1, role='admin' WHERE username='admin'",
                   (hash_pw("admin123"),))
    else:
        db.execute("INSERT INTO users(username, full_name, role, pw_hash, created_at, must_change) VALUES (?,?,?,?,?,0)",
                   ("admin", "Administrator", "admin", hash_pw("admin123"), db.now()))
    db.audit("installer", None, "Admin login reset", "admin password set to the standard one")


def locked_for(username):
    """Seconds left on a lockout after too many wrong passwords, else 0."""
    now = time.time()
    with _fails_lock:
        recent = [t for t in _fails.get(username, []) if now - t < LOCK_SECONDS]
        _fails[username] = recent
        return int(LOCK_SECONDS - (now - recent[-MAX_FAILS])) if len(recent) >= MAX_FAILS else 0


def authenticate(username, password):
    """Returns (user, error)."""
    username = username.strip().lower()
    if locked_for(username):
        return None, f"Too many wrong passwords. Try again in {locked_for(username) // 60 + 1} minutes."
    u = db.row("SELECT * FROM users WHERE username=? AND active=1", (username,))
    if u and check_pw(password, u["pw_hash"]):
        with _fails_lock:
            _fails.pop(username, None)
        return u, None
    with _fails_lock:
        _fails.setdefault(username, []).append(time.time())
    db.audit(username, None, "Failed login")
    return None, "Wrong username or password"


def can(user, role):
    return bool(user) and ROLE_RANK.get(user["role"], 0) >= ROLE_RANK[role]
