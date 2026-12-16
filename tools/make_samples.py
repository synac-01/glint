"""Creates sample PO / GRN exports and sample vendor invoice PDFs in sample_data/ for a test run.
Demo company GSTIN is 27AACCG1285E1ZT (fictitious, Maharashtra) - put it in config.ini [company] gstin to test."""
from pathlib import Path

import openpyxl
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

OUT = Path(__file__).resolve().parent.parent / "sample_data"
OUT.mkdir(exist_ok=True)
BUYER = ("Glint Cosmetics Pvt Ltd", "27AACCG1285E1ZT", "C-216, 217, 218, TTC Industrial Area, MIDC Turbhe, Navi Mumbai 400705, Maharashtra")
GANESH = ("Shree Ganesh Packaging Industries", "27AAQFS7310B1Z9", "W-58, MIDC Taloja, Navi Mumbai 410208, Maharashtra")
VASU = ("Vasundhara Aromatics Pvt Ltd", "24AACCV4417D1ZQ", "Plot 217, GIDC Vapi, Valsad 396195, Gujarat")

PO_ROWS = [
    # po, date, vendor, gstin, line, code, desc, hsn, qty, uom, rate, gst
    ("GC/PO/26-27/0418", "2026-11-20", *GANESH[:2], 1, "PK-BTL-100", "PET Bottle 100ml Clear", "3923", 10000, "Nos", 6.20, 18),
    ("GC/PO/26-27/0418", "2026-11-20", *GANESH[:2], 2, "PK-CAP-24", "Flip-top Cap 24mm White", "3923", 10000, "Nos", 1.85, 18),
    ("GC/PO/26-27/0418", "2026-11-20", *GANESH[:2], 3, "PK-CTN-FW100", "Printed Mono Carton Face Wash 100ml", "4819", 10000, "Nos", 3.40, 18),
    ("GC/PO/26-27/0426", "2026-11-28", *GANESH[:2], 1, "PK-CTN-FW100", "Printed Mono Carton Face Wash 100ml", "4819", 5000, "Nos", 3.40, 18),
    ("GC/PO/26-27/0431", "2026-11-25", *VASU[:2], 1, "RM-FRG-RF22", "Rose Fragrance Oil RF-22", "3302", 50, "Kg", 2850.00, 18),
    ("GC/PO/26-27/0431", "2026-11-25", *VASU[:2], 2, "RM-GLY-995", "Glycerin IP 99.5%", "2905", 400, "Kg", 118.00, 18),
    ("GC/PO/26-27/0431", "2026-11-25", *VASU[:2], 3, "RM-SHB-REF", "Shea Butter Refined", "1515", 120, "Kg", 640.00, 5),
]
GRN_ROWS = [
    # grn, date, po, code, desc, received, accepted, rejected
    ("GC/GRN/26-27/1187", "2026-12-03", "GC/PO/26-27/0418", "PK-BTL-100", "PET Bottle 100ml Clear", 10000, 9800, 200),
    ("GC/GRN/26-27/1187", "2026-12-03", "GC/PO/26-27/0418", "PK-CAP-24", "Flip-top Cap 24mm White", 10000, 10000, 0),
    ("GC/GRN/26-27/1187", "2026-12-03", "GC/PO/26-27/0418", "PK-CTN-FW100", "Printed Mono Carton Face Wash 100ml", 10000, 10000, 0),
    ("GC/GRN/26-27/1192", "2026-12-05", "GC/PO/26-27/0426", "PK-CTN-FW100", "Printed Mono Carton Face Wash 100ml", 5000, 5000, 0),
    ("GC/GRN/26-27/1196", "2026-12-06", "GC/PO/26-27/0431", "RM-FRG-RF22", "Rose Fragrance Oil RF-22", 50, 50, 0),
    ("GC/GRN/26-27/1196", "2026-12-06", "GC/PO/26-27/0431", "RM-GLY-995", "Glycerin IP 99.5%", 400, 400, 0),
]
GRN_LATE = [("GC/GRN/26-27/1203", "2026-12-10", "GC/PO/26-27/0431", "RM-SHB-REF", "Shea Butter Refined", 120, 120, 0)]

# how each item is packed on the vendor's bill: units per pack, pack name
PACKS = {"PK-BTL-100": (250, "BOX"), "PK-CAP-24": (2000, "BAG"), "PK-CTN-FW100": (500, "BUNDLE"),
         "RM-FRG-RF22": (25, "CAN"), "RM-GLY-995": (50, "DRUM"), "RM-SHB-REF": (20, "CTN")}


def packing(code, qty):
    per, name = PACKS.get(code, (0, ""))
    return f"{per} x {int(qty // per)} {name}" if per and qty % per == 0 else ""


PO_HEAD = ["PO No", "PO Date", "Supplier Name", "Supplier GSTIN", "Line", "Item Code", "Item Description", "HSN",
           "Qty", "UOM", "Rate", "GST %"]
GRN_HEAD = ["GRN No", "GRN Date", "PO No", "Item Code", "Item Description", "Received Qty", "Accepted Qty", "Rejected Qty"]


def xlsx(name, head, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(head)
    for r in rows:
        ws.append(list(r))
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = max(12, max(len(str(c.value)) for c in col) + 2)
    wb.save(OUT / name)


def invoice_pdf(name, seller, inv_no, inv_date, po, lines, freight=0.0):
    ss = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(OUT / name), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=12 * mm)
    inter = seller[1][:2] != BUYER[1][:2]
    el = [Paragraph(f"<b>{seller[0]}</b>", ss["Title"]), Paragraph(seller[2], ss["Normal"]),
          Paragraph(f"GSTIN: {seller[1]}", ss["Normal"]), Spacer(1, 6),
          Paragraph("<b>TAX INVOICE</b>", ss["Heading2"])]
    meta = [["Invoice No:", inv_no, "Invoice Date:", inv_date], ["Buyer's PO No:", po, "Place of Supply:", "27-Maharashtra"],
            ["Bill To:", BUYER[0], "Buyer GSTIN:", BUYER[1]], ["", BUYER[2], "", ""]]
    t = Table(meta, colWidths=[30 * mm, 70 * mm, 30 * mm, 50 * mm])
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                           ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold")]))
    el += [t, Spacer(1, 8)]
    cell = ss["Normal"].clone("cell", fontSize=8.5, leading=10)
    rows = [["#", "Item Code", "Description", "HSN", "Packing", "Qty", "UOM", "Rate", "Taxable", "GST %"]]
    taxable = tax = 0
    for i, (code, desc, hsn, q, u, r, g) in enumerate(lines, 1):
        amt = round(q * r, 2)
        taxable += amt
        tax += amt * g / 100
        rows.append([i, Paragraph(code, cell), Paragraph(desc, cell), hsn, Paragraph(packing(code, q), cell), f"{q:g}", u, f"{r:,.2f}", f"{amt:,.2f}", f"{g:g}%"])
    tax = round(tax, 2)
    gross = taxable + tax + freight
    total = round(gross)
    ro = round(total - gross, 2)
    t = Table(rows, colWidths=[6 * mm, 23 * mm, 45 * mm, 11 * mm, 19 * mm, 13 * mm, 10 * mm, 16 * mm, 22 * mm, 12 * mm])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8ecf2")), ("ALIGN", (5, 1), (-1, -1), "RIGHT")]))
    el += [t, Spacer(1, 8)]
    tot = [["Taxable Value", f"{taxable:,.2f}"]]
    if inter:
        tot.append(["IGST", f"{tax:,.2f}"])
    else:
        tot += [["CGST", f"{tax / 2:,.2f}"], ["SGST", f"{tax / 2:,.2f}"]]
    if freight:
        tot.append(["Freight", f"{freight:,.2f}"])
    tot += [["Round Off", f"{ro:,.2f}"], ["Grand Total", f"{total:,.2f}"]]
    t = Table(tot, colWidths=[40 * mm, 35 * mm], hAlign="RIGHT")
    t.setStyle(TableStyle([("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                           ("LINEABOVE", (0, -1), (-1, -1), 0.6, colors.black)]))
    el += [t, Spacer(1, 20), Paragraph(f"For {seller[0]}<br/><br/>Authorised Signatory", ss["Normal"])]
    doc.build(el)
    return {"taxable": round(taxable, 2), "tax": tax, "total": total, "round_off": ro}


if __name__ == "__main__":
    xlsx("po_template.xlsx", PO_HEAD, PO_ROWS)
    xlsx("grn_template.xlsx", GRN_HEAD, GRN_ROWS)
    xlsx("grn_late_delivery.xlsx", GRN_HEAD, GRN_LATE)
    # A: 200 rejected bottles billed + caps billed above PO rate -> debit note
    invoice_pdf("Invoice_A_ShreeGanesh_debit_note.pdf", GANESH, "SGP/2026-27/1342", "08-12-2026", "GC/PO/26-27/0418",
                [("PK-BTL-100", "PET Bottle 100ml Clear", "3923", 10000, "Nos", 6.20, 18),
                 ("PK-CAP-24", "Flip-top Cap 24mm White", "3923", 10000, "Nos", 1.95, 18),
                 ("PK-CTN-FW100", "Printed Mono Carton Face Wash 100ml", "4819", 10000, "Nos", 3.40, 18)])
    # B: clean
    invoice_pdf("Invoice_B_ShreeGanesh_clean.pdf", GANESH, "SGP/2026-27/1377", "09-12-2026", "GC/PO/26-27/0426",
                [("PK-CTN-FW100", "Printed Mono Carton Face Wash 100ml", "4819", 5000, "Nos", 3.40, 18)])
    # C: inter-state (IGST), 18% and 5% lines, freight; shea butter not yet received -> on hold
    invoice_pdf("Invoice_C_Vasundhara_waiting_GRN.pdf", VASU, "VAPL/GST/2627/0591", "10-12-2026", "GC/PO/26-27/0431",
                [("RM-FRG-RF22", "Rose Fragrance Oil RF-22", "3302", 50, "Kg", 2850.00, 18),
                 ("RM-GLY-995", "Glycerin IP 99.5%", "2905", 400, "Kg", 118.00, 18),
                 ("RM-SHB-REF", "Shea Butter Refined", "1515", 120, "Kg", 640.00, 5)], freight=2400)
    print("Samples written to", OUT)
