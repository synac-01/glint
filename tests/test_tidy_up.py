"""The worker fixes earlier mistakes by itself: misfiled POs/GRNs move to PO & GRN, poor readings are re-read
by the local AI, and anything a person touched is left alone."""
from conftest import add_invoice

from app import db, erp_import, extraction, local_ai, workflow


def misfiled(monkeypatch, iid_kind):
    """Pretend the page says what iid_kind maps it to; record imports."""
    seen = []
    monkeypatch.setattr(extraction, "kind", lambda path: iid_kind.get(str(path), "invoice"))
    monkeypatch.setattr(erp_import, "import_file", lambda n, c, k=None, username="system": seen.append(k) or (k, 2))
    return seen


def test_a_po_already_read_as_a_bill_is_moved_without_anyone_clicking(monkeypatch, erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")             # read and checked as a bill earlier
    db.execute("UPDATE invoices SET status='NEEDS_REVIEW' WHERE id=?", (iid,))
    path = workflow.get(iid)[0]["file_path"]
    seen = misfiled(monkeypatch, {path: "po"})
    assert workflow.tidy_up() == 1
    assert workflow.get(iid)[0] is None and seen == ["po"]
    assert db.row("SELECT 1 FROM audit_log WHERE action LIKE '%moved to PO & GRN%'")
    assert workflow.tidy_up() == 0                                   # nothing left to do


def test_each_invoice_is_only_checked_once(monkeypatch, erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    calls = []
    monkeypatch.setattr(extraction, "kind", lambda path: calls.append(path) or "invoice")
    workflow.tidy_up()
    workflow.tidy_up()
    assert len(calls) == 1 and workflow.get(iid)[0]


def test_a_bill_a_person_corrected_is_never_touched(monkeypatch, erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    inv, lines = workflow.get(iid)
    workflow.save_fields(iid, dict(inv), [dict(l) for l in lines], "accounts", "Corrected invoice details")
    db.execute("UPDATE invoices SET status='NEEDS_REVIEW' WHERE id=?", (iid,))
    misfiled(monkeypatch, {inv["file_path"]: "po"})
    assert workflow.tidy_up() == 0 and workflow.get(iid)[0]


def test_approved_and_posted_bills_are_never_touched(monkeypatch, erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    path = workflow.get(iid)[0]["file_path"]
    for st in ("APPROVED", "POSTED", "REJECTED"):
        db.execute("UPDATE invoices SET status=? WHERE id=?", (st, iid))
        misfiled(monkeypatch, {path: "po"})
        assert workflow.tidy_up() == 0 and workflow.get(iid)[0]


def test_a_poor_reading_is_read_again_by_the_local_ai(monkeypatch, erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    db.execute("UPDATE invoices SET status='NEEDS_REVIEW', extraction_method='Offline' WHERE id=?", (iid,))
    misfiled(monkeypatch, {})
    monkeypatch.setattr(local_ai, "status", lambda: (True, "Ready"))
    asked = []
    real = extraction.extract
    monkeypatch.setattr(extraction, "extract", lambda p, local=False: asked.append(local) or real(p))
    assert workflow.tidy_up() == 1 and asked
    assert db.row("SELECT 1 FROM audit_log WHERE invoice_id=? AND action='Read again automatically'", (iid,))


def test_without_the_local_ai_a_poor_reading_waits_for_a_person(monkeypatch, erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    db.execute("UPDATE invoices SET status='NEEDS_REVIEW', extraction_method='Offline' WHERE id=?", (iid,))
    misfiled(monkeypatch, {})
    monkeypatch.setattr(local_ai, "status", lambda: (False, "not running"))
    assert workflow.tidy_up() == 0 and workflow.get(iid)[0]["status"] == "NEEDS_REVIEW"


def test_a_slow_ai_reading_does_not_hold_up_other_bills(monkeypatch, erp):
    """The local AI can take minutes on one bill; meanwhile other bills are read and checked as normal."""
    import threading
    import time
    from conftest import SAMPLES
    slow_started, release = threading.Event(), threading.Event()
    real = extraction.extract

    slow_path = []

    def extract(path, local=False):
        if str(path) in slow_path:
            slow_started.set()
            release.wait(20)                         # "the local AI is thinking"
        return real(path, local=local)
    monkeypatch.setattr(extraction, "extract", extract)
    monkeypatch.setattr(extraction, "kind", lambda path: "invoice")
    data = (SAMPLES / "Invoice_B_ShreeGanesh_clean.pdf").read_bytes()
    slow, _ = workflow.store_file("slow bill.pdf", data, "upload")
    slow_path.append(workflow.get(slow)[0]["file_path"])
    t = threading.Thread(target=workflow.process, args=(slow,))
    t.start()
    assert slow_started.wait(10)
    fast, _ = workflow.store_file("Invoice_A_ShreeGanesh_debit_note.pdf",
                                  (SAMPLES / "Invoice_A_ShreeGanesh_debit_note.pdf").read_bytes(), "upload")
    t0 = time.time()
    status = workflow.process(fast)
    assert status != "RECEIVED" and time.time() - t0 < 15            # not stuck behind the slow one
    assert workflow.process(slow) == "RECEIVED"                        # same bill twice: no second reading
    release.set()
    t.join(30)
    assert workflow.get(slow)[0]["status"] != "RECEIVED"
