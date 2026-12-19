"""Reads vendor invoices (PDF / scanned image) into structured data.

With an AI key: Claude AI (reads digital and scanned PDFs, photos, handwriting).
Without one:   offline reading (app.offline_reader): PDF text or built-in OCR, no internet needed.
Local AI:      when the offline reading has problems, the AI model on this server (app.local_ai) reads it
               again and the better of the two readings is kept. Nothing leaves the server.
"""
import base64
from pathlib import Path

from . import config

MEDIA = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}

INVOICE_SCHEMA = {
    "type": "object",
    "properties": {
        "vendor_name": {"type": "string", "description": "Supplier / seller legal name"},
        "vendor_gstin": {"type": "string", "description": "Supplier's GSTIN (15 chars). NOT the buyer's / bill-to GSTIN"},
        "buyer_gstin": {"type": "string", "description": "Buyer / bill-to GSTIN"},
        "invoice_no": {"type": "string"},
        "invoice_date": {"type": "string", "description": "YYYY-MM-DD"},
        "po_number": {"type": "string", "description": "Buyer's Purchase Order number referenced on the invoice, empty if none"},
        "place_of_supply": {"type": "string"},
        "taxable_value": {"type": "number", "description": "Total taxable value before GST"},
        "cgst": {"type": "number"}, "sgst": {"type": "number"}, "igst": {"type": "number"},
        "other_charges": {"type": "number", "description": "Freight/packing etc. added after tax, 0 if none"},
        "round_off": {"type": "number", "description": "Rounding adjustment, negative if subtracted"},
        "total": {"type": "number", "description": "Grand total payable"},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "item_code": {"type": "string"}, "description": {"type": "string"},
                    "hsn": {"type": "string"}, "qty": {"type": "number"}, "uom": {"type": "string"},
                    "rate": {"type": "number", "description": "Unit rate before tax"},
                    "discount": {"type": "number", "description": "Discount amount on the line, 0 if none"},
                    "taxable": {"type": "number", "description": "Line taxable amount"},
                    "gst_rate": {"type": "number", "description": "Total GST % (CGST+SGST or IGST), e.g. 18"},
                    "is_charge": {"type": "boolean", "description": "true for freight / packing / forwarding / insurance charged with GST, false for goods"},
                    "packing": {"type": "string", "description": "Packing as printed: pack size and number of packs, e.g. '96 PCS x 177 BOX', '2000 PCS x 7 BAG', '6 PCS per tray'. Empty if not shown."},
                },
                "required": ["description", "qty", "rate", "taxable", "gst_rate"],
            },
        },
        "confidence_notes": {"type": "string", "description": "Anything unclear, illegible or guessed. Empty if all clear."},
    },
    "required": ["vendor_name", "vendor_gstin", "invoice_no", "invoice_date", "taxable_value", "total", "lines"],
}

PROMPT = """You are reading an Indian GST purchase invoice received by {company} (GSTIN {gstin}).
Extract the invoice exactly as printed and call record_invoice.
Rules:
- vendor_gstin is the SELLER's GSTIN. {gstin} is the buyer - never return it as vendor_gstin.
- Dates as YYYY-MM-DD. Numbers as plain numbers, no commas or currency symbols.
- One entry in lines per item row. gst_rate is the combined rate (CGST 9% + SGST 9% = 18).
- If tax is shown only in a summary, still give each line its rate.
- po_number: look for PO No / Order No / Buyer's Order No / SO No, exactly as written (even if only digits like 1381).
- Many invoices are handwritten on printed bill books: read the handwriting carefully.
- rate is per single unit. If the rate is quoted per 100 or per 1000 (e.g. "800 per 1000"), divide it (0.80) so qty x rate = taxable.
- packing: copy the pack size / number of packages for each item if the bill shows it (e.g. "96 x 177 BOX = 16992 PCS"
  becomes "96 PCS x 177 BOX"); qty stays the total number of units billed.
- Freight, packing or forwarding that GST is charged on: add it as its own line with is_charge true, qty 1.
  Charges with no GST on them go in other_charges instead.
- Do not invent values. Use empty string or 0 when absent, and mention it in confidence_notes."""


PO_SCHEMA = {
    "type": "object",
    "properties": {
        "po_number": {"type": "string", "description": "Order No exactly as printed, e.g. PM/26-27/1381"},
        "po_date": {"type": "string", "description": "YYYY-MM-DD"},
        "vendor_name": {"type": "string"}, "vendor_gstin": {"type": "string", "description": "Supplier's GSTIN, not the buyer's"},
        "delivery_terms": {"type": "string", "description": "Terms of delivery / freight terms as printed"},
        "lines": {"type": "array", "items": {"type": "object", "properties": {
            "item_code": {"type": "string", "description": "Code on the first line of the item, e.g. FOIL-WAD-105MM-0007"},
            "description": {"type": "string", "description": "The full item description including colour, size and product name"},
            "hsn": {"type": "string"}, "qty": {"type": "number"}, "uom": {"type": "string"},
            "rate": {"type": "number"}, "gst_rate": {"type": "number", "description": "Total GST %, e.g. CGST 9 + SGST 9 = 18"}},
            "required": ["description", "qty", "rate"]}},
    },
    "required": ["po_number", "lines"],
}
GRN_SCHEMA = {
    "type": "object",
    "properties": {
        "grn_date": {"type": "string", "description": "YYYY-MM-DD"}, "vendor_name": {"type": "string"},
        "invoice_no": {"type": "string", "description": "Challan / invoice number the goods came with"},
        "lines": {"type": "array", "items": {"type": "object", "properties": {
            "grn_number": {"type": "string"}, "po_number": {"type": "string"},
            "item_code": {"type": "string"}, "description": {"type": "string"},
            "received_qty": {"type": "number"},
            "rejected_qty": {"type": "number", "description": "Rejected or short quantity, 0 if the column is blank"}},
            "required": ["grn_number", "po_number", "received_qty"]}},
    },
    "required": ["lines"],
}
PO_PROMPT = """This is a purchase order issued by {company} (GSTIN {gstin}). It may be scanned or rotated.
Extract it and call record_document. One entry in lines per item. Dates as YYYY-MM-DD, numbers without commas."""
GRN_PROMPT = """This is a goods receipt note (GRN) of {company}. It may be scanned sideways or upside down.
Extract it and call record_document. One entry in lines per row, each with its own GRN number and PO number
exactly as printed. A blank rejected/short column means 0. Dates as YYYY-MM-DD."""


def _ai_call(path: Path, schema: dict, prompt: str) -> dict:
    """Sends one document to Claude and returns the structured data (tool call input)."""
    import anthropic

    key = config.get("ai", "api_key")
    if not key:
        raise RuntimeError("No AI api_key in config.ini")
    data = base64.standard_b64encode(path.read_bytes()).decode()
    mt = MEDIA.get(path.suffix.lower())
    if not mt:
        raise RuntimeError(f"Unsupported file type {path.suffix}")
    block = ({"type": "document", "source": {"type": "base64", "media_type": mt, "data": data}}
             if mt == "application/pdf" else
             {"type": "image", "source": {"type": "base64", "media_type": mt, "data": data}})
    client = anthropic.Anthropic(api_key=key, timeout=180, max_retries=3)
    msg = client.messages.create(
        model=config.get("ai", "model", "claude-sonnet-5-5"),
        max_tokens=8000,
        tools=[{"name": "record_document", "description": "Record the extracted document", "input_schema": schema}],
        tool_choice={"type": "tool", "name": "record_document"},
        messages=[{"role": "user", "content": [block, {"type": "text", "text": prompt.format(
            company=config.get("company", "name"), gstin=config.company_gstin())}]}],
    )
    for b in msg.content:
        if b.type == "tool_use":
            return dict(b.input)
    raise RuntimeError("AI returned no structured data")


def _ai_on():
    return config.get_bool("ai", "enabled", True) and bool(config.get("ai", "api_key"))


KIND_SCHEMA = {"type": "object", "properties": {"kind": {"type": "string", "enum": ["invoice", "po", "grn"]}},
               "required": ["kind"]}
KIND_PROMPT = ("Is this document a supplier's tax invoice or bill (invoice), a purchase order issued by "
               "{company} (po), or a goods receipt note recording what {company} received (grn)? "
               "Answer with kind only. Reply with JSON only.")


def kind(path: Path) -> str:
    """'invoice', 'po' or 'grn', from the words on the first page, so everything can be dropped in one place.
    Glint's bills say TAX INVOICE, its POs PURCHASE ORDER, its GRNs GOODS RECEIPT / GRN. Only a page with none
    of these is asked of the local AI (if it is installed); anything still unclear is treated as a bill."""
    import re
    from . import ocr
    try:
        pages, _ = ocr.pages(path)
    except Exception:
        return "invoice"                    # unreadable: the normal reading reports it
    text = " ".join(w[4] for w in (pages[0] if pages else [])).upper()
    if re.search(r"TAX\s*INVOICE|BILL\s*OF\s*SUPPLY", text):
        return "invoice"
    if re.search(r"PURCHASE\s*ORDER", text):
        return "po"
    if len(re.findall(r"GOODS\s*RECEIPT|\bG\.?R\.?N\b", text)) >= 2:
        return "grn"
    if re.search(r"\bINVOICE\b", text):
        return "invoice"
    d = _local(path, KIND_SCHEMA, KIND_PROMPT)
    return d["kind"] if d and d.get("kind") in ("invoice", "po", "grn") else "invoice"


def _local(path, schema, prompt):
    """The local AI's reading, or None if it isn't installed / running (the caller keeps what it has)."""
    from . import local_ai
    if not local_ai.enabled():
        return None
    try:
        return local_ai.read(path, schema, prompt)
    except Exception:
        return None


def extract_po(path: Path) -> dict:
    """AI when a key is set, otherwise the offline OCR reader; the local AI if that finds no lines."""
    if _ai_on():
        d = _ai_call(path, PO_SCHEMA, PO_PROMPT)
    else:
        from .offline_reader import read_po
        d = read_po(path)                     # a file that isn't a PDF/image says so, as before
        if not any(float(l.get("qty") or 0) > 0 for l in d.get("lines") or []):
            d = _local(path, PO_SCHEMA, PO_PROMPT) or d
    d["lines"] = [l for l in d.get("lines") or [] if float(l.get("qty") or 0) > 0]
    return d


def extract_grn(path: Path) -> dict:
    if _ai_on():
        d = _ai_call(path, GRN_SCHEMA, GRN_PROMPT)
    else:
        from .offline_reader import read_grn
        d = read_grn(path)                     # a file that isn't a PDF/image says so, as before
        if not any(l.get("received_qty") is not None for l in d.get("lines") or []):
            d = _local(path, GRN_SCHEMA, GRN_PROMPT) or d
    d["lines"] = [l for l in d.get("lines") or [] if l.get("received_qty") is not None]
    return d


def _ai_extract(path: Path) -> dict:
    return _ai_call(path, INVOICE_SCHEMA, PROMPT)


def problems(d: dict) -> list:
    """What's wrong with a reading, in words. Empty = it adds up and has what matching and Tally need."""
    from .gst import gstin_checksum_ok
    out = []
    g = d.get("vendor_gstin") or ""
    if not g or not gstin_checksum_ok(g) or g == config.company_gstin():
        out.append("supplier GSTIN missing or invalid")
    if not d.get("invoice_no"):
        out.append("no bill number")
    if not d.get("invoice_date"):
        out.append("no bill date")
    lines = d.get("lines") or []
    if not lines:
        out.append("no item lines")
    tax = d["cgst"] + d["sgst"] + d["igst"]
    if not d["total"]:
        out.append("no total")
    elif abs(d["taxable_value"] + tax + d["other_charges"] + d["round_off"] - d["total"]) > 1:
        out.append("taxable value + GST does not add up to the total")
    if lines and abs(sum(l["taxable"] for l in lines) - d["taxable_value"]) > 1:
        out.append("item lines do not add up to the taxable value")
    if any(l["qty"] and l["rate"] and abs(l["qty"] * l["rate"] - l["taxable"]) > max(1, l["taxable"] * 0.01)
           for l in lines if not l["discount"]):
        out.append("a line's quantity x rate does not match its amount")
    return out


def _combine(best: dict, other: dict) -> list:
    """Fills what the kept reading got wrong or left out from the other reading; returns what was taken."""
    from .gst import gstin_checksum_ok
    took = []
    ok = lambda g: bool(g) and gstin_checksum_ok(g) and g != config.company_gstin()  # noqa: E731
    if not ok(best.get("vendor_gstin")) and ok(other.get("vendor_gstin")):
        best["vendor_gstin"] = other["vendor_gstin"]
        took.append("supplier GSTIN")
    for k, label in (("po_number", "PO number"), ("invoice_no", "bill number"), ("invoice_date", "bill date"),
                     ("vendor_name", "supplier name")):
        if not best.get(k) and other.get(k):
            best[k] = other[k]
            took.append(label)
    mine, theirs = best.get("lines") or [], other.get("lines") or []
    if len(mine) == len(theirs):
        n = 0
        for a, b in zip(mine, theirs):
            if not a.get("item_code") and b.get("item_code") and abs((a["qty"] or 0) - (b["qty"] or 0)) < 0.01:
                a["item_code"] = b["item_code"]
                n += 1
        if n:
            took.append("item codes")
    return took


def extract(path: Path, local=False):
    """Returns (data, method, notes). local=True: the local AI reads it now (the 'read again' button).
    Either way the better of the built-in and the AI reading is kept, and blanks are filled from the other,
    so asking the AI can never make a reading worse."""
    errors = []
    if _ai_on() and not local:
        try:
            d = _ai_extract(path)
            return _clean(d), "AI", d.get("confidence_notes", "")
        except Exception as e:
            errors.append(f"AI reading failed ({e}); used offline reading instead.")
    from .offline_reader import read_invoice
    from . import local_ai
    raw = read_invoice(path)                   # a file that isn't a PDF/image stops here, as before
    best, method, notes = _clean(raw), "Offline", raw["confidence_notes"]
    issues = problems(best)
    if issues or local:
        if not (local or local_ai.enabled()):
            return best, method, " ".join(errors + [notes]).strip()
        try:
            ai = _clean(local_ai.read(path, INVOICE_SCHEMA, PROMPT))
        except local_ai.LocalAIError as e:
            if local:
                raise
            if "not running" not in str(e):     # not installed is normal; anything else is worth a note
                errors.append(f"Local AI could not help ({e}).")
            return best, method, " ".join(errors + [notes]).strip()
        ai_issues = problems(ai)
        if len(ai_issues) < len(issues):
            took = _combine(ai, best)
            best, method = ai, "Local AI"
            notes = " ".join(filter(None, [
                f"The built-in reader had problems ({'; '.join(issues)}); read again by the local AI." if issues else
                "Read again by the local AI.",
                ai["confidence_notes"],
                f"Taken from the built-in reading: {', '.join(took)}." if took else "",
                "Still to check: " + "; ".join(problems(best)) + "." if problems(best) else ""]))
        else:
            took = _combine(best, ai)
            notes = " ".join(filter(None, [
                notes,
                "The local AI also read it, but its reading had more problems "
                f"({'; '.join(ai_issues) or 'none'}), so the built-in reading is kept." if local else "",
                f"Taken from the local AI's reading: {', '.join(took)}." if took else ""]))
            if took:
                method = "Offline + local AI"
    return best, method, " ".join(errors + [notes]).strip()


def _clean(d: dict) -> dict:
    def f(x):
        try:
            return round(float(str(x).replace(",", "")), 2) if x not in (None, "") else 0.0
        except ValueError:
            return 0.0
    out = {k: (str(d.get(k) or "").strip()) for k in
           ("vendor_name", "vendor_gstin", "buyer_gstin", "invoice_no", "invoice_date", "po_number", "place_of_supply")}
    out["vendor_gstin"] = out["vendor_gstin"].upper().replace(" ", "")
    for k in ("taxable_value", "cgst", "sgst", "igst", "other_charges", "round_off", "total"):
        out[k] = f(d.get(k))
    out["lines"] = []
    for i, l in enumerate(d.get("lines") or [], 1):
        out["lines"].append({
            "line_no": i, "item_code": str(l.get("item_code") or "").strip(),
            "description": str(l.get("description") or "").strip(), "hsn": str(l.get("hsn") or "").strip(),
            "qty": f(l.get("qty")), "uom": str(l.get("uom") or "").strip() or "Nos", "rate": f(l.get("rate")),
            "discount": f(l.get("discount")), "taxable": f(l.get("taxable")), "gst_rate": f(l.get("gst_rate")),
            "is_charge": bool(l.get("is_charge")),
            "packing": str(l.get("packing") or "").strip()[:120],
        })
    out["confidence_notes"] = str(d.get("confidence_notes") or "")
    return out
