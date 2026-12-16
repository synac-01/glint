"""The maths of every voucher, checked on 2,000 random bills the way an accountant would check them."""
import random
from decimal import ROUND_HALF_UP, Decimal
from xml.etree import ElementTree as ET

import mock_tally
from app import tally

ITEMS = list(mock_tally.ITEMS)


def r2(x):
    return float(Decimal(str(x)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def bill(rng, n):
    inter = rng.random() < 0.4
    lines = []
    for i in range(rng.randint(1, 8)):
        qty = rng.choice([1, 2, 3, 7.5, 12, 96, 120, 1000, 6000, 9999, 0.125])
        rate = rng.choice([0.01, 0.37, 1.5, 4.25, 14.75, 99.99, 1234.56, round(rng.uniform(0.5, 9000), 2)])
        disc = r2(qty * rate * rng.choice([0, 0, 0.02, 0.05, 0.10]))
        taxable = r2(qty * rate - disc)
        lines.append({"item_code": "", "description": rng.choice(ITEMS), "uom": "Nos", "qty": qty, "rate": rate,
                      "discount": disc, "taxable": taxable, "gst_rate": rng.choice([0, 5, 12, 18, 18, 28])})
    freight = rng.choice([0, 0, 0, 450, 2400.5])
    if freight and rng.random() < 0.5:        # freight billed with GST, as its own line
        lines.append({"item_code": "", "description": "Freight", "uom": "", "qty": 1, "rate": freight, "discount": 0,
                      "taxable": freight, "gst_rate": 18, "is_charge": 1})
        freight = 0
    # vendor's own tax, rounded per line, half up (how Indian billing software does it)
    if inter:
        igst, cgst, sgst = sum(r2(l["taxable"] * l["gst_rate"] / 100) for l in lines), 0, 0
    else:
        cgst = sum(r2(l["taxable"] * l["gst_rate"] / 200) for l in lines)
        sgst, igst = cgst, 0
    cgst, sgst, igst = r2(cgst), r2(sgst), r2(igst)
    taxable = r2(sum(l["taxable"] for l in lines))
    exact = r2(taxable + cgst + sgst + igst + freight)
    total = float(Decimal(str(exact)).quantize(Decimal("1"), ROUND_HALF_UP))
    inv = {"id": n, "vendor_name": "Shree Ganesh Packaging Industries",
           "vendor_gstin": "24AACCV4417D1ZQ" if inter else "27AAQFS7310B1Z9", "invoice_no": f"M{n}",
           "invoice_date": "2026-12-08", "po_number": "PO/1", "taxable_value": taxable, "cgst": cgst, "sgst": sgst,
           "igst": igst, "other_charges": freight, "round_off": r2(total - exact), "total": total}
    return inv, lines, inter


def entries(xml):
    v = ET.fromstring(xml).find(".//VOUCHER")
    led = [(e.findtext("LEDGERNAME"), float(e.findtext("AMOUNT"))) for e in v.iter("LEDGERENTRIES.LIST")]
    inv = [(e.find("ACCOUNTINGALLOCATIONS.LIST").findtext("LEDGERNAME"), float(e.findtext("AMOUNT")),
            e.findtext("RATE"), e.findtext("BILLEDQTY")) for e in v.iter("ALLINVENTORYENTRIES.LIST")]
    return led, inv


def test_two_thousand_random_bills_add_up_to_the_paisa(erp):
    rng = random.Random(2026)
    for n in range(2000):
        inv, lines, inter = bill(rng, n)
        xml, _, party = tally.build_purchase(inv, lines)
        led, items = entries(xml)
        amounts = [a for _, a in led] + [a for _, a, _, _ in items]
        where = f"bill {n}: {inv}"
        assert abs(sum(amounts)) < 0.005, "voucher does not balance - " + where
        assert [a for nme, a in led if nme == party] == [inv["total"]], "supplier not credited the bill total - " + where

        def head(key):
            names = {tally.ledger_name(key, l["gst_rate"]) for l in lines if l["gst_rate"]}
            return r2(-sum(a for nme, a in led if nme in names))
        if inter:
            assert head("igst_ledger") == inv["igst"], "IGST differs from the bill - " + where
        else:
            assert head("cgst_ledger") == inv["cgst"] and head("sgst_ledger") == inv["sgst"], "CGST/SGST - " + where
        # each rate's tax is that rate x its taxable value (a few paise of per-line rounding at most)
        for rt in {l["gst_rate"] for l in lines if l["gst_rate"]}:
            base = sum(l["taxable"] for l in lines if l["gst_rate"] == rt)
            keys = ["igst_ledger"] if inter else ["cgst_ledger", "sgst_ledger"]
            got = -sum(a for nme, a in led if nme in {tally.ledger_name(k, rt) for k in keys})
            assert abs(got - base * rt / 100) <= 0.01 * len(lines) + 0.01, f"{rt}% tax {got} vs {base * rt / 100} - " + where
        # purchase value per rate = sum of its lines; qty x rate = amount on every item row
        for rt in {l["gst_rate"] for l in lines if not l.get("is_charge")}:
            pl = tally.ledger_name("purchase_ledger", rt, inter)
            want = r2(sum(l["taxable"] for l in lines if l["gst_rate"] == rt and not l.get("is_charge")))
            assert r2(-sum(a for nme, a, _, _ in items if nme == pl)) == want, "purchase value per rate - " + where
        for nme, a, rate, qty in items:
            q = float(qty.split()[0])
            assert abs(float(rate.split("/")[0]) * q + a) <= 0.0001 * q + 0.01, f"qty x rate != amount - " + where
        ro = [a for nme, a in led if nme == tally.ledger_name("round_off_ledger", 0) or nme == "Round Off"]
        assert all(abs(x) < 1 for x in ro), "round-off of a rupee or more - " + where


def test_one_thousand_random_debit_notes_add_up(erp):
    import json
    from app import matching
    rng = random.Random(77)
    for n in range(1000):
        inter = rng.random() < 0.4
        g = "24AACCV4417D1ZQ" if inter else "27AAQFS7310B1Z9"
        dl = []
        for i in range(rng.randint(1, 5)):
            kind = rng.choice(["qty", "qty", "rate"])
            q = rng.choice([1, 3, 12.5, 96, 6000])
            rate = rng.choice([0.37, 4.25, 14.75, 1234.56])
            dl.append({"kind": kind, "reason": "Rejected" if kind == "qty" else "Rate difference", "item_code": "",
                       "description": rng.choice(ITEMS), "uom": "Nos", "qty": q, "rate": rate,
                       "amount": matching.r2(q * rate), "gst_rate": float(rng.choice([5, 12, 18, 28]))})
        t = matching.debit_note_totals(dl, g)
        exact = sum(l["amount"] * l["gst_rate"] / 100 for l in dl)
        assert abs(t["cgst"] + t["sgst"] + t["igst"] - exact) <= 0.011, (n, t, exact)
        assert t["cgst"] == t["sgst"] or inter
        assert r2(t["taxable"] + t["cgst"] + t["sgst"] + t["igst"]) == t["total"]
        dn = dict(t, dn_number=f"DN/{n}", lines=json.dumps(dl))
        inv = {"vendor_gstin": g, "vendor_name": "Shree Ganesh Packaging Industries", "invoice_no": f"B{n}",
               "invoice_date": "2026-12-08"}
        xml, _, party = tally.build_debit_note(inv, dn)
        led, items = entries(xml)
        amounts = [a for _, a in led] + [a for _, a, _, _ in items]
        assert abs(sum(amounts)) < 0.005, f"debit note {n} does not balance"
        assert [a for nme, a in led if nme == party] == [-t["total"]], f"debit note {n}: supplier not debited the total"
        for key, head in (("igst_ledger", "igst"), ("cgst_ledger", "cgst"), ("sgst_ledger", "sgst")):
            names = {tally.ledger_name(key, l["gst_rate"]) for l in dl}
            assert r2(sum(a for nme, a in led if nme in names)) == t[head], f"debit note {n}: {head}"
