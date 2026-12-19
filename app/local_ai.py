"""Local AI on this server (Ollama, e.g. Gemma 4), used when the built-in reader runs into problems.

Nothing leaves the server: requests go to 127.0.0.1 only. The model reads the page images with
InvoiceDesk's own invoice/PO/GRN questions plus Glint's context file, and answers in the same format
as the online AI reader, so matching, GST checks and Tally posting work unchanged.
"""
import base64
import hashlib
import io
import json
import urllib.error
import urllib.request
from pathlib import Path

from . import config

CONTEXT_DEFAULT = Path(__file__).with_name("local_ai_context.md")
_SHIPPED = {"45bcba05eeaec95e8be6d7b1e59262a0634b9303a37e3f5945c9f924a450f4d3"}   # context files earlier versions installed (1.6.0)
# no system proxy for a call to this server
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LocalAIError(RuntimeError):
    pass


def enabled():
    return config.get_bool("local_ai", "enabled", True)


def url():
    """Always this server: bills must never leave it, so an address elsewhere in config.ini is refused."""
    from urllib.parse import urlparse
    u = config.get("local_ai", "url", "http://127.0.0.1:11434").rstrip("/")
    if urlparse(u).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise LocalAIError(f"[local_ai] url must be this server (127.0.0.1), not {u}: bills never leave the server")
    return u


def context_file():
    """The editable copy in data\\. A newer built-in version replaces it on update, unless someone has edited
    it since (compared with the built-in copy it was made from, kept next to it)."""
    data = config.path("data_dir", "data")
    p, was = data / "local_ai_context.md", data / "local_ai_context.installed.md"
    new = CONTEXT_DEFAULT.read_bytes()
    if p.exists() and not was.exists() and hashlib.sha256(p.read_bytes()).hexdigest() in _SHIPPED:
        was.write_bytes(p.read_bytes())         # made by 1.6.0, before the reference copy existed
    edited = p.exists() and (not was.exists() or p.read_bytes() != was.read_bytes())
    if not edited and (not p.exists() or p.read_bytes() != new):
        data.mkdir(parents=True, exist_ok=True)
        p.write_bytes(new)
        was.write_bytes(new)
    return p


def _request(path, payload=None, timeout=5):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url() + path, data=data, method="GET" if data is None else "POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with _opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            body = json.loads(body).get("error", body)
        except ValueError:
            pass
        raise LocalAIError(f"Local AI returned HTTP {e.code}: {str(body)[:300]}")
    except (urllib.error.URLError, OSError) as e:
        raise LocalAIError(f"Local AI is not running at {url()} ({getattr(e, 'reason', e)})")


def models():
    return [m.get("name") or m.get("model") for m in _request("/api/tags").get("models", [])]


def model():
    """The configured model if installed, otherwise an installed Gemma model, otherwise the first one."""
    want = config.get("local_ai", "model", "gemma4:26b")
    have = models()
    if not have:
        raise LocalAIError("The local AI has no model installed. Run the Glint local AI setup on the server.")
    full = lambda n: n if ":" in n else n + ":latest"  # noqa: E731
    for n in have:
        if full(n) == full(want):
            return n
    return next((n for n in have if n.startswith("gemma")), have[0])


def status():
    """(ok, message) for the Settings page."""
    if not enabled():
        return False, "Turned off"
    try:
        return True, f"Ready on this server: {model()}"
    except LocalAIError as e:
        return False, str(e)


def _images(path: Path, max_pages=3, max_side=2200):   # small print (item codes) stays readable
    """The document as JPEG pages (base64): PDFs rendered at 200 dpi, photos turned upright."""
    from PIL import Image, ImageOps
    data = path.read_bytes()
    pages = []
    if data[:4] == b"%PDF":
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(data)
        try:
            pages = [pdf[i].render(scale=200 / 72).to_pil() for i in range(min(len(pdf), max_pages))]
        finally:
            pdf.close()
    else:
        img = Image.open(io.BytesIO(data))
        pages = [ImageOps.exif_transpose(img)]
    out = []
    for im in pages:
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        b = io.BytesIO()
        im.save(b, format="JPEG", quality=88)
        out.append(base64.b64encode(b.getvalue()).decode())
    return out


def _date(v):
    """YYYY-MM-DD from what a model may copy off an Indian bill: 04/12/2026, 4-12-26, 04.12.2026 (day first)."""
    import datetime as dt
    import re
    s = str(v or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s) or None
    try:
        if m:
            return dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2}|\d{4})", s)
        if m:
            y = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
            return dt.date(y, int(m[2]), int(m[1])).isoformat()
    except ValueError:
        pass
    return s


def read(path: Path, schema: dict, prompt: str) -> dict:
    """Reads one document with the local model and returns data in the given schema's shape."""
    if not enabled():
        raise LocalAIError("Local AI is turned off in Settings")
    gstin = config.company_gstin()
    context = context_file().read_text(encoding="utf-8").replace("{gstin}", gstin)
    task = prompt.format(company=config.get("company", "name"), gstin=gstin)
    task = task.replace("call record_invoice", "reply with JSON only").replace("call record_document", "reply with JSON only")
    base = {
        "model": model(),
        "messages": [{"role": "system", "content": context},
                     {"role": "user", "content": task, "images": _images(path)}],
        "stream": False,
        # unload 10 minutes after the last bill, so the ~20 GB goes back to Tally and the office
        "keep_alive": config.get("local_ai", "keep_alive", "10m"),
        "options": {"temperature": 0, "num_ctx": 8192,
                    "num_thread": config.get_int("local_ai", "cpu_threads", 4)},   # leave cores for Tally
    }
    problem = "no answer"
    for extra in ({"format": schema, "think": False}, {"format": "json", "think": False}, {"format": "json"}):
        try:
            r = _request("/api/chat", dict(base, **extra), timeout=config.get_int("local_ai", "timeout", 900))
        except LocalAIError as e:
            if "HTTP 400" in str(e):            # an older Ollama without schemas or the think switch
                problem = str(e)
                continue
            raise
        text = (r.get("message") or {}).get("content", "").strip().strip("`")
        text = text[text.find("{"): text.rfind("}") + 1] if "{" in text else ""
        try:
            d = json.loads(text)
            if isinstance(d, dict):
                for k in ("invoice_date", "po_date", "grn_date"):
                    if k in d:
                        d[k] = _date(d[k])
                return d
        except ValueError:
            problem = "the answer was not valid JSON"
    raise LocalAIError(f"The local AI did not return usable data ({problem})")
