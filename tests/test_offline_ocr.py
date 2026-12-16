"""Reading without AI: built-in OCR for scans, and the rules that turn OCR text into invoice fields."""
from conftest import SAMPLES

import mock_tally
from app import extraction, matching, offline_reader as R, tally


def test_sideways_scanned_invoice_is_read_without_ai(tmp_path):
    import pypdfium2 as pdfium
    img = pdfium.PdfDocument(str(SAMPLES / "Invoice_B_ShreeGanesh_clean.pdf"))[0].render(scale=200 / 72).to_pil()
    scan = tmp_path / "phone_photo.png"
    img.rotate(90, expand=True).save(scan)                      # photographed sideways
    d, method, notes = extraction.extract(scan)
    assert method == "Offline" and "OCR" in notes
    assert d["vendor_gstin"] == "27AAQFS7310B1Z9" and d["invoice_no"] == "SGP/2026-27/1377"
    assert d["invoice_date"] == "2026-12-09" and d["total"] == 20060 and d["taxable_value"] == 17000
    assert d["cgst"] == d["sgst"] == 1530
    (line,) = d["lines"]
    assert (line["qty"], line["rate"], line["gst_rate"]) == (5000, 3.4, 18)


def row(*cells, y=100, h=20):
    """A text row as OCR returns it: (x0, y0, x1, y1, text, conf) for each cell."""
    ws = [(x, y, x + 10 * len(t), y + h, t, 0.9) for x, t in cells]
    return {"cy": y + h / 2, "h": h, "w": ws, "text": " ".join(t for _, t in cells)}


def test_ocr_number_quirks():
    nums = lambda *cells: [v for _, v, _ in R._nums(row(*cells), pure=True)]
    assert nums((100, "16.992.000 NOS"), (300, "2,58,278.40")) == [16992, 258278.40]   # dots as thousands, unit stuck on
    assert nums((100, "1,350PCS"), (300, "399. 62"), (500, "4,440.20|18.00")) == [1350, 399.62, 4440.20, 18]
    assert nums((100, "(-)0.40")) == [] and R._qty("0009") == 6000                        # upside-down 6000


def test_item_line_found_by_arithmetic_whatever_the_layout():
    r = row((50, "1"), (120, "POLY POUCH PINK"), (500, "39239090"), (650, "6000"), (750, "14.75"),
            (850, "18.00"), (950, "88500.00"))
    (line,) = R._lines([r])
    assert (line["qty"], line["rate"], line["taxable"], line["gst_rate"], line["hsn"]) == (6000, 14.75, 88500, 18, "39239090")
    # 4.55 x 1000 = 4550 also multiplies out; the whole-number quantity wins
    (line,) = R._lines([row((100, "1000"), (200, "4.550"), (300, "1000"), (400, "18.00"), (500, "819.00"), (600, "4550.00"))])
    assert (line["qty"], line["rate"]) == (1000, 4.55)


def test_gstin_letters_and_digits_fixed_by_checksum():
    assert R._gstins("GSTIN: 27ZZXQP1088K1Z0") == ["27ZZXQP1088K1ZO"]          # last character is the letter O
    assert R._gstins("399629003996227YYWQR1001M1Z9") == ["27YYWQR1001M1Z9"]    # digits run into it
    assert R._gstins("GSTIN 27AAQFS7310B1Z8") == []                            # wrong check digit: not a GSTIN


def test_item_codes_cut_where_ocr_glued_text_on():
    assert R._code_in("POLYPOUCH-18SUNRISEFAMILYPACK") == "POLYPOUCH-18"
    assert R._code_in("ITEMCODE-JAR-250ML-0042-ALOEBODYGEL") == "JAR-250ML-0042"
    assert R._code_in("NO.OF PLIES-5PLY BOX-300X200X150-OD-0077") == "BOX-300X200X150-OD-0077"


def test_grn_with_one_column_per_item():
    rows = [row((300, "GRN NO"), (500, "GRN/PM/26-27/00101"), (700, "GRN/PM/26-27/00102"), y=100),
            row((300, "ITEM CODE"), (500, "Poly Pouch-18"), (700, "Poly Pouch- 17"), y=200),
            row((300, "PO Number"), (500, "PO/PM/26-27/0500"), (700, "PO/PM/26-27/0500"), y=300),
            row((300, "Qty Received"), (500, "18000"), (700, "0009"), y=400),
            row((300, "Rejected/Short"), (700, "200"), y=500)]
    a, b = R._grn_across(rows)
    assert (a["grn_number"], a["received_qty"], a["rejected_qty"], a["po_number"]) == ("GRN/PM/26-27/00101", 18000, 0, "PO/PM/26-27/0500")
    assert (b["item_code"], b["received_qty"], b["rejected_qty"]) == ("Poly Pouch- 17", 6000, 200)


def test_matching_copes_with_words_run_together():
    po = lambda code, desc: {"item_code": code, "description": desc, "hsn": "", "qty": 0, "rate": 0}
    line = {"item_code": "", "description": "POLYPOUCHPINK", "hsn": "", "qty": 6000, "rate": 14.75}
    pink, red = po("Poly Pouch-17", "Soft poly pouch, Color-DARK PINK"), po("Poly Pouch-16", "Soft poly pouch, Color-RED")
    assert matching._score(line, pink) >= 70 > matching._score(line, red)
    assert matching.code_key("BOX-0D-0077") == matching.code_key("BOX-OD-0077")


def test_stock_item_found_despite_a_lost_letter_but_never_on_a_near_tie(erp):
    items = {"Poly Pouch - 17": "PCS", "Poly Pouch - 18": "PCS"}
    mock_tally.ITEMS.update(items)
    tally._cache.update(t=0, items=None, ledgers=None)
    try:
        assert tally.stock_item("POLYPUCH-17", "scan text")[0] == "Poly Pouch - 17"
        mock_tally.ITEMS["Poly Pouch - 17A"] = "PCS"
        tally._cache.update(t=0, items=None, ledgers=None)
        try:
            tally.stock_item("POLYPUCH-17", "scan text")
            assert False, "two close candidates must not be guessed"
        except tally.TallyError as e:
            assert "Map it under Item Mapping" in str(e)
    finally:
        for k in list(items) + ["Poly Pouch - 17A"]:
            mock_tally.ITEMS.pop(k, None)
        tally._cache.update(t=0, items=None, ledgers=None)
