"""Import Purchase Orders and GRNs exported from the other ERP (Excel .xlsx or .csv).

Column headings are matched loosely (case, spaces, dots ignored) against a list of common
names, and can be overridden in config.ini [erp_columns].
Re-importing a PO / GRN number replaces its earlier lines, so a daily full export is safe.
"""
import csv
import io
import re
import shutil
from datetime import datetime, date
from pathlib import Path

import openpyxl

from . import config, db

PO_FIELDS = {
    "po_number": ["po_number", "po no", "po", "purchase order", "purchase order no", "order no", "po num"],
    "po_date": ["po_date", "po date", "order date", "date"],
    "vendor_name": ["vendor_name", "vendor", "supplier", "supplier name", "party", "party name"],
    "vendor_gstin": ["vendor_gstin", "gstin", "vendor gstin", "supplier gstin", "gst no", "gstin/uin"],
    "line_no": ["line_no", "line", "sr no", "s no", "sno", "line number"],
    "item_code": ["item_code", "item code", "material code", "code", "item no", "sku", "part no"],
    "description": ["description", "item", "item name", "material", "material description", "item description", "particulars"],
    "hsn": ["hsn", "hsn/sac", "hsn code", "sac"],
    "qty": ["qty", "quantity", "po qty", "order qty", "ordered qty"],
    "uom": ["uom", "unit", "units"],
    "rate": ["rate", "price", "unit price", "po rate", "basic rate"],
    "gst_rate": ["gst_rate", "gst %", "gst", "gst rate", "tax %", "tax rate", "igst %"],
    "terms": ["terms", "delivery terms", "terms of delivery", "freight terms"],
}
GRN_FIELDS = {
    "grn_number": ["grn_number", "grn no", "grn", "mrn", "mrn no", "receipt no", "goods receipt no"],
    "grn_date": ["grn_date", "grn date", "receipt date", "date"],
    "po_number": ["po_number", "po no", "po", "purchase order", "purchase order no", "order no"],
    "item_code": ["item_code", "item code", "material code", "code", "item no", "sku", "part no"],
    "description": ["description", "item", "item name", "material", "material description", "item description"],
    "received_qty": ["received_qty", "received qty", "received", "qty received", "recd qty", "challan qty"],
    "accepted_qty": ["accepted_qty", "accepted qty", "accepted", "qty accepted", "ok qty", "approved qty"],
    "rejected_qty": ["rejected_qty", "rejected qty", "rejected", "qty rejected", "rej qty"],
}
REQUIRED = {"po": ["po_number", "qty", "rate"], "grn": ["grn_number", "po_number"]}


def _norm(s):
    return re.sub(r"[^a-z0-9%/]", "", str(s or "").lower())


def _num(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^0-9.\-]", "", str(v))
    try:
        return float(s) if s not in ("", "-", ".") else None
    except ValueError:
        return None


def _date(v):
    if v in (None, ""):
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%b-%Y", "%d-%b-%y", "%d/%m/%y"):
        try:
            return datetime.strptime(s[:11].strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return s


def _read_table(filename: str, content: bytes):
    """Returns list of rows (list of cell values), first non-empty row = headers."""
    if filename.lower().endswith((".xlsx", ".xlsm")):
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        ws = wb.worksheets[0]
        data = [list(r) for r in ws.iter_rows(values_only=True)]
    else:
        text = content.decode("utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|") if text.strip() else csv.excel
        data = [r for r in csv.reader(io.StringIO(text), dialect)]
    return [r for r in data if any(str(c or "").strip() for c in r)]


def _map_headers(headers, fields):
    overrides = {k: _norm(v) for k, v in config.section("erp_columns").items()}
    normed = [_norm(h) for h in headers]
    mapping = {}
    for field, aliases in fields.items():
        cands = [overrides[field]] if field in overrides else []
        cands += [_norm(a) for a in aliases]
        for cand in cands:
            if cand in normed and normed.index(cand) not in mapping.values():
                mapping[field] = normed.index(cand)
                break
    return mapping


def detect_kind(filename, headers):
    n = Path(filename).name.lower()
    if "grn" in n or n.startswith("mrn"):
        return "grn"
    if re.search(r"(^|[^a-z])po([^a-z]|$)", n) or n.startswith("po"):
        return "po"
    normed = {_norm(h) for h in headers}
    return "grn" if normed & {_norm(a) for a in GRN_FIELDS["accepted_qty"] + GRN_FIELDS["grn_number"]} else "po"


DOC_TYPES = (".pdf", ".png", ".jpg", ".jpeg", ".webp")


def import_file(filename: str, content: bytes, kind: str | None = None, username="system"):
    """Excel/CSV export, or a PDF/scan of a PO or GRN (read by AI). Returns (kind, lines)."""
    if filename.lower().endswith(DOC_TYPES):
        return import_document(filename, content, kind, username)
    data = _read_table(filename, content)
    if len(data) < 2:
        raise ValueError("File has no data rows")
    headers = data[0]
    kind = kind or detect_kind(filename, headers)
    fields = PO_FIELDS if kind == "po" else GRN_FIELDS
    m = _map_headers(headers, fields)
    missing = [f for f in REQUIRED[kind] if f not in m]
    if missing:
        raise ValueError(
            f"Could not find column(s) {missing} in {filename}. Headings found: {[str(h) for h in headers]}. "
            f"Rename the columns or map them in config.ini [erp_columns].")

    def g(r, f):
        i = m.get(f)
        return r[i] if i is not None and i < len(r) else None

    key = "po_number" if kind == "po" else "grn_number"
    recs = [{f: g(r, f) for f in fields} for r in data[1:]]
    recs = [r for r in recs if str(r[key] or "").strip()]
    n = save_records(kind, recs, filename)
    db.audit(username, None, f"ERP import ({kind.upper()})", f"{filename}: {n} lines")
    return kind, n


def save_records(kind, recs, source):
    """Stores PO or GRN lines. Re-importing a PO/GRN number replaces its earlier lines."""
    from .matching import po_key
    ts = db.now()
    with db.tx() as c:
        if kind == "po":
            for num in {str(r["po_number"]).strip() for r in recs}:
                c.execute("DELETE FROM po_lines WHERE po_key=?", (po_key(num),))
            for i, r in enumerate(recs, 1):
                num = str(r["po_number"]).strip()
                c.execute(
                    """INSERT INTO po_lines(po_number, po_key, po_date, vendor_name, vendor_gstin, line_no, item_code,
                       description, hsn, qty, uom, rate, gst_rate, terms, imported_at, source_file)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (num, po_key(num), _date(r.get("po_date")), str(r.get("vendor_name") or "").strip(),
                     str(r.get("vendor_gstin") or "").strip().upper(), int(_num(r.get("line_no")) or i),
                     str(r.get("item_code") or "").strip(), str(r.get("description") or "").strip(),
                     str(r.get("hsn") or "").strip(), _num(r.get("qty")) or 0, str(r.get("uom") or "Nos").strip(),
                     _num(r.get("rate")) or 0, _num(r.get("gst_rate")) or 0, str(r.get("terms") or "").strip(),
                     ts, source))
        else:
            for num in {str(r["grn_number"]).strip() for r in recs}:
                c.execute("DELETE FROM grn_lines WHERE grn_number=?", (num,))
            for r in recs:
                rec_q = _num(r.get("received_qty"))
                acc = _num(r.get("accepted_qty"))
                rej = _num(r.get("rejected_qty")) or 0
                if acc is None:
                    acc = (rec_q or 0) - rej
                if rec_q is None:
                    rec_q = acc + rej
                num = str(r.get("po_number") or "").strip()
                c.execute(
                    """INSERT INTO grn_lines(grn_number, grn_date, po_number, po_key, item_code, description,
                       received_qty, accepted_qty, rejected_qty, imported_at, source_file)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (str(r["grn_number"]).strip(), _date(r.get("grn_date")), num, po_key(num),
                     str(r.get("item_code") or "").strip(), str(r.get("description") or "").strip(),
                     rec_q, acc, rej, ts, source))
    return len(recs)


def kind_of(filename, content):
    """'invoice', 'po' or 'grn' for an uploaded PDF or scan (see extraction.kind)."""
    from tempfile import NamedTemporaryFile
    from . import extraction
    with NamedTemporaryFile(suffix=Path(filename).suffix or ".pdf", delete=False) as t:
        t.write(content)
    try:
        return extraction.kind(Path(t.name))
    finally:
        Path(t.name).unlink(missing_ok=True)


def import_document(filename, content, kind=None, username="system"):
    """A scanned or PDF purchase order / goods receipt note, read by AI."""
    from . import extraction
    name = Path(filename).name.lower()
    if not kind:
        found = kind_of(filename, content)              # what the page says, not the file name
        kind = found if found in ("po", "grn") else \
            ("grn" if "grn" in name or "receipt" in name or "mrn" in name else "po")
    folder = config.path("data_dir", "data") / "erp_documents"
    folder.mkdir(exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%d_%H%M%S}_{Path(filename).name}"
    path.write_bytes(content)
    if kind == "po":
        d = extraction.extract_po(path)
        recs = [dict(l, po_number=d["po_number"], po_date=d.get("po_date"), vendor_name=d.get("vendor_name"),
                     vendor_gstin=d.get("vendor_gstin"), terms=d.get("delivery_terms"), line_no=i)
                for i, l in enumerate(d["lines"], 1)]
        if not d.get("po_number") or not recs:
            raise ValueError(f"Could not read a PO number and item lines from {filename}")
    else:
        d = extraction.extract_grn(path)
        recs = [dict(l, grn_number=l.get("grn_number") or d.get("grn_number"), grn_date=d.get("grn_date"),
                     po_number=l.get("po_number") or d.get("po_number")) for l in d["lines"]]
        if not recs or not all(r["grn_number"] and r["po_number"] for r in recs):
            raise ValueError(f"Could not read GRN number, PO number and quantities from {filename}")
    n = save_records(kind, recs, filename)
    db.audit(username, None, f"{'PO' if kind == 'po' else 'GRN'} document read", f"{filename}: {n} lines")
    return kind, n


def scan_import_folder():
    """Called by the background worker: imports any file dropped in erp_import_dir."""
    folder = config.path("erp_import_dir", "data/erp_import")
    done = folder / "processed"
    failed = folder / "failed"
    done.mkdir(exist_ok=True)
    failed.mkdir(exist_ok=True)
    results = []
    for f in sorted(folder.iterdir()):
        if not f.is_file() or f.suffix.lower() not in (".xlsx", ".xlsm", ".csv", ".txt") + DOC_TYPES or f.name.startswith("~$"):
            continue
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_")
        try:
            kind, n = import_file(f.name, f.read_bytes())
            shutil.move(str(f), done / (stamp + f.name))
            results.append((f.name, kind, n, None))
        except PermissionError:
            continue  # file still being written / open in Excel - try next round
        except Exception as e:
            shutil.move(str(f), failed / (stamp + f.name))
            (failed / (stamp + f.name + ".error.txt")).write_text(str(e), encoding="utf-8")
            db.audit("system", None, "ERP import failed", f"{f.name}: {e}")
            results.append((f.name, None, 0, str(e)))
    return results
