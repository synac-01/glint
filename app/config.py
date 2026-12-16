"""Loads config.ini once and exposes typed helpers."""
import configparser
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("INVOICE_APP_CONFIG", BASE_DIR / "config.ini"))

_cfg = configparser.ConfigParser(interpolation=None)
_cfg.optionxform = str  # keep key case for erp_columns


def load():
    _cfg.clear()
    if CONFIG_PATH.exists():
        _cfg.read(CONFIG_PATH, encoding="utf-8")
    else:
        _cfg.read(BASE_DIR / "config.ini.example", encoding="utf-8")


load()


def get(section, key, default=""):
    try:
        val = _cfg.get(section, key)
    except (configparser.NoSectionError, configparser.NoOptionError):
        return default
    return val.strip() if val is not None else default


def get_bool(section, key, default=False):
    v = get(section, key, "")
    if v == "":
        return default
    return v.lower() in ("1", "yes", "true", "on")


def get_float(section, key, default=0.0):
    try:
        return float(get(section, key, str(default)))
    except ValueError:
        return default


def get_int(section, key, default=0):
    try:
        return int(get(section, key, str(default)))
    except ValueError:
        return default


def save_values(section_name, values: dict):
    """Writes key = value lines into config.ini (creating it from the example if needed),
    keeping every comment and other setting as it is, then reloads."""
    import re as _re
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text((BASE_DIR / "config.ini.example").read_text(encoding="utf-8"), encoding="utf-8")
    text = CONFIG_PATH.read_text(encoding="utf-8")
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.strip().lower() == f"[{section_name.lower()}]"), None)
    if start is None:
        lines += ["", f"[{section_name}]"]
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    for key, val in values.items():
        val = str(val).replace("\n", " ").strip()
        pat = _re.compile(rf"^\s*{_re.escape(key)}\s*=")
        hit = next((i for i in range(start + 1, end) if pat.match(lines[i])), None)
        if hit is None:
            lines.insert(end, f"{key} = {val}")
            end += 1
        else:
            lines[hit] = f"{key} = {val}"
    CONFIG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    load()


def section(name):
    if _cfg.has_section(name):
        return {k: v.strip() for k, v in _cfg.items(name) if v.strip()}
    return {}


def path(key, default):
    p = Path(get("paths", key, default))
    if not p.is_absolute():
        p = BASE_DIR / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def company_gstin():
    return get("company", "gstin", "").upper()


def company_state_code():
    g = company_gstin()
    return g[:2] if len(g) >= 2 else ""
