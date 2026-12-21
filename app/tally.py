"""TallyPrime integration over its built-in XML/HTTP interface (default port 9000).

TallyPrime setup (once): F1 Help > Settings > Connectivity > Client/Server configuration:
   TallyPrime acts as = Both,  Enable ODBC = Yes,  Port = 9000
TallyPrime must be running with the company open whenever the app posts.
"""
import re
import time
from datetime import datetime
from xml.etree.ElementTree import ParseError
from xml.sax.saxutils import escape

import httpx
from defusedxml import ElementTree as ET
from rapidfuzz import fuzz

from . import config, db


class AlreadyInTally(Exception):
    """The voucher is already in Tally (e.g. Tally saved it but its reply was lost). Not an error to retry."""
    def __init__(self, msg, existing):
        super().__init__(msg)
        self.existing = existing


class TallyError(Exception):
    pass


def url():
    return f"http://{config.get('tally', 'host', 'localhost')}:{config.get_int('tally', 'port', 9000)}"


def company():
    return config.get("tally", "company")


def _send(xml: str, timeout=60) -> str:
    try:
        r = httpx.post(url(), content=xml.encode("utf-8"),
                       headers={"Content-Type": "text/xml; charset=utf-8"}, timeout=timeout)
    except httpx.HTTPError as e:
        raise TallyError(f"Cannot reach TallyPrime at {url()} - is Tally open with the company loaded "
                         f"and port 9000 enabled? ({e.__class__.__name__})")
    txt = r.text
    # Tally sometimes emits control chars that break XML parsers
    return re.sub(r"&#(?:[0-8]|1[0-9]|2[0-9]|3[01]);|[\x00-\x08\x0b\x0c\x0e-\x1f]", "", txt)


def ping():
    try:
        r = httpx.get(url(), timeout=5)
        return True, r.text.strip()[:200] or "Responded"
    except httpx.HTTPError as e:
        return False, f"No response from {url()}: {e.__class__.__name__}"


def e(s):
    return escape(str(s if s is not None else ""), {'"': "&quot;"})


def amt(x):
    return f"{float(x):.2f}"


def fmt_rate(r):
    r = float(r)
    return str(int(r)) if r == int(r) else f"{r:g}"


def ledger_name(pattern_key, rate, interstate=False):
    key = "purchase_ledger_interstate" if pattern_key == "purchase_ledger" and interstate else pattern_key
    explicit = config.get("tally", f"{key}_{fmt_rate(rate)}")
    if explicit:
        return explicit
    pat = config.get("tally", pattern_key)
    if pattern_key == "purchase_ledger" and interstate and config.get("tally", "purchase_ledger_interstate"):
        pat = config.get("tally", "purchase_ledger_interstate")
    return pat.replace("{rate}", fmt_rate(rate)).replace("{half}", fmt_rate(float(rate) / 2))


# ---------------- reading masters from Tally ----------------

_cache = {"t": 0, "ledgers": None, "items": None}


def _collection(coll_type, fetch, filter_formula=None, dates=None):
    """dates=(from, to) as YYYYMMDD: without them Tally reads vouchers of its current date only."""
    period = (f"<SVFROMDATE>{dates[0]}</SVFROMDATE><SVTODATE>{dates[1]}</SVTODATE>" if dates else "")
    filt = ("<FILTER>Flt</FILTER>" if filter_formula else "")
    sysf = (f'<SYSTEM TYPE="Formulae" NAME="Flt">{e(filter_formula)}</SYSTEM>' if filter_formula else "")
    xml = f"""<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>
<ID>AppColl</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
<SVCURRENTCOMPANY>{e(company())}</SVCURRENTCOMPANY>{period}</STATICVARIABLES><TDL><TDLMESSAGE>
<COLLECTION NAME="AppColl" ISMODIFY="No"><TYPE>{coll_type}</TYPE><FETCH>{fetch}</FETCH>{filt}</COLLECTION>{sysf}
</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"""
    txt = _send(xml)
    try:
        return ET.fromstring(txt)
    except ParseError:
        raise TallyError(f"Unexpected reply from Tally: {txt[:300]}")


def voucher_types():
    """{voucher type name: the base type it belongs to}, e.g. {"PURCHASE GST": "Purchase"}."""
    out = {}
    for v in _collection("VoucherType", "Name, Parent").iter("VOUCHERTYPE"):
        n = v.get("NAME") or v.findtext("NAME") or ""
        if n:
            out[n] = v.findtext("PARENT") or ""
    return out


def purchase_history(days=180):
    """Ledgers used in the company's own purchase vouchers of the last `days` days:
    [{"type": voucher type, "ledgers": [names]}]. This is how Glint's accountant books bills, so it decides the mapping."""
    if "history" in _cache and _cache.get("hc") == company() and time.time() - _cache.get("ht", 0) < 3600:
        return _cache["history"]        # an hour, or until another company is chosen
    import datetime as _dt
    to = _dt.date.today()
    fr = to - _dt.timedelta(days=days)
    xml = f"""<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>
<ID>AppHist</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
<SVCURRENTCOMPANY>{e(company())}</SVCURRENTCOMPANY><SVFROMDATE>{fr:%Y%m%d}</SVFROMDATE><SVTODATE>{to:%Y%m%d}</SVTODATE>
</STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME="AppHist" ISMODIFY="No"><TYPE>Voucher</TYPE>
<FETCH>VoucherTypeName, AllLedgerEntries.LedgerName, AllInventoryEntries.AccountingAllocations.LedgerName</FETCH>
<FILTER>IsPur</FILTER></COLLECTION><SYSTEM TYPE="Formulae" NAME="IsPur">$$IsPurchase:$VoucherTypeName AND NOT $IsCancelled</SYSTEM>
</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"""
    try:
        root = ET.fromstring(_send(xml, timeout=120))
    except (ParseError, TallyError):
        _cache.update(history=[], ht=time.time() - 3000, hc=company())   # retry in 10 minutes, not on every post
        return []                       # no history: the mapping falls back to ledger names
    out = [{"type": v.findtext("VOUCHERTYPENAME") or "",
            "ledgers": sorted({(x.text or "").strip() for x in v.iter("LEDGERNAME") if x.text and x.text.strip()})}
           for v in root.iter("VOUCHER")]
    _cache.update(history=out, ht=time.time(), hc=company())
    return out


def companies():
    """Names of the companies currently open in TallyPrime."""
    xml = """<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>
<ID>AppCompanies</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
</STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME="AppCompanies" ISMODIFY="No"><TYPE>Company</TYPE>
<FETCH>Name</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"""
    txt = _send(xml, timeout=15)
    try:
        root = ET.fromstring(txt)
    except ParseError:
        raise TallyError(f"Unexpected reply from Tally: {txt[:300]}")
    names = [c.get("NAME") or (c.findtext("NAME") or "") for c in root.iter("COMPANY")]
    return sorted({n.strip() for n in names if n and n.strip()})


def masters(refresh=False):
    if refresh or not _cache["ledgers"] or time.time() - _cache["t"] > 300:
        root = _collection("Ledger", "Name, Parent, _PrimaryGroup, PartyGSTIN, LedGSTRegDetails, GSTDutyHead, "
                                     "RateOfTaxCalculation, LedStateName")
        ledgers = {}
        for L in root.iter("LEDGER"):
            name = L.get("NAME") or (L.findtext("NAME") or "")
            if not name:
                continue
            gst = (L.findtext("PARTYGSTIN") or "").strip().upper()
            if not gst:  # TallyPrime 3.0+ keeps the GSTIN inside the ledger's GST registration details
                gst = next((x.text.strip().upper() for x in L.iter("GSTIN") if x.text and x.text.strip()), "")
            try:
                rate = float((L.findtext("RATEOFTAXCALCULATION") or "0").strip() or 0)
            except ValueError:
                rate = 0.0
            ledgers[name] = {"parent": L.findtext("PARENT") or "", "group": L.findtext("_PRIMARYGROUP") or L.findtext("PARENT") or "",
                             "gstin": gst, "duty": (L.findtext("GSTDUTYHEAD") or "").strip(), "rate": rate,
                             "state": (L.findtext("LEDSTATENAME") or "").strip()}
        root = _collection("StockItem", "Name, BaseUnits")
        items = {}
        for S in root.iter("STOCKITEM"):
            name = S.get("NAME") or (S.findtext("NAME") or "")
            if name:
                items[name] = (S.findtext("BASEUNITS") or "").strip()
        _cache.update(t=time.time(), ledgers=ledgers, items=items)

    return _cache["ledgers"], _cache["items"]


def vendor_ledger(gstin, name):
    m = db.row("SELECT tally_ledger FROM vendor_map WHERE vendor_gstin=?", ((gstin or "").upper(),))
    if m:
        return m["tally_ledger"]
    ledgers, _ = masters()
    for ln, info in ledgers.items():
        if gstin and info["gstin"] == gstin.upper():
            return ln
    for ln in ledgers:
        if name and ln.strip().lower() == name.strip().lower():
            return ln
    best = max(ledgers, key=lambda ln: fuzz.token_set_ratio(ln.lower(), (name or "").lower()), default=None)
    hint = f" Closest Tally ledger: '{best}'." if best else ""
    raise TallyError(f"No Tally ledger found for vendor {name} ({gstin}). Add it under Vendor Mapping.{hint}")


def stock_item(item_code, description):
    for key in (item_code, description):
        if key:
            m = db.row("SELECT tally_stock_item, tally_uom FROM item_map WHERE item_key=?", (key.strip().upper(),))
            if m:
                return m["tally_stock_item"], m["tally_uom"]
    _, items = masters()
    for key in (description, item_code):
        if key and key in items:
            return key, items[key]
    lower = {k.lower(): k for k in items}
    for key in (description, item_code):
        if key and key.lower() in lower:
            k = lower[key.lower()]
            return k, items[k]
    from .matching import code_key
    ck = code_key(item_code)
    if len(ck) >= 6:                       # "BOX-300 x 200MM-OD-0077" vs Tally's "Box 300X200MM OD-0077 ..."
        hits = [k for k in items if ck in code_key(k)]
        if len(hits) == 1:
            return hits[0], items[hits[0]]
        # a letter lost in the scan ("PolyPuch-17" for "Poly Pouch-17"): accept only a clear winner, never a near tie
        from rapidfuzz import fuzz, process
        best = process.extract(ck, {k: code_key(k)[:len(ck) + 3] for k in items}, scorer=fuzz.ratio, limit=2)
        if best and best[0][1] >= 92 and (len(best) == 1 or best[0][1] - best[1][1] >= 6):
            return best[0][2], items[best[0][2]]
    raise TallyError(f"Stock item '{description}' ({item_code or 'no code'}) not found in Tally. "
                     f"Map it under Item Mapping or create it in Tally.")


def check_ledgers(names):
    ledgers, _ = masters()
    missing = sorted({n for n in names if n and n not in ledgers})
    if missing:
        raise TallyError("These ledgers do not exist in Tally: " + ", ".join(missing) +
                         ". Create them in Tally, or pick other ledgers on the Tally mapping page.")


def _year(d):
    """The Indian financial year (1 Apr - 31 Mar) around a YYYYMMDD date, widened a year back for late bills."""
    try:
        dt = datetime.strptime(d, "%Y%m%d")
    except (TypeError, ValueError):
        dt = datetime.now()
    y = dt.year if dt.month >= 4 else dt.year - 1
    return f"{y - 1}0401", f"{y + 1}0331"


def _found(v):
    """A real voucher in a reply has a number or a MasterID; Tally can send back an empty <VOUCHER/>,
    which once made a bill look 'already in Tally' so it was never sent."""
    no, mid = (v.findtext("VOUCHERNUMBER") or "").strip(), (v.findtext("MASTERID") or "").strip()
    return {"voucher_no": no, "master_id": mid} if (no or mid) else None


def find_voucher(vch_type, party, reference, base="", date=None):
    """Duplicate guard: is there already a voucher of this type for this party with this supplier invoice no?"""
    if any('"' in str(x) for x in (vch_type, party, reference)):
        return None  # a double quote would break Tally's formula; the app's own duplicate check still applies
    # accountants often type the supplier's bill no as the voucher number instead of the reference
    # every voucher type of the same class (Purchase, PURCHASE GST, ...): a bill typed in under another type counts
    cls = {"Purchase": "$$IsPurchase:$VoucherTypeName", "Debit Note": "$$IsDebitNote:$VoucherTypeName"}
    t = f'($VoucherTypeName = "{vch_type}" OR {cls[base]})' if base in cls else f'$VoucherTypeName = "{vch_type}"'
    f = (f'{t} AND $PartyLedgerName = "{party}" AND '
         f'($Reference = "{reference}" OR $VoucherNumber = "{reference}")')
    root = _collection("Voucher", "VoucherNumber, Reference, Date, MasterID, PartyLedgerName", f, _year(date))
    for v in root.iter("VOUCHER"):
        hit = _found(v)
        if hit:
            return hit
    return None


def voucher_by_master_id(mid, date=None):
    root = _collection("Voucher", "VoucherNumber, MasterID", f"$MasterID = {int(mid)}", _year(date))
    for v in root.iter("VOUCHER"):
        hit = _found(v)
        if hit:
            return hit["voucher_no"] or hit["master_id"]
    return ""


# ---------------- building vouchers ----------------

def _d(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%Y%m%d")
    except (ValueError, TypeError):
        return datetime.now().strftime("%Y%m%d")


def _ledger_entry(name, amount, deemed_positive, party=False, bill_ref=None):
    """amount: negative = debit, positive = credit (Tally XML convention)."""
    bill = ""
    if bill_ref:
        bill = (f"<BILLALLOCATIONS.LIST><NAME>{e(bill_ref[0])}</NAME><BILLTYPE>{bill_ref[1]}</BILLTYPE>"
                f"<AMOUNT>{amt(amount)}</AMOUNT></BILLALLOCATIONS.LIST>")
    return (f"<LEDGERENTRIES.LIST><LEDGERNAME>{e(name)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>{'Yes' if deemed_positive else 'No'}</ISDEEMEDPOSITIVE>"
            f"<ISPARTYLEDGER>{'Yes' if party else 'No'}</ISPARTYLEDGER>"
            f"<AMOUNT>{amt(amount)}</AMOUNT>{bill}</LEDGERENTRIES.LIST>")


def godown():
    """The stock location for item lines. A typed voucher gets it from Tally's defaults; an imported one must say it,
    or Tally keeps the voucher aside ('Godown name in Item Allocations is missing/invalid', Glint, 21 Dec).
    Settings value if any, else Tally's built-in 'Main Location', else the company's first godown."""
    chosen = config.get("tally", "godown", "").strip()
    if chosen:
        return chosen
    if "godowns" not in _cache or time.time() - _cache.get("gt", 0) > 300:
        try:
            names = [g.get("NAME") or g.findtext("NAME") or "" for g in _collection("Godown", "Name").iter("GODOWN")]
        except TallyError:
            names = []
        _cache.update(godowns=[n for n in names if n], gt=time.time())
    names = _cache["godowns"]
    # shortcut: the first godown when Main Location was renamed; set [tally] godown in config.ini if that is the wrong one
    return "Main Location" if "Main Location" in names or not names else names[0]


def _inv_entry(item, uom, qty, rate, amount, ledger, deemed_positive, note=""):
    q = f"{float(qty):g} {uom}".strip()
    # note (e.g. packing "96 PCS x 177 BOX") appears under the item on the Tally invoice
    desc = (f'<BASICUSERDESCRIPTION.LIST TYPE="String"><BASICUSERDESCRIPTION>{e(note)}</BASICUSERDESCRIPTION>'
            f"</BASICUSERDESCRIPTION.LIST>") if note else ""
    return (f"<ALLINVENTORYENTRIES.LIST>{desc}<STOCKITEMNAME>{e(item)}</STOCKITEMNAME>"
            f"<ISDEEMEDPOSITIVE>{'Yes' if deemed_positive else 'No'}</ISDEEMEDPOSITIVE>"
            f"<RATE>{float(rate):.4f}/{e(uom)}</RATE><AMOUNT>{amt(amount)}</AMOUNT>"
            f"<ACTUALQTY> {e(q)}</ACTUALQTY><BILLEDQTY> {e(q)}</BILLEDQTY>"
            f"<BATCHALLOCATIONS.LIST><GODOWNNAME>{e(godown())}</GODOWNNAME><BATCHNAME>Primary Batch</BATCHNAME>"
            f"<AMOUNT>{amt(amount)}</AMOUNT><ACTUALQTY> {e(q)}</ACTUALQTY><BILLEDQTY> {e(q)}</BILLEDQTY>"
            f"</BATCHALLOCATIONS.LIST>"
            f"<ACCOUNTINGALLOCATIONS.LIST><LEDGERNAME>{e(ledger)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>{'Yes' if deemed_positive else 'No'}</ISDEEMEDPOSITIVE>"
            f"<AMOUNT>{amt(amount)}</AMOUNT></ACCOUNTINGALLOCATIONS.LIST></ALLINVENTORYENTRIES.LIST>")


def _envelope(body_xml, kind="Vouchers"):
    """TallyPrime import request (help.tallysolutions.com 'Integration with TallyPrime'):
    HEADER Import / Data / Vouchers (or All Masters), company chosen in STATICVARIABLES."""
    return f"""<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Import</TALLYREQUEST><TYPE>Data</TYPE>
<ID>{kind}</ID></HEADER><BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{e(company())}</SVCURRENTCOMPANY>
</STATICVARIABLES></DESC><DATA><TALLYMESSAGE xmlns:UDF="TallyUDF">{body_xml}</TALLYMESSAGE></DATA></BODY></ENVELOPE>"""


def _gst_tags(inv):
    """Voucher-level GST details so the entry lands correctly in Tally's GST reports."""
    if not config.get_bool("tally", "gst_voucher_tags", True):
        return ""
    from .gst import STATES
    g = (inv.get("vendor_gstin") or "").upper()
    return (f"<GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE><STATENAME>{e(STATES.get(g[:2], ''))}</STATENAME>"
            f"<COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>"
            f"<PLACEOFSUPPLY>{e(STATES.get(config.company_state_code(), ''))}</PLACEOFSUPPLY>")


def build_purchase(inv, lines):
    """Returns (xml, ledger_names_used)."""
    item_mode = config.get("tally", "voucher_mode", "item").lower() == "item"
    vtype = config.get("tally", "purchase_voucher_type", "Purchase")
    party = vendor_ledger(inv["vendor_gstin"], inv["vendor_name"])
    inter = (inv["vendor_gstin"] or "")[:2] != config.company_state_code()
    vdate = inv["invoice_date"] if config.get("tally", "voucher_date", "invoice") == "invoice" else datetime.now().strftime("%Y-%m-%d")
    used, body, debit_total = [], [], 0.0

    charges = [l for l in lines if l.get("is_charge")]
    by_rate = {}
    for l in lines:
        if not l.get("is_charge"):
            by_rate.setdefault(float(l["gst_rate"]), []).append(l)
    for l in charges:  # freight/packing billed with GST: own ledger, GST still claimed below
        oc = config.get("tally", "other_charges_ledger", "Freight Inward")
        used.append(oc)
        body.append(_ledger_entry(oc, -float(l["taxable"]), True))
        debit_total += float(l["taxable"])
    for rate, ls in sorted(by_rate.items()):
        pl = ledger_name("purchase_ledger", rate, inter)
        used.append(pl)
        if item_mode:
            for l in ls:
                # Prefer the item as named on our own PO (clean ERP data) over text read off the vendor's PDF.
                po = db.row("SELECT item_code, description FROM po_lines WHERE id=?", (l["po_line_id"],)) \
                    if l.get("po_line_id") else None
                item, uom = stock_item(*(po["item_code"], po["description"]) if po else (l["item_code"], l["description"]))
                qty = float(l["qty"]) or 1
                # effective rate after discount, so Tally's qty x rate equals the line amount
                body.append(_inv_entry(item, uom or l["uom"] or "Nos", l["qty"], float(l["taxable"]) / qty,
                                       -float(l["taxable"]), pl, True,
                                       f"Packing: {l['packing']}" if l.get("packing") else ""))
        else:
            body.append(_ledger_entry(pl, -sum(float(l["taxable"]) for l in ls), True))
        debit_total += sum(float(l["taxable"]) for l in ls)

    tax_entries = []
    taxed = {}
    for l in lines:
        taxed.setdefault(float(l["gst_rate"]), []).append(l)
    for rate, ls in sorted(taxed.items()):
        if rate == 0:
            continue
        base = sum(float(l["taxable"]) for l in ls)
        if inter:
            share = [("igst_ledger", 1.0)]
        else:
            share = [("cgst_ledger", 0.5), ("sgst_ledger", 0.5)]
        for key, frac in share:
            tax_entries.append((key, ledger_name(key, rate), base * rate / 100 * frac))
    # each tax head (CGST, SGST, IGST) adds up to exactly what the bill charges, split over the rates in
    # proportion, in whole paise (largest remainder) - so Tally's input credit matches the bill and GSTR-2B
    for key, head in (("igst_ledger", "igst"),) if inter else (("cgst_ledger", "cgst"), ("sgst_ledger", "sgst")):
        mine = [(n, a) for k, n, a in tax_entries if k == key]
        calc = sum(a for _, a in mine)
        if not mine or not calc:
            continue
        paise = int(round(float(inv[head] or 0) * 100))
        raw = [a / calc * paise for _, a in mine]
        got = [int(x // 1) for x in raw]
        for i in sorted(range(len(raw)), key=lambda i: raw[i] - got[i], reverse=True)[:paise - sum(got)]:
            got[i] += 1
        for (name, _), p in zip(mine, got):
            a = p / 100
            used.append(name)
            body.append(_ledger_entry(name, -a, True))
            debit_total += a

    other = round(float(inv.get("other_charges") or 0), 2)
    if abs(other) >= 0.01:
        oc = config.get("tally", "other_charges_ledger", "Freight Inward")
        used.append(oc)
        body.append(_ledger_entry(oc, -other, other > 0))
        debit_total += other
    total = float(inv["total"])
    diff = round(total - debit_total, 2)
    if abs(diff) > max(1.0, config.get_float("matching", "amount_tolerance", 1.0)):
        raise TallyError(f"Voucher does not balance: lines + tax + charges = {debit_total:.2f} "
                         f"but invoice total = {total:.2f}")
    if abs(diff) >= 0.01:
        ro = config.get("tally", "round_off_ledger", "Round Off")
        used.append(ro)
        body.append(_ledger_entry(ro, -diff, diff > 0))

    party_entry = _ledger_entry(party, total, False, party=True, bill_ref=(inv["invoice_no"], "New Ref"))
    packs = "; ".join(f"{l['description'][:30]}: {l['packing']}" for l in lines if l.get("packing"))
    from .matching import po_tail
    po = po_tail(inv.get("po_number")) or "-"
    # Glint's own wording, e.g. "being goods pur agst po no 1358 and inv no MP/1176/26-27"
    narr = (f"being goods pur agst po no {po} and inv no {inv['invoice_no']}"
            + (f" | Packing {packs}" if packs and not item_mode else "") + f" (InvoiceDesk #{inv['id']})")
    view = "Invoice Voucher View"
    v = (f'<VOUCHER VCHTYPE="{e(vtype)}" ACTION="Create" OBJVIEW="{view}">'
         f"<DATE>{_d(vdate)}</DATE><REFERENCEDATE>{_d(inv['invoice_date'])}</REFERENCEDATE>"
         f"<REFERENCE>{e(inv['invoice_no'])}</REFERENCE><VOUCHERTYPENAME>{e(vtype)}</VOUCHERTYPENAME>"
         + (f"<VOUCHERNUMBER>{e(inv['invoice_no'])}</VOUCHERNUMBER>"
            if config.get_bool("tally", "bill_no_as_voucher_no", True) else "")
         + f"<PARTYLEDGERNAME>{e(party)}</PARTYLEDGERNAME><PARTYNAME>{e(party)}</PARTYNAME>"
         f"<PARTYGSTIN>{e(inv['vendor_gstin'])}</PARTYGSTIN>{_gst_tags(inv)}<PERSISTEDVIEW>{view}</PERSISTEDVIEW>"
         f"<ISINVOICE>Yes</ISINVOICE><NARRATION>{e(narr)}</NARRATION>"
         + party_entry + "".join(body) + "</VOUCHER>")
    return _envelope(v), [party] + used, party


def build_debit_note(inv, dn):
    item_mode = config.get("tally", "voucher_mode", "item").lower() == "item"
    vtype = config.get("tally", "debit_note_voucher_type", "Debit Note")
    party = vendor_ledger(inv["vendor_gstin"], inv["vendor_name"])
    inter = (inv["vendor_gstin"] or "")[:2] != config.company_state_code()
    used, body = [], []
    lines = db.jload(dn["lines"])
    credit = 0.0
    for l in lines:
        pl = ledger_name("purchase_ledger", l["gst_rate"], inter)
        if l["kind"] == "rate" and config.get("tally", "rate_difference_ledger"):
            pl = config.get("tally", "rate_difference_ledger")
        used.append(pl)
        if item_mode and l["kind"] == "qty":
            item, uom = stock_item(l.get("item_code"), l["description"])
            body.append(_inv_entry(item, uom or l.get("uom") or "Nos", l["qty"], l["rate"], float(l["amount"]), pl, False))
        else:
            body.append(_ledger_entry(pl, float(l["amount"]), False))
        credit += float(l["amount"])
    for key, val in (("igst_ledger", dn["igst"]), ("cgst_ledger", dn["cgst"]), ("sgst_ledger", dn["sgst"])):
        if float(val or 0) > 0:
            rates = sorted({float(l["gst_rate"]) for l in lines if float(l["gst_rate"]) > 0})
            if len(rates) == 1:
                name = ledger_name(key, rates[0])
                used.append(name)
                body.append(_ledger_entry(name, float(val), False))
            else:  # split tax per rate
                tot = 0
                for i, rt in enumerate(rates):
                    base = sum(float(l["amount"]) for l in lines if float(l["gst_rate"]) == rt)
                    a = round(base * rt / 100 * (1 if key == "igst_ledger" else 0.5), 2)
                    if i == len(rates) - 1:
                        a = round(float(val) - tot, 2)
                    tot += a
                    name = ledger_name(key, rt)
                    used.append(name)
                    body.append(_ledger_entry(name, a, False))
            credit += float(val)
    total = round(credit, 2)
    party_entry = _ledger_entry(party, -total, True, party=True, bill_ref=(inv["invoice_no"], "Agst Ref"))
    reasons = "; ".join(sorted({l["reason"] for l in lines}))
    narr = f"Debit note {dn['dn_number']} against Supplier Inv {inv['invoice_no']} dt {inv['invoice_date']}: {reasons}"
    view = "Invoice Voucher View"
    v = (f'<VOUCHER VCHTYPE="{e(vtype)}" ACTION="Create" OBJVIEW="{view}">'
         f"<DATE>{datetime.now().strftime('%Y%m%d')}</DATE>"
         f"<REFERENCE>{e(dn['dn_number'])}</REFERENCE><VOUCHERTYPENAME>{e(vtype)}</VOUCHERTYPENAME>"
         f"<PARTYLEDGERNAME>{e(party)}</PARTYLEDGERNAME><PARTYGSTIN>{e(inv['vendor_gstin'])}</PARTYGSTIN>{_gst_tags(inv)}"
         f"<PERSISTEDVIEW>{view}</PERSISTEDVIEW><ISINVOICE>Yes</ISINVOICE>"
         f"<NARRATION>{e(narr)}</NARRATION>" + party_entry + "".join(body) + "</VOUCHER>")
    return _envelope(v), [party] + used, party


_COUNTS = {"CREATED", "ALTERED", "DELETED", "LASTVCHID", "LASTMID", "COMBINED", "IGNORED", "ERRORS", "CANCELLED",
           "EXCEPTIONS", "VERSION", "STATUS"}


def _reply_detail(root):
    """Everything in Tally's import reply except the zero counters: that is where its reason sits."""
    out = []
    skip = {id(x) for c in root.iter("CMPINFO") for x in c.iter()}   # company statistics, not a reason
    for el in root.iter():
        t = (el.text or "").strip()
        if t and id(el) not in skip and el.tag.upper() not in _COUNTS and not el.tag.upper().startswith("LAST"):
            out.append(f"{el.tag.title()}: {t}")
    return "; ".join(dict.fromkeys(out))[:1500]


def import_voucher(xml):
    txt = _send(xml)
    try:
        root = ET.fromstring(txt)
    except ParseError:
        raise TallyError(f"Unexpected reply from Tally: {txt[:400]}")
    created = int(root.findtext(".//CREATED") or 0)
    errors = int(root.findtext(".//ERRORS") or 0)
    exceptions = int(root.findtext(".//EXCEPTIONS") or 0)
    line_err = " | ".join(x.text or "" for x in root.iter("LINEERROR"))
    if created < 1 or errors:
        if "svcurrentcompany" in (line_err or txt).lower():
            raise TallyError(f"The company '{company()}' is not open in TallyPrime. Open it in Tally (or fix the "
                             f"company name under Settings) and post again.")
        why = line_err or _reply_detail(root)
        if exceptions and not errors:
            raise TallyError(f"Tally did not enter the voucher and kept it aside as an exception ({why or 'no detail'}). "
                             f"See the reason in TallyPrime: O: Import > Exceptions. Fix it there or in Tally mapping, "
                             f"then post again.")
        raise TallyError(f"Tally rejected the voucher: {why or txt[:400]}")
    return root.findtext(".//LASTVCHID") or "", txt


def post(kind, inv, lines=None, dn=None):
    """kind 'purchase' or 'debit'. Returns dict(voucher_no, master_id, response). Raises TallyError."""
    if kind == "purchase":
        xml, used, party = build_purchase(inv, lines)
        vtype, ref = config.get("tally", "purchase_voucher_type", "Purchase"), inv["invoice_no"]
    else:
        xml, used, party = build_debit_note(inv, dn)
        vtype, ref = config.get("tally", "debit_note_voucher_type", "Debit Note"), dn["dn_number"]
    check_ledgers(used)
    date = _d(inv["invoice_date"] if kind == "purchase" else (dict(dn).get("created_at") or "")[:10])
    existing = find_voucher(vtype, party, ref, "Purchase" if kind == "purchase" else "Debit Note", date)
    if existing:
        raise AlreadyInTally(f"Already in Tally: {vtype} voucher {existing['voucher_no'] or existing['master_id']} "
                             f"for {party}, reference {ref}. Not posted again.", existing)
    mid, resp = import_voucher(xml)
    # read it back: a bill only counts as posted once the voucher can be found in Tally
    vno = voucher_by_master_id(mid, date) if mid else ""
    if not vno:
        found = find_voucher(vtype, party, ref, "Purchase" if kind == "purchase" else "Debit Note", date)
        vno = found and (found["voucher_no"] or found["master_id"])
    if not vno:
        raise TallyError(f"Tally answered that it created the voucher, but it can't be found in '{company()}'. "
                         f"Check which TallyPrime is open on port {config.get('tally', 'port', '9000')} "
                         f"and that '{company()}' is loaded there, then post again.")
    return {"voucher_no": vno, "master_id": mid, "response": resp[:2000], "xml": xml}
