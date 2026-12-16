"""Money and matching rules: these decide what Glint pays vendors."""
import json

import pytest
from conftest import SAMPLES, add_invoice

from app import db, erp_import, gst, matching, money, workflow


# ---------- amounts ----------
@pytest.mark.parametrize("value,text", [(0, "0.00"), (145140, "1,45,140.00"), (12345678.05, "1,23,45,678.05"),
                                        (-1234.5, "-1,234.50"), (999.999, "1,000.00")])
def test_indian_number_format(value, text):
    assert money.inr(value) == text


def test_amount_in_words_uses_lakh_and_paise():
    assert money.words(145140) == "Rupees One Lakh Forty Five Thousand One Hundred Forty Only"
    assert money.words(2489.8) == "Rupees Two Thousand Four Hundred Eighty Nine and Paise Eighty Only"
    assert money.words(1_00_00_00_000) == "Rupees One Hundred Crore Only"


# ---------- GST ----------
def test_gstin_check_digit_catches_one_character_typo():
    assert gst.gstin_checksum_ok("27AAQFS7310B1Z9")
    assert not gst.gstin_checksum_ok("27AAQFS7310B1Z8")


def _checks(**over):
    inv = {"vendor_gstin": "27AAQFS7310B1Z9", "cgst": 90, "sgst": 90, "igst": 0, "taxable_value": 1000,
           "total": 1180, "other_charges": 0, "round_off": 0}
    inv.update(over)
    lines = [{"description": "x", "qty": 10, "rate": 100, "discount": 0, "taxable": 1000, "gst_rate": 18}]
    return {c["check"]: c for c in gst.verify(inv, lines, None)}


def test_same_state_vendor_charging_igst_is_blocked():
    c = _checks(cgst=0, sgst=0, igst=180)
    assert c["Tax type (same state = CGST+SGST)"]["blocking"]


def test_other_state_vendor_must_charge_igst():
    c = _checks(vendor_gstin="24AACCV4417D1ZQ")
    assert c["Tax type (other state = IGST)"]["blocking"]


def test_total_that_does_not_add_up_is_blocked():
    assert _checks(total=1200)["Invoice total adds up"]["blocking"]


def test_clean_invoice_passes_every_gst_check():
    assert not [k for k, v in _checks().items() if v["blocking"]]


# ---------- three-way match, end to end through the workflow ----------
def test_rejected_material_and_rate_difference_create_exact_debit_note(erp):
    iid = add_invoice("Invoice_A_ShreeGanesh_debit_note.pdf")
    inv, _ = workflow.get(iid)
    assert inv["status"] == "PENDING_APPROVAL"
    dn = db.row("SELECT * FROM debit_notes WHERE invoice_id=?", (iid,))
    lines = {l["type"]: l for l in json.loads(dn["lines"])}
    assert lines["REJECTED"]["qty"] == 200 and lines["REJECTED"]["amount"] == 1240.00   # 200 x 6.20
    assert lines["RATE_DIFF"]["qty"] == 10000 and lines["RATE_DIFF"]["amount"] == 1000.00  # 10000 x 0.10
    assert (dn["taxable"], dn["cgst"], dn["sgst"], dn["total"]) == (2240.0, 201.6, 201.6, 2643.2)


def test_clean_invoice_has_no_debit_note(erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    assert workflow.get(iid)[0]["status"] == "PENDING_APPROVAL"
    assert db.row("SELECT COUNT(*) n FROM debit_notes WHERE invoice_id=?", (iid,))["n"] == 0


def test_missing_grn_holds_invoice_then_late_grn_releases_it(erp):
    iid = add_invoice("Invoice_C_Vasundhara_waiting_GRN.pdf")
    inv, _ = workflow.get(iid)
    assert inv["status"] == "ON_HOLD" and "Shea Butter" in inv["hold_reason"]
    erp_import.import_file("grn_late_delivery.xlsx", (SAMPLES / "grn_late_delivery.xlsx").read_bytes())
    workflow.reevaluate_open()
    assert workflow.get(iid)[0]["status"] == "PENDING_APPROVAL"


def test_invoice_without_po_data_is_held():
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    inv, _ = workflow.get(iid)
    assert inv["status"] == "ON_HOLD" and "not found in ERP data" in inv["hold_reason"]


def test_same_invoice_number_again_is_flagged_duplicate(erp):
    a = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    raw = (SAMPLES / "Invoice_B_ShreeGanesh_clean.pdf").read_bytes() + b"\n% resent copy"
    b, _ = workflow.store_file("resent.pdf", raw, "upload", "tester")
    workflow.process(b)
    assert workflow.get(b)[0]["status"] == "DUPLICATE"
    assert workflow.get(a)[0]["status"] == "PENDING_APPROVAL"


def test_two_waiting_invoices_on_same_po_line_do_not_both_get_debited(erp):
    """Regression for audit finding 1: each used to count the other as already billed."""
    data = dict(vendor_name="Shree Ganesh Packaging Industries", vendor_gstin="27AAQFS7310B1Z9", buyer_gstin="",
                invoice_date="2026-12-09", po_number="GC/PO/26-27/0426", place_of_supply="",
                taxable_value=8500, cgst=765, sgst=765, igst=0, other_charges=0, round_off=0, total=10030)
    line = [dict(item_code="PK-CTN-FW100", description="Printed Mono Carton Face Wash 100ml", hsn="4819",
                 qty=2500, uom="Nos", rate=3.40, discount=0, taxable=8500, gst_rate=18)]
    ids = []
    for no in ("P1", "P2"):
        iid = db.execute("INSERT INTO invoices(status, file_hash, created_at) VALUES ('RECEIVED', ?, ?)", (no, db.now()))
        workflow.save_fields(iid, dict(data, invoice_no=no), line, "system")
        workflow.evaluate(iid)
        ids.append(iid)
    for iid in ids:  # PO 5000 = 2500 + 2500, so neither should be debited
        assert db.row("SELECT COUNT(*) n FROM debit_notes WHERE invoice_id=?", (iid,))["n"] == 0
    # a third one for 2500 more is genuinely over the PO and must be debited
    iid = db.execute("INSERT INTO invoices(status, file_hash, created_at) VALUES ('RECEIVED','P3',?)", (db.now(),))
    workflow.save_fields(iid, dict(data, invoice_no="P3"), line, "system")
    workflow.evaluate(iid)
    dn = db.row("SELECT lines FROM debit_notes WHERE invoice_id=?", (iid,))
    assert sum(l["qty"] for l in json.loads(dn["lines"])) == 2500


def test_future_dated_invoice_is_held(erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    inv, lines = workflow.get(iid)
    workflow.save_fields(iid, dict(inv, invoice_date="2099-01-01"), [dict(l) for l in lines], "tester")
    assert workflow.evaluate(iid) == "ON_HOLD"
    assert "future" in workflow.get(iid)[0]["hold_reason"]


def test_debit_note_totals_split_tax_by_state():
    lines = [{"amount": 1000, "gst_rate": 18}, {"amount": 500, "gst_rate": 5}]
    intra = matching.debit_note_totals(lines, "27AAQFS7310B1Z9")
    inter = matching.debit_note_totals(lines, "24AACCV4417D1ZQ")
    assert intra == {"taxable": 1500.0, "cgst": 102.5, "sgst": 102.5, "igst": 0.0, "total": 1705.0}
    assert inter["igst"] == 205.0 and inter["total"] == 1705.0
