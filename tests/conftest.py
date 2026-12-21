"""Test setup: a throwaway config + database, and the mock Tally on a free port.
Nothing here touches a real Tally or the real data folder."""
import os
import socket
import sys
import tempfile
import threading
from http.server import HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

TMP = Path(tempfile.mkdtemp(prefix="invoicedesk_test_"))
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    TALLY_PORT = s.getsockname()[1]

cfg = (ROOT / "config.ini.example").read_text(encoding="utf-8")
cfg = (cfg.replace("secret_key = CHANGE-ME", "secret_key = test-secret")
          
          .replace("port = 9000", f"port = {TALLY_PORT}")
          .replace("data_dir = data", f"data_dir = {TMP / 'data'}")
          .replace("inbox_dir = data/inbox", f"inbox_dir = {TMP / 'inbox'}")
          .replace("erp_import_dir = data/erp_import", f"erp_import_dir = {TMP / 'erp'}")
          .replace("enabled = yes", "enabled = no"))
(TMP / "config.ini").write_text(cfg, encoding="utf-8")
os.environ["INVOICE_APP_CONFIG"] = str(TMP / "config.ini")

import mock_tally  # noqa: E402

from app import worker as _worker
_worker.start = lambda interval=20: None   # tests run each step themselves; no background worker racing them
from app import auth, db, erp_import, workflow  # noqa: E402

SAMPLES = ROOT / "sample_data"


class TallyServer:
    def __init__(self):
        self.httpd = None

    def start(self):
        if not self.httpd:
            self.httpd = HTTPServer(("127.0.0.1", TALLY_PORT), mock_tally.H)
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


TALLY = TallyServer()


@pytest.fixture(scope="session", autouse=True)
def _session():
    db.init()
    TALLY.start()
    yield
    TALLY.stop()


@pytest.fixture(autouse=True)
def clean():
    """Every test starts with an empty database and an empty fake Tally."""
    with db.tx() as c:
        for t in ("invoice_lines", "debit_notes", "invoices", "po_lines", "grn_lines", "audit_log", "users",
                  "vendor_map", "item_map", "counters", "auto_checked"):
            c.execute(f"DELETE FROM {t}")
    mock_tally.VOUCHERS.clear()
    mock_tally.QUIRKS.clear()
    mock_tally.GODOWNS[:] = ["Main Location"]
    auth._fails.clear()
    TALLY.start()
    from app import config, tally
    config.load()                       # a test that pointed config at its own file must not leak it
    tally._cache.clear()
    tally._cache.update(t=0, ledgers=None, items=None)
    mock_tally.HISTORY.clear()
    yield


@pytest.fixture
def erp():
    """Load the sample PO and GRN exports."""
    for f in ("po_template.xlsx", "grn_template.xlsx"):
        erp_import.import_file(f, (SAMPLES / f).read_bytes())


def add_invoice(sample_name):
    iid, _ = workflow.store_file(sample_name, (SAMPLES / sample_name).read_bytes(), "upload", "tester")
    workflow.process(iid)
    return iid
