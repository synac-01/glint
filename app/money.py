"""Indian rupee formatting: 1,45,140.00 and 'Rupees One Lakh Forty Five Thousand ... Only'."""

_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def inr(v):
    if v in (None, ""):
        return ""
    v = round(float(v) + (1e-9 if float(v) >= 0 else -1e-9), 2)
    sign = "-" if v < 0 else ""
    whole, frac = f"{abs(v):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    return f"{sign}{whole}.{frac}"


def plain(v):
    """Number without trailing zeros and never in scientific notation: 200, 7.5, 1362900."""
    try:
        f = float(v)
    except Exception:  # None, "", or a missing template value: show blank, never crash the page
        return ""
    s = f"{f:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def qty(v):
    """Quantity for display: 10,000 / 1,08,150 / 7.5"""
    s = plain(v)
    if s and "." not in s and s.lstrip("-").isdigit():
        return inr(int(s))[:-3]
    return s


def _two(n):
    return _ONES[n] if n < 20 else (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else ""))


def _three(n):
    h, r = divmod(n, 100)
    return " ".join(p for p in ((_ONES[h] + " Hundred") if h else "", _two(r) if r else "") if p)


def words(v):
    v = round(abs(float(v or 0)) + 1e-9, 2)
    rupees, paise = int(v), int(round((v - int(v)) * 100))
    parts, n = [], rupees
    for size, name in ((10 ** 7, "Crore"), (10 ** 5, "Lakh"), (1000, "Thousand")):
        if n >= size:
            q, n = divmod(n, size)
            parts.append(f"{words_int(q)} {name}")
    if n:
        parts.append(_three(n))
    text = "Rupees " + (" ".join(parts) if parts else "Zero")
    if paise:
        text += f" and Paise {_two(paise)}"
    return text + " Only"


def words_int(n):
    """Whole number in words (used for crore/lakh multipliers, which can exceed 99)."""
    if n < 1000:
        return _three(n)
    q, r = divmod(n, 1000)
    return f"{words_int(q)} Thousand" + (f" {_three(r)}" if r else "")
