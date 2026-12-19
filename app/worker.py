"""Background worker: watches the shared folders and processes new invoices.
Runs inside the server process, so it works no matter which PC uploaded the invoice."""
import threading
import traceback

from . import db, erp_import, workflow

wake = threading.Event()
state = {"last_run": None, "last_error": None, "busy": False}


def _cycle():
    imported = erp_import.scan_import_folder()
    if any(k for _, k, n, err in imported if not err and n):
        workflow.reevaluate_open()
    workflow.scan_inbox()
    for r in db.rows("SELECT id FROM invoices WHERE status='RECEIVED' ORDER BY id"):
        state["busy"] = True
        workflow.process(r["id"])
    state["busy"] = True
    workflow.tidy_up()                  # earlier mistakes: misfiled POs/GRNs, readings with problems
    state["busy"] = False


def _loop(interval):
    while True:
        try:
            _cycle()
            state["last_error"] = None
        except Exception:
            state["last_error"] = traceback.format_exc()[-1500:]
            state["busy"] = False
        state["last_run"] = db.now()
        wake.wait(interval)
        wake.clear()


def start(interval=20):
    t = threading.Thread(target=_loop, args=(interval,), daemon=True, name="invoice-worker")
    t.start()
    return t
