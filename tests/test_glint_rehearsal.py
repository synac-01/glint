"""Dress rehearsal against a Tally set up like Glint's: their ledger names, the decoys that fooled earlier versions,
their PURCHASE GST voucher type and past entries - starting from a fresh install's default mapping."""
import pytest
from conftest import add_invoice

import mock_tally
from app import config, tally, tally_setup, workflow

GLINT = ["LOCAL PURCHASE GST", "INTERSTATE PURCHASE GST", "Purchase Return",
         "2.5% CGST-Input", "2.5% SGST-Input", "6% CGST-Input", "6% SGST-Input", "9% CGST-Input", "9% SGST-Input",
         "14% CGST-Input", "14% SGST-Input", "5% IGST-Input", "12% IGST-Input", "18% IGST-Input",
         "Freight (GST Charged on Freight)-18%", "Rounding Off"]
DECOYS = ["Consumables 5%", "Consumable (12%)", "Consumable (18%)", "Input Cst @5% (N)", "ECL IGST", "IGST Paid",
          "CGST (CENTRAL TAX) @9% W.E.F.15/11/2017", "Output CGST @9%", "Freight XXX", "Shree Transport Pvt Ltd"]
DEFAULTS = {"purchase_voucher_type": "Purchase", "debit_note_voucher_type": "Debit Note",
            "other_charges_ledger": "Freight Inward", "round_off_ledger": "Round Off",
            "auto_mapped": "", "mapping_saved_by_hand": ""}


@pytest.fixture
def glint(erp):
    saved = (dict(mock_tally.LEDGERS), dict(mock_tally.VTYPES), dict(mock_tally.GROUPS))
    vendors = {n: g for n, g in mock_tally.LEDGERS.items() if g}
    mock_tally.LEDGERS.clear()
    mock_tally.LEDGERS.update(vendors)
    mock_tally.LEDGERS.update({n: "" for n in GLINT + DECOYS})
    mock_tally.LEDGERS["Shree Transport Pvt Ltd"] = "27AAAAA0000A1Z5"
    mock_tally.GROUPS.update({"Consumables 5%": "Purchase Accounts", "Consumable (12%)": "Purchase Accounts",
                              "Consumable (18%)": "Purchase Accounts", "Input Cst @5% (N)": "Duties & Taxes",
                              "IGST Paid": "Duties & Taxes", "ECL IGST": "Duties & Taxes"})
    mock_tally.VTYPES.clear()
    mock_tally.VTYPES.update({"Purchase": "Purchase", "PURCHASE GST": "Purchase", "Debit Note": "Debit Note",
                              "Ex-Debit Note": "Debit Note", "Payment": "Payment"})
    mock_tally.HISTORY.extend([
        {"type": "PURCHASE GST", "no": "MP/1176/26-27", "party": "Shree Transport Pvt Ltd", "ref": "",
         "ledgers": ["Shree Transport Pvt Ltd", "LOCAL PURCHASE GST", "9% CGST-Input", "9% SGST-Input",
                     "Freight (GST Charged on Freight)-18%", "Rounding Off"]},
        {"type": "PURCHASE GST", "no": "X/2", "party": "x", "ref": "",
         "ledgers": ["LOCAL PURCHASE GST", "2.5% CGST-Input", "2.5% SGST-Input", "Rounding Off"]},
        {"type": "PURCHASE GST", "no": "X/3", "party": "y", "ref": "",
         "ledgers": ["INTERSTATE PURCHASE GST", "18% IGST-Input", "Rounding Off"]}])
    keys = [f"{k}_{r}" for k in ("purchase_ledger", "purchase_ledger_interstate", "cgst_ledger", "sgst_ledger",
                                 "igst_ledger") for r in ("5", "12", "18", "28", "40")]
    config.save_values("tally", dict(DEFAULTS, **{k: "" for k in keys}))      # a fresh install
    tally._cache.clear()
    tally._cache.update(t=0, ledgers=None, items=None)
    yield
    config.save_values("tally", dict(DEFAULTS, **{k: "" for k in keys}))
    for d, old in zip((mock_tally.LEDGERS, mock_tally.VTYPES, mock_tally.GROUPS), saved):
        d.clear()
        d.update(old)


def _posted_ledgers():
    return {n for v in mock_tally.VOUCHERS for n in v["ledgers"]}


def test_fresh_install_posts_into_glints_ledgers_with_no_typing(glint):
    for f in ("Invoice_A_ShreeGanesh_debit_note.pdf", "Invoice_B_ShreeGanesh_clean.pdf"):
        iid = add_invoice(f)
        assert workflow.get(iid)[0]["status"] == "PENDING_APPROVAL"
        workflow.approve(iid, "boss")                         # nobody opened the mapping page
        inv = workflow.get(iid)[0]
        assert inv["status"] == "POSTED" and inv["tally_status"] == "Posted", (inv["tally_status"], inv["tally_response"])
    types = [v["type"] for v in mock_tally.VOUCHERS]
    assert types.count("PURCHASE GST") == 2 and "Debit Note" in types and "Ex-Debit Note" not in types
    used = _posted_ledgers() - set(mock_tally.LEDGERS[n] and n for n in mock_tally.LEDGERS)
    assert "LOCAL PURCHASE GST" in used and not used & set(DECOYS), used & set(DECOYS)


def test_every_rate_and_both_states_map_to_glint_ledgers(glint):
    tally_setup.auto_map("t")
    for inter in (False, True):
        for r in (5, 12, 18):
            names = [tally.ledger_name("purchase_ledger", r, inter)]
            names += [tally.ledger_name("igst_ledger", r)] if inter else \
                [tally.ledger_name("cgst_ledger", r), tally.ledger_name("sgst_ledger", r)]
            assert set(names) <= set(GLINT), (inter, r, names)
    assert tally.ledger_name("purchase_ledger", 28) == "LOCAL PURCHASE GST"
    assert config.get("tally", "other_charges_ledger") == "Freight (GST Charged on Freight)-18%"
    assert config.get("tally", "round_off_ledger") == "Rounding Off"
    # Glint has no 28% IGST input ledger: never guess "IGST Paid"; such a bill stops with a clear message
    assert tally.ledger_name("igst_ledger", 28) not in DECOYS


def test_mapping_page_shows_it_all_set(glint):
    from test_web_security import client, make_user
    make_user("boss", "admin")
    page = client("boss").get("/mapping")
    assert page.status_code == 200 and "set automatically" in page.text
    rows = {r["key"]: r for r in tally_setup.detect_ledgers()[0]}
    bad = {k: r["current"] for k, r in rows.items() if not r["current_ok"] and k != "igst_ledger_28"
           and not k.endswith("_40")}
    assert not bad, bad


def test_unsure_rate_follows_the_purchase_ledger_of_the_other_rates(glint):
    """Demo company: a generic "Purchase GST" beside LOCAL PURCHASE GST, and no past bill at 5%.
    The 5% row must still get LOCAL PURCHASE GST, so a 5% bill posts instead of failing on "Purchase GST @5%"."""
    mock_tally.LEDGERS["Purchase GST"] = ""
    mock_tally.HISTORY.clear()
    mock_tally.HISTORY.append({"type": "PURCHASE GST", "no": "X/9", "party": "z", "ref": "",
                               "ledgers": ["LOCAL PURCHASE GST", "9% CGST-Input", "9% SGST-Input"]})
    tally._cache.clear()
    tally._cache.update(t=0, ledgers=None, items=None)
    tally_setup.auto_map("t")
    for r in (5, 12, 18, 28):
        assert tally.ledger_name("purchase_ledger", r) == "LOCAL PURCHASE GST", r


def test_two_generic_purchase_ledgers_and_no_history_still_pick_local(glint):
    mock_tally.LEDGERS["Purchase GST"] = ""
    mock_tally.HISTORY.clear()
    tally._cache.clear()
    tally._cache.update(t=0, ledgers=None, items=None)
    tally_setup.auto_map("t")
    assert tally.ledger_name("purchase_ledger", 5) == "LOCAL PURCHASE GST"


def test_several_local_looking_ledgers_resolved_by_the_interstate_twin(glint):
    """Like the Demo company: other local-looking GST purchase ledgers and no past bills.
    INTERSTATE PURCHASE GST is certain, so its twin LOCAL PURCHASE GST is used for every rate."""
    for n in ("Purchase GST", "LOCAL PURCHASE GST EXEMPT", "Local Purchase GST (Old)"):
        mock_tally.LEDGERS[n] = ""
    mock_tally.HISTORY.clear()
    tally._cache.clear()
    tally._cache.update(t=0, ledgers=None, items=None)
    rows = {r["key"]: r for r in tally_setup.detect_ledgers()[0]}
    assert rows["purchase_ledger_12"]["suggested"] == "LOCAL PURCHASE GST"
    assert "please check" not in rows["purchase_ledger_12"]["how"]
    tally_setup.auto_map("t")
    for r in (5, 12, 18, 28):
        assert tally.ledger_name("purchase_ledger", r) == "LOCAL PURCHASE GST", r


def test_demo_company_freight_never_goes_to_a_sales_ledger(glint):
    """Demo company: only "Freight Sales (GST Included)" (an income ledger) and IGST (URD).
    An earlier version saved the sales ledger; now it is replaced and URD is never picked."""
    for n in ("Freight (GST Charged on Freight)-18%", "Freight XXX"):
        mock_tally.LEDGERS.pop(n, None)
    mock_tally.LEDGERS["Freight Sales (GST Included)"] = ""
    mock_tally.GROUPS["Freight Sales (GST Included)"] = "Indirect Incomes"
    mock_tally.LEDGERS["IGST (URD)"] = ""
    mock_tally.GROUPS["IGST (URD)"] = "Duties & Taxes"
    mock_tally.HISTORY.clear()
    config.save_values("tally", {"other_charges_ledger": "Freight Sales (GST Included)", "auto_mapped": "other_charges_ledger"})
    tally._cache.clear()
    tally._cache.update(t=0, ledgers=None, items=None)
    rows = {r["key"]: r for r in tally_setup.detect_ledgers()[0]}
    assert rows["igst_ledger_28"]["suggested"] != "IGST (URD)"
    tally_setup.auto_map("t")
    assert config.get("tally", "other_charges_ledger") == "LOCAL PURCHASE GST"     # into the purchase cost
    assert tally.ledger_name("igst_ledger", 28) != "IGST (URD)"


def test_freight_never_goes_to_a_transporters_own_account(glint):
    """Demo company, 21 Dec: 'JIVANJYOTI TRANSPORT CO.(GST)' (a supplier with a GSTIN, in a custom group) was picked
    for freight because its name says transport. A party ledger is never a freight head."""
    for n in ("Freight (GST Charged on Freight)-18%", "Freight XXX"):
        mock_tally.LEDGERS.pop(n, None)
    mock_tally.LEDGERS["JIVANJYOTI TRANSPORT CO.(GST)"] = "27AAAFJ1234K1Z5"
    mock_tally.GROUPS["JIVANJYOTI TRANSPORT CO.(GST)"] = "TRANSPORT CHARGES A/C"   # a custom group that doesn't say creditor
    mock_tally.HISTORY.clear()
    config.save_values("tally", {"other_charges_ledger": "", "auto_mapped": "other_charges_ledger"})
    tally._cache.clear()
    tally._cache.update(t=0, ledgers=None, items=None)
    rows = {r["key"]: r for r in tally_setup.detect_ledgers()[0]}
    assert rows["other_charges_ledger"]["suggested"] != "JIVANJYOTI TRANSPORT CO.(GST)"
    tally_setup.auto_map("t")
    assert config.get("tally", "other_charges_ledger") != "JIVANJYOTI TRANSPORT CO.(GST)"
