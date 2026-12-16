"""Three-way match: Vendor Invoice  <->  Purchase Order  <->  GRN, and debit-note calculation.

Built around how Glint's real paperwork looks:
  * vendors quote the PO in many forms: "1381", "0985", "PM/26-27/985", "PO/PM/26-27/0985"
  * item codes vary in punctuation ("FOIL-WAD-105MM--0007", "CFB- 598X410X190-OD-1294") or carry
    a prefix/suffix ("SHRINK-285 x 440MM-WL-0401" vs "285 x 440MM-WL-0401")
  * one PO line can be billed as several invoice lines (split by pack size)
  * lines differ only by a colour or size word ("PVC ZIPPER BAG PINK" vs "... Colour - DARK PINK")
  * freight/packing can be billed as a taxable charge line

For every invoice line:
  * PO balance  = PO qty - qty billed earlier - qty already used by earlier lines of this invoice
  * GRN balance = accepted qty for that item - the same
  * payable qty = min(invoice qty, PO balance, GRN balance); anything above -> debit note
  * rate above PO rate -> rate-difference debit note; GST rate different from PO -> hold
"""
import re
from datetime import date, datetime

from rapidfuzz import fuzz

from . import config, db
from .money import inr
from .money import plain as n

# An invoice counts as "already billed" against this one if it is approved/posted, or if it is
# waiting for approval and arrived earlier. Without the "earlier" rule two waiting invoices
# on the same PO line would each treat the other as billed and both get a debit note.
_BILLED_BEFORE = ("(i.status IN ('APPROVED','POSTED','POST_FAILED') "
                  "OR (i.status='PENDING_APPROVAL' AND i.id < ?))")

_WORD = re.compile(r"[a-z0-9]+")
_NOISE = {"the", "and", "for", "with", "of", "to", "in", "ml", "mm", "pcs", "nos", "no", "x", "size", "type",
          "material", "colour", "color", "print", "printing", "set"}


def r2(x):
    return round(float(x or 0) + 1e-9, 2)


def r3(x):
    return round(float(x or 0) + 1e-9, 3)


# ---------------- normalisation ----------------

def po_key(s):
    """'PO/PM/26-27/0985', 'PM/26-27/985 ', 'po no: PM/26-27/0985' -> 'PM/26-27/985'."""
    s = re.sub(r"\s+", "", (s or "").upper())
    s = re.sub(r"^(P\.?O\.?(NO\.?)?[:#./-]*)(?=[A-Z])", "", s)
    return re.sub(r"(?<=[/-])0+(?=\d)", "", s)


def po_tail(s):
    """Last number of a PO reference: '1381', 'PO/PM/26-27/0985' -> 985."""
    m = re.search(r"(\d+)\D*$", s or "")
    return int(m.group(1)) if m else None


def code_key(s):
    """Item code for comparing: no punctuation or spaces, and O/I read as 0/1 (scans mix them up).
    'CFB- 598X410X190-OD-1294' -> 'CFB598X410X1900D1294'."""
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper()).replace("O", "0").replace("I", "1")


def _item(p):
    """'RM-SHB-REF Shea Butter Refined' - code plus the start of the description."""
    return " ".join(x for x in (p["item_code"], (p["description"] or "")[:45]) if x).strip()


def _words(s):
    return {w for w in _WORD.findall((s or "").lower()) if w not in _NOISE and len(w) > 1}


def resolve_po(po_ref, vendor_gstin):
    """Finds the PO an invoice refers to. Returns (po_number or None, lines, note)."""
    if not (po_ref or "").strip():
        return None, [], None
    key = po_key(po_ref)
    lines = db.rows("SELECT * FROM po_lines WHERE po_key=? ORDER BY line_no", (key,))
    if lines:
        return lines[0]["po_number"], lines, None
    tail = po_tail(po_ref)
    if tail is None:
        return None, [], None
    # vendor wrote only the running number ("1381"): match on it, same vendor first
    cands = db.rows("SELECT DISTINCT po_number, po_key, vendor_gstin FROM po_lines")
    hits = [c for c in cands if po_tail(c["po_key"]) == tail]
    if vendor_gstin:
        same = [c for c in hits if (c["vendor_gstin"] or "").upper() == vendor_gstin.upper()]
        hits = same or hits
    if len({c["po_key"] for c in hits}) == 1:
        lines = db.rows("SELECT * FROM po_lines WHERE po_key=? ORDER BY line_no", (hits[0]["po_key"],))
        return lines[0]["po_number"], lines, f"Invoice quotes PO '{po_ref}', matched to {lines[0]['po_number']}"
    return None, [], (f"PO '{po_ref}' matches {len(hits)} POs; enter the full PO number" if len(hits) > 1 else None)


# ---------------- line matching ----------------

def _cover(a, b):
    """Share of text a found in text b in runs of 4+ characters, ignoring spaces and punctuation.
    Scans often lose spaces ("PVCZIPPERBAGPINK"), which defeats word matching."""
    a, b = code_key(a), code_key(b)
    i = covered = 0
    while i < len(a):
        n = 0
        while i + n < len(a) and a[i:i + n + 1] in b:
            n += 1
        if n >= 4:
            covered, i = covered + n, i + n
        else:
            i += 1
    return covered / len(a) if a else 0.0


def _score(line, p):
    """0-100: how sure we are that invoice line `line` is PO line `p`."""
    ic, pc = code_key(line.get("item_code")), code_key(p["item_code"])
    if ic and pc:
        if ic == pc:
            return 100
        short, long_ = sorted((ic, pc), key=len)
        code = max(fuzz.ratio(ic, pc), fuzz.partial_ratio(ic, pc) if len(short) >= 8 else 0)
        if code >= 90:
            return 95
    else:
        code = 0
    inv_words, po_words = _words(line.get("description")), _words(f"{p['item_code']} {p['description']}")
    if inv_words:
        # share of the invoice's words found on the PO line (typos allowed: 'gren' ~ 'green')
        found = sum(1 for w in inv_words if w in po_words or
                    (len(w) > 3 and any(abs(len(w) - len(pw)) <= 2 and fuzz.ratio(w, pw) >= 85 for pw in po_words)))
        words = 100 * found / len(inv_words)
    else:
        words = 0
    inv_text = f"{line.get('item_code') or ''} {line.get('description') or ''}"
    cover = 95 * _cover(inv_text, f"{p['item_code']} {p['description']}") ** 2 if len(code_key(inv_text)) >= 6 else 0
    s = max(words, code * 0.9, cover,
            fuzz.token_set_ratio((line.get("description") or "").lower(), f"{p['item_code']} {p['description']}".lower()) * 0.85)
    if line.get("hsn") and p["hsn"] and str(line["hsn"])[:4] == str(p["hsn"])[:4]:
        s += 10
    if line.get("rate") and p["rate"] and abs(float(line["rate"]) - float(p["rate"])) <= 0.005 * float(p["rate"]):
        s += 10 + (15 if line.get("qty") and p["qty"] and abs(float(line["qty"]) - float(p["qty"])) < 0.001 else 0)
    return min(s, 99)


def _same_item(a, b):
    """Two invoice lines for the same thing (a delivery split by pack size)."""
    ka, kb = code_key(a.get("item_code")), code_key(b.get("item_code"))
    if ka and kb:
        return ka == kb
    return fuzz.ratio((a.get("description") or "").lower(), (b.get("description") or "").lower()) >= 95


def assign_lines(lines, po_lines):
    """Pairs invoice lines with PO lines. Each line takes its best PO line; when two *different*
    items want the same PO line, the stronger match keeps it and the other takes its next best.
    Lines for the same item (split deliveries) share a PO line."""
    th = config.get_float("matching", "fuzzy_threshold", 70)
    goods = [l for l in lines if not l.get("is_charge")]
    ok = lambda s: s >= th or (len(po_lines) == 1 and s >= 30)
    ranked = {i: sorted(((_score(l, p), p["id"]) for p in po_lines), reverse=True) for i, l in enumerate(goods)}
    choice = {}
    for _ in range(len(goods) + len(po_lines)):
        changed = False
        for i in range(len(goods)):
            taken = {pid: j for j, (pid, _s) in choice.items() if j != i}
            for s, pid in ranked[i]:
                if not ok(s):
                    break
                rival = [j for j, (q, _s) in choice.items() if q == pid and j != i]
                if all(_same_item(goods[i], goods[j]) or choice[j][1] < s for j in rival):
                    for j in rival:
                        if not _same_item(goods[i], goods[j]):
                            del choice[j]          # bumped: will look for its next best
                            changed = True
                    if choice.get(i) != (pid, s):
                        choice[i] = (pid, s)
                        changed = True
                    break
            del taken
        if not changed:
            break
    return {id(goods[i]): v for i, v in choice.items()}


def _grn_lines_for(po_key_, p):
    grns = db.rows("SELECT * FROM grn_lines WHERE po_key=?", (po_key_,))
    pc = code_key(p["item_code"])
    th = config.get_float("matching", "fuzzy_threshold", 70)
    mine = []
    for g in grns:
        gc = code_key(g["item_code"])
        if pc and gc:
            if gc == pc or fuzz.ratio(gc, pc) >= 92 or (len(gc) >= 8 and _cover(gc, f"{p['item_code']} {p['description']}") >= 0.95):
                mine.append(g)
        elif fuzz.token_set_ratio((g["description"] or "").lower(), (p["description"] or "").lower()) >= th:
            mine.append(g)
        elif not gc and p["qty"] and abs(float(g["received_qty"] or 0) - float(p["qty"])) < 0.001 and \
                sum(abs(float(x["received_qty"] or 0) - float(p["qty"])) < 0.001 for x in grns) == 1:
            mine.append(g)   # code unreadable on the GRN: the one receipt of exactly the PO quantity
    return grns, mine


def _already_billed(po_line_id, invoice_id):
    r = db.row(
        f"""SELECT COALESCE(SUM(l.qty),0) AS q FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id
            WHERE l.po_line_id=? AND i.id<>? AND {_BILLED_BEFORE}""",
        (po_line_id, invoice_id, invoice_id))
    # quantities already debited back on those invoices are not "billed"
    dn = db.rows(
        f"""SELECT d.lines FROM debit_notes d JOIN invoices i ON i.id=d.invoice_id
            WHERE i.id<>? AND d.status<>'CANCELLED' AND {_BILLED_BEFORE}""",
        (invoice_id, invoice_id))
    debited = 0.0
    for d in dn:
        for l in db.jload(d["lines"]):
            if l.get("po_line_id") == po_line_id and l.get("kind") == "qty":
                debited += float(l.get("qty") or 0)
    return float(r["q"] if r else 0) - debited


def reconcile(inv: dict, lines: list):
    """Returns (recon_rows, issues, dn_lines, po_vendor_gstin, resolved_po_number).
    issue = {type, severity: 'hold'|'debit'|'info', message, line_no}"""
    issues, recon, dn = [], [], []
    rate_tol = config.get_float("matching", "rate_tolerance_pct", 0) / 100
    po_ref = (inv.get("po_number") or "").strip()

    po_no, po_lines, note = resolve_po(po_ref, inv.get("vendor_gstin"))
    if not po_ref:
        issues.append({"type": "NO_PO", "severity": "hold", "message": "Invoice does not quote a PO number", "line_no": None})
    elif not po_lines:
        issues.append({"type": "PO_NOT_FOUND", "severity": "hold", "line_no": None,
                       "message": note or f"PO {po_ref} not found in ERP data (import the latest PO)"})
    elif note:
        issues.append({"type": "PO_RESOLVED", "severity": "info", "line_no": None, "message": note})
    po_vendor_gstin = po_lines[0]["vendor_gstin"] if po_lines else None
    pkey = po_lines[0]["po_key"] if po_lines else None

    try:
        inv_date = datetime.strptime(inv.get("invoice_date") or "", "%Y-%m-%d").date()
    except ValueError:
        inv_date = None
        issues.append({"type": "BAD_DATE", "severity": "hold", "line_no": None,
                       "message": f"Invoice date '{inv.get('invoice_date')}' is not a valid date (YYYY-MM-DD)"})
    if inv_date and inv_date > date.today():
        issues.append({"type": "FUTURE_DATE", "severity": "hold", "line_no": None,
                       "message": f"Invoice is dated {inv_date:%d-%m-%Y}, which is in the future"})
    if inv_date and po_lines and po_lines[0]["po_date"]:
        try:
            if inv_date < datetime.strptime(po_lines[0]["po_date"], "%Y-%m-%d").date():
                issues.append({"type": "BEFORE_PO", "severity": "info", "line_no": None,
                               "message": f"Invoice date is before the PO date {po_lines[0]['po_date']}"})
        except ValueError:
            pass

    by_id = {p["id"]: p for p in po_lines}
    pairs = assign_lines(lines, po_lines) if po_lines else {}
    allocated = {}          # qty of each PO line already taken by earlier lines of this invoice
    billed_cache, grn_cache = {}, {}
    matched_grn_ids = set()
    hsn_diffs = []

    for l in lines:
        row = {"line_no": l["line_no"], "description": l["description"], "inv_qty": l["qty"], "inv_rate": l["rate"],
               "inv_gst": l["gst_rate"], "po_line_id": None, "po_desc": "", "po_qty": None, "po_rate": None,
               "po_gst": None, "billed_before": 0, "grn": "", "received": None, "accepted": None,
               "rejected": None, "payable_qty": 0, "match_score": None, "result": "OK", "notes": []}
        recon.append(row)

        if l.get("is_charge"):
            amt = r2(l.get("taxable") or 0)
            terms = (po_lines[0].get("terms") or "") if po_lines else ""
            row.update(result="CHARGE", payable_qty=l["qty"])
            if config.get("matching", "charges_not_on_po", "hold") == "allow":
                row["notes"].append("Charge allowed by settings")
            else:
                why = f" The PO's delivery terms say '{terms}'." if terms else ""
                issues.append({"type": "CHARGE_NOT_ON_PO", "severity": "hold", "line_no": l["line_no"],
                               "message": f"Line {l['line_no']}: {l['description'][:40]} of ₹ {inr(amt)} is charged but is not on the PO.{why} "
                                          f"Confirm it was agreed and release the hold, or ask the vendor to remove it."})
                row["result"] = "NOT IN PO"
            continue

        if not po_lines:
            row["result"] = "NO PO"
            continue
        pid, score = pairs.get(id(l), (None, 0))
        row["match_score"] = round(score)
        if not pid:
            row["result"] = "NOT IN PO"
            issues.append({"type": "ITEM_NOT_IN_PO", "severity": "hold", "line_no": l["line_no"],
                           "message": f"Line {l['line_no']} '{l['description'][:40]}' does not match any item on PO {po_no}"})
            continue
        p = by_id[pid]
        l["po_line_id"] = pid
        if pid not in billed_cache:
            billed_cache[pid] = _already_billed(pid, inv.get("id") or 0)
            grn_cache[pid] = _grn_lines_for(pkey, p)
        billed = billed_cache[pid] + allocated.get(pid, 0)
        all_grns, mine = grn_cache[pid]
        matched_grn_ids.update(g["id"] for g in mine)
        g = {"grn_numbers": sorted({x["grn_number"] for x in mine}),
             "received": sum(x["received_qty"] or 0 for x in mine),
             "accepted": sum(x["accepted_qty"] or 0 for x in mine),
             "rejected": sum(x["rejected_qty"] or 0 for x in mine)}
        row.update(po_line_id=pid, po_desc=f"{p['item_code']} {p['description']}".strip()[:160], po_qty=p["qty"],
                   po_rate=p["rate"], po_gst=p["gst_rate"], billed_before=r3(billed), grn=", ".join(g["grn_numbers"]),
                   received=g["received"], accepted=g["accepted"], rejected=g["rejected"])

        # GST rate vs PO
        if p["gst_rate"] not in (None, 0) and abs(float(l["gst_rate"]) - float(p["gst_rate"])) > 0.001:
            row["notes"].append(f"GST {n(l['gst_rate'])}% vs PO {n(p['gst_rate'])}%")
            issues.append({"type": "GST_RATE_DIFF", "severity": "hold", "line_no": l["line_no"],
                           "message": f"Line {l['line_no']}: GST charged {n(l['gst_rate'])}% but the PO says {n(p['gst_rate'])}%. Ask the vendor for a corrected invoice."})
        if l.get("hsn") and p["hsn"] and str(l["hsn"])[:4] != str(p["hsn"])[:4]:
            hsn_diffs.append((str(l["hsn"]), str(p["hsn"]), l["line_no"]))

        # Quantities
        if not g["grn_numbers"]:
            if config.get_bool("matching", "require_grn", True):
                row["result"] = "NO GRN"
                msg = (f"Line {l['line_no']}: no goods receipt for {_item(p)} on PO {po_no}. "
                       f"Not received, or Stores has not recorded it.")
                issues.append({"type": "NO_GRN", "severity": "hold", "line_no": l["line_no"], "message": msg,
                               "_qty": float(l["qty"])})
                continue
            grn_bal = float("inf")
        else:
            grn_bal = max(g["accepted"] - billed, 0)
        po_bal = max(float(p["qty"]) - billed, 0)
        inv_qty = float(l["qty"])
        payable = min(inv_qty, po_bal, grn_bal)
        allocated[pid] = allocated.get(pid, 0) + inv_qty
        row["payable_qty"] = r3(payable)
        excess = r3(inv_qty - payable)

        bill_rate = float(l["rate"])
        if excess > 0.0005:
            # attribute the excess: rejected material first, then not received / short, then above PO
            remaining = excess
            parts = []
            if g["grn_numbers"]:
                not_accepted = max(inv_qty - grn_bal, 0)
                rej_part = min(remaining, max(g["rejected"], 0), not_accepted)
                if rej_part > 0:
                    parts.append(("REJECTED", rej_part, "Rejected material billed"))
                    remaining -= rej_part
                short_part = min(remaining, max(not_accepted - rej_part, 0))
                if short_part > 0:
                    parts.append(("SHORT", short_part, "Billed more than received/accepted (shortage)"))
                    remaining -= short_part
            if remaining > 0.0005:
                parts.append(("EXCESS_OVER_PO", remaining, "Billed more than PO balance quantity"))
            for kind, q, label in parts:
                q = r3(q)
                amt = r2(q * bill_rate)
                row["notes"].append(f"{label}: {n(q)}")
                issues.append({"type": kind, "severity": "debit", "line_no": l["line_no"],
                               "message": f"Line {l['line_no']}: {label[0].lower() + label[1:]}, {n(q)} {l.get('uom') or ''} at ₹ {inr(bill_rate)} = ₹ {inr(amt)}"})
                dn.append({"kind": "qty", "reason": label, "type": kind, "line_no": l["line_no"],
                           "po_line_id": p["id"], "item_code": p["item_code"] or l.get("item_code"),
                           "description": p["description"] or l["description"], "uom": l.get("uom") or p["uom"],
                           "qty": q, "rate": bill_rate, "amount": amt, "gst_rate": float(l["gst_rate"])})

        # Rate vs PO (only on the payable qty - excess qty is already fully debited)
        po_rate = float(p["rate"] or 0)
        if po_rate and bill_rate > po_rate * (1 + rate_tol) + 1e-6:
            diff = bill_rate - po_rate
            amt = r2(diff * payable)
            row["notes"].append(f"Rate {inr(bill_rate)} vs PO {inr(po_rate)}")
            if amt > 0:
                issues.append({"type": "RATE_DIFF", "severity": "debit", "line_no": l["line_no"],
                               "message": f"Line {l['line_no']}: billed at ₹ {inr(bill_rate)} against PO rate ₹ {inr(po_rate)}, {n(r3(payable))} x ₹ {inr(diff)} = ₹ {inr(amt)}"})
                dn.append({"kind": "rate", "reason": f"Rate difference (billed {inr(bill_rate)}, PO {inr(po_rate)})",
                           "type": "RATE_DIFF", "line_no": l["line_no"], "po_line_id": p["id"],
                           "item_code": p["item_code"] or l.get("item_code"), "description": p["description"],
                           "uom": l.get("uom") or p["uom"], "qty": r3(payable), "rate": r2(diff), "amount": amt,
                           "gst_rate": float(l["gst_rate"])})
        elif po_rate and bill_rate < po_rate - 1e-6:
            row["notes"].append(f"Rate {inr(bill_rate)} below PO {inr(po_rate)}, in our favour")
            issues.append({"type": "RATE_LOWER", "severity": "info", "line_no": l["line_no"],
                           "message": f"Line {l['line_no']}: billed at ₹ {inr(bill_rate)}, below the PO rate of ₹ {inr(po_rate)}. No action needed."})

        if row["result"] == "OK" and any(i["line_no"] == l["line_no"] and i["severity"] != "info" for i in issues):
            row["result"] = "MISMATCH"

    if hsn_diffs:
        groups = {}
        for ih, ph, ln in hsn_diffs:
            groups.setdefault((ih, ph), []).append(str(ln))
        parts = [f"line{'s' if len(v) > 1 else ''} {', '.join(v)}: invoice {ih}, PO {ph}" for (ih, ph), v in groups.items()]
        issues.append({"type": "HSN_DIFF", "severity": "info", "line_no": None,
                       "message": "HSN code differs from the PO (" + "; ".join(parts) +
                                  "). Usually harmless; check the GST classification if the rate is in doubt."})

    # A GRN line on this PO that no invoice line used, with the same quantity as a line that has
    # no GRN, is almost always Stores booking the wrong item code. Say so.
    if pkey:
        spare = [g for g in db.rows("SELECT * FROM grn_lines WHERE po_key=?", (pkey,)) if g["id"] not in matched_grn_ids]
        for i in issues:
            if i["type"] == "NO_GRN":
                hit = next((g for g in spare if abs((g["received_qty"] or 0) - i["_qty"]) < 0.001), None)
                if hit:
                    i["message"] += (f" GRN {hit['grn_number']} records {n(hit['received_qty'])} of {hit['item_code']} on this PO; "
                                     f"Stores may have booked the wrong item. Check with Stores before releasing.")
    for i in issues:
        i.pop("_qty", None)

    # PO lines that were not billed (info only)
    billed_ids = {l.get("po_line_id") for l in lines}
    for p in po_lines:
        if p["id"] not in billed_ids:
            issues.append({"type": "PO_LINE_NOT_BILLED", "severity": "info", "line_no": None,
                           "message": f"PO line {_item(p)} is not on this invoice (may be billed separately)"})
    return recon, issues, dn, po_vendor_gstin, po_no


def debit_note_totals(dn_lines, vendor_gstin):
    intra = (vendor_gstin or "")[:2] == config.company_state_code()
    taxable = r2(sum(l["amount"] for l in dn_lines))
    tax = sum(l["amount"] * l["gst_rate"] / 100 for l in dn_lines)
    if intra:
        half = r2(tax / 2)
        return {"taxable": taxable, "cgst": half, "sgst": half, "igst": 0.0, "total": r2(taxable + 2 * half)}
    return {"taxable": taxable, "cgst": 0.0, "sgst": 0.0, "igst": r2(tax), "total": r2(taxable + r2(tax))}
