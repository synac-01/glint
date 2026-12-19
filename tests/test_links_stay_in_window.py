"""Every InvoiceDesk link, on every page, stays in the program window - even with Shift / Ctrl / middle-click
(a key stuck over AnyDesk) - so nothing ever opens in Edge. Needs Chrome + Playwright; skipped without them."""
import shutil
import socket
import threading
import time

import pytest
from conftest import add_invoice

pw = pytest.importorskip("playwright.sync_api")
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome to test with")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Edg/120 GlintInvoiceDesk pywebview"
SKIP = ("/logout",)


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_no_link_on_any_page_opens_a_new_window(erp):
    import uvicorn
    from app.main import app
    from test_web_security import make_user
    make_user("boss", "admin")
    iid = add_invoice("Invoice_A_ShreeGanesh_debit_note.pdf")
    add_invoice("Invoice_C_Vasundhara_waiting_GRN.pdf")
    port = _port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    popups, checked = [], 0
    try:
        with pw.sync_playwright() as p:
            b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            ctx = b.new_context(user_agent=UA)
            pg = ctx.new_page()
            ctx.on("page", lambda new: popups.append(new.url))      # only windows opened after ours
            pg.goto(base + "/login")
            pg.fill("input[name=username]", "boss")
            pg.fill("input[name=password]", "Glint#2026pass")
            pg.press("input[name=password]", "Enter")
            pg.wait_for_load_state()
            pages = ["/", "/invoices", "/erp", "/reports", "/mapping", "/settings", "/account", f"/invoice/{iid}"]
            for path in pages:
                pg.goto(base + path)
                hrefs = pg.eval_on_selector_all(
                    "a[href]", "as => as.filter(a => a.origin === location.origin && !a.hasAttribute('download')"
                               " && a.offsetParent).map(a => a.getAttribute('href'))")
                for href in dict.fromkeys(h for h in hrefs if not h.startswith("#") and h not in SKIP):
                    for how in ({"modifiers": ["Shift"]}, {"modifiers": ["Control"]}, {"button": "middle"}):
                        pg.goto(base + path)
                        link = pg.locator(f'a[href="{href}"]:visible').first
                        link.click(timeout=5000, **how)
                        pg.wait_for_load_state()
                        checked += 1
                        assert not popups, f"{how} on {href} (page {path}) opened a new window: {popups}"
                        assert pg.url.startswith(base), f"{href} left InvoiceDesk: {pg.url}"
            # Shift / Ctrl / middle-click on a form button (e.g. "Read again with local AI") submits it here
            for how in ({"modifiers": ["Shift"]}, {"modifiers": ["Control"]}, {"button": "middle"}):
                pg.goto(base + f"/invoice/{iid}")
                pg.locator("button", has_text="Re-check").first.click(timeout=5000, **how)
                pg.wait_for_load_state()
                checked += 1
                assert not popups, f"{how} on the Re-check button opened a new window: {popups}"
                assert pg.url.startswith(base + f"/invoice/{iid}"), pg.url
            # code that asks for a new window, or a link/form with a target, stays here too
            pg.goto(base + "/invoices")
            pg.evaluate("void window.open('/reports')")
            pg.wait_for_url(base + "/reports")
            pg.evaluate("(() => { const a = document.createElement('a'); a.href = '/erp'; a.target = '_blank';"
                        " document.body.appendChild(a); a.click(); })()")
            pg.wait_for_url(base + "/erp")
            assert not popups
            b.close()
    finally:
        srv.should_exit = True
    assert checked >= 40, checked
