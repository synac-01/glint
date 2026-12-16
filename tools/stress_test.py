"""Stress test: runs a real InvoiceDesk server + mock Tally in a temp folder and hits it from many
simulated users at once. Never touches the real data folder or a real Tally.

    python tools/stress_test.py            (about 1-2 minutes)
"""
import os
import random
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="invoicedesk_stress_"))
N_INVOICES, N_USERS, READS_PER_USER = 300, 25, 40


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


APP_PORT, TALLY_PORT = free_port(), free_port()
cfg = (ROOT / "config.ini.example").read_text(encoding="utf-8")
cfg = (cfg.replace("secret_key = CHANGE-ME", "secret_key = stress")
          .replace("port = 8080", f"port = {APP_PORT}").replace("port = 9000", f"port = {TALLY_PORT}")
          .replace("data_dir = data", f"data_dir = {TMP / 'data'}").replace("inbox_dir = data/inbox", f"inbox_dir = {TMP / 'inbox'}")
          .replace("erp_import_dir = data/erp_import", f"erp_import_dir = {TMP / 'erp'}").replace("enabled = yes", "enabled = no"))
(TMP / "config.ini").write_text(cfg, encoding="utf-8")
os.environ["INVOICE_APP_CONFIG"] = str(TMP / "config.ini")
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import make_samples as ms  # noqa: E402
from app import auth, db, erp_import  # noqa: E402

BASE = f"http://127.0.0.1:{APP_PORT}"
results = {"errors": [], "lat": []}
lock = threading.Lock()


def timed(c, method, url, **kw):
    t = time.perf_counter()
    r = c.request(method, url, **kw)
    with lock:
        results["lat"].append(time.perf_counter() - t)
        if r.status_code >= 500:
            results["errors"].append(f"{method} {url} -> {r.status_code}")
    return r


def login(user):
    c = httpx.Client(base_url=BASE, follow_redirects=True, timeout=120, headers={"origin": BASE})
    c.post("/login", data={"username": user, "password": "Stress#Test2026"})
    return c


def main():
    # data: one large PO per vendor, fully received, so most invoices are clean; some bill above PO rate
    db.init()
    for i in range(N_USERS):
        db.execute("INSERT INTO users(username, role, pw_hash, created_at) VALUES (?,?,?,?)",
                   (f"user{i}", "approver", auth.hash_pw("Stress#Test2026"), db.now()))
    po, grn = [ms.PO_HEAD], [ms.GRN_HEAD]
    for r in ms.PO_ROWS:
        po.append(list(r[:8]) + [10_000_000] + list(r[9:]))
        grn.append(["GRN/S/1", "2026-12-01", r[0], r[5], r[6], 10_000_000, 10_000_000, 0])
    import csv
    import io
    for name, rows in (("po_stress.csv", po), ("grn_stress.csv", grn)):
        buf = io.StringIO()
        csv.writer(buf).writerows(rows)
        erp_import.import_file(name, buf.getvalue().encode())

    pdf_dir = TMP / "pdfs"
    pdf_dir.mkdir()
    ms.OUT = pdf_dir
    rng = random.Random(42)
    by_po = {}
    for r in ms.PO_ROWS:
        by_po.setdefault(r[0], []).append(r)
    t0 = time.time()
    files = []
    for n in range(N_INVOICES):
        po_no = rng.choice(list(by_po))
        rows = rng.sample(by_po[po_no], rng.randint(1, len(by_po[po_no])))
        seller = ms.GANESH if rows[0][2] == ms.GANESH[0] else ms.VASU
        lines = [(r[5], r[6], r[7], rng.randint(1, 50), r[9], r[10] + (0.5 if rng.random() < 0.15 else 0), r[11]) for r in rows]
        name = f"stress_{n:04d}.pdf"
        ms.invoice_pdf(name, seller, f"ST/{n:05d}", "05-12-2026", po_no, lines)
        files.append(pdf_dir / name)
    print(f"Generated {N_INVOICES} invoice PDFs in {time.time() - t0:.1f}s")

    env = dict(os.environ, PYTHONPATH=str(ROOT))
    tally = subprocess.Popen([sys.executable, str(ROOT / "tools" / "mock_tally.py"), str(TALLY_PORT)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(APP_PORT), "--log-level", "warning"],
                              cwd=ROOT, env=env, stderr=open(TMP / "server.log", "w"))
    try:
        for _ in range(60):
            try:
                httpx.get(BASE + "/login", timeout=1)
                break
            except httpx.HTTPError:
                time.sleep(0.5)
        report = []

        # 1. 25 users upload 300 invoices at the same time
        t0 = time.time()
        clients = [login(f"user{i}") for i in range(N_USERS)]

        def upload(i):
            c = clients[i % N_USERS]
            f = files[i]
            timed(c, "POST", "/upload", files=[("files", (f.name, f.read_bytes(), "application/pdf"))])
        with ThreadPoolExecutor(N_USERS) as ex:
            list(ex.map(upload, range(N_INVOICES)))
        up_s = time.time() - t0
        report.append(f"Concurrent upload: {N_INVOICES} invoices from {N_USERS} users in {up_s:.1f}s")

        # 2. background reader processes everything while users keep browsing
        t0 = time.time()
        stop = threading.Event()

        def browse(i):
            c = clients[i]
            pages = ["/", "/invoices", "/erp", "/reports", f"/invoice/{random.randint(1, N_INVOICES)}"]
            for _ in range(READS_PER_USER):
                timed(c, "GET", random.choice(pages))
        browsers = [threading.Thread(target=browse, args=(i,)) for i in range(N_USERS)]
        [b.start() for b in browsers]
        while True:
            left = db.row("SELECT COUNT(*) n FROM invoices WHERE status='RECEIVED'")["n"]
            if left == 0 or time.time() - t0 > 600:
                break
            time.sleep(1)
        [b.join() for b in browsers]
        proc_s = time.time() - t0
        counts = {r["status"]: r["n"] for r in db.rows("SELECT status, COUNT(*) n FROM invoices GROUP BY status")}
        report.append(f"Reading + three-way match of {N_INVOICES} invoices: {proc_s:.1f}s "
                      f"({N_INVOICES / proc_s:.1f}/s, offline reader) while {N_USERS} users browsed")
        report.append(f"Outcome: {counts}")

        # 3. ten approvers click Approve on the SAME invoice at the same instant
        target = db.row("SELECT id FROM invoices WHERE status='PENDING_APPROVAL' ORDER BY id LIMIT 1")["id"]
        barrier = threading.Barrier(10)

        def race(i):
            barrier.wait()
            timed(clients[i], "POST", f"/invoice/{target}/approve")
        with ThreadPoolExecutor(10) as ex:
            list(ex.map(race, range(10)))
        approvals = db.row("SELECT COUNT(*) n FROM audit_log WHERE invoice_id=? AND action='Approved'", (target,))["n"]
        report.append(f"10 simultaneous Approve clicks on one invoice -> approved {approvals} time(s)")

        # 4. all approvers approve everything pending, in parallel
        t0 = time.time()
        pending = [r["id"] for r in db.rows("SELECT id FROM invoices WHERE status='PENDING_APPROVAL'")]

        def approve(i):
            timed(clients[i % N_USERS], "POST", f"/invoice/{pending[i]}/approve")
        with ThreadPoolExecutor(N_USERS) as ex:
            list(ex.map(approve, range(len(pending))))
        appr_s = time.time() - t0
        posted = db.row("SELECT COUNT(*) n FROM invoices WHERE status='POSTED'")["n"]
        dn_posted = db.row("SELECT COUNT(*) n FROM debit_notes WHERE status='POSTED'")["n"]
        failed = db.row("SELECT COUNT(*) n FROM invoices WHERE status='POST_FAILED'")["n"]
        vfiles = list((ROOT / "tools" / "mock_tally_vouchers").glob("*.xml"))
        report.append(f"Parallel approve + post of {len(pending)} invoices: {appr_s:.1f}s; posted {posted}, "
                      f"debit notes posted {dn_posted}, post failures {failed}")
        refs = db.rows("SELECT invoice_no FROM invoices WHERE status='POSTED'")
        report.append(f"Duplicate supplier invoice numbers among posted: {len(refs) - len({r['invoice_no'] for r in refs})}")

        lat = sorted(results["lat"])
        report.append(f"Requests: {len(lat)}, server errors (5xx): {len(results['errors'])}, "
                      f"median {statistics.median(lat) * 1000:.0f} ms, 95th pct {lat[int(len(lat) * .95)] * 1000:.0f} ms, "
                      f"slowest {lat[-1] * 1000:.0f} ms")
        ok = (not results["errors"] and approvals == 1 and failed == 0
              and posted == len(pending) + 1 and counts.get("RECEIVED", 0) == 0)
        report.append("RESULT: PASS" if ok else "RESULT: FAIL " + "; ".join(results["errors"][:5]))
        print("\n".join(report))
        for f in vfiles:
            f.unlink()
        return 0 if ok else 1
    finally:
        server.terminate()
        tally.terminate()


if __name__ == "__main__":
    sys.exit(main())
