"""Excel exports: invoice register, reconciliation, debit notes, audit trail."""
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import db

HEAD = PatternFill("solid", fgColor="1F3A5F")


def _sheet(wb, title, headers, data):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEAD
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for r in data:
        ws.append(r)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(headers, 1):
        longest = max([len(str(h))] + [len(str(r[i - 1] or "")) for r in data[:200]])
        ws.column_dimensions[get_column_letter(i)].width = min(max(longest + 2, 10), 60)
    return ws


def workbook(status=None):
    wb = Workbook()
    wb.remove(wb.active)
    where, params = ("WHERE status=?", (status,)) if status else ("", ())
    invs = db.rows(f"SELECT * FROM invoices {where} ORDER BY id", params)

    _sheet(wb, "Invoice Register",
           ["ID", "Status", "Vendor", "Vendor GSTIN", "Invoice No", "Invoice Date", "PO No", "Taxable", "CGST", "SGST",
            "IGST", "Total", "Debit Note", "DN Amount", "Hold / Reject Reason", "Approved By", "Approved At",
            "Tally Voucher", "Tally Status", "Posted At", "Read By", "Received", "File"],
           [[i["id"], i["status"], i["vendor_name"], i["vendor_gstin"], i["invoice_no"], i["invoice_date"], i["po_number"],
             i["taxable_value"], i["cgst"], i["sgst"], i["igst"], i["total"],
             *(lambda d: (d["dn_number"], d["total"]) if d else ("", ""))(
                 db.row("SELECT dn_number,total FROM debit_notes WHERE invoice_id=? AND status<>'CANCELLED'", (i["id"],))),
             i["hold_reason"] or i["rejected_reason"] or "", i["approved_by"], i["approved_at"], i["tally_voucher_no"],
             i["tally_status"], i["posted_at"], i["extraction_method"], i["created_at"], i["file_name"]] for i in invs])

    from . import config
    ours = config.company_state_code()
    rows = []
    for i in invs:
        intra = (i["vendor_gstin"] or "")[:2] == ours
        for l in db.rows("SELECT * FROM invoice_lines WHERE invoice_id=? ORDER BY line_no", (i["id"],)):
            tax = round((l["taxable"] or 0) * (l["gst_rate"] or 0) / 100, 2)
            rows.append([i["id"], i["vendor_name"], i["vendor_gstin"], i["invoice_no"], i["invoice_date"], l["line_no"],
                         l["description"], l["packing"] or "", l["qty"], l["uom"], l["rate"], l["taxable"], l["gst_rate"],
                         round(tax / 2, 2) if intra else 0, round(tax / 2, 2) if intra else 0, 0 if intra else tax,
                         i["total"], i["status"]])
    _sheet(wb, "Invoice Lines",
           ["Inv ID", "Supplier", "GST Number", "Invoice No", "Invoice Date", "Line", "Item", "Packing", "Quantity", "UOM",
            "Rate", "Value (taxable)", "GST %", "CGST", "SGST", "IGST", "Invoice Total", "Status"], rows)

    rec = []
    for i in invs:
        for r in db.jload(i["recon"]):
            rec.append([i["id"], i["vendor_name"], i["invoice_no"], i["po_number"], r["line_no"], r["description"],
                        r["po_desc"], r["inv_qty"], r["po_qty"], r["billed_before"], r["grn"], r["received"],
                        r["accepted"], r["rejected"], r["payable_qty"], r["inv_rate"], r["po_rate"], r["inv_gst"],
                        r["po_gst"], r["result"], "; ".join(r["notes"])])
    _sheet(wb, "Reconciliation",
           ["Inv ID", "Vendor", "Invoice No", "PO No", "Line", "Invoice Item", "PO Item", "Inv Qty", "PO Qty",
            "Billed Earlier", "GRN No(s)", "Received", "Accepted", "Rejected", "Payable Qty", "Inv Rate", "PO Rate",
            "Inv GST%", "PO GST%", "Result", "Notes"], rec)

    issues = []
    for i in invs:
        for x in db.jload(i["issues"]):
            if x["severity"] != "info":
                issues.append([i["id"], i["status"], i["vendor_name"], i["invoice_no"], x["severity"].upper(), x["type"], x["message"]])
    _sheet(wb, "Discrepancies", ["Inv ID", "Status", "Vendor", "Invoice No", "Action", "Type", "Detail"], issues)

    dns = db.rows(f"""SELECT d.*, i.vendor_name, i.vendor_gstin, i.invoice_no FROM debit_notes d JOIN invoices i ON i.id=d.invoice_id
                      {where.replace('status', 'i.status')} ORDER BY d.id""", params)
    dnl = []
    for d in dns:
        for l in db.jload(d["lines"]):
            dnl.append([d["dn_number"], d["status"], d["vendor_name"], d["vendor_gstin"], d["invoice_no"], l["reason"],
                        l["description"], l["qty"], l["rate"], l["amount"], l["gst_rate"], d["total"],
                        d["approved_by"], d["tally_voucher_no"], d["tally_status"]])
    _sheet(wb, "Debit Notes", ["DN No", "Status", "Vendor", "GSTIN", "Against Invoice", "Reason", "Item", "Qty", "Rate",
                               "Amount", "GST%", "DN Total (incl GST)", "Approved By", "Tally Voucher", "Tally Status"], dnl)

    log = db.rows("SELECT * FROM audit_log ORDER BY id DESC LIMIT 20000")
    _sheet(wb, "Audit Trail", ["Time", "User", "Invoice ID", "Action", "Details"],
           [[a["ts"], a["username"], a["invoice_id"], a["action"], a["details"]] for a in log])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
