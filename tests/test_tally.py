"""Tally posting: vouchers must balance, never post twice, and fail safely."""
import random
from xml.etree import ElementTree as ET

from conftest import SAMPLES, TALLY, add_invoice

import mock_tally
from app import db, erp_import, tally, workflow


def _balance(xml):
    v = ET.fromstring(xml).find(".//VOUCHER")
    amounts = [float(e.findtext("AMOUNT")) for e in v.iter("LEDGERENTRIES.LIST")]
    amounts += [float(e.findtext("AMOUNT")) for e in v.iter("ALLINVENTORYENTRIES.LIST")]
    return round(sum(amounts), 2)


def test_300_random_invoices_all_produce_balanced_vouchers():
    """Fuzz: random quantities, rates, discounts, GST mixes, freight and round-off."""
    rng = random.Random(7)
    items = list(mock_tally.ITEMS)
    for n in range(300):
        inter = rng.random() < 0.4
        lines, tax = [], 0.0
        for i in range(rng.randint(1, 6)):
            qty = rng.choice([1, 3, 7.5, 120, 9999])
            rate = round(rng.uniform(0.5, 5000), 2)
            disc = round(qty * rate * rng.choice([0, 0, 0.05]), 2)
            taxable = round(qty * rate - disc, 2)
            g = rng.choice([5, 18, 18, 28])
            lines.append({"item_code": "", "description": rng.choice(items), "uom": "Nos", "qty": qty,
                          "rate": rate, "discount": disc, "taxable": taxable, "gst_rate": g})
            tax += taxable * g / 100
        taxable = round(sum(l["taxable"] for l in lines), 2)
        freight = rng.choice([0, 0, 450, 2400])
        tax = round(tax, 2)
        exact = taxable + tax + freight
        total = round(exact)
        inv = {"id": n, "vendor_name": "Shree Ganesh Packaging Industries",
               "vendor_gstin": "24AACCV4417D1ZQ" if inter else "27AAQFS7310B1Z9", "invoice_no": f"F{n}",
               "invoice_date": "2026-12-08", "po_number": "X", "taxable_value": taxable,
               "cgst": 0 if inter else round(tax / 2, 2), "sgst": 0 if inter else round(tax - round(tax / 2, 2), 2),
               "igst": tax if inter else 0, "other_charges": freight, "round_off": round(total - exact, 2), "total": total}
        xml, _, _ = tally.build_purchase(inv, lines)
        assert _balance(xml) == 0, f"invoice {n} does not balance"


def _approve_ready(sample, erp_needed=True):
    iid = add_invoice(sample)
    assert workflow.get(iid)[0]["status"] == "PENDING_APPROVAL"
    return iid


def test_approve_posts_purchase_and_debit_note_and_both_balance(erp):
    iid = _approve_ready("Invoice_A_ShreeGanesh_debit_note.pdf")
    workflow.approve(iid, "approver1")
    inv, _ = workflow.get(iid)
    dn = db.row("SELECT * FROM debit_notes WHERE invoice_id=?", (iid,))
    assert inv["status"] == "POSTED" and inv["tally_voucher_no"] == inv["invoice_no"]   # numbered with the supplier bill no, as Glint does
    assert dn["status"] == "POSTED" and dn["tally_voucher_no"] == "DN/1"
    assert [v["type"] for v in mock_tally.VOUCHERS] == ["PURCHASE GST", "Debit Note"]   # picked from Tally automatically


def test_tally_down_marks_failed_then_retry_posts_once(erp):
    iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")
    TALLY.stop()
    workflow.approve(iid, "approver1")
    inv, _ = workflow.get(iid)
    assert inv["status"] == "POST_FAILED" and "Cannot reach TallyPrime" in inv["tally_status"]
    TALLY.start()
    assert workflow.post(iid, "approver1") is True
    assert workflow.post(iid, "approver1") is True       # second retry is a no-op
    assert len(mock_tally.VOUCHERS) == 1


def test_voucher_already_in_tally_is_not_posted_again(erp):
    iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")
    inv, lines = workflow.get(iid)
    tally.post("purchase", inv, lines=lines)             # someone entered it in Tally by hand
    workflow.approve(iid, "approver1")
    inv, _ = workflow.get(iid)
    assert inv["status"] == "POSTED" and inv["tally_status"].startswith("Already in Tally")
    assert len(mock_tally.VOUCHERS) == 1


def test_missing_ledger_gives_plain_message(erp):
    iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")
    del mock_tally.LEDGERS["Input CGST @9%"]
    try:
        workflow.approve(iid, "approver1")
    finally:
        mock_tally.LEDGERS["Input CGST @9%"] = ""
    assert "do not exist in Tally: Input CGST @9%" in workflow.get(iid)[0]["tally_status"]


def test_discount_line_sends_effective_rate():
    inv = {"id": 1, "vendor_name": "Shree Ganesh Packaging Industries", "vendor_gstin": "27AAQFS7310B1Z9",
           "invoice_no": "D1", "invoice_date": "2026-12-08", "po_number": "", "taxable_value": 900, "cgst": 81,
           "sgst": 81, "igst": 0, "other_charges": 0, "round_off": 0, "total": 1062}
    lines = [{"item_code": "", "description": "PET Bottle 100ml Clear", "uom": "Nos", "qty": 100, "rate": 10,
              "discount": 100, "taxable": 900, "gst_rate": 18}]
    xml, _, _ = tally.build_purchase(inv, lines)
    assert "<RATE>9.0000/Nos</RATE>" in xml and _balance(xml) == 0


def test_demo_rehearsal_clear_and_reuse_the_same_bill(erp):
    """Recording a demo twice with the same bill: clear the app, upload again, approve, post.
    While the first voucher is still in Tally it is never posted twice; once deleted in Tally it posts again."""
    def run():
        for f in ("po_template.xlsx", "grn_template.xlsx"):                 # dropped in again with the bill
            erp_import.import_file(f, (SAMPLES / f).read_bytes())
        iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")      # same file every time: never a duplicate in the app
        workflow.approve(iid, "approver1")
        return workflow.get(iid)[0]

    first = run()
    assert first["status"] == "POSTED" and len(mock_tally.VOUCHERS) == 1
    db.clear_bills()
    second = run()                                                    # old voucher still in Tally
    assert second["tally_status"].startswith("Already in Tally") and len(mock_tally.VOUCHERS) == 1
    mock_tally.VOUCHERS.clear()                                       # deleted in Tally (Alt+D in the Demo company)
    db.clear_bills()
    third = run()
    assert third["status"] == "POSTED" and not third["tally_status"].startswith("Already") and len(mock_tally.VOUCHERS) == 1


def test_an_empty_reply_from_tally_is_not_taken_as_already_posted(erp):
    """Glint's server, 21 Dec: Tally's lookup sent back an empty <VOUCHER/>. The bill was marked 'already in Tally',
    never sent, and the page said Posted. Now it is posted and found in Tally."""
    mock_tally.QUIRKS.add("empty_voucher")
    iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "approver1")
    inv = workflow.get(iid)[0]
    assert inv["status"] == "POSTED" and not inv["tally_status"].startswith("Already")
    assert len(mock_tally.VOUCHERS) == 1 and inv["tally_voucher_no"] == mock_tally.VOUCHERS[0]["no"]


def test_a_voucher_tally_says_it_made_but_cannot_be_found_is_a_failed_post(erp):
    """Never show Posted unless the voucher can be read back from Tally."""
    mock_tally.QUIRKS.add("lose")
    iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "approver1")
    inv = workflow.get(iid)[0]
    assert inv["status"] == "POST_FAILED" and "can't be found" in inv["tally_status"]
    mock_tally.QUIRKS.clear()
    assert workflow.post(iid, "approver1") is True                 # retry once Tally behaves
    assert workflow.get(iid)[0]["status"] == "POSTED" and len(mock_tally.VOUCHERS) == 1


def test_duplicate_check_reads_the_whole_financial_year():
    assert tally._year("20261204") == ("20250401", "20270331")
    assert tally._year("20270115") == ("20250401", "20270331")
    assert tally._year("20260401") == ("20250401", "20270331")


def test_a_voucher_tally_keeps_aside_shows_tallys_own_reason(erp):
    """21 Dec: Tally answered CREATED 0, EXCEPTIONS 1 and the page cut the reply off mid-tag. Now the reason is shown."""
    mock_tally.QUIRKS.add("exception")
    iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "approver1")
    inv = workflow.get(iid)[0]
    assert inv["status"] == "POST_FAILED"
    assert "kept it aside as an exception" in inv["tally_status"] and "O: Import > Exceptions" in inv["tally_status"]
    assert "Created" not in inv["tally_status"] and "<" not in inv["tally_status"]


def test_item_lines_carry_a_godown_so_tally_does_not_set_the_voucher_aside(erp):
    """21 Dec, Glint: 'Godown name in Item Allocations is missing/invalid'. Every item line now names a godown."""
    iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "approver1")
    assert workflow.get(iid)[0]["status"] == "POSTED" and len(mock_tally.VOUCHERS) == 1


def test_a_renamed_main_location_uses_the_companys_own_godown(erp):
    mock_tally.GODOWNS[:] = ["Turbhe Stores"]
    tally._cache.pop("godowns", None)
    iid = _approve_ready("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "approver1")
    assert workflow.get(iid)[0]["status"] == "POSTED"
    tally._cache.pop("godowns", None)
