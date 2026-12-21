"""SQLite database shared by every user on the network (lives on the server PC)."""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime

from . import config

DB_PATH = config.path("data_dir", "data") / "invoices.db"
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    full_name TEXT,
    role TEXT NOT NULL DEFAULT 'accounts',   -- admin | approver | accounts
    pw_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    file_path TEXT, file_name TEXT, file_hash TEXT UNIQUE,
    source TEXT,                         -- upload | inbox
    status TEXT NOT NULL,
    vendor_name TEXT, vendor_gstin TEXT, buyer_gstin TEXT,
    invoice_no TEXT, invoice_date TEXT, po_number TEXT, place_of_supply TEXT,
    taxable_value REAL, cgst REAL, sgst REAL, igst REAL, other_charges REAL, round_off REAL, total REAL,
    fy TEXT,
    extraction_method TEXT, extraction_notes TEXT, raw_json TEXT,
    gst_checks TEXT,                     -- json list
    recon TEXT,                          -- json list (line-wise reconciliation)
    issues TEXT,                         -- json list
    hold_reason TEXT,
    override_note TEXT, override_by TEXT,
    approved_by TEXT, approved_at TEXT,
    rejected_by TEXT, rejected_reason TEXT,
    tally_status TEXT, tally_voucher_no TEXT, tally_master_id TEXT, tally_response TEXT, posted_at TEXT,
    created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_inv_status ON invoices(status);
CREATE INDEX IF NOT EXISTS ix_inv_dup ON invoices(vendor_gstin, invoice_no, fy);

CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    line_no INTEGER, item_code TEXT, description TEXT, hsn TEXT,
    qty REAL, uom TEXT, rate REAL, discount REAL DEFAULT 0, taxable REAL, gst_rate REAL,
    po_line_id INTEGER
);

CREATE TABLE IF NOT EXISTS po_lines (
    id INTEGER PRIMARY KEY,
    po_number TEXT NOT NULL, po_date TEXT, vendor_name TEXT, vendor_gstin TEXT,
    line_no INTEGER, item_code TEXT, description TEXT, hsn TEXT,
    qty REAL, uom TEXT, rate REAL, gst_rate REAL,
    imported_at TEXT, source_file TEXT
);
CREATE INDEX IF NOT EXISTS ix_po ON po_lines(po_number);

CREATE TABLE IF NOT EXISTS grn_lines (
    id INTEGER PRIMARY KEY,
    grn_number TEXT NOT NULL, grn_date TEXT, po_number TEXT,
    item_code TEXT, description TEXT,
    received_qty REAL, accepted_qty REAL, rejected_qty REAL,
    imported_at TEXT, source_file TEXT
);
CREATE INDEX IF NOT EXISTS ix_grn_po ON grn_lines(po_number);

CREATE TABLE IF NOT EXISTS debit_notes (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    dn_number TEXT UNIQUE,
    status TEXT NOT NULL,                -- DRAFT | APPROVED | POSTED | POST_FAILED | CANCELLED
    lines TEXT,                          -- json
    taxable REAL, cgst REAL, sgst REAL, igst REAL, total REAL,
    approved_by TEXT, approved_at TEXT,
    tally_status TEXT, tally_voucher_no TEXT, tally_master_id TEXT, tally_response TEXT, posted_at TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS vendor_map (
    vendor_gstin TEXT PRIMARY KEY,
    vendor_name TEXT,
    tally_ledger TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS item_map (
    item_key TEXT PRIMARY KEY,           -- ERP item code (or description)
    tally_stock_item TEXT NOT NULL,
    tally_uom TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts TEXT, username TEXT, invoice_id INTEGER, action TEXT, details TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_inv ON audit_log(invoice_id);

CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER);
CREATE TABLE IF NOT EXISTS auto_checked (file_hash TEXT PRIMARY KEY, ts TEXT);
"""


def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init():
    with _lock:
        conn = _connect()
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # upgrades for databases created by earlier versions
        for table, col, ddl in (("users", "must_change", "INTEGER NOT NULL DEFAULT 0"),
                                ("po_lines", "po_key", "TEXT"), ("po_lines", "terms", "TEXT"),
                                ("grn_lines", "po_key", "TEXT"), ("invoice_lines", "is_charge", "INTEGER NOT NULL DEFAULT 0"),
                                ("invoice_lines", "packing", "TEXT")):
            if col not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        from .matching import po_key
        for table in ("po_lines", "grn_lines"):
            for r in conn.execute(f"SELECT id, po_number FROM {table} WHERE po_key IS NULL").fetchall():
                conn.execute(f"UPDATE {table} SET po_key=? WHERE id=?", (po_key(r[1]), r[0]))
        conn.execute("CREATE INDEX IF NOT EXISTS ix_po_key ON po_lines(po_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_grn_key ON grn_lines(po_key)")
        conn.commit()
        conn.close()


@contextmanager
def tx():
    """One transaction. Serialised with a lock so background worker and web users never clash."""
    with _lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def rows(sql, params=()):
    with tx() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def row(sql, params=()):
    with tx() as c:
        r = c.execute(sql, params).fetchone()
        return dict(r) if r else None


def execute(sql, params=()):
    with tx() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid


def audit(username, invoice_id, action, details=""):
    if not isinstance(details, str):
        details = json.dumps(details, default=str)
    execute(
        "INSERT INTO audit_log(ts, username, invoice_id, action, details) VALUES (?,?,?,?,?)",
        (now(), username or "system", invoice_id, action, details),
    )


def next_counter(conn, name):
    cur = conn.execute("SELECT value FROM counters WHERE name=?", (name,)).fetchone()
    val = (cur["value"] if cur else 0) + 1
    conn.execute("INSERT OR REPLACE INTO counters(name, value) VALUES (?,?)", (name, val))
    return val


def jload(s, default=None):
    if not s:
        return default if default is not None else []
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return default if default is not None else []


def clear_bills():
    """Empties bills, POs and GRNs so the same files can be used again (a demo, a fresh start).
    Users, settings, Tally mapping and debit-note numbering stay. Returns the backup file made first."""
    from datetime import datetime
    backup = DB_PATH.parent / "backups" / f"before_clear_{datetime.now():%Y%m%d_%H%M%S}.db"
    backup.parent.mkdir(parents=True, exist_ok=True)
    with tx() as c:
        dst = sqlite3.connect(backup)
        c.commit()
        c.backup(dst)                       # a full copy first, so nothing is ever lost
        dst.close()
        for t in ("debit_notes", "invoice_lines", "invoices", "po_lines", "grn_lines", "auto_checked"):
            c.execute(f"DELETE FROM {t}")   # nosec B608: fixed table names
        c.execute("DELETE FROM audit_log WHERE invoice_id IS NOT NULL")
    return backup
