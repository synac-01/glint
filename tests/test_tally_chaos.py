"""Chaos tests: what happens to Glint's books when Tally misbehaves mid-posting.
The rule in every case: nothing is lost, nothing is posted twice, and the accounts team is told what to do."""
import pytest

import mock_tally
from conftest import TALLY, add_invoice
from app import tally, workflow


@pytest.fixture
def approved(erp):
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    return iid


def vouchers_for(ref):
    return [v for v in mock_tally.VOUCHERS if ref in str(v)]


def test_tally_closed_then_reopened(approved):
    TALLY.stop()
    workflow.approve(approved, "boss")
    inv = workflow.get(approved)[0]
    assert inv["status"] == "POST_FAILED" and "Cannot reach TallyPrime" in inv["tally_status"]
    TALLY.start()
    assert workflow.post(approved, "boss") is True
    assert workflow.get(approved)[0]["status"] == "POSTED"
    assert len(vouchers_for("SGP/2026-27/1377")) == 1


def test_tally_saved_voucher_but_reply_was_lost(approved, monkeypatch):
    real = tally.import_voucher

    def lost_reply(xml):
        real(xml)                                   # Tally saves it...
        raise tally.TallyError("Cannot reach TallyPrime (ReadTimeout)")   # ...but the answer never arrives
    monkeypatch.setattr(tally, "import_voucher", lost_reply)
    workflow.approve(approved, "boss")
    assert workflow.get(approved)[0]["status"] == "POST_FAILED"
    monkeypatch.setattr(tally, "import_voucher", real)
    assert workflow.post(approved, "boss") is True
    inv = workflow.get(approved)[0]
    assert inv["status"] == "POSTED" and inv["tally_status"].startswith("Already in Tally")
    assert len(vouchers_for("SGP/2026-27/1377")) == 1          # never twice


@pytest.mark.parametrize("reply, expect", [
    ("<RESPONSE><CREATED>0</CREATED><ERRORS>1</ERRORS><LINEERROR>Could not set 'SVCurrentCompany' to 'Glint Cosmetics Pvt Ltd'</LINEERROR></RESPONSE>",
     "is not open in TallyPrime"),
    ("<RESPONSE><CREATED>0</CREATED><ERRORS>1</ERRORS><LINEERROR>Voucher totals do not match!</LINEERROR></RESPONSE>",
     "Voucher totals do not match"),
    ("<html><body>Tally.ERP 9 Server is Running</body></html>garbage<", "Unexpected reply from Tally"),
    ("", "Unexpected reply from Tally"),
])
def test_bad_tally_replies_fail_safely_with_a_clear_reason(approved, monkeypatch, reply, expect):
    real = tally._send
    monkeypatch.setattr(tally, "_send", lambda xml, timeout=60: reply if "<ID>Vouchers</ID>" in xml else real(xml, timeout))
    workflow.approve(approved, "boss")
    inv = workflow.get(approved)[0]
    assert inv["status"] == "POST_FAILED" and expect in inv["tally_status"]
    assert vouchers_for("SGP/2026-27/1377") == []


def test_repeated_retries_post_exactly_once(approved):
    TALLY.stop()
    workflow.approve(approved, "boss")
    for _ in range(3):
        assert workflow.post(approved, "boss") is False
    TALLY.start()
    for _ in range(3):
        workflow.post(approved, "boss")
    assert workflow.get(approved)[0]["status"] == "POSTED"
    assert len(vouchers_for("SGP/2026-27/1377")) == 1


def test_debit_note_reply_lost_is_recovered_without_duplicate(erp, monkeypatch):
    iid = add_invoice("Invoice_A_ShreeGanesh_debit_note.pdf")
    real = tally.import_voucher
    calls = {"n": 0}

    def flaky(xml):
        calls["n"] += 1
        out = real(xml)
        if "Debit Note" in xml and calls["n"] == 2:
            raise tally.TallyError("Cannot reach TallyPrime (ReadTimeout)")
        return out
    monkeypatch.setattr(tally, "import_voucher", flaky)
    workflow.approve(iid, "boss")
    assert workflow.post(iid, "boss") is True
    inv, _ = workflow.get(iid)
    from app import db
    dn = db.rows("SELECT * FROM debit_notes WHERE invoice_id=?", (iid,))
    assert inv["status"] == "POSTED" and all(d["status"] == "POSTED" for d in dn)
    assert sum("Debit Note" in str(v) for v in mock_tally.VOUCHERS) == len(dn)


def test_names_with_ampersand_and_quotes_are_escaped(erp):
    from app import tally_setup
    r = tally_setup.create_vendor_ledgers([{"gstin": "27AAQFS7310B1Z9", "name": 'Shree "Ganesh" Packaging & Co'}], "boss")
    assert 'Shree "Ganesh" Packaging & Co' in mock_tally.LEDGERS
    del mock_tally.LEDGERS['Shree "Ganesh" Packaging & Co']
