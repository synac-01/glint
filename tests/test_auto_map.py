"""The ledger mapping fills itself in from the Tally company, so posting needs no typing."""
from app import config, tally, tally_setup


def fake_masters(refresh=False):
    led = {n: {"group": "Purchase Accounts", "rate": 0, "duty": ""} for n in
           ("LOCAL PURCHASE GST", "INTERSTATE PURCHASE GST", "Consumables 5%", "Consumable (12%)", "Purchase Return",
            "Purchase A/c", "Local Purchase @ VAT")}
    for r in (2.5, 6, 9, 14):
        for h in ("CGST", "SGST"):
            led[f"{r:g}% {h}-Input"] = {"group": "Duties & Taxes", "rate": 0, "duty": ""}
    for r in (5, 12, 18, 28):
        led[f"{r}% IGST-Input"] = {"group": "Duties & Taxes", "rate": 0, "duty": ""}
    led["Freight XXX"] = {"group": "Indirect Expenses", "rate": 0, "duty": ""}
    led["Freight (GST Charged on Freight)-18%"] = {"group": "Indirect Expenses", "rate": 0, "duty": ""}
    led["Rounding Off"] = {"group": "Indirect Expenses", "rate": 0, "duty": ""}
    return led, {}


def test_auto_map_picks_glint_ledgers(monkeypatch, tmp_path):
    monkeypatch.setattr(tally, "purchase_history", lambda days=180: [])
    monkeypatch.setattr(tally, "masters", fake_masters)
    monkeypatch.setattr(tally, "voucher_types", lambda: {"Purchase": "Purchase", "PURCHASE GST": "Purchase",
                                                               "Debit Note": "Debit Note", "Ex-Debit Note": "Debit Note"})
    saved = {}
    monkeypatch.setattr(config, "save_values", lambda sec, vals: saved.update(vals))
    monkeypatch.setattr(config, "get", lambda s, k, d="": saved.get(k, d))
    monkeypatch.setattr(config, "get_bool", lambda s, k, d=False: False)
    saved["purchase_voucher_type"] = "Purchase"                       # fresh install default
    saved["debit_note_voucher_type"] = "Debit Note"
    got = tally_setup.auto_map("test")
    assert got["purchase_ledger_5"] == "LOCAL PURCHASE GST"          # not "Consumables 5%"
    assert got["purchase_ledger_12"] == "LOCAL PURCHASE GST"
    assert got["purchase_ledger_interstate_18"] == "INTERSTATE PURCHASE GST"
    assert got["cgst_ledger_5"] == "2.5% CGST-Input" and got["igst_ledger_18"] == "18% IGST-Input"
    assert got["purchase_voucher_type"] == "PURCHASE GST"
    assert got["round_off_ledger"] == "Rounding Off"
    assert got["other_charges_ledger"] == "Freight (GST Charged on Freight)-18%"   # not the "Freight XXX" placeholder
    assert got.get("debit_note_voucher_type", "Debit Note") == "Debit Note"        # never "Ex-Debit Note"
    assert tally_setup.auto_map("test") == {}                        # already mapped: nothing changes


def test_earlier_automatic_pick_is_corrected(monkeypatch):
    monkeypatch.setattr(tally, "purchase_history", lambda days=180: [])
    """1.5.3 picked "Freight XXX" by itself; the next visit replaces it, a hand-saved choice is kept."""
    monkeypatch.setattr(tally, "masters", fake_masters)
    monkeypatch.setattr(tally, "voucher_types", lambda: {"PURCHASE GST": "Purchase"})
    saved = {"other_charges_ledger": "Freight XXX", "auto_mapped": "other_charges_ledger"}
    monkeypatch.setattr(config, "save_values", lambda sec, vals: saved.update(vals))
    monkeypatch.setattr(config, "get", lambda s, k, d="": saved.get(k, d))
    monkeypatch.setattr(config, "get_bool", lambda s, k, d=False: saved.get(k) == "yes")
    assert tally_setup.auto_map("t")["other_charges_ledger"] == "Freight (GST Charged on Freight)-18%"
    saved.update(other_charges_ledger="Freight XXX", mapping_saved_by_hand="yes")
    assert "other_charges_ledger" not in tally_setup.auto_map("t")


def test_mapping_is_learned_from_the_companys_own_purchase_entries(monkeypatch):
    """Names alone would pick "Purchase 18%" and "Freight Charges"; Glint's own vouchers say otherwise, so they win."""
    def masters(refresh=False):
        led, items = fake_masters()
        led["Purchase 18%"] = {"group": "Purchase Accounts", "rate": 0, "duty": ""}
        led["Freight Charges"] = {"group": "Indirect Expenses", "rate": 0, "duty": ""}
        led["Shree Transport Pvt Ltd"] = {"group": "Sundry Creditors", "rate": 0, "duty": ""}
        return led, items
    hist = [{"type": "PURCHASE GST", "ledgers": ["Shree Transport Pvt Ltd", "LOCAL PURCHASE GST", "9% CGST-Input",
                                                  "9% SGST-Input", "Freight (GST Charged on Freight)-18%", "Rounding Off"]},
            {"type": "PURCHASE GST", "ledgers": ["LOCAL PURCHASE GST", "2.5% CGST-Input", "2.5% SGST-Input"]},
            {"type": "PURCHASE GST", "ledgers": ["INTERSTATE PURCHASE GST", "18% IGST-Input", "Rounding Off"]},
            {"type": "Purchase", "ledgers": ["LOCAL PURCHASE GST", "9% CGST-Input", "9% SGST-Input"]}]
    monkeypatch.setattr(tally, "masters", masters)
    monkeypatch.setattr(tally, "purchase_history", lambda days=180: hist)
    monkeypatch.setattr(tally, "voucher_types", lambda: {"Purchase": "Purchase", "PURCHASE GST": "Purchase"})
    saved = {}
    monkeypatch.setattr(config, "save_values", lambda sec, vals: saved.update(vals))
    monkeypatch.setattr(config, "get", lambda s, k, d="": saved.get(k, d))
    monkeypatch.setattr(config, "get_bool", lambda s, k, d=False: False)
    rows = {r["key"]: r for r in tally_setup.detect_ledgers()[0]}
    assert rows["purchase_ledger_18"]["suggested"] == "LOCAL PURCHASE GST"            # not "Purchase 18%"
    assert "purchase entries" in rows["purchase_ledger_18"]["how"]
    assert rows["purchase_ledger_28"]["suggested"] == "LOCAL PURCHASE GST"            # rate never booked: same ledger
    assert rows["purchase_ledger_interstate_18"]["suggested"] == "INTERSTATE PURCHASE GST"
    assert rows["cgst_ledger_5"]["suggested"] == "2.5% CGST-Input"
    assert rows["other_charges_ledger"]["suggested"] == "Freight (GST Charged on Freight)-18%"
    assert rows["purchase_voucher_type"]["suggested"] == "PURCHASE GST"
    got = tally_setup.auto_map("t")
    assert got["purchase_ledger_18"] == "LOCAL PURCHASE GST" and got["purchase_ledger_28"] == "LOCAL PURCHASE GST"


def test_no_history_falls_back_to_names(monkeypatch):
    monkeypatch.setattr(tally, "masters", fake_masters)
    monkeypatch.setattr(tally, "purchase_history", lambda days=180: [])
    monkeypatch.setattr(tally, "voucher_types", lambda: {})
    monkeypatch.setattr(config, "get", lambda s, k, d="": d)
    rows = {r["key"]: r for r in tally_setup.detect_ledgers()[0]}
    assert rows["purchase_ledger_5"]["suggested"] == "LOCAL PURCHASE GST"
