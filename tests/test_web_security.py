"""Web app: authentication, roles, attack resistance and friendly errors (no server crashes)."""
import pytest
from conftest import SAMPLES, add_invoice
from fastapi.testclient import TestClient

from app import auth, db, workflow
from app.main import app


def make_user(username, role, pw="Glint#2026pass", must_change=0):
    db.execute("INSERT INTO users(username, full_name, role, pw_hash, created_at, must_change) VALUES (?,?,?,?,?,?)",
               (username, username.title(), role, auth.hash_pw(pw), db.now(), must_change))


def client(username=None, pw="Glint#2026pass"):
    c = TestClient(app, raise_server_exceptions=False)
    if username:
        r = c.post("/login", data={"username": username, "password": pw})
        assert r.status_code == 200 and "/login" not in str(r.url), r.text[:300]
    return c


def flash(r):
    import re
    m = re.search(r'class="flash (?:ok|bad)"[^>]*>(.*?)</div>', r.text, re.S)
    return m.group(1).strip() if m else ""


# ---------- authentication ----------
@pytest.mark.parametrize("path", ["/", "/invoices", "/invoice/1", "/erp", "/reports", "/reports/export.xlsx",
                                  "/settings", "/mapping", "/invoice/1/file", "/invoice/1/tally-xml"])
def test_every_page_needs_login(path):
    r = client().get(path, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_standard_admin_login_works_straight_away_and_can_be_reset():
    auth.ensure_admin()
    c = client("admin", "admin123")
    assert c.get("/invoices").url.path == "/invoices"                     # no forced change
    c.post("/account", data={"current": "admin123", "new": "Glint#Accounts26"})
    r = TestClient(app).post("/login", data={"username": "admin", "password": "admin123"})
    assert "/login" in str(r.url)                                          # old password no longer works
    auth.reset_admin()                                                     # installer / Start-menu reset
    assert client("admin", "admin123").get("/invoices").url.path == "/invoices"


def test_five_wrong_passwords_lock_the_account():
    make_user("clerk", "accounts")
    c = client()
    for _ in range(5):
        assert "Wrong username or password" in flash(c.post("/login", data={"username": "clerk", "password": "x"}))
    r = c.post("/login", data={"username": "clerk", "password": "Glint#2026pass"})
    assert "Too many wrong passwords" in flash(r)


def test_accounts_clerk_cannot_approve_or_open_settings(erp):
    make_user("clerk", "accounts")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    c = client("clerk")
    assert "do not have permission" in flash(c.post(f"/invoice/{iid}/approve"))
    assert workflow.get(iid)[0]["status"] == "PENDING_APPROVAL"
    assert "do not have permission" in flash(c.get("/settings"))


def test_form_post_from_another_website_is_blocked(erp):
    make_user("boss", "approver")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    c = client("boss")
    r = c.post(f"/invoice/{iid}/approve", headers={"origin": "http://evil.example"})
    assert r.status_code == 403
    assert workflow.get(iid)[0]["status"] == "PENDING_APPROVAL"


def test_cannot_disable_the_last_admin():
    make_user("root", "admin")
    c = client("root")
    uid = db.row("SELECT id FROM users WHERE username='root'")["id"]
    assert "last active admin" in flash(c.post(f"/users/{uid}", data={"role": "accounts", "active": "1"}))
    assert db.row("SELECT role FROM users WHERE id=?", (uid,))["role"] == "admin"


def test_script_in_vendor_name_is_shown_as_text_not_run(erp):
    make_user("clerk", "accounts")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    inv, lines = workflow.get(iid)
    workflow.save_fields(iid, dict(inv, vendor_name="<script>alert(1)</script>"), [dict(l) for l in lines], "x")
    page = client("clerk").get(f"/invoice/{iid}").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


def test_security_headers_present():
    r = client().get("/login")
    assert r.headers["x-frame-options"] == "SAMEORIGIN" and r.headers["x-content-type-options"] == "nosniff"


# ---------- error handling: bad input never crashes ----------
def test_typing_letters_in_an_amount_shows_error_and_keeps_data(erp):
    make_user("clerk", "accounts")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    before = workflow.get(iid)[0]["total"]
    r = client("clerk").post(f"/invoice/{iid}/save", data={"total": "20,06O.00", "l_description": ["x"], "l_qty": ["1"]})
    assert r.status_code == 200 and "is not a number" in flash(r)
    assert workflow.get(iid)[0]["total"] == before


def test_negative_quantity_is_refused(erp):
    make_user("clerk", "accounts")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    r = client("clerk").post(f"/invoice/{iid}/save", data={"total": "10", "l_description": ["x"], "l_qty": ["-5"], "l_rate": ["2"]})
    assert "cannot be negative" in flash(r)


@pytest.mark.parametrize("path", ["/invoice/99999", "/invoice/99999/file", "/invoice/99999/tally-xml",
                                  "/invoice/99999/debit-note/1", "/po/NOPE"])
def test_unknown_ids_never_give_server_error(path):
    make_user("clerk", "accounts")
    assert client("clerk").get(path).status_code in (200, 404)


def test_posted_invoice_cannot_be_edited_or_rejected(erp):
    make_user("boss", "approver")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    workflow.approve(iid, "boss")
    c = client("boss")
    assert "can no longer be edited" in flash(c.post(f"/invoice/{iid}/save", data={"total": "1"}))
    assert "cannot be rejected" in flash(c.post(f"/invoice/{iid}/reject", data={"reason": "x"}))
    assert workflow.get(iid)[0]["status"] == "POSTED"


def test_non_invoice_and_oversized_uploads_are_skipped():
    make_user("clerk", "accounts")
    c = client("clerk")
    r = c.post("/upload", files=[("files", ("virus.exe", b"MZ...")), ("files", ("huge.pdf", b"%PDF" + b"0" * (26 * 1024 * 1024)))])
    assert "Skipped" in flash(r) and db.row("SELECT COUNT(*) n FROM invoices")["n"] == 0


def test_corrupt_pdf_goes_to_needs_review_not_crash():
    iid, _ = workflow.store_file("broken.pdf", b"%PDF-1.4 this is not really a pdf", "upload", "x")
    assert workflow.process(iid) == "NEEDS_REVIEW"


def test_erp_file_with_wrong_columns_explains_what_is_missing():
    make_user("clerk", "accounts")
    r = client("clerk").post("/erp/upload", files=[("files", ("po_bad.csv", b"Foo,Bar\n1,2\n"))], data={"kind": "auto"})
    assert "Could not find column(s)" in flash(r)


def test_same_file_uploaded_twice_is_stored_once():
    make_user("clerk", "accounts")
    c = client("clerk")
    f = (SAMPLES / "Invoice_B_ShreeGanesh_clean.pdf").read_bytes()
    c.post("/upload", files=[("files", ("a.pdf", f))])
    r = c.post("/upload", files=[("files", ("a.pdf", f))])
    assert "already uploaded" in flash(r) and db.row("SELECT COUNT(*) n FROM invoices")["n"] == 1


def test_every_page_renders_with_data(erp):
    make_user("root", "admin")
    iid = add_invoice("Invoice_A_ShreeGanesh_debit_note.pdf")
    workflow.approve(iid, "root")
    dn = db.row("SELECT id FROM debit_notes WHERE invoice_id=?", (iid,))["id"]
    c = client("root")
    for p in ["/", "/invoices", f"/invoice/{iid}", "/erp", "/po/GC/PO/26-27/0418", "/mapping", "/reports",
              "/settings", "/account", f"/invoice/{iid}/debit-note/{dn}", "/reports/export.xlsx"]:
        r = c.get(p)
        assert r.status_code == 200, p
    page = c.get(f"/invoice/{iid}/debit-note/{dn}").text
    assert "Rupees Two Thousand Six Hundred Forty Three and Paise Twenty Only" in page
