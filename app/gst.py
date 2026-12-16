"""GST verification: GSTIN format + checksum, state codes, tax type, rates and arithmetic."""
import re

import httpx

from . import config
from .money import inr

GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
GSTIN_FIND_RE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
VALID_RATES = {0, 0.1, 0.25, 1, 1.5, 3, 5, 6, 7.5, 12, 18, 28, 40}

STATES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur",
    "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra",
    "29": "Karnataka", "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu",
    "34": "Puducherry", "35": "Andaman & Nicobar", "36": "Telangana", "37": "Andhra Pradesh",
    "38": "Ladakh", "97": "Other Territory", "99": "Centre Jurisdiction",
}

_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_checksum_ok(g: str) -> bool:
    """Official GSTIN check-digit algorithm (base-36, alternating weights)."""
    total = 0
    for i, ch in enumerate(g[:14]):
        v = _CHARS.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    check = (36 - total % 36) % 36
    return _CHARS[check] == g[14]


def r2(x):
    return round(float(x or 0) + 1e-9, 2)


def check(c, name, ok, detail, blocking=True):
    c.append({"check": name, "ok": bool(ok), "detail": detail, "blocking": blocking and not ok})


def online_status(gstin):
    url = config.get("gst", "online_check_url")
    if not url:
        return None, "Online check not configured (offline checks only)"
    try:
        headers = {}
        key = config.get("gst", "online_check_key")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        r = httpx.get(url.rstrip("/") + "/" + gstin, headers=headers, timeout=15)
        data = r.json()
        txt = str(data).lower()
        status = str(data.get("status") or data.get("sts") or data.get("data", {}).get("sts", ""))
        active = "active" in status.lower() or ("active" in txt and "cancel" not in txt)
        name = data.get("legal_name") or data.get("lgnm") or data.get("data", {}).get("lgnm", "")
        return active, f"Portal status: {status or 'unknown'} {('- ' + name) if name else ''}".strip()
    except Exception as e:  # network / provider issue should not block, just warn
        return None, f"Online check failed: {e}"


def verify(inv: dict, lines: list, po_vendor_gstin: str | None) -> list:
    """Returns list of check dicts: {check, ok, detail, blocking}."""
    c = []
    tol = config.get_float("matching", "amount_tolerance", 1.0)
    g = (inv.get("vendor_gstin") or "").upper().strip()

    # 1. GSTIN format + checksum + state
    if not g:
        check(c, "Vendor GSTIN present", False, "No vendor GSTIN found on invoice")
    else:
        fmt = bool(GSTIN_RE.match(g))
        check(c, "GSTIN format", fmt, g if fmt else f"'{g}' is not a valid 15-character GSTIN")
        if fmt:
            ck = gstin_checksum_ok(g)
            check(c, "GSTIN check digit", ck, "Valid" if ck else "Check digit wrong - likely typo or fake GSTIN")
            st = STATES.get(g[:2])
            check(c, "GSTIN state code", bool(st), st or f"Unknown state code {g[:2]}")
        if g == config.company_gstin():
            check(c, "Vendor GSTIN is not our own", False, "Vendor GSTIN equals our company GSTIN - buyer/seller swapped?")

    # 2. Registration (online, optional) + vendor master match
    active, msg = online_status(g) if g and GSTIN_RE.match(g) else (None, "Skipped")
    if active is None:
        check(c, "GST registration status", True, msg, blocking=False)
    else:
        check(c, "GST registration status", active, msg)
    if po_vendor_gstin:
        same = po_vendor_gstin.upper().strip() == g
        check(c, "GSTIN matches PO vendor", same,
              "Matches vendor on PO" if same else f"PO vendor GSTIN is {po_vendor_gstin}, invoice says {g or 'nothing'}")

    # 3. Tax type (intra vs inter state)
    cgst, sgst, igst = r2(inv.get("cgst")), r2(inv.get("sgst")), r2(inv.get("igst"))
    ours = config.company_state_code()
    if g and ours:
        intra = g[:2] == ours
        if intra:
            ok = igst <= tol and (cgst > 0 or sgst > 0 or all(float(l.get("gst_rate") or 0) == 0 for l in lines))
            check(c, "Tax type (same state = CGST+SGST)", ok,
                  "CGST + SGST charged correctly" if ok else f"Same-state supply but IGST {igst} charged / CGST-SGST missing")
            check(c, "CGST equals SGST", abs(cgst - sgst) <= tol, f"CGST ₹ {inr(cgst)}, SGST ₹ {inr(sgst)}")
        else:
            ok = cgst <= tol and sgst <= tol
            check(c, "Tax type (other state = IGST)", ok,
                  "IGST charged correctly" if ok else f"Inter-state supply but CGST {cgst} / SGST {sgst} charged")

    # 4. Rates valid
    bad = [l for l in lines if float(l.get("gst_rate") or 0) not in VALID_RATES]
    check(c, "GST rates valid", not bad,
          "All line GST rates are valid slabs" if not bad else
          "Unusual rate(s): " + ", ".join(f"{l.get('description','')[:30]} @ {l.get('gst_rate')}%" for l in bad))

    # 5. Arithmetic
    line_errs = []
    for l in lines:
        qty, rate, disc = float(l.get("qty") or 0), float(l.get("rate") or 0), float(l.get("discount") or 0)
        exp = r2(qty * rate - disc)
        if l.get("taxable") not in (None, "") and abs(exp - r2(l["taxable"])) > tol:
            line_errs.append(f"{(l.get('description') or '')[:30]}: {qty} x {rate} - {disc} = {exp}, invoice shows {r2(l['taxable'])}")
    check(c, "Line amounts (qty x rate)", not line_errs, "All lines add up" if not line_errs else "; ".join(line_errs))

    sum_taxable = r2(sum(float(l.get("taxable") or 0) for l in lines))
    inv_taxable = r2(inv.get("taxable_value"))
    check(c, "Taxable value = sum of lines", abs(sum_taxable - inv_taxable) <= tol,
          f"Lines ₹ {inr(sum_taxable)}, invoice ₹ {inr(inv_taxable)}")

    exp_tax = r2(sum(float(l.get("taxable") or 0) * float(l.get("gst_rate") or 0) / 100 for l in lines))
    inv_tax = r2(cgst + sgst + igst)
    check(c, "GST amount = taxable x rate", abs(exp_tax - inv_tax) <= max(tol, 0.01 * len(lines) + tol),
          f"Expected ₹ {inr(exp_tax)}, invoice shows ₹ {inr(inv_tax)}")

    exp_total = r2(inv_taxable + inv_tax + float(inv.get("other_charges") or 0) + float(inv.get("round_off") or 0))
    total = r2(inv.get("total"))
    check(c, "Invoice total adds up", abs(exp_total - total) <= tol, f"Calculated ₹ {inr(exp_total)}, invoice total ₹ {inr(total)}")
    return c
