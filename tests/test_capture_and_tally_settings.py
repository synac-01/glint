"""The fields accounts asked to capture, and connecting InvoiceDesk to Glint's own TallyPrime."""
import io

import openpyxl
from conftest import TALLY_PORT, add_invoice
from test_web_security import client, flash, make_user

import mock_tally
from app import config, db, workflow


def test_every_requested_field_is_captured_from_the_invoice(erp):
    iid = add_invoice("Invoice_A_ShreeGanesh_debit_note.pdf")
    inv, lines = workflow.get(iid)
    assert inv["vendor_gstin"] == "27AAQFS7310B1Z9"
    assert inv["vendor_name"].startswith("Shree Ganesh Packaging")
    assert inv["invoice_no"] == "SGP/2026-27/1342" and inv["invoice_date"] == "2026-12-08"
    assert [(l["description"], l["packing"], l["qty"], l["taxable"]) for l in lines] == [
        ("PET Bottle 100ml Clear", "250 x 40 BOX", 10000, 62000),
        ("Flip-top Cap 24mm White", "2000 x 5 BAG", 10000, 19500),
        ("Printed Mono Carton Face Wash 100ml", "500 x 20 BUNDLE", 10000, 34000)]
    assert (inv["cgst"], inv["sgst"], inv["igst"], inv["total"]) == (10395, 10395, 0, 136290)


def test_captured_details_panel_shows_the_fields(erp):
    make_user("clerk", "accounts")
    iid = add_invoice("Invoice_A_ShreeGanesh_debit_note.pdf")
    page = client("clerk").get(f"/invoice/{iid}").text
    panel = page[page.index("Captured details"):page.index("<!-- ACTIONS -->")]
    for text in ("27AAQFS7310B1Z9", "SGP/2026-27/1342", "08-12-2026", "PET Bottle 100ml Clear", "250 x 40 BOX",
                 "62,000.00", "10,395.00", "1,36,290.00", "IGST"):
        assert text in panel, text


def test_packing_can_be_corrected_by_hand(erp):
    make_user("clerk", "accounts")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    inv, lines = workflow.get(iid)
    l = lines[0]
    form = {k: str(inv[k] or "") for k in ("vendor_name", "vendor_gstin", "invoice_no", "invoice_date", "po_number",
                                           "taxable_value", "cgst", "sgst", "igst", "total")}
    form.update(l_description=l["description"], l_item_code=l["item_code"], l_qty=str(l["qty"]), l_rate=str(l["rate"]),
                l_taxable=str(l["taxable"]), l_gst_rate="18", l_packing="100 x 50 BUNDLE")
    client("clerk").post(f"/invoice/{iid}/save", data=form)
    assert workflow.get(iid)[1][0]["packing"] == "100 x 50 BUNDLE"


def test_excel_export_has_one_row_per_item_with_all_fields(erp):
    make_user("clerk", "accounts")
    add_invoice("Invoice_A_ShreeGanesh_debit_note.pdf")
    wb = openpyxl.load_workbook(io.BytesIO(client("clerk").get("/reports/export.xlsx").content))
    ws = wb["Invoice Lines"]
    head = [c.value for c in ws[1]]
    row = dict(zip(head, [c.value for c in ws[2]]))
    assert head[:8] == ["Inv ID", "Supplier", "GST Number", "Invoice No", "Invoice Date", "Line", "Item", "Packing"]
    assert (row["Packing"], row["Quantity"], row["Value (taxable)"], row["CGST"], row["SGST"], row["IGST"], row["Invoice Total"]) \
        == ("250 x 40 BOX", 10000, 62000, 5580, 5580, 0, 136290)


def test_packing_is_shown_under_the_item_on_the_tally_voucher(erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "boss")
    xml = next(f for f in mock_tally.OUT.glob("*.xml") if "SGP/2026-27/1377" in f.read_text()).read_text()
    assert "<BASICUSERDESCRIPTION>Packing: 500 x 10 BUNDLE</BASICUSERDESCRIPTION>" in xml


def test_admin_connects_to_tally_and_sees_its_open_companies():
    make_user("root", "admin")
    c = client("root")
    r = c.post("/settings/tally", data={"host": "127.0.0.1", "port": str(TALLY_PORT), "company": "Wrong Co",
                                        "voucher_mode": "item", "auto_post": "yes"})
    assert "Companies open there: Glint Cosmetics Pvt Ltd" in flash(r) and "is not open" in flash(r)
    r = c.post("/settings/tally", data={"host": "127.0.0.1", "port": str(TALLY_PORT), "company": "Glint Cosmetics Pvt Ltd",
                                        "voucher_mode": "item", "auto_post": "yes"})
    assert "Approved invoices will post here" in flash(r)
    assert config.get("tally", "company") == "Glint Cosmetics Pvt Ltd" and config.get_int("tally", "port") == TALLY_PORT
    assert "Glint Cosmetics Pvt Ltd" in c.get("/settings").text


def test_bad_tally_address_is_refused_and_unreachable_tally_explained():
    make_user("root", "admin")
    c = client("root")
    assert "Enter the PC name" in flash(c.post("/settings/tally", data={"host": "http://x", "port": "abc", "company": "G"}))
    r = c.post("/settings/tally", data={"host": "127.0.0.1", "port": "1", "company": "Glint Cosmetics Pvt Ltd"})
    assert "Check that TallyPrime is open" in flash(r)
    c.post("/settings/tally", data={"host": "127.0.0.1", "port": str(TALLY_PORT), "company": "Glint Cosmetics Pvt Ltd"})


def test_saving_settings_keeps_the_rest_of_config_ini():
    before = config.CONFIG_PATH.read_text()
    config.save_values("tally", {"company": "Glint Cosmetics Pvt Ltd"})
    after = config.CONFIG_PATH.read_text()
    assert after.count("\n;") == before.count("\n;")          # every comment line kept
    assert "[matching]" in after and config.get("company", "gstin") == "27AACCG1285E1ZT"
