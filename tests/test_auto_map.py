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
    led["Freight (GST Charged on Freight)-18%"] = {"group": "Indirect Expenses", "rate": 0, "duty": ""}
    led["Rounding Off"] = {"group": "Indirect Expenses", "rate": 0, "duty": ""}
    return led, {}


def test_auto_map_picks_glint_ledgers(monkeypatch, tmp_path):
    monkeypatch.setattr(tally, "masters", fake_masters)
    monkeypatch.setattr(tally, "voucher_types", lambda: {"Purchase": "Purchase", "PURCHASE GST": "Purchase"})
    saved = {}
    monkeypatch.setattr(config, "save_values", lambda sec, vals: saved.update(vals))
    monkeypatch.setattr(config, "get", lambda s, k, d="": saved.get(k, d))
    monkeypatch.setattr(config, "get_bool", lambda s, k, d=False: False)
    saved["purchase_voucher_type"] = "Purchase"                       # fresh install default
    got = tally_setup.auto_map("test")
    assert got["purchase_ledger_5"] == "LOCAL PURCHASE GST"          # not "Consumables 5%"
    assert got["purchase_ledger_12"] == "LOCAL PURCHASE GST"
    assert got["purchase_ledger_interstate_18"] == "INTERSTATE PURCHASE GST"
    assert got["cgst_ledger_5"] == "2.5% CGST-Input" and got["igst_ledger_18"] == "18% IGST-Input"
    assert got["purchase_voucher_type"] == "PURCHASE GST"
    assert got["round_off_ledger"] == "Rounding Off"
    assert tally_setup.auto_map("test") == {}                        # already mapped: nothing changes
