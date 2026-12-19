"""The local AI (Ollama on the server) is only used when the built-in reader has problems, keeps the better
reading, never sends anything off the server, and is harmless when it isn't installed."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import SAMPLES

from app import config, extraction, local_ai, offline_reader

GOOD = {"vendor_name": "Shree Ganesh Packaging Industries", "vendor_gstin": "27AAQFS7310B1Z9",
        "invoice_no": "SGP/2026-27/1377", "invoice_date": "2026-12-08", "po_number": "PO/1",
        "taxable_value": 1000, "cgst": 90, "sgst": 90, "igst": 0, "other_charges": 0, "round_off": 0, "total": 1180,
        "lines": [{"item_code": "BOTTLE-600ML-0172", "description": "Bottle", "qty": 100, "rate": 10,
                   "taxable": 1000, "gst_rate": 18}], "confidence_notes": ""}
BAD = dict(GOOD, vendor_gstin="", lines=[], total=0, confidence_notes="OCR could not find lines")


class Ollama:
    """A stand-in for Ollama on 127.0.0.1: records every request, answers with `answer`."""
    def __init__(self, answer, models=("gemma4:26b",), reject_schema=False):
        self.answer, self.models, self.reject_schema, self.requests = answer, list(models), reject_schema, []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                self._send(200, {"models": [{"name": m} for m in me.models]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.requests.append(body)
                if me.reject_schema and isinstance(body.get("format"), dict):
                    return self._send(400, {"error": "invalid format"})
                self._send(200, {"message": {"content": json.dumps(me.answer)}})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"


@pytest.fixture
def ollama(monkeypatch, tmp_path):
    made = []

    def start(answer=GOOD, **kw):
        o = Ollama(answer, **kw)
        made.append(o)
        monkeypatch.setattr(local_ai, "url", lambda: o.url)
        return o
    monkeypatch.setattr(local_ai, "context_file", lambda: local_ai.CONTEXT_DEFAULT)
    monkeypatch.setattr(local_ai, "enabled", lambda: True)       # the test config turns every "enabled" off
    monkeypatch.setattr(extraction, "_ai_on", lambda: False)
    yield start
    for o in made:
        o.srv.shutdown()


def offline(monkeypatch, d):
    monkeypatch.setattr(offline_reader, "read_invoice", lambda p, *a, **k: dict(d))


PDF = SAMPLES / "Invoice_B_ShreeGanesh_clean.pdf"


def test_good_offline_reading_never_wakes_the_ai(ollama, monkeypatch):
    o = ollama()
    offline(monkeypatch, GOOD)
    d, method, _ = extraction.extract(PDF)
    assert method == "Offline" and not o.requests


def test_problem_reading_is_read_again_and_the_better_one_kept(ollama, monkeypatch):
    o = ollama(GOOD)
    offline(monkeypatch, BAD)
    d, method, notes = extraction.extract(PDF)
    assert method == "Local AI" and d["vendor_gstin"] == "27AAQFS7310B1Z9" and len(d["lines"]) == 1
    assert "built-in reader had problems" in notes and "no item lines" in notes
    req = o.requests[0]
    assert config.company_gstin() in req["messages"][0]["content"]           # Glint's context file is sent
    assert "PO number" in req["messages"][0]["content"]
    assert req["messages"][1]["images"] and req["keep_alive"] == "10m"
    assert req["options"]["num_thread"] == 4 and req["options"]["temperature"] == 0
    assert req["format"]["required"] == extraction.INVOICE_SCHEMA["required"]
    assert local_ai.url().startswith("http://127.0.0.1")                      # never off the server


def test_a_worse_ai_answer_never_replaces_the_reading(ollama, monkeypatch):
    half = dict(GOOD, total=999)                                              # one problem
    ollama(dict(BAD))                                                         # AI does worse
    offline(monkeypatch, half)
    d, method, _ = extraction.extract(PDF)
    assert method == "Offline" and d["total"] == 999


def test_not_installed_is_quiet(monkeypatch):
    monkeypatch.setattr(local_ai, "enabled", lambda: True)
    monkeypatch.setattr(local_ai, "url", lambda: "http://127.0.0.1:9")       # nothing listens there
    monkeypatch.setattr(extraction, "_ai_on", lambda: False)
    offline(monkeypatch, BAD)
    d, method, notes = extraction.extract(PDF)
    assert method == "Offline" and "Local AI" not in notes
    ok, why = local_ai.status()
    assert not ok and "not running" in why


def test_older_ollama_without_schema_support_still_works(ollama, monkeypatch):
    o = ollama(GOOD, reject_schema=True)
    offline(monkeypatch, BAD)
    d, method, _ = extraction.extract(PDF)
    assert method == "Local AI" and len(o.requests) == 2 and o.requests[1]["format"] == "json"


def test_uses_an_installed_gemma_when_the_configured_model_is_missing(ollama):
    ollama(models=["llava:7b", "gemma4:e4b"])
    assert local_ai.model() == "gemma4:e4b"
    assert local_ai.status()[0]


def test_answer_wrapped_in_text_is_still_read(ollama, monkeypatch):
    o = ollama()
    o.answer = None
    offline(monkeypatch, BAD)

    def chat(path, payload=None, timeout=5):
        if payload is None:
            return {"models": [{"name": "gemma4:26b"}]}
        return {"message": {"content": "```json\n" + json.dumps(GOOD) + "\n```"}}
    monkeypatch.setattr(local_ai, "_request", chat)
    d, method, _ = extraction.extract(PDF)
    assert method == "Local AI" and d["invoice_no"] == "SGP/2026-27/1377"


def test_po_with_no_lines_offline_is_read_by_the_local_ai(ollama, monkeypatch):
    po = {"po_number": "PO/PM/26-27/0593", "lines": [{"item_code": "BOTTLE-600ML-0172", "description": "Bottle",
                                                     "qty": 16992, "rate": 15.2}]}
    o = ollama(po)
    monkeypatch.setattr(offline_reader, "read_po", lambda p: {"po_number": "", "lines": []})
    d = extraction.extract_po(PDF)
    assert d["po_number"] == "PO/PM/26-27/0593" and len(d["lines"]) == 1
    assert o.requests[0]["format"]["required"] == extraction.PO_SCHEMA["required"]


def test_problem_list_catches_what_matching_and_tally_need():
    c = extraction._clean
    assert extraction.problems(c(GOOD)) == []
    p = extraction.problems(c(dict(GOOD, vendor_gstin=config.company_gstin())))
    assert p == ["supplier GSTIN missing or invalid"]                        # Glint's own GSTIN is not the supplier
    assert "taxable value + GST does not add up to the total" in extraction.problems(c(dict(GOOD, total=1500)))
    wrong_line = dict(GOOD, lines=[dict(GOOD["lines"][0], rate=11)])
    assert extraction.problems(c(wrong_line)) == ["a line's quantity x rate does not match its amount"]


def test_read_again_button_hands_the_bill_to_the_worker(ollama, monkeypatch, erp):
    from conftest import add_invoice
    from app import workflow
    from test_web_security import client, make_user
    o = ollama(GOOD)
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    make_user("boss", "admin")
    cl = client("boss")
    assert "Read again with local AI" in cl.get(f"/invoice/{iid}").text
    r = cl.post(f"/invoice/{iid}/reextract", data={"local": "1"}, follow_redirects=False)
    assert r.status_code == 303 and "local AI is reading" in r.headers["location"].replace("+", " ").replace("%20", " ")
    assert iid in workflow.LOCAL_AI_ASKED and workflow.get(iid)[0]["status"] == "RECEIVED"
    workflow.process(iid)                                                     # what the worker does next
    inv = workflow.get(iid)[0]
    assert len(o.requests) == 1 and iid not in workflow.LOCAL_AI_ASKED                # the AI was asked
    assert inv["status"] != "RECEIVED" and inv["vendor_gstin"] == "27AAQFS7310B1Z9"   # and nothing got worse


def test_button_hidden_and_settings_say_so_when_not_installed(monkeypatch, erp):
    from conftest import add_invoice
    from test_web_security import client, make_user
    monkeypatch.setattr(local_ai, "enabled", lambda: True)
    monkeypatch.setattr(local_ai, "url", lambda: "http://127.0.0.1:9")
    iid = add_invoice("Invoice_B_ShreeGanesh_clean.pdf")
    make_user("boss", "admin")
    cl = client("boss")
    assert "Read again with local AI" not in cl.get(f"/invoice/{iid}").text
    assert "Not available" in cl.get("/settings").text


def test_indian_dates_from_the_model_are_turned_round():
    assert local_ai._date("04/12/2026") == "2026-12-04"
    assert local_ai._date("4-12-26") == "2026-12-04"
    assert local_ai._date("2026-12-04") == "2026-12-04"
    assert local_ai._date("31/02/2026") == "31/02/2026"            # impossible date: left for the checks to flag


def test_bills_can_never_be_sent_off_the_server(monkeypatch):
    real = {"url": "http://192.168.1.50:11434"}
    monkeypatch.setattr(local_ai, "enabled", lambda: True)
    monkeypatch.setattr(config, "get", lambda sec, key, d="": real.get(key, d) if sec == "local_ai" else d)
    with pytest.raises(local_ai.LocalAIError, match="never leave"):
        local_ai.url()
    ok, why = local_ai.status()
    assert not ok and "never leave" in why
    real["url"] = "https://some-cloud-ai.example.com"
    with pytest.raises(local_ai.LocalAIError):
        local_ai.read(PDF, extraction.INVOICE_SCHEMA, extraction.PROMPT)


def test_context_file_updates_itself_unless_someone_edited_it(monkeypatch, tmp_path):
    import hashlib
    monkeypatch.setattr(config, "path", lambda key, d: tmp_path)
    f = local_ai.context_file()
    assert f.read_bytes() == local_ai.CONTEXT_DEFAULT.read_bytes()
    old = b"# the 1.6.0 context file\n"                                      # installed by 1.6.0 (no reference copy)
    f.write_bytes(old)
    (tmp_path / "local_ai_context.installed.md").unlink()
    monkeypatch.setattr(local_ai, "_SHIPPED", {hashlib.sha256(old).hexdigest()})
    assert local_ai.context_file().read_bytes() == local_ai.CONTEXT_DEFAULT.read_bytes()   # refreshed
    f.write_bytes(b"# Glint's own notes about a new supplier\n")             # someone edits it in Notepad
    assert local_ai.context_file().read_bytes() == b"# Glint's own notes about a new supplier\n"  # kept
    assert "PURCHASE ORDER" in local_ai.CONTEXT_DEFAULT.read_text() and "Never use the PO number" in \
        local_ai.CONTEXT_DEFAULT.read_text()


def test_asking_the_ai_never_makes_a_good_reading_worse(ollama, monkeypatch):
    """Munani on the server: the built-in reading was right; the AI swapped GSTIN letters, lost the PO number
    and the item codes. Pressing the AI button must keep the good reading."""
    worse = dict(GOOD, vendor_gstin="27AFRBM3737E1Z2", po_number="", total=1170,
                 lines=[dict(GOOD["lines"][0], item_code="")])
    ollama(worse)
    offline(monkeypatch, GOOD)
    d, method, notes = extraction.extract(PDF, local=True)
    assert d["vendor_gstin"] == GOOD["vendor_gstin"] and d["po_number"] == "PO/1" and d["total"] == 1180
    assert d["lines"][0]["item_code"] == "BOTTLE-600ML-0172"
    assert "built-in reading is kept" in notes


def test_the_better_reading_borrows_what_it_missed_from_the_other(ollama, monkeypatch):
    """The AI reads the numbers right but misses the PO number and swaps GSTIN letters; the built-in reading
    has those right but no lines. Kept: the AI's lines and totals, the built-in GSTIN and PO number."""
    ai = dict(GOOD, vendor_gstin="27AFRBM3737E1Z2", po_number="")
    builtin = dict(BAD, vendor_gstin="27AAQFS7310B1Z9", po_number="PO/PM/26-27/0593")
    ollama(ai)
    offline(monkeypatch, builtin)
    d, method, notes = extraction.extract(PDF)
    assert method == "Local AI" and len(d["lines"]) == 1 and d["total"] == 1180
    assert d["vendor_gstin"] == "27AAQFS7310B1Z9" and d["po_number"] == "PO/PM/26-27/0593"
    assert "Taken from the built-in reading: supplier GSTIN, PO number" in notes
