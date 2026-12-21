"""A fake TallyPrime XML server for testing without touching your real books.

    python tools\\mock_tally.py            (listens on port 9000)

Then point config.ini [tally] port to 9000 (and close the real Tally) or run this on 9001
and set port = 9001. Vouchers "posted" here are printed and saved to tools/mock_tally_vouchers/.
"""
import re
from xml.sax.saxutils import escape
import sys
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

OUT = Path(__file__).parent / "mock_tally_vouchers"
OUT.mkdir(exist_ok=True)

LEDGERS = {
    "Shree Ganesh Packaging Industries": "27AAQFS7310B1Z9", "Vasundhara Aromatics Pvt Ltd": "24AACCV4417D1ZQ",
    "Purchase GST @18%": "", "Purchase GST @5%": "", "Purchase GST @28%": "", "Purchase GST @40%": "",
    "Interstate Purchase GST @18%": "", "Interstate Purchase GST @5%": "", "Interstate Purchase GST @28%": "",
    "Input CGST @9%": "", "Input SGST @9%": "", "Input CGST @2.5%": "", "Input SGST @2.5%": "",
    "Input IGST @18%": "", "Input IGST @5%": "", "Round Off": "", "Freight Inward": "",
}
ITEMS = {"PET Bottle 100ml Clear": "Nos", "Flip-top Cap 24mm White": "Nos", "Printed Mono Carton Face Wash 100ml": "Nos",
         "Rose Fragrance Oil RF-22": "Kg", "Glycerin IP 99.5%": "Kg", "Shea Butter Refined": "Kg"}
VOUCHERS = []  # dicts
HISTORY = []   # purchase entries "typed in by Glint" before InvoiceDesk: [{"type", "ledgers"}]
VTYPES = {"Purchase": "Purchase", "PURCHASE GST": "Purchase", "Debit Note": "Debit Note", "Payment": "Payment"}
COMPANY = "Glint Cosmetics Pvt Ltd"
GODOWNS = ["Main Location"]   # Glint's Tally sets aside item lines without a valid godown
QUIRKS = set()   # "empty_voucher": lookups also return an empty <VOUCHER/> (seen on Glint's server); "lose": say created, keep nothing
GROUPS = {}    # ledger name -> group, where the name alone would put it in the wrong group


def ledger_xml(n, g):
    """Like a real company: group, GST duty head and rate on tax ledgers."""
    import re as _re
    low = n.lower()
    if n in GROUPS:
        grp, duty, rate = GROUPS[n], "", ""
    elif g:
        grp, duty, rate = "Sundry Creditors", "", ""
    elif "cgst" in low or "sgst" in low or "igst" in low:
        grp = "Duties & Taxes"
        duty = "Central Tax" if "cgst" in low else "State Tax" if "sgst" in low else "Integrated Tax"
        m = _re.search(r"(\d+(?:\.\d+)?)%", n)
        rate = m.group(1) if m else ""
    elif "purchase" in low:
        grp, duty, rate = "Purchase Accounts", "", ""
    else:
        grp, duty, rate = "Indirect Expenses", "", ""
    from xml.sax.saxutils import escape as x
    n, grp = x(n, {'"': "&quot;"}), x(grp)
    return (f'<LEDGER NAME="{n}"><PARENT>{grp}</PARENT><_PRIMARYGROUP>{grp}</_PRIMARYGROUP>'
            f'<PARTYGSTIN>{g}</PARTYGSTIN><GSTDUTYHEAD>{duty}</GSTDUTYHEAD>'
            f'<RATEOFTAXCALCULATION>{rate}</RATEOFTAXCALCULATION></LEDGER>')


def reply(h, body, code=200):
    b = body.encode()
    h.send_response(code)
    h.send_header("Content-Type", "text/xml; charset=utf-8")
    h.send_header("Content-Length", str(len(b)))
    h.end_headers()
    h.wfile.write(b)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        reply(self, "<RESPONSE>TallyPrime Server is Running (MOCK)</RESPONSE>")

    def do_POST(self):
        xml = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        root = ET.fromstring(xml)
        req = root.findtext(".//TALLYREQUEST")
        if req == "Export":
            ctype = root.findtext(".//COLLECTION/TYPE")
            if ctype == "Company":
                body = f'<COMPANY NAME="{COMPANY}"><NAME>{COMPANY}</NAME></COMPANY>'
            elif ctype == "Ledger":
                body = "".join(ledger_xml(n, g) for n, g in LEDGERS.items())
            elif ctype == "VoucherType":
                body = "".join(f'<VOUCHERTYPE NAME="{escape(n)}"><PARENT>{p}</PARENT></VOUCHERTYPE>' for n, p in VTYPES.items())
            elif ctype == "Godown":
                body = "".join(f'<GODOWN NAME="{escape(g)}"/>' for g in GODOWNS)
            elif ctype == "StockItem":
                body = "".join(f'<STOCKITEM NAME="{escape(n, {chr(34): "&quot;"})}"><BASEUNITS>{u}</BASEUNITS></STOCKITEM>' for n, u in ITEMS.items())
            elif ctype == "Voucher" and "IsCancelled" in (root.findtext(".//SYSTEM") or ""):   # history read
                body = "".join(f"<VOUCHER><VOUCHERTYPENAME>{escape(v['type'])}</VOUCHERTYPENAME>"
                               + "".join(f"<LEDGERNAME>{escape(n)}</LEDGERNAME>" for n in v.get("ledgers", []))
                               + "</VOUCHER>" for v in VOUCHERS + HISTORY if v["type"] in VTYPES and VTYPES[v["type"]] == "Purchase")
            else:
                f = root.findtext(".//SYSTEM") or ""
                m = re.search(r"\$MasterID = (\d+)", f)
                hits = []
                if m:
                    hits = [v for v in VOUCHERS if v["mid"] == int(m.group(1))]
                else:
                    t = re.search(r'\$VoucherTypeName = "(.*?)"', f).group(1)
                    p = re.search(r'\$PartyLedgerName = "(.*?)"', f).group(1)
                    r = re.search(r'\$Reference = "(.*?)"', f).group(1)
                    base = "Purchase" if "IsPurchase" in f else "Debit Note" if "IsDebitNote" in f else None
                    same = lambda vt: vt == t or (base and VTYPES.get(vt) == base)  # noqa: E731
                    hits = [v for v in VOUCHERS + HISTORY if same(v["type"]) and v.get("party") == p
                            and r in (v.get("ref"), v.get("no"))]
                body = "".join(f"<VOUCHER><VOUCHERNUMBER>{v['no']}</VOUCHERNUMBER><MASTERID>{v.get('mid', 9000)}</MASTERID></VOUCHER>" for v in hits)
                if "empty_voucher" in QUIRKS:
                    body = "<VOUCHER></VOUCHER>" + body
            return reply(self, f"<ENVELOPE><COLLECTION>{body}</COLLECTION></ENVELOPE>")

        # Import: masters (supplier ledgers) or vouchers
        led = root.find(".//LEDGER")
        if led is not None and root.find(".//VOUCHER") is None:
            n = led.findtext("NAME") or led.get("NAME")
            if led.findtext("PARENT") != "Sundry Creditors" or not led.findtext("PARTYGSTIN"):
                return reply(self, "<RESPONSE><CREATED>0</CREATED><ERRORS>1</ERRORS><LINEERROR>Bad ledger</LINEERROR></RESPONSE>")
            existed = n in LEDGERS
            LEDGERS[n] = led.findtext("PARTYGSTIN")
            print(f"[mock tally] {'altered' if existed else 'created'} ledger {n}")
            return reply(self, f"<RESPONSE><CREATED>{0 if existed else 1}</CREATED><ALTERED>{1 if existed else 0}</ALTERED><ERRORS>0</ERRORS></RESPONSE>")
        v = root.find(".//VOUCHER")
        errs = []
        total = 0.0
        for le in v.iter("LEDGERENTRIES.LIST"):
            n = le.findtext("LEDGERNAME")
            if n not in LEDGERS:
                errs.append(f"Ledger '{n}' does not exist!")
            total += float(le.findtext("AMOUNT"))
        for ie in v.iter("ALLINVENTORYENTRIES.LIST"):
            n = ie.findtext("STOCKITEMNAME")
            if n not in ITEMS:
                errs.append(f"Stock Item '{n}' does not exist!")
            for al in ie.iter("ACCOUNTINGALLOCATIONS.LIST"):
                if al.findtext("LEDGERNAME") not in LEDGERS:
                    errs.append(f"Ledger '{al.findtext('LEDGERNAME')}' does not exist!")
            total += float(ie.findtext("AMOUNT"))
        if abs(total) > 0.005:
            errs.append(f"Voucher totals do not match! Dr/Cr difference {total:.2f}")
        if v.findtext("VOUCHERTYPENAME") not in VTYPES:
            errs.append(f"Voucher Type '{v.findtext('VOUCHERTYPENAME')}' does not exist!")
        if errs:
            return reply(self, f"<RESPONSE><CREATED>0</CREATED><ALTERED>0</ALTERED><ERRORS>1</ERRORS>"
                               f"<LINEERROR>{' '.join(errs)}</LINEERROR></RESPONSE>")
        mid = len(VOUCHERS) + 1001
        vtype = v.findtext("VOUCHERTYPENAME")
        no = v.findtext("VOUCHERNUMBER") or f"{'PUR' if vtype == 'Purchase' else 'DN'}/{sum(1 for x in VOUCHERS if x['type'] == vtype) + 1}"
        bad = [b.findtext("GODOWNNAME") for b in v.iter("BATCHALLOCATIONS.LIST")]
        if any(True for _ in v.iter("ALLINVENTORYENTRIES.LIST")) and (not bad or any(g not in GODOWNS for g in bad)):
            QUIRKS.add("_godown")
        if "exception" in QUIRKS or "_godown" in QUIRKS:
            QUIRKS.discard("_godown")      # TallyPrime keeps a voucher aside, as on Glint's server on 21 Dec
            return reply(self, "<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER><BODY><DATA><IMPORTRESULT>"
                               "<CREATED>0</CREATED><ALTERED>0</ALTERED><ERRORS>0</ERRORS><EXCEPTIONS>1</EXCEPTIONS>"
                               "<VCHNUMBER>26-27/1463</VCHNUMBER><DESC>Godown not specified for SHRINK- 285 x 440MM</DESC>"
                               "</IMPORTRESULT></DATA></BODY></ENVELOPE>")
        if "lose" in QUIRKS:
            return reply(self, f"<RESPONSE><CREATED>1</CREATED><ERRORS>0</ERRORS><LASTVCHID>{mid}</LASTVCHID></RESPONSE>")
        VOUCHERS.append({"mid": mid, "no": no, "type": vtype, "party": v.findtext("PARTYLEDGERNAME"), "ref": v.findtext("REFERENCE"),
                         "ledgers": [x.text for x in v.iter("LEDGERNAME") if x.text]})
        (OUT / f"{mid}_{no.replace('/', '-')}.xml").write_text(xml.replace("><", ">\n<"), encoding="utf-8")
        print(f"[mock tally] created {vtype} {no} for {v.findtext('PARTYLEDGERNAME')} ref {v.findtext('REFERENCE')}")
        reply(self, f"<RESPONSE><CREATED>1</CREATED><ALTERED>0</ALTERED><DELETED>0</DELETED><LASTVCHID>{mid}</LASTVCHID>"
                    f"<LASTMID>0</LASTMID><COMBINED>0</COMBINED><IGNORED>0</IGNORED><ERRORS>0</ERRORS><CANCELLED>0</CANCELLED></RESPONSE>")


if __name__ == "__main__":
    PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9000
    print(f"Mock TallyPrime listening on http://localhost:{PORT}  (Ctrl+C to stop)")
    HTTPServer(("0.0.0.0", PORT), H).serve_forever()
