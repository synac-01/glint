"""Reads invoices, POs and GRNs without AI: OCR words (app.ocr) -> fields and item lines.

Item lines are found by arithmetic, not by layout: a row where quantity x rate = amount is an item.
That works across suppliers' different formats. Totals are cross-checked the same way."""
import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from . import config, gst, ocr

NUM_RE = re.compile(r"(?<![\w/.\-])\(?-?\d[\d,]*(?:\.\d+)?\)?(?![\w/%]|\.\d)", re.ASCII)
SLABS = (0, 0.1, 0.25, 1.5, 3, 5, 6, 12, 18, 28, 40)
UOMS = {"nos", "no", "pcs", "pc", "kg", "kgs", "gm", "gms", "ltr", "l", "mtr", "m", "box", "boxes", "set", "sets",
        "roll", "rolls", "pkt", "pack", "bag", "bags", "doz", "each", "unit", "units", "qty", "ea", "sheet", "sheets"}
CHARGE_RE = re.compile(r"freight|transport|cartage|packing\s*(?:&|and)?\s*forward|forwarding|courier|delivery|insurance|loading", re.I)
NOT_ITEM_RE = re.compile(r"of\s*pkgs|of\s*goods|kind\s*of|^\W*(?:sr|s)\.?\s*no\.?\W*$|^\W*no\.?\W*$|gstin|gst\s*no|\bpan\b|state\s*(?:name|code)?\s*:|phone|e-?mail|address|"
                         r"p\.?o\.?\s*no|order\s*no|invoice|consignee|buyer|bill(?:ed)?\s*to|ship(?:ped)?\s*to|"
                         r"dispatch|vehicle|transport|\birn\b|ack|e-?way", re.I)
HEAD_RE = re.compile(r"description|particulars|item\s*name|name\s*of\s*(?:product|goods)|product", re.I)
TOTALISH_RE = re.compile(r"\btotal|sub\s*total|amount\s*in\s*words|grand|taxable\s*amount|round", re.I)


def _f(s):
    s = str(s).replace(",", "").strip()
    neg = s.startswith("(") and s.endswith(")")
    try:
        v = float(s.strip("()"))
    except ValueError:
        return None
    return -v if neg else v


UOM_TAIL = re.compile(r"(\d)\s*(" + "|".join(sorted(UOMS, key=len, reverse=True)) + r")\.?$", re.I)
CELL_NUM = re.compile(r"[^\w(]{0,2}\(?-?\d[\d,]*(?:\.\d+)?\)?", re.ASCII)


def _cell(txt):
    """A cell's text with a trailing unit split off ("1,350PCS" -> "1,350") and O read as 0 in numbers."""
    txt = UOM_TAIL.sub(r"\1", txt.strip())
    txt = re.sub(r"(\d)\.\s+(\d)", r"\1.\2", txt)                       # "399. 62"
    if re.fullmatch(r"\d{1,3}(?:\.\d{2,3})+\.\d+", txt):                 # "16.992.000" = 16,992.000
        head, _, tail = txt.rpartition(".")
        txt = head.replace(".", ",") + "." + tail
    return txt.replace("O", "0") if re.fullmatch(r"[\dO.,]+", txt) else txt


def _nums(row, pure=False):
    """[(x, value, raw)] for the numbers in a row, left to right. pure=True: only cells that are just a number."""
    out = []
    for w in row["w"]:
        span, pos = max(len(w[4]), 1), 0
        for part in w[4].split("|"):                                      # OCR joins neighbouring cells with "|"
            txt = _cell(part)
            x = w[0] + (w[2] - w[0]) * pos / span
            pos += len(part) + 1
            if pure and not CELL_NUM.fullmatch(txt):
                continue
            for m in NUM_RE.finditer(txt):
                v = _f(m.group())
                if v is not None:
                    out.append((x + (w[2] - w[0]) * m.start() / span, v, m.group()))
    return out


def _snap(r):
    return min(SLABS, key=lambda s: abs(s - r)) if r is not None else 0


def _close(a, b, tol=1.0):
    return abs(a - b) <= max(tol, 0.006 * abs(b))


def _anchor(nums):
    """Finds qty x rate = amount among a row's numbers. Returns (i_qty, i_rate, i_amount, per) or None."""
    best = None
    for k in range(2, len(nums)):
        c = nums[k][1]
        if c < 1:
            continue
        for j in range(1, k):
            for i in range(j):
                a, b = nums[i][1], nums[j][1]
                if a <= 0 or b <= 0 or a > 10_000_000:
                    continue
                for per in (1, 1000):
                    if c >= 5 and _close(a * b / per, c, 0.51 if per == 1 else 0.05):
                        cand = (a != int(a), k - i, -i, (i, j, k, per))  # quantities are whole numbers
                        if best is None or cand < best:
                            best = cand
                        break
    return best[-1] if best else None


def _text_cells(row, x_max):
    return [w for w in row["w"] if w[2] <= x_max + 2 and not re.fullmatch(r"[\d.,/\-]+", w[4])]


SPEC_RE = re.compile(r"^(?:PLACEMENT|SIZE|COLOU?R|ARTWORK|MATERIAL|WEIGHT|GSM|TYPE|NO\.?OF|PRINT|LAMINATION|MICRON|NECK|"
                     r"SHAPE|FINISH|PLIES|REQUIRED|SURFACE|STATE|CODE|PHONE|PIN)", re.I)


def _code_in(desc):
    m = re.search(r"ITEM\s*CODE\s*[-:.]?\s*([A-Z0-9][A-Z0-9\-/*.]+)", desc)
    cands = [m.group(1)] if m else [c for c in re.findall(
        r"\b((?=[A-Z0-9\-/*.]*\d)(?=[A-Z0-9\-/*.]*[A-Z])[A-Z0-9]+(?:[\-/*.][A-Z0-9]+)+)\b", desc) if not SPEC_RE.match(c)]
    if not cands:
        return ""
    parts = re.split(r"([\-/*.])", cands[0])
    while len(parts) > 2 and re.fullmatch(r"[A-Z]{5,}", parts[-1]) and any(c.isdigit() for c in "".join(parts[:-2])):
        parts = parts[:-2]                                        # "...-0042-ALOEBODYGEL": the product name ran on
    parts[-1] = re.sub(r"(\d)[A-Z]{5,}$", r"\1", parts[-1])        # "POUCH-18SUNRISE" -> "POUCH-18"
    return "".join(parts)


def _by_heading(rows, idx, nums):
    """A rate cell the OCR missed: under a 'Qty ... Amount' heading, rate = amount / quantity."""
    if len(nums) < 2 or TOTALISH_RE.search(rows[idx]["text"]):
        return None
    for h in rows[max(idx - 6, 0):idx][::-1]:
        q = next((w for w in h["w"] if re.match(r"qty|quantity", w[4], re.I)), None)
        if not q:
            continue
        amt = next((w for w in h["w"] if w[0] > q[2] and re.search(r"taxable|amount|amt|value", w[4], re.I)), None)
        if not amt:
            return None
        cx = lambda w: (w[0] + w[2]) / 2
        nq = min(nums, key=lambda n: abs(n[0] - q[0]))
        na = min(nums, key=lambda n: abs(n[0] - amt[0]))
        if nq is na or abs(nq[0] - cx(q)) > 120 or abs(na[0] - cx(amt)) > 160 or nq[1] <= 0 or na[1] <= 0:
            return None
        mid = (nq[0] + na[0]) / 2
        fake = sorted([nq, (mid, round(na[1] / nq[1], 4), "rate"), na])
        return fake.index(nq), fake.index((mid, round(na[1] / nq[1], 4), "rate")), fake.index(na), 1, fake
    return None


def _lines(rows, gst_hint=0.0):
    """Item lines from all rows of a document."""
    items, used = [], set()
    for idx, r in enumerate(rows):
        if idx in used or re.search(r"amount\s*in\s*words|bank|a/c|ifsc", r["text"], re.I):
            continue
        nums = _nums(r, pure=True)
        a = _anchor(nums) if len(nums) >= 3 else None
        nxt = rows[idx + 1] if idx + 1 < len(rows) else None
        if not a and nums and nxt and abs(nxt["cy"] - r["cy"]) < 1.6 * max(r["h"], nxt["h"]):  # one item printed a little out of line
            both = sorted(nums + _nums(nxt, pure=True))
            a = _anchor(both) if len(both) >= 3 else None
            if a:
                nums, used = both, used | {idx + 1}
                r = {"cy": r["cy"], "h": r["h"], "w": sorted(r["w"] + nxt["w"]), "text": r["text"] + " " + nxt["text"]}
        if not a:
            a = _by_heading(rows, idx, nums)
            if not a:
                continue
            nums = a[4]
        i, j, k, per = a[:4]
        qty, rate, amt = nums[i][1], nums[j][1] / per, nums[k][1]
        if TOTALISH_RE.search(r["text"]) and not CHARGE_RE.search(r["text"]):
            continue
        before = nums[:i]
        hsn = next((raw for _, v, raw in reversed(before) if re.fullmatch(r"\d{4,8}", raw)), "")
        after = [v for _, v, _ in nums[k + 1:]]
        rate_pct = None
        pct = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%", " ".join(w[4] for w in r["w"] if w[0] > nums[j][0]))
        between = [v for _, v, raw in nums[j + 1:k] if v in SLABS and v >= 3 and ("." in raw or v >= 5)]
        if pct:
            rate_pct = float(pct.group(1))
        elif between:
            rate_pct = between[0]
        elif any(_close(x, y, 0.02) and 0 < x < amt * 0.25 for x, y in zip(after, after[1:])):   # CGST = SGST amounts
            x = next(x for x, y in zip(after, after[1:]) if _close(x, y, 0.02) and 0 < x < amt * 0.25)
            rate_pct = 200 * x / amt
        elif after and after[0] in SLABS and after[0] >= 3:
            rate_pct = after[0]
        elif after and 0 < after[0] < amt * 0.45 and abs(_snap(100 * after[0] / amt) - 100 * after[0] / amt) < 0.3:
            rate_pct = 100 * after[0] / amt
        uom = next((w[4] for w in r["w"] if w[4].lower().strip(".") in UOMS), "")
        used.add(idx)
        items.append({"row": idx, "x_qty": nums[i][0], "qty": qty, "rate": round(rate, 4), "taxable": amt,
                      "hsn": hsn, "uom": uom, "gst_rate": _snap(rate_pct) if rate_pct is not None else None,
                      "desc_parts": [(r["cy"], " ".join(w[4] for w in _text_cells(r, nums[i][0])
                                                        if w[4].lower().strip(".") not in UOMS))]})
    # description lines without numbers go to the nearest item row above or below
    if items:
        first, last = items[0]["row"], items[-1]["row"]
        col = max(it["x_qty"] for it in items)
        head = next((n for n in range(first - 1, max(first - 15, -1), -1)
                     if HEAD_RE.search(rows[n]["text"]) and re.search(r"qty|quantity|rate|hsn|amount", rows[n]["text"], re.I)), None)
        top = head + 1 if head is not None else max(first - 2, 0)
        for idx in range(top, min(last + 4, len(rows))):
            r = rows[idx]
            if NOT_ITEM_RE.search(r["text"]):
                continue
            if idx in used or len(_nums(r, pure=True)) > 1:
                continue
            if TOTALISH_RE.search(r["text"]) or CHARGE_RE.search(r["text"]) and not any(
                    CHARGE_RE.search(p) for it in items for _, p in it["desc_parts"]):
                if idx > last:
                    break
                continue
            cells = _text_cells(r, col)
            if not cells or (idx < first and re.search(r"description|particular|hsn|qty|rate|amount", r["text"], re.I)):
                continue
            # a description continues under its item's first line; only a line just above an item belongs to it
            below = [it for it in items if rows[it["row"]]["cy"] > r["cy"]]
            above = [it for it in items if rows[it["row"]]["cy"] < r["cy"]]
            nxt = below[0] if below else None
            gap_up = r["cy"] - rows[idx - 1]["cy"] if idx else 1e9
            if nxt and (not above or gap_up > 1.6 * (rows[nxt["row"]]["cy"] - r["cy"])):   # starts the next item's block
                near = nxt
            else:
                near = above[-1] if above else nxt
            if near and abs(rows[near["row"]]["cy"] - r["cy"]) < 12 * r["h"]:
                near["desc_parts"].append((r["cy"], " ".join(w[4] for w in cells)))
    hint = gst_hint or _doc_gst(rows)
    out = []
    for it in items:
        desc = " ".join(p for _, p in sorted(it["desc_parts"]) if p).strip()
        desc = re.sub(r"^(?:sr\.?|s\.?\s*no\.?)?\s*\d{0,2}[.)]?\s+", "", desc, flags=re.I)
        cy = rows[it["row"]]["cy"]
        code = next((c for _, p in sorted(it["desc_parts"], key=lambda d: abs(d[0] - cy)) if (c := _code_in(p.upper()))), "")
        out.append({"item_code": code, "description": desc, "hsn": it["hsn"], "qty": it["qty"],
                    "uom": it["uom"], "rate": it["rate"], "discount": 0, "taxable": it["taxable"],
                    "gst_rate": hint if it["gst_rate"] is None else it["gst_rate"], "is_charge": bool(CHARGE_RE.search(desc)), "packing": ""})
    return out


HEAD_ALIASES = {
    "item_code": ("item code", "code", "part no", "sku"),
    "description": ("description", "particulars", "item", "product", "description of goods"),
    "hsn": ("hsn", "hsn/sac", "hsn code", "sac"),
    "qty": ("qty", "quantity"), "uom": ("uom", "unit", "per"),
    "rate": ("rate", "price", "unit price"), "discount": ("disc", "discount"),
    "taxable": ("taxable", "taxable value", "amount", "taxable amt"),
    "gst_rate": ("gst %", "gst", "gst rate", "tax %", "igst %", "rate %"),
    "packing": ("packing", "pack", "pkg", "packing size", "pack size", "no. of packages", "packages", "boxes"),
}


def _table_lines(path):
    """Item rows from a digital PDF's ruled item table (column headings name the fields)."""
    import pdfplumber
    num = lambda s: _f(re.sub(r"[^0-9.\-]", "", str(s or ""))) or 0.0
    out = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for tbl in page.extract_tables():
                if not tbl:
                    continue
                head = [re.sub(r"\s+", " ", str(h or "")).strip().lower() for h in tbl[0]]
                cols = {}
                for f, al in HEAD_ALIASES.items():
                    for i, h in enumerate(head):
                        if i not in cols.values() and (h in al or any(h.startswith(a) for a in al if len(a) > 3)):
                            cols[f] = i
                            break
                if not {"qty", "rate"} <= cols.keys():
                    continue
                for r in tbl[1:]:
                    g = lambda f: r[cols[f]] if f in cols and cols[f] < len(r) else ""
                    qty, rate = num(g("qty")), num(g("rate"))
                    if qty <= 0:
                        continue
                    desc = re.sub(r"\s+", " ", g("description") or "").strip()
                    out.append({"item_code": re.sub(r"\s+", "", g("item_code") or ""), "description": desc,
                                "hsn": re.sub(r"\s+", "", g("hsn") or ""), "qty": qty, "uom": g("uom") or "",
                                "rate": rate, "discount": num(g("discount")),
                                "taxable": num(g("taxable")) or round(qty * rate, 2), "gst_rate": num(g("gst_rate")),
                                "is_charge": bool(CHARGE_RE.search(desc)) and not g("item_code"),
                                "packing": re.sub(r"\s+", " ", g("packing") or "").strip()})
    return out


def _doc_gst(rows):
    """The document's GST rate from its tax rows, e.g. "CGST 2.5%" + "SGST 2.5%" = 5, or "IGST 18%"."""
    found = {}
    for r in rows:
        for m in re.finditer(r"\b([CSI])\.?\s?GST\b[^%\d]{0,12}(\d{1,2}(?:\.\d+)?)\s*%|"
                             r"\b([CSI])\.?\s?GST\s*@?\s*(\d{1,2}(?:\.\d+)?)", r["text"], re.I):
            kind, pct = (m.group(1) or m.group(3)).upper(), float(m.group(2) or m.group(4))
            if pct in SLABS or pct * 2 in SLABS:
                found.setdefault(kind, pct)
    if "I" in found and found["I"] in SLABS:
        return found["I"]
    side = found.get("C") or found.get("S")
    return _snap(side * 2) if side else 0.0


def _label_amount(rows, label_re, prefer_last=True, skip_pct=True):
    """Amount on the row of a label: the last number to the right of the label (not a % rate)."""
    hits = []
    pat = re.compile(label_re, re.I)
    for r in rows:
        m = pat.search(r["text"])
        if not m:
            continue
        x_label = next((w[2] for w in r["w"] if pat.search(w[4])), r["w"][0][0])
        vals = [(x, v) for x, v, raw in _nums(r) if x >= x_label - 5 and not (skip_pct and v in SLABS and "." not in raw)]
        if vals:
            hits.append(vals[-1][1])
    return (hits[-1] if prefer_last else hits[0]) if hits else None


def _field(rows, label_re, value_re):
    """A labelled value: right after the label on its row, or in the cell just below the label."""
    lab = re.compile(r"(?:" + label_re + r")\s*[.:;：\-]*\s*", re.I)
    val = re.compile(value_re, re.I)
    for n, r in enumerate(rows):
        text = re.sub(r"(?i)[1l]nvoice", "invoice", r["text"])
        for m in lab.finditer(text):
            v = val.match(text[m.end():].strip(" :：.-|"))
            if v:
                return v.group()
            pos, cell = 0, r["w"][0]                       # the word where the label starts
            for w in r["w"]:
                if pos <= m.start() < pos + len(w[4]) + 1:
                    cell = w
                pos += len(w[4]) + 1
            for below in rows[n + 1:n + 3]:
                for b in below["w"]:
                    if abs(b[0] - cell[0]) < 60 or b[0] <= cell[0] + 10 <= b[2]:
                        v = val.match(b[4].strip(" :：.-"))
                        if v:
                            return v.group()
    return ""


def _date(s):
    s = re.sub(r"[.\s]", "-", s.strip()).replace("/", "-")
    for fmt in ("%d-%m-%Y", "%d-%b-%Y", "%d-%m-%y", "%d-%b-%y", "%d-%B-%Y", "%Y-%m-%d"):
        try:
            d = datetime.strptime(s, fmt)
            return d.strftime("%Y-%m-%d") if 2000 < d.year < 2100 else ""
        except ValueError:
            pass
    return ""


DATE_RE = r"\d{1,2}[-/. ](?:\d{1,2}|[A-Za-z]{3,9})[-/. ]\d{2,4}"
REF_RE = r"(?!\d{1,2}[-/.](?:0?[1-9]|1[0-2])[-/.]\d{2,4}\b)(?=[A-Z0-9/\-]*\d)[A-Z0-9][A-Z0-9/\-]{0,30}"
INV_LABEL = r"(?:invoice|inv|bill|challan)\.?\s*(?:no|number|#)\b|serial\.?\s*no\.?\s*of\s*invoice|invoice\s*serial"
BARE_DATE = (r"(?<!so )(?<!so\. )(?<!po )(?<!p\.o\. )(?<!due )(?<!ack )(?<!note )(?<!order )(?<!removal )"
             r"(?<!supply )(?<!lr )(?<!mfg )(?<!exp )(?<!expiry )(?<!way )(?<![a-z.])dated?\b")
PO_LABEL = r"p\.?\s?o\.?\s*(?:no|number|#)|purchase\s*order\s*(?:no|number)|(?:buyer'?s?\s*)?order\s*no"
FIX = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "S": "5", "B": "8", "Z": "2"})


def _gstins(text):
    """Valid GSTINs in OCR text, fixing common letter/digit mix-ups by position."""
    found = []
    compact = re.sub(r"[\s:.\-]", "", text.upper())
    for m in re.finditer(r"(?=([0-9OIS]{2}[A-Z0-9]{5}[0-9OISBZ]{4}[A-Z0-9][A-Z0-9][Z2][A-Z0-9]))", compact):  # overlapping
        g = m.group(1)
        g = g[:2].translate(FIX) + g[2:7].replace("0", "O").replace("1", "I").replace("5", "S").replace("8", "B") \
            + g[7:11].translate(FIX) + g[11] + g[12] + "Z" + g[14]
        alt = {"0": "O", "O": "0", "1": "I", "I": "1", "5": "S", "S": "5", "8": "B", "B": "8", "2": "Z", "Z": "2"}
        for a in (g[12], alt.get(g[12])):
            for b in (g[14], alt.get(g[14])):
                cand = g[:12] + a + "Z" + b if a and b else ""
                if cand and gst.gstin_checksum_ok(cand) and cand not in found:
                    found.append(cand)
    return found


def _all_rows(pages):
    out = []
    for p in pages:
        out += ocr.rows(p)
    return out


NAME_SKIP = re.compile(r"tax|invoice|original|duplicate|triplicate|recipient|\bcopy|\birn\b|\back\b|\bsee\b|rule\b|"
                       r"jurisdiction|subject|name\s*:|e-?mail|phone|\bmob|\btel\b|gstin|address|\bindia\b|buyer|"
                       r"consignee|glint|manufacturer|estate|road|plot|floor|\bnear\b|village|\bdist|\bpin\b|nagar|"
                       r"compound|\bgala|\bshop\b|survey|building|\bmarg\b|chawl|sector|midc|maharas|gujarat|gujrat|"
                       r"thane|mumbai|surat|vasai|palghar|bhiwandi|\bitem|\bcode\b|description|\bqty|#", re.I)
NAME_SUFFIX = re.compile(r"pvt|ltd|limited|llp|enterprise|industr|packag|traders|&\s*co|corporation|company|plast|"
                         r"polymer|printers?\b|agenc|solution|international|universal|digital|products|chemicals|seal", re.I)


def _vendor_name(rows):
    """The supplier's name: the most prominent short phrase near the top that is not a heading or an address."""
    best, first = None, True
    for r in rows[:10]:
        ws, phrase = r["w"], [r["w"][0]]
        for a, b in zip(ws, ws[1:]):                      # first phrase of the row: words with small gaps
            if b[0] - a[2] > 2 * (a[3] - a[1]) or NAME_SKIP.search(b[4]):
                break
            phrase.append(b)
        text = re.split(r"\s*\(", " ".join(w[4] for w in phrase))[0].strip(" ,.:")   # "V-LINKDIGITAL (Original)"
        letters = sum(c.isalpha() for c in text)
        if letters < 5 or letters < 0.7 * len(text.replace(" ", "")) or NAME_SKIP.search(text):
            continue
        score = r["h"] * (1.5 if NAME_SUFFIX.search(text) else 1) * min(len(text), 20) / 20 * (1.25 if first else 1)
        first = False
        if not best or score > best[0]:
            best = (score, text)
    if not best:
        return ""
    return re.sub(r"(?<=[A-Za-z])(PACKAGING|INDUSTRIES|ENTERPRISES|POLYPLAST|UNIVERSAL|DIGITAL|PVT|LTD)\b", r" \1",
                  best[1], flags=re.I)


def read_invoice(path, scale=1.0):
    pages, how = ocr.pages(path, scale)
    rows = _all_rows(pages)
    text = "\n".join(r["text"] for r in rows)
    ours = config.company_gstin()
    gstins = [g for g in _gstins(text) if g != ours]
    inv_no = _field(rows, INV_LABEL, REF_RE) or _field(rows, r"\bno\b", REF_RE)
    po = _field(rows, PO_LABEL, REF_RE) or _field(rows, r"s\.?o\.?\s*no", REF_RE)
    date = _date(_field(rows, r"(?:invoice|inv|bill)\.?\s*(?:date|dt)\b|date\s*of\s*invoice", DATE_RE)
                 or _field(rows, BARE_DATE, DATE_RE))
    if not date:
        m = re.search(DATE_RE, text)
        date = _date(m.group()) if m else ""
    cgst = _label_amount(rows, r"c\.?\s?gst(?!in)|central\s*tax")
    sgst = _label_amount(rows, r"s\.?\s?gst(?!in)|state\s*tax|ut\.?gst")
    igst = _label_amount(rows, r"i\.?\s?gst(?!in)|integrated\s*tax")
    total = _label_amount(rows, r"final\s*amount|grand\s*total|total\s*invoice\s*value|invoice\s*total|net\s*amount|"
                                r"total\s*amount\s*after\s*tax|amount\s*payable|net\s*payable|bill\s*amount|invoice\s*(?:amt|amount|value)")
    taxable = _label_amount(rows, r"taxable\s*(?:value|amount|amt)|total\s*taxable|sub\s*total|total\s*value|"
                                  r"total\s*before\s*tax|total\s*amount\s*before")
    lines = (_table_lines(path) if how == "text" else []) or _lines(rows)
    if not lines and how == "ocr" and scale == 1.0:
        return read_invoice(path, 1.5)                 # small print: read again at higher resolution
    if lines and not any(l["is_charge"] for l in lines):
        last_item = max(i for i, r in enumerate(rows) if any(_nums(r, pure=True)))
        for r in rows[:last_item + 1]:
            nums = _nums(r, pure=True)
            if CHARGE_RE.search(r["text"]) and len(nums) == 1 and nums[0][1] > 0 and not re.search(r"bank|terms", r["text"], re.I):
                lines.append({"item_code": "", "description": re.sub(r"[\d.,]+", "", r["text"]).strip(), "hsn": "",
                              "qty": 1.0, "uom": "", "rate": nums[0][1], "discount": 0, "taxable": nums[0][1],
                              "gst_rate": lines[0]["gst_rate"], "is_charge": True, "packing": ""})
    goods = round(sum(l["taxable"] for l in lines if not l["is_charge"]), 2)
    charges = round(sum(l["taxable"] for l in lines if l["is_charge"]), 2)
    untaxed = 0.0
    if charges and taxable and _close(taxable, goods) and not _close(taxable, goods + charges):
        untaxed, lines, charges = charges, [l for l in lines if not l["is_charge"]], 0.0  # freight outside the GST base
    line_tax = sum(l["taxable"] for l in lines)
    if lines and (taxable is None or not _close(taxable, line_tax) and not _close(taxable, goods)):
        taxable = round(line_tax, 2)
    taxable = taxable or 0.0
    # one tax figure per side; the IGST/CGST label rows often show a rate with a blank amount
    half = lambda v: float(Decimal(str(v)).quantize(Decimal("0.01"), ROUND_HALF_UP))
    side = sum(half(l["taxable"] * l["gst_rate"] / 200) for l in lines)    # suppliers round each line's CGST/SGST
    expect = sum(half(l["taxable"] * l["gst_rate"] / 100) for l in lines)
    cgst, sgst, igst = (v if v and v < taxable else 0.0 for v in (cgst, sgst, igst))
    if cgst and sgst and not _close(cgst, sgst):
        cgst = sgst = max(cgst, sgst) if _close(2 * max(cgst, sgst), expect) else min(cgst, sgst)
    if (cgst or sgst) and igst and not _close(igst, expect):
        igst = 0.0
    if expect and cgst and not _close(cgst + sgst, expect) and not igst:
        cgst = sgst = round(side, 2)
    if cgst and not sgst:
        sgst = cgst
    if sgst and not cgst:
        cgst = sgst
    if expect and not (cgst or sgst or igst):
        state = gstins[0][:2] if gstins else ""
        if state and state != ours[:2]:
            igst = round(expect, 2)
        else:
            cgst = sgst = round(side, 2)
    other = untaxed or (_label_amount(rows, CHARGE_RE.pattern) if not charges else 0.0)
    other = other if other and other < taxable else 0.0
    if not lines and (total or 0) < 100:
        total = 0.0                                                   # nothing reliable was read
    elif not total or total < taxable:
        total = round(taxable + cgst + sgst + igst + (other or 0), 0)
    round_off = round(total - (taxable + cgst + sgst + igst + (other or 0)), 2)
    if abs(round_off) >= 1:
        round_off = 0.0
    if lines and taxable and 0 < (cgst + sgst + igst) < 0.45 * taxable and not any(l["gst_rate"] for l in lines):
        for l in lines:
            l["gst_rate"] = _snap(100 * (cgst + sgst + igst) / taxable)
    name = _vendor_name(rows)
    return {
        "vendor_name": name[:80], "vendor_gstin": gstins[0] if gstins else "",
        "buyer_gstin": ours if ours in _gstins(text) else "", "invoice_no": inv_no.strip("-/"),
        "invoice_date": date, "po_number": po.strip("-/"), "place_of_supply": "",
        "taxable_value": taxable, "cgst": cgst, "sgst": sgst, "igst": igst,
        "other_charges": other or 0.0, "round_off": round_off, "total": total, "lines": lines,
        "confidence_notes": ("Read offline from the scan by OCR (no AI)" if how == "ocr" else "Read offline from the PDF text (no AI)")
                            + (f": {len(lines)} item line(s) found. Check the fields against the invoice before approving." if lines else
                               ": the item lines could not be read (the bill may be handwritten or very faint). "
                               "Type the lines and totals in from the bill before approving."),
    }


def read_po(path):
    pages, _ = ocr.pages(path)
    rows = _all_rows(pages)
    text = "\n".join(r["text"] for r in rows)
    ours = config.company_gstin()
    gstins = [g for g in _gstins(text) if g != ours]
    po_no = _field(rows, PO_LABEL, REF_RE)
    date = _date(_field(rows, r"p\.?\s?o\.?\s*date|order\s*date|dated|\bdate", DATE_RE))
    lines = [{"item_code": l["item_code"], "description": l["description"], "hsn": l["hsn"], "qty": l["qty"],
              "uom": l["uom"], "rate": l["rate"], "gst_rate": l["gst_rate"]} for l in _lines(rows) if not l["is_charge"]]
    return {"po_number": po_no.strip("-/"), "po_date": date, "vendor_gstin": gstins[0] if gstins else "",
            "vendor_name": "", "terms": "", "lines": lines}


def _qty(txt):
    """A quantity cell. "0009" is 6000 read upside down (one box flipped by the scanner's OCR)."""
    t = _cell(txt).replace(",", "")
    if re.fullmatch(r"0\d{2,}", t):
        t = t[::-1].translate(str.maketrans("69", "96"))
    return _f(t) if re.fullmatch(r"\d+(?:\.\d+)?", t) else None


GRN_NO_RE = re.compile(r"(?:GRN|MRN|GRR)[/\-][A-Z0-9/\-]+", re.I)
PO_NO_RE = re.compile(r"(?:PO|P\.O\.)[/\-][A-Z0-9/\-]+|PM/\d{2}-\d{2}/\d+", re.I)


def _grn_across(rows):
    """Glint's GRN layout: one column per item, rows labelled GRN NO / ITEM CODE / PO Number / Qty Received / Rejected."""
    anchor = max(rows, key=lambda r: sum(bool(GRN_NO_RE.fullmatch(w[4])) for w in r["w"]))
    cols = [w for w in anchor["w"] if GRN_NO_RE.fullmatch(w[4])]
    lab = next((w for w in anchor["w"] if re.search(r"grn\s*no", w[4], re.I)), None)
    if not cols or not lab:
        return []
    right = lab[0] > max(w[0] for w in cols)                      # page scanned the other way round: labels on the right
    edge = max(w[2] for w in cols) + 20 if right else min(w[0] for w in cols) - 30
    is_label = (lambda w: w[0] > edge) if right else (lambda w: w[2] < edge)

    def labelled(pat, need_values=True):
        for n, r in enumerate(rows):
            near_rows = [x for x in rows[max(n - 2, 0):n + 3] if abs(x["cy"] - r["cy"]) < 70]
            label = " ".join(w[4] for x in near_rows for w in x["w"] if is_label(w))
            if re.search(pat, label, re.I) and (not need_values or any(not is_label(w) for w in r["w"])):
                if not need_values or any(_qty(w[4]) is not None for w in r["w"] if not is_label(w)) or "code" in pat \
                        or "desc" in pat or "p\\.?o" in pat:
                    return r
        return None

    def at(r, col, join=False):
        if not r:
            return None
        c = (col[0] + col[2]) / 2
        cells = [w for w in r["w"] if not is_label(w) and abs((w[0] + w[2]) / 2 - c) < 90]
        if join and cells:
            # a code wrapped onto the next line of its box ("SHRINK-285X440MM-WL-" / "0401")
            for x in rows:
                if x is not r and abs(x["cy"] - r["cy"]) < 1.6 * max(x["h"], r["h"]) and not any(is_label(w) for w in x["w"]):
                    cells += [w for w in x["w"] if abs((w[0] + w[2]) / 2 - c) < 90]
            return "".join(w[4] for w in sorted(cells, key=lambda w: ((w[1] + w[3]) / 2 > r["cy"] + r["h"] / 2, w[0])))
        return min(cells, key=lambda w: abs((w[0] + w[2]) / 2 - c))[4] if cells else None

    po_r, rec_r = labelled(r"p\.?o\.?\s*(?:number|no)"), labelled(r"received|recd|qty\s*rec")
    rej_r, code_r = labelled(r"reject|short"), labelled(r"item\s*code")
    desc_r = labelled(r"description")
    out = []
    for col in cols:
        rec = _qty(at(rec_r, col) or "")
        if rec is None:
            continue
        rej = _qty(at(rej_r, col) or "") or 0
        out.append({"grn_number": col[4], "po_number": at(po_r, col) or "", "item_code": at(code_r, col, True) or "",
                    "description": at(desc_r, col, True) or "", "received_qty": rec, "rejected_qty": rej,
                    "accepted_qty": rec - rej, "uom": ""})
    return out


def _grn_column(rows):
    """GRN printed with items in rows: each value sits directly above or below its label."""
    words = [w for r in rows for w in r["w"]]
    lab = next((w for w in words if re.fullmatch(r"grn\s*no\.?", w[4], re.I)), None)
    if not lab:
        return []
    over = lambda a, b: min(a[2], b[2]) - max(a[0], b[0]) > -40
    vals = [w for w in words if GRN_NO_RE.fullmatch(w[4]) and over(w, lab)]

    def label(pat):
        return next((w for w in words if re.search(pat, w[4], re.I) and len(w[4]) < 30), None)

    def value(lb, y, ok):
        if not lb:
            return None
        cands = [w for w in words if over(w, lb) and w is not lb and abs((w[1] + w[3]) / 2 - y) < 90 and ok(w[4])]
        return min(cands, key=lambda w: abs((w[1] + w[3]) / 2 - y))[4] if cands else None

    def joined(lb, y):
        """All pieces of a value wrapped over lines in its box, in reading order (page may be upside down)."""
        if not lb:
            return ""
        cy = lambda w: (w[1] + w[3]) / 2
        parts = [w for w in words if over(w, lb) and w is not lb and abs(cy(w) - y) < 40]
        return "".join(w[4] for w in sorted(parts, key=cy, reverse=cy(lb) > y))

    rec_l, rej_l = label(r"received|recd"), label(r"reject|short")
    po_l, code_l = label(r"p\.?o\.?\s*number|p\.?o\.?\s*no"), label(r"item\s*code")
    out = []
    for v in vals:
        y = (v[1] + v[3]) / 2
        rec = _qty(value(rec_l, y, lambda t: _qty(t) is not None) or "")
        if rec is None:
            continue
        rej = _qty(value(rej_l, y, lambda t: _qty(t) is not None) or "") or 0
        out.append({"grn_number": v[4], "po_number": value(po_l, y, lambda t: bool(PO_NO_RE.search(t))) or "",
                    "item_code": joined(code_l, y), "description": "",
                    "received_qty": rec, "rejected_qty": rej, "accepted_qty": rec - rej, "uom": ""})
    return out


def _grn_down(rows):
    """Ordinary GRN layout: one row per item under Received / Accepted / Rejected headings."""
    cols, head_cy = {}, None
    for r in rows:
        found = {}
        for w in r["w"]:
            t = w[4].lower()
            for key, pat in (("received", r"rec(?:ei|ie)v|recd|inward|challan\s*qty|grn\s*qty"),
                             ("accepted", r"accept|approved|ok\s*qty|passed"), ("rejected", r"reject|short|damage")):
                if key not in found and re.search(pat, t):
                    found[key] = (w[0] + w[2]) / 2
        if len(found) >= 2 or "received" in found and re.search(r"qty|quantity", r["text"], re.I):
            cols, head_cy = found, r["cy"]
            break
    lines = []
    for r in rows if cols else []:
        if r["cy"] <= head_cy or TOTALISH_RE.search(r["text"]):
            continue
        nums = [(x, v) for x, v, raw in _nums(r, pure=True) if not re.fullmatch(r"\d{6,8}", raw)]
        if not nums:
            continue
        got = {}
        for key, cx in cols.items():
            x, v = min(nums, key=lambda n: abs(n[0] - cx))
            if abs(x - cx) < 150:
                got[key] = v
        if got.get("received") is None and got.get("accepted") is None:
            continue
        desc = " ".join(w[4] for w in r["w"] if not re.fullmatch(r"[\d.,/\-]+", w[4])
                        and w[4].lower().strip(".") not in UOMS and w[0] < min(cols.values()) - 40)
        rec = got.get("received", got.get("accepted"))
        g = GRN_NO_RE.search(r["text"])
        po = PO_NO_RE.search(r["text"])
        lines.append({"grn_number": g.group() if g else "", "po_number": po.group() if po else "",
                      "item_code": _code_in(desc.upper()), "description": desc, "received_qty": rec,
                      "accepted_qty": got.get("accepted", rec - (got.get("rejected") or 0)),
                      "rejected_qty": got.get("rejected", 0) or 0, "uom": ""})
    return lines


def read_grn(path):
    pages, _ = ocr.pages(path)
    rows = _all_rows(pages)
    grn_no = _field(rows, r"g\.?\s?r\.?\s?n\.?\s*(?:no|number|#)|goods\s*receipt\s*(?:note)?\s*(?:no|number)|mrn\s*no|inward\s*no",
                    REF_RE)
    po_no = _field(rows, PO_LABEL, REF_RE)
    date = _date(_field(rows, r"g\.?r\.?n\.?\s*date|receipt\s*date|\bdate", DATE_RE))
    lines = _grn_across(rows) or _grn_column(rows) or _grn_down(rows)
    return {"grn_number": grn_no.strip("-/"), "grn_date": date, "po_number": po_no.strip("-/"), "lines": lines}
