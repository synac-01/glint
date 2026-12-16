"""Offline text reading: words with positions from a PDF or image, without AI or internet.

Digital PDFs give their own text. Scans and photos go through RapidOCR, whose models ship inside the
rapidocr_onnxruntime package. Sideways and upside-down pages are turned upright first."""
import re
import threading
from pathlib import Path

_engine = None
_lock = threading.Lock()  # one OCR at a time: it already uses every CPU core


def _ocr():
    global _engine
    if _engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _engine = RapidOCR()
        except Exception as e:  # e.g. Microsoft Visual C++ runtime missing on Windows
            raise RuntimeError(f"The built-in OCR could not start ({type(e).__name__}: {e}). Run the InvoiceDesk "
                               f"installer again, or add an AI key under Settings.") from e
    return _engine


def _boxes(img):
    """[(x0, y0, x1, y1, text, conf)] for one page image (numpy RGB)."""
    res, _ = _ocr()(img)
    out = []
    for box, text, conf in res or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        out.append((min(xs), min(ys), max(xs), max(ys), str(text).strip(), float(conf)))
    return [b for b in out if b[4]]


def _score(boxes):
    return sum(b[5] * len(b[4]) for b in boxes)


TOP_RE = re.compile(r"tax\s*invoice|invoice\s*no|gstin|purchase\s*order|goods\s*receipt|bill(?:ed)?\s*to|buyer|consignee", re.I)
BOTTOM_RE = re.compile(r"total|signator|bank|declaration|terms|in\s*words|e\.?\s*&\s*o\.?\s*e|jurisdiction", re.I)


def _layout(boxes):
    """How much the page reads top-down: headings above totals and signatures."""
    top = [(b[1] + b[3]) / 2 for b in boxes if TOP_RE.search(b[4])]
    bottom = [(b[1] + b[3]) / 2 for b in boxes if BOTTOM_RE.search(b[4])]
    return (sum(bottom) / len(bottom) - sum(top) / len(top)) if top and bottom else 0


def _upright(img):
    """OCR a page, turning it first if it was scanned sideways or upside down."""
    import numpy as np
    best = _boxes(img)
    tall = sum(1 for b in best if (b[3] - b[1]) > 1.5 * (b[2] - b[0]) and len(b[4]) > 2)
    if tall > max(3, len(best) / 3):
        # sideways: read both quarter-turns; headings at the top and totals at the bottom say which is right
        turned = [_boxes(np.ascontiguousarray(np.rot90(img, k))) for k in (1, 3)]
        return max(turned, key=lambda c: (_layout(c) > 0, _score(c)))
    if _score(best) < 400 or sum(b[5] for b in best) / max(len(best), 1) < 0.75:
        flipped = _boxes(np.ascontiguousarray(np.rot90(img, 2)))
        if _score(flipped) > _score(best) * 1.15:
            return flipped
    return best


def pages(path: Path, scale: float = 1.0):
    """Words of every page: [[(x0, y0, x1, y1, text, conf), ...], ...] and how they were read ("text" or "ocr")."""
    path = Path(path)
    try:
        return _pages(path, scale)
    except RuntimeError as e:
        if "built-in OCR" in str(e):
            raise
        raise ValueError(f"{path.name} could not be opened as a PDF or image (RuntimeError).") from e
    except Exception as e:  # damaged, or not really a PDF/image
        raise ValueError(f"{path.name} could not be opened as a PDF or image ({type(e).__name__}).") from e


def _pages(path, scale):
    if path.suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            words = [[(w["x0"], w["top"], w["x1"], w["bottom"], w["text"], 1.0)
                      for w in p.extract_words(keep_blank_chars=False, use_text_flow=False)] for p in pdf.pages]
        if sum(len(w) for w in words) >= 25:
            return words, "text"
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(str(path))
        imgs = [doc[i].render(scale=200 * scale / 72).to_pil() for i in range(len(doc))]
    else:
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(path))
        imgs = [im.resize((int(im.width * scale), int(im.height * scale))) if scale != 1 else im]
    import numpy as np
    with _lock:
        return [_upright(np.array(im.convert("RGB"))) for im in imgs], "ocr"


def rows(words):
    """Groups one page's words into text rows, top to bottom, each sorted left to right."""
    out = []
    for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        cy, h = (w[1] + w[3]) / 2, max(w[3] - w[1], 1)
        for r in reversed(out[-4:]):
            if abs(r["cy"] - cy) < 0.55 * min(h, r["h"]):
                r["w"].append(w)
                break
        else:
            out.append({"cy": cy, "h": h, "w": [w]})
    for r in out:
        r["w"].sort(key=lambda w: w[0])
        r["text"] = " ".join(w[4] for w in r["w"])
    return out
