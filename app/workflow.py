"""Invoice life-cycle.

RECEIVED -> (AI reads) -> NEEDS_REVIEW   key fields missing, a person completes them
                       -> DUPLICATE      same vendor GSTIN + invoice no in the same financial year
                       -> ON_HOLD        GST / PO / GRN problems that need clarification
                       -> PENDING_APPROVAL  clean, or only debit-note items (debit note drafted)
PENDING_APPROVAL -> APPROVED (approver; debit note approved with it) -> POSTED / POST_FAILED
any open status -> REJECTED
"""
import hashlib
import json
import shutil
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from . import config, db, extraction, gst, matching, tally

STATUS_LABEL = {
    "RECEIVED": "Reading", "NEEDS_REVIEW": "Needs review", "ON_HOLD": "On hold", "DUPLICATE": "Duplicate",
    "PENDING_APPROVAL": "Awaiting approval", "APPROVED": "Approved", "POSTED": "Posted to Tally",
    "POST_FAILED": "Tally post failed", "REJECTED": "Rejected",
}
OPEN = ("RECEIVED", "NEEDS_REVIEW", "ON_HOLD", "DUPLICATE", "PENDING_APPROVAL", "POST_FAILED")
_proc_lock = threading.Lock()
_post_lock = threading.Lock()  # one Tally posting at a time, so a double click can never post twice
MAX_FILE_BYTES = 25 * 1024 * 1024


def fy_of(d):
    try:
        dt = datetime.strptime(d, "%Y-%m-%d")
    except (ValueError, TypeError):
        return ""
    y = dt.year if dt.month >= 4 else dt.year - 1
    return f"{y}-{str(y + 1)[2:]}"


def store_file(src_name: str, content: bytes, source: str, username="system"):
    """Saves a new invoice file and queues it. Returns (invoice_id, is_new)."""
    h = hashlib.sha256(content).hexdigest()
    ex = db.row("SELECT id FROM invoices WHERE file_hash=?", (h,))
    if ex:
        return ex["id"], False
    ext = Path(src_name).suffix.lower() or ".pdf"
    if len(content) > MAX_FILE_BYTES:
        raise ValueError(f"{src_name} is larger than 25 MB")
    folder = config.path("data_dir", "data") / "files" / datetime.now().strftime("%Y-%m")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{h[:16]}{ext}"
    dest.write_bytes(content)
    try:
        iid = db.execute(
            "INSERT INTO invoices(file_path, file_name, file_hash, source, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (str(dest), src_name, h, source, "RECEIVED", db.now(), db.now()))
    except sqlite3.IntegrityError:  # same file uploaded at the same moment from two PCs
        return db.row("SELECT id FROM invoices WHERE file_hash=?", (h,))["id"], False
    db.audit(username, iid, "Received", f"{src_name} via {source}")
    return iid, True


def get(iid):
    inv = db.row("SELECT * FROM invoices WHERE id=?", (iid,))
    lines = db.rows("SELECT * FROM invoice_lines WHERE invoice_id=? ORDER BY line_no", (iid,))
    return inv, lines


def save_fields(iid, data: dict, lines: list, username, note="Edited"):
    fields = ("vendor_name", "vendor_gstin", "buyer_gstin", "invoice_no", "invoice_date", "po_number",
              "place_of_supply", "taxable_value", "cgst", "sgst", "igst", "other_charges", "round_off", "total")
    with db.tx() as c:
        c.execute(f"UPDATE invoices SET {', '.join(f + '=?' for f in fields)}, fy=?, updated_at=? WHERE id=?",
                  [data.get(f) for f in fields] + [fy_of(data.get("invoice_date")), db.now(), iid])
        c.execute("DELETE FROM invoice_lines WHERE invoice_id=?", (iid,))
        for i, l in enumerate(lines, 1):
            c.execute("""INSERT INTO invoice_lines(invoice_id, line_no, item_code, description, hsn, qty, uom, rate,
                         discount, taxable, gst_rate, is_charge, packing) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (iid, i, l.get("item_code", ""), l.get("description", ""), l.get("hsn", ""),
                       float(l.get("qty") or 0), l.get("uom") or "Nos", float(l.get("rate") or 0),
                       float(l.get("discount") or 0), float(l.get("taxable") or 0), float(l.get("gst_rate") or 0),
                       1 if l.get("is_charge") else 0, (l.get("packing") or "").strip()[:120]))
    if username != "system":
        db.audit(username, iid, note, {k: data.get(k) for k in ("vendor_gstin", "invoice_no", "po_number", "total")})


def extract(iid, username="system", local=False):
    inv, _ = get(iid)
    try:
        data, method, notes = extraction.extract(Path(inv["file_path"]), local=local)
    except Exception as e:
        db.execute("UPDATE invoices SET status='NEEDS_REVIEW', extraction_notes=?, updated_at=? WHERE id=?",
                   (f"Could not read file: {e}", db.now(), iid))
        db.audit(username, iid, "Extraction failed", str(e))
        return
    lines = data.pop("lines")
    save_fields(iid, data, lines, "system")
    db.execute("UPDATE invoices SET extraction_method=?, extraction_notes=?, raw_json=?, updated_at=? WHERE id=?",
               (method, notes, json.dumps(data | {"lines": lines}), db.now(), iid))
    db.audit(username, iid, {"AI": "Read by AI", "Local AI": "Read by the local AI on this server",
                             "Offline + local AI": "Read by the built-in reader, gaps filled by the local AI"}.get(
        method, "Read by offline reader"), notes or "All fields read")


def evaluate(iid, username="system"):
    """Runs GST checks + three-way match, drafts debit note, sets status."""
    inv, lines = get(iid)
    if inv["status"] in ("APPROVED", "POSTED", "REJECTED", "POST_FAILED"):
        return inv["status"]

    missing = [n for n, ok in (("vendor GSTIN", inv["vendor_gstin"]), ("invoice number", inv["invoice_no"]),
                               ("invoice date", inv["invoice_date"]), ("total", inv["total"]),
                               ("item lines", lines)) if not ok]
    if missing:
        db.execute("UPDATE invoices SET status='NEEDS_REVIEW', hold_reason=?, updated_at=? WHERE id=?",
                   ("Please complete: " + ", ".join(missing), db.now(), iid))
        return "NEEDS_REVIEW"

    # Duplicate
    dup = db.row("""SELECT id, status FROM invoices WHERE id<>? AND UPPER(vendor_gstin)=UPPER(?) AND
                    REPLACE(UPPER(invoice_no),' ','')=REPLACE(UPPER(?),' ','') AND fy=? AND status NOT IN ('REJECTED','DUPLICATE')""",
                 (iid, inv["vendor_gstin"], inv["invoice_no"], inv["fy"]))
    if dup:
        db.execute("UPDATE invoices SET status='DUPLICATE', hold_reason=?, updated_at=? WHERE id=?",
                   (f"Same vendor + invoice number already exists as #{dup['id']} ({dup['status']})", db.now(), iid))
        db.audit(username, iid, "Marked duplicate", f"of #{dup['id']}")
        return "DUPLICATE"

    line_dicts = [dict(l) for l in lines]
    recon, issues, dn_lines, po_vendor_gstin, po_full = matching.reconcile(inv, line_dicts)
    if po_full and po_full != inv["po_number"]:
        # vendor wrote a short form ("1381"); keep the real PO number from now on
        db.execute("UPDATE invoices SET po_number=? WHERE id=?", (po_full, iid))
        db.audit(username, iid, "PO number completed", f"'{inv['po_number']}' is PO {po_full}")
        inv = dict(inv, po_number=po_full)
    checks = gst.verify(inv, line_dicts, po_vendor_gstin)
    for ch in checks:
        if ch["blocking"]:
            issues.insert(0, {"type": "GST", "severity": "hold", "line_no": None, "message": f"{ch['check']}: {ch['detail']}"})

    with db.tx() as c:
        for l in line_dicts:
            c.execute("UPDATE invoice_lines SET po_line_id=? WHERE id=?", (l.get("po_line_id"), l["id"]))
        # replace draft debit note
        old_dn = c.execute("SELECT dn_number FROM debit_notes WHERE invoice_id=? AND status='DRAFT'", (iid,)).fetchone()
        c.execute("DELETE FROM debit_notes WHERE invoice_id=? AND status='DRAFT'", (iid,))
        if dn_lines:
            t = matching.debit_note_totals(dn_lines, inv["vendor_gstin"])
            dn_no = old_dn["dn_number"] if old_dn else f"DN/{inv['fy']}/{db.next_counter(c, 'DN-' + inv['fy']):04d}"
            c.execute("""INSERT INTO debit_notes(invoice_id, dn_number, status, lines, taxable, cgst, sgst, igst, total, created_at)
                         VALUES (?,?,?,?,?,?,?,?,?,?)""",
                      (iid, dn_no, "DRAFT", json.dumps(dn_lines), t["taxable"], t["cgst"],
                       t["sgst"], t["igst"], t["total"], db.now()))

    holds = [i for i in issues if i["severity"] == "hold"]
    if holds and not inv["override_note"]:
        status, reason = "ON_HOLD", " | ".join(i["message"] for i in holds[:5])
    else:
        status, reason = "PENDING_APPROVAL", ""
    db.execute("UPDATE invoices SET status=?, hold_reason=?, gst_checks=?, recon=?, issues=?, updated_at=? WHERE id=?",
               (status, reason, json.dumps(checks), json.dumps(recon), json.dumps(issues), db.now(), iid))
    db.audit(username, iid, f"Checked: {STATUS_LABEL[status].lower()}",
             f"{len(holds)} hold issue(s), {len([i for i in issues if i['severity']=='debit'])} debit item(s)")

    if status == "PENDING_APPROVAL" and not dn_lines and not holds and config.get_bool("workflow", "auto_approve_clean"):
        approve(iid, "system (auto: no discrepancies)")
        return "APPROVED"
    return status


LOCAL_AI_ASKED = set()     # invoices someone asked to read again with the local AI (picked up by the worker)


_reading = set()           # invoices being read right now (reading can take minutes with the local AI)


def process(iid, username="system"):
    """Reads a new invoice and checks it. The slow part (OCR, local AI) runs outside the shared lock, so
    other bills, uploads, re-checks and approvals carry on while one bill is being read."""
    with _proc_lock:
        inv, _ = get(iid)
        if inv is None:                     # already moved to PO & GRN (e.g. the same PO dropped twice)
            return "MOVED"
        if inv["status"] != "RECEIVED":
            return evaluate(iid, username)
        if iid in _reading:                 # being read by someone else right now
            return "RECEIVED"
        _reading.add(iid)
        local = iid in LOCAL_AI_ASKED
        LOCAL_AI_ASKED.discard(iid)
    try:
        if not local and _file_elsewhere(inv, username):
            return "MOVED"
        extract(iid, username, local=local)
    finally:
        _reading.discard(iid)
    with _proc_lock:
        if get(iid)[0] is None:
            return "MOVED"
        return evaluate(iid, username)


AUTO_OPEN = ("NEEDS_REVIEW", "ON_HOLD", "PENDING_APPROVAL", "POST_FAILED")
HUMAN = ("Corrected invoice details", "Hold overridden", "Approved", "Rejected", "Asked the local AI to read it again")


def tidy_up(username="system", limit=2):
    """Fixes earlier mistakes by itself, a few invoices per worker cycle, each file once:
    a PO or GRN that went in as a bill moves to PO & GRN, and a bill the built-in reader left with problems
    is read again by the local AI (when installed). Invoices a person corrected, released, approved,
    rejected or posted are never touched."""
    from . import local_ai
    rows = db.rows(f"""SELECT * FROM invoices i WHERE status IN ({','.join('?' * len(AUTO_OPEN))})
                       AND NOT EXISTS (SELECT 1 FROM auto_checked a WHERE a.file_hash = i.file_hash)
                       AND NOT EXISTS (SELECT 1 FROM audit_log l WHERE l.invoice_id = i.id
                                       AND l.action IN ({','.join('?' * len(HUMAN))}))
                       ORDER BY id LIMIT ?""", AUTO_OPEN + HUMAN + (limit,))
    done = 0
    for inv in rows:
        with _proc_lock:
            if inv["id"] in _reading:
                continue
            _reading.add(inv["id"])
            db.execute("INSERT OR IGNORE INTO auto_checked(file_hash, ts) VALUES (?,?)", (inv["file_hash"], db.now()))
        try:
            moved = _file_elsewhere(inv, username)
        finally:
            _reading.discard(inv["id"])
        if moved:
            done += 1
            continue
        if inv["status"] == "NEEDS_REVIEW" and inv["extraction_method"] == "Offline" and local_ai.status()[0]:
            db.execute("UPDATE invoices SET status='RECEIVED' WHERE id=? AND status='NEEDS_REVIEW'", (inv["id"],))
            db.audit(username, inv["id"], "Read again automatically",
                     "The built-in reader left problems; the local AI reads it again")
            process(inv["id"], username)
            done += 1
    return done


def _file_elsewhere(inv, username):
    """A PO or GRN dropped in with the bills goes to PO & GRN instead of being read as a bill."""
    from . import erp_import
    path = Path(inv["file_path"])
    k = extraction.kind(path)
    if k == "invoice":
        return False
    name = inv["file_name"] or path.name
    _, n = erp_import.import_file(name, path.read_bytes(), k, username)
    with db.tx() as c:
        c.execute("DELETE FROM invoice_lines WHERE invoice_id=?", (inv["id"],))
        c.execute("DELETE FROM invoices WHERE id=?", (inv["id"],))
        c.execute("UPDATE audit_log SET invoice_id=NULL WHERE invoice_id=?", (inv["id"],))
    db.audit(username, None, f"{name} is a {'PO' if k == 'po' else 'GRN'}: moved to PO & GRN",
             f"{n} lines imported")
    reevaluate_open()                       # bills waiting for this PO/GRN are checked again
    return True


def reevaluate_open():
    """After new PO/GRN data arrives, re-check every invoice waiting on it."""
    out = []
    for r in db.rows("SELECT id FROM invoices WHERE status IN ('ON_HOLD','PENDING_APPROVAL') ORDER BY id"):
        out.append((r["id"], evaluate(r["id"])))
    return out


def approve(iid, username):
    with db.tx() as c:
        # status check and change in one statement, so two approvers clicking together approve once
        cur = c.execute("""UPDATE invoices SET status='APPROVED', approved_by=?, approved_at=?, updated_at=?
                           WHERE id=? AND status='PENDING_APPROVAL'""", (username, db.now(), db.now(), iid))
        if cur.rowcount != 1:
            st = c.execute("SELECT status FROM invoices WHERE id=?", (iid,)).fetchone()
            raise ValueError(f"Only invoices awaiting approval can be approved (this one is {st['status'] if st else 'missing'})")
        c.execute("UPDATE debit_notes SET status='APPROVED', approved_by=?, approved_at=? WHERE invoice_id=? AND status='DRAFT'",
                  (username, db.now(), iid))
    dn = db.row("SELECT dn_number, total FROM debit_notes WHERE invoice_id=? AND status='APPROVED'", (iid,))
    db.audit(username, iid, "Approved", f"with debit note {dn['dn_number']} for {dn['total']}" if dn else "no debit note")
    if config.get_bool("tally", "auto_post", True):
        post(iid, username)


def reject(iid, username, reason):
    with db.tx() as c:
        cur = c.execute("""UPDATE invoices SET status='REJECTED', rejected_by=?, rejected_reason=?, updated_at=?
                           WHERE id=? AND status NOT IN ('APPROVED','POSTED','POST_FAILED')""",
                        (username, reason.strip()[:500], db.now(), iid))
        if cur.rowcount != 1:
            raise ValueError("Approved or posted invoices cannot be rejected here - reverse them in Tally")
        c.execute("UPDATE debit_notes SET status='CANCELLED' WHERE invoice_id=? AND status IN ('DRAFT','APPROVED')", (iid,))
    db.audit(username, iid, "Rejected", reason)


def override(iid, username, note):
    db.execute("UPDATE invoices SET override_note=?, override_by=?, updated_at=? WHERE id=?", (note, username, db.now(), iid))
    db.audit(username, iid, "Hold overridden", note)
    return evaluate(iid, username)


def post(iid, username):
    """Posts the purchase voucher, then the approved debit note. Safe to call again after a failure."""
    with _post_lock:
        return _post(iid, username)


def _post(iid, username):
    inv, lines = get(iid)
    if not inv:
        raise ValueError("Invoice not found")
    if inv["status"] not in ("APPROVED", "POST_FAILED", "POSTED"):
        raise ValueError("Only approved invoices can be posted to Tally")
    if inv["status"] != "POSTED":
        try:
            from . import tally_setup
            tally_setup.auto_map(username)     # a new company (e.g. Demo) gets its ledgers mapped before the first post
        except Exception as e:                 # the post below still runs and reports what is missing
            db.audit(username, iid, "Automatic Tally mapping could not run", str(e)[:500])
        try:
            r = tally.post("purchase", inv, lines=lines)
            db.execute("""UPDATE invoices SET status='POSTED', tally_status='Posted', tally_voucher_no=?, tally_master_id=?,
                          tally_response=?, posted_at=?, updated_at=? WHERE id=?""",
                       (r["voucher_no"], r["master_id"], r["response"], db.now(), db.now(), iid))
            db.audit(username, iid, "Posted to Tally", f"Purchase voucher {r['voucher_no']}")
        except tally.AlreadyInTally as e:
            x = e.existing
            db.execute("""UPDATE invoices SET status='POSTED', tally_status=?, tally_voucher_no=?, tally_master_id=?,
                          posted_at=?, updated_at=? WHERE id=?""",
                       (str(e)[:1000], x.get("voucher_no") or "", x.get("master_id") or "", db.now(), db.now(), iid))
            db.audit(username, iid, "Found already in Tally", str(e))
        except Exception as e:
            db.execute("UPDATE invoices SET status='POST_FAILED', tally_status=?, updated_at=? WHERE id=?",
                       (str(e)[:2000], db.now(), iid))
            db.audit(username, iid, "Tally posting failed", str(e))
            return False
    inv, _ = get(iid)
    for dn in db.rows("SELECT * FROM debit_notes WHERE invoice_id=? AND status IN ('APPROVED','POST_FAILED')", (iid,)):
        try:
            r = tally.post("debit", inv, dn=dn)
            db.execute("""UPDATE debit_notes SET status='POSTED', tally_status='Posted', tally_voucher_no=?, tally_master_id=?,
                          tally_response=?, posted_at=? WHERE id=?""",
                       (r["voucher_no"], r["master_id"], r["response"], db.now(), dn["id"]))
            db.audit(username, iid, "Debit note posted to Tally", f"{dn['dn_number']} -> voucher {r['voucher_no']}")
        except tally.AlreadyInTally as e:
            db.execute("UPDATE debit_notes SET status='POSTED', tally_status=?, tally_voucher_no=?, posted_at=? WHERE id=?",
                       (str(e)[:1000], e.existing.get("voucher_no") or "", db.now(), dn["id"]))
            db.audit(username, iid, "Debit note found already in Tally", str(e))
        except Exception as e:
            db.execute("UPDATE debit_notes SET status='POST_FAILED', tally_status=? WHERE id=?", (str(e)[:1000], dn["id"]))
            db.audit(username, iid, "Debit note posting failed", f"{dn['dn_number']}: {e}")
            return False
    return True


def scan_inbox():
    inbox = config.path("inbox_dir", "data/inbox")
    done = inbox / "picked_up"
    done.mkdir(exist_ok=True)
    new = []
    for f in sorted(inbox.iterdir()):
        if not f.is_file() or f.suffix.lower() not in extraction.MEDIA or f.name.startswith("~$"):
            continue
        try:
            content = f.read_bytes()
            try:
                iid, is_new = store_file(f.name, content, "inbox")
            except ValueError as e:
                db.audit("system", None, "Inbox file skipped", str(e))
                shutil.move(str(f), done / f"{datetime.now():%Y%m%d_%H%M%S}_SKIPPED_{f.name}")
                continue
            shutil.move(str(f), done / f"{datetime.now():%Y%m%d_%H%M%S}_{f.name}")
            if is_new:
                new.append(iid)
        except PermissionError:
            continue
    return new
