"""Setting InvoiceDesk up against Glint's own TallyPrime company.

* detect_ledgers(): reads the company's ledgers and works out which purchase / CGST / SGST / IGST / freight /
  round-off ledger to use for each GST rate, from Tally's own GST settings (duty head, rate) and the names.
* readiness(): before anything is approved, lists every vendor ledger, stock item and ledger that waiting
  invoices will need and that Tally doesn't have, so posting never fails half way.
* create_vendor_ledgers(): creates missing supplier ledgers (group, state, GST registration, GSTIN).
"""
import re
import xml.etree.ElementTree as _ET

from defusedxml import ElementTree as ET

from . import config, db, gst, tally
from .tally import TallyError, e, fmt_rate

RATES = [5.0, 12.0, 18.0, 28.0]


def _num_in(name):
    return {float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%?", name)}


def _is(name, info, words, duty_words=()):
    n = name.lower()
    return any(w in n for w in words) or any(w in info.get("duty", "").lower() for w in duty_words)


def _pick(cands, want_rate, ledgers, prefer=("input", "purchase")):
    """Best ledger for a rate: Tally's own rate setting first, then a number in the name, else a single rate-less one."""
    if not cands:
        return None, "none found"
    by_cfg = [c for c in cands if ledgers[c]["rate"] and abs(ledgers[c]["rate"] - want_rate) < 0.001]
    by_name = [c for c in cands if want_rate in _num_in(c) and c not in by_cfg]
    pool = by_cfg + by_name
    if pool:
        pool.sort(key=lambda c: (_old_tax(c), not any(p in c.lower() for p in prefer), c not in by_cfg, len(c)))
        how = "GST rate set on the ledger" if pool[0] in by_cfg else "rate in the ledger name"
        return pool[0], how + (" (old CST/VAT name, please check)" if _old_tax(pool[0]) else "")
    rateless = [c for c in cands if not ledgers[c]["rate"] and not _num_in(c)]
    if len(rateless) == 1:
        return rateless[0], "only ledger of this kind"
    gst_named = [c for c in rateless if "gst" in c.lower() and "purchase" in c.lower() and not _old_tax(c)]
    if len(gst_named) == 1:                 # e.g. LOCAL PURCHASE GST beside "Purchase A/c" or old pre-GST ledgers
        return gst_named[0], "only GST ledger of this kind"
    local = [c for c in gst_named if re.search(r"\blocal\b|\bintra|within", c, re.I)]
    if len(local) == 1:                     # LOCAL PURCHASE GST beside a generic "Purchase GST"
        return local[0], "the local GST purchase ledger"
    if rateless:
        rateless.sort(key=lambda c: (_old_tax(c), not any(p in c.lower() for p in prefer), "gst" not in c.lower(),
                                     len(c)))
        return rateless[0], "closest match, please check"
    return None, "no ledger for this rate"


def _learn(ledgers, purchase, cgst, sgst, igst):
    """{(key, rate or None): (ledger, how)} from the ledgers in the company's own recent purchase vouchers.
    Tax ledgers give the rate; IGST in a voucher means a bill from another state."""
    from collections import Counter
    hist = tally.purchase_history()
    if not hist:
        return {}
    seen, vt = Counter(), Counter(v["type"] for v in hist if v["type"])
    for v in hist:
        led = [n for n in v["ledgers"] if n in ledgers]
        inter = any(n in igst for n in led)
        rates = set()
        for n in led:
            for key, pool, mult in (("cgst_ledger", cgst, 2), ("sgst_ledger", sgst, 2), ("igst_ledger", igst, 1)):
                if n in pool:
                    rt = ledgers[n]["rate"] or next(iter(sorted(_num_in(n))), 0)
                    if rt:
                        rates.add(rt * mult)
                        seen[(key, rt * mult, n)] += 1
        for n in led:
            if n in purchase:
                k = "purchase_ledger_interstate" if inter else "purchase_ledger"
                for rt in rates:
                    seen[(k, rt, n)] += 1
                seen[(k, None, n)] += 1
            elif re.search(r"creditor|debtor", ledgers[n]["group"], re.I):
                continue                # the supplier itself, e.g. "Shree Transport Pvt Ltd"
            elif re.search(r"freight|carriage|transport", n, re.I) and _freight_ok(n, ledgers):
                seen[("other_charges_ledger", None, n)] += 1
            elif re.search(r"round", n, re.I):
                seen[("round_off_ledger", None, n)] += 1
    best = {}
    for (key, rt, n), c in seen.most_common():
        best.setdefault((key, rt), (n, f"used in {c} of this company's purchase entries"))
    if vt:
        n, c = vt.most_common(1)[0]
        best[("vtype", None)] = (n, f"used in {c} of this company's purchase entries")
    # a purchase ledger Glint uses for every rate it has booked also covers rates not booked yet
    for k in ("purchase_ledger", "purchase_ledger_interstate"):
        used = {n for (kk, rt, n) in seen if kk == k and rt}
        if len(used) == 1 and (k, None) in best:
            for rt in RATES:
                best.setdefault((k, rt), (best[(k, None)][0], "the purchase ledger this company uses for every rate"))
    best.pop(("purchase_ledger", None), None)
    best.pop(("purchase_ledger_interstate", None), None)
    return best


_NOT_FREIGHT = r"x{3}|outward|payable|output|sales?\b|income|\burd\b"


def _freight_ok(n, ledgers):
    """Freight on a purchase goes to an expense or purchase ledger - never sales, income, a supplier or a placeholder."""
    L = ledgers.get(n, {})
    g = f'{L.get("group", "")} {L.get("parent", "")}'
    # a ledger with its own GSTIN is a party (a transporter like "JIVANJYOTI TRANSPORT CO.(GST)"), not an expense head,
    # even when Tally files it under a custom group whose name doesn't say "creditor"
    return (not re.search(_NOT_FREIGHT, n, re.I) and not re.search(r"income|sales|creditor|debtor|duties|supplier|transporter",
            g, re.I) and not L.get("gstin"))


def _old_tax(name):
    """Ledgers named for the taxes before GST (CST, VAT) are suggested only when nothing else fits."""
    return bool(re.search(r"\b(?:cst|vat)\b", name, re.I)) and "gst" not in name.lower()


def rates_in_use():
    rs = {float(r["gst_rate"]) for r in db.rows(
        """SELECT DISTINCT l.gst_rate FROM invoice_lines l JOIN invoices i ON i.id=l.invoice_id
           WHERE i.status NOT IN ('REJECTED','DUPLICATE')""") if r["gst_rate"]}
    return sorted(rs | set(RATES))


def detect_ledgers():
    """Returns list of rows: {key, label, rate, current, suggested, how}. key is the config.ini [tally] key."""
    ledgers, _ = tally.masters()
    tax = {n: i for n, i in ledgers.items() if "duties" in i["group"].lower() or i["duty"]}
    purchase = [n for n, i in ledgers.items() if "purchase" in i["group"].lower()]
    # Glint posts every rate to LOCAL / INTERSTATE PURCHASE GST: ledgers named "purchase" beat others in the
    # Purchase Accounts group such as "Consumables 5%"; returns and imports are never the purchase ledger
    named = [n for n in purchase if "purchase" in n.lower() and not re.search(r"return|import", n, re.I)]
    purchase = named or purchase
    inter_words = ("inter", "igst", "outside", "out of state", "central")
    local_p = [n for n in purchase if not any(w in n.lower() for w in inter_words)]
    inter_p = [n for n in purchase if any(w in n.lower() for w in inter_words)] or local_p
    # input tax only: not output/payable, reverse charge (RCM) or the electronic credit ledger (ECL)
    not_output = lambda n: not re.search(r"output|payable|paid|\burd\b|\brcm\b|reverse|\becl\b|cash\s*ledger", n, re.I)  # noqa: E731
    cgst = [n for n, i in tax.items() if not_output(n) and _is(n, i, ("cgst", "central gst"), ("central",))]
    sgst = [n for n, i in tax.items() if not_output(n) and _is(n, i, ("sgst", "utgst", "state gst"), ("state",))]
    igst = [n for n, i in tax.items() if not_output(n) and _is(n, i, ("igst", "integrated"), ("integrated",))]
    learned = _learn(ledgers, set(purchase), set(cgst), set(sgst), set(igst))
    rows = []
    for r in rates_in_use():
        half = r / 2
        for key, label, cands, want in (("purchase_ledger", "Purchase (same state)", local_p, r),
                                        ("purchase_ledger_interstate", "Purchase (other state)", inter_p, r),
                                        ("cgst_ledger", "CGST", cgst, half), ("sgst_ledger", "SGST", sgst, half),
                                        ("igst_ledger", "IGST", igst, r)):
            name, how = learned.get((key, r)) or _pick(cands, want, ledgers)
            current = tally.ledger_name(key if key != "purchase_ledger_interstate" else "purchase_ledger", r,
                                        interstate=key == "purchase_ledger_interstate")
            rows.append({"key": f"{key}_{fmt_rate(r)}", "label": f"{label} {fmt_rate(r)}%", "rate": r,
                         "current": current, "current_ok": current in ledgers, "suggested": name, "how": how})
    # the twin of the sure other-state ledger: INTERSTATE PURCHASE GST -> LOCAL PURCHASE GST
    unsure = lambda x: not x["suggested"] or "please check" in x["how"] or x["how"] in ("none found", "no ledger for this rate")  # noqa: E731
    by_low = {n.lower(): n for n in local_p}
    for x in rows:
        if x["key"].startswith("purchase_ledger_") and not x["key"].startswith("purchase_ledger_interstate") and unsure(x):
            other = next((y for y in rows if y["key"] == "purchase_ledger_interstate_" + x["key"].rsplit("_", 1)[1]), None)
            if other and other["suggested"] and not unsure(other):
                twin = re.sub(r"inter[\s-]*state|out\s*of\s*state|outside\s*state", "local", other["suggested"], flags=re.I)
                plain = re.sub(r"\s+", " ", re.sub(r"inter[\s-]*state|out\s*of\s*state|outside\s*state", "", other["suggested"], flags=re.I)).strip()
                hit = by_low.get(twin.lower()) or by_low.get(plain.lower())
                if hit:
                    x["suggested"], x["how"] = hit, f"same-state twin of {other['suggested']}"
    # Glint books every rate to one purchase ledger: when all the sure rows agree, the unsure rates follow them
    for key in ("purchase_ledger", "purchase_ledger_interstate"):
        mine = [x for x in rows if x["key"].rsplit("_", 1)[0] == key]
        sure = {x["suggested"] for x in mine if x["suggested"] and "please check" not in x["how"]
                and x["how"] != "none found"}
        if len(sure) == 1:
            (only,) = sure
            for x in mine:
                if not x["suggested"] or "please check" in x["how"] or x["how"] in ("none found", "no ledger for this rate"):
                    x["suggested"], x["how"] = only, "the purchase ledger used for the other rates"
    for key, label, words in (("other_charges_ledger", "Freight / charges", ("freight", "carriage", "transport")),
                              ("round_off_ledger", "Round off", ("round",))):
        cands = [n for n in ledgers if any(w in n.lower() for w in words)
                 and (key != "other_charges_ledger" or _freight_ok(n, ledgers))
                 and not re.search(r"x{3}|outward|payable|output", n, re.I)]   # "Freight XXX" is a placeholder
        # Glint: "Freight (GST Charged on Freight)-18%" - a GST freight ledger beats a bare one
        name = sorted(cands, key=lambda n: ("gst" not in n.lower() if key == "other_charges_ledger" else False,
                                             len(n)))[0] if cands else None
        how = "name contains " + "/".join(words) if name else "none found"
        name, how = learned.get((key, None)) or (name, how)
        current = config.get("tally", key)
        # a sales / income ledger is never right for purchase freight, even if it was saved before
        income = re.search(r"sales?\b|income", current, re.I) or \
            re.search(r"income|sales", ledgers.get(current, {}).get("group", ""), re.I)
        ok = current in ledgers and not (key == "other_charges_ledger" and income)
        if key == "other_charges_ledger" and not name:
            # no freight ledger at all: freight is part of the purchase cost, as accountants book it
            name = next((x["suggested"] for x in rows if x["key"] == "purchase_ledger_18" and not unsure(x)), None)
            how = "no freight ledger in Tally: added to the purchase cost" if name else how
        rows.append({"key": key, "label": label, "rate": None, "current": current, "current_ok": ok,
                     "suggested": name, "how": how})
    try:
        vtypes = tally.voucher_types()
    except TallyError:
        vtypes = {}
    for key, label, base, default in (("purchase_voucher_type", "Purchase voucher type", "purchase", "Purchase"),
                                      ("debit_note_voucher_type", "Debit note voucher type", "debit note", "Debit Note")):
        cands = [n for n, p in vtypes.items() if p.lower() == base or n.lower() == base]
        # "PURCHASE GST" first; then the plain type ("Debit Note"), never export/excise ones like "Ex-Debit Note"
        cands.sort(key=lambda n: ("gst" not in n.lower(), bool(re.match(r"ex[-\s]|export|excise", n, re.I)),
                                  n.lower() != base, len(n)))
        current = config.get("tally", key, default)
        name, how = (cands[0], f"voucher type in Tally under {base.title()}") if cands else (None, "none found")
        if key == "purchase_voucher_type" and learned.get(("vtype", None)):
            name, how = learned[("vtype", None)]
        rows.append({"key": key, "label": label, "rate": None, "current": current, "current_ok": current in vtypes,
                     "suggested": name, "vtype": True, "how": how})
    return rows, sorted(ledgers)


def auto_map(username="system"):
    """Saves the suggested ledger / voucher type for every row whose current setting isn't in this Tally company,
    so nobody has to type the mapping in. Unsure suggestions ("please check") are left for a person.
    Returns the {key: name} it saved."""
    rows, _ = detect_ledgers()
    by_hand = config.get_bool("tally", "mapping_saved_by_hand")
    # the plain "Purchase" type from a fresh install gives way to the company's GST one (Glint: PURCHASE GST)
    plain = lambda r: r.get("vtype") and not by_hand and r["current"].lower() in ("purchase", "debit note")  # noqa: E731
    auto_keys = set(filter(None, config.get("tally", "auto_mapped", "").split(",")))
    if not config.get("tally", "auto_mapped", "") and not by_hand:
        auto_keys = {r["key"] for r in rows}      # 1.5.3 mapped without keeping a list; nobody has saved by hand
    vals = {r["key"]: r["suggested"] for r in rows
            if r["suggested"] and r["suggested"] != r["current"] and "please check" not in r["how"]
            and (not r["current_ok"] or plain(r) or (r["key"] in auto_keys and not by_hand))}
    if vals:
        config.save_values("tally", dict(vals, auto_mapped=",".join(sorted(auto_keys | set(vals)))))
        db.audit(username, None, "Tally mapping set automatically",
                 "; ".join(f"{k} = {v}" for k, v in sorted(vals.items())))
    return vals


def readiness():
    """What waiting invoices need from Tally that it doesn't have yet."""
    ledgers, items = tally.masters()
    item_mode = config.get("tally", "voucher_mode", "item").lower() == "item"
    ours = config.company_state_code()
    # one query for every waiting line; each supplier, item and ledger is then checked once, not once per line
    rows = db.rows("""SELECT i.id, i.invoice_no, i.vendor_gstin, i.vendor_name, l.gst_rate, l.is_charge,
                             l.item_code, l.description, p.item_code AS po_code, p.description AS po_desc
                      FROM invoices i LEFT JOIN invoice_lines l ON l.invoice_id = i.id
                      LEFT JOIN po_lines p ON p.id = l.po_line_id
                      WHERE i.status IN ('PENDING_APPROVAL','APPROVED','POST_FAILED','ON_HOLD') ORDER BY i.id, l.id""")
    vendors, missing_items, missing_ledgers = {}, {}, {}
    vendor_ok, item_ok, needs, invs = {}, {}, {}, set()
    for r in rows:
        invs.add(r["id"])
        g = (r["vendor_gstin"] or "").upper()
        if (g, r["vendor_name"]) not in vendor_ok:
            try:
                tally.vendor_ledger(r["vendor_gstin"], r["vendor_name"])
                vendor_ok[(g, r["vendor_name"])] = True
            except TallyError:
                vendor_ok[(g, r["vendor_name"])] = False
        if not vendor_ok[(g, r["vendor_name"])]:
            v = vendors.setdefault(g, {"gstin": g, "name": _vendor_name(r), "invoices": []})
            if r["invoice_no"] not in v["invoices"]:
                v["invoices"].append(r["invoice_no"])
        if r["gst_rate"] is None and r["is_charge"] is None:
            continue                    # invoice without lines yet
        inter = g[:2] != ours
        rt = float(r["gst_rate"] or 0)
        k = (rt, inter, bool(r["is_charge"]))
        if k not in needs:
            needed = [tally.ledger_name("purchase_ledger", rt, inter)] if not r["is_charge"] else \
                [config.get("tally", "other_charges_ledger", "Freight Inward")]
            if rt:
                needed += [tally.ledger_name("igst_ledger", rt)] if inter else \
                    [tally.ledger_name("cgst_ledger", rt), tally.ledger_name("sgst_ledger", rt)]
            needs[k] = needed
        for n in needs[k]:
            if n not in ledgers:
                missing_ledgers.setdefault(n, set()).add(r["invoice_no"])
        if item_mode and not r["is_charge"]:
            code, desc = (r["po_code"], r["po_desc"]) if r["po_code"] is not None or r["po_desc"] is not None \
                else (r["item_code"], r["description"])
            if (code, desc) not in item_ok:
                try:
                    tally.stock_item(code, desc)
                    item_ok[(code, desc)] = True
                except TallyError:
                    item_ok[(code, desc)] = False
            if not item_ok[(code, desc)]:
                missing_items.setdefault(code or desc, {"code": code, "description": desc,
                                                        "invoices": set()})["invoices"].add(r["invoice_no"])
    return {"vendors": list(vendors.values()),
            "stock_items": [dict(v, invoices=sorted(v["invoices"])) for v in missing_items.values()],
            "ledgers": [{"name": k, "invoices": sorted(v)} for k, v in sorted(missing_ledgers.items())],
            "checked": len(invs), "ledger_count": len(ledgers), "item_count": len(items)}


def _vendor_name(inv):
    """Supplier name as Glint's ERP has it on the PO (cleaner than OCR), else as on the invoice."""
    po = db.row("SELECT vendor_name FROM po_lines WHERE vendor_gstin=? AND vendor_name<>'' LIMIT 1",
                ((inv["vendor_gstin"] or "").upper(),))
    return ((po["vendor_name"] if po else "") or inv["vendor_name"] or "").strip()


def create_vendor_ledgers(vendors, username):
    """Creates supplier ledgers in Tally. vendors: [{name, gstin}]. Returns (created_names, errors)."""
    group = config.get("tally", "vendor_group", "Sundry Creditors")
    done, errs = [], []
    for v in vendors:
        name, g = v["name"].strip(), v["gstin"].strip().upper()
        if not name or not gst.GSTIN_RE.match(g):
            errs.append(f"{name or g}: needs a name and a valid GSTIN")
            continue
        state = gst.STATES.get(g[:2], "")
        body = (f'<LEDGER NAME="{e(name)}" ACTION="Create"><NAME>{e(name)}</NAME><PARENT>{e(group)}</PARENT>'
                f"<ISBILLWISEON>Yes</ISBILLWISEON><COUNTRYNAME>India</COUNTRYNAME><LEDSTATENAME>{e(state)}</LEDSTATENAME>"
                f"<GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE><PARTYGSTIN>{e(g)}</PARTYGSTIN></LEDGER>")
        txt = tally._send(tally._envelope(body, "All Masters"))
        try:
            root = ET.fromstring(txt)
        except _ET.ParseError:
            errs.append(f"{name}: unexpected reply from Tally")
            continue
        if int(root.findtext(".//CREATED") or 0) >= 1 or int(root.findtext(".//ALTERED") or 0) >= 1:
            done.append(name)
            db.execute("INSERT OR REPLACE INTO vendor_map VALUES (?,?,?)", (g, name, name))
            db.audit(username, None, "Vendor ledger created in Tally", f"{name} ({g}) under {group}")
        else:
            errs.append(f"{name}: " + (" ".join(x.text or "" for x in root.iter("LINEERROR")) or txt[:200]))
    tally._cache.update(t=0, ledgers=None, items=None)
    return done, errs
