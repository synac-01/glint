"""Patterns found in Glint's real paperwork (Dec 2026 sample of 10 vendors), rebuilt with made-up data:
short PO numbers, item-code variants, split lines, colour-only lines, taxable freight, wrong item on a GRN,
and POs/GRNs that arrive as scanned PDFs."""
import json

import pytest

from app import db, erp_import, extraction, matching, tally, workflow
import mock_tally

V = "27AAQFS7310B1Z9"   # a vendor in the same state


def po(number, lines, terms="DELIVERED"):
    erp_import.save_records("po", [dict(po_number=number, po_date="2026-10-01", vendor_name="Shree Ganesh Packaging Industries",
                                        vendor_gstin=V, terms=terms, line_no=i, **l) for i, l in enumerate(lines, 1)], "test")


def grn(po_number, rows):
    erp_import.save_records("grn", [dict(grn_number=f"GRN/{i}", grn_date="2026-12-01", po_number=po_number, **r)
                                    for i, r in enumerate(rows, 1)], "test")


def invoice(po_ref, lines, total=None, **kw):
    taxable = round(sum(l["qty"] * l["rate"] for l in lines), 2)
    tax = round(sum(l["qty"] * l["rate"] * l.get("gst_rate", 18) / 100 for l in lines), 2)
    data = dict(vendor_name="Shree Ganesh Packaging Industries", vendor_gstin=V, buyer_gstin="", invoice_no=kw.get("no", "T1"),
                invoice_date="2026-12-05", po_number=po_ref, place_of_supply="", taxable_value=taxable,
                cgst=round(tax / 2, 2), sgst=round(tax - round(tax / 2, 2), 2), igst=0, other_charges=0, round_off=0,
                total=total or round(taxable + tax, 2))
    lines = [dict(dict(item_code="", hsn="", uom="Nos", discount=0, gst_rate=18), **l, taxable=round(l["qty"] * l["rate"], 2))
             for l in lines]
    iid = db.execute("INSERT INTO invoices(status, file_hash, created_at) VALUES ('RECEIVED', ?, ?)", (kw.get("no", "T1"), db.now()))
    workflow.save_fields(iid, data, lines, "system")
    return iid, workflow.evaluate(iid)


def issues(iid):
    return json.loads(workflow.get(iid)[0]["issues"])


def linked_codes(iid):
    return [db.row("SELECT item_code FROM po_lines WHERE id=?", (l["po_line_id"],))["item_code"] if l["po_line_id"] else None
            for l in workflow.get(iid)[1]]


@pytest.mark.parametrize("ref,key", [("PO/PM/26-27/0985", "PM/26-27/985"), ("PM/26-27/985", "PM/26-27/985"),
                                     (" po no: PM/26-27/0985 ", "PM/26-27/985"), ("GC/PO/26-27/0418", "GC/PO/26-27/418")])
def test_po_numbers_written_differently_are_the_same_po(ref, key):
    assert matching.po_key(ref) == key


def test_invoice_quoting_only_the_po_running_number_finds_the_po():
    po("PM/26-27/1381", [dict(item_code="FOIL-WAD-105MM-0007", description="Aluminium foil wad 105MM", hsn="76071110", qty=100000, rate=0.8, gst_rate=18)])
    grn("PO/PM/26-27/1381", [dict(item_code="FOIL-WAD-105MM--0007", description="foil", received_qty=29000, rejected_qty=0)])
    iid, st = invoice("1381", [dict(description="Alu foil lid size 105mm print seal", hsn="76071910", qty=29000, rate=0.8)])
    assert st == "PENDING_APPROVAL" and workflow.get(iid)[0]["po_number"] == "PM/26-27/1381"


def test_item_code_with_different_punctuation_or_prefix_still_matches():
    po("PM/1", [dict(item_code="SHRINK-285 x 440MM-WL-0401", description="POF shrink", qty=1350, rate=2.9, gst_rate=18),
                dict(item_code="CAP-24MM-0204", description="flip top cap", qty=500, rate=2.2, gst_rate=18)])
    grn("PM/1", [dict(item_code="SHRINK-285 x 440MM-WL-0401", received_qty=1350), dict(item_code="CAP-24MM-0204", received_qty=500)])
    iid, st = invoice("PM/1", [dict(item_code="285 x 440MM-WL-0401", description="POF POUCH", qty=1350, rate=2.9),
                               dict(item_code="CAPS-24MM-0204", description="25mm plastic cap", qty=500, rate=2.2)])
    assert st == "PENDING_APPROVAL" and linked_codes(iid) == ["SHRINK-285 x 440MM-WL-0401", "CAP-24MM-0204"]


def test_one_po_line_billed_as_two_invoice_lines_is_not_sent_to_a_similar_item():
    po("PM/723", [dict(item_code="DISP 28 MM-0036 WHITE", description="dispenser white", qty=10130, rate=4.55, gst_rate=18),
                  dict(item_code="DISP 28 MM-0037 BLACK", description="dispenser black", qty=7250, rate=4.55, gst_rate=18)])
    grn("PM/723", [dict(item_code="DISP28 MM-0037 BLACK", received_qty=7250)])
    iid, st = invoice("PM/723", [dict(item_code="DISP-28MM-0037-BLACK-155MM", description="DISP-28MM-0037-BLACK-155MM", qty=6250, rate=4.55),
                                 dict(item_code="DISP-28MM-0037-BLACK-155MM", description="DISP-28MM-0037-BLACK-155MM", qty=1000, rate=4.55)])
    assert st == "PENDING_APPROVAL" and linked_codes(iid) == ["DISP 28 MM-0037 BLACK"] * 2


def test_lines_that_differ_only_by_colour_match_the_right_po_lines():
    colours = ["GOLDEN YELLOW", "RED", "DARK PINK", "PEACOCK GREEN", "SKY BLUE"]
    po("PM/1246", [dict(item_code=f"Pvc Zipper Bag - {15 + i}", description=f"soft PVC pouch 305x65x205 mm, Color - {c}, 150 gauge",
                        qty=50000, rate=14.75, gst_rate=18) for i, c in enumerate(colours)])
    grn("PM/1246", [dict(item_code=f"Pvc Zipper Bag- {15 + i}", received_qty=1000) for i in range(5)])
    billed = ["PEACOCK GREN", "PINK", "SKY BLUE", "GOLDEN YELLOW", "RED"]          # 'GREN' typo as on the real bill
    iid, st = invoice("PM/1246", [dict(description=f"PVC ZIPPER BAG {c}", qty=1000, rate=14.75) for c in billed])
    assert st == "PENDING_APPROVAL"
    assert linked_codes(iid) == ["Pvc Zipper Bag - 18", "Pvc Zipper Bag - 17", "Pvc Zipper Bag - 19", "Pvc Zipper Bag - 15", "Pvc Zipper Bag - 16"]


def test_taxable_freight_on_delivered_po_is_held_and_posts_to_freight_ledger_when_released(erp):
    po("PM/593", [dict(item_code="PET Bottle 100ml Clear", description="PET Bottle 100ml Clear", qty=20000, rate=6.2, gst_rate=18)],
       terms="DELIVERD AT GLINT")
    grn("PM/593", [dict(item_code="PET Bottle 100ml Clear", received_qty=1000)])
    iid, st = invoice("PM/593", [dict(item_code="PET Bottle 100ml Clear", description="PET bottle", qty=1000, rate=6.2),
                                 dict(description="Freight Chg", qty=1, rate=4000, is_charge=True)], no="FR1")
    assert st == "ON_HOLD" and "DELIVERD AT GLINT" in workflow.get(iid)[0]["hold_reason"]
    workflow.override(iid, "approver", "Freight agreed by purchase on call")
    workflow.approve(iid, "approver")
    inv = workflow.get(iid)[0]
    assert inv["status"] == "POSTED", inv["tally_status"]
    xml = next(f for f in (mock_tally.OUT).glob("*.xml") if "FR1" in f.read_text()).read_text()
    assert "<LEDGERNAME>Freight Inward</LEDGERNAME>\n<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>\n<ISPARTYLEDGER>No</ISPARTYLEDGER>\n<AMOUNT>-4000.00</AMOUNT>" in xml


def test_grn_booked_under_wrong_item_code_is_pointed_out():
    po("PM/795", [dict(item_code="CFB-309X234X200MM-OD-1199", description="carton Skailie", qty=3005, rate=36, gst_rate=5),
                  dict(item_code="CFB-309X234X200MM-OD-1224", description="carton Mehek", qty=505, rate=36, gst_rate=5)])
    grn("PM/795", [dict(item_code="CFB- 309X234X200MM-OD-1199", received_qty=496)])
    iid, st = invoice("0795", [dict(item_code="CFB-309*234*200-OD1224", description="carton mehek hand wash", qty=496, rate=36, gst_rate=5)])
    msg = next(i["message"] for i in issues(iid) if i["type"] == "NO_GRN")
    assert st == "ON_HOLD" and "records 496 of CFB- 309X234X200MM-OD-1199" in msg and "wrong item" in msg


def test_po_and_grn_pdfs_are_read_and_stored(monkeypatch, tmp_path):
    po_answer = dict(po_number="PM/26-27/1663", po_date="2026-11-27", vendor_name="V LINK", vendor_gstin=V,
                     delivery_terms="DELIVERED",
                     lines=[dict(item_code="LABEL-GCL325-328-F", description="label", hsn="48114100", qty=1490, uom="PCS", rate=2.98, gst_rate=18)])
    grn_answer = dict(grn_date="2026-12-04", lines=[dict(grn_number="GRN/PM/26-27/04895", po_number="PO/PM/26-27/1663",
                                                         item_code="LABEL-GCL325 -328-F", received_qty=1490, rejected_qty=0)])
    monkeypatch.setattr(extraction, "_ai_call",
                        lambda path, schema, prompt: po_answer if schema is extraction.PO_SCHEMA else grn_answer)
    monkeypatch.setattr(extraction, "_ai_on", lambda: True)
    assert erp_import.import_file("PO of V link bill no 792.pdf", b"%PDF-1.4 scan") == ("po", 1)
    assert erp_import.import_file("GRN of V link bill no 792.pdf", b"%PDF-1.4 scan") == ("grn", 1)
    assert db.row("SELECT po_key FROM grn_lines")["po_key"] == db.row("SELECT po_key FROM po_lines")["po_key"] == "PM/26-27/1663"


def test_unreadable_po_file_without_ai_key_explains_what_went_wrong():
    with pytest.raises(ValueError, match="could not be opened"):
        erp_import.import_file("PO of someone.pdf", b"%PDF-1.4 scan")


def test_po_list_counts_grns_that_quote_the_po_number_differently():
    from test_web_security import client, make_user
    erp_import.save_records("po", [{"po_number": "PM/26-27/985", "po_date": "2026-10-17", "vendor_name": "V", "vendor_gstin": "",
                                    "line_no": 1, "item_code": "A-1", "description": "Box", "hsn": "", "qty": 5, "uom": "NOS",
                                    "rate": 2, "gst_rate": 5}], "t")
    erp_import.save_records("grn", [{"grn_number": "GRN/1", "grn_date": "2026-11-01", "po_number": "PO/PM/26-27/0985",
                                     "item_code": "A-1", "description": "Box", "received_qty": 5, "rejected_qty": 0}], "t")
    make_user("viewer", "accounts")
    c = client("viewer")
    assert "GRN/1" in c.get("/po/PM/26-27/985").text
