"""Setting InvoiceDesk up against Glint's own Tally company: ledger detection, readiness, creating suppliers."""
from conftest import add_invoice
from test_web_security import client, flash, make_user

import mock_tally
from app import config, db, tally, tally_setup, workflow


def test_ledgers_are_detected_from_tally_gst_settings_per_rate():
    rows, _ = tally_setup.detect_ledgers()
    got = {r["key"]: r["suggested"] for r in rows}
    assert got["cgst_ledger_18"] == "Input CGST @9%" and got["sgst_ledger_18"] == "Input SGST @9%"
    assert got["igst_ledger_18"] == "Input IGST @18%" and got["cgst_ledger_5"] == "Input CGST @2.5%"
    assert got["purchase_ledger_18"] == "Purchase GST @18%"
    assert got["purchase_ledger_interstate_18"] == "Interstate Purchase GST @18%"
    assert got["other_charges_ledger"] == "Freight Inward" and got["round_off_ledger"] == "Round Off"


def test_differently_named_company_ledgers_are_still_found(monkeypatch):
    """A company that names ledgers its own way: one CGST/SGST ledger with no rate, IGST by rate, single purchase."""
    real = dict(mock_tally.LEDGERS)
    mock_tally.LEDGERS.clear()
    mock_tally.LEDGERS.update({"Input C.G.S.T.": "", "Input S.G.S.T.": "", "IGST Input 18%": "", "IGST Input 5%": "",
                               "Purchase - Packing Material": "", "Output CGST": "", "Round Off A/c": "",
                               "Freight & Cartage": ""})
    # tax ledgers named without 'cgst' letters together still carry Tally's duty head
    try:
        tally._cache.update(t=0, ledgers=None)
        rows, _ = tally_setup.detect_ledgers()
        got = {r["key"]: r["suggested"] for r in rows}
        assert got["igst_ledger_18"] == "IGST Input 18%" and got["igst_ledger_5"] == "IGST Input 5%"
        assert got["purchase_ledger_18"] == "Purchase - Packing Material"
        assert got["round_off_ledger"] == "Round Off A/c" and got["other_charges_ledger"] == "Freight & Cartage"
        assert got["cgst_ledger_18"] != "Output CGST"           # never post input tax to an output ledger
    finally:
        mock_tally.LEDGERS.clear()
        mock_tally.LEDGERS.update(real)
        tally._cache.update(t=0, ledgers=None)


def test_saved_ledger_mapping_is_used_when_posting(erp):
    make_user("root", "admin")
    mock_tally.LEDGERS["GST Purchases 18 Percent"] = ""
    try:
        r = client("root").post("/mapping/ledgers", data={"purchase_ledger_18": "GST Purchases 18 Percent"})
        assert "Ledger mapping saved" in flash(r)
        assert tally.ledger_name("purchase_ledger", 18) == "GST Purchases 18 Percent"
        assert "Not in Tally" in flash(client("root").post("/mapping/ledgers", data={"purchase_ledger_18": "Made Up Ledger"}))
        iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
        workflow.approve(iid, "root")
        assert workflow.get(iid)[0]["status"] == "POSTED"
        xml = next(f for f in mock_tally.OUT.glob("*.xml") if "SGP/2026-27/1377" in f.read_text()).read_text()
        assert "<LEDGERNAME>GST Purchases 18 Percent</LEDGERNAME>" in xml
    finally:
        config.save_values("tally", {"purchase_ledger_18": ""})
        del mock_tally.LEDGERS["GST Purchases 18 Percent"]


def test_readiness_lists_missing_supplier_and_creates_it_in_tally(erp):
    make_user("boss", "approver")
    del mock_tally.LEDGERS["Shree Ganesh Packaging Industries"]
    tally._cache.update(t=0, ledgers=None)
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    ready = tally_setup.readiness()
    assert [v["gstin"] for v in ready["vendors"]] == ["27AAQFS7310B1Z9"]
    assert ready["vendors"][0]["name"] == "Shree Ganesh Packaging Industries"      # name from Glint's PO
    page = client("boss").get("/mapping").text
    assert "Suppliers with no ledger in Tally" in page
    r = client("boss").post("/mapping/create-vendors", data={"gstin": "27AAQFS7310B1Z9",
                                                              "name_27AAQFS7310B1Z9": "Shree Ganesh Packaging Industries"})
    assert "Created in Tally: Shree Ganesh Packaging Industries" in flash(r)
    assert mock_tally.LEDGERS["Shree Ganesh Packaging Industries"] == "27AAQFS7310B1Z9"
    assert tally_setup.readiness()["vendors"] == []
    workflow.approve(iid, "boss")
    assert workflow.get(iid)[0]["status"] == "POSTED"


def test_readiness_flags_missing_gst_ledger_and_stock_item(erp):
    iid = add_invoice("Invoice_A_ShreeGanesh_debit_note.pdf")
    saved_l, saved_i = mock_tally.LEDGERS.pop("Input SGST @9%"), mock_tally.ITEMS.pop("Flip-top Cap 24mm White")
    try:
        ready = tally_setup.readiness()
        assert [l["name"] for l in ready["ledgers"]] == ["Input SGST @9%"]
        assert [i["code"] for i in ready["stock_items"]] == ["PK-CAP-24"]
    finally:
        mock_tally.LEDGERS["Input SGST @9%"], mock_tally.ITEMS["Flip-top Cap 24mm White"] = saved_l, saved_i


def test_vouchers_use_tallyprime_import_format_and_carry_gst_details(erp):
    iid = add_invoice("Invoice_C_Vasundhara_waiting_GRN.pdf")
    inv, lines = workflow.get(iid)
    xml, _, _ = tally.build_purchase(inv, lines)
    for tag in ("<TALLYREQUEST>Import</TALLYREQUEST>", "<TYPE>Data</TYPE>", "<ID>Vouchers</ID>",
                "<SVCURRENTCOMPANY>Glint Cosmetics Pvt Ltd</SVCURRENTCOMPANY>", "<PARTYGSTIN>24AACCV4417D1ZQ</PARTYGSTIN>",
                "<STATENAME>Gujarat</STATENAME>", "<PLACEOFSUPPLY>Maharashtra</PLACEOFSUPPLY>",
                "<GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE>"):
        assert tag in xml, tag


def test_gst_purchase_ledger_preferred_over_old_cst_one():
    real = dict(mock_tally.LEDGERS)
    mock_tally.LEDGERS.update({"Input Cst @5% (N)": "", "Purchase @5% GST": ""})
    try:
        tally._cache.update(t=0, ledgers=None)
        rows, _ = tally_setup.detect_ledgers()
        got = {r["key"]: r["suggested"] for r in rows}
        assert got["purchase_ledger_5"] in ("Purchase GST @5%", "Purchase @5% GST")
    finally:
        mock_tally.LEDGERS.clear()
        mock_tally.LEDGERS.update(real)
        tally._cache.update(t=0, ledgers=None)


def test_input_named_tax_ledgers_preferred_and_ecl_never_suggested():
    real = dict(mock_tally.LEDGERS)
    mock_tally.LEDGERS.clear()
    mock_tally.LEDGERS.update({"CGST (CENTRAL TAX) @9% W.E.F.15/11/2017": "", "9% CGST-Input": "", "9% SGST-Input": "",
                               "ECL IGST": "", "18% IGST-Input": "", "Purchase GST @18%": "", "Round Off": ""})
    try:
        tally._cache.update(t=0, ledgers=None)
        rows, _ = tally_setup.detect_ledgers()
        got = {r["key"]: r["suggested"] for r in rows}
        assert got["cgst_ledger_18"] == "9% CGST-Input" and got["igst_ledger_18"] == "18% IGST-Input"
        assert "ECL IGST" not in got.values()
    finally:
        mock_tally.LEDGERS.clear()
        mock_tally.LEDGERS.update(real)
        tally._cache.update(t=0, ledgers=None)


def test_glints_purchase_gst_voucher_type_is_suggested_and_used(erp):
    from test_web_security import client, flash, make_user
    rows, _ = tally_setup.detect_ledgers()
    got = {r["key"]: r["suggested"] for r in rows}
    assert got["purchase_voucher_type"] == "PURCHASE GST" and got["debit_note_voucher_type"] == "Debit Note"
    make_user("root", "admin")
    try:
        assert "Ledger mapping saved" in flash(client("root").post("/mapping/ledgers", data={"purchase_voucher_type": "PURCHASE GST"}))
        assert "Not in Tally" in flash(client("root").post("/mapping/ledgers", data={"purchase_voucher_type": "Purchase Bills"}))
        iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
        workflow.approve(iid, "root")
        v = next(v for v in mock_tally.VOUCHERS if v["ref"] == "SGP/2026-27/1377")
        assert v["type"] == "PURCHASE GST" and v["no"] == "SGP/2026-27/1377"
    finally:
        config.save_values("tally", {"purchase_voucher_type": "Purchase"})


def test_bill_typed_in_by_hand_as_voucher_number_is_not_posted_again(erp):
    mock_tally.VOUCHERS.append({"mid": 9001, "no": "SGP/2026-27/1377", "type": "Purchase",
                                "party": "Shree Ganesh Packaging Industries", "ref": ""})   # accountant's own entry
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "boss")
    inv = workflow.get(iid)[0]
    assert inv["status"] == "POSTED" and inv["tally_status"].startswith("Already in Tally")
    assert sum(v["no"] == "SGP/2026-27/1377" for v in mock_tally.VOUCHERS) == 1


def test_mapping_page_reads_tally_once_and_stays_quick_with_a_big_company(erp, monkeypatch):
    import time
    from test_web_security import client, make_user
    big_items = {f"ITEM-{i:05d}-PACK": "Nos" for i in range(54713)}
    big_ledgers = {f"Supplier {i}": "" for i in range(4900)}
    mock_tally.ITEMS.update(big_items)
    mock_tally.LEDGERS.update(big_ledgers)
    calls = []
    real = tally._collection
    monkeypatch.setattr(tally, "_collection", lambda t, *a, **k: calls.append(t) or real(t, *a, **k))
    make_user("boss", "approver")
    try:
        t0 = time.time()
        page = client("boss").get("/mapping")
        took = time.time() - t0
        assert page.status_code == 200 and "Which Tally ledgers" in page.text
        assert calls.count("StockItem") == 1 and calls.count("Ledger") == 1
        assert len(page.text) < 1_500_000 and took < 20, (len(page.text), took)
        r = client("boss").post("/mapping/item", data={"item_key": "X1", "tally_stock_item": "ITEM-00042-PAK"})
        assert "not a stock item in Tally" in r.text and "ITEM-00042-PACK" in r.text
    finally:
        for k in big_items:
            mock_tally.ITEMS.pop(k, None)
        for k in big_ledgers:
            mock_tally.LEDGERS.pop(k, None)
        tally._cache.update(t=0, items=None, ledgers=None)


def test_bill_typed_in_under_another_purchase_type_is_not_posted_again(erp):
    """The app now posts as PURCHASE GST; the accountant's own entry under plain "Purchase" still counts."""
    mock_tally.HISTORY.append({"type": "Purchase", "no": "SGP/2026-27/1377", "party": "Shree Ganesh Packaging Industries",
                               "ref": "", "ledgers": []})
    config.save_values("tally", {"purchase_voucher_type": "PURCHASE GST", "mapping_saved_by_hand": "yes"})
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "boss")
    inv = workflow.get(iid)[0]
    assert inv["status"] == "POSTED" and inv["tally_status"].startswith("Already in Tally"), inv["tally_status"]
    assert not any(v["no"] == "SGP/2026-27/1377" for v in mock_tally.VOUCHERS)    # nothing new was posted
    config.save_values("tally", {"purchase_voucher_type": "Purchase", "mapping_saved_by_hand": ""})
