"""Web app. Every PC on the network opens http://<server-pc-name>:8080 in a browser."""
from contextlib import asynccontextmanager
import secrets
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import (auth, config, db, erp_import, extraction, gst, local_ai, money, reports, tally, tally_setup, worker,
               workflow)

APP_VERSION = "1.6.5"

HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(_app):
    db.init()
    auth.ensure_admin()
    worker.start()
    yield


app = FastAPI(title="Glint InvoiceDesk", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
secret = config.get("server", "secret_key")


@app.middleware("http")
async def guard(request: Request, call_next):
    # Block form posts that come from another website (cross-site request forgery).
    if request.method == "POST":
        src = request.headers.get("origin") or request.headers.get("referer")
        if src:
            host = urlparse(src).netloc
            if host and host != request.headers.get("host"):
                return PlainTextResponse("Blocked: request came from another website.", status_code=403)
    # Users with a temporary password must set their own before doing anything else.
    uid = request.session.get("uid") if "session" in request.scope else None
    if uid and not request.url.path.startswith(("/account", "/logout", "/static", "/login")):
        u = db.row("SELECT must_change FROM users WHERE id=?", (uid,))
        if u and u["must_change"]:
            return go("/account", "Please set your own password before continuing", err=True)
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    if resp.headers.get("content-type", "").startswith("text/html"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


app.add_middleware(SessionMiddleware, secret_key=secret if secret and secret != "CHANGE-ME" else secrets.token_hex(32),
                   max_age=60 * 60 * 12)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
T = Jinja2Templates(directory=HERE / "templates")
T.env.filters["inr"] = money.inr
T.env.filters["words"] = money.words
T.env.filters["qty"] = money.plain      # plain numbers for form inputs
T.env.filters["qtyd"] = money.qty       # grouped quantities for display
T.env.filters["fromjson"] = lambda s: db.jload(s)

STATUS_LABEL = workflow.STATUS_LABEL
T.env.globals["STATUS_LABEL"] = STATUS_LABEL
T.env.globals["company_name"] = config.get("company", "name")
T.env.globals["env_label"] = config.get("server", "environment")
T.env.globals["app_version"] = APP_VERSION
# Drop the company's official logo at app/static/logo.png and it replaces the text wordmark everywhere.
T.env.globals["STATES"] = gst.STATES
T.env.globals["has_logo"] = (HERE / "static" / "logo.png").is_file()


def user(request):
    uid = request.session.get("uid")
    return db.row("SELECT * FROM users WHERE id=? AND active=1", (uid,)) if uid else None


def go(url, msg=None, err=False):
    if msg:
        url += ("&" if "?" in url else "?") + ("err=" if err else "msg=") + quote(str(msg)[:500])
    return RedirectResponse(url, status_code=303)


def page(request, name, **ctx):
    ctx.update(request=request, user=user(request), msg=request.query_params.get("msg"),
               err=request.query_params.get("err"), auth=auth, worker=worker.state)
    return T.TemplateResponse(request, name, ctx)


class NeedLogin(Exception):
    pass


class NeedRole(Exception):
    pass


@app.exception_handler(NeedLogin)
def _nl(request, exc):
    return go("/login")


@app.exception_handler(NeedRole)
def _nr(request, exc):
    return go("/", "You do not have permission for that action", err=True)


def require(request, role="accounts"):
    u = user(request)
    if not u:
        raise NeedLogin()
    if not auth.can(u, role):
        raise NeedRole()
    return u


# ---------------- login ----------------

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return page(request, "login.html")


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    u, error = auth.authenticate(username, password)
    if not u:
        return go("/login", error, err=True)
    request.session.clear()
    request.session["uid"] = u["id"]
    db.audit(u["username"], None, "Logged in")
    return go("/")


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return go("/login")


@app.get("/account", response_class=HTMLResponse)
def account(request: Request):
    require(request)
    return page(request, "account.html")


@app.post("/account")
def change_pw(request: Request, current: str = Form(...), new: str = Form(...)):
    u = require(request)
    if not auth.check_pw(current, u["pw_hash"]):
        return go("/account", "Current password is wrong", err=True)
    if len(new) < auth.MIN_PASSWORD or new == current or new.lower() in ("password", "admin123", u["username"]):
        return go("/account", f"Choose a new password of at least {auth.MIN_PASSWORD} characters that is not easy to guess", err=True)
    db.execute("UPDATE users SET pw_hash=?, must_change=0 WHERE id=?", (auth.hash_pw(new), u["id"]))
    db.audit(u["username"], None, "Changed password")
    return go("/", "Password changed")


# ---------------- dashboard & lists ----------------

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    require(request)
    counts = {r["status"]: r["n"] for r in db.rows("SELECT status, COUNT(*) n FROM invoices GROUP BY status")}
    amounts = {r["status"]: r["a"] for r in db.rows("SELECT status, SUM(total) a FROM invoices GROUP BY status")}
    dn = db.row("SELECT COUNT(*) n, COALESCE(SUM(total),0) a FROM debit_notes WHERE status<>'CANCELLED'")
    attention = db.rows("""SELECT * FROM invoices WHERE status IN ('NEEDS_REVIEW','ON_HOLD','DUPLICATE','PENDING_APPROVAL','POST_FAILED')
                           ORDER BY CASE status WHEN 'POST_FAILED' THEN 0 WHEN 'PENDING_APPROVAL' THEN 1 WHEN 'NEEDS_REVIEW' THEN 2
                           ELSE 3 END, id LIMIT 50""")
    dn_failed = db.rows("SELECT d.*, i.vendor_name FROM debit_notes d JOIN invoices i ON i.id=d.invoice_id WHERE d.status='POST_FAILED'")
    activity = db.rows("SELECT * FROM audit_log ORDER BY id DESC LIMIT 15")
    return page(request, "dashboard.html", counts=counts, amounts=amounts, dn=dn, attention=attention,
                activity=activity, dn_failed=dn_failed)


@app.get("/invoices", response_class=HTMLResponse)
def invoices(request: Request, status: str = "", q: str = ""):
    require(request)
    sql, p = "SELECT * FROM invoices WHERE 1=1", []
    if status:
        sql += " AND status=?"
        p.append(status)
    if q:
        sql += " AND (vendor_name LIKE ? OR invoice_no LIKE ? OR po_number LIKE ? OR vendor_gstin LIKE ? OR tally_voucher_no LIKE ?)"
        p += [f"%{q}%"] * 5
    sql += " ORDER BY id DESC LIMIT 500"
    return page(request, "invoices.html", invoices=db.rows(sql, p), status=status, q=q)


@app.post("/upload")
async def upload(request: Request, files: list[UploadFile] = File(...)):
    u = require(request)
    new, dup, bad = 0, 0, []
    for f in files:
        if Path(f.filename).suffix.lower() not in extraction.MEDIA:
            bad.append(f.filename)
            continue
        try:
            iid, is_new = workflow.store_file(f.filename, await f.read(), "upload", u["username"])
        except ValueError as e:
            bad.append(str(e))
            continue
        new += is_new
        dup += not is_new
    worker.wake.set()
    m = f"{new} invoice(s) uploaded - they are being read now (refresh in a moment)."
    if dup:
        m += f" {dup} file(s) were already uploaded before."
    if bad:
        m += f" Skipped: {', '.join(bad)} (only PDF/JPG/PNG up to 25 MB)"
    return go("/", m)


# ---------------- invoice detail & actions ----------------

@app.get("/invoice/{iid}", response_class=HTMLResponse)
def invoice(request: Request, iid: int):
    require(request)
    inv, lines = workflow.get(iid)
    if not inv:
        return go("/invoices", "Invoice not found", err=True)
    dns = db.rows("SELECT * FROM debit_notes WHERE invoice_id=? ORDER BY id", (iid,))
    log = db.rows("SELECT * FROM audit_log WHERE invoice_id=? ORDER BY id", (iid,))
    return page(request, "invoice.html", inv=inv, lines=lines, dns=dns, log=log, local_ai_ok=local_ai.status()[0],
                checks=db.jload(inv["gst_checks"]), recon=db.jload(inv["recon"]), issues=db.jload(inv["issues"]),
                editable=inv["status"] in ("NEEDS_REVIEW", "ON_HOLD", "DUPLICATE", "PENDING_APPROVAL"))


@app.get("/invoice/{iid}/file")
def invoice_file(request: Request, iid: int):
    require(request)
    inv = db.row("SELECT file_path, file_name FROM invoices WHERE id=?", (iid,))
    if not inv or not Path(inv["file_path"] or "").is_file():
        return PlainTextResponse("File not found", status_code=404)
    return FileResponse(inv["file_path"], filename=inv["file_name"], content_disposition_type="inline")


@app.post("/invoice/{iid}/save")
async def invoice_save(request: Request, iid: int):
    u = require(request)
    form = await request.form()
    inv, _ = workflow.get(iid)
    if not inv:
        return go("/invoices", "Invoice not found", err=True)
    if inv["status"] in ("APPROVED", "POSTED", "POST_FAILED", "REJECTED", "RECEIVED"):
        return go(f"/invoice/{iid}", "This invoice can no longer be edited", err=True)
    try:
        data, lines = _parse_invoice_form(form)
    except ValueError as e:
        return go(f"/invoice/{iid}", f"Not saved: {e}", err=True)
    workflow.save_fields(iid, data, lines, u["username"], "Corrected invoice details")
    st = workflow.evaluate(iid, u["username"])
    return go(f"/invoice/{iid}", f"Saved and re-checked: {STATUS_LABEL.get(st, st)}")


def _num(raw, label):
    s = str(raw or "").replace(",", "").replace("₹", "").strip()
    if s == "":
        return 0.0
    try:
        v = float(s)
    except ValueError:
        raise ValueError(f"'{raw}' in {label} is not a number")
    if v != v or abs(v) > 1e12:
        raise ValueError(f"{label} value {raw} is out of range")
    return v


def _parse_invoice_form(form):
    fnum = lambda k: _num(form.get(k), k.replace("_", " "))
    data = {k: (form.get(k) or "").strip()[:200] for k in
            ("vendor_name", "vendor_gstin", "buyer_gstin", "invoice_no", "invoice_date", "po_number", "place_of_supply")}
    data["vendor_gstin"] = data["vendor_gstin"].upper()
    for k in ("taxable_value", "cgst", "sgst", "igst", "other_charges", "round_off", "total"):
        data[k] = fnum(k)
    lines = []
    cols = {k: form.getlist(k) for k in ("l_item_code", "l_description", "l_hsn", "l_qty", "l_uom", "l_rate",
                                          "l_discount", "l_taxable", "l_gst_rate", "l_is_charge", "l_packing")}
    for i, desc in enumerate(cols["l_description"]):
        g = lambda k: cols[k][i] if i < len(cols[k]) else ""
        if not (desc.strip() or g("l_qty").strip()):
            continue
        num = lambda k: _num(g(k), f"line {i + 1} {k[2:].replace('_', ' ')}")
        qty, rate, disc = num("l_qty"), num("l_rate"), num("l_discount")
        if qty < 0 or rate < 0:
            raise ValueError(f"line {i + 1}: quantity and rate cannot be negative (use a debit note instead)")
        lines.append({"item_code": g("l_item_code").strip(), "description": desc.strip()[:300], "hsn": g("l_hsn").strip(),
                      "qty": qty, "uom": g("l_uom").strip() or "Nos", "rate": rate, "discount": disc,
                      "taxable": num("l_taxable") or round(qty * rate - disc, 2), "gst_rate": num("l_gst_rate"),
                      "is_charge": g("l_is_charge") == "1", "packing": g("l_packing").strip()[:120]})
    return data, lines


@app.post("/invoice/{iid}/recheck")
def invoice_recheck(request: Request, iid: int):
    u = require(request)
    st = workflow.evaluate(iid, u["username"])
    return go(f"/invoice/{iid}", f"Re-checked: {STATUS_LABEL.get(st, st)}")


@app.exception_handler(405)
async def wrong_method(request: Request, exc):
    """A button's address opened as a page (a new tab, a bookmark): go to the page the button is on."""
    if request.method == "GET":
        parts = request.url.path.rstrip("/").split("/")
        back = "/".join(parts[:3]) if len(parts) > 3 and parts[1] in ("invoice", "po") else \
            ("/" + parts[1] if len(parts) > 1 and parts[1] in ("settings", "mapping", "erp", "account") else "/")
        return RedirectResponse(back, status_code=303)
    return JSONResponse({"detail": "Method Not Allowed"}, status_code=405)


@app.post("/invoice/{iid}/reextract")
def invoice_reextract(request: Request, iid: int, local: str = Form("")):
    u = require(request)
    if local:
        ok, why = local_ai.status()
        if not ok:
            return go(f"/invoice/{iid}", f"The local AI can't read it: {why}", err=True)
    # the background worker reads it (minutes for the local AI), so the page never waits
    with db.tx() as c:
        n = c.execute("UPDATE invoices SET status='RECEIVED' WHERE id=? AND status NOT IN ('APPROVED','POSTED')",
                      (iid,)).rowcount
    if not n:
        return go(f"/invoice/{iid}", "Approved and posted invoices are not read again", err=True)
    if local:
        workflow.LOCAL_AI_ASKED.add(iid)
        db.audit(u["username"], iid, "Asked the local AI to read it again", "")
    worker.wake.set()
    return go(f"/invoice/{iid}", ("The local AI is reading this bill. It takes a minute or two; " if local else
                                  "Reading the bill again. ") + "Open the page again shortly to see the new reading."
              + " The better of the old and new readings is kept.")


@app.post("/invoice/{iid}/approve")
def invoice_approve(request: Request, iid: int):
    u = require(request, "approver")
    try:
        workflow.approve(iid, u["username"])
    except ValueError as e:
        return go(f"/invoice/{iid}", e, err=True)
    inv, _ = workflow.get(iid)
    if inv["status"] == "POST_FAILED":
        return go(f"/invoice/{iid}", "Approved, but posting to Tally failed - see the Tally section", err=True)
    return go(f"/invoice/{iid}", f"Approved - {STATUS_LABEL[inv['status']]}")


@app.post("/invoice/{iid}/reject")
def invoice_reject(request: Request, iid: int, reason: str = Form(...)):
    u = require(request, "approver")
    try:
        workflow.reject(iid, u["username"], reason)
    except ValueError as e:
        return go(f"/invoice/{iid}", e, err=True)
    return go(f"/invoice/{iid}", "Invoice rejected")


@app.post("/invoice/{iid}/override")
def invoice_override(request: Request, iid: int, note: str = Form(...)):
    u = require(request, "approver")
    st = workflow.override(iid, u["username"], note)
    return go(f"/invoice/{iid}", f"Hold overridden: {STATUS_LABEL.get(st, st)}")


@app.post("/invoice/{iid}/post")
def invoice_post(request: Request, iid: int):
    u = require(request, "approver")
    try:
        ok = workflow.post(iid, u["username"])
    except ValueError as e:
        return go(f"/invoice/{iid}", e, err=True)
    return go(f"/invoice/{iid}", "Posted to Tally" if ok else "Posting failed - see the Tally section", err=not ok)


@app.get("/invoice/{iid}/debit-note/{dn_id}", response_class=HTMLResponse)
def debit_note_print(request: Request, iid: int, dn_id: int):
    require(request)
    inv, _ = workflow.get(iid)
    dn = db.row("SELECT * FROM debit_notes WHERE id=? AND invoice_id=?", (dn_id, iid))
    if not inv or not dn:
        return go("/invoices", "Debit note not found", err=True)
    fmt = lambda s: f"{s[8:10]}-{s[5:7]}-{s[:4]}" if s and len(s) >= 10 else (s or "")
    company = {k: config.get("company", k) for k in ("name", "address", "phone", "email")}
    company["gstin"] = config.company_gstin()
    return T.TemplateResponse(request, "debit_note_print.html", {
        "request": request, "has_logo": T.env.globals["has_logo"], "inv": inv, "dn": dn, "lines": db.jload(dn["lines"]), "company": company,
        "dn_date": fmt((dn["approved_at"] or dn["created_at"] or "")[:10]), "inv_date": fmt(inv["invoice_date"]),
        "vendor_state": gst.STATES.get((inv["vendor_gstin"] or "")[:2], "")})


@app.get("/invoice/{iid}/tally-xml")
def invoice_xml(request: Request, iid: int, dn: int = 0):
    """Preview the exact XML that will be sent to Tally (useful when setting up ledgers)."""
    require(request)
    inv, lines = workflow.get(iid)
    try:
        if dn:
            d = db.row("SELECT * FROM debit_notes WHERE id=? AND invoice_id=?", (dn, iid))
            xml, used, _ = tally.build_debit_note(inv, d)
        else:
            xml, used, _ = tally.build_purchase(inv, lines)
    except Exception as e:
        xml = f"Cannot build voucher yet: {e}"
    from html import escape
    back = f'<p style="font:14px sans-serif"><a href="/invoice/{iid}">&larr; Back to invoice</a></p>'
    return HTMLResponse(f"<!doctype html><title>Tally XML</title>{back}<pre>{escape(xml.replace('><', '>' + chr(10) + '<'))}</pre>")


# ---------------- ERP data ----------------

@app.get("/erp", response_class=HTMLResponse)
def erp(request: Request, q: str = ""):
    require(request)
    pos = db.rows("""SELECT p.po_number, MAX(p.po_date) po_date, MAX(p.vendor_name) vendor_name, MAX(p.vendor_gstin) vendor_gstin,
                     COUNT(*) lines, SUM(p.qty*p.rate) value, MAX(p.imported_at) imported_at,
                     (SELECT COUNT(DISTINCT grn_number) FROM grn_lines g WHERE g.po_key=p.po_key) grns
                     FROM po_lines p WHERE p.po_number LIKE ? OR p.vendor_name LIKE ?
                     GROUP BY p.po_number ORDER BY imported_at DESC, p.po_number LIMIT 300""", (f"%{q}%", f"%{q}%"))
    return page(request, "erp.html", pos=pos, q=q, folder=config.path("erp_import_dir", "data/erp_import"))


@app.get("/po/{po_number:path}", response_class=HTMLResponse)
def po_detail(request: Request, po_number: str):
    require(request)
    lines = db.rows("SELECT * FROM po_lines WHERE po_number=? ORDER BY line_no", (po_number,))
    from .matching import po_key
    grns = db.rows("SELECT * FROM grn_lines WHERE po_key=? ORDER BY grn_date, grn_number", (po_key(po_number),))
    invs = db.rows("SELECT * FROM invoices WHERE po_number=? ORDER BY id", (po_number,))
    return page(request, "po.html", po=po_number, lines=lines, grns=grns, invs=invs)


@app.post("/erp/upload")
async def erp_upload(request: Request, files: list[UploadFile] = File(...), kind: str = Form("auto")):
    u = require(request)
    msgs, errs = [], []
    for f in files:
        try:
            content = await f.read()
            if len(content) > 50 * 1024 * 1024:
                raise ValueError("file is larger than 50 MB")
            if kind == "auto" and Path(f.filename).suffix.lower() in extraction.MEDIA and \
                    erp_import.kind_of(f.filename, content) == "invoice":
                workflow.store_file(f.filename, content, "upload", u["username"])   # a bill: to Invoices
                worker.wake.set()
                msgs.append(f"{f.filename}: a bill, sent to Invoices")
                continue
            k, n = erp_import.import_file(f.filename, content, None if kind == "auto" else kind, u["username"])
            msgs.append(f"{f.filename}: {n} {k.upper()} lines")
        except Exception as e:
            errs.append(f"{f.filename}: {e}")
    if msgs:
        res = workflow.reevaluate_open()
        moved = sum(1 for _, s in res if s == "PENDING_APPROVAL")
        msgs.append(f"Re-checked {len(res)} waiting invoice(s); {moved} now ready for approval")
    return go("/erp", " | ".join(msgs + errs), err=bool(errs))


# ---------------- mapping ----------------

@app.get("/mapping", response_class=HTMLResponse)
def mapping(request: Request):
    u = require(request)
    tally_err, ledgers, items, ready, ledger_rows = None, {}, {}, None, []
    try:
        ledgers, items = tally.masters(refresh=True)      # one read of Tally per visit; the checks below reuse it
        auto = tally_setup.auto_map(u["username"])
        ready = tally_setup.readiness()
        ledger_rows, _ = tally_setup.detect_ledgers()
        for r in ledger_rows:
            if r["key"] in auto:
                r["how"] = "set automatically: " + r["how"]
    except Exception as e:
        tally_err = str(e)
    return page(request, "mapping.html", vendors=db.rows("SELECT * FROM vendor_map ORDER BY vendor_name"),
                items=db.rows("SELECT * FROM item_map ORDER BY item_key"), tally_err=tally_err, ready=ready,
                ledger_rows=ledger_rows, ledger_names=sorted(ledgers),
                tally_company=tally.company(), tally_url=tally.url())


@app.post("/mapping/ledgers")
async def save_ledger_mapping(request: Request):
    u = require(request, "admin")
    form = await request.form()
    rows = tally_setup.detect_ledgers()[0]
    allowed = {r["key"] for r in rows}
    vtype_keys = {r["key"] for r in rows if r.get("vtype")}
    ledgers, _ = tally.masters()
    try:
        vtypes = tally.voucher_types()
    except tally.TallyError:
        vtypes = {}
    vals, bad = {}, []
    for k, v in form.items():
        v = v.strip()
        if k not in allowed or not v:
            continue
        if v in (vtypes if k in vtype_keys else ledgers):
            vals[k] = v
        else:
            bad.append(v)
    if bad:
        return go("/mapping", f"Not in Tally, not saved: {', '.join(bad)}", err=True)
    config.save_values("tally", dict(vals, mapping_saved_by_hand="yes"))
    db.audit(u["username"], None, "Tally ledger mapping saved", f"{len(vals)} ledgers")
    return go("/mapping", f"Ledger mapping saved ({len(vals)} entries). Invoices will post with these ledgers.")


@app.post("/mapping/create-vendors")
async def create_vendors(request: Request):
    u = require(request, "approver")
    form = await request.form()
    chosen = [{"gstin": g, "name": form.get(f"name_{g}", "")} for g in form.getlist("gstin")]
    if not chosen:
        return go("/mapping", "Tick at least one supplier to create", err=True)
    try:
        done, errs = tally_setup.create_vendor_ledgers(chosen, u["username"])
    except tally.TallyError as e:
        return go("/mapping", e, err=True)
    msg = f"Created in Tally: {', '.join(done)}." if done else "Nothing was created."
    if errs:
        msg += " Problems: " + "; ".join(errs)
    if done:
        workflow.reevaluate_open()
    return go("/mapping", msg, err=bool(errs))


@app.post("/mapping/vendor")
def map_vendor(request: Request, vendor_gstin: str = Form(...), vendor_name: str = Form(""), tally_ledger: str = Form(...)):
    u = require(request, "approver")
    db.execute("INSERT OR REPLACE INTO vendor_map VALUES (?,?,?)", (vendor_gstin.strip().upper(), vendor_name.strip(), tally_ledger.strip()))
    db.audit(u["username"], None, "Vendor mapping", f"{vendor_gstin} -> {tally_ledger}")
    return go("/mapping", "Vendor mapping saved")


@app.post("/mapping/item")
def map_item(request: Request, item_key: str = Form(...), tally_stock_item: str = Form(...), tally_uom: str = Form("")):
    u = require(request, "approver")
    name = tally_stock_item.strip()
    try:
        _, items = tally.masters()
    except tally.TallyError:
        items = {}
    if items and name not in items:   # tens of thousands of items: check the name here instead of listing them all
        from rapidfuzz import fuzz, process
        close = [m[0] for m in process.extract(name, list(items), scorer=fuzz.WRatio, limit=5)]
        return go("/mapping", f"'{name}' is not a stock item in Tally. Closest: {'; '.join(close)}", err=True)
    db.execute("INSERT OR REPLACE INTO item_map VALUES (?,?,?)", (item_key.strip().upper(), name, tally_uom.strip()))
    db.audit(u["username"], None, "Item mapping", f"{item_key} -> {tally_stock_item}")
    return go("/mapping", "Item mapping saved")


@app.post("/mapping/delete")
def map_delete(request: Request, kind: str = Form(...), key: str = Form(...)):
    require(request, "approver")
    if kind == "vendor":
        db.execute("DELETE FROM vendor_map WHERE vendor_gstin=?", (key,))
    else:
        db.execute("DELETE FROM item_map WHERE item_key=?", (key,))
    return go("/mapping", "Removed")


# ---------------- reports ----------------

@app.get("/reports", response_class=HTMLResponse)
def reports_page(request: Request):
    require(request)
    by_vendor = db.rows("""SELECT vendor_name, COUNT(*) n, SUM(total) amt,
                           SUM(CASE WHEN status='POSTED' THEN 1 ELSE 0 END) posted,
                           SUM(CASE WHEN status IN ('ON_HOLD','NEEDS_REVIEW','DUPLICATE') THEN 1 ELSE 0 END) held
                           FROM invoices WHERE vendor_name IS NOT NULL GROUP BY vendor_name ORDER BY amt DESC LIMIT 100""")
    dns = db.rows("""SELECT d.*, i.vendor_name, i.invoice_no FROM debit_notes d JOIN invoices i ON i.id=d.invoice_id
                     WHERE d.status<>'CANCELLED' ORDER BY d.id DESC LIMIT 200""")
    return page(request, "reports.html", by_vendor=by_vendor, dns=dns)


@app.get("/reports/export.xlsx")
def export(request: Request, status: str = ""):
    require(request)
    name = f"invoice_report_{status or 'all'}_{db.now()[:10]}.xlsx"
    return Response(reports.workbook(status or None),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------- settings & users ----------------

@app.get("/settings", response_class=HTMLResponse)
def settings(request: Request):
    require(request, "admin")
    return page(request, "settings.html", tally_cfg={k: config.get("tally", k) for k in ("host", "port", "company", "voucher_mode", "auto_post")},
                tally_companies=request.session.get("tally_companies", []), ai_on=config.get_bool("ai", "enabled", True),
                ai_key_set=bool(config.get("ai", "api_key")), cfg={s: config.section(s) for s in
                                                ("company", "paths", "ai", "tally", "matching", "workflow", "gst")},
                config_path=config.CONFIG_PATH, users=db.rows("SELECT * FROM users ORDER BY username"),
                local_ai_status=local_ai.status(), local_ai_on=local_ai.enabled(),
                local_ai_context=local_ai.context_file())


@app.post("/settings/test-tally")
def test_tally(request: Request):
    require(request, "admin")
    ok, txt = tally.ping()
    if not ok:
        return go("/settings", f"{txt}. Check that TallyPrime is open on that PC and its connectivity port is enabled "
                               f"(see the steps below).", err=True)
    try:
        open_cos = tally.companies()
    except Exception as e:
        return go("/settings", f"Tally answered but could not list companies: {e}", err=True)
    request.session["tally_companies"] = open_cos
    if tally.company() not in open_cos:
        return go("/settings", f"Connected to TallyPrime. Companies open there: {', '.join(open_cos) or 'none'}. "
                               f"The company set here ('{tally.company()}') is not open; choose one below and save.", err=True)
    try:
        ledgers, items = tally.masters(refresh=True)
    except Exception as e:
        return go("/settings", f"Connected, but reading company '{tally.company()}' failed: {e}", err=True)
    return go("/settings", f"Connected to TallyPrime, company '{tally.company()}': {len(ledgers)} ledgers and "
                           f"{len(items)} stock items found. Approved invoices will post here.")


@app.post("/settings/tally")
def save_tally(request: Request, host: str = Form(""), port: str = Form("9000"), company: str = Form(""),
               voucher_mode: str = Form("item"), auto_post: str = Form("yes")):
    u = require(request, "admin")
    host = host.strip()
    port = int(port) if port.strip().isdigit() else 0
    if not host or any(c in host for c in " /\\:") or not (1 <= port <= 65535) or not company.strip():
        return go("/settings", "Enter the PC name or IP address (no http://), a port between 1 and 65535, and the company name", err=True)
    config.save_values("tally", {"host": host, "port": port, "company": company.strip(),
                                 "voucher_mode": "accounting" if voucher_mode == "accounting" else "item",
                                 "auto_post": "no" if auto_post == "no" else "yes"})
    tally._cache.update(t=0, ledgers=None, items=None)
    db.audit(u["username"], None, "Tally connection changed", f"{host}:{port} company '{company.strip()}'")
    return test_tally(request)


@app.post("/settings/ai")
def save_ai(request: Request, api_key: str = Form(""), enabled: str = Form("yes")):
    u = require(request, "admin")
    vals = {"enabled": "no" if enabled == "no" else "yes"}
    if api_key.strip():
        vals["api_key"] = api_key.strip()
    config.save_values("ai", vals)
    db.audit(u["username"], None, "AI reading settings changed", f"enabled={vals['enabled']}" + (", new key" if api_key.strip() else ""))
    return go("/settings", "AI reading settings saved")


@app.post("/settings/local-ai")
def save_local_ai(request: Request, enabled: str = Form("yes")):
    u = require(request, "admin")
    config.save_values("local_ai", {"enabled": "no" if enabled == "no" else "yes"})
    db.audit(u["username"], None, "Local AI setting changed", f"enabled={enabled}")
    ok, why = local_ai.status()
    return go("/settings", f"Local AI: {why}", err=not ok and enabled != "no")


@app.post("/settings/test-ai")
def test_ai(request: Request):
    require(request, "admin")
    try:
        import anthropic
        c = anthropic.Anthropic(api_key=config.get("ai", "api_key"), timeout=30)
        r = c.messages.create(model=config.get("ai", "model"), max_tokens=10, messages=[{"role": "user", "content": "Say OK"}])
        return go("/settings", f"AI connected ({config.get('ai', 'model')}): {r.content[0].text}")
    except Exception as e:
        return go("/settings", f"AI test failed: {e}", err=True)


@app.post("/settings/clear-bills")
def clear_bills(request: Request, confirm: str = Form("")):
    u = require(request, "admin")
    if confirm.strip().upper() != "CLEAR":
        return go("/settings", "Nothing cleared: type CLEAR in the box to confirm", err=True)
    workflow.LOCAL_AI_ASKED.clear()
    backup = db.clear_bills()
    db.audit(u["username"], None, "Cleared all bills, POs and GRNs", f"backup: {backup}")
    return go("/settings", f"All bills, POs and GRNs cleared; the same files can be uploaded again. "
                           f"A copy of everything before clearing is in {backup}")


@app.post("/settings/reload")
def reload_cfg(request: Request):
    require(request, "admin")
    config.load()
    T.env.globals["company_name"] = config.get("company", "name")
    T.env.globals["env_label"] = config.get("server", "environment")
    return go("/settings", "Settings reloaded from config.ini")


@app.post("/users")
def add_user(request: Request, username: str = Form(...), full_name: str = Form(""), role: str = Form("accounts"),
             password: str = Form(...)):
    u = require(request, "admin")
    if role not in auth.ROLE_RANK or len(password) < auth.MIN_PASSWORD:
        return go("/settings", f"Invalid role or password under {auth.MIN_PASSWORD} characters", err=True)
    if not username.strip() or not username.strip().replace(".", "").replace("_", "").isalnum():
        return go("/settings", "Username may only contain letters, numbers, dots and underscores", err=True)
    try:
        db.execute("INSERT INTO users(username, full_name, role, pw_hash, created_at, must_change) VALUES (?,?,?,?,?,1)",
                   (username.strip().lower(), full_name.strip()[:100], role, auth.hash_pw(password), db.now()))
    except Exception:
        return go("/settings", "That username already exists", err=True)
    db.audit(u["username"], None, "User added", f"{username} ({role})")
    return go("/settings", f"User {username} added")


@app.post("/users/{uid}")
def edit_user(request: Request, uid: int, role: str = Form(...), active: str = Form("1"), password: str = Form("")):
    u = require(request, "admin")
    if role not in auth.ROLE_RANK:
        return go("/settings", "Invalid role", err=True)
    if password and len(password) < auth.MIN_PASSWORD:
        return go("/settings", f"Password must be at least {auth.MIN_PASSWORD} characters", err=True)
    other_admins = db.row("SELECT COUNT(*) n FROM users WHERE role='admin' AND active=1 AND id<>?", (uid,))["n"]
    if (role != "admin" or active != "1") and other_admins == 0:
        return go("/settings", "You cannot remove the last active admin", err=True)
    db.execute("UPDATE users SET role=?, active=? WHERE id=?", (role, 1 if active == "1" else 0, uid))
    if password:  # admin reset = temporary password, user must change it at next login
        db.execute("UPDATE users SET pw_hash=?, must_change=1 WHERE id=?", (auth.hash_pw(password), uid))
    db.audit(u["username"], None, "User updated", f"id {uid}: {role}, active={active}{', password reset' if password else ''}")
    return go("/settings", "User updated")
