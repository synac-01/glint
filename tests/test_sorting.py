"""Bills, POs and GRNs can all be dropped in one place: POs and GRNs are recognised from the page and moved to
PO & GRN, bills stay bills, and bills waiting for that PO/GRN are checked again."""
from pathlib import Path

import pytest
from conftest import SAMPLES, add_invoice

from app import db, erp_import, extraction, ocr, workflow


def page(text):
    return lambda path, *a, **k: ([[(0, 0, 1, 1, w, 1.0) for w in text.split()]], "text")


@pytest.mark.parametrize("text, kind", [
    ("GLINT COSMETICS PVT LTD PURCHASE ORDER Order No PM/26-27/795", "po"),
    ("GOODS RECEIPT NOTE GRN No GRN/PM/26-27/04896 Invoice No 206", "grn"),       # mentions the invoice: still a GRN
    ("TAX INVOICE Original for recipient", "invoice"),
    ("TAX INVOICE ... GRN noted by stores", "invoice"),                         # Top Seal: a bill that mentions a GRN
    ("INVOICE No 792 V LINK DIGITAL", "invoice"),
    ("Bill of Supply composition dealer", "invoice"),
])
def test_what_the_page_says_decides_the_kind(monkeypatch, text, kind):
    monkeypatch.setattr(ocr, "pages", page(text))
    assert extraction.kind(Path("x.pdf")) == kind


def test_a_page_with_no_clue_asks_the_local_ai_and_defaults_to_a_bill(monkeypatch):
    monkeypatch.setattr(ocr, "pages", page("Shree Ganesh Packaging 1000 PCS"))
    monkeypatch.setattr(extraction, "_local", lambda p, s, pr: {"kind": "grn"})
    assert extraction.kind(Path("x.pdf")) == "grn"
    monkeypatch.setattr(extraction, "_local", lambda p, s, pr: None)            # not installed
    assert extraction.kind(Path("x.pdf")) == "invoice"


def test_a_po_dropped_with_the_bills_moves_to_po_and_grn(monkeypatch, erp):
    po_pdf = SAMPLES / "Invoice_B_ShreeGanesh_clean.pdf"                        # any file; the page text decides
    iid = workflow.store_file("PO scan 0795.pdf", po_pdf.read_bytes() + b"%0795", "upload")[0]
    seen = {}
    monkeypatch.setattr(extraction, "kind", lambda path: "po")
    monkeypatch.setattr(erp_import, "import_file",
                        lambda name, content, kind=None, username="system": seen.update(name=name, kind=kind) or ("po", 3))
    db.execute("UPDATE invoices SET status='RECEIVED' WHERE id=?", (iid,))
    assert workflow.process(iid) == "MOVED"
    assert seen["kind"] == "po" and workflow.get(iid)[0] is None
    assert db.row("SELECT 1 FROM audit_log WHERE action LIKE '%is a PO: moved to PO & GRN%'")
    assert workflow.process(iid) == "MOVED"                                     # a second look is harmless


def test_bills_are_still_read_as_bills(monkeypatch, erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    inv = workflow.get(iid)[0]
    assert inv and inv["invoice_no"] and inv["status"] != "RECEIVED"


def test_a_button_address_opened_as_a_page_goes_back_to_its_page(erp):
    from test_web_security import client, make_user
    make_user("boss", "admin")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    r = client("boss").get(f"/invoice/{iid}/reextract", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/invoice/{iid}"
    r = client("boss").get("/settings/local-ai", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/settings"


def test_a_bill_dropped_on_the_po_and_grn_page_goes_to_invoices(monkeypatch, erp):
    from test_web_security import client, make_user
    make_user("boss", "admin")
    monkeypatch.setattr(erp_import, "kind_of", lambda name, content: "invoice")
    pdf = (SAMPLES / "Invoice_B_ShreeGanesh_clean.pdf").read_bytes()
    r = client("boss").post("/erp/upload", files={"files": ("bill 1377.pdf", pdf, "application/pdf")},
                            data={"kind": "auto"}, follow_redirects=False)
    assert r.status_code == 303 and "sent to Invoices" in r.headers["location"].replace("+", " ").replace("%20", " ")
    assert db.row("SELECT 1 FROM invoices WHERE file_name='bill 1377.pdf'")


def test_dashboard_says_everything_goes_in_one_place(erp):
    from test_web_security import client, make_user
    make_user("boss", "admin")
    assert "Drop bills, POs and GRNs here" in client("boss").get("/").text
